"""Install or update the pieces poe2-agent depends on outside Python."""

from __future__ import annotations

import shutil
import subprocess
from typing import Any

from . import gamedata, paths

POB_REPO = "https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2.git"


def check_lua() -> dict[str, Any]:
    luajit = shutil.which("luajit")
    if not luajit:
        return {"luajit": None, "luautf8": False, "hint": "Install LuaJIT (Arch: pacman -S luajit lua51-luautf8)."}
    probe = subprocess.run([luajit, "-e", 'require("lua-utf8")'], capture_output=True, text=True)
    result: dict[str, Any] = {"luajit": luajit, "luautf8": probe.returncode == 0}
    if probe.returncode != 0:
        result["hint"] = "Install the Lua 5.1 build of luautf8 (Arch: pacman -S lua51-luautf8, or luarocks --lua-version 5.1 install luautf8)."
    return result


def install_pob(update: bool = True) -> dict[str, Any]:
    """Clone PoB as the shared clone. update=True pulls it in place (the pre-versions behaviour)."""
    target = paths.pob_clone()
    if (target / ".git").is_dir():
        if update:
            subprocess.run(["git", "-C", str(target), "pull", "--ff-only", "--quiet"], check=True)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "--quiet", "--depth", "1", POB_REPO, str(target)], check=True)
    commit = subprocess.run(
        ["git", "-C", str(target), "log", "-1", "--format=%h %cs %s"], capture_output=True, text=True, check=True
    ).stdout.strip()
    return {"path": str(target), "commit": commit}


def setup(update: bool = True) -> dict[str, Any]:
    """First install, or an update through the version store so the previous data is kept."""
    from . import versions

    lua = check_lua()
    installed = (paths.pob_clone() / ".git").exists() and (paths.home() / "repoe").is_dir()
    if installed or versions.load_registry()["versions"]:
        versions.bootstrap()
        return {"lua": lua, "update": versions.update() if update else None, "active": versions.status()["active"]}
    pob = install_pob(update=False)
    data = [str(p) for p in gamedata.download(paths.home() / "repoe")]
    return {"lua": lua, "pathOfBuilding": pob, "gameData": data, "active": versions.bootstrap().get("active")}
