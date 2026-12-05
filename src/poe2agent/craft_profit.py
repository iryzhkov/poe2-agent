"""Which crafts are worth making: what builds wear, what such an item sells for, what it costs to make.

Demand comes from Path of Building exports, because poe.ninja does not let tools read its characters.
Prices come from the official trade site. Costs come from simulating a recipe, a list of currency
steps, with the same modifier weights craft_odds uses.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter, defaultdict
from math import sqrt
from statistics import median, quantiles
from types import SimpleNamespace
from typing import Any

from . import craft_sim, craft_words, economy, paths, trade_study
from ._lock import file_lock
from .bridge import PobBridge
from .craft_sim import Buy, Want, template
from .crafting_tools import CraftItem, rules
from .gamedata import clean_text
from .service import Session, _atomic_write
from .trade_client import TradeClient, TradeError

Row = dict[str, Any]

_VALUE = re.compile(r"[-+]?\d+(?:\.\d+)?")
MAX_SOURCES = 30
SIM_SECONDS = 4.0
# Fewer finished items than this make the cost too uncertain to rank.
MIN_FINISHED = 25
FEW_LISTINGS = 10
SHOWN_WAYS = 5
# What a plain base is worth when nobody lists one, in Divine Orbs.
WHITE_PRICE = 0.02
CATEGORIES = {
    "Body Armour": "armour.chest", "Helmet": "armour.helmet", "Gloves": "armour.gloves", "Boots": "armour.boots",
    "Shield": "armour.shield", "Buckler": "armour.buckler", "Focus": "armour.focus", "Quiver": "armour.quiver",
    "One Hand Mace": "weapon.onemace", "Two Hand Mace": "weapon.twomace", "Warstaff": "weapon.warstaff",
    "Spear": "weapon.spear", "Bow": "weapon.bow", "Crossbow": "weapon.crossbow", "Talisman": "weapon.talisman",
    "Wand": "weapon.wand", "Staff": "weapon.staff", "Sceptre": "weapon.sceptre", "Flail": "weapon.flail",
    "Ring": "accessory.ring", "Amulet": "accessory.amulet", "Belt": "accessory.belt", "Jewel": "jewel",
}
ASSUMPTIONS = [
    "Odds use Craft of Exile's estimated weights. Corruption, recombination and essences with a random modifier are not simulated.",
    "Of the three desecration choices, one is taken to be an Abyssal modifier (all equally likely) and two to be ordinary "
    "ones. The game does not publish these odds.",
    "Desecrated modifiers are never fractured. An item takes one essence modifier and one desecrated modifier.",
    "The bought base has the price of the cheapest listed ones with the named modifiers, and random other modifiers.",
    "profitAtWorst allows for the luck of the simulation, not for wrong weights or a moving market.",
    "A miss counts as a total loss. Selling or reusing failed items would lower the cost.",
    "A base nobody lists is priced at what rolling it yourself would cost.",
    "The sale price is the lowest asking price three sellers agree on now, or else the second cheapest. Items sell slower and lower than asked, and your own "
    "listings push the price down.",
    "Crafting time is not priced. uses shows how many currency clicks one finished item takes.",
]


def _level(line: str) -> float:
    values = [abs(float(value)) for value in _VALUE.findall(clean_text(line))]
    return sum(values) / len(values) if values else 0.0


# Demand ------------------------------------------------------------------------------------------

def worn(session: Session, game, source: str) -> list[Row]:
    """Equipment of one build with its rolled modifiers."""
    session.load(source)
    found = []
    for item in session.call("items")["items"]:
        try:
            item_class = game.base_by_name(item["base"])[1]["item_class"]
        except KeyError:
            continue
        if item_class not in CATEGORIES:
            continue
        lines = []
        if item["rarity"] == "RARE":
            lines = [row["line"] for row in session.call("parse_item", text=item["raw"])["modLines"] if row["kind"] == "explicit"]
        found.append({"class": item_class, "base": item["base"], "rarity": item["rarity"],
                      "name": item["title"] or item["name"], "lines": lines})
    return found


def summarise(builds: list[list[Row]], item_class: str | None = None) -> list[Row]:
    """Per item class, how often builds wear a unique, which bases they use and which modifiers they share."""
    groups: dict[str, list[Row]] = defaultdict(list)
    for items in builds:
        for item in items:
            if item_class in (None, item["class"]):
                groups[item["class"]].append(item)
    result = []
    for name, items in groups.items():
        rares = [item for item in items if item["rarity"] == "RARE"]
        levels: dict[str, list[float]] = defaultdict(list)
        pairs: Counter = Counter()
        for item in rares:
            # The same line twice on one item is one modifier plus, for example, a desecrated one.
            rolled: dict[str, float] = defaultdict(float)
            for line in item["lines"]:
                rolled[template(line)] += _level(line)
            for key, value in rolled.items():
                levels[key].append(value)
            ordered = sorted(rolled)
            pairs.update((a, b) for index, a in enumerate(ordered) for b in ordered[index + 1:])
        modifiers = []
        for key, values in sorted(levels.items(), key=lambda row: (-len(row[1]), row[0])):
            usual = quantiles(values, n=4)[0] if len(values) > 1 else values[0]
            modifiers.append({"modifier": key, "share": round(len(values) / len(rares), 2), "lowQuarter": round(usual, 1),
                              "median": round(median(values), 1), "best": round(max(values), 1),
                              "want": f">={usual:g} {key}" if "#" in key else key})
        result.append({
            "itemClass": name, "worn": len(items), "rares": len(rares),
            "uniques": Counter(item["name"] for item in items if item["rarity"] == "UNIQUE").most_common(5),
            "bases": Counter(item["base"] for item in rares).most_common(5), "modifiers": modifiers[:12],
            "oftenTogether": [{"modifiers": list(pair), "items": count} for pair, count in pairs.most_common(6) if count > 1],
        })
    return sorted(result, key=lambda row: (-row["rares"], row["itemClass"]))


def demand(pob_dir, game, sources: list[str], item_class: str | None = None) -> Row:
    if not sources or len(sources) > MAX_SOURCES:
        raise ValueError(f"Give 1 to {MAX_SOURCES} builds as Path of Building codes, links or files.")
    if item_class and item_class not in CATEGORIES:
        item_class = game.item_class_name(item_class)
    builds, failed, names = [], [], []
    with PobBridge(pob_dir=pob_dir) as bridge:
        session = Session(bridge=bridge, persist=False)
        for index, source in enumerate(sources, 1):
            try:
                builds.append(worn(session, game, source))
                summary = session.call("summary")
                names.append({"build": index, "ascendancy": summary["character"].get("ascendancy"),
                              "level": summary["character"].get("level"), "mainSkill": (summary["mainSkill"] or {}).get("name")})
            except (RuntimeError, ValueError, OSError) as error:
                failed.append({"build": index, "error": str(error)})
    if not builds:
        raise ValueError("None of the builds could be read. " + failed[0]["error"])
    return {"builds": names, "failed": failed, "slots": summarise(builds, item_class),
            "note": "Pass want texts from the modifiers to craft_profit. Few builds mean a weak picture of demand."}


# Cost --------------------------------------------------------------------------------------------

def _divine(prices: Row, spent: Counter) -> float:
    return sum(prices[name]["divine"] * count for name, count in spent.items())


def base_estimate(bench, buy: Buy, prices: Row, white: float, seconds: float) -> float | None:
    """What a base with its modifiers costs to roll yourself, the cheapest way. A listed one should not cost much more."""
    runs = craft_sim.make_base(bench, buy, seconds=seconds)
    made = [(_divine(prices, run["spent"]) + white * run["basesTried"]) / run["finished"] for run in runs
            if run["finished"] >= MIN_FINISHED and all(name in prices for name in run["spent"])]
    return min(made, default=None)


def cost(run: Row, prices: Row, base_price: float | None, sale: float | None = None) -> Row:
    """Expected spend for one finished item, misses included. Without a base price only the currency is known."""
    finished, tried = run["finished"], run["basesTried"]
    row: Row = {"successPerBase": finished / tried, "basesPerItem": None, "uses": None, "currencyCost": None,
                "cost": None, "costAtWorst": None, "breakEvenBase": None}
    if finished < MIN_FINISHED:
        row["note"] = f"Finished {finished} of {tried} simulated bases, too few for a cost."
        return row
    missing = [name for name in run["spent"] if name not in prices]
    row.update(basesPerItem=tried / finished, uses=run["clicks"] / finished,
               currency={name: count / finished for name, count in run["spent"].items()})
    if missing:
        row["note"] = "No price for " + ", ".join(sorted(missing)) + "."
        return row

    row["currencyCost"] = _divine(prices, run["spent"]) / finished
    if sale is not None:
        row["breakEvenBase"] = max(0.0, (sale - row["currencyCost"]) / row["basesPerItem"])
    if base_price is not None:
        row["cost"] = row["currencyCost"] + base_price * row["basesPerItem"]
        # Two standard errors, from how much the batches differ.
        batches = run["batches"]
        spread = sum((_divine(prices, part["spent"]) + base_price * part["basesTried"] - row["cost"] * part["finished"]) ** 2 for part in batches)
        row["costAtWorst"] = row["cost"] + 2 * sqrt(spread * len(batches) / (len(batches) - 1)) / finished
    return row


# Market ------------------------------------------------------------------------------------------

def _stat_ids(catalog: Row, kinds: tuple[str, ...] = ("explicit", "desecrated")) -> dict[str, str]:
    """Trade searches by modifier text. The explicit ones also find fractured, desecrated and crafted modifiers."""
    ids: dict[str, str] = {}
    for kind in kinds:
        for group in catalog["result"]:
            for entry in group["entries"] if group["id"] == kind else ():
                ids.setdefault(trade_study._stat_text(entry["text"]), entry["id"])
    return ids


def _stat_filters(item: CraftItem, want: Want, ids: dict[str, str]) -> list[Row]:
    """One filter per line of the modifier. The minimum is on the first line, hybrids also need the others."""
    weakest = min(want.tiers, key=lambda affix: craft_sim.value(item, affix, 0))
    local = any(stat["id"].startswith("local_") for stat in item.game.mods[weakest.id].get("stats", []))
    filters = []
    for index, (words, rolls) in enumerate(item.rows[weakest.id]):
        text = "#".join(words)
        # A local stat is only labelled so when a global one with the same text exists.
        names = [f"{text} (Local)", text] if local else [text]
        stat_id = next((ids[key] for name in names if (key := trade_study._stat_text(name)) in ids), None)
        if stat_id is None:
            raise ValueError(f"The trade site has no search for {text!r}. Give sell_price instead.")
        floor = want.floor if not index else float(sum(min(abs(low), abs(high)) for low, high in rolls) / max(1, len(rolls)))
        filters.append({"id": stat_id, **({"value": {"min": int(floor) if floor == int(floor) else floor}} if floor else {})})
    return filters


def _stat_groups(item: CraftItem, wants: list[Want], ids: dict[str, str]) -> list[Row]:
    """Every named modifier, and a count of those where any of several will do."""
    groups: list[Row] = [{"type": "and", "filters": [row for want in wants if not want.options for row in _stat_filters(item, want, ids)]}]
    # The same choice can be worded in two ways.
    for choice in {want.tiers: want for want in wants if want.options}.values():
        filters = [_stat_filters(item, want, ids) for want in choice.options]
        if any(len(rows) > 1 for rows in filters):
            # A count takes single lines, so half of a hybrid modifier would pass.
            raise ValueError("The trade site cannot search a choice with a modifier that has two lines. Leave it out or give sell_price.")
        groups.append({"type": "count", "value": {"min": sum(want.tiers == choice.tiers for want in wants)}, "filters": [rows[0] for rows in filters]})
    return groups


def _query(filters: Row, stats: list[Row], base: str | None = None) -> Row:
    query = {"status": {"option": "securable"}, "stats": stats, "filters": filters}
    if base:
        query["type"] = base
    return {"query": query, "sort": {"price": "asc"}}


def _asking(client: TradeClient, league: str, query: Row, rates: Row, base: str | None, selling: bool = False) -> Row:
    sample = trade_study.take_sample(client, league, query, rates, SimpleNamespace(base=base, tier=None))
    asks = sorted(row["divine"] for row in sample["rows"])
    enough = len(asks) >= trade_study.MIN_SAMPLE
    price = trade_study.quick_sale_price(sample["rows"]) if enough else None
    if enough and selling and trade_study.agreed_price(sample["rows"]) is None:
        # When no three sellers agree, the second cheapest is what a buyer can have instead of yours.
        price = asks[1]
    return {"divine": price, "listings": sample["depth"],
            "cheapest": asks[:5], "anyBase": base is None}


def market(client: TradeClient, league: str, rates: Row, item: CraftItem, wants: list[Want]) -> Row:
    """What a finished item asks for now, on this base, or on any base of its class when too few are listed."""
    ids = _stat_ids(client.stats())
    stats = _stat_groups(item, wants, ids)
    filters = {"type_filters": {"filters": {"category": {"option": CATEGORIES[item.base["item_class"]]},
                                            "rarity": {"option": "rare"}}},
               "misc_filters": {"filters": {"corrupted": {"option": "false"}}},
               "trade_filters": {"filters": {"indexed": {"option": trade_study.INDEXED_OPTION}}}}
    result = _asking(client, league, _query(filters, stats, item.base["name"]), rates, item.base["name"], selling=True)
    if result["divine"] is None:
        result = _asking(client, league, _query(filters, stats), rates, None, selling=True)
    return result


def base_market(client: TradeClient, league: str, rates: Row, item: CraftItem, buy: Buy, wants: list[Want]) -> Row:
    """What the base a recipe starts from asks for now."""
    ids = _stat_ids(client.stats()) if buy.wanted else {}
    stats = _stat_groups(item, wants[:buy.wanted], ids)
    if buy.fractured:
        # The searches above also find fractured modifiers, but any other fractured one would be useless.
        fractured = _stat_groups(item, wants[:1], _stat_ids(client.stats(), ("fractured",)))
        stats[0]["filters"] += fractured[0]["filters"]
        stats += fractured[1:]
    if buy.mods:
        stats[0]["filters"].append({"id": "pseudo.pseudo_number_of_affix_mods", "value": {"min": buy.mods, "max": buy.mods}})
    filters = {"type_filters": {"filters": {"rarity": {"option": buy.rarity}, "ilvl": {"min": item.level}}},
               "misc_filters": {"filters": {"corrupted": {"option": "false"}, "fractured_item": {"option": str(buy.fractured).lower()}}},
               "trade_filters": {"filters": {"indexed": {"option": trade_study.INDEXED_OPTION}}}}
    return _asking(client, league, _query(filters, stats, item.base["name"]), rates, item.base["name"])


# Saved recipes and results -------------------------------------------------------------------------

def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _folder():
    return paths.home() / "crafts"


def recipes() -> dict[str, list[Row]]:
    """Built-in recipes, then the player's own, which replace built-in ones of the same name."""
    try:
        own = json.loads((_folder() / "recipes.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        own = {}
    return {**rules()["recipes"], **own}


def save_recipe(name: str, recipe: list[Row] | None) -> Row:
    """Keep a way the player crafts under a name, or remove it with None."""
    if not name.strip():
        raise ValueError("Name the recipe.")
    if recipe is not None:
        blank = SimpleNamespace(state=(), rarity="normal", limit=rules()["limits"].__getitem__)
        craft_sim.read_recipe(craft_sim.Bench(blank, None, (frozenset(),) * 6, blank=True,
                                              table=craft_sim.essence_table(paths.pob_dir())), recipe)
    path = _folder() / "recipes.json"
    with file_lock(_folder() / ".lock"):
        own = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        if recipe is None:
            if own.pop(name, None) is None:
                raise ValueError(f"You have no own recipe named {name!r}.")
        else:
            own[name] = recipe
        _atomic_write(path, json.dumps(own, indent=1).encode())
    return {"own": own, "builtIn": sorted(rules()["recipes"])}


def read_wants(item: CraftItem, texts: list[str], special: tuple) -> list[Want]:
    """Exact wants as given. Anything else is read like in craft_cost, a good roll unless it names one."""
    exact: dict[int, Want] = {}
    errors: list[ValueError] = []
    for index, text in enumerate(texts):
        try:
            exact[index] = craft_sim.wish(item, text, special)
        except ValueError as error:
            errors.append(error)
    words = [text for index, text in enumerate(texts) if index not in exact]
    try:
        read = iter(craft_words.read_each(item, words, special, named=list(exact.values())))
    except ValueError:
        if any("#" in text for text in words):
            raise errors[next(index for index, text in enumerate(words) if "#" in text)] from None
        raise
    return [want for index in range(len(texts)) for want in ([exact[index]] if index in exact else next(read)[0])]


def evaluate(game, base: str, item_level: int, want: list[str], *, recipe: str | list[Row] | None = None,
             sell_price: float | None = None, base_price: float | None = None, league: str | None = None,
             name: str | None = None, client: TradeClient | None = None, seconds: float = SIM_SECONDS, save: bool = True) -> Row:
    """Cost to craft an item with these modifiers, what it sells for, and the profit."""
    if not 1 <= len(want) <= 6:
        raise ValueError("Name one to six wanted modifiers.")
    for value in (sell_price, base_price):
        if value is not None and not 0 <= value < float("inf"):
            raise ValueError("Prices are in Divine Orbs and cannot be negative.")
    item = CraftItem(game, {"base": base, "item_level": item_level, "rarity": "normal"})
    if item.base["item_class"] not in CATEGORIES:
        raise ValueError(f"{base} is not equipment this can price.")
    if not item.weights:
        raise ValueError(item.coverage()["note"] if "note" in item.coverage() else "No modifier weights for this base.")
    table = craft_sim.essence_table(paths.pob_dir())
    special = (*craft_sim.essence_mods(item, table).values(), *craft_sim.abyssal_mods(item))
    wants = read_wants(item, want, special)
    if not craft_sim.fits(item, wants):
        raise ValueError("These modifiers cannot all be on one item. Check prefixes, suffixes and shared groups with craft_mods.")

    known = recipes()
    if isinstance(recipe, str):
        if recipe not in known:
            raise ValueError(f"Unknown recipe {recipe!r}. Known: {', '.join(known)}.")
        selected = {recipe: known[recipe]}
    else:
        selected = {"yours": recipe} if recipe else known

    notes = []
    prices = economy.prices(league, ["Currency", "Ritual", "Essences", "Abyss"])
    league = prices["league"]
    rates = {"divine": 1.0, **{key: row["divine"] for key, label in trade_study.CURRENCIES.items()
                               if (row := prices["items"].get(label)) and row["divine"] > 0}}
    sale: Row = {"divine": sell_price, "source": "given"}
    if sell_price is None or base_price is None:
        trade_study.require_enabled()
        client = client or TradeClient(ttl=3600)
    if sell_price is None:
        sale = market(client, league, rates, item, wants)
    if sale["divine"] is None:
        notes.append("Too few finished items are listed to tell a price. Rare can mean valuable or unwanted.")
    elif sale.get("anyBase"):
        notes.append("Too few are listed on this base, so the price is for any base of the class.")
    if sale["divine"] is not None and sale.get("listings", FEW_LISTINGS) < FEW_LISTINGS:
        notes.append(f"Only {sale['listings']} finished items are listed, so the sale price is a guess. Look at them before crafting.")

    bench = craft_sim.bench(item, wants, table, prices["items"])
    read = {}
    for label, rows in selected.items():
        try:
            read[label] = craft_sim.read_recipe(bench, rows)
        except ValueError as error:
            if len(selected) == 1:
                raise
            notes.append(f"Recipe {label} skipped: {error}")
    runs = {label: craft_sim.simulate(bench, steps, seconds=seconds) for label, steps in read.items()}
    # A given base price is for the recipe asked about, or for a normal base when all are compared.
    given = next(iter(read.values())).buy if len(read) == 1 else Buy()
    bases: dict[Buy, Row] = {given: {"divine": base_price, "source": "given"}} if base_price is not None else {}

    def way(label: str, run: Row) -> Row:
        base = bases.get(read[label].buy, {})
        return {"recipe": label, "steps": selected[label], "buys": read[label].buy.__dict__, "basePrice": base.get("divine"),
                "basePriceFrom": base.get("source", "listings") if base.get("divine") is not None else None,
                **cost(run, prices["items"], base.get("divine"), sale["divine"])}

    ways = {label: way(label, run) for label, run in runs.items()}
    # Base searches are slow, so look up only bases whose recipe could still be the cheapest.
    for label in sorted(ways, key=lambda label: ways[label]["currencyCost"] or 0):
        row, buy = ways[label], read[label].buy
        if row["currencyCost"] is None or base_price is not None:
            continue
        known_costs = [other["cost"] for other in ways.values() if other["cost"] is not None]
        if buy not in bases and not (known_costs and row["currencyCost"] >= min(known_costs)):
            bases[buy] = base_market(client, league, rates, item, buy, wants)
        ways[label] = way(label, runs[label])
    unpriced = [label for label, row in ways.items() if row["currencyCost"] is not None and row["cost"] is None]
    if unpriced and bases.get(Buy(), {}).get("divine") is None:
        # Plain bases are rarely listed because most are worth next to nothing.
        if Buy() not in bases:
            bases[Buy()] = base_market(client, league, rates, item, Buy(), wants)
        listed = bases[Buy()].get("cheapest")
        if bases[Buy()]["divine"] is None:
            bases[Buy()] = {"divine": listed[-1] if listed else WHITE_PRICE, "source": "few listings" if listed else "assumed"}
        if not listed:
            notes.append(f"No plain base of item level {item_level} is listed, so one counts as {WHITE_PRICE:g} Divine. "
                         "Give base_price if yours costs more.")
    for label in unpriced:
        buy, white = read[label].buy, bases[Buy()]["divine"]
        if bases.get(buy, {}).get("divine") is None:
            bases[buy] = {"divine": base_estimate(bench, buy, prices["items"], white, seconds / 4), "source": "rolling it yourself"}
        ways[label] = way(label, runs[label])

    def order(row: Row) -> tuple:
        # A sure loss comes after a way that can still pay for its base, the one that can pay the most first.
        least = row["currencyCost"] if row["cost"] is None else row["cost"]
        loss = least is not None and sale["divine"] is not None and least > sale["divine"]
        open_end = row["cost"] is None and bool(row["breakEvenBase"])
        return (2 * loss + open_end, row["cost"] is None, row["currencyCost"] is None, row["cost"] or 0, -(row["breakEvenBase"] or 0),
                row["currencyCost"] or 0, -row["successPerBase"])

    ranked = sorted(ways.values(), key=order)
    # The rest only has to show that it was tried.
    ranked[SHOWN_WAYS:] = [row if row["currencyCost"] is None else {key: row[key] for key in (
        "recipe", "cost", "currencyCost", "basesPerItem", "basePriceFrom", "buys", "breakEvenBase")} for row in ranked[SHOWN_WAYS:]]
    cheapest = profit = worst = None
    if ranked and ranked[0]["currencyCost"] is not None:
        # The winner of several simulations is usually a lucky one, so its cost comes from a new run.
        label = ranked[0]["recipe"]
        ranked[0] = way(label, craft_sim.simulate(bench, read[label], seconds=seconds, seed=53))
        cheapest = ranked[0] if ranked[0]["currencyCost"] is not None else None
    if cheapest and cheapest["cost"] is not None:
        for row in ranked:
            guessed = row["basePriceFrom"] in (None, "rolling it yourself")
            if guessed and row["currencyCost"] is not None and row["currencyCost"] < cheapest["cost"]:
                limit = (cheapest["cost"] - row["currencyCost"]) / row["basesPerItem"]
                notes.append(f"{row['recipe']} is cheaper if its {row['buys']['rarity']} base costs under {limit:.3g} Divine. "
                             "Check it alone with base_price, or leave base_price out to look the bases up.")
    elif cheapest:
        notes.append("There is no price for the base, so the profit is unknown. breakEvenBase is the most a base may cost. "
                     "Give base_price once you know it.")
    if cheapest and sale["divine"] is not None and cheapest["cost"] is not None:
        profit, worst = sale["divine"] - cheapest["cost"], sale["divine"] - cheapest["costAtWorst"]
    result = {
        "name": name or f"{item.base['name']}: {', '.join(want)}", "base": item.base["name"], "itemLevel": item_level, "want": want,
        "accepts": [{"atLeast": row.floor, "tiers": sorted({item.line(affix) for affix in row.tiers}),
                     **({"anyOf": [{"atLeast": one.floor, "tiers": sorted({item.line(affix) for affix in one.tiers})} for one in row.options]}
                        if row.options else {})} for row in wants],
        "profit": profit, "profitAtWorst": worst, "breakEvenBase": cheapest["breakEvenBase"] if cheapest else None,
        "returnPercent": 100 * profit / cheapest["cost"] if profit is not None and cheapest["cost"] else None,
        "sale": sale, "cheapest": cheapest, "ways": ranked, "notes": notes, "league": league,
        "checked": time.strftime("%Y-%m-%d %H:%M"), "weightCoverage": item.coverage(), "unit": "Divine Orb", "assumptions": ASSUMPTIONS,
    }
    if save:
        key = json.dumps([result["name"], item.base["name"], item_level, want, league, recipe])
        path = _folder() / f"craft-{_slug(result['name'])[:80]}-{hashlib.sha256(key.encode()).hexdigest()[:8]}.json"
        with file_lock(_folder() / ".lock"):
            _atomic_write(path, json.dumps(result, indent=1).encode())
    return result


def brief(result: Row) -> Row:
    """The result for reading: the best way in full, the others in one line each, and rounded numbers."""
    def short(value: Any) -> Any:
        if isinstance(value, float):
            return float(f"{value:.3g}")
        if isinstance(value, dict):
            return {key: short(one) for key, one in value.items()}
        return [short(one) for one in value] if isinstance(value, list) else value

    def wanted(row: Row) -> Row:
        texts = sorted({re.sub(r"\([^)]*\)|\d+(?:\.\d+)?", "#", line) for line in row["tiers"]})
        return {"modifier": " or ".join(texts), "atLeast": row["atLeast"]}

    accepts = {}
    for row in result["accepts"]:
        choices = [wanted(one) for one in row.get("anyOf", [])]
        # One least roll says enough when it is the same for every choice.
        entry = {"anyOf": choices} if len({one["atLeast"] for one in choices}) > 1 else wanted(row)
        accepts.setdefault(tuple(row["tiers"]), {**entry, "howMany": 0})["howMany"] += 1
    others = [{key: row.get(key) for key in ("recipe", "cost", "currencyCost", "basesPerItem", "basePrice", "basePriceFrom")}
              for row in result["ways"][1:] if row["currencyCost"] is not None]
    return short({**result, "accepts": list(accepts.values()), "ways": others[:SHOWN_WAYS], "notes": result["notes"][:SHOWN_WAYS]})


def compare(limit: int = 20, query: str | None = None, league: str | None = None) -> Row:
    """Saved crafts, the highest return first."""
    rows = []
    for path in sorted(_folder().glob("craft-*.json")):
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if league and saved["league"] != league or query and query.lower() not in json.dumps(saved).lower():
            continue
        best = saved["cheapest"] or {}
        rows.append({key: saved[key] for key in ("name", "itemLevel", "profit", "profitAtWorst", "returnPercent", "breakEvenBase", "notes",
                                            "league", "checked")}
                    | {"sale": saved["sale"]["divine"], "listings": saved["sale"].get("listings"), "cost": best.get("cost"),
                       "recipe": best.get("recipe"), "uses": best.get("uses")})
    rows.sort(key=lambda row: (row["returnPercent"] is None, -(row["returnPercent"] or 0)))
    return {"total": len(rows), "crafts": rows[:limit], "unit": "Divine Orb", "assumptions": ASSUMPTIONS}


__all__ = ["TradeError", "compare", "demand", "evaluate", "recipes", "save_recipe", "summarise"]
