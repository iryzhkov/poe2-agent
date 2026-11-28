"""Campaign companion: zones with more than one permanent upgrade (the Halls of the Dead's three
Hinekora totem tests and Yama). Each test is its own content entry, so the log's rewards tick them one
by one, and the verdict counts how many are left. On synthetic logs with the shipped content."""

import json

from poe2agent.companion.content import Content, upgrade_kind
from poe2agent.companion.server import WEB_DIR
from poe2agent.companion.views import live_state, reward_matches, zone_upgrade_count, zone_verdict
from test_companion import info, make, zone

SHIPPED = Content()
TESTS = ["Tawhoa's Test (Hinekora totem)", "Tasalio's Test (Hinekora totem)", "Ngamahu's Test (Hinekora totem)"]


def halls(tmp_path, *rewards):
    """A run from Kingsmarch to the Halls of the Dead at level 45, with these reward lines announced
    there a minute apart."""
    lines = [zone(0, "G1_1", 1), info(0, ": Hero (Sorceress) is now level 2", 30), zone(1, "G4_town", 45), info(1, ": Hero (Sorceress) is now level 45", 30)]
    lines += [zone(3, "G4_4_1", SHIPPED.area_level("G4_4_1")), zone(8, "G4_4_2", SHIPPED.area_level("G4_4_2"))]
    lines += [info(10 + minute, f": Hero has received {words}.") for minute, words in enumerate(rewards)]
    return make(tmp_path, SHIPPED, lines)


def test_the_halls_of_the_dead_hold_three_separate_tests_and_yama():
    act = SHIPPED.act("G4_4_2")
    here = [boss for boss in act["sideBosses"] if boss.get("upgrade") and SHIPPED.canonical(boss["zone"]) == "G4_4_2"]
    assert [boss["name"] for boss in here] == [*TESTS, "Yama, the White"]
    assert [upgrade_kind(boss) for boss in here] == ["boon", "boon", "boon", "passives"]
    assert SHIPPED.problems() == []


def test_each_tattoo_the_log_announces_ticks_its_own_test(tmp_path):
    companion = halls(
        tmp_path,
        "+5% to [Resistances|Fire Resistance]",
        "+5 to [Strength|Strength]",
        "+5% to [Resistances|Cold Resistance]",
    )
    tracker = companion.tracker
    run_id = tracker.active_run()["id"]
    matches = reward_matches(SHIPPED, tracker.rewards(run_id), tracker.visits(run_id))
    assert {name: (row["kind"], row["how"]) for name, row in matches.items() if name in TESTS} == {
        TESTS[0]: ("fire", "zone"),
        TESTS[1]: ("boon", "zone"),
        TESTS[2]: ("cold", "zone"),
    }
    assert "Yama, the White" not in matches, "a resistance or an attribute is never Yama's points"


def test_the_verdict_counts_the_upgrades_left_in_the_zone(tmp_path):
    companion = halls(tmp_path, "+5% to [Resistances|Lightning Resistance]")
    state = live_state(companion.tracker, SHIPPED, now=companion.tracker.entered + 60)
    verdict = state["verdict"]
    assert (verdict["kind"], verdict["headline"], verdict["tone"]) == ("collect", "3 of 4 left", "todo")
    several = verdict["several"]
    assert (several["total"], several["left"]) == (4, 3)
    assert [(item["name"], item["status"]) for item in several["items"]] == [(TESTS[0], "done"), (TESTS[1], "todo"), (TESTS[2], "todo"), ("Yama, the White", "todo")]


def test_a_zone_with_one_upgrade_or_none_reads_as_before():
    one = {"name": "Kabala", "upgrade": "+2 passives", "kind": "passives", "status": "here"}
    assert zone_upgrade_count([]) is None and zone_upgrade_count([one]) is None
    two = zone_upgrade_count([one, {**one, "name": "Altar", "status": "here"}])
    assert (two["total"], two["left"], two["words"]) == (2, 2, "2 upgrades")
    missed = zone_upgrade_count([one, {**one, "name": "Altar", "status": "missed"}, {**one, "name": "Shrine", "status": "done"}])
    assert (missed["left"], missed["words"], [item["status"] for item in missed["items"]]) == (1, "1 of 3 left", ["todo", "missed", "done"])


def test_the_halls_fixture_carries_the_verdict_the_server_computes():
    doc = json.loads((WEB_DIR / "fixtures" / "halls-of-the-dead.json").read_text(encoding="utf-8"))["state"]
    assert doc["verdict"] == zone_verdict(SHIPPED, doc["area"], doc)
    assert doc["verdict"]["several"]["words"] == "3 of 4 left"
