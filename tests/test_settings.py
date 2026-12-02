"""The settings file: defaults equal to the old constants, precedence (flag over environment over
file over auto-detection over default), validation messages naming the key, the poe2 settings
commands, and the settings reaching the code that used to hard-code them.

Every test points POE2AGENT_CONFIG at its own tmp_path file, inside the scratch home."""

import json
import sys
import textwrap
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from poe2agent import cli, economy, gamepaths, paths, settings, trade_client, trade_study, vendor
from poe2agent.companion import tracker as tracker_module
from poe2agent.companion import views
from poe2agent.companion.inputwatch import ControllerWatch
from poe2agent.companion.server import Companion, create_app


@pytest.fixture
def config(tmp_path, monkeypatch, scratch_home):
    path = tmp_path / "config" / "config.toml"
    path.parent.mkdir()
    monkeypatch.setenv("POE2AGENT_CONFIG", str(path))
    assert settings.config_path() == path and path.is_relative_to(scratch_home.parent)

    def write(text: str) -> Path:
        path.write_text(textwrap.dedent(text), encoding="utf-8")
        return path

    write.path = path
    return write


def test_defaults_are_the_old_constants(config):
    current = settings.current()
    assert not current.exists
    assert all(current.source(key.name) in ("default",) or key.env for key in settings.KEYS)
    assert settings.BY_NAME["vendor.profile"].default == vendor.DEFAULT_PROFILE
    assert settings.BY_NAME["companion.under_level_margin"].default == tracker_module.UNDER_LEVEL_MARGIN
    assert settings.BY_NAME["companion.silence_seconds"].default == tracker_module.SILENCE_SECONDS
    assert settings.BY_NAME["companion.afk_idle_seconds"].default == tracker_module.AFK_IDLE_SECONDS
    assert settings.BY_NAME["companion.projection_factor"].default == views.PROJECTION_FACTOR
    assert (settings.BY_NAME["companion.host"].default, settings.BY_NAME["companion.port"].default) == ("0.0.0.0", 8099)
    # The page's own sound defaults, used before the server's state arrives.
    app = (Path(views.__file__).parent / "web" / "app.js").read_text(encoding="utf-8")
    assert "const prefs = { on: true, volume: 0.5 };" in app
    assert (settings.BY_NAME["companion.sound.enabled"].default, settings.BY_NAME["companion.sound.volume"].default) == (True, 0.5)
    for name in ("vendor.auto_copy", "filters.watchdog"):
        assert settings.BY_NAME[name].default is True
    assert settings.BY_NAME["game.league"].default == settings.AUTO


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux folder layout")
def test_linux_folders_are_the_ones_used_before(monkeypatch):
    monkeypatch.delenv("POE2AGENT_CONFIG")
    monkeypatch.delenv("XDG_CONFIG_HOME")
    monkeypatch.delenv("XDG_DATA_HOME")
    assert settings.config_path() == Path.home() / ".config" / "poe2-agent" / "config.toml"
    assert settings.default_data_dir() == Path.home() / ".local" / "share" / "poe2-agent"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(Path.home() / "elsewhere"))
    assert settings.config_path() == Path.home() / "elsewhere" / "poe2-agent" / "config.toml"


def test_the_file_sets_values_and_the_environment_wins(config, monkeypatch, tmp_path):
    config(f"""\
        schema = 1
        [game]
        filter_dir = "filters-from-file"
        league = "Fate of the Vaal"
        [companion]
        port = 9000
        sound = {{ enabled = false, volume = 0.25 }}
        """)
    monkeypatch.delenv("POE2AGENT_FILTER_DIR")
    current = settings.current()
    assert (current.get("companion.port"), current.source("companion.port")) == (9000, "file")
    assert current.get("companion.sound.volume") == 0.25 and current.get("companion.sound.enabled") is False
    # A relative path is relative to the settings file's folder.
    assert paths.filter_dir() == config.path.parent / "filters-from-file"
    assert economy.default_league() == "Fate of the Vaal"
    monkeypatch.setenv("POE2AGENT_FILTER_DIR", str(tmp_path / "from-env"))
    assert paths.filter_dir() == tmp_path / "from-env"
    assert settings.current().source("game.filter_dir") == "env:POE2AGENT_FILTER_DIR"


def test_allowed_hosts_string_list(config, monkeypatch):
    env = "POE2AGENT_COMPANION_ALLOWED_HOSTS"
    monkeypatch.delenv(env)
    config('[companion]\nallowed_hosts = ["desk.example", "tablet.example"]\n')
    assert settings.get("companion.allowed_hosts") == ("desk.example", "tablet.example")
    monkeypatch.setenv(env, "other.example, tablet.example")
    assert settings.get("companion.allowed_hosts") == ("other.example", "tablet.example")
    monkeypatch.setenv(env, "other.example,,tablet.example")
    with pytest.raises(settings.SettingsError, match=r"companion\.allowed_hosts"):
        settings.load()
    monkeypatch.delenv(env)
    config('[companion]\nallowed_hosts = ["desk.example", ""]\n')
    with pytest.raises(settings.SettingsError, match=r"companion\.allowed_hosts"):
        settings.load()


def test_auto_paths_follow_the_file(config, monkeypatch, tmp_path):
    monkeypatch.delenv("POE2AGENT_FILTER_DIR")
    monkeypatch.delenv("POE2AGENT_CLIENT_LOG")
    planner = tmp_path / "planner"
    config(f"""\
        [game]
        filter_dir = {json.dumps(str(tmp_path / "filters"))}
        client_log = {json.dumps(str(tmp_path / "logs" / "Client.txt"))}
        """)
    assert paths.build_planner_dir() == tmp_path / "filters" / "BuildPlanner"
    assert paths.client_log() == tmp_path / "logs" / "Client.txt"
    config(f"""\
        [game]
        filter_dir = {json.dumps(str(tmp_path / "filters"))}
        build_planner_dir = {json.dumps(str(planner))}
        """)
    assert paths.build_planner_dir() == planner
    system = gamepaths.System.current()
    assert paths.client_log() == gamepaths.default_client_log(system) and not gamepaths.client_logs(system)


def test_data_dir_from_the_file_and_the_environment(config, monkeypatch, tmp_path):
    config(f'[paths]\ndata_dir = {json.dumps(str(tmp_path / "data"))}\n')
    assert paths.home() != tmp_path / "data", "POE2AGENT_HOME still wins"
    monkeypatch.delenv("POE2AGENT_HOME")
    assert paths.home() == tmp_path / "data"
    assert paths.state_dir() == tmp_path / "data" / "state"


def test_a_command_line_flag_wins_over_environment_and_file(config, monkeypatch, capsys):
    config("""\
        [vendor]
        profile = "boots-only"
        [vendor.profiles.boots-only]
        bands = [ { level = 1, movement = 10 }, { level = 30, movement = 20 } ]
        patterns = ['^{movement}% inc.*mov']
        """)
    assert cli.main(["vendor-regex", "--level", "35"]) == 0
    from_file = capsys.readouterr().out.strip()
    assert from_file == vendor.vendor_search(35, "boots-only").regex and "ch" not in from_file
    assert cli.main(["vendor-regex", "--level", "35", "--profile", "sorceress-campaign"]) == 0
    assert capsys.readouterr().out.strip() == vendor.vendor_search(35, "sorceress-campaign").regex
    monkeypatch.setenv("POE2AGENT_VENDOR_PROFILE", "sorceress-campaign")
    assert vendor.vendor_search(35).regex == vendor.vendor_search(35, "sorceress-campaign").regex


def test_vendor_profiles_merge_over_the_shipped_ones(config):
    shipped = vendor.vendor_search(20).regex
    config("""\
        [vendor.profiles.sorceress-campaign]
        patterns = ['^{movement}% inc.*mov']

        [vendor.profiles.my-witch]
        extends = "sorceress-campaign"
        gates = ['!^cor']
        """)
    replaced = vendor.vendor_search(20)
    assert replaced.regex != shipped and "stone" not in replaced.regex and replaced.band == "16–32"
    extended = vendor.vendor_search(20, "my-witch")
    assert extended.regex == shipped + ' "!^cor"', "extends starts from the shipped profile, not the override"


@pytest.mark.parametrize(("text", "message"), [
    ('[companion]\nport = "80a"\n', 'companion.port: expected an integer from 1 to 65535, got "80a"'),
    ("[companion]\nport = 0\n", "companion.port: expected an integer from 1 to 65535, got 0"),
    ("[companion]\nprojection_factor = true\n", "companion.projection_factor: expected a number from 0.5 to 5, got true"),
    ("[compannion]\nport = 1\n", "compannion: unknown key (did you mean companion?)"),
    ("[companion]\nprot = 1\n", "companion.prot: unknown key (did you mean companion.port?)"),
    ("companion = 3\n", "companion: expected a table, got 3"),
    ("schema = 2\n", "schema: expected 1, got 2"),
    ("[game]\nclient_log = \"\"\n", 'game.client_log: expected a path or "auto", got ""'),
    ("[trade]\nstudies = \"yes\"\n", 'trade.studies: expected true or false or "auto", got "yes"'),
    ("[trade]\nstudies = true\n", "trade.contact: needed when trade.studies is true"),
    ('[vendor]\nprofile = "nope"\n', 'vendor.profile: expected one of sorceress-campaign, got "nope"'),
    ('[vendor.profiles.x]\nextends = "nope"\n', 'vendor.profiles.x.extends: expected a shipped profile (sorceress-campaign), got "nope"'),
    ("[vendor.profiles.x]\nbands = [{ level = 1, movement = 10 }]\npatterns = ['{skills}']\n",
     "vendor.profiles.x.bands[0]: the patterns use {skills}, which this band does not set"),
    ("[vendor.profiles.x]\nbands = [{ level = 5 }, { level = 3 }]\npatterns = ['a']\n",
     "vendor.profiles.x.bands[1].level: expected a character level from 6 to 100"),
    ("[vendor.profiles.x]\nbands = [{ level = 1 }]\npatterns = ['" + "a" * 260 + "']\n",
     "vendor.profiles.x.bands[0]: Vendor profile x, level 1: 262 characters exceeds 250"),
    ("[vendor.profiles.x]\nband = []\n", "vendor.profiles.x.band: unknown key (did you mean bands?)"),
    ("[game\n", "not valid TOML"),
])
def test_validation_names_the_key(config, text, message):
    path = config(text)
    errors = settings.validate(path)
    assert any(error.startswith(message) for error in errors), errors
    with pytest.raises(settings.SettingsError) as raised:
        settings.current()
    assert message in str(raised.value)


def test_a_bad_edit_keeps_the_last_valid_settings(config, capsys):
    config("[companion]\nport = 9001\n")
    assert settings.get("companion.port") == 9001
    config("[companion]\nport = 'x'   # broken while running\n")
    assert settings.get("companion.port") == 9001
    assert "keeping the last valid settings" in capsys.readouterr().err
    config("[companion]\nport = 9002\n")
    assert settings.get("companion.port") == 9002


def test_settings_commands(config, capsys):
    path = config.path
    assert cli.main(["settings", "validate"]) == 0
    assert "no file" in capsys.readouterr().out
    assert cli.main(["settings", "init"]) == 0
    assert path.exists() and str(path) in capsys.readouterr().out
    template = path.read_text(encoding="utf-8")
    for key in settings.KEYS:
        assert f"# {key.name.rpartition('.')[2]} = " in template, key.name
    assert settings.parse(template, path) == ({}, {}, []), "the template changes nothing"
    assert cli.main(["settings", "init"]) == 1, "an existing file is kept"
    assert "--force" in capsys.readouterr().err
    assert cli.main(["settings", "validate"]) == 0
    assert "valid" in capsys.readouterr().out

    path.write_text("[companion]\nport = 9100\nunder_level_margin = -1\n", encoding="utf-8")
    assert cli.main(["settings", "validate"]) == 1
    err = capsys.readouterr().err
    assert "companion.under_level_margin: expected an integer from 0 to 20, got -1" in err
    assert cli.main(["vendor-regex", "--level", "5"]) == 1, "other commands refuse invalid settings"
    assert "companion.under_level_margin" in capsys.readouterr().err

    path.write_text("[companion]\nport = 9100\n", encoding="utf-8")
    assert cli.main(["settings", "show"]) == 0
    out = capsys.readouterr().out
    assert "companion.port = 9100    [file]" in out
    assert "companion.host = 0.0.0.0    [default]" in out
    assert "game.client_log = " in out and "[env:POE2AGENT_CLIENT_LOG]" in out
    assert cli.main(["settings", "show", "companion.sound", "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert [row["key"] for row in shown["settings"]] == ["companion.sound.enabled", "companion.sound.volume"]
    assert cli.main(["settings", "path"]) == 0
    assert str(path) in capsys.readouterr().out


def test_thresholds_reach_the_companion(config, tmp_path):
    assert views._level_state(10, 12) == "on"
    tracker = tracker_module.Tracker(tmp_path / "companion.db")
    tracker.last_line = 1000.0
    assert tracker.is_running(1000.0 + 300)
    zones = [{"area": "a", "status": "current", "best": 100, "seconds": 0}]
    config("""\
        [companion]
        under_level_margin = 1
        silence_seconds = 120
        afk_idle_seconds = 30
        projection_factor = 2.0
        """)
    assert views._level_state(10, 12) == "under"
    assert not tracker.is_running(1000.0 + 300)
    assert tracker_module.afk_idle_seconds() == 30
    assert views.project_act(zones, 0, settings.get("companion.projection_factor"))["eta"] == 200


def test_the_companion_serves_sound_defaults_and_the_chosen_profile(config, tmp_path):
    config("""\
        [companion.sound]
        enabled = false
        volume = 0.8
        """)
    log = tmp_path / "Client.txt"
    log.write_text("", encoding="utf-8")
    companion = Companion(db_path=tmp_path / "companion.db", log=log, controller=ControllerWatch())
    assert companion._vendor_auto_copy is False, "the scratch home sets POE2AGENT_VENDOR_AUTO_COPY=0"
    with TestClient(create_app(companion)) as client:
        assert client.get("/api/state").json()["prefsDefaults"] == {"on": False, "volume": 0.8}


def test_vendor_auto_copy_and_watchdog_follow_the_file(config, monkeypatch):
    monkeypatch.delenv("POE2AGENT_VENDOR_AUTO_COPY")
    monkeypatch.delenv("POE2AGENT_FILTER_WATCHDOG", raising=False)
    assert settings.get("vendor.auto_copy") is True and settings.get("filters.watchdog") is True
    config("[vendor]\nauto_copy = false\n[filters]\nwatchdog = false\n")
    # filters.watchdog is no longer used, but an older settings file that sets it still loads.
    assert settings.get("vendor.auto_copy") is False and settings.get("filters.watchdog") is False
    monkeypatch.setenv("POE2AGENT_VENDOR_AUTO_COPY", "1")
    assert settings.get("vendor.auto_copy") is True


def test_companion_host_and_port(config, monkeypatch):
    import uvicorn

    from poe2agent.companion import server

    calls = []
    monkeypatch.setattr(server, "create_app", lambda: "app")
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: calls.append(options))
    config('[companion]\nhost = "127.0.0.1"\nport = 9123\n')
    assert cli.main(["companion"]) == 0
    assert cli.main(["companion", "--port", "9200"]) == 0
    assert [(call["host"], call["port"]) for call in calls] == [("127.0.0.1", 9123), ("127.0.0.1", 9200)]


def test_trade_studies_are_opt_in_but_stay_on_where_used(config, monkeypatch, tmp_path):
    monkeypatch.delenv("POE2AGENT_TRADE_STUDIES")
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path / "data"))
    enabled, why = settings.trade_studies()
    assert not enabled and "new install" in why
    with pytest.raises(trade_study.TradeError, match="studies = true"):
        trade_study.require_enabled()
    # The owner's existing install: earlier studies in the data folder keep them on.
    studies = tmp_path / "data" / "trade" / "studies"
    studies.mkdir(parents=True)
    (studies / "20261101T000000-abcd.json").write_text("{}", encoding="utf-8")
    assert settings.trade_studies()[0]
    trade_study.require_enabled()
    config('[trade]\nstudies = false\n')
    assert settings.trade_studies() == (False, "file")
    config('[trade]\nstudies = true\ncontact = "me@example.com"\n')
    assert settings.trade_studies() == (True, "file")
    assert trade_client.user_agent().endswith("(contact: me@example.com)")


def test_without_a_contact_the_user_agent_is_unchanged(config):
    assert trade_client.user_agent() == trade_client.USER_AGENT
