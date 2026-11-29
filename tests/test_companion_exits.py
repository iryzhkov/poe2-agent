"""Campaign companion: exits that open only after an objective, and the shipped list of them."""

import json

from poe2agent.companion.content import Content
from poe2agent.companion.server import WEB_DIR
from poe2agent.companion.views import live_state, zone_exits
from test_companion import info, make, zone

ACT = """
act: 1
title: Act I
town: G1_town
route: [G1_1, G1_2, G1_3, G1_4]
sideBosses: []
zones:
  G1_1: {name: The Riverbank}
  G1_2:
    name: Jungle
    bosses: [The Gatekeeper]
    steps:
      - {text: Exit to the barrens, kind: zone-exit, zone: G1_3}
      - {text: Place the core on the altar, kind: quest}
      - {text: Enter the waterways, kind: zone-exit, zone: G1_4, opensAfter: {text: the core altar, step: 1}}
      - {text: Through the boss arena, kind: zone-exit, zone: G1_5, opensAfter: {text: The Gatekeeper, boss: The Gatekeeper}}
  G1_3: {name: Barrens}
  G1_4: {name: Waterways}
  G1_5: {name: Beyond}
"""


def test_locked_exits_do_not_count_until_they_open(tmp_path):
    folder = tmp_path / "content"
    folder.mkdir()
    (folder / "act1.yaml").write_text(ACT)
    content = Content(folder)
    jungle = content.zone("G1_2")
    assert jungle is not None
    exits = zone_exits(content, jungle, [])
    assert exits is not None
    assert (exits["found"], exits["total"], exits["locked"]) == (0, 1, 2)
    assert [(item["zone"], item["locked"], item["opensAfter"]) for item in exits["items"]] == [
        ("G1_3", False, None), ("G1_4", True, "the core altar"), ("G1_5", True, "The Gatekeeper")
    ]
    steps = [{"index": 1, "status": "done"}]
    opened = zone_exits(content, jungle, [], steps, {"The Gatekeeper": {"first_seen": 5.0}})
    assert opened is not None and (opened["total"], opened["locked"]) == (3, 0), "the step done and the boss heard open them"
    entered = zone_exits(content, jungle, [{"area": "G1_4", "entered": 1.0}])
    assert entered is not None and [item["locked"] for item in entered["items"]] == [False, False, True], "entering an exit opens it"

    companion = make(tmp_path, content, [zone(0, "G1_1", 1), zone(1, "G1_2", 2), info(2, "The Gatekeeper: None shall pass!")])
    state = live_state(companion.tracker, content, now=companion.tracker.entered + 10)
    assert (state["exits"]["total"], state["exits"]["locked"]) == (2, 1), "the boss heard in the log opens his exit"


def test_shipped_locked_exits():
    shipped = Content()
    assert shipped.problems() == []
    locked = {
        (zone_id, step["zone"])
        for act in shipped.acts
        for zone_id, doc in act["zones"].items()
        for step in (doc or {}).get("steps") or []
        if isinstance(step, dict) and step.get("opensAfter")
    }
    assert locked == {("G1_6", "G1_7"), ("G1_7", "G1_11"), ("G2_2", "G2_3"), ("G2_6", "G2_7"), ("G3_3", "G3_2_2"), ("G3_6_1", "G3_6_2")}
    state = json.loads((WEB_DIR / "fixtures" / "jungle-locked.json").read_text(encoding="utf-8"))["state"]
    assert state["area"] == "G3_3" and state["exits"]["locked"] == 1
    assert [item["zone"] for item in state["exits"]["items"] if item["locked"]] == ["G3_2_2"]


def test_a_locked_exit_names_the_step_that_opens_it():
    """The page leaves a locked exit's step, and the step that unlocks it, out of "the thing to do now"
    (app.js laterSteps): the view model must say which step opens the exit (opensAfter.step, a step
    index) and that the exit is still locked, so the current step is the first one that can be done."""
    state = json.loads((WEB_DIR / "fixtures" / "jungle-locked.json").read_text(encoding="utf-8"))["state"]
    steps = state["steps"]
    gated = [step for step in steps if isinstance(step.get("opensAfter"), dict)]
    assert [step["zone"] for step in gated] == ["G3_2_2"]
    gate = next(step for step in steps if step["index"] == gated[0]["opensAfter"]["step"])
    assert gate["status"] != "done" and gate["text"].startswith("Return later")
    locked = {item["zone"] for item in state["exits"]["items"] if item["locked"] and not item["found"]}
    assert gated[0]["zone"] in locked
    # With the gate and the locked exit set aside, the first step to do is Silverfist's: the one the
    # zone card leads with.
    later = {gate["index"], gated[0]["index"]}
    now = next(step for step in steps if step["status"] != "done" and step["index"] not in later)
    assert now["text"] == "Kill Mighty Silverfist" and now["reward"] == "+2 passives"
