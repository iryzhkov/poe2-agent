"""Campaign companion: levelling advice from the route ahead (views.level_ahead), on a small synthetic
campaign with its own area levels and on the shipped content."""

from pathlib import Path

from poe2agent.companion.content import Content
from poe2agent.companion.views import live_state, level_ahead, snapshot
from test_companion import info, make, zone

GOOD = "levelling: {rating: good, reason: dense packs, sources: [https://a.example/one, https://b.example/two]}"

ACT1 = f"""
act: 1
title: Act I
town: G1_town
route: [G1_1, G1_2, G1_3, G1_4, G1_5, G1_6]
sideBosses: []
zones:
  G1_1: {{name: Shore}}
  G1_2: {{name: Woods, {GOOD}}}
  G1_3: {{name: Vale}}
  G1_4: {{name: Crypt}}
  G1_5: {{name: Hollow, {GOOD}}}
  G1_6: {{name: Manor}}
"""

ACT2 = """
act: 2
title: Act II
town: G2_town
route: [G2_1, G2_2]
sideBosses: []
zones:
  G2_1: {name: Desert}
  G2_2: {name: Ship}
"""

LEVELS = """
patch: test
levels:
  G1_1: 1
  G1_2: 4
  G1_3: 5
  G1_4: 10
  G1_5: 11
  G1_6: 13
  G2_1: 20
  G2_2: 22
"""


def campaign(tmp_path: Path, levels: str = LEVELS) -> Content:
    folder = tmp_path / "content"
    folder.mkdir()
    (folder / "act1.yaml").write_text(ACT1)
    (folder / "act2.yaml").write_text(ACT2)
    (folder / "area-levels.yaml").write_text(levels)
    return Content(folder)


def test_route_runs_through_every_act_in_order_with_area_levels(tmp_path):
    content = campaign(tmp_path)
    assert [zone_id for _act, zone_id in content.full_route()] == ["G1_1", "G1_2", "G1_3", "G1_4", "G1_5", "G1_6", "G2_1", "G2_2"]
    assert content.area_level("G1_4") == 10 and content.area_level("G1_town") is None and content.area_level(None) is None
    assert not [line for line in content.problems() if "area level" in line]


def test_a_zone_without_an_area_level_is_a_problem(tmp_path):
    content = campaign(tmp_path, LEVELS.replace("  G1_3: 5\n", ""))
    assert "act1.yaml zone G1_3: no area level in area-levels.yaml" in content.problems()


def test_last_good_xp_before_a_stretch_that_would_leave_the_character_under(tmp_path):
    content = campaign(tmp_path)
    # In Woods (4) at level 4: Vale (5) is fine, Crypt (10) would be 6 under before the next levelling zone.
    advice = level_ahead(content, "G1_2", 4)
    assert advice == {
        "kind": "last", "zone": "G1_4", "zoneName": "Crypt", "areaLevel": 10, "farmTo": 7,
        "title": "Last good XP before Crypt", "detail": "farm to ~7",
    }, "farm to the level that is no longer under (10 - 3), within what Woods still gives full experience at"
    assert level_ahead(content, "G1_2", 7) is None, "at level 7 nothing before Hollow is under: quiet"
    # Hollow (11) is the last levelling zone: the look-ahead runs to the next act's first zone (20).
    hollow = level_ahead(content, "G1_5", 11)
    assert hollow is not None and (hollow["kind"], hollow["zoneName"]) == ("last", "Desert")
    assert hollow["farmTo"] == 14, "capped at 11 + 3 + 11 // 16: farming past that loses experience"


def test_under_level_with_a_levelling_zone_close_ahead_says_push_on(tmp_path):
    content = campaign(tmp_path)
    advice = level_ahead(content, "G1_3", 1)
    assert advice is not None and (advice["kind"], advice["zoneName"], advice["distance"]) == ("ahead", "Hollow", 2)
    assert advice["title"] == "Good XP in 2 zones: Hollow" and advice["detail"] == "push on and farm there"
    one = level_ahead(content, "G1_4", 5)
    assert one is not None and one["title"] == "Good XP in 1 zone: Hollow"
    assert level_ahead(content, "G1_4", 7) is None, "on level: quiet even with a levelling zone ahead"


def test_under_level_with_no_levelling_zone_before_the_act_boss_says_farm_here(tmp_path):
    content = campaign(tmp_path)
    advice = level_ahead(content, "G1_6", 5)
    assert advice is None, "the act's last zone has nothing ahead in its act"
    desert = level_ahead(content, "G2_1", 10)
    assert desert is not None and (desert["kind"], desert["zoneName"], desert["detail"]) == ("none", "Ship", "farm here")
    assert desert["title"] == "No good XP zone before Ship"


def test_no_advice_off_the_route_or_without_a_level(tmp_path):
    content = campaign(tmp_path)
    assert level_ahead(content, "G1_town", 3) is None
    assert level_ahead(content, "G1_2", None) is None
    assert level_ahead(content, None, 5) is None


def test_live_state_carries_the_advice(tmp_path):
    content = campaign(tmp_path)
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), info(1, ": Hero (Sorceress) is now level 4"), zone(2, "G1_2", 4)])
    now = companion.tracker.entered + 10
    state = live_state(companion.tracker, content, now=now)
    assert state["levelAdvice"]["kind"] == "last" and state["levelAdvice"]["zoneName"] == "Crypt"
    assert snapshot(companion.tracker, content, now=now, detail="compact")["levelAdvice"] == state["levelAdvice"]


def test_shipped_route_has_levels_and_tagged_zones_only():
    shipped = Content()
    assert shipped.problems() == []
    route = [zone_id for _act, zone_id in shipped.full_route()]
    assert route[0] == "G1_1" and all(shipped.area_level(zone_id) for zone_id in route)
    # Keth at level 21: Deshar (28) comes before Jungle Ruins, the next levelling zone.
    keth = level_ahead(shipped, "G2_4_1", 21)
    assert keth is not None and (keth["kind"], keth["zoneName"], keth["farmTo"]) == ("last", "Deshar", 25)
    # Sandswept Marsh under level: Jungle Ruins is next.
    marsh = level_ahead(shipped, "G3_1", 28)
    assert marsh is not None and (marsh["kind"], marsh["zoneName"], marsh["distance"]) == ("ahead", "Jungle Ruins", 1)
    # Path of Mourning under level: no levelling zone before Dreadnought.
    mourning = level_ahead(shipped, "G2_9_1", 22)
    assert mourning is not None and (mourning["kind"], mourning["zoneName"]) == ("none", "Dreadnought")
    # Only zones the act files tag count: advice never names an untagged zone as good XP.
    tagged = {zone_id for act in shipped.acts for zone_id, doc in act["zones"].items() if (doc or {}).get("levelling")}
    for zone_id in route:
        for level in range(1, 60, 3):
            advice = level_ahead(shipped, zone_id, level)
            if advice and advice["kind"] == "ahead":
                assert advice["zone"] in tagged
            if advice and advice["kind"] == "last":
                assert zone_id in tagged
