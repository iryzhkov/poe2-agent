"""A ballpark for "what would it cost me to make this", without the trade site.

It takes the words a player uses, tries every known way of crafting and answers with one price, its
spread and the shopping list. Bases that come with modifiers are priced at what rolling them costs.
"""

from __future__ import annotations

from typing import Any

from . import craft_profit, craft_sim, craft_words, economy, paths
from .craft_profit import MIN_FINISHED, WHITE_PRICE, _divine
from .craft_sim import Buy
from .crafting_tools import CraftItem, rules

Row = dict[str, Any]

ITEM_LEVEL = 82
# From this many uses on, the reply says how much work it is.
MANY_USES = 300
SECONDS = 1.0
OTHER_WAYS = 3
# A way this much dearer than the best one is not worth mentioning.
WORTH_MENTIONING = 20
NOTES = [
    "A ballpark from estimated modifier weights and today's currency prices. Half as much or twice as much is normal.",
    "Every miss is thrown away. Selling or reusing near misses lowers the cost.",
]


def _ways(have: int, rarity: str, fractured: bool, mods: int) -> dict[str, list[Row]]:
    """The recipes that fit what the player starts from."""
    known = craft_profit.recipes()
    if not have:
        return known
    start: Row = {"buy": rarity, "with": have, "mods": mods, **({"fractured": True} if fractured else {})}
    found = {name: [start, *steps] for name, steps in rules()["finishing"][rarity].items()}
    for name, steps in known.items():
        if steps[0].get("buy") != rarity:
            continue
        rest = steps[1:]
        if fractured:
            done = next((index for index, step in enumerate(rest) if step["use"] == "fracture"), None)
            if done is None:
                continue
            rest = rest[done + 1:]
            name = "after the fracture: " + name.partition("fracture, ")[2]
        found[name] = [start, *rest]
    return found


def describe(step: craft_sim.Step) -> str:
    """One recipe step with the names of the currency."""
    orbs = list(dict.fromkeys(next(iter(use.costs)) for use in step.uses))
    omens = list(dict.fromkeys(name for use in step.uses for name in [*list(use.costs)[1:], *([use.reroll] if use.reroll else [])]))
    text = " or ".join(orbs)
    if omens:
        text += " (" + ", ".join(omens) + (", whichever fits)" if len(step.uses) > 1 else ")")
    if step.rest:
        return text + " until only the last wanted modifier is missing"
    if step.until is not None:
        return text + f" until {step.until} of the wanted modifiers {'is' if step.until == 1 else 'are'} on it"
    if step.mods:
        return text + f" until it has {step.mods} modifiers"
    return text if step.maximum == 1 else f"{text}, up to {step.maximum} times"


def _rounded(value: float) -> float:
    return float(f"{value:.2g}")


def estimate(game, item: str, want: list[str], *, have: list[str] | None = None, fractured: bool = False, rarity: str | None = None,
             mods: int | None = None, item_level: int = ITEM_LEVEL, quality: str = "good", base_price: float = WHITE_PRICE,
             league: str | None = None, seconds: float = SECONDS) -> Row:
    """The cheapest known way to make an item with these modifiers, and what it costs on average."""
    have = have or []
    if not want:
        raise ValueError("Name at least one modifier you want.")
    if fractured and not have:
        raise ValueError("Name the fractured modifier first in have.")
    if not 0 <= base_price < float("inf"):
        raise ValueError("base_price is in Divine Orbs and cannot be negative.")
    base, chosen = craft_words.read_base(game, item, item_level, craft_profit.CATEGORIES, " ".join([*have, *want]))
    thing = CraftItem(game, {"base": base, "item_level": item_level, "rarity": "normal"})
    if thing.base["item_class"] not in craft_profit.CATEGORIES:
        raise ValueError(f"{base} is not equipment this can price.")
    if not thing.weights:
        raise ValueError(f"There are no modifier weights for {base}.")
    table = craft_sim.essence_table(paths.pob_dir())
    special = (*craft_sim.essence_mods(thing, table).values(), *craft_sim.abyssal_mods(thing))
    # What the item already has may be named again as part of the finished item.
    there = [one for found_wants, _ in craft_words.read_each(thing, have, special, quality) for one in found_wants]
    repeated = []
    for text in want:
        (found_wants, _), = craft_words.read_each(thing, [text], special, quality)
        if len(found_wants) != 1 or found_wants[0].options:
            continue
        owned_rolls = [one.floor for one in there if craft_sim.same(found_wants[0], one)]
        if owned_rolls and max(owned_rolls) < found_wants[0].floor:
            raise ValueError(f"The item has {text!r} with a lower roll than you want ({max(owned_rolls):g}, not {found_wants[0].floor:g}). "
                             "Leave it out of have to make it new, or out of want to keep it.")
        if owned_rolls:
            repeated.append(text)
    want = [text for text in want if text not in repeated]
    if not want:
        raise ValueError("The item already has everything you want. Name what is missing.")
    # Read together, so that a choice means modifiers the item does not have yet.
    read = craft_words.read_each(thing, [*have, *want], special, quality)
    owned, owned_rows = ([entry for part in read[:len(have)] for entry in part[index]] for index in (0, 1))
    rows = [row for _, found_rows in read[len(have):] for row in found_rows]
    wants = [one for found_wants, _ in read for one in found_wants]
    if len(wants) > 6:
        raise ValueError("An item has at most six modifiers.")
    if not craft_sim.fits(thing, wants):
        raise ValueError("These modifiers cannot all be on one item: too many prefixes or suffixes, or two of one group.")
    rarity = rarity or ("rare" if fractured or len(owned) > 2 else "magic")
    if rarity not in ("magic", "rare"):
        raise ValueError("rarity is magic or rare.")
    mods = mods or (max(len(owned), rules()["fracture_minimum"]) if rarity == "rare" else len(owned))

    found = economy.prices(league, ["Currency", "Ritual", "Essences", "Abyss"])
    prices = found["items"]
    recipes = _ways(len(owned), rarity, fractured, mods)
    tries = [(wants, name, steps) for name, steps in recipes.items()]
    if not owned:
        # The base comes with the first wanted modifier. The rarest is usually right, and the most common is cheap to find.
        order = sorted((want for want in wants if any(affix.weight for affix in want.tiers)),
                       key=lambda want: sum(affix.weight or 0 for affix in want.tiers))
        rest = [want for want in wants if want not in order]
        tries = [(order + rest, name, steps) for name, steps in recipes.items()]
        if len(dict.fromkeys(order)) > 1:
            tries += [(order[::-1] + rest, name, steps) for name, steps in recipes.items() if steps[0].get("buy") == "magic"]
        # A second modifier on the magic base is in the way later, but such bases are cheaper to roll.
        tries += [(order_, name, [{**steps[0], "mods": 2}, *steps[1:]]) for order_, name, steps in tries
                  if steps[0].get("buy") == "magic" and steps[0].get("with") == 1 and "mods" not in steps[0]]
    benches: dict[tuple, craft_sim.Bench] = {}
    bases: dict[tuple, float | None] = {}
    ways = []
    for order, name, steps in tries:
        key = tuple(order)
        bench = benches.setdefault(key, benches.get(key) or craft_sim.bench(thing, order, table, prices))
        try:
            recipe = craft_sim.read_recipe(bench, steps)
        except ValueError as error:
            if owned and "cannot drop" in str(error):
                raise
            # Most often no essence gives a wanted modifier here.
            continue
        run = craft_sim.simulate(bench, recipe, seconds=seconds)
        if run["finished"] < MIN_FINISHED or any(name not in prices for name in run["spent"]):
            continue
        source = key[:recipe.buy.wanted], recipe.buy
        if source not in bases:
            bases[source] = base_price if recipe.buy == Buy() else craft_profit.base_estimate(
                bench, recipe.buy, prices, base_price, seconds)
        each = bases[source]
        # The player has the first base already.
        free = 1 if owned else 0
        used = run["basesTried"] / run["finished"]
        currency = _divine(prices, run["spent"]) / run["finished"]
        # Nobody can say what another one like the player's base costs. Then only the currency is counted, and the reply says so.
        priced = each is not None or run["basesTried"] == run["finished"]
        if not priced and not owned:
            continue
        each = each or 0.0
        single = sorted(_divine(prices, spent) + (count - free) * each for count, spent in run["items"])
        ways.append({"name": name, "recipe": recipe, "kind": _kind(thing, recipe.buy, order, bool(owned)), "run": run, "used": used,
                     "each": each, "priced": priced, "currency": currency,
                     "average": currency + (used - free) * each, "half": single[len(single) // 2], "most": single[int(len(single) * 0.9)]})
    if not ways:
        raise ValueError("No known way finishes this often enough to price it. Ask for fewer or lower modifiers.")
    # Without a price for more bases, the way that needs the fewest of them leads.
    ways.sort(key=lambda way: (not way["priced"], 0 if way["priced"] else way["used"], way["average"]))
    best = ways[0]
    exalted = prices.get("Exalted Orb", {}).get("divine")
    finished = best["run"]["finished"]
    shopping = sorted(((name, count / finished) for name, count in best["run"]["spent"].items()),
                      key=lambda row: -prices[row[0]]["divine"] * row[1])
    result: Row = {
        "item": base, "itemLevel": item_level, "understood": rows, **({"alreadyOnIt": owned_rows} if owned else {}),
        "cost": {"average": _rounded(best["average"]), "halfOfTheTimeUnder": _rounded(best["half"]), "nineOfTenUnder": _rounded(best["most"]),
                 "unit": "Divine Orb", **({"averageInExalted": _rounded(best["average"] / exalted)} if exalted else {})},
        "way": best["name"], "steps": [describe(step) for step in best["recipe"].steps if any(name in best["run"]["spent"] for use in step.uses for name in use.costs)],
        "bases": {"kind": best["kind"], "needed": _rounded(best["used"]), "priceEach": _rounded(best["each"]) if best["priced"] else None,
                  "priceFrom": "assumed" if best["recipe"].buy == Buy() else "what rolling it yourself costs" if best["priced"] else "unknown"},
        "successPerBase": _rounded(1 / best["used"]), "usesOfCurrency": _rounded(best["run"]["clicks"] / finished),
        "currency": {name: _rounded(count) for name, count in shopping},
    }
    unlike = {way["name"]: way for way in reversed(ways) if way["name"] != best["name"]}
    other = sorted((way for way in unlike.values() if way["priced"] == best["priced"]
                    and way["average"] < WORTH_MENTIONING * max(best["average"], 0.05)), key=lambda way: way["average"])[:OTHER_WAYS]
    result["otherWays"] = [{"way": way["name"], "average": _rounded(way["average"]), "basesNeeded": _rounded(way["used"]),
                            "baseKind": way["kind"]} for way in other]
    if not owned:
        # A base with the right modifier is often listed for less than it costs to roll.
        bargain = max((way for way in ways if way["recipe"].buy != Buy()),
                      key=lambda way: (best["average"] - way["currency"]) / way["used"], default=None)
        if bargain and bargain["currency"] < 0.7 * best["average"]:
            result["ifYouFindCheapBases"] = {
                "way": bargain["name"], "baseKind": bargain["kind"], "basesNeeded": _rounded(bargain["used"]),
                "currencyOnly": _rounded(bargain["currency"]),
                "worthItUnder": _rounded((best["average"] - bargain["currency"]) / bargain["used"]),
                "note": "Average cost is currencyOnly plus basesNeeded times what you pay for one base."}
    result["notes"] = [*([chosen] if chosen else []), *NOTES]
    if best["run"]["clicks"] / finished > MANY_USES:
        result["notes"].insert(0, f"This is a lot of work: about {_rounded(best['run']['clicks'] / finished):.0f} uses of currency per item.")
    if owned and not best["priced"]:
        result["notes"].insert(0, f"Your base alone succeeds {100 / best['used']:.0f}% of the time. Rolling another one like it is too rare "
                                  "to price, so the cost is currency only. Add what such a base costs you.")
    elif owned and best["used"] > 1.2:
        result["notes"].insert(0, f"Your base alone succeeds {100 / best['used']:.0f}% of the time. The average pays for more like it.")
    return {**result, "league": found["league"]}


def _kind(item: CraftItem, buy: Buy, wants: list, owned: bool) -> str:
    if owned:
        return "yours, then more like it"
    if buy == Buy():
        return "normal"

    def name(want) -> str:
        singles = want.options or (want,)
        return " or ".join(f"{craft_sim.affix_template(item, next(iter(single.tiers)))} (at least {single.floor:g})" for single in singles)

    return f"{buy.rarity} with {' and '.join(map(name, wants[:buy.wanted])) or 'any modifiers'}" + (f" and {buy.mods} in all" if buy.mods > buy.wanted else "")
