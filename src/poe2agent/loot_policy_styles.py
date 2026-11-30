"""The shared loot display levels and category accents."""

# NeverSink uses sounds 6, 2 and 3 for its apex, currency and gear signals.
LEVELS = {
    "hidden": {"label": "Hidden", "font": 0, "volume": 0},
    "quiet": {"label": "Barely shown", "font": 26, "volume": 0},
    "on_the_way": {"label": "Pick up if on the way", "font": 34, "volume": 60, "sound": 3,
                   "size": 2, "colour": "White"},
    "detour": {"label": "Go out of the way", "font": 42, "volume": 180, "sound": 2,
               "size": 2, "colour": "Yellow", "beam": "Yellow"},
    "wanted": {"label": "Go out of the way for a wanted item", "font": 44, "volume": 240, "sound": 5,
               "size": 1, "colour": "Purple", "beam": "Purple"},
    "top": {"label": "Top", "font": 45, "volume": 300, "sound": 6,
            "size": 0, "colour": "Red", "beam": "Red"},
}
RARITY_COLOURS = {
    "Normal": "200 200 200 255",
    "Magic": "136 136 255 255",
    "Rare": "255 255 119 255",
    "Unique": "175 96 37 255",
}
# The text colour identifies the item or rarity. The border and shape identify
# its filter category even when several categories use the same text colour.
CATEGORIES = {
    "currency": {"text": "240 207 132 255", "border": "240 207 132 255", "shape": "Circle"},
    "unique": {"text": RARITY_COLOURS["Unique"], "border": "188 96 37 255", "shape": "Star"},
    "gems": {"text": "20 240 240 255", "border": "20 200 240 255", "shape": "Triangle"},
    "waystones": {"text": RARITY_COLOURS["Normal"], "border": "170 175 180 255", "shape": "Square"},
    "tablets": {"text": RARITY_COLOURS["Normal"], "border": "255 115 35 255", "shape": "Diamond"},
    "fragments": {"text": "240 207 132 255", "border": "125 55 225 255", "shape": "Hexagon"},
    "wanted_gear": {"border": "0 200 150 255", "shape": "Kite"},
    "crafting_bases": {"border": "145 215 40 255", "shape": "Pentagon"},
    "high_tier_or_exceptional": {"border": "255 50 180 255", "shape": "UpsideDownHouse"},
    "jewels": {"border": "70 70 235 255", "shape": "Moon"},
    "flasks_and_charms": {"border": "225 75 135 255", "shape": "Raindrop"},
    "salvage": {"border": "105 135 100 255"},
    "quest": {"text": "74 230 58 255", "shape": "Pentagon"},
    "relics": {"text": "210 188 237 255", "border": "100 45 160 255", "shape": "Square"},
}


def filter_style(category: str, level: str, rarity: str = "Normal") -> dict[str, str]:
    palette, tier = CATEGORIES[category], LEVELS[level]
    if level == "hidden":
        return {}
    if category == "quest":
        # NeverSink Campaign leaves the border and background at their game defaults.
        return {"SetFontSize": "42", "SetTextColor": palette["text"], "PlayAlertSound": "3 300",
                "PlayEffect": "Green", "MinimapIcon": "0 Green Pentagon"}
    style = {
        "SetFontSize": str(tier["font"]),
        "SetTextColor": RARITY_COLOURS[rarity] if rarity != "Normal" else palette.get("text", RARITY_COLOURS[rarity]),
        "SetBorderColor": palette["border"],
    }
    if tier["volume"]:
        style["PlayAlertSound"] = f"{tier['sound']} {tier['volume']}"
    else:
        style["DisableDropSound"] = ""
    if "beam" in tier:
        style["PlayEffect"] = tier["beam"]
    if "colour" in tier and "shape" in palette:
        style["MinimapIcon"] = f"{tier['size']} {tier['colour']} {palette['shape']}"
    return style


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
