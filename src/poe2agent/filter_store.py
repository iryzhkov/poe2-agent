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
import errno
import hashlib
import json
import os
import re
import shutil
import threading
import time
from collections import OrderedDict
from uuid import uuid4
from contextlib import contextmanager
from functools import cached_property, lru_cache, wraps
from pathlib import Path
from tempfile import NamedTemporaryFile, mkdtemp
from typing import Any, Callable, Iterable

from . import item_changes, loot_policy, loot_policy_styles, paths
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
    block_matches,
    condition_holds,
    parse_blocks,
    validate,
    unknown_keywords,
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
        "MinimapIcon": "1 Brown UpsideDownHouse",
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

    @cached_property
    def changes(self) -> item_changes.ItemChanges | None:
        """A patch's announced item changes when this export is older than the patch, else None.
        While they apply, names, classes and bases are shown as the patch has them."""
        return item_changes.pending(self.dir) if self._data[0] else None

    @cached_property
    def filter_changes(self) -> item_changes.ItemChanges | None:
        """The item changes a filter's Class and BaseType lines are translated with: the pending
        changes, or after the export reaches the patch, the part an older filter still needs."""
        if self.changes or not self._data[0]:
            return self.changes
        shipped = item_changes.shipped()
        exported = item_changes.version_key(item_changes.game_version(self.dir))
        if exported is None or exported < (item_changes.version_key(shipped.version) or ()):
            return None
        names = {base["name"] for base in self._data[0].values() if base.get("name")}
        classes = {info["name"] for info in self._data[1].values() if info.get("name")}
        return shipped.for_old_filters(names, classes)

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
        names = {base["name"] for base in self._data[0].values() if base.get("name")}
        return self.changes.base_names(names) if self.changes else names

    @cached_property
    def class_names(self) -> set[str]:
        names = {info["name"] for info in self._data[1].values() if info.get("name")}
        return self.changes.class_names(names) if self.changes else names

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
        return self.changes.bases(out) if self.changes else out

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

    @cached_property
    def _bases_by_name(self) -> dict[str, dict[str, Any]]:
        index: dict[str, dict[str, Any]] = {}
        for base in self.bases:
            index.setdefault(base["name"].lower(), base)
        return index

    @cached_property
    def lower_any_base_names(self) -> frozenset[str]:
        return frozenset(name.lower() for name in self.any_base_names)

    @cached_property
    def lower_class_names(self) -> frozenset[str]:
        return frozenset(name.lower() for name in self.class_names)

    def base(self, name: str) -> dict[str, Any] | None:
        return self._bases_by_name.get(name.lower())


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


def _replace(path, data):
    _record_filter_write(path, hashlib.sha256(data).hexdigest())
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
            file.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def _file_hash(path):
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except FileNotFoundError:
        return None


_filter_thread_lock = threading.RLock()
_filter_lock_state = threading.local()


def _sync_directory(path: Path) -> None:
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY)
        try:
            try:
                os.fsync(fd)
            except OSError as exc:
                if exc.errno not in (errno.EINVAL, errno.ENOTSUP):
                    raise
        finally:
            os.close(fd)


def _record_filter_write(path: Path, digest: str | None) -> None:
    active = getattr(_filter_lock_state, "journal", None)
    if active is None:
        return
    journal, entries, folders = active
    name = str(path.absolute())
    if name not in entries:
        if str(path.parent.absolute()) not in folders or path.exists():
            return
        entries[name] = [None, None, []]
    expected = entries[name][2]
    if digest not in expected:
        expected.append(digest)
        _replace(journal / "files.json", json.dumps(entries).encode())
        _sync_directory(journal)


def _remove(path: Path, *, missing_ok: bool = False) -> None:
    _record_filter_write(path, None)
    path.unlink(missing_ok=missing_ok)


def _restore_filter_files(journal: Path) -> bool:
    entries = json.loads((journal / "files.json").read_text(encoding="utf-8"))
    if not isinstance(entries, dict):
        raise ValueError("unknown filter recovery format")
    conflicts = False
    for name, (saved, original, expected) in entries.items():
        path = Path(name)
        if original is None and not path.parent.is_dir():
            continue  # neither the file nor its folder was there before
        if path.is_symlink() or not path.parent.is_dir():
            conflicts = True
            continue
        current = _file_hash(path)
        if current == original:
            continue
        if current not in expected:
            conflicts = True
            continue
        if saved is None:
            path.unlink(missing_ok=True)
        else:
            copy = journal / saved
            data = copy.read_bytes()
            if hashlib.sha256(data).hexdigest() != original:
                raise ValueError("invalid filter recovery copy")
            _replace(path, data)
            os.utime(path, ns=(copy.stat().st_atime_ns, copy.stat().st_mtime_ns))
    return conflicts


def _discard_filter_journal(journal: Path) -> None:
    retired = journal.with_name(f".filter-finished-{uuid4().hex}")
    journal.rename(retired)
    _sync_directory(retired.parent)
    shutil.rmtree(retired, ignore_errors=True)


def _recover_filter_journal(journal: Path) -> None:
    try:
        if not _restore_filter_files(journal):
            _discard_filter_journal(journal)
            return
        reason = "a filter file or folder has changed"
    except (OSError, ValueError, TypeError) as exc:
        reason = f"the recovery journal could not be used ({type(exc).__name__})"
    kept = journal.with_name(f".filter-conflict-{uuid4().hex}")
    journal.rename(kept)
    print(f"filter recovery: {reason}. Kept the recovery copies in {kept.name}.", flush=True)


def _lock_windows(lock, msvcrt) -> None:
    deadline = time.monotonic() + 120
    while True:
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            return
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            if time.monotonic() >= deadline:
                raise FilterError("Another filter change is running.") from exc
            time.sleep(0.1)


@contextmanager
def _filter_write_lock():
    """Serialize filter and plan writes from the CLI, MCP and companion."""
    with _filter_thread_lock:
        if getattr(_filter_lock_state, "held", False):
            yield
            return
        home = paths.home()
        home.mkdir(parents=True, exist_ok=True)
        with (home / ".filter-write.lock").open("a+b") as lock:
            lock.seek(0)
            if os.name == "nt":
                import msvcrt

                _lock_windows(lock, msvcrt)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX)
            _filter_lock_state.held = True
            try:
                journal = home / ".filter-recovery"
                if journal.exists():
                    _recover_filter_journal(journal)
                yield
            finally:
                _filter_lock_state.held = False


def _serial_filter_write(method):
    @wraps(method)
    def locked(*args, **kwargs):
        with _filter_write_lock():
            return method(*args, **kwargs)

    return locked


def recover_filter_writes() -> None:
    try:
        if (paths.home() / ".filter-recovery").exists():
            with _filter_write_lock():
                pass
    except (OSError, FilterError) as exc:
        print(f"filter recovery: will retry later ({exc})", flush=True)


@contextmanager
def _recover_files(files, backup_dirs=()):
    """Undo an interrupted write on error or the next time a writer opens the store."""
    with _filter_write_lock():
        journal = paths.home() / ".filter-recovery"
        if journal.exists():  # a nested store write is already covered by its caller
            yield
            return
        if any(folder.is_symlink() for folder in backup_dirs):
            raise FilterError("A managed backup directory is a symbolic link.")
        directories = {str(folder.absolute()): sorted(path.name for path in folder.glob("*")) for folder in backup_dirs}
        tracked = set(files) | {folder / "index.json" for folder in backup_dirs}
        tracked.update(Path(folder) / name for folder, names in directories.items() for name in names)
        staging = Path(mkdtemp(prefix=".filter-stage-", dir=journal.parent))
        try:
            originals = {}
            for index, path in enumerate(sorted(tracked)):
                if path.is_symlink():
                    raise FilterError("A managed file is a symbolic link.")
                saved = None
                if path.is_file():
                    saved = str(index)
                    copy = staging / saved
                    shutil.copyfile(path, copy)
                    with copy.open("r+b") as file:
                        os.fsync(file.fileno())
                    shutil.copystat(path, copy)
                originals[str(path.absolute())] = [saved, _file_hash(staging / saved) if saved else None, []]
            _replace(staging / "files.json", json.dumps(originals).encode())
            _sync_directory(staging)
            staging.rename(journal)
            _sync_directory(journal.parent)
        finally:
            if staging.exists():
                shutil.rmtree(staging)
        _filter_lock_state.journal = journal, originals, directories
        try:
            yield
        except Exception:
            _filter_lock_state.journal = None
            _recover_filter_journal(journal)
            raise
        else:
            _discard_filter_journal(journal)
        finally:
            _filter_lock_state.journal = None


def _without_online_header(text: str) -> str:
    """The text without the lines that describe a website subscription, not the filter in it."""
    return re.sub(r"\A(#Online Item Filter\n)?(#\w+:[^\n]*\n)+", "", text)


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
        _replace(folder / "index.json", json.dumps(kept, indent=1).encode())
        for entry in older:
            _remove(folder / entry["file"], missing_ok=True)

    @_serial_filter_write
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
        _replace(folder / f"{stamp}.filter", path.read_bytes())
        history = self._history(name)
        history.append({"file": f"{stamp}.filter", "time": _now(), "reason": reason})
        self._save_history(name, history)

    @_serial_filter_write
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
        with _recover_files([path], [self._backup_dir(name)]):
            self._backup(name, f"before: {reason}")
            output = text if expected_hash is not None or os.linesep == "\n" else text.replace("\n", os.linesep)
            _replace(path, output.encode("utf-8"))
        return {"name": path.stem, "path": str(path),
                "blocks": len(Filter.parse(text).blocks) if block_count is None else block_count, "reason": reason}

    def history(self, name: str) -> list[dict[str, Any]]:
        return list(reversed(self._history(name)))

    @_serial_filter_write
    def undo(self, name: str) -> dict[str, Any]:
        """Put back the file as it was before the most recent change, and drop that backup."""
        history = self._history(name)
        if not history:
            raise FilterError(f"No earlier version of {name!r} is kept.")
        entry = history.pop()
        backup = self._backup_dir(name) / entry["file"]
        path = self._local(name)
        with _recover_files([path], [self._backup_dir(name)]):
            _replace(path, backup.read_bytes())
            _remove(backup, missing_ok=True)
            self._save_history(name, history)
        return {"name": path.stem, "restored": entry, "remainingUndo": len(history),
                "revertedPriceRefresh": entry.get("reason") == "before: price refresh"}

    @_serial_filter_write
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
            text = _without_online_header(text)
        version = info.get("version") or info.get("filterVersion")
        header = f"# Forked by poe2-agent from {label} on {_now()[:10]}" + (f" (version {version})" if version else "")
        result = self.write(target.stem, f"{header}\n{text}", f"fork from {label}")
        return {**result, "forkedFrom": label, "version": version}

    @_serial_filter_write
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

    @_serial_filter_write
    def delete(self, name: str, path: Path | None = None) -> dict[str, Any]:
        """Delete a local filter after backing it up. A caller that already resolved the file
        passes its path, so the backup and the deletion act on that exact entry."""
        if path is None:
            path, kind = self.resolve(name)
            if kind != "local":
                raise FilterError("Online filters are managed on the website; only local filters can be deleted.")
        if path.parent != self.dir or path.suffix.lower() != ".filter" or path.is_symlink() or not path.is_file():
            raise FilterError("Only a regular filter file in the filter folder can be deleted.")
        with _recover_files([path], [self._backup_dir(path.stem)]):
            self._backup(path.stem, "before: delete", path)
            _remove(path)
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

    @_serial_filter_write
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
\tMinimapIcon 1 Brown UpsideDownHouse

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
        # What loading the shared settings converted or dropped from an older version's file.
        self.migration_notes: list[str] = []

    def _path(self, name: str) -> Path:
        return self.dir / f"{_check_name(name)}.json"

    @staticmethod
    def _loaded(plan):
        """Migrate disabled profile mapping overrides in memory, preserving a visible receipt."""
        if isinstance(plan, dict) and isinstance(plan.get("policy"), dict):
            notes: list[str] = []
            loot_policy.migrate_settings(plan["policy"].get("overrides"), notes)
            if notes:
                plan["loadWarnings"] = [*plan.get("loadWarnings", []), *(f"Profile overrides: {note}" for note in notes)]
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

    @_serial_filter_write
    def edit(self, name: str, operations: list[dict[str, Any]], compiler: PlanCompiler) -> dict[str, Any]:
        plan = self.get(name)
        applied = edit_plan(plan, operations)
        compiler.ranges(plan)
        return {"applied": applied, "plan": self.save(plan)}

    def compile(self, name: str, compiler: PlanCompiler, write: bool = True) -> dict[str, Any]:
        """Compile the saved plan. A compile takes a minute, and everyone else who writes filters, the
        companion's page included, would wait for the lock, so it is held for the write alone: when the
        plan, the shared settings or the base changed meanwhile, the compile starts again."""
        for _attempt in range(3):
            before = self._compile_inputs(name, compiler)
            plan = self.get(name)
            built = compiler.build(plan, write=write)
            text = built[0].render()
            report = compiler.compile_built(plan, built, text=text)
            if not write:
                return report
            with _filter_write_lock():
                if self._compile_inputs(name, compiler) == before:
                    return {**report, **compiler.write_output(plan, text, report["blocks"])}
        raise FilterError(f"The plan {name!r}, its settings or its base filter kept changing while it was compiled. Compile it again.")

    def _compile_inputs(self, name: str, compiler: PlanCompiler) -> list[str | None]:
        base = self.get(name).get("base")
        return [_file_hash(path) for path in (self._path(name), self.dir / self.SHARED_FILE,
                                              *([compiler.store.resolve(base)[0]] if base else []))]

    @_serial_filter_write
    def save(self, plan: dict[str, Any]) -> dict[str, Any]:
        check_plan(plan)
        plan["updated"] = _now()
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self._path(plan["name"])
        # loadWarnings describe what _loaded dropped in memory; they are never part of the saved plan.
        stored = {key: value for key, value in plan.items() if key != "loadWarnings"}
        _replace(path, json.dumps(stored, indent=2).encode("utf-8"))
        return plan

    def _shared_overrides(self) -> dict:
        path = self.dir / self.SHARED_FILE
        try:
            policy = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.migration_notes = []
            return {}
        except json.JSONDecodeError as exc:
            raise FilterError(f"Invalid shared loot policy in {path.name}: {exc.msg}.") from exc
        except UnicodeDecodeError as exc:
            raise FilterError(f"Invalid shared loot policy in {path.name}: expected UTF-8.") from exc
        if not isinstance(policy, dict):
            raise FilterError("Saved shared settings must be an object.")
        self.migration_notes = []
        return loot_policy.migrate_settings(policy, self.migration_notes)

    def shared_policy(self) -> dict:
        effective = loot_policy.merge_shared(loot_policy.default_shared_policy(), self._shared_overrides())
        loot_policy.validate_shared_policy(effective)
        return effective

    @_serial_filter_write
    def save_shared_policy(self, policy: dict) -> dict:
        if not isinstance(policy, dict):
            raise FilterError("Shared settings patch must be an object.")
        defaults = loot_policy.default_shared_policy()
        overrides = self._patch_shared(self._shared_overrides(), policy)
        effective = loot_policy.merge_shared(defaults, overrides)
        loot_policy.validate_shared_policy(effective)
        return self.replace_shared_policy(effective)

    @_serial_filter_write
    def replace_shared_policy(self, effective: dict) -> dict:
        """Save complete effective settings as a diff against the shipped defaults.

        Settings saved by an older version may hold keys this version drops when it loads them,
        such as price floors. Before the first save that would drop them, the file is copied next
        to itself with a UTC stamp, so nothing is lost without a copy.
        """
        loot_policy.validate_shared_policy(effective)
        overrides = self._shared_difference(loot_policy.default_shared_policy(), effective)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._shared_overrides()
        if self.migration_notes:
            stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            source = self.dir / self.SHARED_FILE
            backup = self.dir / f"{self.SHARED_FILE}.{stamp}.bak"
            backup.write_bytes(source.read_bytes())
        _replace(self.dir / self.SHARED_FILE, (json.dumps(overrides, indent=2) + "\n").encode())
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

    @_serial_filter_write
    def copy_profile(self, source: str, name: str) -> dict:
        name = _check_name(name)
        plan = self.get(source)
        if "policy" not in plan:
            raise FilterError(f"{source!r} has no loot policy.")
        for existing in self.all():
            if name.lower() in (existing["name"].lower(), (existing.get("output") or existing["name"]).lower()):
                raise FilterError(f"{name!r} is already used as a plan or filter output name.")
        return self.save({**plan, "name": name, "output": name})

    @_serial_filter_write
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
            _record_filter_write(source, None)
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
        # A rule saved with a price by an older version still loads; compiling leaves it out.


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
    tag = NEVERSINK_TAG.search(block.comment or "")
    # NeverSink's blocks for unknown items are loud so they get noticed, not because of their worth.
    if not _is_apex(block) or (tag and tag.group(2) == UNKNOWN_TIER):
        return without_route_signals(block)
    # Quest items keep their own sound, as the generated quest rules do.
    return block if tag and "quest" in tag.group(1) else with_top_sound(block)


def with_top_sound(block: Block) -> Block:
    """A copy of an apex block that sounds like a top drop of the generated rules.

    NeverSink gives its apex blocks several sounds (1, 3 or 6), so the same alert would mean
    different things. The kept blocks get the one top sound; beams, icons and colours stay.
    """
    sound = loot_policy_styles.TOP_STYLE["PlayAlertSound"].split()
    if block.style().get("PlayAlertSound") == sound and not {"PlayAlertSoundPositional", "CustomAlertSound", "CustomAlertSoundOptional"} & set(block.style()):
        return block
    loud = copy.deepcopy(block)
    for keyword in ("PlayAlertSound", "PlayAlertSoundPositional", "CustomAlertSound", "CustomAlertSoundOptional"):
        loud.remove(keyword)
    loud.lines.append(Line("PlayAlertSound", None, sound))
    loud.touch()
    return loud


def _is_apex(block: Block) -> bool:
    """Whether a base filter block has the largest minimap icon or NeverSink's apex sound."""
    style = block.style()
    return style.get("MinimapIcon", [""])[0] == "0" or style.get("PlayAlertSound", [""])[0] == "6"


def without_route_signals(block: Block) -> Block:
    """A copy of the block without an alert sound, beam or minimap icon."""
    quieted = copy.deepcopy(block)
    for keyword in ROUTE_SIGNAL_ACTIONS:
        quieted.remove(keyword)
    return quieted


# NeverSink marks its tiered blocks with comments such as "$type->currency $tier->c !currency_c".
NEVERSINK_TAG = re.compile(r"\$type->(\S+)\s+\$tier->(\S+)")
UNKNOWN_TIER = "restex"


def _exact_names(block: Block, keyword: str) -> list[str] | None:
    line = block.get(keyword)
    return list(line.values) if line is not None and line.op in (None, "==") else None


def _block_rarity(block: Block) -> str:
    values = _exact_names(block, "Rarity")
    return values[0] if values and len(values) == 1 and values[0] in RARITIES else "Normal"


def _types_in_block(block: Block, target: str, game) -> list[tuple[str, list[str] | None]]:
    """Our type for a NeverSink block, or the block's base types grouped by our type."""
    if target != loot_policy_styles.CLASSIFY:
        return [(target, None)]
    names = _exact_names(block, "BaseType")
    if names is None:
        classes = _exact_names(block, "Class") or []
        return [(loot_policy_styles.item_category(classes[0] if len(classes) == 1 else None, ""), None)]
    groups: dict[str, list[str]] = {}
    for name in names:
        info = game.base(name) if game is not None else None
        groups.setdefault(loot_policy_styles.item_category(info["itemClass"] if info else None, name), []).append(name)
    return list(groups.items()) if len(groups) > 1 else [(next(iter(groups)), None)]


def _with_area(block: Block, start: int, end: int | None) -> Block:
    bounded = copy.deepcopy(block)
    bounded.lines[:0] = [Line("AreaLevel", ">=", [str(start)]),
                         *([Line("AreaLevel", "<=", [str(end - 1)])] if end is not None else [])]
    bounded.leading = []
    bounded.touch()
    return bounded


def _tier_spans(tiers: list[int]) -> list[tuple[int, int | None]]:
    """Area Level spans covering the given waystone tiers."""
    spans: list[tuple[int, int | None]] = []
    for tier in sorted(tiers):
        start = WAYSTONE_TIER_OFFSET + tier
        end = start + 1 if tier < MAX_WAYSTONE_TIER else None
        if spans and spans[-1][1] == start:
            spans[-1] = (spans[-1][0], end)
        else:
            spans.append((start, end))
    return spans


# NeverSink names a block's look after its style, such as "!currency_c", "!xeno_a" or "!apex_stier".
NEVERSINK_LOOK = re.compile(r"!\w+_([a-z])(?:tier)?(?:\s|$)")


class EarlyLeague:
    """Raises currency and crafting drops to the early_league minimums of loot_types.yaml.

    copies() is asked about each base filter block in order and returns Show blocks to put in
    front of it, with the block's own conditions, for the drops it would hide, show below their
    minimum or leave in NeverSink's own look. A drop that an earlier block decides for certain is
    not looked at again, so the base filter's order keeps deciding and a higher tier stays.

    The game refuses a filter that names an unknown item, so a name from loot_types.yaml is only
    written when the game data has it. Names a base filter block lists itself can be repeated.
    """

    def __init__(self, game, signals_from: str) -> None:
        self.signals_from = signals_from
        # Drops no block has decided yet, by class: name in lower case, name, type and minimum.
        self.open: dict[str, dict[str, tuple[str, str, str | None]]] = {}
        self.class_of: dict[str, str] = {}
        for info in game.bases if game is not None else ():
            item_class, name = info["itemClass"], info["name"]
            self.class_of.setdefault(name.casefold(), item_class)
            if item_class in loot_policy.EARLY_LEAGUE_CLASSES and not name.startswith("["):
                self.open.setdefault(item_class, {})[name.casefold()] = self._entry(item_class, name)

    @staticmethod
    def _entry(item_class: str, name: str) -> tuple[str, str, str | None]:
        return (name, loot_policy_styles.item_category(item_class, name),
                loot_policy_styles.early_league_minimum(item_class, name))

    def _learn(self, values: list[str]) -> None:
        """Take names the game data does not know from a block that lists them next to known items."""
        classes = [self.class_of[value.casefold()] for value in values if value.casefold() in self.class_of]
        if not classes or not set(classes) <= set(loot_policy.EARLY_LEAGUE_CLASSES):
            return
        item_class = max(sorted(set(classes)), key=classes.count)
        for value in values:
            key = value.casefold()
            if key not in self.class_of:
                self.class_of[key] = item_class
                self.open.setdefault(item_class, {})[key] = self._entry(item_class, value)

    def copies(self, block: Block, level: str | None, restyled: bool = False, hidden_in_a_band: bool = False) -> list[Block]:
        """Copies for a block that shows its drops at this level, or hides them (None).

        A block that restyle_base() does not restyle needs copies for all its drops, so that each
        gets our style and the signals of its level.
        """
        plain = FilterItem("", "")
        if block.continues or not all(condition_holds(line, plain) for line in block.lines if line.keyword == "Rarity"):
            return []
        class_lines, base_lines = ([line for line in block.lines if line.keyword == keyword]
                                   for keyword in ("Class", "BaseType"))
        exact = len(base_lines) == 1 and base_lines[0].op == "=="
        listed = {value.casefold() for value in base_lines[0].values} if exact else set()
        if exact:
            self._learn(base_lines[0].values)
        caught: dict[str, list[str]] = {}
        for item_class, names in self.open.items():
            if all(condition_holds(line, FilterItem(item_class, "")) for line in class_lines):
                found = list(listed & names.keys()) if exact else [
                    key for key, (name, _, _) in names.items()
                    if all(condition_holds(line, FilterItem("", name)) for line in base_lines)]
                if found:
                    caught[item_class] = sorted(found)
        rank = loot_policy_styles.LEVEL_NAMES.index
        groups: dict[tuple[str, str], dict[str, list[str]]] = {}
        for item_class, keys in caught.items():
            for name, category, minimum in (self.open[item_class][key] for key in keys):
                if minimum is not None:
                    raised = max(minimum, level or minimum, key=rank)
                    groups.setdefault((category, raised), {}).setdefault(item_class, []).append(name)
        needed = {group for group in groups if group[1] != level or not restyled or hidden_in_a_band}
        # A pattern or class block also catches new items the game data does not know. The largest
        # group of a class is written as that class instead of as names, so it covers them too.
        whole: dict[tuple[str, str], list[str]] = {}
        # Drops without a minimum that a class copy would catch: the block itself decides them first.
        excepted: set[str] = set()
        # An exception the game data does not know cannot be named, so no class copy may catch it.
        unnamed = any(all(condition_holds(line, FilterItem("", name)) for line in base_lines)
                      for name in loot_policy_styles.EARLY_LEAGUE["except"] if name.casefold() not in self.class_of)
        if not exact and needed:
            needed = set(groups)
            for item_class, keys in caught.items():
                unraised = {self.open[item_class][key][0] for key in keys if self.open[item_class][key][2] is None}
                own = [group for group in groups if item_class in groups[group]]
                if not own or unnamed or (unraised and restyled):
                    continue
                largest = max(own, key=lambda group: len(groups[group][item_class]))
                whole.setdefault(largest, []).append(item_class)
                del groups[largest][item_class]
                excepted |= unraised
        if not [line for line in block.conditions if line.keyword not in ("Class", "BaseType", "Rarity")]:
            for item_class, keys in caught.items():
                for key in keys:
                    del self.open[item_class][key]
        named = [(group, "BaseType", sorted({name for names in groups[group].values() for name in names}))
                 for group in groups if group in needed]
        return [*([route_signals_for_top_only(_limited(block, "BaseType", sorted(excepted)))] if excepted else []),
                *(_restyled(_limited(block, keyword, values), *group, None, self.signals_from, "Show")
                  for group, keyword, values in (
                      *named, *((group, "Class", sorted(classes)) for group, classes in whole.items())) if values)]


def _limited(block: Block, keyword: str, values: list[str]) -> Block:
    """A copy of a block for exactly these item classes or base types."""
    part = copy.deepcopy(block)
    part.lines = [Line(keyword, "==", values), *(line for line in part.lines if line.keyword != keyword)]
    part.leading = []
    part.touch()
    return part


def _look_level(block: Block) -> str | None:
    """The level of a Show block loot_types.yaml does not map, from the name of NeverSink's look."""
    if block.visibility != "Show":
        return None
    look = NEVERSINK_LOOK.search(block.comment or "")
    if look and (level := loot_policy_styles.NEVERSINK["tiers"].get(look.group(1))):
        return level
    # NeverSink's blocks for unknown items are loud so they get noticed, not because of their worth.
    tag = NEVERSINK_TAG.search(block.comment or "")
    return "top" if _is_apex(block) and not (tag and tag.group(2) == UNKNOWN_TIER) else None


def restyle_base(blocks: list[Block], game, effective: dict) -> tuple[list[Block], dict[str, Any]]:
    """The base filter with NeverSink's tiered blocks restyled in our palette, and a report.

    A Show block whose $type and $tier tags loot_types.yaml maps takes filter_style(type, level),
    split into one block per type when its base types belong to several types; its conditions
    and its place in the filter stay. In each waystone band that hides drops below a level, a
    Hide copy bounded by Area Level goes in front of a block below that level, except for the
    types the mapping settings always show and the currency always_show entries. NeverSink's Hide
    blocks stay hidden, but the always-shown types get a Show copy in front in maps. Uniques get
    one in the campaign as well, and in front of every Hide block that could catch them, because
    a Unique was never hidden by the base filter. Continue blocks lose their route signals,
    which would otherwise carry over to a drop below signals_from. Blocks without tags, and tiers
    or types the file does not map, keep NeverSink's look apart from route signals below the apex
    (see route_signals_for_top_only); the report lists the unmapped ones and NeverSink's unknown
    items (tier restex). With early_league on, currency and crafting drops get raised copies in
    front of every block (see EarlyLeague). The base filter is shared, so changed blocks are copies.
    """
    styles = loot_policy_styles
    signals_from = effective.get("signals_from", styles.DEFAULT_SIGNALS_FROM)
    mapping = effective.get("mapping") or {}
    hide_at = {tier: loot_policy.mapping_settings_at(mapping, tier).get("hide_below", loot_policy.NO_EXTRA_HIDING)
               for tier in range(1, MAX_WAYSTONE_TIER + 1)} if mapping else {}
    always = {loot_policy.MAPPING_ALWAYS_SHOW[key][1]: spans
              for key, spans in loot_policy.always_show_windows(mapping).items() if key != "quest"}
    always_tiers = {category: {tier for tier in range(1, MAX_WAYSTONE_TIER + 1)
                               if any(start <= WAYSTONE_TIER_OFFSET + tier and (end is None or WAYSTONE_TIER_OFFSET + tier < end)
                                      for start, end in spans)}
                    for category, spans in always.items()}
    # Area Level spans where the base filter cannot hide a Unique: the campaign, and maps unless
    # the mapping switch is off.
    unique_spans: list[tuple[int, int | None]] = [(1, MAPS_AREA_LEVEL)]
    for start, end in always.get("unique", []) if mapping else [(MAPS_AREA_LEVEL, None)]:
        if unique_spans[-1][1] == start:
            unique_spans[-1] = (unique_spans[-1][0], end)
        else:
            unique_spans.append((start, end))
    exempt = {tier: loot_policy.hide_exempt(mapping, tier) for tier in hide_at}
    early = EarlyLeague(game, signals_from) if effective.get("early_league") else None
    unmapped: set[str] = set()
    restyled = 0
    out: list[Block] = []
    for block in blocks:
        if block.continues and set(block.style()) & set(ROUTE_SIGNAL_ACTIONS):
            block = without_route_signals(block)
        tag = NEVERSINK_TAG.search(block.comment or "")
        spec = styles.NEVERSINK["types"].get(tag.group(1)) if tag else None
        if early is not None:
            mapped = styles.neversink_level(*tag.groups()) if tag and spec and block.visibility == "Show" else None
            out.extend(early.copies(block, mapped or _look_level(block), mapped is not None, mapped is not None and any(
                styles.LEVEL_NAMES.index(mapped) < styles.LEVEL_NAMES.index(hide) for hide in hide_at.values())))
        if _hides_uniques(block) and (spec is None or spec["type"] == "unique"):
            level = styles.neversink_level(*tag.groups()) if tag and spec else None
            unique = copy.deepcopy(block)
            unique.lines = [Line("Rarity", None, ["Unique"]), *(line for line in unique.lines if line.keyword != "Rarity")]
            shown = _restyled(unique, "unique", max(level or "on_the_way", "on_the_way", key=styles.LEVEL_NAMES.index),
                              None, signals_from, "Show")
            shown.leading = []
            out.extend([shown] if unique_spans == [(1, None)] else
                       [_with_area(shown, start, end) for start, end in unique_spans])
        if tag is None or spec is None:
            if tag is not None and not styles.neversink_kept(tag.group(1)):
                unmapped.add(f"{tag.group(1)} {tag.group(2)}")
            out.append(route_signals_for_top_only(block))
            continue
        neversink_type, tier = tag.groups()
        level = styles.neversink_level(neversink_type, tier)
        if block.visibility == "Hide":
            # NeverSink hides these; the always-shown types stay at least on the way in maps.
            for category, names in _types_in_block(block, spec["type"], game):
                for start, end in always.get(category, []) if category != "unique" else ():
                    shown = _restyled(block, category, max(level or "on_the_way", "on_the_way", key=styles.LEVEL_NAMES.index),
                                      names, signals_from, "Show")
                    out.append(_with_area(shown, start, end))
            out.append(block)
            continue
        if level is None or block.continues:
            if tier != UNKNOWN_TIER:
                unmapped.add(f"{neversink_type} {tier}")
            out.append(route_signals_for_top_only(block))
            continue
        restyled += 1
        for category, names in _types_in_block(block, spec["type"], game):
            shown = _restyled(block, category, level, names, signals_from, "Show")
            hidden_tiers = [t for t, hide in hide_at.items()
                            if styles.LEVEL_NAMES.index(level) < styles.LEVEL_NAMES.index(hide)
                            and t not in always_tiers.get(category, ())]
            bands: dict[tuple, list[int]] = {}
            for hidden_tier in hidden_tiers:
                bands.setdefault((hide_at[hidden_tier], exempt[hidden_tier]), []).append(hidden_tier)
            for (hide_level, keep), tiers in bands.items():
                kept, hideable = _split_exempt(block, names, keep, game)
                copies = [_restyled(part, category, level, None, signals_from, "Show") for part in kept]
                if hideable is not None:
                    hide = _restyled(hideable, category, "hidden", None, signals_from, "Hide")
                    hide.comment = f"{block.comment} poe2-agent: hidden below {hide_level} in this band"
                    copies.append(hide)
                    out.extend(_with_area(part, start, end) for part in copies for start, end in _tier_spans(tiers))
            out.append(shown)
    if early is not None:
        # Drops that no base filter block decides.
        out.extend(early.copies(Block("Show"), None))
    report = {"restyledBlocks": restyled, "unmapped": sorted(unmapped), "unknownItems": _unknown_items(blocks, game)}
    return out, report


def _split_exempt(block: Block, names: list[str] | None, exempt: loot_policy.HideExempt,
                  game) -> tuple[list[Block], Block | None]:
    """Copies of a block for the drops a band must keep, and one for the drops it hides, if any.

    Exempt names leave an exact BaseType list. A block that matches by name pattern or class also
    catches exempt drops it does not name, so those come back as copies to show in front. The
    game refuses a filter that names an unknown item, so a shipped name is only written when the
    game data has it. A name from the user's own settings is written as typed.
    """
    bases, classes = ({value.casefold() for value in values} for values in (exempt.bases, exempt.classes))
    block = copy.deepcopy(block)
    base = block.get("BaseType")
    if names is not None:
        base.values = list(names)
    if base is not None and base.op == "==":
        base.values = [name for name in base.values if name.casefold() not in bases
                       and ((game.base(name) if game is not None else None) or {}).get("itemClass", "").casefold() not in classes]
        return [], block if base.values else None

    def matches(keyword: str, item: FilterItem) -> bool:
        return all(condition_holds(line, item) for line in block.lines if line.keyword == keyword)

    known = [(info["itemClass"], info["name"]) for info in game.bases] if game is not None else []
    caught = [(item_class, name) for item_class, name in known
              if matches("Class", item := FilterItem(item_class, name)) and matches("BaseType", item)]
    if known:
        kept_classes = {item_class for item_class, _ in caught if item_class.casefold() in classes}
        kept_names = {name for item_class, name in caught if name.casefold() in bases and item_class not in kept_classes}
        typed = exempt.typed_bases or exempt.typed_classes
        if not typed and caught and all(item_class in kept_classes or name in kept_names for item_class, name in caught):
            return [], None
        kept_classes |= {name for name in exempt.typed_classes if matches("Class", FilterItem(name, ""))}
        kept_names |= {name for name in exempt.typed_bases
                       if game.base(name) is None and matches("BaseType", FilterItem("", name))}
    else:
        kept_classes = {name for name in exempt.classes if matches("Class", FilterItem(name, ""))}
        kept_names = {name for name in exempt.bases if matches("BaseType", FilterItem("", name))}
    kept = []
    for keyword, values in (("Class", kept_classes), ("BaseType", kept_names)):
        if values:
            part = copy.deepcopy(block)
            part.lines = [Line(keyword, "==", sorted(values)), *(line for line in part.lines if line.keyword != keyword)]
            kept.append(part)
    return kept, block


def _hides_uniques(block: Block) -> bool:
    """Whether a Hide block's rarity conditions let a Unique through, so it could hide one."""
    unique = FilterItem("", "", rarity="Unique")
    return block.visibility == "Hide" and not block.continues and all(
        condition_holds(line, unique) for line in block.lines if line.keyword == "Rarity")


# The last few answers of _unknown_items, keyed by the identity of the parsed base filter's block
# list and of the game data. Parsed base filters are cached and never changed in place (see
# _parsed_base), so the same list means the same blocks. The entry keeps both objects alive, so
# their ids cannot be reused while the entry exists.
_UNKNOWN_ITEMS: "OrderedDict[tuple[int, int], tuple[list[Block], Any, list[str]]]" = OrderedDict()
_UNKNOWN_ITEMS_LIMIT = 4
_UNKNOWN_ITEMS_LOCK = threading.Lock()


def _unknown_items(blocks: list[Block], game) -> list[str]:
    """Game items that land in NeverSink's blocks for items it does not know (tier restex).

    Those blocks list patterns such as "Essence", so the items come from evaluating the base
    filter. Placeholder entries of the game data are left out. The answer depends only on the
    base filter and the game data, not on the policy, so it is computed once per parsed base.
    """
    key = (id(blocks), id(game))
    with _UNKNOWN_ITEMS_LOCK:
        entry = _UNKNOWN_ITEMS.get(key)
        if entry is not None and entry[0] is blocks and entry[1] is game:
            _UNKNOWN_ITEMS.move_to_end(key)
            return list(entry[2])
    found = _find_unknown_items(blocks, game)
    with _UNKNOWN_ITEMS_LOCK:
        _UNKNOWN_ITEMS[key] = (blocks, game, found)
        while len(_UNKNOWN_ITEMS) > _UNKNOWN_ITEMS_LIMIT:
            _UNKNOWN_ITEMS.popitem(last=False)
    return list(found)


def _find_unknown_items(blocks: list[Block], game) -> list[str]:
    catch_all = [block for block in blocks if (tag := NEVERSINK_TAG.search(block.comment or ""))
                 and tag.group(2) == UNKNOWN_TIER and tag.group(1) in loot_policy_styles.NEVERSINK["types"]]
    if not catch_all or game is None:
        return []
    base, found = Filter(blocks=blocks), set()
    for info in game.bases:
        if info["name"].startswith("[") or info["itemClass"] in loot_policy.GEAR_CLASSES:
            continue
        item = FilterItem(info["itemClass"], info["name"], item_level=80, area_level=80, **base_fields(info))
        if any(block_matches(block, item)[0] for block in catch_all):
            tag = NEVERSINK_TAG.search(evaluate(base, item)["comment"] or "")
            if tag and tag.group(2) == UNKNOWN_TIER:
                found.add(info["name"])
    return sorted(found)


def _restyled(block: Block, category: str, level: str, names: list[str] | None, signals_from: str,
              visibility: str) -> Block:
    """A copy of a base block with our style for the type and level, limited to some base types."""
    copied = copy.deepcopy(block)
    copied.visibility = visibility
    copied.lines = [line for line in copied.lines if not line.is_action]
    if names is not None:
        base = copied.get("BaseType")
        base.values = list(names)
    if visibility == "Show":
        copied.lines.extend(_style_lines(loot_policy_styles.filter_style(category, level, _block_rarity(block), signals_from)))
    copied.comment = f"{block.comment or ''} poe2-agent: {category} {level}".strip() if visibility == "Show" else block.comment
    copied.touch()
    return copied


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


def exotic_bases(base: Filter) -> dict[str, list[str]]:
    """The gear bases a NeverSink filter is worth stopping for, by the level loot_types.yaml gives their tier."""
    found: dict[str, list[str]] = {}
    for block in base.blocks:
        tag = NEVERSINK_TAG.search(block.comment or "")
        level = loot_policy_styles.NEVERSINK["bases"].get(tag.group(1), {}).get(tag.group(2)) if tag else None
        # Only whole bases: a block that asks for more than the rarity stays where it is.
        if level and block.visibility == "Show" and {line.keyword for line in block.conditions} <= {"BaseType", "Rarity"}:
            if names := _exact_names(block, "BaseType"):
                found.setdefault(level, []).extend(names)
    return found


def socketable_levels(base: Filter) -> dict[str, str]:
    """The level loot_types.yaml gives each Rune, Soul Core and Talisman's tier in a NeverSink filter.

    Show and Hide blocks alike count, because NeverSink hides its lowest tier. The first block
    that names a base decides, as in the game. Blocks with other conditions, such as the
    campaign's Area Level limited levelling tiers, are skipped, as are tiers loot_types.yaml
    does not map.
    """
    found: dict[str, str] = {}
    for block in base.blocks:
        tag = NEVERSINK_TAG.search(block.comment or "")
        if tag is None:
            continue
        spec = loot_policy_styles.NEVERSINK["types"].get(tag.group(1))
        if not spec or spec["type"] != "socketables" or block.continues:
            continue
        if not {line.keyword for line in block.conditions} <= {"Class", "BaseType"}:
            continue
        level = loot_policy_styles.neversink_level(*tag.groups())
        names = _exact_names(block, "BaseType")
        if level is None or not names:
            continue
        for name in names:
            found.setdefault(name, level)
    return found


def plan_rules(plan: dict, milestones: Milestones, shared: dict | None = None, *, game=None, catalogue=None,
               exotic: dict[str, list[str]] | None = None, socketables: dict[str, str] | None = None) -> list[dict]:
    """Keep protected quest drops first, then custom rules and other generated rules."""
    rules = list(plan.get("rules", []))
    if "policy" in plan:
        effective = loot_policy.effective_policy(
            plan["policy"], PlanStore().shared_policy() if shared is None else shared
        )
        generated = loot_policy.rules_for(effective, milestones.level, catalogue, game, exotic, socketables)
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


# Parsed base filters by path, file revision and kind. Parsing a NeverSink filter takes a few
# hundred milliseconds and every preview builds the filter twice (before and after), so the
# parsed base is kept while its file is unchanged. Compiling treats the base as read-only:
# restyle_base and the plan rules copy any block they change.
_PARSED_BASES: "OrderedDict[tuple[str, Any, str], Filter]" = OrderedDict()
_PARSED_BASES_LIMIT = 4
_PARSED_BASES_LOCK = threading.Lock()


def _parsed_base(path: Path, kind: str) -> Filter:
    key = (str(path), paths.file_revision(path), kind)
    with _PARSED_BASES_LOCK:
        cached = _PARSED_BASES.get(key)
        if cached is not None:
            _PARSED_BASES.move_to_end(key)
            return cached
    text = path.read_text(encoding="utf-8", errors="replace")
    if kind == "online":
        text = _without_online_header(text)
    parsed = Filter.parse(text)
    # A file that changed while it was read gets a new revision, so it is not cached under the old one.
    if key[1] is not None and paths.file_revision(path) == key[1]:
        with _PARSED_BASES_LOCK:
            _PARSED_BASES[key] = parsed
            while len(_PARSED_BASES) > _PARSED_BASES_LIMIT:
                _PARSED_BASES.popitem(last=False)
    return parsed


WAYSTONE_BASE = re.compile(r"Waystone \(Tier (\d+)\)")


def map_level_warnings(game, ladder: AreaLadder) -> list[str]:
    """Signs in the data that maps no longer start at MAPS_AREA_LEVEL.

    Every campaign and mapping window of the loot policy is cut at MAPS_AREA_LEVEL, and Waystone
    Tier N is taken to be Area Level WAYSTONE_TIER_OFFSET + N. The game data gives each Waystone
    base the Area Level it drops from, which is that Area Level from Tier 2 on (Tier 1 also drops
    late in the campaign), and the area data gives the highest campaign zone. If either disagrees,
    a new game version has moved the first map, and the constants need a change.
    """
    warnings = []
    offsets = sorted({base["dropLevel"] - int(found.group(1)) for base in (game.bases if game is not None else ())
                      if (found := WAYSTONE_BASE.fullmatch(base["name"])) and int(found.group(1)) > 1})
    if offsets and offsets != [WAYSTONE_TIER_OFFSET]:
        warnings.append(f"The game data puts Waystone Tier N at Area Level {' or '.join(map(str, offsets))} + N, but the "
                        f"filter assumes {WAYSTONE_TIER_OFFSET} + N: its map rules start at the wrong Area Level.")
    if ladder.campaign_max >= MAPS_AREA_LEVEL:
        warnings.append(f"The campaign reaches Area Level {ladder.campaign_max}, but the filter starts its map rules at "
                        f"{MAPS_AREA_LEVEL}: the last campaign zones get the map rules.")
    return warnings


def _name_known(lowered: str, op: str | None, names: frozenset[str]) -> bool:
    """Whether a lower-case Class or BaseType value matches a known name: exactly for ==, else by part."""
    return lowered in names or (op != "==" and any(lowered in name for name in names))


def _listed_names(filter_: Filter) -> dict[tuple[str, str], tuple[str, str | None]]:
    """The item classes and exact base types a filter names: value and operator by keyword and lower-case name."""
    return {(line.keyword, value.lower()): (value, line.op) for block in filter_.blocks for line in block.lines
            if line.keyword == "Class" or (line.keyword == "BaseType" and line.op == "==") for value in line.values}


class PlanCompiler:
    def __init__(
        self,
        store: FilterStore,
        ladder: AreaLadder | None = None,
        *,
        shared_policy: dict | None = None,
        unique_source: Callable | None = None,
        settings_notes: Iterable[str] = (),
    ) -> None:
        """Compiling uses the plan, the shared settings, the base filter and the game data only:
        it never looks up prices or goes to the network, apart from the optional Unique library
        that unique_source or the local Path of Building installation provides."""
        self.store = store
        self._ladder = ladder
        self._shared_policy = shared_policy
        self.unique_source = unique_source
        self.dropped_names: dict[str, list[str]] = {}  # names left out, by rule
        self.policy_block_count = 0
        self._compiled_shared: dict | None = None
        self._allow_refresh = False
        self._known_uniques: list[dict] | None = None
        # What loading the given shared settings converted or dropped, for the compile warnings.
        self.settings_notes: list[str] = list(settings_notes)
        self.skipped_rules: list[str] = []
        self.neversink: dict[str, Any] = {}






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



    @cached_property
    def ladder(self) -> AreaLadder:
        return self._ladder or AreaLadder.from_pob()

    def shared_policy(self) -> dict:
        if self._shared_policy is not None:
            return self._shared_policy
        plans = PlanStore()
        shared = plans.shared_policy()
        self.settings_notes = list(plans.migration_notes)
        return shared

    def ranges(self, plan: dict[str, Any], *, shared: dict | None = None, base: Filter | None = None) -> list[dict[str, Any]]:
        milestones = Milestones(self.ladder, plan.get("milestones"))
        out = []
        if "policy" in plan and shared is None:
            shared = self.shared_policy()
        if base is None and "policy" in plan and plan.get("base"):
            try:
                base = self.store.load(plan["base"])
            except (FilterError, OSError):
                pass  # compiling reports a missing base; the plan's own rules resolve without it
        for rule in plan_rules(plan, milestones, shared, game=self.store.game, catalogue=self._catalogue,
                               exotic=exotic_bases(base) if base is not None else None,
                               socketables=socketable_levels(base) if base is not None else None):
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
        self.dropped_names = {}
        try:
            return self._build(plan, {} if bases is None else bases)
        finally:
            self._allow_refresh = False

    def _build(self, plan: dict[str, Any], bases: dict[str, tuple[Filter, str]]) -> tuple[Filter, list[dict[str, Any]], dict[str, Any]]:
        check_plan(plan)
        self._compiled_shared = self.shared_policy() if "policy" in plan else None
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
                bases[base_name] = _parsed_base(base_path, kind), kind
            base, kind = bases[base_name]
            info = base.header_info()
            base_info = {"base": plan["base"], "kind": kind, "version": info.get("version") or info.get("filterVersion")}
            header.append(f"# Base filter: {plan['base']}" + (f" (version {base_info['version']})" if base_info["version"] else ""))
        else:
            base = Filter()
            header.append("# No base filter: items that match no rule are shown.")
        base = self._patched(base)
        ranges = self.ranges(plan, shared=self._compiled_shared, base=base)
        self._validation_base = base
        base_names = set(_listed_names(base))
        blocks = []
        self.skipped_rules = []
        self.neversink = {}
        for entry in ranges:
            rule = entry["rule"]
            if rule.get("price"):
                # Rules that selected items by price are not compiled: filters no longer use prices.
                self.skipped_rules.append(rule["name"])
                continue
            block = rule_block(rule, entry["from"], entry["to"])
            block = self._patched_block(block) if self.store.game.filter_changes else block
            if block is None:
                continue
            block = self._known_names_only(rule["name"], block, base_names, generated=bool(rule.get("generated")))
            if block is None:
                continue
            span = f"area level {entry['from'] or 1} to {entry['to'] - 1 if entry['to'] else 'end'}"
            note = rule.get("note")
            block.leading = ["", f"# Rule {rule['name']}: {span}" + (f". {note}" if note else "")]
            blocks.append(block)
        if blocks:
            blocks[0].leading = header + ["", "# ===== poe2-agent plan rules (checked before the base filter) ====="] + blocks[0].leading[1:]
        base_blocks, trailer = base.blocks, base.trailer
        if "policy" in plan:
            effective = loot_policy.effective_policy(plan["policy"], self._compiled_shared or {})
            base_blocks, self.neversink = restyle_base(base_blocks, self.store.game, effective)
        if base_blocks:
            first = base_blocks[0]
            base_blocks = [dataclasses.replace(first, leading=["", "# ===== base filter ====="] + first.leading),
                           *base_blocks[1:]]
        elif not blocks:
            trailer = header + trailer
        self.policy_block_count = len(blocks)
        # Restyling and policy blocks also name classes, so the whole filter takes the patch's names.
        compiled = self._patched(Filter(blocks=blocks + base_blocks, trailer=trailer))
        return compiled, ranges, base_info


    def _patched(self, base: Filter) -> Filter:
        """The base filter with the names a patch the game data does not have yet changes.

        NeverSink's filter for the previous version names bases the patch removed or renamed and
        classes it split, and the game refuses a filter with such a name. A block whose list loses
        every value is left out, because an empty list would match everything.
        """
        if not self.store.game.filter_changes:
            return base
        blocks = [patched for block in base.blocks if (patched := self._patched_block(block)) is not None]
        return dataclasses.replace(base, blocks=blocks)

    def _patched_block(self, block: Block) -> Block | None:
        """A block with its Class and BaseType values translated by the item changes (filter_changes)."""
        changes = self.store.game.filter_changes
        if changes is None:
            return block
        known = self.store.game.lower_any_base_names
        lines = []
        # A parsed block renders from its raw text, so a changed line's raw text is replaced there too
        # (None drops it). Comment lines inside the block stay as they are.
        raw_changes: dict[str, str | None] = {}
        changed = False
        for line in block.lines:
            if line.keyword in ("Class", "BaseType"):
                values = changes.translate(line.keyword, line.op, list(line.values), known)
                if not values:
                    if (line.op or "").startswith("!"):
                        changed = True
                        if line.raw is not None:
                            raw_changes[line.raw] = None
                        continue
                    return None
                if values != list(line.values):
                    new = dataclasses.replace(line, values=values, raw=None)
                    changed = True
                    if line.raw is not None:
                        raw_changes[line.raw] = new.render()
                    line = new
            lines.append(line)
        if not changed:
            return block
        raw = None if block.raw is None else [
            text if text not in raw_changes else raw_changes[text]
            for text in block.raw if text not in raw_changes or raw_changes[text] is not None]
        return dataclasses.replace(block, lines=lines, raw=raw)

    def _known_names_only(self, rule: str, block: Block, base_names: set[tuple[str, str]], *,
                          generated: bool = False) -> Block | None:
        """Drop exact BaseType and Class values neither the game data nor the base filter knows.

        The game refuses to load a filter that names an item base or class that does not exist,
        for example "Lesser Exalted Orb" or "Sanctum Relics", so a plan rule must not write one.
        A block left with an empty list would match everything, so it is dropped instead.
        Base filter blocks are left alone. Without a full game export nothing is checked.

        Generated rules also name classes by part of their name (Class "Jewel") or exclude them
        (Class != ...). A new game version can rename or remove such a class, and the compile would
        then stop (see _refused_names), so in a generated rule a value that no known name contains
        is left out too. An exclusion left without values excludes nothing, so only that line goes.
        Rules the user wrote keep such values and stop the compile, because they are more likely
        a typo the user should see.
        """
        if not self.store.game.complete:
            return block
        known = {"BaseType": self.store.game.lower_any_base_names, "Class": self.store.game.lower_class_names}
        lines = []
        for line in block.lines:
            names = known.get(line.keyword)
            if names and (line.op == "==" or generated):
                kept = [value for value in line.values
                        if _name_known(value.lower(), line.op, names) or (line.keyword, value.lower()) in base_names]
                if dropped := [value for value in line.values if value not in kept]:
                    self.dropped_names.setdefault(rule, []).extend(dropped)
                if not kept:
                    if (line.op or "").startswith("!"):
                        continue
                    return None
                line = dataclasses.replace(line, values=kept)
            lines.append(line)
        return dataclasses.replace(block, lines=lines)

    def _refused_names(self, compiled: Filter) -> list[str]:
        """Item classes and exact base types our own rules add that neither the game data nor the base
        filter has. The game refuses such a filter and gives no reason for a local one, so they stop
        the write. Names of the base filter stay warnings: the game accepts what NeverSink ships."""
        if not self.store.game.complete:
            return []
        known = {"BaseType": self.store.game.lower_any_base_names, "Class": self.store.game.lower_class_names}
        added = _listed_names(compiled)
        for key in _listed_names(self._validation_base):
            added.pop(key, None)
        return [f"{keyword} {value!r} is neither in the game data nor in the base filter; the game would refuse the filter."
                for (keyword, lowered), (value, op) in added.items() if not _name_known(lowered, op, known[keyword])]

    def _unknown_names(self) -> dict[str, Any]:
        """Names the base filter and the game data disagree on, for the compile report.

        notInGameData lists the item classes and exact base types the base filter names that the
        game data does not have: the game data is older than the base filter, or the base filter
        names items a new game version removed, which makes the game refuse the whole filter.
        It needs a full game export. notInBaseFilter lists game items that only reach NeverSink's
        blocks for items it does not know (tier restex): the base filter is older than the game
        data, or it shows these items only through its catch-all.
        """
        game, base = self.store.game, self._validation_base
        missing: dict[str, list[str]] = {"Class": [], "BaseType": []}
        if game.complete:
            known = {"BaseType": game.lower_any_base_names, "Class": game.lower_class_names}
            for (keyword, lowered), (value, op) in _listed_names(base).items():
                if not _name_known(lowered, op, known[keyword]):
                    missing[keyword].append(value)
        found = (self.neversink.get("unknownItems") if self.neversink else _unknown_items(base.blocks, game)) or []
        return {"notInGameData": {keyword: sorted(values) for keyword, values in missing.items()},
                "notInBaseFilter": list(found)}

    def compile(self, plan: dict[str, Any], write: bool = True) -> dict[str, Any]:
        return self.compile_built(plan, self.build(plan, write=write), write=write)

    def write_output(self, plan: dict[str, Any], text: str, blocks: int) -> dict[str, Any]:
        """Write a compiled plan to its filter, and what the report says about it."""
        output = plan.get("output") or plan["name"]
        return {"written": self.store.write(output, text, f"compile plan {plan['name']}", block_count=blocks),
                "inGame": f"Select '{output}' under Options > Game > Item Filter once; after each compile, reload it there."}

    def compile_built(self, plan: dict[str, Any], built: tuple, *, write: bool = False,
                      mapping_coverage: bool = True, text: str | None = None) -> dict[str, Any]:
        """Check and report on a build while its policy sources are available."""
        compiled, ranges, base_info = built
        output = plan.get("output") or plan["name"]
        text = compiled.render() if text is None else text
        parsed = Filter.parse(text)
        # Unknown keywords and names count as errors unless the base filter already had them.
        problems = [*write_check(self._validation_base, parsed, self.store.problems(parsed)), *self._refused_names(parsed)]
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
                         *(f"Settings: {note}" for note in self.settings_notes if "policy" in plan),
                         *self.safety_warnings(compiled, ranges, mapping_coverage=mapping_coverage)],
        }
        if unknown := sorted(unknown_keywords(self._validation_base)):
            report["warnings"].append("The base filter uses conditions this version does not know, so previews can be wrong: " +
                                      ", ".join(unknown) + ". Check in the game that the filter loads.")
        if self.skipped_rules:
            report["warnings"].append("Left out rules that choose items by price, which filters no longer use: " +
                                      ", ".join(self.skipped_rules) + ".")
        for rule, names in self.dropped_names.items():
            report["warnings"].append(f"Rule {rule!r} left out names neither the game data nor the base filter knows: " +
                                      ", ".join(dict.fromkeys(names)) + ".")
        if base_info:
            report["unknownItems"] = self._unknown_names()
            missing = report["unknownItems"]["notInGameData"]
            if names := [*missing["Class"], *missing["BaseType"]]:
                report["warnings"].append(
                    f"The base filter names {len(names)} item classes or bases the game data does not have "
                    f"(first: {', '.join(names[:5])}). Update the game data; if they stay unknown, the game "
                    "removed them and refuses the filter until the base filter is updated too.")
        if self.neversink:
            report["neversink"] = self.neversink
            if self.neversink["unmapped"]:
                report["warnings"].append("NeverSink tiers that loot_types.yaml does not map keep NeverSink's look: " +
                                          ", ".join(self.neversink["unmapped"]) + ".")
        if "policy" in plan:
            from .loot_policy_bases import computed_bases

            effective = loot_policy.effective_policy(plan["policy"], self._compiled_shared or {})
            report["warnings"].extend(map_level_warnings(self.store.game, self.ladder))
            report["generatedRuleCount"] = sum(bool(entry["rule"].get("generated")) for entry in ranges)
            report["styleLadder"] = loot_policy_styles.style_ladder(effective["signals_from"])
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
                unknown = [name for name in (*config.get("add", []), *config.get("remove", []))
                           if self.store.game.base(name) is None]
                if unknown and self.store.game.complete:
                    report["warnings"].append("Crafting base names the game data does not have were left out: " +
                                              ", ".join(dict.fromkeys(unknown)) + ".")
                report.update(self._crafting_breakpoints(plan, effective, report["warnings"]))
        if problems:
            raise FilterError(f"The compiled filter has {len(problems)} error(s), first: {problems[0]}")
        if write:
            report.update(self.write_output(plan, text, len(parsed.blocks)))
        return report

    def _crafting_breakpoints(self, plan: dict, effective: dict, warnings: list[str]) -> dict[str, Any]:
        """Per class: each breakpoint, what it unlocks, its Area Level window and the bases it shows,
        and the top breakpoint below which hide_below_top hides Normal and Magic items late in maps."""
        from . import loot_policy_bases as bases

        config, game = effective["crafting_bases"], self.store.game
        table = bases.breakpoint_table(config, game)
        if not table:
            return {}
        milestones = Milestones(self.ladder, plan.get("milestones"))
        windows = bases.breakpoint_windows(config, game, milestones.level, campaign="campaign" in effective,
                                           mapping="mapping" in effective, table=table)
        by_class: dict[str, dict] = {}
        for item_class, points in table.items():
            shown = [window for window in windows if window["class"] == item_class]
            by_class[item_class] = {
                "breakpoints": [{"level": point["level"], "unlocks": [row["text"] for row in point["unlocks"]],
                                 "firstArea": describe_level(self.ladder, max(1, point["level"] - 2))}
                                for point in points],
                "windows": [{"level": window["level"], "minItemLevel": window["min_level"],
                             "from": window["from"], "to": window["to"],
                             "where": describe_level(self.ladder, window["from"]), "bases": window["picks"]}
                            for window in shown],
                "maxBases": max((len(window["bases"]) for window in shown), default=0),
                "families": len({label.split(" ")[0] for window in shown for labels in window["picks"].values()
                                 for label in labels}),
            }
        tops = bases.top_breakpoints(config, table)
        hide = config.get("hide_below_top") or {}
        missing = [name for name in hide.get("classes", []) if name not in tops]
        if missing:
            warnings.append("hide_below_top names classes without breakpoints, which are not hidden: " +
                            ", ".join(missing) + ".")
        _, unresolved = bases.runic_sources(game)
        if unresolved:
            warnings.append("Runeforged bases without a normal source base: " + ", ".join(unresolved) + ".")
        start = bases.hide_below_top_start(config, milestones.level)
        return {"craftingBreakpoints": by_class, "craftingHideBelowTop": [
            {"class": item_class, "below": top["level"], "reason": [row["text"] for row in top["unlocks"]],
             "from": start, "where": describe_level(self.ladder, start)}
            for item_class, top in tops.items()] if "mapping" in effective and start is not None else []}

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
        return {"plan": plan["name"], "note": TIMELINE_NOTE, "stages": stages}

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
            FilterItem("Stackable Currency", "Divine Orb", label="Divine Orb"),
        ]
        uncut = self.store.game.base("Uncut Skill Gem")
        if uncut:
            probes.append(FilterItem(uncut["itemClass"], "Uncut Skill Gem", label="Uncut Skill Gem"))
        for entry in ranges:
            rule = entry["rule"]
            if rule.get("action", "show") != "hide":
                continue
            level = entry["from"] or 1
            marker = f"# Rule {rule['name']}: "
            spec = (rule.get("match") or {}).get("BaseType")
            named = set(spec if isinstance(spec, list) else (spec or {}).get("values", []) if isinstance(spec, dict) else ())
            for probe in probes + [FilterItem("Rings", "Iron Ring", rarity="Unique", label="a unique")]:
                probe.area_level = probe.item_level = level
                result = evaluate(compiled, probe)
                if result["shown"] or result["block"] is None:
                    continue
                # Only the rule whose own block hides the probe is named, and a rule that lists the
                # item by name hides it on purpose (Gold below the small-stack setting, for example).
                hidden_here = any(line.startswith(marker) for line in compiled.blocks[result["block"]].leading)
                if hidden_here and probe.name not in named:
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
