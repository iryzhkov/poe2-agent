"""Campaign companion: going back for a missed upgrade, coaching after an act, the act boss's prep
line, and boss defeats backfilled from an older log. Every log line here is synthetic: the character
is ExampleSorceress and no line comes from a real player."""

from __future__ import annotations

from poe2agent.companion.content import DEFAULT_ZONE_SECONDS, Content
from poe2agent.companion.plan import _check_rows
from poe2agent.companion.views import (
    COACH_MIN_LOSS,
    GO_BACK_SHARE,
    GO_BACK_TRAVEL_SECONDS,
    boss_prep,
    coach_reasons,
    coach_tip,
    coaching,
    compact_report,
    go_back,
    live_state,
    run_report,
    waypoint_path,
)
from test_companion_campaign_signals import HERO, SHIPPED, begun, companion_for, notes_before_1_0
from test_companion_summary import two_runs


def deshar_run():
    """Act II played past the Spires of Deshar without the Sisters of Garukhan shrine (the shape of a
    real miss, with made-up times), then back in the caravan."""
    log = begun()
    log.zone("G2_town", 16).zone("G2_8", 28).zone("G2_9_1", 28).zone("G2_9_2", 29)
    log.zone("G2_13", 22, stay=120).zone("G2_12", 30).zone("G2_town", 30)
    return log


def test_a_missed_upgrade_says_what_going_back_costs_in_town_only(tmp_path):
    companion = companion_for(tmp_path, deshar_run())
    tracker = companion.tracker
    town = live_state(tracker, SHIPPED, now=tracker.entered + 5)
    assert town["mode"] == "items"
    sisters = next(item for item in town["goBack"] if item["name"] == "Sisters of Garukhan")
    assert sisters["upgrade"] == "+10% lightning res" and sisters["zoneName"] == "The Spires of Deshar"
    assert sisters["waypoint"] == "G2_9_2" and sisters["through"] == [], "the Spires have their own waypoint"
    # The run's own two minutes in the Spires: the travel, then half the zone.
    assert sisters["seconds"] == GO_BACK_TRAVEL_SECONDS + GO_BACK_SHARE * 120 and sisters["source"] == "your times"
    assert sisters["words"] == "Worth it? ≈2 min via the Spires of Deshar waypoint"
    assert all(item["name"] != "Trial of the Sekhemas" for item in town["goBack"]), "trials have their own card"

    companion = companion_for(tmp_path / "field", deshar_run().zone("G2_12", 30))
    field = live_state(companion.tracker, SHIPPED, now=companion.tracker.entered + 5)
    assert field["mode"] == "field" and field["goBack"] == [], "never on the field glance"


def test_go_back_walks_from_the_nearest_waypoint_and_skips_what_cannot_be_redone():
    content = Content()
    # A zone without a waypoint is reached from the zone before it that has one.
    waypoint, walk = waypoint_path(content, "G2_9_2")
    assert (waypoint, walk) == ("G2_9_2", [])
    item = {"name": "Sisters of Garukhan", "zone": "G2_9_2", "status": "missed", "upgrade": "+10% lightning res"}
    unknown = go_back(content, [item], {})
    assert unknown[0]["source"] == "default" and unknown[0]["seconds"] == round(GO_BACK_TRAVEL_SECONDS + GO_BACK_SHARE * DEFAULT_ZONE_SECONDS)
    assert go_back(content, [{**item, "status": "open"}], {}) == [], "only missed upgrades"
    content.side_boss("Sisters of Garukhan")["collectLater"] = False
    assert go_back(content, [item], {}) == [], "the notes say it cannot be collected later"


def test_the_act_card_offers_the_trip_back_for_the_act_it_closes(tmp_path):
    companion = companion_for(tmp_path, deshar_run().zone("G3_1", 33))
    tracker = companion.tracker
    card = live_state(tracker, SHIPPED, now=tracker.entered + 5)["lastAct"]
    assert card is not None and card["act"] == "Act 2"
    sisters = next(item for item in card["goBack"] if item["name"] == "Sisters of Garukhan")
    assert sisters["words"] == "Worth it? ≈2 min via the Spires of Deshar waypoint"


def test_end_of_act_coaching_names_where_time_went_and_why(tmp_path):
    content, companion = two_runs(tmp_path)
    tracker = companion.tracker
    card = live_state(tracker, content, now=tracker.entered + 10)["lastAct"]
    top = card["coaching"][0]
    assert top["area"] == "G1_2" and top["lost"] == 60 and top["reasons"] == ["1 death"] and top["town"] is False
    report = run_report(tracker, content, tracker.active_run()["id"])
    act1 = next(split for split in report["splits"] if split["act"] == "Act 1")
    assert [item["area"] for item in act1["coaching"]] == [item["area"] for item in card["coaching"]]
    # One evidence logic: the agent's report names the same zone with the same evidence.
    difference = compact_report(report, content, act=1)["differences"][0]
    assert difference["area"] == "G1_2" and difference["evidence"] == {"deaths": 1}


def test_coaching_reasons_tips_and_long_town_trips():
    row = {"reentries": 2, "deaths": 0, "underLevelled": True, "charLevel": 20, "areaLevel": 25, "afkSeconds": 95, "resumes": 0}
    assert coach_reasons(row) == ["2 re-entries", "under-levelled (20 in a level 25 zone)", "AFK 1:35"]
    zone = {"tips": ["Blue packs are good XP.", "Cap lightning resistance."], "layout": {"exit": {"rule": "boss opposite the entrance"}}}
    assert coach_tip(zone, {"reentries": 2}) == "Boss opposite the entrance", "lost the way: the way out"
    assert coach_tip(zone, {"deaths": 1}) == "Cap lightning resistance."
    assert coach_tip(zone, {}) == "Blue packs are good XP."
    assert coach_tip({}, {}) is None
    towns = {"Act 2": {"seconds": 400.0, "trips": 6}}
    calm = coaching(SHIPPED, [], "Act 2", towns, {"Act 2": {"seconds": 400.0 - COACH_MIN_LOSS, "trips": 6}})
    assert calm == [], "a town no slower than the baseline says nothing"
    long = coaching(SHIPPED, [], "Act 2", towns, {"Act 2": {"seconds": 250.0, "trips": 4}})
    assert long == [
        {"area": "G2_town", "zoneName": "The Ardura Caravan", "seconds": 400, "baseline": 250, "lost": 150, "reasons": ["long town trips (6 vs 4)"], "tip": None, "town": True}
    ]


def test_boss_prep_says_only_what_the_notes_source_against_the_build_check():
    check = {"level": 12, "verdict": "warn", "resist": "cold", "shortfall": 12}
    gap = boss_prep(SHIPPED, "G1_15", 12, {"check": check}, {})
    assert gap["state"] == "gap" and gap["words"] == "Count Geonor: cold −12% · boss target level 14, you're 12 · get cold res"
    # The one line read from a metre away leads with what to do, the figures follow; the level the boss
    # wants is named as the boss's target, apart from the zone level the level band shows.
    assert (gap["headline"], gap["detail"]) == ("Get cold resistance before Count Geonor", "now: cold −12% · boss target level 14, you're 12")
    ready = boss_prep(SHIPPED, "G1_15", 15, {"check": {**check, "shortfall": 0}}, {})
    assert (ready["state"], ready["words"]) == ("ready", "Count Geonor: ready · cold capped")
    assert (ready["headline"], ready["detail"]) == ("Ready for Count Geonor", "cold capped")
    # Per-element figures win over the weakest element: fire is short, cold is capped.
    mixed = boss_prep(SHIPPED, "G1_15", 15, {"check": {**check, "resist": "fire", "shortfall": 20, "resists": {"fire": 20, "cold": 0, "lightning": 5}}}, {})
    assert mixed["state"] == "ready"
    blind = boss_prep(SHIPPED, "G1_15", 15, None, {})
    assert (blind["state"], blind["words"]) == ("unknown", "Count Geonor: cold res matters · no build check")
    assert blind["headline"] == "Cold res matters for Count Geonor"
    danger = boss_prep(SHIPPED, "G1_15", 15, {"check": {**check, "shortfall": 0, "verdict": "danger", "danger": "EHP below the boss's hit"}}, {})
    assert danger["state"] == "gap" and "build check: EHP below the boss's hit" in danger["words"]
    # Unsourced bosses stay neutral, and nothing is said once the boss is beaten or far away.
    assert boss_prep(SHIPPED, "G3_17", 40, {"check": check}, {})["words"] == "Doryani: no prep notes"
    assert boss_prep(SHIPPED, "G4_11_2", 50, None, {})["state"] == "neutral"
    assert boss_prep(SHIPPED, "G1_15", 15, None, {"Count Geonor": {"confirmed": 1}}) is None
    assert boss_prep(SHIPPED, "G1_2", 15, None, {}) is None
    route = SHIPPED.act("G1_15")["route"]
    before = route[route.index("G1_15") - 1]
    assert boss_prep(SHIPPED, before, 15, None, {})["where"] == "before"
    assert boss_prep(SHIPPED, "G1_town", 15, None, {}) is None


def test_boss_prep_shows_in_the_boss_zone_of_a_live_run(tmp_path):
    companion = companion_for(tmp_path, begun().zone("G1_15", 15))
    state = live_state(companion.tracker, SHIPPED, now=companion.tracker.entered + 5)
    assert state["bossPrep"]["boss"] == "Count Geonor"


def test_check_rows_keep_valid_per_element_resists_only():
    base = {"level": 10, "verdict": "ok", "resist": "cold", "shortfall": 0}
    kept = _check_rows([{**base, "resists": {"fire": 0, "cold": 0, "lightning": 4.5}}])
    assert kept[0]["resists"] == {"fire": 0, "cold": 0, "lightning": 4.5}
    dropped = _check_rows([{**base, "resists": {"fire": -1}}, {**base, "level": 11, "resists": {"wind": 3}}])
    assert ["resists" in row for row in dropped] == [False, False] and len(dropped) == 2


TAVAKAI = "Tavakai: What... what have I done?"


def test_boss_defeats_in_an_older_log_are_backfilled_once(tmp_path):
    log = begun().zone("G4_10", 48).line(TAVAKAI).zone("G4_11_2", 50).line(TAVAKAI)
    notes = notes_before_1_0(tmp_path / "content")  # Tavakai ends the campaign only in the 0.5 notes
    companion = companion_for(tmp_path / "run", log, notes)
    tracker = companion.tracker
    run_id = tracker.active_run()["id"]
    # An older database: the lines were read before defeat lines were parsed.
    tracker.db.execute("update bosses set confirmed = null")
    tracker.db.execute("delete from meta where key = 'defeats_backfill'")
    assert live_state(tracker, notes, now=tracker.entered + 5)["campaign"] is None
    companion.backfill_defeats()
    row = tracker.db.execute("select area, confirmed from bosses where run_id = ? and name = 'Tavakai'", (run_id,)).fetchone()
    assert row["confirmed"] is not None and row["area"] == "G4_11_2", "only the line heard in the boss's zone counts"
    campaign = live_state(tracker, notes, now=tracker.entered + 5)["campaign"]
    assert campaign is not None and campaign["how"] == "boss"
    lines = (tmp_path / "run" / "Client.txt").read_text(encoding="utf-8").splitlines()
    assert tracker.backfill_defeats(lines, companion.speakers, companion.defeats, run_id) == 0, "never twice"
    tracker.set_boss(run_id, "Tavakai", "open")
    tracker.db.execute("delete from meta where key = 'defeats_backfill'")
    companion.backfill_defeats()
    again = tracker.db.execute("select confirmed from bosses where run_id = ? and name = 'Tavakai'", (run_id,)).fetchone()
    assert again["confirmed"] == 0, "the player's word wins over the backfill"
    assert HERO not in str(companion.defeats)
