"""The shared loot display levels and the colour language of generated rules.

The colour language follows the idea of NeverSink's Path of Exile 2 filter: the hue tells what
type of item dropped and the intensity tells what it is worth. The levels match NeverSink's
currency tiers S to E.

- top (S): red text and border on a white background, the largest font, a red beam, a large red
  star on the minimap and the loudest sound. It is the same for every type, so it always stands
  out from everything else.
- wanted (A): black text on the type's full colour with a white border, an alert sound, a beam and
  a large minimap icon in the type's colour.
- valuable (B): black text and border on the type's full colour.
- detour (C): white text on half of that colour, with the type's border.
- notable (D): the type's text and border on a quarter of that colour.
- on_the_way (E): the type's text colour and border, without a background.
- quiet: the type's text colour only, in a small font and without a drop sound.

Every step up is larger and brighter against the dark ground, for every type alike, so the worth
reads before the colour does and without it. The route signals (an alert
sound, a beam and a minimap icon) always come together and only for top and wanted drops and
quest items, so a sound or an icon always means a drop worth changing the route for. Every
other shown drop keeps only the game's own drop sound.

Gear categories, and items with a rarity, take the same steps in the rarity's colour, so a Rare
stays yellow, and show their category through the border instead. Wanted gear has a white border
like every wanted drop; its beam and icon tell the category.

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
NAME_CONDITIONS = ("name_prefix", "name_suffix", "name_contains", "last_word", "names")
CLASS_CONDITIONS = ("item_class", "item_class_contains")
# Drops at this level and above get the route signals (an alert sound, a beam and a minimap
# icon) unless the account settings choose another level.
DEFAULT_SIGNALS_FROM = "wanted"
# Levels a user can pick for signals_from: quiet drops never get signals.
SIGNAL_LEVELS = ("on_the_way", "notable", "detour", "valuable", "wanted", "top")
CLASSIFY = "classify"


def has_signals(level: str, signals_from: str = DEFAULT_SIGNALS_FROM) -> bool:
    """Whether drops at this level get the alert sound, beam and minimap icon."""
    return (level in SIGNAL_LEVELS and "signal" in LEVELS[level]
            and LEVEL_NAMES.index(level) >= LEVEL_NAMES.index(signals_from))


def _part_of(colour: str, part: float) -> str:
    """The colour darkened to a part of itself."""
    return " ".join(str(round(int(value) * part)) for value in colour.split()[:3]) + " 255"


def filter_style(category: str, level: str, rarity: str = "Normal",
                 signals_from: str = DEFAULT_SIGNALS_FROM) -> dict[str, str]:
    """The look of a drop of this type at this level; the route signals follow signals_from."""
    palette, tier = CATEGORIES[category], LEVELS[level]
    if level == "hidden":
        return {}
    if category == "quest":
        # NeverSink Campaign leaves the border and background at their game defaults.
        return {"SetFontSize": "42", "SetTextColor": palette["text"], "PlayAlertSound": "3 300",
                "PlayEffect": "Green", "MinimapIcon": "0 Green Pentagon"}
    if level == "top":
        return dict(TOP_STYLE)
    # The label has the type's colour, or the rarity's for an item with one; its type is then in
    # the border. The levels are the same steps for both.
    gear = palette.get("gear", False)
    plain = not gear and rarity == "Normal"
    text = palette["text"] if plain else RARITY_COLOURS[rarity]
    border = palette["border"] if gear else palette["text"]
    style = {"SetFontSize": str(tier["font"]), "SetTextColor": text}
    if "fill" in tier:
        style["SetTextColor"] = {"notable": text, "detour": WHITE}.get(level, BLACK)
        style["SetBorderColor"] = WHITE if level == "wanted" else BLACK if plain and level == "valuable" else border
        style["SetBackgroundColor"] = _part_of(palette["background"] if plain else text, tier["fill"])
    elif level == "on_the_way":
        style["SetBorderColor"] = border
    # Only levels from signals_from up sound an alert, with a beam and a minimap icon. Other shown
    # drops keep the game's drop sound; quiet has none.
    if has_signals(level, signals_from):
        signal = tier["signal"]
        style["PlayAlertSound"] = f"{signal['sound']} {signal['volume']}"
        style["PlayEffect"] = palette["colour"]
        style["MinimapIcon"] = f"{signal['size']} {palette['colour']} {palette['shape']}"
    elif level == "quiet":
        style["DisableDropSound"] = ""
    return style


# Campaign armour backgrounds by defence type. Hybrids mix their parts' colours, as light does:
# armour and evasion make yellow, armour and energy shield purple, evasion and energy shield cyan.
DEFENCE_COLOURS = {
    "armour": "210 45 45 255",
    "evasion": "45 175 65 255",
    "energy_shield": "55 95 225 255",
    "armour/evasion": "215 185 40 255",
    "armour/energy_shield": "160 60 210 255",
    "evasion/energy_shield": "40 185 195 255",
    "armour/evasion/energy_shield": "190 190 190 255",
}
DEFENCE_FILL = 0.3  # the background share of the colour at levels that have no background of their own
DEFENCE_MAX_FILL = 0.5  # darker than this, the rarity's text colour stays readable on it


def defence_style(style: dict[str, str], mix: str, level: str, rarity: str) -> dict[str, str]:
    """A shown armour piece's look with a dark background in the colour of its defence type.

    The text keeps the rarity's colour. Levels that fill the label with full colour (valuable,
    wanted) and top drops keep their own look, so a drop's worth still reads first.
    """
    if not style or level in ("hidden", "top") or mix not in DEFENCE_COLOURS:
        return style
    fill = LEVELS[level].get("fill", DEFENCE_FILL)
    if fill > DEFENCE_MAX_FILL:
        return style
    return {**style, "SetBackgroundColor": _part_of(DEFENCE_COLOURS[mix], fill),
            "SetTextColor": RARITY_COLOURS.get(rarity, WHITE)}


def item_category(item_class: str | None, name: str) -> str:
    """The palette type of a currency-like drop, from its item class and name.

    Sagas, the Expedition logbooks of the Runes of Aldur league, are Omens to the game, so the
    Saga rule comes before the Omen rule.
    """
    item_class = item_class or ""
    for rule in CLASSIFICATION["rules"]:
        if _rule_matches(rule, item_class, name):
            return rule["type"]
    return CLASSIFICATION["default"]


def neversink_level(neversink_type: str, tier: str) -> str | None:
    """Our level for a NeverSink tier of a mapped NeverSink type, or None when it is not mapped."""
    spec = NEVERSINK["types"].get(neversink_type)
    if spec is None:
        return None
    return spec.get("tiers", {}).get(tier, NEVERSINK["tiers"].get(tier))


def neversink_kept(neversink_type: str) -> bool:
    """Whether the YAML leaves this NeverSink type to NeverSink on purpose."""
    return any(neversink_type.startswith(name[:-1]) if name.endswith("*") else neversink_type == name
               for name in NEVERSINK["keep"])


def early_league_minimum(item_class: str, name: str) -> str | None:
    """The lowest level of a drop while the early league switch is on, if it has one."""
    if name in EARLY_LEAGUE["except"]:
        return None
    category = item_category(item_class, name)
    return next((rule["level"] for rule in EARLY_LEAGUE["minimums"]
                 if category in rule.get("types", (category,)) and _rule_matches(rule, item_class, name)), None)


def _rule_matches(rule: dict, item_class: str, name: str) -> bool:
    """Whether a classification rule's class condition and name condition both hold."""
    if any(key in rule for key in CLASS_CONDITIONS):
        if not (item_class in rule.get("item_class", ())
                or any(part in item_class for part in rule.get("item_class_contains", ()))):
            return False
    if any(key in rule for key in NAME_CONDITIONS):
        return (name.startswith(tuple(rule.get("name_prefix", ()))) or name.endswith(tuple(rule.get("name_suffix", ())))
                or any(part in name for part in rule.get("name_contains", ()))
                or name.split(" ")[-1] in rule.get("last_word", ()) or name in rule.get("names", ()))
    return True


def level_name(level: str) -> str:
    """A level's short name with the letter of its NeverSink tier, such as Detour (C)."""
    letter = next((f" ({tier.upper()})" for tier, name in NEVERSINK["tiers"].items() if name == level), "")
    return level.replace("_", " ").capitalize() + letter


def style_ladder(signals_from: str = DEFAULT_SIGNALS_FROM) -> dict:
    """The display levels and palette for the companion, with a currency sample per level."""
    return {"levels": LEVELS, "names": {level: level_name(level) for level in LEVELS}, "categories": CATEGORIES, "rarities": RARITY_COLOURS, "signalsFrom": signals_from,
            "samples": {level: filter_style("currency", level, signals_from=signals_from) for level in LEVELS}}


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
LEVEL_FIELDS = {"label": _text, "font": _number(1, 45), "fill": _number(0, 1, float)}
SIGNAL_FIELDS = {"sound": _number(1, 16), "volume": _number(0, MAX_VOLUME), "size": _number(0, 2)}
TYPE_FIELDS = {"label": _text, "text": _colour, "background": _colour, "border": _colour,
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
              "levels": _mapping, "rarity_colours": _mapping, "top_style": _mapping,
              "types": _mapping, "classification": _mapping, "early_league": _mapping, "neversink": _mapping}
    data = _checked(problems, "", data, {
        **fields, "items": lambda value: "" if isinstance(value, dict) else "must be a mapping"}, fields)
    if problems:
        return problems
    levels, types = data["levels"], data["types"]
    if tuple(levels) != LEVEL_NAMES:
        problems.append(f"levels must list exactly {', '.join(LEVEL_NAMES)} in this order")
    for name, level in levels.items():
        key = f"levels.{name}"
        # Hidden and quiet drops never get an alert sound, beam or minimap icon.
        signal = {"signal": _mapping} if name in SIGNAL_LEVELS else {}
        fields = {**LEVEL_FIELDS, **signal, **({"font": _number(0, 0)} if name == "hidden" else {})}
        level = _checked(problems, key, level, fields, ("label", "font", *signal))
        if "signal" in level:
            _checked(problems, f"{key}.signal", level["signal"], SIGNAL_FIELDS, SIGNAL_FIELDS)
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
        # Gear is filled with its rarity's colour.
        needed = ("text",) if name == "quest" else ("border",) if gear else ("text", "background")
        # The beam and the icon always come with the sound, so every type needs a colour and shape.
        palette = _checked(problems, key, palette, TYPE_FIELDS, ("label", *needed, "colour", "shape"))
        if {"colour", "shape"} <= set(palette) and name != "quest":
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
        _checked(problems, key, rule, {"type": known_type, **CONDITION_FIELDS}, ("type",))
        if isinstance(rule, dict) and not set(rule) & set(CONDITION_FIELDS):
            problems.append(f"{key} needs a condition")

    def check_levels(key: str, value: dict, names: tuple[str, ...]) -> None:
        _checked(problems, key, value, {name: _one_of(names) for name in value if isinstance(name, str)})

    check_levels("items", data.get("items", {}), LEVEL_NAMES)
    early = _checked(problems, "early_league", data["early_league"], {
        "except": _names, "minimums": lambda value: "" if isinstance(value, list) else "must be a list of rules",
    }, ("minimums",))
    for index, rule in enumerate(early.get("minimums", [])):
        key = f"early_league.minimums[{index}]"
        _checked(problems, key, rule, {
            "level": _one_of(LEVEL_NAMES[1:]),
            "types": lambda value: _names(value) or next(filter(None, map(known_type, value)), ""),
            **CONDITION_FIELDS}, ("level",))
        if isinstance(rule, dict) and not set(rule) & {"types", *CONDITION_FIELDS}:
            problems.append(f"{key} needs a condition")
    neversink = _checked(problems, "neversink", data["neversink"],
                         {"tiers": _mapping, "types": _mapping, "keep": _names, "bases": _mapping}, ("tiers", "types"))
    check_levels("neversink.tiers", neversink.get("tiers", {}), LEVEL_NAMES[1:])
    for name, tiers in neversink.get("bases", {}).items():
        check_levels(f"neversink.bases.{name}", tiers, LEVEL_NAMES[1:])
    for name, spec in neversink.get("types", {}).items():
        key = f"neversink.types.{name}"
        spec = _checked(problems, key, spec, {
            "type": lambda value: "" if value == CLASSIFY else known_type(value), "tiers": _mapping}, ("type",))
        check_levels(f"{key}.tiers", spec.get("tiers", {}), LEVEL_NAMES[1:])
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
# NeverSink uses sound 6 for its apex drops.
LEVELS: dict[str, dict] = _DATA["levels"]
RARITY_COLOURS: dict[str, str] = _DATA["rarity_colours"]
TOP_STYLE: dict[str, str] = {keyword: str(value) for keyword, value in _DATA["top_style"].items()}
# Each type has a text colour (also its border), a strong background that black text reads on
# and white text on half of it, and a beam and minimap icon colour with an icon shape. Gear categories
# (gear: True) take their colour from the item's rarity and have their own border.
CATEGORIES: dict[str, dict] = _DATA["types"]
CLASSIFICATION: dict = _DATA["classification"]
SOCKETABLE_CLASSES = _classes_of("socketables")
FRAGMENT_CLASSES = _classes_of("fragments")
# Items with a fixed level that wins over NeverSink's tier.
ITEM_LEVELS: dict[str, str] = _DATA.get("items") or {}
EARLY_LEAGUE: dict = {"except": [], **_DATA["early_league"]}
NEVERSINK: dict = {"keep": [], "bases": {}, **_DATA["neversink"]}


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
