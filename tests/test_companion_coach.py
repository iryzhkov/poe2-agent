"""Coach mode: the server's journal of notable moments, its priorities and hints, and the readers
(next-event, follow and the MCP tool) with their cursor and wait."""

import asyncio
import inspect
import json
import os
import sqlite3
from pathlib import Path

import pytest

from poe2agent import paths
from poe2agent.companion import agent
from poe2agent.companion.content import Content
from poe2agent.companion.server import Companion
from test_companion import info, stamp, zone

ACT1 = """
act: 1
title: Act I
town: G1_town
route: [G1_1, G1_2, G1_4, G1_5]
sideBosses:
  - {id: beira, name: Beira of the Rotten Pack, zone: G1_2, reward: +10% Cold Resistance, verdict: must}
  - {id: devourer, name: The Devourer, zone: G1_4, reward: Uncut gem, verdict: skip}
zones:
  G1_1: {name: The Riverbank, objective: Kill the Bloated Miller, steps: [Go north]}
  G1_2: {name: Clearfell, steps: [{text: Find the Grelwood, zone: G1_4}]}
  G1_4: {name: The Grelwood}
  G1_5: {name: The Red Vale}
"""

ACT2 = """
act: 2
title: Act II
town: G2_town
route: [G2_1, G2_2]
zones:
  G2_1: {name: Vastiri Outskirts}
  G2_2: {name: Traitor's Passage}
"""


def speech(minute: int, text: str, second: int = 0) -> str:
    return info(minute, text, second)


# An earlier run that met Beira and finished Act 1 in six minutes, then a slower run that dies,
# goes to town and back, levels too slowly, skips Beira, finishes Act 1, goes AFK and ends in maps.
BASELINE = [
    zone(0, "G1_1", 1), zone(2, "G1_2", 2), speech(3, "Beira of the Rotten Pack: Grr."), zone(4, "G1_4", 4), zone(6, "G2_1", 16),
]
CURRENT = [
    zone(10, "G1_1", 1), info(10, ": Hero (Witch) is now level 2", 30),
    zone(15, "G1_2", 2), info(15, ": Hero (Witch) is now level 3", 30), info(16, ": Hero has been slain."),
    zone(17, "G1_town", 15), zone(18, "G1_2", 2),
    zone(21, "G1_4", 10),
    zone(26, "G2_1", 16),
    info(27, ": AFK mode is now ON."), info(28, ": AFK mode is now OFF."),
    info(29, ": Hero (Witch) is now level 40"), zone(30, "MapCrypt", 65),
]


def test_player_chat_never_writes_a_reminder(tmp_path, home, content):
    from poe2agent.companion.logwatch import is_chat

    assert is_chat(info(1, "#SomePlayer: global chat")) and is_chat(info(1, "@From Someone: hi"))
    assert is_chat(info(1, "SomePlayer: local chat"), {"The Rust King"})
    assert not is_chat(info(1, "The Rust King: Rust!"), {"The Rust King"})
    assert not is_chat(info(1, "Tile hash: 12345")) and not is_chat(info(1, ": Hero has been slain."))
    assert not is_chat(info(1, "Successfully allocated passive skill id: a, name: A"))
    assert is_chat(info(1, "SuccessfullyHero: local chat")) and is_chat(info(1, "Tile_hash: hello"))
    # Two passive points become unspent, then only chat follows while the reminder comes due.
    lines = [zone(0, "G1_1", 1), info(0, ": Hero (Witch) is now level 3", 30)]
    lines += [info(minute, "#SomePlayer: global chat") for minute in range(1, 6)]
    lines += [info(5, "SomePlayer: local chat", 30), info(5, "SuccessfullyHero: local chat", 40)]
    companion = make(tmp_path, home, content, lines)
    assert "passives_unspent" not in kinds(journal(companion)), "chat is not play and writes nothing"
    # Separate polls of chat only, with the game running, write nothing either.
    log = tmp_path / "Client.txt"
    for minute in (6, 7, 8):
        with log.open("a") as handle:
            handle.write(info(minute, "SuccessfullyHero: still chatting") + "\n")
        companion.poll(now=companion.tracker.last_line + 5, inputs=False)
    assert "passives_unspent" not in kinds(journal(companion))


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path / "home"))
    assert paths.home() == tmp_path / "home", "coach tests write only under their own scratch home"
    return tmp_path / "home"


@pytest.fixture
def content(tmp_path: Path) -> Content:
    folder = tmp_path / "content"
    folder.mkdir()
    (folder / "act1.yaml").write_text(ACT1)
    (folder / "act2.yaml").write_text(ACT2)
    return Content(folder)


def make(tmp_path: Path, home: Path, content: Content, lines: list[str]) -> Companion:
    log = tmp_path / "Client.txt"
    log.write_text("\n".join(lines) + "\n")
    companion = Companion(db_path=home / "companion.db", log=log, content=content)
    companion.catch_up()
    return companion


def journal(companion: Companion) -> list[dict]:
    rows = companion.tracker.db.execute("select * from events order by id").fetchall()
    return [agent._event(row) for row in rows]


def kinds(events: list[dict]) -> list[str]:
    return [event["kind"] for event in events]


def number(cursor) -> int:
    """The event id inside a cursor."""
    return agent.parse_cursor(cursor)[1]


NEUTRAL = "Connecting to instance server"  # a log line that changes nothing but shows the game is running


def append(tmp_path: Path, *lines: str) -> None:
    with (tmp_path / "Client.txt").open("a") as handle:
        for line in lines:
            handle.write(line + "\n")


def build(tmp_path: Path, content: Content, lines: list[str], name: str) -> Path:
    """A separate, closed companion database made from these log lines."""
    folder = tmp_path / name
    folder.mkdir()
    log = folder / "Client.txt"
    log.write_text("\n".join(lines) + "\n")
    other = Companion(db_path=folder / "companion.db", log=log, content=content)
    other.catch_up()
    other.tracker.close()
    return folder / "companion.db"


def expected_after_reset(db_path: Path) -> list[int]:
    """Event ids a reader with a foreign cursor gets: the active run's, or the last five."""
    db = sqlite3.connect(db_path)
    try:
        ids = [row[0] for row in db.execute("select id from events order by id")]
        active = db.execute("select id from runs where status = 'active' order by id desc limit 1").fetchone()
        if active is None:
            return ids[-5:]
        first = db.execute("select min(id) from events where run_id = ?", (active[0],)).fetchone()[0]
        return [event_id for event_id in ids if event_id >= first]
    finally:
        db.close()


def test_journal_records_each_kind_of_moment_with_priorities(tmp_path, home, content):
    companion = make(tmp_path, home, content, BASELINE + CURRENT)
    events = journal(companion)
    ids = [event["id"] for event in events]
    assert ids == sorted(ids) and len(set(ids)) == len(ids), "ids only increase"
    first, second = companion.tracker.runs()[1]["id"], companion.tracker.runs()[0]["id"]
    baseline = [event for event in events if event["runId"] == first]
    assert kinds(baseline) == [
        "run_started", "zone_entered", "zone_entered", "boss_encountered", "zone_entered", "act_finished", "zone_entered",
        "zone_entered", "run_abandoned",
    ], "the Riverbank entry at 10:00 belongs to the first run until the level-up shows a new character"
    current = [event for event in events if event["runId"] == second]
    assert kinds(current) == [
        "run_started", "level_up",
        "zone_entered", "behind_baseline", "level_up", "death",
        "zone_entered", "zone_entered", "passives_unspent",
        "boss_skipped", "zone_entered", "under_levelled", "behind_baseline",
        "act_finished", "zone_entered", "under_levelled",
        "afk_started", "afk_ended", "level_up", "run_finished",
    ]
    priority = {event["kind"]: event["priority"] for event in current if event["kind"] not in ("zone_entered", "behind_baseline")}
    assert priority == {
        "run_started": "normal", "level_up": "low", "death": "high", "boss_skipped": "high", "under_levelled": "normal",
        "passives_unspent": "normal", "act_finished": "high", "afk_started": "low", "afk_ended": "low", "run_finished": "high",
    }
    zones = [(event["area"], event["priority"], event["first"]) for event in current if event["kind"] == "zone_entered"]
    assert zones == [
        ("G1_2", "normal", True), ("G1_town", "low", False), ("G1_2", "low", False), ("G1_4", "normal", True), ("G2_1", "normal", True),
    ], "towns and re-entries are routine"
    behind = [(event["delta"], event["priority"]) for event in current if event["kind"] == "behind_baseline"]
    assert behind == [(180, "normal"), (420, "high")], "said again only once the gap grew, high once big"
    assert not any(event["kind"] == "boss_skipped" for event in baseline), "Beira was met in the first run"
    assert all("chat" not in json.dumps(event) for event in events)


def test_hints_are_short_facts(tmp_path, home, content):
    companion = make(tmp_path, home, content, BASELINE + CURRENT)
    events = journal(companion)
    by_kind = {}
    for event in events:
        by_kind.setdefault(event["kind"], []).append(event)
    clearfell = next(event for event in events if event["kind"] == "zone_entered" and event["area"] == "G1_2" and event["runId"] == events[-1]["runId"])
    assert "Beira of the Rotten Pack (+10% Cold Resistance) is a must-do here" in clearfell["hints"]
    assert "+3:00 behind your baseline at entry (run 1)" in clearfell["hints"]
    assert "The Riverbank cost 3:00 more than baseline" in clearfell["hints"]
    snapshot = clearfell["snapshot"]
    assert snapshot["zone"] == "Clearfell" and snapshot["deltaAtEntry"] == 180 and snapshot["nextStep"] == "Find the Grelwood"
    assert snapshot["runSeconds"] == 300 and snapshot["level"] == 2 and snapshot["nextZone"] == "The Grelwood"
    assert by_kind["under_levelled"][0]["hints"] == ["7 levels under for this zone (area level 10, character level 3)"]
    assert by_kind["passives_unspent"][0]["hints"] == ["2 unspent passive points for 2:30"]
    assert by_kind["boss_skipped"][0]["hints"] == [
        "Left Clearfell without meeting Beira of the Rotten Pack (+10% Cold Resistance), a must-do; it is still there"
    ]
    assert by_kind["death"][0]["hints"] == ["Death 1 this run, 1 in this act"]
    act = by_kind["act_finished"][-1]
    assert act["act"] == "Act 1" and act["seconds"] == 16 * 60 and act["baselineSeconds"] == 6 * 60
    assert act["hints"][:3] == [
        "Act 1 took 16:00, +10:00 against your baseline (run 1, 6:00)",
        "1 death in Act 1",
        "Must-do side bosses not met: Beira of the Rotten Pack",
    ]
    finished = by_kind["run_finished"][0]
    assert finished["hints"][0] == "Played 19:00 to level 40 with 1 death" and finished["snapshot"]["status"] == "finished"
    assert by_kind["boss_encountered"][0]["boss"] == "Beira of the Rotten Pack" and by_kind["boss_encountered"][0]["verdict"] == "must"


def test_quiet_log_writes_nothing_and_the_reminder_fires_once(tmp_path, home, content):
    lines = [zone(0, "G1_1", 1), info(0, ": Hero (Witch) is now level 3", 10)]
    companion = make(tmp_path, home, content, lines)
    before = journal(companion)
    last = companion.tracker.last_line
    assert "passives_unspent" not in kinds(before), "nothing is due yet"
    count = companion.tracker.db.execute("select count(*) from events").fetchone()[0]
    for step in range(20):  # the log is quiet and the game long closed
        companion.poll(now=last + 3600 + step)
    assert companion.tracker.db.execute("select count(*) from events").fetchone()[0] == count
    for step in range(10):  # the game is running but the log is quiet: reminders wait for activity
        companion.poll(now=last + 100 + step * 10)
    assert companion.tracker.db.execute("select count(*) from events").fetchone()[0] == count
    append(tmp_path, info(2, NEUTRAL, 10))  # the next log line once the reminder is due
    companion.poll(now=last + 121)
    companion.poll(now=last + 150)
    after = journal(companion)
    assert kinds(after)[len(before):] == ["passives_unspent"]
    assert after[-1]["hints"] == ["2 unspent passive points for 2:00"]
    append(
        tmp_path,
        info(2, "Successfully allocated passive skill id: a1, name: Strength", 20),
        info(2, "Successfully allocated passive skill id: a2, name: Strength", 25),
        info(2, ": Hero (Witch) is now level 5", 30),
    )
    companion.poll(now=last + 141)
    companion.poll(now=last + 400)  # quiet again: nothing
    assert kinds(journal(companion))[len(after):] == ["level_up"]
    append(tmp_path, info(4, NEUTRAL, 30))
    companion.poll(now=last + 261)
    assert kinds(journal(companion))[len(after):] == ["level_up", "passives_unspent"], "a new occurrence after spending"


def restart(tmp_path: Path, home: Path, content: Content, companion: Companion) -> Companion:
    companion.tracker.close()
    again = Companion(db_path=home / "companion.db", log=tmp_path / "Client.txt", content=content)
    again.catch_up()
    return again


def test_restart_keeps_the_reminder_occurrence(tmp_path, home, content):
    companion = make(tmp_path, home, content, [zone(0, "G1_1", 1), info(0, ": Hero (Witch) is now level 3", 10), info(1, NEUTRAL)])
    assert "passives_unspent" not in kinds(journal(companion))
    companion = restart(tmp_path, home, content, companion)  # before the reminder is due
    append(tmp_path, info(2, NEUTRAL, 10))
    companion.poll()
    reminders = [event for event in journal(companion) if event["kind"] == "passives_unspent"]
    assert [event["hints"] for event in reminders] == [["2 unspent passive points for 2:00"]], "timed from the first unspent point"
    companion = restart(tmp_path, home, content, companion)  # after it, points still unspent
    append(tmp_path, info(5, NEUTRAL), info(9, NEUTRAL))
    companion.poll()
    assert kinds(journal(companion)).count("passives_unspent") == 1, "a restart does not repeat a reminder already given"


def test_reader_priorities_collapse_and_cursor(tmp_path, home, content):
    companion = make(tmp_path, home, content, BASELINE + CURRENT)
    everything = journal(companion)
    top = everything[-1]["id"]
    high = agent.next_events(since=0, min_priority="high", limit=200)
    assert {event["priority"] for event in high["events"]} == {"high"} and number(high["cursor"]) == top and high["more"] is False
    assert set(kinds(high["events"])) == {"act_finished", "death", "boss_skipped", "behind_baseline", "run_finished"}
    normal = agent.next_events(since=0, limit=200, collapse_zones=False)
    assert all(event["priority"] != "low" for event in normal["events"])
    low = agent.next_events(since=0, min_priority="low", limit=200, collapse_zones=False)
    assert len(low["events"]) == len(everything)
    collapsed = agent.next_events(since=0, limit=200)
    passed = [event for event in collapsed["events"] if event.get("passedThrough")]
    assert passed and passed[0]["area"] == "G1_2" and passed[0]["passedThrough"] == ["The Riverbank"], "one event per zone run"
    # Paging: the cursor never repeats or skips an event.
    seen, cursor = [], 0
    while True:
        page = agent.next_events(since=cursor, limit=3, collapse_zones=False)
        seen += [event["id"] for event in page["events"]]
        cursor = page["cursor"]
        if not page["more"]:
            break
    assert seen == [event["id"] for event in normal["events"]] and number(cursor) == top
    fresh = agent.next_events()
    assert fresh["events"] == [] and fresh["cursor"] == cursor and fresh["timedOut"] is True
    assert cursor.split(":")[0] == companion.tracker.journal_id(), "cursors name their journal"
    assert [event["id"] for event in fresh["recent"]] == [event["id"] for event in normal["events"][-5:]], "context when starting"
    assert set(fresh["observation"]) >= {"gameRunning", "serverRunning", "ageSeconds"}
    assert agent.next_events(since=top + 50)["cursorReset"] is True
    assert agent.next_events(since=str(top))["cursor"] == cursor, "a plain id still works"
    for bad in ({"since": -1}, {"since": "abc"}, {"since": ":4"}, {"since": "x:-1"}, {"min_priority": "urgent"}, {"limit": 0}):
        with pytest.raises(ValueError):
            agent.next_events(**bad)


class FakeClock:
    def __init__(self, on_sleep=None):
        self.now = 1000.0
        self.slept: list[float] = []
        self.on_sleep = on_sleep

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds
        if self.on_sleep:
            self.on_sleep(len(self.slept))


def test_next_event_waits_and_times_out(tmp_path, home, content):
    companion = make(tmp_path, home, content, BASELINE)
    top = journal(companion)[-1]["id"]
    clock = FakeClock()
    result = agent.next_events(since=top, wait_seconds=5, clock=clock, sleep=clock.sleep)
    assert result["events"] == [] and result["timedOut"] is True and number(result["cursor"]) == top
    assert sum(clock.slept) == 5 and max(clock.slept) <= agent.POLL_SECONDS

    def write_on_third_look(looks: int) -> None:
        if looks == 3:
            with (tmp_path / "Client.txt").open("a") as handle:
                handle.write(info(7, ": Hero has been slain.") + "\n")
            companion.poll()

    clock = FakeClock(write_on_third_look)
    result = agent.next_events(since=top, wait_seconds=600, clock=clock, sleep=clock.sleep)
    assert kinds(result["events"]) == ["death"] and result["timedOut"] is False and len(clock.slept) == 3
    assert number(result["cursor"]) == result["events"][0]["id"] and result["waitedSeconds"] == 3.0
    clock = FakeClock()
    stream = agent.follow_events(since=0, min_priority="high", wait_seconds=1, clock=clock, sleep=clock.sleep)
    assert kinds([next(stream), next(stream)]) == ["act_finished", "death"]
    stream.close()


def test_follow_without_cursor_yields_new_events(tmp_path, home, content):
    companion = make(tmp_path, home, content, BASELINE)

    def die_on_second_look(looks: int) -> None:
        if looks == 2:
            append(tmp_path, info(7, ": Hero has been slain."))
            companion.poll()

    clock = FakeClock(die_on_second_look)
    stream = agent.follow_events(min_priority="high", wait_seconds=5, clock=clock, sleep=clock.sleep)
    assert kinds([next(stream)]) == ["death"], "from now: the earlier act_finished is not repeated"
    stream.close()


@pytest.mark.parametrize(
    "old_lines, new_lines",
    [(BASELINE, BASELINE), (BASELINE, BASELINE + CURRENT), (BASELINE + CURRENT, BASELINE)],
    ids=["equal", "greater", "smaller"],
)
def test_cursor_from_a_replaced_database_restarts_without_skipping(tmp_path, home, content, old_lines, new_lines):
    companion = make(tmp_path, home, content, old_lines)
    cursor = agent.next_events(since=0, min_priority="low", limit=200)["cursor"]
    companion.tracker.close()
    os.replace(build(tmp_path, content, new_lines, "other"), home / "companion.db")
    result = agent.next_events(since=cursor, min_priority="low", limit=200, collapse_zones=False)
    expected = expected_after_reset(home / "companion.db")
    assert result["cursorReset"] is True and expected
    assert [event["id"] for event in result["events"]] == expected
    assert result["cursor"].split(":")[0] != cursor.split(":")[0]
    again = agent.next_events(since=result["cursor"], min_priority="low")
    assert again["events"] == [] and "cursorReset" not in again


@pytest.mark.skipif(os.name == "nt", reason="Windows cannot replace a file another handle has open")
def test_wait_notices_a_replaced_database(tmp_path, home, content):
    companion = make(tmp_path, home, content, BASELINE + CURRENT)
    replacement = build(tmp_path, content, BASELINE, "other")
    cursor = agent.next_events()["cursor"]

    def replace_on_second_look(looks: int) -> None:
        if looks == 2:
            companion.tracker.db.execute("pragma wal_checkpoint(truncate)")
            companion.tracker.close()
            os.replace(replacement, home / "companion.db")

    clock = FakeClock(replace_on_second_look)
    result = agent.next_events(since=cursor, wait_seconds=30, min_priority="low", collapse_zones=False, clock=clock, sleep=clock.sleep)
    assert result["cursorReset"] is True and result["timedOut"] is False and len(clock.slept) == 2
    assert [event["id"] for event in result["events"]] == expected_after_reset(home / "companion.db")
    assert kinds(result["events"])[0] == "run_started"


def test_cli_next_event_exit_codes(tmp_path, home, content, capsys):
    from poe2agent import cli

    companion = make(tmp_path, home, content, BASELINE)
    top = journal(companion)[-1]["id"]
    assert cli.main(["runs", "next-event", "--since", "0", "--min-priority", "high"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert kinds(out["events"]) == ["act_finished"] and number(out["cursor"]) == top and "observation" in out
    assert cli.main(["runs", "next-event", "--since", str(top)]) == 2, "timeout with none"
    assert json.loads(capsys.readouterr().out)["timedOut"] is True
    assert cli.main(["runs", "next-event", "--limit", "0"]) == 1


def test_mcp_next_events_shape(tmp_path, home, content):
    from poe2agent import mcp_server

    make(tmp_path, home, content, BASELINE + CURRENT)
    assert list(inspect.signature(mcp_server.companion_next_events).parameters) == ["since", "wait_seconds", "min_priority", "limit"]
    assert "Coach mode" in mcp_server.INSTRUCTIONS and "poe2 runs next-event" in mcp_server.INSTRUCTIONS
    result = asyncio.run(mcp_server.companion_next_events(since=0, min_priority="high", limit=2))
    assert set(result) >= {"events", "cursor", "more", "timedOut", "observation"}
    assert len(result["events"]) == 2 and result["more"] is True
    event = result["events"][0]
    assert set(event) >= {"id", "time", "kind", "priority", "runId", "area", "snapshot", "hints"}
    later = asyncio.run(mcp_server.companion_next_events(since=result["cursor"], min_priority="high"))
    assert later["events"][0]["id"] > number(result["cursor"])
