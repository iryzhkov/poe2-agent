"""The hideout's Trade panel while mapping: the economy pulse, the sell bands ready to list, what
the background price study is doing, and the last arbitrage scan. Nothing here asks a market: the
pulse reads the hourly poe.ninja store (economy_snapshots), the bands the saved studies
(stash_bands, the Stash tab's own bands, copied through /api/stash/copy), the study status the
study files, and the arbitrage list the scan the companion runs after each hourly snapshot
(arbitrage.BackgroundScan). The town view shows the same arbitrage list."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

from .. import arbitrage, stash_bands, trade_study

SELL_LIMIT = 6  # band rows shown at once, fresh first
ARBITRAGE_LIMIT = 5  # spot routes and temporal items shown, each
ARBITRAGE_CAVEAT = "poe.ninja averages, check the exchange"
STUDY_STUCK_HOURS = 3  # a running study with no progress this long, or no study this long, wants attention


def _age_hours(stamp: str | None, now: float) -> float | None:
    if not stamp:
        return None
    try:
        when = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max((now - when.timestamp()) / 3600, 0.0)


def ready_to_sell(bands: Any = None) -> dict[str, Any]:
    """One row per sell band with a saved price, from the Stash tab's bands (stash_bands.bands):
    the item class and band ("Waystones ≥1 div"), the price to list at and how fresh it is. Fresh
    bands come first, then by price. ready counts the fresh ones. A class without studies is skipped."""
    bands = bands or stash_bands.bands
    rows = []
    for item_class in stash_bands.KINDS:
        try:
            result = bands(item_class)
        except Exception:  # noqa: BLE001 - one class without data never hides the others
            continue
        for group in result.get("groups") or []:
            for card in group.get("bands") or []:
                fresh = card.get("freshness") or group.get("freshness") or {}
                band = card.get("band") or card.get("name") or ""
                rows.append({
                    "id": card["id"],
                    "itemClass": item_class,
                    "label": f"{group.get('name') or item_class} {band}".strip(),
                    "listAt": card.get("listAt"),
                    "priceDivine": card.get("priceDivine"),
                    "count": card.get("count"),
                    "freshness": fresh.get("state") or "none",
                    "hours": fresh.get("hours"),
                })
    rows.sort(key=lambda row: (row["freshness"] != "fresh", -(row["priceDivine"] or 0)))
    ready = sum(1 for row in rows if row["freshness"] == "fresh")
    return {"bands": rows[:SELL_LIMIT], "ready": ready, "total": len(rows)}


def study_status(now: float | None = None, tiers: Any = None) -> dict[str, Any]:
    """What the background study prices now and when prices were last saved. attention: a running
    study whose file has not moved for STUDY_STUCK_HOURS, or no finished study that recent."""
    now = now or time.time()
    try:
        saved = (tiers or trade_study.sell_tiers)()
    except Exception:  # noqa: BLE001 - no studies yet
        return {"running": False, "words": "No price study yet", "attention": False, "hours": None}
    dates = [target["study"]["date"] for target in saved.get("targets") or [] if target.get("study") and target["study"].get("date")]
    newest = max(dates) if dates else None
    hours = _age_hours(newest, now)
    progress = saved.get("progress") or {}
    running = progress.get("status") in ("queued", "running")
    if running:
        words = f"Pricing {progress.get('kind') or 'items'} · {progress.get('done', 0)} of {progress.get('planned', 0)}"
    elif progress.get("status") == "failed" or progress.get("error"):
        words = f"Last study stopped: {progress.get('error') or 'failed'}"
    else:
        words = "Study idle"
    if hours is not None:
        words += f" · prices from {hours:.0f} h ago" if hours >= 1 else " · prices from the last hour"
    stuck = hours is None or hours >= STUDY_STUCK_HOURS
    return {"running": running, "kind": progress.get("kind"), "done": progress.get("done"), "planned": progress.get("planned"),
            "updated": newest, "hours": round(hours, 1) if hours is not None else None, "words": words,
            "attention": bool(stuck and (running or dates))}


def pulse(now: float | None = None) -> dict[str, Any] | None:
    """The five-row economy pulse from the hourly poe.ninja store, or None when it is not available."""
    try:
        from .. import economy_snapshots

        return economy_snapshots.pulse(now=now)
    except Exception:  # noqa: BLE001 - a missing store or league never breaks the panel
        return None


def _spot_row(route: dict[str, Any]) -> dict[str, Any]:
    return {
        "label": f"{route.get('route')} +{route.get('spreadPct', 0):g}%",
        "route": route.get("route"),
        "item": route.get("item"),
        "spreadPct": route.get("spreadPct"),
        "buyVolumeDivine": route.get("buyVolumeDivine"),
        "sellVolumeDivine": route.get("sellVolumeDivine"),
        "minLegVolumeDivine": route.get("minLegVolumeDivine"),
        "drift": route.get("drift"),
        "withInflation": bool(route.get("withInflation")),
        "seenBefore": bool(route.get("seenBefore")),
    }


def _temporal_row(line: dict[str, Any]) -> dict[str, Any]:
    cycle = line.get("cycle") or {}
    return {
        "item": line.get("item"),
        "unit": line.get("unit"),
        "current": line.get("current"),
        "dayMedian": line.get("dayMedian"),
        "vsDayMedianPct": line.get("vsDayMedianPct"),
        "move3hPct": line.get("move3hPct"),
        "cheapest": cycle.get("cheapest"),
        "dearest": cycle.get("dearest"),
        "swingPct": cycle.get("swingPct"),
    }


def _loop_row(loop: dict[str, Any]) -> dict[str, Any]:
    capacity = loop.get("capacityPerDay") or 0
    return {
        "label": f"+{loop.get('profitExalted', 0):.0f} ex per {loop.get('item')}",
        "loop": loop.get("loop"),
        "item": loop.get("item"),
        "bridge": loop.get("bridge"),
        "costExalted": loop.get("costExalted"),
        "profitExalted": loop.get("profitExalted"),
        "gainPct": loop.get("gainPct"),
        "capacityPerDay": capacity,
        "capacityWords": f"~{capacity:.0f}/day" if capacity >= 1 else "under 1/day",
        "exaltedPerDay": loop.get("exaltedPerDay"),
        "withInflation": bool(loop.get("withInflation")),
    }


def _covered_by_loop(route: dict[str, Any], loops: list[dict[str, Any]]) -> bool:
    """Whether a spot route is the first two trades of a loop already listed."""
    return any(route.get("item") == loop.get("item") and {route.get("from"), route.get("to")} == {"exalted", loop.get("bridge")}
               for loop in loops)


def _momentum_row(line: dict[str, Any]) -> dict[str, Any]:
    return {key: line.get(key) for key in ("item", "category", "risePct", "volumeDivine", "leagueDay", "weekOne")}


def _seasonal_row(line: dict[str, Any]) -> dict[str, Any]:
    return {key: line.get(key) for key in ("item", "category", "minGainPct", "gainPct", "leagues")}


def arbitrage_panel(now: float | None = None) -> dict[str, Any]:
    """The last arbitrage scan for the Trade panel and the town view.

    Lists, each the top ARBITRAGE_LIMIT: loops (Exalted round trips: label such as "+33 ex per Omen
    of Light", capacityWords such as "~9/day"), shown first while loopsFirst (league days 0 to 7),
    else after the spot routes; then momentum (only in the league's first week, the one time it
    paid: item, risePct over 48 hours, volume, leagueDay); seasonal (item, the smallest gain over
    the next three league days across archived leagues and each league's gain); routes (spot routes
    that are not a listed loop: label such as "Exalted -> Omen of Light -> Divine +22%", leg volumes
    in Divine Orbs a day, seenBefore, withInflation); suspectCount (gains over 300%, left out as
    likely mispriced); temporal (the hourly scan: the
    current value against its 24-hour median, for information, and the cheapest and dearest UTC
    hour). scannedAt, ageHours and league say which scan; reason says why every list is empty.
    """
    now = now or time.time()
    empty: dict[str, Any] = {"loops": [], "momentum": [], "seasonal": [], "routes": [], "temporal": [],
                             "loopsFirst": False, "suspectCount": 0, "scannedAt": None, "ageHours": None,
                             "league": None, "caveat": ARBITRAGE_CAVEAT}
    if not arbitrage.scan_enabled():
        return {**empty, "enabled": False, "reason": "The arbitrage scan is off (setting economy.arbitrage_scan)."}
    try:
        scan = arbitrage.latest_scan()
    except Exception:  # noqa: BLE001 - an unreadable scan file never breaks the panel
        scan = None
    if not scan:
        return {**empty, "enabled": True,
                "reason": "No arbitrage scan yet: the first one runs after the next hourly price snapshot."}
    spot = scan.get("spot") or {}
    temporal = scan.get("temporal") or {}
    hours = _age_hours(scan.get("scannedAt"), now)
    loops = (spot.get("loops") or [])[:ARBITRAGE_LIMIT]
    day = temporal.get("leagueDay")
    result: dict[str, Any] = {
        **empty,
        "enabled": True,
        "loops": [_loop_row(loop) for loop in loops],
        "loopsFirst": day is not None and day <= arbitrage.WEEK_ONE,
        "suspectCount": len(spot.get("suspect") or []),
        "momentum": [_momentum_row(line) for line in ((temporal.get("momentum") or {}).get("items") or [])
                     if line.get("weekOne")][:ARBITRAGE_LIMIT],
        "seasonal": [_seasonal_row(line) for line in ((temporal.get("seasonal") or {}).get("items") or [])][:ARBITRAGE_LIMIT],
        "routes": [_spot_row(route) for route in (spot.get("routes") or [])
                   if not _covered_by_loop(route, loops)][:ARBITRAGE_LIMIT],
        "temporal": [_temporal_row(line) for line in (temporal.get("items") or [])[:ARBITRAGE_LIMIT]],
        "scannedAt": scan.get("scannedAt"),
        "ageHours": round(hours, 1) if hours is not None else None,
        "league": scan.get("league"),
        "minSpreadPct": spot.get("minSpreadPct"),
    }
    if not any(result[key] for key in ("loops", "momentum", "seasonal", "routes", "temporal")):
        reasons = [text for text in (spot.get("reason"), temporal.get("reason")) if text]
        result["reason"] = " ".join(reasons) or (
            f"Nothing above {spot.get('minSpreadPct', 15):g}% in the last scan.")
    return result


def panel(now: float | None = None) -> dict[str, Any]:
    return {"pulse": pulse(now), "sell": ready_to_sell(), "study": study_status(now), "arbitrage": arbitrage_panel(now)}
