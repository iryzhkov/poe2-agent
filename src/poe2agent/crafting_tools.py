"""Resolve crafting inputs against RePoE, then report odds and cached currency costs."""
from __future__ import annotations

import math
import re
from collections import defaultdict
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from . import affix_weights, crafting, crafting_copy, economy, item_check, search_goals
from .gamedata import clean_text

_HEADER_NAME = re.compile(r'\bModifier\s+"([^"]+)"', re.I)
_TIER = re.compile(r"^(?:t(?:ier\s*)?(\d+)\s+(.+)|(.+?)\s+t(?:ier\s*)?(\d+))$", re.I)
_MINIMUM = re.compile(r"^>=\s*(\d+(?:\.\d+)?)\s*(%?)\s*(.+)$")


@lru_cache(maxsize=1)
def rules():
    return yaml.safe_load(Path(__file__).with_name("data").joinpath("crafting.yaml").read_text(encoding="utf-8"))


# Player shorthand for words the modifier text spells out.
_SHORTHAND = {"res": "resistance", "regen": "regeneration", "dmg": "damage", "crit": "critical",
              "ele": "elemental", "es": "energy shield"}


def _words(text):
    return " ".join(_SHORTHAND[word] if word in _SHORTHAND else word for word in re.findall(r"\w+", text.casefold()))


def _core(text):
    return [word for word in _words(text).split() if not word.isdigit() and word not in ("to", "increased")]


def _contains(needle, text):
    return f" {needle} " in f" {_words(text)} "


def _number(value):
    return None if value is None else float(f"{value:.3g}")


def _round(result: Any) -> Any:
    if isinstance(result, dict):
        return {key: _round(value) for key, value in result.items()}
    if isinstance(result, list):
        return [_round(value) for value in result]
    return _number(result) if isinstance(result, float) else result


def _base(game, name, rarity):
    try:
        return game.base_by_name(name)[1]
    except KeyError:
        if rarity != "magic":
            raise
        # Magic names may have an affix name before or after the actual base.
        candidates = [base for key, base in game.bases.items() if game._is_real_base(key, base)
                      and _contains(_words(base["name"]), name)]
        if not candidates:
            raise
        return max(candidates, key=lambda base: len(base["name"]))


class CraftItem:
    def __init__(self, game, item, item_level=None, fractured=(), extra_tags=()):
        self.game = game
        self.notes = []
        copied = None
        if isinstance(item, str) and item_check.is_item(item):
            if len(item) > item_check.TEXT_LIMIT:
                raise ValueError("The copied item is too long.")
            copied = item_check.parse_text(item, modifier_headers=True)
            if copied["unrevealed"]:
                raise ValueError("An unrevealed modifier is unknown. Reveal it before calculating odds.")
            if copied["flags"]:
                raise ValueError("Cannot model this item because it is " + ", ".join(copied["flags"]).lower() + ".")
            item = {"base": copied["base"], "item_level": copied["itemLevel"], "rarity": copied["rarity"]}
        elif isinstance(item, str):
            item = {"base": item, "rarity": "normal"}
        if not isinstance(item, dict) or not isinstance(item.get("base"), str):
            raise ValueError("Supply a base name, copied item text or an object with base and item_level.")
        unknown = set(item) - {"base", "item_level", "rarity", "mods"}
        if unknown:
            raise ValueError(f"Unknown item field {', '.join(sorted(unknown))}. Use base, item_level, rarity and mods.")
        self.level = item.get("item_level") if item_level is None else item_level
        if not isinstance(self.level, int) or isinstance(self.level, bool) or self.level < 1:
            raise ValueError("Supply the item's actual item_level.")
        if copied and copied["itemLevel"] and self.level != copied["itemLevel"]:
            raise ValueError("The requested level differs from the copied item's item level.")
        self.rarity = str(item.get("rarity", "rare")).lower()
        if self.rarity not in ("normal", "magic", "rare"):
            raise ValueError("Crafting supports normal, magic and rare equipment and basic jewels.")
        self.base = _base(game, item["base"], self.rarity)
        # Extra tags open modifier pools the base alone cannot roll, such as a rune's Marksman modifiers.
        self.tags = frozenset(self.base.get("tags", ())) | frozenset(extra_tags)
        jewel = self.base.get("item_class") == rules()["jewel_class"]
        if self.base.get("domain") not in rules()["domains"]:
            raise ValueError("This item domain has a different crafting pool.")
        self.rare_limit = rules()["limits"]["rare_jewel" if jewel else "rare"]
        self.estimates = affix_weights.load()
        self.mapping = self.estimates.mapped(game, self.base, self.level) if self.estimates else None
        self.weights = self.mapping["weights"] if self.mapping else {}
        self.group_bits = {}
        self.affixes = {}
        self.rows = {}
        self.ranks = {}

        families = defaultdict(list)
        for key, mod in game.mods.items():
            if mod.get("domain") != self.base.get("domain") or mod.get("generation_type") not in ("prefix", "suffix"):
                continue
            if game.spawn_weight(mod, self.tags) <= 0 or mod.get("is_essence_only"):
                continue
            a = self.make_affix(key, mod)
            families[a.family].append(a)
        for family in families.values():
            family.sort(key=lambda a: (-a.level, a.id))
            self.ranks.update((a, rank) for rank, a in enumerate(family, 1))
        self.natural = tuple(self.affixes.values())
        self.tiers = tuple(a for a in self.natural if a.level <= self.level)
        by_group = defaultdict(set)
        for a in self.natural:
            by_group[(a.side, tuple(sorted(a.family[1])))].add(a.family)
        anonymous = []
        for index, row in enumerate(self.mapping["unmatchedRows"] if self.mapping else ()):
            groups = row["groups"] or (f"unknown:{row['label']}",)
            siblings = by_group[(row["side"], groups)]
            family = next(iter(siblings)) if len(siblings) == 1 else (row["side"], groups, row["label"])
            anonymous.append(crafting.Affix(f"unknown:{index}", row["side"], row["level"], family,
                                            self.bits(groups), row["weight"]))
        self.rolls = (*self.tiers, *anonymous)

        existing = item.get("mods", [])
        if not isinstance(existing, list) or not all(isinstance(s, str) for s in existing):
            raise ValueError("The item's mods must be a list of modifier names with their exact tiers.")
        if copied:
            self.state, marked = self.copied_affixes(copied["mods"])
        else:
            self.state, marked = tuple(self.existing(s) for s in existing), set()
        self.fractured = frozenset(marked | {self.on_item(s) for s in fractured})
        if not self.valid_state(self.state):
            raise ValueError("Item modifiers exceed the slot limits or share an exclusive modifier group.")
        if self.rarity == "magic" and not self.state:
            raise ValueError("A magic item must have at least one modifier.")
        self.pool = crafting.Pool(self.rolls, self.tags, self.fractured)

    def limit(self, rarity):
        return self.rare_limit if rarity == "rare" else rules()["limits"][rarity]

    def make_affix(self, key, mod):
        if key not in self.affixes:
            rows = search_goals._translations(mod)
            family = search_goals._family(key, mod, rows)
            bits = self.bits(family[1])
            self.affixes[key] = crafting.Affix(
                key, family[0], mod.get("required_level", 0), family, bits, self.weights.get(key),
                tuple((row["tag"], int(row["weight"])) for row in mod.get("spawn_weights", ())),
                frozenset(mod.get("adds_tags", ())),
            )
            self.rows[key] = rows
        return self.affixes[key]

    def bits(self, groups):
        bits = 0
        for group in groups:
            bits |= self.group_bits.setdefault(group, 1 << len(self.group_bits))
        return bits

    def valid_state(self, state):
        counts = defaultdict(int)
        groups = 0
        for a in state:
            counts[a.side] += 1
            if groups & a.groups or counts[a.side] > self.limit(self.rarity):
                return False
            groups |= a.groups
        return True

    def line(self, affix):
        return clean_text(self.game.mods[affix.id].get("text")).replace("\n", " / ")

    def label(self, a):
        mod = self.game.mods[a.id]
        return f"{a.side} {self.line(a)} ({mod.get('name') or 'unnamed'}, T{self.ranks.get(a, '?')})"

    def describe(self, a):
        return {"modifier": self.line(a), "name": self.game.mods[a.id].get("name"), "tier": self.ranks.get(a),
                "level": a.level, "side": a.side, "id": a.id}

    def select(self, selector, pool, *, exact_tier=False):
        selector = selector.strip()
        tier = _TIER.fullmatch(selector)
        rank = int(tier[1] or tier[4]) if tier else None
        minimum = _MINIMUM.fullmatch(selector.strip())
        if selector.strip().startswith(">=") and minimum is None:
            raise ValueError(f"Write a value target like >=40% lightning resistance. Got {selector!r}.")
        query = minimum[3] if minimum else (tier[2] or tier[3]) if tier else selector
        query = query.strip()
        needle = _words(query)
        if not needle or rank == 0:
            raise ValueError(f"Invalid modifier selector {selector!r}.")
        by_id = [a for a in pool if a.id.casefold() == query.casefold()]
        if by_id and not tier and not minimum:
            return by_id
        matches = by_id or [a for a in pool if _contains(needle, self.line(a))
                            or _words(self.game.mods[a.id].get("name") or "") == needle
                            or any(_words(group) == needle for group in a.family[1])]
        distinct = {a.family for a in matches}
        if len(distinct) > 1:
            # "maximum mana" is the modifier that says only that, not a hybrid with spell damage.
            alone = [a for a in matches if _core(self.line(a)) == _core(query)]
            if len({a.family for a in alone}) == 1:
                matches = alone
                distinct = {a.family for a in matches}
        if len(distinct) > 1:
            examples = {}
            for a in matches:
                examples.setdefault(a.family, self.label(a))
            labels = list(examples.values())
            raise ValueError(f"{selector!r} matches several modifier families. Use a more specific name or modifier ID. "
                             + " Examples: " + ", ".join(labels[:4]))
        if rank is not None and matches:
            maximum = max((self.ranks.get(a, 0) for a in self.natural if a.family in distinct), default=0)
            if rank > maximum:
                raise ValueError(f"{selector!r} asks for T{rank}, but {self.label(matches[0])} has {maximum} tiers.")
            matches = [a for a in matches if a in self.ranks and
                       (self.ranks[a] == rank if exact_tier else self.ranks[a] <= rank)]
        if minimum:
            floor = Decimal(minimum[1])
            matches = [a for a in matches if any(
                len(rolls) == 1 and _contains(needle, "".join(words))
                and (not minimum[2] or words[1].startswith("%")) and rolls[0][0] >= floor
                for words, rolls in self.rows[a.id]
            )]
        return matches

    def existing(self, selector):
        matches = self.select(selector, self.tiers, exact_tier=True)
        if len(matches) != 1:
            raise ValueError(f"Cannot identify the current affix {selector!r}. Use its exact tier or modifier ID.")
        return matches[0]

    def on_item(self, selector):
        matches = self.select(selector, self.state, exact_tier=True)
        if len(matches) != 1:
            raise ValueError(f"Cannot identify one current affix for {selector!r}.")
        return matches[0]

    def copied_affixes(self, rows):
        implicit_kinds = {"implicit", "rune", "enchant"}
        rows = [row for row in rows if row["kind"] not in implicit_kinds and
                not re.match(r"\{\s*(Implicit|Rune|Enchant)\b", row.get("header", ""), re.I)]
        if not rows:
            return (), set()
        if any(not row.get("header") for row in rows):
            self.notes.append("Plain copy may hide fractures and merge lines. Supply fractured explicitly or use advanced copy.")
        natural = list(self.tiers)
        by_shape = defaultdict(list)
        for affix in natural:
            for words, _ in self.rows[affix.id][:1]:
                by_shape[tuple(word.casefold() for word in words)].append(affix)
        copied = [search_goals._translations({"text": item_check._RANGE.sub(r"\1", row["line"])}) for row in rows]
        numbers = [tuple(item_check._RANGE.finditer(row["line"])) for row in rows]

        def matches(affix, index):
            expected = self.rows[affix.id]
            if not expected or index + len(expected) > len(rows):
                return False
            for offset, (words, rolls) in enumerate(expected):
                pos = index + offset
                if len(copied[pos]) != 1:
                    return False
                actual, value = copied[pos][0]
                if tuple(map(str.casefold, words)) != tuple(map(str.casefold, actual)):
                    return False
                if len(value) != len(rolls) or any(not lo <= pair[0] <= hi for (lo, hi), pair in zip(rolls, value)):
                    return False
                # Advanced tooltips give the roll and sometimes the exact tier range.
                if numbers[pos] and len(numbers[pos]) == len(rolls):
                    ranges = tuple(tuple(sorted((Decimal(m[2]), Decimal(m[3])))) for m in numbers[pos])
                    if ranges != rolls:
                        return False
            return True

        if not any(row.get("header") for row in rows) and all(len(line) == 1 for line in copied):
            shapes = [crafting_copy.shape(line[0][0]) for line in copied]
            if len(set(shapes)) == len(shapes):
                special = [row["kind"] for row in rows if row["kind"] in ("crafted", "desecrated")]
                available = list(natural)
                if special:
                    for key, mod in self.game.mods.items():
                        if (mod.get("domain") == self.base.get("domain")
                                and mod.get("generation_type") in ("prefix", "suffix") and key not in self.affixes):
                            parsed = search_goals._translations(mod)
                            if parsed and all(crafting_copy.shape(words) in shapes for words, _ in parsed):
                                available.append(self.make_affix(key, mod))
                solutions, complete = crafting_copy.explain(
                    rows, copied, numbers, available, self.rows, self.valid_state,
                )
                return self.resolve_copy(solutions, complete)

        candidates = []
        for index, row in enumerate(rows):
            header = row.get("header", "")
            shape = tuple(word.casefold() for word in copied[index][0][0]) if copied[index] else ()
            choices = by_shape[shape]
            named = _HEADER_NAME.search(header)
            side = re.search(r"\b(Prefix|Suffix)\s+Modifier\b", header, re.I)
            kinds = row["kind"] + " " + header.casefold()
            if "desecrated" in kinds or "crafted" in kinds or named:
                choices = list(choices)
                special = "desecrated" in kinds or "crafted" in kinds
                for key, mod in self.game.mods.items():
                    if (mod.get("domain") != self.base.get("domain")
                            or mod.get("generation_type") not in ("prefix", "suffix")
                            or (named and (mod.get("name") or "").casefold() != named[1].casefold())
                            or (not special and key not in self.affixes)):
                        continue
                    translated = search_goals._translations(mod)
                    if translated and tuple(w.casefold() for w in translated[0][0]) == shape:
                        affix = self.make_affix(key, mod)
                        if affix not in choices:
                            choices.append(affix)
            options = [a for a in choices if matches(a, index)
                       and (not named or (self.game.mods[a.id].get("name") or "").casefold() == named[1].casefold())
                       and (not side or a.side == side[1].lower())]
            if header:
                end = index + 1
                while end < len(rows) and rows[end].get("header") == header:
                    end += 1
                options = [a for a in options if index + len(self.rows[a.id]) == end]
            candidates.append([(a, "fractured" in kinds, index + len(self.rows[a.id])) for a in options])

        found = []

        def cover(index, state, marks):
            if index == len(rows):
                found.append((state, marks))
                return
            for affix, marked, end in candidates[index]:
                new = (*state, affix)
                if len(found) < 2 and self.valid_state(new):
                    cover(end, new, marks | ({affix} if marked else set()))

        cover(0, (), set())
        return self.resolve_copy(found, len(found) < 2)

    def resolve_copy(self, found, complete):
        if len(found) == 1 and complete:
            return found[0]
        if not found and complete:
            raise ValueError("Could not identify every copied modifier. Use Alt while copying or give the base and exact tiers.")
        alternatives = [[self.describe(a) for a in state] for state, _ in found[:3]]
        shared = set(found[0][0]).intersection(*(set(state) for state, _ in found[1:])) if found and complete else set()
        raise crafting_copy.AmbiguousCopy(alternatives, [self.describe(a) for a in sorted(shared, key=lambda a: a.id)])

    def coverage(self, state=None, method=None, pool=None):
        if self.mapping is None or self.estimates is None:
            return {"note": "Craft of Exile weights unavailable for this base. Run poe2 data affix-weights update."}
        missing = self.mapping["unmatchedRows"]
        matched_weight = sum(self.weights.values())
        unknown_weight = sum(row["weight"] for row in missing)
        result = {"source": self.estimates.source, "matchedWeight": matched_weight, "unmatchedWeight": unknown_weight,
                  "unmatchedWeightShare": unknown_weight / (matched_weight + unknown_weight)
                  if matched_weight + unknown_weight else None,
                  "unmatchedTiers": len(missing),
                  "gameTiersWithoutWeight": sum(a.weight is None for a in self.tiers)}
        if state is not None and method is not None and pool is not None:
            eligible = pool.eligible(state, method)
            result["eligibleUnmatchedWeight"] = sum(a.weight or 0 for a in eligible if a not in self.ranks)
        return result

    def goal(self, want, match):
        choices, unavailable = [], []
        for selector in want:
            all_tiers = self.select(selector, (*self.natural, *(a for a in self.state if a not in self.natural)))
            if not all_tiers:
                raise ValueError(f"No tier matches {selector!r} on {self.base['name']}.")
            legal = frozenset(a for a in all_tiers if a in self.state or a.level <= self.level)
            if not legal:
                unavailable.append(f"{selector} needs item level {min(a.level for a in all_tiers)} or higher.")
            choices.append(legal)
        return crafting.Goal(tuple(choices), match == "any"), unavailable


def _method(item, code):
    action, *omens = code.split("+")
    tier, sep, tail = action.partition("-")
    config = rules()
    if sep and tier in config["tiers"]:
        action = tail
    else:
        tier = "normal"
    row = config["actions"].get(action)
    if row is None or ("floor" not in row and tier != "normal"):
        raise ValueError(f"Unknown crafting method {code!r}.")
    tier_row = config["tiers"][tier]
    conditions, costs = {}, {tier_row["name_prefix"] + row["orb"]: 1}
    if action == "annul-exalt":
        costs[config["actions"]["annul"]["orb"]] = 1
    sides = set()
    for omen in omens:
        effect = config["omens"].get(omen)
        if effect is None or action not in effect["actions"]:
            raise ValueError(f"{omen!r} cannot be used with {action}.")
        side = "remove" if "lowest" in effect or "remove_side" in effect else "add"
        if side in sides:
            raise ValueError("Use at most one omen per currency.")
        sides.add(side)
        costs[effect["name"]] = 1
        conditions.update(effect)
    result_rarity = row.get("result", row["rarity"])
    remove_side, add_side = conditions.get("remove_side", ""), conditions.get("add_side", "")
    # Adding on a side we may not remove from can fill it after a single cycle.
    repeat = row.get("repeat", False) and (not add_side or add_side == remove_side)
    method = crafting.Method(
        tier_row.get(row.get("floor"), 0), item.limit(result_rarity),
        conditions.get("add", row.get("add", 0)), row.get("remove", False), conditions.get("lowest", False),
        remove_side, add_side, repeat,
    )
    if item.rarity != row["rarity"]:
        return method, costs, f"This method requires a {row['rarity']} item."
    if "require_total" in row and len(item.state) != row["require_total"]:
        return method, costs, f"This method requires {row['require_total']} current modifier."
    if len(item.state) + method.additions - method.removes > 2 * method.limit:
        return method, costs, "There are too few open slots."
    return method, costs, None


def _default_methods(item):
    if item.rarity == "rare":
        actions = ["chaos"] if item.state else ["exalt"]
        if len(item.state) > 1:
            actions.append("chaos+whittling")
        if item.state and len(item.state) < 2 * item.rare_limit:
            actions.append("exalt")
    elif item.rarity == "magic":
        actions = ["regal", *(["augment"] if len(item.state) == 1 else [])]
    else:
        actions = ["transmute"]
    return [row["name_prefix"].lower().strip().replace(" ", "-") + "-" + action
            if row["name_prefix"] else action for action in actions for row in rules()["tiers"].values()]


def _kept(item, method, keep, goal, pool):
    if keep is not None:
        return frozenset(item.on_item(s) for s in keep)
    if method.lowest:
        lowest = {a for _, a in pool.removals(item.state, method)}
        return frozenset(a for a in item.state if a not in lowest)
    return frozenset(a for a in item.state if any(a in choices for choices in goal.choices))


def _price(policy, currencies, snapshot):
    if policy["mean"] is None:
        key = "currenciesThroughHorizon"
        uses = policy.get("meanUsesThroughHorizon")
    else:
        key = "expectedCurrencies"
        uses = policy["mean"]
    if uses is None:
        return
    policy[key] = {name: count * uses for name, count in currencies.items()}
    prices = snapshot["items"]
    missing = [name for name in currencies if name not in prices]
    if missing and uses:
        policy["missingPrices"] = missing
        return
    divine = sum(prices[name]["divine"] * count * uses for name, count in currencies.items()) if uses else 0
    cost = {"divine": divine}
    rate = snapshot["rates"]["exalted per divine"]
    if rate is not None:
        cost["exalted"] = divine * rate
    policy["cost" if key == "expectedCurrencies" else "costThroughHorizon"] = cost
    if key == "currenciesThroughHorizon":
        policy["boundNote"] = "Spend through this horizon is a lower estimate of mean uncapped spend."


def _can_coexist(choices, fixed, limit, base_tags=None, existing=()):
    """Check slots and groups, then whether the requested rolls have a legal addition order."""
    initially_present = frozenset((*fixed, *existing))

    def can_add(waiting, tags):
        if not waiting:
            return True
        return any(
            (not affix.spawn or next((weight for tag, weight in affix.spawn if tag in tags), 0) > 0)
            and can_add(waiting - {affix}, tags | affix.tags)
            for affix in waiting
        )

    def visit(index, present, groups, prefixes, suffixes):
        if index == len(choices):
            if base_tags is None:
                return True
            retained = present & initially_present
            tags = base_tags | frozenset().union(*(a.tags for a in retained))
            return can_add(present - retained, tags)
        for affix in choices[index]:
            if affix in present:
                if visit(index + 1, present, groups, prefixes, suffixes):
                    return True
            elif not affix.groups & groups:
                p = prefixes + (affix.side == "prefix")
                s = suffixes + (affix.side == "suffix")
                if p <= limit and s <= limit and visit(
                    index + 1, present | {affix}, groups | affix.groups, p, s
                ):
                    return True
        return False

    occupied = 0
    for affix in fixed:
        occupied |= affix.groups
    prefixes = sum(a.side == "prefix" for a in fixed)
    return visit(0, frozenset(fixed), occupied, prefixes, len(fixed) - prefixes)


def _compare(item, goal, selected, keep, pricing, pool, calculation, preserve):
    results = []
    targets = frozenset().union(*goal.choices)
    for code in selected:
        method, currencies, unavailable = _method(item, code)
        row = {"method": code, "currencyPerUse": currencies, "minimumModifierLevel": method.minimum,
               "repeat": method.repeat, "preferStopOnLoss": preserve or method.lowest}
        results.append(row)
        kept = _kept(item, method, keep, goal, pool)
        row["keep"] = [item.line(a) for a in item.state if a in kept]
        if not unavailable and not goal.reached(item.state):
            if method.additions and item.mapping is None:
                unavailable = "Craft of Exile weights are missing for this base."
            fixed = tuple(a for a in item.state if a in pool.fractured or not method.removes or
                          method.remove_side not in ("", a.side))
            possible = frozenset(pool.eligible(fixed, method)) if method.additions else frozenset()
            available = set(item.state) | possible
            choices = (targets,) if goal.any_one else goal.choices
            viable = [tuple(group.intersection(available)) for group in choices]
            if not unavailable and not _can_coexist(viable, fixed, method.limit, pool.tags, item.state):
                if all(viable) and _can_coexist(viable, fixed, method.limit):
                    unavailable = "Spawn tags prevent the requested modifiers from coexisting."
                elif all(viable) and _can_coexist(viable, fixed, len(targets) + len(fixed)):
                    unavailable = "The requested modifiers need more open slots on one side."
                elif all(viable):
                    unavailable = "The requested modifiers occupy conflicting modifier groups."
                else:
                    unavailable = "A required tier is outside this method's item level, minimum level or open sides."
                    for group in choices:
                        if group and all(any(a.groups & b.groups and a is not b for b in fixed) for a in group):
                            unavailable = "A fixed modifier already occupies the requested modifier's group."
                            break
                        if group and all(a not in available for a in group) and any(
                            any(tag in b.tags and weight == 0 for tag, weight in a.spawn for b in fixed)
                            for a in group
                        ):
                            unavailable = "A fixed modifier's spawn tags block a required roll."
                            break
            if not unavailable and any(a.weight is None for a in targets & possible):
                unavailable = "At least one qualifying target tier has no matched Craft of Exile weight."
            if not unavailable:
                open_targets = {a for state, _, _ in pool.vacancies(item.state, method)
                                for a in pool.eligible(state, method) if a in targets}
                already = set(item.state) & targets
                if any(not group.intersection(open_targets | already) for group in goal.choices):
                    row["nextUseNote"] = ("Some requested rolls are unavailable on the next use. "
                                          "Check open sides, occupied groups, item level and the currency minimum.")
        if unavailable:
            row["unavailable"] = unavailable
            continue

        row.update(crafting.odds(pool, item.state, method, goal, kept, calculation))
        for key in ("continue", "stopOnLoss"):
            if key in row:
                _price(row[key], currencies, pricing)
        if "stopOnLoss" in row:
            policy = row["stopOnLoss"] = dict(row["stopOnLoss"])
            rate = policy.get("success")
            if rate and policy["mean"] is not None:
                policy["usesPerSuccess"] = policy["mean"] / rate
                if "cost" in policy:
                    policy["divinePerSuccess"] = policy["cost"]["divine"] / rate
    return sorted(results, key=_sort_key)


def _primary(row):
    return row.get("stopOnLoss" if row["preferStopOnLoss"] else "continue", {})


def _sort_key(row):
    policy = _primary(row)
    cost = policy.get("cost", {}).get("divine", math.inf)
    uses = policy["mean"] if policy.get("mean") is not None else math.inf
    # A player with one good item wants the best chance on it. Cost decides between equal chances.
    chance = round(policy.get("success") or 0, 3) if row["preferStopOnLoss"] else 1
    return bool(row.get("unavailable")), not (row["repeat"] or row["preferStopOnLoss"]), -chance, cost, uses


def _currency_name(row):
    return " + ".join(row["currencyPerUse"])

def _fmt(value):
    places = max(0, 2 - math.floor(math.log10(abs(value)))) if value else 0
    rounded = float(format(value, ".3g"))
    formatted = f"{rounded:,.{places}f}"
    return formatted.rstrip("0").rstrip(".") if places else formatted


def _best(results, coverage, level_notes, preserve):
    source = coverage.get("source")
    tail = f" {source}." if source else ""
    possible = [r for r in results if not r.get("unavailable")]
    if not possible:
        reasons = level_notes or list(dict.fromkeys(r["unavailable"] for r in results))
        return "The goal cannot be reached with the selected methods. " + " ".join(reasons) + tail
    if any(_primary(row).get("mean") == 0 for row in possible):
        return "The item already meets the goal. No currency is needed." + tail

    if preserve and any(r["repeat"] and _primary(r).get("success") == 1
                        and not r["method"].endswith("+whittling") for r in possible):
        # A method that cannot lose what is kept (a fractured modifier) leaves only the cost to compare.
        safe = [r for r in possible if _primary(r).get("success") == 1 and not r["method"].endswith("+whittling")]
        return _best([dict(r, preferStopOnLoss=False) for r in safe], coverage, level_notes, False)

    def relevant(row):
        return preserve or row["repeat"] and not row["preferStopOnLoss"]

    def score(row):
        value = _primary(row)
        if preserve:
            return value.get("divinePerSuccess", math.inf), value.get("usesPerSuccess", math.inf)
        if value.get("mean") is None or value.get("success") != 1:
            return math.inf, math.inf
        return value.get("cost", {}).get("divine", math.inf), value["mean"]

    choices = [r for r in possible if relevant(r)]
    comparable = [r for r in choices if math.isfinite(score(r)[1])]
    priced = [r for r in comparable if math.isfinite(score(r)[0])]
    if priced:
        comparable = priced
    parts = []
    row = None
    if comparable:
        row = min(choices if preserve else comparable, key=_sort_key)
        p = _primary(row)
        amount = score(row)[0]
        estimated = p.get("meanEstimateSE")
        error = f" (estimated, ±{_fmt(estimated)} uses sampling SE)" if estimated is not None else ""
        if preserve:
            cost = f", {_fmt(p['cost']['divine'])} Divine" if "cost" in p else ""
            parts.append(f"Best chance on this item: {_currency_name(row)}, {_fmt(p['success'] * 100)}%, "
                         f"about {_fmt(p['mean'])} uses{error}{cost} until it hits or loses a kept modifier.")
            if p["success"] < 1:
                each = f" and {_fmt(amount)} Divine" if math.isfinite(amount) else ""
                parts.append(f"That is about {_fmt(1 / p['success'])} such items{each} per success, "
                             "not counting what the items cost.")
        else:
            prefix = ("Cheapest" if len(priced) == len(choices) else "Cheapest among comparable methods") if priced else "Fewest estimated uses"
            unit = "orbs" if len(row["currencyPerUse"]) == 1 else "cycles"
            q50, q90 = (p["quantiles"].get(q) for q in ("0.5", "0.9"))
            limits = f" (half the time within {q50:,}, 90% within {q90:,})" if q50 is not None and q90 is not None else ""
            cost = f", about {_fmt(amount)} Divine" if priced else ""
            parts.append(f"{prefix}: {_currency_name(row)}, about {_fmt(p['mean'])} {unit} on average{limits}{error}{cost}.")
    elif choices:
        if preserve and all(_primary(r).get("success") == 0 and not _primary(r).get("unfinished") for r in choices):
            parts.append("The goal cannot be reached with the selected methods while keeping those modifiers.")
            unrestricted: list[dict[str, Any]] = [
                dict(r, preferStopOnLoss=False) for r in possible if not r["method"].endswith("+whittling")
            ]
            if any(r.get("continue", {}).get("mean") for r in unrestricted):
                alternative = _best(unrestricted, {}, [], False)
                parts.append("If those modifiers can be replaced, " + alternative[0].lower() + alternative[1:])
        else:
            bounds = [r for r in choices if _primary(r).get("horizon") and _primary(r).get("hits") == 0]
            if bounds:
                row = max(bounds, key=lambda r: _primary(r).get("meanUsesThroughHorizon", 0))
                value = _primary(row)
                parts.append(f"No repeat run hit the goal. {_currency_name(row)} averaged "
                             f"{_fmt(value['meanUsesThroughHorizon'])} uses observed per trial.")
            else:
                parts.append("The selected repeat methods cannot reach the goal on the same item.")
    else:
        row = max(possible, key=lambda r: r.get("next") or 0)
        chance = row.get("next") or 0
        if chance:
            parts.append(f"Best chance in one use: {_currency_name(row)}, {_fmt(chance * 100)}%.")
        else:
            parts.append("The goal cannot be reached in one use with the selected methods.")

    if preserve:
        chaos = next((r for r in possible if r["method"] == "chaos" and r.get("keep")), None)
        if chaos is not None:
            rate = _primary(chaos).get("success")
            if rate and rate < 1 and row is not chaos:
                count = len(chaos["keep"])
                kept = f"all {count} kept modifiers" if count > 1 else "the kept modifier"
                parts.append(f"With plain Chaos, only {_fmt(rate * 100)}% finish with {kept}.")
    missing = [r["method"] for r in possible if _primary(r).get("missingPrices")]
    if missing:
        parts.append("Cached prices missing for " + ", ".join(missing) + ".")
    unranked = [r["method"] for r in choices if not math.isfinite(score(r)[1])]
    if unranked and (comparable or any(_primary(r).get("horizon") for r in choices)):
        parts.append("No full estimate for " + ", ".join(unranked) + ".")
    return " ".join(parts) + tail


def _compact_methods(rows):
    compact = []
    for row in rows:
        if "unavailable" in row:
            summary = row["unavailable"]
        else:
            p = _primary(row)
            parts = []
            if row.get("next"):
                parts.append(f"{_fmt(row['next'] * 100)}% next use")
            if p.get("mean") is not None and row["repeat"]:
                error = p.get("meanEstimateSE")
                suffix = f" ±{_fmt(error)} SE (approx.)" if error is not None else ""
                parts.append(f"{_fmt(p['mean'])} uses avg{suffix}")
                q50, q90 = (p["quantiles"].get(q) for q in ("0.5", "0.9"))
                if q50 is not None or q90 is not None:
                    parts.append(f"50%/90%: {q50 or '—'}/{q90 or '—'}")
            if p.get("horizon") and p.get("mean") is None:
                parts.append(f"{p['hits']} hits by {_fmt(p['horizon'])} uses, mean ≥{_fmt(p['meanUsesThroughHorizon'])}")
            if "cost" in p:
                parts.append(f"{_fmt(p['cost']['divine'])} Div")
            if p.get("missingPrices"):
                parts.append("price missing")
            if "divinePerSuccess" in p:
                parts.append(f"{_fmt(p['divinePerSuccess'])} Div per success")
            stop = row.get("stopOnLoss", {})
            if row.get("keep") and stop.get("success") is not None:
                parts.append(f"{_fmt(stop['success'] * 100)}% before loss")
                continued = row.get("continue", {})
                if stop["success"] == 0 and continued.get("mean") is not None:
                    parts.append(f"{_fmt(continued['mean'])} uses avg without keeps")
            if row["method"].endswith("+whittling"):
                if "loseKeepOnNextWhittleGivenMiss" in row:
                    parts.append(f"{row['loseKeepOnNextWhittleGivenMiss']:.2%} loss risk next after a miss")
            if p.get("note"):
                parts.append(p["note"])
            summary = ", ".join(parts)
        compact.append(f"{row['method']}: {summary}")
    return compact


def _fracture(item, goal, pool):
    count = len(item.state)
    if item.rarity != "rare" or count < rules()["fracture_minimum"] or pool.fractured:
        return {"available": False,
                "note": f"Fracturing Orb needs an unfractured rare with at least {rules()['fracture_minimum']} "
                        "fracturable modifiers; desecrated modifiers do not count."}
    wanted = sum(any(a in group for group in goal.choices) for a in item.state)
    return {"available": True, "wantedHitChance": wanted / count, "wantedOnItem": wanted, "eligibleModifiers": count}


def craft_odds(game, item, want, match="all", keep=None, methods=None, fractured=None, league=None,
               detail="compact") -> dict[str, Any]:
    """Compare currency methods without altering the item or refreshing market data."""
    if not want or match not in ("all", "any"):
        raise ValueError("Supply modifiers in want and set match to all or any.")
    if detail not in ("compact", "full"):
        raise ValueError("Choose compact or full detail.")
    try:
        current = CraftItem(game, item, fractured=fractured or ())
    except crafting_copy.AmbiguousCopy as exc:
        return {"answer": str(exc), "modifiers": exc.recognised, "alternatives": exc.alternatives}
    goal, level_notes = current.goal(want, match)
    selected = list(dict.fromkeys(methods if methods is not None else _default_methods(current)))
    if not selected:
        raise ValueError("Select at least one crafting method.")
    pricing = economy.prices(league, types=["Currency", "Ritual"], cache_only=True)
    calculation = dict(rules()["calculation"])
    repeats = sum(_method(current, code)[0].repeat for code in selected) * (2 if current.fractured else 1)
    calculation["transition_budget"] = calculation["max_transitions"] // max(1, repeats)
    protecting = any(a in choice for a in current.state for choice in goal.choices)
    has_whittle = any(code.endswith("+whittling") for code in selected)
    nearly_finished = has_whittle and len(current.state) >= 2 * current.rare_limit - 1
    preserve = bool(keep) or protecting or nearly_finished or all(code.endswith("+whittling") for code in selected)
    if not keep and nearly_finished:
        lowest = {a for _, a in current.pool.removals(
            current.state, crafting.Method(0, current.rare_limit, removes=True, lowest=True)
        )}
        protect = {a for a in current.state if any(a in choice for choice in goal.choices)}
        keep = [a.id for a in current.state if a not in lowest or a in protect]
    elif not keep and protecting:
        keep = [a.id for a in current.state if any(a in choice for choice in goal.choices)]
    methods = _compare(current, goal, selected, keep, pricing, current.pool, calculation, preserve)
    metadata = {key: pricing.get(key) for key in ("source", "league", "observed", "ratesObserved", "cacheStatus")}
    coverage = current.coverage()
    modifiers = [current.describe(a) | {"fractured": a in current.fractured} for a in current.state]
    if detail == "compact":
        modifiers = [{k: row[k] for k in ("modifier", "side", "tier", "fractured")} for row in modifiers]
    result = {"answer": _best(methods, coverage, level_notes, preserve), "base": current.base["name"], "itemLevel": current.level,
              "want": want, "match": match, "methods": methods, "notes": current.notes + level_notes,
              "modifiers": modifiers, "priceCache": metadata, "weightCoverage": coverage,
              "fracturingOrb": _fracture(current, goal, current.pool),
              "policy": ("Repeat replacement methods until the goal is present. One-use methods stop after one use. "
                         "Continue can lose and regain wanted affixes. Stop on loss counts removal of any original "
                         "kept affix as failure, even if the same use rolls its tier again."),
              "assumptions": rules()["assumptions"], "sources": rules()["sources"], "patch": rules()["patch"]}
    whittles = [row for row in methods if "loseKeepOnNextWhittleGivenMiss" in row]
    if whittles:
        prices = []
        for row in whittles:
            policy = row["stopOnLoss"]
            success = policy.get("success", policy.get("successByHorizon"))
            cost = policy.get("cost")
            if cost and success:
                prices.append((cost["divine"] / success, row["method"], success))
        if prices:
            divine, name, success = min(prices)
            result["cheapestWhittleStoppingOnLoss"] = {
                "method": name, "successPerItem": success, "currencyDivinePerSuccess": divine,
                "note": "Independent attempts starting from identical items. Replacement item costs are excluded.",
            }
    if current.fractured:
        result["fractured"] = [current.describe(a) for a in current.state if a in current.fractured]
        unfractured = crafting.Pool(current.rolls, current.tags)
        comparison = _compare(current, goal, selected, keep, pricing, unfractured, calculation, preserve)
        result["withoutFracture"] = {"answer": _best(comparison, coverage if detail == "full" else {}, level_notes, preserve),
                                     "methods": comparison if detail == "full" else _compact_methods(comparison),
                                     "fracturingOrb": _fracture(current, goal, unfractured)}
    if detail == "compact":
        result["methods"] = _compact_methods(methods)
        result.pop("fractured", None)  # Already marked on the original affixes.
        result.pop("cheapestWhittleStoppingOnLoss", None)  # Included in the answer and method lines.
        for key in ("policy", "sources", "assumptions"):
            result.pop(key)
    return _round(result)


def craft_mods(game, item, item_level=None, query=None, side=None, method=None, detail="compact") -> dict[str, Any]:
    """List the addition pool for the item's open slots. Currency minima apply before filtering."""
    if side not in (None, "prefix", "suffix"):
        raise ValueError("Choose prefix or suffix.")
    if isinstance(item, str) and not item_check.is_item(item):
        action = method.split("+")[0] if method else "exalt"
        tier, sep, tail = action.partition("-")
        action = tail if sep and tier in rules()["tiers"] else action
        item = {"base": item, "rarity": rules()["actions"].get(action, {}).get("rarity", "rare")}
        if item["rarity"] == "magic":
            raise ValueError("Supply a magic item with its current modifier or modifiers.")
    if detail not in ("compact", "full"):
        raise ValueError("Choose compact or full detail.")
    try:
        current = CraftItem(game, item, item_level)
    except crafting_copy.AmbiguousCopy as exc:
        return {"answer": str(exc), "modifiers": exc.recognised, "alternatives": exc.alternatives}
    if method:
        model, _, unavailable = _method(current, method)
        if unavailable:
            raise ValueError(unavailable)
        if not model.additions:
            raise ValueError("This method has no addition. Use craft_odds to model removals.")
    else:
        model = crafting.Method(0, current.limit(current.rarity))
    pool = current.pool
    legal = pool.eligible(current.state, model)
    total = sum(a.weight or 0 for a in legal)
    families = defaultdict(list)
    for a in legal:
        if a not in current.ranks:
            continue
        if side and side != a.side or query and not _contains(_words(query), current.line(a)):
            continue
        row = current.describe(a)
        if a.weight is not None and total:
            row.update(weight=a.weight, chance=a.weight / total)
        else:
            row["oddsNote"] = "No matched Craft of Exile weight."
        families[a.family].append(row)
    ordered = [sorted(tiers, key=lambda a: (-a["level"], a["id"])) for tiers in families.values()]
    if detail == "compact" and not query:
        ordered = [
            f"{tiers[0]['side']} {tiers[0]['modifier']} | " + ", ".join(
                f"T{row['tier']} at {row['level']}" +
                (f" {row['chance']:.2%}" if "chance" in row else " unknown odds")
                for row in tiers
            )
            for tiers in ordered
        ]
    return _round({"base": current.base["name"], "itemLevel": current.level, "method": method,
                   "minimumModifierLevel": model.minimum, "families": ordered,
                   "weightCoverage": current.coverage(current.state, model, pool),
                   "modifiers": [current.describe(a) | {"fractured": a in current.fractured} for a in current.state],
                   "notes": [*current.notes, "Chances are for the first addition and include unmatched Craft of Exile weight. "
                             "Filters leave the denominator unchanged. "
                             "This preview uses the current openings, before any removal."]})
