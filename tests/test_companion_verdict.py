"""Campaign companion: the one verdict per zone (views.zone_verdict) that every surface of the page
shows: collect, farm here, farm at another zone, or push on; the levelling band's severity and gauge;
the next upgrade ahead; and the missed upgrades with their zones on the end-of-act card."""

import json

from poe2agent.companion.content import Content
from poe2agent.companion.server import WEB_DIR
from poe2agent.companion.views import _severity, level_ahead, zone_verdict

SHIPPED = Content()


def state(area, level=None, area_level=None, here=(), ahead=(), exits=None, uncertain=False):
    """A live state with what zone_verdict reads: the run's level against the zone, the act's upgrades
    (here: still to do in this zone; ahead: open further on the route) and the exits."""
    run = None
    if level is not None:
        gap = area_level - level if area_level else None
        run = {"level": level, "levelGap": gap, "identity": {"status": "uncertain" if uncertain else "known"}}
    items = [{"name": name, "upgrade": words, "kind": "passives", "zone": area, "zoneName": "Here", "here": True, "status": "here"} for name, words in here]
    items += [{"name": name, "upgrade": words, "kind": "spirit", "zone": zone, "zoneName": SHIPPED.zone_name(zone), "here": False, "status": "open"} for name, words, zone in ahead]
    return {
        "area": area,
        "areaLevel": area_level,
        "run": run,
        "levelAdvice": level_ahead(SHIPPED, area, level) if level and not uncertain else None,
        "upgrades": {"items": items},
        "exits": exits,
    }


def test_severity_bands_the_deficit():
    assert [_severity(gap) for gap in (None, -3, 0, 1, 2, 3, 4, 5, 9)] == ["none", "none", "none", "mild", "mild", "warn", "warn", "severe", "severe"]


def test_an_upgrade_here_is_the_verdict_and_the_level_band_still_says_farm():
    # Keth at level 18 (area 21): a levelling zone, the deficit large enough for the band.
    verdict = zone_verdict(SHIPPED, "G2_4_1", state("G2_4_1", 16, 21, here=[("Kabala", "+2 passives")]))
    assert (verdict["kind"], verdict["headline"], verdict["tone"]) == ("collect", "+2 passives", "todo")
    assert verdict["upgrade"] == {"upgrade": "+2 passives", "kind": "passives", "name": "Kabala", "more": 0}
    level = verdict["level"]
    assert level is not None and (level["kind"], level["words"], level["severity"], level["gap"]) == ("farm-here", "Farm here", "severe", 5)
    assert verdict["band"] is True and level["level"] == 16 and level["target"] > 16


def test_under_level_with_a_levelling_zone_ahead_is_farm_at_that_zone():
    verdict = zone_verdict(SHIPPED, "G2_5_1", state("G2_5_1", 15, 21, exits={"found": 0, "total": 1}))
    assert (verdict["kind"], verdict["headline"], verdict["tone"]) == ("farm-at", "Push on · farm at Keth", "bad"), "a later zone's advice leads with this zone's action"
    assert verdict["level"]["words"] == "Farm at Keth"
    # "in 2 zones": "ahead" is kept for doing well (pace, level), never for distance.
    assert verdict["level"]["detail"] == "in 2 zones" and verdict["level"]["target"] == 21


def test_no_good_xp_zone_left_is_farm_here():
    verdict = zone_verdict(SHIPPED, "G2_9_1", state("G2_9_1", 22, 29))
    assert (verdict["kind"], verdict["headline"]) == ("farm-here", "Farm here")
    assert verdict["level"]["detail"] == "last XP before Dreadnought" and verdict["level"]["farmTo"] == 26


def test_last_good_xp_while_on_level_is_an_amber_farm_here():
    verdict = zone_verdict(SHIPPED, "G2_4_1", state("G2_4_1", 21, 21))
    level = verdict["level"]
    assert (verdict["kind"], verdict["tone"], verdict["band"]) == ("farm-here", "todo", True)
    assert level["severity"] == "none" and level["target"] == 25 and "Deshar" in level["detail"]


def test_quiet_zones_push_on_and_say_how_many_exits_and_where_the_next_upgrade_is():
    # The Bone Pits on level, Kabala's upgrade open in Keth two zones on (route: G2_5_2, G2_4_1).
    verdict = zone_verdict(SHIPPED, "G2_5_1", state("G2_5_1", 21, 21, ahead=[("Kabala", "+2 passives", "G2_4_1")], exits={"found": 0, "total": 1}))
    assert (verdict["kind"], verdict["headline"], verdict["tone"], verdict["level"], verdict["band"]) == ("push", "No upgrade · 1 exit", "calm", None, False)
    assert verdict["nextUpgrade"] == {"upgrade": "+2 passives", "kind": "spirit", "zone": "G2_4_1", "zoneName": "Keth", "distance": 2}
    done = zone_verdict(SHIPPED, "G2_5_1", state("G2_5_1", 21, 21, exits={"found": 1, "total": 1}))
    assert (done["headline"], done["nextUpgrade"]) == ("Push on", None)


def test_a_small_deficit_is_the_chip_only_and_three_levels_get_a_band():
    mild = zone_verdict(SHIPPED, "G2_5_1", state("G2_5_1", 19, 21))
    assert (mild["severity"], mild["level"], mild["band"]) == ("mild", None, False)
    warn = zone_verdict(SHIPPED, "G2_5_1", state("G2_5_1", 18, 21))
    assert (warn["severity"], warn["band"], warn["level"]["kind"]) == ("warn", True, "push")
    assert warn["kind"] == "push", "no levelling advice: the band says push on, the verdict agrees"


def test_an_uncertain_character_has_no_levelling_verdict():
    verdict = zone_verdict(SHIPPED, "G2_5_1", state("G2_5_1", 10, 21, uncertain=True))
    assert (verdict["severity"], verdict["level"], verdict["band"]) == ("none", None, False)


def test_fixtures_carry_the_verdict_the_server_computes():
    for name in ("upgrades", "levelling-ahead", "levelling-last", "under-level", "nothing-extra", "jungle-locked"):
        doc = json.loads((WEB_DIR / "fixtures" / f"{name}.json").read_text(encoding="utf-8"))["state"]
        assert doc["verdict"] == zone_verdict(SHIPPED, doc["area"], doc), name
    card = json.loads((WEB_DIR / "fixtures" / "act-done.json").read_text(encoding="utf-8"))["state"]["lastAct"]
    assert sorted(item["upgrade"] for item in card["missedWhere"]) == sorted(card["missed"]) and all(item["zoneName"] for item in card["missedWhere"])
