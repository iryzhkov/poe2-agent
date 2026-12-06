"""Crafting log: what each craft cost, how it came out and what it sold for, and what that is worth.

Every attempt is one row in <poe2-agent home>/economy/crafting.db: the recipe (a free name such as
"dagger flat"), the cost, the outcome (miss, hit or great) and, once known, the listing and the
sale. Amounts are entered in Exalted Orbs (a number, or "40ex") or in Divine Orbs ("3div"), and
the Divine-to-Exalted rate of that moment is stored beside each one, so the report can compare
everything in Divine Orbs while the Exalted Orb loses value over a league.

The report turns the log into:

- expected profit per attempt: each outcome's share times what that outcome sells for, minus the
  mean cost. A miss that sells near its cost is close to break-even, not a loss;
- profit per hour, from the attempts made per hour (the median gap between attempts of a session,
  or the minutes entered);
- a markup for daytime selling, aimed to sell within DAY_MAX_HOLD hours: listing above the usual
  price earns more per item but ties the currency up for longer. The hold time is fitted against the markup from past sales (or a prior
  until there are enough), and the markup chosen is the one with the most profit per hour, given
  the wealth on hand: when the currency in unsold listings limits how many crafts can be made, a
  lower markup that sells faster earns more;
- a markup for listings left overnight: nothing is crafted while asleep, so the price can be as
  high as still sells within the hours of sleep;
- listings that have waited much longer than expected, to reprice;
- with the wealth on hand, a day-by-day projection of wealth against the archived price of a
  Mirror of Kalandra (economy_coach), assuming the hours of crafting a day stay the same.

Every figure rests on the log itself; with few entries it is rough and the report says so.
"""

from __future__ import annotations

import contextlib
import math
import re
import sqlite3
import statistics
import time
from pathlib import Path
from typing import Any, Iterator

from . import economy_history

OUTCOMES = ("miss", "hit", "great")
HOUR = 3600.0
SESSION_GAP = 30 * 60  # attempts further apart than this belong to different sessions
DEFAULT_ATTEMPTS_PER_HOUR = 20.0  # until the log shows a pace
MARKUPS = [round(0.7 + 0.05 * step, 2) for step in range(27)]  # 0.70x to 2.00x of the usual price
MIN_MARGIN = 0.05  # the expected profit per attempt is kept at least this share of the cost
DAY_MAX_HOLD = 4.0  # hours: daytime listings sell within a session, because early prices move fast
PRIOR_HOLD_HOURS = 6.0  # hours a listing at the usual price waits, until the log shows it
PRIOR_DOUBLING = 0.15  # each +15% of markup doubles the wait, until the log shows it
MIN_FIT = 6  # sales with a listing before the wait is fitted against the markup
STALE_FACTOR = 2.0  # a listing waiting this many times its expected hold is stale
MIN_RELIABLE = 20  # attempts before the report stops calling its figures rough
MIRROR = "Mirror of Kalandra"
PROJECTION_DAYS = (7, 14, 21, 30)

SCHEMA = """
CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recipe TEXT NOT NULL,
    made_at REAL NOT NULL,
    cost_ex REAL NOT NULL,
    made_rate REAL NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('miss', 'hit', 'great')),
    minutes REAL,
    listed_at REAL,
    list_ex REAL,
    list_rate REAL,
    relists INTEGER NOT NULL DEFAULT 0,
    sold_at REAL,
    sold_ex REAL,
    sold_rate REAL,
    note TEXT
);
CREATE INDEX IF NOT EXISTS attempts_by_recipe ON attempts (recipe, made_at);
"""


def db_path() -> Path:
    return economy_history.economy_dir() / "crafting.db"


@contextlib.contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(path, timeout=30)) as connection:
        connection.row_factory = sqlite3.Row
        connection.executescript(SCHEMA)
        yield connection


def _round(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(value, digits)


# Amounts and rates ------------------------------------------------------------------------


def _logged_rate() -> float | None:
    """The newest Divine-to-Exalted rate in the hourly price store, else in this log."""
    from . import economy_snapshots

    store = economy_snapshots.db_path()
    if store.is_file():
        with contextlib.closing(sqlite3.connect(store.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as connection:
            row = connection.execute(
                "SELECT value_exalted FROM prices WHERE name = 'Divine Orb' AND value_exalted > 0 "
                "ORDER BY fetched_at DESC LIMIT 1").fetchone()
        if row:
            return float(row[0])
    if db_path().is_file():
        with _connect() as connection:
            row = connection.execute(
                "SELECT COALESCE(sold_rate, list_rate, made_rate) FROM attempts "
                "ORDER BY COALESCE(sold_at, listed_at, made_at) DESC LIMIT 1").fetchone()
        if row and row[0]:
            return float(row[0])
    return None


def _rate(divine_rate: float | None) -> float:
    rate = divine_rate if divine_rate is not None else _logged_rate()
    if not rate or rate <= 0:
        raise ValueError("No Divine-to-Exalted rate is known yet: pass divine_rate (Exalted Orbs per Divine Orb).")
    return float(rate)


_AMOUNT = re.compile(r"^\s*([0-9]*\.?[0-9]+)\s*(ex|exalt|exalted|exalts|d|div|divine|divines)?\s*$", re.IGNORECASE)


def amount(value: float | int | str, rate: float) -> float:
    """An amount in Exalted Orbs: a plain number or "40ex" is Exalted, "3div" is Divine."""
    if isinstance(value, (int, float)):
        exalted = float(value)
    else:
        match = _AMOUNT.match(str(value))
        if not match:
            raise ValueError(f"Cannot read the amount {value!r}: use a number of Exalted Orbs, '40ex' or '3div'.")
        number, unit = float(match.group(1)), (match.group(2) or "ex").lower()
        exalted = number * rate if unit.startswith("d") else number
    if exalted < 0:
        raise ValueError("Amounts cannot be negative.")
    return exalted


# Writing ----------------------------------------------------------------------------------


def add(recipe: str, cost: float | str, outcome: str, *, count: int = 1, minutes: float | None = None,
        list_price: float | str | None = None, note: str | None = None, divine_rate: float | None = None,
        now: float | None = None) -> dict[str, Any]:
    """Record count attempts of a recipe with the same cost and outcome, listed at list_price when given."""
    recipe = recipe.strip()
    outcome = outcome.strip().lower()
    if not recipe:
        raise ValueError("recipe must name the craft, such as 'dagger flat'.")
    if outcome not in OUTCOMES:
        raise ValueError(f"outcome must be one of {', '.join(OUTCOMES)}.")
    if count < 1 or count > 500:
        raise ValueError("count must be 1 to 500.")
    rate = _rate(divine_rate)
    when = time.time() if now is None else now
    cost_ex = amount(cost, rate)
    list_ex = amount(list_price, rate) if list_price is not None else None
    with _connect() as connection:
        ids = []
        for _ in range(count):
            cursor = connection.execute(
                """INSERT INTO attempts (recipe, made_at, cost_ex, made_rate, outcome, minutes, listed_at, list_ex,
                   list_rate, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (recipe, when, cost_ex, rate, outcome, minutes, when if list_ex is not None else None, list_ex,
                 rate if list_ex is not None else None, note))
            ids.append(cursor.lastrowid)
        connection.commit()
    return {"added": ids, "recipe": recipe, "outcome": outcome, "costExalted": _round(cost_ex),
            "costDivine": _round(cost_ex / rate, 3), "divineRate": rate}


def _row(connection: sqlite3.Connection, attempt_id: int) -> sqlite3.Row:
    row = connection.execute("SELECT * FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
    if row is None:
        raise KeyError(f"No crafting log entry {attempt_id}.")
    return row


def list_item(attempt_id: int, price: float | str, *, divine_rate: float | None = None,
              now: float | None = None) -> dict[str, Any]:
    """List an attempt's item at a price, or reprice it; the wait restarts at a new price."""
    rate = _rate(divine_rate)
    when = time.time() if now is None else now
    price_ex = amount(price, rate)
    with _connect() as connection:
        row = _row(connection, attempt_id)
        if row["sold_at"] is not None:
            raise ValueError(f"Entry {attempt_id} is already sold.")
        relists = row["relists"] + (1 if row["listed_at"] is not None else 0)
        connection.execute("UPDATE attempts SET listed_at = ?, list_ex = ?, list_rate = ?, relists = ? WHERE id = ?",
                           (when, price_ex, rate, relists, attempt_id))
        connection.commit()
    return {"listed": attempt_id, "priceExalted": _round(price_ex), "priceDivine": _round(price_ex / rate, 3),
            "relists": relists}


def sell(attempt_id: int, price: float | str | None = None, *, divine_rate: float | None = None,
         now: float | None = None) -> dict[str, Any]:
    """Mark an attempt's item sold, at its listed price unless another is given."""
    rate = _rate(divine_rate)
    when = time.time() if now is None else now
    with _connect() as connection:
        row = _row(connection, attempt_id)
        if row["sold_at"] is not None:
            raise ValueError(f"Entry {attempt_id} is already sold.")
        if price is None:
            if row["list_ex"] is None:
                raise ValueError(f"Entry {attempt_id} was never listed: give the sale price.")
            price_ex, rate = row["list_ex"], row["list_rate"] if divine_rate is None else rate
        else:
            price_ex = amount(price, rate)
        connection.execute("UPDATE attempts SET sold_at = ?, sold_ex = ?, sold_rate = ? WHERE id = ?",
                           (when, price_ex, rate, attempt_id))
        connection.commit()
    hours = (when - row["listed_at"]) / HOUR if row["listed_at"] is not None else None
    return {"sold": attempt_id, "priceExalted": _round(price_ex), "priceDivine": _round(price_ex / rate, 3),
            "profitDivine": _round(price_ex / rate - row["cost_ex"] / row["made_rate"], 3),
            "hoursListed": _round(hours, 1)}


def delete(attempt_id: int) -> dict[str, Any]:
    with _connect() as connection:
        _row(connection, attempt_id)
        connection.execute("DELETE FROM attempts WHERE id = ?", (attempt_id,))
        connection.commit()
    return {"deleted": attempt_id}


def show(recipe: str | None = None, unsold: bool = False, limit: int = 50, now: float | None = None) -> dict[str, Any]:
    """The newest entries, optionally of one recipe or only those not sold yet."""
    when = time.time() if now is None else now
    clauses, params = [], []
    if recipe:
        clauses.append("recipe = ?")
        params.append(recipe.strip())
    if unsold:
        clauses.append("sold_at IS NULL")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with _connect() as connection:
        rows = connection.execute(f"SELECT * FROM attempts {where} ORDER BY made_at DESC, id DESC LIMIT ?",
                                  (*params, max(1, min(limit, 500)))).fetchall()
        recipes = [r[0] for r in connection.execute("SELECT DISTINCT recipe FROM attempts ORDER BY recipe")]
    return {"recipes": recipes, "entries": [_entry(row, when) for row in rows]}


def _entry(row: sqlite3.Row, now: float) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": row["id"], "recipe": row["recipe"], "outcome": row["outcome"],
        "costDivine": _round(row["cost_ex"] / row["made_rate"], 3), "costExalted": _round(row["cost_ex"]),
    }
    if row["sold_at"] is not None:
        entry["soldDivine"] = _round(row["sold_ex"] / row["sold_rate"], 3)
    elif row["listed_at"] is not None:
        entry["listedDivine"] = _round(row["list_ex"] / row["list_rate"], 3)
        entry["hoursListed"] = _round((now - row["listed_at"]) / HOUR, 1)
    if row["note"]:
        entry["note"] = row["note"]
    return entry


# Report -----------------------------------------------------------------------------------


class HoldModel:
    """Hours a listing waits at a markup (list price over the outcome's usual price)."""

    def __init__(self, points: list[tuple[float, float]]):
        self.source = "prior"
        hours = [h for _, h in points]
        base = statistics.median(hours) if len(hours) >= 3 else PRIOR_HOLD_HOURS
        self.intercept = math.log(max(base, 0.05)) - math.log(2) / PRIOR_DOUBLING
        self.slope = math.log(2) / PRIOR_DOUBLING
        if len(points) >= MIN_FIT:
            xs = [m for m, _ in points]
            ys = [math.log(max(h, 0.05)) for _, h in points]
            mean_x, mean_y = statistics.mean(xs), statistics.mean(ys)
            spread = sum((x - mean_x) ** 2 for x in xs)
            if spread / len(xs) >= 0.05 ** 2:
                slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / spread
                if slope > 0:
                    self.source, self.slope, self.intercept = "fitted", slope, mean_y - slope * mean_x
        self.sales = len(points)

    def hours(self, markup: float) -> float:
        return math.exp(self.intercept + self.slope * markup)

    def describe(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "salesUsed": self.sales,
            "hoursAtUsualPrice": _round(self.hours(1.0), 1),
            "markupThatDoublesTheWait": _round(math.log(2) / self.slope, 3),
            "note": ("Fitted on the log's sales." if self.source == "fitted" else
                     f"Assumed until {MIN_FIT} sales at different markups show how the wait grows: "
                     f"{_round(self.hours(1.0), 1)} hours at the usual price, doubling for each "
                     f"+{int(PRIOR_DOUBLING * 100)}% of markup."),
        }


def _attempts_per_hour(rows: list[sqlite3.Row]) -> tuple[float | None, str]:
    minutes = [row["minutes"] for row in rows if row["minutes"]]
    if len(minutes) >= 3:
        return 60.0 / statistics.median(minutes), "median minutes entered per attempt"
    times = sorted(row["made_at"] for row in rows)
    gaps = [b - a for a, b in zip(times, times[1:]) if 0 < b - a <= SESSION_GAP]
    if len(gaps) >= 3:
        return HOUR / statistics.median(gaps), "median gap between attempts within a session"
    return None, ""


def _recipe_figures(rows: list[sqlite3.Row], now: float) -> dict[str, Any]:
    """Outcome shares, usual prices, cost, the hold model and the listings, all in Divine Orbs."""
    total = len(rows)
    cost = statistics.mean(row["cost_ex"] / row["made_rate"] for row in rows)
    classes: dict[str, dict[str, Any]] = {}
    for outcome in OUTCOMES:
        members = [row for row in rows if row["outcome"] == outcome]
        if not members:
            continue
        sold = [row["sold_ex"] / row["sold_rate"] for row in members if row["sold_at"] is not None]
        listed = [row["list_ex"] / row["list_rate"] for row in members
                  if row["sold_at"] is None and row["listed_at"] is not None]
        usual, basis = None, "no price yet"
        if sold:
            usual, basis = statistics.median(sold), "median sale"
        elif listed:
            usual, basis = statistics.median(listed), "median listing, none sold yet"
        classes[outcome] = {"count": len(members), "share": len(members) / total, "usual": usual,
                            "basis": basis, "sold": len(sold), "listed": len(listed)}
    points = []
    for row in rows:
        usual = classes[row["outcome"]]["usual"]
        if row["sold_at"] is None or row["listed_at"] is None or not usual or classes[row["outcome"]]["sold"] == 0:
            continue
        points.append(((row["list_ex"] / row["list_rate"]) / usual, (row["sold_at"] - row["listed_at"]) / HOUR))
    return {"total": total, "cost": cost, "classes": classes, "hold": HoldModel(points)}


def _expected(classes: dict[str, dict[str, Any]], cost: float, markup: float) -> float | None:
    if any(entry["usual"] is None for entry in classes.values()):
        return None
    return sum(entry["share"] * entry["usual"] * markup for entry in classes.values()) - cost


def _day_choice(figures: dict[str, Any], per_hour: float, wealth: float | None) -> dict[str, Any] | None:
    """The markup with the most profit per hour of crafting, given the currency free to craft with."""
    classes, cost, hold = figures["classes"], figures["cost"], figures["hold"]
    best = None
    for markup in MARKUPS:
        profit = _expected(classes, cost, markup)
        hours = hold.hours(markup)
        if profit is None or profit < MIN_MARGIN * cost or hours > DAY_MAX_HOLD:
            continue
        pace = per_hour if wealth is None else min(per_hour, wealth / (cost * hours)) if cost > 0 else per_hour
        rate = pace * profit
        if best is None or rate > best["profitPerHourDivine"] + 1e-12:
            best = {"markup": markup, "profitPerAttemptDivine": profit, "profitPerHourDivine": rate,
                    "attemptsPerHour": pace, "holdHours": hours, "capitalBound": False}
    if best is not None and wealth is not None:
        free = _day_choice(figures, per_hour, None)
        # Bound when the wealth on hand pushed the price below what unlimited currency would ask.
        best["capitalBound"] = free is not None and best["markup"] < free["markup"]
    return best


def _night_choice(figures: dict[str, Any], sleep_hours: float) -> dict[str, Any] | None:
    """The highest markup that still sells within the hours of sleep."""
    classes, cost, hold = figures["classes"], figures["cost"], figures["hold"]
    best = None
    for markup in MARKUPS:
        profit = _expected(classes, cost, markup)
        if profit is None or profit < MIN_MARGIN * cost or hold.hours(markup) > sleep_hours:
            continue
        best = {"markup": markup, "profitPerAttemptDivine": profit, "holdHours": hold.hours(markup)}
    return best


def _prices(classes: dict[str, dict[str, Any]], markup: float, rate: float | None) -> dict[str, Any]:
    out = {}
    for outcome, entry in classes.items():
        if entry["usual"] is None:
            continue
        divine = entry["usual"] * markup
        out[outcome] = {"divine": _round(divine, 3), **({"exalted": _round(divine * rate, 1)} if rate else {})}
    return out


def _stale(rows: list[sqlite3.Row], figures: dict[str, Any], day_markup: float | None, rate: float | None,
           now: float) -> list[dict[str, Any]]:
    out = []
    for row in rows:
        if row["sold_at"] is not None or row["listed_at"] is None:
            continue
        usual = figures["classes"][row["outcome"]]["usual"]
        listed = row["list_ex"] / row["list_rate"]
        markup = listed / usual if usual else 1.0
        waited = (now - row["listed_at"]) / HOUR
        expected = figures["hold"].hours(markup)
        if waited < STALE_FACTOR * expected:
            continue
        line = {"id": row["id"], "outcome": row["outcome"], "listedDivine": _round(listed, 3),
                "hoursListed": _round(waited, 1), "expectedHours": _round(expected, 1)}
        if usual and day_markup:
            line["repriceDivine"] = _round(usual * day_markup, 3)
            if rate:
                line["repriceExalted"] = _round(usual * day_markup * rate, 1)
        out.append(line)
    return out


def _mirror_curve(league_day: int | None) -> tuple[int | None, Any, str | None]:
    """The start day and the archived Mirror price curve in Divine Orbs, or why there is none."""
    from . import economy_coach

    try:
        m = economy_coach.model()
    except Exception as exc:  # noqa: BLE001 - the projection is optional
        return None, None, f"No price archive: {exc}"
    item = m.items.get(MIRROR)
    day = league_day if league_day is not None else m.current_day()
    if item is None or not m.leagues:
        return day, None, "The price archive has no Mirror of Kalandra curve."
    return day, item["absDivine"], None


def _project(figures: dict[str, Any], per_hour: float, wealth: float, hours_per_day: float,
             league_day: int | None) -> dict[str, Any]:
    start, curve, why = _mirror_curve(league_day)
    if start is None:
        start = 0
    horizon = max(PROJECTION_DAYS)
    out: dict[str, Any] = {
        "startLeagueDay": start, "startWealthDivine": _round(wealth, 1), "hoursPerDay": hours_per_day, "days": [],
        "assumes": ("The same recipe, cost, outcome shares and Divine prices every day, and every item sold. "
                    "Moving to dearer crafts as wealth grows is not counted, nor are falling item prices "
                    "or a market that cannot absorb this many items."),
    }
    if why:
        out["note"] = why
    first_mirror = None
    for day in range(start + 1, horizon + 1):
        choice = _day_choice(figures, per_hour, wealth)
        if choice is None:
            break
        wealth += hours_per_day * choice["profitPerHourDivine"]
        mirror = curve[day] if curve is not None and 0 <= day < len(curve) else None
        if mirror and wealth >= mirror and first_mirror is None:
            first_mirror = day
        if day in PROJECTION_DAYS:
            out["days"].append({"leagueDay": day, "wealthDivine": _round(wealth, 1),
                                "mirrorDivine": _round(mirror, 0), "capitalBound": choice["capitalBound"],
                                "mirrors": _round(wealth / mirror, 2) if mirror else None})
    out["firstMirrorDay"] = first_mirror
    return out


def report(recipe: str | None = None, *, wealth_divine: float | None = None, hours_per_day: float = 7.0,
           sleep_hours: float = 8.0, attempts_per_hour: float | None = None, league_day: int | None = None,
           divine_rate: float | None = None, now: float | None = None) -> dict[str, Any]:
    """Expected profit, pricing for day and night, stale listings and a Mirror projection per recipe."""
    when = time.time() if now is None else now
    if hours_per_day <= 0 or sleep_hours <= 0:
        raise ValueError("hours_per_day and sleep_hours must be more than 0.")
    rate = divine_rate if divine_rate is not None else _logged_rate()
    with _connect() as connection:
        query = "SELECT * FROM attempts" + (" WHERE recipe = ?" if recipe else "") + " ORDER BY made_at"
        rows = connection.execute(query, (recipe.strip(),) if recipe else ()).fetchall()
    if not rows:
        raise KeyError(f"No crafting log entries{' for ' + repr(recipe) if recipe else ''}.")
    by_recipe: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        by_recipe.setdefault(row["recipe"], []).append(row)
    return {
        "divineRate": rate,
        "caveats": [
            "Usual prices are this log's own sales, in Divine Orbs; item prices drift over a league, so recent "
            "sales matter more than old ones.",
            f"Daytime prices aim to sell within {DAY_MAX_HOLD:g} hours, inside the crafting session, because "
            "early-league prices move fast and a listing left longer usually needs repricing.",
        ],
        "recipes": [_recipe_report(name, items, wealth_divine, hours_per_day, sleep_hours, attempts_per_hour,
                                   league_day, rate, when) for name, items in by_recipe.items()],
    }


def _recipe_report(name: str, rows: list[sqlite3.Row], wealth: float | None, hours_per_day: float,
                   sleep_hours: float, attempts_per_hour: float | None, league_day: int | None,
                   rate: float | None, now: float) -> dict[str, Any]:
    figures = _recipe_figures(rows, now)
    classes, cost = figures["classes"], figures["cost"]
    measured, pace_basis = _attempts_per_hour(rows)
    per_hour = attempts_per_hour or measured or DEFAULT_ATTEMPTS_PER_HOUR
    if attempts_per_hour:
        pace_basis = "given"
    elif not measured:
        pace_basis = f"assumed {DEFAULT_ATTEMPTS_PER_HOUR:g} until the log shows a pace"
    unsold = [row for row in rows if row["sold_at"] is None]
    tied = sum(row["cost_ex"] / row["made_rate"] for row in unsold)
    expected = _expected(classes, cost, 1.0)
    out: dict[str, Any] = {
        "recipe": name,
        "attempts": figures["total"],
        "rough": figures["total"] < MIN_RELIABLE,
        "costPerAttemptDivine": _round(cost, 3),
        "outcomes": {
            outcome: {"count": entry["count"], "share": _round(entry["share"], 3),
                      "usualPriceDivine": _round(entry["usual"], 3), "basis": entry["basis"],
                      "sold": entry["sold"], "listed": entry["listed"]}
            for outcome, entry in classes.items()
        },
        "expectedProfitPerAttemptDivine": _round(expected, 3),
        "attemptsPerHour": _round(per_hour, 1),
        "paceBasis": pace_basis,
        "unsold": len(unsold),
        "tiedUpDivine": _round(tied, 2),
        "holdModel": figures["hold"].describe(),
    }
    if expected is None:
        missing = [outcome for outcome, entry in classes.items() if entry["usual"] is None]
        out["note"] = f"No sale or listing price yet for: {', '.join(missing)}. List or sell one to get a profit figure."
        return out
    if expected <= 0:
        out["warning"] = "At the usual prices this recipe loses currency per attempt."
    day = _day_choice(figures, per_hour, wealth)
    night = _night_choice(figures, sleep_hours)
    if day:
        out["day"] = {
            "markup": day["markup"], "prices": _prices(classes, day["markup"], rate),
            "profitPerAttemptDivine": _round(day["profitPerAttemptDivine"], 3),
            "profitPerHourDivine": _round(day["profitPerHourDivine"], 2),
            "expectedHoursToSell": _round(day["holdHours"], 1),
            "capitalBound": day["capitalBound"],
            "why": ("The currency in unsold listings limits how many crafts you can make, so a lower price that "
                    "sells faster earns more per hour." if day["capitalBound"] else
                    "Your crafting time is the limit, not currency, so the price can wait for a better buyer."
                    if wealth is not None else
                    "Without wealth_divine the report assumes the currency suffices; give it to see whether "
                    "unsold listings hold crafting back."),
        }
    else:
        out["day"] = {"note": f"No markup keeps a {int(MIN_MARGIN * 100)}% profit and sells within "
                              f"{DAY_MAX_HOLD:g} hours."}
    if night:
        out["night"] = {
            "markup": night["markup"], "prices": _prices(classes, night["markup"], rate),
            "profitPerAttemptDivine": _round(night["profitPerAttemptDivine"], 3),
            "expectedHoursToSell": _round(night["holdHours"], 1),
            "why": f"Nothing is crafted in the {sleep_hours:g} hours of sleep, so listings left overnight are "
                   "priced as high as still sells by morning.",
        }
    else:
        out["night"] = {"note": f"No markup keeps a {int(MIN_MARGIN * 100)}% profit and sells within "
                                f"{sleep_hours:g} hours."}
    out["stale"] = _stale(rows, figures, day["markup"] if day else None, rate, now)
    if wealth is not None and day:
        out["projection"] = _project(figures, per_hour, wealth, hours_per_day, league_day)
    return out


# Entry point for the MCP tool -------------------------------------------------------------


def run_action(action: str, **options: Any) -> dict[str, Any]:
    """add, list (or reprice), sell, delete, show or report; options are each action's arguments."""
    def need(key: str) -> Any:
        if options.get(key) is None:
            raise ValueError(f"{action} needs {key}.")
        return options[key]

    rate = options.get("divine_rate")
    if action == "add":
        return add(need("recipe"), need("cost"), need("outcome"), count=options.get("count") or 1,
                   minutes=options.get("minutes"), list_price=options.get("price"), note=options.get("note"),
                   divine_rate=rate)
    if action == "list":
        return list_item(int(need("id")), need("price"), divine_rate=rate)
    if action == "sell":
        return sell(int(need("id")), options.get("price"), divine_rate=rate)
    if action == "delete":
        return delete(int(need("id")))
    if action == "show":
        return show(options.get("recipe"), bool(options.get("unsold")), options.get("limit") or 50)
    if action == "report":
        return report(options.get("recipe"), wealth_divine=options.get("wealth_divine"),
                      hours_per_day=options.get("hours_per_day") or 7.0, sleep_hours=options.get("sleep_hours") or 8.0,
                      attempts_per_hour=options.get("attempts_per_hour"), league_day=options.get("league_day"),
                      divine_rate=rate)
    raise ValueError("action must be add, list, sell, delete, show or report.")
