"""Bulk item scopes and display predicates shared by keep searches and trade studies."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from . import search_goals as goals, vendor

WAYSTONE_TIERS = (1, 7, 11, 15, 16)
TABLETS = {
    "Irradiated": ("TowerMapDroppedMapsIncrease", "TowerMonsterEffectiveness1", "TowerMapAdditionalModifier"),
    "Breach": ("TowerBreachHivebloodQuantity", "TowerBreachWombgiftQuantity", "TowerBreachWombgiftLevelChance",
               "TowerBreachAdditionalRares", "TowerBreachBossChance"),
    "Delirium": ("TowerDeliriumMonsterSplinterIncrease", "TowerDeliriumBossChance", "TowerDeliriumAdditionalShardsChance"),
    "Ritual": ("TowerRitualAdditionalReroll", "TowerRitualOmenChance", "TowerRitualTributeIncrease",
               "TowerRitualChanceForNoCost"),
    "Expedition": ("TowerExpeditionLogbookIncrease", "TowerExpeditionRunicMonsters",
                   "TowerExpeditionChanceForTwinnedElites", "TowerExpeditionChanceForVerisiumRemnant"),
    "Abyss": ("TowerAbyssRareMonsterIncrease", "TowerAbyss4AdditionalChance", "TowerAbyssExtraTickets"),
    "Overseer": ("TowerMapBossQuantity", "TowerMapBossWaystoneChance", "TowerMapBossRarity"),
    "Temple": ("TowerIncursionBossChance", "TowerIncursionTokenChance", "TowerIncursionRareChestChance"),
}
# Each tablet jackpot requires all three mechanic lines. Fragments come from the
# RePoE tablet mod templates and use separate AND blocks in the stash search.
TABLET_JACKPOTS = {
    "breach": ("Breach rewards", (
        r"Quantity of Hiveblood found in Map$", r"Quantity of Wombgifts found in Map$",
        r"Wombgifts have .*chance to drop one Level higher in Map$",
    )),
    "delirium": ("Delirium rewards", (
        r"Simulacrum Splinters found in Map$", r"more likely to spawn Unique Bosses$",
        r"increased Mirror Shards$",
    )),
    "ritual": ("Ritual rewards", (
        r"rerolling Favours ([1-3] additional times|an additional time)$",
        r"increased chance to be Omens$", r"grant .*increased Tribute$",
    )),
    "expedition": ("Runic monsters and logbooks", (
        r"Expedition Logbooks dropped by Runic Monsters in Map$",
        r"increased number of Runic Monster Markers$", r"chance to Duplicate Runic Monsters in Map$",
    )),
    "abyss": ("Abyss encounters and currency", (
        r"chance to contain four additional Abysses$", r"Rare Monsters are spawned from Abysses in Map$",
        r"chance for Desecrated Currency from Abysses in Map$",
    )),
    "overseer": ("Map boss rewards", (
        r"Quantity of Items dropped by Map Bosses$", r"Quantity of Waystones dropped by Map Bosses$",
        r"Rarity of Items dropped by Map Bosses$",
    )),
    "temple": ("Vaal Beacon rewards", (
        r"chance to add a Vaal Beacon Unique Monster to the Map$",
        r"chance to gain an additional Crystal from Vaal Beacons in Map$",
        r"chance Vaal Beacon Chests are Rare in Map$",
    )),
}
SHARED_TABLET = ("TowerMonsterEffectiveness1", "TowerMapDroppedMapsIncrease", "TowerPackSizeIncrease1",
                 "TowerMonsterRarityIncrease1", "TowerRarePackIncrease1", "TowerDroppedItemRarityIncrease1",
                 "TowerMapAdditionalModifier")
JEWEL_MODS = (
    "CastSpeed", "ManaRegeneration", "EnergyShield", "CriticalDamage", "SpellDamage",
    "CriticalChance", "SpellCriticalChance", "SpellCriticalDamage",
    "ElementalDamage", "FireDamage", "LightningDamage", "ProjectileDamage", "DamageVsRareOrUnique",
)
JEWEL_BASES = ("Ruby", "Emerald", "Sapphire", "Diamond", "Time-Lost Ruby", "Time-Lost Emerald",
               "Time-Lost Sapphire", "Time-Lost Diamond")
JEWELLERY_MODS = (
    "spell-levels", "cast-speed", "spirit", "global-es-percent", "base_maximum_life",
    "base_maximum_energy_shield", "flat-mana", "intelligence", "chaos-resistance",
    "base_item_found_rarity_+%", "fire-resistance", "cold-resistance", "lightning-resistance",
    "mana-regeneration", "additional_strength", "additional_dexterity", "additional_all_attributes",
    "base_resist_all_elements_%", "lightning-levels", "fire-levels",
    "cold_spell_skill_gem_level_+", "chaos_spell_skill_gem_level_+", "physical_spell_skill_gem_level_+",
)
# Label, compact stash fragment, official map filter, two initial floors and an upper floor.
TOTALS = (
    ("Item Rarity", "m Rarity", "map_iir", (30, 40, 55)),
    ("Waystone Drop Chance", "p Chance", "map_bonus", (75, 90, 110)),
    ("Pack Size", "k Size", "map_packsize", (15, 20, 30)),
    ("Monster Rarity", "r Rarity", "map_rare_monsters", (35, 50, 70)),
    ("Monster Effectiveness", "iveness", "map_magic_monsters", (20, 30, 45)),
)
DEFAULT_PENALTIES = ("less Recovery Rate of Life", "deal no damage", "Marked for Death",
                     "Grasping Vine", "each time they've used", "Mana Siphoning Ground")
OPTIONAL_PENALTIES = {
    "exposure": ("Exposure · −max res", "maximum Player Resistances"),
    "fatigue": ("Fatigue · cooldown", "less Cooldown Recovery"),
    "hexwarding": ("Hexwarding · curses", "less effect of Curses"),
    "drought": ("Drought · flask charges", "reduced Flask Charges"),
    "ignited-ground": ("Ignited ground", "Ignited Ground"),
    "prism": ("Prism · monster elemental res", "Monster Elemental"),
}
# Compact stash-search form of DEFAULT_PENALTIES.
DEFAULT_PENALTY_SEARCH = "less Rec|no damage|Marked for|Grasping|time they've|Mana Siph"
# The run search always skips monster elemental resistance, lower maximum
# resistances and elemental penetration, which hurt an elemental caster most.
RUN_ALWAYS = ("prism", "exposure")
# Shortest fragments that still name one waystone line each, so the search
# fits with every toggle: Unidentified, Smothering, the pure Abyss penalties,
# Mana Siphoning Ground, Penetrating, Prism and Exposure.
RUN_EXCLUDE = "Unid|less Rec|no dam|Marked|Grasp|they've|Siph|Penet|r Elemental|imum P"
KINDS = ("waystones", "tablets", "jewels", "rings", "amulets")


def _short_penalty(text: str) -> str:
    # Shorter fragments keep all penalties within the limit when several toggles are enabled.
    return (text.replace("maximum Player Resistances", "imum Player")
            .replace("less Cooldown Recovery", "less Cooldown")
            .replace("less effect of Curses", "of Curses")
            .replace("reduced Flask Charges", "reduced Flask"))


def run_waystones(choices: list[str] | None = None) -> dict:
    """Stash search for waystones of any tier that avoid the penalties an elemental caster dislikes."""
    options = {key: value for key, value in OPTIONAL_PENALTIES.items() if key not in RUN_ALWAYS}
    choices = [key for key in choices or [] if key not in RUN_ALWAYS]
    if set(choices) - options.keys():
        raise ValueError("Unknown waystone penalty")
    exclude = [RUN_EXCLUDE, *(_short_penalty(OPTIONAL_PENALTIES[key][1]) for key in choices)]
    # Any first-floor total marks a waystone worth running, as in the keep searches.
    # The totals are waystone property lines, so they also identify the item.
    totals = [Feature(label, label, floors, key, fragment).pattern(floors[0])
              .replace(r":\s*\+?", r": *\+?").replace(r"\d{3,}", r"\d{3}").removesuffix("$")
              for label, fragment, key, floors in TOTALS]
    for count in range(len(totals), 0, -1):
        regex = goals._quote(["|".join(totals[:count])], ["|".join(exclude)])
        if len(regex) <= vendor.SEARCH_LIMIT:
            break
    else:
        raise ValueError("Waystone run search exceeds the stash search limit")
    used = TOTALS[:count]
    return {
        "goal": "run-waystones", "name": "Run · good and safe waystones", "regex": regex,
        "length": len(regex), "limit": vendor.SEARCH_LIMIT, "depth": None, "item_level": None,
        "notes": ["Highlights identified waystones of every tier with at least one good total ("
                  + ", ".join(f"{label} {floors[0]}%+" for label, _, _, floors in used) + ").",
                  "Skips monster elemental resistance (Prism), elemental penetration, lower maximum resistances "
                  "(Exposure), Smothering, Mana Siphoning Ground and the pure Abyss penalties. "
                  "Chaos damage mods are allowed. Toggle more penalties below."],
        "includes": [], "excludes": exclude, "penaltyOptions": options, "penalties": choices,
    }


def slug(name: str) -> str:
    return name.lower().replace(" ", "-")


@dataclass(frozen=True)
class Scope:
    kind: str
    variant: str
    label: str
    item_class: str
    category: str
    base: str | None = None
    tier: int | None = None

    @property
    def id(self) -> str:
        return f"{self.kind}-{self.variant}"

    def blocks(self) -> list[str]:
        blocks = [f"^Item Class: {self.item_class}$"]
        if self.tier:
            blocks.append(rf"Waystone \(Tier {self.tier}\)$")
            if self.tier == 15:
                blocks.append("^Corrupted$")
        elif self.base:
            blocks.append(goals._base_pattern(self.base))
        if self.kind in ("rings", "amulets"):
            blocks.append("^Rarity: Rare$")
        return blocks

    def exclusions(self) -> list[str]:
        excludes = ["^Rarity: Unique$", "^Unidentified$"] if self.kind not in ("rings", "amulets") else ["^Unidentified$"]
        if self.kind == "jewels" and not self.base.startswith("Time-Lost "):
            excludes.append("Time-Lost " + self.base)
        if self.base == "Breach Ring":
            excludes.append("Refined Breach Ring")
        return excludes


def scopes() -> list[Scope]:
    return [
        *(Scope("waystones", str(tier), f"T{tier}" + (" corrupted" if tier == 15 else ""),
                "Waystones", "map.waystone", tier=tier) for tier in WAYSTONE_TIERS),
        *(Scope("tablets", slug(base), base + " Tablet", "Tablet", "map.tablet", base + " Tablet")
          for base in TABLETS),
        *(Scope("jewels", slug(base), base, "Jewels", "jewel", base) for base in JEWEL_BASES),
        Scope("rings", "all", "All rare rings", "Rings", "accessory.ring"),
        Scope("rings", "breach-ring", "Breach Ring", "Rings", "accessory.ring", "Breach Ring"),
        Scope("rings", "refined-breach-ring", "Refined Breach Ring", "Rings", "accessory.ring", "Refined Breach Ring"),
        Scope("amulets", "all", "All rare amulets", "Amulets", "accessory.amulet"),
    ]


def select_scopes(kind: str, variant: str | None = None) -> list[Scope]:
    if kind not in KINDS:
        raise ValueError(f"Unknown bulk item kind: {kind}")
    if variant and kind == "waystones":
        variant = variant.lower().removeprefix("t")
    selected = [scope for scope in scopes()
                if scope.kind == kind and (not variant or scope.variant == slug(variant))]
    if not selected:
        raise ValueError(f"Unknown {kind} variant: {variant}")
    return selected


@dataclass(frozen=True)
class Feature:
    label: str
    template: str
    floors: tuple[int, ...]
    map_filter: str | None = None
    fragment: str | None = None

    def pattern(self, floor: int) -> str:
        digits = goals._minimum(Decimal(floor)) if floor else r"\d+"
        if self.map_filter:
            return rf"{self.fragment}:\s*\+?{digits}%$"
        digits += goals.ROLL_RANGE
        escaped = goals._literal(self.template)
        if "#" not in escaped:
            return "^" + escaped + "$"
        line = "^" + escaped.replace("#", digits, 1) + "$"
        if floor <= 1:
            for plural, singular in ((" additional random Modifiers", " additional random Modifier"),
                                     ("# additional times", "an additional time"),
                                     ("# additional Rare Monsters", "an additional Rare Monster")):
                if plural in escaped:
                    alternative = escaped.replace(plural, singular).replace("#", "1")
                    line = goals._or([line, "^" + alternative + "$"])
        return line


@dataclass(frozen=True)
class Jackpot:
    id: str
    name: str
    patterns: tuple[str, ...]

    def json(self, scope: Scope, hints: dict) -> dict:
        # The distinctive tablet base or waystone tier line identifies the
        # scope and leaves space for all the reward patterns.
        blocks = scope.blocks()[1:]
        if scope.tier:
            blocks[0] = rf"Tier {scope.tier}\)$"
        from .search_shortener import for_bulk
        shortener = for_bulk(scope)
        patterns = [shortener.shorten(p) for p in self.patterns]
        saved = sum(len(p) - len(s) for p, s in zip(self.patterns, patterns))
        regex = goals._quote([*blocks, *patterns], scope.exclusions())
        if len(regex) > vendor.SEARCH_LIMIT:
            raise ValueError(f"Jackpot search for {scope.label} exceeds the stash search limit")
        return {"id": self.id, "name": self.name, "regex": regex, "length": len(regex),
                "savedCharacters": saved, "notes": [f"Saved {saved} characters by shortening modifier predicates."],
                "sampledPriceDivine": hints.get(self.id)}


def jackpots(scope: Scope) -> tuple[Jackpot, ...]:
    if scope.tier:
        # Each reward family takes separate affix slots. The top thresholds
        # cannot all fit on one waystone, so any top property qualifies.
        patterns = [
            Feature(label, label, floors, key, fragment).pattern(floors[-1])
            .replace(r":\s*\+?", r": *\+?").replace(r"[1-9]\d{2,}", r"\d{3,}")
            .replace(r"[1-9]\d{3,}", r"\d{4,}")
            for label, fragment, key, floors in TOTALS
        ]
        return (Jackpot("top-property", "Top waystone property", ("|".join(patterns),)),)
    if scope.kind == "tablets" and scope.variant in TABLET_JACKPOTS:
        name, patterns = TABLET_JACKPOTS[scope.variant]
        return (Jackpot("mechanic-rewards", name, patterns),)
    return ()


def _feature(rows, *, single_range: bool) -> Feature | None:
    if not rows or len(rows[0]) != 1:
        return None
    words, rolls = rows[0][0]
    if len(rolls) > 1:
        return None
    template = "#".join(words)
    if not rolls:
        return Feature(template, template, (0,))
    lo, hi = rolls[0]
    if single_range:
        floors = (int(lo), int((lo + hi + 1) // 2), int(hi))
    else:
        floors = (int(rows[min(len(rows) - 1, 2)][0][1][0][0]), int(rows[min(len(rows) - 1, 1)][0][1][0][0]), int(lo))
    return Feature(template.replace("#", "").strip(" +%"), template, tuple(sorted(set(floors))))


def features(scope: Scope, data) -> list[Feature]:
    if scope.tier:
        return [Feature(label, label, floors, key, fragment)
                for label, fragment, key, floors in TOTALS]
    store = goals.SearchGoals(data)
    pool = goals._pool(data, (store.class_id(scope.item_class),), scope.base)
    if scope.kind == "tablets":
        primary = TABLETS[scope.base.removesuffix(" Tablet")]
        selectors = list(dict.fromkeys((*primary, *SHARED_TABLET)))
    elif scope.kind == "jewels":
        prefix = "JewelRadius" if scope.base.startswith("Time-Lost ") else "Jewel"
        selectors = [prefix + suffix for suffix in JEWEL_MODS]
    else:
        selectors = JEWELLERY_MODS
    found = {}
    for selector in selectors:
        try:
            key = store._resolve(pool, selector, 100)
        except ValueError:
            # Several exact-stat families can render the same line. Prefer a
            # specific ID when a preset needs a particular family.
            continue
        if key:
            rows = [row for _, _, row in goals._tiers(pool[key], 100, 3)]
            feature = _feature(rows, single_range=scope.kind in ("jewels", "tablets"))
            if feature:
                found.setdefault(feature.template, feature)
    return list(found.values())


def _alternative(patterns: list[str]) -> str:
    # Bare alternation keeps each alternative's own line anchors.
    return "|".join(dict.fromkeys(patterns))


def _compact_mod(feature: Feature, floor: int, kind: str, shortener=None) -> str:
    """Shorten only when the shared corpus proves the predicate unambiguous."""
    pattern = feature.pattern(floor)
    return shortener.compact_keep(pattern) if shortener is not None else pattern


def _combine_keep(patterns: list[str]) -> str:
    groups = {}
    # Factor the shared numeric predicate even when each proven literal
    # fragment differs. Exact prefix equality preserves every alternative.
    marker = "% "
    for pattern in dict.fromkeys(patterns):
        if marker in pattern:
            prefix, suffix = pattern.split(marker, 1)
            groups.setdefault(prefix + marker, []).append(suffix)
        else:
            groups.setdefault("", []).append(pattern)
    def factored(tails):
        phrases = {}
        for tail in tails:
            phrase = next((p for p in ("inc.* ", "increased ") if tail.startswith(p)), "")
            phrases.setdefault(phrase, []).append(tail[len(phrase):])
        return goals._or([phrase + goals._or(parts) if phrase else goals._or(parts)
                          for phrase, parts in phrases.items()])

    return _alternative([head + factored(tails) if head else _alternative(tails)
                         for head, tails in groups.items()])


def keep(scope: Scope, data, depth: int, choices: list[str] | None = None,
         confirmed: set[str] | None = None, profile: str = "any") -> dict:
    choices = choices or []
    confirmed = confirmed or set()
    if set(choices) - OPTIONAL_PENALTIES.keys():
        raise ValueError("Unknown waystone penalty")
    available = features(scope, data)
    if profile == "resistance":
        available = [feature for feature in available if "resistance" in feature.label.casefold()]
    elif profile == "defence":
        available = [feature for feature in available if re.search(r"life|energy shield|mana|spirit", feature.label, re.I)]
    elif profile == "caster":
        available = [feature for feature in available if re.search(r"level|cast speed|rarity|intelligence", feature.label, re.I)]
    elif profile == "shared":
        available = [feature for feature in available if re.search(
            r"effectiveness$|waystones found|pack size|monster rarity|number of rare monsters|random modifiers",
            feature.label, re.I)]
    from .search_shortener import for_bulk
    shortener = for_bulk(scope, data)
    notes = []
    blocks = scope.blocks()
    exclude = scope.exclusions()
    if scope.tier:
        positioned = [f.pattern(f.floors[2 if depth == 1 else 1]) for f in available]
        # Use the independently scoped Waystone base line, leaving room for
        # all five totals and the default penalty exclusions.
        blocks = blocks[1:]
        unknown = [f"{label}:" for label, _, _, _ in TOTALS[2:] if label not in confirmed]
        if unknown:
            notes.append("Unverified clipboard labels: " + ", ".join(unknown) + ". Use poe2 search learn-item after copying a waystone.")
        notes.append("Matches any listed total. Top 1 is stricter. Smothering and pure Abyss penalties are always excluded.")
    else:
        positioned = [_compact_mod(f, f.floors[max(0, len(f.floors) - depth)], scope.kind, shortener) for f in available]
        if scope.kind == "tablets":
            blocks = blocks[1:]  # Distinctive base names leave more room for the mechanic mods.
        if scope.kind == "jewels":
            if data is not None:
                # As with tablets, omit the class term only if the base predicate
                # identifies jewels across every known base, modifier and header.
                from .search_shortener import for_scope
                classes = {key for key, row in data.item_classes.items()
                           if row.get("name", key) == scope.item_class}
                allowed = {b.get("name", "").casefold() for b in data.bases.values()
                           if b.get("item_class") in classes}
                base_pattern = re.compile(blocks[1], re.I)
                if all(b.get("item_class") in classes or not base_pattern.search(b.get("name", ""))
                       for b in data.bases.values()) and all(not base_pattern.search("\0".join(words)) or
                       (len(words) == 1 and words[0] in allowed)
                       for words in for_scope(data).templates):
                    blocks = blocks[1:]
                # An unidentified jewel has no visible mod lines.
                exclude.remove("^Unidentified$")
        if scope.kind in ("jewels", "rings", "amulets"):
            notes.append("Matches any included strong line. Stash searches cannot reliably count unrelated good rolls or distinguish every hybrid or implicit.")
        else:
            notes.append("Matches any included mechanic or shared modifier. Top 1 favors the highest roll when the mod has a range.")

    full_patterns = [f.pattern(f.floors[max(0, len(f.floors) - depth)]) for f in available]
    saved = max(0, len(_combine_keep(full_patterns)) - len(_combine_keep(positioned)))
    notes.append(f"Saved {saved} characters by shortening modifier predicates.")
    search = ""
    count = 0
    if scope.tier:
        # Collapse the positive thresholds without depending on whitespace in the clipboard.
        positioned = [p.replace(r":\s*\+?", r": *\+?").replace(r"[1-9]\d{2,}", r"\d{3,}")
                      .removesuffix("$") for p in positioned]
        blocks[0] = rf"Tier {scope.tier}\)$"
        exclude = [*exclude, DEFAULT_PENALTY_SEARCH, *(_short_penalty(OPTIONAL_PENALTIES[k][1]) for k in choices)]
    for i in range(len(positioned), 0, -1):
        candidate = goals._quote([*blocks, _combine_keep(positioned[:i])], exclude)
        if len(candidate) <= vendor.SEARCH_LIMIT:
            search, count = candidate, i
            break
    if count < len(positioned):
        notes.append(f"Included {count} of {len(positioned)} thresholds within the 250-character limit.")
    return {
        "goal": f"keep-{scope.id}", "name": f"Keep · {scope.label}", "regex": search,
        "length": len(search), "savedCharacters": saved, "limit": vendor.SEARCH_LIMIT, "depth": depth,
        "item_level": 100, "notes": notes, "includes": [],
        "excludes": exclude, "penaltyOptions": OPTIONAL_PENALTIES if scope.tier else {},
        "penalties": choices,
    }


def clipboard_fragments(text: str) -> dict:
    lines = text.splitlines()
    if not any(line.startswith("Item Class: ") for line in lines):
        raise ValueError("Copy an item in Path of Exile 2 before running learn-item")
    labels = {label: any(re.match(re.escape(label) + r":\s*[+-]?\d", line, re.I) for line in lines)
              for label, _, _, _ in TOTALS}
    penalties = {key: value.casefold() in text.casefold()
                 for key, value in (*[(p, p) for p in DEFAULT_PENALTIES],
                                    *((key, entry[1]) for key, entry in OPTIONAL_PENALTIES.items()))}
    thresholds = {}
    for label, fragment, key, floors in TOTALS:
        feature = Feature(label, label, floors, key, fragment)
        thresholds[label] = [floor for floor in floors
                             if any(re.search(feature.pattern(floor), line, re.I) for line in lines)]
    return {"itemClass": next(line.removeprefix("Item Class: ") for line in lines
                              if line.startswith("Item Class: ")),
            "labels": labels, "matchedFloors": thresholds, "penalties": penalties}
