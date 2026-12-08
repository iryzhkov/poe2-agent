"""Simulate a way of crafting from a bought base to a finished rare item, and count what it uses up."""
from __future__ import annotations

import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from functools import lru_cache
from itertools import combinations, product
from math import prod
from pathlib import Path
from random import Random
from typing import Any

from . import crafting
from .crafting_tools import CraftItem, _method, rules
from .gamedata import clean_text

Row = dict[str, Any]

_WANT = re.compile(r"^>=\s*(\d+(?:\.\d+)?)\s+(.+)$")
_VALUE = re.compile(r"[-+]?\d+(?:\.\d+)?")
_ESSENCE = re.compile(r'\["Metadata[^"]+"\] = \{ name = "([^"]+)".*?mods = \{(.*)\}, \},')
SIDES = ("prefix", "suffix")
SIM_BASES = 200_000
ENOUGH_FINISHED = 1000
# Batches show how much the cost varies by luck.
BATCHES = 20
# Weights are whole numbers. Splitting a tier by its roll needs finer ones.
ROLL_PARTS = 1000
DEFAULT_MAX_USES = 200
SIDE_OMENS = {"chaos": "erasure", "annul": "annulment", "exalt": "exaltation", "desecrate": "necromancy",
              "essence": "crystallisation"}


def template(line: str) -> str:
    """A modifier line with its numbers replaced, so rolls of the same modifier match."""
    return _VALUE.sub("#", clean_text(line)).strip()


# What the item should have ------------------------------------------------------------------------

@dataclass(frozen=True)
class Want:
    """Modifier tiers that can satisfy a wish, and the roll it takes. The market is searched for the same roll.

    options are the single modifiers when any of several will do, such as any elemental resistance.
    """
    tiers: frozenset
    floor: float
    options: tuple = ()

    def least(self, affix) -> float:
        return next((want.floor for want in self.options if affix in want.tiers), self.floor)


def either(wants: list[Want]) -> Want:
    if len(wants) == 1:
        return wants[0]
    return Want(frozenset().union(*(want.tiers for want in wants)), min(want.floor for want in wants), tuple(wants))


def same(one: Want, other: Want) -> bool:
    """Whether both want the same modifier, perhaps with another least roll."""
    return {affix.family for affix in one.tiers} == {affix.family for affix in other.tiers}


def affix_template(item: CraftItem, affix) -> str:
    return " / ".join("#".join(words) for words, _ in item.rows[affix.id])


def value(item: CraftItem, affix, share: float) -> float:
    """The modifier's value at 0 (worst roll) to 1 (best roll). 'Adds # to #' counts as its average."""
    rolls = [sorted((abs(float(low)), abs(float(high)))) for _, numbers in item.rows[affix.id][:1] for low, high in numbers]
    return sum(low + (high - low) * share for low, high in rolls) / len(rolls) if rolls else 0.0


def roll_chance(item: CraftItem, affix, floor: float) -> float:
    """How often this tier rolls at least the floor. Two-number modifiers count by their average."""
    if value(item, affix, 0) >= floor:
        return 1.0
    ranges = []
    for low, high in item.rows[affix.id][0][1]:
        scale = 10 ** max(0, -low.as_tuple().exponent, -high.as_tuple().exponent)
        first, last = sorted((abs(int(low * scale)), abs(int(high * scale))))
        ranges.append([number / scale for number in range(first, last + 1)])
    rolls = [sum(values) / len(values) for values in product(*ranges)]
    return sum(number >= floor for number in rolls) / len(rolls)


@lru_cache(maxsize=2)
def essence_table(pob_dir: Path) -> dict[str, dict[str, str]]:
    """Essence name to the modifier it gives per item class, from Path of Building's game export."""
    try:
        text = (Path(pob_dir) / "src" / "Data" / "Essence.lua").read_text(encoding="utf-8")
    except OSError:
        return {}
    return {name: dict(re.findall(r'\["([^"]+)"\] = "([^"]+)"', mods)) for name, mods in _ESSENCE.findall(text)}


def replaces(name: str, table: dict[str, dict[str, str]]) -> bool:
    """Perfect and corrupted essences swap a modifier on a rare item. The others turn a magic item rare."""
    return name.startswith("Perfect ") or not name.startswith(("Lesser ", "Greater ")) and "Greater " + name not in table


def essence_mods(item: CraftItem, table: dict[str, dict[str, str]]) -> dict[str, Any]:
    """The modifier each essence gives this item. Essences that give a random one of several are left out."""
    found = {}
    for name, mods in table.items():
        key = mods.get(item.base["item_class"])
        if key in item.game.mods and not key.startswith("EssenceDisplay"):
            found[name] = item.make_affix(key, item.game.mods[key])
    return found


def abyssal_mods(item: CraftItem) -> tuple:
    """Modifiers only desecration can give this item."""
    return tuple(item.make_affix(key, mod) for key, mod in item.game.mods.items()
                 if mod.get("domain") == "desecrated" and mod.get("generation_type") in SIDES
                 and item.game.spawn_weight(mod, item.tags) > 0 and mod.get("required_level", 0) <= item.level)


def wish(item: CraftItem, want: str, special: tuple = ()) -> Want:
    """Read a want: a craft_odds selector, or a '#' template with a minimum roll from demand.

    Better tiers of the same modifier always count, since buyers take them too. special are modifiers
    that only essences or desecration give.
    """
    if "#" in want:
        match = _WANT.match(want.strip())
        floor, wanted = (float(match[1]), match[2]) if match else (0.0, want)
        key = template(wanted).casefold().replace("+", "")
        family = [affix for affix in dict.fromkeys((*item.natural, *special))
                  if affix_template(item, affix).casefold().replace("+", "") == key]
        if not family:
            raise ValueError(f"{wanted!r} cannot roll on {item.base['name']}.")
        legal = [affix for affix in family if affix.level <= item.level]
        if not legal:
            raise ValueError(f"{wanted!r} needs item level {min(affix.level for affix in family)}.")
        found = frozenset(affix for affix in legal if value(item, affix, 1) >= floor)
        if not found:
            best = max(value(item, affix, 1) for affix in legal)
            raise ValueError(f"{wanted!r} reaches at most {best:g} at item level {item.level}, not {floor:g}.")
        return Want(found, floor)
    if special and not item.select(want, item.natural) and (found := item.select(want, special)):
        return Want(frozenset(found), min(value(item, affix, 0) for affix in found))
    goal, unavailable = item.goal([want], "all")
    if unavailable:
        raise ValueError(unavailable[0])
    chosen = goal.choices[0]
    chosen |= {affix for affix in item.tiers for other in chosen if affix.family == other.family and affix.level > other.level}
    return Want(chosen, min(value(item, affix, 0) for affix in chosen))


# The base, its modifiers and the goal ----------------------------------------------------------------

@dataclass
class Bench:
    """Everything a recipe can put on one base.

    goal has the good enough rolls per wanted modifier. essences and abyssal list each modifier's rolls
    with their chance. blank is for checking a recipe without an item.
    """
    item: Any
    pool: crafting.Pool
    goal: tuple[frozenset, ...]
    essences: dict[str, tuple] = field(default_factory=dict)
    abyssal: tuple[tuple, ...] = ()
    table: dict[str, dict[str, str]] = field(default_factory=dict)
    prices: Row = field(default_factory=dict)
    blank: bool = False


def bench(item: CraftItem, wants: list[Want], table: dict[str, dict[str, str]], prices: Row) -> Bench:
    """Split every wanted tier into rolls that are good enough and rolls that are not."""
    for one, other in combinations(dict.fromkeys(want.tiers for want in wants), 2):
        if shared := one & other:
            raise ValueError(f"{affix_template(item, min(shared, key=lambda affix: affix.id))} is in two of your choices. "
                             'Ask for one choice with a number, such as "2 of fire res, cold res, life".')
    good: list[set] = [set() for _ in wants]
    graded: dict[Any, tuple] = {}

    def grade(affix) -> tuple:
        if affix not in graded:
            hits = [index for index, want in enumerate(wants) if affix in want.tiers]
            chance = roll_chance(item, affix, wants[hits[0]].least(affix)) if hits else 0.0
            whole = (affix.weight or 0) * ROLL_PARTS
            passing = round(whole * chance)
            rows = []
            if chance:
                rows.append((replace(affix, weight=passing or None), chance))
                for index in hits:
                    good[index].add(rows[0][0])
            if chance < 1:
                rows.append((replace(affix, weight=whole - passing or None), 1 - chance))
            graded[affix] = tuple(rows)
        return graded[affix]

    pool = crafting.Pool([row for affix in item.rolls for row, _ in grade(affix)], item.tags)
    essences = {name: grade(affix) for name, affix in essence_mods(item, table).items() if affix.level <= item.level}
    abyssal = tuple(grade(affix) for affix in abyssal_mods(item))
    return Bench(item, pool, tuple(map(frozenset, good)), essences, abyssal, table, prices)


# Recipe ----------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Buy:
    """The base a recipe starts from: how many of the wanted modifiers, in order, and modifiers in all.

    fractured means the first wanted one is fractured already.
    """
    rarity: str = "normal"
    wanted: int = 0
    mods: int = 0
    fractured: bool = False


@dataclass(frozen=True)
class Use:
    kind: str
    method: crafting.Method
    costs: dict[str, int]
    rarity: str
    result: str
    require_total: int | None = None
    aim: str = ""
    fill: bool = False
    gives: tuple = ()
    lord: str = ""
    reroll: str = ""
    needed: bool = False


@dataclass(frozen=True)
class Step:
    uses: tuple[Use, ...]
    until: int | None
    rest: bool
    mods: int | None
    maximum: int
    restart: bool


@dataclass(frozen=True)
class Recipe:
    buy: Buy
    steps: tuple[Step, ...]


def _omens(omens: list[str], action: str, code: str) -> tuple[Row, dict[str, int]]:
    effects: Row = {}
    costs = {}
    for omen in omens:
        effect = rules()["omens"].get(omen)
        if effect is None or action not in effect["actions"]:
            raise ValueError(f"{omen!r} cannot be used with {code}.")
        effects.update(effect)
        costs[effect["name"]] = 1
    return effects, costs


def _essence(bench: Bench, name: str, omens: list[str], bought: int) -> list[Use]:
    """An essence by name, or the best one for each wanted modifier that is not on the bought base."""
    swap = name == "perfect-essence" or name != "essence" and replaces(name, bench.table)
    if name in ("essence", "perfect-essence"):
        wanted = frozenset().union(*bench.goal[bought:])
        best: dict[int, tuple] = {}
        for key, rows in bench.essences.items():
            for affix, chance in rows:
                if affix in wanted and replaces(key, bench.table) == swap:
                    option = (-chance, bench.prices.get(key, {}).get("divine", float("inf")), key)
                    best[affix.groups] = min(best.get(affix.groups, option), option)
        if best:
            return [replace(use, needed=True) for key in dict.fromkeys(key for *_, key in sorted(best.values()))
                    for use in _essence(bench, key, omens, bought)]
        if not bench.blank:
            raise ValueError("No essence gives a wanted modifier on this base.")
    elif name not in bench.table:
        raise ValueError(f"Unknown essence {name!r}.")
    elif name not in bench.essences and not bench.blank:
        raise ValueError(f"{name} gives nothing that can be simulated on this base.")
    if omens and not swap:
        raise ValueError("Crystallisation omens work only with perfect and corrupted essences.")
    effects, costs = _omens(omens, "essence", name)
    method = crafting.Method(0, bench.item.limit("rare"), 1, swap, False, effects.get("remove_side", ""))
    return [Use("essence", method, {name: 1, **costs}, "rare" if swap else "magic", "rare", gives=bench.essences.get(name, ()))]


def _bone(bench: Bench, tier: str, omens: list[str], code: str) -> Use:
    effects, costs = _omens(omens, "desecrate", code)
    row = rules()["bones"]["tiers"].get(tier or "preserved")
    if row is None:
        raise ValueError(f"Unknown crafting method {code!r}.")
    bone = "Bone"
    if not bench.blank:
        item_class = bench.item.base["item_class"]
        bone = next((name for name, classes in rules()["bones"]["classes"].items() if item_class in classes), "Jawbone")
        if bench.item.level > row.get("maximum_item_level", 100):
            raise ValueError(f"{row['name']} {bone} needs item level {row['maximum_item_level']} or lower.")
        if "lord" in effects and bone not in ("Jawbone", "Collarbone"):
            raise ValueError("Omens that name an Abyssal lord work only on weapons and jewellery.")
    # The omen for a second reveal is used up only when the first one is not taken.
    reroll = next((effect["name"] for omen in omens if (effect := rules()["omens"][omen]).get("reroll")), "")
    costs.pop(reroll, None)
    method = crafting.Method(row.get("minimum", 0), bench.item.limit("rare"), 1, add_side=effects.get("add_side", ""))
    return Use("desecrate", method, {f"{row['name']} {bone}": 1, **costs}, "rare", "rare",
               lord=effects.get("lord", ""), reroll=reroll)


def _lord(bench: Bench, bought: int) -> list[str]:
    """The omen of the lord whose modifier is wanted, if it works on this base."""
    if bench.blank or bench.item.base["item_class"] in rules()["bones"]["classes"]["Rib"]:
        return []
    wanted = frozenset().union(*bench.goal[bought:])
    tags = {tag for rows in bench.abyssal if rows[0][0] in wanted
            for tag in bench.item.game.mods[rows[0][0].id]["implicit_tags"]}
    return [omen for omen, effect in rules()["omens"].items() if effect.get("lord") in tags][:1]


def left_for_last(bench: Bench, bought: int) -> int:
    """The wanted modifier the last desecration should give: one only it can give, else the rarest."""
    if not bench.goal:
        return -1
    abyssal = {affix for rows in bench.abyssal for affix, _ in rows}
    last = min(range(len(bench.goal)), key=lambda index: (
        index < bought, not bench.goal[index] & abyssal, sum(affix.weight or 0 for affix in bench.goal[index])))
    # Of two from the same options, the second one is missing longer.
    return max(index for index, options in enumerate(bench.goal) if options == bench.goal[last])


def _uses(bench: Bench, code: str, bought: int) -> list[Use]:
    """One currency with its omens.

    +side stands for the omen of whichever side helps at that moment, +fill for the side to fill up before
    chaos is used on the other one, and +lord for the Abyssal lord who has a wanted modifier.
    """
    name, *omens = code.split("+")
    kind = "essence" if name.endswith("essence") or "Essence of" in name else name.rpartition("-")[2]
    if "lord" in omens:
        if kind != "desecrate":
            raise ValueError(f"+lord cannot be used with {name}.")
        omens = [omen for omen in omens if omen != "lord"] + _lord(bench, bought)
        return _uses(bench, "+".join((name, *omens)), bought)
    if word := next((word for word in ("side", "fill") if word in omens), None):
        if kind not in SIDE_OMENS or word == "fill" and kind not in ("exalt", "desecrate"):
            raise ValueError(f"+{word} cannot be used with {name}.")
        rest = [omen for omen in omens if omen != word]
        return [replace(use, aim=side, fill=word == "fill") for side in SIDES
                for use in _uses(bench, "+".join((name, f"{side}-{SIDE_OMENS[kind]}", *rest)), bought)]
    if kind == "essence":
        return _essence(bench, name, omens, bought)
    if kind == "desecrate":
        return [_bone(bench, name.rpartition("-")[0], omens, code)]
    if name == "fracture" and not omens:
        return [Use("fracture", crafting.Method(0, bench.item.limit("rare"), 0), {"Fracturing Orb": 1}, "rare", "rare")]
    method, costs, _ = _method(bench.item, code)
    tier, _, tail = name.partition("-")
    currency = rules()["actions"][tail if tier in rules()["tiers"] and tail else name]
    return [Use("orb", method, costs, currency["rarity"], currency.get("result", currency["rarity"]), currency.get("require_total"))]


def _whole(row: Row, key: str, number: int, low: int, high: int) -> int | None:
    found = row.get(key)
    if found is not None and (type(found) is not int or not low <= found <= high):
        raise ValueError(f"Step {number}: {key} is a number from {low} to {high}.")
    return found


def _buy(bench: Bench, row: Row) -> Buy:
    if unknown := set(row) - {"buy", "with", "mods", "fractured"}:
        raise ValueError(f"Step 1 has unknown fields {', '.join(sorted(unknown))}. Use buy, with, mods and fractured.")
    if row["buy"] not in ("normal", "magic", "rare"):
        raise ValueError("buy is normal, magic or rare.")
    wanted = _whole(row, "with", 1, 0, 6) or 0
    mods = max(_whole(row, "mods", 1, 1, 6) or 0, wanted)
    if row["buy"] == "normal" and mods or row["buy"] != "normal" and not mods:
        raise ValueError("A normal base has no modifiers, and a magic or rare one needs with or mods.")
    if mods > 2 * bench.item.limit(row["buy"]):
        raise ValueError(f"A {row['buy']} base cannot have {mods} modifiers.")
    if wanted > len(bench.goal):
        raise ValueError(f"The base has {wanted} of the wanted modifiers, but only {len(bench.goal)} are wanted.")
    if not bench.blank and any(not any(affix.weight for affix in options) for options in bench.goal[:wanted]):
        raise ValueError("The base cannot drop with the first wanted modifiers. Put modifiers it can drop with first.")
    if fractured := bool(row.get("fractured")):
        if row["buy"] != "rare" or not wanted:
            raise ValueError("A fractured base is rare and has at least one of the wanted modifiers.")
    return Buy(row["buy"], wanted, mods, fractured)


def read_recipe(bench: Bench, rows: list[Row], ends: str = "rare") -> Recipe:
    """Check a recipe against the currency rules. It must end with a rare item, because those are priced."""
    if not isinstance(rows, list) or not rows:
        raise ValueError("A recipe is a list of steps such as {\"use\": \"greater-chaos\", \"until\": \"all\"}.")
    buy, steps, count = Buy(), [], len(bench.goal)
    if isinstance(rows[0], dict) and "buy" in rows[0]:
        buy = _buy(bench, rows[0])
    rarity = buy.rarity
    for number, row in enumerate(rows, 1):
        if number == 1 and isinstance(row, dict) and "buy" in row:
            continue
        codes = row.get("use") if isinstance(row, dict) else None
        codes = [codes] if isinstance(codes, str) else codes
        if not isinstance(codes, list) or not codes or not all(isinstance(code, str) for code in codes):
            raise ValueError(f"Step {number} must name a crafting method in use.")
        if unknown := set(row) - {"use", "until", "mods", "max", "restart"}:
            raise ValueError(f"Step {number} has unknown fields {', '.join(sorted(unknown))}. "
                             "Use use, until, mods, max and restart.")
        uses = tuple(use for code in codes for use in _uses(bench, code, buy.wanted))
        for use in uses:
            if use.rarity != rarity:
                raise ValueError(f"Step {number} ({', '.join(codes)}) needs a {use.rarity} item, but it is {rarity} then.")
        if len({use.result for use in uses}) > 1:
            raise ValueError(f"Step {number}: the methods must leave the same rarity.")
        rarity = uses[0].result
        until = row.get("until")
        rest = until == "rest"
        until = count if until == "all" else count - 1 if rest else until
        if until is not None and (type(until) is not int or until < (0 if rest else 1)):
            raise ValueError(f"Step {number}: until is a number of wanted modifiers, \"all\" or \"rest\".")
        mods = _whole(row, "mods", number, 1, 6)
        maximum = _whole(row, "max", number, 1, 5000) or (DEFAULT_MAX_USES if until is not None or mods else 1)
        steps.append(Step(uses, None if until is None else min(until, count), rest, mods, maximum,
                          bool(row.get("restart", until is not None))))
    if rarity != ends or not steps:
        raise ValueError(f"The recipe ends with a {rarity} item, but prices are for rare items.")
    return Recipe(buy, tuple(steps))


# Simulation --------------------------------------------------------------------------------------------

def _draw(rows: tuple, rng: Random):
    """One of a modifier's rolls by its chance."""
    return rows[0][0] if len(rows) == 1 or rng.random() < rows[0][1] else rows[1][0]


class Work:
    """One item on the bench."""

    def __init__(self, bench: Bench, buy: Buy, rng: Random):
        self.bench, self.rng, self.rarity = bench, rng, buy.rarity
        self.pool = bench.pool
        self.pool.fractured = frozenset()
        self.state: tuple = ()
        self.fractured = self.crafted = self.desecrated = None
        self.last = left_for_last(bench, buy.wanted)
        # The same options can be wanted several times, such as two of three resistances.
        self.place = [bench.goal[:index].count(options) for index, options in enumerate(bench.goal)]
        method = crafting.Method(0, bench.item.limit(buy.rarity))
        for options in bench.goal[:buy.wanted]:
            blocked = self.groups()
            rows, cumulative = crafting.weighted(sorted((a for a in options if not a.groups & blocked), key=lambda a: a.id))
            if rows:
                self.state += tuple(rng.choices(rows, cum_weights=cumulative))
        if buy.fractured and self.state:
            self.fractured = self.state[0]
            self.pool.fractured = frozenset((self.fractured,))
        wanted = frozenset().union(*bench.goal)
        for _ in range(50):
            if len(self.state) >= buy.mods:
                break
            # A cheap base does not come with more of the wanted modifiers than asked for.
            added = self.pool.draw(self.state, method, rng)
            if added is not None and added not in wanted:
                self.state = (*self.state, added)

    def groups(self) -> int:
        return sum(affix.groups for affix in self.state)

    def lacks(self, index: int, state=None) -> bool:
        options, state = self.bench.goal[index], self.state if state is None else state
        if not self.place[index]:
            return options.isdisjoint(state)
        return sum(affix in options for affix in state) <= self.place[index]

    def missing(self) -> list[frozenset]:
        return [options for index, options in enumerate(self.bench.goal) if self.lacks(index)]

    def wanted(self, affix) -> bool:
        """Whether the item needs this modifier. A third resistance is spare when two are wanted."""
        return any(affix in options and sum(other in options for other in self.state) <= self.bench.goal.count(options)
                   for options in self.bench.goal)

    def reached(self, step: Step) -> bool:
        if step.rest:
            state = [affix for affix in self.state if affix is not self.desecrated]
            return not any(self.lacks(index, state) for index in range(len(self.bench.goal)) if index != self.last)
        return step.until is not None and len(self.bench.goal) - len(self.missing()) >= step.until

    def safe(self, use: Use) -> bool:
        """Whether no wanted modifier can be lost, and chaos can only add where something is missing.

        With more than one modifier that is not fractured, chaos needs the other side full, so the new
        modifier takes the place of the removed one, and the modifiers worth keeping must not be the lowest.
        """
        losses = self.losses(use)
        if any(affix is not None and self.wanted(affix) for affix in losses):
            return False
        if use.kind != "orb" or not (use.method.removes and use.method.additions):
            return True
        if len(self.state) - (self.fractured in self.state) <= 1:
            return True
        sides = {affix.side for index, options in enumerate(self.bench.goal) if index != self.last
                 and self.lacks(index) for affix in options}
        return all(affix.side in sides and all(self.full(side, use.method.limit) for side in SIDES if side != affix.side)
                   for affix in losses)

    def full(self, side: str, limit: int) -> bool:
        return sum(affix.side == side for affix in self.state) >= limit

    def losses(self, use: Use) -> list:
        """The modifiers a use can remove, or None in the list when it removes nothing."""
        method = use.method
        if use.kind == "orb":
            return [affix for _, affix in self.pool.removals(self.state, method)] if method.removes else [None]
        if use.kind == "essence" and method.removes:
            side = use.gives[0][0].side
            sides = {side} if self.full(side, method.limit) else set(SIDES)
            return [affix for affix in self.state if affix is not self.fractured and affix.side in sides
                    and method.remove_side in ("", affix.side)]
        if use.kind == "desecrate":
            others = [affix for affix in self.state if affix is not self.desecrated]
            if self.desecrated in self.state and self.wanted(self.desecrated):
                return [self.desecrated]
            sides = [method.add_side] if method.add_side else list(SIDES)
            if any(sum(affix.side == side for affix in others) < method.limit for side in sides):
                return [None]
            return [affix for affix in others if affix is not self.fractured and affix.side in sides]
        return [None]

    def possible(self, use: Use, replace_desecrated: bool) -> bool:
        method = use.method
        if self.rarity != use.rarity or use.require_total is not None and len(self.state) != use.require_total:
            return False
        if use.kind == "fracture":
            # Since 1.0 the orb needs 4 fracturable modifiers, and a desecrated modifier is not one.
            fracturable = sum(affix is not self.desecrated for affix in self.state)
            return self.fractured is None and fracturable >= rules()["fracture_minimum"]
        if use.kind == "essence" and (self.crafted in self.state or self.groups() & use.gives[0][0].groups):
            return False
        if use.needed and not any(affix in options for options in self.missing() for affix, _ in use.gives):
            return False
        if use.kind == "desecrate" and self.desecrated in self.state and not replace_desecrated:
            return False
        if use.kind == "orb" and method.additions:
            if len(self.state) + method.additions - method.removes > 2 * method.limit:
                return False
            if not method.removes and method.add_side and self.full(method.add_side, method.limit):
                return False
        if use.fill:
            # The side of the modifier left for last is filled up, and the desecrated one holds its place.
            side = next(iter(self.bench.goal[self.last])).side
            return use.aim == side and not self.full(side, method.limit)
        if use.aim and use.kind == "orb" and method.removes and method.additions:
            sides = {affix.side for options in self.missing() for affix in options}
            if not any(side == use.aim or not self.full(side, method.limit) for side in sides):
                return False
        if use.aim and not method.removes:
            # A side omen that adds is for a side where something is missing.
            missing = self.missing()
            if use.kind == "desecrate":
                only = {affix for rows in self.bench.abyssal for affix, _ in rows}
                missing = [options for options in missing if options & only] or missing
            if not any(affix.side == use.aim for options in missing for affix in options):
                return False
        return bool(self.losses(use))

    def choose(self, uses: tuple[Use, ...], replace_desecrated: bool) -> Use | None:
        """The first safe use of the list, else the one least likely to remove a wanted modifier."""
        best = None
        for use in uses:
            if not self.possible(use, replace_desecrated):
                continue
            if len(uses) == 1 or self.safe(use):
                return use
            losses = self.losses(use)
            risk = sum(affix is not None and self.wanted(affix) for affix in losses) / len(losses)
            if best is None or risk < best[0]:
                best = risk, use
        return best[1] if best else None

    def remove(self, affix) -> None:
        self.state = tuple(other for other in self.state if other is not affix)

    def apply(self, use: Use, spent: Counter) -> bool:
        """Use the currency. False ends this item: the wrong modifier got fractured."""
        if use.kind == "orb":
            result, removed = self.pool.sample(self.state, use.method, self.rng)
            if result is None:
                # The removal went through, then nothing could be added, so only the annulment is used up.
                spent.update({name: count for name, count in use.costs.items() if "Annulment" in name} or use.costs)
                self.remove(removed)
                return True
            self.state = result
        elif use.kind == "fracture":
            options = [affix for affix in self.state if affix is not self.desecrated]
            self.fractured = self.rng.choice(options)
            self.pool.fractured = frozenset((self.fractured,))
        elif use.kind == "essence":
            if use.method.removes:
                self.remove(self.rng.choice(self.losses(use)))
            self.crafted = _draw(use.gives, self.rng)
            self.state = (*self.state, self.crafted)
        else:
            self.desecrate(use, spent)
        spent.update(use.costs)
        self.rarity = use.result
        return use.kind != "fracture" or self.wanted(self.fractured)

    def desecrate(self, use: Use, spent: Counter) -> None:
        method = use.method
        if self.desecrated in self.state:
            spent.update({"Orb of Annulment": 1, "Omen of Light": 1})
            self.remove(self.desecrated)
        sides = [side for side in SIDES if method.add_side in ("", side)]
        if open_sides := [side for side in sides if not self.full(side, method.limit)]:
            side = self.rng.choice(open_sides)
        else:
            lost = self.rng.choice([a for a in self.state if a is not self.fractured and a.side in sides])
            self.remove(lost)
            side = lost.side
        missing = self.missing()
        offers: list = []
        for reveal in range(2 if use.reroll else 1):
            if reveal:
                spent[use.reroll] += 1
            offers = self.offers(use, side)
            if any(affix in options for affix in offers for options in missing):
                break
        if not offers:
            return
        needed = 0
        for options in missing:
            for affix in options:
                needed |= affix.groups
        # A wanted one, else one that does not block a wanted one, else the one whittling removes last.
        self.desecrated = max(offers, key=lambda affix: (any(affix in options for options in missing),
                                                         not affix.groups & needed, affix.level))
        self.state = (*self.state, self.desecrated)

    def offers(self, use: Use, side: str) -> list:
        """Three modifiers to choose from. One is always an Abyssal one when the side has any."""
        tags, minimum, _, blocked = self.pool.constraints(self.state, use.method)
        found: list = []
        for index in range(3):
            if not index:
                rows = [rows for rows in self.bench.abyssal if rows[0][0].side == side and not rows[0][0].groups & blocked
                        and (not use.lord or use.lord in self.bench.item.game.mods[rows[0][0].id]["implicit_tags"])]
                if rows:
                    found.append(_draw(self.rng.choice(rows), self.rng))
                    blocked |= found[-1].groups
                    continue
            affixes, cumulative = self.pool._draw_table(tags, minimum, (side,), blocked)
            if affixes:
                found.append(self.rng.choices(affixes, cum_weights=cumulative)[0])
                blocked |= found[-1].groups
        return found


def run_once(bench: Bench, recipe: Recipe, rng: Random, spent: Counter) -> tuple[bool, int]:
    """Take one base through the recipe. Adds the currency used to spent and returns the number of clicks."""
    work, clicks = Work(bench, recipe.buy, rng), 0
    for step in recipe.steps:
        for _ in range(step.maximum):
            if work.reached(step) or len(work.state) == step.mods:
                break
            use = work.choose(step.uses, step.until is not None)
            if use is None:
                if work.fractured is None and any(other.kind == "fracture" for other in step.uses):
                    return False, clicks
                break
            clicks += 1
            if not work.apply(use, spent):
                return False, clicks
        if step.until is not None and step.restart and not work.reached(step):
            return False, clicks
        if work.rarity != step.uses[0].result:
            return False, clicks
    return not work.missing(), clicks


def simulate(bench: Bench, recipe: Recipe, *, seconds: float, seed: int = 52) -> Row:
    """Craft until enough items are finished. The time limit cuts off recipes that rarely finish.

    items has what each finished item took, its failed bases included.
    """
    rng = Random(seed)
    items: list[tuple[int, Counter]] = []
    bases, used = 0, Counter()
    batches = [{"basesTried": 0, "finished": 0, "clicks": 0, "spent": Counter()} for _ in range(BATCHES)]
    started, finished = time.monotonic(), 0
    for tried in range(SIM_BASES):
        if finished >= ENOUGH_FINISHED:
            break
        if not tried % 16:
            spent_time = time.monotonic() - started
            if spent_time > seconds or spent_time > seconds / 2 and not finished:
                break
        batch = batches[tried % BATCHES]
        spent: Counter = Counter()
        done, clicks = run_once(bench, recipe, rng, spent)
        batch["spent"].update(spent)
        used.update(spent)
        bases += 1
        if done:
            items.append((bases, used))
            bases, used = 0, Counter()
        batch["basesTried"] += 1
        batch["finished"] += done
        batch["clicks"] += clicks
        finished += done
    total = sum((batch["spent"] for batch in batches), Counter())
    return {**{key: sum(batch[key] for batch in batches) for key in ("basesTried", "finished", "clicks")},
            "spent": total, "batches": batches, "items": items}


def make_base(bench: Bench, buy: Buy, *, seconds: float) -> list[Row]:
    """Simulate rolling the base a recipe starts from yourself, with each tier of currency.

    What a base costs to make is a fair guess at its price when none is listed. Wrong rolls are thrown away.
    """
    part = replace(bench, goal=bench.goal[:buy.wanted])
    runs = []
    for tier in ("", "greater-", "perfect-"):
        steps: list[Row] = [{"use": f"{tier}transmute"}]
        if buy.rarity == "magic" and buy.mods > 1:
            steps.append({"use": f"{tier}augment"})
        if buy.rarity == "rare":
            if buy.wanted:
                steps.append({"use": f"{tier}augment", "until": min(buy.wanted, 2)})
            steps.append({"use": f"{tier}regal"})
            steps.append({"use": f"{tier}exalt", "mods": max(buy.mods, 3)})
            if buy.fractured:
                steps += [{"use": f"{tier}exalt", "mods": rules()["fracture_minimum"]}, {"use": "fracture"}]
        runs.append(simulate(part, read_recipe(part, steps, ends=buy.rarity), seconds=seconds))
    return runs


def fits(item: CraftItem, wants: list[Want]) -> bool:
    """Whether the wanted modifiers can be on one item. One modifier per group and side is enough to see it."""
    options = [list({(affix.side, affix.groups): affix for affix in want.tiers}.values()) for want in wants]
    if prod(map(len, options)) > 100_000:
        return True
    for picked in product(*options):
        counts = defaultdict(int)
        blocked = 0
        for affix in picked:
            if blocked & affix.groups:
                break
            blocked |= affix.groups
            counts[affix.side] += 1
        else:
            if max(counts.values()) <= item.rare_limit:
                return True
    return False
