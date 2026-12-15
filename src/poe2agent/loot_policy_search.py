"""Compile campaign searches and compare them with simulated filter decisions."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import product

from . import loot_policy as policy, mapping_mods
from .filter_store import GameItems, PlanCompiler, rule_block
from .filters import Filter, FilterError, FilterItem, RARITIES, condition_holds, evaluate
from .item_check import search_matches
from .vendor import SEARCH_LIMIT, _at_least

VERDICTS = ("keep", "salvage", "sell")
FLAGS = tuple(product((False, True), repeat=3))
QUALITY = r"^Quality: \+?[1-9]\d*%"
SOCKETS = r"^Sockets: \S"
STACK = r"^Stack Size: ([2-9]|\d[\d,]+)(/|$)"
FLAG_PATTERNS = (QUALITY, SOCKETS, STACK)
FLAG_COMBINATIONS = sorted(
    product((None, False, True), repeat=3), key=lambda flags: sum(flag is not None for flag in flags)
)
NORMAL_SEARCH = ("Normal", "Currency", "Gem", "Quest")
ARMOUR_CLASSES = frozenset(name.lower() for name in policy.ARMOUR)


def _or(values: Iterable[str]) -> str:
    return "|".join(re.escape(value).replace(r"\ ", " ") for value in values)


def _quote(terms: Iterable[str]) -> str:
    return " ".join(f'"{term}"' for term in terms)


def _class_cards(classes: list[str], terms: tuple[str, ...]) -> Iterable[str]:
    group = []
    for name in classes:
        term = f"^Item Class: ({_or([*group, name])})$"
        if len(_quote((term, *terms))) > SEARCH_LIMIT:
            if not group:
                raise FilterError(f"Item class {name!r} does not fit in a stash search.")
            yield _quote((f"^Item Class: ({_or(group)})$", *terms))
            group = [name]
            if len(_quote((f"^Item Class: ({_or(group)})$", *terms))) > SEARCH_LIMIT:
                raise FilterError(f"Item class {name!r} does not fit in a stash search.")
        else:
            group.append(name)
    if group:
        yield _quote((f"^Item Class: ({_or(group)})$", *terms))


def _flag_terms(flags: list[tuple[bool, ...]]) -> Iterable[tuple[str, ...]]:
    left = set(flags)
    for combination in FLAG_COMBINATIONS:
        covered = {values for values in FLAGS
                   if all(flag is None or flag == value for flag, value in zip(combination, values))}
        if covered <= left:
            yield tuple(pattern if flag else f"!{pattern}"
                        for flag, pattern in zip(combination, FLAG_PATTERNS) if flag is not None)
            left -= covered
            if not left:
                return


def _result(decisions, overrides, item: FilterItem, bases: list[str], defences: bool) -> str:
    # A terminating custom rule may depend on facts absent from the tooltip.
    if any(all(condition_holds(line, item) for line in conditions) for conditions in overrides):
        return "custom-rule"
    mixes = tuple(product((0, 1), repeat=3)) if defences and item.item_class.lower() in ARMOUR_CLASSES else ((0, 0, 0),)
    verdicts = set()
    mixed_defences = False
    for base in bases:
        item.base_type = base
        by_defence = set()
        for armour, evasion, es in mixes:
            item.base_armour, item.base_evasion, item.base_energy_shield = armour, evasion, es
            decision = policy.policy_decision(decisions, item)
            by_defence.add(decision["verdict"] if decision is not None else "base-filter")
        mixed_defences |= len(by_defence) > 1
        verdicts.update(by_defence)
    if len(verdicts) == 1:
        return verdicts.pop()
    return "base-defences" if mixed_defences else "base-type-or-worth"


def _base_cases(item_class: str, decisions, bases: list[str]) -> list[tuple[tuple[str, ...], list[str]]]:
    if item_class.lower() == policy.CURRENCY.lower() and any(
        rule.get("kind") == "currency_hide" for rule, _ in decisions
    ):
        # Currency has one unmodified base name on its own line. General equipment
        # can display magic affixes, and matching another line cannot prove its base.
        selectors = {"gold", "currency_protected", "currency_hide"}
        exceptions = sorted({
            name for rule, block in decisions if rule.get("kind") in selectors
            for line in block.conditions if line.keyword == "BaseType" for name in line.values
        })
        if exceptions:
            term = f"!^({_or(exceptions)})$"
            widest_rarity = f"^Rarity: ({_or((*NORMAL_SEARCH, *RARITIES[1:]))})$"
            guard = _quote((f"^Item Class: {item_class}$", term, widest_rarity,
                            *(f"!{pattern}" for pattern in FLAG_PATTERNS)))
            if len(guard) <= SEARCH_LIMIT:
                return [((term,), [""])] + [((f"^{_or([name])}$",), [name]) for name in exceptions]
        bases = ["", *sorted(set(bases[1:]) | set(exceptions))]
    return [((), bases)]


def _special_possible(special, item: FilterItem, base_classes: dict[str, set[str]]) -> bool:
    for rule, block in special:
        if rule["action"] == "hide" or rule.get("kind") in {"unidentified", "waystone"}:
            continue
        if not all(condition_holds(line, item) for line in block.conditions if line.keyword in {"Class", "Rarity"}):
            continue
        # The search grid only tells whether an item has sockets or quality at all.
        if any(line.keyword == key and not flag for key, flag in (("Sockets", item.sockets), ("Quality", item.quality))
               for line in block.conditions):
            continue
        names = next((line.values for line in block.conditions if line.keyword == "BaseType"), [])
        if not names or any(item.item_class.lower() in base_classes.get(name.lower(), {item.item_class.lower()}) for name in names):
            return True
    return False


def _wanted_cards(special, overrides, game: GameItems, area_level: int) -> Iterable[str]:
    if overrides:
        # Custom filters can decide a wanted item's outcome using invisible facts.
        return
    for rule, block in special:
        wanted = rule.get("wanted")
        if wanted is None:
            continue
        rank = rule["match"]["Rarity"]
        terms = [f"^Rarity: ({_or(NORMAL_SEARCH if rank == 'Normal' else (rank,))})$"]
        selector, name = wanted["selector"], wanted["name"]
        if selector == "class":
            terms.append(f"^Item Class: {_or([name])}$")
        elif selector == "unique":
            terms.append(f"^{_or([name])}$")
        else:
            base = game.base(name)
            if base is None or rank == "Magic":
                continue
            terms.extend((f"^Item Class: {_or([base['itemClass']])}$", f"^{_or([name])}$"))
        if item_level := next((line for line in block.conditions if line.keyword == "ItemLevel"), None):
            terms.append(f"^Item Level: {_at_least(int(item_level.values[0]))}$")
        regex = _quote(terms)
        if len(regex) <= SEARCH_LIMIT:
            yield regex


def _chance_cards(special, overrides) -> Iterable[str]:
    if overrides:
        return
    for rule, block in special:
        if rule.get("kind") != "chance":
            continue
        names = next(line.values for line in block.conditions if line.keyword == "BaseType")
        item_level = next(line.values[0] for line in block.conditions if line.keyword == "ItemLevel")
        for name in names:
            regex = _quote(("^Rarity: Normal$", f"^{_or([name])}$", "!^Corrupted$",
                            f"^Item Level: {_at_least(int(item_level))}$"))
            if len(regex) <= SEARCH_LIMIT:
                yield regex


def _targeted_cards(special, overrides, game: GameItems) -> dict[str, list[str]]:
    if overrides:
        return {}
    flows = defaultdict(list)
    for rule, block in special:
        flow = rule["kind"]
        if rule["action"] == "hide" or flow not in {"crafting", "reroll", "unidentified", "waystone",
                                                   "flask_quality", "exceptional"}:
            continue
        lines = {line.keyword: line for line in block.conditions}
        rank = lines.get("Rarity")
        terms = []
        if rank and rank.op in (None, "=", "=="):
            terms.append(f"^Rarity: ({_or(rank.values)})$")
        elif rank:
            terms.append("!^Rarity: Unique$")
        if "Corrupted" in lines:
            terms.append("!^Corrupted$")
        if "ItemLevel" in lines:
            terms.append(f"^Item Level: {_at_least(int(lines['ItemLevel'].values[0]))}$")
        if "UnidentifiedItemTier" in lines:
            tier, = lines["UnidentifiedItemTier"].values
            terms.append(rf"^Unidentified \(Tier {tier}\)$")
            flow = "unidentified"
        if "Quality" in lines:
            minimum, = lines["Quality"].values
            threshold = int(minimum) + int(lines["Quality"].op == ">")
            terms.append(rf"^Quality: \+?{_at_least(threshold, 999)}%")
        if "Sockets" in lines:
            minimum, = lines["Sockets"].values
            terms.append(rf"^Sockets: (?:\S+ ){{{int(minimum) - 1}}}\S")
        if "WaystoneTier" in lines:
            minimum, = lines["WaystoneTier"].values
            terms.append(rf"^Waystone Tier: {_at_least(int(minimum))}$")
        if flow == "flask_quality":
            flow = "flasks_and_charms"
        # The ordinary crafting card already covers exceptional bases. A Magic
        # name with affixes cannot identify every base safely across the catalogue.
        if "BaseType" in lines:
            if rank is not None and "Magic" in rank.values:
                continue
            for base_name in lines["BaseType"].values:
                if (base := game.base(base_name)) is not None:
                    term = f"^{_or([base_name])}$"
                    flows[flow].extend(_class_cards([base["itemClass"]], (*terms, term)))
        elif "Class" in lines:
            condition = lines["Class"]
            names = (condition.values if condition.op == "==" else [
                class_name for class_name in sorted(game.class_names)
                if condition_holds(condition, FilterItem(class_name, ""))
            ])
            flows[flow].extend(_class_cards(names, tuple(terms)))
    return {name: list(dict.fromkeys(cards)) for name, cards in flows.items()}


def _active_rules(ranges: list[dict], area_level: int) -> list[dict]:
    return [entry["rule"] for entry in ranges
            if (entry["from"] is None or entry["from"] <= area_level)
            and (entry["to"] is None or area_level < entry["to"])]


def _compile_searches(compiled: Filter | None, ranges: list[dict], game: GameItems, area_level: int) -> dict:
    searches: dict[str, list[str]] = {verdict: [] for verdict in VERDICTS}
    wanted_cards = []
    no_opinion: dict[str, list[str]] = defaultdict(list)
    rules = _active_rules(ranges, area_level)
    generated = [rule for rule in rules if rule.get("generated")]
    if compiled is None or not generated:
        return {"searches": searches, "wanted": [], "chance": [], "flows": {}, "noOpinion": {}, "unsupported": "mapping", "classes": []}
    blocks = defaultdict(list)
    for block in compiled.blocks:
        blocks[block.comment].append(block)
    decisions = [
        ({key: value for key, value in rule.items() if key != "price"}, block)
        for rule in generated for block in blocks[f"poe2-agent rule: {rule['name']}"]
    ]
    overrides = [
        [line for line in rule_block(rule, None, None).conditions if line.keyword in {"Class", "Rarity"}]
        for rule in rules if not rule.get("generated") and not rule.get("continue")
    ]
    special_kinds = {"wanted", "crafting", "crafting_exceptional", "reroll", "chance", "flask_quality",
                     "unidentified", "waystone", "exceptional", "affix"}
    special = [(rule, block) for rule, block in decisions if rule.get("kind") in special_kinds
               and not (rule["kind"] == "waystone" and rule["action"] == "hide")]
    decisions = [(rule, block) for rule, block in decisions if (rule, block) not in special]
    wanted_cards.extend(_wanted_cards(special, overrides, game, area_level))
    targeted = _targeted_cards(special, overrides, game)
    chance_cards = list(_chance_cards(special, overrides))
    # Use exact item classes from the game catalogue and policy. An unrecognised
    # class must not be mistaken for a known class whose decision was ignore.
    known = {name.lower(): name for name in sorted(policy.SALVAGE_CLASSES | {policy.CURRENCY, policy.QUEST})}
    known.update((name.lower(), name) for name in sorted(game.class_names))
    base_classes = defaultdict(set)
    for base in game.bases:
        base_classes[base["name"].lower()].add(base["itemClass"].lower())
    base_types = defaultdict(set)
    defences = False
    for _, block in decisions:
        for line in block.conditions:
            if line.keyword in policy.DEFENCES.values():
                defences = True
            if line.keyword == "BaseType":
                for name in line.values:
                    key = name.lower()
                    item_classes = base_classes.get(key, set())
                    if not item_classes and (name in policy.CRAFTING_CURRENCY or name == "Gold"):
                        item_classes = {policy.CURRENCY.lower()}
                    for item_class in item_classes:
                        base_types[item_class].add(name)
            if line.keyword == "Class" and line.op == "==":
                for name in line.values:
                    known.setdefault(name.lower(), name)
    classes = sorted(known.values())
    # Low reroll and crafting bases need an item-level decision absent from the generic class cards.
    for rule, block in special:
        if rule.get("kind") in ("reroll", "crafting") and rule["action"] == "hide":
            names = [name for name in classes if all(condition_holds(line, FilterItem(name, "", rarity="Magic"))
                     for line in block.conditions if line.keyword == "Class")]
            level = block.get("ItemLevel")
            terms = ("^Rarity: (Normal|Magic)$", "!^Corrupted$",
                     f"!^Item Level: {_at_least(int(level.values[0]))}$")
            no_opinion["reroll-item-level"].extend(_class_cards(names, terms))
    # Rares kept to sell depend on item level or unidentified tier, which the class cards cannot see.
    gated = sorted({name for rule, block in decisions if rule.get("kind") == "rare_size" and rule["action"] != "hide"
                    and (block.get("ItemLevel") or block.get("UnidentifiedItemTier"))
                    for name in classes if all(condition_holds(line, FilterItem(name, "", rarity="Rare"))
                                               for line in block.conditions if line.keyword == "Class")})
    if gated:
        no_opinion["rare-sell-gate"].extend(_class_cards(gated, ("^Rarity: Rare$",)))
    groups = defaultdict(list)
    for item_class in classes:
        outcomes = defaultdict(list)
        bases = ["", *sorted(base_types[item_class.lower()])]
        cases = _base_cases(item_class, decisions, bases)
        for base_terms, choices in cases:
            for rarity in RARITIES:
                flags_by_verdict = defaultdict(list)
                for quality, sockets, stack in FLAGS:
                    item = FilterItem(item_class, "", rarity, area_level=area_level, quality=int(quality),
                                      sockets=int(sockets), stack_size=2 if stack else 1)
                    result = _result(decisions, overrides, item, choices, defences)
                    if result not in ("keep", "custom-rule") and _special_possible(special, item, base_classes):
                        result = "wanted-or-affix"
                    flags_by_verdict[result].append((quality, sockets, stack))
                for verdict, flags in flags_by_verdict.items():
                    if verdict != "ignore":
                        for terms in _flag_terms(flags):
                            outcomes[verdict, (*base_terms, *terms)].append(rarity)
        for (verdict, terms), rarities in outcomes.items():
            rarity_names = [name for rarity in rarities for name in (NORMAL_SEARCH if rarity == "Normal" else (rarity,))]
            rarity_terms = () if tuple(rarities) == RARITIES else (f"^Rarity: ({_or(rarity_names)})$",)
            if verdict in ("salvage", "sell"):
                probe = FilterItem(item_class, "")
                tiers = sorted({line.values[0] for _, block in special for line in block.conditions
                                if line.keyword == "UnidentifiedItemTier" and all(
                                    condition_holds(gate, probe) for gate in block.conditions if gate.keyword == "Class"
                                )})
                if tiers:
                    terms = (*terms, rf"!^Unidentified \(Tier ({_or(tiers)})\)$")
            groups[verdict, (*rarity_terms, *terms)].append(item_class)

    for (verdict, terms), names in sorted(groups.items()):
        output = searches if verdict in searches else no_opinion
        output[verdict].extend(_class_cards(names, terms))
    return {"searches": searches, "wanted": wanted_cards, "chance": chance_cards, "flows": targeted, "noOpinion": dict(no_opinion),
            "unsupported": None, "classes": classes}


def compile_policy_searches(plan: dict, compiler: PlanCompiler, area_level: int) -> dict:
    """Return English keep, salvage and sell cards for the current campaign area level.

    Use each card separately. noOpinion indexes matching tooltip patterns by why
    the compiler abstains. Unrecognised item classes and mapping also have no opinion.
    """
    if "policy" not in plan:
        raise FilterError("The plan has no loot policy.")
    compiled, ranges, _ = compiler.build(plan)
    return _compile_searches(compiled, ranges, compiler.store.game, area_level)


def _search_outcome(compiled: dict, lines: list[str] | None) -> tuple[list[str], str | None]:
    if compiled["unsupported"]:
        return [], compiled["unsupported"]
    if not lines:
        return [], "missing-item-text"
    targeted = [card for cards in compiled["flows"].values() for card in cards]
    if any(search_matches(card, lines) for card in (*compiled["wanted"], *compiled["chance"], *targeted)):
        return ["keep"], None
    for reason, cards in compiled["noOpinion"].items():
        if any(search_matches(card, lines) for card in cards):
            return [], reason
    classes = {name.lower() for name in compiled["classes"]}
    if not any(line.lower().removeprefix("item class: ") in classes
               for line in lines if line.lower().startswith("item class: ")):
        return [], "unknown-item-class"
    if not any(line.lower() in {f"rarity: {name.lower()}" for name in (*NORMAL_SEARCH, *RARITIES)}
               for line in lines):
        return [], "unknown-rarity"
    matches = [verdict for verdict, cards in compiled["searches"].items()
               if any(search_matches(card, lines) for card in cards)]
    return matches or ["ignore"], None


@dataclass(frozen=True)
class PolicySample:
    item: FilterItem
    lines: list[str] | None


def _mapping_keep_result(sample: PolicySample, search: dict, hidden_by_waystone_floor: bool) -> dict:
    if not sample.lines:
        return {"mappingKeep": None, "mappingKeepNoOpinion": "missing-item-text"}
    if sample.item.item_class.lower() == "waystones" and not any(
        re.fullmatch(r"Waystone (?:\(Tier [1-9]\d*\)|Tier: [1-9]\d*)", line, re.IGNORECASE)
        for line in sample.lines
    ):
        return {"mappingKeep": None, "mappingKeepNoOpinion": "missing-waystone-tier"}
    matched = any(search_matches(card["regex"], sample.lines) for card in search["cards"])
    if matched and hidden_by_waystone_floor:
        reason = ("waystone-tier-guard-omitted" if sample.item.waystone_tier < search["waystoneTierMinimum"]
                  else "current-map-tier")
        return {"mappingKeep": None, "mappingKeepNoOpinion": reason}
    return {"mappingKeep": matched, "mappingKeepNoOpinion": None}


def compare_policy(plan: dict, compiler: PlanCompiler, samples: Iterable[PolicySample], *,
                   built=None, check_searches: bool = True) -> list[dict]:
    """Return JSON-ready verdict, simulation and search results for each sample."""
    if "policy" not in plan:
        raise FilterError("The plan has no loot policy.")
    compiled_filter, ranges, _ = built if built is not None else compiler.build(plan)
    compiled = Filter.parse(compiled_filter.render())
    generated = {entry["rule"]["name"]: entry["rule"] for entry in ranges if entry["rule"].get("generated")}
    custom = {entry["rule"]["name"] for entry in ranges if not entry["rule"].get("generated")}
    decisions = policy.decision_blocks(list(generated.values()))
    searches_by_level: dict[int, dict] = {}
    keep_search = None
    rows = []
    for sample in samples:
        item = sample.item
        area = item.area_level
        searches = searches_by_level.get(area)
        if check_searches and searches is None:
            searches = searches_by_level[area] = _compile_searches(compiled, ranges, compiler.store.game, area)
        matches, reason = _search_outcome(searches, sample.lines) if searches is not None else ([], None)
        simulation = evaluate(compiled, item) if compiled is not None else None
        mapping = {}
        if area >= policy.MAPS_AREA_LEVEL and (item.item_class.lower() == "waystones"
                                               or "tablet" in item.item_class.lower()):
            if keep_search is None:
                keep_search = mapping_mods.compile_cards(shared=compiler.shared_policy())
            rule_name = ((simulation or {}).get("comment") or "").removeprefix("poe2-agent rule: ")
            rule = generated.get(rule_name, {})
            hidden_by_waystone_floor = rule.get("kind") == "waystone" and rule.get("action") == "hide"
            mapping = _mapping_keep_result(sample, keep_search, hidden_by_waystone_floor)
        keep_conflict = (mapping.get("mappingKeep") is True and simulation is not None
                         and simulation["visibility"] == "Hide")
        expected = policy.policy_decision(decisions, item)
        if expected is None:
            rows.append({
                "item": item.name, "areaLevel": area, "verdict": None, "visibility": None,
                "filter": simulation, "filterVerdict": None, "searchMatches": matches,
                "noOpinion": reason or "base-filter", "customOverride": False,
                "disagreements": ["mapping-keep"] if keep_conflict else [], **mapping,
                "decidedByBase": bool(simulation and simulation["block"] is not None
                                      and simulation["block"] >= compiler.policy_block_count), "tier": None, "filterTier": None,
            })
            continue
        actual_name = (simulation["comment"] or "").removeprefix("poe2-agent rule: ")
        actual = generated.get(actual_name)
        # A minimal rule is written as a quiet Show block, because the game refuses Minimal.
        visibility = "Show" if expected["action"] == "minimal" else expected["action"].capitalize()
        disagreements = ["mapping-keep"] if keep_conflict else []
        custom_override = actual_name in custom
        expected_style = expected["style"]
        if not custom_override and (
            actual is None or actual["verdict"] != expected["verdict"] or actual["tier"] != expected["tier"]
            or simulation["visibility"] != visibility
            or any(simulation["style"].get(key) != value for key, value in expected_style.items())
        ):
            disagreements.append("filter")
        # For mapping items, the keep cards compare rolled rewards with filter visibility.
        # The generic search's tier and rarity targeting answers a different question.
        if check_searches and not mapping and reason is None and matches != [expected["verdict"]]:
            disagreements.append("search")
        rows.append({
            "item": item.name, "areaLevel": area, "verdict": expected["verdict"], "visibility": visibility,
            "filter": simulation, "filterVerdict": actual["verdict"] if actual is not None else None,
            "filterTier": actual["tier"] if actual is not None else None,
            "searchMatches": matches, "noOpinion": reason, "customOverride": custom_override,
            "disagreements": disagreements, "decidedByBase": False, "tier": expected["tier"], **mapping,
            "searchWanted": bool(searches and sample.lines and any(search_matches(card, sample.lines) for card in searches["wanted"])),
            "searchChance": bool(searches and sample.lines and any(search_matches(card, sample.lines) for card in searches["chance"])),
            "searchFlows": [kind for kind, cards in (searches or {}).get("flows", {}).items()
                            if sample.lines and any(search_matches(card, sample.lines) for card in cards)],
        })
    return rows
