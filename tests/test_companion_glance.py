"""Campaign companion: what the zone view shows at a glance (icons for upgrades, the zone's exits,
how far under the zone's level the character is, zones good for levelling), on synthetic logs and
the shipped content."""

import json
from pathlib import Path

from poe2agent.companion.content import Content, upgrade_kind
from poe2agent.companion.server import WEB_DIR
from poe2agent.companion.views import live_state, snapshot, zone_exits
from test_companion import info, make, zone

ACT1 = """
act: 1
title: Act I
town: G1_town
route: [G1_1, G1_2, G1_4, G1_5]
sideBosses: []
zones:
  G1_1: {name: The Riverbank, steps: [{text: Enter town, kind: zone-exit, zone: G1_town}, {text: On to Clearfell, kind: zone-exit, zone: G1_2}]}
  G1_2:
    name: Clearfell
    steps:
      - {text: Skip Mud Burrow, kind: skip, zone: G1_3}
      - {text: Cross to The Grelwood, kind: zone-exit, zone: G1_4}
      - {text: Find the hidden cave, kind: zone-exit, zone: G1_5, atConfidence: low}
      - {text: Back to The Grelwood again, kind: zone-exit, zone: G1_4}
  G1_3: {name: Mud Burrow, route: skip}
  G1_4:
    name: The Grelwood
    levelling: {rating: good, reason: dense packs, sources: [https://a.example/one, https://b.example/two]}
  G1_5: {name: The Red Vale}
"""


def act1(tmp_path: Path) -> Content:
    folder = tmp_path / "content"
    folder.mkdir()
    (folder / "act1.yaml").write_text(ACT1)
    return Content(folder)


def test_upgrade_kinds_pick_an_icon_from_the_upgrade_words():
    words = {
        "+2 passives": "passives", "+2 ascendancy": "ascendancy", "+30 spirit": "spirit", "+10% cold res": "cold",
        "+10% fire res": "fire", "+10% lightning res": "lightning", "+20 max life": "life", "+5% max mana": "mana",
        "+30% flask recovery": "flask", "+1 charm slot": "charm", "+30% defences": "defences",
        "stun, ailment or mana": "boon", "+15% res or attributes": "boon", "pillar boon (pick one)": "boon",
    }
    for upgrade, kind in words.items():
        assert upgrade_kind({"upgrade": upgrade}) == kind, upgrade
    assert upgrade_kind({"reward": "a gem"}) is None
    shipped = Content()
    kinds = {upgrade_kind(boss) for act in shipped.acts for boss in act["sideBosses"] if boss.get("upgrade")}
    assert None not in kinds and {"passives", "spirit", "fire", "cold", "lightning", "life", "mana", "charm"} <= kinds


def test_exits_list_the_ways_out_the_notes_name_and_tick_the_ones_entered(tmp_path):
    content = act1(tmp_path)
    clearfell = content.zone("G1_2")
    assert clearfell is not None
    exits = zone_exits(content, clearfell, [])
    assert exits is not None
    assert (exits["found"], exits["total"]) == (0, 2), "the optional cave is listed but not counted"
    assert [(item["zone"], item["optional"], item["unsure"]) for item in exits["items"]] == [("G1_4", False, False), ("G1_5", False, True), ("G1_3", True, False)]
    riverbank = content.zone("G1_1")
    assert riverbank is not None and [item["zone"] for item in zone_exits(content, riverbank, [])["items"]] == ["G1_2"], "a town is not an exit"
    assert zone_exits(content, {"id": "G1_5", "name": "The Red Vale"}, []) is None

    companion = make(tmp_path, content, [zone(0, "G1_1", 1), zone(1, "G1_2", 2), zone(3, "G1_4", 4), zone(5, "G1_2", 2)])
    state = live_state(companion.tracker, content, now=companion.tracker.entered + 10)
    exits = state["exits"]
    assert (exits["found"], exits["total"]) == (1, 2) and exits["items"][0] == {"zone": "G1_4", "name": "The Grelwood", "found": True, "optional": False, "unsure": False, "locked": False, "opensAfter": None}
    assert snapshot(companion.tracker, content, now=companion.tracker.entered + 10, detail="compact")["exits"] == exits


def test_level_gap_and_levelling_zones(tmp_path):
    content = act1(tmp_path)
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), info(1, ": Hero (Sorceress) is now level 2"), zone(2, "G1_2", 2), zone(3, "G1_4", 8)])
    state = live_state(companion.tracker, content, now=companion.tracker.entered + 10)
    assert (state["run"]["levelState"], state["run"]["levelGap"]) == ("under", 6)
    assert state["levelling"] == {"rating": "good", "reason": "dense packs", "sources": ["https://a.example/one", "https://b.example/two"]}
    companion.tracker.area = "G1_2"
    state = live_state(companion.tracker, content, now=companion.tracker.entered + 10)
    assert state["levelling"] is None and state["nextZones"][0]["levelling"]["rating"] == "good", "the next zone says it is good for levels"


def test_levelling_needs_a_rating_a_reason_and_two_sources(tmp_path):
    folder = tmp_path / "content"
    folder.mkdir()
    (folder / "act1.yaml").write_text(ACT1.replace("sources: [https://a.example/one, https://b.example/two]", "rating: great").replace("rating: good, ", ""))
    problems = "\n".join(Content(folder).problems())
    assert "G1_4 levelling rating: 'great'" in problems and "needs at least two sources" in problems


def test_shipped_levelling_zones_are_sourced():
    shipped = Content()
    rated = {zone_id: zone_doc for act in shipped.acts for zone_id, zone_doc in act["zones"].items() if (zone_doc or {}).get("levelling")}
    assert set(rated) == {"G1_11", "G1_13_2", "G2_4_1", "G3_3", "G3_14"}
    for zone_id, zone_doc in rated.items():
        assert set(zone_doc["levelling"]["sources"]) <= set(zone_doc["sources"]), f"{zone_id} lists its levelling sources with the zone's"


def _runs(tracker, rows):
    """Runs straight into the database: (id, class, status, [(area, entered, left)])."""
    for run_id, cls, status, visits in rows:
        tracker.db.execute(
            "insert into runs (id, character, class, started, status, level, partial, start_area) values (?, ?, ?, ?, ?, 30, 0, 'G1_1')",
            (run_id, f"Hero{run_id}", cls, visits[0][1], status),
        )
        for area, entered, left in visits:
            tracker.db.execute("insert into visits (run_id, area, area_level, entered, left) values (?, ?, 1, ?, ?)", (run_id, area, entered, left))


def test_baseline_and_records_prefer_the_same_base_class(tmp_path):
    from poe2agent.companion.plan import base_class
    from poe2agent.companion.views import act_splits, choose_baseline, sum_of_best, zone_records

    assert (base_class("Stormweaver"), base_class("Chronomancer"), base_class("Witch"), base_class("Nobody")) == ("Sorceress", "Sorceress", "Witch", None)
    content = act1(tmp_path)
    companion = make(tmp_path, content, [])
    tracker = companion.tracker
    _runs(tracker, [
        (1, "Witch", "finished", [("G1_1", 0, 100), ("G2_1", 100, 110)]),
        (2, "Stormweaver", "finished", [("G1_1", 200, 350), ("G2_1", 350, 360)]),
        (3, "Chronomancer", "finished", [("G1_1", 400, 600), ("G2_1", 600, 610)]),
        (4, "Monk", "finished", [("G1_1", 700, 900), ("G2_1", 900, 910)]),
    ])
    tracker.history_version += 1
    sorc = choose_baseline(tracker, content, 3, "Act 1")
    assert (sorc["run"], sorc["seconds"], sorc["match"], sorc["class"]) == (2, 150, "same-class", "Sorceress"), "the slower Sorceress run, not the Witch"
    monk = choose_baseline(tracker, content, 4, "Act 1")
    assert (monk["run"], monk["match"], monk["class"]) == (1, "any-class", "Witch"), "no other Monk: the fastest of any class"
    assert sum_of_best(tracker, content)["G1_1"] == 100
    assert sum_of_best(tracker, content, "Sorceress")["G1_1"] == 150
    assert sum_of_best(tracker, content, "Druid")["G1_1"] == 100, "no Druid runs: every run counts"
    records = zone_records(tracker, content, tracker.run(3))
    assert records["G1_1"] == 150, "the run's own time is not its record"
    splits = act_splits(content, "G1_2", {"G1_1": {"seconds": 120, "atEntry": 0}}, 2, {"G1_1": {"seconds": 150, "atEntry": 0}}, [], records)
    assert splits is not None and splits["zones"][0]["record"] == 150 and splits["zones"][0]["best"] == 150
    # A run given up a few seconds into a zone never got through it, so that zone gives no record;
    # the zones it did get through still count.
    _runs(tracker, [(5, "Witch", "abandoned", [("G1_1", 1000, 1050), ("G2_1", 1050, 1052)])])
    tracker.history_version += 1
    best = sum_of_best(tracker, content)
    assert best["G1_1"] == 50 and best["G2_1"] == 10


def test_next_trial_says_where_when_and_with_what():
    from poe2agent.companion.views import next_trial

    shipped = Content()
    first = next_trial(shipped, "G2_town", {}, [], 0, 25, None)
    assert first is not None
    assert (first["name"], first["areaLevel"], first["key"], first["number"], first["ready"], first["now"]) == ("Trial of the Sekhemas", 22, "Djinn Barya", 1, True, True)
    assert "Deshar" in first["keyFrom"]
    early = next_trial(shipped, "G2_3", {}, [], 0, 18, None)
    assert early is not None and (early["ready"], early["now"]) == (False, False), "under the trial's level and not near it"
    visits = [{"area": "G2_13", "entered": 10}]
    second = next_trial(shipped, "G3_5", {}, visits, 2, 33, None)
    assert second is not None and (second["name"], second["key"], second["number"], second["ready"], second["now"]) == ("The Trial of Chaos", "Inscribed Ultimatum", 2, False, True)
    danger = next_trial(shipped, "G3_5", {}, visits, 2, 45, {"check": {"verdict": "danger", "danger": "mana runs out"}})
    assert danger is not None and danger["ready"] is False and danger["check"] == {"verdict": "danger", "danger": "mana runs out"}
    assert next_trial(shipped, "G3_5", {}, [*visits, {"area": "G3_10", "entered": 20}], 4, 45, None) is None, "both trials done"


def test_next_trial_says_where_the_key_drops_and_never_assumes_it_is_held():
    from poe2agent.companion.views import next_trial

    shipped = Content()
    town = next_trial(shipped, "G2_town", {}, [], 0, 25, None)
    assert town is not None and town["ready"] is True
    assert (town["keyHeld"], town["keyHere"]) == (None, False), "level reached says nothing about the Djinn Barya"
    for zone in ("G2_2", "G2_8"):
        here = next_trial(shipped, zone, {}, [], 0, 20, None)
        assert here is not None and here["keyHere"] is True, zone
    killed = {"Balbala, the Traitor": {"status": "confirmed", "confirmed": 1}}
    held = next_trial(shipped, "G2_town", killed, [], 0, 25, None)
    assert held is not None and held["keyHeld"] is True, "a confirmed Balbala kill gives the key"
    chaos = next_trial(shipped, "G3_5", {}, [{"area": "G2_13", "entered": 10}], 2, 33, None)
    assert chaos is not None and (chaos["keyHere"], chaos["keyHeld"]) == (True, None), "Xyclucian drops the Ultimatum in the Chimeral Wetlands"


def test_projection_adds_the_baselines_remaining_splits_made_worse():
    from poe2agent.companion.views import PROJECTION_FACTOR, project_act

    zones = [
        {"area": "A", "status": "done", "seconds": 110, "best": 100, "record": 90},
        {"area": "B", "status": "done", "seconds": 330, "best": 300, "record": 280},
        {"area": "C", "status": "current", "seconds": 50, "best": 200, "record": 180},
        {"area": "D", "status": "todo", "seconds": None, "best": 400, "record": 350},
        {"area": "E", "status": "todo", "seconds": None, "best": None, "record": 250},
        {"area": "F", "status": "todo", "seconds": None, "best": None, "record": None},
    ]
    assert PROJECTION_FACTOR == 1.2
    result = project_act(zones, 600)
    remaining = (200 - 50) + 400 + 250  # what is left of C, D, and E from the records
    assert result["remaining"] == remaining
    assert result["eta"] == 600 + remaining * 1.2
    assert result["ratio"] == (110 + 330) / (100 + 300)
    assert abs(result["pace"] - (600 + remaining * 1.1)) < 1e-9
    assert (result["fallback"], result["unknown"]) == (["E"], ["F"])
    slow = project_act([{**zones[2], "seconds": 260}], 900, factor=1.0)
    assert slow["eta"] == 900 and slow["pace"] is None, "past the baseline's time in the current zone adds nothing; no finished zones, no pace"


def test_projection_of_the_run_counts_later_acts(tmp_path):
    from poe2agent.companion.views import projection

    content = Content()
    companion = make(tmp_path, content, [])
    tracker = companion.tracker
    _runs(tracker, [
        (1, "Stormweaver", "finished", [("G1_1", 0, 1000), ("G2_1", 1000, 3000), ("G3_1", 3000, 3010)]),
        (2, "Chronomancer", "active", [("G1_1", 5000, 6200), ("G2_1", 6200, None)]),
    ])
    tracker.history_version += 1
    zones = [{"area": "G2_1", "status": "current", "seconds": 100, "best": 2000, "record": 2000}]
    run = tracker.run(2)
    result = projection(tracker, content, run, "G2_1", {"zones": zones}, 100, 1300, {})
    assert result is not None
    assert result["act"]["eta"] == 100 + 1900 * 1.2 and result["act"]["baseline"] == 2000
    # Acts III and IV have no finished baseline and no records: left out, counted. The interludes
    # have no route, so they are not part of the way through the campaign at all.
    assert result["run"]["eta"] == 1200 + result["act"]["eta"] and result["run"]["missing"] == 2 and result["run"]["partial"] is True
    assert result["run"]["fallbackActs"] == []
    assert result["run"]["baseline"] is None, "no run total while an act has no baseline"


def test_glance_fixtures_have_the_shape_the_server_produces():
    def state(name):
        return json.loads((WEB_DIR / "fixtures" / f"{name}.json").read_text(encoding="utf-8"))["state"]

    quiet = state("nothing-extra")
    assert not [item for item in quiet["upgrades"]["items"] if item["here"]] and not [b for b in quiet["sideBosses"] if b["here"]]
    under = state("under-level")
    assert under["run"]["levelState"] == "under" and under["run"]["levelGap"] > 0 and under["levelling"]["rating"] == "good"
    for name in ("upgrades", "nothing-extra", "under-level"):
        doc = state(name)
        assert set(doc["exits"]) == {"found", "total", "locked", "items"} and all("kind" in item for item in doc["upgrades"]["items"]), name
