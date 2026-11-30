"""The shared rule source for stash searches: what is desirable, what is top-tier and what is
valuable as it is, per item class, intent and league stage.

The rules live in data/stash_rules.yaml. Tiers, rolls and affix names come from the RePoE export
through the same modifier pools the other searches use (search_goals._pool), so a game patch
updates every rule. A rule says which items it wants, not how to search for them:
search_plan.py compiles rules into stash searches of at most 250 characters.

A rule's predicate is an AND of OR groups (Group), plus one group of lines that must not appear
(Rule.exclude). A magic item has at most one prefix and one suffix, so "a good prefix and a good
suffix" is two groups. Rares cannot be counted by the stash search; their rules anchor on a
prefix group and a suffix group as well.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import Decimal
from functools import cache
from importlib.resources import files
from typing import Any

import yaml

from . import search_goals as goals
from .gamedata import clean_text

STAGES = ("early", "late")
INTENTS = ("check", "craft", "keep", "sell", "trash")
# Item classes the rules cover, by the name the game shows on the Item Class line.
JEWELLERY = ("Rings", "Amulets", "Belts")
CASTER_WEAPONS = ("Wands", "Staves")
CLASSES = (*JEWELLERY, *CASTER_WEAPONS, "Foci", "Jewels", "Tablet")
# Classes whose white bases are worth a minimum item level (their mods have level-gated tiers).
TIERED_BASE_CLASSES = (*JEWELLERY, *CASTER_WEAPONS, "Foci")


@cache
def rules_data() -> dict[str, Any]:
    """The shipped rules file, checked once."""
    data = yaml.safe_load(files("poe2agent").joinpath("data", "stash_rules.yaml").read_text(encoding="utf-8"))
    problems = validate(data)
    if problems:
        raise ValueError("stash_rules.yaml: " + "; ".join(problems))
    return data


def validate(data: dict[str, Any]) -> list[str]:
    """Structural problems in a rules document; the RePoE-dependent checks are in the tests."""
    problems = []
    if data.get("schema") != 1:
        problems.append("schema must be 1")
    if set(data.get("stages", {})) != set(STAGES):
        problems.append(f"stages must be exactly {', '.join(STAGES)}")
    for name, stage in data.get("stages", {}).items():
        for key in ("depth", "pair_depth", "spell_level_depth"):
            if type(stage.get(key)) is not int or not 1 <= stage[key] <= 5:
                problems.append(f"stages.{name}.{key} must be a whole number from 1 to 5")
        if stage.get("spell_level_roll") not in ("low", "high"):
            problems.append(f"stages.{name}.spell_level_roll must be low or high")
        if stage.get("single_tier_roll") not in ("low", "mid"):
            problems.append(f"stages.{name}.single_tier_roll must be low or mid")
        if stage.get("base_item_level") not in ("first", "highest"):
            problems.append(f"stages.{name}.base_item_level must be first or highest")
    families = data.get("families", {})
    unverified = data.get("unverified", {})
    named = [*(f for fams in data.get("desirable", {}).values() for f in fams if not f.startswith("Jewel")),
             *(f for a in data.get("archetypes", {}).values() for key in ("keep", "never") for f in a.get(key, ())),
             *(f for fams in data.get("breach", {}).get("valuable_families", {}).values() for f in fams)]
    for spec in data.get("spell_levels", {}).values():
        named += [spec["all"], *spec["element"]]
    for family in named:
        if family not in families:
            problems.append(f"family {family} is not listed under families")
    for item_class in data.get("desirable", {}):
        if item_class not in CLASSES:
            problems.append(f"desirable.{item_class} is not a known item class")
    references = [base.get("unverified") for base in data.get("breach", {}).get("bases", ())]
    references += [data.get("breach", {}).get("genesis_unverified"),
                   data.get("breach", {}).get("hide_without_desirable", {}).get("unverified"),
                   data.get("tablets", {}).get("t15_unverified"), data.get("tablets", {}).get("corrupted_unverified")]
    for reference in references:
        if reference and reference not in unverified:
            problems.append(f"unverified question {reference} is not described under unverified")
    return problems


def unverified() -> dict[str, str]:
    """Open questions that need a check in game, by ID."""
    return {key: " ".join(text.split()) for key, text in rules_data()["unverified"].items()}


def stage_name(stage: str | None = None) -> str:
    """The league stage: the one given, or the stash.league_stage setting."""
    if stage is None:
        from . import settings

        stage = settings.get("stash.league_stage")
    if stage not in STAGES:
        raise ValueError(f"League stage must be one of {', '.join(STAGES)}")
    return stage


def stage_options(stage: str | None = None) -> dict[str, Any]:
    name = stage_name(stage)
    return {"name": name, **rules_data()["stages"][name]}


def archetype(name: str | None = None) -> dict[str, Any] | None:
    """A build template by name, or the stash.archetype setting's; None when no build is set."""
    if name is None:
        from . import settings

        name = settings.get("stash.archetype")
    if not name:
        return None
    templates = rules_data()["archetypes"]
    if name not in templates:
        raise ValueError(f"Unknown build template {name}. Choose one of {', '.join(sorted(templates))}")
    return {"id": name, **templates[name]}


@cache
def bulk_constants() -> dict[str, Any]:
    """The bulk keep, run and jackpot constants as the tuples bulk_items has always used."""
    bulk = rules_data()["bulk"]
    return {
        "WAYSTONE_TIERS": tuple(bulk["waystone_tiers"]),
        "TABLETS": {name: tuple(mods) for name, mods in bulk["tablets"].items()},
        "TABLET_JACKPOTS": {key: (entry["name"], tuple(entry["patterns"]))
                            for key, entry in bulk["tablet_jackpots"].items()},
        "SHARED_TABLET": tuple(bulk["shared_tablet"]),
        "JEWEL_MODS": tuple(bulk["jewel_mods"]),
        "JEWEL_BASES": tuple(bulk["jewel_bases"]),
        "JEWELLERY_MODS": tuple(bulk["jewellery_mods"]),
        "TOTALS": tuple((label, fragment, key, tuple(floors)) for label, fragment, key, floors in bulk["totals"]),
        "DEFAULT_PENALTIES": tuple(bulk["default_penalties"]),
        "OPTIONAL_PENALTIES": {key: tuple(entry) for key, entry in bulk["optional_penalties"].items()},
        "DEFAULT_PENALTY_SEARCH": bulk["default_penalty_search"],
        "RUN_ALWAYS": tuple(bulk["run_always"]),
        "RUN_EXCLUDE": bulk["run_exclude"],
    }


# ---------------------------------------------------------------------------------------------
# Tiers from RePoE


@dataclass(frozen=True)
class Tier:
    """One modifier tier as it can roll on an item class."""

    family: str  # the rule's family name (or selector)
    mod_id: str
    name: str  # the affix name, which the loot filter's HasExplicitMod matches
    required_level: int
    generation: str  # prefix or suffix
    words: tuple[str, ...]  # the line's text around its numbers
    ranges: tuple[tuple[Decimal, Decimal], ...]
    rank: int  # 1 is the top tier the class can roll
    genesis: bool = False  # rolls only through the Breach Genesis Tree
    count: int = 1  # how many tiers the family has at the item level

    @property
    def low(self) -> Decimal | None:
        return self.ranges[0][0] if self.ranges else None

    @property
    def high(self) -> Decimal | None:
        return self.ranges[0][1] if self.ranges else None

    @property
    def text(self) -> str:
        """The line as the tooltip template shows it, such as +(5-6) to Level of all Spell Skills."""
        values = [str(lo) if lo == hi else f"({lo}-{hi})" for lo, hi in self.ranges]
        return goals._render_roll(self.words, values)


@dataclass(frozen=True)
class Line:
    """One tooltip line with a lowest accepted roll, and the tiers that reach it."""

    family: str
    words: tuple[str, ...]
    minimum: Decimal | None  # None: any line of this wording
    tiers: tuple[Tier, ...]

    @property
    def label(self) -> str:
        """The line without its numbers, such as: to Fire Resistance."""
        return " ".join("".join(self.words).replace("%", " ").split()).strip(" +")

    @property
    def generations(self) -> frozenset:
        return frozenset(tier.generation for tier in self.tiers)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(tier.name for tier in self.tiers if tier.name))

    @property
    def ranks(self) -> tuple[int, ...]:
        return tuple(sorted({tier.rank for tier in self.tiers}))


def class_id(data, item_class: str) -> str:
    return goals.SearchGoals(data).class_id(item_class)


def genesis_tags() -> frozenset:
    return frozenset(rules_data()["breach"]["genesis_tags"])


def class_pool(data, item_class: str, *, base: str | None = None, breach: bool = False) -> dict:
    """The modifier families of a class (or one base). breach adds the Genesis Tree pools."""
    return goals._pool(data, (class_id(data, item_class),), base, None, genesis_tags() if breach else frozenset())


def _matching(data, pool: dict, family: str) -> list:
    """The pool's families for a rule family: by its exact stat set, or a RePoE modifier ID or
    group (jewels, tablets). Several can match one line, such as a rarity prefix and suffix."""
    stats = rules_data()["families"].get(family)
    if stats is None and family in data.mods:
        mod = data.mods[family]
        key = goals._family(family, mod, goals._translations(mod))
        return [key] if key in pool else []
    target = frozenset(s.casefold() for s in (
        (stats,) if isinstance(stats, str) else stats if stats else goals._stat_set(family)))
    return [key for key in pool
            if len(key[3]) == 1 and (frozenset(s.casefold() for s in key[2]) == target
                                     or (stats is None and frozenset(g.casefold() for g in key[1]) == target))]


def genesis_affixes(data, item_class: str, base: str, matches, depth: int) -> list[tuple[str, int]]:
    """Resolve the requested text in the Genesis-only drop pool, up to depth tiers per family."""
    ordinary = class_pool(data, item_class, base=base)
    ordinary_ids = {row[0] for rows in ordinary.values() for row in rows}
    found = []
    for rows in class_pool(data, item_class, base=base, breach=True).values():
        eligible = [
            row for row in rows if row[0] not in ordinary_ids
            and not (row[0].startswith("GenesisTree") and row[0].endswith("Crafted"))
            and data.mods[row[0]].get("name") and matches(clean_text(data.mods[row[0]].get("text")))
        ]
        found.extend((data.mods[mod_id]["name"], level) for mod_id, level, _ in goals._tiers(eligible, 100, depth))
    return found


def top_tiers(data, item_class: str, families, stage: str | None = None, *, depth: int | None = None,
              item_level: int = 100, base: str | None = None, breach: bool = False) -> list[Tier]:
    """The top tiers of each family the class can roll at the item level, best first: depth tiers
    (default: the stage's depth). Families the class cannot roll are left out. This one table feeds
    the stash searches and the loot filter, so their affix names agree."""
    depth = depth or stage_options(stage)["depth"]
    pool = class_pool(data, item_class, base=base, breach=breach)
    ordinary = class_pool(data, item_class, base=base) if breach else pool
    ordinary_ids = {tier[0] for tiers in ordinary.values() for tier in tiers}
    found = []
    for family in families:
        for key in _matching(data, pool, family):
            count = len(goals._tiers(pool[key], item_level, None))
            for rank, (mod_id, level, rows) in enumerate(goals._tiers(pool[key], item_level, depth), 1):
                (words, ranges), = rows
                found.append(Tier(family, mod_id, data.mods[mod_id].get("name") or "", level, key[0],
                                  tuple(words), tuple(ranges), rank, mod_id not in ordinary_ids, count))
    return found


def lines(tiers: list[Tier], roll: str = "low", single: str = "low") -> tuple[Line, ...]:
    """Tiers merged by tooltip line: one line per wording, accepting the lowest roll of its tiers
    (roll="high": the highest roll of the lowest tier, as for a staff's +6 spell levels). A family
    with a single tier (tablet and many jewel mods) has no tiers to choose from, so single="mid"
    accepts the upper half of its range instead."""
    merged: dict[tuple, list[Tier]] = {}
    for tier in tiers:
        merged.setdefault(tuple(w.casefold() for w in tier.words), []).append(tier)
    result = []
    for group in merged.values():
        numbered = [tier for tier in group if tier.ranges]
        minimum = None
        if numbered:
            lowest = min(numbered, key=lambda tier: (tier.low, tier.high))
            minimum = lowest.high if roll == "high" else lowest.low
            if single == "mid" and all(tier.count == 1 for tier in group) and roll != "high":
                low, high = lowest.ranges[0]
                minimum = max(low, min(high, Decimal(int((low + high + 1) // 2))))
        result.append(Line(group[0].family, group[0].words, minimum, tuple(group)))
    return tuple(result)


# ---------------------------------------------------------------------------------------------
# Rules


@dataclass(frozen=True)
class Group:
    """Any one of these lines or patterns. patterns are raw stash-search fragments (tablet
    jackpot lines, base names)."""

    label: str
    lines: tuple[Line, ...] = ()
    patterns: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.lines or self.patterns)


@dataclass(frozen=True)
class Scope:
    item_class: str  # as the Item Class line shows it: Rings, Staves, Tablet
    rarity: tuple[str, ...] = ()  # () is any rarity
    bases: tuple[str, ...] = ()  # any one of these bases; () is any base
    exclude_bases: tuple[str, ...] = ()
    min_item_level: int | None = None
    corrupted: bool | None = None  # None: either
    skip_unidentified: bool = True
    skip_uniques: bool = True


@dataclass(frozen=True)
class Rule:
    id: str
    intent: str  # check, craft, keep, sell or trash
    title: str
    explanation: str
    scope: Scope
    groups: tuple[Group, ...] = ()  # every group must match
    exclude: Group = field(default_factory=lambda: Group(""))  # none of these may match
    priority: int = 50  # lower first
    stage: str = "early"
    unverified: tuple[str, ...] = ()
    bulk: str | None = None  # compiled by the bulk keep search: run-waystones or a bulk scope id


def _desirable(item_class: str) -> list[str]:
    return list(rules_data()["desirable"].get(item_class, ()))


def shared_spell_minimum() -> int:
    from .filter_store import PlanStore

    return PlanStore().shared_policy().get("mapping", {}).get("spell_levels", 0)


def spell_level_lines(data, item_class: str, stage: str | None = None,
                      element: str | None = None, *, depth: int | None = None,
                      minimum: int | None = None) -> tuple[Line, ...]:
    """Top spell levels on a wand or staff: all spells, or one element (every element when none
    is given), at the stage's spell-level depth and roll."""
    options = stage_options(stage)
    minimum = shared_spell_minimum() if minimum is None else minimum
    spec = rules_data()["spell_levels"].get(item_class, {"all": "spell-levels", "element": []})
    elements = [f"{element}-levels"] if element else spec["element"]
    depth = depth or options["spell_level_depth"]
    result = []
    for family in (spec["all"], *elements):
        tiers = top_tiers(data, item_class, [family], options["name"], depth=100 if minimum else depth)
        if minimum:
            tiers = [tier for tier in tiers if tier.high is not None and tier.high >= minimum]
            result.extend(replace(line, minimum=Decimal(minimum)) for line in lines(tiers))
        elif tiers:
            # The lowest accepted roll is that of the deepest kept tier.
            roll = options["spell_level_roll"] if depth == 1 else "low"
            result += lines(tiers, roll)
    return tuple(result)


def special_bases(item_class: str | None = None) -> list[dict]:
    """The Breach and special bases, each with verified or the open question it depends on."""
    return [base for base in rules_data()["breach"]["bases"]
            if item_class is None or base["item_class"] == item_class]


def valuable_rules(data, stage: str | None = None) -> list[Rule]:
    """Items valuable as they are, checked before every other search."""
    from . import bulk_items

    spell_minimum = shared_spell_minimum()
    options = stage_options(stage)
    rules = []
    for spec in rules_data()["valuable"]:
        if spec.get("family"):
            item_class = spec["item_class"]
            if spell_minimum and spec["family"] == "spell-levels":
                found = spell_level_lines(data, item_class, options["name"], minimum=spell_minimum)
                if not found:
                    continue
            else:
                found = lines(top_tiers(data, item_class, [spec["family"]], options["name"], depth=spec["depth"]))
            rules.append(Rule(spec["id"], "check", spec["title"], spec["explanation"],
                              Scope(item_class, ("Magic", "Rare")), (Group(spec["title"], found),),
                              priority=10, stage=options["name"]))
        elif spec.get("spell_levels"):
            item_class = spec["item_class"]
            found = spell_level_lines(data, item_class, options["name"], minimum=spell_minimum)
            if not found:
                continue
            rules.append(Rule(spec["id"], "check", spec["title"], spec["explanation"],
                              Scope(item_class, ("Magic", "Rare")), (Group(spec["title"], found),),
                              priority=20, stage=options["name"]))
        elif spec.get("bases") == "breach":
            for item_class in JEWELLERY:
                bases = special_bases(item_class)
                questions = tuple(dict.fromkeys(b["unverified"] for b in bases if b.get("unverified")))
                rules.append(Rule(f"{spec['id']}-{item_class.lower()}", "check", f"{spec['title']}: {item_class.lower()}",
                                  spec["explanation"], Scope(item_class, bases=tuple(b["name"] for b in bases)),
                                  priority=5, stage=options["name"], unverified=questions))
        elif spec.get("jackpots") == "tablets":
            for key, (name, patterns) in bulk_items.TABLET_JACKPOTS.items():
                base = next(b for b in bulk_items.TABLETS if b.lower() == key) + " Tablet"
                rules.append(Rule(f"{spec['id']}-{key}", "check", f"{base}: {name.lower()}", spec["explanation"],
                                  Scope("Tablet", bases=(base,)),
                                  tuple(Group(pattern, patterns=(pattern,)) for pattern in patterns),
                                  priority=30, stage=options["name"]))
    return rules


def _split(found: tuple[Line, ...]) -> tuple[tuple[Line, ...], tuple[Line, ...]]:
    prefixes = tuple(line for line in found if "prefix" in line.generations)
    suffixes = tuple(line for line in found if "suffix" in line.generations)
    return prefixes, suffixes


def _pair_groups(found: tuple[Line, ...], what: str) -> tuple[Group, ...]:
    prefixes, suffixes = _split(found)
    if prefixes and suffixes:
        return Group(f"Good prefix: {what}", prefixes), Group(f"Good suffix: {what}", suffixes)
    return (Group(what, found),) if found else ()


def base_item_level(data, item_class: str, stage: str | None = None, families=None, *,
                    base: str | None = None) -> int | None:
    """The lowest item level worth crafting on. Early: the level that unlocks the top tier of the
    first desirable family the class can roll (the anchor). Late: the highest top-tier level among
    every desirable family, so any of them can roll its top tier."""
    options = stage_options(stage)
    tiers = top_tiers(data, item_class, families or _desirable(item_class), options["name"], depth=1, base=base)
    if not tiers:
        return None
    if options["base_item_level"] == "first":
        return tiers[0].required_level
    return max(tier.required_level for tier in tiers)


@dataclass(frozen=True)
class Variant:
    """What a variant (a base, or a tablet type) changes about a class's rules."""

    label: str = ""
    bases: tuple[str, ...] = ()
    base: str | None = None  # the one base whose modifier pool applies
    breach: bool = False
    families: tuple[str, ...] = ()  # replaces the class's desirable families
    unverified: tuple[str, ...] = ()


def variants(data, item_class: str) -> list[str]:
    """The variants a class offers: tablet types, jewel bases, special jewellery bases."""
    if item_class == "Tablet":
        return list(bulk_constants()["TABLETS"])
    if item_class == "Jewels":
        return [base for base in bulk_constants()["JEWEL_BASES"] if not base.startswith("Time-Lost ")]
    if item_class == "Waystones":
        return [str(tier) for tier in bulk_constants()["WAYSTONE_TIERS"]]
    return [base["name"] for base in special_bases(item_class)]


def variant(data, item_class: str, name: str | None) -> Variant:
    if not name:
        return Variant()
    if item_class == "Tablet":
        tablets = bulk_constants()["TABLETS"]
        kind = next((key for key in tablets if key.casefold() == name.removesuffix(" Tablet").casefold()), None)
        if kind is None:
            raise ValueError(f"Unknown tablet type {name}. Choose one of {', '.join(tablets)}")
        families = tuple(dict.fromkeys((*tablets[kind], *bulk_constants()["SHARED_TABLET"])))
        questions = (rules_data()["tablets"]["corrupted_unverified"],)
        return Variant(f"{kind} Tablet", (f"{kind} Tablet",), f"{kind} Tablet", families=families, unverified=questions)
    if item_class == "Waystones":
        tier = name.lower().removeprefix("t")
        if tier not in variants(data, item_class):
            raise ValueError(f"Unknown waystone tier {name}")
        return Variant(f"Tier {tier}")
    known = {base.casefold(): base for base in goals.SearchGoals(data).bases(item_class)}
    base = known.get(name.casefold())
    if base is None:
        raise ValueError(f"{name} is not a {item_class.lower()} base")
    special = next((entry for entry in special_bases(item_class) if entry["name"] == base), None)
    questions = ()
    if special is not None:
        questions = tuple(q for q in (special.get("unverified"), rules_data()["breach"]["genesis_unverified"]) if q)
    return Variant(base, (base,), base, breach=special is not None, unverified=questions)


def bulk_rule(rule_id: str, intent: str, title: str, explanation: str, item_class: str, bulk: str,
              stage: str, unverified: tuple[str, ...] = ()) -> Rule:
    """A rule compiled by the bulk keep search (bulk_items): waystones and tablet keep searches."""
    return Rule(rule_id, intent, title, explanation, Scope(item_class), priority=30, stage=stage,
                unverified=unverified, bulk=bulk)


def intent_rules(data, item_class: str, intent: str, stage: str | None = None, *,
                 build: dict | None = None, element: str | None = None, variant_name: str | None = None) -> list[Rule]:
    """The rules for one item class and intent at a stage. build is an archetype (keep needs one);
    element narrows wand and staff spell levels; variant_name is a base or a tablet type."""
    if intent not in INTENTS:
        raise ValueError(f"Intent must be one of {', '.join(INTENTS)}")
    if item_class not in (*CLASSES, "Waystones"):
        raise ValueError(f"Item class must be one of {', '.join((*CLASSES, 'Waystones'))}")
    options = stage_options(stage)
    name = options["name"]
    if intent == "check":
        return [rule for rule in valuable_rules(data, name) if rule.scope.item_class == item_class]
    chosen = variant(data, item_class, variant_name)
    slug = (chosen.label or item_class).lower()
    rule_slug = slug.replace(" ", "-")
    common = dict(stage=name)
    if item_class == "Waystones":
        if intent == "keep":
            return [bulk_rule("keep-waystones-run", intent, "Run: good and safe waystones",
                              "Identified waystones of every tier with at least one good total and none of the "
                              "penalties the build avoids.", item_class, "run-waystones", name)]
        if intent == "sell":
            tiers = [chosen.label.split()[-1]] if chosen.label else variants(data, item_class)
            return [bulk_rule(f"sell-waystones-{tier}", intent, f"Sell: tier {tier} waystones with good totals",
                              "Waystones with a good total of their tier.", item_class, f"waystones-{tier}", name)
                    for tier in tiers]
        raise ValueError(f"There is no {intent} search for waystones")
    if item_class == "Tablet" and not chosen.label:
        raise ValueError("Choose a tablet type")
    if item_class == "Tablet" and intent in ("keep", "sell"):
        bulk = f"tablets-{chosen.label.removesuffix(' Tablet').lower()}"
        return [bulk_rule(f"{intent}-{rule_slug}", intent, f"{intent.title()}: {slug}s with good mechanic lines",
                          "Tablets with a good line of their mechanic or a good shared line.", item_class, bulk, name,
                          chosen.unverified)]
    spells = item_class in CASTER_WEAPONS
    desirable = list(chosen.families) or _desirable(item_class)
    if intent == "keep":
        if build is None:
            raise ValueError("Keep for my build needs a build template (stash.archetype)")
        desirable = [family for family in build["keep"] if family not in build.get("never", ())]
        element = element or build.get("spell_element")
    single = options["single_tier_roll"]
    top = lines(top_tiers(data, item_class, desirable, name, base=chosen.base, breach=chosen.breach), single=single)
    pair = lines(top_tiers(data, item_class, desirable, name, depth=options["pair_depth"], base=chosen.base,
                           breach=chosen.breach))
    specials = () if chosen.bases else tuple(base["name"] for base in special_bases(item_class))
    questions = chosen.unverified
    rules: list[Rule] = []
    if intent == "craft":
        if spells:
            found = spell_level_lines(data, item_class, name, element)
            rules.append(Rule(f"craft-{rule_slug}-spell-levels", intent, f"Magic {slug} with top spell levels",
                              "A magic item with a top spell-level suffix: add a prefix and it is done.",
                              Scope(item_class, ("Magic",), chosen.bases), (Group("Top spell levels", found),),
                              priority=10, unverified=questions, **common))
        else:
            rules.append(Rule(f"craft-{rule_slug}-top", intent, f"Magic {slug} with a top-tier mod",
                              "A magic item with one top-tier desirable mod is a crafting base.",
                              Scope(item_class, ("Magic",), chosen.bases), (Group("Top-tier desirable mod", top),),
                              priority=10, unverified=questions, **common))
            groups = _pair_groups(pair, "desirable mod")
            if len(groups) == 2:
                rules.append(Rule(f"craft-{rule_slug}-pair", intent, f"Magic {slug} with a good prefix and a good suffix",
                                  "Both affix slots of a magic item hold a good desirable mod.",
                                  Scope(item_class, ("Magic",), chosen.bases), groups, priority=20,
                                  unverified=questions, **common))
        level = base_item_level(data, item_class, name, desirable, base=chosen.base) \
            if item_class in TIERED_BASE_CLASSES else None
        if level:
            exclude_bases = ()
            if spells and element:
                exclude_bases = tuple(sorted(b["name"] for b in goals._bases(data, class_id(data, item_class))
                                             if f"no_{element}_spell_mods" in b["tags"]))
            rules.append(Rule(f"craft-{rule_slug}-base", intent, f"Normal {slug}, item level {level}+",
                              f"White bases that can roll the top tier of the mods that matter (item level {level} "
                              "or higher).",
                              Scope(item_class, ("Normal",), chosen.bases, exclude_bases, min_item_level=level,
                                    skip_unidentified=False), priority=40, unverified=questions, **common))
    elif intent in ("keep", "sell"):
        rarity = ("Rare",) if intent == "sell" else ("Magic", "Rare")
        verb = "Keep" if intent == "keep" else "Sell"
        if spells:
            found = spell_level_lines(data, item_class, name, element if intent == "keep" else None)
            rules.append(Rule(f"{intent}-{rule_slug}-spell-levels", intent, f"{verb}: {slug} with top spell levels",
                              "Top spell levels are what wands and staves are worth.",
                              Scope(item_class, rarity, chosen.bases), (Group("Top spell levels", found),),
                              priority=10, unverified=questions, **common))
        else:
            groups = _pair_groups(pair if intent == "sell" else top, "build mod" if intent == "keep" else "desirable mod")
            if groups:
                title = (f"{verb}: rare {slug} with a good prefix and a good suffix" if len(groups) == 2
                         else f"{verb}: {slug} with a good mod")
                explanation = ("Stash searches cannot count mods, so this anchors on one good prefix and one good "
                               "suffix; check the rest with Ctrl+C." if len(groups) == 2
                               else "Any one of the listed mods at the stage's tiers.")
                rules.append(Rule(f"{intent}-{rule_slug}-mods", intent, title, explanation,
                                  Scope(item_class, rarity, chosen.bases, specials if intent == "sell" else ()),
                                  groups, priority=20, unverified=questions, **common))
    elif intent == "trash":
        if spells:
            keep = spell_level_lines(data, item_class, name)
            what = "top spell levels"
        else:
            keep = top
            what = "a desirable mod at the stage's tiers"
        rules.append(Rule(f"trash-{rule_slug}", intent, f"Trash: {slug} without {what}",
                          f"Highlights {slug} with no {what}. Uniques and special bases are never highlighted.",
                          Scope(item_class, ("Normal", "Magic", "Rare"), chosen.bases, specials, skip_unidentified=False),
                          exclude=Group(f"Not {what}", keep), priority=90, unverified=questions, **common))
    return rules
