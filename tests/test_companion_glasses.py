"""The glasses' screen (companion.glasses) over the example states, and its routes."""

import asyncio
import json
import re
import sqlite3

import pytest
from starlette.testclient import TestClient

from poe2agent.companion import glasses
from poe2agent.companion.server import WEB_DIR, Companion, create_app
from poe2agent.companion.logwatch import Event
from poe2agent.companion.tracker import Tracker
from poe2agent.companion.views import boss_arrivals, boss_records, live_state
from test_companion import info, make, zone
from test_companion_upgrades import two_acts

STATES = {
    path.stem: doc["state"]
    for path in sorted((WEB_DIR / "fixtures").glob("*.json"))
    if (doc := json.loads(path.read_text(encoding="utf-8"))).get("state")
}


def shown(name, **changes):
    return glasses.view({**STATES[name], **changes})


def facts(view):
    return {fact["label"]: (fact["text"] or fact["seconds"], fact["tone"]) for fact in view["facts"]}


def note(view):
    return view["note"] and view["note"]["text"]


@pytest.mark.parametrize("name", STATES)
def test_every_example_state_makes_a_screen_that_fits(name):
    view = shown(name)
    assert view["do"] and len(view["do"]) <= 90 and "None" not in json.dumps(view)
    assert view["at"] is None or view["at"] in glasses.COMPASS
    assert len(view["facts"]) <= 2 and all(fact["text"] or fact["seconds"] is not None for fact in view["facts"])
    assert len(note(view) or "") <= 60


@pytest.mark.parametrize("name", STATES)
def test_no_names_paths_or_searches_are_sent(name):
    private = "PRIVATE-SENTINEL"
    hidden = {"character", "logPath", "regex", "filter", "plan", "planned", "lastSearchSent", "filterReminder"}

    def mark(value, key=None):
        if isinstance(value, dict):
            return {inner: mark(item, inner) for inner, item in value.items()} if key != "character" else {**value, "name": private}
        if isinstance(value, list):
            return [mark(item, key) for item in value]
        return private if key in hidden and value is not None else value

    state = mark(STATES[name])
    state.update(mode="items", filterReminder=private, lastSearchSent={"regex": private})
    assert private not in json.dumps(glasses.view(state))
    state.update(filterReminder=None, filterWarning={"kind": "wrong", "filter": private, "planned": [private]})
    assert private not in json.dumps(glasses.view(state))


def test_an_empty_state_still_has_an_instruction():
    assert glasses.view({})["do"] == "Push on"


def test_the_page_takes_no_input():
    """The Neural Band reads the hand that holds the controller, so nothing on the page may answer it."""
    script = (WEB_DIR / "glasses.js").read_text(encoding="utf-8")
    assert set(re.findall(r"addEventListener\(\"(\w+)\"", script)) == {"visibilitychange"}
    assert not re.search(r"onkey|onclick|onpointer|ontouch|focus\(", script)
    assert not re.search(r"<(button|a|input|select|textarea)\b|tabindex", (WEB_DIR / "glasses.html").read_text(encoding="utf-8"))


def test_the_instruction_is_the_zones_goal():
    view = shown("cemetery")
    assert (view["do"], view["at"], view["note"]) == ("Enter the Mausoleum of the Praetor and kill Draven", "NE", None)
    assert shown("boss-prep")["do"] == "Floor 1: cross the bridge and kill Candlemass", "a step is never cut"
    assert shown("drop-prison")["do"] == "Kill monsters until the Chapel Key drops"
    assert note(shown("drop-prison")) == "Then: open the Chapel and kill Forael, the Soulkeeper"
    assert (shown("unknown-zone")["do"], shown("unknown-zone")["note"]) == ("The Example Shore", None)
    assert (shown("levelling-none")["do"], note(shown("levelling-ahead"))) == ("Farm here", "Farm at Keth")


def test_the_note_says_what_needs_attention():
    assert note(shown("upgrades")) == "Then: go to Path of Mourning"  # the item for the passives leads
    assert note(shown("halls-of-the-dead")) == "3 upgrades here"
    assert note(shown("left-behind")) == "Left behind: +1 charm slot in Valley of the Titans"
    assert note(shown("boss-prep")) == "Get cold resistance before Count Geonor", "the fight is here"
    before = {**STATES["boss-prep"]["bossPrep"], "where": "before"}
    assert note(shown("boss-prep", bossPrep=before)).startswith("Left behind"), "that one is there for two minutes only"


def test_a_note_too_long_for_its_lines_is_left_out():
    goal = {"text": "Go on", "at": None, "step": 1, "note": "x" * 61}
    assert note(shown("cemetery", goal=goal)) is None


def test_the_clocks_wait_with_the_log():
    view = shown("cemetery", game={"offline": False, "ticking": False})
    assert view["clock"]["running"] is False


def test_a_trial_shows_the_round_and_its_danger():
    view = shown("trial-chaos-round")
    assert (view["do"], note(view), facts(view)["Round"]) == ("Kill all", "Lightning runes", ("3/4", None))
    assert (view["clock"]["seconds"], view["clock"]["word"], view["clock"]["target"]) == (40, "usual", 105)
    live = STATES["trial-chaos-round"]["trial"]
    assert shown("trial-chaos-round", trial={**live, "round": None, "next": 4})["do"] == "Round 4 next"
    assert shown("trial-chaos-round", trial={**live, "round": None, "result": "won", "resultWords": "Won"})["do"] == "Won"
    assert facts(shown("trial-escape"))["Left"] == ("3", None)


def test_a_finished_trial_gives_way_in_town():
    summary = STATES["trial-summary"]["trial"]
    assert shown("trial-summary")["do"] == "Completed", "in the trial's lobby"
    assert shown("town", trial=summary) == shown("town")
    assert shown("cemetery", trial={**summary, "ended": STATES["cemetery"]["now"] - 20})["do"] == "Completed"
    assert shown("cemetery", trial={**summary, "ended": STATES["cemetery"]["now"] - 40}) == shown("cemetery"), "then the goal again"


def test_town_says_the_errand_and_the_time_against_the_best_run():
    view = shown("go-back-town")
    assert view["do"] == "Give the letter to Shambrin"
    assert (view["clock"]["text"], view["clock"]["tone"]) == ("+6:20", "warn")
    view = shown("town")
    assert (view["do"], note(view)) == ("Collect +10% Cold Resistance", "1 passive point to spend")
    assert (view["clock"]["text"], view["clock"]["tone"]) == ("−1:15", None)


def test_the_filter_note_waits_for_town():
    warning = {"kind": "reload", "filter": "Example.filter"}
    assert note(shown("town", filterWarning=warning)) == "Reload your item filter"
    assert note(shown("cemetery", filterWarning=warning)) is None


def test_a_closed_game_says_only_that():
    view = shown("map-card", game={"offline": True})
    assert view == {"at": None, "clock": None, "facts": [], "do": "The game is not running", "note": None}
    clock = shown("map-card")["clock"]
    assert (clock["seconds"], clock["running"], clock["word"], clock["target"]) == (190.0, True, "average", 240)


def test_the_zones_time_and_the_level():
    view = shown("upgrades")
    assert (view["clock"]["seconds"], view["clock"]["running"], view["clock"]["target"]) == (140.0, True, 170)
    assert facts(view)["Lv"] == ("28/28", None)
    assert facts(shown("under-level"))["Lv"] == ("18/23", "warn")
    on_level = {**STATES["under-level"]["run"], "levelState": "on"}  # as a wider under_level_margin makes it
    assert facts(shown("under-level", run=on_level))["Lv"] == ("18/23", None)
    run = {**STATES["under-level"]["run"], "identity": {"status": "uncertain"}}
    assert facts(shown("under-level", run=run)) == {"Zone": ("23", None)}, "another character's level says nothing here"


def test_the_difference_to_the_best_run_counts_the_zone_so_far():
    run = json.loads(json.dumps(STATES["upgrades"]["run"]))
    assert glasses.live_delta({"run": run}) == -35
    here = next(split for split in run["splits"]["zones"] if split["status"] == "current")
    here["seconds"] = here["best"] + 95  # 35 ahead on entering, 95 lost since
    assert glasses.live_delta({"run": run}) == 60


def test_the_time_to_a_boss_is_the_best_until_it_is_reached():
    now = STATES["upgrades"]["now"]
    king = {"name": "The Rust King", "seconds": None, "at": None, "best": 219.0}
    beira = {"name": "Beira of the Rotten Pack", "seconds": 94.0, "at": now - 5, "best": 88.0}

    def boss(*bosses):
        view = shown("upgrades", run={**STATES["upgrades"]["run"], "bosses": list(bosses)})
        return facts(view)["Boss"], note(view)

    assert boss(king) == ((219.0, "dim"), "Then: go to Path of Mourning")
    assert boss(beira, king) == ((94.0, "warn"), "Boss 0:06 slower")
    assert boss({**beira, "seconds": 80.0}) == ((80.0, None), "Boss 0:08 faster")
    assert boss({**beira, "best": None}) == ((94.0, None), "Boss reached")
    assert boss({**beira, "at": now - 60}, king) == ((219.0, "dim"), "Then: go to Path of Mourning"), "then the next one"
    assert boss({**beira, "at": now - 60})[0] == (94.0, "warn")
    view = shown("upgrades", run={**STATES["upgrades"]["run"], "bosses": [{**king, "defeated": now - 5}]})
    assert note(view) == "Boss defeated" and "Boss" not in facts(view), "it was never heard, so there is no time to it"


def test_boss_times_come_from_the_log(tmp_path):
    """Every visit to the zone counts; the best is another run's."""
    content = two_acts(tmp_path)
    companion = make(tmp_path, content, [
        zone(0, "G1_1", 1), zone(1, "G1_3", 3), zone(2, "G1_2", 2), zone(4, "G1_3", 3), info(5, "The Rust King: Mine!", 30), zone(9, "G1_2", 2),
        zone(10, "G2_1", 4),  # on past every zone of the act, so each of them is a record
    ])
    tracker = companion.tracker
    first = tracker.active_run()
    assert boss_arrivals(tracker, content, first["id"])["G1_3"]["The Rust King"]["seconds"] == 150
    tracker.stop_run()
    with companion.tailer.path.open("a", encoding="utf-8") as log:
        log.write("\n".join([zone(20, "G1_1", 1), zone(21, "G1_3", 3)]) + "\n")
    companion.poll()
    assert tracker.active_run()["id"] != first["id"]
    bosses = live_state(tracker, content, now=tracker.entered + 10)["run"]["bosses"]
    assert bosses == [{"name": "The Rust King", "seconds": None, "at": None, "best": 150.0, "defeated": None}]
    with companion.tailer.path.open("a", encoding="utf-8") as log:
        log.write(info(22, "The Rust King: Mine!", 40) + "\n")
    companion.poll()
    boss = live_state(tracker, content, now=tracker.entered + 110)["run"]["bosses"][0]
    assert (boss["seconds"], boss["best"]) == (100, 150)
    run = live_state(tracker, content, now=tracker.entered + 110)["run"]
    assert (run["zone"]["seconds"], run["zone"]["best"] or run["zone"]["record"]) == (110, 360)
    # A tap, and taking it back, change nothing about when it was heard.
    for status in ("confirmed", "open"):
        tracker.set_boss(first["id"], "The Rust King", status)
        assert boss_arrivals(tracker, content, first["id"])["G1_3"]["The Rust King"]["seconds"] == 150


def test_a_defeat_line_is_no_arrival_and_a_run_started_in_the_zone_is_no_record(tmp_path):
    content = two_acts(tmp_path)
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), zone(1, "G1_3", 3)])
    tracker = companion.tracker
    run = tracker.active_run()
    tracker._on_defeat(Event("defeat", tracker.entered + 50, {"speaker": "The Rust King", "boss": "The Rust King", "zones": ["G1_3"]}))
    for status in ("confirmed", "open"):
        tracker.set_boss(run["id"], "The Rust King", status)
        assert boss_arrivals(tracker, content, run["id"]) == {}
    tracker.stop_run()
    by_hand = tracker.start_run(tracker.last_line + 10, here=True)
    visits = tracker.visits(by_hand)
    tracker._on_speech(Event("speech", visits[0]["entered"] + 3, {"speaker": "The Rust King"}))
    assert boss_arrivals(tracker, content, by_hand)["G1_3"]["The Rust King"]["whole"] is False
    tracker.stop_run()
    assert boss_records(tracker, content, {"id": -1, "class": None}) == {}


def test_older_databases_keep_the_times_that_are_sure(tmp_path):
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.execute("create table bosses (run_id integer, name text, area text, first_seen real, confirmed real, collected real, primary key (run_id, name))")
    db.executemany("insert into bosses values (1, ?, 'G1_3', 100, ?, null)", [("spoke", None), ("spoke, then beaten", 150), ("defeat line", 100), ("undone", 0)])
    db.commit()
    db.close()
    heard = {name: row["heard"] for name, row in Tracker(path).bosses_seen(1).items()}
    assert heard == {"spoke": 100, "spoke, then beaten": 100, "defeat line": None, "undone": None}


def test_routes(tmp_path):
    log = tmp_path / "Client.txt"
    log.write_text("", encoding="utf-8")
    companion = Companion(db_path=tmp_path / "companion.db", log=log)
    app = create_app(companion)
    with TestClient(app) as client:
        page = client.get("/glasses")
        assert page.status_code == 200 and "mrbd-web-app-capable" in page.text
        assert client.get("/api/glasses").json()["do"]
        assert client.post("/api/glasses", json={}).status_code == 405, "the glasses only read"

    async def first_messages():
        route = next(route for route in app.routes if getattr(route, "path", "") == "/api/glasses/stream")
        response = await route.endpoint(None)
        body = response.body_iterator
        sent = [await anext(body)]
        companion.broadcast()
        sent.append(await anext(body))
        assert companion.listeners
        await body.aclose()
        assert not companion.listeners
        return sent

    for message in asyncio.run(first_messages()):
        assert json.loads(message.removeprefix("data: "))["do"]
