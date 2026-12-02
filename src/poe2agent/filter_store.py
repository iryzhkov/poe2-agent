"""Item filters in the game's filter folder, and staged filters compiled from plans.

The store works on the folder the game loads filters from (paths.filter_dir()). Local filters
are the *.filter files there and can be edited. Filters subscribed to on the website sit in
OnlineFilters/ and are read-only here: fork one to get an editable copy. Every write keeps the
previous file as a backup under the poe2-agent home, so any edit can be undone.

A filter plan describes a filter that changes as the character progresses. The game has no
condition for character level, but every filter can test AreaLevel, the level of the zone the
item dropped in, which rises steadily through the campaign. A plan is a list of rules, each with
an optional from/to milestone (an area level, an act, a zone, the start of maps or a waystone
tier). Compiling puts the rules, in order, above an optional base filter, so the rules decide
first and everything they do not cover falls through to the base filter. The result is one
static .filter file; it needs no reload as the character moves through the campaign.
"""

from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import difflib
import hashlib
import json
import os
import re
from functools import cached_property, lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Callable, Iterable

from . import economy, economy_snapshots, loot_policy, loot_policy_styles, paths
from .gamedata import game_data_revision
from .filters import (
    ACTIONS,
    CONDITIONS,
    RARITIES,
    VISIBILITIES,
    Block,
    Filter,
    FilterError,
    FilterItem,
    Line,
    evaluate,
    condition_holds,
    parse_blocks,
    validate,
    write_check,
)
from .library import MAX_WAYSTONE_TIER, WAYSTONE_TIER_OFFSET, AreaLadder

ONLINE_DIR = "OnlineFilters"
MAX_BACKUPS = 40
MAX_PRICE_REFRESH_BACKUPS = 10
MAPS_AREA_LEVEL = WAYSTONE_TIER_OFFSET + 1
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _\-.()']{0,79}$")

STYLE_PRESETS: dict[str, dict[str, str]] = {
    "currency": {
        "SetFontSize": "40",
        "SetTextColor": "255 207 132 255",
        "SetBorderColor": "255 207 132 255",
        "SetBackgroundColor": "0 0 0 240",
        "PlayEffect": "Yellow",
        "MinimapIcon": "1 Yellow Circle",
    },
    "highlight": {
        "SetFontSize": "40",
        "SetTextColor": "255 255 255 255",
        "SetBorderColor": "255 255 255 255",
        "SetBackgroundColor": "80 0 120 240",
        "PlayEffect": "Purple",
        "MinimapIcon": "1 Purple Diamond",
    },
    "unique": {
        "SetFontSize": "42",
        "SetTextColor": "175 96 37 255",
        "SetBorderColor": "175 96 37 255",
        "SetBackgroundColor": "53 13 13 255",
        "PlayEffect": "Brown",
        "MinimapIcon": "0 Brown Star",
    },
    "gem": {"SetFontSize": "38", "SetTextColor": "20 240 240 255", "SetBorderColor": "20 240 240 255", "PlayEffect": "Cyan Temp"},
    "salvage": loot_policy_styles.filter_style("salvage", "on_the_way"),
    "minor": {"SetFontSize": "32"},
    "quiet": {"SetFontSize": "26", "DisableDropSound": ""},
    "none": {},
}


DATA_VERSION_HEADER = "# Game data version: "


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _name_stem(name: str) -> str:
    name = name.strip()
    while name.lower().endswith(".filter"):
        name = name[:-len(".filter")].rstrip()
    return name


def _check_name(name: str) -> str:
    name = _name_stem(name)
    device = name.partition(".")[0].rstrip().upper()
    if re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", device):
        raise FilterError(f"Invalid filter name {name!r}: Windows reserves this name.")
    if not _NAME.fullmatch(name):
        raise FilterError(
            f"Invalid filter name {name!r}: use letters, digits, spaces and _-.()' (at most 80 characters)."
        )
    return name


class GameItems:
    """Item classes and bases from the RePoE game data, for validation and sample drops."""

    def __init__(self, repoe_dir: Path | None = None) -> None:
        self.dir = repoe_dir or paths.repoe_dir()

    @cached_property
    def _data(self) -> tuple[dict[str, Any], dict[str, Any]]:
        try:
            bases = json.loads((self.dir / "base_items.json").read_text(encoding="utf-8"))
            classes = json.loads((self.dir / "item_classes.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}, {}
        return bases, classes

    @property
    def complete(self) -> bool:
        """Whether this is a full game export rather than a small excerpt. Only a full export can
        say that a name does not exist; the shipped RePoE export holds several thousand bases."""
        return len(self.base_names) >= 2000

    @cached_property
    def any_base_names(self) -> set[str]:
        """Every named base in the export, whatever its release state. Filters may name bases that
        only exist as a unique's base, such as Timeless Jewel, so this is the list a name is checked
        against before it is left out of a filter."""
        return {base["name"] for base in self._data[0].values() if base.get("name")}

    @cached_property
    def class_names(self) -> set[str]:
        return {info["name"] for info in self._data[1].values() if info.get("name")}

    @cached_property
    def bases(self) -> list[dict[str, Any]]:
        bases, classes = self._data
        out = []
        for base in bases.values():
            if base.get("release_state") != "released" or not base.get("name"):
                continue
            class_name = (classes.get(base.get("item_class")) or {}).get("name")
            if not class_name:
                continue
            properties = base.get("properties") or {}

            def defence(key: str) -> int:
                value = properties.get(key)
                return int(value.get("min") or 0) if isinstance(value, dict) else 0

            out.append(
                {
                    "name": base["name"],
                    "itemClass": class_name,
                    "dropLevel": base.get("drop_level") or 1,
                    "width": base.get("inventory_width") or 1,
                    "height": base.get("inventory_height") or 1,
                    "armour": defence("armour"),
                    "evasion": defence("evasion"),
                    "energyShield": defence("energy_shield"),
                }
            )
        return out

    @cached_property
    def stackable_base_names(self) -> set[str]:
        return {
            base["name"] for base in self._data[0].values()
            if base.get("name") and ((base.get("properties") or {}).get("stack_size") or 0) > 1
        }

    @cached_property
    def shard_orbs(self) -> dict[str, tuple[str, int]]:
        """Each currency shard's orb and the number of shards that make one, from the game data.

        Only items named "... Shard" count. Splinters also combine, but some of their RePoE targets
        are doubtful, for example Breach Splinter into Revelatory Wombgift.
        """
        bases = self._data[0]
        out = {}
        for base in bases.values():
            properties = base.get("properties") or {}
            orb = bases.get(properties.get("full_stack_turns_into") or "") or {}
            size = properties.get("stack_size") or 0
            if (base.get("name") or "").endswith(" Shard") and orb.get("name") and size > 1:
                out[base["name"]] = (orb["name"], size)
        return out

    @cached_property
    def base_names(self) -> set[str]:
        return {base["name"] for base in self.bases}

    def best_base(self, item_class: str, area_level: int) -> dict[str, Any] | None:
        """The highest base of a class that can drop at this area level."""
        candidates = [
            base
            for base in self.bases
            if base["itemClass"].lower() == item_class.lower() and base["dropLevel"] <= area_level
        ]
        return max(candidates, key=lambda base: base["dropLevel"], default=None)

    def best_bases_by_defence(self, item_class: str, area_level: int) -> list[dict[str, Any]]:
        """The highest base of a class at this area level for each defence mix (armour, evasion, ES, hybrids)."""
        best: dict[str, dict[str, Any]] = {}
        for base in self.bases:
            if base["itemClass"].lower() != item_class.lower() or base["dropLevel"] > area_level:
                continue
            mix = defence_mix(base)
            if mix not in best or base["dropLevel"] > best[mix]["dropLevel"]:
                best[mix] = base
        return [best[mix] for mix in sorted(best)]

    def base(self, name: str) -> dict[str, Any] | None:
        return next((base for base in self.bases if base["name"].lower() == name.lower()), None)


def defence_mix(base: dict[str, Any]) -> str:
    """'armour', 'evasion', 'ES', a hybrid such as 'armour/ES', or '' for bases without defences."""
    parts = [label for key, label in (("armour", "armour"), ("evasion", "evasion"), ("energyShield", "ES")) if base.get(key)]
    return "/".join(parts)


@lru_cache(maxsize=2)
def _game_items(directory: Path, revision: tuple) -> GameItems:
    return GameItems(directory)


def game_items() -> GameItems:
    directory = paths.repoe_dir()
    return _game_items(directory, game_data_revision(directory))


def base_fields(base: dict[str, Any]) -> dict[str, Any]:
    """FilterItem fields that come from the base."""
    return {
        "drop_level": base["dropLevel"],
        "width": base["width"],
        "height": base["height"],
        "base_armour": base.get("armour", 0),
        "base_evasion": base.get("evasion", 0),
        "base_energy_shield": base.get("energyShield", 0),
    }


# Filter store ------------------------------------------------------------------------------


class FilterStore:
    def __init__(self, directory: Path | None = None, game: GameItems | None = None,
                 *, defer_pruning: bool = False) -> None:
        self.dir = Path(directory) if directory else paths.filter_dir()
        self.game = game or GameItems()
        self.defer_pruning = defer_pruning

    # Finding filters

    def _local(self, name: str) -> Path:
        return self.dir / f"{_check_name(name)}.filter"

    def _online(self) -> list[tuple[Path, dict[str, str]]]:
        folder = self.dir / ONLINE_DIR
        if not folder.is_dir():
            return []
        out = []
        for path in sorted(folder.iterdir()):
            if path.is_file():
                with path.open(encoding="utf-8", errors="replace") as file:
                    head = file.read(4000)
                out.append((path, Filter.read_header(head.splitlines())))
        return out

    def resolve(self, name: str) -> tuple[Path, str]:
        """A filter by name: a local file, or 'online:NAME' (also a bare name with no local match)."""
        wanted = name.strip()
        online_only = wanted.lower().startswith("online:")
        if online_only:
            wanted = wanted[len("online:") :].strip()
        if not online_only:
            stem = wanted[: -len(".filter")] if wanted.lower().endswith(".filter") else wanted
            for path in self.dir.glob("*.filter"):
                if path.stem.lower() == stem.lower():
                    return path, "local"
        for path, info in self._online():
            if wanted.lower() in (path.name.lower(), info.get("name", "").lower()):
                return path, "online"
        raise FileNotFoundError(f"No filter named {name!r}. List filters to see what is there.")

    def load(self, name: str) -> Filter:
        path, _ = self.resolve(name)
        return Filter.parse(path.read_text(encoding="utf-8", errors="replace"))

    def base_options(self) -> dict[str, str]:
        local = sorted(self.dir.glob("*.filter"), key=lambda path: path.stem.lower())
        return {**{path.stem: path.stem for path in local},
                **{f"online:{path.name}": info.get("name", path.name) + " (subscription)"
                   for path, info in self._online()}}

    def list(self) -> dict[str, Any]:
        plans = {plan.get("output"): plan["name"] for plan in PlanStore().all()}
        local = []
        for path in sorted(self.dir.glob("*.filter"), key=lambda item: item.stem.lower()):
            text = path.read_text(encoding="utf-8", errors="replace")
            parsed = Filter.parse(text)
            origin = re.search(r"^# Forked by poe2-agent from (.+?) on ", text, re.M)
            local.append(
                {
                    "name": path.stem,
                    "blocks": len(parsed.blocks),
                    "bytes": len(text.encode()),
                    "modified": dt.datetime.fromtimestamp(path.stat().st_mtime, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "forkedFrom": origin.group(1) if origin else None,
                    "compiledFromPlan": plans.get(path.stem),
                    **parsed.header_info(),
                }
            )
        online = [
            {"name": info.get("name", path.name), "id": path.name, "readOnly": True, **info}
            for path, info in self._online()
        ]
        return {"folder": str(self.dir), "local": local, "online": online}

    # Writing, backups and undo

    def _backup_dir(self, name: str) -> Path:
        return paths.filter_backups_dir() / _check_name(name)

    def _history(self, name: str) -> list[dict[str, Any]]:
        try:
            return json.loads((self._backup_dir(name) / "index.json").read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return []

    def _save_history(self, name: str, history: list[dict[str, Any]]) -> None:
        folder = self._backup_dir(name)
        folder.mkdir(parents=True, exist_ok=True)
        older, kept = [], []
        remaining = {True: MAX_PRICE_REFRESH_BACKUPS, False: MAX_BACKUPS}
        for entry in reversed(history):
            automatic = entry.get("reason") == "before: price refresh"
            if self.defer_pruning or remaining[automatic] > 0:
                kept.append(entry)
                remaining[automatic] -= 1
            else:
                older.append(entry)
        kept.reverse()
        (folder / "index.json").write_text(json.dumps(kept, indent=1), encoding="utf-8")
        for entry in older:
            (folder / entry["file"]).unlink(missing_ok=True)

    def prune_backups(self, name: str) -> None:
        history = self._history(name)
        if (len(history) > MAX_BACKUPS or
                sum(entry.get("reason") == "before: price refresh" for entry in history) > MAX_PRICE_REFRESH_BACKUPS):
            store = FilterStore(self.dir, self.game)
            store._save_history(name, history)

    def _backup(self, name: str, reason: str, path: Path | None = None) -> None:
        path = path or self._local(name)
        if not path.exists():
            return
        folder = self._backup_dir(name)
        folder.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%f")
        (folder / f"{stamp}.filter").write_bytes(path.read_bytes())
        history = self._history(name)
        history.append({"file": f"{stamp}.filter", "time": _now(), "reason": reason})
        self._save_history(name, history)

    def write(self, name: str, text: str, reason: str, *,
              expected_hash: str | None = None, block_count: int | None = None) -> dict[str, Any] | None:
        path = self._local(name)
        if expected_hash is not None:
            try:
                current_hash = hashlib.sha256(path.read_bytes()).hexdigest()
            except FileNotFoundError:
                return None
            if current_hash != expected_hash:
                return None
        self.dir.mkdir(parents=True, exist_ok=True)
        self._backup(name, f"before: {reason}")
        temporary = path.with_name(f".{path.name}.tmp")
        temporary.write_text(text, encoding="utf-8", newline="" if expected_hash is not None else None)
        os.replace(temporary, path)
        return {"name": path.stem, "path": str(path),
                "blocks": len(Filter.parse(text).blocks) if block_count is None else block_count, "reason": reason}

    def history(self, name: str) -> list[dict[str, Any]]:
        return list(reversed(self._history(name)))

    def undo(self, name: str) -> dict[str, Any]:
        """Put back the file as it was before the most recent change, and drop that backup."""
        history = self._history(name)
        if not history:
            raise FilterError(f"No earlier version of {name!r} is kept.")
        entry = history.pop()
        backup = self._backup_dir(name) / entry["file"]
        path = self._local(name)
        temporary = path.with_name(f".{path.name}.tmp")
        temporary.write_bytes(backup.read_bytes())
        os.replace(temporary, path)
        backup.unlink(missing_ok=True)
        self._save_history(name, history)
        return {"name": path.stem, "restored": entry, "remainingUndo": len(history),
                "revertedPriceRefresh": entry.get("reason") == "before: price refresh"}

    def fork(self, source: str, name: str, overwrite: bool = False) -> dict[str, Any]:
        """Copy a filter (local or online) to a new local filter that can be edited."""
        source_path, kind = self.resolve(source)
        target = self._local(name)
        if target.exists() and not overwrite:
            raise FilterError(f"{target.stem!r} already exists; pass overwrite to replace it.")
        text = source_path.read_text(encoding="utf-8", errors="replace")
        info = Filter.parse(text).header_info()
        label = f"online filter {info.get('name', source_path.name)}" if kind == "online" else source_path.stem
        if kind == "online":
            # The online header describes the subscription, not this copy.
            text = re.sub(r"\A(#Online Item Filter\n)?(#\w+:[^\n]*\n)+", "", text)
        version = info.get("version") or info.get("filterVersion")
        header = f"# Forked by poe2-agent from {label} on {_now()[:10]}" + (f" (version {version})" if version else "")
        result = self.write(target.stem, f"{header}\n{text}", f"fork from {label}")
        return {**result, "forkedFrom": label, "version": version}

    def create(self, name: str, template: str = "basic", overwrite: bool = False) -> dict[str, Any]:
        target = self._local(name)
        if target.exists() and not overwrite:
            raise FilterError(f"{target.stem!r} already exists; pass overwrite to replace it.")
        templates = {
            "blank": "# Item filter created by poe2-agent. Items that match no block are shown.\n",
            "show-all": "# Item filter created by poe2-agent.\n\nShow # everything else\n",
            "basic": BASIC_TEMPLATE,
        }
        if template not in templates:
            raise FilterError(f"Unknown template {template!r}; use one of {', '.join(templates)}.")
        return self.write(target.stem, templates[template], f"create from template {template}")

    def delete(self, name: str, path: Path | None = None) -> dict[str, Any]:
        """Delete a local filter after backing it up. A caller that already resolved the file
        passes its path, so the backup and the deletion act on that exact entry."""
        if path is None:
            path, kind = self.resolve(name)
            if kind != "local":
                raise FilterError("Online filters are managed on the website; only local filters can be deleted.")
        if path.parent != self.dir or path.suffix.lower() != ".filter" or path.is_symlink() or not path.is_file():
            raise FilterError("Only a regular filter file in the filter folder can be deleted.")
        self._backup(path.stem, "before: delete", path)
        path.unlink()
        return {"deleted": path.stem, "undo": "undo restores it from the backup"}

    # Reading

    def blocks(
        self, name: str, query: str | None = None, visibility: str | None = None, offset: int = 0, limit: int = 40
    ) -> dict[str, Any]:
        parsed = self.load(name)
        found = parsed.search(query, visibility)
        return {
            "filter": name,
            "total": len(parsed.blocks),
            "matching": len(found),
            "blocks": [block.summary(index) for index, block in found[offset : offset + limit]],
        }

    def block(self, name: str, index: int, context: bool = True) -> dict[str, Any]:
        parsed = self.load(name)
        if not 0 <= index < len(parsed.blocks):
            raise FilterError(f"Block {index} does not exist; the filter has {len(parsed.blocks)} blocks.")
        block = parsed.blocks[index]
        out = block.summary(index)
        out["text"] = block.text()
        if context:
            out["sectionComments"] = [line for line in block.leading if line.strip()][-6:]
        return out

    def problems(self, parsed: Filter) -> list[dict[str, Any]]:
        return validate(parsed, self.game.base_names, self.game.class_names)

    def validate(self, name: str) -> dict[str, Any]:
        problems = self.problems(self.load(name))
        return {"filter": name, "errors": sum(p["severity"] == "error" for p in problems), "problems": problems[:200]}

    def diff(self, name: str, other: str | None = None, context: int = 2, limit: int = 400) -> dict[str, Any]:
        """Line diff against another filter, or against the version before the last change."""
        path, _ = self.resolve(name)
        new = path.read_text(encoding="utf-8", errors="replace").splitlines()
        if other:
            other_path, _ = self.resolve(other)
            old, label = other_path.read_text(encoding="utf-8", errors="replace").splitlines(), other
        else:
            history = self._history(path.stem)
            if not history:
                raise FilterError(f"No earlier version of {name!r} to compare with.")
            old = (self._backup_dir(path.stem) / history[-1]["file"]).read_text(encoding="utf-8").splitlines()
            label = f"{path.stem} before: {history[-1]['reason']}"
        lines = list(difflib.unified_diff(old, new, label, path.stem, n=context, lineterm=""))
        return {"changedLines": sum(1 for l in lines if l[:1] in "+-" and l[:3] not in ("+++", "---")), "diff": lines[:limit], "truncated": len(lines) > limit}

    # Editing

    def edit(self, name: str, operations: list[dict[str, Any]], dry_run: bool = False) -> dict[str, Any]:
        """Apply edit operations to a local filter, all or none; see apply_operations."""
        path, kind = self.resolve(name)
        if kind != "local":
            raise FilterError("Online filters are read-only here; fork it first.")
        before = path.read_text(encoding="utf-8", errors="replace")
        parsed = Filter.parse(before)
        applied = apply_operations(parsed, operations)
        after = parsed.render()
        # Check the text exactly as it will be saved, not the edited objects.
        problems = write_check(Filter.parse(before), after, self.problems(Filter.parse(after)))
        diff = list(difflib.unified_diff(before.splitlines(), after.splitlines(), "before", "after", n=1, lineterm=""))
        result: dict[str, Any] = {"filter": path.stem, "applied": applied, "errors": problems[:50], "diff": diff[:200]}
        if problems and not dry_run:
            raise FilterError(f"The edit leaves {len(problems)} error(s) in the filter, first: {problems[0]}")
        if not dry_run:
            result["written"] = self.write(path.stem, after, "edit: " + ", ".join(op.get("op", "?") for op in operations))
        return result

    def simulate(
        self, name: str, items: list[dict[str, Any] | str], area_level: int | None = None
    ) -> list[dict[str, Any]]:
        parsed = self.load(name)
        return [evaluate(parsed, make_item(item, area_level, self.game)) for item in items]


BASIC_TEMPLATE = """\
# Item filter created by poe2-agent. Blocks are checked from the top; the first match decides.

Show # gold
\tBaseType == "Gold"
\tSetFontSize 34

Show # currency
\tClass == "Stackable Currency"
\tSetFontSize 40
\tSetTextColor 255 207 132 255
\tSetBorderColor 255 207 132 255
\tPlayEffect Yellow
\tMinimapIcon 1 Yellow Circle

Show # uniques
\tRarity Unique
\tSetFontSize 42
\tSetBorderColor 175 96 37 255
\tPlayEffect Brown
\tMinimapIcon 0 Brown Star

Show # rares
\tRarity Rare
\tSetFontSize 36

Show # everything else
"""


def _with_base_defences(item: FilterItem, game: GameItems | None) -> FilterItem:
    """Copied item text shows the item's own defences, not the base's; filters match the base's.

    A magic item's copied name is '<prefix> <base> <suffix>'. The filter sees the base, and the
    name's affix parts are the modifier names that HasExplicitMod matches.
    """
    if game is None:
        return item
    base = game.base(item.base_type)
    if base is None and item.rarity == "Magic":
        inside = [name for name in game.base_names if name in item.base_type]
        if inside:
            name = max(inside, key=len)
            prefix, _, suffix = item.base_type.partition(name)
            affixes = [part.strip() for part in (prefix, suffix) if part.strip()]
            item = dataclasses.replace(item, base_type=name, explicit_mods=[*item.explicit_mods, *affixes])
            base = game.base(name)
    if base is None:
        return item
    fields = base_fields(base)
    return dataclasses.replace(
        item, **{key: value for key, value in fields.items() if key.startswith("base_") and not getattr(item, key)}
    )


def make_item(spec: dict[str, Any] | str | FilterItem, area_level: int | None = None, game: GameItems | None = None) -> FilterItem:
    """A FilterItem from item text, a field mapping, or a base name with optional fields."""
    if isinstance(spec, FilterItem):
        return spec
    if isinstance(spec, str):
        if "Item Class:" in spec:
            item = FilterItem.from_text(spec, area_level)
            return _with_base_defences(item, game)
        spec = {"base_type": spec}
    fields = {re.sub(r"(?<!^)(?=[A-Z])", "_", key).lower(): value for key, value in spec.items()}
    fields.setdefault("area_level", area_level)
    if fields.get("area_level") is not None:
        fields.setdefault("item_level", fields["area_level"])
    if "item_class" not in fields and game is not None:
        base = game.base(fields.get("base_type", ""))
        if base is None:
            raise FilterError(f"Unknown base {fields.get('base_type')!r}; give item_class too.")
        fields["item_class"] = base["itemClass"]
        for key, value in base_fields(base).items():
            fields.setdefault(key, value)
    elif game is not None and fields.get("base_type"):
        # Class given too: the base still decides BaseArmour, BaseEvasion, BaseEnergyShield and drop level.
        base = game.base(fields["base_type"])
        if base is not None:
            for key, value in base_fields(base).items():
                fields.setdefault(key, value)
    if "base_type" not in fields:
        if game is None or "item_class" not in fields:
            raise FilterError("An item needs base_type or item_class.")
        base = game.best_base(fields["item_class"], int(fields.get("area_level") or 1))
        if base is None:
            raise FilterError(f"No {fields['item_class']} base drops at area level {fields.get('area_level')}.")
        fields["base_type"] = base["name"]
        for key, value in base_fields(base).items():
            fields.setdefault(key, value)
    try:
        return FilterItem(**fields)
    except TypeError as exc:
        raise FilterError(f"Bad item fields: {exc}") from exc


def _targets(filter_: Filter, originals: list[Block], operation: dict[str, Any]) -> list[Block]:
    """Blocks an operation applies to; numbers refer to the filter as it was before the edit."""
    picked: list[Block] = []
    numbers = operation.get("blocks")
    if numbers is None and "block" in operation:
        numbers = [operation["block"]]
    for number in numbers or []:
        if not isinstance(number, int) or not 0 <= number < len(originals):
            raise FilterError(f"Block {number!r} does not exist; the filter has {len(originals)} blocks.")
        picked.append(originals[number])
    select = operation.get("select")
    if select:
        found = Filter(blocks=originals).search(select.get("query"), select.get("visibility"))
        picked.extend(block for _, block in found)
    for block in picked:
        if block not in filter_.blocks:
            raise FilterError("An operation refers to a block an earlier operation removed.")
    return picked


def _position(filter_: Filter, originals: list[Block], operation: dict[str, Any]) -> int:
    if operation.get("at") == "top":
        return 0
    if operation.get("at") == "end":
        return len(filter_.blocks)
    for key, offset in (("before", 0), ("after", 1)):
        if key in operation:
            number = operation[key]
            if not isinstance(number, int) or not 0 <= number < len(originals) or originals[number] not in filter_.blocks:
                raise FilterError(f"{key} block {number!r} does not exist.")
            return filter_.blocks.index(originals[number]) + offset
    raise FilterError("Say where: at 'top' or 'end', or before/after a block number.")


def _place(filter_: Filter, position: int, new: list[Block]) -> None:
    for block in new:
        block.leading = [""]
    if position == 0 and filter_.blocks:
        # Keep the file's header comments at the very top.
        new[0].leading, filter_.blocks[0].leading = filter_.blocks[0].leading or [], [""]
    elif position == 0:
        new[0].leading = []
    filter_.blocks[position:position] = new


def apply_operations(filter_: Filter, operations: list[dict[str, Any]]) -> list[str]:
    """Apply edit operations in order. Block numbers always mean the blocks before the edit.

    Operations (each a mapping with 'op'):
      set_visibility  block(s)/select, visibility: Show, Hide or Minimal
      set             block(s)/select, keyword, values (list), operator (optional); adds or replaces the line
      remove_line     block(s)/select, keyword
      comment         block(s)/select, text: the comment after Show/Hide
      delete          block(s)/select
      replace         block, text: new filter text for that block (one or more blocks)
      insert          text, and at 'top'/'end' or before/after a block number
      move            block, and at/before/after as for insert
    """
    originals = list(filter_.blocks)
    applied = []
    for operation in operations:
        kind = operation.get("op")
        if kind in ("set_visibility", "set", "remove_line", "comment", "delete"):
            targets = _targets(filter_, originals, operation)
            if not targets:
                raise FilterError(f"{kind} matched no blocks.")
            for block in targets:
                if kind == "set_visibility":
                    visibility = str(operation.get("visibility", "")).capitalize()
                    if visibility not in VISIBILITIES:
                        raise FilterError(f"visibility must be one of {', '.join(VISIBILITIES)}.")
                    block.visibility = visibility
                    block.touch()
                elif kind == "set":
                    keyword = operation.get("keyword")
                    if not keyword:
                        raise FilterError("set needs a keyword.")
                    values = operation.get("values", [])
                    values = values.split() if isinstance(values, str) else values
                    block.set(keyword, values, operation.get("operator"))
                elif kind == "remove_line":
                    block.remove(operation.get("keyword", ""))
                elif kind == "comment":
                    block.comment = operation.get("text") or None
                    block.touch()
                else:
                    index = filter_.blocks.index(block)
                    follower = filter_.blocks[index + 1] if index + 1 < len(filter_.blocks) else None
                    if follower is not None and index == 0:
                        follower.leading = block.leading
                    filter_.blocks.remove(block)
            applied.append(f"{kind} on {len(targets)} block(s)")
        elif kind == "replace":
            targets = _targets(filter_, originals, operation)
            if len(targets) != 1:
                raise FilterError("replace takes exactly one block.")
            new = parse_blocks(operation.get("text", ""))
            index = filter_.blocks.index(targets[0])
            new[0].leading = targets[0].leading
            for block in new[1:]:
                block.leading = [""]
            filter_.blocks[index : index + 1] = new
            applied.append(f"replace block with {len(new)} block(s)")
        elif kind == "insert":
            new = parse_blocks(operation.get("text", ""))
            _place(filter_, _position(filter_, originals, operation), new)
            applied.append(f"insert {len(new)} block(s)")
        elif kind == "move":
            targets = _targets(filter_, originals, operation)
            if len(targets) != 1:
                raise FilterError("move takes exactly one block.")
            block = targets[0]
            position = _position(filter_, originals, operation)
            current = filter_.blocks.index(block)
            filter_.blocks.remove(block)
            _place(filter_, position - (1 if current < position else 0), [block])
            applied.append("move 1 block")
        else:
            raise FilterError(f"Unknown operation {kind!r}.")
    return applied


# Filter plans -------------------------------------------------------------------------------


class PlanStore:
    SHARED_FILE = ".loot-policy.json"

    def __init__(self, directory: Path | None = None) -> None:
        self.dir = directory or paths.filter_plans_dir()

    def _path(self, name: str) -> Path:
        return self.dir / f"{_check_name(name)}.json"

    @staticmethod
    def _loaded(plan):
        """Migrate disabled profile mapping overrides in memory, preserving a visible receipt."""
        if isinstance(plan, dict) and isinstance(plan.get("policy"), dict):
            loot_policy.migrate_settings(plan["policy"].get("overrides"))
        if loot_policy.SETUP_PROFILE_WAYSTONE_OVERRIDES or not isinstance(plan, dict):
            return plan
        mapping = plan.get("policy", {}).get("overrides", {}).get("mapping", {})
        if not isinstance(mapping, dict):
            return plan
        warnings = list(plan.get("loadWarnings", []))
        sections = [("overrides.mapping", mapping),
                    *((f"overrides.mapping.bands[{index}].overrides", band.get("overrides", {}))
                      for index, band in enumerate(mapping.get("bands", [])))]
        for path, section in sections:
            for key in ("waystones", "tablets"):
                if key in section:
                    value = section.pop(key)
                    warnings.append(f"Dropped disabled {path}.{key} = {json.dumps(value, sort_keys=True)}. Use shared mapping settings.")
        if warnings:
            plan["loadWarnings"] = warnings
        return plan

    def all(self) -> list[dict[str, Any]]:
        if not self.dir.is_dir():
            return []
        out = []
        for path in sorted(self.dir.glob("*.json")):
            if path.name == self.SHARED_FILE:
                continue
            try:
                out.append(self._loaded(json.loads(path.read_text(encoding="utf-8"))))
            except json.JSONDecodeError:
                continue
        return out

    def get(self, name: str) -> dict[str, Any]:
        try:
            return self._loaded(json.loads(self._path(name).read_text(encoding="utf-8")))
        except FileNotFoundError as exc:
            raise FileNotFoundError(f"No filter plan named {name!r}.") from exc

    def save(self, plan: dict[str, Any]) -> dict[str, Any]:
        check_plan(plan)
        plan["updated"] = _now()
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self._path(plan["name"])
        temporary = path.with_name(f".{path.name}.tmp")
        # loadWarnings describe what _loaded dropped in memory; they are never part of the saved plan.
        stored = {key: value for key, value in plan.items() if key != "loadWarnings"}
        temporary.write_text(json.dumps(stored, indent=2), encoding="utf-8")
        os.replace(temporary, path)
        return plan

    def _shared_overrides(self) -> dict:
        path = self.dir / self.SHARED_FILE
        try:
            policy = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except json.JSONDecodeError as exc:
            raise FilterError(f"Invalid shared loot policy in {path.name}: {exc.msg}.") from exc
        except UnicodeDecodeError as exc:
            raise FilterError(f"Invalid shared loot policy in {path.name}: expected UTF-8.") from exc
        if not isinstance(policy, dict):
            raise FilterError("Saved shared settings must be an object.")
        return loot_policy.migrate_settings(policy)

    def shared_policy(self) -> dict:
        effective = loot_policy.merge_shared(loot_policy.default_shared_policy(), self._shared_overrides())
        loot_policy.validate_shared_policy(effective)
        return effective

    def save_shared_policy(self, policy: dict) -> dict:
        if not isinstance(policy, dict):
            raise FilterError("Shared settings patch must be an object.")
        defaults = loot_policy.default_shared_policy()
        overrides = self._patch_shared(self._shared_overrides(), policy)
        effective = loot_policy.merge_shared(defaults, overrides)
        loot_policy.validate_shared_policy(effective)
        return self.replace_shared_policy(effective)

    def replace_shared_policy(self, effective: dict) -> dict:
        """Save complete effective settings as a diff against the shipped defaults."""
        loot_policy.validate_shared_policy(effective)
        overrides = self._shared_difference(loot_policy.default_shared_policy(), effective)
        self.dir.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", dir=self.dir, encoding="utf-8", delete=False) as output:
            temporary = Path(output.name)
            try:
                output.write(json.dumps(overrides, indent=2) + "\n")
            except BaseException:
                output.close()
                temporary.unlink(missing_ok=True)
                raise
        try:
            os.replace(temporary, self.dir / self.SHARED_FILE)
        finally:
            temporary.unlink(missing_ok=True)
        return effective

    @staticmethod
    def _patch_shared(previous: dict, patch: dict) -> dict:
        values = dict(previous)
        for key, value in patch.items():
            if value is None:
                values.pop(key, None)
            elif isinstance(value, dict):
                prior = values.get(key)
                if key == "waystones" and any(setting is not None for setting in value.values()):
                    prior = {}
                values[key] = PlanStore._patch_shared(prior if isinstance(prior, dict) else {}, value)
                if not values[key]:
                    values.pop(key)
            else:
                values[key] = value
        return values

    @staticmethod
    def _shared_difference(defaults: dict, effective: dict) -> dict:
        changes = {}
        for key, value in effective.items():
            original = defaults.get(key)
            if original == value:
                continue
            if (key != "waystones" and isinstance(original, dict) and isinstance(value, dict)
                    and set(value) != {"value", "unit"}):
                if delta := PlanStore._shared_difference(original, value):
                    changes[key] = delta
            else:
                changes[key] = value
        return changes

    def copy_profile(self, source: str, name: str) -> dict:
        name = _check_name(name)
        plan = self.get(source)
        if "policy" not in plan:
            raise FilterError(f"{source!r} has no loot policy.")
        for existing in self.all():
            if name.lower() in (existing["name"].lower(), (existing.get("output") or existing["name"]).lower()):
                raise FilterError(f"{name!r} is already used as a plan or filter output name.")
        return self.save({**plan, "name": name, "output": name})

    def delete(self, name: str) -> dict[str, Any]:
        """Move the plan into .deleted next to the plans, so a mistaken deletion can be undone by hand.
        Hand-written rules exist nowhere else."""
        source = self._path(name)
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        backup = self.dir / ".deleted" / f"{source.stem}.{stamp}.json"
        copy = 1
        while backup.exists():
            copy += 1
            backup = backup.with_name(f"{source.stem}.{stamp}.{copy}.json")
        backup.parent.mkdir(parents=True, exist_ok=True)
        try:
            source.rename(backup)
        except FileNotFoundError:
            # The message must not carry file paths, because the desk shows errors in the browser.
            raise FilterError(f"No plan named {name!r}.") from None
        return {"deleted": name, "backup": str(backup)}


RULE_ACTIONS = ("show", "hide", "minimal")


def check_plan(plan: dict[str, Any]) -> None:
    _check_name(plan.get("name", ""))
    _check_name(plan.get("output") or plan["name"])
    if plan.get("base") and str(plan["base"]).lower().removesuffix(".filter") == (plan.get("output") or plan["name"]).lower():
        raise FilterError("A plan cannot use its own output file as its base filter.")
    if "policy" in plan:
        loot_policy.validate_policy(plan["policy"])
    names = set()
    for rule in plan.get("rules", []):
        name = rule.get("name")
        if "policy" in plan and (rule.get("generated") or str(name).startswith("policy-")):
            raise FilterError("Generated policy rules belong in the compiled filter. Edit the policy instead.")
        if not name:
            raise FilterError("Every rule needs a name.")
        if name in names:
            raise FilterError(f"Two rules are named {name!r}.")
        names.add(name)
        if rule.get("action", "show") not in RULE_ACTIONS:
            raise FilterError(f"Rule {name!r}: action must be one of {', '.join(RULE_ACTIONS)}.")
        style = rule.get("style")
        if isinstance(style, str) and style not in STYLE_PRESETS:
            raise FilterError(f"Rule {name!r}: unknown style {style!r}; presets are {', '.join(STYLE_PRESETS)}.")
        for key in rule.get("match", {}):
            if key == "AreaLevel":
                raise FilterError(f"Rule {name!r}: use from/to for area levels, not a match on AreaLevel.")
            if key not in CONDITIONS:
                raise FilterError(f"Rule {name!r}: {key!r} is not a filter condition.")
        style = rule.get("style")
        if isinstance(style, dict):
            for key in style:
                if key not in ACTIONS:
                    raise FilterError(f"Rule {name!r}: {key!r} is not a filter action.")
        price = rule.get("price")
        if price is not None:
            if not isinstance(price, dict) or (price.get("min") is None and price.get("max") is None):
                raise FilterError(f"Rule {name!r}: price needs min and/or max, e.g. {{\"min\": 5, \"unit\": \"exalted\"}}.")
            if price.get("unit", "exalted") not in economy.UNITS:
                raise FilterError(f"Rule {name!r}: price unit must be one of {', '.join(economy.UNITS)}.")
            if "BaseType" in (rule.get("match") or {}):
                raise FilterError(f"Rule {name!r}: a price rule chooses its own BaseType; remove BaseType from match.")


class Milestones:
    """Turns milestone names into area levels.

    A milestone is an area level (a number), 'act:N' (the first zone of act N), 'maps' (the first
    waystone), 'waystone:N' (tier N), 'level:N' (a character level, treated as area level N; the
    game cannot filter on character level), a zone name or id such as 'G2_1', or a name defined
    in the plan's milestones.
    """

    def __init__(self, ladder: AreaLadder, named: dict[str, Any] | None = None) -> None:
        self.ladder = ladder
        self.named = named or {}

    def level(self, value: Any, seen: tuple[str, ...] = ()) -> int | None:
        if value is None or value == "":
            return None
        if isinstance(value, bool):
            raise FilterError(f"Milestone {value!r} is not an area level.")
        if isinstance(value, (int, float)):
            return int(value)
        text = str(value).strip()
        lowered = text.lower()
        if lowered.isdigit():
            return int(lowered)
        if lowered in self.named and lowered not in seen:
            return self.level(self.named[lowered], seen + (lowered,))
        if text in self.named and text not in seen:
            return self.level(self.named[text], seen + (text,))
        kind, _, number = lowered.partition(":")
        if kind in ("act",) and number.strip().isdigit():
            act = int(number)
            for entry in self.ladder.acts():
                if entry["act"] == act:
                    return entry["areaLevels"][0]
            raise FilterError(f"There is no act {act} in the area data.")
        if lowered in ("maps", "endgame", "waystones"):
            return MAPS_AREA_LEVEL
        if kind in ("waystone", "tier") and number.strip().isdigit():
            return WAYSTONE_TIER_OFFSET + min(int(number), MAX_WAYSTONE_TIER)
        if kind in ("level", "clvl", "area") and number.strip().isdigit():
            return int(number)
        for area in self.ladder.campaign:
            if lowered == area.key.lower():
                return area.level
        for area in self.ladder.campaign:
            if lowered in area.name.lower():
                return area.level
        raise FilterError(
            f"Unknown milestone {value!r}: use a number, act:N, maps, waystone:N, level:N, a zone, "
            "or a name from the plan's milestones."
        )

    def where(self, level: int | None) -> str | None:
        return None if level is None else describe_level(self.ladder, level)


def describe_level(ladder: AreaLadder, level: int) -> str:
    where = ladder.where(level)
    if where["areaLevel"] == level:
        return where["label"]
    return f"area level {level} (first zone at or above it: {where['label']})"


def _match_line(keyword: str, spec: Any) -> Line:
    if isinstance(spec, dict):
        values = spec.get("values", [])
        return Line(keyword, spec.get("op") or spec.get("operator"), [str(v) for v in (values if isinstance(values, list) else [values])])
    if isinstance(spec, bool):
        return Line(keyword, None, ["True" if spec else "False"])
    if isinstance(spec, (int, float)):
        return Line(keyword, None, [str(spec)])
    if isinstance(spec, list):
        return Line(keyword, None, [str(value) for value in spec])
    line = Line.parse(f"{keyword} {spec}")
    line.raw = None
    return line


def _style_lines(style: Any) -> list[Line]:
    if style is None:
        style = {}
    if isinstance(style, str):
        style = STYLE_PRESETS[style]
    out = []
    for keyword, value in style.items():
        values = value if isinstance(value, list) else str(value).split()
        out.append(Line(keyword, None, [str(v) for v in values]))
    return out


ROUTE_SIGNAL_ACTIONS = ("PlayAlertSound", "PlayAlertSoundPositional", "CustomAlertSound",
                        "CustomAlertSoundOptional", "PlayEffect", "MinimapIcon")


def route_signals_for_top_only(block: Block) -> Block:
    """A base filter block whose alert sound, beam and minimap icon stay only for apex drops.

    The generated rules give these route signals only to wanted and top drops, so a sound or an
    icon always means a drop worth changing the route for. A base filter such as NeverSink's
    marks its apex drops with the largest minimap icon (size 0) or sound 6; its blocks keep
    their signals only then, and lose them otherwise. Colours and font sizes are kept. The
    base filter is shared between builds, so a changed block is a copy.
    """
    style = block.style()
    if not set(style) & set(ROUTE_SIGNAL_ACTIONS):
        return block
    if style.get("MinimapIcon", [""])[0] == "0" or style.get("PlayAlertSound", [""])[0] == "6":
        return block
    quieted = copy.deepcopy(block)
    for keyword in ROUTE_SIGNAL_ACTIONS:
        quieted.remove(keyword)
    return quieted


def rule_block(rule: dict[str, Any], start: int | None, end: int | None) -> Block:
    action = rule.get("action", "show")
    # Path of Exile 2 refuses Minimal blocks (they exist only in PoE 1 Ruthless), so a minimal
    # rule is written as Show; its quiet style keeps it barely shown.
    block = Block({"show": "Show", "hide": "Hide", "minimal": "Show"}[action], comment=f"poe2-agent rule: {rule['name']}")
    if start is not None:
        block.lines.append(Line("AreaLevel", ">=", [str(start)]))
    if end is not None:
        block.lines.append(Line("AreaLevel", "<=", [str(end - 1)]))
    for keyword, spec in (rule.get("match") or {}).items():
        block.lines.append(_match_line(keyword, spec))
    # A minimal rule is written as Show, so without its own style it takes the quiet preset.
    default_style = {"hide": "none", "minimal": "quiet"}.get(action)
    block.lines.extend(_style_lines(rule.get("style", default_style)))
    if rule.get("continue"):
        block.lines.append(Line("Continue"))
    return block


def plan_rules(plan: dict, milestones: Milestones, shared: dict | None = None, *, game=None, catalogue=None) -> list[dict]:
    """Keep protected quest drops first, then custom rules and other generated rules."""
    rules = list(plan.get("rules", []))
    if "policy" in plan:
        effective = loot_policy.effective_policy(
            plan["policy"], PlanStore().shared_policy() if shared is None else shared
        )
        generated = loot_policy.rules_for(effective, milestones.level, catalogue, game)
        def protected(rule: dict) -> bool:
            return rule["name"] == "policy-campaign-uncut-gems" or rule["name"].startswith("policy-quest")

        rules = ([rule for rule in generated if protected(rule)] + rules +
                 [rule for rule in generated if not protected(rule)])
        level_one = [area for area in milestones.ladder.campaign if area.level == 1]
        if ("campaign" in effective and len(level_one) == 1 and level_one[0].key == "G1_1"
                and "Riverbank" in level_one[0].name):
            # Keep regular Show blocks and defer rules that reduce visibility to Clearfell or later.
            opening_rules = []
            for rule in rules:
                if rule.get("action", "show") != "show" and (milestones.level(rule.get("from")) or 1) < 2:
                    end = milestones.level(rule.get("to"))
                    if end is not None and end <= 2:
                        continue
                    rule = {**rule, "from": 2}
                opening_rules.append(rule)
            gear = loot_policy.exact(sorted(loot_policy.GEAR_CLASSES))
            rules = [*opening_rules, *(
                loot_policy.make_rule(f"riverbank-{rarity.lower()}", {"Class": gear, "Rarity": rarity}, 1, 2,
                                      style={"SetTextColor": loot_policy_styles.RARITY_COLOURS[rarity]})
                for rarity in RARITIES
            ), loot_policy.make_rule("riverbank", {}, 1, 2, style={})]
    return rules


class PlanCompiler:
    def __init__(
        self,
        store: FilterStore,
        ladder: AreaLadder | None = None,
        price_source: Callable[[str | None], dict[str, Any]] | None = None,
        shared_policy: dict | None = None,
        history_source: Callable = economy_snapshots.recent_good_prices,
        unique_source: Callable | None = None,
        stash_price_source: Callable | None = None,
        refresh_match: Callable | None = None,
        *,
        track_prices: bool = False,
    ) -> None:
        self.store = store
        self._ladder = ladder
        self._shared_policy = shared_policy
        self.history_source = history_source
        self.unique_source = unique_source
        self.stash_price_source = stash_price_source
        self.refresh_match = refresh_match
        self.dropped_names: set[str] = set()
        self.track_prices = track_prices
        self.price_check: Callable[[], bool] | None = None
        self._default_stash_prices = price_source is None
        self.policy_prices: dict[str, dict] = {}
        self.unique_prices: dict[str, dict] = {}
        self.chance_prices: dict[str, dict] = {}
        self.policy_block_count = 0
        self._compiled_shared: dict | None = None
        self.price_source = price_source
        self._allow_refresh = False
        self._known_uniques: list[dict] | None = None
        self.price_notes: list[dict[str, Any]] = []
        self._price_cache: dict[str, dict[str, str]] = {}

    def reading_for(self, worth: dict, name: str | None = None, override=None) -> dict:
        if worth.get("unique_base"):
            prices = self.unique_prices
        elif "chance" in worth:
            prices = self.chance_prices
        else:
            prices = self.policy_prices
        if name is None:
            return prices
        reading = prices.get(name, {})
        if isinstance(override, dict):
            return {**reading, **override}
        if override is not None:
            return {**reading, "source": reading.get("source", "live"), "exalted": override}
        return reading

    def _priced(self, rule: dict[str, Any], snapshot: dict) -> dict[str, Any] | None:
        """A price rule turned into an ordinary rule on the base types in its price range, or None if none are."""
        price = rule["price"]
        unit = price.get("unit", "exalted")
        if rule.get("generated"):
            readings = self.reading_for(price)
            if self.refresh_match is not None:
                chosen = self.refresh_match(rule, readings)
            else:
                chosen = [item for name, item in readings.items() if loot_policy.price_matches(price, item, name)]
            chosen.sort(key=lambda item: (-item.get("divine", 0), item["name"]))
        else:
            chosen = economy.select(snapshot, price.get("min"), price.get("max"), unit, price.get("categories"))
        if only_bases := price.get("only_bases"):
            allowed = {name.lower() for name in only_bases}
            chosen = [item for item in chosen if item["name"].lower() in allowed]
        known = self.store.game.base_names
        # Exchange bases can be pruned by class. Unique prices use their separate catalogue.
        if rule.get("generated") and not price.get("unique_base") and (gate := rule_block(rule, None, None).get("Class")):
            allowed = {info["name"] for info in self.store.game.bases
                       if condition_holds(gate, FilterItem(info["itemClass"], info["name"]))}
            chosen = [item for item in chosen if item["name"] in allowed or item["name"] not in known]
        names = [item["name"] for item in chosen if not known or item["name"] in known]
        dropped = [item["name"] for item in chosen if known and item["name"] not in known]
        self.price_notes.append(
            {
                "rule": rule["name"],
                "league": snapshot["league"],
                "pricesFetched": snapshot["fetched"],
                "range": price.get("chance") or price.get("fixed") or f"{price.get('min', 0)} to {price.get('max', 'any')} {unit}",
                "items": len(names),
                "top": [f"{item['name']} ({item[unit]:g} {unit})" for item in chosen if item["name"] in names and unit in item][:10],
                "notAnItemBase": dropped[:20],
            }
        )
        if not names:
            return None
        priced = dict(rule)
        priced["match"] = {**(rule.get("match") or {}), "BaseType": {"op": "==", "values": names}}
        return priced

    def _snapshot(self, league: str | None, *, policy: bool) -> dict:
        if self.price_source is not None:
            return self.price_source(league)
        types = [*economy.FILTER_TYPES, "LineageSupportGems"] if policy else None
        snapshot = economy.prices(league, types=types, cache_only=not self._allow_refresh)
        if "cacheStatus" in snapshot:
            self._price_cache.setdefault("exchange", {}).update(snapshot["cacheStatus"])
        return snapshot

    def _read_prices(self, plan, base, shared, generated, custom):
        league = plan.get("league")
        policy_snapshot = self._snapshot(league, policy=True) if generated else None
        if policy_snapshot is not None:
            confidence = loot_policy.effective_policy(plan["policy"], shared)["confidence"]
            self.policy_prices = self._policy_prices(policy_snapshot, base, confidence)
            self._prepare_uniques(policy_snapshot, base, shared, plan)
        custom_snapshot = self._snapshot(league, policy=False) if custom else None
        if custom_snapshot is not None:
            # Hand-written price rules read raw quotes, so shards are capped here as well.
            custom_snapshot = {**custom_snapshot, "items": self._cap_shards(custom_snapshot["items"])}
        return policy_snapshot, custom_snapshot

    def _price_digest(self, snapshots):
        # Fetch timestamps are report metadata. The filter uses values and classifications.
        inputs = ([(snapshot["league"], list(snapshot["items"].items()), snapshot.get("rates"))
                   for snapshot in snapshots if snapshot is not None],
                  self.policy_prices, self.unique_prices, self.chance_prices)
        return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).digest()

    def _price_check(self, plan, base, shared, generated, custom, snapshots):
        digest = self._price_digest(snapshots)
        store = self.store

        def matches():
            compiler = PlanCompiler(store)
            current = compiler._read_prices(plan, base, shared, generated, custom)
            return compiler._price_digest(current) == digest

        return matches

    def price_cache_report(self) -> dict:
        if not self._price_cache:
            return {}
        warnings = []
        for feed, statuses in sorted(self._price_cache.items()):
            for state in ("missing", "stale"):
                affected = sorted(category for category, status in statuses.items() if status == state)
                if affected:
                    warnings.append(f"{feed.capitalize()} price cache is {state} for {', '.join(affected)}.")
        return {"priceCache": self._price_cache, "warnings": warnings}

    def _cap_shards(self, readings: dict[str, dict]) -> dict[str, dict]:
        """Price readings by item name, with each currency shard capped at its share of its orb.

        A full stack of shards becomes one orb, so a shard is never worth more than its share of
        that orb. Thin quotes have priced Regal Shard and Chance Shard at 100 exalted or more.
        Each unit the shard quotes is capped by the orb's share in that unit; a unit the orb lacks
        is scaled by the strongest cap. For policy readings, a cap built from two live quotes stays
        live, so floors that need live prices still apply. Otherwise the source becomes "capped",
        which a scheduled refresh judges by price instead of keeping the tier the inflated quote
        won. Raw snapshot items have no source and keep none.
        """
        out = dict(readings)
        for name, (orb, size) in self.store.game.shard_orbs.items():
            shard, whole = out.get(name), out.get(orb)
            if not shard or not whole:
                continue
            share = {unit: whole[unit] / size for unit in economy.UNITS if whole.get(unit) is not None}
            quoted = [unit for unit in economy.UNITS if shard.get(unit) is not None]
            ratios = [share[unit] / shard[unit] for unit in quoted if unit in share and shard[unit] > 0]
            factor = min(ratios, default=1)
            if factor >= 1:
                continue
            capped = {**shard, **{unit: min(shard[unit], share[unit]) if unit in share else shard[unit] * factor
                                  for unit in quoted}, "cappedBy": orb}
            if "source" in shard:
                capped.update(source="live" if shard["source"] == whole.get("source") == "live" else "capped",
                              quotedSource=shard["source"])
            out[name] = capped
        return out

    def _policy_prices(self, snapshot: dict, base: Filter, confidence: dict) -> dict[str, dict]:
        observed = {item["name"]: item for item in snapshot["items"].values()}
        min_volume = confidence["min_volume"]
        statuses = snapshot.get("cacheStatus", {})
        current = {}
        for name, item in observed.items():
            if name != "Divine Orb" and economy.traded_count(item) < min_volume:
                continue
            status = statuses.get(item.get("category"))
            if self.refresh_match is not None:
                if self.refresh_match.fresh(snapshot["league"], item.get("category"), status):
                    current[name] = {**item, "source": "live"}
            else:
                # A quote from an expired cache still sets a display level, but only a live quote
                # may hide a drop under a price floor.
                current[name] = {**item, "source": "live" if status in (None, "fresh") else "stale"}
        history = self.history_source(snapshot["league"], confidence["history_hours"], min_volume)
        chaos_rate = snapshot.get("rates", {}).get("chaos per divine")
        for name, item in history.items():
            if name not in current:
                reading = {**item, "name": name, "source": "last-good"}
                if chaos_rate is not None:
                    reading["chaos"] = item["divine"] * chaos_rate
                current[name] = reading
        # Thin exchange markets can promote a valuable item but cannot hide it.
        for name, item in observed.items():
            if name not in current and item.get("divine", 0) > 0:
                current[name] = {**item, "source": "thin"}
        current = self._cap_shards(current)
        bases = {item["name"]: item for item in self.store.game.bases}
        managed = set(observed) | {name for name, item in bases.items() if item["itemClass"] == loot_policy.CURRENCY}
        for name in sorted(managed - current.keys()):
            info = bases.get(name)
            level = "quiet"
            if info and base.blocks:
                item = FilterItem(info["itemClass"], name, item_level=info["dropLevel"], **base_fields(info))
                level = loot_policy_styles.fixed_tier(evaluate(base, item))
                if level not in ("quiet", "on_the_way"):
                    level = "on_the_way"
            current[name] = {"name": name, "source": "fixed", "level": level}
        return current

    def _catalogue(self) -> list[dict]:
        if self._known_uniques is not None:
            return self._known_uniques
        if self.unique_source is not None:
            self._known_uniques = self.unique_source()
            return self._known_uniques
        cache = paths.home() / "loot-unique-catalogue.json"
        if self._allow_refresh:
            try:
                data = loot_policy._unique_catalogue()
            except Exception:
                # A local PoB installation is optional. A cached catalogue
                # can still resolve a requested Unique.
                pass
            else:
                cache.parent.mkdir(parents=True, exist_ok=True)
                with NamedTemporaryFile(mode="w", encoding="utf-8", dir=cache.parent, delete=False) as output:
                    temporary = Path(output.name)
                    json.dump(data, output)
                try:
                    os.replace(temporary, cache)
                finally:
                    temporary.unlink(missing_ok=True)
                self._known_uniques = data
                return data
        try:
            self._known_uniques = json.loads(cache.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self._known_uniques = []
        return self._known_uniques

    def _prepare_uniques(self, snapshot: dict, base: Filter, shared: dict, plan: dict) -> None:
        effective = loot_policy.effective_policy(plan["policy"], shared)
        league, rates = snapshot["league"], snapshot.get("rates", {})
        if self.stash_price_source is not None:
            observed = self.stash_price_source(league, rates)
        elif self._default_stash_prices:
            cache_status = None if self._allow_refresh else self._price_cache.setdefault("stash", {})
            observed = economy.stash_unique_prices(league, rates, cache_only=not self._allow_refresh,
                                                   cache_status=cache_status)
        else:
            observed = {}
        if self._allow_refresh:
            economy_snapshots.record_stash_prices(league, observed, rates.get("exalted per divine"))
        confidence = effective["confidence"]
        previous = self.history_source(
            league, confidence["history_hours"], confidence["min_listings"], stash=True,
        ) if self._default_stash_prices or self.stash_price_source else {}
        known = self._catalogue() if self._default_stash_prices or self.unique_source is not None else []
        sources = {row["name"]: row for row in known}
        for name, row in {**previous, **observed}.items():
            sources.setdefault(name, {"name": name, "base": row["base"], "source": "unverified"})
        groups: dict[str, list[dict]] = {}
        for name, desc in sources.items():
            base_name = desc.get("base")
            if not base_name:
                continue
            item = observed.get(name, {})
            if (item.get("listingCount") is not None and item["listingCount"] >= confidence["min_listings"]
                    and item.get("divine") is not None):
                row = {**item, "source": "live"}
            elif name in previous:
                row = {**previous[name], "source": "last-good"}
                if (chaos := rates.get("chaos per divine")) is not None:
                    row["chaos"] = row["divine"] * chaos
            else:
                info = self.store.game.base(base_name)
                level = "on_the_way"
                if info and base.blocks:
                    level = loot_policy_styles.fixed_tier(evaluate(base, FilterItem(info["itemClass"], base_name, "Unique")))
                row = {"source": "fixed", "level": level}
            groups.setdefault(base_name, []).append({
                "name": name, **{key: value for key, value in row.items() if key in {"source", "level", *economy.UNITS}},
                "chanceable": not bool(desc.get("source")),
                "dropLevel": desc.get("dropLevel") or 0,
            })
        self.unique_prices = {}
        known_bases = {row["base"] for row in known if row.get("base")}
        for base_name, options in groups.items():
            values = {unit: min(option[unit] for option in options)
                      for unit in economy.UNITS if base_name in known_bases and all(unit in option for option in options)}
            self.unique_prices[base_name] = {"name": base_name, **values, "uniques": sorted(options, key=lambda item: item["name"])}
        for entry in self.unique_prices.values():
            entry["source"] = "live" if all(row["source"] == "live" for row in entry["uniques"]) else "fallback"
        self.chance_prices = self._chance_bases(effective["chance_bases"], groups)

    def _chance_bases(self, config: dict, groups: dict) -> dict:
        if not config:
            return {}
        chosen = {}
        curated = {name.casefold(): entry for name, entry in loot_policy.chance_includes(config).items()}
        for base_name in sorted(set(groups) | {entry["base"] for entry in curated.values()}):
            base = self.store.game.base(base_name)
            if base is None or base["name"] in chosen:
                continue
            # Settings may spell a base in another case. The filter uses the game's name.
            base_name = base["name"]
            eligible = [item for item in groups.get(base_name, []) if item["chanceable"]]
            if base_name.casefold() in curated:
                name = curated[base_name.casefold()]["unique"]
                candidate = next((item for item in eligible if item["name"] == name), {"name": name})
                tier = "detour"
            else:
                for floor, tier in (("detour_at", "detour"), ("on_the_way_at", "on_the_way")):
                    if floor not in config:
                        continue
                    worth = config[floor]
                    was_selected = self.refresh_match and base_name in self.refresh_match.previous.get("policy-chance-" + tier, {})
                    candidates = [item for item in eligible if (
                        self.refresh_match.above(item, worth["unit"], worth["value"], was_selected)
                        if self.refresh_match else loot_policy.price_matches(
                            {"min": worth["value"], "unit": worth["unit"]}, item, base_name)
                    )]
                    if candidates:
                        candidate = max(candidates, key=lambda item: item.get("divine", 0))
                        break
                else:
                    continue
            chosen[base_name] = {"name": base_name, "chance": tier, "unique": candidate["name"],
                                 **({key: candidate[key] for key in (*economy.UNITS, "source") if key in candidate}
                                    if self.refresh_match else {}),
                                 "minItemLevel": max(base["dropLevel"], candidate.get("dropLevel", 0))}
        return chosen

    @cached_property
    def ladder(self) -> AreaLadder:
        return self._ladder or AreaLadder.from_pob()

    def shared_policy(self) -> dict:
        return PlanStore().shared_policy() if self._shared_policy is None else self._shared_policy

    def ranges(self, plan: dict[str, Any], *, shared: dict | None = None) -> list[dict[str, Any]]:
        milestones = Milestones(self.ladder, plan.get("milestones"))
        out = []
        if "policy" in plan and shared is None:
            shared = self.shared_policy()
        for rule in plan_rules(plan, milestones, shared, game=self.store.game, catalogue=self._catalogue):
            if rule.get("disabled"):
                continue
            start, end = milestones.level(rule.get("from")), milestones.level(rule.get("to"))
            if start is not None and end is not None and end <= start:
                raise FilterError(f"Rule {rule['name']!r} ends (area level {end}) before it starts ({start}).")
            out.append(
                {
                    "rule": rule,
                    "from": start,
                    "to": end,
                    "fromWhere": milestones.where(start),
                    "toWhere": milestones.where(end),
                }
            )
        return out

    def build(self, plan: dict[str, Any], *, write: bool = False,
              bases: dict[str, tuple[Filter, str]] | None = None) -> tuple[Filter, list[dict[str, Any]], dict[str, Any]]:
        self._allow_refresh = write
        self._known_uniques = None
        self.dropped_names = set()
        try:
            return self._build(plan, {} if bases is None else bases)
        finally:
            self._allow_refresh = False

    def _build(self, plan: dict[str, Any], bases: dict[str, tuple[Filter, str]]) -> tuple[Filter, list[dict[str, Any]], dict[str, Any]]:
        check_plan(plan)
        self._compiled_shared = self.shared_policy() if "policy" in plan else None
        ranges = self.ranges(plan, shared=self._compiled_shared)
        base_info: dict[str, Any] = {}
        header = [
            f"# Generated by poe2-agent from the filter plan '{plan['name']}' on {_now()[:10]}.",
            "# Edit the plan and compile again: changes made to this file by hand are lost.",
        ]
        if "policy" in plan and (version := paths.active_version()):
            header.append(DATA_VERSION_HEADER + version["id"])
        base_name = plan.get("base")
        if base_name:
            if base_name not in bases:
                base_path, kind = self.store.resolve(base_name)
                base_text = base_path.read_text(encoding="utf-8", errors="replace")
                if kind == "online":
                    base_text = re.sub(r"\A(#Online Item Filter\n)?(#\w+:[^\n]*\n)+", "", base_text)
                bases[base_name] = Filter.parse(base_text), kind
            base, kind = bases[base_name]
            info = base.header_info()
            base_info = {"base": plan["base"], "kind": kind, "version": info.get("version") or info.get("filterVersion")}
            header.append(f"# Base filter: {plan['base']}" + (f" (version {base_info['version']})" if base_info["version"] else ""))
        else:
            base = Filter()
            header.append("# No base filter: items that match no rule are shown.")
        blocks = []
        self.price_notes = []
        self._price_cache = {}
        self.policy_prices = {}
        self.unique_prices = {}
        self.chance_prices = {}
        self.price_check = None
        priced_rules = [entry["rule"] for entry in ranges if entry["rule"].get("price")]
        generated = any(rule.get("generated") for rule in priced_rules)
        custom = any(not rule.get("generated") for rule in priced_rules)
        shared = self._compiled_shared or {}
        snapshots = self._read_prices(plan, base, shared, generated, custom)
        if self.track_prices and priced_rules:
            self.price_check = self._price_check(plan, base, shared, generated, custom, snapshots)
        policy_snapshot, custom_snapshot = snapshots
        base_classes = {base["name"]: base["itemClass"] for base in self.store.game.bases} if generated else {}
        for entry in ranges:
            if entry["rule"].get("price"):
                priced = self._priced(entry["rule"], policy_snapshot if entry["rule"].get("generated") else custom_snapshot)
                if priced is None:
                    continue
                entry = {**entry, "rule": priced}
            rule = entry["rule"]
            expanded = self._by_type(rule, base_classes)
            if "chance" in rule.get("price", {}):
                by_level: dict[int, list[str]] = {}
                for name in rule["match"]["BaseType"]["values"]:
                    previous = self.refresh_match.chance_levels.get(name) if self.refresh_match else None
                    level = previous if previous is not None else self.chance_prices[name]["minItemLevel"]
                    by_level.setdefault(level, []).append(name)
                expanded = [
                    {**rule, "match": {**rule["match"], "BaseType": loot_policy.exact(names), "ItemLevel": f">= {level}"}}
                    for level, names in sorted(by_level.items())
                ]
            for materialized in expanded:
                block = self._known_names_only(rule_block(materialized, entry["from"], entry["to"]))
                if block is None:
                    continue
                span = f"area level {entry['from'] or 1} to {entry['to'] - 1 if entry['to'] else 'end'}"
                note = rule.get("note")
                block.leading = ["", f"# Rule {rule['name']}: {span}" + (f". {note}" if note else "")]
                blocks.append(block)
        if blocks:
            blocks[0].leading = header + ["", "# ===== poe2-agent plan rules (checked before the base filter) ====="] + blocks[0].leading[1:]
        self._validation_base = base
        base_blocks, trailer = base.blocks, base.trailer
        if "policy" in plan:
            base_blocks = [route_signals_for_top_only(block) for block in base_blocks]
        if base_blocks:
            first = base_blocks[0]
            base_blocks = [dataclasses.replace(first, leading=["", "# ===== base filter ====="] + first.leading),
                           *base_blocks[1:]]
        elif not blocks:
            trailer = header + trailer
        self.policy_block_count = len(blocks)
        compiled = Filter(blocks=blocks + base_blocks, trailer=trailer)
        return compiled, ranges, base_info

    def _by_type(self, rule: dict[str, Any], base_classes: dict[str, str]) -> list[dict[str, Any]]:
        """Split a priced currency rule by the palette type of each base it selected.

        A worth rule selects Omens, Sagas, splinters, emotions and runes alike. Each type keeps
        the rule's display level but takes its own colours, so the type shows at a glance.
        """
        names = (rule.get("match") or {}).get("BaseType")
        if (not rule.get("generated") or not rule.get("price") or rule.get("category") != "currency"
                or rule.get("action") == "hide" or not isinstance(names, dict)):
            return [rule]
        groups: dict[str, list[str]] = {}
        for name in names["values"]:
            reading = self.policy_prices.get(name, {})
            category = loot_policy_styles.item_category(base_classes.get(name), name, reading.get("category"))
            groups.setdefault(category, []).append(name)
        if list(groups) == ["currency"]:
            return [rule]
        # loot_policy.rule_style gives the policy simulation the same per-type style.
        return [{**rule, "category": category, "match": {**rule["match"], "BaseType": loot_policy.exact(selected)},
                 "style": loot_policy_styles.filter_style(category, rule["tier"], rule.get("rarity", "Normal"))}
                for category, selected in sorted(groups.items())]

    def _known_names_only(self, block: Block) -> Block | None:
        """Drop exact BaseType and Class values the game data does not know.

        The game refuses to load a filter that names an item base or class that does not exist,
        for example "Lesser Exalted Orb" or "Sanctum Relics", so a plan rule must not write one.
        A block left with an empty list would match everything, so it is dropped instead.
        Base filter blocks are left alone. Without a full game export nothing is checked.
        """
        if not self.store.game.complete:
            return block
        known = {"BaseType": {name.lower() for name in self.store.game.any_base_names},
                 "Class": {name.lower() for name in self.store.game.class_names}}
        lines = []
        for line in block.lines:
            names = known.get(line.keyword)
            if names and line.op == "==":
                kept = [value for value in line.values if value.lower() in names]
                self.dropped_names.update(value for value in line.values if value.lower() not in names)
                if not kept:
                    return None
                line = dataclasses.replace(line, values=kept)
            lines.append(line)
        return dataclasses.replace(block, lines=lines)

    def compile(self, plan: dict[str, Any], write: bool = True) -> dict[str, Any]:
        return self.compile_built(plan, self.build(plan, write=write), write=write)

    def compile_built(self, plan: dict[str, Any], built: tuple, *, write: bool = False,
                      mapping_coverage: bool = True, text: str | None = None) -> dict[str, Any]:
        """Check and report on a build while its price and policy sources are available."""
        compiled, ranges, base_info = built
        output = plan.get("output") or plan["name"]
        text = compiled.render() if text is None else text
        parsed = Filter.parse(text)
        # Unknown keywords count as errors unless the base filter already had them.
        problems = write_check(self._validation_base, parsed, self.store.problems(parsed))
        report: dict[str, Any] = {
            "plan": plan["name"],
            "output": output,
            "blocks": len(parsed.blocks),
            **base_info,
            "rules": [
                {
                    "name": entry["rule"]["name"],
                    **({"generated": True, "tier": entry["rule"]["tier"], "kind": entry["rule"]["kind"]} if entry["rule"].get("generated") else {}),
                    **({"wanted": entry["rule"]["wanted"]} if "wanted" in entry["rule"] else {}),
                    "action": entry["rule"].get("action", "show"),
                    "from": entry["fromWhere"] or "start",
                    "until": entry["toWhere"] or "end",
                    "areaLevels": [entry["from"] or 1, (entry["to"] - 1) if entry["to"] else None],
                }
                for entry in ranges
            ],
            "errors": problems[:50],
            "warnings": [*plan.get("loadWarnings", []),
                         *self.safety_warnings(compiled, ranges, mapping_coverage=mapping_coverage)],
        }
        if self.dropped_names:
            report["warnings"].append("Left out names the game data does not know: " +
                                      ", ".join(sorted(self.dropped_names)) + ".")
        if cache := self.price_cache_report():
            report["priceCache"] = cache["priceCache"]
            report["warnings"].extend(cache["warnings"])
        if "policy" in plan:
            from .loot_policy_bases import computed_bases

            effective = loot_policy.effective_policy(plan["policy"], self._compiled_shared or {})
            report["generatedRuleCount"] = sum(bool(entry["rule"].get("generated")) for entry in ranges)
            report["styleLadder"] = loot_policy_styles.style_ladder()
            report["wantedEntries"] = self._resolved_entries(
                effective["wanted"], (rule["wanted"] for entry in ranges
                                      if "wanted" in (rule := entry["rule"])), "resolved", report["warnings"], "wanted"
            )
            report["wantedMods"] = self._resolved_entries(
                effective["jewellery"]["wanted_mods"],
                (mod for entry in ranges for mod in entry["rule"].get("resolved_mods", [])),
                "name", report["warnings"], "wanted_mods",
            )
            if config := effective["crafting_bases"]:
                computed = computed_bases(self.store.game, config.get("armour_implicits", []), config.get("add", []))
                excluded = set(config.get("remove", []))
                report["craftingBases"] = {
                    item_class: [base for base in bases if base["name"] not in excluded]
                    for item_class, bases in computed.items()
                }
                report["craftingBaseAdded"] = sorted(set(config.get("add", [])) - excluded)
            if self.unique_prices:
                report["uniqueBases"] = {
                    base_name: self._unique_report(effective, entry)
                    for base_name, entry in sorted(self.unique_prices.items())
                }
        if self.chance_prices:
            report["chanceBases"] = self.chance_prices
        if self.policy_prices:
            report["priceSources"] = {
                name: {key: value for key, value in item.items() if key in {"source", "level", "cappedBy", *economy.UNITS}}
                for name, item in sorted(self.policy_prices.items())
            }
        if self.price_notes:
            report["prices"] = self.price_notes
            report["pricesNote"] = "Prices are a snapshot from compile time; compile again to refresh them."
        if problems:
            raise FilterError(f"The compiled filter has {len(problems)} error(s), first: {problems[0]}")
        if write:
            report["written"] = self.store.write(output, text, f"compile plan {plan['name']}", block_count=len(parsed.blocks))
            report["inGame"] = (
                f"Select '{output}' under Options > Game > Item Filter once; after each compile, reload it there."
            )
        return report

    @staticmethod
    def _resolved_entries(entries, matches, field, warnings, section):
        resolved: dict[int, set[str]] = {}
        for match in matches:
            values = match[field]
            resolved.setdefault(match["entry"], set()).update(values if isinstance(values, list) else [values])
        report = []
        for index, row in enumerate(entries, 1):
            names = sorted(resolved.get(index, ()))
            if not names and not (section == "wanted_mods" and row in loot_policy.default_shared_policy()["jewellery"]["wanted_mods"]):
                warnings.append(f"{section}[{index - 1}] resolved to no filter matches.")
            report.append({**row, "resolved": names})
        return report

    def _unique_report(self, effective: dict, item: dict) -> dict:
        info = self.store.game.base(item["name"])
        relic = bool(info and info["itemClass"] in loot_policy.RELIC_CLASSES)
        reading = self.reading_for({"unique_base": True}, item["name"])

        def assess(floor):
            tier = loot_policy.unique_tier(reading, floor)
            maybe = [unique["name"] for unique in reading["uniques"]
                     if loot_policy.unique_tier(unique, floor) != "on_the_way"]
            return {"tier": tier, **({"mayBe": maybe} if maybe and tier == "on_the_way" else {})}

        windows = loot_policy.unique_floor_windows(effective, relic)
        return {**reading, **assess(windows[0][2]), **({"areaBands": [
            {"from": start, "to": end, **assess(floor)} for start, end, floor in windows
        ]} if len(windows) > 1 else {})}

    def stage_levels(self, ranges: list[dict[str, Any]], extra: Iterable[int] = ()) -> list[int]:
        levels = {1, *extra}
        for entry in ranges:
            for level in (entry["from"], entry["to"]):
                if level is not None:
                    levels.add(level)
        if not ranges:
            levels.add(MAPS_AREA_LEVEL)
        return sorted(levels)

    def sample_items(self, area_level: int, classes: Iterable[str], extra: Iterable[Any] = ()) -> list[FilterItem]:
        game = self.store.game
        out = [FilterItem("Stackable Currency", "Gold", stack_size=50, item_level=area_level, label="Gold (50)")]
        for name in (
            "Scroll of Wisdom",
            "Orb of Transmutation",
            "Orb of Augmentation",
            "Regal Orb",
            "Exalted Orb",
            "Chaos Orb",
            "Divine Orb",
        ):
            base = game.base(name)
            if base and base["dropLevel"] <= area_level:
                out.append(FilterItem(base["itemClass"], name, item_level=area_level, drop_level=base["dropLevel"]))
        gem = game.base("Uncut Skill Gem")
        if gem:
            out.append(FilterItem(gem["itemClass"], "Uncut Skill Gem", item_level=area_level, label="Uncut Skill Gem"))
        for item_class in classes:
            for base in game.best_bases_by_defence(item_class, area_level):
                mix = defence_mix(base)
                kind = f"{item_class} [{mix}]" if mix else item_class
                for rarity in RARITIES:
                    out.append(
                        FilterItem(
                            item_class,
                            base["name"],
                            rarity=rarity,
                            item_level=area_level,
                            label=f"{rarity} {kind} ({base['name']})",
                            **base_fields(base),
                        )
                    )
        for spec in extra:
            out.append(make_item(spec, area_level, game))
        return out

    @staticmethod
    def _classes(plan: dict[str, Any]) -> list[str]:
        classes: list[str] = []
        for rule in plan.get("rules", []):
            spec = (rule.get("match") or {}).get("Class")
            values = spec if isinstance(spec, list) else (spec.get("values", []) if isinstance(spec, dict) else [])
            for value in values:
                if value not in classes and value not in ("Stackable Currency", "Quest Items"):
                    classes.append(value)
        return classes or ["Body Armours", "Boots"]

    def timeline(
        self,
        plan: dict[str, Any],
        classes: list[str] | None = None,
        items: list[Any] | None = None,
        levels: list[int] | None = None,
    ) -> dict[str, Any]:
        """What the compiled filter shows and hides at each stage of the plan."""
        compiled, ranges, _ = self.build(plan)
        stages = []
        previous: dict[str, bool] = {}
        for level in levels or self.stage_levels(ranges):
            shown, hidden, changes = [], [], []
            for item in self.sample_items(level, classes or self._classes(plan), items or []):
                result = evaluate(compiled, item)
                (shown if result["shown"] else hidden).append(item.name)
                key = re.sub(r" \(.*\)$", "", item.name)
                if key in previous and previous[key] != result["shown"]:
                    changes.append(f"{'now shown' if result['shown'] else 'now hidden'}: {key}")
                previous[key] = result["shown"]
            stages.append(
                {
                    "areaLevel": level,
                    "where": describe_level(self.ladder, level),
                    "changes": changes,
                    "shown": shown,
                    "hidden": hidden,
                }
            )
        return {"plan": plan["name"], "note": TIMELINE_NOTE, "stages": stages, **self.price_cache_report()}

    def safety_warnings(self, compiled: Filter, ranges: list[dict[str, Any]], *, mapping_coverage=True) -> list[str]:
        warnings = []
        if mapping_coverage and any(entry["rule"].get("generated") for entry in ranges):
            unmatched = sum(evaluate(compiled, FilterItem(info["itemClass"], info["name"], rarity=rarity,
                            area_level=area, item_level=area, **base_fields(info)))["block"] is None
                            for area in (65, 70, 75, 80) for info in self.store.game.bases
                            if info["dropLevel"] <= area for rarity in ("Normal", "Magic", "Rare"))
            if unmatched:
                warnings.append(f"{unmatched} mapping samples are unmatched. Target: 0. Choose a base filter or add rules.")
        probes = [
            FilterItem("Stackable Currency", "Gold", stack_size=50, label="Gold"),
            FilterItem("Stackable Currency", "Orb of Augmentation", label="Orb of Augmentation"),
            FilterItem("Stackable Currency", "Divine Orb", label="Divine Orb"),
        ]
        uncut = self.store.game.base("Uncut Skill Gem")
        if uncut:
            probes.append(FilterItem(uncut["itemClass"], "Uncut Skill Gem", label="Uncut Skill Gem"))
        floors = {entry["rule"]["name"]: entry["rule"] for entry in ranges
                  if entry["rule"].get("generated") and entry["rule"].get("action") == "hide"
                  and entry["rule"].get("price", {}).get("live_only")}
        for entry in ranges:
            if entry["rule"].get("action", "show") != "hide":
                continue
            level = entry["from"] or 1
            for probe in probes + [FilterItem("Rings", "Iron Ring", rarity="Unique", label="a unique")]:
                probe.area_level = probe.item_level = level
                result = evaluate(compiled, probe)
                hider = floors.get((result.get("comment") or "").removeprefix("poe2-agent rule: "))
                # Hiding cheap currency under a price floor is what currency.below_floor asks for.
                if hider and probe.base_type == "Orb of Augmentation":
                    continue
                if not result["shown"]:
                    warnings.append(
                        f"Rule {entry['rule']['name']!r} hides {probe.name} at area level {level}; add a show rule above it if that is not intended."
                    )
        return warnings


TIMELINE_NOTE = (
    "Sample drops are checked against the compiled filter at the first area level of each stage. "
    "Area level is the zone's level, not the character's; going back to an earlier zone uses that "
    "zone's level. Conditions the evaluator does not know are treated as not matching."
)


def campaign_rush_plan(
    name: str,
    base: str | None = None,
    output: str | None = None,
    classes: list[str] | None = None,
    gear_windows: list[list[Any]] | None = None,
    rush_until: Any = "maps",
) -> dict[str, Any]:
    """A starting plan for a fast first campaign run.

    Until rush_until, the filter shows only gold, currency, uniques, uncut gems and quest items,
    and hides everything else. During each gear window it also shows magic and rare items of
    the build's item classes, so there is a short stop to gear up at the start of each act.
    After rush_until the base filter decides alone.
    """
    classes = classes or ["Wands", "Foci", "Body Armours", "Boots"]
    windows = gear_windows if gear_windows is not None else [[1, 4], ["act:2", 19], ["act:3", 36], ["act:4", 49]]
    rules: list[dict[str, Any]] = [
        {"name": "gold", "action": "show", "to": "rush_end", "match": {"BaseType": {"op": "==", "values": ["Gold"]}}, "style": "minor"},
        {"name": "currency", "action": "show", "to": "rush_end", "match": {"Class": ["Stackable Currency"]}, "style": "currency"},
        {"name": "uniques", "action": "show", "to": "rush_end", "match": {"Rarity": ["Unique"]}, "style": "unique"},
        {"name": "uncut-gems", "action": "show", "to": "rush_end", "match": {"BaseType": ["Uncut"]}, "style": "gem"},
        {"name": "quest-items", "action": "show", "to": "rush_end", "match": {"Class": ["Quest Items"]}},
    ]
    for number, (start, end) in enumerate(windows, start=1):
        rules.append(
            {
                "name": f"gear-window-{number}",
                "action": "show",
                "from": start,
                "to": end,
                "match": {"Class": list(classes), "Rarity": ["Magic", "Rare"]},
                "style": "highlight",
                "note": "magic and rare items of the build's classes",
            }
        )
    rules.append({"name": "rush-hide", "action": "hide", "to": "rush_end", "match": {}, "note": "everything not shown above"})
    return {
        "name": _check_name(name),
        "description": "Fast first campaign run: currency and essentials only, with short gearing windows.",
        "base": base,
        "output": _check_name(output or name),
        "milestones": {"rush_end": rush_until},
        "rules": rules,
    }


PLAN_PRESETS = ("campaign-rush", "empty", "storm-caster")


def new_plan(
    name: str,
    preset: str = "campaign-rush",
    base: str | None = None,
    output: str | None = None,
    classes: list[str] | None = None,
    gear_windows: list[list[Any]] | None = None,
    rush_until: Any = "maps",
) -> dict[str, Any]:
    if preset == "campaign-rush":
        return campaign_rush_plan(name, base, output, classes, gear_windows, rush_until)
    if preset in ("empty", "storm-caster"):
        plan = {"name": _check_name(name), "base": base, "output": _check_name(output or name), "milestones": {}, "rules": []}
        if preset == "storm-caster":
            plan["policy"] = loot_policy.storm_caster_policy(classes)
        return plan
    raise FilterError(f"Unknown plan preset {preset!r}; use one of {', '.join(PLAN_PRESETS)}.")


def build_item_classes(items: list[dict[str, Any]], game: GameItems) -> list[str]:
    """Item classes of the weapons and off-hand a build uses, from its equipped items."""
    classes: list[str] = []
    for item in items:
        if not str(item.get("slot", "")).startswith("Weapon"):
            continue
        base = game.base(item.get("base") or "")
        if base and base["itemClass"] not in classes:
            classes.append(base["itemClass"])
    return classes


def edit_plan(plan: dict[str, Any], operations: list[dict[str, Any]]) -> list[str]:
    """Change a plan in place.

    Operations: add_rule (rule, and position: 'top', 'end' or before/after a rule name),
    update_rule (name, fields), remove_rule (name), move_rule (name, position),
    set (field: base, output, description, league or policy; value), set_milestone (name, value; null removes).
    """
    rules = plan.setdefault("rules", [])
    applied = []

    def find(name: str) -> int:
        for index, rule in enumerate(rules):
            if rule.get("name") == name:
                return index
        raise FilterError(f"No rule named {name!r} in the plan.")

    def position(operation: dict[str, Any]) -> int:
        if "before" in operation:
            return find(operation["before"])
        if "after" in operation:
            return find(operation["after"]) + 1
        return 0 if operation.get("at") == "top" else len(rules)

    for operation in operations:
        kind = operation.get("op")
        if kind == "add_rule":
            rules.insert(position(operation), dict(operation["rule"]))
        elif kind == "update_rule":
            rule = rules[find(operation["name"])]
            for key, value in (operation.get("fields") or {}).items():
                if value is None:
                    rule.pop(key, None)
                else:
                    rule[key] = value
        elif kind == "remove_rule":
            rules.pop(find(operation["name"]))
        elif kind == "move_rule":
            rule = rules.pop(find(operation["name"]))
            rules.insert(position(operation), rule)
        elif kind == "set":
            field_name = operation.get("field")
            if field_name not in ("base", "output", "description", "league", "policy"):
                raise FilterError("set changes base, output, description, league or policy.")
            if field_name == "policy" and operation.get("value") is None:
                plan.pop("policy", None)
            else:
                plan[field_name] = operation.get("value")
        elif kind == "set_milestone":
            milestones = plan.setdefault("milestones", {})
            if operation.get("value") is None:
                milestones.pop(operation["name"], None)
            else:
                milestones[operation["name"]] = operation["value"]
        else:
            raise FilterError(f"Unknown plan operation {kind!r}.")
        applied.append(kind)
    check_plan(plan)
    return applied
