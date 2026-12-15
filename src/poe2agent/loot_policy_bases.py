"""Shared Item Level and base selection rules for crafting."""

from __future__ import annotations

import re
from collections import defaultdict
from statistics import mean

from . import loot_policy as policy, stash_rules
from .filters import FilterError
from .gamedata import clean_text
from .search_goals import game_data
from .library import WAYSTONE_TIER_OFFSET

ARMOUR_KEYS = ("armour", "evasion", "energyShield")
TWO_HAND = ("Two Hand", "Bows", "Crossbows", "Staves", "Quarterstaves", "Talismans")
# Wands and Staves have no damage. What sets a caster base apart is whether it can roll every
# element's spell level modifiers; an element-locked base carries no_<element>_spell_mods tags.
CASTER_CLASSES = ("Wands", "Staves")
SPELL_ELEMENTS = ("fire", "cold", "lightning", "chaos", "physical")
# Caster bases added when the game data has them. Spellslinger is not in the 0.5 data.
OPTIONAL_CASTER_BASES = ("Spellslinger",)
# Runeforged and Runemastered bases never drop: a player turns a normal base into one.
RUNEFORGED_PREFIXES = ("Runeforged ", "Runemastered ")
# A breakpoint's modifier id is the family prefix, an optional tier number and optional underscores.
MOD_SUFFIX = r"\d*_*"
# Tiers at or below this item level are not breakpoints: every drop already has them.
BREAKPOINT_FLOOR = 5
# A breakpoint less than this many levels below the next one is merged into the next one.
MERGE_GAP = 2
# The highest item level a modifier tier needs.
MAX_BREAKPOINT_ITEM_LEVEL = 82
# hide_below_top starts at Waystone Tier 15 (Area Level 79) unless its from says otherwise.
HIDE_BELOW_TOP_TIER = 15
# How many breakpoints a window's item level threshold lags behind its own breakpoint.
DEFAULT_SLACK_BREAKPOINTS = policy.DEFAULT_SLACK_BREAKPOINTS
# Armour and off-hand classes whose Runeforged forms add Runic Ward, by display and RePoE name.
RUNIC_CLASSES = (*policy.ARMOUR, "Shields", "Bucklers", "Foci")
RUNIC_ITEM_CLASSES = ("Body Armour", "Boots", "Gloves", "Helmet", "Shield", "Buckler", "Focus")
DEFAULT_CURRENCY_BREAKPOINTS = policy.DEFAULT_CURRENCY_BREAKPOINTS
DEFAULT_BREAKPOINT_FROM = policy.DEFAULT_BREAKPOINT_FROM
DEFAULT_BREAKPOINT_LEVELS = policy.DEFAULT_BREAKPOINT_LEVELS
DEFAULT_KEEP_PER_FAMILY = policy.DEFAULT_KEEP_PER_FAMILY
DEFAULT_NEAR_BEST = policy.DEFAULT_NEAR_BEST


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


def _spell_element(base: dict) -> str:
    """The one element a locked caster base rolls spell levels for, or 'unrestricted'."""
    tags = set(base.get("tags") or ())
    allowed = [element for element in SPELL_ELEMENTS if f"no_{element}_spell_mods" not in tags]
    return allowed[0] if len(allowed) == 1 else "unrestricted"


def _ward(properties: dict) -> float:
    value = properties.get("ward")
    return float(value.get("max") or value.get("min") or 0) if isinstance(value, dict) else float(value or 0)


def runeforged(base: dict) -> bool:
    """Whether a RePoE base is a runeforged form that never drops on its own."""
    return "runeforged" in (base.get("tags") or ()) or str(base.get("name", "")).startswith(RUNEFORGED_PREFIXES)


def runic_sources(game) -> tuple[list[tuple[str, str, float]], list[str]]:
    """Each Runeforged armour base as (its normal source base, its class, its Runic Ward), and the
    Runeforged armour bases whose source base the game data does not have."""
    try:
        bases = game_data(game.dir).bases
    except FileNotFoundError:
        return [], []
    found, missing = [], []
    for item in bases.values():
        name = str(item.get("name", ""))
        if item.get("release_state") != "released" or not name.startswith("Runeforged "):
            continue
        source = game.base(name.removeprefix("Runeforged "))
        if source is None or source["itemClass"] not in RUNIC_CLASSES:
            if source is None and item.get("item_class") in RUNIC_ITEM_CLASSES:
                missing.append(name)
            continue
        found.append((source["name"], source["itemClass"], _ward(item.get("properties") or {})))
    return found, sorted(set(missing))


def _candidates(game, wanted_implicits, plain: bool = False) -> tuple[list[tuple], dict[str, list[str]]]:
    """Every base's families as (item class, family, score, drop level, name, note) rows, and its implicits.

    Armour is scored by its defences in each implicit family the wanted keywords name; plain adds
    one family per defence mix, which the breakpoint windows need because most armour has no
    implicit. Each armour class and defence mix also keeps its runic pick: the normal base whose
    Runeforged form has the most Runic Ward. Jewellery is grouped by implicit. Wands and Staves
    have no damage, so the family that matters is whether a base can roll every element's spell
    level mods. Unrestricted bases form one family and each element's locked bases another, all
    ranked by drop level: locked bases are slightly less wanted but still good crafting stock.
    Other weapons keep the most base damage and the best base of each implicit family.
    Runeforged and Runemastered bases never drop, so they are never picked themselves.
    """
    if game is None:
        return [], {}
    data = game_data(game.dir)
    try:
        raw = {item.get("name"): item for item in data.bases.values() if not runeforged(item)}
        mods = data.mods
    except FileNotFoundError:
        raw, mods = {}, {}
    rows = []
    recorded = {}
    keywords = tuple(value.casefold() for value in wanted_implicits)

    def defence(base: dict) -> tuple[str, float]:
        mix = tuple(base[key] for key in ARMOUR_KEYS)
        return "/".join(key for key, value in zip(ARMOUR_KEYS, mix) if value), sum(
            value * unit for value, unit in zip(mix, (1, 1, 5)))

    for base in game.bases:
        name, item_class, level = base["name"], base["itemClass"], base["dropLevel"]
        if name.startswith(RUNEFORGED_PREFIXES):
            continue
        current = raw.get(name, {})
        properties = current.get("properties") or {}
        implicit_lines = [clean_text(mods.get(mod_id, {}).get("text")) for mod_id in current.get("implicits", [])]
        recorded[name] = [line for line in implicit_lines if line]
        family, score = defence(base)
        if family:
            implicit_families = _implicits(current, mods)
            keys = [(f"{family}:{signature}", score + power / 1000) for signature, power in implicit_families
                    if any(word in signature for word in keywords)]
            if plain:
                keys.append((family, score))
        elif item_class in policy.JEWELLERY_CLASSES:
            keys = _implicits(current, mods)
        elif item_class in CASTER_CLASSES and current:
            keys = [(f"spell:{_spell_element(current)}", 0)]
            keys += _implicits(current, mods)
        elif item_class in policy.SALVAGE_CLASSES and (not plain or item_class not in RUNIC_CLASSES):
            # Armour without defences, such as a Golden Greaves, is a damage base only to computed_bases.
            keys = [("damage", _damage(properties)), *_implicits(current, mods)]
        else:
            continue
        rows.extend((item_class, key, value, level, name, None) for key, value in keys)
    for source, item_class, ward in runic_sources(game)[0]:
        base = game.base(source)
        family, score = defence(base)
        if family and ward:
            rows.append((item_class, f"runic:{family}", ward * 100000 + score, base["dropLevel"], source,
                         f"best Runic Ward when runeforged: {ward:g}"))
    return rows, recorded


def computed_bases(game, wanted_implicits: list[str], additions=()) -> dict[str, list[dict]]:
    """Pick one base per defence mix or implicit family, or the highest weapon damage."""
    if game is None:
        return {}
    rows, recorded = _candidates(game, wanted_implicits)
    best: dict[tuple[str, str], tuple] = {}
    for item_class, family, score, level, name, _ in rows:
        candidate = score, level, name
        if candidate > best.get((item_class, family), (-1, -1, "")):
            best[item_class, family] = candidate
    by_class: dict[str, set[str]] = defaultdict(set)
    for (item_class, _), (_, _, name) in best.items():
        by_class[item_class].add(name)
    for name in additions:
        if (base := game.base(name)) is not None:
            by_class[base["itemClass"]].add(base["name"])
    return {key: [{"name": name, "implicits": recorded.get(name, [])} for name in sorted(names)]
            for key, names in sorted(by_class.items())}


def ladder_bases(rows: list[tuple], item_class: str, low: int, high: int | None, keep: int = 1,
                 near_best: float = 1.0) -> dict[str, list[str]]:
    """The bases that are among the best of their family at some item level from low to high,
    each with the families it was picked for and its score against the family's best.

    An item can only be a base whose drop level is at most its item level, so the window looks at
    two item levels: its breakpoint, for items that cannot be a newer base yet, and the last item
    level before the next breakpoint (or any item level for the last window). A base that better
    ones of its family already replaced at the breakpoint is left out. At each of the two a family
    keeps up to keep bases, but a runner-up only while its score is at least near_best of the best
    score: a family with one clear winner keeps one. Placeholder [DNT] bases never drop.
    """
    families: dict[str, list[tuple]] = defaultdict(list)
    for row_class, family, score, level, name, note in rows:
        if row_class == item_class and not name.startswith("[DNT]"):
            families[family].append((score, level, name, note or ""))
    chosen: dict[str, list[str]] = defaultdict(list)
    for family, options in sorted(families.items()):
        for step in sorted({low, max(low, high - 1) if high is not None else 100}):
            ranked = sorted((option for option in options if option[1] <= step), reverse=True)
            if not ranked:
                continue
            best = ranked[0][0]
            for score, _, name, note in ranked[:keep]:
                share = score / best if best > 0 else 1.0
                if share < near_best:
                    break
                label = f"{family} {share:.0%}" + (f" ({note})" if note else "")
                if not any(existing.startswith(family + " ") for existing in chosen[name]):
                    chosen[name].append(label)
    return dict(chosen)


def _additions(game, config: dict) -> list[str]:
    """The add list, plus the optional caster bases this game version has."""
    names = list(config.get("add", []))
    names += [base["name"] for base in game.bases
              if base["name"].startswith(OPTIONAL_CASTER_BASES) and base["name"] not in names]
    return names


def _pool_ids(data, item_class: str) -> set[str] | None:
    try:
        pool = stash_rules.class_pool(data, item_class)
    except (FileNotFoundError, KeyError, ValueError):
        return None
    return {row[0] for rows in pool.values() for row in rows}


def class_breakpoints(mods: dict, pool: set[str] | None, prefixes: list[str],
                      currency: list[dict] | tuple = ()) -> list[dict]:
    """The item levels where a class unlocks a new tier of one of its key modifier families.

    A prefix names a family by modifier id: Boots' MovementVelocity matches MovementVelocity1 to
    MovementVelocity6, and a trailing underscore id such as LocalIncreasedEnergyShieldPercent7_
    still belongs to its family. Only modifiers in pool (the class's own modifier pool, when
    known) count. Tiers are numbered from the best, T1. Currency breakpoints add the item levels
    some orbs need. Levels at or below BREAKPOINT_FLOOR are dropped, and a level less than
    MERGE_GAP below the next one is merged into it: the higher level unlocks both tiers.
    """
    unlocks: dict[int, list[dict]] = defaultdict(list)
    for prefix in prefixes:
        pattern = re.compile(re.escape(prefix) + MOD_SUFFIX)
        tiers = sorted(((mod.get("required_level", 0), mod_id) for mod_id, mod in mods.items()
                        if pattern.fullmatch(mod_id) and (pool is None or mod_id in pool)
                        and mod.get("domain", "item") == "item"
                        and mod.get("generation_type", "prefix") in ("prefix", "suffix")), reverse=True)
        for rank, (level, mod_id) in enumerate(tiers, 1):
            text = " / ".join(clean_text(mods[mod_id].get("text")).splitlines()) or mod_id
            unlocks[level].append({"level": level, "text": f"{text} (T{rank})", "mod": mod_id})
    for row in currency:
        unlocks[row["item_level"]].append({"level": row["item_level"], "text": row["label"]})
    kept: list[dict] = []
    for level in sorted((level for level in unlocks if level > BREAKPOINT_FLOOR), reverse=True):
        if kept and kept[-1]["level"] - level < MERGE_GAP:
            kept[-1]["unlocks"] = [*unlocks[level], *kept[-1]["unlocks"]]
        else:
            kept.append({"level": level, "unlocks": list(unlocks[level])})
    return kept[::-1]


def breakpoint_table(config: dict, game) -> dict[str, list[dict]]:
    """Each configured class's breakpoints, from the game data; empty without modifier data."""
    if game is None or not config.get("breakpoints"):
        return {}
    try:
        data = game_data(game.dir)
        mods = data.mods
    except FileNotFoundError:
        return {}
    currency = config.get("currency_breakpoints", DEFAULT_CURRENCY_BREAKPOINTS)
    table = {}
    for entry in config["breakpoints"]:
        points = class_breakpoints(mods, _pool_ids(data, entry["class"]), entry["mods"], currency)
        if points:
            table[entry["class"]] = points
    return table


def _preference(campaign: dict):
    classes = {*campaign.get("weapons", []), *campaign.get("offhand", [])}
    defence = campaign.get("defence", [])
    allowed = set(defence[-1]["allow"]) if defence else set()

    def preferred(base: dict) -> bool:
        mix = "/".join(key for key, value in zip(policy.DEFENCES, ARMOUR_KEYS) if base[value])
        return base["itemClass"] in classes or (base["itemClass"] in policy.ARMOUR and mix in allowed)
    return preferred


def hide_below_top_start(config: dict, resolve) -> int | None:
    """The Area Level where hide_below_top starts, or None when it is off."""
    hide = config.get("hide_below_top")
    if not hide or not hide.get("classes"):
        return None
    return resolve(hide["from"]) if "from" in hide else WAYSTONE_TIER_OFFSET + HIDE_BELOW_TOP_TIER


def breakpoint_windows(config: dict, game, resolve, *, campaign: bool, mapping: bool,
                       table: dict | None = None) -> list[dict]:
    """Area Level windows of the breakpoint crafting bases, one per class and breakpoint.

    A breakpoint at item level L has the window from eligible area L - 2 until the next
    breakpoint's area, with the bases picked for it. The window shows those bases from the item
    level of the breakpoint slack_breakpoints before it (min_level): while the newest breakpoint
    is still rare, a base one breakpoint behind is still worth crafting on. Campaign windows start
    at breakpoint_from (Act 4 by default, where the crafting vendor opens). In maps, from the start
    of hide_below_top, a class it names shows only items at its top breakpoint.
    """
    if game is None or not config or not config.get("breakpoints"):
        return []
    table = breakpoint_table(config, game) if table is None else table
    if not table:
        return []
    start_limit = policy.MAPS_AREA_LEVEL
    if campaign and config.get("breakpoints_in_campaign", True):
        first = config.get("breakpoint_from", DEFAULT_BREAKPOINT_FROM)
        try:
            start_limit = resolve(first) or 1
        except FilterError:
            if "breakpoint_from" in config:
                raise
    end_limit = None if mapping else policy.MAPS_AREA_LEVEL
    if end_limit is not None and start_limit >= end_limit:
        return []
    rows, _ = _candidates(game, config.get("armour_implicits", []), plain=True)
    keep = config.get("keep_per_family", DEFAULT_KEEP_PER_FAMILY)
    near_best = config.get("near_best", DEFAULT_NEAR_BEST)
    removed = set(config.get("remove", []))
    added = [base for name in _additions(game, config) if (base := game.base(name)) is not None]
    slack = config.get("slack_breakpoints", DEFAULT_SLACK_BREAKPOINTS)
    strict_from = hide_below_top_start(config, resolve) if mapping else None
    tops = top_breakpoints(config, table) if strict_from is not None else {}
    windows = []
    for item_class, points in table.items():
        for index, point in enumerate(points):
            following = points[index + 1]["level"] if index + 1 < len(points) else None
            start = max(1, point["level"] - 2, start_limit)
            end = max(1, following - 2) if following is not None else None
            if end_limit is not None:
                end = end_limit if end is None else min(end, end_limit)
            if end is not None and end <= start:
                continue
            picks = ladder_bases(rows, item_class, point["level"], following, keep, near_best)
            for base in added:
                if base["itemClass"] == item_class and (following is None or base["dropLevel"] <= following):
                    picks.setdefault(base["name"], []).append("added")
            picks = {name: labels for name, labels in sorted(picks.items()) if name not in removed}
            if not picks:
                continue
            window = {"class": item_class, "level": point["level"], "from": start, "to": end,
                      "min_level": points[max(0, index - slack)]["level"],
                      "unlocks": point["unlocks"], "bases": list(picks), "picks": picks}
            top = tops.get(item_class)
            if top is None or strict_from is None or (end is not None and end <= strict_from):
                windows.append(window)
                continue
            # From the start of hide_below_top only the top breakpoint shows.
            if start < strict_from:
                windows.append({**window, "to": strict_from})
            windows.append({**window, "from": max(start, strict_from), "min_level": top["level"]})
    return windows


def breakpoint_rules(windows: list[dict], config: dict, campaign: dict, game) -> list[dict]:
    """Normal and Magic, uncorrupted bases at or above each breakpoint; Magic ranks higher.

    Bases of the profile's own classes and armour mixes use the preferred levels. In the campaign
    they never fall below the level the campaign gear rules give them.
    """
    if not windows:
        return []
    levels = {group: {**DEFAULT_BREAKPOINT_LEVELS[group], **config.get("breakpoint_levels", {}).get(group, {})}
              for group in DEFAULT_BREAKPOINT_LEVELS}
    preferred = _preference(campaign or {})
    group_levels = {**policy.DEFAULT_GROUP_LEVELS, **(campaign or {}).get("levels", {})}
    rules = []
    for window in windows:
        item_class = window["class"]
        groups: dict[bool, list[str]] = defaultdict(list)
        for name in window["bases"]:
            base = game.base(name)
            groups[base is not None and preferred(base)].append(name)
        spans = [(window["from"], window["to"])]
        if window["from"] < policy.MAPS_AREA_LEVEL and (window["to"] is None or window["to"] > policy.MAPS_AREA_LEVEL):
            spans = [(window["from"], policy.MAPS_AREA_LEVEL), (policy.MAPS_AREA_LEVEL, window["to"])]
        group = ("weapons" if item_class in campaign.get("weapons", []) else
                 "offhand" if item_class in campaign.get("offhand", []) else "defence") if campaign else None
        for is_preferred, names in sorted(groups.items(), reverse=True):
            for rank in ("Magic", "Normal"):
                level = levels["preferred" if is_preferred else "other"][rank]
                for start, end in spans:
                    # In maps a base below min_item_level is not crafting stock, whatever breakpoint
                    # it reaches: the slack breakpoint behind the newest one only helps the campaign.
                    floor = window["min_level"]
                    if start >= policy.MAPS_AREA_LEVEL and "min_item_level" in config:
                        floor = max(floor, config["min_item_level"])
                    match = {"Class": policy.exact([item_class]), "BaseType": policy.exact(sorted(names)), "Rarity": rank,
                             "Corrupted": False, "ItemLevel": f">= {floor}"}
                    shown = level
                    # Breakpoint rules come before the campaign gear and salvage rules, so in the
                    # campaign they never show a base lower than those rules would.
                    if campaign and start < policy.MAPS_AREA_LEVEL:
                        shown = max(shown, "on_the_way", key=policy.SHOW_LEVELS.index)
                        if is_preferred and group and rank in campaign.get("gear_rarities", policy.RARITIES[:-1]):
                            shown = max(shown, group_levels[group], key=policy.SHOW_LEVELS.index)
                    rules.append(policy.make_rule(
                        f"crafting-breakpoint-{len(rules)}", match, start, end, category="crafting_bases",
                        level=shown, rarity=rank, kind="crafting", breakpoint=window["level"]))
    return rules


def top_breakpoints(config: dict, table: dict) -> dict[str, dict]:
    """For each hide_below_top class, its highest breakpoint and what that breakpoint unlocks."""
    hide = config.get("hide_below_top") or {}
    return {item_class: table[item_class][-1] for item_class in hide.get("classes", []) if table.get(item_class)}


def hide_below_top_rules(config: dict, table: dict, resolve) -> list[dict]:
    """Hide Normal and Magic items of the chosen classes below their top breakpoint, late in maps.

    These rules come after every rule that shows such an item for another reason (exceptional
    quality or sockets, Orb of Chance bases, wanted entries, unidentified tier highlights), so
    those still show.
    """
    start = hide_below_top_start(config, resolve)
    if start is None:
        return []
    return [policy.make_rule(
        f"crafting-hide-{item_class.lower().replace(' ', '-')}",
        {"Class": policy.exact([item_class]), "Rarity": "<= Magic", "Corrupted": False,
         "ItemLevel": f"< {top['level']}"}, start, None, action="hide", kind="crafting",
    ) for item_class, top in top_breakpoints(config, table).items()]


def crafting_rules(config: dict, campaign: dict, game, resolve) -> list[dict]:
    if not config or game is None:
        return []
    min_level = config.get("min_item_level", 82)
    start = resolve(config["from"]) if "from" in config else eligible_area(min_level)
    end = resolve(config["to"]) if "to" in config else None
    if end is not None and end <= start:
        raise FilterError("crafting_bases.to must follow crafting_bases.from.")
    additions = _additions(game, config)
    computed = computed_bases(game, config.get("armour_implicits", []), additions)
    removed = set(config.get("remove", []))
    selected = (set(additions) | {base["name"] for bases in computed.values() for base in bases}) - removed
    names = sorted({base["name"] for base in game.bases if base["name"] in selected})
    if not names:
        return []

    # Exceptional sockets show on any base at any item level: see exceptional_rules. Bases are
    # crafted for other players too, so every class shows at the same level.
    ordinary = []
    for rank in ("Normal", "Magic"):
        match = {"BaseType": policy.exact(names), "Rarity": rank, "Corrupted": False,
                 "ItemLevel": f">= {min_level}"}
        ordinary.append(policy.make_rule(
            f"crafting-base-{len(ordinary)}", match, start, end,
            category="crafting_bases", level="valuable", rarity=rank, kind="crafting",
        ))
    return ordinary


def exceptional_rules() -> list[dict]:
    """Uncorrupted Normal, Magic and Rare gear with more sockets than its class normally takes.

    They show at the top level everywhere, in the campaign and in maps, on any base and at any
    item level, ahead of every rule that hides or quiets gear. Quality above 20% is not part of
    this: the mapping exceptional switch (off by default) shows it in maps.
    """
    sockets = []
    by_count: dict[int, list[str]] = defaultdict(list)
    for item_class in sorted(policy.SALVAGE_CLASSES):
        by_count[policy.normal_sockets(item_class)].append(item_class)
    for rarity in policy.RARITIES[:-1]:
        match = {"Corrupted": False, "Rarity": rarity}
        for count, classes in sorted(by_count.items()):
            sockets.append(policy.make_rule(
                f"exceptional-sockets-{count + 1}-{rarity.lower()}",
                {**match, "Class": policy.exact(classes), "Sockets": f">= {count + 1}"}, 1, None,
                category="high_tier_or_exceptional", level="top", rarity=rarity, kind="exceptional"))
    return sockets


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
