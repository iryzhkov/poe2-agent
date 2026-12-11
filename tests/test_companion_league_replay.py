"""A league launch replayed end to end: a synthetic Client.txt walks zones the notes know, then the
content a new league adds and the notes cannot know yet (new act zones, an unknown town, an unknown
boss, campaign zones as high as 60-64, a new map id), mixed with log lines whose format changed.

The lines go through the same path production uses: the Companion follows the log file (LogTailer,
parse_line, Tracker) and the web API built by create_app answers the page. For every unknown case the
API must keep answering with valid JSON, show a generic card with the log's zone name and area level,
keep counting levels, deaths and time, and pick the guide up again in the next zone the notes know.
"""

import datetime as dt
import json
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from poe2agent import paths
from poe2agent.companion import agent, server, unknown
from poe2agent.companion.content import Content
from poe2agent.companion.server import Companion, create_app

START = dt.datetime(2026, 12, 11, 20, 0, 0)
# Endpoints the page and the glasses poll, and the history list; each must answer 200 with JSON.
POLLED = ("/api/state", "/api/glasses", "/api/runs", "/api/trials")


class Log:
    """A Client.txt written a few lines at a time, with a clock that moves forward per line."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.clock = START
        path.write_bytes(b"")

    def _stamp(self, seconds: int) -> str:
        self.clock += dt.timedelta(seconds=seconds)
        return self.clock.strftime("%Y/%m/%d %H:%M:%S") + " 123456789 abcd1234"

    def zone(self, area: str, level: int, after: int = 60) -> str:
        return f'{self._stamp(after)} [DEBUG Client 7] Generating level {level} area "{area}" with seed 1234'

    def info(self, text: str, after: int = 5) -> str:
        return f"{self._stamp(after)} [INFO Client 7] {text}"

    def loading(self, name: str) -> str:
        return self.info(f"[LOADING SCREEN] ({name}) Duration = 1.5 seconds", after=1)

    def write(self, *lines: str | bytes) -> None:
        with self.path.open("ab") as handle:
            for line in lines:
                handle.write(line if isinstance(line, bytes) else line.encode("utf-8"))
                handle.write(b"\r\n")  # the Windows client writes CRLF

    @property
    def now(self) -> float:
        return self.clock.timestamp()


@pytest.fixture
def league(tmp_path, monkeypatch):
    """A companion following an empty log with the bundled zone notes, and a client for its web API.
    The server's own watch loop polls once at startup and then waits, so each step polls exactly when
    the test says (the same Companion.poll the loop calls)."""
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path / "home"))
    assert paths.home() == tmp_path / "home", "the replay writes only under its own scratch home"
    paths.home().mkdir()
    monkeypatch.setattr(server, "POLL_SECONDS", 3600)
    log = Log(tmp_path / "Client.txt")
    # The data folder's database, so the agents' tools (companion.agent) read the same replay.
    companion = Companion(db_path=paths.home() / "companion.db", log=log.path, content=Content())
    companion.catch_up()
    with TestClient(create_app(companion)) as client:
        yield log, companion, client
    companion.tracker.close()


def _api(client: TestClient, path: str) -> object:
    response = client.get(path)
    assert response.status_code == 200, f"{path} answered {response.status_code}: {response.text[:300]}"
    return json.loads(response.text)


def _step(log: Log, companion: Companion, client: TestClient, *lines: str | bytes) -> dict:
    """Append lines, let the companion read them as it does live, and return the page's state after
    checking that every polled endpoint still answers."""
    log.write(*lines)
    companion.poll(now=log.now)
    for path in POLLED:
        _api(client, path)
    state = companion.state()
    json.dumps(state)  # what the page gets must be plain JSON
    return state


def _report(client: TestClient, run_id: int) -> dict:
    report = _api(client, f"/api/runs/{run_id}")
    assert isinstance(report, dict) and report.get("zones") is not None
    return report


def test_league_launch_replay(league, capsys):
    log, companion, client = league
    tracker = companion.tracker

    # Known content first: a new character on The Riverbank, then Clearfell.
    state = _step(
        log, companion, client,
        log.info("***** fake banner, not the real opening line *****"),
        log.zone("G1_1", 1),
        log.loading("The Riverbank"),
        log.info(": Hero (Sorceress) is now level 2"),
        log.zone("G1_2", 2),
        log.loading("Clearfell"),
    )
    assert state["zoneName"] == "Clearfell" and not state["noNotes"] and state["steps"]
    run_id = state["run"]["id"]

    # Jump ahead to Act 4, known, at a realistic level.
    state = _step(
        log, companion, client,
        log.info(": Hero (Sorceress) is now level 45", after=3600),
        log.zone("G4_town", 45),
        log.loading("Kingsmarch"),
        log.zone("G4_1_1", 46),
        log.loading("Isle of Kin"),
    )
    assert state["zoneName"] == "Isle of Kin" and not state["noNotes"]

    # A new act's first zone: the notes do not know G7_1 (an act after the 1.0 campaign). Name and level come from the log.
    state = _step(log, companion, client, log.zone("G7_1", 52), log.loading("The Shattered Coast"))
    assert state["area"] == "G7_1" and state["noNotes"] is True
    assert state["zoneName"] == "The Shattered Coast" and state["areaLevel"] == 52
    assert state["act"] == "Act VII" and state["mode"] == "field"
    assert state["run"]["id"] == run_id, "the run goes on into content the notes do not know"
    assert state["verdict"] is None or isinstance(state["verdict"], dict)

    # Before its loading screen line arrives, an unknown zone still has a readable name.
    state = _step(log, companion, client, log.zone("G7_2", 53))
    assert state["noNotes"] and state["zoneName"], "a zone without a loading screen yet still has a name"

    # Level-ups, a death, an unknown boss talking and dying, a reward line the notes do not know.
    state = _step(
        log, companion, client,
        log.loading("Cliffs of Dread"),
        log.info(": Hero (Sorceress) is now level 53"),
        log.info("Zarakh, the Drowned King: You will join my tide!"),
        log.info(": Hero has been slain."),
        log.zone("G7_town", 53),
        log.loading("Saltwind Camp"),
        log.zone("G7_2", 53),
        log.info("Zarakh, the Drowned King: The tide... recedes..."),
        log.info(": Hero has received +5% to Example Resistance."),
        log.info(": Hero (Sorceress) is now level 54"),
    )
    assert state["zoneName"] == "Cliffs of Dread" and state["run"]["level"] == 54
    assert tracker.run(run_id)["level"] == 54

    # An unknown town of a new act: a town, not a field zone, with the log's name.
    state = _step(log, companion, client, log.zone("G8_town", 60), log.loading("The Ember Hold"))
    assert state["mode"] == "items" and state["zoneName"] == "The Ember Hold" and state["act"] == "Act VIII"

    # Campaign zones as high as 60-64 stay campaign zones, never a map, and the run goes on.
    state = _step(
        log, companion, client,
        log.zone("G8_3", 64),
        log.loading("The Ashen Steppe"),
        log.info(": Hero (Sorceress) is now level 61"),
    )
    assert state["area"] == "G8_3" and state["noNotes"] and state["areaLevel"] == 64
    assert state["run"]["id"] == run_id and tracker.active_run()["id"] == run_id, "a level 64 campaign zone is no map"
    assert tracker._meta("mapping") != "1"

    # A new zone in an act the notes know, a new interlude, a league hub and a league area.
    for area, name, level in (("G4_99", "The Sunken Pier", 47), ("P4_1", "A New Interlude", 62),
                              ("Delirium_Hub", "The Mirror Hall", 62), ("BrandNewLeagueArena", "The Proving Pit", 63)):
        state = _step(log, companion, client, log.zone(area, level), log.loading(name))
        assert (state["area"], state["zoneName"], state["areaLevel"]) == (area, name, level)
        assert state["noNotes"] is True and state["mode"] == "field"
        assert state["run"]["id"] == run_id, f"{area} keeps the run going"
    state = _step(log, companion, client, log.zone("G4_99", 47))
    dots = [dot for dot in state["actDots"] if dot.get("unknown")]
    assert [dot["zone"] for dot in dots] == ["G4_99"], "a zone of a known act the notes lack ends the act's strip"
    state = _step(log, companion, client, log.zone("G8_3", 64))

    # Log lines whose format changed or broke: none of them may stop the companion.
    garbled = [
        log.info("\x00\x01 garbage � line"),
        log.info(": Hero (Sorceress) is now level"),  # truncated level-up
        log.info('Generating level 63 area "G8_4" with seed 99 difficulty 3 extra=1'),  # extra fields
        log.info("[LOADING SCREEN] (The Ember Spire) Duration = 2.0 seconds"),
        "2026/13/45 25:61:61 1 a [INFO Client 7] an impossible timestamp",
        log.info(": Hero (Sorceress) is now level 99999999999999999999999"),
        log.zone("G8_5", 10**25)[:-2] + "99",  # an area level that does not fit in the database
        log.info("[LOADING SCREEN] (") ,
        "2026/12/11 2",  # a line cut short
        b"2026/12/11 23:59:59 1 a [INFO Client 7] \xff\xfe not utf-8 \xc3",
        log.info("x" * 20000),
    ]
    state = _step(log, companion, client, *garbled)
    assert state["area"] == "G8_4" and state["zoneName"] == "The Ember Spire" and state["areaLevel"] == 63
    assert state["run"]["id"] == run_id and state["run"]["level"] == 61
    out = capsys.readouterr().out
    assert "Traceback" not in out

    # A hideout and back: the run waits, nothing breaks.
    state = _step(log, companion, client, log.zone("HideoutShoreline", 61), log.loading("Shoreline Hideout"))
    assert state["mode"] == "items" and state["zoneName"] == "Shoreline Hideout"

    # The next zone the notes know picks the guide up again.
    state = _step(log, companion, client, log.zone("G4_1_1", 46), log.loading("Isle of Kin"))
    assert state["zoneName"] == "Isle of Kin" and state["noNotes"] is False
    assert state["objective"] or state["steps"], "the guide is back in a known zone"

    report = _report(client, run_id)
    areas = [row["area"] for row in report["zones"]]
    assert {"G7_1", "G7_2", "G8_3"} <= set(areas), "unknown zones are timed in the report"
    by_area = {row["area"]: row for row in report["zones"]}
    assert by_area["G7_1"]["seconds"] > 0
    assert len(report["deaths"]) == 1

    # A changed "Generating level" line: zones stop being read, the page says so, and nothing stalls.
    changed = []
    for number in range(4):
        changed += [
            log.info(f'Area generated: "G8_{number + 6}" level 64 seed 5', after=60),
            log.info(f"[LOADING SCREEN] (New Zone {number}) Duration = 1.0 seconds", after=1),
        ]
    state = _step(log, companion, client, *changed)
    assert state["game"]["logWarning"] == "The game log changed: zones are not being read"
    assert state["area"] == "G4_1_1" and tracker.area_name("G4_1_1") == "Isle of Kin", (
        "loading screens of zones that could not be read never rename the last zone that could"
    )

    # A new endgame map id ends the campaign run and is shown as a map.
    state = _step(
        log, companion, client,
        log.zone("G8_town", 65),
        log.zone("MapSomethingNew", 79),
        log.loading("Something New"),
        log.info(": Hero has been slain."),
        log.info(": Hero (Sorceress) is now level 80"),
    )
    assert state["area"] == "MapSomethingNew" and state["areaLevel"] == 79
    assert tracker.active_run() is None, "entering a map ends the campaign run"
    assert tracker.run(run_id)["status"] == "finished"
    assert not tracker.log_format_warning(), "a zone line read again clears the warning"
    report = _report(client, run_id)
    assert report["zones"]

    # What agents read through the MCP tools: the same snapshot, the report and the journal.
    full = agent.state("full")
    assert full["area"] == "MapSomethingNew"
    assert agent.report(run_id)["run"]["id"] == run_id
    assert agent.report(run_id, detail="full", act=8)["zones"], "an act the notes do not know still filters"
    json.dumps(agent.next_events(since=0, limit=200))

    # The unknown content list names what the notes should add.
    found = unknown.unknown_content(tracker, companion.content)
    listed = {zone["area"]: zone for zone in found["zones"]}
    assert {"G7_1", "G7_2", "G7_town", "G8_town", "G8_3", "G8_4"} <= set(listed)
    assert listed["G7_1"]["name"] == "The Shattered Coast" and listed["G8_3"]["act"] == 8
    assert "MapSomethingNew" not in listed
    assert any(reward["text"] == "+5% to Example Resistance" for reward in found["rewards"])


def test_the_page_says_when_no_guide_covers_a_zone():
    script = (server.WEB_DIR / "app.js").read_text(encoding="utf-8")
    assert 'const NO_GUIDE = "No guide for this zone yet";' in script
    assert script.count("${NO_GUIDE}") >= 2, "both the unknown zone line and its tile say it"


def test_restart_mid_league_reads_the_rest(tmp_path):
    """A restart while standing in an unknown zone keeps the state and reads on from the saved offset."""
    log = Log(tmp_path / "Client.txt")
    log.write(log.zone("G1_1", 1), log.info(": Hero (Mercenary) is now level 2"),
              log.zone("G7_1", 52), log.loading("The Shattered Coast"))
    first = Companion(db_path=tmp_path / "companion.db", log=log.path, content=Content())
    first.catch_up()
    first.tracker.close()
    again = Companion(db_path=tmp_path / "companion.db", log=log.path, content=Content())
    try:
        again.catch_up()
        state = again.state()
        assert state["area"] == "G7_1" and state["zoneName"] == "The Shattered Coast" and state["noNotes"]
        log.write(log.zone("G8_2", 61), log.loading("Embers"))
        again.poll(now=log.now)
        state = again.state()
        assert state["area"] == "G8_2" and state["areaLevel"] == 61 and state["zoneName"] == "Embers"
    finally:
        again.tracker.close()
