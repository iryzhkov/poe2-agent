"""Finding Path of Exile 2 on this computer: its install (Steam or the standalone client), its
Client.txt log, and its 'My Games/Path of Exile 2' folder (item filters, BuildPlanner and
poe2_production_Config.ini).

Where each OS keeps them:

- Linux: Steam under ~/.local/share/Steam or ~/.steam/steam, the Flatpak Steam under
  ~/.var/app/com.valvesoftware.Steam, or the Snap one; every Steam library listed in
  steamapps/libraryfolders.vdf. The game runs in Proton, so its Documents folder is inside the
  library's compatdata/2694490 prefix.
- Windows: Steam from the registry (HKCU\\Software\\Valve\\Steam SteamPath) and its libraries, and
  the standalone client from its uninstall entry or the default Grinding Gear Games folder.
  Documents comes from the Known Folders API, so a Documents folder moved to OneDrive or another
  drive is found.
- macOS (best effort, not verified on a real install): Steam under ~/Library/Application
  Support/Steam, and ~/Documents.

The settings file (game.client_log, game.filter_dir) and the POE2AGENT_* variables override all of
this; see paths.py. Everything here takes a System, so tests describe a fake computer (its home,
registry and Known Folders) and never look at the real Steam folders.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

STEAM_APP_ID = "2694490"
GAME_FOLDER = "Path of Exile 2"
MY_GAMES = Path("My Games") / GAME_FOLDER
UNINSTALL_KEYS = (
    ("HKCU", r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
    ("HKLM", r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ("HKLM", r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
)
# FOLDERID_Documents, for SHGetKnownFolderPath.
DOCUMENTS_FOLDER_ID = "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}"

RegistryValue = Callable[[str, str, str], "str | None"]  # (hive, key, value name) -> value
RegistrySubkeys = Callable[[str, str], "list[str]"]  # (hive, key) -> subkey names


def _no_value(hive: str, key: str, name: str) -> str | None:
    return None


def _no_subkeys(hive: str, key: str) -> list[str]:
    return []


def _no_folder() -> Path | None:
    return None


@dataclass(frozen=True)
class System:
    """What detection looks at. System.current() is this computer; tests build fake ones."""

    platform: str
    home: Path
    env: Mapping[str, str] = field(default_factory=dict)
    registry_value: RegistryValue = _no_value
    registry_subkeys: RegistrySubkeys = _no_subkeys
    documents: Callable[[], Path | None] = _no_folder  # the Known Folder on Windows

    @property
    def windows(self) -> bool:
        return self.platform.startswith("win")

    @property
    def macos(self) -> bool:
        return self.platform == "darwin"

    @classmethod
    def current(cls) -> System:
        if sys.platform.startswith("win"):  # pragma: no cover - exercised on the Windows CI runner
            return cls(sys.platform, Path.home(), os.environ, _read_registry, _list_registry, _known_documents)
        return cls(sys.platform, Path.home(), os.environ)


@dataclass(frozen=True)
class Found:
    path: Path
    where: str  # how it was found, for poe2 doctor and poe2 settings show


def _unique(paths: list[Found]) -> list[Found]:
    seen: set[str] = set()
    result = []
    for item in paths:
        try:
            key = os.path.normcase(str(item.path.resolve()))
        except OSError:
            key = os.path.normcase(str(item.path))
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result


def steam_roots(system: System) -> list[Found]:
    """Steam installs, existing or not, in the order they are preferred."""
    home = system.home
    roots: list[Found] = []
    if system.windows:
        for hive, key, name in (("HKCU", r"Software\Valve\Steam", "SteamPath"),
                                ("HKLM", r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
                                ("HKLM", r"SOFTWARE\Valve\Steam", "InstallPath")):
            value = system.registry_value(hive, key, name)
            if value:
                roots.append(Found(Path(value), f"Steam (registry {hive}\\{key})"))
        program_files = system.env.get("ProgramFiles(x86)") or system.env.get("ProgramFiles")
        if program_files:
            roots.append(Found(Path(program_files) / "Steam", "Steam (default folder)"))
    elif system.macos:
        roots.append(Found(home / "Library" / "Application Support" / "Steam", "Steam"))
    else:
        roots += [
            Found(home / ".local" / "share" / "Steam", "Steam"),
            Found(home / ".steam" / "steam", "Steam"),
            Found(home / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam", "Flatpak Steam"),
            Found(home / ".var" / "app" / "com.valvesoftware.Steam" / "data" / "Steam", "Flatpak Steam"),
            Found(home / "snap" / "steam" / "common" / ".local" / "share" / "Steam", "Snap Steam"),
        ]
    return _unique(roots)


def library_paths(vdf_text: str) -> list[str]:
    """The "path" entries of a libraryfolders.vdf, with the file's backslash escapes undone."""
    return [re.sub(r"\\(.)", r"\1", path) for path in re.findall(r'"path"\s+"((?:[^"\\]|\\.)*)"', vdf_text)]


def steam_libraries(system: System) -> list[Found]:
    """Every Steam library folder (the folder that holds steamapps), each root's own first."""
    libraries: list[Found] = []
    for root in steam_roots(system):
        libraries.append(Found(root.path, root.where))
        for vdf in (root.path / "steamapps" / "libraryfolders.vdf", root.path / "config" / "libraryfolders.vdf"):
            try:
                text = vdf.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            libraries += [Found(Path(path), f"{root.where} library") for path in library_paths(text)]
    return _unique(libraries)


def _install_folder(library: Path) -> str:
    """The game's folder name under steamapps/common, from its app manifest when there is one."""
    try:
        manifest = (library / "steamapps" / f"appmanifest_{STEAM_APP_ID}.acf").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return GAME_FOLDER
    match = re.search(r'"installdir"\s+"([^"]+)"', manifest)
    return match.group(1) if match else GAME_FOLDER


def install_dirs(system: System) -> list[Found]:
    """Game installs that exist: Steam libraries first, then the standalone client."""
    candidates = [Found(library.path / "steamapps" / "common" / _install_folder(library.path), library.where)
                  for library in steam_libraries(system)]
    if system.windows:
        for hive, key in UNINSTALL_KEYS:
            for name in system.registry_subkeys(hive, key):
                entry = f"{key}\\{name}"
                display = system.registry_value(hive, entry, "DisplayName") or ""
                location = system.registry_value(hive, entry, "InstallLocation")
                if location and display.strip().casefold() == GAME_FOLDER.casefold():
                    candidates.append(Found(Path(location), "standalone client (uninstall entry)"))
        for variable in ("ProgramFiles(x86)", "ProgramFiles"):
            if system.env.get(variable):
                candidates.append(Found(Path(system.env[variable]) / "Grinding Gear Games" / GAME_FOLDER,
                                        "standalone client (default folder)"))
    return [item for item in _unique(candidates) if item.path.is_dir()]


def client_logs(system: System) -> list[Found]:
    """Client.txt files that exist, newest first."""
    logs = [Found(item.path / "logs" / "Client.txt", item.where) for item in install_dirs(system)]
    if system.macos:
        logs.append(Found(system.home / "Library" / "Caches" / "com.GGG.PathOfExile2" / "Logs" / "Client.txt",
                          "macOS client"))
    found = []
    for item in _unique(logs):
        try:
            found.append((item.path.stat().st_mtime, item))
        except OSError:
            continue
    return [item for _, item in sorted(found, key=lambda pair: pair[0], reverse=True)]


def default_client_log(system: System) -> Path:
    """Where the log would be in the first Steam install, used when none exists yet so the
    companion can wait for the game to create it."""
    roots = steam_roots(system)
    root = roots[0].path if roots else system.home
    return root / "steamapps" / "common" / GAME_FOLDER / "logs" / "Client.txt"


def documents_candidates(system: System) -> list[Found]:
    """Possible 'My Games/Path of Exile 2' folders, existing or not, in the order they are preferred."""
    candidates = []
    if system.windows:
        known = system.documents()
        if known is not None:
            candidates.append(Found(known / MY_GAMES, "Documents (Known Folder)"))
        profile = system.env.get("USERPROFILE")
        for base in ([Path(profile)] if profile else []) + [system.home]:
            candidates.append(Found(base / "Documents" / MY_GAMES, "Documents"))
            candidates.append(Found(base / "OneDrive" / "Documents" / MY_GAMES, "OneDrive Documents"))
    else:
        candidates.append(Found(system.home / "Documents" / MY_GAMES, "Documents"))
    if not system.windows:
        for library in steam_libraries(system):
            prefix = library.path / "steamapps" / "compatdata" / STEAM_APP_ID / "pfx"
            candidates.append(Found(prefix / "drive_c" / "users" / "steamuser" / "Documents" / MY_GAMES,
                                    f"Proton prefix ({library.where})"))
    return _unique(candidates)


def documents_dir(system: System) -> Found | None:
    return next((item for item in documents_candidates(system) if item.path.is_dir()), None)


# ---------- Windows only ----------

def _read_registry(hive: str, key: str, name: str) -> str | None:  # pragma: no cover - Windows
    import winreg

    root = {"HKCU": winreg.HKEY_CURRENT_USER, "HKLM": winreg.HKEY_LOCAL_MACHINE}[hive]
    try:
        with winreg.OpenKey(root, key) as handle:
            value, _kind = winreg.QueryValueEx(handle, name)
    except OSError:
        return None
    return str(value) if value else None


def _list_registry(hive: str, key: str) -> list[str]:  # pragma: no cover - Windows
    import winreg

    root = {"HKCU": winreg.HKEY_CURRENT_USER, "HKLM": winreg.HKEY_LOCAL_MACHINE}[hive]
    names = []
    try:
        with winreg.OpenKey(root, key) as handle:
            index = 0
            while True:
                try:
                    names.append(winreg.EnumKey(handle, index))
                except OSError:
                    break
                index += 1
    except OSError:
        return []
    return names


def _known_documents() -> Path | None:  # pragma: no cover - Windows
    """The Documents folder from SHGetKnownFolderPath, wherever it was moved (OneDrive, D:)."""
    import ctypes
    import uuid
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                    ("Data4", ctypes.c_ubyte * 8)]

    fields = uuid.UUID(DOCUMENTS_FOLDER_ID).fields
    node = uuid.UUID(DOCUMENTS_FOLDER_ID).bytes[8:]
    guid = GUID(fields[0], fields[1], fields[2], (ctypes.c_ubyte * 8)(*node))
    result = ctypes.c_wchar_p()
    shell32 = ctypes.windll.shell32  # type: ignore[attr-defined]
    shell32.SHGetKnownFolderPath.argtypes = [ctypes.POINTER(GUID), wintypes.DWORD, wintypes.HANDLE,
                                             ctypes.POINTER(ctypes.c_wchar_p)]
    shell32.SHGetKnownFolderPath.restype = ctypes.c_long
    # KF_FLAG_DONT_VERIFY: return the path even when the folder is missing; callers check it exists.
    flags = 0x00004000
    try:
        if shell32.SHGetKnownFolderPath(ctypes.byref(guid), flags, None, ctypes.byref(result)) != 0:
            return None
        return Path(result.value) if result.value else None
    finally:
        ctypes.windll.ole32.CoTaskMemFree(result)  # type: ignore[attr-defined]
