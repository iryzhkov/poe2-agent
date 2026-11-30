"""The mapping keep search: one stash search for the tablets and waystones worth keeping.

data/mapping_mods.yaml lists the tablet modifiers that matter per tablet type and the waystone
property floors, each as its own entry that can be switched off with enabled: false. This module
compiles them into stash searches (one quoted block of alternatives, so any wanted line highlights
the item) and proves every pattern against the lines a stash item can show, rendered from RePoE:

- a tablet pattern matches a line of each modifier it names and no line of any other tablet or
  waystone modifier; the searches have no item class term and read every item in the tab, so it
  also matches no line of any other stash item: equipment, jewel, flask and relic modifiers, base
  and affix names, currency descriptions and the header lines, except the lines it lists under also;
- a waystone property pattern matches its own property line exactly from its minimum up, for every
  value a waystone can show, and no other property, modifier or stash line;
- each entry finds its match example and skips its miss example.

The patterns are golfed (scripts/mapping_golf.py finds the shortest one the proof accepts), so they
are short fragments rather than whole words; the proof is what makes them safe.

The entries are packed into searches of at most 250 characters, first fit in priority order
(waystone totals, then the tablet groups), never cut. The first search is the one the companion
copies on hideout entry while mapping.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from functools import cache, lru_cache
from importlib.resources import files
from itertools import product
from typing import Any

import yaml

from . import search_goals as goals, vendor
from .library import MAX_WAYSTONE_TIER

GOAL = "mapping-keep"
NAME = "Mapping · keep tablets and waystones"
# The first card (copied on hideout entry) and the ones the rest overflows into: ID, title and
# explanation. The cards have no item class term: every pattern is proven against every stash line.
KEEP_CARD = ("mapping-keep", "Keep · tablets and waystones",
             "Highlights tablets with a wanted reward modifier and waystones with a wanted property total.")
MORE_CARD = ("mapping-more", "Keep · more tablet rewards",
             "The tablet rewards that do not fit into the first search.")
# The cards' names on the hideout's keep search switch, which has room for a few words only.
KEEP_SHORT, MORE_SHORT = "Tablets & waystones", "More rewards"
# Values for rendering RePoE templates into proof lines: small and large rolls, the floors the
# waystone properties use, and a roll with the range the game may show after a value.
PROOF_VALUES = ("1", "37", "37(30-40)", "58", "62", "105", "120", "999")
# Modifier domains whose lines an item in a stash tab can show besides tablets and waystones.
STASH_DOMAINS = frozenset({"item", "desecrated", "crafted", "flask", "misc", "sanctum_relic", "expedition_relic"})
# Header and property lines every item or a tablet shows, besides the class line and the base name.
HEADERS = ("Rarity: Normal", "Rarity: Magic", "Rarity: Rare", "Rarity: Unique", "Rarity: Currency",
           "Rarity: Gem", "Item Level: 82", "Level: 20", "Requires: Level 65", "Requires: Level 65, 120 Str",
           "Quality: +20%", "Quality: +20% (augmented)", "Corrupted", "Unidentified", "Mirrored", "Unmodifiable",
           "9 uses remaining", "Uses Remaining: 9", "Waystone Tier: 16", "Area Level: 82", "Stack Size: 37/40",
           "Stack Size: 999/5000", "Stack Size: 1,234/5,000", "Sockets: S S S", "Spirit: 100", "Charm Slots: 2",
           "Limited to: 1", "Radius: Large", "Physical Damage: 37-62", "Elemental Damage: 37-62",
           "Critical Hit Chance: 5.00%", "Attacks per Second: 1.20", "Reload Time: 0.80", "Armour: 120",
           "Evasion Rating: 120", "Energy Shield: 58", "Block chance: 25%", "Lasts 4.00 Seconds",
           "Consumes 10 of 60 Charges on use", "Currently has 60 Charges", "Recovers 120 Life over 3.00 Seconds",
           "Note: ~price 1 divine", "Gold: 105")
# Waystone properties stay below this (the test checks it against the sum of the largest rolls), so a
# floor needs no alternative for four-digit values.
PROPERTY_LIMIT = 1000


class CompileError(ValueError):
    """The catalogue does not compile or a pattern fails its proof; the message names it."""


@cache
def catalogue() -> dict:
    return yaml.safe_load(files("poe2agent").joinpath("data", "mapping_mods.yaml").read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Entry:
    id: str
    group: str
    group_label: str
    label: str
    pattern: str
    mods: tuple[str, ...]
    match: str
    miss: str
    minimum: int | None = None
    eight_mods: bool = False
    also: tuple[str, ...] = ()
    prefix: str = ""
    enabled: bool = True

    @property
    def waystone(self) -> bool:
        return self.minimum is not None

    def describe(self) -> str:
        if self.waystone:
            text = f"Waystone {self.label} {self.minimum}%+"
            return text + " (8-modifier proxy)" if self.eight_mods else text
        return f"{self.group_label}: {self.label}"


def floor(minimum: int) -> str:
    """Match an unpadded whole number from minimum up to PROPERTY_LIMIT - 1, read from its first
    digit, with no % after it: a larger number only has more digits, so a pattern that accepts its
    first digits accepts it ("(5[5-9]|[6-9]\\d|\\d{3})" for 55)."""
    if not 1 <= minimum < PROPERTY_LIMIT:
        raise CompileError(f"Waystone property minimum must be from 1 to {PROPERTY_LIMIT - 1}, got {minimum}")
    digits = str(minimum)
    if digits == "1" + "0" * (len(digits) - 1) and len(digits) > 1:
        # A power of ten is any number with that many digits: "\d{3}" for 100, not "[1-9]\d\d".
        return r"\d" * len(digits) if len(digits) < 3 else rf"\d{{{len(digits)}}}"
    prefix = digits.rstrip("0")
    parts = []
    for index in range(len(prefix) - 1, -1, -1):
        first = int(prefix[index]) + (index != len(prefix) - 1)
        if first <= 9:
            parts.append(prefix[:index] + vendor._digit_range(first, 9) + r"\d" * (len(digits) - index - 1))
    for width in range(len(digits) + 1, len(str(PROPERTY_LIMIT - 1)) + 1):
        parts.append(r"\d" * width if width < 3 else rf"\d{{{width}}}")
    plain = goals._or(parts)
    # All alternatives ending in a digit share it: "([6-9]|\d\d)\d" is two shorter than "([6-9]\d|\d{3})".
    expanded = [re.sub(r"\\d\{(\d)\}$", lambda m: r"\d" * int(m[1]), part) for part in parts]
    if len(parts) > 1 and all(part.endswith(r"\d") for part in expanded):
        factored = goals._or([part[:-2] for part in expanded]) + r"\d"
        if len(factored) < len(plain):
            return factored
    return plain


def total_pattern(prefix: str, minimum: int) -> str:
    """A waystone property line at or above minimum: the golfed prefix (the end of the property name
    and a wildcard over ": +") and the floor."""
    return prefix + floor(minimum)


def entries(cat: dict | None = None, enabled_only: bool = True) -> list[Entry]:
    """The catalogue entries in priority order (waystone totals, then tablet groups);
    switched-off entries only with enabled_only=False."""
    cat = cat or catalogue()
    tablets = []
    for group in cat["groups"]:
        for row in group["mods"]:
            pattern = row["pattern"] if "pattern" in row else goals._literal(row["fragment"])
            tablets.append(Entry(row["id"], group["id"], group["label"], row["label"], pattern, tuple(row["mods"]),
                                 row["match"], row["miss"], also=tuple(row.get("also", ())),
                                 enabled=row.get("enabled", True)))
    waystones = cat["waystones"]
    found = [Entry(row["id"], "waystones", waystones["label"], row["label"], total_pattern(row["prefix"], row["minimum"]),
                   (), row["match"], row["miss"], row["minimum"], bool(row.get("eight_mods")), prefix=row["prefix"],
                   enabled=row.get("enabled", True))
             for row in waystones["totals"]] + tablets
    ids = [entry.id for entry in found]
    if len(ids) != len(set(ids)):
        raise CompileError("Mapping catalogue entry IDs must be unique")
    labels = set(waystones["properties"])
    if stray := [entry.label for entry in found if entry.waystone and entry.label not in labels]:
        raise CompileError(f"Waystone totals not among the properties: {', '.join(stray)}")
    return [entry for entry in found if entry.enabled or not enabled_only]


def _map_tags(data) -> set[str]:
    return {tag for base in data.bases.values() if base.get("item_class") == "Map"
            for tag in base.get("tags", ())} - {"default"}


def _waystone_mod(mod: dict, map_tags: set[str]) -> bool:
    return (mod.get("domain") == "area" and mod.get("generation_type") in ("prefix", "suffix")
            and any(w["tag"] in map_tags and w["weight"] > 0 for w in mod.get("spawn_weights", ())))


@lru_cache(maxsize=4)
def mod_unlocks(data) -> dict[int, int]:
    """Count RePoE drop-pool prefix and suffix tiers by their required level."""
    counts: dict[int, int] = {}
    try:
        tags = {tag for base in data.bases.values() for tag in base.get("tags", ())} - {"default"}
        for mod in data.mods.values():
            level = mod.get("required_level", 0)
            if (level >= 65 and mod.get("domain") in {"item", "area"}
                    and mod.get("generation_type") in {"prefix", "suffix"}
                    and any(row["tag"] in tags and row["weight"] > 0 for row in mod.get("spawn_weights", ()))):
                counts[level] = counts.get(level, 0) + 1
    except OSError:
        pass
    return counts


def _render(mod: dict) -> set[str]:
    lines = set()
    for words, _ in goals._translations(mod):
        if len(words) == 1:
            lines.add(words[0])
        else:
            lines.update(value.join(words) for value in PROOF_VALUES)
    return lines


@lru_cache(maxsize=4)
def corpus(data) -> tuple[tuple[str, str], ...]:
    """Every (line, modifier ID) a tablet or a waystone can show: all tablet modifiers, unique and
    Precursor variants included, and every waystone prefix and suffix with its hidden reward lines."""
    map_tags = _map_tags(data)
    lines = set()
    for mod_id, mod in data.mods.items():
        if mod.get("domain") == "tablet" or _waystone_mod(mod, map_tags):
            lines.update((line, mod_id) for line in _render(mod))
    return tuple(sorted(lines))


@lru_cache(maxsize=4)
def foreign(data) -> tuple[tuple[str, str], ...]:
    """Every (line, source) any other item in a stash tab can show: the modifiers of the stash
    domains, base names, currency descriptions and directions, the item class and header lines, and
    every waystone property line from 0 to 999. A source starting with "tablet" is a line a tablet
    itself shows (its base name, affix names, class and header lines)."""
    map_tags = _map_tags(data)
    lines = set()
    for mod_id, mod in data.mods.items():
        own = mod.get("domain") == "tablet" or _waystone_mod(mod, map_tags)
        if mod.get("domain") in STASH_DOMAINS and not own:
            lines.update((line, f"mod:{mod_id}") for line in _render(mod))
        # A magic item's name carries its prefix and suffix names ("Lucky ... of Testing").
        if (own or mod.get("domain") in STASH_DOMAINS) and mod.get("name"):
            lines.add((mod["name"], "tablet:affix" if own else "affix"))
    tablets = {key for key, value in data.item_classes.items() if key == "TowerAugmentation"}
    for key, base in data.bases.items():
        kind = "tablet" if base.get("item_class") in tablets else "base"
        if base.get("name"):
            lines.add((base["name"], f"{kind}:{key}"))
        for field in ("description", "directions"):
            text = (base.get("properties") or {}).get(field)
            for line in goals.clean_text(text).splitlines() if text else ():
                if line.strip():
                    lines.add((line.strip(), f"{field}:{key}"))
    for key, value in data.item_classes.items():
        lines.add(("Item Class: " + value.get("name", key), "tablet:class" if key in tablets else f"class:{key}"))
    lines.update((text, "tablet:header") for text in HEADERS)
    for label in catalogue()["waystones"]["properties"]:
        lines.update((f"{label}: +{value}%", f"property:{label}") for value in range(PROPERTY_LIMIT))
        lines.update((f"{label}: {value}", f"property:{label}") for value in (0, 1, 37, 58, 105))
    return tuple(sorted(lines))


def prove(data, found: list[Entry] | None = None) -> list[dict[str, Any]]:
    """The proof of every entry against the rendered corpus. Raises CompileError on the first entry
    that matches a line of another modifier or stash item, misses one of its own, or fails its
    examples."""
    lines = corpus(data)
    if not lines:
        raise CompileError("No tablet or waystone modifiers in the game data")
    others = foreign(data)
    known = {mod_id for _, mod_id in lines}
    proofs = []
    for entry in entries() if found is None else found:
        pattern = re.compile(entry.pattern, re.IGNORECASE)
        if not pattern.search(entry.match):
            raise CompileError(f"{entry.id}: does not match its example {entry.match!r}")
        if pattern.search(entry.miss):
            raise CompileError(f"{entry.id}: matches its counter-example {entry.miss!r}")
        hits = {mod_id for line, mod_id in lines if pattern.search(line)}
        if stray := hits - set(entry.mods):
            raise CompileError(f"{entry.id}: {entry.pattern!r} also matches {', '.join(sorted(stray))}")
        own = f"property:{entry.label}" if entry.waystone else None
        foreign_hits = {source for line, source in others if source != own and pattern.search(line)}
        if stray := foreign_hits - set(entry.also):
            raise CompileError(f"{entry.id}: {entry.pattern!r} also matches {', '.join(sorted(stray)[:6])}")
        if entry.minimum is not None:
            minimum = entry.minimum
            wrong = [value for value in range(PROPERTY_LIMIT)
                     if bool(pattern.search(f"{entry.label}: +{value}%")) != (value >= minimum)]
            if wrong:
                raise CompileError(f"{entry.id}: {entry.pattern!r} is wrong for {entry.label} {wrong[:5]}")
        missing = [mod_id for mod_id in entry.mods if mod_id in known and mod_id not in hits]
        absent = [mod_id for mod_id in entry.mods if mod_id not in known]
        if missing:
            raise CompileError(f"{entry.id}: {entry.pattern!r} misses {', '.join(missing)}")
        if absent and len(absent) == len(entry.mods):
            raise CompileError(f"{entry.id}: {', '.join(absent)} not in the game data")
        proofs.append({"id": entry.id, "pattern": entry.pattern, "mods": sorted(hits), "absent": absent,
                       "also": sorted(foreign_hits)})
    return proofs


def units(rows: list[Entry]) -> list[tuple[str, list[Entry]]]:
    """The alternatives in priority order, each with the entries it stands for: tablet patterns as
    written, and waystone totals with the same floor folded into one, as "(r R.+|c M.+)([6-9]|\\d\\d)\\d".
    The fold is safe because each prefix is proven on its own with that floor."""
    found: list[tuple[Any, list[Entry]]] = []
    floors: dict[int, list[Entry]] = {}
    for entry in rows:
        if entry.minimum is None:
            found.append((entry.pattern, [entry]))
        elif entry.minimum in floors:
            floors[entry.minimum].append(entry)
        else:
            floors[entry.minimum] = [entry]
            found.append((entry.minimum, floors[entry.minimum]))
    return [(goals._or([entry.prefix for entry in group]) + floor(key), group) if isinstance(key, int) else (key, group)
            for key, group in found]


def _regex(patterns: list[str], tier_guard: str | None = None) -> str:
    return goals._quote(["|".join(patterns)], [tier_guard] if tier_guard else None)


def pack(rows: list[Entry], tier_guard: str | None = None) -> list[list[tuple[str, list[Entry]]]]:
    """Pack alternatives in priority order with room for the optional waystone guard."""
    cards: list[list[tuple[str, list[Entry]]]] = []
    for unit in units(rows):
        if len(_regex([unit[0]], tier_guard)) > vendor.SEARCH_LIMIT:
            raise CompileError(f"{unit[1][0].id} is too long for a search on its own")
        for card in cards:
            if len(_regex([pattern for pattern, _ in card] + [unit[0]], tier_guard)) <= vendor.SEARCH_LIMIT:
                card.append(unit)
                break
        else:
            cards.append([unit])
    return cards


def _waystone_floor(entry: Entry, minimum: int) -> Entry:
    return replace(entry, minimum=minimum, pattern=total_pattern(entry.prefix, minimum),
                   match=f"{entry.label}: +{minimum}%", miss=f"{entry.label}: +{minimum - 1}%")


def _shared_tier_minimum(shared: dict) -> int:
    """The waystone floor the shared filter applies in every map band."""
    from . import loot_policy

    mapping = loot_policy.effective_policy({"overrides": {"mapping": {}}}, shared)["mapping"]
    return min(
        loot_policy.mapping_settings_at(mapping, tier).get("waystones", {}).get("min_tier", 1)
        for tier in range(1, MAX_WAYSTONE_TIER + 1)
    )


def _tier_guard(minimum: int) -> str:
    digits = [vendor._digit_range(1, min(9, minimum - 1))]
    if minimum > 10:
        digits.append("1" + vendor._digit_range(0, minimum - 11))
    return rf"^Waystone \(?Tier:? {goals._or(digits)}\)?$"


def _fit_floors(found: list[Entry], floors: dict) -> list[Entry]:
    """Try exact floors first in catalogue order, then higher, shorter cutoffs."""
    if len(pack(found)) <= 1 or not floors:
        return found
    if len(pack([entry for entry in found if not entry.waystone])) > 1:
        return found

    choices = []
    for entry in found:
        options = [entry]
        if entry.id in floors:
            minimum = floors[entry.id]
            for step in (10, 100):
                rounded = (minimum + step - 1) // step * step
                if minimum < rounded < PROPERTY_LIMIT and rounded not in {e.minimum for e in options}:
                    options.append(_waystone_floor(entry, rounded))
        choices.append(options)
    for combination in product(*choices):
        rows = list(combination)
        if len(_regex([pattern for pattern, _ in units(rows)])) <= vendor.SEARCH_LIMIT:
            return rows
    return found


def _band_searches(shared: dict, found: list[Entry]):
    from . import loot_policy

    mapping = shared.get("mapping", {})
    bands = mapping.get("bands", [])
    if not any("min_tier" in band["overrides"].get("waystones", {}) for band in bands):
        return None
    stones = [row for row in found if row.waystone]
    groups = {}
    for tier in range(1, MAX_WAYSTONE_TIER + 1):
        settings = loot_policy.mapping_settings_at(mapping, tier)
        floor = settings.get("waystones", {})
        minimum = floor.get("min_tier")
        groups.setdefault(minimum, []).append(tier)
    searches = []
    for minimum, tiers in groups.items():
        guard = _tier_guard(minimum) if minimum is not None and minimum > 1 else None
        ranges = f"T{tiers[0]}–{tiers[-1]}" if tiers == list(range(tiers[0], tiers[-1] + 1)) and len(tiers) > 1 else (
            ", ".join(f"T{tier}" for tier in tiers))
        title = "Relative waystone cutoff" if minimum is None else f"{ranges} maps · T{minimum}+ waystones"
        searches.extend((card, guard, title) for card in pack(stones, guard))
    return searches + [(card, None, "Tablets") for card in pack([row for row in found if not row.waystone])]


def compile_cards(data=None, *, shared: dict | None = None) -> dict[str, Any]:
    """Compile the account's keep searches and prove the emitted patterns against RePoE."""
    from .filter_store import PlanStore
    from .filters import FilterError

    try:
        if shared is None:
            shared = PlanStore().shared_policy()
        tier_minimum = _shared_tier_minimum(shared)
    except FilterError as exc:
        raise CompileError(str(exc)) from exc
    keep = shared.get("mapping", {}).get("keep_search", {})
    toggles, floors = keep.get("entries", {}), keep.get("floors", {})
    found = [entry for entry in entries(enabled_only=False) if toggles.get(entry.id, entry.enabled)]
    exact = [_waystone_floor(entry, floors[entry.id]) if entry.id in floors else entry for entry in found]
    found = exact if keep.get("exact_floors") else _fit_floors(exact, floors)
    rounded = [{"id": requested.id, "requested": requested.minimum, "used": used.minimum}
               for requested, used in zip(exact, found) if requested.minimum != used.minimum]
    notes = [f"{row['id']}: rounded {row['requested']}% up to {row['used']}%." for row in rounded]
    if shared.get("mapping", {}).get("collectables", {}).get("atlas") is False:
        found = []
    band_searches = _band_searches(shared, found)
    packed = pack(found)
    if band_searches is None and not keep.get("exact_floors") and floors and len(packed) > 1 and any(entry.id in floors for entry in found):
        notes.append(f"No higher rounded floor up to {PROPERTY_LIMIT - 1}% fits in one search.")
    tier_guard = None
    if band_searches is None and tier_minimum > 1 and any(entry.waystone for entry in found):
        candidate = _tier_guard(tier_minimum)
        if len(packed) == 1 and len(_regex([pattern for pattern, _ in packed[0]], candidate)) <= vendor.SEARCH_LIMIT:
            tier_guard = candidate
        else:
            reason = "for the split search cards" if len(packed) > 1 else "to keep one search"
            notes.append(f"Waystone tier guard left out {reason}; the filter hides those waystones on the ground.")
    if band_searches is None and len(packed) > 1:
        configured = [f"{entry.id} {entry.minimum}%" if entry.id in floors else entry.id
                      for entry in found if entry.id in floors or toggles.get(entry.id)]
        overflow = [entry.id for card in packed[1:] for _, group in card for entry in group]
        notes.append("The enabled entries exceed the 250-character limit. "
                     f"Off the first card: {', '.join(overflow)}."
                     + (f" Enabled or changed by settings: {', '.join(configured)}." if configured else ""))
    try:
        lines = corpus(data) if data is not None else ()
    except OSError:
        lines = ()
    if lines:
        prove(data, exact)
        if rounded:
            prove(data, found)
    else:
        notes.append("No tablet or waystone game data: the patterns are not proven against a RePoE export.")
    eight_mods = dict(catalogue()["eight_mods"])
    drop = next((entry for entry in found if entry.eight_mods), None)
    eight_mods["minimum"] = drop.minimum if drop else None
    unverified = []
    for question in catalogue().get("unverified", []):
        if question["id"] != "eight-mod-proxy":
            unverified.append(question)
        elif drop:
            unverified.append({**question, "text": (
                f"The search uses Waystone Drop Chance {drop.minimum}% as a proxy for 8 modifiers. "
                "The stash search cannot count modifiers. Lower rolls can be missed, and strong "
                "6- and 7-modifier waystones can light up too."
            )})
    cards = []
    searches = band_searches if band_searches is not None else [(card, tier_guard, "") for card in packed]
    for index, (units_, guard, band) in enumerate(searches):
        card_id, title, explanation = KEEP_CARD if index == 0 else MORE_CARD
        short = KEEP_SHORT if index == 0 else MORE_SHORT
        if index > 1:
            card_id, title, short = f"{card_id}-{index + 1}", f"{title} ({index})", f"{short} ({index})"
        if band:
            title = short = band
        regex = _regex([pattern for pattern, _ in units_], guard)
        rows = [entry for _, group in units_ for entry in group]
        cards.append({
            "id": card_id, "rule": card_id, "intent": "keep", "title": title, "short": short,
            "explanation": explanation,
            "accepts": [entry.describe() for entry in rows], "entries": [entry.id for entry in rows],
            "skips": ["unidentified tablets and waystones (no modifier lines to read)"] if index == 0 else [],
            "regex": regex, "length": len(regex), "limit": vendor.SEARCH_LIMIT,
            "part": len(cards) + 1, "parts": 0, "partLabel": "", "priority": 1, "stage": "",
            "itemClass": "Tablet", "details": [],
            "unverified": unverified if index == 0 else [],
        })
    if keep.get("exact_floors") and len(cards) > 1:
        notes.append(f"Exact percentage floors are retained across {len(cards)} search cards.")
    for card in cards:
        card["parts"] = len(cards)
        card["partLabel"] = f"Search {card['part']} of {len(cards)}" if len(cards) > 1 else ""
    conditions = [{"id": entry.id, "label": entry.label, "minimum": entry.minimum} for entry in found]
    return {"goal": GOAL, "name": NAME, "cards": cards, "conditions": conditions,
            "notes": notes, "roundedFloors": rounded,
            "eightMods": eight_mods, "waystoneTierMinimum": tier_minimum}


def lengths() -> list[dict[str, Any]]:
    """What each entry costs: its pattern, the search it is packed into and the characters
    switching it off saves on that search (its pattern and one |; a waystone total folded with
    others saves its prefix and one |)."""
    enabled = entries()
    card_of = {entry.id: index + 1 for index, card in enumerate(pack(enabled)) for _, group in card for entry in group}
    rows = []
    for entry in entries(enabled_only=False):
        shared = sum(1 for other in enabled if other.minimum is not None and other.minimum == entry.minimum) > 1
        rows.append({"id": entry.id, "enabled": entry.enabled, "pattern": entry.pattern,
                     "search": card_of.get(entry.id), "length": len(entry.pattern),
                     "saves": (len(entry.prefix) + 1 if shared and entry.waystone else len(entry.pattern) + 1)
                     if entry.enabled else 0})
    return rows


def goal_result(data=None) -> dict[str, Any]:
    """The keep card as a saved-goal result (search_goals.SearchGoals.compile), with the rest of the
    cards named in the notes."""
    compiled = compile_cards(data)
    if not compiled["cards"]:
        raise CompileError("All mapping keep entries are disabled.")
    keep, *more = compiled["cards"]
    notes = [*compiled["notes"], keep["explanation"]]
    notes += [f"The Stash tab also has {card['title']} ({card['length']} characters)." for card in more]
    if (minimum := compiled["eightMods"]["minimum"]) is not None:
        notes.append("A stash search cannot count modifiers. The Waystone Drop Chance floor is "
                     f"{minimum}% for the 8-modifier proxy.")
    return {"goal": GOAL, "name": NAME, "regex": keep["regex"], "length": keep["length"],
            "limit": vendor.SEARCH_LIMIT, "depth": None, "item_level": None, "notes": notes,
            "includes": [], "excludes": [], "accepts": keep["accepts"], "cards": compiled["cards"],
            "roundedFloors": compiled["roundedFloors"]}
