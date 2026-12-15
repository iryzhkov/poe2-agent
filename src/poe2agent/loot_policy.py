"""Validation and ordered decisions for a filter plan's loot policy."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable
from typing import Any, Literal, NamedTuple

from . import loot_policy_styles as styles, mapping_mods, stash_rules, vendor, vendor_targets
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
# Shards of the cheap orbs. They are worth picking up in the campaign, but in maps a whole orb
# of the same kind drops often enough, so they are hidden from the first map on. Valuable shards
# such as Mirror Shard are not listed.
CHEAP_SHARDS = ("Transmutation Shard", "Alchemy Shard", "Regal Shard", "Artificer's Shard", "Chance Shard")
# RePoE's SoulCore class, shown as Augment, holds Runes, Soul Cores, Talismans and Idols.
SOCKETABLE_CLASSES = ("Augment",)
# Mapping categories that hide levels and fallbacks never hide or quiet: (item classes, style).
# Uniques are told by rarity, not by item class.
MAPPING_ALWAYS_SHOW = {
    "quest": (QUEST_CLASSES, "quest"),
    "jewels": (("Jewels",), "jewels"),
    "tablets": (("Tablet",), "tablets"),
    "socketables": (SOCKETABLE_CLASSES, "socketables"),
    "uncut_gems": (UNCUT_GEM_CLASSES, "gems"),
    "uniques": ((), "unique"),
}
# Always-shown mapping categories that NeverSink tiers in the base filter. Their level comes
# from those tiers, and the base filter restyling keeps them from being hidden.
ALWAYS_SHOWN_BY_BASE_TIERS = ("socketables", "uniques")
RELIC_MAX_CELLS = 8
TOP_GEM_LEVEL = 20  # NeverSink's apex uncut Skill and Spirit Gems
CHANCE_BASES = (
    {"base": "Heavy Belt", "unique": "Headhunter"},
    {"base": "Utility Belt", "unique": "Mageblood"},
    {"base": "Stellar Amulet", "unique": "Astramentis"},
    {"base": "Gold Ring", "unique": "Andvarius"},
)
GEAR_CLASSES = SALVAGE_CLASSES | {"Amulets", "Rings", "Belts", "Jewels"}
# Classes whose bases take two sockets before corruption; other socketed gear takes one. Path of
# Building's base data gives these classes a socket limit of 4 and the others 3: one more from
# corruption and one from the rare socket-adding sources. A drop with more sockets than its class
# normally takes is exceptional.
TWO_SOCKET_CLASSES = ("Body Armours", "Two Hand", "Bows", "Crossbows", "Staves", "Quarterstaves", "Talismans")


def normal_sockets(item_class: str) -> int:
    """How many sockets an uncorrupted base of a socketed gear class normally takes."""
    return 2 if item_class.startswith(TWO_SOCKET_CLASSES) else 1
SHOW_LEVELS = tuple(level for level in styles.LEVELS if level != "hidden")
SETUP_PROFILE_WAYSTONE_OVERRIDES = False
# The only classes the campaign's catch-all rules quiet or hide. Anything else, and above all an
# item or a class the game data does not know yet, is left to the base filter, which shows it.
# The flask and charm classes the rules hide by name. A class a new game version adds is not
# among them, so it is left to the base filter until it is listed here.
FLASK_CLASSES = ("Life Flasks", "Mana Flasks", "Charms")
CAMPAIGN_GEAR_CLASSES = (*sorted(GEAR_CLASSES), *FLASK_CLASSES)
# While Rares for gold is on, every Magic and Rare gear drop shows from the start of the campaign up
# to this milestone (not included), so the first zones pay for a useful wand or sceptre. The default
# is area level 11, Freythorn (G1_12), the zone after The Hunting Grounds (area level 10), so the
# window covers Act 1 up to and including The Hunting Grounds. It is an area level rather than the
# zone id so that it resolves with any area data. campaign.rares.all_gear_until changes it.
DEFAULT_ALL_GEAR_UNTIL = 11
# The keys of the two ascension trials. NeverSink hides the low ones, which a campaign character needs.
TRIAL_KEYS = ("Djinn Barya", "Inscribed Ultimatum")
# The keys that open the chests at the end of a Trial of the Sekhemas. They drop inside the trial
# and are spent there, so they look like quest items and never like a top drop.
SANCTUM_KEYS = ("Bronze Key", "Silver Key", "Gold Key")
# While early_league is on, Rare gear of the kinds the campaign was still looking for at its end
# stays visible up to this Waystone Tier: the first maps are run in campaign gear.
EARLY_GEAR_MAX_TIER = 5
# In maps a rare kept only to sell for gold shows at this item level or above, or below it from
# this unidentified item tier up; magic gear below the crafting base item level shows only
# through the unidentified tier rules.
SELL_RARE_MIN_ITEM_LEVEL = 82
SELL_RARE_MIN_TIER = 2
# Classes whose drops the early league switch can raise.
EARLY_LEAGUE_CLASSES = (*CRAFTING_MATERIAL_CLASSES, "Map Fragments", "Misc Map Items", "Vault Keys", "Breachstones",
                        "Wombgifts", "Expedition Logbook", "Expedition Logbooks")
EXTRA_SECTIONS = {"jewels", "unidentified", "gems", "gold", "flasks_and_charms", "chance_bases", "crafting_bases"}
# Item class names as the game spells them. The game refuses to load a filter whose
# Class line names a class that does not exist. "Sanctum Relics" broke a filter this way;
# Sekhema relics are all "Relics", so only that class is named.
RELIC_CLASSES = ("Relics",)
JEWELLERY_CLASSES = ("Amulets", "Rings", "Belts")
# Breach rings and amulets (the B series of jewellery bases) are wanted whatever their mods.
BREACH_JEWELLERY = ("Breach Ring", "Refined Breach Ring", "Mnemonic Ring",
                    "Lament Amulet", "Portent Amulet", "Absent Amulet", "Corona Amulet")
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
# Crafting base breakpoints: the item levels where a class unlocks a new tier of a key modifier.
# Each class lists modifier id prefixes from the game data; see loot_policy_bases.class_breakpoints.
_RESISTANCES = ("FireResist", "ColdResist", "LightningResist", "ChaosResist")
_DEFENCE_PERCENT = ("LocalIncreasedEnergyShieldPercent", "LocalIncreasedEvasionRatingPercent",
                    "LocalIncreasedPhysicalDamageReductionRatingPercent", "LocalIncreasedArmourAndEnergyShield",
                    "LocalIncreasedArmourAndEvasion", "LocalIncreasedEvasionAndEnergyShield",
                    "LocalIncreasedArmourAndEvasionAndEnergyShield")
_DEFENCE_MIXES = ("EnergyShield", "Evasion", "Armour", "ArmourAndEnergyShield", "ArmourAndEvasion",
                  "EvasionAndEnergyShield")
_DEFENCE_AND_BASE = tuple(f"LocalIncreased{mix}AndBase" for mix in _DEFENCE_MIXES)
_DEFENCE_AND_LIFE = tuple(f"LocalIncreased{mix}AndLife" for mix in _DEFENCE_MIXES)
_PHYSICAL = ("LocalIncreasedPhysicalDamagePercent", "LocalIncreasedPhysicalDamagePercentAndAccuracyRating")
_SPELL_LEVELS = tuple(f"Global{element}SpellGemsLevel" for element in ("", "Fire", "Cold", "Lightning", "Chaos", "Physical"))
DEFAULT_BREAKPOINT_MODS = {
    "Body Armours": (*_DEFENCE_PERCENT, *_DEFENCE_AND_BASE, *_DEFENCE_AND_LIFE, *_RESISTANCES, "IncreasedLife"),
    "Helmets": (*_DEFENCE_PERCENT, *_DEFENCE_AND_LIFE, *_RESISTANCES, "IncreasedLife"),
    "Gloves": (*_DEFENCE_PERCENT, *_DEFENCE_AND_LIFE, *_RESISTANCES, "IncreasedLife"),
    "Boots": (*_DEFENCE_PERCENT, *_RESISTANCES, "IncreasedLife", "MovementVelocity"),
    "Shields": (*_DEFENCE_PERCENT[:-1], *_RESISTANCES, "AllResistances", "IncreasedLife"),
    "Bucklers": ("LocalIncreasedEvasionRatingPercent", "LocalIncreasedArmourAndEvasion", *_RESISTANCES, "IncreasedLife"),
    "Foci": ("LocalIncreasedEnergyShieldPercent", *_RESISTANCES, "GlobalSpellGemsLevel"),
    "Rings": (*_RESISTANCES, "AllResistances", "IncreasedLife"),
    "Amulets": (*_RESISTANCES, "AllResistances", "IncreasedLife"),
    "Wands": tuple(f"{family}Weapon" for family in _SPELL_LEVELS),
    "Staves": tuple(f"{family}TwoHandWeapon" for family in _SPELL_LEVELS),
    "Sceptres": ("GlobalMinionSpellSkillGemLevelWeapon",),
    "Bows": (*_PHYSICAL, "LocalAddedPhysicalDamage", "GlobalProjectileSkillGemLevelWeapon"),
    "Crossbows": (*_PHYSICAL, "LocalAddedPhysicalDamageTwoHand", "GlobalProjectileSkillGemLevelTwoHandWeapon"),
    "Spears": (*_PHYSICAL, "LocalAddedPhysicalDamage", "GlobalMeleeSkillGemLevelWeapon",
               "GlobalProjectileSkillGemLevelWeapon"),
    "One Hand Maces": (*_PHYSICAL, "LocalAddedPhysicalDamage", "GlobalMeleeSkillGemLevelWeapon"),
    **{name: (*_PHYSICAL, "LocalAddedPhysicalDamageTwoHand", "GlobalMeleeSkillGemLevelTwoHandWeapon")
       for name in ("Two Hand Maces", "Quarterstaves", "Talismans")},
}
# Greater and Perfect Orbs of Transmutation and Augmentation roll only modifiers of at least this level.
DEFAULT_CURRENCY_BREAKPOINTS = (
    {"item_level": 55, "label": "Greater Transmutation/Augmentation: modifiers of level 55+"},
    {"item_level": 70, "label": "Perfect Transmutation/Augmentation: modifiers of level 70+"},
)
# The crafting bench opens in Act 4, so campaign breakpoint bases start there.
DEFAULT_BREAKPOINT_FROM = "act:4"
# Magic bases rank above Normal ones: a magic base at a breakpoint is better crafting stock than a rare.
# Bases are crafted for other players too, so every class gets the same levels by default; the
# preferred group (the profile's own classes) can still be raised.
DEFAULT_BREAKPOINT_LEVELS = {"preferred": {"Magic": "valuable", "Normal": "detour"},
                             "other": {"Magic": "valuable", "Normal": "detour"}}
DEFAULT_KEEP_PER_FAMILY = 2
DEFAULT_NEAR_BEST = 0.9
# A breakpoint window shows bases from the item level of the breakpoint before its own.
DEFAULT_SLACK_BREAKPOINTS = 1
# Late in maps, Normal and Magic items of these classes below their top breakpoint are hidden.
DEFAULT_HIDE_BELOW_TOP = (*ARMOUR, "Shields", "Bucklers", "Foci", "Rings", "Amulets")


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


def _milestone(value: Any, path: str) -> None:
    if (type(value) is int and value > 0) or (isinstance(value, str) and value.strip()):
        return
    raise FilterError(f"{path} must be a positive area level or a milestone name.")


def _currency(value: Any, path: str) -> None:
    config = _object(value, path, {"always_show", "hide"})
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
        "gear_rarities", "hide_other_armour", "defence_colours",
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
    for flag in ("hide_other_armour", "defence_colours"):
        if flag in campaign and type(campaign[flag]) is not bool:
            raise FilterError(f"{path}.{flag} must be a boolean.")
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
        optional = {"before_action", "all_gear_until"} if field == "rares" else {"rarities"}
        rule = _object(campaign[field], f"{path}.{field}", {"action", *endpoints, *optional})
        if "all_gear_until" in rule:
            _milestone(rule["all_gear_until"], f"{path}.{field}.all_gear_until")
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
    "waystones", "tablets", "currency", "magic_tiers", "hide_below",
    "exceptional", "magic_classes", "keep_search", "rares_by_class", "collectables", "spell_levels",
    "magic_level", "rare_tiers", "rare_level", "always_show",
    "small_rares", "big_rares", "gold_large_stack", "socketables_hide_below", "orb_min_stack", "splinter_min_stack",
}
# What happens in maps to Normal, Magic and Rare gear that no other rule picked out. It is one
# setting for every band, so bands cannot override it.
OTHER_GEAR_ACTIONS = ("hide", "quiet")
# hide_below in a waystone band hides drops the base filter tiers below this level. quiet, the
# lowest shown level, hides nothing extra.
NO_EXTRA_HIDING = "quiet"
# Rare gear that no earlier rule picked out is sorted by its inventory size in maps. A base of at
# most this many cells (width times height in the game data) is small: rings, amulets, belts,
# gloves, boots, helmets, wands, daggers, claws, spears, staves and talismans. Anything bigger is
# big: in the game data that is 6 or 8 cells, such as body armours, one-handed axes, maces and
# swords, sceptres, foci, shields, bows, crossbows, quarterstaves and the two-handed weapons. No
# gear base takes exactly 5 cells; one would count as big.
SMALL_RARE_MAX_CELLS = 4
# The cheap orbs whose small stacks the mapping setting orb_min_stack hides. The Greater and
# Perfect orbs are worth more and are never hidden by stack size.
LOW_ORBS = ("Orb of Transmutation", "Orb of Augmentation")
# The cheap splinters whose small stacks the mapping setting splinter_min_stack hides. The
# Breachlord splinters ("Splinter of Xoph" and the like) and the Timeless splinters are left alone.
CHEAP_SPLINTERS = ("Breach Splinter", "Simulacrum Splinter", "Ritual Splinter", "Petition Splinter",
                   "Crescent Splinter", "Runic Splinter")
MAX_MIN_STACK = 100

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
    if "hide_below" in data:
        _choice(data["hide_below"], f"{path}.hide_below", SHOW_LEVELS)
    for field in ("magic_tiers", "rare_tiers"):
        for tier in _list(data.get(field, []), f"{path}.{field}"):
            _integer(tier, f"{path}.{field}", 1, 5)
    for field in ("magic_level", "rare_level"):
        if field in data:
            _choice(data[field], f"{path}.{field}", SHOW_LEVELS)
    if "rares_by_class" in data:
        for name, level in _object(data["rares_by_class"], f"{path}.rares_by_class", set(GEAR_CLASSES)).items():
            _choice(level, f"{path}.rares_by_class.{name}", SHOW_LEVELS)
    for field in ("small_rares", "big_rares"):
        if field in data:
            _choice(data[field], f"{path}.{field}", OTHER_GEAR_ACTIONS)
    if "gold_large_stack" in data:
        _integer(data["gold_large_stack"], f"{path}.gold_large_stack", 1, 1000000)
    if "socketables_hide_below" in data:
        _choice(data["socketables_hide_below"], f"{path}.socketables_hide_below", SHOW_LEVELS)
    for field in ("orb_min_stack", "splinter_min_stack"):
        if field in data:
            _integer(data[field], f"{path}.{field}", 1, MAX_MIN_STACK)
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


# The level below which drops the base filter tiers are hidden, by Waystone Tier band: T1-4
# entering the atlas and T5-10 ramping up hide nothing extra, T11-14 early endgame hides below
# notable, and T15 and T16, where most endgame drops come from, hide below detour.
BAND_HIDE_BELOW = (((5, 11), NO_EXTRA_HIDING), ((11, 15), "notable"), ((15, 16), "detour"), ((16, None), "detour"))
# From this Waystone Tier the shipped bands make late maps quieter: big rares are hidden, Runes,
# Soul Cores and Talismans the base filter tiers below notable are hidden, and single Orbs of
# Transmutation and Augmentation and splinter stacks below 5 are hidden.
LATE_MAPS_TIER = 11
LATE_MAPS_OVERRIDES = {"big_rares": "hide", "socketables_hide_below": "notable", "orb_min_stack": 3,
                       "splinter_min_stack": 5}
# The Gold stack size that counts as large rises with the tier: gold.large_stack (500) up to
# Waystone Tier 10, then 1000 from Tier 11 and 2000 from Tier 15.
BAND_GOLD_LARGE_STACK = ((11, 1000), (15, 2000))
# The worth cutoffs in Exalted Orbs that older settings used, by the level they started. An old
# hide floor becomes the level whose cutoff range holds it.
LEGACY_CUTOFFS = ((0.2, "notable"), (1.5, "detour"), (6, "valuable"), (40, "wanted"))


def _bands() -> list[dict]:
    """The shipped waystone bands: the level drops are hidden below, and the late map settings."""
    bands = []
    for (start, end), level in BAND_HIDE_BELOW:
        overrides: dict[str, Any] = {"hide_below": level}
        if start >= LATE_MAPS_TIER:
            overrides.update(LATE_MAPS_OVERRIDES)
        for tier, stack in BAND_GOLD_LARGE_STACK:
            if start >= tier:
                overrides["gold_large_stack"] = stack
        bands.append({"from": start, **({"to": end} if end else {}), "overrides": overrides})
    return bands


def default_shared_policy() -> dict:
    """The shared defaults used until the account saves its own settings."""
    return {
        "early_league": True,
        "signals_from": styles.DEFAULT_SIGNALS_FROM,
        "items": {},
        "campaign": {"jewellery": {"Rare": "detour", "Magic": "on_the_way"}},
        # Every character can use a Talisman's wolf form, so the first ones are shown up to
        # The Red Vale (area level 5); the window ends at area level 6, The Grim Tangle.
        "wanted": [{"class": "Talismans", "to": 6, "note": "Talisman for the wolf form"}],
        "mapping": {"waystones": {"relative_to_current": -1}, "other_gear": "hide",
                    "always_show": dict.fromkeys(MAPPING_ALWAYS_SHOW, True),
                    "tablets": {"rarities": ["Magic", "Rare"]}, "rares_by_class": {},
                    # Rares are picked up to sell for gold, so small ones stay shown quietly.
                    "small_rares": "quiet", "big_rares": "quiet", "bands": _bands()},
        "relics": {"rarities": list(RARITIES), "levels": {}, "hide_non_unique_sizes": []},
        "jewels": {"levels": {"Magic": "on_the_way", "Rare": "detour"}},
        # Unidentified high tier magic items are worth more than rare ones: a magic item has
        # fewer mods, so a high tier roll is easier to use or sell. Tiers 4 and 5 are top drops.
        "unidentified": {"rules": [
            {"item_tier": 5, "tier": "top", "rarities": ["Magic"]},
            {"item_tier": 4, "tier": "top", "rarities": ["Magic"]},
            {"item_tier": 5, "tier": "on_the_way", "rarities": ["Rare"]},
        ]},
        "gems": {"min_gem_level": 19},
        "gold": {"large_stack": 500, "quiet_from": "waystone:11", "hide_small_from": "waystone:15"},
        "flasks_and_charms": {"quality": 15, "hide_from": "waystone:6"},
        "crafting_bases": {
            "min_item_level": 82,
            "armour_implicits": ["movement speed", "spirit", "regenerate", "resistance", "maximum life",
                                 "attack speed", "cast speed", "critical", "level of"],
            # Unrestricted caster bases roll every element's spell levels; Chiming Staff is the user's pick.
            "add": ["Chiming Staff"],
            "breakpoints": [{"class": name, "mods": list(mods)} for name, mods in DEFAULT_BREAKPOINT_MODS.items()],
            "currency_breakpoints": [dict(row) for row in DEFAULT_CURRENCY_BREAKPOINTS],
            "breakpoint_levels": {group: dict(levels) for group, levels in DEFAULT_BREAKPOINT_LEVELS.items()},
            "keep_per_family": DEFAULT_KEEP_PER_FAMILY,
            "near_best": DEFAULT_NEAR_BEST,
            "slack_breakpoints": DEFAULT_SLACK_BREAKPOINTS,
            "hide_below_top": {"classes": list(DEFAULT_HIDE_BELOW_TOP)},
        },
        "reroll_bases": [{"class": "Boots", "target_mod": "MovementVelocity", "bands": [
            {"min_item_level": 65, "level": "on_the_way", "rare_level": "detour"},
            {"from": "waystone:16", "min_item_level": 82, "level": "detour", "rare_level": "wanted",
             "hide_lower_item_levels": True},
        ]}],
        "chance_bases": {
            "always_include": [dict(entry) for entry in CHANCE_BASES],
        },
        "jewellery": {
            "bases": {name: "wanted" for name in BREACH_JEWELLERY},
            # A chase mod makes the item top whatever its other mods are. The ring spell and
            # minion level mods come only from Breach rings; min_tier 1 accepts every tier,
            # and the game data has one tier of the spell mod on rings and none of the minion mod.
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
    relics = _object(value, path, {"rarities", "levels", "hide_non_unique_sizes"})
    for cells in _list(relics.get("hide_non_unique_sizes", []), f"{path}.hide_non_unique_sizes"):
        _integer(cells, f"{path}.hide_non_unique_sizes", 1, RELIC_MAX_CELLS)
    for rarity in _list(relics.get("rarities", []), f"{path}.rarities"):
        _choice(rarity, f"{path}.rarities", RARITIES)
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
        path = "policy.crafting_bases"
        config = _object(policy["crafting_bases"], path, {
            "min_item_level", "add", "remove", "armour_implicits", "from", "to", "breakpoints",
            "currency_breakpoints", "breakpoint_levels", "breakpoint_from", "breakpoints_in_campaign",
            "keep_per_family", "near_best", "hide_below_top", "slack_breakpoints",
        })
        if "slack_breakpoints" in config:
            _integer(config["slack_breakpoints"], f"{path}.slack_breakpoints", 0, 3)
        if "min_item_level" in config:
            _integer(config["min_item_level"], f"{path}.min_item_level", 1, 100)
        for endpoint in ("from", "to", "breakpoint_from"):
            if endpoint in config:
                _milestone(config[endpoint], f"{path}.{endpoint}")
        for field in ("add", "remove", "armour_implicits"):
            if field in config:
                _names(config[field], f"{path}.{field}")
        if "breakpoints_in_campaign" in config and type(config["breakpoints_in_campaign"]) is not bool:
            raise FilterError(f"{path}.breakpoints_in_campaign must be true or false.")
        if "keep_per_family" in config:
            _integer(config["keep_per_family"], f"{path}.keep_per_family", 1, 5)
        if "near_best" in config and (type(config["near_best"]) not in (int, float)
                                      or not 0 < config["near_best"] <= 1):
            raise FilterError(f"{path}.near_best must be a number above 0 and at most 1.")
        classes = []
        for index, row in enumerate(_list(config.get("breakpoints", []), f"{path}.breakpoints")):
            entry = _object(row, f"{path}.breakpoints[{index}]", {"class", "mods"})
            _names([entry.get("class")], f"{path}.breakpoints[{index}].class")
            if not _names(entry.get("mods"), f"{path}.breakpoints[{index}].mods"):
                raise FilterError(f"{path}.breakpoints[{index}].mods needs a modifier id prefix.")
            classes.append(entry["class"])
        if len(set(classes)) != len(classes):
            raise FilterError(f"{path}.breakpoints lists a class more than once.")
        for index, row in enumerate(_list(config.get("currency_breakpoints", []), f"{path}.currency_breakpoints")):
            entry = _object(row, f"{path}.currency_breakpoints[{index}]", {"item_level", "label"})
            _integer(entry.get("item_level"), f"{path}.currency_breakpoints[{index}].item_level", 1, 100)
            _names([entry.get("label")], f"{path}.currency_breakpoints[{index}].label")
        levels = _object(config.get("breakpoint_levels", {}), f"{path}.breakpoint_levels", {"preferred", "other"})
        for group, choices in levels.items():
            for rarity, level in _object(choices, f"{path}.breakpoint_levels.{group}", {"Magic", "Normal"}).items():
                _choice(level, f"{path}.breakpoint_levels.{group}.{rarity}", SHOW_LEVELS)
        if "hide_below_top" in config:
            hide = _object(config["hide_below_top"], f"{path}.hide_below_top", {"from", "classes"})
            if "from" in hide:
                _milestone(hide["from"], f"{path}.hide_below_top.from")
            _names(hide.get("classes", []), f"{path}.hide_below_top.classes")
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
        config = _object(policy["chance_bases"], "policy.chance_bases", {"always_include"})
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
        ("gems", {"min_gem_level"}, "min_gem_level", 100, None),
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
        if "bases" in section:
            _names(section["bases"], "policy.flasks_and_charms.bases")


def chance_includes(config: dict) -> dict[str, dict]:
    """The curated Orb of Chance bases by base name."""
    return {entry["base"]: entry for entry in config.get("always_include", [])}


# Before the list form, saved settings merged a base-to-Unique object over these defaults.
LEGACY_CHANCE_BASES = {"Heavy Belt": "Headhunter", "Utility Belt": "Mageblood"}


# Settings that priced drops before levels came from the base filter's tiers.
OBSOLETE_CURRENCY_KEYS = ("ladder", "hide_below", "quality_never_hide", "below_floor")
OBSOLETE_SECTION_KEYS = (("relics", "unique_detour_at"), ("chance_bases", "detour_at"),
                         ("chance_bases", "on_the_way_at"), ("gems", "lineage_wanted_at"))


def level_for_floor(floor: Any) -> str | None:
    """The hide_below level for an old hide floor in Exalted Orbs, or None when it hid nothing.

    A floor becomes the level whose old cutoff range holds it, so a floor of 2 Exalted Orbs (the
    old Waystone Tier 15 default, between the detour cutoff 1.5 and the valuable cutoff 6) hides
    below detour. A floor under the notable cutoff hides nothing extra.
    """
    if not isinstance(floor, dict) or floor.get("unit", "exalted") != "exalted":
        return None
    value = floor.get("value")
    if type(value) not in (int, float):
        return None
    return next((level for cutoff, level in reversed(LEGACY_CUTOFFS) if value >= cutoff), None)


def _migrate_mapping_section(section: dict, path: str, notes: list[str], band: bool) -> None:
    currency = section.get("currency")
    if isinstance(currency, dict):
        if "hide_below" in currency:
            floor = currency["hide_below"]
            level = level_for_floor(floor)
            if level is not None or band:
                section["hide_below"] = level or NO_EXTRA_HIDING
            notes.append(f"Converted {path}.currency.hide_below {json.dumps(floor, sort_keys=True)} to "
                         f"{path}.hide_below {section.get('hide_below', 'nothing extra')}.")
        for key in OBSOLETE_CURRENCY_KEYS:
            if key in currency:
                if key != "hide_below":
                    notes.append(f"Dropped {path}.currency.{key}: levels come from the base filter's tiers.")
                currency.pop(key)
        if not currency:
            section.pop("currency")
    for key in ("fragments", "uniques"):
        if key in section:
            section.pop(key)
            notes.append(f"Dropped {path}.{key}: levels come from the base filter's tiers.")


def migrate_settings(policy: Any, notes: list[str] | None = None) -> Any:
    """Bring older saved settings to the current form, in memory, and say what changed.

    A base-to-Unique always_include object becomes the list form. Price settings are gone:
    an Exalted Orb hide floor in a waystone band becomes a hide_below level (see
    level_for_floor), and the worth ladders, unique and chance base price cutoffs, lineage gem
    prices, price refresh and price confidence settings are dropped. Each change is added to
    notes. Loading never fails on an old file.
    """
    notes = [] if notes is None else notes
    if isinstance(policy, dict):
        for key in ("confidence", "price_refresh"):
            if key in policy:
                policy.pop(key)
                notes.append(f"Dropped {key}: filters no longer use prices.")
        campaign = policy.get("campaign")
        currency = campaign.get("currency") if isinstance(campaign, dict) else None
        if isinstance(currency, dict):
            for key in OBSOLETE_CURRENCY_KEYS:
                if key in currency:
                    currency.pop(key)
                    notes.append(f"Dropped campaign.currency.{key}: levels come from the base filter's tiers.")
            if not currency:
                campaign.pop("currency")
        mapping = policy.get("mapping")
        if isinstance(mapping, dict):
            _migrate_mapping_section(mapping, "mapping", notes, band=False)
            for index, band in enumerate(mapping.get("bands", []) if isinstance(mapping.get("bands"), list) else []):
                if isinstance(band, dict) and isinstance(band.get("overrides"), dict):
                    _migrate_mapping_section(band["overrides"], f"mapping.bands[{index}].overrides", notes, band=True)
        for section, key in OBSOLETE_SECTION_KEYS:
            if isinstance(policy.get(section), dict) and key in policy[section]:
                policy[section].pop(key)
                notes.append(f"Dropped {section}.{key}: levels come from the base filter's tiers.")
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
    shared = _object(policy, "shared policy", {"campaign", "mapping", "early_league", "signals_from", "items", "relics", "wanted",
                                               "jewellery", "reroll_bases"} | EXTRA_SECTIONS)
    if "campaign" in shared:
        _campaign(_object(shared["campaign"], "shared policy.campaign",
                          {"currency", "levels", "jewellery", "defence_colours"}))
    if "mapping" in shared:
        _mapping(shared["mapping"])
    if type(shared.get("early_league", True)) is not bool:
        raise FilterError("shared policy.early_league must be true or false.")
    if "signals_from" in shared:
        _choice(shared["signals_from"], "shared policy.signals_from", styles.SIGNAL_LEVELS)
    if "items" in shared:
        items = _object(shared["items"], "shared policy.items", set(shared["items"]) if isinstance(shared["items"], dict) else set())
        for name, level in items.items():
            _names([name], "shared policy.items")
            _choice(level, f"shared policy.items.{name}", styles.LEVEL_NAMES)
    if "relics" in shared:
        _relics(shared["relics"])
    if "wanted" in shared:
        _wanted(shared["wanted"])
    if "jewellery" in shared:
        _jewellery(shared["jewellery"])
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
    # YAML item levels, then the account's, then the profile's; item names ignore case.
    items = {name.casefold(): (name, level)
             for source in (styles.ITEM_LEVELS, shared.get("items", {}), overrides.get("items", {}))
             for name, level in source.items()}
    profile = {**overrides, "wanted": profile.get("wanted", []),
               **({"campaign": _overlay(overrides.get("campaign", {}), profile["campaign"])}
                  if "campaign" in profile else {})}
    effective = {
        "wanted": [*profile.get("wanted", []), *shared.get("wanted", [])],
        "early_league": profile.get("early_league", shared.get("early_league", True)),
        "signals_from": profile.get("signals_from", shared.get("signals_from", styles.DEFAULT_SIGNALS_FROM)),
        "items": dict(items.values()),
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
        shared_bases, profile_bases = shared.get("crafting_bases", {}), profile.get("crafting_bases", {})
        if "hide_below_top" in profile_bases:
            effective["crafting_bases"]["hide_below_top"] = {**shared_bases.get("hide_below_top", {}),
                                                             **profile_bases["hide_below_top"]}
        if "breakpoint_levels" in profile_bases:
            effective["crafting_bases"]["breakpoint_levels"] = {
                group: {**shared_bases.get("breakpoint_levels", {}).get(group, {}),
                        **profile_bases["breakpoint_levels"].get(group, {})}
                for group in DEFAULT_BREAKPOINT_LEVELS}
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
    if "wanted" in overrides:
        raise FilterError("Put wanted entries directly in the profile.")
    if "campaign" not in policy and "mapping" not in overrides:
        raise FilterError("policy needs a campaign or overrides.mapping section.")
    if "campaign" in policy:
        _campaign(_object(policy["campaign"], "policy.campaign", {
            "weapons", "offhand", "defence", "rares", "crafting", "gear_rarities", "hide_other_armour",
            "defence_colours",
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
                          ("exotic", "Exotic base"), ("early-maps", "Gear for the first maps"),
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
    rule = {
        "name": f"policy-{name}", "generated": True, "tier": tier, "kind": kind,
        "verdict": "ignore" if action == "hide" else verdict,
        "action": action, "match": match, "from": start, "to": end, "category": category, "rarity": rarity,
    }
    return {**rule, "style": rule_style(rule) if action != "hide" else {}, **fields}








def append_window_rule(slots: dict, key: tuple, rule: dict) -> None:
    """Extend identical adjacent rules within a stable position in the decision order."""
    series = slots.setdefault(key, [])
    if series and series[-1]["to"] == rule["from"] and all(
        series[-1].get(field) == value for field, value in rule.items() if field not in {"name", "from", "to"}
    ) and series[-1].keys() == rule.keys():
        series[-1]["to"] = rule["to"]
    else:
        series.append(rule)




def currency_rules(currency: dict, start: int, end: int | None, slots: dict) -> None:
    """The account's own currency choices: always_show entries with a level, then hide lists.

    Everything else falls through to the base filter, whose tiers set the level. always_show
    entries without a level are only kept from being hidden; see hide_exempt().
    """
    def add(priority: tuple, label: str, match: dict, **fields: Any) -> None:
        kind = "currency_hide" if label.startswith("hide-") else "currency_protected"
        append_window_rule(slots, (*priority, label),
                           make_rule(f"currency-{label}-{start}", match, start, end, kind=kind, **fields))

    always = currency.get("always_show", {"bases": list(CRAFTING_CURRENCY)})
    # The campaign never hides crafting materials by an explicit hide list.
    protected = {"Class": {"op": "!=", "values": list(CRAFTING_MATERIAL_CLASSES)}} if start == 1 else {}
    if "level" in always:
        for group, (field, keyword) in enumerate((("bases", "BaseType"), ("classes", "Class"))):
            if names := always.get(field):
                add((0, group), f"protected-{field}", {keyword: exact(names), "Rarity": "<= Rare"},
                    level=always["level"])
    for field, keyword in (("bases", "BaseType"), ("classes", "Class")):
        names = currency.get("hide", {}).get(field, [])
        if start == 1 and field == "classes":
            names = [name for name in names if name not in CRAFTING_MATERIAL_CLASSES]
        if names:
            match = {**(protected if field == "bases" else {}), keyword: exact(names), "Rarity": "<= Rare"}
            add((1, 0), f"hide-{field}", match, action="hide")


def mapping_settings_at(mapping: dict, tier: int) -> dict:
    for band in mapping.get("bands", []):
        if band["from"] <= tier < band.get("to", MAX_WAYSTONE_TIER + 1):
            return _overlay(mapping, band["overrides"])
    return mapping


def currency_windows(effective: dict) -> list[tuple[dict, int, int | None]]:
    windows: list[tuple[dict, int, int | None]] = []
    if "campaign" in effective:
        windows.append((effective["campaign"].get("currency", {}), 1, MAPS_AREA_LEVEL))
    if "mapping" in effective:
        mapping = effective["mapping"]
        for tier in range(1, MAX_WAYSTONE_TIER + 1):
            currency = mapping_settings_at(mapping, tier).get("currency", {})
            start = WAYSTONE_TIER_OFFSET + tier
            end = start + 1 if tier != MAX_WAYSTONE_TIER else None
            previous = windows[-1] if windows else None
            if previous is not None and previous[1] >= MAPS_AREA_LEVEL and previous[0] == currency:
                windows[-1] = currency, previous[1], end
            else:
                windows.append((currency, start, end))
    return windows


def hide_below_windows(effective: dict) -> list[tuple[int, int | None, str]]:
    """Area Level windows of the waystone bands that hide base filter drops below a level."""
    windows: list[tuple[int, int | None, str]] = []
    mapping = effective.get("mapping")
    if not mapping:
        return windows
    for tier in range(1, MAX_WAYSTONE_TIER + 1):
        level = mapping_settings_at(mapping, tier).get("hide_below", NO_EXTRA_HIDING)
        start = WAYSTONE_TIER_OFFSET + tier
        end = start + 1 if tier != MAX_WAYSTONE_TIER else None
        if level == NO_EXTRA_HIDING:
            continue
        if windows and windows[-1][1] == start and windows[-1][2] == level:
            windows[-1] = (windows[-1][0], end, level)
        else:
            windows.append((start, end, level))
    return windows


class HideExempt(NamedTuple):
    """What hide_below never hides at a waystone tier, and which part the user typed."""
    bases: tuple[str, ...]
    classes: tuple[str, ...]
    typed_bases: tuple[str, ...] = ()
    typed_classes: tuple[str, ...] = ()


def hide_exempt(mapping: dict, tier: int) -> HideExempt:
    """The currency always_show entries and the classes the always_show switches cover at a tier.

    The shipped settings have no currency always_show, so one in the merged settings is the
    user's own; without one the shipped CRAFTING_CURRENCY applies.
    """
    settings = mapping_settings_at(mapping, tier)
    typed = settings.get("currency", {}).get("always_show")
    bases = CRAFTING_CURRENCY if typed is None else tuple(typed.get("bases", ()))
    classes = () if typed is None else tuple(typed.get("classes", ()))
    switched = [name for key, (names, _) in MAPPING_ALWAYS_SHOW.items()
                if settings.get("always_show", {}).get(key, True) for name in names]
    return HideExempt(bases, (*classes, *switched), *(() if typed is None else (bases, classes)))


def mapping_rules(mapping: dict) -> list[dict]:
    if not mapping:
        return []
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
            # Tablets are rare drops, so a wanted one gets the full fill, sound, beam and icon: at
            # detour it was a grey label that looked like any other item.
            ranked = settings["tablets"]["rarities"] if "tablets" in settings else RARITIES
            for rarity in RARITIES[:-1]:
                add(2, f"tablets-{rarity.lower()}", {"Class": ["Tablet"], "Rarity": rarity}, "tablets",
                    action="show" if rarity in ranked else "hide",
                    level="wanted" if atlas else "quiet", rarity=rarity)
        # Extra sockets always show (loot_policy_bases.exceptional_rules); this switch adds quality.
        if collectables.get("crafting", True) and settings.get("exceptional"):
            for rarity in RARITIES[:-1]:
                add(5, f"exceptional-quality-{rarity.lower()}",
                    {"Corrupted": False, "Rarity": rarity, "Class": exact(sorted(SALVAGE_CLASSES)), "Quality": "> 20"},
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


def defence_match(mix: str) -> dict[str, str]:
    """The conditions of a defence mix such as armour/energy_shield: these defences and no other."""
    parts = mix.split("/")
    return {keyword: "> 0" if name in parts else "= 0" for name, keyword in DEFENCES.items()}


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
    # campaign.defence_colours is still accepted so saved settings load, but it has no effect: the
    # label's colour shows the type of drop, not the defence type.
    for index, (start, end, mixes) in enumerate(sorted(windows), 1):
        for mix in dict.fromkeys(mixes):
            match = {"Class": exact(ARMOUR), **defence_match(mix)}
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
        other_rares = {"Class": exact(CAMPAIGN_GEAR_CLASSES), "Rarity": "Rare"}
        if start > 1 and "before_action" in rares:
            add("early-other-rares", other_rares, rares["before_action"], "sell", 1, start,
                category="wanted_gear", level=levels["rares"], rarity="Rare")
        add("other-rares", other_rares, rares["action"], "sell", start, end,
            category="wanted_gear", level=levels["rares"], rarity="Rare")

    if campaign.get("hide_other_armour"):
        add("other-armour", {"Class": exact(ARMOUR), "Rarity": "<= Rare"}, action="hide")
    # The rest of the gear is hidden. Everything that is not gear falls through to the base filter.
    add("ignore", {"Class": exact(CAMPAIGN_GEAR_CLASSES), "Rarity": "<= Rare"}, "hide", "ignore")
    return _with_early_gold(rules, campaign, resolve, levels["rares"])


def early_gold_end(campaign: dict, resolve: Callable[[Any], int | None]) -> int | None:
    """The area level where the early all-gear window of Rares for gold ends, or None without one."""
    rares = campaign.get("rares")
    if not rares or rares.get("action") == "hide":
        return None
    end = resolve(rares.get("all_gear_until", DEFAULT_ALL_GEAR_UNTIL))
    if end is None or end <= 1:
        raise FilterError("policy.campaign.rares.all_gear_until needs a milestone after the start of the campaign.")
    # The campaign's rules end at the first map, and so does the window.
    return min(end, MAPS_AREA_LEVEL)


def _with_early_gold(rules: list[dict], campaign: dict, resolve: Callable[[Any], int | None],
                     level: str) -> list[dict]:
    """Insert the early all-gear rules of Rares for gold into the campaign's ordered rules.

    Every Magic and Rare gear drop shows at the rares level until the window ends. The rules go
    after the leading campaign rules that already show at that level or higher (the chosen weapons
    and off-hands, the armour windows and the salvage rules), so those keep their level, and ahead
    of every hide, minimal and lower rule, so the window wins over them.
    """
    end = early_gold_end(campaign, resolve)
    if end is None:
        return rules
    rank = SHOW_LEVELS.index(level)
    early = [make_rule(f"early-all-gear-{rarity.lower()}",
                       {"Class": exact(CAMPAIGN_GEAR_CLASSES), "Rarity": rarity}, 1, end,
                       verdict="sell", category="wanted_gear", level=level, rarity=rarity)
             for rarity in ("Magic", "Rare")]
    at = next((index for index, rule in enumerate(rules)
               if rule["action"] != "show" or SHOW_LEVELS.index(rule["tier"]) < rank), len(rules))
    return [*rules[:at], *early, *rules[at:]]


def early_maps_rules(campaign: dict, resolve: Callable[[Any], int | None]) -> list[dict]:
    """The campaign's last gear choice, Rare only, carried into the first maps of a new league."""
    last = MAPS_AREA_LEVEL - 1
    rare_gear = "Rare" in campaign.get("gear_rarities", RARITIES)
    jewellery = JEWELLERY_CLASSES if "Rare" in campaign.get("jewellery", {}) else None
    chosen = (campaign.get("weapons"), campaign.get("offhand")) if rare_gear else ()
    matches = [{"Class": exact(classes)} for classes in (*chosen, jewellery) if classes]
    for defence in campaign.get("defence", []) if rare_gear else ():
        start = resolve(defence["from"]) if "from" in defence else 1
        end = resolve(defence["to"]) if "to" in defence else MAPS_AREA_LEVEL
        if start <= last < end:
            matches += [{"Class": exact(ARMOUR), **defence_match(mix)} for mix in dict.fromkeys(defence["allow"])]
    return [make_rule(f"early-maps-gear-{index}", {**match, "Rarity": "Rare"}, MAPS_AREA_LEVEL,
                      WAYSTONE_TIER_OFFSET + EARLY_GEAR_MAX_TIER + 1, category="wanted_gear", rarity="Rare", kind="early_maps")
            for index, match in enumerate(matches, 1)]


def _mod_pattern(text: str) -> re.Pattern:
    return re.compile(re.escape(text).replace(r"\#", r"(?:\(?[\d.-]+\)?)").replace(r"\*", r"[^\n]+"), re.I)


def unambiguous_affixes(accepted: set[str], candidates: set[str]) -> set[str]:
    """One affix must not satisfy two names in the count, or a rejected name."""
    return {name for name in accepted if not any(
        name.casefold() in other.casefold() and name.casefold() != other.casefold()
        for other in candidates | accepted
    )}


# The modifier families of each jewellery base for the current game data. Every preview builds the
# filter twice and each build asked for the same few hundred families; the game data object is
# replaced when RePoE changes, which drops this cache. Callers only read the families.
_MOD_FAMILIES: dict[str, Any] = {"data": None, "families": {}}
_MOD_FAMILIES_LOCK = threading.Lock()


def _mod_families(data, name: str) -> list:
    with _MOD_FAMILIES_LOCK:
        if _MOD_FAMILIES["data"] is not data:
            _MOD_FAMILIES.update(data=data, families={})
        cache = _MOD_FAMILIES["families"]
        if name in cache:
            return cache[name]
    try:
        families = data.mods_for_base(name)["families"]
    except (FileNotFoundError, KeyError):
        families = []
    with _MOD_FAMILIES_LOCK:
        if _MOD_FAMILIES["data"] is data:
            _MOD_FAMILIES["families"][name] = families
    return families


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
        families = _mod_families(data, name) if config["wanted_mods"] else []
        all_names = {tier["name"] for family in families for tier in family["tiers"] if tier["name"]}
        for entry_index, original in enumerate(config["wanted_mods"], 1):
            entry = {**original, "entry": entry_index}
            if entry["class"] != item_class:
                continue
            pattern = _mod_pattern(entry["text"])
            if entry.get("source") == "breach":
                if name not in BREACH_JEWELLERY:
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
        # A chase mod makes the item top whatever else it rolled, so it is checked first.
        chase = {(affix, level) for entry, affix, level in selected if entry.get("chase")}
        choices = [("top", [affix], 1, level) for affix, level in sorted(chase)]
        if item_class == "Amulets":
            skills = [(affix, level) for entry, affix, level in selected if "Skills" in entry["text"]]
            spirit = [(affix, level) for entry, affix, level in selected if entry["text"] == "+# to Spirit"]
            choices.extend(("wanted", [a, b], 2, max(x, y)) for a, x in skills for b, y in spirit if a != b)
        pool = sorted({affix for _, affix, _ in selected})
        # A wanted modifier never lowers a base below its own level: a Breach ring stays wanted.
        base_rank = SHOW_LEVELS.index(config["bases"][name]) if name in config["bases"] else 0
        for tier, count in reversed(tuple(config["counts"].items())):
            if len(pool) >= count and SHOW_LEVELS.index(tier) >= base_rank:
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
    # Lineage gems take NeverSink's gems->lineage tiers from the base filter.
    if gems:
        # An uncut gem's worth is its own level. An item level of 19 is every gem dropped in maps.
        leveled = {"Class": exact(("Uncut Skill Gems", "Uncut Spirit Gems"))}
        add("uncut-gems-top", {**leveled, "GemLevel": f">= {TOP_GEM_LEVEL}"}, "gems", "top")
        add("uncut-gems-high", {**leveled, "GemLevel": f">= {gems.get('min_gem_level', 19)}"}, "gems", "valuable")
    # Gems keep the base filter's look unless the campaign asks for another level.
    campaign_level = effective.get("campaign", {}).get("levels", {}).get("gems", "on_the_way")
    if campaign_level != "on_the_way":
        add("all-gems-campaign", {"Class": ["Gem"]}, "gems", campaign_level, 1, MAPS_AREA_LEVEL)
    if gold := effective["gold"]:
        quiet_from = resolve(gold["quiet_from"]) if "quiet_from" in gold else None
        # From hide_small_from on, stacks below large_stack are hidden: the game has no Minimal blocks.
        hide_from = resolve(gold["hide_small_from"]) if "hide_small_from" in gold else None
        large_stack = gold_large_stacks(gold, effective.get("mapping") or {})
        edges = sorted({1, *(edge for edge in (quiet_from, hide_from) if edge), *large_stack})
        parts = []
        for index, start in enumerate(edges):
            end = edges[index + 1] if index + 1 < len(edges) else None
            late = quiet_from is not None and start >= quiet_from
            small = "hidden" if hide_from is not None and start >= hide_from else "quiet" if late else "on_the_way"
            stack = next(value for edge, value in reversed(large_stack.items()) if edge <= start)
            parts.append((start, end, small, "on_the_way" if late else "detour", stack))
        for start, end, small, large, stack in parts:
            match = {"BaseType": exact(["Gold"])}
            add(f"gold-large-{start}", {**match, "StackSize": f">= {stack}"}, "currency", large, start, end, kind="gold")
            if small == "hidden":
                add(f"gold-small-{start}", match, "currency", "hidden", start, end, kind="gold", action="hide")
            else:
                add(f"gold-small-{start}", match, "currency", small, start, end, kind="gold")
    else:
        add("gold", {"BaseType": exact(["Gold"])}, "currency", "quiet", kind="gold")
    if "campaign" in effective:
        # In the first two acts a slot is often still empty, and any ring, amulet or belt fills it.
        act_3 = resolve("act:3")
        add("campaign-first-jewellery", {"Class": exact(JEWELLERY_CLASSES), "Rarity": "Normal"},
            "wanted_gear", "on_the_way", 1, act_3)
        add("campaign-normal-jewellery", {"Class": exact(("Rings", "Amulets")), "Rarity": "Normal"},
            "wanted_gear", "quiet", act_3, MAPS_AREA_LEVEL)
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
                    # A better flask replaces the one before it. Every charm does something else.
                    ladder = "Flask" in item_class
                    start = base["dropLevel"] if ladder else 1
                    better = bases[index + 1]["dropLevel"] if ladder and index + 1 < len(bases) else MAPS_AREA_LEVEL
                    end = min(MAPS_AREA_LEVEL, better)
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
            # The hide names the known flask and charm classes exactly, so a class that a new game
            # version adds and that merely contains "Flask" or "Charm" is left to the base filter.
            add("flasks-hide", {"Class": exact(FLASK_CLASSES), "Rarity": "<= Rare"}, "flasks_and_charms", "hidden",
                resolve(flasks["hide_from"]), action="hide")
    # Uniques take NeverSink's unique tiers from the base filter unless the campaign asks for more.
    uniques = effective.get("campaign", {}).get("levels", {}).get("unique", "on_the_way")
    if uniques not in {"quiet", "on_the_way"}:
        add("campaign-unique", {"Rarity": "Unique"}, "unique", uniques, 1, MAPS_AREA_LEVEL)
    return rules


def gold_large_stacks(gold: dict, mapping: dict) -> dict[int, int]:
    """The smallest large Gold stack from each Area Level where it changes, starting at 1.

    The campaign uses gold.large_stack (500 by default). In maps a band's gold_large_stack
    replaces it, so the threshold can rise with the Waystone Tier.
    """
    stacks = {1: gold.get("large_stack", 500)}
    previous = stacks[1]
    for tier in range(1, MAX_WAYSTONE_TIER + 1) if mapping else ():
        stack = mapping_settings_at(mapping, tier).get("gold_large_stack", gold.get("large_stack", 500))
        if stack != previous:
            stacks[WAYSTONE_TIER_OFFSET + tier] = previous = stack
    return stacks


def _big_gear(game, classes: list[str]) -> tuple[list[str], dict[str, list[str]]]:
    """Gear classes whose every base is big, and the big bases of classes that also have small ones."""
    sizes: dict[str, dict[str, int]] = {}
    for base in game.bases if game is not None else ():
        if base["itemClass"] in classes and not base["name"].startswith("["):
            sizes.setdefault(base["itemClass"], {})[base["name"]] = base["width"] * base["height"]
    whole, mixed = [], {}
    for item_class, bases in sorted(sizes.items()):
        big = sorted(name for name, cells in bases.items() if cells > SMALL_RARE_MAX_CELLS)
        if len(big) == len(bases):
            whole.append(item_class)
        elif big:
            mixed[item_class] = big
    return whole, mixed


def rare_size_rules(mapping: dict, game) -> list[dict]:
    """Rare gear that no earlier rule picked out, quiet or hidden by its inventory size in maps.

    Rares are picked up to sell for gold. Small ones (at most SMALL_RARE_MAX_CELLS cells) fit
    many to an inventory, so they stay shown quietly; big ones fill it, so late maps hide them.
    mapping.small_rares and mapping.big_rares choose quiet or hide per band; an unset one leaves
    those rares to other_gear. These rules come after every rule that shows a Rare for a better
    reason: wanted gear, crafting and breakpoint bases, rares_by_class, extra sockets, jewellery,
    unidentified tiers and the early league gear. Jewels have their own levels and are not
    included. Without game data every rare counts as small.
    """
    if not mapping:
        return []
    classes = sorted(GEAR_CLASSES - {"Jewels"})
    whole, mixed = _big_gear(game, classes)
    big = [*([{"Class": exact(whole), "Rarity": "Rare"}] if whole else []),
           *([{"Class": exact(sorted(mixed)), "BaseType": exact(sorted(name for names in mixed.values() for name in names)),
               "Rarity": "Rare"}] if mixed else [])]
    other = "hide" if mapping.get("other_gear", "hide") == "hide" else "quiet"
    # A shown rare must be worth its gold: item level SELL_RARE_MIN_ITEM_LEVEL or more, or an
    # unidentified tier of SELL_RARE_MIN_TIER or more. Other rares fall through to other_gear.
    worth = ({"ItemLevel": f">= {SELL_RARE_MIN_ITEM_LEVEL}"}, {"UnidentifiedItemTier": f">= {SELL_RARE_MIN_TIER}"})
    slots: dict = {}
    for tier in range(1, MAX_WAYSTONE_TIER + 1):
        settings = mapping_settings_at(mapping, tier)
        if "small_rares" not in settings and "big_rares" not in settings:
            continue
        start = WAYSTONE_TIER_OFFSET + tier
        end = start + 1 if tier < MAX_WAYSTONE_TIER else None
        for size, matches in (("big", big), ("small", [{"Class": exact(classes), "Rarity": "Rare"}])):
            action = settings.get(f"{size}_rares", other)
            for index, match in enumerate(matches):
                if action == "hide":
                    append_window_rule(slots, (size, index, 0), make_rule(
                        f"mapping-rares-{size}-{index}-{tier}", match, start, end, action="hide",
                        verdict="sell", category="wanted_gear", rarity="Rare", kind="rare_size"))
                    continue
                for part, gate in enumerate(worth):
                    append_window_rule(slots, (size, index, part), make_rule(
                        f"mapping-rares-{size}-{index}-{('ilvl', 'tier')[part]}-{tier}", {**match, **gate}, start, end,
                        action="minimal", verdict="sell", category="wanted_gear", rarity="Rare", kind="rare_size"))
    return [rule for key in sorted(slots, key=lambda key: (key[0] != "big", key[1:])) for rule in slots[key]]


def late_map_hides(mapping: dict, socketables: dict[str, str] | None = None) -> list[dict]:
    """Hide small stacks of cheap orbs and splinters, and low tier socketables, per waystone band.

    orb_min_stack and splinter_min_stack hide stacks of LOW_ORBS and CHEAP_SPLINTERS smaller
    than the minimum; 1 hides nothing. socketables_hide_below hides Runes, Soul Cores, Talismans
    and Idols whose base filter tier (socketables, the NeverSink level of each base) is below that
    level, although the always_show switch keeps socketables from hide_below. The account's own
    currency always_show entries are never hidden here, and the rules come after wanted entries,
    item levels and currency always_show entries with a level, which therefore still win.
    """
    if not mapping:
        return []
    rank = styles.LEVEL_NAMES.index
    slots: dict = {}
    for tier in range(1, MAX_WAYSTONE_TIER + 1):
        settings = mapping_settings_at(mapping, tier)
        exempt = hide_exempt(mapping, tier)
        typed_bases = {name.casefold() for name in exempt.typed_bases}
        typed_classes = {name.casefold() for name in exempt.typed_classes}
        start = WAYSTONE_TIER_OFFSET + tier
        end = start + 1 if tier < MAX_WAYSTONE_TIER else None

        def kept(names, item_class: str) -> list[str]:
            if item_class.casefold() in typed_classes:
                return []
            return [name for name in names if name.casefold() not in typed_bases]

        for field, label, names in (("orb_min_stack", "orbs", LOW_ORBS), ("splinter_min_stack", "splinters", CHEAP_SPLINTERS)):
            minimum = settings.get(field, 1)
            if minimum > 1 and (bases := kept(names, CURRENCY)):
                append_window_rule(slots, (0, label), make_rule(
                    f"maps-small-{label}-{tier}", {"BaseType": exact(bases), "StackSize": f"< {minimum}"}, start, end,
                    action="hide", kind="currency_hide"))
        level = settings.get("socketables_hide_below", NO_EXTRA_HIDING)
        low = sorted(name for name, found in (socketables or {}).items() if rank(found) < rank(level))
        if low and (bases := kept(low, SOCKETABLE_CLASSES[0])):
            append_window_rule(slots, (1, "socketables"), make_rule(
                f"maps-low-socketables-{tier}", {"Class": exact(SOCKETABLE_CLASSES), "BaseType": exact(bases)},
                start, end, action="hide", category="socketables", kind="socketable_hide"))
    return [rule for key in sorted(slots) for rule in slots[key]]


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

    Quiet rules and hiding fallbacks are preceded by an on-the-way copy limited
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
        if rule["tier"] == "quiet" or (rule["tier"] == "hidden" and rule.get("kind") in ("mapping_fallback", "currency")):
            gates = [line for line in rule_block(rule, None, None).conditions if line.keyword == "Class"]
            rarity = rule["match"].get("Rarity")
            rarity = rarity if rarity in RARITIES else "Normal"
            for key, names in classes.items():
                covered = [name for name in names if all(condition_holds(line, FilterItem(name, "")) for line in gates)]
                for start, end in windows[key] if covered else ():
                    span = _overlap(rule["from"], rule["to"], start, end)
                    if span is None:
                        continue
                    out.append(make_rule(
                        f"always-{key}-{rule['name'].removeprefix('policy-')}-{span[0]}",
                        {**rule["match"], "Class": exact(covered)}, *span, category=MAPPING_ALWAYS_SHOW[key][1],
                        rarity=rarity, kind="always_show"))
        out.append(rule)
    for key, names in classes.items():
        if key in ALWAYS_SHOWN_BY_BASE_TIERS:
            # The base filter's tiers set their level; restyling keeps them from being hidden.
            continue
        for start, end in windows[key] if names else ():
            # Uniques of these classes take NeverSink's Unique tiers.
            out.append(make_rule(f"always-{key}-{start}", {"Class": exact(names), "Rarity": "<= Rare"}, start, end,
                                 category=MAPPING_ALWAYS_SHOW[key][1], kind="always_show"))
    return out


def chance_rules(config: dict, game, catalogue: Callable | None = None) -> list[dict]:
    """The account's own Orb of Chance bases, shown from the item level their Unique drops at.

    NeverSink's chancing tiers in the base filter cover every other chance base.
    """
    entries = (config or {}).get("always_include", [])
    if not entries or game is None:
        return []
    try:
        uniques = catalogue() if catalogue is not None else []
    except Exception:
        # The Unique library is optional; the base's own drop level still applies.
        uniques = []
    drops = {row["name"].casefold(): row.get("dropLevel") or 0 for row in uniques if row.get("name")}
    by_level: dict[int, list[str]] = {}
    for entry in entries:
        base = game.base(entry["base"])
        if base is None:
            continue
        level = max(base["dropLevel"], drops.get(entry["unique"].casefold(), 0))
        by_level.setdefault(level, []).append(base["name"])
    return [make_rule(f"chance-{level}", {"BaseType": exact(sorted(set(names))), "Rarity": "Normal", "Corrupted": False,
                                         "ItemLevel": f">= {level}"}, 1, None,
                      category="crafting_bases", level="detour", kind="chance")
            for level, names in sorted(by_level.items())]


def item_rules(items: dict[str, str], game) -> list[dict]:
    """Per-item levels from loot_types.yaml and the settings, ahead of the base filter's tiers."""
    groups: dict[tuple[str, str], list[str]] = {}
    for name, level in items.items():
        info = game.base(name) if game is not None else None
        if game is not None and game.base_names and info is None:
            continue
        category = styles.item_category(info["itemClass"] if info else None, name)
        groups.setdefault((level, category), []).append(info["name"] if info else name)
    return [make_rule(f"item-{level}-{category}", {"BaseType": exact(sorted(names)), "Rarity": "<= Rare"}, 1, None,
                      action="hide" if level == "hidden" else "show", category=category, level=level, kind="item")
            for (level, category), names in sorted(groups.items(), key=lambda pair: (
                -styles.LEVEL_NAMES.index(pair[0][0]), pair[0][1]))]


def exotic_rules(exotic: dict[str, list[str]], effective: dict, disabled: set[int]) -> list[dict]:
    """Show the gear bases the base filter is worth stopping for, ahead of the rules for their class.

    Maps whose hide_below or high tier switch excludes them decide them like any other gear.
    """
    mapping = effective.get("mapping", {})
    start, end = 1 if "campaign" in effective else MAPS_AREA_LEVEL, None if mapping else MAPS_AREA_LEVEL
    rules = []
    for level, bases in exotic.items() if start != end else ():
        below = {tier for tier in range(1, MAX_WAYSTONE_TIER + 1) if styles.LEVEL_NAMES.index(level) < styles.LEVEL_NAMES.index(
            mapping_settings_at(mapping, tier).get("hide_below", NO_EXTRA_HIDING))}
        rules += mapping_collectable_rules([
            make_rule(f"exotic-{level}-{rarity.lower()}", {"BaseType": exact(sorted(set(bases))), "Rarity": rarity}, start, end,
                      category="high_tier_or_exceptional", level=level, rarity=rarity, kind="exotic")
            for rarity in RARITIES[:-1]], disabled | below)
    return rules


def rules_for(effective: dict, resolve: Callable, catalogue=None, game=None,
              exotic: dict[str, list[str]] | None = None,
              socketables: dict[str, str] | None = None) -> list[dict]:
    """The ordered policy rules. socketables maps Rune, Soul Core and Talisman bases to the level of
    their tier in the base filter, for the mapping setting socketables_hide_below."""
    from .loot_policy_bases import (breakpoint_rules, breakpoint_table, breakpoint_windows, crafting_rules,
                                    exceptional_rules, hide_below_top_rules, reroll_rules)

    slots: dict = {}
    for config, start, end in currency_windows(effective):
        currency_rules(config, start, end, slots)
    currency_overrides = [rule for key in sorted(slots) for rule in slots[key]]
    # After the account's own currency choices, so a shard given a level there still shows.
    shard_hides = [make_rule("maps-cheap-shards", {"BaseType": exact(list(CHEAP_SHARDS))}, MAPS_AREA_LEVEL, None,
                             action="hide", kind="currency_hide")]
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
    sanctum_keys = [make_rule("sanctum-keys", {"BaseType": exact(SANCTUM_KEYS)}, 1, None,
                              category="quest", level="detour")]
    essentials = sanctum_keys if campaign_settings is None else [
        # Every uncut gem is a pickup in the campaign, so it is wanted.
        make_rule("campaign-uncut-gems", {"Class": exact(UNCUT_GEM_CLASSES)}, 1, MAPS_AREA_LEVEL,
                  category="gems", level="wanted"),
        # The ascension trial entries are errands, like quest items, not loot.
        make_rule("campaign-trial-keys", {"BaseType": exact(TRIAL_KEYS)}, 1, MAPS_AREA_LEVEL,
                  category="quest", level="detour"),
        *sanctum_keys,
    ]
    items = item_rules(effective.get("items", {}), game)
    weapon_highlights = campaign_weapon_rules(campaign_settings, game) if campaign_settings is not None else []
    relic_uniques = []
    # Unique relics take NeverSink's Unique tiers unless the settings choose a level.
    if level := effective["relics"].get("levels", {}).get("Unique"):
        relic_uniques.append(make_rule("relics-unique", {"Class": exact(RELIC_CLASSES), "Rarity": "Unique"}, 1, None,
                                       category="relics", rarity="Unique",
                                       level="on_the_way" if level == "quiet" else level))
    extras = _extra_rules(effective, resolve, game)
    chances = chance_rules(effective["chance_bases"], game, catalogue)
    rerolls, reroll_hides = reroll_rules(effective["reroll_bases"], resolve, game)
    crafts = crafting_rules(effective["crafting_bases"], effective.get("campaign", {}), game, resolve)
    disabled = mapping_disabled_tiers(mapping)
    relics = mapping_collectable_rules(relic_rules(effective["relics"], game), disabled["relics"])
    jewellery = jewellery_rules(effective["jewellery"], game)
    # Breach selectors use distinct rule names and do not affect ordinary amulet or ring affixes.
    jewellery = [piece for rule in jewellery for piece in (
        mapping_collectable_rules([rule], disabled["breach"])
        if set(rule["match"]["BaseType"]["values"]).intersection(BREACH_JEWELLERY) else [rule]
    )]
    crafts = mapping_collectable_rules(crafts, disabled["crafting"])
    # Breakpoint crafting bases come after every rule that shows such an item for a better reason,
    # and before the campaign's own gear rules, which they may raise but never lower.
    bases_config = effective["crafting_bases"]
    table = breakpoint_table(bases_config, game)
    windows = breakpoint_windows(bases_config, game, resolve, campaign=campaign_settings is not None,
                                 mapping=bool(mapping), table=table)
    breakpoints = mapping_collectable_rules(
        breakpoint_rules(windows, bases_config, campaign_settings or {}, game), disabled["crafting"])
    crafting_hides = mapping_collectable_rules(
        hide_below_top_rules(bases_config, table, resolve) if mapping else [], disabled["crafting"])
    rerolls = mapping_collectable_rules(rerolls, disabled["reroll"])
    reroll_hides = mapping_collectable_rules(reroll_hides, disabled["reroll"])
    extras = [piece for rule in extras for piece in (
        mapping_collectable_rules([rule], disabled["jewels"]) if rule["name"].startswith("policy-jewels-") else
        mapping_collectable_rules([rule], disabled["high_tier"]) if rule["kind"] == "unidentified" else [rule]
    )]
    # Top jewellery comes before every rule that would give it a lower level.
    top_jewellery = [rule for rule in jewellery if rule["tier"] == "top"]
    jewellery = [rule for rule in jewellery if rule["tier"] != "top"]
    early_gear = (early_maps_rules(campaign_settings, resolve)
                  if campaign_settings is not None and mapping and effective.get("early_league") else [])
    # Extra-socket gear shows ahead of every rule that could hide or quiet it, behind only the
    # rules that also give it the top level.
    exceptional_sockets = exceptional_rules()
    top_items = [rule for rule in items if rule["action"] == "show" and rule["tier"] == "top"]
    items = [rule for rule in items if rule not in top_items]
    # Drops nothing here decides fall through to the base filter, whose tiers set their level.
    rules = [*quests, *essentials, *top_items, *exceptional_sockets, *items, *top_jewellery, *wanted,
             *relic_uniques, *relics,
             *mapping_spell_rules(mapping, game), *jewellery, *currency_overrides, *shard_hides,
             *late_map_hides(mapping, socketables),
             *exotic_rules(exotic or {}, effective, disabled["high_tier"]),
             *crafts, *chances, *rerolls, *weapon_highlights, *mapping_rules(mapping),
             *extras, *breakpoints, *campaign, *reroll_hides, *crafting_hides, *early_gear,
             *rare_size_rules(mapping, game), *(
        make_rule(f"mapping-other-gear-{rarity.lower()}", {"Class": exact(sorted(GEAR_CLASSES)), "Rarity": rarity},
                  MAPS_AREA_LEVEL, None, kind="mapping_fallback", category="wanted_gear", rarity=rarity,
                  action="hide" if mapping.get("other_gear", "hide") == "hide" else "minimal")
        for rarity in RARITIES[:-1])]
    rules = always_show_rules(rules, always, game)
    # One level scale and one signals_from setting for every rule: the alert sound, beam and
    # minimap icon come with the level, never with the kind of rule.
    signals_from = effective.get("signals_from", styles.DEFAULT_SIGNALS_FROM)
    for rule in rules:
        if rule["action"] != "hide":
            rule["style"] = rule_style(rule, signals_from)
    return rules


def rule_style(rule: dict, signals_from: str = styles.DEFAULT_SIGNALS_FROM) -> dict[str, str]:
    """The look of a shown rule: its type at its level, or the extra-socket look for such top gear."""
    if rule.get("kind") == "exceptional" and rule["tier"] == "top":
        return styles.exceptional_style()
    return styles.filter_style(rule["category"], rule["tier"], rule["rarity"], signals_from)


def decision_blocks(rules: list[dict]) -> list[tuple[dict, Block]]:
    # Import here because the plan compiler itself consumes the decision table.
    from .filter_store import rule_block

    return [(rule, rule_block(rule, rule["from"], rule["to"])) for rule in rules]




def policy_decision(decisions: list[tuple[dict, Block]], item: FilterItem) -> dict | None:
    """Return the first decision for the item, or None if the base filter decides."""
    for rule, block in decisions:
        if block_matches(block, item)[0]:
            return rule
    return None
