"""Exchange trades: currency trades that come from how the in-game exchange prices things.

Two kinds of lead, both read from the last arbitrage scan (arbitrage.run_scan), so building them
asks no market.

Exalted and Chaos. The exchange takes whole-number ratios, such as 1:3 or 2:7. The Chaos Orb is
worth far more than the Exalted Orb, so a cheap item's price in Chaos sits on a coarse grid of
small ratios while its price in Exalted can be almost exact. When an item's Chaos price, converted
at the market's own Chaos-to-Exalted rate, differs from its Exalted price, a three-way trade pays:
buy the item with Exalted, sell it for Chaos and convert the Chaos back to Exalted, or the other way
around. Good candidates trade a lot on both legs and have a Chaos price close to a small ratio, so
the gap keeps coming back. Each row says which way to trade, the gap, the gap left after
FEE_ALLOWANCE for the gold fee, the thinner leg's daily volume and the nearest small ratio in Chaos.

Breaking down. A Greater or Perfect currency orb can be broken into DISENCHANT_YIELD orbs of the
tier below. When the higher tier costs less than that many of the lower tier, buying the higher
tier, breaking it and selling the lower orbs pays. Each row gives both values and the gain.

These are poe.ninja averages, not a live order book: the gold fee and the order book's depth decide
whether a gap is real, so every row is a lead to check in game.
"""

from __future__ import annotations

import math
from typing import Any, Iterable

FEE_ALLOWANCE = 0.02  # a gap must beat this share of the trade to pay the gold fee on three trades
NEAR_ROUND = 0.03  # a Chaos price within this share of a small ratio counts as near round
MAX_TERM = 10  # the largest number on either side of a "small" ratio
SUSPECT_GAIN = 0.5  # a gap above this (50%) is a stale or thin listing, not a rounding gap
DISENCHANT_YIELD = 3  # lower-tier orbs from breaking down one Greater or Perfect orb
LIMIT = 25  # rows per list
CAVEAT = ("poe.ninja averages, not a live order book: the gold fee and the order book's depth decide "
          "whether a gap is real. Check each trade in game first.")


def simple_ratio(chaos_per_item: float | None, max_term: int = MAX_TERM) -> dict[str, Any] | None:
    """The small whole-number ratio (items : Chaos) nearest a Chaos price: at most max_term items,
    and at most max_term Chaos or one more than the price, so a dear item reads "1 : 14".

    Returns {items, chaos, words ("2 : 7"), offPct}: offPct is how far the price lies from that
    ratio, in percent of the ratio. None for a price that is missing or not positive.
    """
    if not chaos_per_item or chaos_per_item <= 0 or not math.isfinite(chaos_per_item):
        return None
    best: tuple[float, int, int] | None = None
    for items in range(1, max_term + 1):
        for chaos in range(1, max(max_term, math.ceil(chaos_per_item) + 1) + 1):
            if math.gcd(items, chaos) != 1:
                continue
            ratio = chaos / items
            off = abs(chaos_per_item / ratio - 1)
            if best is None or off < best[0] - 1e-12:
                best = (off, items, chaos)
    assert best is not None  # 1 : 1 is always a candidate
    off, items, chaos = best
    return {"items": items, "chaos": chaos, "words": f"{items} : {chaos}", "offPct": round(off * 100, 2)}


def exalted_chaos(items: Iterable[dict[str, Any]], units: dict[str, float], *,
                  fee: float = FEE_ALLOWANCE, min_volume: float = 0.0, keep_suspect: bool = False) -> list[dict[str, Any]]:
    """Three-way trades between the Exalted Orb, an item and the Chaos Orb.

    items are the scan's exchange rows ({item, category, rates, volumes}, rates in currency per item,
    volumes in Divine Orbs a day per pair); units are each base currency per Divine Orb. The gap is
    the item's Chaos price in Exalted (at the market rate) over its Exalted price, minus one: above
    zero, buy with Exalted and sell for Chaos; below zero, buy with Chaos and sell for Exalted. The
    gain is the return on the money that goes in. Rows whose thinner leg trades under min_volume are
    left out, and so are gains over SUSPECT_GAIN (stale or thin listings) unless keep_suspect. A
    Chaos price counts as near round only up to MAX_TERM Chaos: above that a step of one Chaos is a
    small share of the price. Sorted by edge (gain after fee) times the thinner leg's volume.
    """
    exalted_per_chaos = units["exalted"] / units["chaos"]
    rows = []
    for entry in items:
        name = entry.get("item")
        if name in ("Chaos Orb", "Exalted Orb", "Divine Orb"):
            continue
        rates, volumes = entry.get("rates") or {}, entry.get("volumes") or {}
        exalted, chaos = rates.get("exalted"), rates.get("chaos")
        if not exalted or not chaos or exalted <= 0 or chaos <= 0:
            continue
        volume = min(volumes.get("exalted") or 0.0, volumes.get("chaos") or 0.0)
        if volume < min_volume:
            continue
        chaos_in_exalted = chaos * exalted_per_chaos
        gap = chaos_in_exalted / exalted - 1
        if gap >= 0:
            gain, way = gap, "Buy with Exalted, sell for Chaos, turn the Chaos back into Exalted"
            route = f"Exalted -> {name} -> Chaos -> Exalted"
        else:
            gain, way = exalted / chaos_in_exalted - 1, "Turn Exalted into Chaos, buy with Chaos, sell for Exalted"
            route = f"Exalted -> Chaos -> {name} -> Exalted"
        if gain > SUSPECT_GAIN and not keep_suspect:
            continue
        edge = gain - fee
        ratio = simple_ratio(chaos)
        rows.append({
            "item": name,
            "category": entry.get("category"),
            "route": route,
            "way": way,
            "exaltedPrice": _sig(exalted),
            "chaosPrice": _sig(chaos),
            "chaosInExalted": _sig(chaos_in_exalted),
            "gainPct": round(gain * 100, 2),
            "edgePct": round(edge * 100, 2),
            "volumeDivine": round(volume, 1),
            "chaosRatio": ratio,
            "nearRound": bool(ratio and chaos <= MAX_TERM and ratio["offPct"] <= NEAR_ROUND * 100),
            "suspect": gain > SUSPECT_GAIN,
            "score": _sig(max(edge, 0.0) * volume),
            "pays": edge > 0,
        })
    rows.sort(key=lambda row: (-(row["score"] or 0), -row["volumeDivine"]))
    return rows


def lower_tier(name: str, names: Iterable[str]) -> str | None:
    """The orb one tier below a Greater or Perfect orb, when that orb is priced: Perfect X gives
    Greater X; Greater X gives X, else Lesser X (the Jeweller's Orbs have no plain tier)."""
    known = set(names)
    if name.startswith("Perfect "):
        lower = "Greater " + name[len("Perfect "):]
        return lower if lower in known else None
    if name.startswith("Greater "):
        base = name[len("Greater "):]
        for lower in (base, "Lesser " + base):
            if lower in known:
                return lower
    return None


def disenchant(values: dict[str, dict[str, Any]], units: dict[str, float] | None = None, *,
               yield_count: int = DISENCHANT_YIELD, fee: float = FEE_ALLOWANCE) -> list[dict[str, Any]]:
    """Greater and Perfect orbs priced against yield_count orbs of the tier below.

    values maps an item name to {divine, volume} (Divine value and Divine Orbs traded a day). gainPct
    is what breaking one down and selling the lower orbs returns over its price; pays means it beats
    fee after the extra trade. Sorted by gain, the best first. Values in Exalted when units are given.
    """
    rows = []
    exalted_per_divine = (units or {}).get("exalted")
    for name, value in values.items():
        lower = lower_tier(name, values)
        if lower is None:
            continue
        high, low = value.get("divine") or 0.0, values[lower].get("divine") or 0.0
        if high <= 0 or low <= 0:
            continue
        back = yield_count * low
        gain = back / high - 1
        rows.append({
            "item": name,
            "lower": lower,
            "yield": yield_count,
            "words": f"{name} -> {yield_count} x {lower}",
            "priceDivine": _sig(high),
            "lowerDivine": _sig(low),
            "priceExalted": _sig(high * exalted_per_divine) if exalted_per_divine else None,
            "lowerExalted": _sig(low * exalted_per_divine) if exalted_per_divine else None,
            "gainPct": round(gain * 100, 2),
            "edgePct": round((gain - fee) * 100, 2),
            "volumeDivine": round(value.get("volume") or 0.0, 1),
            "lowerVolumeDivine": round(values[lower].get("volume") or 0.0, 1),
            "pays": gain - fee > 0,
        })
    rows.sort(key=lambda row: -row["gainPct"])
    return rows


def build(scan: dict[str, Any] | None, *, limit: int = LIMIT) -> dict[str, Any]:
    """The Exchange page's data from a stored arbitrage scan ({scannedAt, league, spot}).

    threeWay: Exalted and Chaos trades that pay after the fee allowance, without the suspect ones
    (gains over SUSPECT_GAIN, counted in suspectCount); watch: busy items whose
    Chaos price sits near a small ratio but that do not pay now, worth a look at the order book;
    disenchant: Greater and Perfect orbs against the tier below. reason says why the lists are empty.
    """
    result: dict[str, Any] = {"threeWay": [], "watch": [], "disenchant": [], "suspectCount": 0, "league": None, "scannedAt": None,
                              "feeAllowancePct": FEE_ALLOWANCE * 100, "nearRoundPct": NEAR_ROUND * 100,
                              "disenchantYield": DISENCHANT_YIELD, "caveat": CAVEAT}
    spot = (scan or {}).get("spot") or {}
    units = spot.get("units")
    if not scan or not units:
        result["reason"] = ("No scan with exchange data yet: the next one runs after the hourly price snapshot, "
                            "or run `poe2 economy arbitrage exchange`.")
        return result
    result.update(league=scan.get("league"), scannedAt=scan.get("scannedAt"),
                  exaltedPerChaos=_sig(units["exalted"] / units["chaos"]),
                  minVolumeDivine=spot.get("minVolumeDivine"))
    rows = exalted_chaos(spot.get("exchange") or [], units, min_volume=spot.get("minVolumeDivine") or 0.0,
                         keep_suspect=True)
    result["suspectCount"] = sum(row["suspect"] for row in rows)
    rows = [row for row in rows if not row["suspect"]]
    result["threeWay"] = [row for row in rows if row["pays"]][:limit]
    watch = [row for row in rows if not row["pays"] and row["nearRound"]]
    watch.sort(key=lambda row: -row["volumeDivine"])
    result["watch"] = watch[:limit]
    result["disenchant"] = disenchant(spot.get("currencyValues") or {}, units)[:limit]
    if not any(result[key] for key in ("threeWay", "watch", "disenchant")):
        result["reason"] = "Nothing in the last scan: no gap beats the fee allowance and no busy item sits near a small ratio."
    return result


def _sig(value: float | None, digits: int = 4) -> float | None:
    if value is None or value == 0 or not math.isfinite(value):
        return value
    return float(f"{value:.{digits}g}")
