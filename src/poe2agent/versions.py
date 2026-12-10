"""Versions of Path of Building and the RePoE game data, kept side by side.

A version pairs one PoB commit with one RePoE download. Each new version gets its own PoB git
worktree (made from the shared clone at pob2/, so git objects are stored once) and its own
RePoE directory under versions/<id>/. Old versions stay on disk until pruned, so a build can be
compared across a patch and the previous version can be reactivated if a new PoB misbehaves.

The registry versions.json records every version and which one is active; paths.py reads it.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import gamedata, install, paths
from ._lock import file_lock
from .bridge import BridgeError, PobBridge


class DataVersionError(RuntimeError):
    """A requested change to the installed versions failed."""


def _git(*args: str, cwd: Path) -> str:
    result = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise DataVersionError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def _pob_version_from_manifest(text: str) -> str | None:
    match = re.search(r'<Version number="([^"]+)"', text)
    return match.group(1) if match else None


def _latest_tree_version(text: str) -> str | None:
    match = re.search(r"treeVersionList\s*=\s*\{([^}]*)\}", text)
    if not match:
        return None
    versions = re.findall(r'"([^"]+)"', match.group(1))
    return versions[-1] if versions else None


def describe_pob(pob: Path) -> dict[str, Any]:
    info: dict[str, Any] = {"path": str(pob)}
    manifest = pob / "manifest.xml"
    info["pobVersion"] = _pob_version_from_manifest(manifest.read_text(encoding="utf-8")) if manifest.is_file() else None
    versions_lua = pob / "src" / "GameVersions.lua"
    info["treeVersion"] = _latest_tree_version(versions_lua.read_text(encoding="utf-8")) if versions_lua.is_file() else None
    try:
        info["commit"] = _git("rev-parse", "HEAD", cwd=pob)
        info["commitDate"] = _git("log", "-1", "--format=%cs", cwd=pob)
    except (RuntimeError, FileNotFoundError):
        info["commit"] = info["commitDate"] = None
    return info


def make_id(pob_version: str | None, commit: str | None, game_version: str | None) -> str:
    return f"pob{pob_version or 'unknown'}-{(commit or 'unknown')[:7]}-game{game_version or 'unknown'}"


# Registry -------------------------------------------------------------------------


def load_registry() -> dict[str, Any]:
    try:
        return json.loads(paths.registry_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"active": None, "versions": {}}


def save_registry(registry: dict[str, Any]) -> None:
    target = paths.registry_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(registry, indent=2), encoding="utf-8")
    temporary.replace(target)


def _entry(version_id: str, pob: Path, repoe: Path) -> dict[str, Any]:
    pob_info = describe_pob(pob)
    return {
        "id": version_id,
        "pob": str(pob),
        "repoe": str(repoe),
        "pobVersion": pob_info["pobVersion"],
        "pobCommit": pob_info["commit"],
        "pobCommitDate": pob_info["commitDate"],
        "treeVersion": pob_info["treeVersion"],
        "gameVersion": gamedata.local_game_version(repoe),
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def _registry_lock(*, blocking: bool = True):
    return file_lock(paths.home() / "versions.lock", blocking=blocking)


def bootstrap() -> dict[str, Any]:
    """Register the original pob2/ and repoe/ install as the first version, once."""
    registry = load_registry()
    if registry["versions"]:
        return registry
    with _registry_lock():
        return _bootstrap()


def _bootstrap() -> dict[str, Any]:
    registry = load_registry()
    if registry["versions"]:
        return registry
    clone, repoe = paths.pob_clone(), paths.home() / "repoe"
    if not (clone / "src" / "Launch.lua").is_file():
        return registry
    pob_info = describe_pob(clone)
    version_id = make_id(pob_info["pobVersion"], pob_info["commit"], gamedata.local_game_version(repoe))
    registry["versions"][version_id] = _entry(version_id, clone, repoe)
    registry["versions"][version_id]["note"] = "Original install; its PoB directory is also the shared clone."
    registry["active"] = version_id
    save_registry(registry)
    return registry


def status() -> dict[str, Any]:
    registry = bootstrap()
    active = registry["versions"].get(registry.get("active") or "")
    overrides = {
        name: value
        for name, value in (("POE2AGENT_POB", paths.pob_dir()), ("POE2AGENT_REPOE", paths.repoe_dir()))
        if active is None or str(value) not in (active["pob"], active["repoe"])
    }
    return {
        "active": active,
        "inUse": {"pob": str(paths.pob_dir()), "repoe": str(paths.repoe_dir())},
        "overriddenByEnvironment": {k: str(v) for k, v in overrides.items()} or None,
        "versions": sorted(registry["versions"], key=lambda v: registry["versions"][v]["created"]),
    }


def list_versions() -> list[dict[str, Any]]:
    registry = bootstrap()
    return [
        {**entry, "active": entry["id"] == registry.get("active")}
        for entry in sorted(registry["versions"].values(), key=lambda e: e["created"])
    ]


def get(version_id: str | None = None) -> dict[str, Any]:
    return _get(bootstrap(), version_id)


def _get(registry: dict[str, Any], version_id: str | None) -> dict[str, Any]:
    version_id = version_id or registry.get("active")
    if version_id == "previous":
        version_id = registry.get("previous")
        if not version_id:
            # A first install has nothing to roll back to; say so instead of naming the version None.
            known = ", ".join(registry["versions"]) or "none"
            raise KeyError(f"There is no previous data version: only one version has been active. Known versions: {known}.")
    entry = registry["versions"].get(version_id or "")
    if entry is None:
        known = ", ".join(registry["versions"]) or "none"
        raise KeyError(f"Unknown data version {version_id!r}. Known versions: {known}.")
    return entry


def use(version_id: str) -> dict[str, Any]:
    with _registry_lock():
        registry = _bootstrap()
        entry = _get(registry, version_id)
        _activate(registry, entry["id"])
        return {"active": entry, "previous": registry.get("previous"), "warnings": version_warnings(entry)}


def _activate(registry: dict[str, Any], version_id: str) -> None:
    if version_id != registry.get("active"):
        registry["previous"], registry["active"] = registry.get("active"), version_id
        save_registry(registry)


def version_warnings(entry: dict[str, Any]) -> list[str]:
    tree, game = entry.get("treeVersion"), entry.get("gameVersion")
    if tree and game:
        tree_patch, game_patch = tree.split("_")[:2], game.split(".")[:2]
        if tree_patch != game_patch:
            relation = "differs from"
            if all(piece.isdecimal() for piece in tree_patch + game_patch):
                if tuple(map(int, tree_patch)) < tuple(map(int, game_patch)):
                    relation = "is older than"
            return [f"PoB's tree patch ({tree.replace('_', '.')}) {relation} the game data patch ({game})."]
    if game is None:
        return ["The installed game data does not identify its game version."]
    return []


# Updating -------------------------------------------------------------------------


def _check_data(repoe: Path) -> dict[str, str]:
    checks = {}
    for name in (*gamedata.REPOE_FILES, "version.json"):
        try:
            value = json.loads((repoe / name).read_bytes())
            expected = list if name == "tags.json" else dict
            if not isinstance(value, expected) or not value:
                raise ValueError(f"expected a nonempty JSON {expected.__name__}")
            checks[name] = "ok"
        except (OSError, ValueError) as exc:
            checks[name] = str(exc)
    return checks


def check(pob: Path | None = None, repoe: Path | None = None) -> dict[str, Any]:
    """Parse the game data and run a small calculation with the candidate PoB."""
    checks = _check_data(repoe if repoe is not None else paths.repoe_dir())
    data_ok = all(result == "ok" for result in checks.values())
    if data_ok:
        try:
            with PobBridge(pob_dir=pob, startup_timeout=20, request_timeout=10) as bridge:
                bridge.call("new_build")
                bridge.call("add_socket_group", text="Spark 20/0 1", makeMain=True)
                result = bridge.call("summary")
                if (result.get("mainSkill") or {}).get("name") != "Spark" or result["offence"].get("TotalDPS", 0) <= 0:
                    raise BridgeError("PoB did not calculate damage for the Spark smoke build")
                checks["PoB calculation"] = "ok"
        except (BridgeError, OSError) as exc:
            checks["PoB calculation"] = str(exc)
    return {"ok": all(result == "ok" for result in checks.values()), "dataOk": data_ok, "checks": checks}


def update(ref: str | None = None, activate: bool = True, force: bool = False) -> dict[str, Any]:
    """Stage and check a candidate before making it available."""
    try:
        with _registry_lock(blocking=False):
            return _update(ref, activate, force)
    except BlockingIOError as exc:
        raise ValueError("Another data update or version change is running. Try again when it finishes.") from exc
    except OSError as exc:
        raise ValueError(f"Data update failed. The version registry was not switched. {exc}") from exc


def _update(ref: str | None, activate: bool, force: bool) -> dict[str, Any]:
    registry = _bootstrap()
    clone = paths.pob_clone()
    if not (clone / ".git").exists():
        install.install_pob(update=False)
    _git("fetch", "--quiet", "--depth", "1", "origin", ref or "HEAD", cwd=clone)
    commit = _git("rev-parse", "FETCH_HEAD", cwd=clone)
    pob_version = _pob_version_from_manifest(_git("show", f"{commit}:manifest.xml", cwd=clone))
    directory = paths.versions_dir()
    directory.mkdir(parents=True, exist_ok=True)
    for leftover in directory.glob(".update-*"):
        _remove_version_files(leftover)
    stage = Path(tempfile.mkdtemp(prefix=".update-", dir=directory))
    target = None
    try:
        gamedata.download(stage / "repoe")
        data_checks = _check_data(stage / "repoe")
        broken = [f"{name}: {status}" for name, status in data_checks.items() if status != "ok"]
        if broken:
            raise ValueError("Invalid RePoE data. The previous data is still active. " + " | ".join(broken))
        game_version = gamedata.local_game_version(stage / "repoe")
        if not game_version:
            raise ValueError("RePoE did not identify its game version. The previous data is still active.")
        version_id = make_id(pob_version, commit, game_version)
        entry = registry["versions"].get(version_id)
        if entry is not None:
            smoke = check(Path(entry["pob"]), Path(entry["repoe"]))
            if activate and (smoke["ok"] or (force and smoke["dataOk"])):
                _activate(registry, version_id)
            return _update_result(registry, entry, smoke, unchanged=True)

        _git("worktree", "add", "--quiet", "--detach", str(stage / "pob2"), commit, cwd=clone)
        smoke = check(stage / "pob2", stage / "repoe")
        entry = _entry(version_id, stage / "pob2", stage / "repoe")
        if not smoke["dataOk"] or (not smoke["ok"] and not force):
            result = _update_result(registry, entry, smoke, unchanged=False)
            result["version"] = {key: value for key, value in entry.items() if key not in {"pob", "repoe"}}
            return result

        target = directory / version_id
        if target.exists():
            _remove_version_files(target)
        target.mkdir()
        _git("worktree", "move", str(stage / "pob2"), str(target / "pob2"), cwd=clone)
        (stage / "repoe").replace(target / "repoe")
        entry = _entry(version_id, target / "pob2", target / "repoe")
        registry["versions"][version_id] = entry
        if activate:
            registry["previous"], registry["active"] = registry.get("active"), version_id
        save_registry(registry)
        target = None  # The registry now owns these files.
        return _update_result(registry, entry, smoke, unchanged=False)
    finally:
        _remove_version_files(stage)
        if target is not None:
            _remove_version_files(target)


def _update_result(registry: dict[str, Any], entry: dict[str, Any], smoke: dict[str, Any], *, unchanged: bool) -> dict[str, Any]:
    active = registry.get("active") == entry["id"]
    result = {"unchanged": unchanged, "version": entry, "previous": registry.get("previous"),
              "activated": active, "smoke": smoke, "warnings": version_warnings(entry)}
    if not smoke["ok"] and not active:
        result["next"] = ("The previous data is still active. Fix the failed checks and retry."
                          if not smoke["dataOk"] else "The previous data is still active. Retry with force=true (CLI: --force) to activate despite the PoB check.")
    return result


def _remove_version_files(target: Path) -> None:
    worktree = target / "pob2"
    if worktree.exists():
        try:
            _git("worktree", "remove", "--force", str(worktree), cwd=paths.pob_clone())
        except (RuntimeError, FileNotFoundError):
            pass
    if target.exists():
        shutil.rmtree(target)
    try:
        _git("worktree", "prune", cwd=paths.pob_clone())
    except (RuntimeError, FileNotFoundError):
        pass


def prune(keep: int = 3) -> dict[str, Any]:
    """Delete the oldest versions beyond `keep`, never the active, previous or original one."""
    with _registry_lock():
        return _prune(keep)


def _prune(keep: int) -> dict[str, Any]:
    registry = _bootstrap()
    protected = {registry.get("active"), registry.get("previous")}
    entries = sorted(registry["versions"].values(), key=lambda e: e["created"], reverse=True)
    removed = []
    for index, entry in enumerate(entries):
        if index < keep or entry["id"] in protected:
            continue
        target = Path(entry["pob"]).parent
        if target.parent != paths.versions_dir():
            continue  # the original install lives outside versions/ and holds the shared clone
        _remove_version_files(target)
        del registry["versions"][entry["id"]]
        removed.append(entry["id"])
    save_registry(registry)
    return {"removed": removed, "kept": [e["id"] for e in entries if e["id"] not in removed]}
