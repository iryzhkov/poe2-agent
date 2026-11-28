"""Sell in bands: today's saved trade-study tiers as stash-search cards, highest price first.

Nothing here makes a market request. The tiers come from the saved studies (trade_study.sell_tiers);
this module only decides which of them are worth a band, how to name their prices and how fresh
they are. The lowest band lists at about 0.5 divine, written as a whole number of a smaller
currency at the study's exchange rate (stash_rules.yaml, section sell); cheaper tiers are not
banded. Searches that need individual pricing (jackpots, and probes too thin to band) come first as
"Check individually".
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from . import stash_rules, trade_study

# Item classes with bulk sell studies, and the study kind each one uses.
KINDS = {"Waystones": "waystones", "Tablet": "tablets", "Jewels": "jewels", "Rings": "rings", "Amulets": "amulets"}
CURRENCY_NAMES = {"exalted": "exalted", "chaos": "chaos", "divine": "divine"}


def _options() -> dict[str, Any]:
    return stash_rules.rules_data()["sell"]


def _nice(count: float) -> int:
    """A whole number that is easy to type in the price box: 7, 45, 210."""
    if count < 20:
        return max(1, round(count))
    if count < 100:
        return int(5 * round(count / 5))
    return int(10 * round(count / 10))


def floor(rates: dict[str, float] | None) -> dict[str, Any]:
    """The lowest band: about lowest_band_divine as a whole number of a smaller currency."""
    target = float(_options()["lowest_band_divine"])
    for currency in _options()["floor_currencies"]:
        rate = (rates or {}).get(currency)
        if rate:
            count = _nice(target / rate)
            return {"amount": count, "currency": currency, "priceDivine": round(count * rate, 4),
                    "label": f"{count} {CURRENCY_NAMES.get(currency, currency)}"}
    return {"amount": target, "currency": "divine", "priceDivine": target, "label": f"{target:g} divine"}


def price_label(divine: float | None, rates: dict[str, float] | None) -> str:
    """A price as the trade site would list it: whole or half divines from 1 divine, otherwise a whole
    number of the smaller currency."""
    if divine is None:
        return ""
    if divine >= 1 or not rates:
        return f"{round(divine * 2) / 2:g} divine"
    for currency in _options()["floor_currencies"]:
        if rates.get(currency):
            return f"{_nice(divine / rates[currency])} {CURRENCY_NAMES.get(currency, currency)}"
    return f"{divine:.2f} divine"


def freshness(date: str | None, now: datetime | None = None) -> dict[str, Any]:
    """How old a study is: fresh, aging or stale, with its age in hours."""
    if not date:
        return {"state": "none", "hours": None}
    try:
        when = datetime.fromisoformat(date.replace("Z", "+00:00"))
    except ValueError:
        return {"state": "none", "hours": None}
    hours = ((now or datetime.now(timezone.utc)) - when).total_seconds() / 3600
    state = "fresh" if hours < _options()["fresh_hours"] else "aging" if hours < _options()["stale_hours"] else "stale"
    return {"state": state, "hours": round(hours, 1)}


def variant_scopes(item_class: str, variant: str | None) -> tuple[str, str | None]:
    """The study kind and variant for a stash class and variant."""
    if item_class not in KINDS:
        raise ValueError(f"There are no sell bands for {item_class.lower()}. Choose one of {', '.join(KINDS)}")
    kind = KINDS[item_class]
    if not variant:
        return kind, None
    if kind == "tablets":
        return kind, variant.removesuffix(" Tablet")
    if kind == "waystones":
        return kind, variant.lower().removeprefix("tier ").removeprefix("t")
    return kind, variant


def bands(item_class: str, variant: str | None = None, *, now: datetime | None = None,
          league: str | None = None) -> dict[str, Any]:
    """Sell bands for a class (and variant) from the saved studies, highest price first."""
    kind, study_variant = variant_scopes(item_class, variant)
    saved = trade_study.sell_tiers(kind, study_variant, league=league)
    groups = []
    for target in saved["targets"]:
        study = target["study"]
        rates = {"exalted": study.get("exaltedRate"), "alch": study.get("alchemyRate")} if study else {}
        rates = {key: value for key, value in rates.items() if value}
        lowest = floor(rates)
        fresh = freshness(study["date"] if study else None, now)
        cards, cheaper, individual = [], [], []
        for jackpot in target["jackpots"]:
            individual.append({"id": f"{target['id']}:jackpot:{jackpot['id']}", "kind": "jackpot",
                               "title": jackpot["name"], "regex": jackpot["regex"],
                               "hint": price_label(jackpot.get("sampledPriceDivine"), rates)})
        for index, tier in enumerate(study["tiers"] if study else []):
            if not tier.get("regex"):
                if tier.get("manualProbes"):
                    individual.append({"id": f"{target['id']}:manual", "kind": "manual",
                                       "title": "Price individually", "regex": None,
                                       "hint": ", ".join(tier["manualProbes"][:6])})
                continue
            price = tier.get("priceDivine")
            if price is None or price < lowest["priceDivine"] * 0.9:
                cheaper.append(tier["name"])
                continue
            samples, depth = tier.get("samples", 0), tier.get("depth")
            cards.append({
                "id": f"{target['id']}:{index}", "target": target["id"], "index": index, "date": study["date"],
                "title": f"List at {price_label(price, rates)}", "band": tier.get("step"),
                "name": tier["name"], "regex": tier["regex"], "length": len(tier["regex"]),
                "priceDivine": price, "listAt": price_label(price, rates),
                "confidence": f"{samples} listings sampled" + (f" of {depth} on the market" if depth else ""),
                "freshness": fresh,
            })
        groups.append({
            "target": target["id"], "name": target["name"], "enabled": target["enabled"],
            "studied": study["date"] if study else None, "freshness": fresh, "floor": lowest,
            "individual": individual, "bands": cards,
            "notBanded": cheaper,
            "note": (f"{len(cheaper)} cheaper tier{'s are' if len(cheaper) != 1 else ' is'} not banded "
                     f"(below {lowest['label']}).") if cheaper else "",
        })
    return {"itemClass": item_class, "variant": variant, "league": saved["league"], "progress": saved["progress"],
            "groups": groups}


def find(item_class: str, variant: str | None, card_id: str) -> dict[str, Any]:
    """One band or individual search by its id, from the current saved studies."""
    for group in bands(item_class, variant)["groups"]:
        for card in (*group["individual"], *group["bands"]):
            if card["id"] == card_id:
                if not card.get("regex"):
                    raise ValueError("This one needs individual pricing; there is no search to copy")
                return card
    raise ValueError("That sell band changed. Refresh the bands to copy.")
