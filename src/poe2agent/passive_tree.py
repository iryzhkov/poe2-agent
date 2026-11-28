"""Static passive-tree data, indexed by PoB's installed tree version."""

from collections import deque
from functools import cache, cached_property
import json
import math
from pathlib import Path
from typing import Any


@cache
def load(pob_dir: Path, version: str) -> "PassiveTree":
    path = pob_dir / "src" / "TreeData" / version / "tree.json"
    return PassiveTree(json.loads(path.read_text(encoding="utf-8")))


class PassiveTree:
    def __init__(self, data: dict[str, Any]) -> None:
        self.nodes = {int(key): node for key, node in data["nodes"].items() if key.isdecimal()}
        self.classes = {entry["name"]: entry for entry in data["classes"]}
        self.starts = {node_id: node["classesStart"] for node_id, node in self.nodes.items()
                       if node.get("classesStart")}
        self.by_string = {node["stringId"].casefold(): node_id for node_id, node in self.nodes.items()
                          if node.get("stringId")}
        self.groups = data["groups"]
        self.constants = data["constants"]
        self.links: dict[int, set[int]] = {node_id: set() for node_id in self.nodes}
        for node_id, node in self.nodes.items():
            if node.get("isOnlyImage"):
                continue
            for connection in node.get("connections", []):
                other = connection["id"]
                if other != node_id and other in self.nodes and not self.nodes[other].get("isOnlyImage"):
                    self.links[node_id].add(other)
                    self.links[other].add(node_id)

    def id_for(self, ref: str | int) -> int | None:
        if type(ref) is int:
            return ref if ref in self.nodes else None
        if isinstance(ref, str):
            key = ref.casefold()
            if key in self.by_string:
                return self.by_string[key]
            number = key.removeprefix("node-")
            if number.isascii() and number.isdecimal() and len(number) <= 10:
                return self.id_for(int(number))
        return None

    def position(self, node_id: int) -> dict[str, float | int] | None:
        node = self.nodes[node_id]
        group_id = node.get("group")
        if group_id is None:
            return None
        if isinstance(self.groups, list):
            group = self.groups[group_id - 1]
        else:
            group = self.groups[str(group_id)]
        x, y = group["x"], group["y"]
        orbit, index = node["orbit"], node["orbitIndex"]
        angle = self.constants["orbitAnglesByOrbit"][orbit][index]
        radius = self.constants["orbitRadii"][orbit]
        return {"group": group_id, "group_x": x, "group_y": y,
                "x": round(x + math.sin(angle) * radius, 2),
                "y": round(y - math.cos(angle) * radius, 2)}

    def distances(self, start: int, allowed: set[int] | None = None) -> dict[int, int]:
        distances = {start: 0}
        queue = deque([start])
        while queue:
            node = queue.popleft()
            for other in self.links[node]:
                if (other not in distances and other not in self.starts
                        and not self.nodes[other].get("ascendancyName")
                        and (allowed is None or other in allowed)):
                    distances[other] = distances[node] + 1
                    queue.append(other)
        return distances

    @cached_property
    def start_distances(self) -> dict[int, dict[int, int]]:
        return {start: self.distances(start) for start in self.starts}

    @cached_property
    def sectors(self) -> dict[int, float]:
        sectors = {}
        for start in self.starts:
            position = self.position(start)
            if position:
                sectors[start] = math.atan2(position["y"], position["x"])
        return sectors

    @cached_property
    def outer_radius(self) -> float:
        return max((math.hypot(pos["x"], pos["y"]) for node_id, node in self.nodes.items()
                    if not node.get("ascendancyName") and (pos := self.position(node_id))), default=0)

    def describe(self, node_id: int) -> dict[str, Any]:
        if node_id not in self.nodes:
            return {}
        node = self.nodes[node_id]
        info: dict[str, Any] = {"game_id": node.get("stringId")}
        position = self.position(node_id)
        if position:
            info["position"] = position
        if node.get("ascendancyName"):
            return info

        region: dict[str, Any] = {}
        distances = {start: table[node_id] for start, table in self.start_distances.items() if node_id in table}
        if distances:
            steps = min(distances.values())
            region["graph"] = {"classes": [name for start, distance in distances.items() if distance == steps
                                           for name in self.starts[start]], "steps": steps}
        if position and self.sectors:
            angle = math.atan2(position["y"], position["x"])
            radial_distance = math.hypot(position["x"], position["y"])
            sector = min(self.sectors, key=lambda start: abs(math.remainder(angle - self.sectors[start], math.tau)))
            fraction = radial_distance / self.outer_radius if self.outer_radius else 0
            ring = "inner" if fraction < 1 / 3 else "middle" if fraction < 2 / 3 else "outer"
            region.update({"sector": self.starts[sector], "angle": round(math.degrees(angle), 1), "ring": ring})
            region["label"] = f"{'/'.join(self.starts[sector])} area, {ring} ring"
        if region:
            info["region"] = region
        return info
