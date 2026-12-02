"""The shared loot display levels and the colour language of generated rules.

The colour language follows the idea of NeverSink's Path of Exile 2 filter: the hue tells what
type of item dropped and the intensity tells what it is worth. The levels match NeverSink's
currency tiers S to E.

- top (S): red text and border on a white background, the largest font, a red beam, a large red
  star on the minimap and the loudest sound. It is the same for every type, so it always stands
  out from everything else.
- wanted (A): white text and border on the type's strong background, an alert sound, a beam and
  a large minimap icon in the type's colour.
- valuable (B): black text and border on the type's strong background.
- detour (C): black text and border on a lighter shade of that background.
- notable (D): black text on a pale shade, with the type's border.
- on_the_way (E): the type's text colour and border, without a background.
- quiet: the type's text colour only, in a small font and without a drop sound.

The colours tell the type and the worth of a drop at a glance. The route signals (an alert
sound, a beam and a minimap icon) always come together and only for top and wanted drops and
quest items, so a sound or an icon always means a drop worth changing the route for. Every
other shown drop keeps only the game's own drop sound.

Gear categories, and items with a rarity, keep the rarity colour as text, so a Rare stays yellow,
and show their category through the border and a dark background instead.

The game refuses a whole filter when one line is invalid, so only colours, effect names, icon
shapes, sound numbers and font sizes documented for Path of Exile 2 are used here; see
style_problems().

The levels, colours, types and the classification of drops into types live in
data/loot_types.yaml, so a new item or type is a change to that file. The file is checked when
this module is imported and a problem names the file and the key.
"""

from __future__ import annotations

from collections.abc import Callable
from importlib.resources import files
from typing import Any

import yaml

# Values documented for Path of Exile 2 item filters (pathofexile.com/item-filter/about) and
# used by NeverSink's Path of Exile 2 filter.
EFFECT_COLOURS = ("Red", "Green", "Blue", "Brown", "White", "Yellow", "Cyan", "Grey", "Orange", "Pink", "Purple")
ICON_SHAPES = ("Circle", "Diamond", "Hexagon", "Square", "Star", "Triangle", "Cross", "Moon", "Raindrop",
               "Kite", "Pentagon", "UpsideDownHouse")
ICON_SIZES = ("0", "1", "2")
SOUND_IDS = range(1, 17)
MAX_VOLUME = 300
FONT_SIZES = range(1, 46)
COLOUR_ACTIONS = ("SetTextColor", "SetBorderColor", "SetBackgroundColor")
WHITE = "255 255 255 255"
BLACK = "0 0 0 255"
LOOT_TYPES_FILE = "loot_types.yaml"
# The display levels the code and saved settings refer to, in order from hidden to top.
LEVEL_NAMES = ("hidden", "quiet", "on_the_way", "notable", "detour", "valuable", "wanted", "top")
# Types the code refers to by name; the rest exist only through the classification rules.
REQUIRED_TYPES = ("currency", "fragments", "socketables", "breach", "gems", "unique", "relics", "waystones",
                  "tablets", "jewels", "flasks_and_charms", "wanted_gear", "crafting_bases",
                  "high_tier_or_exceptional", "salvage", "quest")
NAME_CONDITIONS = ("name_prefix", "name_suffix", "last_word", "names")
CLASS_CONDITIONS = ("item_class", "item_class_contains")


def _dark(colour: str) -> str:
    red, green, blue, *_ = (int(part) for part in colour.split())
    return f"{red * 3 // 10} {green * 3 // 10} {blue * 3 // 10} 255"


def _shade(colour: str, towards_white: float) -> str:
    """The colour moved part of the way to white, for the lower value levels."""
    channels = [int(part) for part in colour.split()[:3]]
    return " ".join(str(round(value + (255 - value) * towards_white)) for value in channels) + " 255"


def filter_style(category: str, level: str, rarity: str = "Normal") -> dict[str, str]:
    palette, tier = CATEGORIES[category], LEVELS[level]
    if level == "hidden":
        return {}
    if category == "quest":
        # NeverSink Campaign leaves the border and background at their game defaults.
        return {"SetFontSize": "42", "SetTextColor": palette["text"], "PlayAlertSound": "3 300",
                "PlayEffect": "Green", "MinimapIcon": "0 Green Pentagon"}
    gear = palette.get("gear", False)
    # Plain types are coloured through the background. An item with a rarity keeps its rarity
    # colour as text, on a background dark enough to read it.
    plain = not gear and rarity == "Normal"
    if level == "top":
        if plain:
            return dict(TOP_STYLE)
        return {**TOP_STYLE, "SetTextColor": RARITY_COLOURS[rarity], "SetBackgroundColor": TOP_DARK}
    text = palette["text"] if plain else RARITY_COLOURS[rarity]
    border = palette["border"] if gear else palette["text"]
    style = {"SetFontSize": str(tier["font"]), "SetTextColor": text}
    if "shade" in tier:
        if plain:
            style["SetTextColor"] = palette.get("wanted_text", WHITE) if level == "wanted" else BLACK
            style["SetBorderColor"] = {"wanted": WHITE, "notable": border}.get(level, BLACK)
            style["SetBackgroundColor"] = _shade(palette["background"], tier["shade"])
        else:
            style["SetBorderColor"] = WHITE if level == "wanted" else border
            style["SetBackgroundColor"] = palette["background"] if gear else _dark(palette["background"])
    elif level == "on_the_way":
        style["SetBorderColor"] = border
    # Only route levels sound an alert. Other shown drops keep the game's drop sound; quiet has none.
    if tier["volume"]:
        style["PlayAlertSound"] = f"{tier['sound']} {tier['volume']}"
    elif level == "quiet":
        style["DisableDropSound"] = ""
    if "colour" in palette and "size" in tier:
        style["PlayEffect"] = palette["colour"]
        style["MinimapIcon"] = f"{tier['size']} {palette['colour']} {palette['shape']}"
    return style


def item_category(item_class: str | None, name: str, economy_category: str | None = None) -> str:
    """The palette type of a currency-like drop, from its item class, name and poe.ninja category.

    Sagas, the Expedition logbooks of the Runes of Aldur league, are Omens to the game, so the
    name is checked before the class.
    """
    item_class = item_class or ""
    for rule in CLASSIFICATION["rules"]:
        if "economy_category" in rule:
            if economy_category in rule["economy_category"]:
                return rule["economy_category"][economy_category]
        elif _rule_matches(rule, item_class, name):
            return rule["type"]
    return CLASSIFICATION["default"]


def _rule_matches(rule: dict, item_class: str, name: str) -> bool:
    """Whether a classification rule's class condition and name condition both hold."""
    if any(key in rule for key in CLASS_CONDITIONS):
        if not (item_class in rule.get("item_class", ())
                or any(part in item_class for part in rule.get("item_class_contains", ()))):
            return False
    if any(key in rule for key in NAME_CONDITIONS):
        return (name.startswith(tuple(rule.get("name_prefix", ()))) or name.endswith(tuple(rule.get("name_suffix", ())))
                or name.split(" ")[-1] in rule.get("last_word", ()) or name in rule.get("names", ()))
    return True


def style_ladder() -> dict:
    """The display levels and palette for the companion, with a currency sample per level."""
    return {"levels": LEVELS, "categories": CATEGORIES, "rarities": RARITY_COLOURS,
            "samples": {level: filter_style("currency", level) for level in LEVELS}}


def style_problems(style: dict[str, str]) -> list[str]:
    """Why a generated style would make Path of Exile 2 refuse the filter, if it would.

    PlayAlertSound None and MinimapIcon -1 are the game's values for no sound and no icon.
    """
    problems = []
    for keyword, value in style.items():
        parts = str(value).split()
        if keyword in COLOUR_ACTIONS:
            if len(parts) not in (3, 4) or not all(part.isdecimal() and int(part) <= 255 for part in parts):
                problems.append(f"{keyword} {value}")
        elif keyword == "SetFontSize":
            if len(parts) != 1 or not parts[0].isdecimal() or int(parts[0]) not in FONT_SIZES:
                problems.append(f"{keyword} {value}")
        elif keyword == "PlayAlertSound":
            if parts != ["None"] and (
                    len(parts) != 2 or not all(part.isdecimal() for part in parts) or int(parts[0]) not in SOUND_IDS
                    or int(parts[1]) > MAX_VOLUME):
                problems.append(f"{keyword} {value}")
        elif keyword == "PlayEffect":
            if not 1 <= len(parts) <= 2 or parts[0] not in EFFECT_COLOURS or parts[1:] not in ([], ["Temp"]):
                problems.append(f"{keyword} {value}")
        elif keyword == "MinimapIcon":
            if parts != ["-1"] and (len(parts) != 3 or parts[0] not in ICON_SIZES or parts[1] not in EFFECT_COLOURS
                                    or parts[2] not in ICON_SHAPES):
                problems.append(f"{keyword} {value}")
        elif keyword == "DisableDropSound":
            if parts:
                problems.append(f"{keyword} {value}")
        else:
            problems.append(f"unexpected action {keyword}")
    return problems


def _text(value: Any) -> str:
    return "" if isinstance(value, str) and value else "must be text"


def _flag(value: Any) -> str:
    return "" if isinstance(value, bool) else "must be true or false"


def _mapping(value: Any) -> str:
    return "" if isinstance(value, dict) and value else "must be a mapping"


def _names(value: Any) -> str:
    valid = isinstance(value, list) and value and all(isinstance(name, str) and name for name in value)
    return "" if valid else "must be a list of names"


def _colour(value: Any) -> str:
    valid = isinstance(value, str) and not style_problems({"SetTextColor": value})
    return "" if valid else "must be a colour such as 255 0 0 255"


def _one_of(names) -> Callable[[Any], str]:
    return lambda value: "" if isinstance(value, str) and value in names else f"must be one of {', '.join(names)}"


def _number(low: int, high: int, *kinds: type) -> Callable[[Any], str]:
    return lambda value: ("" if type(value) in (int, *kinds) and low <= value <= high
                          else f"must be a number from {low} to {high}")


# The fields of each part of the file, with a check that returns why a value is refused.
LEVEL_FIELDS = {"label": _text, "font": _number(1, 45), "volume": _number(0, MAX_VOLUME), "sound": _number(1, 16),
                "size": _number(0, 2), "shade": _number(0, 1, float)}
TYPE_FIELDS = {"label": _text, "text": _colour, "background": _colour, "border": _colour, "wanted_text": _colour,
               "colour": _one_of(EFFECT_COLOURS), "shape": _one_of(ICON_SHAPES), "gear": _flag}
CONDITION_FIELDS = dict.fromkeys(CLASS_CONDITIONS + NAME_CONDITIONS, _names)


def _checked(problems: list[str], key: str, value: Any, fields: dict, required=()) -> dict:
    """Report a mapping's unknown, missing and refused fields, and return the usable ones."""
    if not isinstance(value, dict):
        problems.append(f"{key or 'the file'} must be a mapping")
        return {}
    prefix = f"{key}." if key else ""
    problems += [f"{prefix}{field} is missing" for field in required if field not in value]
    reasons = {field: fields[field](item) if field in fields else "is not a known key" for field, item in value.items()}
    problems += [f"{prefix}{field} {reason}" for field, reason in reasons.items() if reason]
    return {field: item for field, item in value.items() if not reasons[field]}


def validate_loot_types(data: Any) -> list[str]:
    """Problems in a loot types document, each naming the key, empty when it is usable."""
    problems: list[str] = []
    fields = {"schema": lambda value: "" if type(value) is int and value == 1 else "must be 1",
              "levels": _mapping, "rarity_colours": _mapping, "top_style": _mapping, "top_dark": _colour,
              "types": _mapping, "classification": _mapping}
    data = _checked(problems, "", data, fields, fields)
    if problems:
        return problems
    levels, types = data["levels"], data["types"]
    if tuple(levels) != LEVEL_NAMES:
        problems.append(f"levels must list exactly {', '.join(LEVEL_NAMES)} in this order")
    for name, level in levels.items():
        sound = ("sound",) if isinstance(level, dict) and level.get("volume") else ()
        _checked(problems, f"levels.{name}", level,
                 {**LEVEL_FIELDS, "font": _number(0, 0)} if name == "hidden" else LEVEL_FIELDS,
                 ("label", "font", "volume", *sound))
    rarities = dict.fromkeys(("Normal", "Magic", "Rare", "Unique"), _colour)
    _checked(problems, "rarity_colours", data["rarity_colours"], rarities, rarities)
    for keyword, value in data["top_style"].items():
        refused = style_problems({keyword: value}) if type(value) in (str, int) else ["must be text or a number"]
        problems += [f"top_style.{keyword}: {problem}" for problem in refused]
    problems += [f"types.{name} is missing; the code refers to it" for name in REQUIRED_TYPES if name not in types]
    markers: dict[tuple, str] = {}
    backgrounds: dict[str, str] = {}
    for name, palette in types.items():
        key = f"types.{name}"
        gear = isinstance(palette, dict) and palette.get("gear") is True
        # filter_style() gives quest items a fixed look, so they need no background.
        needed = ("text",) if name == "quest" else ("border", "background") if gear else ("text", "background")
        palette = _checked(problems, key, palette, TYPE_FIELDS, ("label", *needed))
        if ("colour" in palette) != ("shape" in palette):
            problems.append(f"{key} needs both colour and shape, or neither")
        elif "colour" in palette and name != "quest":
            same = markers.setdefault((palette["colour"], palette["shape"]), name)
            if same != name:
                problems.append(f"{key} has the same colour and shape as types.{same}")
        if "background" in palette and (same := backgrounds.setdefault(palette["background"], name)) != name:
            problems.append(f"{key}.background is the same as types.{same}")

    def known_type(value: Any) -> str:
        return "" if isinstance(value, str) and value in types else "must name a type"

    classification = _checked(problems, "classification", data["classification"], {
        "default": known_type, "rules": lambda value: "" if isinstance(value, list) else "must be a list of rules",
    }, ("default", "rules"))
    for index, rule in enumerate(classification.get("rules", [])):
        key = f"classification.rules[{index}]"
        if isinstance(rule, dict) and "economy_category" in rule:
            targets = _checked(problems, key, rule, {"economy_category": _mapping}).get("economy_category", {})
            _checked(problems, f"{key}.economy_category", targets, dict.fromkeys(targets, known_type))
            continue
        _checked(problems, key, rule, {"type": known_type, **CONDITION_FIELDS}, ("type",))
        if isinstance(rule, dict) and not set(rule) & set(CONDITION_FIELDS):
            problems.append(f"{key} needs a condition")
    return problems


def load_loot_types(text: str) -> dict:
    """The loot types document in this text; a ValueError names the file and each bad key."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise ValueError(f"{LOOT_TYPES_FILE}: {error}") from error
    problems = validate_loot_types(data)
    if problems:
        raise ValueError(f"{LOOT_TYPES_FILE}: " + "; ".join(problems))
    return data


def _classes_of(category: str) -> tuple[str, ...]:
    return tuple(name for rule in CLASSIFICATION["rules"] if rule.get("type") == category
                 for name in rule.get("item_class", ()))


_DATA = load_loot_types(files("poe2agent").joinpath("data", LOOT_TYPES_FILE).read_text(encoding="utf-8"))
# NeverSink uses sound 6 for its apex drops. Only top and wanted drops sound an alert.
LEVELS: dict[str, dict] = _DATA["levels"]
RARITY_COLOURS: dict[str, str] = _DATA["rarity_colours"]
TOP_STYLE: dict[str, str] = {keyword: str(value) for keyword, value in _DATA["top_style"].items()}
TOP_DARK: str = _DATA["top_dark"]
# Each type has a text colour (also its border), a strong background that black and white text
# both read on, and a beam and minimap icon colour with an icon shape. Gear categories
# (gear: True) take their text colour from the item's rarity and use their own border and a
# dark background.
CATEGORIES: dict[str, dict] = _DATA["types"]
CLASSIFICATION: dict = _DATA["classification"]
SOCKETABLE_CLASSES = _classes_of("socketables")
FRAGMENT_CLASSES = _classes_of("fragments")


def fixed_tier(result: dict) -> str:
    """Read a base filter's display level from its simulated actions."""
    if not result["shown"] or result["visibility"] == "Minimal":
        return "quiet"
    style = result["style"]
    if style.get("MinimapIcon", "").startswith("0 ") or style.get("PlayAlertSound", "").split()[:1] == ["6"]:
        return "top"
    if style.get("PlayEffect") or style.get("MinimapIcon", "").startswith("1 "):
        return "detour"
    font = style.get("SetFontSize", "34")
    return "quiet" if font.isdigit() and int(font) <= 30 else "on_the_way"
