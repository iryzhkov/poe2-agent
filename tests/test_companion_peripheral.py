"""Campaign companion: the peripheral cues (the left-something-behind warning, the end-of-act card
and the pace bar), on synthetic logs."""

from pathlib import Path

from poe2agent.companion.content import Content
from poe2agent.companion.views import LEAVE_WARNING_SECONDS, finished_act, left_behind, live_state, pace_bar
from test_companion import info, make, zone

ACT1 = """
act: 1
title: Act I
town: G1_town
route: [G1_1, G1_2, G1_3]
sideBosses:
  - {id: altar, name: The Altar, zone: G1_2, reward: "+1 Charm Slot", upgrade: +1 charm slot, verdict: must, detect: manual}
zones:
  G1_1: {name: The Riverbank, steps: [{text: On, kind: zone-exit, zone: G1_2}]}
  G1_2:
    name: Valley
    steps:
      - {text: To the grotto, kind: zone-exit, zone: G1_3}
      - {text: To the side cave, kind: zone-exit, zone: G1_4}
      - {text: Skip the pit, kind: skip, zone: G1_5}
  G1_3: {name: Grotto}
  G1_4: {name: Side Cave}
  G1_5: {name: Pit, route: skip, steps: [{text: Back, kind: zone-exit, zone: G1_6}]}
  G1_6: {name: Far}
"""
ACT2 = """
act: 2
title: Act II
town: G2_town
route: [G2_1]
sideBosses: []
zones:
  G2_1: {name: Outskirts}
"""


def two_acts(tmp_path: Path) -> Content:
    folder = tmp_path / "content"
    folder.mkdir()
    (folder / "act1.yaml").write_text(ACT1)
    (folder / "act2.yaml").write_text(ACT2)
    return Content(folder)


def test_leaving_a_zone_with_something_open_warns_once_and_briefly(tmp_path):
    content = two_acts(tmp_path)
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), zone(1, "G1_2", 2), zone(3, "G1_3", 3)])
    tracker = companion.tracker
    state = live_state(tracker, content, now=tracker.entered + 10)
    left = state["leftBehind"]
    assert left is not None
    assert (left["zone"], left["zoneName"], left["at"]) == ("G1_2", "Valley", tracker.entered)
    assert left["upgrades"] == [{"name": "The Altar", "upgrade": "+1 charm slot"}]
    assert left["exits"] == ["Side Cave"], "the exit taken is found and the skipped pit is optional"
    later = live_state(tracker, content, now=tracker.entered + LEAVE_WARNING_SECONDS + 1)
    assert later["leftBehind"] is None, "only right after leaving"

    run_id = state["run"]["id"]
    tracker.set_boss(run_id, "The Altar", "confirmed")
    visits = tracker.visits(run_id)
    seen = tracker.bosses_seen(run_id)
    exits_only = left_behind(tracker, content, run_id, visits, seen, 0, tracker.entered + 5)
    assert exits_only is not None and exits_only["upgrades"] == [] and exits_only["exits"] == ["Side Cave"]


def test_no_warning_after_a_town_a_skipped_zone_or_nothing_open(tmp_path):
    content = two_acts(tmp_path)
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), zone(1, "G1_town", 15), zone(2, "G1_5", 3), zone(4, "G1_6", 4)])
    tracker = companion.tracker
    run_id = tracker.active_run()["id"]
    visits = tracker.visits(run_id)
    assert left_behind(tracker, content, run_id, visits, {}, 0, tracker.entered + 5) is None, "the route says to skip the pit"
    assert left_behind(tracker, content, run_id, visits[:3], {}, 0, visits[2]["entered"] + 5) is None, "leaving town warns of nothing"
    to_town = left_behind(tracker, content, run_id, visits[:2], {}, 0, visits[1]["entered"] + 5)
    assert to_town is not None and to_town["exits"] == ["Valley"], "a trip to town with an exit not found yet warns too"


def test_finished_act_is_the_last_first_entry_into_a_new_act():
    def visit(area, entered):
        return {"area": area, "entered": entered}

    assert finished_act([visit("G1_1", 0), visit("G1_town", 1), visit("G1_2", 2)]) is None
    visits = [visit("G1_1", 0), visit("G1_15", 1), visit("G1_town", 2), visit("G2_1", 3), visit("G1_15", 4), visit("G2_1", 5)]
    assert finished_act(visits) == {"act": "Act 1", "next": "Act 2", "at": 3}, "going back to Act I does not finish Act II"
    visits += [visit("G2_town", 6), visit("G3_1", 7)]
    assert finished_act(visits) == {"act": "Act 2", "next": "Act 3", "at": 7}


def test_act_card_after_crossing_into_the_next_act(tmp_path):
    content = two_acts(tmp_path)
    lines = [zone(0, "G1_1", 1), zone(2, "G1_2", 2), info(3, ": Hero has been slain."), zone(5, "G1_3", 3), zone(9, "G2_1", 16)]
    companion = make(tmp_path, content, lines)
    state = live_state(companion.tracker, content, now=companion.tracker.entered + 10)
    card = state["lastAct"]
    assert card is not None
    assert (card["act"], card["title"], card["next"], card["seconds"]) == ("Act 1", "Act I", "Act 2", 9 * 60)
    assert (card["collected"], card["missed"], card["deaths"]) == ([], ["+1 charm slot"], 1)
    assert card["baseline"] is None and card["delta"] is None and card["slowest"] is None, "no earlier run to compare with"


def test_pace_bar_fills_toward_the_baseline_in_racing_colours():
    assert pace_bar(600, None, None, None, None) is None
    assert pace_bar(None, 1200, -30, None, None) is None
    half = pace_bar(600, 1200, -30, 1150, None)
    assert half == {"fill": 0.5, "colour": "good", "baseline": 1200, "bestPossible": None}
    assert pace_bar(600, 1200, 8, None, None)["colour"] == "even"
    assert pace_bar(600, 1200, None, None, None)["colour"] == "even"
    behind = pace_bar(1500, 1200, 300, 1700, 1000)
    assert behind["fill"] == 1.0 and behind["colour"] == "bad", "full once past the baseline's act time"
    assert pace_bar(600, 1200, -60, 990, 1000)["colour"] == "pb", "projected under the best possible act"
