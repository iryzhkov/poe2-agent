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
LEVEL_KEYS = {"label", "font", "volume", "sound", "size", "shade"}
TYPE_KEYS = {"label", "text", "background", "border", "wanted_text", "colour", "shape", "gear"}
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
    """Why a generated style would make Path of Exile 2 refuse the filter, if it would."""
    problems = []
    for keyword, value in style.items():
        parts = str(value).split()
        if keyword in COLOUR_ACTIONS:
            if len(parts) not in (3, 4) or not all(part.isdigit() and int(part) <= 255 for part in parts):
                problems.append(f"{keyword} {value}")
        elif keyword == "SetFontSize":
            if len(parts) != 1 or not parts[0].isdigit() or int(parts[0]) not in FONT_SIZES:
                problems.append(f"{keyword} {value}")
        elif keyword == "PlayAlertSound":
            if (len(parts) != 2 or not all(part.isdigit() for part in parts) or int(parts[0]) not in SOUND_IDS
                    or int(parts[1]) > MAX_VOLUME):
                problems.append(f"{keyword} {value}")
        elif keyword == "PlayEffect":
            if not 1 <= len(parts) <= 2 or parts[0] not in EFFECT_COLOURS or parts[1:] not in ([], ["Temp"]):
                problems.append(f"{keyword} {value}")
        elif keyword == "MinimapIcon":
            if len(parts) != 3 or parts[0] not in ICON_SIZES or parts[1] not in EFFECT_COLOURS or parts[2] not in ICON_SHAPES:
                problems.append(f"{keyword} {value}")
        elif keyword == "DisableDropSound":
            if parts:
                problems.append(f"{keyword} {value}")
        else:
            problems.append(f"unexpected action {keyword}")
    return problems


def validate_loot_types(data: Any) -> list[str]:
    """Problems in a loot types document, each naming the key, empty when it is usable."""
    if not isinstance(data, dict):
        return ["the file must hold a mapping"]
    problems = []
    if data.get("schema") != 1:
        problems.append("schema must be 1")
    levels = data.get("levels")
    if not isinstance(levels, dict) or tuple(levels) != LEVEL_NAMES:
        problems.append(f"levels must list exactly {', '.join(LEVEL_NAMES)} in this order")
        levels = {}
    for name, level in levels.items():
        key = f"levels.{name}"
        if not isinstance(level, dict):
            problems.append(f"{key} must be a mapping")
            continue
        problems += [f"{key}.{field} is not a level field" for field in level if field not in LEVEL_KEYS]
        if not isinstance(level.get("label"), str) or type(level.get("volume")) is not int:
            problems.append(f"{key} needs a label and a whole number volume")
            continue
        style = {"SetFontSize": str(level.get("font"))} if name != "hidden" else {}
        if level["volume"]:
            style["PlayAlertSound"] = f"{level.get('sound')} {level['volume']}"
        if "size" in level:
            style["MinimapIcon"] = f"{level['size']} Red Star"
        problems += [f"{key}: {problem}" for problem in style_problems(style)]
        shade = level.get("shade", 0)
        if type(shade) not in (int, float) or not 0 <= shade <= 1:
            problems.append(f"{key}.shade must be a number from 0 to 1")
    rarities = data.get("rarity_colours")
    if not isinstance(rarities, dict) or set(rarities) != {"Normal", "Magic", "Rare", "Unique"}:
        problems.append("rarity_colours must give Normal, Magic, Rare and Unique")
        rarities = {}
    for rarity, colour in rarities.items():
        problems += [f"rarity_colours.{rarity}: {problem}" for problem in style_problems({"SetTextColor": colour})]
    top = data.get("top_style")
    if not isinstance(top, dict) or not top:
        problems.append("top_style must be a mapping of filter actions")
    else:
        problems += [f"top_style: {problem}" for problem in style_problems({k: str(v) for k, v in top.items()})]
    problems += [f"top_dark: {problem}" for problem in style_problems({"SetTextColor": data.get("top_dark", "")})]
    types = data.get("types")
    if not isinstance(types, dict):
        problems.append("types must be a mapping")
        types = {}
    problems += [f"types.{name} is missing; the code refers to it" for name in REQUIRED_TYPES if name not in types]
    markers: dict[tuple, str] = {}
    backgrounds: dict[str, str] = {}
    for name, palette in types.items():
        key = f"types.{name}"
        if not isinstance(palette, dict):
            problems.append(f"{key} must be a mapping")
            continue
        problems += [f"{key}.{field} is not a type field" for field in palette if field not in TYPE_KEYS]
        if not isinstance(palette.get("label"), str):
            problems.append(f"{key}.label is missing")
        needed = "border" if palette.get("gear") else "text"
        if needed not in palette:
            problems.append(f"{key}.{needed} is missing")
        for field in ("text", "background", "border", "wanted_text"):
            if field in palette:
                problems += [f"{key}.{field}: {problem}"
                             for problem in style_problems({"SetTextColor": str(palette[field])})]
        if ("colour" in palette) != ("shape" in palette):
            problems.append(f"{key} needs both colour and shape, or neither")
        elif "colour" in palette:
            problems += [f"{key}: {problem}" for problem in
                         style_problems({"MinimapIcon": f"0 {palette['colour']} {palette['shape']}"})]
            if name != "quest":
                marker = (palette["colour"], palette["shape"])
                if marker in markers:
                    problems.append(f"{key} has the same colour and shape as types.{markers[marker]}")
                markers.setdefault(marker, name)
        if "background" in palette:
            if palette["background"] in backgrounds:
                problems.append(f"{key}.background is the same as types.{backgrounds[palette['background']]}")
            backgrounds.setdefault(palette["background"], name)
    classification = data.get("classification")
    if not isinstance(classification, dict) or not isinstance(classification.get("rules"), list):
        return problems + ["classification needs a default and a list of rules"]
    if classification.get("default") not in types:
        problems.append("classification.default must name a type")
    for index, rule in enumerate(classification["rules"]):
        key = f"classification.rules[{index}]"
        if not isinstance(rule, dict):
            problems.append(f"{key} must be a mapping")
        elif "economy_category" in rule:
            targets = rule["economy_category"]
            if len(rule) != 1 or not isinstance(targets, dict):
                problems.append(f"{key}.economy_category must be the rule's only key and map categories to types")
            else:
                problems += [f"{key}.economy_category.{category} names unknown type {target}"
                             for category, target in targets.items() if target not in types]
        else:
            if rule.get("type") not in types:
                problems.append(f"{key}.type must name a type")
            conditions = [field for field in rule if field != "type"]
            if not conditions:
                problems.append(f"{key} needs a condition")
            for field in conditions:
                if field not in CLASS_CONDITIONS + NAME_CONDITIONS:
                    problems.append(f"{key}.{field} is not a condition")
                elif not isinstance(rule[field], list) or not all(isinstance(v, str) and v for v in rule[field]):
                    problems.append(f"{key}.{field} must be a list of names")
    return problems


def _load() -> dict:
    data = yaml.safe_load(files("poe2agent").joinpath("data", LOOT_TYPES_FILE).read_text(encoding="utf-8"))
    problems = validate_loot_types(data)
    if problems:
        raise ValueError(f"{LOOT_TYPES_FILE}: " + "; ".join(problems))
    return data


def _classes_of(category: str) -> tuple[str, ...]:
    return tuple(name for rule in CLASSIFICATION["rules"] if rule.get("type") == category
                 for name in rule.get("item_class", ()))


_DATA = _load()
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
