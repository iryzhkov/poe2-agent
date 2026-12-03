"""The glasses' cards (companion.glasses) over the example states, and their routes."""

import asyncio
import json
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


def cards(name, **changes):
    return {card["id"]: card for card in glasses.view({**STATES[name], **changes})["cards"]}


def texts(card):
    return [line["text"] for line in card["lines"]]


@pytest.mark.parametrize("name", STATES)
def test_every_example_state_makes_cards_that_fit(name):
    view = glasses.view(STATES[name])
    ids = [card["id"] for card in view["cards"]]
    assert ids and len(ids) == len(set(ids))
    for card in view["cards"]:
        assert card["title"] and card["tone"] in ("calm", "todo", "bad", "good")
        assert len(card["lines"]) <= glasses.LINES
        for line in card["lines"]:
            assert line["text"] and "None" not in line["text"] and "{" not in line["text"]
            assert line["at"] is None or line["at"] in glasses.COMPASS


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


def test_an_empty_state_still_has_a_card():
    assert glasses.view({})["cards"][0]["title"] == "Push on"


def test_the_first_card_is_the_thing_to_do():
    now = cards("cemetery")["now"]
    assert (now["title"], now["at"], now["label"]) == ("Talk to Lachlann the Lost", "S", "Cemetery of the Eternals")
    now = cards("upgrades")["now"]
    assert (now["title"], now["tone"]) == ("+2 passives", "todo")
    assert "Farm here · good XP here" in texts(cards("under-level")["now"])
    assert cards("halls-of-the-dead")["now"]["title"] == "3 upgrades left here"
    assert cards("boss-prep")["boss"]["tone"] == "bad"


def test_steps_that_wait_on_a_locked_exit_are_left_out():
    words = [step["text"] for step in glasses.open_steps(STATES["jungle-locked"])]
    assert words and not any("Matlan Waterways" in text or "Return later" in text for text in words)


def test_the_routes_current_step_comes_before_one_passed_by():
    steps = [{"index": 0, "text": "Take the waypoint", "status": "todo"}, {"index": 1, "text": "Side cave", "status": "done"}, {"index": 2, "text": "Go on", "status": "current"}]
    assert [step["text"] for step in glasses.open_steps({"steps": steps})] == ["Go on", "Take the waypoint"]


def test_several_upgrades_without_steps_are_named():
    now = cards("halls-of-the-dead", steps=[])["now"]
    assert now["title"] == "3 upgrades left here" and len(texts(now)) >= 3


def test_a_trial_of_chaos_between_rounds_and_at_its_end():
    live = STATES["trial-chaos-round"]["trial"]
    between = {**live, "round": None, "next": 4}
    assert cards("trial-chaos-round", trial=between)["now"]["title"] == "Round 4 next"
    ended = {**live, "round": None, "result": "won", "resultWords": "Won"}
    assert cards("trial-chaos-round", trial=ended)["now"]["title"] == "Won"
    places = {glasses.view({"trial": trial})["place"] for trial in (live, between, ended)}
    assert len(places) == 3, "each is a new place, so the page goes back to the first card"


def test_town_names_an_errand_once():
    now = cards("go-back-town")["now"]
    assert now["title"] == "Before you leave: Give the letter to Shambrin"
    assert not any("Shambrin" in text for text in texts(now))
    assert any(text.startswith("Collect +10% Cold Resistance") for text in texts(cards("town")["now"]))


def test_the_filter_alert_waits_for_town():
    warning = {"kind": "reload", "filter": "Example.filter"}
    assert glasses.view({**STATES["town"], "filterWarning": warning})["alert"]["text"] == "Reload your item filter"
    assert glasses.view({**STATES["cemetery"], "filterWarning": warning})["alert"] is None


def test_what_was_left_behind_is_the_alert_and_the_first_card_is_spoken():
    view = glasses.view(STATES["left-behind"])
    assert view["alert"]["text"] == "Left behind: +1 charm slot in Valley of the Titans"
    assert view["alert"]["key"]
    assert glasses.view(STATES["cemetery"])["say"] == "Talk to Lachlann the Lost, south"


def test_a_closed_game_is_said_first_and_stops_the_clocks():
    view = glasses.view({**STATES["map-card"], "game": {"offline": True}})
    assert view["cards"][0]["id"] == "off" and view["say"] is None
    assert not any(stat["running"] for card in view["cards"] for stat in card["stats"])
    clock = cards("map-card")["now"]["stats"][0]
    assert (clock["label"], clock["seconds"], clock["running"], clock["word"], clock["target"]) == ("Map", 190.0, True, "average", 240)


def test_the_first_card_has_the_zones_time_and_the_level():
    zone_time, level = cards("upgrades")["now"]["stats"]
    assert (zone_time["label"], zone_time["seconds"], zone_time["running"], zone_time["target"]) == ("Zone", 140.0, True, 170)
    assert (level["text"], level["word"], level["tone"]) == ("28", "zone 28", None)
    level = cards("under-level")["now"]["stats"][1]
    assert (level["text"], level["word"], level["tone"]) == ("18", "zone 23", "bad")
    run = {**STATES["under-level"]["run"], "identity": {"status": "uncertain"}}
    assert cards("under-level", run=run)["now"]["stats"][1]["label"] == "Zone level", "another character's level says nothing here"
    assert "level" not in cards("under-level", run=run)


def test_the_timing_card_compares_with_the_best_run():
    time = cards("upgrades")["time"]
    assert (time["title"], time["tone"]) == ("0:35 ahead", "good")
    run = json.loads(json.dumps(STATES["upgrades"]["run"]))
    last = {"name": "Titan Grotto", "seconds": 360.4, "best": 270.9, "record": 240}
    assert "Titan Grotto took 6:00 · 1:30 slower" in texts(cards("upgrades", run={**run, "lastZone": last})["time"])
    here = next(split for split in run["splits"]["zones"] if split["status"] == "current")
    here["seconds"] = here["best"] + 95  # 35 ahead on entering, 95 lost since
    assert cards("upgrades", run=run)["time"]["title"] == "1:00 behind"


def test_the_time_to_a_boss_is_shown_against_the_best_and_said_once_reached():
    now = STATES["upgrades"]["now"]
    king = {"name": "The Rust King", "seconds": None, "at": None, "best": 219.0}
    beira = {"name": "Beira of the Rotten Pack", "seconds": 94.0, "at": now - 5, "best": 88.0}

    def shown(*bosses):
        state = {**STATES["upgrades"], "run": {**STATES["upgrades"]["run"], "bosses": list(bosses)}}
        view = glasses.view(state)
        stat = view["cards"][0]["stats"][2]
        return stat["label"], stat["seconds"], stat["target"], (view["alert"] or {}).get("text")

    assert shown(king) == ("The Rust King", None, 219.0, None)
    assert shown(beira, king) == ("Beira", 94.0, 88.0, "Beira at 1:34 · 0:06 slower")
    assert shown({**beira, "at": now - 60}, king) == ("The Rust King", None, 219.0, None), "then the next one"
    assert shown({**beira, "at": now - 60}) == ("Beira", 94.0, 88.0, None)


def test_boss_times_come_from_the_log(tmp_path):
    """Every visit to the zone counts; the best is another run's."""
    content = two_acts(tmp_path)
    companion = make(tmp_path, content, [
        zone(0, "G1_1", 1), zone(1, "G1_3", 3), zone(2, "G1_2", 2), zone(4, "G1_3", 3), info(5, "The Rust King: Mine!", 30), zone(9, "G1_2", 2),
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
    assert bosses == [{"name": "The Rust King", "seconds": None, "at": None, "best": 150.0}]
    with companion.tailer.path.open("a", encoding="utf-8") as log:
        log.write(info(22, "The Rust King: Mine!", 40) + "\n")
    companion.poll()
    boss = live_state(tracker, content, now=tracker.entered + 110)["run"]["bosses"][0]
    assert (boss["seconds"], boss["best"]) == (100, 150)
    run = live_state(tracker, content, now=tracker.entered + 110)["run"]
    assert (run["zone"]["seconds"], run["zone"]["best"] or run["zone"]["record"]) == (110, 360)
    assert run["lastZone"]["name"] == "Riverbank"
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
        assert client.get("/api/glasses").json()["cards"]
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
        assert json.loads(message.removeprefix("data: "))["cards"]
