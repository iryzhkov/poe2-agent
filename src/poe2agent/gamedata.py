"""Item bases and modifiers from the RePoE export of the PoE2 game files.

Source: https://repoe-fork.github.io/poe2 (data mined from the game, refreshed each patch).
"""

from __future__ import annotations

import json
import re
from difflib import get_close_matches
from http.client import HTTPException
import urllib.request
from datetime import datetime, timezone
from functools import cached_property
from pathlib import Path
from typing import Any

from . import paths

REPOE_URL = "https://repoe-fork.github.io/poe2/"
REPOE_FILES = ("mods.json", "base_items.json", "item_classes.json", "tags.json")

def game_data_revision(directory: Path) -> tuple:
    return tuple(paths.file_revision(directory / name) for name in (*REPOE_FILES, "version.json"))


_MARKUP = re.compile(r"\[(?:[^\]|]+\|)?([^\]]+)\]")


def clean_text(text: str | None) -> str:
    """Drop RePoE's [Link|Label] markup, keeping the label."""
    return _MARKUP.sub(r"\1", text or "")


def _fetch(url: str, timeout: int = 120) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "poe2-agent/0.1"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def remote_game_version() -> str | None:
    """The game version RePoE's published export was made from, read from its index page title."""
    match = re.search(r"PoE2 version ([\w.]+)", _fetch(REPOE_URL, timeout=30).decode("utf-8", "replace"))
    return match.group(1) if match else None


def local_game_version(directory: Path | None = None) -> str | None:
    try:
        info = json.loads(((directory or paths.repoe_dir()) / "version.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    return info.get("gameVersion")


def download(directory: Path | None = None) -> list[Path]:
    directory = directory or paths.repoe_dir()
    directory.mkdir(parents=True, exist_ok=True)
    game_version = remote_game_version()
    written = []
    for name in REPOE_FILES:
        try:
            data = _fetch(REPOE_URL + name)
        except (OSError, HTTPException) as exc:
            raise OSError(f"Could not download {name}: {exc}") from exc
        target = directory / name
        target.with_suffix(".tmp").write_bytes(data)
        target.with_suffix(".tmp").replace(target)
        written.append(target)
    version_file = directory / "version.json"
    stamp = {"gameVersion": game_version, "fetched": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    version_file.write_text(json.dumps(stamp), encoding="utf-8")
    written.append(version_file)
    return written


class GameData:
    def __init__(self, directory: Path | None = None) -> None:
        self.directory = directory or paths.repoe_dir()

    def _load(self, name: str) -> Any:
        path = self.directory / name
        if not path.is_file():
            raise FileNotFoundError(f"Game data file {path} is missing. Run `poe2 setup`.")
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)

    @cached_property
    def mods(self) -> dict[str, dict[str, Any]]:
        return self._load("mods.json")

    @cached_property
    def bases(self) -> dict[str, dict[str, Any]]:
        return self._load("base_items.json")

    @cached_property
    def item_classes(self) -> dict[str, dict[str, Any]]:
        return self._load("item_classes.json")

    def _base_summary(self, base_id: str, base: dict[str, Any]) -> dict[str, Any]:
        properties = {k: v for k, v in (base.get("properties") or {}).items() if v not in (None, "", [], {})}
        requirements = {k: v for k, v in (base.get("requirements") or {}).items() if v}
        implicits = [clean_text(self.mods.get(mod_id, {}).get("text")) or mod_id for mod_id in base.get("implicits", [])]
        return {
            "id": base_id,
            "name": base.get("name"),
            "itemClass": base.get("item_class"),
            "dropLevel": base.get("drop_level"),
            "tags": base.get("tags", []),
            "implicits": implicits,
            "properties": properties,
            "requirements": requirements,
        }

    def _is_real_base(self, base_id: str, base: dict[str, Any]) -> bool:
        return (
            (base.get("domain") in {"item", "flask"} or base.get("item_class") == "Jewel")
            and bool(base.get("name"))
            and "[DNT]" not in base["name"]
            and base.get("release_state", "released") == "released"
            and "Abstract" not in base_id
        )

    def item_class_name(self, name: str) -> str:
        classes = sorted({base["item_class"] for key, base in self.bases.items()
                          if self._is_real_base(key, base) and base.get("item_class")})
        match = next((label for label in classes if label.casefold() == name.casefold()), None)
        if match is None:
            raise ValueError(f"Unknown item class {name!r}. Valid classes: {', '.join(classes)}.")
        return match

    def find_bases(self, query: str, item_class: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        item_class = self.item_class_name(item_class) if item_class else None
        needle = query.lower()
        found = []
        for base_id, base in self.bases.items():
            if not self._is_real_base(base_id, base):
                continue
            if needle not in base["name"].lower():
                continue
            if item_class and (base.get("item_class") or "").lower() != item_class.lower():
                continue
            found.append(self._base_summary(base_id, base))
        found.sort(key=lambda b: (b["name"].lower() != needle, b.get("dropLevel") or 0))
        return found[:limit]

    def base_by_name(self, name: str) -> tuple[str, dict[str, Any]]:
        wanted = name.lower()
        matches = [
            (base_id, base)
            for base_id, base in self.bases.items()
            if self._is_real_base(base_id, base) and base["name"].lower() == wanted
        ]
        if not matches:
            names = {base["name"].lower(): base["name"] for base_id, base in self.bases.items()
                     if self._is_real_base(base_id, base)}
            suggestions = [names[key] for key in get_close_matches(wanted, names, n=8)]
            hint = f" Did you mean: {', '.join(suggestions)}?" if suggestions else " Use base_search to find valid names."
            raise KeyError(f"No item base named {name!r}.{hint}")
        return matches[0]

    @staticmethod
    def spawn_weight(mod: dict[str, Any], tags: set[str]) -> int:
        """The game's rule: the first spawn weight whose tag the base has decides the weight."""
        for entry in mod.get("spawn_weights", []):
            if entry["tag"] in tags:
                return int(entry["weight"])
        return 0

    def mods_for_base(
        self,
        base_name: str,
        item_level: int = 100,
        kinds: tuple[str, ...] = ("prefix", "suffix"),
        query: str | None = None,
        include_essence_only: bool = False,
    ) -> dict[str, Any]:
        """Every modifier that can roll on a base at an item level, grouped by modifier family.

        Each family lists its tiers, best first. Optional Craft of Exile estimates
        add weights and shares; the game export alone only records spawn eligibility.
        """
        valid = sorted({mod["generation_type"] for mod in self.mods.values() if mod.get("generation_type")})
        if any(kind not in valid for kind in kinds):
            raise ValueError(f"Unknown modifier kind. Valid kinds: {', '.join(valid)}.")
        base_id, base = self.base_by_name(base_name)
        tags = set(base.get("tags", []))
        domain = base.get("domain", "item")
        needle = (query or "").lower()
        families: dict[tuple, dict[str, Any]] = {}
        for mod_id, mod in self.mods.items():
            kind = mod.get("generation_type")
            if kind not in kinds or mod.get("domain") != domain:
                continue
            if mod.get("is_essence_only") and not include_essence_only:
                continue
            if mod.get("required_level", 0) > item_level:
                continue
            if self.spawn_weight(mod, tags) <= 0:
                continue
            text = clean_text(mod.get("text"))
            group = (mod.get("groups") or [mod_id])[0]
            family = families.setdefault(
                (kind, group, tuple(sorted(stat["id"] for stat in mod.get("stats", [])))),
                {"kind": kind, "group": group, "tags": mod.get("implicit_tags", []), "tiers": []}
            )
            family["tiers"].append(
                {"id": mod_id, "name": mod.get("name"), "level": mod.get("required_level", 0), "text": text}
            )
        from .affix_weights import load

        estimates = load()
        weighted = estimates.annotate(self, base, list(families.values()), item_level) if estimates else False
        result = []
        for family in families.values():
            family["tiers"].sort(key=lambda tier: tier["level"], reverse=True)
            for index, tier in enumerate(family["tiers"], start=1):
                tier["tier"] = index
            searchable = " ".join([family["group"], *(t["text"] for t in family["tiers"])]).lower()
            if needle and needle not in searchable:
                continue
            result.append(family)
        result.sort(key=lambda f: (f["kind"], f["group"]))
        counts: dict[str, int] = {}
        for family in result:
            counts[family["kind"]] = counts.get(family["kind"], 0) + 1
        return {
            "base": self._base_summary(base_id, base),
            "itemLevel": item_level,
            "familyCounts": counts,
            "families": result,
            "note": (estimates.source + "; shares are estimates of the full affix-type pool, before crafting or group exclusions."
                     if weighted and estimates else
                     "PoE2 game data says which modifiers can roll but not how often; weights are not available."),
        }

    def search_mods(self, query: str, domain: str | None = "item", limit: int = 30) -> list[dict[str, Any]]:
        needle = query.lower()
        found = []
        for mod_id, mod in self.mods.items():
            if domain and mod.get("domain") != domain:
                continue
            text = clean_text(mod.get("text"))
            if needle not in text.lower() and needle not in mod_id.lower():
                continue
            found.append(
                {
                    "id": mod_id,
                    "text": text,
                    "kind": mod.get("generation_type"),
                    "domain": mod.get("domain"),
                    "group": (mod.get("groups") or [None])[0],
                    "level": mod.get("required_level"),
                    "essenceOnly": mod.get("is_essence_only", False),
                    "spawnsOn": [w["tag"] for w in mod.get("spawn_weights", []) if w["weight"] > 0],
                }
            )
            if len(found) >= limit:
                break
        return found
