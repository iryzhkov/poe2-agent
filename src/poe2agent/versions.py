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
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import gamedata, install, paths


def _git(*args: str, cwd: Path) -> str:
    result = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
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


def bootstrap() -> dict[str, Any]:
    """Register the original pob2/ and repoe/ install as the first version, once."""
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
    registry = bootstrap()
    version_id = version_id or registry.get("active")
    if version_id == "previous":
        version_id = registry.get("previous")
    entry = registry["versions"].get(version_id or "")
    if entry is None:
        known = ", ".join(registry["versions"]) or "none"
        raise KeyError(f"Unknown data version {version_id!r}. Known versions: {known}.")
    return entry


def use(version_id: str) -> dict[str, Any]:
    registry = bootstrap()
    entry = get(version_id)
    if entry["id"] != registry.get("active"):
        registry["previous"], registry["active"] = registry.get("active"), entry["id"]
        save_registry(registry)
    return {"active": entry, "previous": registry.get("previous"), "note": "Restart the MCP server to use it there."}


# Updating -------------------------------------------------------------------------


def update(ref: str | None = None, activate: bool = True) -> dict[str, Any]:
    """Fetch a PoB commit and the current RePoE export as a new version, keeping the old one."""
    registry = bootstrap()
    clone = paths.pob_clone()
    if not (clone / ".git").exists():
        install.install_pob(update=False)
        registry = bootstrap()
    _git("fetch", "--quiet", "--depth", "1", "origin", ref or "HEAD", cwd=clone)
    commit = _git("rev-parse", "FETCH_HEAD", cwd=clone)
    pob_version = _pob_version_from_manifest(_git("show", f"{commit}:manifest.xml", cwd=clone))
    game_version = gamedata.remote_game_version()
    version_id = make_id(pob_version, commit, game_version)
    if version_id in registry["versions"]:
        result = {"unchanged": True, "version": registry["versions"][version_id]}
        if activate and registry.get("active") != version_id:
            result.update(use(version_id))
        return result
    target = paths.versions_dir() / version_id
    try:
        target.mkdir(parents=True, exist_ok=False)
        _git("worktree", "add", "--quiet", "--detach", str(target / "pob2"), commit, cwd=clone)
        gamedata.download(target / "repoe")
    except BaseException:
        _remove_version_files(target)
        raise
    entry = _entry(version_id, target / "pob2", target / "repoe")
    registry = load_registry()
    registry["versions"][version_id] = entry
    previous = registry.get("active")
    if activate:
        registry["previous"], registry["active"] = previous, version_id
    save_registry(registry)
    return {
        "unchanged": False,
        "version": entry,
        "previous": previous,
        "activated": activate,
        "next": "Run `poe2 refs check` to re-measure reference builds and `poe2 diff` to see what changed.",
    }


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
    registry = bootstrap()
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
