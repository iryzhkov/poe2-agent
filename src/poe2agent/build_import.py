"""Convert Build Planner JSON to native PoB tree specs and skill sets."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Iterable
from typing import Any

from . import passive_tree
from .bridge import PobBridge
from .build_plan import IMPORTED_STAGE_SUFFIX, MAX_LEVEL
from .buildcode import BuildSourceError

Row = dict[str, Any]


def _entries(value: Any, label: str) -> list:
    if not isinstance(value, list):
        raise BuildSourceError(f"{label} must be a JSON array.")
    return value


def _entry(value: Any, label: str, numeric: bool = False) -> Row:
    row = value if isinstance(value, dict) else {"id": value}
    ref = row.get("id")
    if not ((isinstance(ref, str) and ref) or (numeric and type(ref) is int)):
        raise BuildSourceError(f"{label} needs a nonempty id.")
    interval = row.get("level_interval", 1)
    if type(interval) is int:
        interval = [interval, MAX_LEVEL]
    if (not isinstance(interval, list) or len(interval) != 2
            or any(type(level) is not int for level in interval)
            or not 1 <= interval[0] <= interval[1] <= MAX_LEVEL):
        raise BuildSourceError(f"{label} {ref!r} needs a level or an inclusive [min, max] within 1–{MAX_LEVEL}.")
    return {**row, "level_interval": interval}


def _stages(rows: Iterable[Row]) -> list[int]:
    levels = {1}
    for row in rows:
        first, last = row["level_interval"]
        levels.add(first)
        if last < MAX_LEVEL:
            levels.add(last + 1)
    return sorted(levels)


def _present(row: Row, level: int) -> bool:
    first, last = row["level_interval"]
    return first <= level <= last


def _metadata_key(game_id: str) -> str:
    return game_id.casefold().replace("metadata/items/gem/", "metadata/items/gems/", 1)


def _select_class(data: Row, tree: passive_tree.PassiveTree, selected: set[int],
                  default: str, issues: list[Row]) -> tuple[str, Row]:
    asc_ref = data.get("ascendancy")
    if asc_ref is not None and not isinstance(asc_ref, str):
        raise BuildSourceError("ascendancy must be a string.")
    node_ascendancies = {tree.nodes[node].get("ascendancyName") for node in selected} - {None}
    for class_name, entry in tree.classes.items():
        for asc in entry.get("ascendancies", []):
            if asc_ref:
                if asc_ref.casefold() in (asc["internalId"].casefold(), asc["name"].casefold()):
                    return class_name, asc
            elif node_ascendancies == {asc["name"]}:
                return class_name, asc
    if asc_ref:
        issues.append({"kind": "ascendancy", "id": asc_ref, "reason": "Unknown ascendancy."})

    explicit_class = data.get("class")
    if explicit_class is not None:
        name = next((name for name in tree.classes
                     if isinstance(explicit_class, str) and name.casefold() == explicit_class.casefold()), None)
        if name is None:
            raise BuildSourceError("class must name a class in the installed passive tree.")
        return name, {}
    counts = {start: len(tree.distances(start, selected)) - 1 for start in tree.starts}
    explicit_starts = selected & tree.starts.keys()
    best = max(counts.values(), default=0)
    starts = explicit_starts or {start for start, score in counts.items() if score and score == best}
    candidates = [name for start in tree.starts if start in starts
                  for name in tree.starts[start] if name in tree.classes]
    if len(candidates) > 1:
        chosen = default if default in candidates else candidates[0]
        issues.append({"kind": "class", "id": chosen, "candidates": candidates,
                       "reason": "Passives fit multiple classes. Specify class or ascendancy to choose."})
        return chosen, {}
    if not candidates and selected:
        issues.append({"kind": "class", "id": default,
                       "reason": "No imported path reaches a class start. Specify class or ascendancy."})
    return (candidates or [default])[0], {}


def _add_spec(trees: ET.Element, tree: passive_tree.PassiveTree, version: str,
              class_name: str, asc: Row, passives: list[Row], level: int) -> None:
    start = next(node for node, names in tree.starts.items() if class_name in names)
    active = {row["node"]: row["weapon_set"] for row in passives if _present(row, level)}
    active[start] = 0
    spec = ET.SubElement(trees, "Spec", {
        "title": f"Level {level}{IMPORTED_STAGE_SUFFIX}", "treeVersion": version, "classId": str(tree.classes[class_name]["integerId"]),
        "classInternalId": str(tree.classes[class_name]["integerId"]), "ascendClassId": "0",
        "ascendancyInternalId": asc.get("internalId", ""), "secondaryAscendClassId": "0",
        "nodes": ",".join(map(str, sorted(active))), "masteryEffects": "",
    })
    for mode in (1, 2):
        nodes = [str(node) for node in sorted(active) if active[node] == mode]
        if nodes:
            ET.SubElement(spec, f"WeaponSet{mode}", nodes=",".join(nodes))


def dropped_entries(expected: str, actual: str) -> list[Row]:
    """Report allocations and gems that PoB could not load from the original XML."""
    before, after = ET.fromstring(expected), ET.fromstring(actual)
    loaded_specs = after.findall("./Tree/Spec")
    issues = []
    for index, source in enumerate(before.findall("./Tree/Spec")):
        loaded_nodes = loaded_specs[index].get("nodes", "") if index < len(loaded_specs) else ""
        dropped = set(source.get("nodes", "").split(",")) - set(loaded_nodes.split(","))
        for node_id in sorted(dropped - {""}):
            issues.append({"kind": "passive", "pob_id": int(node_id) if node_id.isdecimal() else node_id,
                           "stage": source.get("title"), "reason": "PoB dropped the allocation while loading its tree spec."})

    # PoB keeps unrecognised gems in the skill set with their name but drops their resolved IDs.
    unresolved = {gem.get("nameSpec") for gem in after.findall("./Skills//Gem")
                  if not gem.get("gemId") and not gem.get("skillId")}
    seen = set()
    for gem in before.findall("./Skills//Gem"):
        name = gem.get("nameSpec")
        key = (gem.get("gemId") or gem.get("skillId"), name)
        if name and name in unresolved and key not in seen:
            issues.append({"kind": "gem", "id": key[0], "name": name, "reason": "PoB did not recognise the gem."})
            seen.add(key)
    return issues


def to_pob(data: Row, bridge: PobBridge, name: str | None = None) -> tuple[str, str, list[Row]]:
    catalog = bridge.call("build_import_catalog")
    version = catalog["treeVersion"]
    tree = passive_tree.load(bridge.pob_dir, version)
    gems = {(_metadata_key(gem["gameId"]), gem["support"]): gem for gem in catalog["gems"]}
    issues: list[Row] = []
    passives = []
    for value in _entries(data.get("passives", []), "passives"):
        row = _entry(value, "Passive", numeric=True)
        node_id = tree.id_for(row["id"])
        node = tree.nodes.get(node_id, {})
        if not node or node.get("isOnlyImage") or not node.get("stringId"):
            issues.append({"kind": "passive", "id": row["id"], "reason": "No matching passive in PoB."})
            continue
        weapon = row.get("weapon_set", 0)
        if type(weapon) is not int or weapon not in (0, 1, 2):
            issues.append({"kind": "passive", "id": row["id"], "reason": "Unknown weapon set."})
            continue
        passives.append({**row, "node": node_id, "weapon_set": weapon})
    class_name, asc = _select_class(data, tree, {row["node"] for row in passives}, catalog["defaultClass"], issues)
    usable_passives = []
    by_node: dict[int, list[Row]] = {}
    for row in passives:
        node = tree.nodes[row["node"]]
        options = node.get("options")
        has_variant = isinstance(options, dict) and asc.get("name") in options
        if node.get("ascendancyName") not in (None, asc.get("name")) and not has_variant:
            issues.append({"kind": "passive", "id": row["id"], "reason": "Node belongs to a different ascendancy."})
        elif not node.get("classesStart") and not node.get("isAscendancyStart"):
            previous = by_node.setdefault(row["node"], [])
            first, last = row["level_interval"]
            for other in previous:
                start, end = other["level_interval"]
                overlap = [max(first, start), min(last, end)]
                if row["weapon_set"] != other["weapon_set"] and overlap[0] <= overlap[1]:
                    issues.append({"kind": "passive", "id": row["id"], "level_interval": overlap,
                                   "weapon_sets": [other["weapon_set"], row["weapon_set"]],
                                   "reason": "Overlapping weapon sets. The last entry takes precedence."})
            previous.append(row)
            usable_passives.append(row)

    def match_gem(row: Row, support: bool) -> bool:
        gem = gems.get((_metadata_key(row["id"]), support))
        if gem:
            row["gem"] = gem
            return True
        issues.append({"kind": "support" if support else "skill", "id": row["id"],
                       "reason": "No matching exportable gem in PoB."})
        return False

    skills, support_rows = [], []
    for value in _entries(data.get("skills", []), "skills"):
        row = _entry(value, "Skill")
        first, last = row["level_interval"]
        active_found = match_gem(row, False)
        links = []
        for value in _entries(row.get("support_skills", []), "support_skills"):
            support = _entry(value, "Support")
            if match_gem(support, True) and active_found:
                start, end = support["level_interval"]
                if max(first, start) <= min(last, end):
                    support["level_interval"] = [max(first, start), min(last, end)]
                    links.append(support)
                    support_rows.append(support)
                else:
                    issues.append({"kind": "support", "id": support["id"],
                                   "reason": "Support interval does not overlap its active skill."})
        if active_found:
            skills.append({**row, "links": links})

    for item in _entries(data.get("inventory_slots", []), "inventory_slots"):
        issues.append({"kind": "inventory", "id": item.get("inventory_id") if isinstance(item, dict) else item,
                       "reason": "Build Planner inventory import is unsupported."})

    tree_levels = _stages(usable_passives)
    skill_levels = _stages([*skills, *support_rows])
    root = ET.Element("PathOfBuilding2")
    ET.SubElement(root, "Build", level=str(max(tree_levels[-1], skill_levels[-1])), targetVersion="0_1",
                  className=class_name, ascendClassName=asc.get("name", "None"), mainSocketGroup="1", viewMode="TREE")
    trees = ET.SubElement(root, "Tree", activeSpec=str(len(tree_levels)))
    for level in tree_levels:
        _add_spec(trees, tree, version, class_name, asc, usable_passives, level)
    sets = ET.SubElement(root, "Skills", activeSkillSet=str(len(skill_levels)))
    for index, level in enumerate(skill_levels, start=1):
        skill_set = ET.SubElement(sets, "SkillSet", id=str(index), title=f"Level {level}")
        for skill in skills:
            if not _present(skill, level):
                continue
            group = ET.SubElement(skill_set, "Skill", enabled="true", set1="true", set2="true", mainActiveSkill="1")
            for row in [skill, *(link for link in skill["links"] if _present(link, level))]:
                gem = row["gem"]
                ET.SubElement(group, "Gem", enabled="true", enableGlobal1="true", enableGlobal2="true",
                              level=str(gem["level"]), quality="0", count="1", nameSpec=gem["name"],
                              gemId=gem["gemId"], skillId=gem["skillId"], variantId=gem["variantId"])

    build_name = data.get("name") or name or "Imported Build Planner build"
    if not isinstance(build_name, str):
        raise BuildSourceError("name must be a string.")
    return ET.tostring(root, encoding="unicode"), build_name, issues
