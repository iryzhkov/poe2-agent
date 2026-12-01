"""The shared loot display levels and the colour language of generated rules.

The colour language follows the idea of NeverSink's Path of Exile 2 filter: the hue tells what
type of item dropped and the intensity tells what it is worth. The levels match NeverSink's
currency tiers S to E.

- top (S): red text and border on a white background, the largest font, a red beam, a large red
  star on the minimap and the loudest sound. It is the same for every type, so it always stands
  out from everything else.
- wanted (A): white text and border on the type's strong background, a beam and a large minimap
  icon in the type's colour.
- valuable (B): black text and border on the type's strong background, a beam and a medium icon.
- detour (C): black text and border on a lighter shade of that background, a beam and a medium
  icon.
- notable (D): black text on a pale shade, with the type's border and a soft sound, without a
  beam or a minimap icon.
- on_the_way (E): the type's text colour and border, without an alert sound, background, beam
  or minimap icon, so drops worth picking up on the way stay readable without pulling the route.
- quiet: the type's text colour only, in a small font and without a drop sound.

Only top, wanted, valuable and detour drops carry a beam and a minimap icon, because those are
the drops worth changing the route for.

Gear categories, and items with a rarity, keep the rarity colour as text, so a Rare stays yellow,
and show their category through the border and a dark background instead.

The game refuses a whole filter when one line is invalid, so only colours, effect names, icon
shapes, sound numbers and font sizes documented for Path of Exile 2 are used here; see
style_problems().
"""

# NeverSink uses sounds 6, 2 and 3 for its apex, currency and gear signals.
LEVELS = {
    "hidden": {"label": "Hidden", "font": 0, "volume": 0},
    "quiet": {"label": "Barely shown", "font": 26, "volume": 0},
    "on_the_way": {"label": "Pick up if on the way", "font": 34, "volume": 0},
    "notable": {"label": "Worth a look", "font": 38, "volume": 60, "sound": 3, "shade": 0.5},
    "detour": {"label": "Go out of the way", "font": 42, "volume": 180, "sound": 2, "size": 1, "shade": 0.25},
    "valuable": {"label": "Valuable: go out of the way", "font": 42, "volume": 220, "sound": 2, "size": 1,
                 "shade": 0},
    "wanted": {"label": "Go out of the way for a wanted item", "font": 44, "volume": 240, "sound": 5, "size": 0,
               "shade": 0},
    "top": {"label": "Top", "font": 45, "volume": 300, "sound": 6, "size": 0},
}
RARITY_COLOURS = {
    "Normal": "200 200 200 255",
    "Magic": "136 136 255 255",
    "Rare": "255 255 119 255",
    "Unique": "175 96 37 255",
}
WHITE = "255 255 255 255"
TOP_STYLE = {
    "SetFontSize": "45", "SetTextColor": "255 0 0 255", "SetBorderColor": "255 0 0 255",
    "SetBackgroundColor": WHITE, "PlayAlertSound": "6 300", "PlayEffect": "Red", "MinimapIcon": "0 Red Star",
}
# Top gear keeps its rarity text, so it sits on a dark red background inside the red border.
TOP_DARK = "70 0 0 255"
# Each type has a text colour (also its border), a strong background that black and white text
# both read on, and a beam and minimap icon colour with an icon shape. Gear categories
# (gear: True) take their text colour from the item's rarity and use their own border and a
# dark background.
CATEGORIES = {
    "currency": {"label": "Currency", "text": "240 207 132 255", "background": "245 105 90 255",
                 "colour": "Yellow", "shape": "Circle"},
    "sagas": {"label": "Sagas", "text": "130 205 255 255", "background": "60 145 255 255",
              "colour": "Blue", "shape": "Cross"},
    "ritual": {"label": "Omens", "text": "255 125 125 255", "background": "225 60 75 255",
               "colour": "Orange", "shape": "Moon"},
    "delirium": {"label": "Delirium", "text": "225 225 240 255", "background": "160 160 195 255",
                 "colour": "Grey", "shape": "Raindrop"},
    "breach": {"label": "Breach", "text": "195 145 255 255", "background": "165 85 255 255",
               "colour": "Purple", "shape": "Kite"},
    "expedition": {"label": "Expedition", "text": "230 190 130 255", "background": "205 140 65 255",
                   "colour": "Brown", "shape": "Kite"},
    "abyss": {"label": "Abyss", "text": "140 235 140 255", "background": "80 195 100 255",
              "colour": "Green", "shape": "Moon"},
    "fragments": {"label": "Fragments and splinters", "text": "240 130 255 255", "background": "220 0 255 255",
                  "colour": "Pink", "shape": "Hexagon"},
    "socketables": {"label": "Runes, soul cores and idols", "text": "110 230 210 255",
                     "background": "45 190 170 255", "colour": "Cyan", "shape": "Hexagon"},
    "gems": {"label": "Gems", "text": "20 240 240 255", "background": "20 190 225 255",
             "colour": "Cyan", "shape": "Triangle"},
    "unique": {"label": "Uniques", "text": RARITY_COLOURS["Unique"], "background": "188 96 37 255",
               "colour": "Brown", "shape": "Star"},
    "relics": {"label": "Relics", "text": "210 188 237 255", "background": "165 115 230 255",
               "colour": "Purple", "shape": "Square"},
    "waystones": {"label": "Waystones", "text": "200 200 200 255", "background": "215 215 215 255",
                  "wanted_text": "0 0 0 255", "colour": "White", "shape": "Square"},
    "tablets": {"label": "Tablets", "text": "255 145 60 255", "background": "240 125 40 255",
                "colour": "Orange", "shape": "Diamond"},
    "jewels": {"label": "Jewels", "text": "100 150 255 255", "background": "90 125 255 255",
               "colour": "Blue", "shape": "Diamond"},
    "flasks_and_charms": {"label": "Flasks and charms", "text": "225 75 135 255", "background": "220 80 150 255",
                          "colour": "Pink", "shape": "Raindrop"},
    "wanted_gear": {"label": "Wanted gear", "gear": True, "border": "0 200 150 255",
                    "background": "0 70 55 255", "colour": "Green", "shape": "Kite"},
    "crafting_bases": {"label": "Crafting and chance bases", "gear": True, "border": "145 215 40 255",
                       "background": "45 70 0 255", "colour": "Yellow", "shape": "Pentagon"},
    "high_tier_or_exceptional": {"label": "High tier or exceptional gear", "gear": True,
                                 "border": "255 50 180 255", "background": "80 0 55 255",
                                 "colour": "Pink", "shape": "UpsideDownHouse"},
    "salvage": {"label": "Salvage", "gear": True, "border": "105 135 100 255", "background": "30 40 30 255"},
    "quest": {"label": "Quest items", "text": "74 230 58 255", "colour": "Green", "shape": "Pentagon"},
}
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
# poe.ninja exchange categories that name a league mechanic, by palette type.
ECONOMY_TYPES = {"Fragments": "fragments", "Runes": "socketables", "SoulCores": "socketables",
                 "Idols": "socketables", "Ritual": "ritual", "Abyss": "abyss", "Delirium": "delirium",
                 "Breach": "breach", "Expedition": "expedition"}
SOCKETABLE_CLASSES = ("Augment", "Delve Socketable Currency", "Delve Stackable Socketable Currency")
FRAGMENT_CLASSES = ("Map Fragments", "Misc Map Items", "Vault Keys", "Breachstones")
ABYSS_BONES = ("Jawbone", "Rib", "Collarbone", "Cranium", "Vertebrae")


BLACK = "0 0 0 255"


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
    # Ordinary pickups are silent: on_the_way keeps only the game's drop sound and quiet has none.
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
    if item_class == "Omen":
        return "sagas" if name.endswith(" Saga") else "ritual"
    if economy_category in ECONOMY_TYPES:
        return ECONOMY_TYPES[economy_category]
    if "Expedition" in item_class or name.endswith(" Artifact") or name == "Exotic Coinage":
        return "expedition"
    if name.startswith("Distilled ") or name.startswith("Simulacrum"):
        return "delirium"
    if item_class == "Wombgifts" or name.startswith("Breach") or name.endswith(" Catalyst"):
        return "breach"
    if name.split(" ")[-1] in ABYSS_BONES:
        return "abyss"
    if item_class in FRAGMENT_CLASSES or name.endswith(" Splinter"):
        return "fragments"
    if item_class in SOCKETABLE_CLASSES:
        return "socketables"
    return "currency"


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
