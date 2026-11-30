"""Every test runs with POE2AGENT_HOME in a scratch directory, so nothing is written to the real
data directory (the bridge log and saved builds live there). The user's home and the platform's
config and data folders (HOME, USERPROFILE, APPDATA, LOCALAPPDATA, XDG_*) point into the same
scratch directory, on every OS, and so does the settings file (POE2AGENT_CONFIG), which no test
writes unless it creates its own. Trade studies are switched on (POE2AGENT_TRADE_STUDIES) so the
study tests run as before; the settings tests switch them back to auto. The Path of Building
install and the RePoE game data are only read, so their locations are resolved before the home is
redirected.

Tests marked linux_only (evdev controllers, /proc, Wayland and X clipboards, systemd scopes, POSIX
file modes) are skipped on Windows and macOS."""

import os
import sys
from pathlib import Path

import pytest

from poe2agent import paths, settings


def pytest_configure(config):
    config.addinivalue_line("markers", "linux_only: needs Linux (evdev, /proc, Wayland/X clipboard, systemd, POSIX modes)")


def pytest_collection_modifyitems(config, items):
    if sys.platform.startswith("linux"):
        return
    skip = pytest.mark.skip(reason="Linux only")
    for item in items:
        if "linux_only" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(scope="session")
def stash_repoe(scratch_home, tmp_path_factory):
    """The trimmed RePoE excerpt (tests/fixtures/stash_repoe.json.gz) unpacked into a folder."""
    from stash_data import write_excerpt

    return write_excerpt(tmp_path_factory.mktemp("stash-repoe"))


@pytest.fixture(scope="session")
def stash_data(stash_repoe):
    """GameData over the trimmed RePoE excerpt: rings, amulets, belts, wands, staves, foci, jewels and
    tablets with every mod that can roll on them, enough for the stash rules on any machine."""
    from poe2agent.gamedata import GameData

    return GameData(stash_repoe)


@pytest.fixture(scope="session", autouse=True)
def scratch_home(tmp_path_factory):
    real_pob = paths.pob_dir()
    real_repoe = paths.repoe_dir()
    home = tmp_path_factory.mktemp("poe2agent-home")
    patch = pytest.MonkeyPatch()
    patch.setenv("POE2AGENT_POB", os.environ.get("POE2AGENT_POB") or str(real_pob))
    patch.setenv("POE2AGENT_REPOE", os.environ.get("POE2AGENT_REPOE") or str(real_repoe))
    patch.setenv("POE2AGENT_HOME", str(home))
    patch.setenv("POE2AGENT_VENDOR_AUTO_COPY", "0")
    patch.setenv("POE2AGENT_FILTER_DIR", str(home / "game-filters"))
    user = home / "user"
    for name, folder in (("HOME", user), ("USERPROFILE", user), ("APPDATA", user / "AppData" / "Roaming"),
                         ("LOCALAPPDATA", user / "AppData" / "Local"), ("XDG_CONFIG_HOME", user / ".config"),
                         ("XDG_DATA_HOME", user / ".local" / "share")):
        folder.mkdir(parents=True, exist_ok=True)
        patch.setenv(name, str(folder))
    patch.setenv("POE2AGENT_CLIENT_LOG", str(home / "Client.txt"))
    patch.setenv("POE2AGENT_CONFIG", str(user / "poe2-agent-config.toml"))
    patch.setenv("POE2AGENT_TRADE_STUDIES", "1")
    patch.setenv("POE2AGENT_COMPANION_ALLOWED_HOSTS", "testserver")
    # A companion app started by a test never fetches poe.ninja in the background.
    patch.setenv("POE2AGENT_ECONOMY_HOURLY_SNAPSHOTS", "0")
    for name in ("POE2AGENT_VENDOR_PROFILE",):
        patch.delenv(name, raising=False)
    assert Path.home() == user, "the user's home must be the scratch one"
    assert settings.config_path().is_relative_to(home), "tests must never read or write the real settings file"
    assert not settings.config_path().exists()
    assert paths.home() == home, "tests must write only under the scratch home"
    assert paths.filter_dir().is_relative_to(home), "filter tests must not touch the game's filter folder"
    assert paths.state_dir().is_relative_to(home)
    yield home
    patch.undo()
