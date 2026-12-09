"""An hourly archive of poe.ninja exchange prices, and the "economy pulse" built on it.

poe.ninja recomputes its PoE2 exchange overviews about once an hour, but its details endpoint
only keeps one point per day, and economy_history.py archives daily points. This module keeps
every hourly overview in a SQLite file, <poe2-agent home>/economy/hourly.db, so short-term moves
(the last 24 hours) can be shown and studied later. The store keeps the current league only: when
a scheduled snapshot of the default league succeeds, rows of every other league are deleted
(prune_other_leagues), so the file stays the size of one league. A snapshot of a league named
explicitly (`poe2 economy snapshots run --league X`) prunes nothing. Between challenge leagues,
when poe.ninja indexes none, scheduled snapshots store Standard and prune nothing, so the ended
league's rows stay until the next challenge league is priced.

Tables:

- prices: one compact row per item per stored snapshot: fetched_at (epoch seconds), ninja_updated_at
  (when poe.ninja's CDN built the response, from its Date and Age headers; null when unknown),
  league, category, item_id, name, value_exalted, divine_rate (Exalted Orbs per Divine Orb at that
  fetch), volume (poe.ninja's volumePrimaryValue, traded volume in Divine Orbs) and resolution:
  'hourly' for overview snapshots, 'daily' for points imported from the daily archive. The Divine
  Orb gets a row of its own in Currency, worth the rate.
- checks: one row per category per successful request: when it was asked, whether the data had
  changed, its digest and ETag. A category whose data has not changed since the last stored
  snapshot is not stored again; its check row says the old values still held at that time.

Categories (poe.ninja's PoE2 exchange "type" values, economy.ARCHIVE_TYPES, all checked against
the live site in November 2026): Currency, Fragments, Runes, Essences, Ritual (the omens, plus a
few Ritual items such as Sacred Bloom), SoulCores, Idols, Abyss (desecration bones and the
Abyssal Gazes), Delirium, Breach, Expedition, UncutGems and LineageSupportGems.

Politeness: one request per category per hour (13 an hour), one at a time with a pause between
them, conditional on the ETag of the last response, sent with economy.USER_AGENT. A 429 or a
Retry-After stops the round and the scheduler waits at least that long.
"""

from __future__ import annotations

import contextlib
import csv
import email.utils
import hashlib
import json
import logging
import math
import random
import re
import sqlite3
import threading
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from . import economy, economy_history

logger = logging.getLogger(__name__)

HOURLY = "hourly"
DAILY = "daily"
RESOLUTIONS = (HOURLY, DAILY)
REQUEST_DELAY = 1.0  # seconds between two category requests in one snapshot

# Scheduling. poe.ninja's overviews change about once an hour; a snapshot runs a few minutes after
# the hour (UPDATE_OFFSET plus up to JITTER of random delay, so clients do not arrive together).
HOUR = 3600
UPDATE_OFFSET = 5 * 60
JITTER = 4 * 60
MIN_GAP = 50 * 60  # never two successful snapshots closer than this
STARTUP_DELAY = (30.0, 120.0)  # first snapshot after a start, when the last one is over an hour old
RETRY_BASE = 5 * 60  # after a failure: 5, 10, 20, 40 minutes, then hourly
RETRY_MAX = HOUR
RATE_LIMITED_MIN = 15 * 60  # a 429 without Retry-After waits at least this long

# Pulse.
DIVINE = "Divine Orb"
MIRROR = "Mirror of Kalandra"
FRACTURING = "Fracturing Orb"
# Between challenge leagues poe.ninja indexes no league, but it still prices Standard.
STANDARD = "Standard"
LOCK = "Hinekora's Lock"
OMEN_CATEGORY = "Ritual"
DESECRATION_CATEGORY = "Abyss"
SPARK_POINTS = 24
SPARK_MAX_AGE = 90 * 60  # a sparkline point uses a value at most this old
CURRENT_MAX_AGE = 3 * HOUR  # the current value from an hourly point at most this old...
DAILY_CURRENT_MAX_AGE = 48 * HOUR  # ...else from a daily point at most this old
EARLIER_TOLERANCE = 3 * HOUR  # the 24-hour-ago value from an hourly point within this...
DAILY_EARLIER_TOLERANCE = 36 * HOUR  # ...else from a daily point within this
WEEK_POINTS = 42  # the 7-day chart a tapped pulse row opens: one point every WEEK_STEP
WEEK_STEP = 4 * HOUR
WEEK_MAX_AGE = 5 * HOUR  # a week point uses an hourly value at most this old...
WEEK_DAILY_MAX_AGE = 36 * HOUR  # ...else a daily one at most this old
LOOKBACK = 8 * 24 * HOUR  # rows read for a pulse: the week chart plus a day for carried-forward values
NO_DATA = "no data"

SCHEMA = """
CREATE TABLE IF NOT EXISTS prices (
    fetched_at INTEGER NOT NULL,
    ninja_updated_at INTEGER,
    league TEXT NOT NULL,
    category TEXT NOT NULL,
    item_id TEXT NOT NULL,
    name TEXT NOT NULL,
    value_exalted REAL,
    divine_rate REAL,
    volume REAL,
    resolution TEXT NOT NULL CHECK (resolution IN ('hourly', 'daily'))
);
CREATE UNIQUE INDEX IF NOT EXISTS prices_by_name ON prices (league, name, fetched_at, resolution);
CREATE INDEX IF NOT EXISTS prices_by_category ON prices (league, category, fetched_at);
CREATE TABLE IF NOT EXISTS checks (
    league TEXT NOT NULL,
    category TEXT NOT NULL,
    checked_at INTEGER NOT NULL,
    changed INTEGER NOT NULL,
    rows INTEGER NOT NULL,
    digest TEXT,
    etag TEXT,
    ninja_updated_at INTEGER,
    PRIMARY KEY (league, category, checked_at)
);
"""


# Store ---------------------------------------------------------------------------


def db_path() -> Path:
    return economy_history.economy_dir() / "hourly.db"


@contextlib.contextmanager
def _connect(create: bool = True) -> Iterator[sqlite3.Connection | None]:
    """A connection to the store (None when it does not exist and create is False).

    Each call opens its own connection, so the companion's scheduler thread and its request
    handlers never share one.
    """
    path = db_path()
    if not create and not path.exists():
        yield None
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=30)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.executescript(SCHEMA)
        yield connection
    finally:
        connection.close()


def recent_good_prices(league: str, hours: int, min_volume: float, *, now: float | None = None,
                       stash: bool = False) -> dict[str, dict]:
    """Median liquid observations within the window, using each row's own Divine exchange rate."""
    end = time.time() if now is None else now
    path = db_path()
    if not path.is_file():
        return {}
    with contextlib.closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            """SELECT name, category, item_id, value_exalted, divine_rate FROM prices
               WHERE league = ? AND resolution = 'hourly' AND fetched_at BETWEEN ? AND ?
                 AND value_exalted > 0 AND divine_rate > 0
                 AND (CASE WHEN category LIKE 'Stash:%' THEN volume
                           ELSE volume * divine_rate / value_exalted END) >= ?
                 AND (category LIKE 'Stash:%') = ?
               ORDER BY fetched_at DESC""",
            (league, end - hours * HOUR, end, min_volume, stash),
        ).fetchall()
    readings: dict[str, dict] = {}
    for row in rows:
        item = readings.setdefault(row["name"], {"category": row["category"], "exalted": [], "divine": [],
                                                **({"base": row["item_id"]} if stash else {})})
        item["exalted"].append(row["value_exalted"])
        item["divine"].append(row["value_exalted"] / row["divine_rate"])
    return {
        name: {**item, "name": name, "exalted": median(item["exalted"]), "divine": median(item["divine"])}
        for name, item in readings.items()
    }


def record_stash_prices(league: str, items: dict, divine_rate: float | None) -> None:
    """Record stash listings separately from exchange volume in the hourly store."""
    if not items or not divine_rate:
        return
    rows = [
        (int(item["fetched_at"]), league, "Stash:" + item["category"], item["base"],
         item["name"], item["exalted"], divine_rate, item.get("listingCount"))
        for item in items.values() if item.get("fetched_at") is not None and "exalted" in item
    ]
    if not rows:
        return
    with _connect() as connection:
        connection.executemany(
            """INSERT OR IGNORE INTO prices (fetched_at, league, category, item_id, name,
               value_exalted, divine_rate, volume, resolution) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'hourly')""", rows)
        connection.commit()


def _utc(seconds: float | None) -> str | None:
    return economy.utc_stamp(seconds) if seconds is not None else None


def status() -> dict[str, Any]:
    """Rows, first and last fetch, file size and growth of the hourly store."""
    path = db_path()
    result: dict[str, Any] = {"file": str(path), "exists": path.exists(), "rows": 0}
    with _connect(create=False) as connection:
        if connection is None:
            return result
        counts = {row["resolution"]: row["n"] for row in connection.execute("SELECT resolution, COUNT(*) AS n FROM prices GROUP BY resolution")}
        checks = connection.execute(
            "SELECT MIN(checked_at) AS first, MAX(checked_at) AS last, COUNT(DISTINCT checked_at) AS rounds FROM checks"
        ).fetchone()
        changed = connection.execute("SELECT MAX(checked_at) AS last FROM checks WHERE changed = 1").fetchone()
        daily = connection.execute("SELECT MIN(fetched_at) AS first, MAX(fetched_at) AS last FROM prices WHERE resolution = 'daily'").fetchone()
        leagues = [
            {"league": row["league"], "rows": row["n"], "items": row["items"]}
            for row in connection.execute("SELECT league, COUNT(*) AS n, COUNT(DISTINCT name) AS items FROM prices GROUP BY league ORDER BY MIN(fetched_at)")
        ]
    size = sum(candidate.stat().st_size for candidate in (path, path.with_name(path.name + "-wal")) if candidate.exists())
    first, last = checks["first"], checks["last"]
    span_days = (last - first) / 86400 if first is not None and last is not None and last > first else None
    result.update({
        "rows": sum(counts.values()),
        "hourlyRows": counts.get(HOURLY, 0),
        "dailyRows": counts.get(DAILY, 0),
        "leagues": leagues,
        "firstFetch": _utc(first),
        "lastFetch": _utc(last),
        "lastChange": _utc(changed["last"]),
        "fetchRounds": checks["rounds"],
        "dailyFrom": _utc(daily["first"]),
        "dailyTo": _utc(daily["last"]),
        "bytes": size,
        # Growth since the first hourly fetch; it includes any imported daily rows, so it is high
        # at first and settles once hourly data dominates.
        "bytesPerDay": round(size / span_days) if span_days and span_days >= 1 / 24 else None,
    })
    return result


# Snapshots ------------------------------------------------------------------------


def _origin_time(headers: dict[str, str]) -> int | None:
    """When poe.ninja built the response: Last-Modified if sent, else the CDN's Date minus its Age."""
    try:
        if headers.get("last-modified"):
            return int(email.utils.parsedate_to_datetime(headers["last-modified"]).timestamp())
        if headers.get("date"):
            stamp = email.utils.parsedate_to_datetime(headers["date"]).timestamp()
            return int(stamp - float(headers.get("age") or 0))
    except (TypeError, ValueError, IndexError):
        return None
    return None


def overview_rows(data: dict[str, Any], category: str) -> tuple[list[dict[str, Any]], float | None]:
    """An overview response as price rows ({item_id, name, value_exalted, volume}) and its Divine rate.

    Values in the response are in Divine Orbs; they are stored in Exalted Orbs at the response's own
    rate. The Currency category also gets a Divine Orb row worth the rate.
    """
    rate = ((data.get("core") or {}).get("rates") or {}).get("exalted")
    rate = float(rate) if rate else None
    names = {item.get("id"): item.get("name") for item in data.get("items", [])}
    rows: list[dict[str, Any]] = []
    for line in data.get("lines", []):
        name = names.get(line.get("id"))
        value = line.get("primaryValue")
        if not name or value is None:
            continue
        rows.append({
            "item_id": str(line["id"]),
            "name": name,
            "value_exalted": float(value) * rate if rate else None,
            "volume": line.get("volumePrimaryValue"),
        })
    if category == "Currency" and rate and not any(row["name"] == DIVINE for row in rows):
        rows.append({"item_id": "divine", "name": DIVINE, "value_exalted": rate, "volume": None})
    return rows, rate


def digest(rows: list[dict[str, Any]], rate: float | None) -> str:
    """A digest of what would be stored, so an unchanged response is recognised."""
    content = [rate, sorted((row["item_id"], row["value_exalted"], row["volume"]) for row in rows)]
    return hashlib.sha256(json.dumps(content, separators=(",", ":"), default=str).encode()).hexdigest()


def _last_check(connection: sqlite3.Connection, league: str, category: str) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT digest, etag FROM checks WHERE league = ? AND category = ? ORDER BY checked_at DESC LIMIT 1",
        (league, category),
    ).fetchone()


def _record_check(connection: sqlite3.Connection, league: str, category: str, at: int, changed: bool, rows: int,
                  digest_value: str | None, etag: str | None, updated: int | None) -> None:
    connection.execute(
        "INSERT OR REPLACE INTO checks (league, category, checked_at, changed, rows, digest, etag, ninja_updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (league, category, at, int(changed), rows, digest_value, etag, updated),
    )


def snapshot_once(
    league: str | None = None,
    now: float | None = None,
    *,
    categories: Iterable[str] | None = None,
    fetch: Callable[[str, str, str | None], tuple[dict[str, Any] | None, dict[str, str]]] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    delay: float = REQUEST_DELAY,
) -> dict[str, Any]:
    """Fetch every category's overview for the league once and store what changed.

    Every request goes to poe.ninja (the hour-long file cache is bypassed with
    economy.overview_fresh, which still refreshes that cache for other callers) and is
    conditional on the category's last ETag. A category is stored only when its content digest
    differs from the last stored snapshot; otherwise only a check row is written. Requests run one
    at a time, `delay` seconds apart. A rate limit (429 or Retry-After) stops the round: what was
    stored is kept and the FetchError is raised so the caller backs off. When every request fails
    the last FetchError is raised too; otherwise failures are listed under "errors".
    """
    now = time.time() if now is None else now
    at = int(now)
    automatic = league is None
    between_leagues = False
    if league is None:
        try:
            league = economy.default_league()
        except RuntimeError:
            # No challenge league runs: keep the pulse alive with Standard, and keep the ended
            # league's rows until the next challenge league replaces them.
            league, between_leagues = STANDARD, True
    get = fetch or economy.overview_fresh
    kinds = list(categories or economy.ARCHIVE_TYPES)
    changed: list[str] = []
    unchanged: list[str] = []
    errors: list[str] = []
    inserted = 0
    answered = 0
    last_error: economy.FetchError | None = None
    stop: economy.FetchError | None = None
    with _connect() as connection:
        assert connection is not None
        for position, kind in enumerate(kinds):
            if position and delay > 0:
                sleep(delay)
            previous = _last_check(connection, league, kind)
            try:
                data, headers = get(league, kind, previous["etag"] if previous else None)
            except economy.FetchError as exc:
                errors.append(f"{kind}: {exc}")
                last_error = exc
                if exc.status == 429 or exc.retry_after is not None:
                    stop = exc
                    break
                continue
            answered += 1
            updated = _origin_time(headers)
            etag = headers.get("etag") or (previous["etag"] if previous else None)
            with connection:
                if data is None:  # 304 Not Modified
                    _record_check(connection, league, kind, at, False, 0, previous["digest"] if previous else None, etag, updated)
                    unchanged.append(kind)
                    continue
                rows, rate = overview_rows(data, kind)
                content = digest(rows, rate)
                if previous is not None and previous["digest"] == content:
                    _record_check(connection, league, kind, at, False, 0, content, etag, updated)
                    unchanged.append(kind)
                    continue
                before = connection.total_changes
                connection.executemany(
                    "INSERT OR IGNORE INTO prices (fetched_at, ninja_updated_at, league, category, item_id, name, value_exalted, divine_rate, volume, resolution) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'hourly')",
                    [(at, updated, league, kind, row["item_id"], row["name"], row["value_exalted"], rate, row["volume"]) for row in rows],
                )
                stored = connection.total_changes - before
                inserted += stored
                _record_check(connection, league, kind, at, True, stored, content, etag, updated)
                changed.append(kind)
    if stop is not None:
        raise stop
    if not answered and last_error is not None:
        raise last_error
    result = {
        "action": "run",
        "league": league,
        "fetchedAt": _utc(at),
        "inserted": inserted,
        "changed": changed,
        "unchanged": unchanged,
        "errors": errors,
    }
    if automatic and answered and not between_leagues:
        pruned = prune_other_leagues(league)
        if pruned["leagues"]:
            result["pruned"] = pruned
    return result


def prune_other_leagues(keep: str) -> dict[str, Any]:
    """Delete every price and check row of a league other than keep, then compact the file.

    Called after a successful snapshot of the default league, so the store holds the current
    league only. Returns the leagues removed and how many price rows went.
    """
    with _connect(create=False) as connection:
        if connection is None:
            return {"leagues": [], "rows": 0}
        leagues = sorted({row["league"] for row in connection.execute("SELECT DISTINCT league FROM prices UNION SELECT DISTINCT league FROM checks")} - {keep})
        if not leagues:
            return {"leagues": [], "rows": 0}
        marks = ", ".join("?" for _ in leagues)
        with connection:
            removed = connection.execute(f"DELETE FROM prices WHERE league IN ({marks})", leagues).rowcount
            connection.execute(f"DELETE FROM checks WHERE league IN ({marks})", leagues)
        connection.execute("VACUUM")
    logger.info("economy store: removed %d rows of %s, keeping %s", removed, ", ".join(leagues), keep)
    return {"leagues": leagues, "rows": removed}


# Backfill -------------------------------------------------------------------------


def _day_epoch(day: str) -> int:
    return int(datetime.combine(date.fromisoformat(day), datetime.min.time(), tzinfo=timezone.utc).timestamp())


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _rate_on(rates: list[list[Any]], day: str) -> float | None:
    """The day's Divine rate, else the latest earlier one, else the earliest one."""
    earlier = [row[1] for row in rates if row[0] <= day and row[1]]
    if earlier:
        return float(earlier[-1])
    later = [row[1] for row in rates if row[1]]
    return float(later[0]) if later else None


def daily_rows(archive: dict[str, Any]) -> list[tuple[Any, ...]]:
    """Rows (resolution 'daily') from an economy_history archive, dated at midnight UTC."""
    league = archive["league"]
    rates = sorted(archive.get("rates") or [])
    rows: list[tuple[Any, ...]] = []
    for day, rate in rates:
        if rate:
            rows.append((_day_epoch(day), None, league, "Currency", "divine", DIVINE, float(rate), float(rate), None))
    for name, item in archive.get("items", {}).items():
        item_id = item.get("detailsId") or _slug(name)
        for point in item.get("points", []):
            day, divine = point[0], point[1]
            volume = point[2] if len(point) > 2 else None
            rate = _rate_on(rates, day)
            if divine is None or rate is None:
                continue
            rows.append((_day_epoch(day), None, league, item.get("category", "Unknown"), item_id, name, float(divine) * rate, rate, volume))
    return rows


def backfill(league: str | None = None, refresh: bool = False) -> dict[str, Any]:
    """Import the league's daily history into the store as 'daily' rows. Safe to run again.

    The source is economy_history's daily archive (raw *-history.json dumps waiting under
    <home>/economy are merged into it first). With refresh, economy_history.refresh() first asks
    poe.ninja's details endpoint for every item's full daily history (about 400 paced requests,
    cached for 12 hours). A day already stored is updated in place when the archive's value for it
    changed (today's point moves during the day), so repeated runs add nothing new.
    """
    league = league or economy.default_league()
    refreshed = economy_history.refresh(league) if refresh else None
    economy_history.import_pending()
    archive = economy_history.load(league)
    result: dict[str, Any] = {"action": "backfill", "league": league, "rows": 0, "written": 0}
    if refreshed is not None:
        result["refresh"] = {key: refreshed.get(key) for key in ("complete", "requests", "failedRequests", "stopped")}
    if not archive:
        result["note"] = "No daily archive for this league yet; run `poe2 economy archive refresh` or backfill --refresh."
        return result
    rows = daily_rows(archive)
    with _connect() as connection:
        assert connection is not None
        with connection:
            before = connection.total_changes
            connection.executemany(
                "INSERT INTO prices (fetched_at, ninja_updated_at, league, category, item_id, name, value_exalted, divine_rate, volume, resolution) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'daily') "
                "ON CONFLICT (league, name, fetched_at, resolution) DO UPDATE SET "
                "category = excluded.category, item_id = excluded.item_id, value_exalted = excluded.value_exalted, "
                "divine_rate = excluded.divine_rate, volume = excluded.volume "
                "WHERE prices.value_exalted IS NOT excluded.value_exalted OR prices.divine_rate IS NOT excluded.divine_rate "
                "OR prices.volume IS NOT excluded.volume OR prices.category IS NOT excluded.category",
                rows,
            )
            result["written"] = connection.total_changes - before
    result["rows"] = len(rows)
    days = sorted({row[0] for row in rows})
    result["from"], result["to"] = (_utc(days[0]), _utc(days[-1])) if days else (None, None)
    return result


# Export ---------------------------------------------------------------------------

CSV_FIELDS = ("fetched_at_utc", "fetched_at", "league", "category", "name", "item_id", "value_exalted", "value_divine",
              "divine_rate", "volume", "resolution", "ninja_updated_at")


def export_csv(name: str, out: Path | str, category: str | None = None, resolution: str | None = None, league: str | None = None) -> dict[str, Any]:
    """Write one item's stored series to a CSV file, oldest first."""
    if resolution is not None and resolution not in RESOLUTIONS:
        raise ValueError(f"resolution must be one of {', '.join(RESOLUTIONS)}.")
    clauses, parameters = ["name = ?"], [name]
    for column, value in (("category", category), ("resolution", resolution), ("league", league)):
        if value is not None:
            clauses.append(f"{column} = ?")
            parameters.append(value)
    query = f"SELECT * FROM prices WHERE {' AND '.join(clauses)} ORDER BY fetched_at, resolution"
    with _connect(create=False) as connection:
        rows = list(connection.execute(query, parameters)) if connection is not None else []
    path = Path(out)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(CSV_FIELDS)
        for row in rows:
            value, rate = row["value_exalted"], row["divine_rate"]
            writer.writerow([
                _utc(row["fetched_at"]), row["fetched_at"], row["league"], row["category"], row["name"], row["item_id"],
                value, value / rate if value is not None and rate else None, rate, row["volume"], row["resolution"],
                row["ninja_updated_at"],
            ])
    result: dict[str, Any] = {"action": "export", "file": str(path), "name": name, "rows": len(rows)}
    if not rows:
        result["note"] = "No stored prices match; the file has only the header."
    return result


# Scheduler ------------------------------------------------------------------------


def enabled() -> bool:
    """The economy.hourly_snapshots setting (off when the settings cannot be read)."""
    from . import settings

    try:
        return bool(settings.get("economy.hourly_snapshots"))
    except Exception:  # noqa: BLE001 - an unreadable setting must not break the caller
        return False


def last_fetch() -> float | None:
    """When any category was last fetched successfully (from the checks table)."""
    with _connect(create=False) as connection:
        if connection is None:
            return None
        row = connection.execute("SELECT MAX(checked_at) AS last FROM checks").fetchone()
    return row["last"]


class Snapshotter:
    """Runs snapshot_once at most once per poe.ninja update, from a loop the caller owns.

    due(now) says whether a snapshot should run now; tick(now) runs it when due and returns its
    result (None when not due). The first run after a start comes within a couple of minutes when
    the store's last fetch is over an hour old, else at the next slot. Slots are UPDATE_OFFSET
    after each hour plus a random jitter of up to JITTER, and a successful snapshot is never
    followed by another within MIN_GAP. After a failure it retries with exponential backoff from
    RETRY_BASE to RETRY_MAX, or after the site's Retry-After when that is longer. The
    economy.hourly_snapshots setting is read on every due(), so turning it off takes effect at
    once. Neither method ever raises.
    """

    def __init__(
        self,
        league: str | None = None,
        *,
        snapshot: Callable[..., dict[str, Any]] | None = None,
        is_enabled: Callable[[], bool] | None = None,
        last: Callable[[], float | None] | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self.league = league
        self._snapshot = snapshot or snapshot_once
        self._enabled = is_enabled or enabled
        self._last = last or last_fetch
        self.rng = rng or random.Random()
        self.next_at: float | None = None
        self.failures = 0
        self.last_success: float | None = None
        self.last_result: dict[str, Any] | None = None
        self.last_error: str | None = None

    def slot_after(self, moment: float) -> float:
        """The first slot (an hour plus offset and jitter) at or after moment."""
        hour = math.floor(moment / HOUR) * HOUR
        slot = hour + UPDATE_OFFSET + self.rng.uniform(0, JITTER)
        return slot if slot >= moment else hour + HOUR + UPDATE_OFFSET + self.rng.uniform(0, JITTER)

    def _first(self, now: float) -> float:
        try:
            last = self._last()
        except Exception:  # noqa: BLE001
            last = None
        if last is None or now - last >= HOUR:
            return now + self.rng.uniform(*STARTUP_DELAY)
        self.last_success = last
        return self.slot_after(last + MIN_GAP)

    def due(self, now: float | None = None) -> bool:
        try:
            now = time.time() if now is None else now
            if not self._enabled():
                return False
            if self.next_at is None:
                self.next_at = self._first(now)
            return now >= self.next_at
        except Exception:  # noqa: BLE001 - never raise into the companion
            logger.exception("economy snapshot scheduling failed")
            return False

    def tick(self, now: float | None = None) -> dict[str, Any] | None:
        try:
            now = time.time() if now is None else now
            if not self.due(now):
                return None
            try:
                result = self._snapshot(self.league, now=now)
            except Exception as exc:  # noqa: BLE001 - FetchError, or anything else, backs off
                self._failed(exc, now)
                return {"ok": False, "error": str(exc), "retryAt": _utc(self.next_at)}
            self.failures = 0
            self.last_error = None
            self.last_success = now
            self.last_result = result
            self.next_at = self.slot_after(now + MIN_GAP)
            return {"ok": True, **result, "nextAt": _utc(self.next_at)}
        except Exception:  # noqa: BLE001
            logger.exception("economy snapshot tick failed")
            self.next_at = (time.time() if now is None else now) + RETRY_MAX
            return None

    def _failed(self, exc: Exception, now: float) -> None:
        self.failures += 1
        self.last_error = str(exc)
        wait = min(RETRY_MAX, RETRY_BASE * 2 ** (self.failures - 1))
        if getattr(exc, "status", None) == 429:
            wait = max(wait, RATE_LIMITED_MIN)
        retry_after = getattr(exc, "retry_after", None)
        if retry_after is not None:
            wait = max(wait, float(retry_after))
        self.next_at = now + wait
        logger.info("economy snapshot failed (%s); next try in %.0f s", exc, wait)

    def state(self) -> dict[str, Any]:
        return {
            "enabled": self._enabled(),
            "nextAt": _utc(self.next_at),
            "lastSuccess": _utc(self.last_success),
            "failures": self.failures,
            "lastError": self.last_error,
        }


def start_thread(stop: threading.Event, snapshotter: Snapshotter | None = None, poll: float = 60.0,
                 *, on_snapshot: Callable[[dict[str, Any]], None] | None = None) -> threading.Thread:
    """Drive a Snapshotter from a daemon thread until stop is set; returns the started thread."""
    runner = snapshotter or Snapshotter()

    def loop() -> None:
        while not stop.is_set():
            result = runner.tick()
            if on_snapshot and result and result.get("ok") and not stop.is_set():
                try:
                    on_snapshot(result)
                except Exception:  # noqa: BLE001 - a consumer failure must not stop snapshots
                    logger.exception("Economy snapshot callback failed")
            stop.wait(poll)

    thread = threading.Thread(target=loop, name="economy-snapshots", daemon=True)
    thread.start()
    return thread


# Pulse maths (pure) ----------------------------------------------------------------

Point = tuple[float, float]


def _present(values: Iterable[float | None]) -> list[float]:
    return [value for value in values if value is not None and not math.isnan(value)]


def median(values: Iterable[float | None]) -> float | None:
    """The median of the values that are not None; None when there are none."""
    present = sorted(_present(values))
    if not present:
        return None
    middle = len(present) // 2
    return present[middle] if len(present) % 2 else (present[middle - 1] + present[middle]) / 2


def mean(values: Iterable[float | None]) -> float | None:
    """The mean of the values that are not None; None when there are none."""
    present = _present(values)
    return sum(present) / len(present) if present else None


def change_pct(current: float | None, earlier: float | None) -> float | None:
    """Percent change from earlier to current, rounded to 0.01; None without both or from zero."""
    if current is None or earlier is None or earlier == 0:
        return None
    return round((current - earlier) / earlier * 100, 2)


def value_at(series: list[Point], moment: float, max_age: float) -> float | None:
    """The latest value at or before moment that is at most max_age old (series sorted by time)."""
    found = None
    for stamp, value in series:
        if stamp > moment:
            break
        found = (stamp, value)
    if found is None or moment - found[0] > max_age:
        return None
    return found[1]


def point_at(series: list[Point], moment: float, max_age: float) -> Point | None:
    found = None
    for point in series:
        if point[0] > moment:
            break
        found = point
    return found if found is not None and moment - found[0] <= max_age else None


def effective_series(points: list[Point], checks: list[tuple[float, bool]]) -> list[Point]:
    """An item's stored hourly points plus the times its category was checked and found unchanged.

    An unchanged category is not stored again, so its check confirms that the item's last stored
    value still held. A check that found the category changed without a row for this item means the
    item was no longer listed, so nothing is carried past it.
    """
    events = sorted([(stamp, 0, value) for stamp, value in points] + [(stamp, 1, changed) for stamp, changed in checks],
                    key=lambda event: (event[0], event[1]))
    result: dict[float, float] = {}
    last: float | None = None
    for stamp, kind, payload in events:
        if kind == 0:
            last = payload
            result[stamp] = payload
        elif payload:
            if stamp not in result:
                last = None
        elif last is not None and stamp not in result:
            result[stamp] = last
    return sorted(result.items())


def sparkline(series: list[Point], now: float, points: int = SPARK_POINTS, max_age: float = SPARK_MAX_AGE) -> list[float | None]:
    """The value at each of the last `points` hours (the last one is now); None where there is none."""
    return [value_at(series, now - (points - 1 - index) * HOUR, max_age) for index in range(points)]


def weekline(hourly: list[Point], daily: list[Point], now: float) -> list[float | None]:
    """The value every WEEK_STEP over the last 7 days (the last one is now), from the hourly points
    and, where they have none, the daily ones; None where neither has a value."""
    def at(moment: float) -> float | None:
        value = value_at(hourly, moment, WEEK_MAX_AGE)
        return value if value is not None else value_at(daily, moment, WEEK_DAILY_MAX_AGE)

    return [at(now - (WEEK_POINTS - 1 - index) * WEEK_STEP) for index in range(WEEK_POINTS)]


def movers(current: dict[str, float | None], earlier: dict[str, float | None], count: int = 3) -> dict[str, list[dict[str, Any]]]:
    """The `count` biggest rises and falls by percent change, among items with both values."""
    moves = []
    for name, value in current.items():
        pct = change_pct(value, earlier.get(name))
        if pct is not None:
            moves.append({"name": name, "value": _round(value), "earlier": _round(earlier[name]), "changePct": pct})
    up = sorted((move for move in moves if move["changePct"] > 0), key=lambda move: (-move["changePct"], move["name"]))
    down = sorted((move for move in moves if move["changePct"] < 0), key=lambda move: (move["changePct"], move["name"]))
    return {"up": up[:count], "down": down[:count]}


def _round(value: float | None) -> float | None:
    if value is None:
        return None
    if value == 0:
        return 0.0
    digits = max(2, 5 - int(math.floor(math.log10(abs(value)))))  # about six significant digits
    return round(value, digits)


def _divide(value: float | None, by: float | None) -> float | None:
    return value / by if value is not None and by else None


class _Series:
    """Per-item hourly and daily series of a set of rows, in a chosen unit."""

    def __init__(self, rows: list[dict[str, Any]], checks: list[dict[str, Any]]) -> None:
        self.hourly: dict[str, list[dict[str, Any]]] = {}
        self.daily: dict[str, list[dict[str, Any]]] = {}
        self.categories: dict[str, set[str]] = {}
        for row in sorted(rows, key=lambda row: row["fetched_at"]):
            target = self.hourly if row["resolution"] == HOURLY else self.daily
            target.setdefault(row["name"], []).append(row)
            self.categories.setdefault(row["category"], set()).add(row["name"])
        self.checks: dict[str, list[tuple[float, bool]]] = {}
        for check in checks:
            self.checks.setdefault(check["category"], []).append((check["checked_at"], bool(check["changed"])))

    @staticmethod
    def _value(row: dict[str, Any], unit: str) -> float | None:
        value = row["value_exalted"]
        return value if unit == "exalted" else _divide(value, row["divine_rate"])

    @classmethod
    def _points(cls, rows: list[dict[str, Any]], category: str, unit: str) -> list[Point]:
        points: list[Point] = []
        for row in rows:
            value = cls._value(row, unit)
            if row["category"] == category and value is not None:
                points.append((row["fetched_at"], value))
        return points

    def stats(self, name: str, category: str, unit: str, now: float) -> dict[str, Any]:
        """current, earlier (about 24 hours ago), asOf, sparkline and week of one item."""
        hourly = effective_series(self._points(self.hourly.get(name, []), category, unit), self.checks.get(category, []))
        daily = self._points(self.daily.get(name, []), category, unit)
        current = point_at(hourly, now, CURRENT_MAX_AGE) or point_at(daily, now, DAILY_CURRENT_MAX_AGE)
        earlier = value_at(hourly, now - 24 * HOUR, EARLIER_TOLERANCE)
        if earlier is None:
            earlier = value_at(daily, now - 24 * HOUR, DAILY_EARLIER_TOLERANCE)
        return {
            "current": current[1] if current else None,
            "asOf": current[0] if current else None,
            "earlier": earlier,
            "sparkline": sparkline(hourly, now),
            "week": weekline(hourly, daily, now),
        }


def _item_row(series: _Series, name: str, category: str, unit: str, now: float) -> dict[str, Any]:
    stats = series.stats(name, category, unit, now)
    row: dict[str, Any] = {
        "name": name,
        "value": _round(stats["current"]),
        "changePct": change_pct(stats["current"], stats["earlier"]),
        "sparkline": [_round(value) for value in stats["sparkline"]],
        "week": [_round(value) for value in stats["week"]],
        "asOf": _utc(stats["asOf"]),
    }
    if stats["current"] is None:
        row["note"] = NO_DATA
        if name not in series.categories.get(category, set()):
            row["reason"] = f"{name} is not in the stored poe.ninja {category} data"
    return row


def _index_row(series: _Series, key: str, label: str, category: str, members: Callable[[str], bool], divine_rate: float | None, now: float) -> dict[str, Any]:
    names = sorted(name for name in series.categories.get(category, set()) if members(name))
    stats = {name: series.stats(name, category, "exalted", now) for name in names}
    current = {name: item["current"] for name, item in stats.items() if item["current"] is not None}
    earlier = {name: item["earlier"] for name, item in stats.items() if item["earlier"] is not None}
    value, average = median(current.values()), mean(current.values())
    spark = [median(item["sparkline"][index] for item in stats.values()) for index in range(SPARK_POINTS)]
    week = [median(item["week"][index] for item in stats.values()) for index in range(WEEK_POINTS)]
    row: dict[str, Any] = {
        "key": key,
        "label": label,
        "unit": "exalted",
        "category": category,
        "value": _round(value),
        "mean": _round(average),
        "valueDivine": _round(_divide(value, divine_rate)),
        "meanDivine": _round(_divide(average, divine_rate)),
        "changePct": change_pct(value, median(earlier.values())),
        "sparkline": [_round(point) for point in spark],
        "week": [_round(point) for point in week],
        "items": len(current),
        "movers": movers(current, earlier),
        "asOf": _utc(max((item["asOf"] for item in stats.values() if item["asOf"] is not None), default=None)),
    }
    if value is None:
        row["note"] = NO_DATA
    return row


def is_omen(name: str) -> bool:
    """Crafting omens in poe.ninja's Ritual category (which also lists Sacred Bloom and the King items)."""
    return name.startswith("Omen of")


def compute_pulse(rows: list[dict[str, Any]], checks: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    """The five pulse rows from stored price rows and check rows (see pulse())."""
    series = _Series(rows, checks)
    divine = _item_row(series, DIVINE, "Currency", "exalted", now)
    rate = series.stats(DIVINE, "Currency", "exalted", now)["current"]
    mirror = _item_row(series, MIRROR, "Currency", "divine", now)
    lock = _item_row(series, LOCK, "Currency", "divine", now)
    mirror_lock: dict[str, Any] = {
        "key": "mirror_lock",
        "label": "Mirror · Lock",
        "unit": "divine",
        "value": mirror["value"],
        "changePct": mirror["changePct"],
        "sparkline": mirror["sparkline"],
        "week": mirror["week"],
        "asOf": mirror["asOf"],
        "parts": [mirror, lock],
    }
    if mirror["value"] is None and lock["value"] is None:
        mirror_lock["note"] = NO_DATA
    divine_row = {"key": "divine", "label": "Divine", "unit": "exalted",
                  **{field: divine[field] for field in ("value", "changePct", "sparkline", "week", "asOf")}}
    if divine["value"] is None:
        divine_row["note"] = NO_DATA
    fracturing = _item_row(series, FRACTURING, "Currency", "divine", now)
    fracturing_row = {"key": "fracturing", "label": "Fracturing", "unit": "divine",
                      **{field: fracturing[field] for field in ("value", "changePct", "sparkline", "week", "asOf")}}
    if fracturing["value"] is None:
        fracturing_row["note"] = NO_DATA
    return [
        mirror_lock,
        divine_row,
        fracturing_row,
        _index_row(series, "omens", "Omens", OMEN_CATEGORY, is_omen, rate, now),
        _index_row(series, "desecration", "Desecration", DESECRATION_CATEGORY, lambda name: True, rate, now),
    ]


def _pulse_league(league: str | None) -> str | None:
    if league:
        return league
    try:
        return economy.default_league(cache_only=True)
    except Exception:  # noqa: BLE001 - fall back to the league the store saw last
        pass
    with _connect(create=False) as connection:
        if connection is None:
            return None
        row = connection.execute("SELECT league FROM checks ORDER BY checked_at DESC LIMIT 1").fetchone()
    return row["league"] if row else None


def pulse(league: str | None = None, now: float | None = None) -> dict[str, Any]:
    """The economy pulse for the companion's Trade panel: exactly five rows, read from the store.

    Rows, in order (key, label, unit):
    - mirror_lock, "Mirror · Lock", divine: value/changePct/sparkline are the Mirror of
      Kalandra's; parts holds the Mirror and Hinekora's Lock, each with name, value, changePct,
      sparkline, asOf and, without data, note "no data" and a reason.
    - divine, "Divine", exalted: Exalted Orbs per Divine Orb.
    - fracturing, "Fracturing", divine: the Fracturing Orb, the dearest everyday crafting orb.
    - omens, "Omens", exalted: median of every "Omen of ..." price in poe.ninja's Ritual category,
      with mean, valueDivine, meanDivine, items (how many priced) and movers {up, down}: three
      each by percent change over 24 hours ({name, value, earlier, changePct}).
    - desecration, "Desecration", exalted: the same index over the Abyss category (desecration
      bones and the Abyssal Gazes).
    Every row has changePct against the value about 24 hours earlier (None without one), a
    24-point hourly sparkline (oldest first, None for hours without data), week (42 points, one
    every 4 hours over 7 days, oldest first, from daily rows where hourly ones are missing) and asOf. A row without
    a current value has value None and note "no data". Never fetches from poe.ninja.

    When no row has a current value (between leagues, or before poe.ninja prices a new one), the
    pulse is the one at the store's last fetch, of whichever league that was, with stale true: the
    hideout then shows the last known prices and their date rather than an empty panel.
    """
    now = time.time() if now is None else now
    league = _pulse_league(league)
    rows: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []
    stale = False
    with _connect(create=False) as connection:
        if connection is not None and league:
            rows, checks = _pulse_inputs(connection, league, now)
        computed = compute_pulse(rows, checks, now)
        if connection is not None and all(row["value"] is None for row in computed):
            last = connection.execute(
                "SELECT league, MAX(checked_at) AS at FROM checks GROUP BY league ORDER BY at DESC LIMIT 1").fetchone()
            if last is not None and last["at"] is not None:
                old_rows, old_checks = _pulse_inputs(connection, last["league"], last["at"])
                old = compute_pulse(old_rows, old_checks, last["at"])
                if any(row["value"] is not None for row in old):
                    league, rows, checks, computed, stale = last["league"], old_rows, old_checks, old, True
    return {
        "league": league,
        "generatedAt": _utc(now),
        "lastFetch": _utc(max((check["checked_at"] for check in checks), default=None)),
        "stale": stale,
        "rows": computed,
    }


def _pulse_inputs(connection: sqlite3.Connection, league: str, now: float) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The price and check rows a pulse at now reads: LOOKBACK of the league's history."""
    since = int(now - LOOKBACK)
    rows = [dict(row) for row in connection.execute(
        "SELECT fetched_at, category, name, value_exalted, divine_rate, resolution FROM prices "
        "WHERE league = ? AND fetched_at BETWEEN ? AND ? AND (category IN (?, ?) OR name IN (?, ?, ?, ?))",
        (league, since, int(now), OMEN_CATEGORY, DESECRATION_CATEGORY, DIVINE, MIRROR, LOCK, FRACTURING),
    )]
    checks = [dict(row) for row in connection.execute(
        "SELECT category, checked_at, changed FROM checks WHERE league = ? AND checked_at BETWEEN ? AND ?",
        (league, since, int(now)),
    )]
    return rows, checks


def run_action(action: str, league: str | None = None, **options: Any) -> dict[str, Any]:
    """The CLI's `poe2 economy snapshots ACTION`."""
    if action == "status":
        return status()
    if action == "run":
        return snapshot_once(league)
    if action == "backfill":
        return backfill(league, refresh=bool(options.get("refresh")))
    if action == "pulse":
        return pulse(league)
    if action == "export":
        if not options.get("name") or not options.get("out"):
            raise ValueError("export needs --name and --out.")
        return export_csv(options["name"], options["out"], options.get("category"), options.get("resolution"), league)
    raise ValueError("action must be status, run, backfill, pulse or export.")
