"""Where poe2-agent keeps Path of Building, game data and the current build.

Everything lives under the data folder: POE2AGENT_HOME, else paths.data_dir in the settings file,
else the platform's data folder (~/.local/share/poe2-agent on Linux, %LOCALAPPDATA%\\poe2-agent on
Windows, ~/Library/Application Support/poe2-agent on macOS). The game's folders follow the same
order: environment variable, then the settings file (game.*), then detection.

Path of Building and the RePoE game data are kept as versions (see versions.py). The registry
file versions.json names the active version and where its PoB checkout and RePoE files are.
Without a registry, the original layout is used: pob2/ and repoe/ directly under the home.
POE2AGENT_POB and POE2AGENT_REPOE override both locations outright.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from . import gamepaths, settings


def file_revision(path: Path) -> tuple[int, ...] | None:
    """Identify a file generation, including atomic replacements and in-place edits."""
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def home() -> Path:
    return settings.data_dir()


def registry_file() -> Path:
    return home() / "versions.json"


def versions_dir() -> Path:
    return home() / "versions"


def pob_clone() -> Path:
    """The git clone of Path of Building that every version's worktree is made from."""
    return home() / "pob2"


def active_version() -> dict[str, Any] | None:
    try:
        registry = json.loads(registry_file().read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    return registry.get("versions", {}).get(registry.get("active") or "")


def pob_dir() -> Path:
    configured = os.environ.get("POE2AGENT_POB")
    if configured:
        return Path(configured)
    active = active_version()
    return Path(active["pob"]) if active else pob_clone()


def repoe_dir() -> Path:
    configured = os.environ.get("POE2AGENT_REPOE")
    if configured:
        return Path(configured)
    active = active_version()
    return Path(active["repoe"]) if active else home() / "repoe"


def state_dir() -> Path:
    return home() / "state"


def refs_dir() -> Path:
    return home() / "refs"


def filter_backups_dir() -> Path:
    return home() / "filter-backups"


def filter_plans_dir() -> Path:
    return home() / "filter-plans"


def guides_dir() -> Path:
    """Where campaign guide JSON files are read from (and built guides are written): POE2AGENT_GUIDES_DIR
    or paths.guides_dir in the settings, else guides/ under the data folder."""
    configured = settings.get("paths.guides_dir")
    return Path(configured) if configured != settings.AUTO else home() / "guides"


POE2_STEAM_APP_ID = gamepaths.STEAM_APP_ID


def filter_dir(system: gamepaths.System | None = None) -> Path:
    """The folder the game loads item filters from (its 'My Games/Path of Exile 2' folder).

    POE2AGENT_FILTER_DIR or game.filter_dir in the settings choose it. Otherwise it is detected
    (gamepaths.documents_dir): the Documents folder (on Windows from the Known Folders API, so a
    folder moved to OneDrive is found) or, on Linux, the Documents folder inside the game's Steam
    Proton prefix in any Steam library.
    """
    configured = settings.get("game.filter_dir")
    if configured != settings.AUTO:
        return Path(configured)
    found = gamepaths.documents_dir(system or gamepaths.System.current())
    if found is not None:
        return found.path
    raise FileNotFoundError(
        "Could not find the Path of Exile 2 filter folder; set game.filter_dir in the settings file "
        "(poe2 settings path) or POE2AGENT_FILTER_DIR to the game's 'My Games/Path of Exile 2' folder."
    )


def build_planner_dir(system: gamepaths.System | None = None) -> Path:
    """The game's BuildPlanner folder: game.build_planner_dir in the settings, else next to its item
    filters."""
    configured = settings.get("game.build_planner_dir")
    return Path(configured) if configured != settings.AUTO else filter_dir(system) / "BuildPlanner"


def client_log(system: gamepaths.System | None = None) -> Path:
    """The game's Client.txt: POE2AGENT_CLIENT_LOG or game.client_log in the settings, else the
    newest Client.txt of any install found (gamepaths.client_logs), else where the first Steam
    install would put it, so the companion can wait for the game to create it."""
    configured = settings.get("game.client_log")
    if configured != settings.AUTO:
        return Path(configured)
    system = system or gamepaths.System.current()
    found = gamepaths.client_logs(system)
    return found[0].path if found else gamepaths.default_client_log(system)


def last_build_plan_file() -> Path:
    return home() / "build-plans" / "last-export.json"


def build_plan_backups_dir() -> Path:
    return home() / "build-plans" / "backups"


def bridge_script() -> Path:
    return Path(__file__).parent / "lua" / "bridge.lua"
