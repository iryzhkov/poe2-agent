"""Campaign companion: log parsing, run tracking, reports and the web API, on synthetic logs."""

import json
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from poe2agent.companion import views
from poe2agent.companion.content import Content
from poe2agent.companion.logwatch import LogTailer, parse_line
from poe2agent.companion.server import Companion, create_app
from poe2agent.companion.views import live_state, run_report

ACT1 = """
act: 1
title: Act I
town: G1_town
route: [G1_1, G1_2, G1_3]
sideBosses:
  - {id: rust-king, name: The Rust King, zone: G1_3, reward: "+1 skill point", verdict: must}
  - {id: king, name: The King in the Mists, zone: G1_12, reward: "+30 Spirit", verdict: must}
zones:
  G1_1: {name: The Riverbank, objective: Kill the Bloated Miller, steps: [Go north], bosses: [The Bloated Miller], layout: {shape: linear, entrance: S, exit: {direction: N}}}
  G1_2:
    name: Clearfell
    objective: Find the Grelwood
    steps:
      - {text: Find the Mud Burrow entrance, at: W, zone: G1_3}
      - {text: Take the waypoint, at: C, kind: waypoint}
      - Head to the Grelwood
  G1_3: {name: The Red Vale, aliases: [G1_3a], bosses: [The Rust King]}
"""


def stamp(minute: int, second: int = 0) -> str:
    return f"2026/11/24 10:{minute:02d}:{second:02d} 123456 abcd1234"


def zone(minute: int, area: str, level: int) -> str:
    return f'{stamp(minute)} [DEBUG Client 1] Generating level {level} area "{area}" with seed 42'


def info(minute: int, text: str, second: int = 0) -> str:
    return f"{stamp(minute, second)} [INFO Client 1] {text}"


@pytest.fixture
def content(tmp_path: Path) -> Content:
    folder = tmp_path / "content"
    folder.mkdir()
    (folder / "act1.yaml").write_text(ACT1)
    return Content(folder)


def make(tmp_path: Path, content: Content, lines: list[str]) -> Companion:
    log = tmp_path / "Client.txt"
    log.write_text("\n".join(lines) + "\n")
    companion = Companion(db_path=tmp_path / "companion.db", log=log, content=content)
    companion.catch_up()
    return companion


def test_game_process_detection_and_cache(tmp_path, monkeypatch):
    from poe2agent.companion import game_process

    proc = tmp_path / "proc"
    proc.mkdir()
    client = proc / "222"
    client.mkdir()
    (client / "comm").write_bytes(b"wine64\n")
    (client / "cmdline").write_bytes(b"wine64\0C:\\Games\\pAtHoFeXiLeSteam.exe\0")
    monkeypatch.setattr(game_process.sys, "platform", "linux")
    now = 10
    monkeypatch.setattr(game_process, "monotonic", lambda: now)
    detector = game_process.GameProcess(proc)
    assert detector.running() is True

    (client / "cmdline").unlink()
    now += 2
    assert detector.running() is True
    now += 1
    assert detector.running() is False

    (client / "cmdline").write_bytes(b"/games/PathOfExile\0")
    assert game_process.scan_game_process(proc) is True
    (client / "comm").write_bytes(b"PathOfExileStea\n")
    assert game_process.scan_game_process(proc) is True
    assert game_process.scan_game_process(proc / "missing") is None

    monkeypatch.setattr(game_process.sys, "platform", "darwin")
    assert detector.running() is None


@pytest.mark.parametrize("cmdline", [
    b"rg\0PathOfExile\0",
    b"editor\0notes/pathofexile.md\0",
    b"bash\0-c\0rg PathOfExile\0",
    b"editor\0/games/PathOfExile\0",
    b"wine64\0C:\\PathOfExile\\launcher.exe\0",
])
def test_game_process_ignores_non_executable_mentions(tmp_path, cmdline):
    from poe2agent.companion.game_process import scan_game_process

    pid = tmp_path / "222"
    pid.mkdir()
    (pid / "comm").write_bytes(b"python3\n")
    (pid / "cmdline").write_bytes(cmdline)
    assert scan_game_process(tmp_path) is False


@pytest.mark.parametrize("proc_file", ["comm", "cmdline"])
def test_game_process_skips_vanished_pid(tmp_path, monkeypatch, proc_file):
    from poe2agent.companion.game_process import scan_game_process

    pid = tmp_path / "222"
    pid.mkdir()
    (pid / "comm").write_bytes(b"wine64\n")
    (pid / "cmdline").write_bytes(b"wine64\0PathOfExile.exe\0")
    read_bytes = Path.read_bytes

    def read_proc(path):
        if path == pid / proc_file:
            raise ProcessLookupError
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", read_proc)
    assert scan_game_process(tmp_path) is False


@pytest.mark.parametrize(
    ("process", "last_line_age", "offline", "running"),
    [(False, 1, True, True), (True, 3600, False, False),
     (None, 3600, True, False), (None, 1, False, True),
     (None, None, False, False), (False, None, True, False)],
)
def test_game_offline(tmp_path, monkeypatch, content, process, last_line_age, offline, running):
    import time

    companion = make(tmp_path, content, [])
    companion.tracker.last_line = None if last_line_age is None else time.time() - last_line_age
    monkeypatch.setattr(companion.game_process, "running", lambda: process)
    game = companion.state()["game"]
    assert game["process"] is process
    assert game["offline"] is offline
    assert game["running"] is running
    assert game["logPath"] == str(tmp_path / "Client.txt")


def test_filter_plans_endpoint(tmp_path, monkeypatch, content):
    import os

    from poe2agent import paths
    from poe2agent.filter_store import PlanStore

    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("POE2AGENT_FILTER_DIR", str(tmp_path / "game"))
    game = paths.filter_dir()
    assert game.is_relative_to(tmp_path) and paths.filter_plans_dir().is_relative_to(tmp_path)
    game.mkdir(parents=True)
    store = PlanStore()
    store.save({"name": "Campaign", "base": "Base", "output": "Quick", "rules": []})
    store.save({"name": "Maps", "rules": []})
    compiled = game / "Quick.filter"
    compiled.touch()
    os.utime(compiled, (2000, 2000))
    config = game / "poe2_production_Config.ini"
    config.write_text("item_filter_loaded_successfully=Quick.filter\n")
    os.utime(config, (1000, 1000))

    companion = make(tmp_path, content, [])
    with TestClient(create_app(companion)) as client:
        response = client.get("/api/filter/plans")
        assert response.status_code == 200
        assert response.json() == [
            {"name": "Campaign", "base": "Base", "output": "Quick", "ruleCount": 0,
             "compiledAt": 2000.0, "loadedAt": 1000.0, "selected": True, "needsReload": True},
            {"name": "Maps", "base": None, "output": "Maps", "ruleCount": 0,
             "compiledAt": None, "loadedAt": None, "selected": False, "needsReload": False},
        ]
        assert client.post("/api/filter/plans", json={}).status_code == 405


def test_parse_lines_and_ignore_chat():
    speakers = {"The Rust King"}
    assert parse_line(zone(1, "G1_4", 4)).data == {"areaLevel": 4, "area": "G1_4", "seed": "42"}
    assert parse_line(info(1, ": Hero (Sorceress) is now level 7")).data == {"character": "Hero", "class": "Sorceress", "level": 7}
    assert parse_line(info(1, ": Hero has been slain.")).kind == "death"
    assert parse_line(info(1, "[LOADING SCREEN] (Clearfell) Duration = 1.5 seconds")).data["seconds"] == 1.5
    assert parse_line(info(1, "Successfully allocated passive skill id: elemental14, name: Elemental Damage")).data["name"] == "Elemental Damage"
    assert parse_line(info(1, "The Rust King: Rust!"), speakers).data == {"speaker": "The Rust King"}
    assert parse_line(info(1, "SomePlayer: hello"), speakers) is None, "player chat must never be kept"
    assert parse_line(info(1, "#SomePlayer: global chat"), speakers) is None
    assert parse_line("garbage") is None


def test_tailer_reads_only_complete_new_lines(tmp_path):
    log = tmp_path / "log.txt"
    log.write_text("one\ntwo\npart", newline="")
    tailer = LogTailer(log)
    assert list(tailer.read()) == ["one", "two"]
    with log.open("a", newline="") as handle:
        handle.write("ial\r\nthree\r\n")  # the Windows client writes CRLF
    assert list(tailer.read()) == ["partial", "three"]
    log.write_text("new\n", newline="")  # replaced by a shorter file
    assert list(tailer.read()) == ["new"]


def test_tailer_offset_stays_at_a_line_end(tmp_path):
    log = tmp_path / "log.txt"
    log.write_text("one\ntwo\npart", newline="")
    tailer = LogTailer(log)
    lines = tailer.read()
    assert next(lines) == "one" and tailer.offset == 0, "a line counts as read once the caller moves on"
    assert next(lines) == "two" and tailer.offset == 4
    assert list(lines) == [] and tailer.offset == 8, "never past the half-written line"


def test_restart_in_the_middle_of_a_line_loses_nothing(tmp_path, content):
    log = tmp_path / "Client.txt"
    second = zone(3, "G1_2", 2)
    log.write_text(zone(0, "G1_1", 1) + "\n" + second[:30], newline="")
    companion = Companion(db_path=tmp_path / "companion.db", log=log, content=content)
    companion.catch_up()
    assert companion.tracker.area == "G1_1"
    assert int(companion.tracker._meta("log_offset")) == len(zone(0, "G1_1", 1)) + 1
    companion.tracker.db.close()
    with log.open("a", newline="") as handle:
        handle.write(second[30:] + "\n")
    again = Companion(db_path=tmp_path / "companion.db", log=log, content=content)
    again.catch_up()
    assert again.tracker.area == "G1_2", "the line finished after the restart is read whole"
    assert [row["area"] for row in again.tracker.visits(again.tracker.runs()[0]["id"])] == ["G1_1", "G1_2"]
    again.tracker.db.close()


def test_small_reads_split_lines_and_give_the_same_runs(tmp_path, content):
    lines = [zone(0, "G1_1", 1), info(1, ": Hero (Sorceress) is now level 2"), zone(5, "G1_2", 2), info(7, ": Hero has been slain.")]
    (tmp_path / "a").mkdir()
    whole = make(tmp_path / "a", content, lines)
    folder = tmp_path / "b"
    folder.mkdir()
    log = folder / "Client.txt"
    log.write_text("\n".join(lines) + "\n")
    chunked = Companion(db_path=folder / "companion.db", log=log, content=content)
    chunked.tailer.max_bytes = 150  # every read ends part-way through a line
    chunked.catch_up()
    assert chunked.tracker.runs() == whole.tracker.runs()
    assert int(chunked.tracker._meta("log_offset")) == log.stat().st_size


def test_a_bad_line_is_skipped_alone(tmp_path, content):
    companion = make(tmp_path, content, [zone(0, "G1_1", 1)])
    real = companion.tracker.handle

    def handle(event):
        if event.kind == "death":
            companion.tracker.db.execute("insert into deaths (run_id, time) values (1, 0)")
            raise ValueError("broken")
        return real(event)

    companion.tracker.handle = handle
    append(tmp_path, info(1, ": Hero has been slain."), zone(2, "G1_2", 2))
    companion.poll()
    assert companion.tracker.area == "G1_2", "the lines after a bad one are still applied"
    assert companion.tracker.db.execute("select count(*) from deaths").fetchone()[0] == 0, "and the bad line left nothing behind"
    assert int(companion.tracker._meta("log_offset")) == (tmp_path / "Client.txt").stat().st_size


def test_run_tracking_and_report(tmp_path, content):
    companion = make(
        tmp_path,
        content,
        [
            zone(0, "G1_1", 1),
            info(2, ": Hero (Sorceress) is now level 2"),
            zone(5, "G1_2", 2),
            info(7, ": Hero has been slain."),
            zone(8, "G1_town", 15),
            zone(9, "G1_2", 2),
            info(9, "[LOADING SCREEN] (Clearfell) Duration = 2.0 seconds"),
            zone(12, "G1_3", 3),
            info(13, "The Rust King: Rust!"),
            info(14, "SomePlayer: unrelated chat"),
        ],
    )
    runs = companion.tracker.runs()
    assert len(runs) == 1 and runs[0]["character"] == "Hero" and runs[0]["level"] == 2 and runs[0]["deaths"] == 1
    report = run_report(companion.tracker, companion.content, runs[0]["id"])
    by_area = {row["area"]: row for row in report["zones"]}
    assert by_area["G1_1"]["seconds"] == 300
    assert by_area["G1_2"]["seconds"] == 180 + 180 and by_area["G1_2"]["entries"] == 2
    assert report["town"] == {"seconds": 60, "trips": 1}
    assert report["deaths"][0]["zone"] == "Clearfell"
    assert report["loading"]["seconds"] == 2 and report["loading"]["screens"] == 1
    assert report["loading"]["overlapsZoneTime"] is True, "loading screens are inside zone visits"
    assert [(row["area"], row["reentries"]) for row in report["reentries"]] == [("G1_2", 1)]

    state = live_state(companion.tracker, companion.content, now=companion.tracker.entered + 30)
    assert state["zoneName"] == "The Red Vale" and state["mode"] == "field" and state["zoneSeconds"] == 30
    assert [boss["status"] for boss in state["sideBosses"]] == ["done", "pending"], "a side boss heard in the log counts as beaten"
    assert state["run"]["deathsThisAct"] == 1


def test_new_character_starts_new_run_and_idle_gap_is_not_counted(tmp_path, content):
    companion = make(
        tmp_path,
        content,
        [
            zone(0, "G1_1", 1),
            zone(5, "G1_2", 2),
            info(6, "noise line"),
            info(40, "noise after a long break"),  # 34 minutes of silence: game closed
            zone(41, "G1_3", 3),
            zone(45, "G1_1", 1),  # a fresh character on The Riverbank
            info(46, ": Other (Witch) is now level 2"),
        ],
    )
    runs = companion.tracker.runs()
    assert [run["character"] for run in runs] == ["Other", None]
    first = run_report(companion.tracker, companion.content, runs[1]["id"])
    by_area = {row["area"]: row for row in first["zones"]}
    assert by_area["G1_2"]["seconds"] == 60 + 60 + 60, "time up to the last line before the break, the minute the clocks ran on, then from the return"
    assert runs[1]["status"] == "abandoned"


def test_wounded_man_greeting_starts_new_character_run_at_once(tmp_path, content):
    lines = [
        zone(0, "G1_1", 1),
        info(1, ": Hero (Sorceress) is now level 7"),
        zone(5, "G1_2", 2),
        zone(10, "G1_1", 1),  # back on The Riverbank: the same Hero, or someone new?
    ]
    companion = make(tmp_path, content, lines)
    state = live_state(companion.tracker, companion.content, now=companion.tracker.entered + 5)
    assert state["run"]["identity"]["status"] == "uncertain"
    assert state["run"]["levelState"] is None, "an earlier character's level 7 says nothing about The Riverbank"
    with (tmp_path / "Client.txt").open("a") as handle:
        handle.write(info(11, "Wounded Man: By the First Ones! You're alive!") + "\n")
    companion.poll()
    runs = companion.tracker.runs()
    assert [(run["character"], run["level"], run["status"]) for run in runs] == [(None, 1, "active"), ("Hero", 7, "abandoned")]
    report = run_report(companion.tracker, companion.content, runs[0]["id"])
    assert [row["area"] for row in report["zones"]] == ["G1_1"], "the Riverbank entry moves to the new run"
    state = live_state(companion.tracker, companion.content, now=companion.tracker.entered + 5)
    assert state["run"]["identity"]["status"] == "confirmed" and state["run"]["levelState"] == "on"


def test_the_name_prompt_starts_a_new_run_on_the_riverbank_entry(tmp_path, content):
    lines = [
        zone(0, "G1_1", 1),
        info(1, ": Hero (Sorceress) is now level 7"),
        zone(5, "G1_2", 2),
        info(9, "Core::OpenVirtualKeyboard called with mode '0', default text '' and title 'Name'"),
        zone(10, "G1_1", 1),
    ]
    companion = make(tmp_path, content, lines)
    runs = companion.tracker.runs()
    assert [(run["character"], run["status"]) for run in runs] == [(None, "active"), ("Hero", "abandoned")]
    state = live_state(companion.tracker, companion.content, now=companion.tracker.entered + 5)
    assert state["run"]["identity"]["status"] == "confirmed" and state["run"]["seconds"] == 5, "the new run's clock starts at the entry"
    with (tmp_path / "Client.txt").open("a") as handle:
        handle.write(info(11, "Wounded Man: By the First Ones! You're alive!") + "\n")
    companion.poll()
    assert len(companion.tracker.runs()) == 2, "the greeting after it starts nothing more"


def test_wounded_man_greeting_on_a_fresh_run_changes_nothing(tmp_path, content):
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), info(1, "Wounded Man: By the First Ones! You're alive!")])
    assert len(companion.tracker.runs()) == 1


def test_towns_and_unknown_areas_get_readable_names(tmp_path, content):
    town = ACT1.replace("town: G1_town\n", "town: G1_town\ntownName: Clearfell Encampment\n")
    (tmp_path / "content" / "act1.yaml").write_text(town)
    content = Content(tmp_path / "content")
    lines = [
        zone(0, "G1_1", 1),
        zone(1, "G1_town", 15),
        zone(2, "HideoutCanal", 1),
        info(2, "[LOADING SCREEN] (Canal Hideout) Duration = 1.5 seconds"),
    ]
    companion = make(tmp_path, content, lines)
    assert content.zone_name("G1_town") == "Clearfell Encampment"
    assert live_state(companion.tracker, content)["zoneName"] == "Canal Hideout", "the loading screen names areas the content lacks"


def test_coming_back_carries_on_from_the_furthest_step_done(tmp_path):
    folder = tmp_path / "content"
    folder.mkdir()
    # Like the Grelwood: a waypoint, a side zone not taken, the zone that was done, then quest steps.
    steps = (
        "    steps:\n"
        "      - {text: Take the waypoint, kind: waypoint}\n"
        "      - {text: Side trip, zone: G1_9}\n"
        "      - {text: Go to the Red Vale, zone: G1_3}\n"
        "      - {text: Activate the seals, kind: quest}\n"
        "      - {text: Talk to Una, kind: quest}\n"
    )
    clearfell = ACT1.split("    steps:\n")[0] + steps + "  G1_3:" + ACT1.split("  G1_3:")[1]
    (folder / "act1.yaml").write_text(clearfell)
    content = Content(folder)
    walked = make(tmp_path, content, [zone(0, "G1_1", 1), zone(1, "G1_2", 2)])
    assert [step["status"] for step in live_state(walked.tracker, content)["steps"]] == ["todo", "current", "todo", "todo", "todo"], "walking in proves nothing, and a waypoint never leads"

    (tmp_path / "back").mkdir()
    back = make(tmp_path / "back", content, [zone(0, "G1_1", 1), zone(1, "G1_2", 2), zone(3, "G1_3", 3), zone(5, "G1_town", 15), zone(6, "G1_2", 2)])
    state = live_state(back.tracker, content)
    assert [step["status"] for step in state["steps"]] == ["done", "todo", "done", "todo", "todo"], "in from town proves the waypoint"
    assert state["goal"]["step"] is None, "the side trip was passed by, and nothing left here can be confirmed"


def test_a_story_step_done_implies_the_story_steps_before_it(tmp_path):
    folder = tmp_path / "content"
    folder.mkdir()
    steps = (
        "    steps:\n"
        "      - {text: Find Una, kind: quest}\n"
        "      - {text: Take the waypoint, kind: waypoint}\n"
        "      - {text: Kill the side boss, kind: sideboss}\n"
        "      - Walk to the tree\n"
        "      - {text: Activate the seals, kind: quest}\n"
        "      - {text: Talk to Una, kind: quest}\n"
    )
    (folder / "act1.yaml").write_text(ACT1.split("    steps:\n")[0] + steps + "  G1_3:" + ACT1.split("  G1_3:")[1])
    content = Content(folder)
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), zone(1, "G1_2", 2)])
    run_id = companion.tracker.active_run()["id"]
    companion.tracker.set_step(run_id, "G1_2", "4", True)  # the seals, tapped
    statuses = lambda: [step["status"] for step in live_state(companion.tracker, content)["steps"]]
    assert statuses() == ["done", "todo", "todo", "done", "done", "todo"], "story steps before the seals are done; side content is not"
    companion.tracker.set_step(run_id, "G1_2", "0", False)  # the player says Una was not found
    assert statuses()[0] == "todo", "a step unticked by hand stays open"


def test_steps_show_side_rewards_and_drop_worthless_side_content():
    from poe2agent.companion.views import with_side_rewards

    act = {
        "sideBosses": [
            {"name": "Beira of the Rotten Pack", "reward": "+10% Cold Resistance", "verdict": "must"},
            {"name": "Ervig, the Rotted Druid", "reward": "Uncut support gem", "verdict": "skip", "gems": [{"type": "support"}]},
            {"name": "Gerung, the Brambleghast", "reward": "nothing lasting", "verdict": "skip"},
        ]
    }
    steps = [
        {"index": 0, "text": "Skip the side paths", "kind": "skip", "status": "done"},
        {"index": 1, "text": "Kill Gerung in his arena", "kind": "sideboss", "status": "todo"},
        {"index": 2, "text": "Kill Beira of the Rotten Pack, then use her head", "kind": "sideboss", "status": "todo"},
        {"index": 3, "text": "Kill Ervig for a gem", "kind": "sideboss", "status": "todo"},
        {"index": 4, "text": "Leave north", "kind": "zone-exit", "status": "todo"},
    ]
    shown = with_side_rewards(steps, act)
    assert [(step["index"], step["status"], step.get("reward")) for step in shown] == [
        (2, "todo", "+10% Cold Resistance"),
        (3, "todo", "Uncut support gem"),
        (4, "todo", None),
    ], "skip advice and a side boss with nothing lasting are left out"


def test_steps_complete_by_zone_and_by_tap(tmp_path, content):
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), zone(3, "G1_2", 2)])
    statuses = lambda: [step["status"] for step in live_state(companion.tracker, companion.content)["steps"]]
    assert statuses() == ["current", "todo", "todo"]
    with (tmp_path / "Client.txt").open("a") as handle:
        handle.write(zone(5, "G1_3", 3) + "\n" + zone(6, "G1_2", 2) + "\n")
    companion.poll()
    assert statuses() == ["done", "todo", "todo"], "entering the zone a step leads to completes it"
    with TestClient(create_app(companion)) as client:
        assert client.post("/api/steps", json={"area": "G1_2", "done": 2}).json() == {"ok": True}
        steps = client.get("/api/state").json()["steps"]
    assert [step["status"] for step in steps] == ["done", "done", "todo"]
    assert steps[1]["at"] == "C" and steps[2]["text"] == "Head to the Grelwood"


def test_static_files_are_revalidated(tmp_path, content):
    companion = make(tmp_path, content, [zone(0, "G1_1", 1)])
    with TestClient(create_app(companion)) as client:
        response = client.get("/static/style.css")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-cache"
    assert response.headers["etag"]


def test_exchange_page_and_api(tmp_path, content, monkeypatch):
    from poe2agent import arbitrage

    scan = {"scannedAt": "2027-01-15T08:00:00Z", "league": "Fixture League", "spot": {
        "units": {"divine": 1.0, "exalted": 400.0, "chaos": 10.0}, "minVolumeDivine": 0.0,
        "exchange": [{"item": "Cheap Orb", "category": "Currency", "rates": {"exalted": 50.0, "chaos": 1.5},
                      "volumes": {"exalted": 60.0, "chaos": 60.0}}],
        "currencyValues": {}}}
    monkeypatch.setattr(arbitrage, "_latest", scan)
    companion = make(tmp_path, content, [zone(0, "G1_1", 1)])
    with TestClient(create_app(companion)) as client:
        page = client.get("/exchange")
        data = client.get("/api/exchange").json()
    assert page.status_code == 200 and "/static/exchange.js" in page.text
    assert data["threeWay"][0]["item"] == "Cheap Orb" and data["league"] == "Fixture League"


def test_points_best_rewards_and_game_status(tmp_path, content):
    lines = [
        zone(0, "G1_1", 1), zone(2, "G1_2", 2), zone(4, "G1_3", 3), zone(6, "G1_town", 15), zone(7, "G2_1", 16),  # an earlier, faster run
        zone(10, "G1_1", 1),
        info(10, ": Hero (Sorceress) is now level 2", 30),  # a new character: the first run had gone past Act 1
        info(11, ": Hero (Sorceress) is now level 4"),
        info(11, "Successfully allocated passive skill id: a, name: A"),
        info(11, "Successfully allocated passive skill id: b, name: B"),
        info(11, "Successfully unallocated passive skill id: b, name: B"),
        zone(15, "G1_2", 2),
        zone(18, "G1_3", 3),
        info(19, "The Rust King: Rust!"),
        zone(20, "G1_town", 15),
    ]
    companion = make(tmp_path, content, lines)
    runs = companion.tracker.runs()
    assert len(runs) == 2, "entering The Riverbank after other zones starts a new run"
    state = live_state(companion.tracker, companion.content, now=companion.tracker.entered + 10)
    points = state["run"]["passivePoints"]
    assert points == {
        "earned": 4, "spent": 1, "unspent": 3, "estimate": True, "source": "estimate", "inferredWeaponSet": 0, "unconfirmed": 0, "assumed": 0, "overspent": 0,
        "weaponSet": {"earned": 0, "spent": 0, "perSet": [0, 0], "unspent": 0, "unconfirmed": 0, "assumed": 0},
    }, "3 from levels, 1 from the Rust King, heard"
    assert state["rewardsToCollect"] == [
        {"name": "The Rust King", "reward": "+1 skill point", "zone": "The Red Vale", "status": "confirmed", "confidence": None}
    ]
    companion.tracker.set_boss(state["run"]["id"], "The Rust King", "open")
    points = live_state(companion.tracker, companion.content, now=companion.tracker.entered + 10)["run"]["passivePoints"]
    assert points["earned"] == 3, "the player's word that he was not beaten wins over the log"
    companion.tracker.area = "G1_3"
    best = live_state(companion.tracker, companion.content)["run"]["versusBest"]
    assert best["zoneBest"] == 120 and best["atEntry"] == 480 and best["bestAtEntry"] == 240 and best["entryDelta"] == 240
    assert state["game"]["running"] is True, "the last log line was 10 seconds before"
    later = live_state(companion.tracker, companion.content, now=companion.tracker.entered + 3600)
    assert later["game"]["running"] is False, "an hour without log lines means the game is not running"


def test_filter_stage_from_plan(tmp_path):
    from poe2agent.companion.stage import FilterStage
    from poe2agent.filter_store import PlanStore
    from poe2agent.library import Area, AreaLadder

    PlanStore().save(
        {
            "name": "Stage Test",
            "milestones": {"es_switch": "act:2"},
            "rules": [
                {"name": "hide-es", "action": "hide", "to": "es_switch", "note": "armour and evasion only"},
                {"name": "hide-armour", "action": "hide", "from": "es_switch"},
            ],
        }
    )
    stage = FilterStage(use_settings=False)
    stage._ladder = AreaLadder([Area("G1_1", "The Riverbank", 1, 1), Area("G2_1", "Vastiri Outskirts", 2, 16)])
    result = stage("Stage Test.filter", 5)
    assert result["active"] == ["armour and evasion only"]
    assert result["next"]["areaLevel"] == 16 and result["next"]["starts"] == ["hide armour"] and result["next"]["ends"] == ["armour and evasion only"]
    assert stage("Some Other.filter", 5) == {"filter": "Some Other.filter", "plan": None}
    assert stage(None, 5) is None


def test_points_left_behind_in_an_earlier_act_cover_a_shortfall_and_unspent_is_never_negative(tmp_path):
    folder = tmp_path / "content"
    folder.mkdir()
    (folder / "act1.yaml").write_text(ACT1)
    (folder / "act2.yaml").write_text("act: 2\ntitle: Act II\ntown: G2_town\nroute: [G2_1]\nzones:\n  G2_1: {name: Vastiri Outskirts}\n")
    content = Content(folder)
    allocate = [info(2, f"Successfully allocated passive skill id: {node}, name: {node}") for node in ("a", "b", "c")]
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), info(1, ": Hero (Sorceress) is now level 3"), *allocate])
    points = live_state(companion.tracker, content, now=companion.tracker.entered + 10)["run"]["passivePoints"]
    assert (points["earned"], points["spent"], points["unspent"], points["overspent"]) == (2, 3, 0, 1), "never a negative number of points to spend"
    assert points["unconfirmed"] == 0, "the Rust King's act is the current one: he may still be ahead"

    with (tmp_path / "Client.txt").open("a") as handle:
        handle.write(zone(5, "G2_1", 16) + "\n")
    companion.catch_up()
    points = live_state(companion.tracker, content, now=companion.tracker.entered + 10)["run"]["passivePoints"]
    assert (points["earned"], points["unconfirmed"], points["assumed"], points["unspent"], points["overspent"]) == (2, 1, 1, 0, 0), (
        "Act I is behind: its open quest point explains the third node"
    )


def test_filter_warning_names_a_wrong_or_recompiled_filter(tmp_path, monkeypatch, content):
    import os

    from poe2agent import paths
    from poe2agent.companion.stage import FilterStage
    from poe2agent.filter_store import PlanStore

    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("POE2AGENT_FILTER_DIR", str(tmp_path / "game"))
    game = paths.filter_dir()
    assert game.is_relative_to(tmp_path) and paths.filter_plans_dir().is_relative_to(tmp_path)
    game.mkdir(parents=True)
    stage = FilterStage()
    online = {"filter": "JVxKM9hX", "ok": True, "time": 2000.0}
    assert stage.warning(stage.loaded(online, None)) is None, "without filter plans there is nothing to compare with"

    PlanStore().save({"name": "Storm", "output": "Storm Sorc Campaign", "milestones": {}, "rules": []})
    settings = game / "poe2_production_Config.ini"
    settings.write_text("item_filter=Storm Sorc Campaign.filter\nitem_filter_loaded_successfully=Storm Sorc Campaign.filter\n")
    os.utime(settings, (1000, 1000))
    compiled = game / "Storm Sorc Campaign.filter"
    compiled.write_text("Show\n")
    os.utime(compiled, (900, 900))

    loaded = stage.loaded(online, 1990.0)
    assert loaded == {"filter": "JVxKM9hX", "time": 2000.0, "source": "log"}, "reloaded after this start and after the settings changed"
    assert stage.warning(loaded) == {"kind": "unplanned", "filter": "JVxKM9hX", "source": "log", "planned": ["Storm Sorc Campaign"]}

    loaded = stage.loaded(online, 3000.0)
    assert loaded == {"filter": "Storm Sorc Campaign.filter", "time": 3000.0, "source": "settings"}, "a start without an online reload"
    assert stage.warning(loaded) is None
    os.utime(compiled, (3100, 3100))
    assert stage.warning(loaded) == {"kind": "reload", "filter": "Storm Sorc Campaign", "plan": "Storm", "compiled": 3100.0, "loaded": 3000.0}

    os.utime(settings, (2500, 2500))
    loaded = stage.loaded(online, 1990.0)
    assert loaded == {"filter": "Storm Sorc Campaign.filter", "time": 2500.0, "source": "settings"}, "selected after the online reload"

    # Through the live state: the log's game start and online reload, newer than the settings file.
    os.utime(settings, (1000, 1000))
    opening = "2026/11/24 10:00:00 ***** LOG FILE OPENING *****"
    reload_line = info(1, "[Item Filter] Finished reloading online filter JVxKM9hX. Result: true. Hash: 0. Type: Normal. Message: ")
    companion = make(tmp_path, content, [opening, reload_line, zone(2, "G1_1", 1)])
    assert companion.tracker.game_start is not None
    state = views.snapshot(companion.tracker, content, now=companion.tracker.entered + 10, filter_stage=stage)
    assert state["filterWarning"]["kind"] == "unplanned" and state["filterWarning"]["filter"] == "JVxKM9hX"
    assert state["filterStage"] == {"filter": "JVxKM9hX", "plan": None}, "the stage is the loaded filter's, not the settings file's"
    compact = views.snapshot(companion.tracker, content, now=companion.tracker.entered + 10, filter_stage=stage, detail="compact")
    assert compact["filterWarning"] == state["filterWarning"]


def test_notes_and_run_resolution(tmp_path, content):
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), zone(1, "G1_2", 2)])
    with TestClient(create_app(companion)) as client:
        assert client.post("/api/notes", json={"area": "G1_2", "exitAt": "bad"}).status_code == 400
        assert client.post("/api/notes", json={"area": "G1_2", "exitAt": "ne"}).json() == {"ok": True}
        assert client.post("/api/notes", json={"area": "G1_2", "note": "exit was behind the bridge"}).json() == {"ok": True}
        state = client.get("/api/state").json()
    assert state["yourNote"] == "exit was behind the bridge"
    from poe2agent.companion.views import resolve_run

    assert resolve_run(companion.tracker, "current") == companion.tracker.runs()[0]["id"]
    with pytest.raises(KeyError):
        resolve_run(companion.tracker, "last")


def test_shipped_content_is_consistent():
    shipped = Content()
    assert len(shipped.acts) == 7, "six acts and the 0.5 interludes"
    assert shipped.final_act()["act"] == 6, "the campaign ends with Act VI"
    compass = {"N", "NE", "E", "SE", "S", "SW", "W", "NW", "C"}
    towns = {act["town"] for act in shipped.acts} | {town for act in shipped.acts for town in act.get("towns") or {}}
    for act in shipped.acts:
        for zone_id in act["route"]:
            assert shipped.zone(zone_id), f"route zone {zone_id} has no entry"
        for boss in act["sideBosses"]:
            assert shipped.zone(boss["zone"]) or boss["zone"] in towns, f"side boss {boss['name']} is in unknown zone {boss['zone']}"
        for zone_id, zone in act["zones"].items():
            layout = zone.get("layout") or {}
            for poi in layout.get("pois") or []:
                assert poi.get("at") is None or poi["at"] in compass, (zone_id, poi)
            for step in zone.get("steps") or []:
                if isinstance(step, dict):
                    assert step.get("at") is None or step["at"] in compass, (zone_id, step)
                    assert step.get("zone") is None or shipped.zone(step["zone"]) or step["zone"] in towns, (zone_id, step)
    assert "The King in the Mists" in shipped.known_speakers()


def test_reaching_the_endgame_town_after_act_six_ends_the_campaign():
    from poe2agent.companion.views import campaign_end

    shipped = Content()
    visits = [{"area": "G6_town", "entered": 1.0}, {"area": "G6_6_2", "entered": 2.0}, {"area": "G_Endgame_Town", "entered": 3.0}]
    end = campaign_end(shipped, {}, visits)
    assert end and end["act"] == "Act 6" and end["at"] == 3.0 and end["how"] == "next"
    assert campaign_end(shipped, {}, [visits[0], visits[2]]) is None, "the town alone is not the end of Act VI"


def test_uncut_gem_sources_are_tracked_whatever_their_verdict(tmp_path):
    folder = tmp_path / "content"
    folder.mkdir()
    gems = ACT1.replace(
        "  - {id: king,",
        "  - {id: devourer, name: The Devourer, zone: G1_2, reward: gems, verdict: skip, gems: [{type: skill, level: 2}, {type: support, from: Renly}]}\n  - {id: king,",
    )
    (folder / "act1.yaml").write_text(gems)
    (folder / "act2.yaml").write_text(
        "act: 2\ntown: G2_town\nroute: [G2_1]\nzones:\n  G2_1: {name: Outskirts}\n"
        "sideBosses: [{id: later, name: Later, zone: G2_1, reward: gem, verdict: skip, gems: [{type: spirit}]}]\n"
    )
    content = Content(folder)
    assert not [line for line in content.problems() if "gem" in line]
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), zone(1, "G1_2", 2)])
    state = live_state(companion.tracker, content, now=companion.tracker.entered + 5)
    assert state["run"]["uncutGems"] == {"collected": 0, "available": 2}, "only the acts reached so far count"
    devourer = next(boss for boss in state["sideBosses"] if boss["name"] == "The Devourer")
    assert devourer["gems"] == [{"type": "skill", "level": 2}, {"type": "support", "from": "Renly"}]
    companion.tracker.set_boss(state["run"]["id"], "The Devourer", "confirmed")
    state = live_state(companion.tracker, content, now=companion.tracker.entered + 5)
    assert state["run"]["uncutGems"] == {"collected": 2, "available": 2}

    (folder / "act2.yaml").write_text(
        "act: 2\ntown: G2_town\nroute: [G2_1]\nzones:\n  G2_1: {name: Outskirts}\n"
        "sideBosses: [{id: bad, name: Bad, zone: G2_1, reward: gem, verdict: skip, gems: [{type: ruby, level: high}, x]}]\n"
    )
    problems = "\n".join(Content(folder).problems())
    assert "gem 0 type: 'ruby'" in problems and "gem 0: level must be a whole number" in problems and "gem 1: must be a mapping" in problems


def test_shipped_content_passes_the_schema_check():
    shipped = Content()
    assert shipped.problems() == []
    assert shipped.revision == "0.5.5 r5, 1.0 r1"
    assert all(act["patch"] == ("1.0" if act["act"] in (5, 6) else "0.5.5") for act in shipped.acts), "Acts V and VI are new in 1.0"
    speakers = shipped.known_speakers()
    for name in ("Goddess of Justice (Chapel)", "The Silent Hall (Navali's Gift)", "Yama, the White", "Omniphobia, Fear Manifest"):
        assert shipped.side_boss(name)["detect"] == "manual", "altars and quests are confirmed by hand"
    assert "Goddess of Justice (Chapel)" not in speakers and "The Silent Hall (Navali's Gift)" not in speakers


def test_content_refuses_duplicates_and_reports_schema_problems(tmp_path):
    from poe2agent.companion.content import ContentError

    folder = tmp_path / "content"
    folder.mkdir()
    (folder / "act1.yaml").write_text(ACT1 + "  G1_2: {name: Clearfell again}\n")
    with pytest.raises(ContentError, match="duplicate key 'G1_2'"):
        Content(folder)
    (folder / "act1.yaml").write_text(ACT1)
    (folder / "act2.yaml").write_text("act: 2\ntown: G2_town\nroute: []\nsideBosses: []\nzones:\n  G2_1: {name: Outskirts, aliases: [G1_3]}\n")
    with pytest.raises(ContentError, match="'G1_3' is already used by G1_3 in act1.yaml"):
        Content(folder)
    (folder / "act2.yaml").write_text(
        "act: 2\ntitle: Act II\ntown: G2_town\npatch: 0.5.5\ncontentRevision: 1\nroute: [G2_1, G2_9]\n"
        "sideBosses: [{id: x, name: X, zone: G2_1, reward: r, verdict: maybe}]\n"
        "zones:\n  G2_1: {name: Outskirts, route: sometimes, steps: [{text: go, at: up, kind: walk, zone: G9_9}], layout: {shape: blob, exit: {direction: NNE}}}\n"
    )
    problems = "\n".join(Content(folder).problems())
    for expected in (
        "act1.yaml: missing patch",
        "route zone G2_9 has no entry",
        "side boss x verdict: 'maybe'",
        "G2_1 route: 'sometimes'",
        "G2_1 step 0 kind: 'walk'",
        "G2_1 step 0 at: 'up'",
        "G2_1 step 0: leads to unknown zone G9_9",
        "G2_1 layout shape: 'blob'",
        "G2_1 exit direction: 'NNE'",
    ):
        assert expected in problems


def test_bad_requests_change_nothing(tmp_path, content):
    companion = make(tmp_path, content, [zone(0, "G1_1", 1)])
    with TestClient(create_app(companion)) as client:
        active = client.get("/api/runs").json()[0]
        assert client.post("/api/runs/start", json={"label": {}}).status_code == 400
        assert client.post("/api/runs/start", content=b"[1]", headers={"Content-Type": "application/json"}).status_code == 400
        assert client.post("/api/steps", json={"area": "G1_1", "done": "2"}).status_code == 400
        assert client.post("/api/steps", json={"done": 1}).status_code == 400
        assert client.post("/api/notes", json={"area": 5}).status_code == 400
        assert client.post(f"/api/runs/{active['id']}/label", json={"label": 7}).status_code == 400
        runs = client.get("/api/runs").json()
    assert len(runs) == 1 and runs[0]["status"] == "active", "a rejected request must not end the run"


def test_played_time_stops_a_minute_after_the_last_log_line_everywhere(tmp_path, content):
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), info(1, "noise")])
    tracker = companion.tracker
    later = tracker.last_line + 3600  # an hour later, nothing new in the log
    assert not tracker.is_running(later)
    run_id = tracker.runs()[0]["id"]
    assert tracker.played_seconds(run_id, later) == 120
    assert live_state(tracker, companion.content, now=later)["run"]["seconds"] == 120
    tracker.stop_run(later)
    assert run_report(tracker, companion.content, run_id)["run"]["seconds"] == 120, "stopping during a break must not count it"


def test_quiet_game_is_pushed_to_the_page(tmp_path, content):
    companion = make(tmp_path, content, [zone(0, "G1_1", 1)])
    companion._running = (True, True)  # the page last heard that the game was running
    assert companion.poll() is True, "the switch to not running must reach the page"
    assert companion.poll() is False, "and is sent once"


def test_second_character_started_early_gets_its_own_run(tmp_path, content):
    companion = make(
        tmp_path,
        content,
        [
            zone(0, "G1_1", 1),
            info(1, ": Hero (Sorceress) is now level 2"),
            zone(2, "G1_2", 2),
            zone(3, "G1_1", 1),
            info(4, ": Other (Witch) is now level 2"),
        ],
    )
    runs = companion.tracker.runs()
    assert [(run["character"], run["status"]) for run in runs] == [("Other", "active"), ("Hero", "abandoned")]
    other = run_report(companion.tracker, companion.content, runs[0]["id"])
    assert [row["area"] for row in other["zones"]] == ["G1_1"]


def test_manual_new_run_closes_the_old_runs_zone(tmp_path, content):
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), info(2, "noise")])
    tracker = companion.tracker
    old = tracker.runs()[0]["id"]
    tracker.start_run(tracker.last_line)
    assert tracker.played_seconds(old, tracker.last_line + 3600) == 120, "the abandoned run stops gaining time"


def test_best_act_time_leaves_out_breaks(tmp_path, content):
    from poe2agent.companion.views import best_split

    companion = make(
        tmp_path,
        content,
        [
            zone(0, "G1_1", 1),
            zone(5, "G1_2", 2),
            info(6, "noise"),
            info(40, "back after a break"),  # 34 silent minutes inside Act 1
            zone(42, "G2_1", 16),
            zone(45, "G1_1", 1),  # a new character, so the first run is finished with Act 1
            info(46, ": Other (Witch) is now level 2"),
        ],
    )
    assert best_split(companion.tracker, content, "Act 1", exclude=companion.tracker.runs()[0]["id"]) == 5 * 60 + 60 + 60 + 120


def test_corrections_in_an_alias_zone_are_found_again(tmp_path):
    folder = tmp_path / "content"
    folder.mkdir()
    (folder / "act2.yaml").write_text(
        "act: 2\ntown: G2_town\nroute: [G2_3]\nsideBosses: []\nzones:\n  G2_3: {name: The Halani Gates, aliases: [G2_3a], layout: {entrance: S, exit: {direction: N}}}\n"
    )
    companion = make(tmp_path, Content(folder), [zone(0, "G1_1", 1), zone(1, "G2_3a", 20)])
    with TestClient(create_app(companion)) as client:
        client.post("/api/notes", json={"area": "G2_3a", "exitAt": "E", "note": "east this time"})
        state = client.get("/api/state").json()
    assert state["yourNote"] == "east this time" and state["layout"]["exit"]["direction"] == "E"


def append(tmp_path: Path, *lines: str) -> None:
    with (tmp_path / "Client.txt").open("a") as handle:
        handle.write("\n".join(lines) + "\n")


def test_time_with_the_afk_flag_on_counts_nowhere(tmp_path, content):
    companion = make(
        tmp_path,
        content,
        [
            zone(0, "G1_1", 1),
            info(2, ": AFK mode is now ON."),
            info(5, ": AFK mode is now OFF."),
            zone(6, "G1_2", 2),
            info(7, ": AFK mode is now ON."),
            zone(8, "G1_town", 15),  # nobody changes zone while away: this ends the AFK interval
            zone(9, "G1_2", 2),
        ],
    )
    tracker = companion.tracker
    assert tracker.afk is False
    run_id = tracker.runs()[0]["id"]
    report = run_report(tracker, companion.content, run_id)
    by_area = {row["area"]: row for row in report["zones"]}
    assert by_area["G1_1"]["seconds"] == 180 and by_area["G1_1"]["entries"] == 1, "two minutes, then one after coming back"
    assert by_area["G1_2"]["seconds"] == 60 + 60, "a minute before the flag, and one since coming back"
    assert report["acts"]["Act 1"] == 180 + 120 + 60 and report["run"]["afkSeconds"] == 0
    assert report["actBreakdown"]["Act 1"] == {"field": 300, "town": 60, "total": 360, "afk": 0}
    split = report["splits"][0]
    assert (split["act"], split["title"], split["seconds"], split["fieldSeconds"]) == ("Act 1", "Act I", 360, 300)
    assert [(z["area"], z["status"], z["seconds"], z["best"]) for z in split["zones"]] == [
        ("G1_1", "done", 180, None),
        ("G1_2", "done", 120, None),
        ("G1_3", "todo", None, None),
    ], "the act's route in order, with no colour to give when there is no other run"
    state = live_state(tracker, companion.content, now=tracker.entered + 30)
    assert state["afk"] is False and state["afkSince"] is None and state["zoneAfkSeconds"] == 0
    assert state["run"]["seconds"] == 5 * 60 + 30 and state["game"]["ticking"] is True


def test_open_afk_interval_ends_at_the_cutoff(tmp_path, content, monkeypatch):
    import time as clock
    import datetime as dt

    # The server reads the log while the game is still running (30 s after its last line).
    now = [dt.datetime(2026, 11, 24, 10, 2, 30).timestamp()]
    monkeypatch.setattr(clock, "time", lambda: now[0])
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), info(1, ": AFK mode is now ON."), info(2, "noise")])
    tracker = companion.tracker
    last = tracker.last_line
    state = live_state(tracker, companion.content, now=last + 30)
    assert state["afk"] is True and state["afkReason"] == "flag" and state["afkSince"] == last - 60
    assert state["zoneSeconds"] == state["run"]["seconds"] == 60 and state["game"]["ticking"] is False, "the clocks stopped at the flag"
    assert live_state(tracker, companion.content, now=last + 3600)["zoneSeconds"] == 60

    # A server restarted while the game is closed ends the interval where played time ends.
    now[0] = last + 3600  # an hour later, the game is no longer writing
    again = Companion(db_path=tmp_path / "companion.db", log=tmp_path / "Client.txt", content=content)
    again.catch_up()
    rows = again.tracker.db.execute("select started, ended from afk").fetchall()
    assert [(row["started"], row["ended"]) for row in rows] == [(last - 60, last + 60)]
    again.tracker.db.close()


def test_afk_interval_is_closed_when_the_game_was_closed(tmp_path, content):
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), info(1, ": AFK mode is now ON."), info(2, "noise")])
    tracker = companion.tracker
    last = tracker.last_line
    append(tmp_path, "2026/11/24 10:40:00 ***** LOG FILE OPENING *****", info(41, "noise"))
    companion.poll()
    assert tracker.afk is False, "a restarted game is not AFK"
    row = tracker.db.execute("select started, ended from afk").fetchone()
    assert (row["started"], row["ended"]) == (last - 60, last + 60)
    assert tracker.played_seconds(tracker.runs()[0]["id"], tracker.last_line) == 60


class FakeController:
    """Stands in for ControllerWatch: the time of the last input, or None for no controller."""

    def __init__(self, last: float | None = None) -> None:
        self.last = last

    def poll(self) -> float | None:
        return self.last


def test_controller_left_alone_counts_as_afk(tmp_path, content):
    log = tmp_path / "Client.txt"
    log.write_text(zone(0, "G1_1", 1) + "\n")
    pad = FakeController()
    companion = Companion(db_path=tmp_path / "companion.db", log=log, content=content, controller=pad)
    companion.catch_up()
    tracker = companion.tracker
    start = tracker.entered
    run_id = tracker.runs()[0]["id"]

    companion.poll(now=start + 1000)
    assert tracker.afk is False and tracker.controller is False, "without a controller only the game's flag counts"

    pad.last = start + 1010
    companion.poll(now=start + 1060)
    assert tracker.afk is False and tracker.controller is True
    companion.poll(now=start + 1010 + 95)
    assert tracker.afk is True and tracker.idle is True
    assert tracker.afk_since() == start + 1010, "after 90 seconds without input, AFK counts from the last input"
    state = live_state(tracker, companion.content, now=start + 1010 + 95)
    assert state["afk"] is True and state["afkReason"] == "idle" and state["controller"] is True

    pad.last = start + 1400
    companion.poll(now=start + 1401)
    assert tracker.afk is False
    assert tracker.afk_pieces(run_id, until=start + 1500) == [
        {"start": start + 1010, "end": start + 1400, "seconds": 390, "area": "G1_1", "reason": "idle"}
    ]

    # The flag and the idle controller together make one interval, open until both are over.
    companion.poll(now=start + 1400 + 200)
    tracker.handle(parse_line(info(0, ": AFK mode is now ON.")))
    pad.last = start + 1700
    companion.poll(now=start + 1701)
    assert tracker.afk is True and tracker.idle is False and tracker.afk_since() == start + 1400

    # A zone change in the log means the player is there, whatever the controller says.
    append(tmp_path, zone(40, "G1_2", 2))
    companion.poll(now=start + 40 * 60 + 60)
    assert tracker.afk is False and tracker.afk_flag is False
    companion.poll(now=start + 40 * 60 + 91)
    assert tracker.afk is True, "90 seconds after the zone change with no input"
    assert tracker.afk_since() == start + 40 * 60


@pytest.mark.linux_only
def test_controller_watch_reads_gamepads_only(tmp_path):
    from poe2agent.companion.inputwatch import EV_ABS, EV_KEY, EVENT, RESCAN_SECONDS, ControllerWatch

    devices, sysfs = tmp_path / "input", tmp_path / "sys"
    devices.mkdir()
    for name, keys in (("event0", "1000000000000 0 0 0 0"), ("event1", "fffffffffffffffe")):  # a gamepad and a keyboard
        (sysfs / name / "device" / "capabilities").mkdir(parents=True)
        (sysfs / name / "device" / "capabilities" / "key").write_text(keys + "\n")
        (devices / name).write_bytes(b"")
    (devices / "js0").write_bytes(b"")

    def send(name: str, kind: int, code: int, value: int) -> None:
        with (devices / name).open("ab") as handle:
            handle.write(EVENT.pack(0, 0, kind, code, value))

    now = [100.0]
    watch = ControllerWatch(devices, sysfs, clock=lambda: now[0])
    assert watch.poll() == 100 and list(watch.devices) == ["event0"], "connecting counts as the first input"
    now[0] = 150
    assert watch.poll() == 100
    send("event0", EV_KEY, 0x130, 1)
    now[0] = 160
    assert watch.poll() == 160
    send("event0", EV_ABS, 0, 3)  # a stick drifting around its centre
    now[0] = 170
    assert watch.poll() == 160
    send("event0", EV_ABS, 0, 200)
    now[0] = 180
    assert watch.poll() == 180
    send("event1", EV_KEY, 30, 1)  # the keyboard is not watched
    now[0] = 190
    assert watch.poll() == 180
    (devices / "event0").unlink()
    now[0] = 190 + RESCAN_SECONDS
    assert watch.poll() is None and not watch.devices, "no controller: the caller falls back to the game's flag"
    watch.close()


def test_delta_bar_data_against_the_best_earlier_run(tmp_path, content):
    lines = [
        # An earlier, faster run that finished Act 1 by going on to Act 2.
        zone(0, "G1_1", 1), zone(2, "G1_2", 2), zone(4, "G1_3", 3), zone(6, "G1_town", 15), zone(7, "G2_1", 16),
        zone(10, "G1_1", 1),
        info(10, ": Hero (Sorceress) is now level 2", 30),
        zone(15, "G1_2", 2),
        info(16, ": AFK mode is now ON."),
        info(17, ": AFK mode is now OFF."),
        zone(18, "G1_3", 3),
    ]
    companion = make(tmp_path, content, lines)
    tracker = companion.tracker
    splits = live_state(tracker, companion.content, now=tracker.entered + 30)["run"]["splits"]
    current_run, earlier_run = (run["id"] for run in tracker.runs())
    assert (splits["act"], splits["current"], splits["hasBest"]) == ("Act I", "G1_3", True)
    assert splits["baselineRun"] == earlier_run, "one run is the baseline: the fastest other run that finished the act"
    keys = ("area", "name", "status", "seconds", "afkSeconds", "atEntry", "best", "bestAtEntry")
    assert [tuple(z[key] for key in keys) for z in splits["zones"]] == [
        ("G1_1", "The Riverbank", "done", 300, 0, 0, 120, 0),
        ("G1_2", "Clearfell", "done", 120, 0, 300, 120, 120),
        ("G1_3", "The Red Vale", "current", 30, 0, 420, 120, 240),
    ]
    append(tmp_path, zone(20, "G1_town", 15))
    companion.poll()
    in_town = live_state(tracker, companion.content, now=tracker.entered + 10)["run"]["splits"]
    assert in_town["current"] is None and [z["status"] for z in in_town["zones"]] == ["done", "done", "done"]
    assert in_town["zones"][2]["seconds"] == 120
    report = run_report(tracker, companion.content, tracker.runs()[0]["id"])
    assert [(z["area"], z["seconds"], z["best"]) for z in report["splits"][0]["zones"]] == [("G1_1", 300, 120), ("G1_2", 120, 120), ("G1_3", 120, 120)]
    assert report["splits"][0]["hasBest"] is True and report["splits"][0]["baselineRun"] == earlier_run

    # The earlier run has nothing to be compared with: the other run has not finished the act, and
    # neither a run's own times nor a visit that is still open are ever a baseline.
    first = run_report(tracker, companion.content, earlier_run)
    assert first["splits"][0]["baselineRun"] is None and first["splits"][0]["hasBest"] is False
    assert [(z["seconds"], z["best"]) for z in first["splits"][0]["zones"]] == [(120, None), (120, None), (120, None)]

    # Once the newer run finishes the act too, it is the earlier run's baseline, closed visits only.
    append(tmp_path, zone(22, "G2_1", 16))
    companion.poll()
    first = run_report(tracker, companion.content, earlier_run)
    assert first["splits"][0]["baselineRun"] == current_run
    assert [(z["seconds"], z["best"]) for z in first["splits"][0]["zones"]] == [(120, 300), (120, 120), (120, 120)]


def test_first_run_has_splits_without_a_best(tmp_path, content):
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), zone(3, "G1_2", 2)])
    tracker = companion.tracker
    splits = live_state(tracker, companion.content, now=tracker.entered + 20)["run"]["splits"]
    assert splits["hasBest"] is False and splits["baselineRun"] is None
    assert [(z["status"], z["seconds"], z["best"], z["bestAtEntry"]) for z in splits["zones"]] == [
        ("done", 180, None, None),
        ("current", 20, None, None),
        ("todo", None, None, None),
    ]


def test_zone_complete_waits_for_steps_and_must_side_bosses(tmp_path):
    folder = tmp_path / "content"
    folder.mkdir()
    (folder / "act1.yaml").write_text(ACT1.replace("G1_3: {name: The Red Vale,", "G1_3: {name: The Red Vale, steps: [Kill the Rust King],"))
    companion = make(tmp_path, Content(folder), [zone(0, "G1_1", 1), zone(3, "G1_3", 3)])
    state = lambda: live_state(companion.tracker, companion.content, now=companion.tracker.entered + 5)  # noqa: E731
    assert state()["zoneComplete"] is False
    with TestClient(create_app(companion)) as client:
        assert client.post("/api/steps", json={"area": "G1_3", "done": 1}).json() == {"ok": True}
    assert [step["status"] for step in state()["steps"]] == ["done"]
    assert state()["zoneComplete"] is False, "the Rust King here is a must and is still open"
    companion.tracker.set_boss(state()["run"]["id"], "The Rust King", "confirmed")
    assert state()["zoneComplete"] is True


def test_skip_advice_does_not_hold_a_zone_open(tmp_path):
    folder = tmp_path / "content"
    folder.mkdir()
    advice = "G1_2:\n    name: Clearfell\n    steps:\n      - {text: Take the waypoint, kind: waypoint}\n      - {text: Skip Mud Burrow, kind: skip}\n"
    (folder / "act1.yaml").write_text(ACT1.replace(ACT1[ACT1.index("G1_2:") : ACT1.index("  G1_3:")], advice))
    companion = make(tmp_path, Content(folder), [zone(0, "G1_1", 1), zone(3, "G1_2", 2)])
    with TestClient(create_app(companion)) as client:
        client.post("/api/steps", json={"area": "G1_2", "done": 1})
    state = live_state(companion.tracker, companion.content, now=companion.tracker.entered + 5)
    assert [step["status"] for step in state["steps"]] == ["done"], "skip advice is not shown"
    assert state["zoneComplete"] is True, "untapped skip advice does not keep the zone open"


def test_aliases_and_unknown_first_zones_keep_the_route(tmp_path):
    folder = tmp_path / "content"
    folder.mkdir()
    text = ACT1.replace("route: [G1_1, G1_2, G1_3]", "route: [G1_1, G1_2, G1_3, G1_3a]").replace("zone: G1_3, reward", "zone: G1_3a, reward")
    (folder / "act1.yaml").write_text(text.replace("G1_3: {name: The Red Vale,", "G1_3: {name: The Red Vale, steps: [Kill the Rust King],"))
    companion = make(tmp_path, Content(folder), [zone(0, "G1_999", 1), zone(2, "G1_1", 1), zone(3, "G1_3", 3)])
    state = live_state(companion.tracker, companion.content, now=companion.tracker.entered + 5)
    assert [z["area"] for z in state["run"]["splits"]["zones"]] == ["G1_1", "G1_2", "G1_3"], "an alias in the route is one split"
    boss = next(b for b in state["sideBosses"] if b["name"] == "The Rust King")
    assert boss["here"] is True, "a side boss listed under an alias is in this zone"
    assert state["routePosition"] == {"index": 3, "count": 3} and state["nextZones"] == []
    alias_folder = tmp_path / "alias-only"
    alias_folder.mkdir()
    (alias_folder / "act1.yaml").write_text(text.replace("G1_3, G1_3a]", "G1_3a]"))
    only_alias = Content(alias_folder)
    assert only_alias.act("G1_1")["route"] == ["G1_1", "G1_2", "G1_3"] and only_alias.next_zones("G1_2")[0]["id"] == "G1_3"
    with TestClient(create_app(companion)) as client:
        client.post("/api/steps", json={"area": "G1_3", "done": 1})
    assert live_state(companion.tracker, companion.content)["zoneComplete"] is False
    report = run_report(companion.tracker, companion.content, state["run"]["id"])
    act1 = next(split for split in report["splits"] if split["act"] == "Act 1")
    assert [z["area"] for z in act1["zones"]][:3] == ["G1_1", "G1_2", "G1_3"], "an unknown first zone does not drop the route"


def test_split_order_places_side_zones_where_they_are_reached():
    act = {"zones": {"A": {}, "B": {}, "cave": {}, "C": {}, "D": {}}}
    assert views.split_order(act, ["A", "B", "C", "D"], ["elsewhere", "cave"]) == ["A", "B", "cave", "C", "D", "elsewhere"]
    shipped = Content()
    act1 = shipped.act("G1_1")
    route = list(dict.fromkeys(act1["route"]))
    order = views.split_order(act1, route, ["G1_3"])
    assert order.index("G1_3") == order.index("G1_2") + 1, "Mud Burrow follows Clearfell, not the end of the act"


def test_short_names_and_poi_notes():
    shipped = Content()
    assert shipped.short_name("G1_8") == "Mausoleum" and shipped.short_name("G1_4") == "Grelwood"
    names = [shipped.short_name(zone_id) for act in shipped.acts for zone_id in act.get("route") or []]
    full = [shipped.zone_name(zone_id) for act in shipped.acts for zone_id in act.get("route") or []]
    assert len(set(names)) == len(set(full)), "different route zones keep different short names"
    assert views.poi_short({"note": "near the entrance; guides tag it"}) == "near the entrance"
    long = views.poi_short({"note": "drawn at the first diamond point straight ahead and then some more"})
    assert long is not None and len(long) <= views.POI_SHORT and long.endswith("…")
    assert views.poi_short({"note": "anything", "short": "hand written"}) == "hand written"
    assert views.poi_short({}) is None
    for act in shipped.acts:
        for zone_doc in (act.get("zones") or {}).values():
            for poi in (zone_doc.get("layout") or {}).get("pois") or []:
                assert len(views.poi_short(poi) or "") <= views.POI_SHORT, poi


def test_shipped_fixtures_carry_the_new_fields():
    from poe2agent.companion.server import WEB_DIR

    for name in ("clearfell", "town", "stress", "no-layout", "first-run"):
        state = json.loads((WEB_DIR / "fixtures" / f"{name}.json").read_text(encoding="utf-8"))["state"]
        assert {"afk", "afkSince", "controller", "zoneAfkSeconds"} <= set(state), name
        assert {"afkSeconds", "actAfkSeconds", "splits"} <= set(state["run"]), name
        assert {"act", "current", "baselineRun", "hasBest", "zones"} <= set(state["run"]["splits"]), name
        for z in state["run"]["splits"]["zones"]:
            assert {"area", "name", "status", "seconds", "afkSeconds", "atEntry", "best", "bestAtEntry"} <= set(z), (name, z)
    report = json.loads((WEB_DIR / "fixtures" / "run-report.json").read_text(encoding="utf-8"))["report"]
    assert report["afk"]["intervals"] and report["splits"] and set(report["actAfk"]) == set(report["acts"])


def test_review_round_2_fixes(tmp_path, content):
    # A failed line is undone completely, including its time, so a later gap still counts as a gap.
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), info(1, "noise")])
    with (tmp_path / "Client.txt").open("a") as handle:
        handle.write(info(20, "[LOADING SCREEN] (Clearfell) Duration = 1.2.3 seconds") + "\n" + info(21, "noise") + "\n")
    original = companion._apply_line

    def failing(line):
        if "1.2.3" in line:
            companion.tracker.note_time(companion.tracker.last_line + 19 * 60)
            raise ValueError("bad duration")
        return original(line)

    companion._apply_line = failing
    companion.poll(inputs=False)
    run_id = companion.tracker.active_run()["id"]
    assert companion.tracker.played_seconds(run_id, companion.tracker.last_line) == 120, "the 20-minute silence is not play"

    # Independent readers see the server's AFK observation.
    companion.tracker.afk_flag = companion.tracker.afk = True
    companion.poll(inputs=False)
    from poe2agent.companion.tracker import Tracker

    reader = Tracker(tmp_path / "companion.db")
    assert reader.afk is True and reader.afk_flag is True
    reader.close()

    # A manual start moves the zone clock to the run's open visit.
    with TestClient(create_app(companion)) as client:
        assert client.post("/api/runs/stop", content=b"not-json", headers={"Content-Type": "application/json"}).status_code == 400
        assert client.get("/api/runs").json()[0]["status"] == "active", "a rejected stop changes nothing"
        assert client.post("/api/notes", json={"area": "G1_1", "exitAt": "NEW"}).status_code == 400
    start = companion.tracker.last_line
    companion.tracker.start_run(start, here=True)
    assert companion.tracker.entered == start


def test_afk_keeps_counting_across_a_server_restart(tmp_path, content, monkeypatch):
    import time as clock
    import datetime as dt

    # The server restarts while the game is still writing (one minute after its last line).
    now = dt.datetime(2026, 11, 24, 10, 3).timestamp()
    monkeypatch.setattr(clock, "time", lambda: now)
    log = tmp_path / "Client.txt"
    log.write_text("\n".join([zone(0, "G1_1", 1), info(1, ": AFK mode is now ON."), info(2, "noise")]) + "\n")
    first = Companion(db_path=tmp_path / "companion.db", log=log, content=content)
    first.catch_up()
    first.tracker.close()
    with log.open("a") as handle:
        handle.write(info(3, "noise") + "\n")
    restarted = Companion(db_path=tmp_path / "companion.db", log=log, content=content)
    restarted.catch_up()
    tracker = restarted.tracker
    run_id = tracker.active_run()["id"]
    assert tracker.afk is True and tracker.afk_since() is not None
    assert tracker.played_seconds(run_id, tracker.last_line) == 60
    tracker.close()


def test_afk_keeps_counting_after_a_long_server_downtime(tmp_path, content, monkeypatch):
    import time as clock
    import datetime as dt

    # The server is down from 10:02 to 10:24 while the game keeps logging every minute.
    now = [dt.datetime(2026, 11, 24, 10, 2, 30).timestamp()]
    monkeypatch.setattr(clock, "time", lambda: now[0])
    log = tmp_path / "Client.txt"
    log.write_text("\n".join([zone(0, "G1_1", 1), info(1, ": AFK mode is now ON."), info(2, "noise")]) + "\n")
    first = Companion(db_path=tmp_path / "companion.db", log=log, content=content)
    first.catch_up()
    first.tracker.close()
    with log.open("a") as handle:
        handle.write("".join(info(minute, "noise") + "\n" for minute in range(3, 24)))
    now[0] = dt.datetime(2026, 11, 24, 10, 24).timestamp()
    restarted = Companion(db_path=tmp_path / "companion.db", log=log, content=content)
    restarted.catch_up()
    tracker = restarted.tracker
    run_id = tracker.active_run()["id"]
    assert tracker.afk_since() is not None
    assert tracker.played_seconds(run_id, tracker.last_line) == 60, "nothing since the flag at 10:01"
    tracker.close()


def test_web_api(tmp_path, content):
    log = tmp_path / "Client.txt"
    log.write_text(zone(0, "G1_1", 1) + "\n")
    companion = Companion(db_path=tmp_path / "companion.db", log=log, content=content)
    with TestClient(create_app(companion)) as client:
        state = client.get("/api/state").json()
        assert state["area"] == "G1_1" and state["objective"] == "Kill the Bloated Miller"
        assert state["nextZones"][0]["name"] == "Clearfell"
        run_id = client.get("/api/runs").json()[0]["id"]
        assert client.post(f"/api/runs/{run_id}/label", json={"label": "practice"}).json() == {"ok": True}
        assert client.get(f"/api/runs/{run_id}").json()["run"]["label"] == "practice"
        new_run = client.post("/api/runs/start", json={"label": "act 2 only"}).json()["run"]
        assert new_run != run_id
        assert client.get("/api/runs/999").status_code == 404
        assert client.get("/").status_code == 200
