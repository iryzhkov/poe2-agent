"""Daily and weekly price cycles: at which UTC hour and on which weekday an item was cheapest.

Hour of day comes from the hourly store (economy_snapshots.py), which keeps the current league
only. Each reading is divided by the mean of that item's readings within 12 hours either side, so
the league's own trend drops out, and the ratios are averaged per UTC hour. Weekday comes from
the daily archive (economy_history.py), pooled over every archived league: each day's value over
the mean of the seven days centred on it, averaged per weekday, skipping the first SKIP_DAYS
league days, whose trend is too steep for a centred mean.

A cycle counts as found when its swing (dearest slot minus cheapest slot) is more than SIGNIFICANCE
times the combined standard error of those two slots. The market scan tests hundreds of items, so
the bar is three standard errors: at two, dozens of patterns would show up by chance alone. Values are in Divine Orbs by default; the Divine Orb
itself is measured in Exalted Orbs. Times are UTC.
"""

from __future__ import annotations

import contextlib
import math
import sqlite3
import statistics
from datetime import date, datetime, timezone
from typing import Any, Callable, Iterable

from . import economy_history, economy_snapshots

HOUR = 3600
DAY = 86400
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
SKIP_DAYS = 14
MIN_VOLUME = 20.0  # median traded value in Divine Orbs a day for the market scan
MIN_HOURLY_DAYS = 3  # days of hourly readings before an hour-of-day profile is shown
SIGNIFICANCE = 3.0
DIVINE = "Divine Orb"
UNITS = ("divine", "exalted")

Point = tuple[float, float]  # (epoch seconds, value)


def deviations(points: Iterable[Point], half_window: float, minimum: int) -> list[Point]:
    """Each value over the mean of the values within half_window seconds either side, minus 1."""
    ordered = sorted(points)
    out: list[Point] = []
    low = high = 0
    total = 0.0
    for when, value in ordered:
        while high < len(ordered) and ordered[high][0] <= when + half_window:
            total += ordered[high][1]
            high += 1
        while ordered[low][0] < when - half_window:
            total -= ordered[low][1]
            low += 1
        count = high - low
        if count >= minimum and total > 0:
            out.append((when, value / (total / count) - 1))
    return out


def profile(deviation_points: Iterable[Point], slot: Callable[[float], int], labels: list[str]) -> dict[str, Any]:
    """Mean deviation, standard error and count per slot; the cheapest and dearest slot and the swing."""
    buckets: dict[int, list[float]] = {}
    for when, deviation in deviation_points:
        buckets.setdefault(slot(when), []).append(deviation)
    slots = []
    for index, label in enumerate(labels):
        values = buckets.get(index, [])
        if len(values) < 2:
            continue
        slots.append({
            "slot": label,
            "index": index,
            "meanPct": round(statistics.mean(values) * 100, 2),
            "errorPct": round(statistics.stdev(values) / math.sqrt(len(values)) * 100, 2),
            "readings": len(values),
        })
    if len(slots) < 2:
        return {"slots": slots, "found": False}
    cheapest = min(slots, key=lambda entry: entry["meanPct"])
    dearest = max(slots, key=lambda entry: entry["meanPct"])
    swing = dearest["meanPct"] - cheapest["meanPct"]
    noise = math.hypot(cheapest["errorPct"], dearest["errorPct"])
    return {
        "cheapest": cheapest["slot"],
        "dearest": dearest["slot"],
        "swingPct": round(swing, 2),
        "noisePct": round(noise, 2),
        "found": swing > SIGNIFICANCE * noise,
        "slots": slots,
    }


def _hour(when: float) -> int:
    return datetime.fromtimestamp(when, timezone.utc).hour


def _weekday(when: float) -> int:
    return datetime.fromtimestamp(when, timezone.utc).weekday()


# Hour of day --------------------------------------------------------------------------


def _hourly_rows(league: str | None) -> tuple[str | None, dict[str, dict[str, Any]]]:
    """Hourly readings per item of one league (default: the league with the newest reading)."""
    path = economy_snapshots.db_path()
    if not path.is_file():
        return league, {}
    with contextlib.closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as connection:
        connection.row_factory = sqlite3.Row
        if league is None:
            row = connection.execute("SELECT league FROM prices WHERE resolution = 'hourly' ORDER BY fetched_at DESC LIMIT 1").fetchone()
            if row is None:
                return None, {}
            league = row["league"]
        rows = connection.execute(
            """SELECT name, category, fetched_at, value_exalted, divine_rate, volume FROM prices
               WHERE league = ? AND resolution = 'hourly' AND value_exalted > 0 AND divine_rate > 0
               ORDER BY fetched_at""",
            (league,),
        ).fetchall()
    items: dict[str, dict[str, Any]] = {}
    for row in rows:
        item = items.setdefault(row["name"], {"category": row["category"], "exalted": [], "divine": [], "volume": []})
        item["exalted"].append((float(row["fetched_at"]), row["value_exalted"]))
        item["divine"].append((float(row["fetched_at"]), row["value_exalted"] / row["divine_rate"]))
        if row["volume"] is not None:
            item["volume"].append(row["volume"])
    return league, items


def _hour_profile(item: dict[str, Any], unit: str) -> dict[str, Any] | None:
    points = item[unit]
    if not points or points[-1][0] - points[0][0] < MIN_HOURLY_DAYS * DAY:
        return None
    result = profile(deviations(points, 12 * HOUR, 12), _hour, [f"{hour:02d}:00 UTC" for hour in range(24)])
    result["days"] = round((points[-1][0] - points[0][0]) / DAY, 1)
    return result


# Weekday ------------------------------------------------------------------------------


def _epoch(day: str) -> float:
    return datetime.combine(date.fromisoformat(day), datetime.min.time(), timezone.utc).timestamp()


def _daily_items() -> tuple[list[str], dict[str, dict[str, Any]]]:
    """Daily points per item over every archived league, past each league's first SKIP_DAYS days."""
    leagues, items = [], {}
    for archive in economy_history.load_all():
        start = _epoch(economy_history.status_of(archive)["start"])
        rates = {row[0]: row[1] for row in archive.get("rates", []) if row[1]}
        leagues.append(archive["league"])
        series = {name: item["points"] for name, item in archive["items"].items()}
        series[DIVINE] = [[day, 1.0, None] for day in rates]
        for name, points in series.items():
            entry = items.setdefault(name, {"category": archive["items"].get(name, {}).get("category", "Currency"),
                                            "divine": [], "exalted": [], "volume": []})
            divine, exalted = [], []
            for row in points:
                when = _epoch(row[0])
                if row[1] is None or when - start < SKIP_DAYS * DAY:
                    continue
                divine.append((when, row[1]))
                if rates.get(row[0]):
                    exalted.append((when, row[1] * rates[row[0]]))
                if len(row) > 2 and row[2] is not None:
                    entry["volume"].append(row[2])
            # Each league is detrended on its own, so leagues never share a window.
            entry["divine"].append(divine)
            entry["exalted"].append(exalted)
    return leagues, items


def _weekday_profile(item: dict[str, Any], unit: str) -> dict[str, Any] | None:
    points = [point for league in item[unit] for point in deviations(league, 3.5 * DAY, 6)]
    if len(points) < 4 * 7:
        return None
    result = profile(points, _weekday, list(WEEKDAYS))
    result["weeks"] = round(len(points) / 7, 1)
    return result


# Entry point --------------------------------------------------------------------------


def cycles(item: str | None = None, by: str = "hour", unit: str = "divine", league: str | None = None,
           limit: int = 10) -> dict[str, Any]:
    """Hour-of-day or weekday price cycles for one item, or the strongest ones in the market."""
    if by not in ("hour", "weekday"):
        raise ValueError("by must be 'hour' or 'weekday'.")
    if unit not in UNITS:
        raise ValueError("unit must be 'divine' or 'exalted'.")
    if by == "hour":
        league, items = _hourly_rows(league)
        source = {"store": "hourly snapshots", "league": league}
        measure = _hour_profile
        need = f"at least {MIN_HOURLY_DAYS} days of hourly snapshots"
    else:
        leagues, items = _daily_items()
        source = {"store": "daily archive", "leagues": leagues, "skippedLeagueDays": SKIP_DAYS}
        measure = _weekday_profile
        need = "at least four weeks of daily points after each league's first two weeks"
    notes = [
        "Times and weekdays are UTC.",
        "A cycle is the average shape; single days stray from it, and trading costs eat small swings.",
    ]
    if by == "hour":
        notes.append("The hourly store keeps only the current league, so the profile restarts with each league.")

    def unit_for(name: str) -> str:
        return "exalted" if name == DIVINE else unit

    if item:
        name = _match(item, items)
        result = measure(items[name], unit_for(name))
        if result is None:
            return {"item": name, "by": by, "source": source, "found": False, "why": f"Needs {need}.", "notes": notes}
        return {"item": name, "by": by, "unit": unit_for(name), "source": source, **result, "notes": notes}

    found, scanned = [], 0
    for name, entry in items.items():
        volume = statistics.median(entry["volume"]) if entry["volume"] else 0.0
        if name != DIVINE and volume < MIN_VOLUME:
            continue
        scanned += 1
        result = measure(entry, unit_for(name))
        if result is None or not result["found"]:
            continue
        found.append({
            "item": name,
            "category": entry["category"],
            "unit": unit_for(name),
            "cheapest": result["cheapest"],
            "dearest": result["dearest"],
            "swingPct": result["swingPct"],
            "noisePct": result["noisePct"],
            "medianVolumeDivine": round(volume, 1),
        })
    found.sort(key=lambda line: -line["swingPct"] / max(line["noisePct"], 0.01))
    return {
        "by": by,
        "source": source,
        "scanned": scanned,
        "minimumVolumeDivine": MIN_VOLUME,
        "found": len(found),
        "cycles": found[:limit],
        "notes": notes if scanned else notes + [f"Nothing to scan: needs {need}."],
    }


def _match(query: str, items: dict[str, Any]) -> str:
    lowered = query.lower().strip()
    for name in items:
        if name.lower() == lowered:
            return name
    matches = [name for name in items if lowered in name.lower()]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise KeyError(f"{query!r} matches several items: {', '.join(sorted(matches)[:10])}")
    raise KeyError(f"No price readings for {query!r}.")
