"""Profile editing API for the companion Desk."""

import asyncio
import hashlib
import json
import os
import re
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from .. import loot_policy, loot_policy_schema, loot_policy_styles
from ..filter_store import FilterStore, Milestones, PlanCompiler, PlanStore, _check_name, _name_stem, new_plan
from ..filters import FilterError
from ..library import MAX_WAYSTONE_TIER
from .filter_auth import FilterWriteAuth
from .filter_preview import checked_output, compile_change

HISTORY_LIMIT = 10
PRESETS = {"storm-caster": "Storm caster", "mapping": "Mapping"}
PREFIX = "/api/filter"


def _replace(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(data)
            file.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


@contextmanager
def _recover_files(paths, backup_dirs=()):
    """Restore the settings, output and backups if a later write fails."""
    if any(folder.is_symlink() for folder in backup_dirs):
        raise FilterError("A managed backup directory is a symbolic link.")
    original_dirs = {folder: set(folder.glob("*")) for folder in backup_dirs}
    tracked = set(paths) | {folder / "index.json" for folder in backup_dirs}
    originals = {}
    for path in tracked:
        if path.is_symlink():
            raise FilterError("A managed file is a symbolic link.")
        if path.exists():
            stat = path.stat()
            originals[path] = (path.read_bytes(), stat.st_atime_ns, stat.st_mtime_ns)
    try:
        yield
    except Exception:
        created = set().union(*(set(folder.glob("*")) - files for folder, files in original_dirs.items()))
        for path in tracked | created:
            if path not in originals:
                path.unlink(missing_ok=True)
            else:
                data, atime, mtime = originals[path]
                if not path.exists() or path.read_bytes() != data or path.stat().st_mtime_ns != mtime:
                    _replace(path, data)
                    os.utime(path, ns=(atime, mtime))
        raise


class FieldError(FilterError):
    def __init__(self, issues):
        super().__init__("Check the highlighted settings.")
        self.issues = issues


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
        match = re.match(r"^(?:policy|shared)([\w.\[\]]*)(?:\s+|:)", str(exc))
        path = re.findall(r"\w+", match[1]) if match else []
        raise FieldError([{"path": path, "message": str(exc)}]) from exc


def _validate_milestones(document, milestones, path=()):
    if isinstance(document, list):
        for index, value in enumerate(document):
            _validate_milestones(value, milestones, (*path, index))
    elif isinstance(document, dict):
        for key, value in document.items():
            field = (*path, key)
            if key in {"from", "to", "hide_from", "quiet_from"} and isinstance(value, str):
                try:
                    milestones.level(value)
                except FilterError as exc:
                    raise FieldError([{"path": list(field), "message": str(exc)}]) from exc
            else:
                _validate_milestones(value, milestones, field)


def _file_hash(path):
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except FileNotFoundError:
        return None


class FilterManager:
    def __init__(self, stage):
        self.stage = stage
        self.plans = PlanStore()
        self.store = FilterStore(defer_pruning=True)

    def profile(self, name):
        if not isinstance(name, str):
            raise FilterError("A profile name is required.")
        plan = self.plans.get(_check_name(name))
        if "policy" not in plan:
            raise FileNotFoundError(f"{name!r} has no loot profile.")
        return plan

    def new(self, body):
        name, source, preset = body.get("name"), body.get("source"), body.get("preset")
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
        if source is not None:
            self.profile(source)
            return self.plans.copy_profile(source, name)
        if not isinstance(preset, str) or preset not in PRESETS:
            raise FilterError("Choose a loot profile preset.")
        plan = new_plan(name, preset if preset == "storm-caster" else "empty")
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

    def delete(self, name, confirmed):
        name = _check_name(name)
        self.profile(name)
        if confirmed is not True:
            raise FilterError("Confirm profile deletion.")
        history = self.history_path(name)
        archive = history.with_name(f"{history.stem}.deleted-{uuid4().hex}.json")
        from .price_refresh import state_path

        refresh = state_path(self.plans, name)
        with _recover_files((self.plans._path(name), history, archive, refresh)):
            refresh.unlink(missing_ok=True)
            if history.exists():
                history.rename(archive)
            return self.plans.delete(name)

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
        supplied = body.get("profile")
        if supplied is not None and not isinstance(supplied, str):
            raise FilterError("A profile name is required.")
        name = _check_name(supplied) if supplied is not None else None
        policy_paths = self.policy_paths(name)
        inputs = {path: _file_hash(path) for path in policy_paths}
        plan = self.profile(name) if name is not None else None
        if plan and _check_name(plan["name"]).casefold() != name.casefold():
            raise FilterError("The saved plan name does not match its file.")
        old_shared = self.plans.shared_policy()
        current = plan["policy"] if plan else old_shared
        history = self.history(name)
        if mode == "wanted":
            if not plan:
                raise FilterError("Choose a profile for the wanted list.")
            candidate = self.wanted_change(plan, current, body)
        elif mode == "undo":
            version = body.get("version")
            entry = next((entry for entry in history if entry.get("reason") != "price refresh"
                          and version in (None, entry["id"])), None)
            if not entry:
                raise HTTPException(404, "No saved policy version found.")
            candidate = entry["document"]
        else:
            if "baseDocument" in body and body["baseDocument"] != current:
                raise HTTPException(409, "These settings changed. Open the editor again.")
            candidate = body.get("document")
        _validate("policy" if plan else "shared", candidate)
        new_shared = old_shared if plan else loot_policy.merge_shared(loot_policy.default_shared_policy(), candidate)
        if not plan:
            candidate = new_shared
        profiles = [plan] if plan else [p for p in self.plans.all() if "policy" in p]
        ladder = self.stage.ladder() if profiles else None
        if ladder:
            _validate_milestones(candidate, Milestones(ladder, plan.get("milestones") if plan else None))
        reports, writes = [], {}
        output_keys = set()
        for before in profiles:
            after = {**before, "policy": candidate} if plan else before
            path = checked_output(self.store, after)
            if path.name.casefold() in output_keys:
                raise FilterError("More than one profile writes the same filter.")
            output_keys.add(path.name.casefold())
            inputs.setdefault(path, _file_hash(path))
            if after.get("base"):
                base, _ = self.store.resolve(after["base"])
                inputs.setdefault(base, _file_hash(base))
            output = after.get("output") or after["name"]
            if details:
                report, compiled = compile_change(self.store, ladder, before, after, old_shared, new_shared)
                reports.append(report)
            else:
                compiler = PlanCompiler(self.store, ladder, shared_policy=new_shared)
                built = compiler.build(after)
                compiler.compile_built(after, built)
                compiled = built[0].render()
            writes[path] = (output, compiled)
        fingerprint = [candidate, {str(path): digest for path, digest in inputs.items()},
                       {str(path): compiled for path, (_, compiled) in writes.items()}]
        token = hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()
        return {"token": token, "profiles": reports}, name, plan, current, candidate, history, writes, policy_paths, inputs

    def apply(self, prepared, token):
        preview, name, plan, current, candidate, history, writes, policy_paths, inputs = prepared
        if (token != preview["token"] or self.policy_paths(name) != policy_paths
                or any(_file_hash(path) != digest for path, digest in inputs.items())):
            raise HTTPException(409, "The filter or settings changed. Preview the change again.")
        policy_path = self.plans._path(name) if plan else self.plans.dir / self.plans.SHARED_FILE
        backup_dirs = [self.store._backup_dir(output) for output, _ in writes.values()]
        paths = [policy_path, self.history_path(name), *writes]
        with _recover_files(paths, backup_dirs):
            if current != candidate:
                self.record(name, current, history)
                if plan:
                    self.plans.save({**plan, "name": name, "policy": candidate})
                else:
                    self.plans.replace_shared_policy(candidate)
            for name, compiled in writes.values():
                self.store.write(name, compiled, "compile loot policy from Desk")
        outputs = [output for output, _ in writes.values()]
        for output in outputs:
            with suppress(OSError):
                self.store.prune_backups(output)
        return {"outputs": outputs,
                "inGame": ("Reload the filter in Options > Game > Item Filter. If this is a new profile, "
                           "select its filter there.") if outputs else "Shared settings saved."}


def manager_routes(companion, write, read_body):
    auth = FilterWriteAuth()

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
                if action == "schema":
                    return JSONResponse({
                        "schemas": loot_policy_schema.export_schemas(), "defaults": loot_policy.default_shared_policy(),
                        "signal": {"levels": loot_policy_styles.LEVELS, "categories": loot_policy_styles.CATEGORIES,
                                   "rarities": loot_policy_styles.RARITY_COLOURS},
                        "presets": PRESETS,
                    })
                if action == "profiles":
                    selection = loaded()
                    active = desk.stage.active_profile(selection)
                    from .price_refresh import read_state

                    names = {p["name"] for p in desk.plans.all() if "policy" in p}
                    profiles = [p for p in desk.stage.plan_summaries(selection) if p["name"] in names]
                    for profile in profiles:
                        refresh = read_state(desk.plans, profile["name"])
                        if ("filterHash" in refresh
                                and refresh["filterHash"] == _file_hash(desk.store._local(profile["output"]))):
                            profile["priceRefresh"] = {
                                key: refresh[key] for key in ("time", "count", "changes", "lastRun", "lastError", "lastSkip", "marginRestarted")
                                if key in refresh
                            }
                        if profile["selected"]:
                            profile["staleReason"] = desk.stage.stale_reason(profile["name"], profile["compiledAt"], profile["output"])
                    response = {"active": active["name"] if active else None, "profiles": profiles}
                    if error := companion.economy_snapshotter.last_error:
                        response["snapshotError"] = error
                    return JSONResponse(response)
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
                return JSONResponse({"document": plan["policy"] if plan else desk.plans.shared_policy()})

            if action != "preview":
                auth.check(request)
            body = await read_body(request)
            if action == "profiles":
                return write(lambda: desk.new(body))
            if action == "profile":
                with companion.price_previews.lock:
                    return write(lambda: desk.delete(params["name"], body.get("confirm")))
            mode = body.get("mode", "edit") if action == "preview" else action if action in ("undo", "wanted") else "edit"
            if mode not in ("edit", "undo", "wanted"):
                raise FilterError("Unknown change type.")
            if action == "wanted":
                body["profile"] = params["name"]
            if action == "preview" and method == "DELETE":
                token = body.get("token")
                if isinstance(token, str):
                    companion.price_previews.release(token)
                return JSONResponse({})
            if action == "preview":
                pending = uuid4().hex
                profile = body.get("profile")
                companion.price_previews.hold(pending, _name_stem(profile) if isinstance(profile, str) else None)
                try:
                    preview, normalized, *_ = await asyncio.to_thread(desk.prepare, body, mode)
                    companion.price_previews.hold(preview["token"], normalized)
                    return JSONResponse(preview)
                finally:
                    companion.price_previews.release(pending)
            token = body.get("token")
            if not isinstance(token, str):
                raise HTTPException(409, "Preview the change before applying it.")
            prepared = await asyncio.to_thread(desk.prepare, body, mode, details=False)
            with companion.price_previews.lock:
                response = write(lambda: desk.apply(prepared, token))
            companion.price_previews.release(token)
            return response
        except HTTPException as exc:
            return JSONResponse({"error": exc.detail}, status_code=exc.status_code, headers=exc.headers)
        except FieldError as exc:
            return JSONResponse({"error": str(exc), "fields": exc.issues}, status_code=422)
        except FilterError as exc:
            return JSONResponse({"error": str(exc)}, status_code=422)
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
        route("/profiles", "profiles", ["GET", "POST"]),
        route("/profiles/{name:str}", "profile", ["GET", "DELETE"]),
        route("/profiles/{name:str}/wanted", "wanted", ["GET", "POST"]),
        route("/shared", "shared", ["GET"]),
        route("/options", "options", ["GET"]),
        route("/preview", "preview", ["POST", "DELETE"]),
        route("/apply", "apply", ["POST"]),
        route("/history", "history", ["GET"]),
        route("/undo", "undo", ["POST"]),
    ]
