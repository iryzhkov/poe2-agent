"""Turn PoB snapshots into a staged plan and the game's experimental Build JSON."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from collections import Counter, deque
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from stat import S_IMODE
from tempfile import NamedTemporaryFile
from typing import Any

from . import paths
from .bridge import PobBridge
from .companion.content import Content, quest_points
from .gamedata import GameData
from .library import AreaLadder
from .service import Session

MAX_LEVEL = 100
IMPORTED_STAGE_SUFFIX = " (imported)"
TRIAL_LEVELS = (22, 38, 60, 75)
TITLE_CONVENTION = "Use a leading level from 1 to 100, Level 12, Lvl 12, Lv 30, L12, or end with (28)."
_LEVEL_TITLE = re.compile(
    r"^\s*([0-9]{1,3})(?=\s|$)|\b(?:level|lvl\.?|lv\.?|l)\s*([0-9]{1,3})(?![\w.%])"
    r"|\(\s*([0-9]{1,3})\s*\)\s*$",
    re.I,
)
_BUILD_BACKUP_LIMIT = 10
_INVALID_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_FILENAME = re.compile(r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", re.I)
# BaseItemTypes drop levels in the 0.5 data. Use the active RePoE data when available.
_SUPPORT_DROP_LEVELS = {1: 1, 2: 16, 3: 33, 4: 45, 5: 55}
_INVENTORY_SLOTS = {
    "Weapon 1": ("Weapon1", 0), "Weapon 2": ("Offhand1", 0),
    "Weapon 1 Swap": ("Weapon2", 0), "Weapon 2 Swap": ("Offhand2", 0),
    "Helmet": ("Helm1", 0), "Body Armour": ("BodyArmour1", 0), "Gloves": ("Gloves1", 0),
    "Boots": ("Boots1", 0), "Belt": ("Belt1", 0), "Amulet": ("Amulet1", 0),
    "Ring 1": ("Ring1", 0), "Ring 2": ("Ring2", 0),
    "Flask 1": ("Flask1", 0), "Flask 2": ("Flask1", 1),
    "Charm 1": ("Flask1", 2), "Charm 2": ("Flask1", 3), "Charm 3": ("Flask1", 4),
}

Row = dict[str, Any]


def campaign_rewards(content: Content, area_levels: dict[str, int], later_rewards: list[Row]) -> list[Row]:
    rewards = list(later_rewards)
    for act, boss in content.side_bosses.values():
        if act["act"] > 4:
            continue
        points, weapon_set_points = quest_points(boss)
        if not points and not weapon_set_points:
            continue
        zone_id = boss["zone"]
        zone = content.zone(zone_id) or {}
        level = zone.get("areaLevel") or area_levels.get(zone_id)
        if level is None:
            level = next((area_levels[alias] for alias in zone.get("aliases", []) if alias in area_levels), None)
        if level is None:
            raise ValueError(f"No zone level for the passive reward from {boss['name']} ({zone_id}).")
        rewards.append({
            "act": act["act"], "name": boss["name"], "level": level, "points": points, "weapon_set_points": weapon_set_points,
        })
    return sorted(rewards, key=lambda entry: (entry["level"], entry["name"]))


def passive_budget(level: int, rewards: list[Row]) -> tuple[int, int]:
    """Return total points usable per tree and the amount specializable per weapon set."""
    earned = [reward for reward in rewards if reward["level"] <= level]
    return level - 1 + sum(r["points"] for r in earned), sum(r["weapon_set_points"] for r in earned)


def title_level(title: str) -> int | None:
    match = _LEVEL_TITLE.search(title)
    if not match:
        return None
    level = int(next(value for value in match.groups() if value))
    return level if 1 <= level <= MAX_LEVEL else None


def _next_path(nodes: dict[int, Row], anchors: set[int], remaining: set[int]) -> tuple[int, ...]:
    paths: dict[int, tuple[int, ...]] = {node: () for node in anchors}
    queue = deque(sorted(anchors))
    while queue:
        node = queue.popleft()
        if nodes[node].get("type") == "Mastery":
            continue
        for neighbour in sorted(nodes[node]["links"]):
            if neighbour in remaining and neighbour not in paths:
                paths[neighbour] = (*paths[node], neighbour)
                queue.append(neighbour)
    return min(
        (path for path in paths.values() if path),
        key=lambda path: (nodes[path[-1]]["type"] not in ("Notable", "Keystone"), len(path), path),
        default=(),
    )


def _passive_row(node: Row, level: int, ascendancy: bool = False) -> Row:
    entry = {"id": node["gameId"], "name": node["name"], "pob_id": node["id"],
             "level_interval": [level, MAX_LEVEL], "ascendancy": ascendancy}
    if node.get("weaponSet"):
        entry["weapon_set"] = node["weaponSet"]
    if node.get("type") in ("Notable", "Keystone"):
        entry["notable"] = True  # for the companion, which sets these apart; not part of the game's file
    return entry


def _mapped_nodes(snapshot: Row, issues: list[Row]) -> list[Row]:
    mapped = []
    for node in snapshot["nodes"]:
        if node.get("gameId") and node.get("weaponSet", 0) in (0, 1, 2):
            mapped.append(node)
        else:
            issues.append({"kind": "passive", "name": node["name"], "pob_id": node["id"],
                           "reason": "No exportable passive ID or weapon set in PoB."})
    return mapped


def _infer_passives(snapshot: Row, rewards: list[Row], issues: list[Row]) -> list[Row]:
    mapped = _mapped_nodes(snapshot, issues)
    root = snapshot["root"]
    asc_root = snapshot.get("ascendancyRoot")
    nodes = {node["id"]: node for node in mapped}
    nodes[root] = {"links": snapshot["rootLinks"]}
    if asc_root:
        nodes[asc_root] = {"links": snapshot["ascendancyRootLinks"]}

    remaining = {node["id"] for node in mapped if not node.get("ascendancy")}
    active = {0: {root}, 1: set(), 2: set()}
    counts: Counter[int] = Counter()
    budgets = [passive_budget(level, rewards) for level in range(1, MAX_LEVEL + 1)]
    entries = []
    level = 1

    def due(mode: int) -> int | None:
        shared = counts[0] + (mode == 0)
        set_counts = max(counts[1] + (mode == 1), counts[2] + (mode == 2))
        return next((candidate for candidate in range(level, MAX_LEVEL + 1)
                     if shared + set_counts <= budgets[candidate - 1][0]
                     and set_counts <= budgets[candidate - 1][1]), None)

    while remaining:
        candidates = []
        for mode in active:
            available = due(mode)
            if available is None:
                continue
            targets = {node for node in remaining if nodes[node].get("weaponSet", 0) == mode}
            path = _next_path(nodes, active[0] | active[mode], targets)
            if path:
                travel = nodes[path[-1]]["type"] not in ("Notable", "Keystone")
                candidates.append((available, travel, len(path), path, mode))
        if not candidates:
            break
        # Reconsider all three trees after each point. A later weapon-set unlock
        # must leave room to spend shared points in the intervening levels.
        level, _, _, path, mode = min(candidates)
        node = path[0]
        entries.append(_passive_row(nodes[node], level))
        active[mode].add(node)
        counts[mode] += 1
        remaining.remove(node)

    asc_remaining = {node["id"] for node in mapped if node.get("ascendancy")}
    asc_active = {asc_root} if asc_root else set()
    asc_points = 0
    while asc_remaining and asc_points < 2 * len(TRIAL_LEVELS):
        path = _next_path(nodes, asc_active, asc_remaining)
        if not path:
            break
        for node in path[: 2 * len(TRIAL_LEVELS) - asc_points]:
            entries.append(_passive_row(nodes[node], TRIAL_LEVELS[asc_points // 2], ascendancy=True))
            asc_active.add(node)
            asc_remaining.remove(node)
            asc_points += 1

    for node in sorted(remaining | asc_remaining):
        issues.append({"kind": "passive", "name": nodes[node]["name"], "pob_id": node,
                       "reason": "No connected allocation within the modeled point budget."})
    return entries


def _support_drop_level(tier: int | None, bases: dict[str, Row]) -> int | None:
    if not tier:
        return None
    uncut = bases.get(f"metadata/items/gems/supportgemuncut{tier}", {})
    return uncut.get("drop_level") or _SUPPORT_DROP_LEVELS.get(tier)


def _gem_rows(snapshot: Row, bases: dict[str, Row], issues: list[Row], authored: bool) -> tuple[list[Row], list[Row]]:
    skills, supports = [], []
    for group in sorted(snapshot["groups"], key=lambda group: (not group["isMain"], group["index"])):
        if not group.get("enabled", True):
            continue
        actives, links = [], []
        for gem in sorted(group["gems"], key=lambda gem: not gem["main"]):
            if not gem.get("enabled", True):
                continue
            game_id = gem.get("id") or ""
            tier = gem.get("tier")
            level = gem.get("level")
            reason = None
            if not game_id.casefold().startswith(("metadata/items/gem/", "metadata/items/gems/")):
                reason = "No BaseItemTypes ID in PoB."
            elif gem.get("meta"):
                reason = "Build Planner does not support meta gems."
            elif not gem["support"] and (group.get("source") or not tier):
                reason = "Skill is granted by gear or a passive."
            elif gem["support"] and gem.get("lineage"):
                drop_level = bases.get(game_id.casefold(), {}).get("drop_level")
                if drop_level is None and not authored:
                    reason = "No lineage support drop level in game data."
                else:
                    level = max(level or 1, drop_level or 1)
            elif gem["support"]:
                drop_level = _support_drop_level(tier, bases)
                if drop_level is None and not authored:
                    reason = "No uncut support gem tier requirement."
                else:
                    level = max(level or 1, drop_level or 1)
            if reason is None and level is None and not authored:
                reason = "No minimum character level in PoB."
            if reason:
                issues.append({"kind": "gem", "name": gem["name"], "group": group["index"], "reason": reason})
                continue
            entry = {"id": game_id, "name": gem["name"], "level_interval": [max(level or 1, 1), MAX_LEVEL]}
            if gem["support"]:
                links.append(entry)
            else:
                if group["isMain"] and not actives:
                    entry["main"] = True
                    if not authored and entry["level_interval"][0] > 1:
                        entry["additional_text"] = f"Main skill unlocks at level {entry['level_interval'][0]}."
                actives.append(entry)
        if not actives and links:
            issues.append({"kind": "support links", "name": ", ".join(link["name"] for link in links),
                           "group": group["index"], "reason": "Socket group has no exportable active gem."})
        for skill in actives:
            if any(existing["id"] == skill["id"] for existing in skills):
                issues.append({"kind": "gem", "name": skill["name"], "group": group["index"],
                               "reason": "Duplicate active gem. The first socket group's links are used."})
                continue
            skills.append(skill)
            for link in links:
                supports.append({
                    **link, "skill_id": skill["id"], "skill": skill["name"],
                    "level_interval": [max(skill["level_interval"][0], link["level_interval"][0]), MAX_LEVEL],
                })
    return skills, supports


def _granted_rows(snapshot: Row, tree: Row | None = None) -> list[Row]:
    tree = tree if tree is not None else snapshot
    allocated = {node["id"] for node in tree["nodes"]}
    groups = list(snapshot["groups"])
    if tree is not snapshot:
        # Generated groups in a skill-set snapshot belong to its selected tree, which
        # may be a later authored stage. Use generated groups from the current tree.
        groups = [group for group in groups if not group.get("source")]
        groups += [group for group in tree["groups"] if group.get("source")]
    rows: dict[str, Row] = {}
    for group in groups:
        if not group.get("enabled", True):
            continue
        gems = [gem for gem in group["gems"] if gem.get("enabled", True)]
        links = [gem["name"] for gem in gems if gem["support"]]
        for gem in gems:
            if (gem["support"] or gem.get("meta") or not gem.get("id")
                    or not (group.get("source") or gem.get("sources"))):
                continue
            sources = list(gem.get("sources") or [])
            granting = gem.get("grantingNodes") or []
            if granting:
                passive_names = {node["name"] for node in granting}
                sources = [source for source in sources if source not in passive_names]
                sources += [node["name"] for node in granting if node["id"] in allocated]
                if not sources:
                    continue
            elif not sources and group.get("source"):
                sources = [str(group["source"])]
            row = rows.setdefault(gem["name"], {
                "name": gem["name"], "sources": [], "supports": [],
                "level_interval": [max(gem.get("level") or 1, 1), MAX_LEVEL]})
            for key, values in (("sources", sources), ("supports", links)):
                row[key] += [value for value in values if value not in row[key]]
            row["level_interval"][0] = min(row["level_interval"][0], max(gem.get("level") or 1, 1))
    for row in rows.values():
        row["sources"].sort()
        row["configuration"] = json.dumps([row["sources"], row["supports"]])
    return list(rows.values())


def _granted_intervals(skill_stages: list[tuple[int, str, Row]],
                       tree_stages: list[tuple[int, str, Row]]) -> list[Row]:
    marks = sorted({level for level, _, _ in skill_stages + tree_stages})
    rows = []
    for level in marks:
        skill = next((snap for at, _, snap in reversed(skill_stages) if at <= level), None)
        tree = next((snap for at, _, snap in reversed(tree_stages) if at <= level), None)
        rows.append((level, _granted_rows(skill or {"groups": []}, tree) if tree is not None else []))
    return _intervals(rows, ("name", "configuration"), requirements=True)


def _unique_rows(snapshot: Row, uniques: list[Row], issues: list[Row], *, authored: bool = False) -> list[Row]:
    by_name = {(unique["name"].casefold(), unique["base"]): unique.get("levelRequirement") for unique in uniques}
    entries = []
    for item in snapshot["items"]:
        if item["rarity"] != "UNIQUE" or (item.get("treeSocket") and not item.get("socketAllocated")):
            continue
        name = item.get("title") or item["name"]
        slot = item["slot"]
        mapping = snapshot.get("inventorySlots", {}).get(slot)
        inventory = (mapping["id"], mapping.get("slot_x", 0)) if mapping else _INVENTORY_SLOTS.get(slot)
        level = by_name.get((name.casefold(), item["base"]))
        if inventory is None or (level is None and not authored):
            issues.append({"kind": "unique", "name": name, "slot": slot,
                           "reason": "No Build Planner inventory slot." if inventory is None
                           else "No matching unique and base in the PoB item library."})
            continue
        inventory_id, slot_x = inventory
        entries.append({"inventory_id": inventory_id, "slot_x": slot_x, "unique_name": name,
                        "level_interval": [max(level or 1, 1), MAX_LEVEL]})
    return entries


def _intervals(stages: list[tuple[int, list[Row]]], keys: tuple[str, ...], *, requirements: bool = False) -> list[Row]:
    """Coalesce continuous appearances and reopen intervals after removals."""
    active: dict[tuple, Row] = {}
    output = []
    for level, rows in stages:
        present = {tuple(row.get(key) for key in keys): row for row in rows}
        for key in active.keys() - present.keys():
            active.pop(key)["level_interval"][1] = level - 1
        for key, row in present.items():
            if key not in active:
                start = max(level, row["level_interval"][0]) if requirements else level
                entry = {**row, "level_interval": [start, MAX_LEVEL]}
                output.append(entry)
                active[key] = entry
            elif row.get("main"):
                active[key]["main"] = True
    return [row for row in output if row["level_interval"][0] <= row["level_interval"][1]]


def _budget_level(snapshot: Row, rewards: list[Row]) -> int:
    nodes = snapshot["nodes"]
    counts = Counter(node.get("weaponSet", 0) for node in nodes if not node.get("ascendancy"))
    specialized = max(counts[1], counts[2])
    asc = sum(bool(node.get("ascendancy")) for node in nodes)
    first = TRIAL_LEVELS[min((asc - 1) // 2, len(TRIAL_LEVELS) - 1)] if asc else 1
    for level in range(first, MAX_LEVEL + 1):
        total, weapon = passive_budget(level, rewards)
        if counts[0] + specialized <= total and specialized <= weapon:
            return level
    return MAX_LEVEL


def _stage_levels(variants: list[tuple[str, Row]], fallback: list[int]) -> list[tuple[int, str, Row]]:
    explicit = [title_level(title) for title, _ in variants]
    assigned = {level for level in explicit if level is not None}
    if len(assigned) != sum(level is not None for level in explicit):
        raise ValueError("Each authored tree spec, skill set or item set needs a distinct level within its own list.")
    if len(assigned) == len(variants):
        return sorted((level, title, snapshot)
                      for (title, snapshot), level in zip(variants, explicit, strict=True) if level is not None)

    result = []
    previous = 0
    for index, ((title, snapshot), level, default) in enumerate(zip(variants, explicit, fallback, strict=True)):
        if level is None:
            next_index, next_level = next(
                ((i, explicit[i]) for i in range(index + 1, len(explicit)) if explicit[i] is not None),
                (len(explicit), MAX_LEVEL + 1),
            )
            assert next_level is not None
            latest = next_level - (next_index - index)
            level = min(max(previous + 1, default), latest)
        if level <= previous:
            raise ValueError(f"Stage {title!r} has no valid level in PoB order. Give each stage a distinct level.")
        result.append((level, title, snapshot))
        previous = level
    return result


def _authored_passives(snapshot: Row, issues: list[Row], ascendancy: str | None, class_name: str) -> list[Row]:
    if snapshot["class"] != class_name or snapshot.get("ascendancy") not in (None, "", ascendancy):
        raise ValueError("Build Planner requires one class and one ascendancy across authored tree specs.")
    return [_passive_row(node, 1, bool(node.get("ascendancy"))) for node in _mapped_nodes(snapshot, issues)]


def _pull_forward(passives: list[Row], stages: list[tuple[int, str, Row]], rewards: list[Row],
                  held: set[int]) -> None:
    """Start a later authored stage's new nodes as soon as the point budget pays for them.

    Authored stages are often far apart (16, 33, 45), and each one is usually over budget when it
    starts, so the player takes its last nodes some levels before the next stage and then has
    nothing to take. A node the next stage adds for the first time moves to the first level from
    which the budget covers it through to that stage, never before the previous stage. Nodes go in
    path order: each one next to the root, a node kept through the gap or a node already moved,
    and no earlier than the node it hangs from. Weapon-set nodes also need the weapon-set budget.
    Nodes taken again after a respec, deferred keystones and every end of an interval are kept."""
    if len(stages) < 2:
        return
    graph: dict[int, Row] = {}
    for _, _, snapshot in stages:
        for node in snapshot["nodes"]:
            entry = graph.setdefault(node["id"], {"links": set(), "type": node.get("type")})
            entry["links"].update(node["links"])
        root = graph.setdefault(snapshot["root"], {"links": set(), "type": "ClassStart"})
        root["links"].update(snapshot["rootLinks"])
    for node_id, entry in list(graph.items()):
        for other in entry["links"]:
            graph.setdefault(other, {"links": set(), "type": None})["links"].add(node_id)
    roots = {snapshot["root"] for _, _, snapshot in stages}

    main = [row for row in passives if not row["ascendancy"]]
    budgets = [passive_budget(level, rewards) for level in range(1, MAX_LEVEL + 1)]
    used = {mode: [0] * (MAX_LEVEL + 2) for mode in (0, 1, 2)}
    for row in main:
        start, end = row["level_interval"]
        for level in range(start, end + 1):
            used[row.get("weapon_set", 0)][level] += 1

    def fits(level: int, mode: int) -> bool:
        shared = used[0][level] + (mode == 0)
        specialized = max(used[1][level] + (mode == 1), used[2][level] + (mode == 2))
        total, weapon = budgets[level - 1]
        return shared + specialized <= total and specialized <= weapon

    for (previous, _, _), (level, _, _) in zip(stages, stages[1:]):
        candidates = {
            (row["pob_id"], row.get("weapon_set", 0)): row for row in main
            if row["level_interval"][0] == level and row["pob_id"] in graph and row["pob_id"] not in held
            and not any(other["id"] == row["id"] and other["level_interval"][0] < level for other in main)
        }
        # Nodes there through the whole gap, and the level from which each one is there.
        since = {(node, 0): 1 for node in roots}
        for row in main:
            if row["level_interval"][0] <= previous and row["level_interval"][1] >= level:
                since[(row["pob_id"], row.get("weapon_set", 0))] = previous
        while candidates:
            options = []
            for mode in (0, 1, 2):
                anchors = {node for node, node_mode in since if node_mode in (0, mode)}
                targets = {node for node, node_mode in candidates if node_mode == mode}
                path = _next_path(graph, anchors, targets) if targets else ()
                if not path:
                    continue
                floor = max(previous, min((start for (node, node_mode), start in since.items()
                                           if node in graph[path[0]]["links"] and node_mode in (0, mode)), default=level))
                start = level
                while start - 1 >= floor and fits(start - 1, mode):
                    start -= 1
                if start < level:
                    options.append((start, graph[path[-1]]["type"] not in ("Notable", "Keystone"), len(path), path, mode))
            if not options:
                break
            start, _, _, path, mode = min(options)
            row = candidates.pop((path[0], mode))
            row["level_interval"][0] = start
            for at in range(start, level):
                used[mode][at] += 1
            since[(path[0], mode)] = start


@dataclass
class BuildPlan:
    name: str
    ascendancy: str | None
    passives: list[Row]
    skills: list[Row]
    supports: list[Row]
    uniques: list[Row]
    rewards: list[Row]
    assumptions: Row
    unmapped: list[Row]
    variant_levels: dict[str, list[tuple[int, str]]] = field(default_factory=dict)
    tree_roots: tuple[int, ...] = ()
    deferred_keystones: dict[str, dict[int, str]] = field(default_factory=dict)
    granted_skills: list[Row] = field(default_factory=list)

    def to_build_file(self, name: str | None = None) -> Row:
        def fields(row: Row, *keys: str) -> Row:
            return {key: row[key] for key in keys if key in row}

        # Every continuous active-skill interval owns its intersecting support intervals.
        skills = []
        for skill in sorted(self.skills, key=lambda row: not row.get("main", False)):
            start, end = skill["level_interval"]
            links = []
            for support in self.supports:
                if support["skill_id"] != skill["id"]:
                    continue
                first, last = support["level_interval"]
                overlap = [max(start, first), min(end, last)]
                if overlap[0] <= overlap[1]:
                    links.append({"id": support["id"], "level_interval": overlap})
            skills.append(fields(skill, "id", "level_interval", "additional_text") | {"support_skills": links})
        return {
            "name": name or self.name,
            **({"ascendancy": self.ascendancy} if self.ascendancy else {}),
            "passives": [fields(row, "id", "level_interval", "weapon_set") for row in self.passives],
            "skills": skills,
            "inventory_slots": [fields(row, "inventory_id", "slot_x", "level_interval", "unique_name")
                                for row in self.uniques],
        }

    def report(self, levels: list[int] | None = None, *, full: bool = False) -> Row:
        if levels is None:
            levels = list(range(1, MAX_LEVEL + 1)) if full else list(range(10, MAX_LEVEL + 1, 10))
        if any(type(level) is not int or not 1 <= level <= MAX_LEVEL for level in levels):
            raise ValueError("Stage levels must be integers from 1 through 100.")
        categories = {
            "passives": [row for row in self.passives if not row["ascendancy"]],
            "ascendancy": [row for row in self.passives if row["ascendancy"]],
            "skills": self.skills, "supports": self.supports, "uniques": self.uniques,
        }
        stages = []
        previous = 0
        for level in sorted(set(levels)):
            budget, weapon_budget = passive_budget(level, self.rewards)
            stage = {"level": level, "passive_budget": budget, "weapon_set_budget": weapon_budget,
                     "ascendancy_budget": 2 * sum(trial <= level for trial in TRIAL_LEVELS), "counts": {}}
            for label, rows in categories.items():
                stage["counts"][label] = sum(row["level_interval"][0] <= level <= row["level_interval"][1] for row in rows)
                due = [row for row in rows if previous < row["level_interval"][0] <= level]
                dropped = [row for row in rows if previous < row["level_interval"][1] + 1 <= level]
                stage[label] = [self._stage_entry(row) for row in due]
                if dropped:
                    stage.setdefault("removed", {})[label] = [self._stage_entry(row) for row in dropped]
            stages.append(stage)
            previous = level
        report = {"name": self.name, "ascendancy": self.ascendancy, "assumptions": self.assumptions,
                  "quest_rewards": self.rewards, "unmapped": self.unmapped, "stages": stages,
                  "granted_skills": self.granted_skills}
        if full:
            report.update({"sequence": self.passives, "skills": self.skills, "supports": self.supports,
                           "uniques": self.uniques})
        return report

    @staticmethod
    def _stage_entry(row: Row) -> Row:
        return {key: value for key, value in row.items()
                if key in {"name", "pob_id", "weapon_set", "skill", "unique_name", "level_interval"}}


def _display_tree(title: str) -> bool:
    title = title.casefold()
    return "full planned tree" in title or "[defer-ci-eb]" in title


def _deferred_keystones(stages: list[tuple[int, str, Row]]) -> dict[int, dict[int, str]]:
    """Hold CI and EB in display trees if a later playable tree takes them at 65+."""
    result = {}
    for level, title, snapshot in stages:
        if not _display_tree(title):
            continue
        later_names = {
            node["name"] for later, later_title, later_snapshot in stages
            if later > level and later >= 65 and not _display_tree(later_title)
            for node in later_snapshot["nodes"] if node["type"] == "Keystone"
        }
        held = {node["id"]: node["name"] for node in snapshot["nodes"]
                if node["type"] == "Keystone" and node["name"] in later_names
                and node["name"] in {"Chaos Inoculation", "Eldritch Battery"}}
        if held:
            result[level] = held
    return result


def make_plan(snapshot: Row, rewards: list[Row], bases: dict[str, Row], uniques: list[Row],
              authored: dict[str, list[tuple[str, Row]]] | None = None) -> BuildPlan:
    """Compute intervals from immutable PoB snapshots. File and bridge I/O are handled separately."""
    variants = authored or {}
    bases = {game_id.casefold(): row for game_id, row in bases.items()}
    issues: list[Row] = []
    assumptions: Row = {
        "passive_budget": "One point per level after level 1 plus quest points at their area levels. "
                          "Specialisation rewards can be spent globally or specialized per weapon set. "
                          "Uses PoB's quest rewards where available, with companion notes as a fallback. "
                          "Endgame boons are excluded.",
        "ascendancy_levels": list(TRIAL_LEVELS),
        "ascendancy_timing": "Two points per trial at estimated character levels. "
                             "The companion suggests returning to the first trial around level 28.",
        "inference": "Shortest allocated path to a reachable notable or keystone, then travel nodes, "
                     "with PoB node IDs breaking ties. Uses the final tree without DPS recalculations.",
        "gem_timing": "Earliest engravable gem level in PoB. Uncut support tier and lineage drop levels "
                      "are area-level proxies. Supports are due no earlier than their active skill.",
        "title_convention": TITLE_CONVENTION,
        "untitled_stages": "Untitled tree specs use PoB order and the first level that fits their points. "
                           "Untitled skill and item sets use the tree stage at the same position when available, "
                           "then their highest entry requirement. Explicit titles set the whole interval.",
        "stage_gaps": "Nodes a later tree stage adds for the first time start as soon as the point budget "
                      "covers them, in path order, but not before the previous stage. Removals keep their levels.",
        "authored_stages": {},
    }
    variant_levels: dict[str, list[tuple[int, str]]] = {}

    def record_stages(kind: str, stages: list[tuple[int, str, Row]]) -> None:
        assumptions["authored_stages"][kind] = [{"level": level, "title": title} for level, title, _ in stages]
        variant_levels[kind] = [(level, snap["variant_id"]) for level, _, snap in stages if "variant_id" in snap]

    tree = variants.get("tree")
    tree_levels = []
    tree_stages = [(1, "", snapshot)]
    deferred: dict[str, dict[int, str]] = {}
    if tree:
        stages = _stage_levels(tree, [_budget_level(snap, rewards) for _, snap in tree])
        tree_levels = [level for level, _, _ in stages]
        tree_stages = stages
        final_tree = stages[-1][2]
        ascendancy = final_tree.get("ascendancy") or None
        class_name = final_tree["class"]
        held = _deferred_keystones(stages)
        passives = _intervals([
            (level, [row for row in _authored_passives(snap, issues, ascendancy, class_name)
                     if row["pob_id"] not in held.get(level, {})]) for level, _, snap in stages
        ], ("id", "weapon_set"))
        if not all(title.endswith(IMPORTED_STAGE_SUFFIX) for _, title, _ in stages):
            _pull_forward(passives, stages, rewards, {node for nodes in held.values() for node in nodes})
        record_stages("tree", stages)
        deferred = {entry_id: held[level] for level, entry_id in variant_levels["tree"] if level in held}
        if held:
            assumptions["deferred_keystones"] = [
                {"display_level": level, "keystones": sorted(nodes.values())} for level, nodes in held.items()
            ]
    else:
        final_tree = snapshot
        ascendancy = snapshot.get("ascendancy") or None
        passives = _infer_passives(snapshot, rewards, issues)

    if variants.get("skills"):
        sets = variants["skills"]
        rows = [_gem_rows(snap, bases, issues, authored=True) for _, snap in sets]
        by_position = [(title, {**snap, "skills": skill, "supports": support})
                       for (title, snap), (skill, support) in zip(sets, rows, strict=True)]
        levels = [tree_levels[i] if i < len(tree_levels) else max(
            (entry["level_interval"][0] for entry in [*skill, *support]), default=1)
            for i, (skill, support) in enumerate(rows)]
        stages = _stage_levels(by_position, levels)
        skills = _intervals([(level, rows["skills"]) for level, _, rows in stages], ("id",), requirements=True)
        supports = _intervals([(level, rows["supports"]) for level, _, rows in stages], ("skill_id", "id"))
        supports = [
            {**link, "level_interval": overlap}
            for link in supports for skill in skills if link["skill_id"] == skill["id"]
            if (overlap := [max(link["level_interval"][0], skill["level_interval"][0]),
                            min(link["level_interval"][1], skill["level_interval"][1])])[0] <= overlap[1]
        ]
        granted = _granted_intervals(stages, tree_stages)
        record_stages("skills", stages)
    else:
        skills, supports = _gem_rows(snapshot, bases, issues, authored=False)
        granted = _granted_intervals([(1, "", snapshot)], tree_stages)

    if variants.get("items"):
        sets = variants["items"]
        by_position = [(title, {**snap, "uniques": _unique_rows(snap, uniques, issues, authored=True)}) for title, snap in sets]
        levels = [tree_levels[i] if i < len(tree_levels) else max(
            (entry["level_interval"][0] for entry in rows["uniques"]), default=1)
            for i, (_, rows) in enumerate(by_position)]
        stages = _stage_levels(by_position, levels)
        items = _intervals([(level, rows["uniques"]) for level, _, rows in stages],
                           ("inventory_id", "slot_x", "unique_name"))
        record_stages("items", stages)
    else:
        items = _unique_rows(snapshot, uniques, issues)

    main = next((skill["name"] for skill in reversed(skills) if skill.get("main")), None)
    name = final_tree.get("ascendancyName") or final_tree["class"]
    if main:
        name = f"{name} {main}"
    # The same unsupported entry may be present in several authored stages.
    unmapped = list({json.dumps(issue, sort_keys=True): issue for issue in issues}.values())
    roots = tuple(root for key in ("root", "ascendancyRoot") if (root := final_tree.get(key)) is not None)
    return BuildPlan(name, ascendancy, passives, skills, supports, items, rewards, assumptions, unmapped,
                     variant_levels, roots, deferred,
                     [{key: value for key, value in row.items() if key != "configuration"} for row in granted])


_VARIANT_SECTIONS = {
    "tree": ("Tree", "Spec", "activeSpec"),
    "skills": ("Skills", "SkillSet", "activeSkillSet"),
    "items": ("Items", "ItemSet", "activeItemSet"),
}


def _selected_variant_xml(root: ET.Element) -> str:
    """Serialize only the active tree, skills and items for a scratch calculation."""
    for kind, (section, tag, attribute) in _VARIANT_SECTIONS.items():
        element = root.find(section)
        if element is None:
            continue
        active = element.get(attribute, "1")
        entries = element.findall(tag)
        ids = [str(index) if kind == "tree" else entry.get("id")
               for index, entry in enumerate(entries, start=1)]
        if active not in ids:
            continue
        for entry_id, entry in zip(ids, entries, strict=True):
            if entry_id != active:
                element.remove(entry)
        if kind == "tree":
            element.set(attribute, "1")
    return ET.tostring(root, encoding="unicode")


@lru_cache(maxsize=4)
def _authored_variants(xml: str, pob_dir: Path) -> dict[str, list[tuple[str, Row]]]:
    root = ET.fromstring(xml)
    selected = {}
    for kind, (section, tag, attribute) in _VARIANT_SECTIONS.items():
        element = root.find(section)
        if element is None:
            continue
        entries = element.findall(tag)
        titles = [entry.get("title") or "" for entry in entries]
        if not titles:
            continue
        if len(titles) == 1:
            level = title_level(titles[0])
            if level is None or (kind == "tree" and titles[0] != f"Level {level}"):
                continue
        ids = [str(i) if kind == "tree" else entry.get("id") for i, entry in enumerate(entries, start=1)]
        if any(not entry_id for entry_id in ids):
            raise ValueError(f"A PoB {tag} in an authored stage is missing its id.")
        selected[kind] = (element, attribute, ids, titles)
    if not selected:
        return {}
    variants = {}
    # Read authored variants in a separate PoB instance. The current build stays selected as-is.
    with PobBridge(pob_dir=pob_dir) as bridge:
        for kind, (section, attribute, ids, titles) in selected.items():
            active = section.get(attribute, "1")
            snapshots = []
            for entry_id, title in zip(ids, titles, strict=True):
                assert entry_id is not None
                section.set(attribute, entry_id)
                bridge.call("load_xml", xml=_selected_variant_xml(deepcopy(root)), name="Build plan stage")
                snapshots.append((title, {**bridge.call("build_plan_input"), "variant_id": entry_id}))
            section.set(attribute, active)
            variants[kind] = snapshots
    return variants


def rewards_for(pob_dir: Path, snapshot: Row) -> list[Row]:
    area_levels = {area.key: area.level for area in AreaLadder.from_pob(pob_dir).campaign}
    notes = campaign_rewards(Content(), area_levels, snapshot.get("postActRewards", []))
    engine = snapshot.get("questRewards")
    if not engine:
        return notes
    acts = {reward["act"] for reward in engine}
    rewards = [*engine, *(reward for reward in notes if reward.get("act") not in acts)]
    return sorted(rewards, key=lambda reward: (reward["level"], reward["name"]))


def _reward_warnings(content: Content, area_levels: dict[str, int], rewards: list[Row]) -> list[str]:
    notes = campaign_rewards(content, area_levels, [])
    warnings = []
    for act in sorted({reward["act"] for reward in notes}):
        def levels(rows):
            return sorted((row["level"], row["points"], row["weapon_set_points"]) for row in rows if row.get("act") == act)
        expected, actual = levels(notes), levels(rewards)
        if actual != expected:
            warnings.append(f"Act {act} passive point rewards or area levels differ from the companion notes. The plan uses Path of Building's data.")
    return warnings


def support_options(session: Session, skill: str | None = None, level: int | None = None, *,
                    limit: int = 20, offset: int = 0) -> Row:
    """Rank supports for a loaded skill or browse compatible families by drop level."""
    if level is not None and (type(level) is not int or not 1 <= level <= MAX_LEVEL):
        raise ValueError("Support options level must be an integer from 1 through 100.")
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ValueError("Limit must be 1 to 100 and offset must be nonnegative.")
    try:
        bases = {key.casefold(): row for key, row in GameData().bases.items()}
    except FileNotFoundError:
        bases = {}
    result = session.call("support_options", name=skill)
    group = result.get("group")
    families: dict[str, list[Row]] = {}
    lineage = []
    candidates = []
    for support in result["supports"]:
        name, family = support["name"], support["family"]
        tier = support.get("tier")
        if support["lineage"]:
            lineage.append(name)
            unlock = bases.get((support.get("gameId") or "").casefold(), {}).get("drop_level")
            gem = {"name": name, "lineage": True}
        else:
            unlock = _support_drop_level(tier, bases)
            gem = {"name": name, "tier": tier}
        if level is not None and unlock is not None and unlock > level:
            continue
        if unlock is not None:
            gem["level"] = unlock
        else:
            gem["levelUnknown"] = True
        if group is not None:
            candidates.append(gem)
        elif not support["lineage"] and unlock is not None:
            families.setdefault(family, []).append(gem)
    if group is not None:
        rows = session.call("support_options", name=skill, candidates=candidates)["results"] if candidates else []
        return {"skill": result["skill"], "group": group, "level": level, "total": len(rows),
                "offset": offset, "results": rows[offset:offset + limit]}
    ranked = sorted(families, key=lambda family: (
        min(gem["level"] for gem in families[family]), -len(families[family]), family))
    return {"skill": result["skill"], "level": level, "total_families": len(ranked), "offset": offset,
            "families": {family: sorted(families[family], key=lambda gem: (gem["tier"], gem["name"]))
                         for family in ranked[offset:offset + limit]}, "lineage": sorted(lineage)}


def from_session(session: Session, *, xml: str | None = None) -> BuildPlan:
    xml = xml if xml is not None else session.build_xml()
    snapshot = session.call("build_plan_input")
    variants = _authored_variants(xml, session.bridge.pob_dir)
    item_sets = [snap for _, snap in variants.get("items", [])] or [snapshot]
    uniques = (session.call("unique_library")["uniques"]
               if any(item["rarity"] == "UNIQUE" for snap in item_sets for item in snap["items"]) else [])
    try:
        bases = GameData().bases
    except FileNotFoundError:
        bases = {}
    rewards = rewards_for(session.bridge.pob_dir, snapshot)
    plan = make_plan(snapshot, rewards, bases, uniques, variants)
    if snapshot.get("questRewards"):
        area_levels = {area.key: area.level for area in AreaLadder.from_pob(session.bridge.pob_dir).campaign}
        plan.assumptions["campaign_data_warnings"] = _reward_warnings(Content(), area_levels, rewards)
    return plan


def _atomic_write(path: Path, payload: bytes, *, default_mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        mode = S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        mode = default_mode
    with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(payload)
            handle.close()
            temporary.chmod(mode)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def _json_bytes(value: Row) -> bytes:
    return (json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")


def export(plan: BuildPlan, name: str | None = None, *, write: bool = True,
           checks: list[Row] | None = None) -> Row:
    if name is None:
        name = _INVALID_FILENAME.sub("-", plan.name)[:120].strip(" .") or "Build Plan"
        if _RESERVED_FILENAME.fullmatch(name.split(".")[0]):
            name = f"_{name[:119]}"
    name = name.strip()
    if name.lower().endswith(".build"):
        name = name[:-len(".build")].rstrip()
    if (not name or len(name) > 120 or name.endswith(".")
            or _INVALID_FILENAME.search(name)
            or _RESERVED_FILENAME.fullmatch(name.split(".")[0])):
        raise ValueError("Build name must be a valid filename of 1–120 characters.")
    build = plan.to_build_file(name)
    counts = {key: len(build[key]) for key in ("passives", "skills", "inventory_slots")}
    counts["supports"] = sum(len(skill["support_skills"]) for skill in build["skills"])
    result = {"name": name, "written": write, "counts": counts, "unmapped": plan.unmapped}
    if not write:
        return {**result, "build": build}

    path = paths.build_planner_dir() / f"{name}.build"
    state_path = paths.last_build_plan_file()
    state = {"schema_version": 1, "path": str(path), **plan.report(full=True), "name": name, "build": build}
    if checks:
        state["checks"] = checks
    payload, state_payload = _json_bytes(build), _json_bytes(state)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        previous = path.read_bytes()
    except FileNotFoundError:
        backup = None
    else:
        folder = paths.build_plan_backups_dir() / name
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ-")
        with NamedTemporaryFile(dir=folder, prefix=stamp, suffix=".build", delete=False) as handle:
            handle.write(previous)
            backup = Path(handle.name)
    _atomic_write(path, payload)
    _atomic_write(state_path, state_payload, default_mode=0o600)
    if backup:
        backups = sorted(backup.parent.glob("*.build"), key=lambda file: (not file.name.startswith("tmp"), file.name))
        for expired in backups[:-_BUILD_BACKUP_LIMIT]:
            expired.unlink(missing_ok=True)
    return {**result, "path": str(path), "last_plan_path": str(state_path),
            "backup_path": str(backup) if backup else None}
