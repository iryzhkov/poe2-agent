"""A loaded build and everything an agent or the CLI can ask about it.

The current build is saved as PoB XML under the state directory after every change,
so separate CLI invocations and MCP server restarts continue from the same build.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from . import mechanics, passive_tree, paths, sustain
from .bridge import BridgeError, PobBridge
from .buildcode import encode_xml, resolve

# Commands that change the build and must be saved afterwards.
MUTATING = {
    "new_build",
    "load_xml",
    "load_character_json",
    "set_main_skill",
    "gem_apply",
    "add_socket_group",
    "remove_socket_group",
    "tree_alloc",
    "tree_optimize",
    "equip_item",
    "config_set",
}

# Commands that answer from game data alone and work without a loaded build.
NO_BUILD_NEEDED = {"ping", "gem_info", "gem_search", "unique_search", "unique_library", "parse_item", "new_build", "load_xml", "load_character_json", "build_import_catalog"}


class NoBuildError(BridgeError):
    pass


class Session:
    def __init__(self, bridge: PobBridge | None = None, state_dir: Path | None = None, persist: bool = True) -> None:
        self.bridge = bridge or PobBridge()
        self.state_dir = state_dir or paths.state_dir()
        self.persist_changes = persist
        self.loaded = False

    @property
    def state_file(self) -> Path:
        return self.state_dir / "current.xml"

    def close(self) -> None:
        self.bridge.close()

    def ensure_loaded(self) -> None:
        if self.loaded:
            return
        if not self.state_file.is_file():
            raise NoBuildError("No build is loaded. Load PoB code, Build Planner JSON, a build link or a file.")
        xml = self.state_file.read_text(encoding="utf-8")
        name = ET.fromstring(xml).get("buildName") or "Current build"
        self.bridge.call("load_xml", xml=xml, name=name)
        self.loaded = True

    def save(self) -> None:
        if not self.persist_changes:
            return
        export = self.bridge.call("export_xml")
        xml = export["xml"]
        if export.get("name"):
            root = ET.fromstring(xml)
            root.set("buildName", export["name"])
            xml = ET.tostring(root, encoding="unicode")
        self.state_dir.mkdir(parents=True, exist_ok=True)
        temporary = self.state_file.with_suffix(".tmp")
        temporary.write_text(xml, encoding="utf-8")
        temporary.replace(self.state_file)

    def call(self, cmd: str, **params: Any) -> Any:
        if cmd not in NO_BUILD_NEEDED and not (cmd == "supports_for" and params.get("name")):
            self.ensure_loaded()
        result = self.bridge.call(cmd, **params)
        if cmd in {"tree_node", "tree_search"}:
            version = result.pop("treeVersion", None)
            if version:
                try:
                    tree = passive_tree.load(self.bridge.pob_dir, version)
                except FileNotFoundError:
                    tree = None
                if tree:
                    if cmd == "tree_node":
                        result.update(tree.describe(result["id"]))
                    else:
                        for hit in result["results"]:
                            region = tree.describe(hit["id"]).get("region", {})
                            if region.get("label"):
                                hit["region"] = region["label"]
        if cmd in ("new_build", "load_xml", "load_character_json"):
            self.loaded = True
        if cmd in MUTATING:
            self.save()
        return result

    def load(self, source: str) -> dict[str, Any]:
        resolved = resolve(source)
        if resolved.planner_json is not None:
            from .build_import import dropped_passives, to_pob

            xml, name, unmapped = to_pob(resolved.planner_json, self.bridge, resolved.name)
            summary = self.call("load_xml", xml=xml, name=name)
            unmapped.extend(dropped_passives(xml, self.build_xml()))
            return {"source": resolved.source, "name": name, "unmapped": unmapped, **summary}
        if resolved.xml is not None:
            summary = self.call("load_xml", xml=resolved.xml, name=resolved.name)
        else:
            summary = self.call("load_character_json", json=resolved.character_json, name=resolved.name)
        return {"source": resolved.source, **summary}

    def build_xml(self, source: str | None = None) -> str:
        """PoB XML for a source (code, link, file) without touching the loaded build, or the loaded build."""
        if source is None:
            self.ensure_loaded()
            return self.bridge.call("export_xml")["xml"]
        resolved = resolve(source)
        if resolved.xml is not None:
            return resolved.xml
        with PobBridge(pob_dir=self.bridge.pob_dir) as scratch:
            if resolved.planner_json is not None:
                from .build_import import to_pob

                xml, _, _ = to_pob(resolved.planner_json, scratch, resolved.name)
                return xml
            scratch.call("load_character_json", json=resolved.character_json, name=resolved.name)
            return scratch.call("export_xml")["xml"]

    def export_code(self) -> str:
        self.ensure_loaded()
        return encode_xml(self.bridge.call("export_xml")["xml"])

    def output(self, pattern: str | None = None, hands: bool = False) -> dict[str, Any]:
        result = self.call("output", hands=hands or None)
        if not pattern:
            return result
        regex = re.compile(pattern, re.IGNORECASE)
        return {section: {k: v for k, v in values.items() if regex.search(k)} for section, values in result.items()}

    def sustain(self, scan_config: bool = True) -> dict[str, Any]:
        return sustain.analyze(self.call("sustain_raw", scanConfig=scan_config))

    def skill_mechanics(self, **overrides: Any) -> dict[str, Any]:
        skill = self.call("main_skill_stats")
        return mechanics.analyze_main_skill(skill, overrides)
