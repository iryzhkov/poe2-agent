"""poe2 doctor against fake computers: what it reports when everything is there, when nothing is,
and for each kind of problem, with the fix it suggests and the exit code."""

import json
import time

import pytest

from poe2agent import cli, doctor, settings
from poe2agent.gamepaths import System

from test_gamepaths import install, library, proton_documents


@pytest.fixture
def computer(tmp_path, monkeypatch):
    """A Linux computer with Steam, the game, a fresh log and the game's folder; no settings file."""
    monkeypatch.setenv("POE2AGENT_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.delenv("POE2AGENT_CLIENT_LOG")
    monkeypatch.delenv("POE2AGENT_FILTER_DIR")
    home = tmp_path / "home"
    steam = library(home / ".local" / "share" / "Steam")
    log = install(steam)
    folder = proton_documents(steam)
    (folder / "poe2_production_Config.ini").write_text("[DISPLAY]\n", encoding="utf-8")
    probes = doctor.Probes(
        system=System("linux", home),
        now=lambda: log.stat().st_mtime + 120,
        port_free=lambda host, port: True,
        companion_answers=lambda port: False,
        lan_addresses=lambda: ["192.168.1.20"],
        which=lambda name: f"/usr/bin/{name}",
        firewall_rule=lambda port: None,
    )
    return {"probes": probes, "log": log, "folder": folder, "tmp": tmp_path, "steam": steam}


def by_name(checks, name):
    return [check for check in checks if check.name == name]


def test_everything_found(computer):
    checks = doctor.run(computer["probes"])
    assert not [check for check in checks if check.status == "fail"], doctor.report(checks)
    log, = by_name(checks, "game log")
    assert log.status == "ok" and str(computer["log"]) in log.detail and "2 min ago" in log.detail
    folder = by_name(checks, "game folder")
    assert [check.status for check in folder] == ["ok"] and "writable" in folder[0].detail
    assert any("http://192.168.1.20:8099" in check.detail for check in by_name(checks, "companion"))
    assert [check.status for check in by_name(checks, "clipboard")] == ["ok", "ok"]
    assert by_name(checks, "settings")[0].status == "info"
    assert not by_name(checks, "firewall"), "the firewall hint is for Windows"


def test_nothing_found_fails_with_fixes(computer, tmp_path):
    probes = computer["probes"]
    probes.system = System("linux", tmp_path / "empty-home")
    checks = doctor.run(probes)
    log, = by_name(checks, "game log")
    assert log.status == "fail" and "no Path of Exile 2 install found" in log.detail and "game.client_log" in log.fix
    folder, = by_name(checks, "game folder")
    assert folder.status == "fail" and "game.filter_dir" in folder.fix
    text = doctor.report(checks)
    assert "FAIL  game log" in text and "fix: " in text and "2 problems" in text


def test_install_without_a_log(computer):
    computer["log"].unlink()
    log, = by_name(doctor.run(computer["probes"]), "game log")
    assert log.status == "fail" and "no logs/Client.txt in" in log.detail


def test_old_log_and_configured_log(computer, monkeypatch):
    probes = computer["probes"]
    probes.now = lambda: computer["log"].stat().st_mtime + 30 * 86400
    log, = by_name(doctor.run(probes), "game log")
    assert log.status == "warn" and "30 days ago" in log.detail
    monkeypatch.setenv("POE2AGENT_CLIENT_LOG", str(computer["tmp"] / "missing" / "Client.txt"))
    log, = by_name(doctor.run(probes), "game log")
    assert log.status == "fail" and "from env:POE2AGENT_CLIENT_LOG" in log.detail


def test_two_installs_list_the_other_log(computer):
    other = computer["tmp"] / "ssd"
    library(computer["steam"], other)
    older = install(other, mtime=time.time() - 86400 * 400)
    checks = by_name(doctor.run(computer["probes"]), "game log")
    assert [check.status for check in checks] == ["ok", "info"] and str(older) in checks[1].detail


def test_game_folder_problems(computer, monkeypatch):
    (computer["folder"] / "poe2_production_Config.ini").unlink()
    checks = by_name(doctor.run(computer["probes"]), "game folder")
    assert [check.status for check in checks] == ["ok", "warn"]
    monkeypatch.setattr(doctor, "_writable", lambda folder: "Permission denied")
    folder, = by_name(doctor.run(computer["probes"]), "game folder")
    assert folder.status == "fail" and "not writable: Permission denied" in folder.detail


def test_companion_port(computer):
    probes = computer["probes"]
    probes.port_free = lambda host, port: False
    first = by_name(doctor.run(probes), "companion")[0]
    assert first.status == "fail" and "port 8099 is used by another program" in first.detail
    probes.companion_answers = lambda port: port == 8099
    first = by_name(doctor.run(probes), "companion")[0]
    assert first.status == "ok" and "already running" in first.detail
    (computer["tmp"] / "config.toml").write_text('[companion]\nhost = "127.0.0.1"\n', encoding="utf-8")
    assert [check.status for check in by_name(doctor.run(probes), "companion")] == ["ok", "warn"]


def test_real_port_probe_sees_a_listener():
    import socket

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        assert not doctor._port_free("127.0.0.1", port)
    assert isinstance(doctor._lan_addresses(), list)


def test_windows_firewall_and_clipboard(computer):
    probes = computer["probes"]
    probes.system = System("win32", computer["tmp"] / "home", {}, documents=lambda: computer["folder"].parent.parent)
    probes.firewall_rule = lambda port: False
    checks = doctor.run(probes)
    firewall, = by_name(checks, "firewall")
    assert firewall.status == "warn" and "localport=8099" in firewall.fix and "netsh advfirewall" in firewall.fix
    clipboard, = by_name(checks, "clipboard")
    assert clipboard.status == "warn" and "Linux only" in clipboard.detail
    probes.firewall_rule = lambda port: True
    assert by_name(doctor.run(probes), "firewall")[0].status == "ok"


def test_doctor_reports_old_luajit(computer, tmp_path, monkeypatch):
    from poe2agent.bridge import clean_error

    probes = computer["probes"]
    monkeypatch.setenv("POE2AGENT_POB", str(tmp_path))
    probes.which = lambda name: name
    probes.lua_version = lambda program: "LuaJIT 2.1.0-beta3"
    check = doctor._pob_check(probes)
    assert check.status == "warn" and "2460b3ff" in check.fix
    failure = "PoB failed to start: Error:\nIn 'OnInit': /private/Build.lua:21: unexpected symbol near '+'"
    assert "2460b3ff" in clean_error(failure)
    assert "/private" not in clean_error(failure)
    assert clean_error("Game data file /home/test/private/mods.json is missing") == "Game data file [path] is missing"


def test_missing_clipboard_tools_and_pob(computer):
    probes = computer["probes"]
    probes.which = lambda name: None
    checks = doctor.run(probes)
    assert [check.status for check in by_name(checks, "clipboard")] == ["warn", "warn"]
    pob, = by_name(checks, "path of building")
    assert pob.status == "info" and "luajit" in pob.detail


def test_invalid_settings_stop_the_other_checks(computer):
    (computer["tmp"] / "config.toml").write_text("[companion]\nport = 'x'\n", encoding="utf-8")
    checks = doctor.run(computer["probes"])
    assert len(checks) == 1 and checks[0].status == "fail" and "companion.port" in checks[0].detail


def test_the_command_exits_1_on_a_problem(computer, monkeypatch, capsys, tmp_path):
    probes = computer["probes"]
    monkeypatch.setattr(doctor, "Probes", lambda: probes)
    assert cli.main(["doctor"]) == 0
    assert "0 problems" in capsys.readouterr().out
    probes.system = System("linux", tmp_path / "empty-home")
    assert cli.main(["doctor", "--json"]) == 1
    rows = json.loads(capsys.readouterr().out)
    assert {row["name"] for row in rows if row["status"] == "fail"} == {"game log", "game folder"}
    assert settings.config_path() == tmp_path / "config.toml"
