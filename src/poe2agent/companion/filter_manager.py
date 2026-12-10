"""Profile editing API for the companion Desk."""

import asyncio
import hashlib
import json
import os
import re
import time
from threading import Lock
from collections import OrderedDict
from contextlib import suppress
from datetime import datetime, timezone
from functools import cached_property
from uuid import uuid4

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from .. import loot_policy, loot_policy_schema, loot_policy_styles, paths
from ..filter_base import BaseChanged, BaseUpdater
from ..filter_store import (FilterStore, Milestones, PlanCompiler, PlanStore, _check_name, _file_hash, _name_stem,
                            _recover_files, _remove, _replace, _serial_filter_write, game_items, new_plan)
from ..filters import FilterError
from ..gamedata import REPOE_FILES
from ..library import MAX_WAYSTONE_TIER
from ..mapping_mods import CompileError
from .filter_auth import FilterWriteAuth
from .filter_preview import checked_output, compile_change
from . import filter_setup
from .filter_setup import BuildPrefill, keep_preview, setup_options

HISTORY_LIMIT = 10
PREVIEW_CACHE_LIMIT = 8
PREVIEW_CACHE_SECONDS = 300
PRESETS = {"storm-caster": "Storm caster", "mapping": "Mapping"}
PREFIX = "/api/filter"


PREVIEW_LIFETIME = 900


class PreviewTokens:
    """Previews that may still be applied, and the profile each one edits (None for shared settings)."""

    def __init__(self):
        self.lock = Lock()
        self.tokens = {}

    def hold(self, token, profile):
        with self.lock:
            self.tokens[token] = (profile.casefold() if profile is not None else None,
                                  time.monotonic() + PREVIEW_LIFETIME)

    def release(self, token):
        with self.lock:
            self.tokens.pop(token, None)

    def valid(self, token):
        """Check whether a preview can still be applied while holding the lock."""
        entry = self.tokens.get(token)
        return entry is not None and entry[1] > time.monotonic()

    def consume(self, token):
        """Mark a successful apply while holding the lock."""
        self.tokens.pop(token, None)

    def editing(self, profile):
        """Check for a shared or profile preview while holding the lock."""
        now = time.monotonic()
        self.tokens = {token: entry for token, entry in self.tokens.items() if entry[1] > now}
        return any(name is None or name == profile.casefold() for name, _ in self.tokens.values())


class StaleSetupBase(HTTPException):
    def __init__(self, detail):
        super().__init__(409, detail)


class FieldError(FilterError):
    def __init__(self, issues):
        super().__init__("Check the highlighted settings.")
        self.issues = issues


def _policy_issue(exc, prefix=()):
    message = str(exc)
    match = re.match(r"^(?:policy|shared)(?: policy)?([\w.\[\]]*)(?:\s+|:)", message)
    path = re.findall(r"\w+", match[1]) if match else []
    return {"path": [*prefix, *(int(key) if key.isdigit() else key for key in path)], "message": message}


def _validate(kind, document):
    issues = [{"path": list(error.absolute_path), "message": error.message}
              for error in loot_policy_schema._validator(kind).iter_errors(document)]
    if issues:
        raise FieldError(issues)
    try:
        if kind == "shared":
            loot_policy.validate_shared_policy(document)
        else:
            loot_policy.validate_policy(document)
    except FilterError as exc:
        raise FieldError([_policy_issue(exc)]) from exc


def _validate_milestones(document, milestones, path=()):
    if isinstance(document, list):
        for index, value in enumerate(document):
            _validate_milestones(value, milestones, (*path, index))
    elif isinstance(document, dict):
        for key, value in document.items():
            field = (*path, key)
            if key in {"from", "to", "hide_from", "quiet_from", "all_gear_until"} and isinstance(value, str):
                try:
                    milestones.level(value)
                except FilterError as exc:
                    raise FieldError([{"path": list(field), "message": str(exc)}]) from exc
            else:
                _validate_milestones(value, milestones, field)


def _compile_dependencies():
    # Compiling reads the game data and the Unique library, never prices. The date is in the
    # generated header.
    repoe, pob = paths.repoe_dir(), paths.pob_dir()
    files = [paths.registry_file(), *(repoe / name for name in REPOE_FILES),
             repoe / "version.json", pob / "src" / "Data" / "WorldAreas.lua",
             paths.home() / "loot-unique-catalogue.json"]
    return (datetime.now(timezone.utc).date(),
            tuple((path, paths.file_revision(path)) for path in files))


def _preview_request(body, mode):
    return mode, json.dumps({key: value for key, value in body.items() if key != "token"}, sort_keys=True)


class FilterManager:
    def __init__(self, stage):
        self.stage = stage
        self.plans = PlanStore()
        self.store = FilterStore(game=game_items(), defer_pruning=True)

    def profile(self, name):
        if not isinstance(name, str):
            raise FilterError("A profile name is required.")
        plan = self.plans.get(_check_name(name))
        if "policy" not in plan:
            raise FileNotFoundError(f"{name!r} has no loot profile.")
        return plan

    def available_name(self, name):
        if not isinstance(name, str):
            raise FilterError("A profile name is required.")
        name = _check_name(name)
        key = name.casefold()
        existing = [path.stem for path in self.plans.dir.glob("*") if path.suffix.lower() == ".json"]
        for plan in self.plans.all():
            existing.extend((plan["name"], plan.get("output") or plan["name"]))
        if any(_name_stem(value).casefold() == key for value in existing):
            raise HTTPException(409, "That name is already in use.")
        if any(_name_stem(path.stem).casefold() == key for path in self.store.dir.glob("*")
               if path.suffix.lower() == ".filter"):
            raise HTTPException(409, "A filter output already uses that name.")
        return name

    def setup_name(self, name):
        try:
            return self.available_name(name)
        except (FilterError, HTTPException) as exc:
            message = exc.detail if isinstance(exc, HTTPException) else str(exc)
            raise FieldError([{"path": ["newName"], "message": message}]) from exc

    @cached_property
    def base_options(self):
        return self.store.base_options()

    def choose_base(self, body):
        options = self.base_options
        never_sink = [name for name, label in options.items() if "neversink" in label.casefold()]
        automatic = next((name for name in never_sink if "campaign" in options[name].casefold()),
                         never_sink[0] if never_sink else "")
        selected = body.get("baseFilter", automatic)
        if selected and selected not in options:
            raise FilterError("Choose an available base filter.")
        return selected or None

    @_serial_filter_write
    def new(self, body):
        name = self.available_name(body.get("name"))
        source, preset = body.get("source"), body.get("preset")
        if source is not None:
            self.profile(source)
            return self.plans.copy_profile(source, name)
        if not isinstance(preset, str) or preset not in PRESETS:
            raise FilterError("Choose a loot profile preset.")
        plan = new_plan(name, preset if preset == "storm-caster" else "empty", base=self.choose_base(body))
        if preset == "mapping":
            plan["policy"] = {"overrides": {"mapping": {}}}
        return self.plans.save(plan)

    def history_path(self, profile):
        name = "profile-" + _check_name(profile) if profile is not None else "shared"
        return self.plans.dir / ".policy-history" / (name + ".json")

    def history(self, profile):
        try:
            versions = json.loads(self.history_path(profile).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise FilterError("Policy history is corrupt.") from exc
        if not isinstance(versions, list) or any(
            not isinstance(version, dict) or not {"id", "savedAt", "document"} <= version.keys()
            for version in versions
        ):
            raise FilterError("Policy history is corrupt.")
        return versions

    def record(self, profile, policy, history, *, reason=None):
        history = [{"id": uuid4().hex, "savedAt": datetime.now(timezone.utc).isoformat(),
                    "document": policy, **({"reason": reason} if reason else {})}, *history]
        retained = []
        counts = {True: 0, False: 0}
        for entry in history:
            automatic = entry.get("reason") == "price refresh"
            if counts[automatic] < HISTORY_LIMIT:
                retained.append(entry)
                counts[automatic] += 1
        _replace(self.history_path(profile), json.dumps(retained, indent=2).encode())

    def _local_files(self):
        if not self.store.dir.is_dir():
            return []
        return sorted((path for path in self.store.dir.glob("*.filter") if path.is_file() and not path.is_symlink()),
                      key=lambda path: (path.stem.casefold(), path.stem))

    def _entries(self, stem):
        """Every directory entry FilterStore.resolve could pick for this stem, symbolic links included."""
        if not self.store.dir.is_dir():
            return []
        key = stem.lower()
        return [path for path in self.store.dir.glob("*.filter") if path.stem.lower() == key]

    def resolve_local(self, stem, *, exact=False):
        """The one regular file for this stem, or None. Several entries that differ only in
        letter case are refused, so later steps act on the returned path and never re-resolve."""
        found = self._entries(stem)
        if len(found) > 1:
            raise HTTPException(409, "Several filters differ only in letter case. Remove the extra files in the filter folder.")
        if not found or (exact and found[0].stem != stem):
            return None
        if found[0].is_symlink() or not found[0].is_file():
            raise FilterError("The filter is a symbolic link or not a regular file.")
        return found[0]

    @staticmethod
    def _output_stem(plan):
        # Compiling writes _check_name(output) + ".filter".
        return _name_stem(plan.get("output") or plan["name"])

    @staticmethod
    def _base_stem(base):
        # The stem FilterStore.resolve looks for: one .filter suffix removed, online names excluded.
        if not isinstance(base, str) or not base.strip() or base.strip().lower().startswith("online:"):
            return None
        wanted = base.strip()
        return wanted[: -len(".filter")] if wanted.lower().endswith(".filter") else wanted

    def compiled_filter(self, plan):
        """The file the compiler writes for this plan, if it exists. On a case-sensitive file system
        a file whose name differs only in letter case belongs to no profile."""
        exact = checked_output(self.store, plan)
        return self.resolve_local(exact.stem) if exact.is_file() else None

    def _compiles(self, plan, path):
        exact = self.store.dir / f"{self._output_stem(plan)}.filter"
        try:
            return exact.exists() and os.path.samefile(exact, path)
        except OSError:
            return False

    def filter_users(self, path, *, ignore=None):
        """Profiles that compile this resolved filter file, and profiles whose base filter resolves to it."""
        compiles, bases = [], []
        for plan in self.plans.all():
            if ignore is not None and plan["name"].casefold() == ignore.casefold():
                continue
            if self._compiles(plan, path):
                compiles.append(plan["name"])
            stem = self._base_stem(plan.get("base"))
            if stem is not None and path in self._entries(stem):
                bases.append(plan["name"])
        return compiles, bases

    @staticmethod
    def _manageable(stem):
        try:
            return _check_name(stem) == stem
        except FilterError:
            return False

    def local_filters(self, loaded):
        """Local filters no profile compiles, and the read-only online subscriptions."""
        selected = (loaded or {}).get("filter") or ""
        selected = selected.removesuffix(".filter").casefold()
        files = self._local_files()
        local = []
        for path in files:
            compiles, bases = self.filter_users(path)
            if compiles:
                continue
            twins = len(self._entries(path.stem)) > 1
            local.append({"name": path.stem, "modified": path.stat().st_mtime,
                          "selected": path.stem.casefold() == selected,
                          "deletable": self._manageable(path.stem) and not twins and not bases,
                          **({"baseFor": bases} if bases else {})})
        online = [{"name": info.get("name", path.name), "id": path.name, "readOnly": True,
                   "selected": selected in (path.name.casefold(), info.get("name", "").casefold())}
                  for path, info in self.store._online()]
        return {"local": local, "online": online}

    @_serial_filter_write
    def delete_filter(self, name, confirmed):
        """Delete the listed local filter with exactly this name, keeping a backup."""
        if not isinstance(name, str) or name != name.strip() or "/" in name or "\\" in name:
            raise FilterError("Use the filter name shown in the list.")
        if _check_name(name) != name:
            raise FilterError("Use the filter name shown in the list, without .filter.")
        if confirmed is not True:
            raise FilterError("Confirm filter deletion.")
        path = self.resolve_local(name, exact=True)
        if path is None:
            raise FileNotFoundError(f"No local filter named {name!r}.")
        compiles, bases = self.filter_users(path)
        if compiles:
            raise HTTPException(409, f"Profile {compiles[0]} compiles this filter. Delete the profile instead.")
        if bases:
            raise HTTPException(409, f"Profile {bases[0]} uses this filter as its base filter. Change that profile's base first.")
        with _recover_files([path], [self.store._backup_dir(path.stem)]):
            return self.store.delete(path.stem, path=path)

    @_serial_filter_write
    def delete(self, name, confirmed, delete_filter=False):
        name = _check_name(name)
        plan = self.profile(name)
        if confirmed is not True:
            raise FilterError("Confirm profile deletion.")
        if not isinstance(delete_filter, bool):
            raise FilterError("deleteFilter must be true or false.")
        history = self.history_path(name)
        archive = history.with_name(f"{history.stem}.deleted-{uuid4().hex}.json")
        output = plan.get("output") or plan["name"]
        compiled = self.compiled_filter(plan) if delete_filter else None
        if compiled is not None:
            compiles, bases = self.filter_users(compiled, ignore=plan["name"])
            if compiles:
                raise HTTPException(409, "Another profile compiles the same filter.")
            if bases:
                raise HTTPException(409, f"Profile {bases[0]} uses this filter as its base filter. "
                                         "Keep the filter or change that profile's base first.")
        files = [self.plans._path(name), history, archive, *([compiled] if compiled else [])]
        backups = [self.store._backup_dir(compiled.stem)] if compiled else []
        with _recover_files(files, backups):
            if history.exists():
                _replace(archive, history.read_bytes())
                _remove(history)
            # The backup path stays on the server; the web response only names the profile.
            result = {"deleted": self.plans.delete(name)["deleted"]}
            if compiled is not None:
                self.store.delete(compiled.stem, path=compiled)
                result["filterDeleted"] = compiled.stem
            return result

    @_serial_filter_write
    def rename(self, name, new_name):
        """Rename a profile with its policy history and compiled filter."""
        name = _check_name(name)
        plan = self.profile(name)
        if not isinstance(new_name, str):
            raise FilterError("A new profile name is required.")
        new_name = self.available_name(new_name)
        source = self.plans._path(name)
        stored = json.loads(source.read_text(encoding="utf-8"))
        output = plan.get("output") or plan["name"]
        compiled = self.compiled_filter(plan)
        dependents = []
        if compiled is not None:
            compiles, dependents = self.filter_users(compiled, ignore=plan["name"])
            if compiles:
                raise HTTPException(409, "Another profile compiles the same filter.")
        history = self.history_path(name)
        copies = [(history, self.history_path(new_name), history.read_bytes() if history.exists() else None)]
        new_filter = self.store._local(new_name)
        if compiled is not None:
            original = compiled.read_bytes()
            # The generated header names the profile.
            old_header = f"# Generated by poe2-agent from the filter plan '{plan['name']}' on ".encode()
            lines = original.split(b"\n")
            for index, line in enumerate(lines[:10]):
                if line.startswith(old_header):
                    lines[index] = f"# Generated by poe2-agent from the filter plan '{new_name}' on ".encode() + line[len(old_header):]
                    break
            text = b"\n".join(lines)
            copies.append((compiled, new_filter, text))
        target = self.plans._path(new_name)
        if any(new.exists() for _, new, _ in copies):
            raise HTTPException(409, "Saved history already uses that name.")
        rebased = [(self.plans._path(other), json.loads(self.plans._path(other).read_text(encoding="utf-8")))
                   for other in dependents]
        files = [source, target, *(path for old, new, _ in copies for path in (old, new)), *(path for path, _ in rebased)]
        # New files are written first and old ones removed last, so an interruption leaves
        # either the old profile intact or both profiles, never a profile without its files.
        # Modification times are kept so compiled filters do not look stale or reloaded.
        with _recover_files(files):
            for old, new, data in copies:
                if data is not None:
                    stat = old.stat()
                    _replace(new, data)
                    os.utime(new, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            stat = source.stat()
            _replace(target, json.dumps({**stored, "name": new_name, "output": new_name}, indent=2).encode())
            os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            for path, document in rebased:
                stat = path.stat()
                _replace(path, json.dumps({**document, "base": new_name}, indent=2).encode())
                os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            _remove(source)
            for old, _, data in copies:
                if data is not None:
                    _remove(old)
        backups = self.store._backup_dir(output)
        if compiled is not None and backups.is_dir() and not backups.is_symlink():
            with suppress(OSError):
                if not self.store._backup_dir(new_name).exists():
                    backups.rename(self.store._backup_dir(new_name))
        result = {"renamed": name, "name": new_name, **({"rebased": dependents} if dependents else {})}
        if compiled is not None:
            result["inGame"] = f"Select {new_name} in Options → Game → Item Filter."
        return result

    def wanted_change(self, plan, current, body):
        entries = list(current.get("wanted", []))
        if "remove" in body:
            index = body["remove"]
            if type(index) is not int or not 0 <= index < len(entries) or body.get("entry") != entries[index]:
                raise HTTPException(409, "The wanted list changed. Open it again.")
            entries.pop(index)
        else:
            entry = body.get("add")
            if isinstance(entry, dict) and not {"base", "class", "unique", "currency"}.intersection(entry):
                raise FieldError([{"path": ["wanted", 0, "class"], "message": "Choose an item class or base."}])
            _validate("policy", {**current, "wanted": [entry]})
            if "base" in entry and entry["base"] not in self.store.game.base_names:
                raise FieldError([{"path": ["wanted", 0, "base"], "message": "Choose a base from the game data."}])
            if "class" in entry and entry["class"] not in self.store.game.class_names:
                raise FieldError([{"path": ["wanted", 0, "class"], "message": "Choose an item class from the game data."}])
            entries.append(entry)
        return {**current, "wanted": entries}

    def policy_paths(self, name):
        shared = self.plans.dir / self.plans.SHARED_FILE
        profiles = [self.plans._path(name)] if name is not None else list(self.plans.dir.glob("*.json"))
        return {shared, self.history_path(name), *profiles}

    def prepare(self, body, mode, *, details=True):
        self.store.game = game_items()
        supplied = body.get("profile")
        if supplied is not None and not isinstance(supplied, str):
            raise FilterError("A profile name is required.")
        creating = mode == "campaign-setup" and supplied is None
        if creating:
            name = self.setup_name(body.get("newName"))
        else:
            name = _check_name(supplied) if supplied is not None else None
        scope = None if mode == "mapping-setup" or creating else name
        policy_paths = self.policy_paths(scope)
        if name is not None:
            policy_paths.update(self.policy_paths(name))
        inputs = {path: _file_hash(path) for path in policy_paths}
        plan = self.profile(name) if name is not None and not creating else None
        if plan and _check_name(plan["name"]).casefold() != name.casefold():
            raise FilterError("The saved plan name does not match its file.")
        if plan and "baseFilter" in body:
            plan = {**plan, "base": self.choose_base(body)}
        old_shared = self.plans.shared_policy()
        settings_notes = list(self.plans.migration_notes)
        new_shared = old_shared
        updates = {}
        candidate = body.get("document")
        current = plan["policy"] if plan else None
        if mode == "wanted":
            if not plan:
                raise FilterError("Choose a profile for the wanted list.")
            candidate = self.wanted_change(plan, current, body)
        elif mode == "undo":
            version = body.get("version")
            entry = next((entry for entry in self.history(name) if entry.get("reason") != "price refresh"
                          and version in (None, entry["id"])), None)
            if not entry:
                raise HTTPException(404, "No saved policy version found.")
            candidate = entry["document"]
        else:
            base = current if name and mode != "mapping-setup" else old_shared
            required = mode == "mapping-setup" or (mode == "campaign-setup" and not creating)
            if (required and "baseDocument" not in body) or ("baseDocument" in body and body["baseDocument"] != base):
                message = "The saved settings differ from the draft's starting settings."
                if required:
                    raise StaleSetupBase(message)
                raise HTTPException(409, "These settings changed. Open the editor again.")

        if scope is None and not creating:
            _validate("shared", candidate)
            new_shared = loot_policy.merge_shared(loot_policy.default_shared_policy(), candidate)
            updates[None] = (old_shared, new_shared)
        if name is not None:
            if mode == "mapping-setup":
                if "baseProfile" not in body or body["baseProfile"] != current:
                    raise StaleSetupBase("The saved profile differs from the draft's starting profile.")
                candidate = body.get("profileDocument")
            if mode != "mapping-setup" or "profileDocument" in body:
                try:
                    _validate("policy", candidate)
                except FieldError as exc:
                    if mode == "mapping-setup":
                        raise FieldError([{**issue, "path": ["profile", *issue["path"]]} for issue in exc.issues]) from exc
                    raise
                updates[name] = (current, candidate)

        if plan and "baseFilter" in body and name not in updates:
            updates[name] = (current, current)
        if creating:
            plan = new_plan(name, "empty", base=self.choose_base(body))
            profiles = [plan]
        elif plan is not None and scope is not None:
            profiles = [plan]
        else:
            profiles = [p for p in self.plans.all() if "policy" in p]
        ladder = self.stage.ladder() if profiles else None
        if ladder:
            for target, (_, document) in updates.items():
                try:
                    _validate_milestones(document, Milestones(ladder, plan.get("milestones") if target and plan else None))
                except FieldError as exc:
                    if target and mode == "mapping-setup":
                        raise FieldError([{"path": ["profile", *issue["path"]], "message": issue["message"]}
                                          for issue in exc.issues]) from exc
                    raise
        reports, writes = [], {}
        output_keys = set()
        bases = {}
        for before in profiles:
            proposed = updates.get(before["name"])
            after = {**before, "policy": proposed[1]} if proposed else before
            if plan and before["name"] == plan["name"]:
                after = {**after, "base": plan.get("base")}
            path = checked_output(self.store, after)
            if path.name.casefold() in output_keys:
                raise FilterError("More than one profile writes the same filter.")
            output_keys.add(path.name.casefold())
            inputs.setdefault(path, _file_hash(path))
            if after.get("base"):
                base, kind = self.store.resolve(after["base"])
                bases[after["base"]] = base, kind
                inputs.setdefault(base, _file_hash(base))
            output = after.get("output") or after["name"]
            try:
                if details:
                    report, compiled, block_count = compile_change(self.store, ladder, before, after, old_shared, new_shared,
                                                       per_act=mode == "campaign-setup",
                                                       quick_mapping=mode == "mapping-setup",
                                                       settings_notes=settings_notes)
                    reports.append(report)
                else:
                    compiler = PlanCompiler(self.store, ladder, shared_policy=new_shared, settings_notes=settings_notes)
                    built = compiler.build(after)
                    compiled = built[0].render()
                    report = compiler.compile_built(after, built, text=compiled,
                                                    mapping_coverage=mode not in ("campaign-setup", "mapping-setup"))
                    block_count = report["blocks"]
            except FilterError as exc:
                if mode in ("campaign-setup", "mapping-setup"):
                    prefix = ("profile",) if mode == "mapping-setup" and proposed else ()
                    issue = _policy_issue(exc, prefix)
                    if len(issue["path"]) > len(prefix):
                        raise FieldError([issue]) from exc
                raise
            writes[path] = (output, compiled, block_count)
        fingerprint = [_preview_request(body, mode), updates.get(None), updates.get(name) if name is not None else None,
                       {str(path): digest for path, digest in inputs.items()},
                       {str(path): compiled for path, (_, compiled, _) in writes.items()}]
        token = hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()
        preview = {"token": token, "profiles": reports}
        if details and mode == "mapping-setup":
            preview["keepSearch"] = keep_preview(new_shared)
        return preview, scope, name, plan, creating, updates, writes, policy_paths, inputs, bases

    @_serial_filter_write
    def apply(self, prepared, token, *, cached=False):
        preview, scope, name, plan, creating, updates, writes, policy_paths, inputs, bases = prepared
        current_paths = self.policy_paths(scope)
        if name is not None:
            current_paths.update(self.policy_paths(name))
        if (token != preview["token"] or current_paths != policy_paths
                or any(_file_hash(path) != digest for path, digest in inputs.items())
                or any(self.store.resolve(base) != source for base, source in bases.items())):
            if cached:
                return None
            raise HTTPException(409, "The filter or settings changed. Preview the change again.")
        for path, (output, _, _) in writes.items():
            if checked_output(self.store, {"output": output}) != path:
                raise HTTPException(409, "The filter output changed. Preview the change again.")
        if creating:
            self.setup_name(name)
        backup_dirs = [self.store._backup_dir(output) for output, _, _ in writes.values()]
        paths = [*writes]
        for target in updates:
            paths.append(self.plans._path(target) if target else self.plans.dir / self.plans.SHARED_FILE)
            paths.append(self.history_path(target))
        with _recover_files(paths, backup_dirs):
            for target, (current, candidate) in updates.items():
                if current == candidate and (target is None or self.plans.get(target).get("base") == (plan or {}).get("base")):
                    continue
                if current is not None and current != candidate:
                    self.record(target, current, self.history(target))
                if target is None:
                    self.plans.replace_shared_policy(candidate)
                else:
                    self.plans.save({**(plan or new_plan(target, "empty")), "name": target, "policy": candidate})
            for output, compiled, block_count in writes.values():
                self.store.write(output, compiled, "compile loot policy from Desk", block_count=block_count)
        outputs = [output for output, _, _ in writes.values()]
        for output in outputs:
            with suppress(OSError):
                self.store.prune_backups(output)
        if creating:
            created = self.stage.plan_summary(plan, None)
            return {"outputs": outputs, "createdProfile": created,
                    "inGame": f"Select {created['output']} in Options → Game → Item Filter."}
        return {"outputs": outputs,
                "inGame": "Reload the filter in Options → Game → Item Filter." if outputs else "Shared settings saved."}


def manager_routes(companion, write, read_body):
    auth = FilterWriteAuth()
    prefill = BuildPrefill()
    compiled_previews = OrderedDict()

    def build_preview(desk, body, mode):
        dependencies = _compile_dependencies()
        prepared = desk.prepare(body, mode)
        preview, scope, *rest = prepared
        token = preview["token"] + "." + uuid4().hex
        with companion.previews.lock:
            if dependencies == _compile_dependencies():
                now = time.monotonic()
                for expired in [key for key, entry in compiled_previews.items() if entry[0] <= now]:
                    del compiled_previews[expired]
                compiled_previews[token] = (now + PREVIEW_CACHE_SECONDS,
                                            _preview_request(body, mode), dependencies,
                                            ({"token": preview["token"]}, scope, *rest))
                compiled_previews.move_to_end(token)
                if len(compiled_previews) > PREVIEW_CACHE_LIMIT:
                    compiled_previews.popitem(last=False)
        return {**preview, "token": token}, scope

    def manager():
        return FilterManager(companion.filter_stage)

    def loaded():
        tracker = companion.tracker
        return companion.filter_stage.loaded(tracker.last_filter, tracker.game_start)

    async def endpoint(request, action):
        desk = manager()
        method = request.method
        params = request.path_params
        try:
            if "name" in params:
                params = {**params, "name": _check_name(params["name"])}
            if method in {"GET", "HEAD"}:
                if action == "setup-build":
                    return JSONResponse({"build": await asyncio.to_thread(prefill.load, desk.store.game)})
                if action == "setup-uniques":
                    rows = await asyncio.to_thread(filter_setup.unique_catalogue)
                    return JSONResponse({"ready": rows is not None,
                                         "uniques": filter_setup.chance_uniques(rows or [], desk.store.game)})
                if action == "setup":
                    flow = params["flow"]
                    if flow not in ("campaign", "mapping"):
                        raise HTTPException(404, "Unknown setup.")
                    name = request.query_params.get("profile")
                    active = desk.profile(_check_name(name)) if name is not None else desk.stage.active_profile(loaded())
                    return JSONResponse(await asyncio.to_thread(setup_options, desk, flow, active, prefill))
                if action == "schema":
                    return JSONResponse({
                        "schemas": loot_policy_schema.export_schemas(), "defaults": loot_policy.default_shared_policy(),
                        "signal": loot_policy_styles.style_ladder(),
                        "presets": PRESETS, "baseFilters": desk.base_options,
                        "profileWaystoneOverrides": loot_policy.SETUP_PROFILE_WAYSTONE_OVERRIDES,
                    })
                if action == "profiles":
                    selection = loaded()
                    active = desk.stage.active_profile(selection)
                    names = {p["name"] for p in desk.plans.all() if "policy" in p}
                    profiles = [p for p in desk.stage.plan_summaries(selection) if p["name"] in names]
                    running = companion.game_process.running()
                    for profile in profiles:
                        profile["load"] = desk.stage.load_status(profile["output"], selection, companion.tracker.game_start)
                        if running is False or (running is None and not companion.tracker.is_running()):
                            profile["needsReload"] = False
                            if profile["load"] and "needsReload" in profile["load"]:
                                profile["load"]["needsReload"] = False
                        if profile["selected"]:
                            profile["staleReason"] = desk.stage.stale_reason(profile["name"], profile["compiledAt"], profile["output"])
                    response = {"active": active["name"] if active else None, "profiles": profiles,
                                "onlineError": desk.stage.online_error(companion.tracker.last_filter)}
                    return JSONResponse(response)
                if action == "base":
                    return JSONResponse(await asyncio.to_thread(lambda: BaseUpdater().status()))
                if action == "filters":
                    return JSONResponse(desk.local_filters(loaded()))
                if action == "options":
                    item_class = request.query_params.get("class")
                    milestones = ["maps", *(f"waystone:{tier}" for tier in range(1, MAX_WAYSTONE_TIER + 1))]
                    with suppress(OSError):
                        milestones[:0] = [f"act:{act['act']}" for act in desk.stage.ladder().acts() if act["act"] > 0]
                    return JSONResponse({"classes": sorted(desk.store.game.class_names), "milestones": milestones,
                                         "bases": sorted({b["name"] for b in desk.store.game.bases
                                                          if not item_class or b["itemClass"] == item_class})})
                name = params.get("name") or request.query_params.get("profile")
                plan = desk.profile(name) if name is not None else None
                if action == "history":
                    return JSONResponse({"versions": desk.history(name)})
                if action == "wanted":
                    return JSONResponse({"wanted": plan["policy"].get("wanted", [])})
                return JSONResponse({"document": plan["policy"] if plan else desk.plans.shared_policy(),
                                     "baseFilter": plan.get("base") if plan else None})

            if action not in ("preview", "keep-preview", "base-preview"):
                auth.check(request)
            body = await read_body(request)
            if action.startswith("base-"):
                base, source, token = (body.get(key) for key in ("base", "source", "token"))
                if any(value is not None and not isinstance(value, str) for value in (base, source, token)):
                    raise FilterError("base, source and token must be text.")

                def change_base():
                    updater = BaseUpdater(desk.stage.ladder())
                    if action == "base-preview":
                        return updater.preview(base, source)
                    change = (updater.prepare_undo(base) if action == "base-undo" else
                              updater.prepare_update(token or "", base, source, allow_older=body.get("allowOlder") is True))
                    with companion.previews.lock:
                        return updater.commit(change)

                result = await asyncio.to_thread(change_base)
                return JSONResponse(result) if action == "base-preview" else write(lambda: result)
            if action == "keep-preview":
                document = body.get("document")
                _validate("shared", document)
                return JSONResponse(await asyncio.to_thread(keep_preview, document))
            if action == "profiles":
                return write(lambda: desk.new(body))
            if action == "profile":
                with companion.previews.lock:
                    return write(lambda: desk.delete(params["name"], body.get("confirm"),
                                                     body.get("deleteFilter", False)))
            if action == "filter":
                with companion.previews.lock:
                    return write(lambda: desk.delete_filter(request.path_params["name"], body.get("confirm")))
            if action == "rename":
                with companion.previews.lock:
                    if companion.previews.editing(params["name"]):
                        raise HTTPException(409, "Finish or cancel the open preview before renaming.")
                    return write(lambda: desk.rename(params["name"], body.get("newName")))
            mode = action if action in ("undo", "wanted") else body.get("mode", "edit")
            if mode not in ("edit", "undo", "wanted", "campaign-setup", "mapping-setup"):
                raise FilterError("Unknown change type.")
            if action == "wanted":
                body["profile"] = params["name"]
            if action == "preview" and method == "DELETE":
                token = body.get("token")
                if isinstance(token, str):
                    with companion.previews.lock:
                        compiled_previews.pop(token, None)
                    companion.previews.release(token)
                return JSONResponse({})
            if action == "preview":
                pending = uuid4().hex
                profile = body.get("profile") if mode != "mapping-setup" else None
                companion.previews.hold(pending, _name_stem(profile) if isinstance(profile, str) else None)
                try:
                    preview, normalized = await asyncio.to_thread(build_preview, desk, body, mode)
                    companion.previews.hold(preview["token"], normalized)
                    return JSONResponse(preview)
                finally:
                    companion.previews.release(pending)
            token = body.get("token")
            if not isinstance(token, str):
                raise HTTPException(409, "Preview the change before applying it.")
            def apply_change():
                previews = companion.previews
                fingerprint = token.partition(".")[0]
                with previews.lock:
                    if not previews.valid(token):
                        raise HTTPException(409, "The filter or settings changed. Preview the change again.")
                    entry = compiled_previews.get(token)
                    if entry:
                        expires, request_key, dependencies, prepared = entry
                        if expires <= time.monotonic():
                            compiled_previews.pop(token)
                        elif request_key == _preview_request(body, mode) and dependencies == _compile_dependencies():
                            result = desk.apply(prepared, fingerprint, cached=True)
                            if result is not None:
                                compiled_previews.pop(token)
                                previews.consume(token)
                                return result
                dependencies = _compile_dependencies()
                prepared = desk.prepare(body, mode, details=False)
                with previews.lock:
                    if not previews.valid(token):
                        raise HTTPException(409, "The filter or settings changed. Preview the change again.")
                    if dependencies != _compile_dependencies():
                        raise HTTPException(409, "Prices or game data changed while saving. Preview again to apply.")
                    result = desk.apply(prepared, fingerprint)
                    compiled_previews.pop(token, None)
                    previews.consume(token)
                    return result

            result = await asyncio.to_thread(apply_change)
            return write(lambda: result)
        except StaleSetupBase as exc:
            return JSONResponse({"error": exc.detail, "code": "stale-base"}, status_code=exc.status_code)
        except HTTPException as exc:
            return JSONResponse({"error": exc.detail}, status_code=exc.status_code, headers=exc.headers)
        except FieldError as exc:
            return JSONResponse({"error": str(exc), "fields": exc.issues}, status_code=422)
        except (FilterError, CompileError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=409 if isinstance(exc, BaseChanged) else 422)
        except FileNotFoundError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)
        except OSError:
            return JSONResponse({"error": "The plan or filter store could not be accessed."}, status_code=503)

    def route(path, action, methods):
        async def handle(request):
            return await endpoint(request, action)

        return Route(PREFIX + path, handle, methods=methods)

    return [
        route("/schema", "schema", ["GET"]),
        route("/setup/campaign/build", "setup-build", ["GET"]),
        route("/setup/uniques", "setup-uniques", ["GET"]),
        route("/setup/{flow:str}", "setup", ["GET"]),
        route("/keep-preview", "keep-preview", ["POST"]),
        route("/profiles", "profiles", ["GET", "POST"]),
        route("/profiles/{name:str}", "profile", ["GET", "DELETE"]),
        route("/profiles/{name:str}/wanted", "wanted", ["GET", "POST"]),
        route("/profiles/{name:str}/rename", "rename", ["POST"]),
        route("/filters", "filters", ["GET"]),
        route("/filters/{name:str}", "filter", ["DELETE"]),
        route("/base", "base", ["GET"]),
        route("/base/preview", "base-preview", ["POST"]),
        route("/base/update", "base-update", ["POST"]),
        route("/base/undo", "base-undo", ["POST"]),
        route("/shared", "shared", ["GET"]),
        route("/options", "options", ["GET"]),
        route("/preview", "preview", ["POST", "DELETE"]),
        route("/apply", "apply", ["POST"]),
        route("/history", "history", ["GET"]),
        route("/undo", "undo", ["POST"]),
    ]
