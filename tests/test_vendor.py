"""Vendor search against rendered English RePoE item text and the companion API."""

import re
import socket
import subprocess
from queue import Queue

import pytest
from starlette.testclient import TestClient

from poe2agent import cli, mcp_server, vendor
from poe2agent.companion import server
from test_companion import append, content, info, make, zone  # noqa: F401 - content is a fixture


# RePoE adds markup such as [Resistances|Fire Resistance] and numeric roll
# ranges. These templates model the individual lines after the game renders them.
MOVEMENT = "{}% increased Movement Speed"
LIFE = "+{} to maximum Life"
RESISTANCES = (
    "+{}% to Fire Resistance",
    "+{}% to Cold Resistance",
    "+{}% to Lightning Resistance",
    "+{}% to Fire and Cold Resistances",
)


@pytest.mark.parametrize(
    ("first", "last", "movement"),
    [(1, 15, 10), (16, 32, 15), (33, 50, 20), (51, 100, 25)],
)
def test_search_roll_thresholds(first, last, movement):
    text = vendor.vendor_regex(first)
    assert text == vendor.vendor_regex(last)
    assert text[0] == text[-1] == '"' and len(text) <= 250
    terms = re.findall(r'"([^"]*)"', text)
    search = re.compile(terms[0], re.IGNORECASE).search
    assert search(MOVEMENT.format(movement).swapcase())
    # Movement speed never reaches 100% on one line (vendor.MAXIMUMS), so the search stops at 99.
    assert search(MOVEMENT.format(35)) and search(MOVEMENT.format(99))
    assert not search(MOVEMENT.format(movement - 1))
    assert not search(MOVEMENT.format(1000))

    positives = [
        MOVEMENT.format(movement) + " while Sprinting",
        "+1 to Level of all Spell Skills",
        "+3 to Level of all Fire Spell Skills",
        "+3 to Level of all Lightning Spell Skills",
        "+2(1-2) to Level of all Fire Spell Skills",
        "+1 to Level of all Projectile Skills",
        "Stone Charm",
        "Thawing Charm",
    ]
    # Life, resistances, attributes, spirit and cast speed are deliberately not highlighted.
    negatives = [
        *(template.format(199) for template in (LIFE, *RESISTANCES)),
        "+20 to Spirit",
        "7% increased Cast Speed",
        "+15 to Intelligence",
        "+10 to all Attributes",
        "10% reduced Movement Speed",
        "30% increased Attack Speed",
        "-7% increased Cast Speed",
        "99% increased maximum Life",
        "+50 to maximum Mana",
        "+40% to Chaos Resistance",
        "+40% to Maximum Fire Resistance",
        "+1 to Level of all Cold Spell Skills",
        "+1 to Level of all Fire Skills",
        "+15 to Strength",
        "+15 to Dexterity",
        "Stone Talisman",
        "Staunching Charm",
    ]
    for line in positives:
        assert search(line), line
    for line in negatives:
        assert not search(line), line


@pytest.mark.parametrize("minimum", [1, 9, 10, 15, 20, 25, 30, 79, 99, 100, 105, 110, 315, 990, 999])
def highlighted(text, *lines):
    # Quoted terms are ANDed; each must match some line of the item.
    return all(any(re.search(term, line, re.IGNORECASE) for line in lines)
               for term in re.findall(r'"([^"]*)"', text))


@pytest.mark.parametrize("level", [1, 16, 33, 51])
def test_wands_and_staves_need_wanted_spell_levels(level):
    text = vendor.vendor_regex(level)
    for item_class in ("Wands", "Staves"):
        for line in ("+30 to Intelligence", "30% increased Cast Speed", "+40 to Spirit"):
            assert not highlighted(text, f"Item Class: {item_class}", line), (item_class, line)
        assert not highlighted(text, f"Item Class: {item_class}", "+30 to Intelligence",
                               "+2 to Level of all Cold Spell Skills")
        for line in ("+2 to Level of all Spell Skills", "+2 to Level of all Fire Spell Skills",
                     "+2 to Level of all Lightning Spell Skills"):
            assert highlighted(text, f"Item Class: {item_class}", line), (item_class, line)
    for item_class in ("Rings", "Amulets", "Shields", "Sceptres", "Foci", "Helmets", "Boots"):
        assert not highlighted(text, f"Item Class: {item_class}", "+30 to Intelligence"), item_class
    assert highlighted(text, "Item Class: Foci", "+1 to Level of all Lightning Spell Skills")
    assert highlighted(text, "Item Class: Amulets", "+1 to Level of all Projectile Skills")
    assert highlighted(text, "Item Class: Charms", "Thawing Charm")


@pytest.mark.parametrize("minimum", [1, 9, 10, 15, 20, 25, 30, 79, 99, 100, 105, 110, 315, 990, 999])
def test_numeric_range(minimum):
    matches = re.compile(vendor._at_least(minimum)).fullmatch
    for number in range(1001):
        assert bool(matches(str(number))) == (minimum <= number <= 999)
    assert not matches("099")


@pytest.mark.parametrize("minimum", [1, 9, 10, 15, 20, 25, 30, 79, 99])
def test_numeric_range_below_a_hundred(minimum):
    matches = re.compile(vendor._at_least(minimum, 99)).fullmatch
    for number in range(1001):
        assert bool(matches(str(number))) == (minimum <= number <= 99)
    with pytest.raises(ValueError, match="between 1 and 99"):
        vendor._at_least(100, 99)


def test_cli_outputs_paste_ready_text(capsys):
    assert cli.main(["vendor-regex", "--level", "20"]) == 0
    assert capsys.readouterr().out == vendor.vendor_regex(20) + "\n"


def test_invalid_search():
    with pytest.raises(ValueError, match="level must be at least 1"):
        vendor.vendor_regex(0)
    with pytest.raises(ValueError, match="Unknown vendor profile"):
        vendor.vendor_regex(20, "unknown")


def test_profile_over_the_search_limit_fails_loudly(monkeypatch):
    config = {"bands": [{"level": 1}], "patterns": ["x" * 250]}
    monkeypatch.setattr(vendor, "profiles", lambda: {"oversized-test": config})
    with pytest.raises(ValueError, match="252 characters exceeds 250"):
        vendor.vendor_regex(1, "oversized-test")


def test_mcp_returns_search_and_soft_copy_failure(monkeypatch):
    monkeypatch.setattr(vendor, "copy_to_clipboard", lambda text: "No Wayland display")
    result = mcp_server.vendor_regex(20, copy=True)
    assert result == {
        "regex": vendor.vendor_regex(20),
        "band": "16–32",
        "copied": False,
        "warning": "No Wayland display",
    }


@pytest.fixture(autouse=True)
def mock_proc(tmp_path, monkeypatch):
    proc = tmp_path / "proc"
    proc.mkdir()
    monkeypatch.setattr(vendor, "PROC_ROOT", proc)
    return proc


@pytest.mark.linux_only
def test_clipboard_finds_socket_and_preserves_quotes(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # bind a relative name to fit the UNIX socket path limit
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    (tmp_path / "wayland-0").touch()  # socket-like name, regular file
    calls = []
    monkeypatch.setattr(vendor.subprocess, "run", lambda argv, **kwargs: calls.append((argv, kwargs)))
    with socket.socket(socket.AF_UNIX) as compositor:
        compositor.bind("wayland-1")
        regex = vendor.vendor_regex(20, copy=True)
    (argv, kwargs), = calls
    assert argv == ["wl-copy", "--type", "text/plain"]
    assert kwargs["input"] == regex
    assert kwargs["env"]["WAYLAND_DISPLAY"] == "wayland-1"
    assert kwargs["env"]["XDG_RUNTIME_DIR"] == str(tmp_path)
    assert kwargs["timeout"] <= 1


@pytest.mark.linux_only
def test_clipboard_missing_display_is_soft(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(vendor.subprocess, "run", lambda *args, **kwargs: pytest.fail("wl-copy called without display"))
    with pytest.warns(RuntimeWarning, match="No Wayland display socket"):
        assert vendor.vendor_regex(20, copy=True) == vendor.vendor_regex(20)


@pytest.mark.linux_only
def test_clipboard_defaults_runtime_and_honors_display(monkeypatch):
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-7")

    def timeout(argv, *, env, **kwargs):
        assert env["XDG_RUNTIME_DIR"] == f"/run/user/{vendor.os.getuid()}"
        assert env["WAYLAND_DISPLAY"] == "wayland-7"
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(vendor.subprocess, "run", timeout)
    assert vendor.copy_to_clipboard(vendor.vendor_regex(20)) == "wl-copy timed out"


def write_process(proc, pid, start, cmdline, environ):
    process = proc / str(pid)
    process.mkdir()
    (process / "stat").write_text(f"{pid} (PoE process (wine)) S " + "0 " * 18 + str(start))
    (process / "cmdline").write_bytes(cmdline)
    (process / "environ").write_bytes(environ)


@pytest.mark.linux_only
def test_copy_sets_desktop_and_newest_game_display(mock_proc, monkeypatch):
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-1")
    write_process(mock_proc, 900, 19, b"/old/PathOfExileSteam.exe\0", b"DISPLAY=:0\0")
    write_process(mock_proc, 112, 25, b"wine64\0Z:\\PoE\\PathOfExileSteam.exe\0", b"DISPLAY=:1\0TOKEN=secret\0")
    write_process(mock_proc, 120, 27, b"/old/PathOfExileSteam.exe\0", b"DISPLAY=remote:9\0")
    write_process(mock_proc, 130, 28, b"bash\0-c\0echo PathOfExileSteam.exe\0", b"DISPLAY=:0\0")
    (mock_proc / "140").mkdir()  # process exited during enumeration
    calls = []
    monkeypatch.setattr(vendor.subprocess, "run", lambda argv, **kwargs: calls.append((argv, kwargs)))

    text = vendor.vendor_regex(20)
    assert vendor.copy_to_clipboard(text) is None
    (wayland, desktop), (xclip, game) = calls
    assert wayland == ["wl-copy", "--type", "text/plain"]
    assert desktop["env"]["DISPLAY"] == ":0"
    assert xclip == ["xclip", "-selection", "clipboard"]
    assert game["env"]["DISPLAY"] == ":1"
    assert game["env"] == {**vendor.os.environ, "DISPLAY": ":1"}
    assert desktop["input"] == game["input"] == text
    assert game["start_new_session"] and game["timeout"] <= 1


@pytest.mark.linux_only
def test_game_copy_runs_even_without_wayland(mock_proc, tmp_path, monkeypatch, caplog):
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    write_process(mock_proc, 112, 25, b"PathOfExile.exe\0", b"DISPLAY=:1\0")
    calls = []

    def missing_xclip(argv, **kwargs):
        calls.append(argv)
        raise FileNotFoundError

    monkeypatch.setattr(vendor.subprocess, "run", missing_xclip)
    with caplog.at_level("DEBUG", logger=vendor.__name__):
        assert "No Wayland display socket" in vendor.copy_to_clipboard("search")
    assert calls == [["xclip", "-selection", "clipboard"]]
    assert "xclip is unavailable" in caplog.text


def test_companion_copies_on_startup_band_change_and_new_run(tmp_path, content, monkeypatch):
    copied = Queue()
    observed = Queue()
    monkeypatch.setenv("POE2AGENT_VENDOR_AUTO_COPY", "1")
    monkeypatch.setattr(vendor, "copy_to_clipboard", copied.put)
    monkeypatch.setattr(server, "POLL_SECONDS", 0.01)
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), info(1, ": Hero (Sorceress) is now level 15")])
    monkeypatch.setattr(companion, "broadcast", lambda: observed.put(companion.state()))
    with TestClient(server.create_app(companion)) as client:
        assert copied.get(timeout=3) == vendor.vendor_regex(15)

        append(tmp_path, info(2, ": Hero (Sorceress) is now level 16"))
        assert copied.get(timeout=3) == vendor.vendor_regex(16)
        assert observed.get(timeout=3)["run"]["level"] == 16

        append(tmp_path, info(3, ": Hero (Sorceress) is now level 17"))
        state = observed.get(timeout=3)
        assert state["run"]["level"] == 17
        shown = state["vendorSearch"]
        assert (shown["band"], shown["regex"], shown["default"]) == ("16–32", vendor.vendor_regex(17), True)
        assert [card["regex"] for card in shown["cards"]] == [vendor.vendor_regex(17)]
        assert client.post("/api/runs/start", json={}).status_code == 200
        assert copied.get(timeout=3) == vendor.vendor_regex(1)
        assert copied.empty()
    companion.tracker.close()


def test_town_and_hideout_entries_refresh_clipboard_with_dedup(tmp_path, content, monkeypatch):
    now = 100.0
    copied = Queue()
    observed = Queue()
    monkeypatch.setenv("POE2AGENT_VENDOR_AUTO_COPY", "1")
    monkeypatch.setattr(vendor, "copy_to_clipboard", copied.put)
    monkeypatch.setattr(server, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(server, "monotonic", lambda: now)
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), info(1, ": Hero (Sorceress) is now level 16")])
    monkeypatch.setattr(companion, "broadcast", lambda: observed.put(companion.state()["area"]))
    regex = vendor.vendor_regex(16)
    with TestClient(server.create_app(companion)) as client:
        assert copied.get(timeout=3) == regex
        append(tmp_path, zone(2, "G1_town", 16))
        assert observed.get(timeout=3) == "G1_town"

        now += 4
        append(tmp_path, zone(3, "G1_2", 16))
        assert observed.get(timeout=3) == "G1_2"
        append(tmp_path, zone(4, "G1_town", 16))
        assert observed.get(timeout=3) == "G1_town"
        assert copied.get(timeout=3) == regex

        now += 4
        append(tmp_path, zone(5, "HideoutCoastal", 60))
        assert observed.get(timeout=3) == "HideoutCoastal"
        assert copied.get(timeout=3) == regex
        assert copied.empty()

        assert client.post("/api/runs/stop", json={}).status_code == 200
        now += 4
        append(tmp_path, zone(6, "HideoutForest", 60))
        assert copied.get(timeout=3) == regex
        assert client.get("/api/state").json()["vendorSearch"]["regex"] == regex
    companion.tracker.close()


def test_companion_can_copy_manually_with_auto_copy_off(tmp_path, content, monkeypatch):
    monkeypatch.setenv("POE2AGENT_VENDOR_AUTO_COPY", "0")
    copied = []
    monkeypatch.setattr(vendor, "copy_to_clipboard", copied.append)
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), info(1, ": Hero (Sorceress) is now level 20")])
    with TestClient(server.create_app(companion)) as client:
        assert client.get("/api/state").json()["vendorSearch"]["band"] == "16–32"
        assert not copied
        path = "/api/vendor-regex/copy"
        assert client.post(path).status_code == 415
        assert client.post(path, json={}).json() == {"copied": True, "band": "16–32", "card": 0}
        assert client.post(path, json={"card": 1}).status_code == 400
        assert copied == [vendor.vendor_regex(20)]
        monkeypatch.setattr(vendor, "copy_to_clipboard", lambda text: "No Wayland display")
        response = client.post(path, json={})
        assert response.status_code == 503 and response.json()["error"] == "No Wayland display"
        assert client.post("/api/runs/stop", json={}).status_code == 200
        assert client.post(path, json={}).status_code == 409
    companion.tracker.close()
