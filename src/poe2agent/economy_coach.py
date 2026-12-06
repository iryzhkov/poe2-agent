"""Economy coach: how prices move over a league, and what to sell, convert, hold or craft with.

Every archived price point (economy_history.py) is placed on a league day: day 0 is the league's
launch day (UTC), day 14 two weeks later. Daily values are smoothed with a three-day median. An
item's curve is its value divided by its value on day 3 (BASE_DAY), when early-league trading has
settled enough to be meaningful; items first listed later are measured from their first listing.
Curves exist in Divine Orbs and in Exalted Orbs (Divine value times the day's Divine-to-Exalted
rate). With several archived leagues, each day's ratio is the median across leagues.

Classification uses the Divine curve (the Divine Orb is the store of value, so this answers "does
this item keep its worth"):

- store-of-value: the Divine Orb itself;
- hold: worth at least 1.5x its day-3 value at the end of the league, with its peak on day 30 or later;
- sell-fast: down to 0.6x or less by day 14 and still below 0.8x at the end;
- dip-recover: down to 0.6x or less by day 14 but back to 0.8x or more at the end;
- slow-fade: not a fast fall, but 0.6x or less by day 30 or at the end;
- stable: everything else.

The Exalted class is reported beside it: in Exalted terms nearly everything rises, because the Divine
Orb itself gained about tenfold against Exalted Orbs in the first archived league.
"""

from __future__ import annotations

import statistics
from datetime import date, datetime, timezone
from typing import Any, Callable, Iterable, Sequence

from . import economy_history

BASE_DAY = 3
END_WINDOW = 14
MIN_LEAGUE_DAYS = 30
SAMPLE_DAYS = (0, 1, 2, 3, 5, 7, 10, 14, 21, 30, 45, 60, 90, 120, 150, 180)
PATCH_1_0 = "2026-12-11"
MIN_EXALTED = 1.0  # advice lists skip items worth less than this on the day in question
LIST_LIMIT = 10

# Portfolio: how wealth is split between Exalted Orbs to spend, Divine Orbs and goods that rose
# against the Divine Orb over the next days in the archived leagues.
PORTFOLIO_HORIZON = 7  # days until the holdings are judged again
PORTFOLIO_EDGE = 1.15  # a good must have reached this multiple of its Divine value over the horizon
PORTFOLIO_TOTAL_SHARE = 0.6  # most of the spare wealth put into goods; the rest stays in Divine Orbs
PORTFOLIO_ITEM_SHARE = 0.2  # most of the spare wealth put into any one good
PORTFOLIO_POSITIONS = 6
PORTFOLIO_VOLUME_SHARE = 0.25  # most of one good's median daily traded value to hold
PORTFOLIO_SELL_BELOW = 0.95  # held goods expected below this multiple over the horizon are sold
SPEND_BUFFER = 1.2  # Exalted Orbs kept for planned spending, as a multiple of the plan
DIP_DEPTH = 0.8  # a good counts as dipping when it falls to this multiple within 14 days
THIN_EARLY_DAYS = 2  # archive days up to this one rest on few trades

# Crafting materials, by what they are used for. Each entry is (label, test on name and category).
CRAFTING_GROUPS: tuple[tuple[str, Callable[[str, str], bool]], ...] = (
    ("essences", lambda name, category: category == "Essences"),
    ("omens", lambda name, category: name.startswith("Omen")),
    ("catalysts", lambda name, category: "Catalyst" in name),
    ("desecration (Abyss bones and gazes)", lambda name, category: category == "Abyss"),
    ("sanctification", lambda name, category: "Sanctif" in name),
    ("distilled emotions (Delirium)", lambda name, category: category == "Delirium"),
)

Curve = list["float | None"]


# Curves -------------------------------------------------------------------------------


def league_day(day: str | date, start: str | date) -> int:
    """Days since the league launched; the launch day is day 0."""
    day = date.fromisoformat(day) if isinstance(day, str) else day
    start = date.fromisoformat(start) if isinstance(start, str) else start
    return (day - start).days


def _median(values: Iterable[float | None]) -> float | None:
    present = [value for value in values if value is not None]
    return statistics.median(present) if present else None


def smooth(values: dict[int, float], length: int) -> Curve:
    """Three-day median per day; a gap of up to three days takes the nearest neighbours."""
    out: Curve = []
    for day in range(length):
        window = [values[d] for d in (day - 1, day, day + 1) if d in values]
        for gap in (2, 3):
            if window:
                break
            window = [values[d] for d in (day - gap, day + gap) if d in values]
        out.append(statistics.median(window) if window else None)
    return out


def _at(curve: Sequence[float | None], day: int) -> float | None:
    return curve[day] if 0 <= day < len(curve) else None


def _times(a: float | None, b: float | None) -> float | None:
    return None if a is None or b is None else a * b


def _base(curve: Curve) -> tuple[int, float] | None:
    if (value := _at(curve, BASE_DAY)) is not None and value > 0:
        return BASE_DAY, value
    for day, value in enumerate(curve):
        if value is not None and value > 0 and day >= BASE_DAY:
            return day, value
    for day, value in enumerate(curve):
        if value is not None and value > 0:
            return day, value
    return None


def _ratios(curve: Curve, base: float) -> Curve:
    return [None if value is None else value / base for value in curve]


def end_value(curve: Sequence[float | None]) -> float | None:
    """Median of the last END_WINDOW days that have data."""
    present = [value for value in curve if value is not None]
    return statistics.median(present[-END_WINDOW:]) if present else None


def peak(curve: Sequence[float | None], first: int = 1) -> tuple[int | None, float | None]:
    best_day, best = None, None
    for day in range(max(first, 0), len(curve)):
        value = curve[day]
        if value is not None and (best is None or value > best):
            best_day, best = day, value
    return best_day, best


def combine(curves: list[Curve]) -> Curve:
    """Median across leagues, day by day."""
    length = max((len(curve) for curve in curves), default=0)
    return [_median(_at(curve, day) for curve in curves) for day in range(length)]


def metrics(curve: Curve) -> dict[str, Any]:
    peak_day, peak_ratio = peak(curve)
    return {
        "day7": _round(_at(curve, 7)),
        "day14": _round(_at(curve, 14)),
        "day30": _round(_at(curve, 30)),
        "day60": _round(_at(curve, 60)),
        "end": _round(end_value(curve)),
        "peakDay": peak_day,
        "peak": _round(peak_ratio),
    }


def classify(curve: Sequence[float | None], is_divine: bool = False) -> str:
    """Classify a ratio curve (value / day-3 value); see the module docstring for the rules."""
    if is_divine:
        return "store-of-value"
    if len([value for value in curve if value is not None]) < MIN_LEAGUE_DAYS // 2:
        return "insufficient-data"
    r14, r30, end = _at(curve, 14), _at(curve, 30), end_value(curve)
    peak_day, _ = peak(curve)
    if end is not None and end >= 1.5 and peak_day is not None and peak_day >= 30:
        return "hold"
    if r14 is not None and r14 <= 0.6:
        return "dip-recover" if end is not None and end >= 0.8 else "sell-fast"
    if (r30 is not None and r30 <= 0.6) or (end is not None and end <= 0.6):
        return "slow-fade"
    return "stable"


def _round(value: float | None, digits: int = 3) -> float | None:
    if value is None:
        return None
    return round(value, digits) if abs(value) >= 0.01 else float(f"{value:.3g}")


def _sample(curve: Curve, exalted: Curve | None = None) -> list[dict[str, Any]]:
    points = []
    for day in SAMPLE_DAYS:
        if day >= len(curve):
            break
        point = {"day": day, "divine": _round(curve[day])}
        if exalted is not None:
            point["exalted"] = _round(_at(exalted, day))
        points.append(point)
    return points


def confidence(leagues: int, agreement: float = 1.0) -> str:
    if leagues >= 3 and agreement >= 2 / 3:
        return "high"
    if leagues == 2 and agreement >= 1.0:
        return "medium"
    return "low"


# One league ---------------------------------------------------------------------------


class LeagueSeries:
    """One archived league on the league-day axis: smoothed absolute values per item, and the rate."""

    def __init__(self, archive: dict[str, Any]):
        info = economy_history.status_of(archive)
        self.league: str = archive["league"]
        self.start: str = info["start"]
        self.length = (info["leagueDays"] or 0) + 1
        rates = {league_day(row[0], self.start): row[1] for row in archive["rates"] if row[1]}
        self.rate = smooth({day: value for day, value in rates.items() if day >= 0}, self.length)
        self.items: dict[str, dict[str, Any]] = {}
        for name, item in archive["items"].items():
            values = {league_day(row[0], self.start): row[1] for row in item["points"] if row[1] is not None}
            values = {day: value for day, value in values.items() if day >= 0}
            if not values:
                continue
            divine = smooth(values, min(self.length, max(values) + 1))
            volumes = [row[2] for row in item["points"] if len(row) > 2 and row[2] is not None]
            self.items[name] = {
                "category": item["category"],
                "divine": divine,
                "exalted": [_times(v, _at(self.rate, d)) for d, v in enumerate(divine)],
                "volume": _median(volumes),
                "raw": item["points"],
            }
        self.items["Divine Orb"] = {
            "category": "Currency",
            "divine": [1.0 if value is not None else None for value in self.rate],
            "exalted": list(self.rate),
            "volume": None,
            "raw": [],
        }

    def latest(self, name: str) -> dict[str, Any] | None:
        """The newest archived point of an item, with its league day and Exalted value."""
        item = self.items.get(name)
        if item is None:
            return None
        if name == "Divine Orb":
            day = max((d for d, v in enumerate(self.rate) if v is not None), default=None)
            if day is None:
                return None
            return {"league": self.league, "leagueDay": day, "divine": 1.0, "exalted": _round(self.rate[day])}
        if not item["raw"]:
            return None
        when, divine = item["raw"][-1][0], item["raw"][-1][1]
        day = league_day(when, self.start)
        rate = _at(self.rate, min(day, len(self.rate) - 1))
        return {
            "league": self.league,
            "date": when,
            "leagueDay": day,
            "divine": _round(divine),
            "exalted": _round(divine * rate) if rate else None,
        }

    def value_on(self, name: str, day: int) -> dict[str, Any] | None:
        item = self.items.get(name)
        if item is None or _at(item["divine"], day) is None:
            return None
        return {"league": self.league, "leagueDay": day, "divine": _round(item["divine"][day]), "exalted": _round(_at(item["exalted"], day))}


# The model over every archived league ------------------------------------------------


class Model:
    """Curves per item and category across every archived league long enough to show a shape."""

    def __init__(self, archives: list[dict[str, Any]]):
        series = [LeagueSeries(archive) for archive in archives]
        series = [league for league in series if league.length > 1]
        self.current = max(series, key=lambda league: league.start, default=None)
        self.leagues = [league for league in series if league.length >= MIN_LEAGUE_DAYS]
        self.rate_curve = self._rate_curve()
        self.items: dict[str, dict[str, Any]] = {}
        names = sorted({name for league in self.leagues for name in league.items})
        for name in names:
            self.items[name] = self._item(name)
        self.categories = sorted({item["category"] for item in self.items.values()})

    @property
    def league_names(self) -> list[str]:
        return [league.league for league in self.leagues]

    def _rate_curve(self) -> Curve:
        curves = []
        for league in self.leagues:
            base = _base(league.rate)
            if base:
                curves.append(_ratios(league.rate, base[1]))
        return combine(curves)

    def _item(self, name: str) -> dict[str, Any]:
        divine_curves, exalted_curves, absolute_div, absolute_ex, per_league = [], [], [], [], {}
        category, base_days, volumes = "Unknown", [], []
        for league in self.leagues:
            item = league.items.get(name)
            if item is None:
                continue
            category = item["category"]
            base = _base(item["divine"])
            base_ex = _base(item["exalted"])
            if base is None:
                continue
            base_days.append(base[0])
            divine = _ratios(item["divine"], base[1])
            divine_curves.append(divine)
            if base_ex:
                exalted_curves.append(_ratios(item["exalted"], base_ex[1]))
            absolute_div.append(item["divine"])
            absolute_ex.append(item["exalted"])
            if item["volume"] is not None:
                volumes.append(item["volume"])
            per_league[league.league] = classify(divine, name == "Divine Orb")
        divine = combine(divine_curves)
        exalted = combine(exalted_curves)
        klass = classify(divine, name == "Divine Orb")
        agreement = sum(1 for value in per_league.values() if value == klass) / len(per_league) if per_league else 0.0
        return {
            "name": name,
            "category": category,
            "divine": divine,
            "exalted": exalted,
            "absDivine": combine(absolute_div),
            "absExalted": combine(absolute_ex),
            "class": klass,
            "classInExalted": classify(exalted),
            "perLeague": per_league,
            "leagues": len(per_league),
            "agreement": agreement,
            "confidence": confidence(len(per_league), agreement),
            "baseDay": min(base_days) if base_days else None,
            "volume": _median(volumes),
        }

    def category_curves(self, category: str) -> tuple[Curve, Curve, int]:
        """Median curve over items of a category listed by day 7, per league, then across leagues."""
        divine_leagues, exalted_leagues, count = [], [], 0
        for league in self.leagues:
            divine_items, exalted_items = [], []
            for name, item in league.items.items():
                if item["category"] != category or name == "Divine Orb":
                    continue
                base, base_ex = _base(item["divine"]), _base(item["exalted"])
                if base is None or base[0] > 7:
                    continue
                divine_items.append(_ratios(item["divine"], base[1]))
                if base_ex:
                    exalted_items.append(_ratios(item["exalted"], base_ex[1]))
            count = max(count, len(divine_items))
            if divine_items:
                divine_leagues.append(combine(divine_items))
                exalted_leagues.append(combine(exalted_items))
        return combine(divine_leagues), combine(exalted_leagues), count

    def find(self, query: str) -> dict[str, Any]:
        lowered = query.lower().strip()
        for name, item in self.items.items():
            if name.lower() == lowered:
                return item
        matches = [item for name, item in self.items.items() if lowered in name.lower()]
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise KeyError(f"{query!r} matches several items: {', '.join(item['name'] for item in matches[:10])}")
        raise KeyError(f"No archived price history for {query!r}.")

    def current_day(self, today: date | None = None) -> int | None:
        if self.current is None:
            return None
        return league_day(today or datetime.now(timezone.utc).date(), self.current.start)

    def reference(self) -> dict[str, Any]:
        count = len(self.leagues)
        return {
            "leaguesUsed": count,
            "leagues": [{"league": league.league, "start": league.start, "days": league.length} for league in self.leagues],
            "confidence": confidence(count),
            "note": (
                f"Trends come from {count} archived league{'s' if count != 1 else ''}"
                + (" only, so every pattern here is low confidence: one league shows a shape, not a rule." if count == 1 else ".")
            ),
        }


_cache: dict[str, Any] = {}


def model() -> Model:
    """The model over the archive, rebuilt when an archive file changes."""
    economy_history.import_pending()
    folder = economy_history.archive_dir()
    files = sorted((path.name, path.stat().st_mtime_ns, path.stat().st_size) for path in folder.glob("*.json"))
    key = (str(folder), tuple(files))
    if _cache.get("key") != key:
        _cache["key"], _cache["model"] = key, Model(economy_history.load_all())
    return _cache["model"]


class ArchiveUnavailable(RuntimeError):
    """The price archive lacks enough league history for a comparison."""


def _require(m: Model) -> None:
    if not m.leagues:
        raise ArchiveUnavailable(
            f"The price archive has no league with {MIN_LEAGUE_DAYS} or more days of history. "
            "Run `poe2 economy archive refresh` during a league (or economy_archive(action='refresh'))."
        )


# Outlook ------------------------------------------------------------------------------


def _item_view(m: Model, item: dict[str, Any], today: date | None) -> dict[str, Any]:
    current = m.current.latest(item["name"]) if m.current else None
    return {
        "item": item["name"],
        "category": item["category"],
        "class": item["class"],
        "classInExalted": item["classInExalted"],
        "confidence": item["confidence"],
        "leaguesUsed": item["leagues"],
        "perLeague": item["perLeague"],
        "baseDay": item["baseDay"],
        "inDivine": metrics(item["divine"]),
        "inExalted": metrics(item["exalted"]),
        "curve": _sample(item["divine"], item["exalted"]),
        "typicalValue": [
            {"day": day, "divine": _round(_at(item["absDivine"], day)), "exalted": _round(_at(item["absExalted"], day))}
            for day in (BASE_DAY, 14, 30, 60, 120)
            if _at(item["absDivine"], day) is not None
        ],
        "medianVolume": _round(item["volume"]),
        "current": current,
        "currentLeagueDay": m.current_day(today),
    }


def _category_view(m: Model, category: str) -> dict[str, Any]:
    divine, exalted, count = m.category_curves(category)
    members = [item for item in m.items.values() if item["category"] == category]
    classes: dict[str, int] = {}
    for item in members:
        classes[item["class"]] = classes.get(item["class"], 0) + 1
    return {
        "category": category,
        "items": len(members),
        "itemsInMedian": count,
        "class": classify(divine),
        "classInExalted": classify(exalted),
        "inDivine": metrics(divine),
        "inExalted": metrics(exalted),
        "itemClasses": dict(sorted(classes.items(), key=lambda pair: -pair[1])),
    }


def outlook(item: str | None = None, category: str | None = None, today: date | None = None) -> dict[str, Any]:
    """How an item, a category or the whole market moved over a league, on the league-day axis."""
    m = model()
    _require(m)
    result: dict[str, Any] = {"reference": m.reference(), "ratios": f"value / value on day {BASE_DAY} (day 0 is launch day)"}
    if item:
        return result | _item_view(m, m.find(item), today)
    if category:
        match = next((name for name in m.categories if name.lower() == category.lower()), None)
        if match is None:
            raise KeyError(f"Unknown category {category!r}; archived: {', '.join(m.categories)}")
        view = _category_view(m, match)
        divine, exalted, _ = m.category_curves(match)
        members = sorted((it for it in m.items.values() if it["category"] == match), key=lambda it: it["name"])
        view["curve"] = _sample(divine, exalted)
        view["members"] = [
            {"item": it["name"], "class": it["class"], "peakDay": peak(it["divine"])[0], "end": _round(end_value(it["divine"]))}
            for it in members
        ]
        return result | view
    divine_orb = m.items.get("Divine Orb")
    counts: dict[str, int] = {}
    for it in m.items.values():
        counts[it["class"]] = counts.get(it["class"], 0) + 1
    early_peaks = sum(1 for it in m.items.values() if (peak(it["divine"])[0] or 999) <= 14)
    return result | {
        "currentLeague": m.current.league if m.current else None,
        "currentLeagueDay": m.current_day(today),
        "divineOrb": {
            "class": "store-of-value",
            "exaltedPerDivine": [
                {"day": day, "exalted": _round(_at(divine_orb["absExalted"], day), 1)}
                for day in SAMPLE_DAYS
                if divine_orb and _at(divine_orb["absExalted"], day) is not None
            ],
        },
        "classes": dict(sorted(counts.items(), key=lambda pair: -pair[1])),
        "itemsPeakingByDay14": early_peaks,
        "items": len(m.items),
        "categories": [_category_view(m, name) for name in m.categories],
    }


# Advice -------------------------------------------------------------------------------


def _forward(curve: Curve, day: int) -> dict[str, Any] | None:
    """How a ratio curve moves from `day` on: values relative to the value on `day`."""
    now = _at(curve, day)
    if now is None or now <= 0:
        return None
    future = curve[day + 1 :]
    peak_day, peak_value = peak(curve, day + 1)
    low = [(d, v) for d, v in enumerate(curve) if d > day and v is not None]
    low_day, low_value = min(low, key=lambda pair: pair[1]) if low else (None, None)
    ahead14 = _at(curve, day + 14)
    ahead30 = _at(curve, day + 30)
    end = end_value(curve) if any(v is not None for v in future) else None
    return {
        "in14Days": _round(ahead14 / now) if ahead14 is not None else None,
        "in30Days": _round(ahead30 / now) if ahead30 is not None else None,
        "atEnd": _round(end / now) if end is not None else None,
        "futurePeakDay": peak_day,
        "futurePeak": _round(peak_value / now) if peak_value is not None else None,
        "cheapestDay": low_day,
        "cheapest": _round(low_value / now) if low_value is not None else None,
    }


def verdict(forward: dict[str, Any]) -> tuple[str, float]:
    """sell, hold, dip (falls soon, recovers later) or neutral, with a strength used for ordering.

    sell: down to 0.75x within 14 days (or 0.9x with an end below 0.7x) and not back above 0.9x
    by the end. hold: 1.5x or more at the end, with a future peak of at least 1.5x. dip: down to
    0.75x within 14 days but back to 0.9x or more by the end.
    """
    in14, end, top = forward["in14Days"], forward["atEnd"], forward["futurePeak"]
    if end is not None and end >= 1.5 and top is not None and top >= 1.5:
        return "hold", end
    if in14 is None:
        return "neutral", 0.0
    if in14 <= 0.75 or (in14 <= 0.9 and end is not None and end <= 0.7):
        if end is None or end <= 0.9:
            return "sell", 1 - max(in14, end if end is not None else in14)
        return "dip", 1 - in14
    return "neutral", 0.0


def liquid(item: dict[str, Any], day: int) -> bool:
    """Traded enough to act on: a median daily volume of 1 Divine or more, or worth 20 Divine or more."""
    value = _at(item["absDivine"], day)
    return (item["volume"] or 0) >= 1 or (value is not None and value >= 20)


def _evidence(m: Model, item: dict[str, Any], day: int) -> dict[str, Any]:
    divine = _forward(item["divine"], day) or {}
    exalted = _forward(item["exalted"], day) or {}
    then = _at(item["absDivine"], day)
    then_ex = _at(item["absExalted"], day)
    return {
        "class": item["class"],
        "inDivine": divine,
        "inExalted": {key: exalted.get(key) for key in ("in14Days", "atEnd", "futurePeakDay")},
        "referenceValue": {"leagueDay": day, "divine": _round(then), "exalted": _round(then_ex)},
        "leaguesUsed": item["leagues"],
    }


def _line(m: Model, item: dict[str, Any], day: int, action: str) -> dict[str, Any]:
    evidence = _evidence(m, item, day)
    forward = evidence["inDivine"]
    if action == "sell":
        reason = (
            f"Expected to fall: {_pct(forward['in14Days'])} of today's value in 14 days and "
            f"{_pct(forward['atEnd'])} at the league's end (in Divine terms)."
        )
    elif action == "hold":
        reason = (
            f"Expected to rise: {_pct(forward['atEnd'])} of today's value at the end, peaking around "
            f"day {forward['futurePeakDay']} ({_pct(forward['futurePeak'])})."
        )
    elif action == "dip":
        reason = (
            f"Expected to dip ({_pct(forward['in14Days'])} of today's value in 14 days, lowest around day "
            f"{forward['cheapestDay']}) and recover ({_pct(forward['atEnd'])} at the end): use it now or keep it; "
            "do not sell it cheap during the dip."
        )
    else:
        reason = "No strong trend from here."
    confidence_level = item["confidence"]
    if not liquid(item, day):
        reason += " Thin market: little volume, so prices jump."
    return {"item": item["name"], "category": item["category"], "action": action, "why": reason, "confidence": confidence_level, "evidence": evidence}


def _pct(ratio: float | None) -> str:
    return "unknown" if ratio is None else f"{ratio * 100:.0f}%"


def _convert(m: Model, day: int) -> list[dict[str, Any]]:
    rate = m.items.get("Divine Orb")
    if not rate:
        return []
    forward = _forward(rate["absExalted"], day)
    if not forward:
        return []
    now = _at(rate["absExalted"], day)
    later = {
        "exaltedPerDivineNow": _round(now, 1),
        "in14Days": _round(_at(rate["absExalted"], day + 14), 1),
        "in30Days": _round(_at(rate["absExalted"], day + 30), 1),
        "atEnd": _round(end_value(rate["absExalted"]), 1),
        "ratios": forward,
    }
    in14, end = forward["in14Days"], forward["atEnd"]
    advice = []
    if (in14 is not None and in14 >= 1.1) or (end is not None and end >= 1.3):
        advice.append({
            "action": "convert",
            "what": "Exalted Orbs to Divine Orbs",
            "why": (
                f"The Divine Orb kept gaining against Exalted Orbs: {_pct(in14)} of today's rate in 14 days and "
                f"{_pct(end)} at the end. Keep only the Exalted Orbs you will spend soon; store wealth in Divine Orbs."
            ),
            "confidence": confidence(len(m.leagues)),
            "evidence": later,
        })
    elif end is not None and end <= 0.9:
        advice.append({
            "action": "convert",
            "what": "Divine Orbs to Exalted Orbs only if you need them",
            "why": f"The Divine Orb lost ground against Exalted Orbs from this day ({_pct(end)} at the end).",
            "confidence": confidence(len(m.leagues)),
            "evidence": later,
        })
    else:
        advice.append({
            "action": "none",
            "what": "Divine-to-Exalted rate",
            "why": "The rate was roughly flat from this day on; no conversion needed.",
            "confidence": confidence(len(m.leagues)),
            "evidence": later,
        })
    return advice


def _crafting(m: Model, day: int, categories: list[str] | None) -> list[dict[str, Any]]:
    groups = []
    for label, test in CRAFTING_GROUPS:
        members = [
            item for item in m.items.values()
            if test(item["name"], item["category"]) and (not categories or item["category"] in categories)
        ]
        forwards = [f for f in (_forward(item["divine"], day) for item in members) if f]
        if not forwards:
            continue
        summary = {
            key: _round(_median(f[key] for f in forwards))
            for key in ("in14Days", "in30Days", "atEnd", "futurePeak", "cheapest")
        }
        summary["cheapestDay"] = _median(f["cheapestDay"] for f in forwards)
        summary["itemsCompared"] = len(forwards)
        in14, end = summary["in14Days"], summary["atEnd"]
        if in14 is not None and in14 <= 0.8 and end is not None and end >= 1.0:
            action = "use-now-buy-the-dip"
            why = (
                f"Typical {label} dip from here ({_pct(in14)} in 14 days, cheapest around day "
                f"{summary['cheapestDay']:.0f}) and recover later ({_pct(end)} at the end). Use them now if a craft "
                "is ready; do not dump spares during the dip; buy for later crafts near the low."
            )
        elif in14 is not None and in14 <= 0.8:
            action = "use-or-sell-now"
            why = (
                f"Typical {label} lose value fast from here ({_pct(in14)} in 14 days, {_pct(end)} at the end). "
                "Use the ones you have on crafts now or sell the surplus while they are worth most; "
                f"if a craft can wait, buy them later (cheapest around day {summary['cheapestDay']:.0f})."
            )
        elif end is not None and end >= 1.3:
            action = "hold"
            why = (
                f"Typical {label} rise from here ({_pct(end)} at the end): keep spares and spend them only on "
                "crafts that are worth it; buy what you need now rather than later."
            )
        elif end is not None and end <= 0.8:
            action = "sell-surplus"
            why = f"Typical {label} drift down ({_pct(end)} at the end): sell what you will not use within a few weeks."
        else:
            action = "use-as-needed"
            why = f"Typical {label} hold their value from here ({_pct(end)} at the end): use them as crafts need them."
        groups.append({"group": label, "action": action, "why": why, "confidence": confidence(len(m.leagues)), "evidence": summary})
    return groups


def _holding(m: Model, name: str, count: float, day: int) -> dict[str, Any]:
    try:
        item = m.find(name)
    except KeyError as exc:
        return {"item": name, "count": count, "action": "unknown", "why": exc.args[0]}
    current = None
    if m.current is not None:
        current = m.current.value_on(item["name"], day) or m.current.latest(item["name"])
    unit = current or {"divine": _round(_at(item["absDivine"], day)), "exalted": _round(_at(item["absExalted"], day))}
    forward = _forward(item["divine"], day)
    if item["name"] == "Divine Orb":
        action, why = "hold", "Divine Orbs are the store of value; keep wealth in them."
    elif item["name"] == "Exalted Orb":
        convert = _convert(m, day)
        action = "convert" if convert and convert[0]["action"] == "convert" and "Exalted Orbs to Divine" in convert[0]["what"] else "keep"
        why = convert[0]["why"] if convert else "No rate history."
    elif forward is None:
        action, why = "unknown", f"No archived value for league day {day}."
    else:
        raw, _ = verdict(forward)
        action = {"neutral": "use-or-keep", "dip": "keep-through-dip"}.get(raw, raw)
        why = _line(m, item, day, raw)["why"]
    total_div = unit["divine"] * count if unit.get("divine") is not None else None
    total_ex = unit["exalted"] * count if unit.get("exalted") is not None else None
    result = {
        "item": item["name"],
        "count": count,
        "action": action,
        "why": why,
        "confidence": item["confidence"],
        "unitValue": unit,
        "totalValue": {"divine": _round(total_div), "exalted": _round(total_ex)},
    }
    if forward:
        result["expectedInDivine"] = {
            "in14Days": _round(total_div * forward["in14Days"]) if total_div is not None and forward["in14Days"] else None,
            "atEnd": _round(total_div * forward["atEnd"]) if total_div is not None and forward["atEnd"] else None,
        }
        result["evidence"] = _evidence(m, item, day)
    return result


def caveats(m: Model, today: date | None = None) -> list[str]:
    notes = [m.reference()["note"]]
    if all(league.start < PATCH_1_0 for league in m.leagues):
        notes.append(
            "Patch 1.0 (2026-12-11) starts the first free-to-play league and is expected to bring many more "
            "players. Farmable items (essences, catalysts, basic currency, omens) will likely lose value faster "
            "than in the archived league, and chase items may rise faster; treat the day numbers as optimistic "
            "for selling and conservative for holding."
        )
    notes.append("Values are poe.ninja exchange medians smoothed over three days; thin markets move unpredictably.")
    return notes


def advise(
    league_day: int | None = None,
    holdings: dict[str, float] | None = None,
    categories: list[str] | None = None,
    today: date | None = None,
    limit: int = LIST_LIMIT,
) -> dict[str, Any]:
    """What to sell now, convert, hold and do with crafting materials on a given league day."""
    m = model()
    _require(m)
    day = league_day if league_day is not None else m.current_day(today)
    if day is None or day < 0:
        raise ValueError("league_day must be 0 or more (day 0 is launch day).")
    longest = max(league.length for league in m.leagues)
    result: dict[str, Any] = {
        "leagueDay": day,
        "currentLeague": m.current.league if m.current else None,
        "reference": m.reference(),
        "caveats": caveats(m, today),
    }
    if day >= longest - 1:
        result["note"] = f"Day {day} is beyond the {longest} days the archive covers; there is no trend to forecast from."
        result["holdings"] = [_holding(m, name, count, min(day, longest - 1)) for name, count in (holdings or {}).items()]
        return result
    sell, hold, thin = [], [], 0
    for item in m.items.values():
        if item["name"] in ("Divine Orb", "Exalted Orb"):
            continue
        if categories and item["category"] not in categories:
            continue
        value_ex = _at(item["absExalted"], day)
        if value_ex is None or value_ex < MIN_EXALTED:
            continue
        forward = _forward(item["divine"], day)
        if not forward:
            continue
        action, strength = verdict(forward)
        is_liquid = liquid(item, day)
        thin += 0 if is_liquid or action not in ("sell", "hold") else 1
        if action == "sell":
            sell.append((is_liquid, strength, item))
        elif action == "hold":
            hold.append((is_liquid, strength, item))
    # Items traded enough to act on come first, then the largest expected move.
    sell.sort(key=lambda entry: (not entry[0], -entry[1]))
    hold.sort(key=lambda entry: (not entry[0], -entry[1]))
    result["convert"] = _convert(m, day)
    result["sellNow"] = [_line(m, item, day, "sell") for _, _, item in sell[:limit]]
    result["hold"] = [_line(m, item, day, "hold") for _, _, item in hold[:limit]]
    result["counts"] = {
        "sell": len(sell),
        "hold": len(hold),
        "thinMarket": thin,
        "listedUpTo": limit,
        "minimumValueExalted": MIN_EXALTED,
    }
    result["crafting"] = _crafting(m, day, categories)
    if holdings:
        result["holdings"] = [_holding(m, name, count, day) for name, count in holdings.items()]
        totals = [h["totalValue"]["divine"] for h in result["holdings"] if h.get("totalValue", {}).get("divine") is not None]
        result["holdingsValueDivine"] = _round(sum(totals))
    return result


# Portfolio ----------------------------------------------------------------------------


def _unit(m: Model, item: dict[str, Any], day: int) -> tuple[float | None, float | None, str]:
    """One unit's value in Divine and Exalted Orbs: the current league's price when known."""
    if m.current is not None:
        current = m.current.value_on(item["name"], day) or m.current.latest(item["name"])
        if current and current.get("divine"):
            return current["divine"], current.get("exalted"), f"{m.current.league}, day {current['leagueDay']}"
    return _at(item["absDivine"], day), _at(item["absExalted"], day), "archived league, same day"


def _ratio(item: dict[str, Any], day: int, horizon: int) -> float | None:
    """Divine value after the horizon over the value on the day, in the archived leagues."""
    now, later = _at(item["absDivine"], day), _at(item["absDivine"], day + horizon)
    return later / now if now and later is not None else None


def _goods(m: Model, day: int, horizon: int, categories: list[str] | None) -> list[tuple[float, dict[str, Any]]]:
    """Goods traded enough to hold that gained at least PORTFOLIO_EDGE over the horizon, best first."""
    found = []
    wanted = {category.lower() for category in categories or ()}
    for item in m.items.values():
        if item["name"] in ("Divine Orb", "Exalted Orb"):
            continue
        if wanted and item["category"].lower() not in wanted:
            continue
        if (_at(item["absExalted"], day) or 0) < MIN_EXALTED or not liquid(item, day):
            continue
        ratio = _ratio(item, day, horizon)
        if ratio is not None and ratio >= PORTFOLIO_EDGE:
            found.append((ratio, item))
    found.sort(key=lambda pair: -pair[0])
    return found


def _dips(m: Model, day: int, limit: int) -> list[dict[str, Any]]:
    """Goods that fell to DIP_DEPTH or less within 14 days and were back by the league's end."""
    out = []
    for item in m.items.values():
        now = _at(item["absDivine"], day)
        if item["name"] in ("Divine Orb", "Exalted Orb") or not now or not liquid(item, day):
            continue
        if (_at(item["absExalted"], day) or 0) < MIN_EXALTED:
            continue
        window = [(d, v) for d in range(day + 1, day + 15) if (v := _at(item["absDivine"], d)) is not None]
        if not window:
            continue
        low_day, low = min(window, key=lambda pair: pair[1])
        end = end_value(item["absDivine"])
        if low / now > DIP_DEPTH or end is None or end < now:
            continue
        out.append({
            "item": item["name"],
            "category": item["category"],
            "cheapestDay": low_day,
            "cheapest": _round(low / now),
            "atEnd": _round(end / now),
            "why": (
                f"Fell to {_pct(low / now)} of today's Divine value around day {low_day}, then reached "
                f"{_pct(end / now)} by the league's end: buy near day {low_day}, not now."
            ),
            "confidence": item["confidence"],
        })
    out.sort(key=lambda line: line["cheapest"])
    return out[:limit]


def portfolio(
    league_day: int | None = None,
    holdings: dict[str, float] | None = None,
    spend_exalted: float = 0.0,
    horizon_days: int = PORTFOLIO_HORIZON,
    categories: list[str] | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """How to split wealth on a league day: Exalted Orbs to spend, Divine Orbs and rising goods.

    Goods are those that gained at least PORTFOLIO_EDGE against the Divine Orb over the horizon in
    the archived leagues and traded enough to sell again. Each gets a share of the wealth left after
    the Exalted Orbs kept for spending, in proportion to its gain, at most PORTFOLIO_ITEM_SHARE each
    and PORTFOLIO_TOTAL_SHARE in all; the rest stays in Divine Orbs. With holdings ({item: count}),
    the shares become counts and the trades that reach them.
    """
    m = model()
    _require(m)
    day = league_day if league_day is not None else m.current_day(today)
    if day is None or day < 0:
        raise ValueError("league_day must be 0 or more (day 0 is launch day).")
    if horizon_days < 1:
        raise ValueError("horizon_days must be 1 or more.")
    if spend_exalted < 0:
        raise ValueError("spend_exalted must be 0 or more.")
    longest = max(league.length for league in m.leagues)
    notes = caveats(m, today)
    if day <= THIN_EARLY_DAYS:
        notes.append(f"Archive days 0 to {THIN_EARLY_DAYS} rest on few trades, so gains measured from them are rough.")
    result: dict[str, Any] = {"leagueDay": day, "horizonDays": horizon_days, "reference": m.reference(), "caveats": notes}
    if day + horizon_days >= longest:
        result["note"] = f"Day {day} plus {horizon_days} is beyond the {longest} days the archive covers."
        return result

    rate = m.items.get("Divine Orb")
    rate_now = _at(rate["absExalted"], day) if rate else None
    rate_later = _at(rate["absExalted"], day + horizon_days) if rate else None
    exalted_ratio = rate_now / rate_later if rate_now and rate_later else None

    wealth, values, unknown = None, {}, []
    if holdings:
        wealth = 0.0
        for name, count in holdings.items():
            if name == "Divine Orb":
                values[name] = (count, 1.0, None)
                wealth += count
                continue
            try:
                item = m.find(name)
            except KeyError as exc:
                unknown.append({"item": name, "count": count, "why": exc.args[0]})
                continue
            unit, _, _ = _unit(m, item, day)
            if not unit:
                unknown.append({"item": name, "count": count, "why": f"No value for league day {day}."})
                continue
            values[item["name"]] = (count, unit, item)
            wealth += count * unit

    exalted_item = m.items.get("Exalted Orb")
    exalted_unit = _unit(m, exalted_item, day)[0] if exalted_item else (1 / rate_now if rate_now else None)
    keep_ex = spend_exalted * SPEND_BUFFER
    keep_div = keep_ex * exalted_unit if exalted_unit else 0.0
    # Held goods that keep their value stay as they are; only the rest of the wealth is moved.
    keepers = {
        name: count for name, (count, _, item) in values.items()
        if item is not None and name != "Exalted Orb" and (_ratio(item, day, horizon_days) or 0) >= PORTFOLIO_SELL_BELOW
    }
    kept_value = sum(count * values[name][1] for name, count in keepers.items())
    if wealth is not None:
        keep_div = min(keep_div, wealth - kept_value)
    spare = None if wealth is None else wealth - kept_value - keep_div

    goods, skipped = [], []
    for ratio, item in _goods(m, day, horizon_days, categories):
        if len(goods) >= PORTFOLIO_POSITIONS:
            break
        unit, unit_ex, priced = _unit(m, item, day)
        if spare is not None:
            room = min(PORTFOLIO_ITEM_SHARE * spare, PORTFOLIO_VOLUME_SHARE * (item["volume"] or 0))
            if not unit or room < unit:
                if len(skipped) < PORTFOLIO_POSITIONS:
                    skipped.append({"item": item["name"], "gainOverHorizon": _round(ratio),
                                    "why": f"One unit costs {_round(unit)} Divine, more than the {_round(room)} it may take."})
                continue
        goods.append((ratio, item, unit, unit_ex, priced))
    gains = sum(ratio - 1 for ratio, *_ in goods)
    targets, placed = [], 0.0
    for ratio, item, unit, unit_ex, priced in goods:
        share = min(PORTFOLIO_ITEM_SHARE, PORTFOLIO_TOTAL_SHARE * (ratio - 1) / gains)
        line: dict[str, Any] = {
            "item": item["name"],
            "category": item["category"],
            "share": _round(share),
            "gainOverHorizon": _round(ratio),
            "why": (
                f"Reached {_pct(ratio)} of its Divine value {horizon_days} days after day {day} in the archived "
                f"league{'s' if item['leagues'] != 1 else ''}."
            ),
            "confidence": item["confidence"],
            "unitValue": {"divine": _round(unit), "exalted": _round(unit_ex), "from": priced},
            "medianVolumeDivinePerDay": _round(item["volume"]),
        }
        if spare is not None and unit:
            value = share * spare
            depth = PORTFOLIO_VOLUME_SHARE * (item["volume"] or 0)
            if item["volume"] and value > depth:
                value = depth
                line["limitedBy"] = "market depth: at most a quarter of a day's traded value"
            if value < unit:
                skipped.append({"item": item["name"], "why": f"One unit costs {_round(unit)} Divine, more than its share ({_round(value)})."})
                continue
            units = int(value // unit)
            line["share"] = _round(units * unit / wealth) if wealth else line["share"]
            line["units"] = units
            line["value"] = {"divine": _round(units * unit)}
            placed += units * unit
        else:
            placed += share
        targets.append(line)

    exalted_line: dict[str, Any] = {
        "keep": _round(keep_ex),
        "why": (
            f"Keep only what the next {horizon_days} days of crafting and buying need (plan x{SPEND_BUFFER}). "
            + (f"An Exalted Orb was worth {_pct(exalted_ratio)} of its Divine value {horizon_days} days later."
               if exalted_ratio is not None else "")
        ),
        "valueOverHorizon": _round(exalted_ratio),
    }
    if wealth is not None:
        divine_value = max(0.0, (spare or 0.0) - placed)
        exalted_line["share"] = _round(keep_div / wealth) if wealth else None
        result["wealth"] = {"divine": _round(wealth), "exalted": _round(wealth * rate_now) if rate_now else None}
        result["divineOrbs"] = {"keep": _round(divine_value), "share": _round(divine_value / wealth) if wealth else None}
        result["trades"] = _trades(values, keepers, targets, keep_ex, exalted_unit, divine_value, day, horizon_days)
        if unknown:
            result["notValued"] = unknown
    else:
        result["divineOrbs"] = {"share": _round(1 - placed), "of": "the wealth left after the Exalted Orbs kept for spending"}
    result["exaltedOrbs"] = exalted_line
    result["goods"] = targets
    if skipped:
        result["skipped"] = skipped
    result["buyLater"] = _dips(m, day, PORTFOLIO_POSITIONS)
    return result


def _trades(
    values: dict[str, tuple[float, float, dict[str, Any] | None]],
    keepers: dict[str, float],
    targets: list[dict[str, Any]],
    keep_ex: float,
    exalted_unit: float | None,
    divine_value: float,
    day: int,
    horizon: int,
) -> list[dict[str, Any]]:
    """Count changes from the holdings to the targets; held goods that keep their value stay."""
    wanted: dict[str, float] = {
        line["item"]: line["units"] + keepers.get(line["item"], 0) for line in targets if "units" in line
    }
    wanted["Exalted Orb"] = keep_ex
    wanted["Divine Orb"] = divine_value
    trades = []
    for name, (count, unit, item) in values.items():
        if name in wanted:
            continue
        ratio = _ratio(item, day, horizon) if item else None
        if name in keepers:
            wanted[name] = count
            trades.append({"item": name, "have": count, "target": count, "change": 0,
                           "why": f"Held its value ({_pct(ratio)} over {horizon} days): keep it or use it."})
            continue
        why = (f"Fell to {_pct(ratio)} of its Divine value over {horizon} days: sell it." if ratio is not None
               else "No trend to judge it by: sell it unless a craft needs it.")
        trades.append({"item": name, "have": count, "target": 0, "change": -count, "changeDivine": _round(-count * unit), "why": why})
    for name, target in wanted.items():
        if name in values and any(trade["item"] == name for trade in trades):
            continue
        have = values.get(name, (0.0, None, None))[0]
        unit = 1.0 if name == "Divine Orb" else exalted_unit if name == "Exalted Orb" else values.get(name, (0, None, None))[1]
        if unit is None:
            line = next((t for t in targets if t["item"] == name), None)
            unit = line["unitValue"]["divine"] if line else None
        if name == "Divine Orb":
            target = round(target, 1)
        change = target - have
        if abs(change) < 1e-9:
            continue
        trades.append({"item": name, "have": have, "target": _round(target), "change": _round(change),
                       "changeDivine": _round(change * unit) if unit is not None else None})
    trades.sort(key=lambda trade: trade.get("changeDivine") or 0)
    return trades
