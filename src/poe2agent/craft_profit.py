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
from dataclasses import dataclass, replace
from itertools import product
from math import sqrt
from random import Random
from statistics import median, quantiles
from types import SimpleNamespace
from typing import Any

from . import crafting, economy, paths, trade_study
from ._lock import file_lock
from .bridge import PobBridge
from .crafting_tools import CraftItem, _method, rules
from .gamedata import clean_text
from .service import Session, _atomic_write
from .trade_client import TradeClient, TradeError

Row = dict[str, Any]

_VALUE = re.compile(r"[-+]?\d+(?:\.\d+)?")
_WANT = re.compile(r"^>=\s*(\d+(?:\.\d+)?)\s+(.+)$")
MAX_SOURCES = 30
SIM_SECONDS = 5.0
SIM_BASES = 200_000
ENOUGH_FINISHED = 1000
# Weights are whole numbers. Splitting a tier by its roll needs finer ones.
ROLL_PARTS = 1000
# Fewer finished items than this make the cost too uncertain to rank.
MIN_FINISHED = 25
DEFAULT_MAX_USES = 200
CATEGORIES = {
    "Body Armour": "armour.chest", "Helmet": "armour.helmet", "Gloves": "armour.gloves", "Boots": "armour.boots",
    "Shield": "armour.shield", "Buckler": "armour.buckler", "Focus": "armour.focus", "Quiver": "armour.quiver",
    "One Hand Mace": "weapon.onemace", "Two Hand Mace": "weapon.twomace", "Warstaff": "weapon.warstaff",
    "Spear": "weapon.spear", "Bow": "weapon.bow", "Crossbow": "weapon.crossbow", "Talisman": "weapon.talisman",
    "Wand": "weapon.wand", "Staff": "weapon.staff", "Sceptre": "weapon.sceptre", "Flail": "weapon.flail",
    "Ring": "accessory.ring", "Amulet": "accessory.amulet", "Belt": "accessory.belt", "Jewel": "jewel",
}
ASSUMPTIONS = [
    "Odds use Craft of Exile's estimated weights. Essences, desecration, fracturing, corruption and recombination are not simulated.",
    "profitAtWorst allows for the luck of the simulation, not for wrong weights or a moving market.",
    "A miss counts as a total loss. Selling or reusing failed items would lower the cost.",
    "The sale price is the cheapest believable asking price now. Items sell slower and lower than asked, and your own "
    "listings push the price down.",
    "Crafting time is not priced. uses shows how many currency clicks one finished item takes.",
]


def template(line: str) -> str:
    """A modifier line with its numbers replaced, so rolls of the same modifier match."""
    return _VALUE.sub("#", clean_text(line)).strip()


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


# Goal --------------------------------------------------------------------------------------------

def affix_template(item: CraftItem, affix) -> str:
    return " / ".join("#".join(words) for words, _ in item.rows[affix.id])


def _roll(item: CraftItem, affix, share: float) -> float:
    """The modifier's value at 0 (worst roll) to 1 (best roll). 'Adds # to #' counts as its average."""
    rolls = [sorted((abs(float(low)), abs(float(high)))) for _, numbers in item.rows[affix.id][:1] for low, high in numbers]
    return sum(low + (high - low) * share for low, high in rolls) / len(rolls) if rolls else 0.0


@dataclass(frozen=True)
class Want:
    """Modifier tiers that can satisfy a wish, and the roll it takes. The market is searched for the same roll."""
    tiers: frozenset
    floor: float


def wish(item: CraftItem, want: str) -> Want:
    """Read a want: a craft_odds selector, or a '#' template with a minimum roll from demand.

    Better tiers of the same modifier always count, since buyers take them too.
    """
    if "#" in want:
        match = _WANT.match(want.strip())
        floor, wanted = (float(match[1]), match[2]) if match else (0.0, want)
        key = template(wanted).casefold().replace("+", "")
        family = [affix for affix in item.natural if affix_template(item, affix).casefold().replace("+", "") == key]
        if not family:
            raise ValueError(f"{wanted!r} cannot roll on {item.base['name']}.")
        legal = [affix for affix in family if affix.level <= item.level]
        if not legal:
            raise ValueError(f"{wanted!r} needs item level {min(affix.level for affix in family)}.")
        found = frozenset(affix for affix in legal if _roll(item, affix, 1) >= floor)
        if not found:
            best = max(_roll(item, affix, 1) for affix in legal)
            raise ValueError(f"{wanted!r} reaches at most {best:g} at item level {item.level}, not {floor:g}.")
        return Want(found, floor)
    goal, unavailable = item.goal([want], "all")
    if unavailable:
        raise ValueError(unavailable[0])
    chosen = goal.choices[0]
    chosen |= {affix for affix in item.tiers for other in chosen if affix.family == other.family and affix.level > other.level}
    return Want(chosen, min(_roll(item, affix, 0) for affix in chosen))


def roll_chance(item: CraftItem, affix, floor: float) -> float:
    """How often this tier rolls at least the floor. Two-number modifiers count by their average."""
    if _roll(item, affix, 0) >= floor:
        return 1.0
    ranges = []
    for low, high in item.rows[affix.id][0][1]:
        scale = 10 ** max(0, -low.as_tuple().exponent, -high.as_tuple().exponent)
        first, last = sorted((abs(int(low * scale)), abs(int(high * scale))))
        ranges.append([value / scale for value in range(first, last + 1)])
    rolls = [sum(values) / len(values) for values in product(*ranges)]
    return sum(value >= floor for value in rolls) / len(rolls)


def rolled_pool(item: CraftItem, wants: list[Want]) -> tuple[crafting.Pool, tuple[frozenset, ...]]:
    """The item's pool with every wanted tier split into rolls that are good enough and rolls that are not."""
    tiers, good = [], [set() for _ in wants]
    for affix in item.rolls:
        if not affix.weight:
            tiers.append(affix)
            continue
        weight = affix.weight * ROLL_PARTS
        chances = [(index, roll_chance(item, affix, want.floor)) for index, want in enumerate(wants) if affix in want.tiers]
        passing = round(weight * chances[0][1]) if chances else 0
        if passing:
            hit = replace(affix, weight=passing)
            tiers.append(hit)
            for index, _ in chances:
                good[index].add(hit)
        if weight > passing:
            tiers.append(replace(affix, weight=weight - passing))
    return crafting.Pool(tiers, item.tags), tuple(map(frozenset, good))


# Recipe ------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Step:
    use: str
    method: crafting.Method
    costs: dict[str, int]
    rarity: str
    result: str
    require_total: int | None
    until: int | None
    maximum: int
    restart: bool


def recipe_steps(item: CraftItem, recipe: list[Row], wanted: int) -> list[Step]:
    """Check a recipe against the currency rules. 'until' counts wanted modifiers on the item."""
    if not isinstance(recipe, list) or not recipe:
        raise ValueError("A recipe is a list of steps such as {\"use\": \"greater-chaos\", \"until\": \"all\"}.")
    steps, rarity = [], item.rarity
    for number, row in enumerate(recipe, 1):
        if not isinstance(row, dict) or not isinstance(row.get("use"), str):
            raise ValueError(f"Step {number} must name a crafting method in use.")
        if unknown := set(row) - {"use", "until", "max", "restart"}:
            raise ValueError(f"Step {number} has unknown fields {', '.join(sorted(unknown))}. Use use, until, max and restart.")
        method, costs, _ = _method(item, row["use"])
        action = row["use"].split("+")[0]
        tier, _, tail = action.partition("-")
        currency = rules()["actions"][tail if tier in rules()["tiers"] and tail else action]
        if currency["rarity"] != rarity:
            raise ValueError(f"Step {number} ({row['use']}) needs a {currency['rarity']} item, but it is {rarity} then.")
        rarity = currency.get("result", rarity)
        until = row.get("until")
        until = wanted if until == "all" else until
        if until is not None and (type(until) is not int or not 1 <= until):
            raise ValueError(f"Step {number}: until is a number of wanted modifiers or \"all\".")
        maximum = row.get("max", DEFAULT_MAX_USES if until else 1)
        if type(maximum) is not int or not 1 <= maximum <= 5000:
            raise ValueError(f"Step {number}: max is a number of uses from 1 to 5000.")
        steps.append(Step(row["use"], method, costs, currency["rarity"], rarity, currency.get("require_total"),
                          min(until, wanted) if until else None, maximum, bool(row.get("restart", until is not None))))
    return steps


def rare_recipe(item: CraftItem, recipe: list[Row], wanted: int) -> list[Step]:
    steps = recipe_steps(item, recipe, wanted)
    if steps[-1].result != "rare":
        raise ValueError(f"The recipe ends with a {steps[-1].result} item, but prices are for rare items.")
    return steps


def run_once(item: CraftItem, pool: crafting.Pool, steps: list[Step], goal: tuple[frozenset, ...], rng: Random,
             spent: Counter) -> bool:
    """Take one base through the recipe. Adds the currency used to spent."""
    state, rarity = item.state, item.rarity

    def wanted() -> int:
        return sum(not options.isdisjoint(state) for options in goal)

    for step in steps:
        uses = 0
        while uses < step.maximum and not (step.until and wanted() >= step.until):
            if rarity != step.rarity or (step.require_total is not None and len(state) != step.require_total):
                break
            if len(state) + step.method.additions - step.method.removes > 2 * step.method.limit:
                break
            result, removed = pool.sample(state, step.method, rng)
            if result is None and removed is None:
                break
            uses += 1
            if result is None:
                # The removal went through, then nothing could be added, so only the annulment is used up.
                spent.update({name: count for name, count in step.costs.items() if "Annulment" in name} or step.costs)
                state = tuple(affix for affix in state if affix is not removed)
                continue
            spent.update(step.costs)
            state, rarity = result, step.result
        if step.until and step.restart and wanted() < step.until:
            return False
        if rarity != step.result:
            return False
    return wanted() == len(goal)


def simulate(item: CraftItem, pool: crafting.Pool, steps: list[Step], goal: tuple[frozenset, ...], *,
             seconds: float = SIM_SECONDS, seed: int = 52) -> Row:
    """Craft until enough items are finished. The time limit only cuts off recipes that almost never finish."""
    rng, spent = Random(seed), Counter()
    started, finished, tried = time.monotonic(), 0, 0
    while finished < ENOUGH_FINISHED and tried < SIM_BASES and (tried % 64 or time.monotonic() - started < seconds):
        finished += run_once(item, pool, steps, goal, rng, spent)
        tried += 1
    return {"basesTried": tried, "finished": finished, "spent": spent}


def cost(run: Row, prices: Row, base_price: float | None) -> Row:
    """Expected spend for one finished item, misses included. Without a base price only the currency is known."""
    finished = run["finished"]
    row: Row = {"successPerBase": finished / run["basesTried"], "basesPerItem": None, "uses": None, "currencyCost": None,
                "cost": None, "costAtWorst": None}
    if finished < MIN_FINISHED:
        row["note"] = f"Finished {finished} of {run['basesTried']} simulated bases, too few for a cost."
        return row
    missing = [name for name in run["spent"] if name not in prices]
    row.update(basesPerItem=run["basesTried"] / finished, uses=sum(run["spent"].values()) / finished,
               currency={name: count / finished for name, count in run["spent"].items()})
    if missing:
        row["note"] = "No price for " + ", ".join(sorted(missing)) + "."
        return row
    row["currencyCost"] = sum(prices[name]["divine"] * count for name, count in run["spent"].items()) / finished
    if base_price is not None:
        row["cost"] = row["currencyCost"] + base_price * row["basesPerItem"]
        # Two standard errors of the number of finished items, which is what the cost is divided by.
        row["costAtWorst"] = row["cost"] / (1 - 2 / sqrt(finished))
    return row


# Market ------------------------------------------------------------------------------------------

def _stat_filters(item: CraftItem, want: Want, ids: dict[str, str]) -> list[Row]:
    """One filter per line of the modifier. The minimum is on the first line, hybrids also need the others."""
    weakest = min(want.tiers, key=lambda affix: _roll(item, affix, 0))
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


def _query(filters: Row, stats: list[Row], base: str | None = None) -> Row:
    query = {"status": {"option": "securable"}, "stats": [{"type": "and", "filters": stats}], "filters": filters}
    if base:
        query["type"] = base
    return {"query": query, "sort": {"price": "asc"}}


def _asking(client: TradeClient, league: str, query: Row, rates: Row, base: str | None) -> Row:
    sample = trade_study.take_sample(client, league, query, rates, SimpleNamespace(base=base, tier=None))
    asks = sorted(row["divine"] for row in sample["rows"])
    enough = len(asks) >= trade_study.MIN_SAMPLE
    return {"divine": trade_study.quick_sale_price(sample["rows"]) if enough else None, "listings": sample["depth"],
            "cheapest": asks[:5], "anyBase": base is None}


def market(client: TradeClient, league: str, rates: Row, item: CraftItem, wants: list[Want]) -> Row:
    """What a finished item asks for now, on this base, or on any base of its class when too few are listed."""
    ids = trade_study.stat_ids(client.stats())
    stats = [row for want in wants for row in _stat_filters(item, want, ids)]
    filters = {"type_filters": {"filters": {"category": {"option": CATEGORIES[item.base["item_class"]]},
                                            "rarity": {"option": "rare"}}},
               "misc_filters": {"filters": {"corrupted": {"option": "false"}}},
               "trade_filters": {"filters": {"indexed": {"option": trade_study.INDEXED_OPTION}}}}
    result = _asking(client, league, _query(filters, stats, item.base["name"]), rates, item.base["name"])
    if result["divine"] is None:
        result = _asking(client, league, _query(filters, stats), rates, None)
    return result


def base_market(client: TradeClient, league: str, rates: Row, item: CraftItem) -> Row:
    filters = {"type_filters": {"filters": {"rarity": {"option": "normal"}, "ilvl": {"min": item.level}}},
               "misc_filters": {"filters": {"corrupted": {"option": "false"}}},
               "trade_filters": {"filters": {"indexed": {"option": trade_study.INDEXED_OPTION}}}}
    return _asking(client, league, _query(filters, [], item.base["name"]), rates, item.base["name"])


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
        limits = rules()["limits"]
        rare_recipe(SimpleNamespace(state=(), rarity="normal", limit=limits.__getitem__), recipe, 6)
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
    wants = [wish(item, text) for text in want]
    if not any(_fits(item, options) for options in _pick([row.tiers for row in wants])):
        raise ValueError("These modifiers cannot all be on one item. Check prefixes, suffixes and shared groups with craft_mods.")

    known = recipes()
    if isinstance(recipe, str):
        if recipe not in known:
            raise ValueError(f"Unknown recipe {recipe!r}. Known: {', '.join(known)}.")
        selected = {recipe: known[recipe]}
    else:
        selected = {"yours": recipe} if recipe else known

    notes = []
    prices = economy.prices(league, ["Currency", "Ritual"])
    league = prices["league"]
    rates = {"divine": 1.0, **{key: row["divine"] for key, label in trade_study.CURRENCIES.items()
                               if (row := prices["items"].get(label)) and row["divine"] > 0}}
    sale: Row = {"divine": sell_price, "source": "given"}
    bases: Row = {"divine": base_price, "source": "given"}
    if sell_price is None or base_price is None:
        trade_study.require_enabled()
        client = client or TradeClient(ttl=3600)
        if sell_price is None:
            sale = market(client, league, rates, item, wants)
        if base_price is None:
            bases = base_market(client, league, rates, item)
    if bases["divine"] is None:
        notes.append("Too few plain bases are listed to price one, so the profit is unknown. breakEvenBase is the most a "
                     "base may cost. Give base_price once you know it.")
    if sale["divine"] is None:
        notes.append("Too few finished items are listed to tell a price. Rare can mean valuable or unwanted.")
    elif sale.get("anyBase"):
        notes.append("Too few are listed on this base, so the price is for any base of the class.")

    pool, goal = rolled_pool(item, wants)
    ways, checked = [], {}
    for label, rows in selected.items():
        try:
            steps = rare_recipe(item, rows, len(goal))
        except ValueError as error:
            if len(selected) == 1:
                raise
            notes.append(f"Recipe {label} skipped: {error}")
            continue
        checked[label] = steps
        run = simulate(item, pool, steps, goal, seconds=seconds)
        ways.append({"recipe": label, "steps": rows, **cost(run, prices["items"], bases["divine"])})

    def base_limit(row: Row) -> float:
        return (sale["divine"] - row["currencyCost"]) / row["basesPerItem"]

    def spend(row: Row) -> float | None:
        if bases["divine"] is not None or row["currencyCost"] is None:
            return row["cost"]
        # Without a base price the best way is the one that can pay the most for a base.
        return row["currencyCost"] if sale["divine"] is None else -base_limit(row)

    ways.sort(key=lambda row: (spend(row) is None, spend(row) or 0, -row["successPerBase"]))
    cheapest = profit = worst = break_even = None
    if ways and spend(ways[0]) is not None:
        # The winner of several simulations is usually a lucky one, so its cost comes from a new run.
        again = simulate(item, pool, checked[ways[0]["recipe"]], goal, seconds=seconds, seed=53)
        ways[0].update(cost(again, prices["items"], bases["divine"]))
        cheapest = ways[0] if spend(ways[0]) is not None else None
    if cheapest and sale["divine"] is not None:
        break_even = max(0.0, base_limit(cheapest))
        if cheapest["cost"] is not None:
            profit, worst = sale["divine"] - cheapest["cost"], sale["divine"] - cheapest["costAtWorst"]
    result = {
        "name": name or f"{item.base['name']}: {', '.join(want)}", "base": item.base["name"], "itemLevel": item_level, "want": want,
        "accepts": [{"atLeast": row.floor, "tiers": sorted({item.line(affix) for affix in row.tiers})} for row in wants],
        "profit": profit, "profitAtWorst": worst, "breakEvenBase": break_even, "returnPercent": 100 * profit / cheapest["cost"] if profit is not None and cheapest["cost"] else None,
        "sale": sale, "basePrice": bases, "cheapest": cheapest, "ways": ways, "notes": notes, "league": league,
        "checked": time.strftime("%Y-%m-%d %H:%M"), "weightCoverage": item.coverage(), "unit": "Divine Orb", "assumptions": ASSUMPTIONS,
    }
    if save:
        key = json.dumps([result["name"], item.base["name"], item_level, want, league, recipe])
        path = _folder() / f"craft-{_slug(result['name'])[:80]}-{hashlib.sha256(key.encode()).hexdigest()[:8]}.json"
        with file_lock(_folder() / ".lock"):
            _atomic_write(path, json.dumps(result, indent=1).encode())
    return result


def _pick(goal: list[frozenset]):
    """One representative per group and side is enough to see whether the modifiers fit together."""
    options = [list({(affix.side, affix.groups): affix for affix in choice}.values()) for choice in goal]

    def build(index: int, picked: tuple):
        if index == len(options):
            yield picked
            return
        for affix in options[index]:
            yield from build(index + 1, (*picked, affix))

    return build(0, ())


def _fits(item: CraftItem, picked: tuple) -> bool:
    blocked, sides = 0, Counter()
    for affix in picked:
        if blocked & affix.groups:
            return False
        blocked |= affix.groups
        sides[affix.side] += 1
    return max(sides.values()) <= item.rare_limit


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
