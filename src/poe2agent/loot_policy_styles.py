"""The shared loot display levels and the visual language of generated rules.

The construction of a label shows its level and its colour shows the type of the drop. The levels
match NeverSink's currency tiers S to E. The type colour is the type's text colour.

- top (S): red text and border on a white background, the largest font, a red beam, a large red
  star on the minimap and the loudest sound. It is the same for every type, and red and the star
  are used for nothing else, so a top drop always stands out.
- wanted (A): black text on a fill of the type colour with a white border, a lasting beam, a
  minimap icon in the type's colour and shape, and the type's alert sound.
- valuable (B): the type colour as text and border on a navy fill, with a short beam.
- detour (C): the type colour as text and border on a dark grey fill.
- notable (D): the type colour as text and border on the game's default background.
- on_the_way (E): the type colour as text only.
- quiet: the type colour as text only, in a small font and without a drop sound.

The route signals (an alert sound, a lasting beam and a minimap icon) always come together, from
the account's signals_from level up (wanted unless changed), so a sound or an icon always means a
drop worth changing the route for. The short beam of valuable drops is part of their look, not a
signal. Every other shown drop keeps only the game's own drop sound.

Gear types, and items with a rarity, take the same steps with the rarity's colour as the text
colour, so a Rare stays yellow, and show their type through the border. A wanted gear label is
filled with the rarity's colour and keeps the type's border, which says why the item is shown.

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
    # The text has the type's colour, or the rarity's for an item with one; the border has the
    # type's colour (a gear type's own border). The levels are the same steps for both.
    gear = palette.get("gear", False)
    colour = palette["text"] if not gear and rarity == "Normal" else RARITY_COLOURS[rarity]
    border = palette["border"] if gear else palette["text"]
    style = {"SetFontSize": str(tier["font"]), "SetTextColor": colour}
    if level == "quiet":
        style["DisableDropSound"] = ""
        return style
    if level != "on_the_way":
        style["SetBorderColor"] = border
    if "background" in tier:
        style["SetBackgroundColor"] = tier["background"]
    if level == "wanted":
        # A gear label keeps its type's border, which says why the item is shown.
        style.update(SetTextColor=BLACK, SetBackgroundColor=colour, SetBorderColor=border if gear else WHITE)
    if level == "valuable":
        style["PlayEffect"] = f"{palette['colour']} Temp"
    # Only levels from signals_from up sound an alert, with a lasting beam and a minimap icon.
    # Other shown drops keep the game's drop sound.
    if has_signals(level, signals_from):
        signal = tier["signal"]
        style["PlayAlertSound"] = f"{palette['sound']} {signal['volume']}"
        style["PlayEffect"] = palette["colour"]
        style["MinimapIcon"] = f"{signal['size']} {palette['colour']} {palette['shape']}"
    return style


def exceptional_style() -> dict[str, str]:
    """The look of gear with more sockets than its class normally takes, a top drop of its own."""
    return dict(EXCEPTIONAL_STYLE)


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


# The legend shows the level ladder in this type's colour.
LEGEND_TYPE = "currency"
LEGEND_KEY = ("The label's construction shows the level and its colour shows the type. Red and the star are "
              "only for top drops. The sound, lasting beam and minimap icon start at {signals}.")


def style_legend(signals_from: str = DEFAULT_SIGNALS_FROM) -> dict:
    """Sample looks for the companion's legend card, built from the same styles as the filter.

    ladder is one type at every shown level, types every type at the wanted level, and gear the
    gear samples: plain rarities, a crafting base, wanted gear and the two top looks.
    """
    shown = [level for level in LEVEL_NAMES if level not in ("hidden", "quiet")]
    ladder = [{"level": level, "name": level_name(level), "style": filter_style(LEGEND_TYPE, level, signals_from=signals_from)}
              for level in shown]
    types = [{"type": name, "label": palette["label"], "style": filter_style(name, "wanted", signals_from=signals_from)}
             for name, palette in CATEGORIES.items() if not palette.get("gear") and name != "quest"]
    gear = [{"label": f"{rarity} gear", "style": filter_style("salvage", "on_the_way", rarity, signals_from)}
            for rarity in ("Normal", "Magic", "Rare")]
    gear += [
        {"label": "Crafting base", "style": filter_style("crafting_bases", "valuable", "Magic", signals_from)},
        {"label": "Wanted gear", "style": filter_style("wanted_gear", "wanted", "Rare", signals_from)},
        {"label": "Top: unidentified tier 5", "style": filter_style("high_tier_or_exceptional", "top", "Magic", signals_from)},
        {"label": "Top: extra socket", "style": exceptional_style()},
    ]
    return {"type": LEGEND_TYPE, "typeLabel": CATEGORIES[LEGEND_TYPE]["label"], "ladder": ladder, "types": types,
            "gear": gear, "key": LEGEND_KEY.format(signals=level_name(signals_from))}


def style_ladder(signals_from: str = DEFAULT_SIGNALS_FROM) -> dict:
    """The display levels and palette for the companion, with a currency sample per level and the legend."""
    return {"levels": LEVELS, "names": {level: level_name(level) for level in LEVELS}, "categories": CATEGORIES,
            "rarities": RARITY_COLOURS, "signalsFrom": signals_from,
            "samples": {level: filter_style("currency", level, signals_from=signals_from) for level in LEVELS},
            "legend": style_legend(signals_from)}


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
LEVEL_FIELDS = {"label": _text, "font": _number(1, 45), "background": _colour}
SIGNAL_FIELDS = {"volume": _number(0, MAX_VOLUME), "size": _number(0, 2)}
TYPE_FIELDS = {"label": _text, "text": _colour, "border": _colour, "colour": _one_of(EFFECT_COLOURS),
               "shape": _one_of(ICON_SHAPES), "sound": _number(SOUND_IDS.start, SOUND_IDS.stop - 1), "gear": _flag}
# Kept for top drops: no type may use them, so they always mean a top drop.
TOP_COLOUR = "Red"
TOP_SHAPE = "Star"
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
              "levels": _mapping, "rarity_colours": _mapping, "top_style": _mapping, "exceptional_style": _mapping,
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
    for section in ("top_style", "exceptional_style"):
        for keyword, value in data[section].items():
            refused = style_problems({keyword: value}) if type(value) in (str, int) else ["must be text or a number"]
            problems += [f"{section}.{keyword}: {problem}" for problem in refused]
    top_sound = str(data["top_style"].get("PlayAlertSound", "")).split()[:1]
    problems += [f"types.{name} is missing; the code refers to it" for name in REQUIRED_TYPES if name not in types]
    markers: dict[tuple, str] = {}
    for name, palette in types.items():
        key = f"types.{name}"
        gear = isinstance(palette, dict) and palette.get("gear") is True
        # filter_style() gives quest items a fixed look and sound. Gear takes its text colour from
        # its rarity and has a border of its own.
        needed = ("text",) if name == "quest" else ("border", "sound") if gear else ("text", "sound")
        # The beam and the icon always come with the sound, so every type needs a colour and shape.
        palette = _checked(problems, key, palette, TYPE_FIELDS, ("label", *needed, "colour", "shape"))
        if palette.get("colour") == TOP_COLOUR and name != "quest":
            problems.append(f"{key}.colour {TOP_COLOUR} is kept for top drops")
        if palette.get("shape") == TOP_SHAPE:
            problems.append(f"{key}.shape {TOP_SHAPE} is kept for top drops")
        if "sound" in palette and [str(palette["sound"])] == top_sound:
            problems.append(f"{key}.sound {palette['sound']} is kept for top drops")
        if {"colour", "shape"} <= set(palette) and name != "quest":
            same = markers.setdefault((palette["colour"], palette["shape"]), name)
            if same != name:
                problems.append(f"{key} has the same colour and shape as types.{same}")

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
EXCEPTIONAL_STYLE: dict[str, str] = {keyword: str(value) for keyword, value in _DATA["exceptional_style"].items()}
# Each type has a text colour (the type colour, also its border and the wanted fill), a beam and
# minimap icon colour with an icon shape, and an alert sound. Gear categories (gear: True) take
# their text colour from the item's rarity and have their own border.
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
