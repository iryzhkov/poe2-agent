"""Campaign companion: the one huge signal of the zone view and the act's row of dots."""

from poe2agent.companion.views import hero_signal, live_state
from test_companion import make, zone
from test_companion_peripheral import two_acts


def state(level_state=None, gap=0, here=(), exits=None, next_zone="Grotto"):
    return {
        "run": {"levelState": level_state, "levelGap": gap},
        "upgrades": {"items": [{"name": name, "upgrade": words, "kind": "passives", "here": True, "status": "here"} for name, words in here]},
        "exits": exits,
        "nextZones": [{"name": next_zone}] if next_zone else [],
    }


def test_hero_priority_under_level_then_upgrade_then_exits_then_push_on():
    everything = state("under", 5, [("Kabala", "+2 passives")], {"found": 0, "total": 2})
    assert hero_signal(everything) == {"kind": "under", "big": "−5", "label": "levels under · slow down", "icon": "under", "tone": "bad"}
    upgrade = hero_signal(state("on", -1, [("Kabala", "+2 passives"), ("Altar", "+1 charm slot")], {"found": 0, "total": 2}))
    assert (upgrade["kind"], upgrade["big"], upgrade["label"], upgrade["tone"]) == ("upgrade", "+2 passives", "here · Kabala · +1 more", "todo")
    exits = hero_signal(state("on", 0, (), {"found": 1, "total": 3}))
    assert (exits["kind"], exits["big"], exits["label"]) == ("exits", "2", "exits to find")
    assert hero_signal(state("on", 0, (), {"found": 0, "total": 1}))["label"] == "exit to find"
    push = hero_signal(state("over", -4, (), {"found": 2, "total": 2}))
    assert (push["kind"], push["big"], push["label"], push["tone"]) == ("push", "Push on", "next: Grotto", "calm")
    assert hero_signal({})["kind"] == "push" and hero_signal({})["label"] == "nothing else here"
    assert hero_signal(state("under", 0))["kind"] == "push", "no gap known: not shown as under"


def test_act_dots_follow_the_route_with_upgrade_marks(tmp_path):
    content = two_acts(tmp_path)
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), zone(1, "G1_2", 2), zone(3, "G1_3", 3)])
    live = live_state(companion.tracker, content, now=companion.tracker.entered + 10)
    assert [(dot["zone"], dot["state"], dot["mark"]) for dot in live["actDots"]] == [
        ("G1_1", "done", None), ("G1_2", "done", "missed"), ("G1_3", "current", None)
    ], "the altar in the Valley was passed by"
    companion.tracker.area = "G1_1"
    fresh = live_state(companion.tracker, content, now=companion.tracker.entered + 10)
    assert [dot["state"] for dot in fresh["actDots"]][0] == "current"
    assert live["hero"]["kind"] in ("exits", "push", "upgrade", "under")
