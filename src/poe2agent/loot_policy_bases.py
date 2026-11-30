"""Shared Item Level and base selection rules for crafting."""

from __future__ import annotations

import re
from collections import defaultdict
from statistics import mean

from . import loot_policy as policy
from .filters import FilterError
from .gamedata import clean_text
from .search_goals import game_data
from .library import WAYSTONE_TIER_OFFSET

ARMOUR_KEYS = ("armour", "evasion", "energyShield")
TWO_HAND = ("Two Hand", "Bows", "Crossbows", "Staves", "Quarterstaves", "Talismans")


def eligible_area(item_level: int) -> int:
    """Rare and Unique monsters can drop items two levels above Area Level."""
    return max(WAYSTONE_TIER_OFFSET + 1, item_level - 2)


def _damage(properties: dict) -> float:
    def number(value) -> float:
        if isinstance(value, (int, float)):
            return value
        if isinstance(value, dict):
            return sum(number(part) for part in value.values())
        return 0

    return sum(number(value) for key, value in properties.items()
               if ("damage" in key and "critical" not in key) or key.startswith("damage_"))


def _implicits(base: dict, mods: dict) -> list[tuple[str, float]]:
    lines = []
    for mod_id in base.get("implicits", []):
        for text in clean_text(mods.get(mod_id, {}).get("text")).splitlines():
            values = [float(value) for value in re.findall(r"\d+(?:\.\d+)?", text)]
            if values:
                signature = re.sub(r"\d+(?:\.\d+)?", "#", text.lower())
                signature = re.sub(r"\(#-#\)", "#", signature)
                lines.append((signature, mean(values)))
    return lines


def computed_bases(game, wanted_implicits: list[str], additions=()) -> dict[str, list[dict]]:
    """Pick one base per defence mix or implicit family, or the highest weapon damage."""
    if game is None:
        return {}
    data = game_data(game.dir)
    try:
        raw = {item.get("name"): item for item in data.bases.values()}
        mods = data.mods
    except FileNotFoundError:
        raw, mods = {}, {}
    best: dict[tuple[str, str], tuple] = {}
    recorded = {}
    keywords = tuple(value.casefold() for value in wanted_implicits)
    for base in game.bases:
        name, item_class, level = base["name"], base["itemClass"], base["dropLevel"]
        mix = tuple(base[key] for key in ARMOUR_KEYS)
        current = raw.get(name, {})
        properties = current.get("properties") or {}
        implicit_lines = [clean_text(mods.get(mod_id, {}).get("text")) for mod_id in current.get("implicits", [])]
        recorded[name] = [line for line in implicit_lines if line]
        if any(mix):
            family = "/".join(key for key, value in zip(ARMOUR_KEYS, mix) if value)
            scale = (1, 1, 5)
            score = sum(value * unit for value, unit in zip(mix, scale))
            implicit_families = _implicits(current, mods)
            keys = [(f"{family}:{signature}", score + power / 1000) for signature, power in implicit_families
                    if any(word in signature for word in keywords)]
        elif item_class in policy.JEWELLERY_CLASSES:
            keys = _implicits(raw.get(name, {}), mods)
        elif item_class in policy.SALVAGE_CLASSES:
            keys = [("damage", _damage(properties)), *_implicits(raw.get(name, {}), mods)]
        else:
            continue
        for family, score in keys:
            candidate = score, level, name
            if candidate > best.get((item_class, family), (-1, -1, "")):
                best[item_class, family] = candidate
    by_class: dict[str, set[str]] = defaultdict(set)
    for (item_class, _), (_, _, name) in best.items():
        by_class[item_class].add(name)
    for name in additions:
        if (base := game.base(name)) is not None:
            by_class[base["itemClass"]].add(name)
    return {key: [{"name": name, "implicits": recorded[name]} for name in sorted(names)]
            for key, names in sorted(by_class.items())}


def crafting_rules(config: dict, campaign: dict, game, resolve) -> list[dict]:
    if not config or game is None:
        return []
    min_level = config.get("min_item_level", 82)
    start = resolve(config["from"]) if "from" in config else eligible_area(min_level)
    end = resolve(config["to"]) if "to" in config else None
    if end is not None and end <= start:
        raise FilterError("crafting_bases.to must follow crafting_bases.from.")
    computed = computed_bases(game, config.get("armour_implicits", []), config.get("add", []))
    removed = set(config.get("remove", []))
    selected = (set(config.get("add", [])) | {base["name"] for bases in computed.values() for base in bases}) - removed
    classes = {*campaign.get("weapons", []), *campaign.get("offhand", [])}
    defence = campaign.get("defence", [])
    allowed = set(defence[-1]["allow"]) if defence else set()
    groups: dict[tuple[bool, int], list[str]] = defaultdict(list)
    for base in game.bases:
        if base["name"] not in selected:
            continue
        item_class = base["itemClass"]
        mix = "/".join(key for key, value in zip(policy.DEFENCES, ARMOUR_KEYS) if base[value])
        preferred = item_class in classes or (item_class in policy.ARMOUR and mix in allowed)
        sockets = 3 if item_class == "Body Armours" or any(item_class.startswith(key) for key in TWO_HAND) else 2
        groups[preferred, sockets].append(base["name"])

    exceptional = []
    ordinary = []
    for (preferred, sockets), names in sorted(groups.items()):
        for rank in ("Normal", "Magic"):
            match = {"BaseType": policy.exact(sorted(set(names))), "Rarity": rank, "Corrupted": False,
                     "ItemLevel": f">= {min_level}"}
            for key, amount in (("Quality", 21), ("Sockets", sockets)):
                exceptional.append(policy.make_rule(
                    f"crafting-exceptional-{len(exceptional)}", {**match, key: f">= {amount}"},
                    start, end, category="high_tier_or_exceptional",
                    level="top" if preferred else "wanted", rarity=rank, kind="crafting_exceptional",
                ))
            ordinary.append(policy.make_rule(
                f"crafting-base-{len(ordinary)}", match, start, end,
                category="crafting_bases", level="wanted" if preferred else "detour", rarity=rank, kind="crafting",
            ))
    return [*exceptional, *ordinary]


def reroll_rules(config: list[dict], resolve, game) -> tuple[list[dict], list[dict]]:
    rules, hides = [], []
    try:
        modifiers = game_data(game.dir).mods if game is not None else {}
    except FileNotFoundError:
        modifiers = {}
    for index, entry in enumerate(config):
        item_class, target = entry["class"], entry["target_mod"]
        match = {"Class": policy.exact([item_class]), "Corrupted": False}
        starts = [resolve(band["from"]) if "from" in band else 1 for band in entry["bands"]]
        if sorted(set(starts)) != starts:
            raise FilterError("reroll_bases bands must have increasing start milestones.")
        relevant = [(mod["required_level"], mod["name"]) for mod_id, mod in modifiers.items()
                    if re.fullmatch(re.escape(target) + r"\d*", mod_id) and mod.get("name")
                    and mod.get("required_level", 0) >= entry["bands"][0]["min_item_level"]]
        names = policy.unambiguous_affixes({name for _, name in relevant},
                                          {mod["name"] for mod in modifiers.values() if mod.get("name")})
        for order, (required_level, name) in enumerate(sorted(set(relevant), reverse=True)):
            if name not in names:
                continue
            for rarity in ("Magic", "Rare"):
                level = "wanted" if order == 0 else "detour"
                rules.append(policy.make_rule(
                    f"reroll-existing-{index}-{order}-{rarity.lower()}",
                    {**match, "Identified": True, "Rarity": rarity, "ItemLevel": f">= {required_level}",
                     "HasExplicitMod": {"op": ">=", "values": [1, name]}},
                    1, None, category="wanted_gear", level=level, rarity=rarity, kind="affix",
                ))
        for n, (band, start) in enumerate(zip(entry["bands"], starts)):
            next_start = starts[n + 1] if n + 1 < len(starts) else None
            end = resolve(band["to"]) if "to" in band else next_start
            if end is not None and (end <= start or (next_start is not None and end > next_start)):
                raise FilterError("reroll_bases bands must be nonempty and cannot overlap.")
            min_level = band["min_item_level"]
            for rarity in ("Normal", "Magic", "Rare"):
                level = band.get("rare_level", "detour") if rarity == "Rare" else band.get("level", "on_the_way")
                rules.append(policy.make_rule(
                    f"reroll-base-{index}-{n}-{rarity.lower()}",
                    {**match, "Rarity": rarity, "ItemLevel": f">= {min_level}"}, start, end,
                    category="crafting_bases", level=level, rarity=rarity, kind="reroll",
                ))
            if band.get("hide_lower_item_levels"):
                hides.append(policy.make_rule(
                    f"reroll-hide-{index}-{n}", {**match, "Rarity": "<= Magic", "ItemLevel": f"< {min_level}"},
                    start, end, action="hide", kind="reroll",
                ))
    return rules, hides
