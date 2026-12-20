"""Item renames, removals and class splits a game patch announces before the game data has them.

Before a major patch GGG publishes its item filter information: new item classes, new bases,
renamed and removed items. The game data export (RePoE) only catches up after the patch. The game
refuses a filter that names an item or class that no longer exists, so a filter compiled from the
old export would not load. Until the export reaches the patch's version, GameItems shows the
patched item names and classes, and the filter compiler rewrites names with translate().

The changes live in data/item_changes.yaml. They apply only while the export's game version, from
its version.json, is older than the file's version. An export without a version applies nothing.
"""

from __future__ import annotations

import dataclasses
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import cache
from importlib.resources import files
from pathlib import Path
from typing import Any

import yaml


def version_key(version: str | None) -> tuple[int, ...] | None:
    """A game version for comparing: "0.5.5.10" is (0, 5, 5, 10). None when it has no number."""
    parts = re.findall(r"\d+", version or "")
    return tuple(int(part) for part in parts) if parts else None


@dataclass(frozen=True)
class ItemChanges:
    version: str
    renamed: dict[str, str]
    removed: frozenset[str]
    class_splits: dict[str, tuple[str, ...]]
    class_suffixes: dict[str, str]
    new_items: dict[str, tuple[str, ...]]
    removed_prefixes: tuple[str, ...] = ()
    # A new class the old filters do not know, and the old class whose rules it joins.
    class_like: dict[str, str] = field(default_factory=dict)

    def gone(self, name: str) -> bool:
        """Whether the patch removes this name, by name or by the start of it."""
        return name in self.removed or name.startswith(self.removed_prefixes)

    @classmethod
    def from_data(cls, data: dict[str, Any]) -> "ItemChanges":
        return cls(
            version=str(data["version"]),
            renamed={str(old): str(new) for old, new in (data.get("renamed") or {}).items()},
            removed=frozenset(map(str, data.get("removed") or ())),
            class_splits={str(old): tuple(map(str, new)) for old, new in (data.get("class_splits") or {}).items()},
            class_suffixes={str(name): str(suffix) for name, suffix in (data.get("class_suffixes") or {}).items()},
            new_items={str(name): tuple(map(str, items)) for name, items in (data.get("new_items") or {}).items()},
            removed_prefixes=tuple(map(str, data.get("removed_prefixes") or ())),
            class_like={str(new): str(old) for new, old in (data.get("class_like") or {}).items()},
        )

    def for_old_filters(self, base_names: Iterable[str], class_names: Iterable[str]) -> "ItemChanges":
        """The changes still needed to load a filter written before the patch, once the export has
        caught up: renames and class splits whose old name the export no longer has. A filter base
        such as NeverSink's for the previous version keeps the old names until it is updated.
        Removed bases stay removed, because the export keeps some of them as unreleased rows.
        A new class keeps joining the rules of the class it is like: the export knowing both
        classes says nothing about whether the old filter names the new one, and translate adds
        it only once when the filter already does."""
        bases, classes = set(base_names), {name.lower() for name in class_names}
        return dataclasses.replace(
            self,
            renamed={old: new for old, new in self.renamed.items() if old not in bases},
            class_splits={old: new for old, new in self.class_splits.items() if old.lower() not in classes},
        )

    def applies_to(self, game_version: str | None) -> bool:
        """Whether game data of this version is older than the changes."""
        have, patch = version_key(game_version), version_key(self.version)
        return have is not None and patch is not None and have < patch

    @property
    def _lower_splits(self) -> dict[str, tuple[str, ...]]:
        return {name.lower(): parts for name, parts in self.class_splits.items()}

    def new_class(self, name: str, item_class: str) -> str | None:
        """The class a base of a split class belongs to after the patch, or None when the changes do
        not say. Other bases keep their class."""
        parts = self._lower_splits.get(item_class.lower())
        if parts is None:
            return item_class
        for part in parts:
            if name in self.new_items.get(part, ()):
                return part
        for part in parts:
            suffix = self.class_suffixes.get(part)
            if suffix and name.endswith(suffix):
                return part
        return None

    def bases(self, bases: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
        """Bases as the patch has them: renamed, without removed ones, and in their new classes.
        A base of a split class whose new class is unknown is left out."""
        out = []
        for base in bases:
            old = str(base["name"])
            name = self.renamed.get(old, old)
            if self.gone(old) or self.gone(name):
                continue
            item_class = self.new_class(name, base["itemClass"])
            if item_class is None:
                continue
            out.append({**base, "name": name, "itemClass": item_class})
        return out

    def base_names(self, names: Iterable[str]) -> set[str]:
        """Every item name after the patch."""
        out = {self.renamed.get(name, name) for name in names}
        out.update(self.renamed.values())
        out.update(name for items in self.new_items.values() for name in items)
        return {name for name in out if not self.gone(name)}

    def class_names(self, names: Iterable[str]) -> set[str]:
        """Every item class after the patch."""
        split = {name.lower() for name in self.class_splits}
        out = {name for name in names if name.lower() not in split}
        out.update(part for parts in self.class_splits.values() for part in parts)
        out.update(self.new_items)
        return out

    def translate(self, keyword: str, op: str | None, values: list[str],
                  known: frozenset[str] | set[str] = frozenset()) -> list[str]:
        """A Class or BaseType condition's values with the patch's names.

        A split class becomes the classes that replace it, and a class a new class is like brings
        the new class along. A renamed base takes its new name. A removed base is left out, except
        a value that matches by part of the name (no ==) while a known item name, given in lower
        case, still contains it. Other conditions are unchanged.
        """
        out: list[str] = []
        if keyword == "Class":
            splits = self._lower_splits
            twins = {old.lower(): new for new, old in self.class_like.items()}
            for value in values:
                out.extend(splits.get(value.lower(), (value,)))
                if value.lower() in twins:
                    out.append(twins[value.lower()])
        elif keyword == "BaseType":
            exact = op == "=="
            for value in values:
                value = self.renamed.get(value, value)
                if self.gone(value) and (exact or not any(value.lower() in name for name in known)):
                    continue
                out.append(value)
        else:
            return values
        return list(dict.fromkeys(out))


@cache
def shipped() -> ItemChanges:
    """The changes in data/item_changes.yaml."""
    text = files("poe2agent").joinpath("data", "item_changes.yaml").read_text(encoding="utf-8")
    return ItemChanges.from_data(yaml.safe_load(text))


def game_version(repoe_dir: Path) -> str | None:
    """The game version of a RePoE export, from its version.json, or None."""
    try:
        version = json.loads((repoe_dir / "version.json").read_text(encoding="utf-8")).get("gameVersion")
    except (OSError, ValueError, AttributeError):
        return None
    return version if isinstance(version, str) else None


def pending(repoe_dir: Path) -> ItemChanges | None:
    """The shipped changes when the export in this folder is older than them, else None."""
    changes = shipped()
    return changes if changes.applies_to(game_version(repoe_dir)) else None
