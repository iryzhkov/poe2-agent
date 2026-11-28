"""Finding the game on Linux, Windows and macOS, against fake computers built under tmp_path: Steam
roots and libraries (libraryfolders.vdf), the Flatpak Steam, Proton prefixes, the Windows registry
and uninstall entries, and a Documents folder moved to OneDrive (the Known Folders API).
Nothing here reads the real Steam folders or registry, except the Windows-only tests at the end,
which only read."""

import os
import sys
from pathlib import Path

import pytest

from poe2agent import gamepaths, paths
from poe2agent.gamepaths import Found, System

GAME = "Path of Exile 2"


def vdf(*libraries: Path) -> str:
    """A libraryfolders.vdf the way Steam writes it, with backslashes escaped."""
    entries = "".join(
        f'\t"{index}"\n\t{{\n\t\t"path"\t\t"{str(library).replace(chr(92), chr(92) * 2)}"\n'
        f'\t\t"apps"\n\t\t{{\n\t\t\t"2694490"\t\t"1"\n\t\t}}\n\t}}\n'
        for index, library in enumerate(libraries)
    )
    return f'"libraryfolders"\n{{\n{entries}}}\n'


def library(root: Path, *others: Path) -> Path:
    (root / "steamapps").mkdir(parents=True, exist_ok=True)
    (root / "steamapps" / "libraryfolders.vdf").write_text(vdf(root, *others), encoding="utf-8")
    return root


def install(library_root: Path, folder: str = GAME, manifest: bool = True, mtime: float | None = None) -> Path:
    steamapps = library_root / "steamapps"
    log = steamapps / "common" / folder / "logs" / "Client.txt"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("2026/11/27 10:00:00 ***** LOG FILE OPENING *****\n", encoding="utf-8")
    if mtime is not None:
        os.utime(log, (mtime, mtime))
    if manifest:
        (steamapps / "appmanifest_2694490.acf").write_text(
            f'"AppState"\n{{\n\t"appid"\t\t"2694490"\n\t"installdir"\t\t"{folder}"\n}}\n', encoding="utf-8")
    return log


def proton_documents(library_root: Path) -> Path:
    folder = (library_root / "steamapps" / "compatdata" / "2694490" / "pfx" / "drive_c" / "users" / "steamuser"
              / "Documents" / "My Games" / GAME)
    folder.mkdir(parents=True)
    return folder


def test_library_paths_undo_the_vdf_escapes():
    text = vdf(Path("C:\\Program Files (x86)\\Steam"), Path("D:\\SteamLibrary"))
    assert gamepaths.library_paths(text) == ["C:\\Program Files (x86)\\Steam", "D:\\SteamLibrary"]


def test_linux_second_library_and_its_proton_prefix(tmp_path):
    home = tmp_path / "home"
    games = tmp_path / "games" / "SteamLibrary"
    library(home / ".local" / "share" / "Steam", games)
    log = install(games)
    documents = proton_documents(games)
    system = System("linux", home)
    assert [item.path for item in gamepaths.install_dirs(system)] == [games / "steamapps" / "common" / GAME]
    assert gamepaths.client_logs(system) == [Found(log, "Steam library")]
    found = gamepaths.documents_dir(system)
    assert found is not None and found.path == documents and found.where == "Proton prefix (Steam library)"


def test_linux_documents_folder_comes_first(tmp_path):
    home = tmp_path / "home"
    steam = library(home / ".local" / "share" / "Steam")
    proton_documents(steam)
    native = home / "Documents" / "My Games" / GAME
    native.mkdir(parents=True)
    assert gamepaths.documents_dir(System("linux", home)).path == native


def test_flatpak_steam(tmp_path):
    home = tmp_path / "home"
    flatpak = library(home / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam")
    log = install(flatpak)
    documents = proton_documents(flatpak)
    system = System("linux", home)
    assert gamepaths.client_logs(system) == [Found(log, "Flatpak Steam")]
    assert gamepaths.documents_dir(system).path == documents


def test_the_newest_log_wins_and_the_manifest_names_the_folder(tmp_path):
    home = tmp_path / "home"
    other = tmp_path / "ssd"
    steam = library(home / ".local" / "share" / "Steam", other)
    old = install(steam, mtime=1_700_000_000)
    new = install(other, folder="PoE2 Beta", mtime=1_800_000_000)
    assert [item.path for item in gamepaths.client_logs(System("linux", home))] == [new, old]


def test_nothing_found_on_linux(tmp_path):
    system = System("linux", tmp_path)
    assert gamepaths.client_logs(system) == [] and gamepaths.documents_dir(system) is None
    assert gamepaths.default_client_log(system) == (
        tmp_path / ".local" / "share" / "Steam" / "steamapps" / "common" / GAME / "logs" / "Client.txt")


def windows_system(tmp_path, registry=None, subkeys=None, documents=None):
    registry = registry or {}
    subkeys = subkeys or {}
    return System(
        "win32", tmp_path / "Users" / "me",
        {"USERPROFILE": str(tmp_path / "Users" / "me"), "ProgramFiles(x86)": str(tmp_path / "Program Files (x86)")},
        lambda hive, key, name: registry.get((hive, key, name)),
        lambda hive, key: subkeys.get((hive, key), []),
        lambda: documents,
    )


def test_windows_steam_from_the_registry_and_the_standalone_client(tmp_path):
    steam = tmp_path / "Games" / "Steam"
    second = tmp_path / "D" / "SteamLibrary"
    library(steam, second)
    steam_log = install(second, mtime=1_800_000_000)
    standalone = tmp_path / "GGG" / GAME
    standalone_log = standalone / "logs" / "Client.txt"
    standalone_log.parent.mkdir(parents=True)
    standalone_log.write_text("", encoding="utf-8")
    os.utime(standalone_log, (1_700_000_000, 1_700_000_000))
    uninstall = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
    system = windows_system(
        tmp_path,
        registry={
            ("HKCU", r"Software\Valve\Steam", "SteamPath"): str(steam),
            ("HKCU", uninstall + r"\Path of Exile 2_is1", "DisplayName"): "Path of Exile 2",
            ("HKCU", uninstall + r"\Path of Exile 2_is1", "InstallLocation"): str(standalone),
            ("HKCU", uninstall + r"\Other", "DisplayName"): "Path of Exile",
            ("HKCU", uninstall + r"\Other", "InstallLocation"): str(tmp_path),
        },
        subkeys={("HKCU", uninstall): ["Other", "Path of Exile 2_is1"]},
    )
    assert gamepaths.steam_roots(system)[0] == Found(steam, r"Steam (registry HKCU\Software\Valve\Steam)")
    assert gamepaths.client_logs(system) == [
        Found(steam_log, r"Steam (registry HKCU\Software\Valve\Steam) library"),
        Found(standalone_log, "standalone client (uninstall entry)"),
    ]


def test_windows_standalone_default_folder(tmp_path):
    system = windows_system(tmp_path)
    log = tmp_path / "Program Files (x86)" / "Grinding Gear Games" / GAME / "logs" / "Client.txt"
    log.parent.mkdir(parents=True)
    log.write_text("", encoding="utf-8")
    assert gamepaths.client_logs(system) == [Found(log, "standalone client (default folder)")]
    assert gamepaths.default_client_log(system) == (
        tmp_path / "Program Files (x86)" / "Steam" / "steamapps" / "common" / GAME / "logs" / "Client.txt")


def test_windows_documents_moved_to_onedrive(tmp_path):
    onedrive = tmp_path / "Users" / "me" / "OneDrive - Contoso" / "Documents"
    moved = onedrive / "My Games" / GAME
    moved.mkdir(parents=True)
    stale = tmp_path / "Users" / "me" / "Documents" / "My Games" / GAME
    stale.mkdir(parents=True)
    found = gamepaths.documents_dir(windows_system(tmp_path, documents=onedrive))
    assert found == Found(moved, "Documents (Known Folder)")
    # Without the Known Folder (it failed), the profile's Documents folder is used.
    assert gamepaths.documents_dir(windows_system(tmp_path)) == Found(stale, "Documents")
    assert not any("Proton" in item.where for item in gamepaths.documents_candidates(windows_system(tmp_path)))


def test_macos_best_effort(tmp_path):
    steam = library(tmp_path / "Library" / "Application Support" / "Steam")
    log = install(steam)
    documents = tmp_path / "Documents" / "My Games" / GAME
    documents.mkdir(parents=True)
    system = System("darwin", tmp_path)
    assert gamepaths.client_logs(system) == [Found(log, "Steam")]
    assert gamepaths.documents_dir(system) == Found(documents, "Documents")


def test_paths_use_detection_unless_configured(tmp_path, monkeypatch):
    monkeypatch.setenv("POE2AGENT_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.delenv("POE2AGENT_CLIENT_LOG")
    monkeypatch.delenv("POE2AGENT_FILTER_DIR")
    home = tmp_path / "home"
    steam = library(home / ".local" / "share" / "Steam")
    log = install(steam)
    documents = proton_documents(steam)
    monkeypatch.setattr(gamepaths.System, "current", classmethod(lambda cls: System("linux", home)))
    assert paths.client_log() == log
    assert paths.filter_dir() == documents
    assert paths.build_planner_dir() == documents / "BuildPlanner"
    (tmp_path / "config.toml").write_text(f'[game]\nclient_log = "{(tmp_path / "elsewhere.txt").as_posix()}"\n',
                                          encoding="utf-8")
    assert paths.client_log() == Path((tmp_path / "elsewhere.txt").as_posix())
    monkeypatch.setenv("POE2AGENT_FILTER_DIR", str(tmp_path / "mine"))
    assert paths.filter_dir() == tmp_path / "mine"


@pytest.mark.skipif(not sys.platform.startswith("win"), reason="Windows APIs")
def test_real_windows_known_folder_and_registry_reads():
    # The folder may not exist: the scratch home changes USERPROFILE, which the stored path expands.
    documents = gamepaths._known_documents()
    assert documents is not None and documents.is_absolute() and documents.name, documents
    assert gamepaths._read_registry("HKCU", r"Software\poe2-agent-test-missing", "Nothing") is None
    assert gamepaths._list_registry("HKCU", r"Software\poe2-agent-test-missing") == []
    assert isinstance(gamepaths._list_registry("HKLM", r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"), list)
    system = System.current()
    assert system.windows and system.documents() == documents
