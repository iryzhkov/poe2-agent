"""A loaded build and everything an agent or the CLI can ask about it.

The current build is saved as PoB XML under the state directory after every change,
so separate CLI invocations and MCP server restarts continue from the same build.
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4
from xml.sax.saxutils import quoteattr

from . import mechanics, passive_tree, paths, sustain
from ._lock import file_lock
from .bridge import BridgeError, PobBridge
from .buildcode import check_poe2, encode_xml, resolve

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
    "tree_convert",
    "tree_optimize",
    "equip_item",
    "config_set",
}

REPLACE_BUILD = {"new_build", "load_xml", "load_character_json"}
ROLLBACK_ON_ERROR = MUTATING | {"gem_whatif", "plan_stage", "sustain_raw"}
HISTORY_LIMIT = 5

# Commands that answer from game data alone and work without a loaded build.
NO_BUILD_NEEDED = {"ping", "gem_info", "gem_search", "unique_search", "unique_library", "parse_item", "new_build", "load_xml", "load_character_json", "build_import_catalog", "ascendancies"}


class NoBuildError(BridgeError):
    pass


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".build-", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        for attempt in range(5):
            try:
                temporary.replace(path)
                break
            except PermissionError:
                if os.name != "nt" or attempt == 4:
                    raise
                time.sleep(0.025 * (attempt + 1))
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class Session:
    def __init__(self, bridge: PobBridge | None = None, state_dir: Path | None = None, persist: bool = True) -> None:
        self.bridge = bridge or PobBridge()
        self.state_dir = state_dir or paths.state_dir()
        self.persist_changes = persist
        self._lock = threading.RLock()
        self._xml: bytes | None = None
        self._generation: int | None = None

    @property
    def state_file(self) -> Path:
        return self.state_dir / "current.xml"

    @property
    def _history_dir(self) -> Path:
        return self.state_dir / "build-history"

    def _history_files(self) -> list[Path]:
        return sorted(self._history_dir.glob("*.xml"), reverse=True)

    @staticmethod
    def _history_root(path: Path) -> ET.Element | None:
        try:
            root = check_poe2(path.read_bytes().decode("utf-8"))
            return root if root.find("Build") is not None else None
        except (OSError, ValueError):
            return None

    def history(self) -> list[dict[str, Any]]:
        with file_lock(self.state_dir / "current.lock"):
            entries = []
            for path in self._history_files():
                root = self._history_root(path)
                if root is None:
                    entries.append({"id": path.stem, "error": "This history entry is damaged or unreadable."})
                    continue
                build = root.find("Build")
                entries.append({
                    "id": path.stem,
                    "date": datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(timespec="seconds"),
                    "name": root.get("buildName"),
                    "class": build.get("className") if build is not None else None,
                    "level": build.get("level") if build is not None else None,
                })
            return entries

    def restore(self, entry: str) -> dict[str, Any]:
        if entry == "current":
            return self.reload_current()
        with self._lock:
            path = next((path for path in self._history_files() if path.stem == entry), None)
            if path is None:
                raise BridgeError("Unknown build history ID. Use build_history to list available entries.")
            try:
                original = path.read_bytes()
                xml = original.decode("utf-8")
                root = check_poe2(xml)
                if root.find("Build") is None:
                    raise ValueError("missing build")
            except (OSError, ValueError) as exc:
                raise BridgeError("That build history entry is damaged, unreadable or expired.") from exc
            return self.call("load_xml", xml=xml, name=root.get("buildName"), _restore=original)

    def close(self) -> None:
        with self._lock:
            self.bridge.close()
            self._generation = None

    def switch_pob(self, directory: Path) -> None:
        with self._lock:
            if self.bridge.pob_dir != directory:
                self.close()
                self.bridge = PobBridge(pob_dir=directory)

    def _read_current(self) -> bytes | None:
        try:
            return self.state_file.read_bytes()
        except (FileNotFoundError, PermissionError):
            return None

    def _check_current(self, current: bytes | None) -> None:
        if self.persist_changes and self._xml is not None and self._xml != current:
            raise BridgeError("Another session changed the saved build. Reload it with build_history(restore='current'), or replace it with load_build, new_build or a history ID.")

    def _load_snapshot(self, xml: bytes | None) -> dict[str, Any]:
        if xml is None:
            raise NoBuildError("No build is loaded. Load PoB code, Build Planner JSON, a build link or a file.")
        source = xml.decode("utf-8")
        name = check_poe2(source).get("buildName") or "Current build"
        try:
            result = self.bridge.call("load_xml", xml=source, name=name)
        except BaseException:
            self.close()
            raise
        self._xml, self._generation = xml, self.bridge.generation
        return result

    def reload_current(self) -> dict[str, Any]:
        """Explicitly adopt the shared build after another session saves it."""
        with self._lock, self.bridge.transaction():
            return self._load_snapshot(self._read_current())

    def _ensure_loaded(self) -> int:
        current = self._read_current() if self.persist_changes or self._xml is None else None
        if current is not None:
            self._check_current(current)
        if self._generation is None or self._generation != self.bridge.generation:
            self._load_snapshot(self._xml if self._xml is not None else current)
        if self._generation is None:
            raise BridgeError("PoB stopped while loading the saved build. Try again.")
        return self._generation

    def _export_snapshot(self, generation: int) -> bytes:
        export = self.bridge.call("export_xml", _generation=generation)
        xml = export["xml"]
        if export.get("name"):
            declaration = "<PathOfBuilding2 buildName=" + quoteattr(export["name"])
            xml = re.sub(r"<PathOfBuilding2(?=[\s>])", lambda _: declaration, xml, count=1)
        return xml.encode("utf-8")

    def _save_snapshot(self, xml: bytes, current: bytes | None, replace: bool) -> None:
        if not self.persist_changes:
            return
        if self._read_current() != current:
            raise BridgeError("Another session changed the saved build before this change could be saved.")
        backup = None
        previous = current if current is not None else self._xml
        if replace and previous is not None and xml != previous:
            date = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace(":", "-")
            backup = self._history_dir / f"{date}_{uuid4().hex[:8]}.xml"
            _atomic_write(backup, previous)
        try:
            _atomic_write(self.state_file, xml)
        except OSError:
            if backup is not None:
                backup.unlink(missing_ok=True)
            raise
        if backup is not None:
            counts = {True: 0, False: 0}
            for path in self._history_files():
                valid = self._history_root(path) is not None
                counts[valid] += 1
                if counts[valid] <= HISTORY_LIMIT:
                    continue
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    logging.getLogger(__name__).warning("Could not prune build history entry %s", path.stem)

    def call(self, cmd: str, *, _restore: bytes | None = None, **params: Any) -> Any:
        if cmd == "load_xml":
            check_poe2(params.get("xml") or "")
        mutating = cmd in MUTATING and (cmd != "tree_optimize" or bool(params.get("apply")))
        lock = file_lock(self.state_dir / "current.lock") if mutating and self.persist_changes else nullcontext()
        with self._lock, lock, self.bridge.transaction():
            current = self._read_current() if mutating and self.persist_changes else None
            if mutating and cmd not in REPLACE_BUILD:
                self._check_current(current)
            generation = None
            if cmd == "support_options":
                if self._xml is not None or self.state_file.is_file() or not params.get("name"):
                    generation = self._ensure_loaded()
            elif cmd not in NO_BUILD_NEEDED:
                generation = self._ensure_loaded()
            try:
                result = self.bridge.call(cmd, _generation=generation, **params)
                declined = (cmd == "tree_optimize" and not result["applied"]) or (cmd == "tree_convert" and not result["converted"])
                if mutating and not declined:
                    generation = self.bridge.generation if cmd in REPLACE_BUILD else generation
                    if generation is None:
                        raise BridgeError("PoB stopped before the change could be saved. Try again.")
                    xml = self._export_snapshot(generation)
                    if cmd == "load_xml":
                        from .build_import import dropped_entries

                        result["unmapped"] = dropped_entries(params["xml"], xml)
                    if _restore is not None:
                        xml = _restore
                    self._save_snapshot(xml, current, replace=cmd in REPLACE_BUILD or cmd == "tree_convert")
                    self._xml, self._generation = xml, generation
                return self._describe_tree(cmd, result)
            except BaseException as exc:
                if cmd in ROLLBACK_ON_ERROR or (isinstance(exc, BridgeError) and str(exc).startswith("PoB reported an error")):
                    # The last committed XML is still the only build we can trust.
                    self.close()
                raise

    def _describe_tree(self, cmd: str, result: Any) -> Any:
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
        return result

    def load(self, source: str) -> dict[str, Any]:
        resolved = resolve(source)
        if resolved.planner_json is not None:
            from .build_import import to_pob

            xml, name, unmapped = to_pob(resolved.planner_json, self.bridge, resolved.name)
            summary = self.call("load_xml", xml=xml, name=name)
            summary["unmapped"] = unmapped + summary["unmapped"]
            return {"source": resolved.source, "name": name, **summary}
        if resolved.xml is not None:
            summary = self.call("load_xml", xml=resolved.xml, name=resolved.name)
        else:
            summary = self.call("load_character_json", json=resolved.character_json, name=resolved.name)
        return {"source": resolved.source, **summary}

    def build_xml(self, source: str | None = None) -> str:
        """PoB XML for a source (code, link, file) without touching the loaded build, or the loaded build."""
        if source is None:
            return self.call("export_xml")["xml"]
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
        with self._lock:
            xml = self._xml if self._xml is not None else self._read_current()
            if xml is None:
                raise NoBuildError("No build is loaded. Load a build before exporting it.")
            source = xml.decode("utf-8")
            check_poe2(source)
            return encode_xml(source)

    def output(self, pattern: str | None = None, hands: bool = False) -> dict[str, Any]:
        result = self.call("output", hands=hands or None)
        if not pattern:
            return result
        try:
            regex = re.compile(pattern, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"Invalid output filter: {exc.msg}.") from exc
        return {section: {k: v for k, v in values.items() if regex.search(k)} for section, values in result.items()}

    def sustain(self, scan_config: bool = True) -> dict[str, Any]:
        return sustain.analyze(self.call("sustain_raw", scanConfig=scan_config))

    def skill_mechanics(self, **overrides: Any) -> dict[str, Any]:
        skill = self.call("main_skill_stats")
        return mechanics.analyze_main_skill(skill, overrides)
