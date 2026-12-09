"""The hideout's Trade panel while mapping: the economy pulse, the sell bands ready to list, and what
the background price study is doing. Nothing here asks a market: the pulse reads the hourly
poe.ninja store (economy_snapshots), the bands the saved studies (stash_bands, the Stash tab's own
bands, copied through /api/stash/copy), and the study status the study files."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

from .. import stash_bands, trade_study

SELL_LIMIT = 6  # band rows shown at once, fresh first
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


def panel(now: float | None = None) -> dict[str, Any]:
    return {"pulse": pulse(now), "sell": ready_to_sell(), "study": study_status(now)}
