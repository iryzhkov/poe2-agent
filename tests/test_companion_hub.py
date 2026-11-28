"""Campaign companion: an act played from a hub town (Act IV from Kingsmarch), where the islands come
in any order and a player may sail to a later island for a shop and straight back. On synthetic logs
with the shipped content."""

from poe2agent.companion.content import Content
from poe2agent.companion.views import BRIEF_VISIT_SECONDS, live_state, level_ahead, order_hint, played_zones
from test_companion import info, make, zone

SHIPPED = Content()


def act4(tmp_path, *stops):
    """A run that reaches Kingsmarch at level 45, then the zones in stops, a minute or more apart:
    (minute, area)."""
    lines = [zone(0, "G1_1", 1), info(0, ": Hero (Sorceress) is now level 2", 30), zone(1, "G4_town", 45), info(1, ": Hero (Sorceress) is now level 45", 30)]
    lines += [zone(minute, area, SHIPPED.area_level(area) or 45) for minute, area in stops]
    folder = tmp_path / f"log{len(stops)}"
    folder.mkdir()
    return make(folder, SHIPPED, lines)


def test_the_shipped_act_marks_its_islands_any_order_from_kingsmarch():
    act = SHIPPED.act("G4_town")
    assert act is not None and act["hub"] == "G4_town"
    assert SHIPPED.legs(act) == [["G4_3_1", "G4_3_2"], ["G4_7"], ["G4_5_1", "G4_5_2"]]
    assert SHIPPED.problems() == []
    # Shrike Island played first: it comes first, the islands left follow lowest level first.
    route = SHIPPED.act_route(act, {"G4_7"})
    assert route[:5] == ["G4_7", "G4_3_1", "G4_3_2", "G4_5_1", "G4_5_2"] and route[5] == "G4_8a"
    # In the Prison, its leg is the one being played.
    assert SHIPPED.act_route(act, {"G4_7"}, "G4_5_1")[:3] == ["G4_7", "G4_5_1", "G4_5_2"]


def test_an_any_order_group_must_sit_together_on_the_route(tmp_path):
    folder = tmp_path / "content"
    folder.mkdir()
    (folder / "act4.yaml").write_text("""
act: 4
title: Act IV
town: G4_town
hub: G4_town
anyOrder: {name: Islands, legs: [[G4_1], [G4_3]]}
route: [G4_1, G4_2, G4_3]
sideBosses: []
zones: {G4_1: {name: One}, G4_2: {name: Two}, G4_3: {name: Three}}
""")
    assert any("next to each other" in line for line in Content(folder).problems())


def test_a_brief_hop_to_a_later_island_is_a_calm_visit_not_under_level(tmp_path):
    # Shrike Island played, then a sail to Arastas (52) at level 45: the islands left are level 46.
    companion = act4(tmp_path, (2, "G4_7"), (8, "G4_town"), (9, "G4_8a"))
    tracker = companion.tracker
    state = live_state(tracker, SHIPPED, now=tracker.entered + 30)
    visit = state["visitingAhead"]
    assert visit is not None and (visit["zoneName"], visit["areaLevel"]) == ("Arastas", 52)
    assert visit["next"]["areaLevel"] == 46 and visit["next"]["zone"] in ("G4_3_1", "G4_5_1")
    verdict = state["verdict"]
    assert (verdict["kind"], verdict["tone"], verdict["band"], verdict["level"]) == ("visit", "calm", False, None)
    assert state["levelAdvice"] is None
    # The islands not yet played are still open, not passed by: the hop does not move the run along.
    status = {item["zone"]: item["status"] for item in state["upgrades"]["items"]}
    assert status["G4_3_1"] == "open" and status["G4_5_1"] == "open"
    # Staying on: no longer a visit, and seven levels under is said as usual.
    later = live_state(tracker, SHIPPED, now=tracker.entered + BRIEF_VISIT_SECONDS + 10)
    assert later["visitingAhead"] is None and later["verdict"]["band"] is True and later["verdict"]["severity"] == "severe"


def test_after_the_hop_nothing_was_left_behind_and_the_islands_are_still_ahead(tmp_path):
    companion = act4(tmp_path, (2, "G4_7"), (8, "G4_town"), (9, "G4_8a"), (10, "G4_town"))
    tracker = companion.tracker
    town = live_state(tracker, SHIPPED, now=tracker.entered + 10)
    assert town["leftBehind"] is None, "a minute in Arastas for its shop leaves nothing behind"
    run = tracker.active_run()
    played = played_zones(SHIPPED, tracker.visits(run["id"]))
    assert "G4_7" in played and "G4_8a" not in played
    # In Kingsmarch: the islands left come as one group, lowest level first, then Arastas.
    names = [(z["name"], z["anyOrder"]) for z in town["nextZones"]]
    assert names == [("Whakapanu Island", True), ("Abandoned Prison", True), ("Arastas", False)]
    assert town["orderHint"] == "do Whakapanu Island (46) before Arastas (52)"
    assert order_hint(SHIPPED, "G4_town", {"G4_3_1", "G4_3_2", "G4_7", "G4_5_1", "G4_5_2"}) is None, "islands done: nothing to order"


def test_the_strip_and_the_projection_keep_a_brief_visit_to_do(tmp_path):
    companion = act4(tmp_path, (2, "G4_7"), (8, "G4_town"), (9, "G4_8a"), (10, "G4_town"), (11, "G4_5_1"))
    tracker = companion.tracker
    state = live_state(tracker, SHIPPED, now=tracker.entered + 60)
    zones = state["run"]["splits"]["zones"]
    order = [z["area"] for z in zones]
    assert order[:5] == ["G4_7", "G4_5_1", "G4_5_2", "G4_3_1", "G4_3_2"], "played island, the one being played, then the rest"
    status = {z["area"]: z["status"] for z in zones}
    assert (status["G4_7"], status["G4_5_1"], status["G4_8a"]) == ("done", "current", "todo")
    arastas = next(z for z in zones if z["area"] == "G4_8a")
    assert arastas["seconds"] == 60 and arastas["atEntry"] is None and arastas["anyOrder"] is False
    assert [z["area"] for z in zones if z["anyOrder"]] == ["G4_5_2", "G4_3_1", "G4_3_2"]
    # The look-ahead takes the islands left, not Arastas: in the Prison at 45 nothing is under.
    assert level_ahead(SHIPPED, "G4_5_1", 45, played_zones(SHIPPED, tracker.visits(state["run"]["id"]))) is None
    # Under level in the Prison with no levelling zone left in the act: farm here, before the act's boss.
    advice = level_ahead(SHIPPED, "G4_5_1", 40, {"G4_7"})
    assert advice is not None and (advice["kind"], advice["zoneName"]) == ("none", "Heart of the Tribe")
