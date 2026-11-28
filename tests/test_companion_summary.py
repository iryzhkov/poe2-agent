"""Campaign companion: permanent upgrades marked on the act strip, and the timing in the run report
and the end-of-act card (pace so far, per-act deltas, records, upgrades and deaths per act), on
synthetic logs."""

from poe2agent.companion.content import Content
from poe2agent.companion.views import act_dots, live_state, permanent_upgrades, projection, run_report, zone_upgrades
from test_companion import info, make, zone
from test_companion_glance import _runs
from test_companion_peripheral import two_acts


def test_zone_upgrades_mark_to_do_done_and_missed():
    items = [
        {"zone": "A", "kind": "passives", "upgrade": "+2 passives", "status": "here"},
        {"zone": "A", "kind": "spirit", "upgrade": "+30 spirit", "status": "done"},
        {"zone": "B", "kind": "charm", "upgrade": "+1 charm slot", "status": "missed"},
        {"zone": "C", "kind": "life", "upgrade": "+20 max life", "status": "open"},
    ]
    marks = zone_upgrades(items)
    assert [mark["status"] for mark in marks["A"]] == ["todo", "done"]
    assert marks["B"] == [{"kind": "charm", "upgrade": "+1 charm slot", "status": "missed"}]
    assert marks["C"][0]["status"] == "todo"
    finished = zone_upgrades(items, finished=True)
    assert [mark["status"] for mark in finished["A"]] == ["missed", "done"] and finished["C"][0]["status"] == "missed", "nothing is still to do in a finished act"


def test_act_dots_carry_each_zones_upgrades(tmp_path):
    content = two_acts(tmp_path)
    ahead = act_dots(content, "G1_1", [], permanent_upgrades(content, "G1_1", {}, []))
    assert [dot["ups"] for dot in ahead] == [[], [{"kind": "charm", "upgrade": "+1 charm slot", "status": "todo"}], []]
    visits = [{"area": "G1_1", "entered": 0}, {"area": "G1_2", "entered": 1}, {"area": "G1_3", "entered": 2}]
    passed = act_dots(content, "G1_3", visits, permanent_upgrades(content, "G1_3", {}, visits))
    assert passed[1]["ups"][0]["status"] == "missed"
    done = permanent_upgrades(content, "G1_3", {"The Altar": {"status": "confirmed", "confirmed": 1}}, visits)
    assert act_dots(content, "G1_3", visits, done)[1]["ups"][0]["status"] == "done"


def two_runs(tmp_path):
    content = two_acts(tmp_path)
    lines = [
        zone(0, "G1_1", 1), info(0, ": Swift (Sorceress) is now level 2", 30), zone(2, "G1_2", 2), zone(5, "G1_3", 3), zone(9, "G2_1", 16),
        zone(15, "G1_1", 1), info(15, ": Hero (Sorceress) is now level 2", 30), zone(16, "G1_2", 2), info(17, ": Hero has been slain."),
        zone(20, "G1_3", 3), zone(22, "G2_1", 16),
    ]
    companion = make(tmp_path, content, lines)
    return content, companion


def test_run_report_has_pace_per_act_records_upgrades_and_deaths(tmp_path):
    content, companion = two_runs(tmp_path)
    tracker = companion.tracker
    run_id = tracker.active_run()["id"]
    report = run_report(tracker, content, run_id)
    act1 = next(split for split in report["splits"] if split["act"] == "Act 1")
    assert act1["finished"] is True and act1["baseline"] is not None
    assert act1["delta"] == act1["seconds"] - act1["baseline"]
    assert act1["upgrades"] == {"done": [], "missed": ["+1 charm slot"], "todo": []} and act1["deaths"] == 1
    valley = next(z for z in act1["zones"] if z["area"] == "G1_2")
    assert valley["record"] is not None and valley["ups"] == [{"kind": "charm", "upgrade": "+1 charm slot", "status": "missed"}]
    assert act1["bestPossible"] == sum(z["record"] for z in act1["zones"])
    act2 = next(split for split in report["splits"] if split["act"] == "Act 2")
    assert act2["finished"] is False and act2["deaths"] == 0
    deltas = [split["delta"] for split in report["splits"] if split["delta"] is not None]
    assert report["pace"]["delta"] == sum(deltas), "the pace so far adds up the acts"


def test_act_card_has_the_run_so_far_against_the_baselines(tmp_path):
    content, companion = two_runs(tmp_path)
    tracker = companion.tracker
    card = live_state(tracker, content, now=tracker.entered + 10)["lastAct"]
    assert card is not None and card["act"] == "Act 1"
    assert card["runBaseline"] == card["baseline"], "one act finished: the run's baseline is that act's"
    assert card["runDelta"] == card["runSeconds"] - card["runBaseline"]
    assert card["runSeconds"] >= card["seconds"] - 60


def test_projection_names_the_acts_counted_with_the_sum_of_best(tmp_path):
    content = Content()
    companion = make(tmp_path, content, [])
    tracker = companion.tracker
    _runs(tracker, [
        (1, "Stormweaver", "finished", [("G1_1", 0, 1000), ("G2_1", 1000, 3000), ("G3_1", 3000, 3010)]),
        (2, "Chronomancer", "active", [("G1_1", 5000, 6200), ("G2_1", 6200, None)]),
    ])
    tracker.history_version += 1
    zones = [{"area": "G2_1", "status": "current", "seconds": 100, "best": 2000, "record": 2000}]
    act3 = {zone_id: 100 for zone_id in next(act for act in content.acts if act.get("act") == 3)["route"]}
    result = projection(tracker, content, tracker.run(2), "G2_1", {"zones": zones}, 100, 1300, act3)
    assert result is not None and result["run"]["fallbackActs"] == ["Act III"] and result["run"]["missing"] == 1
