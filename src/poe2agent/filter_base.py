"""Update the local NeverSink base filter that filter plans are compiled on.

A new base comes from NeverSink's official release on GitHub or from another installed filter, such
as a FilterBlade subscription. preview() compares it with the current base and writes nothing. The
token it returns is a hash of the new base, the current base and every plan compiled on the new one,
so prepare_update() only accepts exactly what was previewed. All plans that use the base are compiled
in memory first: commit() then writes the base and their filters, or nothing.

Only this module goes to the network. Compiling a filter never does.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.parse
import urllib.request
from contextlib import suppress
from dataclasses import dataclass, replace
from functools import cached_property
from http.client import HTTPException
from pathlib import Path
from typing import Any, Callable

from . import loot_policy_styles as styles, paths
from .filter_store import (
    NEVERSINK_TAG,
    FilterStore,
    PlanCompiler,
    PlanStore,
    _check_name,
    _file_hash,
    _look_level,
    _name_stem,
    _recover_files,
    _replace,
    _serial_filter_write,
    _without_online_header,
    base_fields,
    game_items,
)
from .filters import Block, Filter, FilterError, FilterItem, _split_comment, condition_holds, evaluate, unknown_keywords
from .library import WAYSTONE_TIER_OFFSET, AreaLadder
from .loot_policy import GEAR_CLASSES

REPOSITORY = "NeverSinkDev/NeverSink-Filter-for-PoE2"
RELEASE_URL = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
RAW_URL = f"https://raw.githubusercontent.com/{REPOSITORY}/"
STRICTNESS = ("0-SOFT", "1-REGULAR", "2-SEMI-STRICT", "3-STRICT", "4-VERY-STRICT", "5-UBER-STRICT", "6-UBER-PLUS-STRICT")
USER_AGENT = "poe2-agent"
TIMEOUT = 15
MAX_BYTES = 2_000_000  # the official files are about 250 KB
CHECK_SECONDS = 12 * 3600
RETRY_SECONDS = 900  # after a failed check
# Sources are "official:3-STRICT" or "filter:NAME" (a local name or online:ID).
OFFICIAL, INSTALLED = "official:", "filter:"

_VERSION = re.compile(r"v?(\d+)\.(\d+)(?:\.(\d+))?([a-z]?)")
_TAG = re.compile(r"v?\d[0-9A-Za-z._-]{0,40}")
# The official file can name an older version than its release, so the release is noted on top.
_RELEASE_LINE = re.compile(r"^# NeverSink release (\S+), installed by poe2-agent$", re.M)
_FILTERBLADE = re.compile(r"\.20\d\d\.\d+\.\d+$")
_BLOCK_TAG = re.compile(r"^(#?)\s*(Show|Hide|Minimal)\b[^\n]*?" + NEVERSINK_TAG.pattern, re.M)
_UPDATE_REASON = re.compile(r"^before: base update to (.+) \(sha256 ([0-9a-f]{12})\)$")
# Where the preview looks at each drop. Filters test the area, so its level can differ between them.
STAGES = {"Campaign": 30, **{f"T{tier}": WAYSTONE_TIER_OFFSET + tier for tier in (1, 11, 16)}}


class BaseChanged(FilterError):
    """The files, settings or download are no longer what was previewed."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def download(url: str) -> bytes:
    """One small file over HTTPS from exactly this address."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=TIMEOUT) as response:
            data = response.read(MAX_BYTES + 1)
            expected = response.headers.get("Content-Length")
    except (OSError, HTTPException) as exc:
        raise FilterError(f"Could not download from {urllib.parse.urlsplit(url).hostname}: {exc}") from exc
    if len(data) > MAX_BYTES:
        raise FilterError("The downloaded file is too large to be a NeverSink filter.")
    if expected is not None and expected.isdigit() and int(expected) != len(data):
        raise FilterError("The download was cut off. Try again.")
    return data


def version_key(version: str | None) -> tuple[int, int, int, str] | None:
    """A version for comparing, without FilterBlade's build date: 0.10.4a.2026.327.17 is 0.10.4a."""
    match = _VERSION.match(version or "")
    return (int(match[1]), int(match[2]), int(match[3] or 0), match[4]) if match else None


def newer(release: str | None, version: str | None) -> bool:
    left, right = version_key(release), version_key(version)
    return left is not None and right is not None and left > right


def release_note(new: dict[str, Any], current: dict[str, Any]) -> str | None:
    """What to say about a new base that is no newer release than the current one."""
    if newer(current["version"], new["version"]):
        return f"Older than your base ({current['version']})."
    if (version_key(new["version"]) is not None and version_key(new["version"]) == version_key(current["version"])
            and current["filterBlade"] and not new["filterBlade"]):
        return ("The same release as your base, which FilterBlade refreshed later. "
                "Applying the official file replaces those refreshed item lists.")
    return None


def describe(text: str) -> dict[str, Any]:
    info = Filter.read_header(text.splitlines())
    release = _RELEASE_LINE.search(text[:1000])
    version = release[1] if release else info.get("version")
    return {"version": version, "strictness": info.get("type"), "filterBlade": bool(_FILTERBLADE.search(version or ""))}


def checked_text(data: bytes, label: str) -> str:
    """The text of a NeverSink filter, or a FilterError saying why it cannot be a base."""
    try:
        text = _without_online_header(data.decode("utf-8-sig").replace("\r\n", "\n"))
    except UnicodeDecodeError as exc:
        raise FilterError(f"{label} is not a text file.") from exc
    parsed = Filter.parse(text)
    outside = [line for block in parsed.blocks for line in block.leading] + parsed.trailer
    if any(_split_comment(line.strip())[0] for line in outside):
        raise FilterError(f"{label} is not a valid filter: it has rules outside a Show or Hide block.")
    if "neversink" not in text[:1000].casefold() or version_key(describe(text)["version"]) is None:
        raise FilterError(f"{label} has no NeverSink VERSION header.")
    if not any(NEVERSINK_TAG.search(block.comment or "") for block in parsed.blocks):
        raise FilterError(f"{label} has no NeverSink $type and $tier tags.")
    return text


def latest_release(fetch: Callable[[str], bytes]) -> dict[str, Any]:
    """{tag, checked} of NeverSink's latest release, asked at most every 12 hours, or 15 minutes after
    a failed check. Without a connection it is the last known answer, without a tag if there is none."""
    cache = paths.home() / "neversink-release.json"
    now = int(time.time())
    try:
        known = json.loads(cache.read_text(encoding="utf-8"))
        if not _TAG.fullmatch(known.get("tag", "0")):
            known = {}
        if 0 <= now - known.get("checked", 0) < CHECK_SECONDS or 0 <= now - known.get("failed", 0) < RETRY_SECONDS:
            return known
    except (OSError, ValueError, AttributeError, TypeError):
        known = {}
    try:
        tag = json.loads(fetch(RELEASE_URL))["tag_name"]
        if not _TAG.fullmatch(tag):
            raise ValueError(tag)
        known = {"tag": tag, "checked": now}
    except (OSError, ValueError, KeyError, TypeError):
        known = {**known, "failed": now}
    with suppress(OSError):
        _replace(cache, json.dumps(known).encode())
    return known


@dataclass
class BaseChange:
    """A new base text and the filters compiled on it, ready to be written together."""

    path: Path
    text: str
    outputs: dict[str, tuple[str, int]]  # compiled text and block count by output name
    reports: list[dict[str, Any]]
    inputs: dict[Path, str | None]  # the file hashes the compile was made from
    undoes: dict[str, Any] | None = None  # the backup entry that commit() puts back

    @property
    def token(self) -> str:
        content = [self.path.name, {path.name: digest for path, digest in self.inputs.items()}, self.text, self.outputs]
        return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]


class BaseUpdater:
    def __init__(self, ladder: AreaLadder | None = None, fetch: Callable[[str], bytes] | None = None) -> None:
        self.store = FilterStore(game=game_items(), defer_pruning=True)
        self.plans = PlanStore()
        self._ladder = ladder
        self.fetch = fetch or download

    @cached_property
    def ladder(self) -> AreaLadder:
        return self._ladder or AreaLadder.from_pob()

    # Which files

    def _read_bases(self) -> dict[Path, list[dict[str, Any]]]:
        """Local filters that plans use as their base, with those plans."""
        found: dict[Path, list[dict[str, Any]]] = {}
        for plan in self.plans.all():
            with suppress(FileNotFoundError, FilterError):
                path, kind = self.store.resolve(plan.get("base") or "")
                if kind == "local" and _check_name(path.stem) == path.stem:
                    found.setdefault(path, []).append(plan)
        return found

    @cached_property
    def bases(self) -> dict[Path, list[dict[str, Any]]]:
        return self._read_bases()

    def _inputs(self, path: Path) -> dict[Path, str | None]:
        """The current hashes of a base, the shared settings and every plan that uses the base now."""
        plans = [self.plans._path(plan["name"]) for plan in self._read_bases().get(path, [])]
        return {file: _file_hash(file) for file in (path, self.plans.dir / self.plans.SHARED_FILE, *plans)}

    def base_path(self, name: str | None = None) -> Path:
        bases = list(self.bases)
        if name:
            bases = [path for path in bases if path.stem.casefold() == _name_stem(name).casefold()]
        if not bases:
            raise FilterError(f"No filter plan uses {name!r} as its base filter." if name else
                              "No filter plan uses a local base filter.")
        if len(bases) > 1:
            raise FilterError("Plans use several base filters. Choose one: " + ", ".join(path.stem for path in bases) + ".")
        if bases[0].is_symlink():
            raise FilterError("The base filter is a symbolic link.")
        return bases[0]

    def _sources(self, path: Path) -> dict[str, str]:
        outputs = {_name_stem(plan.get("output") or plan["name"]).casefold() for plan in self.plans.all()}
        options = {f"{OFFICIAL}{name}": f"Official {name}" for name in STRICTNESS}
        for name, label in self.store.base_options().items():
            if name != path.stem and name.casefold() not in outputs:
                options[INSTALLED + name] = label
        return options

    def _source_text(self, path: Path, source: str | None) -> tuple[str, str]:
        """The chosen source and the new base's text."""
        if not source:
            strictness = describe(path.read_text(encoding="utf-8", errors="replace"))["strictness"]
            if strictness not in STRICTNESS:
                raise FilterError("The base filter does not say its strictness. Choose a source.")
            source = OFFICIAL + strictness
        if source not in (options := self._sources(path)):
            raise FilterError("Choose a source: " + ", ".join(options) + ".")
        if source.startswith(INSTALLED):
            name = source.removeprefix(INSTALLED)
            text = checked_text(self.store.resolve(name)[0].read_bytes(), name)
            return source, f"# Copied by poe2-agent from {options[source]}\n{text}"
        tag = latest_release(self.fetch).get("tag")
        if not tag:
            raise FilterError("Could not find NeverSink's latest release. Check the connection and try again in 15 minutes.")
        strictness = source.removeprefix(OFFICIAL)
        name = f"NeverSink's filter 2 - {strictness}.filter"
        text = checked_text(self.fetch(f"{RAW_URL}{urllib.parse.quote(tag)}/{urllib.parse.quote(name)}"), "The downloaded file")
        if describe(text)["strictness"] != strictness:
            raise FilterError(f"The downloaded file is not the {strictness} filter.")
        return source, f"# NeverSink release {tag}, installed by poe2-agent\n{text}"

    # Compiling in memory

    def _compile(self, plan: dict[str, Any], base: Filter) -> tuple[Filter, list, dict[str, Any], str]:
        compiler = PlanCompiler(self.store, self.ladder)
        built = compiler.build(plan, bases={plan["base"]: (base, "local")})
        text = built[0].render()
        return built[0], built[1], compiler.compile_built(plan, built, text=text, mapping_coverage=False), text

    def _change(self, path: Path, text: str) -> tuple[BaseChange, dict[str, tuple], list[dict[str, str]]]:
        """The plans compiled on a new base text, with the errors of those that do not compile."""
        # The hashes come first: a plan saved after them no longer matches when commit() checks again.
        change = BaseChange(path, text, {}, [], self._inputs(path))
        built, errors = {}, []
        base = Filter.parse(text)
        written: set[str] = set()
        for plan in self._read_bases().get(path, []):
            output = _name_stem(plan.get("output") or plan["name"])
            try:
                if output.casefold() in written:
                    raise FilterError("More than one plan writes the same filter.")
                written.add(output.casefold())
                compiled, ranges, report, compiled_text = self._compile(plan, base)
            except FilterError as exc:
                errors.append({"plan": plan["name"], "message": str(exc)})
                continue
            built[plan["name"]] = compiled, ranges
            change.outputs[output] = compiled_text, report["blocks"]
            change.reports.append(report)
        return change, built, errors

    @staticmethod
    def _refuse(errors: list[dict[str, str]]) -> None:
        if errors:
            raise FilterError("Nothing was changed. " + " ".join(f"{row['plan']}: {row['message']}" for row in errors))

    # Status and preview

    def status(self) -> dict[str, Any]:
        bases = self.bases
        release = latest_release(self.fetch) if bases else {}
        official = {"version": release.get("tag"), "filterBlade": False}
        rows = []
        for path, plans in bases.items():
            info = describe(path.read_text(encoding="utf-8", errors="replace"))
            undo = _UPDATE_REASON.match(next((row["reason"] for row in self.store.history(path.stem)), ""))
            rows.append({"name": path.stem, **info, "plans": [plan["name"] for plan in plans],
                         "updateAvailable": newer(release.get("tag"), info["version"]),
                         "releaseNote": release_note(official, info), "canUndo": bool(undo),
                         "sources": self._sources(path)})
        return {"bases": rows, "latest": release.get("tag"), "checked": release.get("checked")}

    def preview(self, base: str | None = None, source: str | None = None) -> dict[str, Any]:
        """What a new base would change. Nothing is written."""
        path = self.base_path(base)
        source, text = self._source_text(path, source)
        change, built, errors = self._change(path, text)
        current_text = path.read_text(encoding="utf-8", errors="replace")
        current, new = Filter.parse(current_text), Filter.parse(text)
        old_names, new_names = _names(current), _names(new)
        compiler = PlanCompiler(self.store, self.ladder)
        items = {stage: _samples(compiler, area, current, new) for stage, area in STAGES.items()}
        plans = []
        for plan in self.bases[path]:
            row: dict[str, Any] = {"plan": plan["name"], "output": plan.get("output") or plan["name"]}
            if plan["name"] in built:
                before = compiler.build(plan, bases={plan["base"]: (current, "local")})
                row["changes"] = _level_changes(before[:2], built[plan["name"]], items)
            plans.append(row)
        known = {name.casefold() for name in self.store.game.any_base_names}
        unknown = sorted(name for name in new_names.values() if name.casefold() not in known) if self.store.game.complete else []
        note = release_note(describe(text), describe(current_text))
        warnings = [note] if note else []
        if describe(current_text)["filterBlade"] and source.startswith(OFFICIAL):
            warnings.append("The current base is a FilterBlade export. Choices made there are not in the official file and "
                            "are lost; the changed blocks below show them. To keep them, use an updated FilterBlade filter as the source.")
        if keywords := sorted(unknown_keywords(new) - unknown_keywords(current)):
            warnings.append("The new base uses filter keywords this version does not know: " + ", ".join(keywords) + ".")
        if older := [name for name in unknown if name.casefold() not in old_names]:
            warnings.append(f"The installed game data looks older than the new base: it lacks {len(older)} of its item names. "
                            "Run `poe2 data update` first, so our own rules know them too.")
        return {
            "base": path.stem, "source": source, "current": describe(current_text), "new": describe(text),
            "older": newer(describe(current_text)["version"], describe(text)["version"]),
            "identical": [block.render() for block in current.blocks] == [block.render() for block in new.blocks],
            "plans": plans, "errors": errors, "warnings": warnings,
            "newItems": sorted(name for key, name in new_names.items() if key not in old_names),
            "removedItems": sorted(name for key, name in old_names.items() if key not in new_names),
            "unmapped": sorted({tag for report in change.reports for tag in report.get("neversink", {}).get("unmapped", [])}),
            "blocks": _visibility_changes(current_text, text), "unknownNames": unknown,
            "token": None if errors else change.token,
        }

    # Writing

    def prepare_update(self, token: str, base: str | None = None, source: str | None = None, *,
                       allow_older: bool = False) -> BaseChange:
        """The previewed change, compiled again. A FilterError or BaseChanged means nothing may be written."""
        path = self.base_path(base)
        text = self._source_text(path, source)[1]
        current = describe(path.read_text(encoding="utf-8", errors="replace"))["version"]
        if newer(current, describe(text)["version"]) and not allow_older:
            raise FilterError(f"Nothing was changed. The new base is older than your base ({current}). "
                              "Confirm that you want the older one (--allow-older).")
        change, _, errors = self._change(path, text)
        self._refuse(errors)
        if token != change.token:
            raise BaseChanged("The new base, the settings or a filter changed since the preview. Preview the update again.")
        return change

    def prepare_undo(self, base: str | None = None) -> BaseChange:
        path = self.base_path(base)
        entry = next(iter(self.store.history(path.stem)), {})
        update = _UPDATE_REASON.match(entry.get("reason", ""))
        if not update:
            raise FilterError(f"The last change to {path.stem!r} was not a base update, so there is none to undo.")
        if _digest(path.read_text(encoding="utf-8", errors="replace")) != update[2]:
            raise BaseChanged(f"{path.stem!r} was edited after the update. `poe2 filter undo` discards that edit too.")
        backup = self.store._backup_dir(path.stem) / entry["file"]
        change, _, errors = self._change(path, backup.read_text(encoding="utf-8", errors="replace"))
        self._refuse(errors)
        change.undoes = entry
        return change

    @_serial_filter_write
    def commit(self, change: BaseChange) -> dict[str, Any]:
        """Write the base and the filters compiled on it, or put every file back. Desk holds its write
        lock here, so the plans that use the base are looked up again now."""
        if self._inputs(change.path) != change.inputs:
            raise BaseChanged("The settings, the base filter or the plans that use it changed. Preview the update again.")
        stem = change.path.stem
        version = describe(change.text)["version"]
        folders = [self.store._backup_dir(name) for name in (stem, *change.outputs)]
        files = [change.path, *(self.store._local(output) for output in change.outputs)]
        if change.undoes:
            files.append(folders[0] / change.undoes["file"])
        with _recover_files(files, folders):
            if change.undoes:
                self.store.undo(stem)
            else:
                self.store.write(stem, change.text, f"base update to {version} (sha256 {_digest(change.text)})")
            for output, (text, blocks) in change.outputs.items():
                self.store.write(output, text, f"compile on base {stem} {version}", block_count=blocks)
        for name in (stem, *change.outputs):
            with suppress(OSError):
                self.store.prune_backups(name)
        return {"base": stem, "version": version, "undone": bool(change.undoes), "outputs": list(change.outputs),
                "warnings": [warning for report in change.reports for warning in report["warnings"]],
                "inGame": f"Base filter {'is back at' if change.undoes else 'updated to'} {version}. "
                          f"Reload {', '.join(change.outputs)} in Options → Game → Item Filter."}


def run(action: str, base: str | None = None, source: str | None = None, token: str | None = None,
        allow_older: bool = False) -> dict[str, Any]:
    """status, preview, update or undo, for the command line and the MCP tool."""
    updater = BaseUpdater()
    if action == "status":
        return updater.status()
    if action == "preview":
        return updater.preview(base, source)
    if action == "update":
        return updater.commit(updater.prepare_update(token or "", base, source, allow_older=allow_older))
    if action == "undo":
        return updater.commit(updater.prepare_undo(base))
    raise FilterError("action must be status, preview, update or undo.")


# Comparing two bases ------------------------------------------------------------------------


def _exact_names(block: Block) -> list[str]:
    return [value for line in block.lines if line.keyword == "BaseType" and line.op == "==" for value in line.values]


def _names(base: Filter) -> dict[str, str]:
    """The item names a base lists, by their name in lower case."""
    return {name.casefold(): name for block in base.blocks for name in _exact_names(block)}


def _stack_sizes(item: FilterItem, stacked: list[Block]) -> list[int]:
    """1, and the stack sizes at and next to each StackSize limit the bases have for this item."""
    sizes = {1}
    for block in stacked:
        if all(condition_holds(line, item) for line in block.lines if line.keyword in ("Class", "BaseType")):
            for line in block.lines:
                if line.keyword == "StackSize":
                    for limit in (int(value) for value in line.values if value.isdigit()):
                        sizes |= {limit - 1, limit} if line.op in (">=", "<") else {limit, limit + 1} if line.op in (">", "<=") \
                            else {limit - 1, limit, limit + 1}
    return sorted(size for size in sizes if size > 0)


def _samples(compiler: PlanCompiler, area: int, *bases: Filter) -> list[FilterItem]:
    """Drops to compare at an area: every item either base lists by name, in the stack sizes the bases
    tell apart, for gear also its Unique, and the best gear of each class and defence in every rarity.

    An item the game data lacks takes the class of the items listed next to it.
    """
    known = {info["name"].casefold(): info for info in compiler.store.game.bases}
    classes: dict[str, str] = {}
    for base in bases:
        for block in base.blocks:
            names = [name.casefold() for name in _exact_names(block)]
            beside = [known[name]["itemClass"] for name in names if name in known]
            if beside:
                common = max(sorted(set(beside)), key=beside.count)
                for name in names:
                    classes.setdefault(name, known[name]["itemClass"] if name in known else common)
    names = {key: name for base in bases for key, name in _names(base).items()}
    stacked = [block for base in bases for block in base.blocks if block.get("StackSize")]
    items = []
    for key, name in sorted(names.items()):
        if key not in classes:
            continue
        fields = {"item_level": area, **(base_fields(known[key]) if key in known else {})}
        if fields.get("drop_level", 1) > area:
            continue
        item = FilterItem(classes[key], name, label=name, **fields)
        items.extend(replace(item, stack_size=size) for size in _stack_sizes(item, stacked))
        if classes[key] in GEAR_CLASSES:
            items.append(FilterItem(classes[key], name, rarity="Unique", label=f"Unique {name}", **fields))
    for item in compiler.sample_items(area, sorted(GEAR_CLASSES)):
        if item.item_class in GEAR_CLASSES and item.rarity != "Unique":
            # The best base differs between areas, so the label only names the kind of gear.
            items.append(replace(item, label=re.sub(r" \(.*\)$", "", item.name)))
    return items


class _Levels:
    """The display level of drops in a compiled filter, at one area."""

    def __init__(self, compiled: Filter, ranges: list[dict[str, Any]], area: int) -> None:
        self.tiers = {f"poe2-agent rule: {entry['rule']['name']}": entry["rule"].get("tier") for entry in ranges}
        self.named: dict[str, list[int]] = {}
        self.other: list[int] = []
        self.blocks = compiled.blocks
        here = FilterItem("", "", area_level=area)
        for index, block in enumerate(compiled.blocks):
            if not all(condition_holds(line, here) for line in block.lines if line.keyword == "AreaLevel"):
                continue
            # Most blocks list names, so an item only needs to be checked against its own.
            lists = [line for line in block.lines if line.keyword == "BaseType" and line.op == "=="]
            if lists:
                for name in {value.casefold() for value in lists[0].values}:
                    self.named.setdefault(name, []).append(index)
            else:
                self.other.append(index)

    def level(self, item: FilterItem) -> str:
        own = Filter([self.blocks[index] for index in sorted(self.other + self.named.get(item.base_type.casefold(), []))])
        result = evaluate(own, item)
        if not result["shown"]:
            return "hidden"
        comment = result["comment"] or ""
        restyled = re.search(r"poe2-agent: \S+ (\w+)$", comment)
        block = own.blocks[result["block"]] if result["block"] is not None else None
        return (restyled[1] if restyled else self.tiers.get(comment) or (block and _look_level(block))
                or styles.fixed_tier(result))


def _level_changes(before: tuple, after: tuple, items: dict[str, list[FilterItem]]) -> dict[str, Any]:
    """Drops whose level differs, grouped, with the stages and stack sizes where it does."""
    moves: dict[tuple[str, str, str, tuple[int, ...]], list[str]] = {}
    for stage, area in STAGES.items():
        old, new = _Levels(*before, area), _Levels(*after, area)
        stacks: dict[str, dict[tuple[str, str], list[int]]] = {}
        for item in items[stage]:
            stacks.setdefault(item.name, {}).setdefault((old.level(item), new.level(item)), []).append(item.stack_size)
        for name, found in stacks.items():
            for levels, sizes in found.items():
                if levels[0] != levels[1]:
                    # Without stack sizes the change applies to every stack.
                    moves.setdefault((name, *levels, tuple(sizes) if len(found) > 1 else ()), []).append(stage)
    rank = styles.LEVEL_NAMES.index
    groups: dict[str, list[dict[str, Any]]] = {"newlyHidden": [], "newlyShown": [], "up": [], "down": []}
    for (name, old_level, new_level, sizes), where in moves.items():
        group = ("newlyHidden" if new_level == "hidden" else "newlyShown" if old_level == "hidden" else
                 "up" if rank(new_level) > rank(old_level) else "down")
        groups[group].append({"item": name, "from": styles.level_name(old_level), "to": styles.level_name(new_level),
                              **({"stacks": list(sizes)} if sizes else {}),
                              **({} if where == list(STAGES) else {"where": where})})
    return {group: {"count": len({row["item"] for row in rows}), "items": sorted(rows, key=lambda row: row["item"])}
            for group, rows in groups.items()}


def _visibility_changes(current: str, new: str) -> list[dict[str, str]]:
    """NeverSink blocks that one base shows, hides or has switched off, and the other does not."""
    def blocks(text: str) -> dict[str, str]:
        found: dict[str, set[str]] = {}
        for off, visibility, kind, tier in _BLOCK_TAG.findall(text):
            found.setdefault(f"{kind} {tier}", set()).add("off" if off else visibility)
        return {tag: " and ".join(sorted(states)) for tag, states in found.items()}

    old, after = blocks(current), blocks(new)
    return [{"block": tag, "current": old.get(tag, "missing"), "new": after.get(tag, "missing")}
            for tag in sorted(old.keys() | after.keys()) if old.get(tag) != after.get(tag)]
