"""Validation and ordered decisions for a filter plan's loot policy."""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from typing import Any, Literal

from . import economy, loot_policy_styles as styles, mapping_mods, stash_rules, vendor, vendor_targets
from .search_goals import game_data
from .filters import Block, FilterError, FilterItem, RARITIES, block_matches
from .library import MAX_WAYSTONE_TIER, WAYSTONE_TIER_OFFSET

Verdict = Literal["keep", "salvage", "sell", "ignore"]
MAPS_AREA_LEVEL = WAYSTONE_TIER_OFFSET + 1
OFFHANDS = ("Foci", "Shields", "Bucklers", "Quivers")
ARMOUR = ("Body Armours", "Boots", "Gloves", "Helmets")
DEFENCES = {
    "armour": "BaseArmour",
    "evasion": "BaseEvasion",
    "energy_shield": "BaseEnergyShield",
}
CURRENCY = "Stackable Currency"
CRAFTING_MATERIAL_CLASSES = (CURRENCY, "Augment", "Delve Socketable Currency",
                             "Delve Stackable Socketable Currency", "Omen")
UNCUT_GEM_CLASSES = ("Uncut Skill Gems", "Uncut Support Gems", "Uncut Spirit Gems")
QUEST = "Quest Items"
# RePoE's QuestItem class includes skill books and permanent stat rewards.
QUEST_CLASSES = (QUEST, "Instance Local Items")
SPELL_AFFIXES = (
    "spell-levels", "lightning-levels", "fire-levels", "cold-levels", "chaos-levels",
    "physical-levels", "spirit", "local_spirit_+%",
)
ATTACK_SKILL_AFFIXES = ("melee-levels", "projectile-levels")
ATTACK_PHYSICAL_AFFIXES = (
    "local_physical_damage_+%", "weapon-flat-physical",
)
SALVAGE_CLASSES = frozenset(ARMOUR + OFFHANDS).union(
    *(classes for kind, classes in vendor_targets.KINDS if kind.endswith("weapons"))
)
ACTIONS = ("show", "minimal", "hide")
CRAFTING_CURRENCY = (
    "Blacksmith's Whetstone", "Armourer's Scrap", "Exalted Orb",
    "Greater Exalted Orb", "Perfect Exalted Orb", "Vaal Orb",
)
# Quality currency is priced like other currency, but a hide floor only makes it quiet.
QUALITY_CURRENCY = (
    "Blacksmith's Whetstone", "Armourer's Scrap", "Glassblower's Bauble", "Arcanist's Etcher",
    "Gemcutter's Prism",
)
# RePoE's SoulCore class, shown as Augment, holds Runes, Soul Cores, Talismans and Idols.
SOCKETABLE_CLASSES = ("Augment",)
# Mapping categories that price floors and fallbacks never hide or quiet: (item classes, style).
MAPPING_ALWAYS_SHOW = {
    "quest": (QUEST_CLASSES, "quest"),
    "jewels": (("Jewels",), "jewels"),
    "tablets": (("Tablet",), "tablets"),
    "socketables": (SOCKETABLE_CLASSES, "socketables"),
    "uncut_gems": (UNCUT_GEM_CLASSES, "gems"),
}
RELIC_MAX_CELLS = 8
CHANCE_BASES = (
    {"base": "Heavy Belt", "unique": "Headhunter"},
    {"base": "Utility Belt", "unique": "Mageblood"},
    {"base": "Stellar Amulet", "unique": "Astramentis"},
    {"base": "Gold Ring", "unique": "Andvarius"},
)
GEAR_CLASSES = SALVAGE_CLASSES | {"Amulets", "Rings", "Belts", "Jewels"}
SHOW_LEVELS = tuple(level for level in styles.LEVELS if level != "hidden")
SETUP_PROFILE_WAYSTONE_OVERRIDES = False
PRICE_CONFIDENCE = {"min_volume": 1, "min_listings": 10, "history_hours": 48}
UNIQUE_DETOUR = {"value": 1, "unit": "exalted"}
EXTRA_SECTIONS = {"jewels", "unidentified", "gems", "gold", "flasks_and_charms", "chance_bases", "crafting_bases"}
# Item class names as the game spells them. The game refuses to load a filter whose
# Class line names a class that does not exist. "Sanctum Relics" broke a filter this way;
# Sekhema relics are all "Relics", so only that class is named.
RELIC_CLASSES = ("Relics",)
JEWELLERY_CLASSES = ("Amulets", "Rings", "Belts")
BREACH_RINGS = ("Breach Ring", "Refined Breach Ring", "Mnemonic Ring")
JEWELLERY_COUNTS = {"on_the_way": 1, "detour": 2, "wanted": 3}
OFFENSIVE_MODS = (
    "#% increased Cast Speed", "#% increased Critical Hit Chance", "#% increased Critical Hit Chance for Spells",
    "#% increased Critical Damage Bonus", "#% increased Attack Speed",
)
FLAT_ATTACK_MODS = tuple(f"Adds # to # {damage} Damage to Attacks" for damage in ("Physical", "Fire", "Cold", "Lightning"))
DEFAULT_GROUP_LEVELS = {
    "weapons": "detour", "offhand": "detour", "defence": "detour", "rares": "on_the_way",
    "crafting": "on_the_way", "unique": "on_the_way", "gems": "on_the_way", "quest": "on_the_way",
}


def storm_caster_policy(classes: list[str] | None = None) -> dict:
    """Make a reusable profile, recording the build's class choices when supplied."""
    weapons = [name for name in classes or [] if name not in OFFHANDS]
    offhand = [name for name in classes or [] if name in OFFHANDS]
    return {
        "campaign": {
            "weapons": weapons if classes is not None else ["Wands"],
            "offhand": offhand if classes is not None else ["Foci", "Shields"],
            "defence": [
                {"to": "act:2", "allow": ["energy_shield"]},
                {"from": "act:2", "allow": ["energy_shield", "evasion/energy_shield"]},
            ],
            "rares": {"action": "minimal", "to": "maps"},
            "crafting": {"action": "show", "to": "maps"},
        },
    }


def _object(value: Any, path: str, allowed: set[str]) -> dict:
    if not isinstance(value, dict):
        raise FilterError(f"{path} must be an object.")
    for key in value:
        if key not in allowed:
            raise FilterError(f"{path}.{key} is not a policy field.")
    return value


def _list(value: Any, path: str) -> list:
    if not isinstance(value, list):
        raise FilterError(f"{path} must be a list.")
    return value


def _choice(value: Any, path: str, allowed: tuple | set) -> None:
    if not isinstance(value, str) or value not in allowed:
        raise FilterError(f"{path} must be one of {', '.join(sorted(allowed))}.")


def _names(value: Any, path: str) -> list[str]:
    names = _list(value, path)
    for name in names:
        # These names may also appear in a quoted game search.
        if not isinstance(name, str) or not name.strip() or any(c in name for c in '"\n\r'):
            raise FilterError(f"{path} must contain nonempty, single-line names without double quotes.")
    return names


def _integer(value: Any, path: str, low: int, high: int) -> None:
    if type(value) is not int or not low <= value <= high:
        raise FilterError(f"{path} must be an integer from {low} to {high}.")


def _worth(value: Any, path: str) -> None:
    cutoff = _object(value, path, {"value", "unit"})
    amount = cutoff.get("value")
    if type(amount) not in (int, float) or amount < 0 or amount > 1e308 or not math.isfinite(amount):
        raise FilterError(f"{path}.value must be a finite, nonnegative number.")
    _choice(cutoff.get("unit"), f"{path}.unit", economy.UNITS)


def _milestone(value: Any, path: str) -> None:
    if (type(value) is int and value > 0) or (isinstance(value, str) and value.strip()):
        return
    raise FilterError(f"{path} must be a positive area level or a milestone name.")


def _currency(value: Any, path: str) -> None:
    config = _object(value, path, {"ladder", "hide_below", "always_show", "hide", "quality_never_hide", "below_floor"})
    if "quality_never_hide" in config and type(config["quality_never_hide"]) is not bool:
        raise FilterError(f"{path}.quality_never_hide must be true or false.")
    if "below_floor" in config:
        _choice(config["below_floor"], f"{path}.below_floor", BELOW_FLOOR_ACTIONS)
    if "hide_below" in config:
        _worth(config["hide_below"], f"{path}.hide_below")
    amounts = {}
    previous_tier = -1
    for index, value in enumerate(_list(config.get("ladder", []), f"{path}.ladder")):
        row_path = f"{path}.ladder[{index}]"
        row = _object(value, row_path, {"at", "tier"})
        _worth(row.get("at"), f"{row_path}.at")
        _choice(row.get("tier"), f"{row_path}.tier", SHOW_LEVELS)
        unit, amount = row["at"]["unit"], row["at"]["value"]
        rank = SHOW_LEVELS.index(row["tier"])
        if rank <= previous_tier or amount <= amounts.get(unit, -1):
            raise FilterError(f"{row_path} needs increasing worth per currency unit and increasing tiers.")
        amounts[unit], previous_tier = amount, rank
    for key in ("always_show", "hide"):
        if key not in config:
            continue
        list_path = f"{path}.{key}"
        fields = {"bases", "classes", "level"} if key == "always_show" else {"bases", "classes"}
        selection = _object(config[key], list_path, fields)
        _names(selection.get("bases", []), f"{list_path}.bases")
        _names(selection.get("classes", []), f"{list_path}.classes")
        if "level" in selection:
            _choice(selection["level"], f"{list_path}.level", SHOW_LEVELS)


def _campaign(value: Any) -> None:
    path = "policy.campaign"
    campaign = _object(value, path, {
        "currency", "weapons", "offhand", "defence", "rares", "crafting", "levels", "jewellery",
        "gear_rarities", "hide_other_armour",
    })
    for rarity, level in _object(campaign.get("jewellery", {}), f"{path}.jewellery", {"Rare", "Magic"}).items():
        _choice(level, f"{path}.jewellery.{rarity}", SHOW_LEVELS)
    if "currency" in campaign:
        _currency(campaign["currency"], f"{path}.currency")
    for key, level in _object(campaign.get("levels", {}), f"{path}.levels", set(DEFAULT_GROUP_LEVELS)).items():
        _choice(level, f"{path}.levels.{key}", SHOW_LEVELS)
    _names(campaign.get("weapons", []), f"{path}.weapons")
    for rarity in _names(campaign.get("gear_rarities", []), f"{path}.gear_rarities"):
        _choice(rarity, f"{path}.gear_rarities", RARITIES[:-1])
    if "hide_other_armour" in campaign and type(campaign["hide_other_armour"]) is not bool:
        raise FilterError(f"{path}.hide_other_armour must be a boolean.")
    for name in _names(campaign.get("offhand", []), f"{path}.offhand"):
        _choice(name, f"{path}.offhand", OFFHANDS)
    for index, data in enumerate(_list(campaign.get("defence", []), f"{path}.defence")):
        window_path = f"{path}.defence[{index}]"
        window = _object(data, window_path, {"from", "to", "allow"})
        for key in ("from", "to"):
            if key in window:
                _milestone(window[key], f"{window_path}.{key}")
        for name in _names(window.get("allow"), f"{window_path}.allow"):
            parts = name.split("/")
            canonical = "/".join(key for key in DEFENCES if key in parts)
            if not canonical or name != canonical:
                raise FilterError(f"{window_path}.allow has an unknown defence mix {name!r}.")
    for field, endpoints in (("rares", {"from", "to"}), ("crafting", {"from", "to"})):
        if field not in campaign:
            continue
        optional = {"before_action"} if field == "rares" else {"rarities"}
        rule = _object(campaign[field], f"{path}.{field}", {"action", *endpoints, *optional})
        if "before_action" in rule:
            if "from" not in rule:
                raise FilterError(f"{path}.{field}.before_action needs a start milestone.")
            _choice(rule["before_action"], f"{path}.{field}.before_action", ACTIONS)
        _choice(rule.get("action"), f"{path}.{field}.action", ACTIONS)
        for rarity in _names(rule.get("rarities", []), f"{path}.{field}.rarities"):
            _choice(rarity, f"{path}.{field}.rarities", RARITIES[:-1])
        for endpoint in endpoints & rule.keys():
            _milestone(rule[endpoint], f"{path}.{field}.{endpoint}")


MAPPING_COLLECTABLES = ("breach", "jewels", "crafting", "reroll", "atlas", "relics", "high_tier")


MAPPING_FIELDS = {
    "waystones", "tablets", "fragments", "uniques", "currency", "magic_tiers",
    "exceptional", "magic_classes", "keep_search", "rares_by_class", "collectables", "spell_levels",
    "magic_level", "rare_tiers", "rare_level", "always_show",
}
# What happens in maps to Normal, Magic and Rare gear that no other rule picked out. It is one
# setting for every band, so bands cannot override it.
OTHER_GEAR_ACTIONS = ("hide", "quiet")
# What happens to currency with a live price below currency.hide_below. Explicit always_show
# entries with a level, the mapping always_show categories and the one-Divine top rule still apply.
BELOW_FLOOR_ACTIONS = ("hide", "quiet")


def _mapping_settings(data: dict, path: str) -> None:
    for key, enabled in _object(data.get("collectables", {}), f"{path}.collectables", set(MAPPING_COLLECTABLES)).items():
        if type(enabled) is not bool:
            raise FilterError(f"{path}.collectables.{key} must be true or false.")
    for key, enabled in _object(data.get("always_show", {}), f"{path}.always_show", set(MAPPING_ALWAYS_SHOW)).items():
        if type(enabled) is not bool:
            raise FilterError(f"{path}.always_show.{key} must be true or false.")
    if "spell_levels" in data:
        _integer(data["spell_levels"], f"{path}.spell_levels", 0, 10)
    if "waystones" in data:
        floor = _object(data["waystones"], f"{path}.waystones", {"min_tier", "relative_to_current"})
        if len(floor) != 1:
            raise FilterError(f"{path}.waystones needs exactly one of min_tier or relative_to_current.")
        if "min_tier" in floor:
            _integer(floor["min_tier"], f"{path}.waystones.min_tier", 1, MAX_WAYSTONE_TIER)
        else:
            limit = MAX_WAYSTONE_TIER - 1
            _integer(floor["relative_to_current"], f"{path}.waystones.relative_to_current", -limit, limit)
    if "tablets" in data:
        tablets = _object(data["tablets"], f"{path}.tablets", {"rarities"})
        for rarity in _list(tablets.get("rarities"), f"{path}.tablets.rarities"):
            _choice(rarity, f"{path}.tablets.rarities", RARITIES)
    if "currency" in data:
        _currency(data["currency"], f"{path}.currency")
    for field in ("fragments", "uniques"):
        if field in data:
            key = "detour_at" if field == "uniques" else "hide_below"
            worth = _object(data[field], f"{path}.{field}", {key})
            _worth(worth.get(key), f"{path}.{field}.{key}")
    for field in ("magic_tiers", "rare_tiers"):
        for tier in _list(data.get(field, []), f"{path}.{field}"):
            _integer(tier, f"{path}.{field}", 1, 5)
    for field in ("magic_level", "rare_level"):
        if field in data:
            _choice(data[field], f"{path}.{field}", SHOW_LEVELS)
    if "rares_by_class" in data:
        for name, level in _object(data["rares_by_class"], f"{path}.rares_by_class", set(GEAR_CLASSES)).items():
            _choice(level, f"{path}.rares_by_class.{name}", SHOW_LEVELS)
    if "magic_classes" in data:
        _names(data["magic_classes"], f"{path}.magic_classes")
    if "exceptional" in data and type(data["exceptional"]) is not bool:
        raise FilterError(f"{path}.exceptional must be true or false.")
    if "keep_search" in data:
        keep = _object(data["keep_search"], f"{path}.keep_search", {"entries", "floors", "exact_floors"})
        if "exact_floors" in keep and type(keep["exact_floors"]) is not bool:
            raise FilterError(f"{path}.keep_search.exact_floors must be true or false.")
        entries = {entry.id: entry for entry in mapping_mods.entries(enabled_only=False)}
        for entry, enabled in _object(keep.get("entries", {}), f"{path}.keep_search.entries", set(entries)).items():
            if type(enabled) is not bool:
                raise FilterError(f"{path}.keep_search.entries.{entry} must be true or false.")
        floor_ids = {key for key, entry in entries.items() if entry.waystone}
        for key, value in _object(keep.get("floors", {}), f"{path}.keep_search.floors", floor_ids).items():
            _integer(value, f"{path}.keep_search.floors.{key}", 1, mapping_mods.PROPERTY_LIMIT - 1)


def _mapping(value: Any) -> None:
    path = "policy.mapping"
    mapping = _object(value, path, MAPPING_FIELDS | {"bands", "other_gear"})
    _mapping_settings(mapping, path)
    if "other_gear" in mapping:
        _choice(mapping["other_gear"], f"{path}.other_gear", OTHER_GEAR_ACTIONS)
    previous_end = 1
    for index, value in enumerate(_list(mapping.get("bands", []), f"{path}.bands")):
        band_path = f"{path}.bands[{index}]"
        band = _object(value, band_path, {"from", "to", "overrides"})
        start, end = band.get("from"), band.get("to", MAX_WAYSTONE_TIER + 1)
        _integer(start, f"{band_path}.from", 1, MAX_WAYSTONE_TIER)
        _integer(end, f"{band_path}.to", 2, MAX_WAYSTONE_TIER + 1)
        if start < previous_end or start >= end:
            raise FilterError(f"{band_path} must follow earlier bands without overlap and end after it starts.")
        previous_end = end
        overrides = band.get("overrides")
        if isinstance(overrides, dict) and "keep_search" in overrides:
            raise FilterError(f"{band_path}.overrides.keep_search belongs in shared mapping settings.")
        _mapping_settings(_object(overrides, f"{band_path}.overrides", MAPPING_FIELDS - {"keep_search"}),
                          f"{band_path}.overrides")


# The worth ladder follows NeverSink's economy tiers E, D, C, B and A, in Exalted Orbs. NeverSink
# and FilterBlade publish per-item tier lists, not price cutoffs, so these cutoffs separate
# FilterBlade's Path of Exile 2 currency, Omen, emotion, essence, catalyst and fragment tiers by
# their prices (Runes of Aldur, filter 0.10.4a.2026.335, 1 Divine Orb = 488 Exalted Orbs).
# NeverSink's S tier starts near 0.8 Divine Orb; here a Divine Orb's worth is top.
NEVERSINK_LADDER = ((0, "on_the_way"), (0.2, "notable"), (1.5, "detour"), (6, "valuable"), (40, "wanted"))
# The hide floor in Exalted Orbs by Waystone Tier band: T1-4 entering the atlas (the campaign
# floor), T5-10 ramping up, T11-14 early endgame, then T15 and T16 on their own because most
# endgame drops come from them.
BAND_FLOORS = (((5, 11), 0.05), ((11, 15), 1), ((15, 16), 2), ((16, None), 3))


def worth_ladder() -> dict:
    """The shipped currency setting: NeverSink's value levels with no hide floor."""
    return {"ladder": [{"at": {"value": value, "unit": "exalted"}, "tier": level} for value, level in NEVERSINK_LADDER],
            "hide_below": {"value": 0, "unit": "exalted"}}


def _bands() -> list[dict]:
    """The shipped bands, which only raise the hide floor and keep the worth ladder."""
    return [{"from": start, **({"to": end} if end else {}),
             "overrides": {"currency": {"hide_below": {"value": floor, "unit": "exalted"}}}}
            for (start, end), floor in BAND_FLOORS]


def default_shared_policy() -> dict:
    """The shared defaults used until the account saves its own settings."""
    return {
        "confidence": dict(PRICE_CONFIDENCE),
        "price_refresh": {"margin_percent": 10, "repeat_prompt_items": 10},
        "campaign": {"currency": worth_ladder(),
                     "jewellery": {"Rare": "detour", "Magic": "on_the_way"}},
        "mapping": {"waystones": {"relative_to_current": -1}, "other_gear": "hide",
                    "always_show": dict.fromkeys(MAPPING_ALWAYS_SHOW, True),
                    "tablets": {"rarities": ["Magic", "Rare"]}, "rares_by_class": {},
                    "uniques": {"detour_at": dict(UNIQUE_DETOUR)}, "bands": _bands()},
        "relics": {"rarities": list(RARITIES), "levels": {}, "hide_non_unique_sizes": [3]},
        "jewels": {"levels": {"Magic": "on_the_way", "Rare": "detour"}},
        # Unidentified high tier magic items are worth more than rare ones: a magic item has
        # fewer mods, so a high tier roll is easier to use or sell.
        "unidentified": {"rules": [
            {"item_tier": 5, "tier": "wanted", "rarities": ["Magic"]},
            {"item_tier": 4, "tier": "detour", "rarities": ["Magic"]},
            {"item_tier": 5, "tier": "on_the_way", "rarities": ["Rare"]},
        ]},
        "gems": {"min_gem_level": 19, "lineage_wanted_at": {"value": 0.25, "unit": "divine"}},
        "gold": {"large_stack": 500, "quiet_from": "waystone:11"},
        "flasks_and_charms": {"quality": 15, "hide_from": "waystone:6"},
        "crafting_bases": {
            "min_item_level": 82,
            "armour_implicits": ["movement speed", "spirit", "regenerate", "resistance", "maximum life",
                                 "attack speed", "cast speed", "critical", "level of"],
        },
        "reroll_bases": [{"class": "Boots", "target_mod": "MovementVelocity", "bands": [
            {"min_item_level": 65, "level": "on_the_way", "rare_level": "detour"},
            {"from": "waystone:16", "min_item_level": 82, "level": "detour", "rare_level": "wanted",
             "hide_lower_item_levels": True},
        ]}],
        "chance_bases": {
            "always_include": [dict(entry) for entry in CHANCE_BASES],
            "detour_at": {"value": 1, "unit": "divine"},
            "on_the_way_at": {"value": 0.25, "unit": "divine"},
        },
        "jewellery": {
            "bases": {name: "on_the_way" for name in BREACH_RINGS},
            "wanted_mods": [
                *({"class": "Amulets", "text": f"+# to Level of all {skills} Skills", "min_tier": 1,
                   "chase": True, "archetype": archetype}
                  for archetype, skills in (("caster", "Spell"), ("caster", "* Spell"), ("minion", "Minion"),
                                            ("attack", "Melee"), ("attack", "Projectile"))),
                {"class": "Amulets", "text": "+# to Spirit", "min_tier": 1, "archetype": "defence"},
                {"class": "Amulets", "text": "Cast on *", "min_tier": 1, "archetype": "caster"},
                {"class": "Amulets", "text": "Trigger *", "min_tier": 1, "archetype": "caster"},
                {"class": "Rings", "text": "+# to Level of all Spell Skills", "min_tier": 1,
                 "chase": True, "source": "breach", "archetype": "caster"},
                {"class": "Rings", "text": "+# to Level of all Minion Skills", "min_tier": 1,
                 "chase": True, "source": "breach", "archetype": "minion"},
                *({"class": "Rings", "text": text, "min_tier": 2, "source": "breach", "archetype": "caster"}
                  for text in ("#% of Damage is taken from Mana before Life",
                               "#% increased effect of Arcane Surge on you")),
                {"class": "Belts", "text": "+# to maximum Life", "min_tier": 1, "archetype": "defence"},
                {"class": "Rings", "text": "+# to maximum Mana", "min_tier": 1, "archetype": "defence"},
                *({"class": item_class, "text": text, "include_second_above": 80,
                   "archetype": "attack" if "Attack" in text else "caster"}
                  for item_class in JEWELLERY_CLASSES for text in (*OFFENSIVE_MODS, *FLAT_ATTACK_MODS)),
            ],
            "counts": dict(JEWELLERY_COUNTS),
        },
    }


def _relics(value: Any) -> None:
    path = "policy.relics"
    relics = _object(value, path, {"rarities", "unique_detour_at", "levels", "hide_non_unique_sizes"})
    for cells in _list(relics.get("hide_non_unique_sizes", []), f"{path}.hide_non_unique_sizes"):
        _integer(cells, f"{path}.hide_non_unique_sizes", 1, RELIC_MAX_CELLS)
    for rarity in _list(relics.get("rarities", []), f"{path}.rarities"):
        _choice(rarity, f"{path}.rarities", RARITIES)
    if "unique_detour_at" in relics:
        _worth(relics["unique_detour_at"], f"{path}.unique_detour_at")
    for rarity, level in _object(relics.get("levels", {}), f"{path}.levels", set(RARITIES)).items():
        _choice(level, f"{path}.levels.{rarity}", SHOW_LEVELS)


def _jewellery(value: Any) -> None:
    path = "policy.jewellery"
    jewellery = _object(value, path, {"bases", "wanted_mods", "counts"})
    counts = {**JEWELLERY_COUNTS,
              **_object(jewellery.get("counts", {}), f"{path}.counts", set(JEWELLERY_COUNTS))}
    for level, count in counts.items():
        _integer(count, f"{path}.counts.{level}", 1, 6)
    if not counts["on_the_way"] < counts["detour"] < counts["wanted"]:
        raise FilterError(f"{path}.counts must increase from on_the_way through wanted.")
    bases = jewellery.get("bases", {})
    if not isinstance(bases, dict):
        raise FilterError(f"{path}.bases must map base names to levels.")
    _names(list(bases), f"{path}.bases")
    for base, level in bases.items():
        _choice(level, f"{path}.bases.{base}", SHOW_LEVELS)
    for index, value in enumerate(_list(jewellery.get("wanted_mods", []), f"{path}.wanted_mods")):
        entry = f"{path}.wanted_mods[{index}]"
        mod = _object(value, entry, {"class", "text", "min_tier", "chase", "source", "include_second_above", "archetype"})
        _names([mod.get("class")], f"{entry}.class")
        _names([mod.get("text")], f"{entry}.text")
        _integer(mod.get("min_tier", 1), f"{entry}.min_tier", 1, 20)
        if "chase" in mod and type(mod["chase"]) is not bool:
            raise FilterError(f"{entry}.chase must be true or false.")
        if "include_second_above" in mod:
            _integer(mod["include_second_above"], f"{entry}.include_second_above", 1, 100)
        _choice(mod.get("source", "ordinary"), f"{entry}.source", ("ordinary", "breach"))
        if "archetype" in mod:
            _choice(mod["archetype"], f"{entry}.archetype", ("caster", "attack", "minion", "defence"))


def _validate_extras(policy: dict) -> None:
    if "crafting_bases" in policy:
        config = _object(policy["crafting_bases"], "policy.crafting_bases",
                         {"min_item_level", "add", "remove", "armour_implicits", "from", "to"})
        if "min_item_level" in config:
            _integer(config["min_item_level"], "policy.crafting_bases.min_item_level", 1, 100)
        for endpoint in ("from", "to"):
            if endpoint in config:
                _milestone(config[endpoint], f"policy.crafting_bases.{endpoint}")
        for field in ("add", "remove", "armour_implicits"):
            if field in config:
                _names(config[field], f"policy.crafting_bases.{field}")
    if "reroll_bases" in policy:
        for i, item in enumerate(_list(policy["reroll_bases"], "policy.reroll_bases")):
            path = f"policy.reroll_bases[{i}]"
            row = _object(item, path, {"class", "target_mod", "bands"})
            _names([row.get("class"), row.get("target_mod")], path)
            bands = _list(row.get("bands"), f"{path}.bands")
            if not bands:
                raise FilterError(f"{path}.bands needs a band.")
            for j, band in enumerate(bands):
                bp = f"{path}.bands[{j}]"
                config = _object(band, bp, {"from", "to", "min_item_level", "level", "rare_level", "hide_lower_item_levels"})
                _integer(config.get("min_item_level"), f"{bp}.min_item_level", 1, 100)
                if "from" in config or j:
                    _milestone(config.get("from"), f"{bp}.from")
                if "to" in config:
                    _milestone(config["to"], f"{bp}.to")
                for field in ("level", "rare_level"):
                    if field in config:
                        _choice(config[field], f"{bp}.{field}", SHOW_LEVELS)
                if "hide_lower_item_levels" in config and type(config["hide_lower_item_levels"]) is not bool:
                    raise FilterError(f"{bp}.hide_lower_item_levels must be true or false.")
    if "chance_bases" in policy:
        config = _object(policy["chance_bases"], "policy.chance_bases", {"always_include", "detour_at", "on_the_way_at"})
        if "always_include" in config:
            path = "policy.chance_bases.always_include"
            pairs = _list(config["always_include"], path)
            for index, value in enumerate(pairs):
                entry = _object(value, f"{path}[{index}]", {"base", "unique", "note"})
                _names([entry.get("base"), entry.get("unique")], f"{path}[{index}]")
                if "note" in entry and (not isinstance(entry["note"], str) or any(c in entry["note"] for c in "\r\n")):
                    raise FilterError(f"{path}[{index}].note must be single-line text.")
            if len({entry["base"].casefold() for entry in pairs}) != len(pairs):
                raise FilterError(f"{path} lists a base more than once.")
        for field in ("detour_at", "on_the_way_at"):
            if field in config:
                _worth(config[field], f"policy.chance_bases.{field}")
    if "jewels" in policy:
        section = _object(policy["jewels"], "policy.jewels", {"levels"})
        for group, level in _object(section.get("levels", {}), "policy.jewels.levels", {"Magic", "Rare"}).items():
            _choice(level, f"policy.jewels.levels.{group}", SHOW_LEVELS)
    if "unidentified" in policy:
        section = _object(policy["unidentified"], "policy.unidentified", {"rules"})
        for index, node in enumerate(_list(section.get("rules", []), "policy.unidentified.rules")):
            path = f"policy.unidentified.rules[{index}]"
            row = _object(node, path, {"item_tier", "tier", "classes", "rarities"})
            _integer(row.get("item_tier"), f"{path}.item_tier", 1, 5)
            _choice(row.get("tier"), f"{path}.tier", SHOW_LEVELS)
            _names(row.get("classes", []), f"{path}.classes")
            for rarity in _list(row.get("rarities", []), f"{path}.rarities"):
                _choice(rarity, f"{path}.rarities", ("Magic", "Rare"))
    for key, allowed, number, maximum, milestone in (
        ("gems", {"min_gem_level", "lineage_wanted_at"}, "min_gem_level", 100, None),
        ("gold", {"large_stack", "quiet_from", "hide_small_from"}, "large_stack", 1000000, "quiet_from"),
        ("flasks_and_charms", {"quality", "hide_from", "bases"}, "quality", 100, "hide_from"),
    ):
        if key not in policy:
            continue
        section = _object(policy[key], f"policy.{key}", allowed)
        if number in section:
            _integer(section[number], f"policy.{key}.{number}", 1, maximum)
        if milestone in section:
            _milestone(section[milestone], f"policy.{key}.{milestone}")
        if "hide_small_from" in section:
            _milestone(section["hide_small_from"], f"policy.{key}.hide_small_from")
        if "lineage_wanted_at" in section:
            _worth(section["lineage_wanted_at"], "policy.gems.lineage_wanted_at")
        if "bases" in section:
            _names(section["bases"], "policy.flasks_and_charms.bases")


def chance_includes(config: dict) -> dict[str, dict]:
    """The curated Orb of Chance bases by base name."""
    return {entry["base"]: entry for entry in config.get("always_include", [])}


# Before the list form, saved settings merged a base-to-Unique object over these defaults.
LEGACY_CHANCE_BASES = {"Heavy Belt": "Headhunter", "Utility Belt": "Mageblood"}


def _legacy_ladder(steps) -> dict:
    hide, highlight = steps[0], steps[1]
    return {"ladder": [{"at": {"value": hide, "unit": "exalted"}, "tier": "on_the_way"},
                       {"at": {"value": highlight, "unit": "exalted"}, "tier": "detour"}],
            "hide_below": {"value": hide, "unit": "exalted"}}


# The two-step worth ladders shipped before the value levels, as (hide floor, detour) in Exalted Orbs.
LEGACY_CAMPAIGN_CURRENCY = _legacy_ladder((0, 0.05))
LEGACY_BAND_WORTH = {(5, 11): (0.05, 0.15), (11, 15): (1, 2), (15, 16): (2, 3), (16, None): (3, 5)}


def _migrate_ladders(policy: dict) -> None:
    """Replace saved copies of the old two-step default ladders with the current defaults.

    Saving settings stores the whole document, so an account that never changed its currency
    floors holds the old defaults. Settings that differ from them are left alone.
    """
    campaign = policy.get("campaign")
    if isinstance(campaign, dict) and campaign.get("currency") == LEGACY_CAMPAIGN_CURRENCY:
        campaign["currency"] = worth_ladder()
    mapping = policy.get("mapping")
    legacy = [{"from": start, **({"to": end} if end else {}), "overrides": {"currency": _legacy_ladder(steps)}}
              for (start, end), steps in LEGACY_BAND_WORTH.items()]
    if isinstance(mapping, dict) and mapping.get("bands") == legacy:
        mapping["bands"] = _bands()


def migrate_settings(policy: Any) -> Any:
    """Bring older saved settings to the current form, in memory.

    A base-to-Unique always_include object becomes the list form, and saved copies of the old
    two-step default worth ladders become the current default ladders.
    """
    if isinstance(policy, dict):
        _migrate_ladders(policy)
    section = policy.get("chance_bases") if isinstance(policy, dict) else None
    pairs = section.get("always_include") if isinstance(section, dict) else None
    if isinstance(pairs, dict):
        # Base names match case-insensitively. An earlier spelling of the same base keeps its place.
        merged: dict[str, dict] = {}
        for base, unique in (*LEGACY_CHANCE_BASES.items(), *pairs.items()):
            entry = merged.setdefault(base.casefold(), {"base": base})
            entry["unique"] = unique
        section["always_include"] = list(merged.values())
    return policy


def _wanted(value: Any) -> None:
    for index, data in enumerate(_list(value, "policy.wanted")):
        path = f"policy.wanted[{index}]"
        entry = _object(data, path, {"base", "class", "unique", "currency", "rarity", "min_item_level", "from", "to", "note"})
        selectors = [key for key in ("base", "class", "unique", "currency") if key in entry]
        if len(selectors) != 1:
            raise FilterError(f"{path} needs one base, class, unique or currency selector.")
        selector = selectors[0]
        _names([entry[selector]], f"{path}.{selector}")
        if "rarity" in entry:
            _choice(entry["rarity"], f"{path}.rarity", ("Unique",) if selector == "unique" else RARITIES)
        for endpoint in ("from", "to"):
            if endpoint in entry:
                _milestone(entry[endpoint], f"{path}.{endpoint}")
        if "min_item_level" in entry:
            _integer(entry["min_item_level"], f"{path}.min_item_level", 1, 100)
        if "note" in entry and (not isinstance(entry["note"], str) or any(c in entry["note"] for c in "\r\n")):
            raise FilterError(f"{path}.note must be single-line text.")


def validate_shared_policy(policy: Any) -> None:
    shared = _object(policy, "shared policy", {"campaign", "mapping", "confidence", "relics", "wanted", "jewellery", "reroll_bases", "price_refresh"} | EXTRA_SECTIONS)
    if "campaign" in shared:
        _campaign(_object(shared["campaign"], "shared policy.campaign", {"currency", "levels", "jewellery"}))
    if "mapping" in shared:
        _mapping(shared["mapping"])
    if "confidence" in shared:
        confidence = _object(shared["confidence"], "shared policy.confidence", set(PRICE_CONFIDENCE))
        for key, upper in (("min_volume", 10**9), ("min_listings", 10**9), ("history_hours", 720)):
            if key in confidence:
                _integer(confidence[key], f"shared policy.confidence.{key}", int(key == "history_hours"), upper)
    if "relics" in shared:
        _relics(shared["relics"])
    if "wanted" in shared:
        _wanted(shared["wanted"])
    if "jewellery" in shared:
        _jewellery(shared["jewellery"])
    if "price_refresh" in shared:
        refresh = _object(shared["price_refresh"], "shared policy.price_refresh",
                          {"margin_percent", "repeat_prompt_items"})
        if "margin_percent" in refresh:
            margin = refresh["margin_percent"]
            if type(margin) not in (int, float) or not 0 <= margin <= 100:
                raise FilterError("shared policy.price_refresh.margin_percent must be a number from 0 to 100.")
        if "repeat_prompt_items" in refresh:
            _integer(refresh["repeat_prompt_items"], "shared policy.price_refresh.repeat_prompt_items", 1, 10000)
    _validate_extras(shared)
    from .loot_policy_schema import validate_document

    validate_document("shared", shared)


def _overlay(defaults: dict, overrides: dict) -> dict:
    merged = {**defaults, **overrides}
    if "currency" in defaults and "currency" in overrides:
        merged["currency"] = {**defaults["currency"], **overrides["currency"]}
    for key in ("collectables", "always_show"):
        if key in defaults and key in overrides:
            merged[key] = {**defaults[key], **overrides[key]}
    if "keep_search" in defaults and "keep_search" in overrides:
        merged["keep_search"] = {
            **defaults["keep_search"], **overrides["keep_search"],
            **{field: {**defaults["keep_search"].get(field, {}), **overrides["keep_search"].get(field, {})}
               for field in ("entries", "floors")},
        }
    return merged


def merge_shared(defaults: dict, patch: dict) -> dict:
    """Merge named settings. An explicit list replaces the previous list."""
    values = dict(defaults)
    for key, value in patch.items():
        if key != "waystones" and isinstance(value, dict) and isinstance(values.get(key), dict):
            values[key] = merge_shared(values[key], value)
        else:
            values[key] = value
    return values


def effective_policy(profile: dict, shared: dict) -> dict:
    """Apply shared defaults and bands, then explicitly named profile overrides."""
    validate_policy(profile)
    validate_shared_policy(shared)
    overrides = profile.get("overrides", {})
    profile = {**overrides, "wanted": profile.get("wanted", []),
               **({"campaign": _overlay(overrides.get("campaign", {}), profile["campaign"])}
                  if "campaign" in profile else {})}
    effective = {
        "wanted": [*profile.get("wanted", []), *shared.get("wanted", [])],
        "confidence": {**PRICE_CONFIDENCE, **shared.get("confidence", {}), **profile.get("confidence", {})},
        "relics": {**shared.get("relics", {}), **profile.get("relics", {})},
        "jewellery": {
            "bases": {**shared.get("jewellery", {}).get("bases", {}), **profile.get("jewellery", {}).get("bases", {})},
            "wanted_mods": [*profile.get("jewellery", {}).get("wanted_mods", []),
                            *shared.get("jewellery", {}).get("wanted_mods", [])],
            "counts": {**JEWELLERY_COUNTS, **shared.get("jewellery", {}).get("counts", {}),
                       **profile.get("jewellery", {}).get("counts", {})},
        },
    }
    for key in EXTRA_SECTIONS:
        effective[key] = {**shared.get(key, {}), **profile.get(key, {})}
    if "crafting_bases" in effective:
        for key in ("add", "remove", "armour_implicits"):
            extra = [*shared.get("crafting_bases", {}).get(key, []), *profile.get("crafting_bases", {}).get(key, [])]
            if extra:
                effective["crafting_bases"][key] = list(dict.fromkeys(extra))
    effective["reroll_bases"] = profile.get("reroll_bases", shared.get("reroll_bases", []))
    if "campaign" in profile:
        effective["campaign"] = _overlay(shared.get("campaign", {}), profile["campaign"])
    if "mapping" in profile or "mapping" in shared:
        account, local = shared.get("mapping", {}), profile.get("mapping", {})
        account_defaults = _overlay(
            shared.get("campaign", {}),
            {key: value for key, value in account.items() if key != "bands"},
        )
        local_defaults = {key: value for key, value in local.items() if key != "bands"}
        defaults = _overlay(account_defaults, local_defaults)
        bands = []
        for tier in range(1, MAX_WAYSTONE_TIER + 1):
            settings = account_defaults
            for section, overrides in ((account, {}), (local, local_defaults)):
                settings = _overlay(settings, overrides)
                for band in section.get("bands", []):
                    if band["from"] <= tier < band.get("to", MAX_WAYSTONE_TIER + 1):
                        settings = _overlay(settings, band["overrides"])
                        break
            changes = {key: value for key, value in settings.items() if defaults.get(key) != value}
            if not changes:
                continue
            if bands and bands[-1]["to"] == tier and bands[-1]["overrides"] == changes:
                bands[-1]["to"] += 1
            else:
                bands.append({"from": tier, "to": tier + 1, "overrides": changes})
        effective["mapping"] = {**defaults, "bands": bands}
    return effective


def validate_policy(policy: Any) -> None:
    policy = _object(policy, "policy", {"campaign", "overrides", "wanted"})
    overrides = policy.get("overrides", {})
    mapping = overrides.get("mapping") if isinstance(overrides, dict) else None
    if isinstance(mapping, dict) and "keep_search" in mapping:
        raise FilterError("policy.overrides.mapping.keep_search belongs in shared mapping settings.")
    if not SETUP_PROFILE_WAYSTONE_OVERRIDES and isinstance(mapping, dict):
        sections = [mapping, *(band.get("overrides", {}) for band in mapping.get("bands", []))]
        if any({"waystones", "tablets"} & section.keys() for section in sections):
            raise FilterError("Waystone and Tablet overrides are disabled. Use shared mapping settings.")
    validate_shared_policy(overrides)
    if "price_refresh" in overrides:
        raise FilterError("price_refresh belongs in shared settings.")
    if "wanted" in overrides:
        raise FilterError("Put wanted entries directly in the profile.")
    if "campaign" not in policy and "mapping" not in overrides:
        raise FilterError("policy needs a campaign or overrides.mapping section.")
    if "campaign" in policy:
        _campaign(_object(policy["campaign"], "policy.campaign", {
            "weapons", "offhand", "defence", "rares", "crafting", "gear_rarities", "hide_other_armour",
        }))
    if "wanted" in policy:
        _wanted(policy["wanted"])
    from .loot_policy_schema import validate_document

    validate_document("policy", policy)


def display_label(name: str) -> str:
    """Human labels for generated rule reasons."""
    name = name.removeprefix("poe2-agent rule: ").removeprefix("policy-")
    for prefix, label in (("currency", "Currency"), ("reroll", "Reroll base"), ("top", "Top"),
                          ("mapping", "Mapping"), ("crafting", "Crafting base"), ("chance", "Chance base"),
                          ("unique", "Unique"), ("jewellery", "Jewellery"), ("unidentified", "Unidentified gear"),
                          ("flasks", "Flasks and Charms"), ("campaign-flask", "Flasks and Charms"),
                          ("all-gems", "Gems"), ("uncut-gems", "Uncut gems"), ("lineage", "Lineage gems"),
                          ("jewels", "Jewels"), ("relics", "Relics"), ("gold", "Gold"), ("quest", "Quest items"),
                          ("always", "Always shown in maps")):
        if name.startswith(prefix):
            return label
    return re.sub(r"[-_]", " ", re.sub(r"[-_]\d+.*$", "", name)).capitalize()


def exact(names) -> dict:
    return {"op": "==", "values": list(names)}


def make_rule(name: str, match: dict, start: int, end: int | None, *, action: str = "show",
              verdict: Verdict = "keep", category: str = "currency", level: str = "on_the_way",
              rarity: str = "Normal", kind: str = "policy", **fields: Any) -> dict:
    tier = "hidden" if action == "hide" else "quiet" if action == "minimal" else level
    # The compiler restyles a priced currency rule by the type of each base it selects.
    return {
        "name": f"policy-{name}", "generated": True, "tier": tier, "kind": kind,
        "verdict": "ignore" if action == "hide" else verdict,
        "action": action, "match": match, "from": start, "to": end, "category": category, "rarity": rarity,
        "style": styles.filter_style(category, tier, rarity), **fields,
    }


def rule_style(rule: dict, item_class: str | None, base_type: str, economy_category: str | None = None) -> dict:
    """The style a rule gives one base. A priced currency rule takes the colours of the base's type."""
    if rule.get("generated") and rule.get("price") and rule.get("category") == "currency" and rule.get("action") != "hide":
        category = styles.item_category(item_class, base_type, economy_category)
        if category != "currency":
            return styles.filter_style(category, rule["tier"], rule.get("rarity", "Normal"))
    return rule["style"]


def _price(worth: dict, bound: str) -> dict:
    return {bound: worth["value"], "unit": worth["unit"]}


def top_worth_rules(start: int, end: int | None) -> list[dict]:
    top = []
    for category, match in (
        ("relics", {"Class": exact(RELIC_CLASSES)}),
        ("gems", {"Class": ["Gem"]}),
        ("waystones", {"Class": exact(["Waystones"])}),
        ("tablets", {"Class": ["Tablet"]}),
        ("fragments", {"Class": ["Fragment", "Logbook"]}),
        ("jewels", {"Class": ["Jewel"]}),
        ("flasks_and_charms", {"Class": ["Flask", "Charm"]}),
        ("currency", {}),
    ):
        for rarity in RARITIES[:-1]:
            top.append(make_rule(f"top-{category}-{rarity.lower()}-{start}", {**match, "Rarity": rarity}, start, end,
                                 category=category, level="top", rarity=rarity, price={"min": 1, "unit": "divine"}))

    return top


def append_window_rule(slots: dict, key: tuple, rule: dict) -> None:
    """Extend identical adjacent rules within a stable position in the decision order."""
    series = slots.setdefault(key, [])
    if series and series[-1]["to"] == rule["from"] and all(
        series[-1].get(field) == value for field, value in rule.items() if field not in {"name", "from", "to"}
    ) and series[-1].keys() == rule.keys():
        series[-1]["to"] = rule["to"]
    else:
        series.append(rule)


def floored_ladder(ladder: list[dict], floor: dict | None) -> list[dict]:
    """The worth ladder above a hide floor.

    The highest step at or below the floor starts at the floor and lower steps in the same unit
    drop out, so a drop under the floor never reaches a ladder level. With the shipped ladder a
    Waystone Tier 15 floor of 2 Exalted Orbs makes 2 to 6 Exalted Orbs `detour`.
    """
    if not floor or not floor["value"]:
        return ladder
    covered = [index for index, row in enumerate(ladder)
               if row["at"]["unit"] == floor["unit"] and row["at"]["value"] <= floor["value"]]
    start = covered[-1] if covered else None
    return [{**row, "at": dict(floor)} if index == start else row
            for index, row in enumerate(ladder) if index == start or index not in covered]


def currency_rules(currency: dict, start: int, end: int | None, stackable_bases: list[str],
                   slots: dict, fragments_have_floor: bool) -> None:
    def add(priority: tuple, label: str, match: dict, *, stop=end, **fields: Any) -> None:
        kind = ("currency_hide" if label in ("hide-bases", "hide-classes", "hide-quality-bases") else
                "currency_protected" if label.startswith("protected-") else "currency")
        append_window_rule(slots, (*priority, label),
                           make_rule(f"currency-{label}-{start}", match, start, stop, kind=kind, **fields))

    floor = currency.get("hide_below")
    ladder = floored_ladder(currency.get("ladder", []), floor)

    def rank(row: dict) -> int:
        # Steps are named and ordered by level, so windows whose floors drop different steps
        # still merge when the remaining steps agree.
        return SHOW_LEVELS.index(row["tier"])
    quality = currency.get("quality_never_hide", True)
    always = currency.get("always_show", {"bases": list(CRAFTING_CURRENCY)})
    # The campaign never hides crafting materials by an explicit hide list.
    protected = {"Class": {"op": "!=", "values": list(CRAFTING_MATERIAL_CLASSES)}} if start == 1 else {}
    below = None
    if floor is not None and floor["value"] > 0:
        below = {**_price(floor, "max"), "live_only": True}
        if fragments_have_floor:
            below["exclude_categories"] = ["Fragments"]
    # Path of Exile 2 has no Minimal blocks, so a quiet drop still takes a label on the ground.
    # The campaign keeps its crafting materials, so floors only hide drops in maps.
    hide_below = (below is not None and start >= MAPS_AREA_LEVEL
                  and currency.get("below_floor", "hide") == "hide")
    if quality:
        # Quality currency is decided by its own rules ahead of every class rule: a base pinned by
        # always_show with a level, an explicit base hide, then the worth ladder, then quiet.
        # Filters match names without regard to case, so settings are compared the same way.
        canonical = {name.casefold(): name for name in QUALITY_CURRENCY}
        pinned = sorted({canonical[name.casefold()] for name in always.get("bases", []) if name.casefold() in canonical})
        if pinned and "level" in always:
            add((-3, 0), "protected-quality-pinned", {"BaseType": exact(pinned), "Rarity": "<= Rare"},
                level=always["level"])
        always = {**always, "bases": [name for name in always.get("bases", []) if name.casefold() not in canonical]}
        hidden = sorted({canonical[name.casefold()] for name in currency.get("hide", {}).get("bases", [])
                         if name.casefold() in canonical})
        if hidden:
            add((-2, 0), "hide-quality-bases", {**protected, "BaseType": exact(hidden), "Rarity": "<= Rare"},
                action="hide")
        for step, row in reversed(list(enumerate(ladder))):
            add((-1, -rank(row) - 1), f"protected-quality-{row['tier']}", {"Rarity": "<= Rare"}, level=row["tier"],
                price={**_price(row["at"], "min"), "only_bases": list(QUALITY_CURRENCY)})
        if hide_below:
            add((-1, 0), "protected-quality-below", {"Rarity": "<= Rare"}, action="hide",
                price={**below, "only_bases": list(QUALITY_CURRENCY)})
        add((-1, 1), "protected-quality", {"BaseType": exact(QUALITY_CURRENCY), "Rarity": "<= Rare"}, level="quiet")
    for group, (field, keyword) in enumerate((("bases", "BaseType"), ("classes", "Class"))):
        if names := always.get(field):
            match = {keyword: exact(names), "Rarity": "<= Rare"}
            if "level" not in always:
                for step, row in reversed(list(enumerate(ladder))):
                    worth = _price(row["at"], "min")
                    if field == "bases":
                        add((group, -rank(row) - 1), f"protected-bases-{row['tier']}", {"Rarity": "<= Rare"},
                            level=row["tier"], price={**worth, "only_bases": names})
                    else:
                        add((group, -rank(row) - 1), f"protected-classes-{row['tier']}", match, level=row["tier"],
                            price=worth)
                if hide_below:
                    if field == "bases":
                        add((group, 0), "protected-bases-below", {"Rarity": "<= Rare"}, action="hide",
                            price={**below, "only_bases": names})
                    else:
                        add((group, 0), "protected-classes-below", match, action="hide", price=below)
            add((group, 1), f"protected-{field}", match, level=always.get("level", "quiet"))
    for field, keyword in (("bases", "BaseType"), ("classes", "Class")):
        names = currency.get("hide", {}).get(field, [])
        if start == 1 and field == "classes":
            names = [name for name in names if name not in CRAFTING_MATERIAL_CLASSES]
        if names:
            match = {**(protected if field == "bases" else {}), keyword: exact(names), "Rarity": "<= Rare"}
            add((2, 0), f"hide-{field}", match, action="hide")
    stackable = {"Class": exact([CURRENCY])}
    if below is not None:
        if not hide_below:
            add((3, 0), "class-quiet-below", stackable, level="quiet", price=below)
            add((3, 1), "stack-quiet-below", {"StackSize": "> 1"}, level="quiet", price=below)
            if stackable_bases:
                add((3, 2), "base-quiet-below", {}, level="quiet", price={**below, "only_bases": stackable_bases})
        if start >= MAPS_AREA_LEVEL:
            add((3, 3), "hide-below", {**protected, "Rarity": "<= Rare"}, action="hide", price=below)
    for step, row in reversed(list(enumerate(ladder))):
        add((4, -rank(row)), f"worth-{row['tier']}", {"Rarity": "<= Rare"}, level=row["tier"], price=_price(row["at"], "min"))
    for level in ("top", "detour", "on_the_way", "quiet"):
        add((5, 0), f"fixed-{level}", {"Rarity": "<= Rare"}, level=level, price={"fixed": level})
    add((6, 0), "economy-below-highlight", {"Rarity": "<= Rare"}, level="quiet",
        price={"min": 0, "unit": "divine"})
    add((6, 1), "below-highlight", stackable, level="quiet")
    if start == 1:
        add((6, 2), "stack-quiet", {"StackSize": "> 1"}, level="quiet", stop=MAPS_AREA_LEVEL)


def mapping_settings_at(mapping: dict, tier: int) -> dict:
    for band in mapping.get("bands", []):
        if band["from"] <= tier < band.get("to", MAX_WAYSTONE_TIER + 1):
            return _overlay(mapping, band["overrides"])
    return mapping


def currency_windows(effective: dict) -> list[tuple[dict, int, int | None, bool]]:
    windows = []
    if "campaign" in effective:
        windows.append((effective["campaign"].get("currency", {}), 1, MAPS_AREA_LEVEL, False))
    if "mapping" in effective:
        mapping = effective["mapping"]
        for tier in range(1, MAX_WAYSTONE_TIER + 1):
            settings = mapping_settings_at(mapping, tier)
            currency = settings.get("currency", {})
            fragments_have_floor = "hide_below" in settings.get("fragments", {})
            start = WAYSTONE_TIER_OFFSET + tier
            end = start + 1 if tier != MAX_WAYSTONE_TIER else None
            previous = windows[-1] if windows else None
            if (previous is not None and previous[1] >= MAPS_AREA_LEVEL and previous[0] == currency
                    and previous[3] == fragments_have_floor):
                windows[-1] = currency, previous[1], end, fragments_have_floor
            else:
                windows.append((currency, start, end, fragments_have_floor))
    return windows


def mapping_rules(mapping: dict, stackable_bases: list[str]) -> list[dict]:
    if not mapping:
        return []
    from .loot_policy_bases import TWO_HAND

    slots = {}
    for tier in range(1, MAX_WAYSTONE_TIER + 1):
        settings = mapping_settings_at(mapping, tier)
        start = WAYSTONE_TIER_OFFSET + tier
        end = start + 1 if tier < MAX_WAYSTONE_TIER else None

        def add(priority, name, match, category, *, action="show", level="detour", rarity="Normal",
                kind="mapping", **fields):
            append_window_rule(slots, (priority, name),
                               make_rule(f"mapping-{name}-{tier}", match, start, end, action=action,
                                         category=category, level=level, rarity=rarity, kind=kind, **fields))

        collectables = settings.get("collectables", {})
        atlas = collectables.get("atlas", True)
        stones = settings.get("waystones")
        if stones or not atlas:
            match = {"Class": exact(["Waystones"]), "Rarity": "<= Rare"}
            if atlas:
                minimum = stones.get("min_tier", max(1, min(MAX_WAYSTONE_TIER, tier + stones.get("relative_to_current", 0))))
                add(0, "waystones", {**match, "WaystoneTier": f">= {minimum}"}, "waystones", kind="waystone")
                add(1, "waystones-below", match, "waystones", action="hide", kind="waystone")
            else:
                add(0, "waystones-quiet", match, "waystones", level="quiet", kind="waystone")
        if "tablets" in settings or not atlas:
            # The rarity selection is an explicit choice and also applies without atlas highlights.
            ranked = settings["tablets"]["rarities"] if "tablets" in settings else RARITIES
            for rarity in RARITIES[:-1]:
                add(2, f"tablets-{rarity.lower()}", {"Class": ["Tablet"], "Rarity": rarity}, "tablets",
                    action="show" if rarity in ranked else "hide",
                    level="detour" if atlas else "quiet", rarity=rarity)
        if (floor := settings.get("fragments", {}).get("hide_below")) and floor["value"]:
            price = {**_price(floor, "max"), "live_only": True, "categories": ["Fragments"]}
            for name, match in (("fragment-class", {"Class": exact([CURRENCY])}), ("fragment-stack", {"StackSize": "> 1"})):
                add(3, name, match, "fragments", level="quiet", price=price)
            if stackable_bases:
                add(3, "fragment-base", {}, "fragments", level="quiet", price={**price, "only_bases": stackable_bases})
            add(4, "fragment-below", {"Rarity": "<= Rare"}, "fragments", action="hide", price=price)
        if collectables.get("crafting", True) and settings.get("exceptional"):
            heavy = {name for name in SALVAGE_CLASSES if name == "Body Armours" or name.startswith(TWO_HAND)}
            for rarity in RARITIES[:-1]:
                match = {"Corrupted": False, "Rarity": rarity}
                add(5, f"exceptional-quality-{rarity.lower()}", {**match, "Class": exact(sorted(SALVAGE_CLASSES)), "Quality": "> 20"},
                    "high_tier_or_exceptional", rarity=rarity, kind="exceptional")
                for label, group, sockets in (("light", SALVAGE_CLASSES - heavy, 2), ("heavy", heavy, 3)):
                    add(6, f"exceptional-{label}-{rarity.lower()}", {**match, "Class": exact(sorted(group)), "Sockets": f">= {sockets}"},
                        "high_tier_or_exceptional", rarity=rarity, kind="exceptional")
        for rarity, label, classes in (("Magic", "lucky-magic", settings.get("magic_classes", sorted(GEAR_CLASSES))),
                                       ("Rare", "high-tier-rare", sorted(GEAR_CLASSES))):
            key = rarity.lower()
            for rank in settings.get(f"{key}_tiers", []) if collectables.get("high_tier", True) else ():
                add(7, f"{label}-{rank}", {"Class": exact(classes), "Rarity": rarity, "UnidentifiedItemTier": rank},
                    "high_tier_or_exceptional", level=settings.get(f"{key}_level", "detour"),
                    rarity=rarity, kind="unidentified")
        for item_class, level in settings.get("rares_by_class", {}).items() if collectables.get("high_tier", True) else ():
            add(8, f"rare-{item_class}", {"Class": exact([item_class]), "Rarity": "Rare"},
                "wanted_gear", level=level, rarity="Rare")
    return [rule for key in sorted(slots) for rule in slots[key]]


def relic_size_rules(relics: dict, game) -> list[dict]:
    """Hide Normal, Magic and Rare relics that take the configured number of cells, in maps only."""
    sizes = set(relics.get("hide_non_unique_sizes", []))
    if not sizes or game is None:
        return []
    found = [base for base in game.bases if (base["itemClass"] in RELIC_CLASSES or "Relic" in base["itemClass"])
             and base["width"] * base["height"] in sizes]
    if not found:
        return []
    match = {"Class": exact(sorted({base["itemClass"] for base in found})),
             "BaseType": exact(sorted({base["name"] for base in found})), "Rarity": "<= Rare"}
    return [make_rule("relics-size-hide", match, MAPS_AREA_LEVEL, None, action="hide", category="relics")]


def relic_rules(relics: dict, game=None) -> list[dict]:
    if not relics:
        return []
    rules = relic_size_rules(relics, game)
    for rarity in RARITIES[:-1]:
        match = {"Class": exact(RELIC_CLASSES), "Rarity": rarity}
        level = relics.get("levels", {}).get(rarity, "on_the_way")
        action = "show" if rarity in relics.get("rarities", []) else "hide"
        rules.append(make_rule(f"relics-{rarity.lower()}", match, 1, None, action=action,
                               category="relics", level=level, rarity=rarity))
    return rules


def _category(item_class: str | None) -> str:
    if item_class == QUEST:
        return "quest"
    if item_class == CURRENCY:
        return "currency"
    if item_class in RELIC_CLASSES:
        return "relics"
    for category, names in (
        ("gems", ("Gem",)), ("waystones", ("Waystone",)), ("tablets", ("Tablet",)),
        ("fragments", ("Fragment", "Splinter", "Logbook")), ("jewels", ("Jewel",)),
        ("flasks_and_charms", ("Flask", "Charm")),
    ):
        if item_class and any(name in item_class for name in names):
            return category
    return "wanted_gear"


def _unique_catalogue() -> list[dict]:
    from .service import Session

    return Session().call("unique_library")["uniques"]


def wanted_rules(entries: list[dict], resolve: Callable, catalogue: Callable = _unique_catalogue,
                 game=None) -> list[dict]:
    rules = []
    uniques = catalogue() if any("unique" in entry for entry in entries) else []
    for index, entry in enumerate(entries, 1):
        start = resolve(entry["from"]) if "from" in entry else 1
        end = resolve(entry["to"]) if "to" in entry else None
        if end is not None and end <= start:
            raise FilterError("A wanted entry must have a nonempty from/to window.")
        selector = next(key for key in ("base", "class", "unique", "currency") if key in entry)
        name = entry[selector]
        match = {"Class": exact([name])} if selector == "class" else {"BaseType": exact([name])}
        metadata = {"selector": selector, "name": name, "entry": index}
        item_class = name if selector == "class" else None
        if selector == "unique":
            candidates = [unique for unique in uniques if unique["name"].lower() == name.lower()]
            bases = {unique["base"] for unique in candidates}
            if not bases:
                continue
            match = {"BaseType": exact(sorted(bases))}
            metadata["also"] = sorted({unique["name"] for unique in uniques
                                       if unique["base"] in bases and unique["name"].lower() != name.lower()})
        if selector != "class" and game is not None:
            base = game.base(match["BaseType"]["values"][0])
            if base is None and game.base_names and selector != "unique":
                continue
            item_class = base["itemClass"] if base is not None else None
        if selector == "class" and game is not None and game.class_names and name not in game.class_names:
            continue
        metadata["resolved"] = match["Class" if selector == "class" else "BaseType"]["values"]
        if "min_item_level" in entry:
            match["ItemLevel"] = f">= {entry['min_item_level']}"
        rarity = "Unique" if selector == "unique" else entry.get("rarity")
        for rank in (rarity,) if rarity else RARITIES:
            category = ("relics" if item_class in RELIC_CLASSES else "unique") if rank == "Unique" else _category(item_class)
            if selector == "currency":
                category = styles.item_category(item_class, name)
            rules.append(make_rule(f"wanted-{index}-{rank.lower()}", {**match, "Rarity": rank}, start, end, category=category,
                                   level="wanted", rarity=rank, kind="wanted", wanted=metadata, note=entry.get("note")))
    return rules


def campaign_weapon_rules(campaign, game) -> list[dict]:
    """Highlight identified affixes in the chosen weapon families across the campaign."""
    if game is None:
        return []
    active = vendor_targets.weapon_families(campaign.get("weapons", []))
    data = game_data(game.dir)
    by_family = {"spell": SPELL_AFFIXES, "attack": ATTACK_SKILL_AFFIXES + ATTACK_PHYSICAL_AFFIXES}
    rules = []
    for family, classes in vendor_targets.WEAPON_FAMILIES.items():
        if family not in active:
            continue
        groups: dict[tuple[str, ...], list[str]] = {}
        for item_class in sorted(classes & game.class_names):
            try:
                pool = stash_rules.class_pool(data, item_class)
                tiers = stash_rules.top_tiers(data, item_class, by_family[family], depth=100)
            except (FileNotFoundError, KeyError, ValueError):
                continue
            accepted = {tier.name for tier in tiers if tier.name and
                        (tier.family not in ATTACK_PHYSICAL_AFFIXES or
                         tier.required_level >= vendor.PHYSICAL_AFFIX_MIN_LEVEL)}
            candidates = {data.mods[row[0]].get("name") or "" for rows in pool.values() for row in rows}
            if family == "spell":
                # Sceptres also roll a hybrid increased Spirit and mana prefix.
                accepted.update(data.mods[row[0]]["name"] for key, rows in pool.items()
                                if "local_spirit_+%" in key[2] for row in rows)
            names = tuple(sorted(unambiguous_affixes(accepted, candidates)))
            if names:
                groups.setdefault(names, []).append(item_class)
        for index, (names, matching_classes) in enumerate(groups.items(), 1):
            for rarity in ("Magic", "Rare"):
                match = {"Class": exact(matching_classes), "Rarity": rarity, "Identified": True,
                         "HasExplicitMod": {"op": ">=", "values": [1, *names]}}
                rules.append(make_rule(f"campaign-{family}-affix-{index}-{rarity.lower()}", match, 1,
                                       MAPS_AREA_LEVEL, category="wanted_gear", level="wanted",
                                       rarity=rarity, kind="affix"))
    return rules


def campaign_rules(campaign: dict, resolve: Callable[[Any], int | None]) -> list[dict]:
    """Build the ordered decisions consumed by both compilers."""
    rules: list[dict] = []

    def add(name: str, match: dict, action: str = "show", verdict: Verdict = "keep",
            start: int = 1, end: int = MAPS_AREA_LEVEL, **fields: Any) -> None:
        rules.append(make_rule(name, match, start, end, action=action, verdict=verdict, **fields))

    def window(value: dict, name: str) -> tuple[int, int]:
        start = resolve(value["from"]) if "from" in value else 1
        end = resolve(value["to"]) if "to" in value else MAPS_AREA_LEVEL
        if start is None or end is None or not 1 <= start < end <= MAPS_AREA_LEVEL:
            raise FilterError(f"policy.campaign.{name} needs a nonempty window within the campaign.")
        return start, end

    levels = {**DEFAULT_GROUP_LEVELS, **campaign.get("levels", {})}
    gear_rarities = campaign.get("gear_rarities", RARITIES[:-1])

    def gear(name: str, match: dict, group: str, **bounds: Any) -> None:
        for rarity in gear_rarities:
            add(f"{name}-{rarity.lower()}", {**match, "Rarity": rarity},
                category="wanted_gear", level=levels[group], rarity=rarity, **bounds)

    for slot in ("weapons", "offhand"):
        if classes := campaign.get(slot):
            gear(slot, {"Class": exact(classes)}, slot)

    windows = []
    for defence in campaign.get("defence", []):
        start, end = window(defence, "defence")
        if any(start < other_end and other_start < end for other_start, other_end, _ in windows):
            raise FilterError("policy.campaign.defence windows must not overlap.")
        windows.append((start, end, defence["allow"]))
    defence_slots = {}
    for index, (start, end, mixes) in enumerate(sorted(windows), 1):
        for mix in dict.fromkeys(mixes):
            parts = mix.split("/")
            match = {"Class": exact(ARMOUR),
                     **{keyword: "> 0" if name in parts else "= 0" for name, keyword in DEFENCES.items()}}
            for rarity in gear_rarities:
                name = f"defence-{index}-{mix.replace('/', '-')}-{rarity.lower()}"
                append_window_rule(defence_slots, (mix, rarity),
                                   make_rule(name, {**match, "Rarity": rarity}, start, end,
                                             category="wanted_gear", level=levels["defence"], rarity=rarity))
    rules.extend(rule for series in defence_slots.values() for rule in series)

    if crafting := campaign.get("crafting"):
        start, end = window(crafting, "crafting")
        classes = sorted(SALVAGE_CLASSES.union(campaign.get("weapons", []), campaign.get("offhand", [])))
        action = crafting["action"]
        for name, keyword in (("quality", "Quality"), ("sockets", "Sockets")):
            for rarity in crafting.get("rarities", RARITIES[:-1]):
                add(f"salvage-{name}-{rarity.lower()}", {"Class": exact(classes), "Rarity": rarity, keyword: "> 0"},
                    action, "salvage", start, end, category="salvage", level=levels["crafting"], rarity=rarity)

    if rares := campaign.get("rares"):
        bounds = {key: rares[key] for key in ("from", "to") if key in rares}
        start, end = window(bounds, "rares")
        if start > 1 and "before_action" in rares:
            add("early-other-rares", {"Rarity": "Rare"}, rares["before_action"], "sell", 1, start,
                category="wanted_gear", level=levels["rares"], rarity="Rare")
        add("other-rares", {"Rarity": "Rare"}, rares["action"], "sell", start, end,
            category="wanted_gear", level=levels["rares"], rarity="Rare")

    if campaign.get("hide_other_armour"):
        add("other-armour", {"Class": exact(ARMOUR), "Rarity": "<= Rare"}, action="hide")
    add("ignore", {}, "hide", "ignore")
    return rules


def _mod_pattern(text: str) -> re.Pattern:
    return re.compile(re.escape(text).replace(r"\#", r"(?:\(?[\d.-]+\)?)").replace(r"\*", r"[^\n]+"), re.I)


def unambiguous_affixes(accepted: set[str], candidates: set[str]) -> set[str]:
    """One affix must not satisfy two names in the count, or a rejected name."""
    return {name for name in accepted if not any(
        name.casefold() in other.casefold() and name.casefold() != other.casefold()
        for other in candidates | accepted
    )}


def jewellery_rules(config: dict, game) -> list[dict]:
    if game is None or not game.bases:
        return []
    classes = set(JEWELLERY_CLASSES) | {entry["class"] for entry in config["wanted_mods"]}
    bases = [base for base in game.bases if base["itemClass"] in classes]
    data = game_data(game.dir)
    rules = []
    for base in bases:
        name, item_class = base["name"], base["itemClass"]
        match = {"Class": exact([item_class]), "BaseType": exact([name])}
        selected = []
        try:
            families = data.mods_for_base(name)["families"] if config["wanted_mods"] else []
        except (FileNotFoundError, KeyError):
            families = []
        all_names = {tier["name"] for family in families for tier in family["tiers"] if tier["name"]}
        for entry_index, original in enumerate(config["wanted_mods"], 1):
            entry = {**original, "entry": entry_index}
            if entry["class"] != item_class:
                continue
            pattern = _mod_pattern(entry["text"])
            if entry.get("source") == "breach":
                if name not in BREACH_RINGS:
                    continue
                try:
                    found = stash_rules.genesis_affixes(data, item_class, name, pattern.fullmatch,
                                                       entry.get("min_tier", 1))
                except (FileNotFoundError, KeyError, ValueError):
                    continue
            elif item_class == "Amulets" and entry["text"] == "+# to Spirit":
                try:
                    tiers = stash_rules.top_tiers(data, item_class, ["spirit"], base=name,
                                                  depth=entry.get("min_tier", 1))
                except (FileNotFoundError, KeyError, ValueError):
                    tiers = []
                found = [(tier.name, tier.required_level) for tier in tiers if tier.name]
            else:
                found = [(tier["name"], tier["level"]) for group in families for tier in group["tiers"]
                         if tier["tier"] <= max(entry.get("min_tier", 1), 2 if group["tiers"][0]["level"] >
                                                entry.get("include_second_above", 100) else 1)
                         and tier["name"] and pattern.fullmatch(tier["text"])]
                accepted = {name for name, _ in found}
                # HasExplicitMod matches fragments of affix names. Drop a name if it
                # would admit a different, unselected affix on this base.
                rejected = {other.casefold() for other in all_names - accepted}
                found = [(affix, level) for affix, level in found
                         if not any(affix.casefold() in other for other in rejected)]
            accepted = unambiguous_affixes({affix for affix, _ in found}, all_names)
            for affix, level in sorted(set(found)):
                if affix in accepted:
                    selected.append((entry, affix, level))
        allowed = unambiguous_affixes({affix for _, affix, _ in selected}, all_names)
        selected = [row for row in selected if row[1] in allowed]
        choices = []
        if item_class == "Amulets":
            skills = [(affix, level) for entry, affix, level in selected if "Skills" in entry["text"]]
            spirit = [(affix, level) for entry, affix, level in selected if entry["text"] == "+# to Spirit"]
            choices.extend(("wanted", [a, b], 2, max(x, y)) for a, x in skills for b, y in spirit if a != b)
        chase = [(affix, level) for entry, affix, level in selected if entry.get("chase")]
        choices.extend(("wanted", [affix], 1, level) for affix, level in sorted(set(chase)))
        pool = sorted({affix for _, affix, _ in selected})
        for tier, count in reversed(tuple(config["counts"].items())):
            if len(pool) >= count:
                choices.append((tier, pool, count, min(level for _, _, level in selected)))
        for tier, names, count, level in choices:
            for rarity in ("Magic", "Rare"):
                tests = {**match, "Rarity": rarity, "Identified": True, "ItemLevel": f">= {level}",
                         "HasExplicitMod": {"op": ">=", "values": [count, *names]}}
                rules.append(make_rule(f"jewellery-mod-{len(rules)}", tests, 1, None,
                                       level=tier, category="wanted_gear", rarity=rarity, kind="affix",
                                       resolved_mods=[{"entry": entry["entry"], "name": affix}
                                                      for entry, affix, _ in selected if affix in names]))
        if name in config["bases"]:
            for rarity in RARITIES:
                rules.append(make_rule(f"jewellery-base-{len(rules)}", {**match, "Rarity": rarity}, 1, None,
                                       level=config["bases"][name], category="wanted_gear", rarity=rarity))
    return rules


def unique_floor(effective: dict, relic: bool, tier: int | None = None) -> dict:
    mapping = effective.get("mapping", {})
    if tier is not None:
        mapping = mapping_settings_at(mapping, tier)
    floor = mapping.get("uniques", {}).get("detour_at", UNIQUE_DETOUR)
    return effective["relics"].get("unique_detour_at", floor) if relic else floor


def unique_tier(reading: dict, floor: dict) -> str:
    if (reading.get("divine") or 0) >= 1:
        return "top"
    value = reading.get(floor["unit"])
    return "detour" if value is not None and value >= floor["value"] else "on_the_way"


def unique_floor_windows(effective: dict, relic: bool) -> list[tuple[int, int | None, dict]]:
    windows = [(1, MAPS_AREA_LEVEL, unique_floor(effective, relic))]
    for tier in range(1, MAX_WAYSTONE_TIER + 1):
        start = WAYSTONE_TIER_OFFSET + tier
        end = start + 1 if tier < MAX_WAYSTONE_TIER else None
        floor = unique_floor(effective, relic, tier)
        if floor == windows[-1][2]:
            windows[-1] = (windows[-1][0], end, floor)
        else:
            windows.append((start, end, floor))
    return windows


def unique_rules(effective: dict) -> tuple[list[dict], list[dict]]:
    top, detour = [], []
    for category, match in (("relics", {"Class": exact(RELIC_CLASSES)}), ("unique", {})):
        match = {**match, "Rarity": "Unique"}
        top.append(make_rule(f"unique-top-{category}", match, 1, None, category=category, level="top",
                             rarity="Unique", price={"unique_tier": "top", "unique_base": True,
                                                     "floor": unique_floor(effective, category == "relics")}))
        for start, end, floor in unique_floor_windows(effective, category == "relics"):
            detour.append(make_rule(f"unique-detour-{category}-{start}", match, start, end, category=category,
                                    level="detour", rarity="Unique",
                                    price={"unique_tier": "detour", "unique_base": True, "floor": floor}))
        if category == "relics" and effective["relics"]:
            level = effective["relics"].get("levels", {}).get("Unique", "on_the_way")
            # The generic Unique floor must not promote a relic that misses its own floor.
            detour.append(make_rule("relics-unique", match, 1, None, category=category, rarity="Unique",
                                    level="on_the_way" if level == "quiet" else level))
    return top, detour


def _extra_rules(effective: dict, resolve: Callable, game) -> list[dict]:
    rules = []

    def add(name, match, category, level, start=1, end=None, **extra):
        rules.append(make_rule(name, match, start, end, category=category, level=level, **extra))

    jewels = effective["jewels"]
    for rarity, level in jewels.get("levels", {}).items():
        add(f"jewels-{rarity.lower()}", {"Class": ["Jewel"], "Rarity": rarity}, "jewels", level, rarity=rarity)
    for index, row in enumerate(sorted(effective["unidentified"].get("rules", []),
                                       key=lambda row: SHOW_LEVELS.index(row["tier"]), reverse=True)):
        for rarity in row.get("rarities", ("Magic", "Rare")):
            add(f"unidentified-{index}-{rarity.lower()}", {
                "Class": exact(row.get("classes", sorted(GEAR_CLASSES))), "Rarity": rarity, "Identified": False,
                "UnidentifiedItemTier": row["item_tier"],
            }, "high_tier_or_exceptional", row["tier"], rarity=rarity, kind="unidentified")
    gems = effective["gems"]
    if gems:
        if value := gems.get("lineage_wanted_at"):
            add("lineage-wanted", {"Class": exact(["Support Gems"])}, "gems", "wanted",
                price={**_price(value, "min"), "categories": ["LineageSupportGems"]})
        add("lineage-detour", {"Class": exact(["Support Gems"])}, "gems", "detour",
            price={"min": 0, "unit": "divine", "categories": ["LineageSupportGems"]})
        add("uncut-gems-detour", {"Class": ["Uncut"], "BaseType": ["Uncut"],
                                "ItemLevel": f">= {gems.get('min_gem_level', 19)}"}, "gems", "detour")
    campaign_level = effective.get("campaign", {}).get("levels", {}).get("gems", "on_the_way")
    if campaign_level == "on_the_way":
        add("all-gems", {"Class": ["Gem"]}, "gems", "on_the_way")
    else:
        add("all-gems-campaign", {"Class": ["Gem"]}, "gems", campaign_level, 1, MAPS_AREA_LEVEL)
        add("all-gems-mapping", {"Class": ["Gem"]}, "gems", "on_the_way", MAPS_AREA_LEVEL)
    if gold := effective["gold"]:
        quiet_from = resolve(gold["quiet_from"]) if "quiet_from" in gold else None
        # From hide_small_from on, stacks below large_stack are hidden: the game has no Minimal blocks.
        hide_from = resolve(gold["hide_small_from"]) if "hide_small_from" in gold else None
        edges = sorted({1, *(edge for edge in (quiet_from, hide_from) if edge)})
        parts = []
        for index, start in enumerate(edges):
            end = edges[index + 1] if index + 1 < len(edges) else None
            late = quiet_from is not None and start >= quiet_from
            small = "hidden" if hide_from is not None and start >= hide_from else "quiet" if late else "on_the_way"
            parts.append((start, end, small, "on_the_way" if late else "detour"))
        for start, end, small, large in parts:
            match = {"BaseType": exact(["Gold"])}
            add(f"gold-large-{start}", {**match, "StackSize": f">= {gold.get('large_stack', 500)}"}, "currency", large, start, end, kind="gold")
            if small == "hidden":
                add(f"gold-small-{start}", match, "currency", "hidden", start, end, kind="gold", action="hide")
            else:
                add(f"gold-small-{start}", match, "currency", small, start, end, kind="gold")
    else:
        add("gold", {"BaseType": exact(["Gold"])}, "currency", "quiet", kind="gold")
    if "campaign" in effective:
        add("campaign-normal-jewellery", {"Class": exact(("Rings", "Amulets")), "Rarity": "Normal"},
            "wanted_gear", "quiet", 1, MAPS_AREA_LEVEL)
    for rarity, level in effective.get("campaign", {}).get("jewellery", {}).items():
        add(f"campaign-jewellery-{rarity.lower()}", {"Class": exact(list(JEWELLERY_CLASSES)), "Rarity": rarity},
            "wanted_gear", level, 1, MAPS_AREA_LEVEL, rarity=rarity)
    if flasks := effective["flasks_and_charms"]:
        classes = {"Class": ["Flask", "Charm"]}
        best = {}
        if game is not None:
            for base in game.bases:
                item_class = base["itemClass"]
                if "Flask" in item_class or "Charm" in item_class:
                    best[item_class] = max(best.get(item_class, 0), base["dropLevel"])
        names = (flasks["bases"] if "bases" in flasks else
                 [base["name"] for base in game.bases if best.get(base["itemClass"]) == base["dropLevel"]] if best else [])
        if game is not None:
            for item_class in best:
                bases = sorted((base for base in game.bases if base["itemClass"] == item_class),
                               key=lambda base: base["dropLevel"])
                for index, base in enumerate(bases):
                    start = base["dropLevel"]
                    end = min(MAPS_AREA_LEVEL, bases[index + 1]["dropLevel"] if index + 1 < len(bases) else MAPS_AREA_LEVEL)
                    if start < end:
                        for rarity in RARITIES[:-1]:
                            add(f"campaign-flask-{item_class}-{index}-{rarity.lower()}",
                                {"BaseType": exact([base["name"]]), "Rarity": rarity},
                                "flasks_and_charms", "on_the_way", start, end, rarity=rarity)
        for rarity in RARITIES[:-1]:
            match = {**classes, "Rarity": rarity}
            add(f"flasks-quality-{rarity.lower()}", {**match, "Quality": f">= {flasks.get('quality', 15)}"},
                "flasks_and_charms", "on_the_way", MAPS_AREA_LEVEL, rarity=rarity, kind="flask_quality")
            if names:
                add(f"flasks-bases-{rarity.lower()}", {**match, "BaseType": exact(sorted(set(names)))},
                    "flasks_and_charms", "on_the_way", MAPS_AREA_LEVEL, rarity=rarity)
        if "hide_from" in flasks:
            add("flasks-hide", {**classes, "Rarity": "<= Rare"}, "flasks_and_charms", "hidden",
                resolve(flasks["hide_from"]), action="hide")
    uniques = effective.get("campaign", {}).get("levels", {}).get("unique", "on_the_way")
    if uniques in {"quiet", "on_the_way"}:
        add("always-unique", {"Rarity": "Unique"}, "unique", "on_the_way")
    else:
        add("campaign-unique", {"Rarity": "Unique"}, "unique", uniques, 1, MAPS_AREA_LEVEL)
        add("mapping-unique", {"Rarity": "Unique"}, "unique", "on_the_way", MAPS_AREA_LEVEL)
    return rules


def mapping_disabled_tiers(mapping: dict) -> dict[str, set[int]]:
    disabled = {key: set() for key in MAPPING_COLLECTABLES}
    for tier in range(1, MAX_WAYSTONE_TIER + 1):
        for key, enabled in mapping_settings_at(mapping, tier).get("collectables", {}).items():
            if not enabled:
                disabled[key].add(tier)
    return disabled


def mapping_collectable_rules(rules: list[dict], disabled: set[int]) -> list[dict]:
    """Keep campaign windows and apply the mapping switch to each endgame band."""
    if not disabled:
        return rules
    slots = {}
    for index, rule in enumerate(rules):
        start, end = rule["from"], rule["to"]
        if start < MAPS_AREA_LEVEL:
            append_window_rule(slots, (index,), {**rule, "to": min(end or MAPS_AREA_LEVEL, MAPS_AREA_LEVEL)})
        for tier in range(1, MAX_WAYSTONE_TIER + 1):
            area = WAYSTONE_TIER_OFFSET + tier
            if tier in disabled:
                continue
            stop = area + 1 if tier < MAX_WAYSTONE_TIER else None
            if (stop is not None and stop <= start) or (end is not None and area >= end):
                continue
            append_window_rule(slots, (index,), {**rule, "from": max(start, area),
                                                "to": min(end, stop) if end and stop else end or stop})
    return [rule for series in slots.values() for rule in series]


def mapping_spell_rules(mapping: dict, game) -> list[dict]:
    if game is None:
        return []
    minima = {mapping_settings_at(mapping, tier).get("spell_levels", 0)
              for tier in range(1, MAX_WAYSTONE_TIER + 1)} - {0}
    if not minima:
        return []
    slots = {}
    data = game_data(game.dir)
    for minimum in sorted(minima):
        for item_class in sorted((vendor_targets.WEAPON_FAMILIES["spell"] | {"Amulets"}) & game.class_names):
            try:
                pool = stash_rules.class_pool(data, item_class)
                tiers = stash_rules.top_tiers(data, item_class, SPELL_AFFIXES[:-2], depth=100)
            except (FileNotFoundError, KeyError, ValueError):
                continue
            accepted = {tier.name for tier in tiers if tier.name and tier.ranges and tier.low >= minimum}
            rejected = {tier.name for tier in tiers if tier.name and tier.ranges and tier.low < minimum}
            candidates = {data.mods[row[0]].get("name") or "" for rows in pool.values() for row in rows}
            names = sorted(unambiguous_affixes(accepted - rejected, candidates))
            if not names:
                continue
            for tier in range(1, MAX_WAYSTONE_TIER + 1):
                if mapping_settings_at(mapping, tier).get("spell_levels") != minimum:
                    continue
                start = WAYSTONE_TIER_OFFSET + tier
                end = start + 1 if tier < MAX_WAYSTONE_TIER else None
                for rarity in ("Magic", "Rare"):
                    match = {"Class": exact([item_class]), "Rarity": rarity, "Identified": True,
                             "HasExplicitMod": {"op": ">=", "values": [1, *names]}}
                    append_window_rule(slots, (item_class, rarity), make_rule(
                        f"mapping-spell-{item_class.lower()}-{rarity.lower()}-{tier}", match, start, end,
                        category="wanted_gear", level="wanted", rarity=rarity, kind="affix"))
    return [rule for series in slots.values() for rule in series]


def always_show_windows(mapping: dict) -> dict[str, list[tuple[int, int | None]]]:
    """Area Level windows where each mapping always-show category is switched on."""
    windows: dict[str, list[tuple[int, int | None]]] = {}
    if not mapping:
        return windows
    for tier in range(1, MAX_WAYSTONE_TIER + 1):
        start = WAYSTONE_TIER_OFFSET + tier
        end = start + 1 if tier < MAX_WAYSTONE_TIER else None
        enabled = mapping_settings_at(mapping, tier).get("always_show", {})
        for key in MAPPING_ALWAYS_SHOW:
            if not enabled.get(key, True):
                continue
            spans = windows.setdefault(key, [])
            if spans and spans[-1][1] == start:
                spans[-1] = (spans[-1][0], end)
            else:
                spans.append((start, end))
    return windows


def _overlap(start: int, end: int | None, other_start: int, other_end: int | None) -> tuple[int, int | None] | None:
    low = max(start, other_start)
    high = other_end if end is None else end if other_end is None else min(end, other_end)
    return None if high is not None and high <= low else (low, high)


def always_show_rules(rules: list[dict], windows: dict, game) -> list[dict]:
    """Keep the mapping always-show categories at least on the way.

    Quiet rules, worth floors and hiding fallbacks are preceded by an on-the-way copy limited
    to the category's item classes, and a final rule catches what the base filter would decide.
    Explicit hides, such as tablet rarities or a currency hide list, still apply.
    """
    from .filter_store import rule_block
    from .filters import condition_holds

    known = game.class_names if game is not None else set()
    classes = {key: [name for name in MAPPING_ALWAYS_SHOW[key][0] if not known or name in known]
               for key in windows if key != "quest"}
    out = []
    for rule in rules:
        if rule["tier"] == "quiet" or (rule["tier"] == "hidden" and (
                rule.get("price") or rule.get("kind") in ("mapping_fallback", "currency"))):
            gates = [line for line in rule_block(rule, None, None).conditions if line.keyword == "Class"]
            rarity = rule["match"].get("Rarity")
            rarity = rarity if rarity in RARITIES else "Normal"
            for key, names in classes.items():
                covered = [name for name in names if all(condition_holds(line, FilterItem(name, "")) for line in gates)]
                for start, end in windows[key] if covered else ():
                    span = _overlap(rule["from"], rule["to"], start, end)
                    if span is None:
                        continue
                    fields = {"price": rule["price"]} if rule.get("price") else {}
                    out.append(make_rule(
                        f"always-{key}-{rule['name'].removeprefix('policy-')}-{span[0]}",
                        {**rule["match"], "Class": exact(covered)}, *span, category=MAPPING_ALWAYS_SHOW[key][1],
                        rarity=rarity, kind="always_show", **fields))
        out.append(rule)
    for key, names in classes.items():
        for start, end in windows[key] if names else ():
            out.append(make_rule(f"always-{key}-{start}", {"Class": exact(names)}, start, end,
                                 category=MAPPING_ALWAYS_SHOW[key][1], kind="always_show"))
    return out


def rules_for(effective: dict, resolve: Callable, catalogue=None, game=None) -> list[dict]:
    from .loot_policy_bases import crafting_rules, reroll_rules

    slots = {}
    top_windows = []
    stackable_bases = sorted(game.stackable_base_names) if game is not None else []
    for config, start, end, fragments_have_floor in currency_windows(effective):
        currency_rules(config, start, end, stackable_bases, slots, fragments_have_floor)
        if config:
            if top_windows and top_windows[-1][1] == start:
                top_windows[-1] = top_windows[-1][0], end
            else:
                top_windows.append((start, end))
    top = [rule for start, end in top_windows for rule in top_worth_rules(start, end)]
    ordinary = [rule for key in sorted(slots) for rule in slots[key]]
    wanted = wanted_rules(effective["wanted"], resolve, catalogue or _unique_catalogue, game)
    campaign_settings = effective.get("campaign")
    campaign = campaign_rules(campaign_settings, resolve) if campaign_settings is not None else []
    mapping = effective.get("mapping", {})
    always = always_show_windows(mapping)
    quest_slots: dict = {}
    quest_windows = [(1, MAPS_AREA_LEVEL)] if campaign_settings is not None else []
    for start, end in [*quest_windows, *always.get("quest", [])]:
        append_window_rule(quest_slots, ("quest",), make_rule(
            "quest" if start == 1 else f"quest-mapping-{start}", {"Class": exact(QUEST_CLASSES)}, start, end,
            category="quest", level="detour"))
    quests = quest_slots.get(("quest",), [])
    essentials = [] if campaign_settings is None else [
        # Every uncut gem is a pickup in the campaign, so it carries the route signals.
        make_rule("campaign-uncut-gems", {"Class": exact(UNCUT_GEM_CLASSES)}, 1, MAPS_AREA_LEVEL,
                  category="gems", level="wanted"),
    ]
    # Crafting materials by type: Sagas are Omens to the game, so they come before other Omens.
    materials = [] if campaign_settings is None else [
        make_rule(f"campaign-materials-{category}", {**match, "Rarity": "<= Rare"}, 1, MAPS_AREA_LEVEL,
                  level="on_the_way", category=category)
        for category, match in (
            ("sagas", {"Class": exact(["Omen"]), "BaseType": ["Saga"]}),
            ("ritual", {"Class": exact(["Omen"])}),
            ("socketables", {"Class": exact([name for name in CRAFTING_MATERIAL_CLASSES
                                             if name in styles.SOCKETABLE_CLASSES])}),
            ("currency", {"Class": exact([name for name in CRAFTING_MATERIAL_CLASSES
                                          if name not in styles.SOCKETABLE_CLASSES and name != "Omen"])}),
        )
    ]
    weapon_highlights = campaign_weapon_rules(campaign_settings, game) if campaign_settings is not None else []
    unique_top, unique_detour = unique_rules(effective)
    extras = _extra_rules(effective, resolve, game)
    # Curated and valuable chance bases (detour) come before reroll bases, which use on_the_way.
    chance_detour, chance_on_the_way = [
        make_rule(f"chance-{level}", {"Rarity": "Normal", "Corrupted": False}, 1, None,
                  category="crafting_bases", level=level, kind="chance", price={"chance": level})
        for level in ("detour", "on_the_way")
    ]
    rerolls, reroll_hides = reroll_rules(effective["reroll_bases"], resolve, game)
    crafts = crafting_rules(effective["crafting_bases"], effective.get("campaign", {}), game, resolve)
    disabled = mapping_disabled_tiers(mapping)
    relics = mapping_collectable_rules(relic_rules(effective["relics"], game), disabled["relics"])
    jewellery = jewellery_rules(effective["jewellery"], game)
    # Breach selectors use distinct rule names and do not affect ordinary amulet or ring affixes.
    jewellery = [piece for rule in jewellery for piece in (
        mapping_collectable_rules([rule], disabled["breach"])
        if set(rule["match"]["BaseType"]["values"]).intersection(BREACH_RINGS) else [rule]
    )]
    crafts = mapping_collectable_rules(crafts, disabled["crafting"])
    rerolls = mapping_collectable_rules(rerolls, disabled["reroll"])
    reroll_hides = mapping_collectable_rules(reroll_hides, disabled["reroll"])
    extras = [piece for rule in extras for piece in (
        mapping_collectable_rules([rule], disabled["jewels"]) if rule["name"].startswith("policy-jewels-") else
        mapping_collectable_rules([rule], disabled["high_tier"]) if rule["kind"] == "unidentified" else [rule]
    )]
    currency_overrides = [rule for rule in ordinary if rule["kind"] in {"currency_protected", "currency_hide"}]
    currency_worth = [rule for rule in ordinary if rule["kind"] == "currency"]
    rules = [*quests, *essentials, *unique_top, *top, *wanted, *unique_detour, *relics,
            *mapping_spell_rules(mapping, game), *jewellery, *crafts, chance_detour, *rerolls, chance_on_the_way,
            *weapon_highlights, *currency_overrides, *mapping_rules(effective.get("mapping", {}), stackable_bases),
            *extras, *currency_worth, *materials,
            *campaign, *reroll_hides,
            *([make_rule("mapping-stackables", {"Class": exact(sorted({base["itemClass"] for base in game.bases
                          if base["name"] in game.stackable_base_names and base["itemClass"] != CURRENCY})),
                          "Rarity": "<= Rare"}, MAPS_AREA_LEVEL, None, level="quiet", kind="mapping_fallback")]
              if game is not None and any(base["name"] in game.stackable_base_names and base["itemClass"] != CURRENCY
                                          for base in game.bases) else []),
            *(make_rule(f"mapping-other-gear-{rarity.lower()}", {"Class": exact(sorted(GEAR_CLASSES)), "Rarity": rarity},
                        MAPS_AREA_LEVEL, None, action="hide", kind="mapping_fallback")
              if effective.get("mapping", {}).get("other_gear", "hide") == "hide" else
              make_rule(f"mapping-other-gear-{rarity.lower()}", {"Class": exact(sorted(GEAR_CLASSES)), "Rarity": rarity},
                        MAPS_AREA_LEVEL, None, level="quiet", kind="mapping_fallback", category="wanted_gear",
                        rarity=rarity) for rarity in RARITIES[:-1])]
    return always_show_rules(rules, always, game)


def decision_blocks(rules: list[dict]) -> list[tuple[dict, Block]]:
    # Import here because the plan compiler itself consumes the decision table.
    from .filter_store import rule_block

    return [(rule, rule_block(rule, rule["from"], rule["to"])) for rule in rules]


def price_matches(worth: dict, reading: dict, base_type: str) -> bool:
    if "unique_tier" in worth:
        return unique_tier(reading, worth["floor"]) == worth["unique_tier"]
    if "chance" in worth:
        return reading.get("chance") == worth["chance"]
    if worth.get("categories") and reading.get("category") not in worth["categories"]:
        return False
    if reading.get("category") in worth.get("exclude_categories", ()):
        return False
    if "fixed" in worth:
        return reading.get("source") == "fixed" and reading.get("level") == worth["fixed"]
    if worth.get("live_only") and reading.get("source") != "live":
        return False
    if worth.get("only_bases") and base_type.lower() not in {name.lower() for name in worth["only_bases"]}:
        return False
    value = reading.get(worth.get("unit", "exalted"))
    return value is not None and worth.get("min", 0) <= value < worth.get("max", float("inf"))


def policy_decision(decisions: list[tuple[dict, Block]], item: FilterItem,
                    price: float | dict | None = None, *, reading_for=None) -> dict | None:
    """Return the first decision for the item, or None if the base filter decides."""
    for rule, block in decisions:
        if worth := rule.get("price"):
            reading = reading_for(worth, item.base_type, price) if reading_for is not None else (
                price if isinstance(price, dict) else {"exalted": price, "source": "live"}
            )
            if "chance" in worth and item.item_level < reading.get("minItemLevel", 1):
                continue
            if not price_matches(worth, reading, item.base_type):
                continue
        if block_matches(block, item)[0]:
            return rule
    return None
