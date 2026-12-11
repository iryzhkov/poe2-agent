"""Arbitrage scans over poe.ninja's PoE2 exchange: spreads between currencies now, and moves over time.

Spot (cross-pair) arbitrage. poe.ninja prices every exchange item against the Divine, Exalted and
Chaos Orb separately: an item's details list one "pair" per currency, whose rate is how many of
that currency one item fetched, and whose volumePrimaryValue is that pair's traded value in Divine
Orbs a day. When an item's price in one currency and its price in another disagree with the
market's own rate between the two (core.rates, given per Divine Orb), buying the item with the
first currency and selling it for the second beats converting directly. Starting with one unit of
currency A, buying item X at rate_A (A per item) and selling it at rate_B (B per item) returns
rate_B / rate_A units of B; converting directly returns B_per_A. The spread is
(rate_B / rate_A) / B_per_A - 1. The Chaos, Exalted and Divine Orbs are exchange items too, so the
loop between the three base currencies is the same scan over their own pairs.

The same rates give loops: round trips from Exalted Orbs back to Exalted Orbs through an item and
the Divine or Chaos Orb, in either order (item first, or the bridge currency first). On the first
day of Forbidden Rites, Exalted -> Omen of Light -> Divine -> Exalted made about 33 Exalted Orbs
per omen; loops are reported from a 5% gain, with their profit per item and a rough daily capacity.

Thinly traded pairs produce large fake spreads (a pair that traded under one Divine Orb all day
can show a capped rate such as 2000 Exalted Orbs), so every leg must have traded at least
min_volume_exalted Exalted Orbs' worth a day (converted at the scan's own rate, so the bar does
not price out the first days, when Divine Orbs are scarce). Gains over 300% are set apart as
suspect. Which items are scanned: every category's overview (one cached request each), the items
trading at least that much, the max_items most traded of them; then each one's details, one
request at a time with a pause between requests that are not already in the hour-long file cache.

Temporal arbitrage reads the hourly store (economy_snapshots.py) over the last few days: an item's
typical three-hour move (the 90th percentile of the absolute change between a reading and the
reading three hours later), its hour-of-day cycle (economy_cycles.py's deviation from a centred
24-hour mean, averaged per UTC hour) and where it stands now against its trailing 24-hour median.
The Chaos Orb's price in Exalted Orbs gets a line of its own, since exchanging Exalted Orbs for
Chaos Orbs and back a few hours later is the simplest such trade. Where an item stands against its
median is information only: buying dips lost money when the rule was replayed over a league's first
week.

The temporal scan also carries two lists that did pay in those replays. Momentum: items whose
Divine value rose 15% or more over the last 48 hours with enough volume at both ends (hourly store,
or the league's daily archive when the store is short); it paid in the first week of the tested
league only, so entries carry leagueDay and weekOne. Seasonal: items that gained 30% or more
against the Divine Orb over the next three league days in every archived league with data for them
(economy_coach's per-league curves).

A route or loop that starts in a currency losing value fast against the Divine Orb is marked
withInflation: an item's price in a falling currency trails the market, so such spreads are often
stale listings that go quickly (replaying the rule over the first week of Forbidden Rites found
most routes ran from the inflating Exalted or Chaos Orb into a stronger currency). Early in a
league those stale listings are the opportunity, so the flag does not demote them. A route that
also cleared the bar in the previous stored scan is marked seenBefore.

While the companion runs, a background scan (BackgroundScan) runs both scans after each successful
hourly snapshot and keeps the result in memory and in <home>/economy/arbitrage.json, which the
hideout's Trade panel and the town view show.

Both scans rest on poe.ninja's averages, not on a live order book. The in-game exchange takes a
gold fee per trade and its order book may be too thin to fill at these rates, so a route or a move
is a lead to check in game, not a promise. In a league's first week prices trend so fast that
moves are mostly trend, not cycle.
"""

from __future__ import annotations

import bisect
import contextlib
import json
import logging
import math
import sqlite3
import statistics
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from . import economy, economy_cycles, economy_history, economy_snapshots

logger = logging.getLogger(__name__)

CURRENCIES = ("divine", "exalted", "chaos")
CURRENCY_NAMES = {"divine": "Divine", "exalted": "Exalted", "chaos": "Chaos"}
MIN_SPREAD = 0.15  # a route or a move must be worth at least this fraction
MIN_VOLUME = 20.0  # Divine Orbs traded a day: the temporal scan's liquidity bar
MIN_VOLUME_EXALTED = 150.0  # spot: Exalted Orbs' worth traded a day on every leg and for a scanned item
MIN_LOOP_GAIN = 0.05  # spot: a round trip from Exalted Orbs back to them must gain at least this
SUSPECT_GAIN = 3.0  # spot: a gain above this (300%) is almost always a thin or mispriced pair
LOOP_SHARE = 0.25  # a loop's capacity: this share of the items its thinner leg trades a day...
LOOP_CAP = 50  # ...but never more items a day than this
BRIDGES = ("divine", "chaos")  # the currencies a loop passes through on its way back to Exalted Orbs
MAX_ITEMS = 60  # items whose details a spot scan fetches, the most traded first
REQUEST_DELAY = 1.0  # seconds between two poe.ninja requests that are not cached

HOUR = 3600
DAY = 86400
DAYS = 3  # the temporal scan's window
MIN_POINTS = 48  # hourly readings an item needs within the window
MOVE_HOURS = 3
MOVE_TOLERANCE = 1.5 * HOUR  # the reading "three hours later" may be at most this much older
MOVE_PERCENTILE = 90
INFLATION = -0.10  # a start currency that lost more than this against the Divine Orb in 24 hours
MOMENTUM_RISE = 0.15  # momentum: a rise in Divine value at least this large...
MOMENTUM_HOURS = 48  # ...over this many hours
WEEK_ONE = 7  # league days up to this one count as the first week
SEASONAL_HORIZON = 3  # seasonal: league days from today's
SEASONAL_GAIN = 0.30  # seasonal: the gain against the Divine Orb needed in every archived league
MOMENTUM_NOTE = ("Momentum (a rise of 15% or more over 48 hours, held about three days) paid only in the first week "
                 "of the tested league (Forbidden Rites: median +38%, 90% wins on days 2 to 7) and about nothing "
                 "from day 8 on; weekOne marks entries from that first week.")
SEASONAL_NOTE = ("Items that gained 30% or more over the same league days in every archived league. In the "
                 "backtest, such picks from Runes of Aldur gained a median +77% to +141% in Forbidden Rites, "
                 "against +6% to +87% for all liquid items; two leagues are still a small sample.")
CHAOS = "Chaos Orb"
EXALTED = "Exalted Orb"

ROUTE_NOTE = ("poe.ninja averages, not a live order book: the exchange's gold fee and its order-book "
              "depth decide whether this spread is real. Check it in game before trading.")
SPOT_NOTES = [
    "Rates are poe.ninja's averages since its last update, not a live order book.",
    "The in-game exchange charges a gold fee per trade, and a thin order book may not fill at these rates; "
    "check each leg in game before trading.",
    "Each leg must have traded at least the minimum volume (150 Exalted Orbs' worth a day by default, at the "
    "scan's own rate), because thin pairs show capped fake rates.",
    "withInflation: the route or loop starts in a falling currency (it lost more than 10% against the Divine "
    "Orb in 24 hours). Its price there is often a stale listing: act fast and check the order book. Early in a "
    "league those stale Exalted listings are the opportunity, so they are not demoted.",
    "loops are round trips from Exalted Orbs back to them through an item and the Divine or Chaos Orb. "
    "exaltedPerDay is profit per item times a rough capacity: a quarter of the items the thinner leg trades "
    "a day, at most 50; the real capacity is whatever the order book holds.",
    "suspect holds routes and loops that gain over 300%: almost always a thin or mispriced pair on poe.ninja.",
    "seenBefore marks a route that also cleared the minimum spread in the previous stored scan; a route seen "
    "in two scans in a row is more likely real.",
]
TEMPORAL_NOTES = [
    "Values come from poe.ninja's hourly averages, not a live order book; check the exchange in game.",
    "A round trip pays the exchange's gold fee twice, and small moves are eaten by it and by the spread.",
    "A typical move says how far prices wander, not which way; in a league's first week most of it is trend.",
    "The current value against the 24-hour median is information only, not a buy signal: buying items below "
    "their recent median lost money in the first week of Forbidden Rites (median -3.7%, 44% wins).",
    "Times are UTC. A cycle is an average shape over the window, and single days stray from it.",
]

Point = tuple[float, float]  # (epoch seconds, value)


def _sig(value: float | None, digits: int = 4) -> float | None:
    """A value rounded to a few significant digits, so small rates such as 0.00078 survive."""
    if value is None or value == 0 or not math.isfinite(value):
        return value
    return float(f"{value:.{digits}g}")


def _league(league: str | None) -> str:
    """The league to scan: the one given, else the default league, else Standard between leagues."""
    if league:
        return league
    try:
        return economy.default_league()
    except RuntimeError:
        return economy_snapshots.STANDARD


# Spot ---------------------------------------------------------------------------------


def market_units(core: dict[str, Any] | None) -> dict[str, float] | None:
    """Units of each base currency per Divine Orb from a response's core.rates; None when incomplete."""
    rates = (core or {}).get("rates") or {}
    try:
        units = {"divine": 1.0, "exalted": float(rates["exalted"]), "chaos": float(rates["chaos"])}
    except (KeyError, TypeError, ValueError):
        return None
    return units if all(value > 0 for value in units.values()) else None


def item_legs(name: str, item_id: str | None, pairs: Iterable[dict[str, Any]]) -> tuple[dict[str, tuple[float, float]], int]:
    """An item's usable pairs as {currency: (rate, volume in Divine)}, and how many were skipped for a
    rate that is missing or not positive."""
    legs: dict[str, tuple[float, float]] = {}
    skipped = 0
    for pair in pairs:
        currency = pair.get("id")
        if currency not in CURRENCIES or currency == item_id:
            continue
        try:
            rate = float(pair.get("rate") or 0.0)
        except (TypeError, ValueError):
            rate = 0.0
        if not rate > 0 or not math.isfinite(rate):
            logger.info("Skipping %s's %s pair: rate %r is not positive.", name, currency, pair.get("rate"))
            skipped += 1
            continue
        legs[currency] = (rate, float(pair.get("volumePrimaryValue") or 0.0))
    return legs, skipped


def item_routes(name: str, category: str, item_id: str | None, pairs: Iterable[dict[str, Any]],
                units: dict[str, float], min_spread: float = MIN_SPREAD,
                min_volume: float = MIN_VOLUME) -> tuple[list[dict[str, Any]], int]:
    """Every two-trade route through one item that beats direct conversion by min_spread.

    min_volume is in Divine Orbs a day, on both legs. Returns the routes and how many pairs were
    skipped for a rate that is missing or not positive.
    """
    legs, skipped = item_legs(name, item_id, pairs)
    routes = []
    for start, (buy_rate, buy_volume) in legs.items():
        for end, (sell_rate, sell_volume) in legs.items():
            if start == end or min(buy_volume, sell_volume) < min_volume:
                continue
            market = units[end] / units[start]  # units of end per unit of start, converting directly
            spread = sell_rate / buy_rate / market - 1
            if spread < min_spread:
                continue
            routes.append({
                "item": name,
                "category": category,
                "from": start,
                "to": end,
                "route": f"{CURRENCY_NAMES[start]} -> {name} -> {CURRENCY_NAMES[end]}",
                "buyRate": _sig(buy_rate),
                "buyRateUnit": f"{CURRENCY_NAMES[start]} per item",
                "sellRate": _sig(sell_rate),
                "sellRateUnit": f"{CURRENCY_NAMES[end]} per item",
                "marketRate": _sig(market),
                "marketRateUnit": f"{CURRENCY_NAMES[end]} per {CURRENCY_NAMES[start]}",
                "spreadPct": round(spread * 100, 2),
                "buyVolumeDivine": round(buy_volume, 1),
                "sellVolumeDivine": round(sell_volume, 1),
                "minLegVolumeDivine": round(min(buy_volume, sell_volume), 1),
                "note": ROUTE_NOTE,
            })
    return routes, skipped


def item_loops(name: str, category: str, item_id: str | None, pairs: Iterable[dict[str, Any]],
               units: dict[str, float], min_gain: float = MIN_LOOP_GAIN,
               min_volume: float = MIN_VOLUME) -> list[dict[str, Any]]:
    """Round trips from Exalted Orbs back to them through one item and a bridge currency.

    For a bridge B (the Divine or Chaos Orb), with the item's Exalted rate r_ex, its B rate r_b and
    the market's Exalted per B:
    - item first: buy the item for r_ex Exalted, sell it for r_b of B, convert that to Exalted:
      back r_b * (Exalted per B);
    - currency first: convert Exalted to B, buy the item for r_b of B (cost r_b * Exalted per B),
      sell it for r_ex Exalted.
    Both legs must trade min_volume Divine Orbs a day. The capacity is LOOP_SHARE of the items the
    thinner leg trades a day (its Divine volume over the item's Divine value), at most LOOP_CAP.
    """
    legs, _ = item_legs(name, item_id, pairs)
    if "exalted" not in legs:
        return []
    exalted_rate, exalted_volume = legs["exalted"]
    divine_value = legs["divine"][0] if "divine" in legs else exalted_rate / units["exalted"]
    loops = []
    for bridge in BRIDGES:
        if bridge not in legs:
            continue
        bridge_rate, bridge_volume = legs[bridge]
        thinner = min(exalted_volume, bridge_volume)
        if thinner < min_volume:
            continue
        bridge_exalted = bridge_rate * units["exalted"] / units[bridge]  # the item's B price in Exalted
        bridge_word = CURRENCY_NAMES[bridge]
        for direction, cost, back, words in (
            ("item first", exalted_rate, bridge_exalted, f"Exalted -> {name} -> {bridge_word} -> Exalted"),
            ("currency first", bridge_exalted, exalted_rate, f"Exalted -> {bridge_word} -> {name} -> Exalted"),
        ):
            gain = back / cost - 1
            if gain < min_gain:
                continue
            items_per_day = thinner / divine_value if divine_value > 0 else 0.0
            capacity = min(items_per_day * LOOP_SHARE, LOOP_CAP)
            loops.append({
                "item": name,
                "category": category,
                "bridge": bridge,
                "direction": direction,
                "loop": words,
                "costExalted": _sig(cost),
                "backExalted": _sig(back),
                "profitExalted": _sig(back - cost),
                "gainPct": round(gain * 100, 2),
                "exaltedVolumeDivine": round(exalted_volume, 1),
                "bridgeVolumeDivine": round(bridge_volume, 1),
                "itemsPerDay": _sig(items_per_day, 3),
                "capacityPerDay": _sig(capacity, 3),
                "exaltedPerDay": _sig((back - cost) * capacity),
                "note": ROUTE_NOTE,
            })
    return loops


def history_drift(pairs: Iterable[dict[str, Any]]) -> float | None:
    """The change of an item's Divine price between the last two daily points of its divine pair history."""
    for pair in pairs:
        if pair.get("id") != "divine":
            continue
        history = sorted((point for point in pair.get("history") or [] if (point.get("rate") or 0) > 0),
                         key=lambda point: str(point.get("timestamp") or ""))
        if len(history) >= 2:
            return float(history[-1]["rate"]) / float(history[-2]["rate"]) - 1
    return None


def store_drift(league: str, now: float) -> dict[str, float]:
    """The change of the Exalted and Chaos Orb's Divine value over the last 24 hours, from the hourly store."""
    try:
        items = _store_series(league, now - DAY - economy_snapshots.EARLIER_TOLERANCE, now)
    except sqlite3.Error:
        return {}
    drift = {}
    for currency, name in (("exalted", EXALTED), ("chaos", CHAOS)):
        points = (items.get(name) or {}).get("divine") or []
        current = economy_snapshots.value_at(points, now, economy_snapshots.CURRENT_MAX_AGE)
        earlier = economy_snapshots.value_at(points, now - DAY, economy_snapshots.EARLIER_TOLERANCE)
        if current and earlier:
            drift[currency] = current / earlier - 1
    return drift


def _route_key(route: dict[str, Any]) -> tuple[Any, Any, Any]:
    return route.get("item"), route.get("from"), route.get("to")


def _previous_routes(previous: dict[str, Any] | None, league: str, min_spread: float) -> set[tuple[Any, Any, Any]]:
    """The routes of the previous spot scan of the same league that cleared min_spread."""
    if not previous or previous.get("league") != league:
        return set()
    return {_route_key(route) for route in previous.get("routes") or []
            if (route.get("spreadPct") or 0) >= min_spread * 100}


def spot(
    league: str | None = None,
    min_spread: float = MIN_SPREAD,
    min_volume: float | None = None,
    max_items: int = MAX_ITEMS,
    *,
    min_volume_exalted: float = MIN_VOLUME_EXALTED,
    min_loop_gain: float = MIN_LOOP_GAIN,
    categories: Iterable[str] | None = None,
    fetch_overview: Callable[[str, str], dict[str, Any]] | None = None,
    fetch_details: Callable[[str, str, str], dict[str, Any]] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    delay: float = REQUEST_DELAY,
    max_age: int = economy.CACHE_SECONDS,
    now: float | None = None,
    previous: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Two-trade routes (currency, item, other currency) that beat converting directly, and loops
    from Exalted Orbs back to them (item_loops) that gain min_loop_gain.

    Every leg must trade min_volume_exalted Exalted Orbs' worth a day, converted to Divine Orbs at
    each response's own rate; min_volume, when given, is a fixed minimum in Divine Orbs instead.
    Routes and loops gaining over SUSPECT_GAIN go to suspect rather than the main lists.

    fetch_overview(league, kind) and fetch_details(league, kind, details_id) default to the cached
    economy.overview and economy.details, so a rescan within the hour asks poe.ninja nothing.
    Requests that are not cached run one at a time, `delay` seconds apart.

    Each route carries drift (the start currency's change against the Divine Orb over 24 hours, in
    percent, from the hourly store or else from the details' daily history), withInflation (that
    change is a loss of more than 10%) and seenBefore (the route also cleared min_spread in
    previous, the last stored scan's spot result, read from the scan file when not given). Routes
    are sorted by spread, then volume; loops by exaltedPerDay. Inflation does not demote either.
    """

    def leg_minimum(units: dict[str, float] | None) -> float:
        if min_volume is not None:
            return min_volume
        return min_volume_exalted / units["exalted"] if units else MIN_VOLUME

    now = time.time() if now is None else now
    league = _league(league)
    if previous is None:
        previous = (load_scan() or {}).get("spot")
    seen = _previous_routes(previous, league, min_spread)
    kinds = list(categories or economy.ARCHIVE_TYPES)
    defaults = fetch_overview is None and fetch_details is None
    get_overview = fetch_overview or (lambda league_name, kind: economy.overview(league_name, kind, max_age))
    get_details = fetch_details or (lambda league_name, kind, details_id: economy.details(league_name, kind, details_id, max_age))
    counts = {"requests": 0, "cached": 0}

    def paced(call: Callable[[], dict[str, Any]], cache_name: str) -> dict[str, Any]:
        if defaults and economy.is_fresh(cache_name, max_age):
            counts["cached"] += 1
            return call()
        if counts["requests"] and delay > 0:
            sleep(delay)
        counts["requests"] += 1
        return call()

    errors: list[str] = []
    fallback_core: dict[str, Any] | None = None
    candidates: list[tuple[float, str, dict[str, Any]]] = []
    currency_values: dict[str, dict[str, float]] = {}  # every currency's Divine value, for exchange_trades
    for kind in kinds:
        try:
            data = paced(lambda: get_overview(league, kind), economy.overview_cache_name(league, kind))
        except economy.FetchError as exc:
            errors.append(f"{kind}: {exc}")
            continue
        if fallback_core is None and market_units(data.get("core")):
            fallback_core = data["core"]
        minimum = leg_minimum(market_units(data.get("core")) or market_units(fallback_core))
        items = {item.get("id"): item for item in data.get("items", [])}
        for line in data.get("lines", []):
            item = items.get(line.get("id"))
            volume = line.get("volumePrimaryValue") or 0.0
            if kind == "Currency" and item and item.get("name") and (line.get("primaryValue") or 0) > 0:
                currency_values[item["name"]] = {"divine": float(line["primaryValue"]), "volume": round(float(volume), 2)}
            if item and item.get("detailsId") and item.get("name") and volume >= minimum:
                candidates.append((float(volume), kind, item))
    candidates.sort(key=lambda entry: -entry[0])
    chosen = candidates[:max(0, max_items)]

    routes: list[dict[str, Any]] = []
    loops: list[dict[str, Any]] = []
    exchange: list[dict[str, Any]] = []  # each scanned item's rates and volumes, for exchange_trades
    skipped_rates = 0
    scan_units = market_units(fallback_core)
    drift: dict[str, float] = {"divine": 0.0}
    drift_source = {"divine": "by definition"}
    for _, kind, item in chosen:
        details_id = item["detailsId"]
        try:
            data = paced(lambda: get_details(league, kind, details_id), economy.details_cache_name(league, kind, details_id))
        except economy.FetchError as exc:
            errors.append(f"{item['name']}: {exc}")
            continue
        if item.get("id") in ("exalted", "chaos"):
            change = history_drift(data.get("pairs") or [])
            if change is not None:
                drift[item["id"]] = change
                drift_source[item["id"]] = "poe.ninja daily history"
        units = market_units(data.get("core")) or market_units(fallback_core)
        if units is None:
            errors.append(f"{item['name']}: no Divine, Exalted and Chaos rates to compare with")
            continue
        category = item.get("category") or kind
        pairs = data.get("pairs") or []
        legs, _ = item_legs(item["name"], item.get("id"), pairs)
        if legs:
            exchange.append({"item": item["name"], "category": category,
                             "rates": {currency: _sig(rate, 6) for currency, (rate, _) in legs.items()},
                             "volumes": {currency: round(volume, 2) for currency, (_, volume) in legs.items()}})
        found, skipped = item_routes(item["name"], category, item.get("id"), pairs, units, min_spread, leg_minimum(units))
        routes.extend(found)
        loops.extend(item_loops(item["name"], category, item.get("id"), pairs, units, min_loop_gain, leg_minimum(units)))
        skipped_rates += skipped
    for currency, change in store_drift(league, now).items():
        drift[currency] = change
        drift_source[currency] = "hourly store"
    for route in routes:
        change = drift.get(route["from"])
        route["drift"] = round(change * 100, 2) if change is not None else None
        route["withInflation"] = change is not None and change < INFLATION
        route["seenBefore"] = _route_key(route) in seen
    exalted_drift = drift.get("exalted")
    for loop in loops:
        loop["drift"] = round(exalted_drift * 100, 2) if exalted_drift is not None else None
        loop["withInflation"] = exalted_drift is not None and exalted_drift < INFLATION
    suspect = ([{"kind": "route", **route} for route in routes if route["spreadPct"] > SUSPECT_GAIN * 100]
               + [{"kind": "loop", **loop} for loop in loops if loop["gainPct"] > SUSPECT_GAIN * 100])
    routes = [route for route in routes if route["spreadPct"] <= SUSPECT_GAIN * 100]
    loops = [loop for loop in loops if loop["gainPct"] <= SUSPECT_GAIN * 100]
    routes.sort(key=lambda route: (-route["spreadPct"], -route["minLegVolumeDivine"]))
    loops.sort(key=lambda loop: (-(loop["exaltedPerDay"] or 0), -loop["gainPct"]))
    result: dict[str, Any] = {
        "kind": "spot",
        "league": league,
        "minSpreadPct": round(min_spread * 100, 2),
        "minLoopGainPct": round(min_loop_gain * 100, 2),
        "minVolumeExalted": None if min_volume is not None else min_volume_exalted,
        "minVolumeDivine": min_volume if min_volume is not None else _sig(leg_minimum(scan_units)),
        "exaltedPerDivine": scan_units["exalted"] if scan_units else None,
        "units": scan_units,
        "scanned": {"categories": len(kinds), "liquidItems": len(candidates), "items": len(chosen)},
        "requests": counts["requests"],
        "cached": counts["cached"],
        "found": len(routes),
        "routes": routes,
        "loops": loops,
        "suspect": suspect,
        "skippedRates": skipped_rates,
        "drift": {currency: {"pct": round(change * 100, 2), "source": drift_source[currency]}
                  for currency, change in drift.items()},
        "errors": errors,
        "notes": SPOT_NOTES,
        "exchange": exchange,
        "currencyValues": currency_values,
    }
    if not candidates:
        bar = f"{min_volume:g} Divine Orbs" if min_volume is not None else f"{min_volume_exalted:g} Exalted Orbs' worth"
        result["reason"] = (f"No item in {league} trades at least {bar} a day on poe.ninja"
                            + (" (some categories could not be fetched)" if errors else "") + ".")
    return result


# Temporal -----------------------------------------------------------------------------


def _store_series(league: str, since: float, until: float) -> dict[str, dict[str, Any]]:
    """Each item's effective hourly series in Divine and Exalted Orbs and its volumes within the window.

    Rows from a day before the window are read too, so a category that was found unchanged early in
    the window can carry its last stored value forward (economy_snapshots.effective_series).
    """
    path = economy_snapshots.db_path()
    if not path.is_file():
        return {}
    with contextlib.closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            """SELECT fetched_at, category, name, value_exalted, divine_rate, volume FROM prices
               WHERE league = ? AND resolution = 'hourly' AND category NOT LIKE 'Stash:%'
                 AND fetched_at BETWEEN ? AND ? AND value_exalted > 0 AND divine_rate > 0
               ORDER BY fetched_at""",
            (league, int(since - DAY), int(until)),
        ).fetchall()
        check_rows = connection.execute(
            "SELECT category, checked_at, changed FROM checks WHERE league = ? AND checked_at BETWEEN ? AND ?",
            (league, int(since - DAY), int(until)),
        ).fetchall()
    checks: dict[str, list[tuple[float, bool]]] = {}
    for check in check_rows:
        checks.setdefault(check["category"], []).append((float(check["checked_at"]), bool(check["changed"])))
    raw: dict[tuple[str, str], dict[str, list]] = {}
    for row in rows:
        entry = raw.setdefault((row["name"], row["category"]),
                               {"divine": [], "exalted": [], "volume": [], "volumes": []})
        when = float(row["fetched_at"])
        entry["divine"].append((when, row["value_exalted"] / row["divine_rate"]))
        entry["exalted"].append((when, row["value_exalted"]))
        if row["volume"] is not None:
            entry["volumes"].append((when, float(row["volume"])))
            if when >= since:
                entry["volume"].append(row["volume"])
    items: dict[str, dict[str, Any]] = {}
    for (name, category), entry in raw.items():
        if name in items:
            continue  # an item listed in two categories keeps the first one read
        series = {}
        for unit in ("divine", "exalted", "volumes"):
            points = economy_snapshots.effective_series(entry[unit], checks.get(category, []))
            series[unit] = [point for point in points if since <= point[0] <= until]
        items[name] = {"category": category, **series, "volume": entry["volume"]}
    return items


def _percentile(values: list[float], percent: float) -> float:
    """The percentile of the values, interpolated between the two nearest ranks."""
    ordered = sorted(values)
    position = (len(ordered) - 1) * percent / 100
    low = math.floor(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def typical_move(points: list[Point], hours: float = MOVE_HOURS, tolerance: float = MOVE_TOLERANCE,
                 percent: float = MOVE_PERCENTILE) -> float | None:
    """The percentile of |value(t + hours) / value(t) - 1| over the series, as a fraction."""
    times = [point[0] for point in points]
    moves = []
    for when, value in points:
        index = bisect.bisect_right(times, when + hours * HOUR) - 1
        if index < 0 or when + hours * HOUR - times[index] > tolerance or times[index] <= when or value <= 0:
            continue
        moves.append(abs(points[index][1] / value - 1))
    return _percentile(moves, percent) if len(moves) >= 2 else None


def hour_cycle(points: list[Point]) -> dict[str, Any] | None:
    """economy_cycles' hour-of-day profile: cheapest and dearest UTC hour against a centred 24-hour mean."""
    result = economy_cycles.profile(economy_cycles.deviations(points, 12 * HOUR, 12), economy_cycles._hour,
                                    [f"{hour:02d}:00 UTC" for hour in range(24)])
    if "swingPct" not in result:
        return None
    return {key: result[key] for key in ("cheapest", "dearest", "swingPct", "noisePct")} | {"significant": result["found"]}


def measure(points: list[Point], min_points: int = MIN_POINTS) -> dict[str, Any] | None:
    """Typical three-hour move, hour-of-day cycle and the current value against its 24-hour median.

    None when the series has fewer than min_points readings.
    """
    if len(points) < min_points:
        return None
    current_at, current = points[-1]
    day = [value for when, value in points if when >= current_at - DAY]
    median = economy_snapshots.median(day)
    versus = economy_snapshots.change_pct(current, median)
    move = typical_move(points)
    cycle = hour_cycle(points)
    # Information only: buying items below their recent median lost money in the first week of
    # Forbidden Rites (median -3.7% a trade, 44% wins), so it is not presented as a suggestion.
    if versus is None:
        signal = "no 24-hour median"
    elif versus < 0:
        signal = f"below its 24-hour median by {abs(versus):g}%"
    elif versus > 0:
        signal = f"above its 24-hour median by {versus:g}%"
    else:
        signal = "at its 24-hour median"
    return {
        "readings": len(points),
        "days": round((current_at - points[0][0]) / DAY, 1),
        "move3hPct": round(move * 100, 2) if move is not None else None,
        "cycle": cycle,
        "current": _sig(current, 5),
        "currentAt": economy.utc_stamp(current_at),
        "dayMedian": _sig(median, 5),
        "vsDayMedianPct": versus,
        "signal": signal,
    }


def _score(stats: dict[str, Any]) -> float:
    """The larger of the typical three-hour move and the cycle's swing, as a fraction."""
    move = (stats["move3hPct"] or 0.0) / 100
    swing = (stats["cycle"] or {}).get("swingPct", 0.0) / 100
    return max(move, swing)


def _has_reading(items: dict[str, dict[str, Any]], moment: float) -> bool:
    """Whether the series already reach back to moment (else momentum reads a longer window itself)."""
    return any(entry["divine"] and entry["divine"][0][0] <= moment for entry in items.values())


def _ratio(numerator: list[Point], denominator: list[Point]) -> list[Point]:
    """numerator / denominator at the times both have a reading."""
    below = dict(denominator)
    return [(when, value / below[when]) for when, value in numerator if below.get(when)]


def league_day(league: str, now: float) -> int | None:
    """Days since the league launched (launch day is 0): its known start, else the cached league age."""
    start = economy_history.KNOWN_STARTS.get(league)
    if start is None:
        age = economy_history.league_age()
        return age["day"] if age and age.get("league") == league else None
    today = datetime.fromtimestamp(now, timezone.utc).date()
    day = (today - date.fromisoformat(start)).days
    return day if day >= 0 else None


def _momentum_line(name: str, category: str, rise: float, volume_then: float, volume_now: float,
                   day: int | None) -> dict[str, Any]:
    return {
        "item": name,
        "category": category,
        "risePct": round(rise * 100, 2),
        "volumeDivine": round(min(volume_then, volume_now), 1),
        "leagueDay": day,
        "weekOne": day is not None and day <= WEEK_ONE,
    }


def momentum(league: str, now: float, items: dict[str, dict[str, Any]] | None = None,
             min_rise: float = MOMENTUM_RISE, min_volume: float = MIN_VOLUME,
             hours: float = MOMENTUM_HOURS) -> dict[str, Any]:
    """Items whose Divine value rose by min_rise or more over the last `hours`, liquid at both ends.

    Reads the hourly store; when no item there has a reading that old, the league's daily archive
    (its last point against the point two days earlier). Sorted by the rise.
    """
    day = league_day(league, now)
    if items is None:
        items = _store_series(league, now - hours * HOUR - DAY, now)
    found, covered = [], 0
    for name, entry in items.items():
        if name == economy_cycles.DIVINE:
            continue
        current = economy_snapshots.value_at(entry["divine"], now, economy_snapshots.CURRENT_MAX_AGE)
        earlier = economy_snapshots.value_at(entry["divine"], now - hours * HOUR, economy_snapshots.EARLIER_TOLERANCE)
        if not current or not earlier:
            continue
        covered += 1
        volume_now = economy_snapshots.value_at(entry["volumes"], now, economy_snapshots.CURRENT_MAX_AGE) or 0.0
        volume_then = economy_snapshots.value_at(entry["volumes"], now - hours * HOUR, economy_snapshots.EARLIER_TOLERANCE) or 0.0
        rise = current / earlier - 1
        if rise >= min_rise and min(volume_now, volume_then) >= min_volume:
            found.append(_momentum_line(name, entry["category"], rise, volume_then, volume_now, day))
    source = "hourly store"
    if not covered:
        source = "daily archive"
        archive = economy_history.load(league) or {}
        span = max(1, round(hours / 24))
        for name, item in (archive.get("items") or {}).items():
            points = {row[0]: row for row in item.get("points") or [] if row[1]}
            if not points or name == economy_cycles.DIVINE:
                continue
            last = max(points)
            earlier_day = (date.fromisoformat(last) - timedelta(days=span)).isoformat()
            if earlier_day not in points:
                continue
            covered += 1
            new, old = points[last], points[earlier_day]
            volume_now = new[2] if len(new) > 2 and new[2] is not None else 0.0
            volume_then = old[2] if len(old) > 2 and old[2] is not None else 0.0
            rise = new[1] / old[1] - 1
            if rise >= min_rise and min(volume_now, volume_then) >= min_volume:
                found.append(_momentum_line(name, item.get("category") or "", rise, volume_then, volume_now, day))
    found.sort(key=lambda line: -line["risePct"])
    result: dict[str, Any] = {"source": source, "hours": hours, "minRisePct": round(min_rise * 100, 2),
                              "leagueDay": day, "items": found, "note": MOMENTUM_NOTE}
    if not covered:
        result["reason"] = f"No price of {league} from {hours:g} hours ago, in the hourly store or the daily archive."
    return result


def seasonal(day: int | None, horizon: int = SEASONAL_HORIZON, min_gain: float = SEASONAL_GAIN,
             min_volume: float = MIN_VOLUME) -> dict[str, Any]:
    """Items that gained min_gain or more against the Divine Orb from league day `day` to day + horizon
    in every archived league with data for them (economy_coach's smoothed per-league curves).

    An item is left out when it traded under min_volume Divine Orbs a day in any of those leagues.
    Sorted by the smaller gain, so the most consistent come first.
    """
    from . import economy_coach

    base: dict[str, Any] = {"day": day, "horizon": horizon, "minGainPct": round(min_gain * 100, 2), "items": [],
                            "note": SEASONAL_NOTE}
    if day is None:
        return {**base, "leagues": [], "reason": "The league day is unknown, so archived leagues cannot be lined up."}
    m = economy_coach.model()
    leagues = [league.league for league in m.leagues]
    found = []
    for name in sorted({name for league in m.leagues for name in league.items}):
        if name in (economy_cycles.DIVINE, EXALTED):
            continue
        gains: dict[str, float] = {}
        thin = False
        category = ""
        for league in m.leagues:
            item = league.items.get(name)
            start = economy_coach._at(item["divine"], day) if item else None
            end = economy_coach._at(item["divine"], day + horizon) if item else None
            if item is None or not start or end is None:
                continue
            if (item["volume"] or 0.0) < min_volume:
                thin = True
                break
            category = item["category"]
            gains[league.league] = end / start - 1
        if thin or not gains or min(gains.values()) < min_gain:
            continue
        found.append({"item": name, "category": category, "minGainPct": round(min(gains.values()) * 100, 2),
                      "gainPct": {league: round(gain * 100, 2) for league, gain in gains.items()},
                      "leagues": len(gains)})
    found.sort(key=lambda line: -line["minGainPct"])
    result = {**base, "leagues": leagues, "items": found}
    if not leagues:
        result["reason"] = "The price archive has no league long enough to compare with."
    return result


def temporal(
    league: str | None = None,
    min_spread: float = MIN_SPREAD,
    min_volume: float = MIN_VOLUME,
    max_items: int = MAX_ITEMS,
    *,
    days: float = DAYS,
    now: float | None = None,
) -> dict[str, Any]:
    """Items whose hourly price moves or cycles by at least min_spread, from the hourly store.

    league defaults to the current league (between leagues, the league the store saw last). Never
    fetches from poe.ninja.
    """
    now = time.time() if now is None else now
    league = economy_snapshots._pulse_league(league) or economy_snapshots.STANDARD
    day = league_day(league, now)
    since = now - days * DAY
    items = _store_series(league, since, now)
    found, scanned, short, quiet = [], 0, 0, 0
    most = 0
    for name, entry in items.items():
        divine_orb = name == economy_cycles.DIVINE
        volume = statistics.median(entry["volume"]) if entry["volume"] else 0.0
        if not divine_orb and volume < min_volume:
            quiet += 1
            continue
        unit = "exalted" if divine_orb else "divine"
        most = max(most, len(entry[unit]))
        stats = measure(entry[unit])
        if stats is None:
            short += 1
            continue
        scanned += 1
        if _score(stats) < min_spread:
            continue
        found.append({"item": name, "category": entry["category"], "unit": unit,
                      "medianVolumeDivine": None if divine_orb else round(volume, 1), **stats})
    found.sort(key=lambda line: -_score(line))

    chaos, exalted = items.get(CHAOS), items.get(EXALTED)
    ratio = _ratio(chaos["divine"], exalted["divine"]) if chaos and exalted else []
    pair_stats = measure(ratio)
    if pair_stats is not None:
        chaos_exalted: dict[str, Any] = {"unit": "Exalted per Chaos", **pair_stats,
                                         "reportable": _score(pair_stats) >= min_spread}
    else:
        chaos_exalted = {"unit": "Exalted per Chaos", "readings": len(ratio),
                         "reason": f"Needs {MIN_POINTS} hourly readings of both the Chaos Orb and the Exalted Orb "
                                   f"in the last {days:g} days; the store has {len(ratio)}."}
    result: dict[str, Any] = {
        "kind": "temporal",
        "league": league,
        "window": {"days": days, "from": economy.utc_stamp(since), "to": economy.utc_stamp(now)},
        "minSpreadPct": round(min_spread * 100, 2),
        "minVolumeDivine": min_volume,
        "scanned": scanned,
        "tooFewReadings": short,
        "tooThin": quiet,
        "found": len(found),
        "items": found[:max(0, max_items)],
        "chaosExalted": chaos_exalted,
        "leagueDay": day,
        "momentum": momentum(league, now, items if _has_reading(items, now - MOMENTUM_HOURS * HOUR) else None,
                             min_volume=min_volume),
        "seasonal": seasonal(day, min_volume=min_volume),
        "notes": TEMPORAL_NOTES,
    }
    if not scanned:
        if not items:
            result["reason"] = (f"The hourly store has no readings of {league} in the last {days:g} days. It fills "
                                "while the companion runs, or with `poe2 economy snapshots run`.")
        else:
            result["reason"] = (f"Not enough hourly data yet: the scan needs {MIN_POINTS} hourly readings per item "
                                f"in the last {days:g} days, and the most any item trading at least "
                                f"{min_volume:g} Divine Orbs a day has is {most}. A league that has just "
                                "started, or a companion that has not been running, has too few.")
    return result


# Background scan ----------------------------------------------------------------------

_latest: dict[str, Any] | None = None
_latest_lock = threading.Lock()


def scan_path() -> Path:
    return economy_history.economy_dir() / "arbitrage.json"


def load_scan() -> dict[str, Any] | None:
    """The last stored scan ({scannedAt, league, spot, temporal}), or None when there is none."""
    try:
        data = json.loads(scan_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def latest_scan() -> dict[str, Any] | None:
    """The newest scan: the one this process ran last, else the stored one (from before a restart)."""
    with _latest_lock:
        if _latest is not None:
            return _latest
    return load_scan()


def scan_enabled() -> bool:
    """The economy.arbitrage_scan setting (off when the settings cannot be read)."""
    from . import settings

    try:
        return bool(settings.get("economy.arbitrage_scan"))
    except Exception:  # noqa: BLE001 - an unreadable setting must not break the caller
        return False


def run_scan(league: str | None = None, now: float | None = None, *,
             spot_scan: Callable[..., dict[str, Any]] | None = None) -> dict[str, Any]:
    """Run the spot scan and the temporal scan with default thresholds, store the result and return it."""
    global _latest
    now = time.time() if now is None else now
    spot_result = (spot_scan or spot)(league, now=now)
    scan = {
        "scannedAt": economy.utc_stamp(now),
        "league": spot_result.get("league"),
        "spot": spot_result,
        "temporal": temporal(spot_result.get("league"), now=now),
    }
    path = scan_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".json.part")
    partial.write_text(json.dumps(scan), encoding="utf-8")
    partial.replace(path)
    with _latest_lock:
        _latest = scan
    return scan


class BackgroundScan:
    """Runs run_scan on a thread of its own after each successful hourly snapshot.

    trigger() never blocks: it starts at most one scan per snapshot (by league and fetch time), and
    none while one is still running. A failed scan is logged and the previous result stays. The
    economy.arbitrage_scan setting is read on every trigger, so turning it off takes effect at once.
    on_done, when given, is called after each scan, failed or not.
    """

    def __init__(self, scan: Callable[[str | None], Any] = run_scan, on_done: Callable[[], None] | None = None,
                 enabled: Callable[[], bool] = scan_enabled) -> None:
        self._scan = scan
        self._on_done = on_done
        self._enabled = enabled
        self._lock = threading.Lock()
        self._running = False
        self._last_snapshot: tuple[Any, Any] | None = None
        self.thread: threading.Thread | None = None

    def trigger(self, snapshot: dict[str, Any] | None) -> bool:
        """Start a scan for a successful snapshot result; whether one was started."""
        if not snapshot or not snapshot.get("ok"):
            return False
        try:
            if not self._enabled():
                return False
        except Exception:  # noqa: BLE001
            return False
        key = (snapshot.get("league"), snapshot.get("fetchedAt"))
        with self._lock:
            if self._running or key == self._last_snapshot:
                return False
            self._running = True
            self._last_snapshot = key
        self.thread = threading.Thread(target=self._run, args=(snapshot.get("league"),), name="arbitrage-scan", daemon=True)
        self.thread.start()
        return True

    def _run(self, league: str | None) -> None:
        try:
            self._scan(league)
        except Exception:  # noqa: BLE001 - a failed scan keeps the previous result
            logger.exception("Arbitrage scan failed; the previous result is kept")
        finally:
            with self._lock:
                self._running = False
        if self._on_done is not None:
            try:
                self._on_done()
            except Exception:  # noqa: BLE001
                logger.exception("Arbitrage scan callback failed")


# Entry point --------------------------------------------------------------------------


def arbitrage(kind: str = "spot", league: str | None = None, min_spread: float = MIN_SPREAD,
              min_volume: float | None = None, max_items: int = MAX_ITEMS,
              min_volume_exalted: float = MIN_VOLUME_EXALTED, min_loop_gain: float = MIN_LOOP_GAIN) -> dict[str, Any]:
    """The CLI's `poe2 economy arbitrage KIND` and the MCP tool economy_arbitrage.

    min_volume (Divine Orbs a day), when given, overrides the spot scan's min_volume_exalted; the
    temporal scan uses it as its liquidity bar, MIN_VOLUME Divine Orbs when it is not given. kind
    "exchange" runs the spot scan and returns exchange_trades.build's lists instead: Exalted and
    Chaos three-way trades, busy items near a small Chaos ratio, and Greater and Perfect orbs
    against three of the tier below.
    """
    if (min_spread < 0 or min_loop_gain < 0 or min_volume_exalted < 0 or (min_volume is not None and min_volume < 0)
            or max_items < 1):
        raise ValueError("Spreads, gains and volumes must not be negative, and max_items must be at least 1.")
    if kind in ("spot", "exchange"):
        result = spot(league, min_spread, min_volume, max_items, min_volume_exalted=min_volume_exalted,
                      min_loop_gain=min_loop_gain)
        if kind == "exchange":
            from . import exchange_trades

            return {"kind": "exchange", **exchange_trades.build(
                {"scannedAt": economy.utc_stamp(time.time()), "league": result.get("league"), "spot": result})}
        for key in ("exchange", "currencyValues"):  # raw inputs for the exchange page, too long to show
            result.pop(key, None)
        return result
    if kind == "temporal":
        return temporal(league, min_spread, MIN_VOLUME if min_volume is None else min_volume, max_items)
    raise ValueError("kind must be 'spot', 'temporal' or 'exchange'.")
