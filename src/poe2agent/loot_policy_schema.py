"""JSON Schema for the shared settings and each plan's loot policy."""

from __future__ import annotations

from copy import deepcopy
from functools import cache
from itertools import combinations

from jsonschema import Draft202012Validator

from . import loot_policy as policy
from .filters import FilterError, RARITIES
from .library import MAX_WAYSTONE_TIER

TEXT = {"type": "string", "minLength": 1}
BOOL = {"type": "boolean"}
MILESTONE = {"anyOf": [{"type": "integer", "minimum": 1}, TEXT]}


def choice(values):
    return {"enum": list(values)}


def integer(minimum, maximum):
    return {"type": "integer", "minimum": minimum, "maximum": maximum}


def array(items):
    return {"type": "array", "items": items}


def obj(properties, *required):
    return {"type": "object", "properties": properties, "additionalProperties": False,
            **({"required": list(required)} if required else {})}


def record(values):
    return {"type": "object", "propertyNames": TEXT, "additionalProperties": values}


LEVEL = choice(policy.SHOW_LEVELS)
UNIQUE_LEVEL = choice(level for level in policy.SHOW_LEVELS if level != "quiet")
RARITY = choice(RARITIES)
NAMES = array(TEXT)
DEFENCE_MIX = choice("/".join(parts) for count in range(1, len(policy.DEFENCES) + 1)
                     for parts in combinations(policy.DEFENCES, count))
WINDOW = {"from": MILESTONE, "to": MILESTONE}
ITEM_LEVEL = integer(1, 100)
WANTED = array({
    **obj({**{key: TEXT for key in ("base", "class", "unique", "currency")}, "rarity": RARITY,
           "min_item_level": ITEM_LEVEL, **WINDOW, "note": {"type": "string"}}),
    "oneOf": [{"required": [key]} for key in ("base", "class", "unique", "currency")],
})
CURRENCY = obj({
    "always_show": obj({"bases": NAMES, "classes": NAMES, "level": LEVEL}),
    "hide": obj({"bases": NAMES, "classes": NAMES}),
})
MAPPING_VALUES = {
    "waystones": {
        **obj({"min_tier": integer(1, MAX_WAYSTONE_TIER),
               "relative_to_current": integer(1 - MAX_WAYSTONE_TIER, MAX_WAYSTONE_TIER - 1)}),
        "oneOf": [{"required": [key]} for key in ("min_tier", "relative_to_current")],
    },
    "tablets": obj({"rarities": array(RARITY)}, "rarities"),
    "hide_below": LEVEL,
    "currency": CURRENCY,
    "magic_tiers": array(integer(1, 5)),
    "magic_level": LEVEL,
    "rare_tiers": array(integer(1, 5)),
    "rare_level": LEVEL,
    "magic_classes": NAMES,
    "always_show": obj(dict.fromkeys(policy.MAPPING_ALWAYS_SHOW, BOOL)),
    "rares_by_class": obj(dict.fromkeys(sorted(policy.GEAR_CLASSES), LEVEL)),
    "exceptional": BOOL,
    "collectables": obj(dict.fromkeys(policy.MAPPING_COLLECTABLES, BOOL)),
    "spell_levels": integer(0, 10),
    "small_rares": choice(policy.OTHER_GEAR_ACTIONS),
    "big_rares": choice(policy.OTHER_GEAR_ACTIONS),
    "gold_large_stack": integer(1, 1000000),
    "socketables_hide_below": LEVEL,
    "orb_min_stack": integer(1, policy.MAX_MIN_STACK),
    "splinter_min_stack": integer(1, policy.MAX_MIN_STACK),
}
MAPPING_BANDS = array(obj({
    "from": integer(1, MAX_WAYSTONE_TIER), "to": integer(2, MAX_WAYSTONE_TIER + 1),
    "overrides": obj(MAPPING_VALUES),
}, "from", "overrides"))
SHARED_FIELDS = {
    "campaign": obj({"currency": CURRENCY, "levels": obj({**dict.fromkeys(policy.DEFAULT_GROUP_LEVELS, LEVEL), "unique": UNIQUE_LEVEL}),
                     "jewellery": obj({"Rare": LEVEL, "Magic": LEVEL}), "defence_colours": BOOL}),
    "mapping": obj({
        **MAPPING_VALUES, "bands": MAPPING_BANDS, "other_gear": choice(policy.OTHER_GEAR_ACTIONS),
        "keep_search": obj({"entries": record(BOOL),
                            "floors": record(integer(1, policy.mapping_mods.PROPERTY_LIMIT - 1)),
                            "exact_floors": BOOL}),
    }),
    "early_league": BOOL,
    "signals_from": choice(policy.styles.SIGNAL_LEVELS),
    "items": record(choice(policy.styles.LEVEL_NAMES)),
    "relics": obj({"rarities": array(RARITY), "levels": obj({**dict.fromkeys(RARITIES, LEVEL), "Unique": UNIQUE_LEVEL}),
                   "hide_non_unique_sizes": array(integer(1, policy.RELIC_MAX_CELLS))}),
    "jewels": obj({"levels": obj({"Magic": LEVEL, "Rare": LEVEL})}),
    "unidentified": obj({"rules": array(obj({
        "item_tier": integer(1, 5), "tier": LEVEL, "classes": NAMES, "rarities": array(choice(["Magic", "Rare"])),
    }, "item_tier", "tier"))}),
    "gems": obj({"min_gem_level": ITEM_LEVEL}),
    "gold": obj({"large_stack": integer(1, 1000000), "quiet_from": MILESTONE, "hide_small_from": MILESTONE}),
    "flasks_and_charms": obj({"quality": ITEM_LEVEL, "hide_from": MILESTONE, "bases": NAMES}),
    "chance_bases": obj({
        "always_include": array(obj({"base": TEXT, "unique": TEXT, "note": {"type": "string"}}, "base", "unique")),
    }),
    "crafting_bases": obj({
        "min_item_level": ITEM_LEVEL, "add": NAMES, "remove": NAMES, "armour_implicits": NAMES, **WINDOW,
        "breakpoints": array(obj({"class": TEXT, "mods": {**NAMES, "minItems": 1}}, "class", "mods")),
        "currency_breakpoints": array(obj({"item_level": ITEM_LEVEL, "label": TEXT}, "item_level", "label")),
        "breakpoint_levels": obj({group: obj({"Magic": LEVEL, "Normal": LEVEL}) for group in ("preferred", "other")}),
        "breakpoint_from": MILESTONE, "breakpoints_in_campaign": BOOL,
        "keep_per_family": integer(1, 5),
        "near_best": {"type": "number", "exclusiveMinimum": 0, "maximum": 1},
        "slack_breakpoints": integer(0, 3),
        "hide_below_top": obj({"from": MILESTONE, "classes": NAMES}),
    }),
    "reroll_bases": array(obj({"class": TEXT, "target_mod": TEXT, "bands": array(obj({
        **WINDOW, "min_item_level": ITEM_LEVEL, "level": LEVEL, "rare_level": LEVEL, "hide_lower_item_levels": BOOL,
    }, "min_item_level"))}, "class", "target_mod", "bands")),
    "jewellery": obj({
        "bases": record(LEVEL), "counts": obj(dict.fromkeys(policy.JEWELLERY_COUNTS, integer(1, 6))),
        "wanted_mods": array(obj({
            "class": TEXT, "text": TEXT, "min_tier": integer(1, 20), "chase": BOOL,
            "source": choice(["ordinary", "breach"]), "include_second_above": ITEM_LEVEL,
            "archetype": choice(["caster", "attack", "minion", "defence"]),
        }, "class", "text")),
    }),
}
PROFILE_MAPPING_VALUES = {key: value for key, value in MAPPING_VALUES.items()
                          if policy.SETUP_PROFILE_WAYSTONE_OVERRIDES or key not in {"waystones", "tablets"}}
PROFILE_MAPPING_BANDS = array(obj({
    "from": integer(1, MAX_WAYSTONE_TIER), "to": integer(2, MAX_WAYSTONE_TIER + 1),
    "overrides": obj(PROFILE_MAPPING_VALUES),
}, "from", "overrides"))
SCHEMAS = {
    "shared": obj({**SHARED_FIELDS, "wanted": WANTED}),
    "policy": {
        **obj({
            "campaign": obj({
                "weapons": NAMES, "offhand": array(choice(policy.OFFHANDS)),
                "gear_rarities": array(choice(RARITIES[:-1])), "hide_other_armour": BOOL, "defence_colours": BOOL,
                "defence": array(obj({**WINDOW, "allow": array(DEFENCE_MIX)}, "allow")),
                "rares": {**obj({**WINDOW, "action": choice(policy.ACTIONS),
                                 "before_action": choice(policy.ACTIONS),
                                 "all_gear_until": MILESTONE}, "action"),
                          "dependentRequired": {"before_action": ["from"]}},
                "crafting": obj({**WINDOW, "action": choice(policy.ACTIONS),
                                 "rarities": array(choice(RARITIES[:-1]))}, "action"),
            }),
            "wanted": WANTED,
            "overrides": obj({**SHARED_FIELDS, "mapping": obj({**PROFILE_MAPPING_VALUES, "bands": PROFILE_MAPPING_BANDS})}),
        }),
        "anyOf": [{"required": ["campaign"]}, {"required": ["overrides"],
                   "properties": {"overrides": {"required": ["mapping"]}}}],
    },
}


def export_schemas() -> dict:
    return deepcopy({name: {"$schema": "https://json-schema.org/draft/2020-12/schema", **schema}
                     for name, schema in SCHEMAS.items()})


@cache
def _validator(name: str) -> Draft202012Validator:
    return Draft202012Validator(SCHEMAS[name])


def validate_document(name: str, value) -> None:
    error = next(_validator(name).iter_errors(value), None)
    if error is not None:
        path = ".".join(map(str, error.absolute_path))
        raise FilterError(f"{name}{'.' + path if path else ''}: {error.message}")
