"""Plan passive allocations across PoB tree specs with the build plan's point budgets."""

from __future__ import annotations

import heapq
import xml.etree.ElementTree as ET
from copy import deepcopy
from typing import Any

from .bridge import PobBridge
from .build_plan import MAX_LEVEL, TRIAL_LEVELS, passive_budget, rewards_for, title_level
from .service import Session

Row = dict[str, Any]
_START_TYPES = {"ClassStart", "AscendClassStart"}


class GrowthTree:
    def __init__(self, graph: Row) -> None:
        self.nodes = {node["id"]: node for node in graph["nodes"]}
        self.base = {node_id: node["mode"] for node_id, node in self.nodes.items()
                     if node.get("mode") is not None}
        self.roots = {node_id: mode for node_id, mode in self.base.items()
                      if self.nodes[node_id]["type"] in _START_TYPES}
        self.ascendancies = {graph["ascendancy"], graph.get("secondaryAscendancy")} - {None, "None"}
        self.unlock_ascendancies = self.ascendancies | {
            graph.get("ascendancyDisplayName"), graph.get("secondaryAscendancyDisplayName")
        } - {None, "None"}
        self.ids = {node["gameId"].casefold(): node_id for node_id, node in self.nodes.items() if node.get("gameId")}
        self.standalone = {node_id for node_id, node in self.nodes.items()
                           if node.get("free") and not node["links"]}

    def resolve(self, ref: str | int, preferred: set[int]) -> int:
        text = str(ref).casefold()
        number = text.removeprefix("node-")
        if number.isascii() and number.isdecimal() and len(number) <= 10 and int(number) in self.nodes:
            return int(number)
        if text in self.ids:
            return self.ids[text]
        matches = [node_id for node_id, node in self.nodes.items()
                   if node["name"].casefold() == text
                   and node.get("ascendancy") in (self.ascendancies | {None})]
        selected = [node_id for node_id in matches if node_id in preferred]
        matches = selected or matches
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise ValueError(f"Ambiguous passive {ref!r}. Use a node ID. Matches: {sorted(matches)}.")
        raise ValueError(f"Unknown passive: {ref!r}.")

    def eligible(self, node_id: int, have: dict[int, int], level: int, hold: int,
                 via: int | None = None) -> bool:
        node = self.nodes[node_id]
        asc = node.get("ascendancy")
        unlock = node.get("unlock")
        if node.get("choice") and node_id not in have:
            parents = [parent for other in node["links"] if (other in have or other == via)
                       and (parent := self.nodes[other]).get("choiceParent")]
            if not parents or any(other in have and self.nodes[other].get("choice")
                                  for parent in parents for other in parent["links"]):
                return False
        return (
            (not asc or (asc in self.ascendancies and level >= TRIAL_LEVELS[0]))
            and (not unlock or ((not unlock.get("ascendancy") or unlock["ascendancy"] in self.unlock_ascendancies)
                                and all(required in have for required in unlock.get("nodes", []))))
            and (node_id in have or node["type"] != "Keystone" or level >= hold)
        )

    def connected(self, have: dict[int, int], mode: int) -> set[int]:
        """Find allocations that can carry a path from an actual start."""
        connected = set(self.roots)
        frontier = list(connected)
        while frontier:
            node_id = frontier.pop()
            node = self.nodes[node_id]
            if node["type"] == "Mastery":
                continue
            for other_id in node["links"]:
                if other_id in connected or have.get(other_id) not in (0, mode):
                    continue
                other = self.nodes[other_id]
                if other.get("ascendancy") in (node.get("ascendancy"), None):
                    connected.add(other_id)
                    frontier.append(other_id)
        return connected

    def has_leap(self, node_id: int, have: dict[int, int]) -> bool:
        return any(provider in have for provider in self.nodes[node_id].get("leapProviders", []))

    def paths(self, have: dict[int, int], allowed: dict[int, int] | None,
              asc: str | None, mode: int, level: int, hold: int) -> dict[int, tuple[int, ...]]:
        """Cheapest new allocations, with shorter routes breaking zero-cost ties."""
        best: dict[int, tuple[int, int]] = {}
        pending: list[tuple[int, int, int, tuple[int, ...]]] = []
        connected = self.connected(have, mode)
        for node_id, current_mode in have.items():
            node = self.nodes[node_id]
            if ((node.get("ascendancy") == asc or asc is None) and current_mode in (0, mode)
                    and (not node.get("leapProviders") or node_id in connected)
                    and self.eligible(node_id, have, level, hold)):
                best[node_id] = (0, 0)
                pending.append((0, 0, node_id, ()))
        for node_id in self.standalone - have.keys():
            if (self.nodes[node_id].get("ascendancy") == asc
                    and (allowed is None or allowed.get(node_id) == mode)
                    and self.eligible(node_id, have, level, hold)):
                best[node_id] = (0, 1)
                pending.append((0, 1, node_id, (node_id,)))
        heapq.heapify(pending)
        paths = {}
        while pending:
            cost, steps, node_id, path = heapq.heappop(pending)
            if best[node_id] != (cost, steps):
                continue
            if path:
                paths[node_id] = path
            node = self.nodes[node_id]
            if node["type"] == "Mastery" or (path and (
                node.get("choice") or (node["type"] == "Keystone" and level < hold)
            )):
                continue
            for other_id in sorted(node["links"]):
                other = self.nodes.get(other_id)
                if (other is None or other.get("ascendancy") != asc or other["type"] in _START_TYPES
                        or other["type"] == "Mastery" or other_id in have
                        or (allowed is not None and allowed.get(other_id) not in (0, mode))
                        or not self.eligible(other_id, have, level, 1, via=node_id)):
                    continue
                new_cost = cost + (not other.get("free"))
                distance = (new_cost, steps + 1)
                if distance < best.get(other_id, (float("inf"), 0)):
                    best[other_id] = distance
                    heapq.heappush(pending, (*distance, other_id, (*path, other_id)))
        for node_id, node in self.nodes.items():
            if (node_id not in have and node.get("ascendancy") == asc and self.has_leap(node_id, have)
                    and (allowed is None or allowed.get(node_id) == mode)
                    and self.eligible(node_id, have, level, hold)):
                paths[node_id] = (node_id,)
        return paths

    def fits(self, have: dict[int, int], level: int, rewards: list[Row]) -> bool:
        shared = first = second = asc = 0
        for node_id, mode in have.items():
            node = self.nodes[node_id]
            if node_id in self.roots or node.get("free"):
                continue
            if node.get("ascendancy"):
                asc += 1
            elif mode == 1:
                first += 1
            elif mode == 2:
                second += 1
            else:
                shared += 1
        total, weapon = passive_budget(level, rewards)
        return shared + max(first, second) <= total and max(first, second) <= weapon and (
            asc <= 2 * sum(level >= trial for trial in TRIAL_LEVELS)
        )

    def connected_final(self, final: dict[int, int], level: int, hold: int) -> bool:
        have = self.roots.copy()
        while True:
            added = False
            connected = {mode: self.connected(have, mode) for mode in (0, 1, 2)}
            for node_id, mode in final.items():
                if node_id in have or not self.eligible(node_id, have, level, hold):
                    continue
                node = self.nodes[node_id]
                asc = node.get("ascendancy")
                if node_id in self.standalone or self.has_leap(node_id, have) or any(
                    other in have and have[other] in (0, mode)
                    and (not self.nodes[other].get("leapProviders") or other in connected[mode])
                    and (self.nodes[other].get("ascendancy") == asc or asc is None)
                    and self.nodes[other]["type"] != "Mastery" for other in node["links"]
                ):
                    have[node_id] = mode
                    added = True
            if not added:
                return final.keys() <= have.keys()

    def plan(self, targets: list[int], final: dict[int, int] | None, rewards: list[Row],
             first_level: int, hold: int) -> tuple[list[tuple[int, dict[int, int]]], list[int]]:
        have = self.base.copy()
        first_level = next((level for level in range(first_level, MAX_LEVEL + 1)
                            if self.fits(have, level, rewards)), None)
        if first_level is None:
            raise ValueError("The base tree exceeds the passive or ascendancy budget at level 100.")
        if final is not None:
            if not self.connected_final(final, MAX_LEVEL, hold):
                raise ValueError("Final tree contains disconnected nodes or unmet unlock prerequisites.")
            if not self.fits(final, MAX_LEVEL, rewards):
                raise ValueError("Final tree exceeds the passive or ascendancy budget at level 100.")

        candidates = list(dict.fromkeys(targets))
        if final is not None:
            remaining = final.keys() - set(candidates)
            candidates += sorted(remaining, key=lambda node: (
                self.nodes[node]["type"] not in {"Notable", "Socket"}, node))
        stages = [(first_level, have.copy())]
        for level in range(first_level, MAX_LEVEL + 1):
            while True:
                paths = {}
                for target in candidates:
                    if target in have:
                        continue
                    node = self.nodes[target]
                    mode = final[target] if final is not None else 0
                    key = (node.get("ascendancy"), mode)
                    if key not in paths:
                        paths[key] = self.paths(have, final, *key, level, hold)
                    path = paths[key].get(target)
                    if not path:
                        continue
                    step = path[0]
                    if not self.eligible(step, have, level, hold):
                        continue
                    updated = have | {step: final[step] if final is not None else 0}
                    if self.fits(updated, level, rewards):
                        have = updated
                        break
                else:
                    break
            # Drop base-only nodes when the complete final tree can take over.
            if final is not None and self.fits(final, level, rewards) and self.connected_final(final, level, hold):
                have = self.roots | final

            if have != stages[-1][1]:
                if stages[-1][0] == level:
                    stages[-1] = (level, have.copy())
                else:
                    stages.append((level, have.copy()))
            if all(node in have for node in candidates) and (final is None or have == self.roots | final):
                break
        return stages, [target for target in candidates if target not in have]


def _named_spec(specs: list[ET.Element], name: str) -> ET.Element:
    matches = [spec for spec in specs if (spec.get("title") or "").casefold() == name.casefold()]
    if len(matches) != 1:
        raise ValueError(f"Expected one PoB tree spec titled {name!r}, found {len(matches)}.")
    return matches[0]


def _spec_nodes(spec: ET.Element, graph: GrowthTree) -> dict[int, int]:
    allocations = {int(node): 0 for node in (spec.get("nodes") or "").split(",") if node}
    for mode in (1, 2):
        weapon = spec.find(f"WeaponSet{mode}")
        if weapon is not None:
            for node in (weapon.get("nodes") or "").split(","):
                if node:
                    allocations[int(node)] = mode
    return {node: mode for node, mode in allocations.items()
            if node not in graph.roots and node in graph.nodes}


def _write_specs(session: Session, root: ET.Element, tree: ET.Element, base: ET.Element,
                 stages: list[tuple[int, dict[int, int]]], name: str | None) -> None:
    for spec in tree.findall("Spec"):
        tree.remove(spec)
    tree.set("activeSpec", str(len(stages)))
    for level, have in stages:
        spec = deepcopy(base)
        spec.set("title", f"Level {level}")
        spec.set("nodes", ",".join(map(str, sorted(have))))
        for child in list(spec):
            if child.tag in {"URL", "WeaponSet1", "WeaponSet2"}:
                spec.remove(child)
        for mode in (1, 2):
            specialized = [str(node) for node, value in sorted(have.items()) if value == mode]
            if specialized:
                ET.SubElement(spec, f"WeaponSet{mode}", nodes=",".join(specialized))
        tree.append(spec)
    build = root.find("Build")
    if build is not None:
        build.set("level", str(max(int(build.get("level", "1")), stages[-1][0])))
    session.call("load_xml", xml=ET.tostring(root, encoding="unicode"), name=name)


def grow(session: Session, targets: list[str | int], base: str | None = None,
         final: str | list[str | int] | None = None, hold_keystones_until: int | None = None,
         apply: bool = False) -> Row:
    hold = 1 if hold_keystones_until is None else hold_keystones_until
    if type(hold) is not int or not 1 <= hold <= MAX_LEVEL:
        raise ValueError("Keystone hold level must be an integer from 1 through 100.")
    root = ET.fromstring(session.build_xml())
    tree = root.find("Tree")
    if tree is None or not (specs := tree.findall("Spec")):
        raise ValueError("The build does not have a PoB tree spec.")
    current = specs[int(tree.get("activeSpec", "1")) - 1]
    source = _named_spec(specs, base) if base is not None else current
    destination = _named_spec(specs, final) if isinstance(final, str) else None
    adjusted = False
    if destination is not None:
        for key in ("treeVersion", "classInternalId", "secondaryAscendClassId"):
            if source.get(key) != destination.get(key):
                raise ValueError("Base and final specs must share their class, secondary ascendancy and tree version.")
        source_asc = source.get("ascendancyInternalId")
        final_asc = destination.get("ascendancyInternalId")
        if source_asc and source_asc != final_asc:
            raise ValueError("Base and final specs must share an ascendancy, or start from an unascended base.")
        if final_asc and not source_asc:
            source.set("ascendancyInternalId", final_asc)
            adjusted = True
    if source is current and not adjusted:
        graph = GrowthTree(session.call("tree_growth_input"))
    else:
        active = tree.get("activeSpec", "1")
        tree.set("activeSpec", str(specs.index(source) + 1))
        with PobBridge(pob_dir=session.bridge.pob_dir) as bridge:
            bridge.call("load_xml", xml=ET.tostring(root, encoding="unicode"), name="Tree growth base")
            graph = GrowthTree(bridge.call("tree_growth_input"))
        tree.set("activeSpec", active)

    final_nodes = None
    if destination is not None:
        final_nodes = _spec_nodes(destination, graph)
    elif isinstance(final, list):
        final_nodes = {node: 0 for ref in final if (node := graph.resolve(ref, set())) not in graph.roots}
    target_ids = [graph.resolve(ref, set(final_nodes or {})) for ref in targets]
    if final_nodes is not None and any(node not in final_nodes and node not in graph.roots for node in target_ids):
        raise ValueError("Every priority target must be in the final tree.")
    snapshot = session.call("build_plan_input")
    rewards = rewards_for(session.bridge.pob_dir, snapshot)
    first = title_level(source.get("title") or "") or 1
    stages, unreached = graph.plan(target_ids, final_nodes, rewards, first, hold)
    if apply and not unreached:
        _write_specs(session, root, tree, source, stages, snapshot.get("name"))

    def describe(node: int) -> Row:
        return {"id": node, "name": graph.nodes[node]["name"]}

    previous = graph.base
    rows = []
    for level, have in stages:
        changes = {node for node, mode in have.items() if mode != previous.get(node)}
        removed = previous.keys() - have.keys()
        total, weapon = passive_budget(level, rewards)
        rows.append({"title": f"Level {level}", "level": level, "passive_budget": total,
                     "weapon_set_budget": weapon, "ascendancy_budget": 2 * sum(level >= trial for trial in TRIAL_LEVELS),
                     "add": [describe(node) | ({"weapon_set": have[node]} if have[node] else {})
                             for node in sorted(changes)],
                     "remove": [describe(node) for node in sorted(removed)]})
        previous = have
    return {"base": source.get("title") or "Current tree", "stages": rows,
            "base_nodes": [{"id": node, **({"weapon_set": mode} if mode else {})}
                           for node, mode in sorted(graph.base.items()) if node not in graph.roots],
            "unreached": [describe(node) | ({"reason": graph.nodes[node]["reason"]}
                           if graph.nodes[node].get("reason") else {}) for node in unreached],
            "applied": apply and not unreached}
