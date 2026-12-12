"""Campaign companion: the permanent upgrades panel and the quest passive points behind it, on
synthetic logs and the shipped content."""

import json
from pathlib import Path

from starlette.testclient import TestClient

from poe2agent.companion.content import Content, quest_points
from poe2agent.companion.server import WEB_DIR, create_app
from poe2agent.companion.views import live_state, permanent_upgrades, snapshot
from test_companion import info, make, zone

ACT1 = """
act: 1
title: Act I
town: G1_town
route: [G1_1, G1_2, G1_3]
sideBosses:
  - {id: lute, name: The Lute, zone: G1_2, reward: "+2 Passive Skill Points and 2 Weapon Set Passive Skill Points", upgrade: +2 passives, passives: 2, verdict: must, detect: manual}
  - {id: rust-king, name: The Rust King, zone: G1_3, reward: "+10% Fire Resistance", upgrade: +10% fire res, verdict: must}
  - {id: cave, name: Cave Gem, zone: G1_9, reward: gem, verdict: skip, gems: [{type: skill}]}
  - {id: trial, name: The Trial, zone: G1_9, reward: two ascendancy points, upgrade: +2 ascendancy, ascendancy: 2, verdict: must, detect: manual}
zones:
  G1_1: {name: The Riverbank}
  G1_2: {name: Clearfell}
  G1_3: {name: The Red Vale, bosses: [The Rust King]}
  G1_9: {name: The Trial Cave}
"""

ACT2 = """
act: 2
title: Act II
town: G2_town
route: [G2_1]
sideBosses:
  - {id: book, name: The Book, zone: G2_1, reward: a Book of Specialisation, upgrade: +2 passives, verdict: must, detect: manual}
zones:
  G2_1: {name: Vastiri Outskirts}
"""

UPGRADE_KEYS = {"act", "items", "done", "open", "missed", "total", "earlier", "earlierMissing", "ascendancy"}
ITEM_KEYS = {"name", "upgrade", "kind", "reward", "zone", "zoneName", "here", "status", "progress", "manual", "auto", "verdict", "confidence", "options", "pick", "choice"}


def two_acts(tmp_path: Path) -> Content:
    folder = tmp_path / "content"
    folder.mkdir()
    (folder / "act1.yaml").write_text(ACT1)
    (folder / "act2.yaml").write_text(ACT2)
    return Content(folder)


def allocate(minute: int, *nodes: str) -> list[str]:
    return [info(minute, f"Successfully allocated passive skill id: {node}, name: {node}") for node in nodes]


def test_quest_points_read_the_passives_field_and_every_book_wording():
    assert quest_points({"passives": 2, "reward": "anything"}) == (2, 2), "the content's own number wins"
    assert quest_points({"reward": "+2 Weapon Set Passive Skill Points"}) == (2, 2), "weapon set rewards give shared points too"
    assert quest_points({"reward": "Book of Specialisation"}) == (2, 2)
    assert quest_points({"reward": "a Book of Specialization (US spelling)"}) == (2, 2)
    assert quest_points({"reward": "+1 skill point"}) == (1, 0)
    assert quest_points({"reward": "2 Ascendancy Passive Skill Points"}) == (0, 0), "ascendancy points are not tree points"
    assert quest_points({"reward": "+30 Spirit"}) == (0, 0)


def test_upgrades_in_the_current_act_are_done_here_open_or_missed(tmp_path):
    content = two_acts(tmp_path)
    lines = [zone(0, "G1_1", 1), info(1, ": Hero (Sorceress) is now level 4"), zone(2, "G1_2", 2), zone(4, "G1_3", 3), info(5, "The Rust King: Rust!")]
    companion = make(tmp_path, content, lines)
    state = live_state(companion.tracker, content, now=companion.tracker.entered + 10)
    ups = state["upgrades"]
    assert set(ups) == UPGRADE_KEYS
    assert all(set(item) == ITEM_KEYS for item in ups["items"])
    status = {item["name"]: item["status"] for item in ups["items"]}
    assert status == {"The Lute": "missed", "The Rust King": "done", "The Trial": "open"}, "gem-only objectives are not upgrades"
    assert (ups["act"], ups["done"], ups["total"], ups["earlier"]) == ("Act I", 1, 3, [])
    lute = next(item for item in ups["items"] if item["name"] == "The Lute")
    assert (lute["upgrade"], lute["zoneName"], lute["manual"], lute["here"]) == ("+2 passives", "Clearfell", True, False)

    companion.tracker.area = "G1_2"
    here = live_state(companion.tracker, content, now=companion.tracker.entered + 10)["upgrades"]
    assert next(item for item in here["items"] if item["name"] == "The Lute")["status"] == "here"
    companion.tracker.area = "G1_3"

    points = state["run"]["passivePoints"]
    assert (points["earned"], points["weaponSet"]["earned"]) == (3, 0)
    with TestClient(create_app(companion)) as client:
        assert client.post("/api/bosses", json={"name": "The Lute", "status": "confirmed"}).json() == {"ok": True}
        state = client.get("/api/state").json()
        assert next(item for item in state["upgrades"]["items"] if item["name"] == "The Lute")["status"] == "done"
        points = state["run"]["passivePoints"]
        assert (points["earned"], points["unspent"], points["weaponSet"]["earned"]) == (5, 5, 2), "confirmed on the panel, both pools count"
        client.post("/api/bosses", json={"name": "The Lute", "status": "open"})
        state = client.get("/api/state").json()
        assert next(item for item in state["upgrades"]["items"] if item["name"] == "The Lute")["status"] == "missed", "a tap takes it back"
    compact = snapshot(companion.tracker, content, now=companion.tracker.entered + 10, detail="compact")["upgrades"]
    assert compact["act"] == "Act I" and compact["earlier"] == []
    assert compact["items"][0] == {"name": "The Lute", "upgrade": "+2 passives", "zoneName": "Clearfell", "status": "missed"}


def test_earlier_acts_keep_what_is_missing_and_confirming_balances_the_points(tmp_path):
    content = two_acts(tmp_path)
    lines = [
        zone(0, "G1_1", 1),
        info(1, ": Hero (Sorceress) is now level 5"),  # 4 points from levels
        *allocate(2, "a", "b", "c", "d", "e", "f"),  # 6 shared nodes: two more than the levels give
        zone(3, "G1_9", 4),
        *allocate(4, "AscendancySorceress1Small1", "AscendancySorceress1Small2"),
        zone(6, "G2_1", 16),
    ]
    companion = make(tmp_path, content, lines)
    tracker = companion.tracker
    state = live_state(tracker, content, now=tracker.entered + 10)
    ups = state["upgrades"]
    assert ups["act"] == "Act II" and ups["ascendancy"] == 2
    assert [(item["name"], item["status"]) for item in ups["items"]] == [("The Book", "here")]
    assert [group["act"] for group in ups["earlier"]] == ["Act I"]
    assert {item["name"]: item["status"] for item in ups["earlier"][0]["items"]} == {"The Lute": "missed", "The Rust King": "missed"}, (
        "the trial counts as done from the ascendancy nodes in the log"
    )
    points = state["run"]["passivePoints"]
    assert (points["earned"], points["spent"], points["unconfirmed"], points["assumed"], points["unspent"], points["overspent"]) == (4, 6, 2, 2, 0, 0), (
        "the lute left behind in Act I explains the two extra nodes; ascendancy nodes cost nothing"
    )

    run_id = state["run"]["id"]
    tracker.set_boss(run_id, "The Lute", "confirmed")
    tracker.set_boss(run_id, "The Book", "confirmed")
    state = live_state(tracker, content, now=tracker.entered + 10)
    points = state["run"]["passivePoints"]
    assert (points["earned"], points["unspent"], points["overspent"]) == (8, 2, 0), "confirmed rewards count, and points to spend come back"
    assert (points["weaponSet"]["earned"], points["weaponSet"]["unspent"]) == (4, 4)
    assert [item["name"] for item in state["upgrades"]["earlier"][0]["items"]] == ["The Rust King"]

    tracker.set_boss(run_id, "The Trial", "open")
    names = [item["name"] for item in live_state(tracker, content, now=tracker.entered + 10)["upgrades"]["earlier"][0]["items"]]
    assert names == ["The Rust King", "The Trial"], "the player's word wins over the ascendancy nodes"


def counts_add_up(ups: dict) -> None:
    """The act's counts are one set: done, open and missed are this act's items and add up to its
    total (the footer's "done of total this act"); earlier acts are a separate count."""
    status = [item["status"] for item in ups["items"]]
    assert ups["done"] + ups["open"] + ups["missed"] == ups["total"] == len(ups["items"])
    assert (ups["done"], ups["open"], ups["missed"]) == (status.count("done"), status.count("open") + status.count("here"), status.count("missed"))
    assert ups["earlierMissing"] == sum(len(group["items"]) for group in ups["earlier"])


def test_open_and_missed_count_this_act_only_and_add_up_to_its_total(tmp_path):
    content = two_acts(tmp_path)
    # Act I's Lute and Rust King left behind, then Act II, where the Book is here.
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), info(1, ": Hero (Sorceress) is now level 5"), zone(3, "G2_1", 16)])
    ups = live_state(companion.tracker, content, now=companion.tracker.entered + 10)["upgrades"]
    counts_add_up(ups)
    assert (ups["act"], ups["done"], ups["open"], ups["missed"], ups["total"]) == ("Act II", 0, 1, 0, 1)
    assert ups["earlierMissing"] == 3, "Act I's three are counted apart, never as this act's missed"
    in_act_one = permanent_upgrades(content, "G1_3", {}, [{"area": area, "entered": t} for t, area in enumerate(["G1_1", "G1_2", "G1_3"])])
    assert in_act_one is not None
    counts_add_up(in_act_one)
    assert (in_act_one["done"], in_act_one["open"], in_act_one["missed"], in_act_one["earlierMissing"]) == (0, 2, 1, 0)


def test_every_example_fixture_counts_one_set_of_upgrades():
    for path in sorted((WEB_DIR / "fixtures").glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        ups = (data.get("state") or {}).get("upgrades") if isinstance(data, dict) else None
        if ups:
            assert set(ups) >= UPGRADE_KEYS, path.name
            counts_add_up(ups)


def test_no_upgrades_outside_the_acts_and_nothing_known_without_a_run(tmp_path):
    content = two_acts(tmp_path)
    assert permanent_upgrades(content, "MapHideout", {}, []) is None
    town = permanent_upgrades(content, "G1_town", {}, [])
    assert town is not None and town["act"] == "Act I", "towns belong to their act"
    fresh = permanent_upgrades(content, "G1_2", {}, [])
    assert fresh is not None and [item["status"] for item in fresh["items"]] == ["here", "open", "open"]


def test_shipped_upgrades_add_up_to_the_campaign_points():
    shipped = Content()
    entries = [(act, boss) for act in shipped.acts for boss in act["sideBosses"] if boss.get("upgrade")]
    assert all(shipped.zone(boss["zone"]) or shipped.zone_name(boss["zone"]) != boss["zone"] for _, boss in entries)
    campaign = sum(quest_points(boss)[0] for act, boss in entries if act["act"] <= 4)
    later = sum(quest_points(boss)[0] for act, boss in entries if act["act"] in (5, 6))
    interludes = sum(quest_points(boss)[0] for act, boss in entries if act["act"] == 7)
    assert (campaign, later, interludes) == (16, 8, 8), "poe2db: 4 points per act, 8 in Acts V and VI (1.0), 8 in the 0.5 interludes"
    for act, boss in entries:
        if quest_points(boss) != (0, 0):
            assert boss["upgrade"] == f"+{boss['passives']} passives", boss["name"]
    def spirit(acts):
        return sum(int(boss["upgrade"].split()[0]) for act, boss in entries
                   if act["act"] in acts and boss["upgrade"].endswith(" spirit"))
    # 1.0 moved the last +40 from Lythara in the 0.5 interludes to the Gemcrust Skull in Act V.
    assert spirit(range(1, 7)) == 100, "1.0: 30 + 30 + 40 Spirit in Acts I to VI"
    assert spirit((7,)) == 40, "0.5: Lythara's +40 in the interludes"
    assert sum(boss.get("ascendancy", 0) for _, boss in entries) == 4, "two campaign trials"
    assert shipped.zone_name("P2_Town") == "The Khari Bazaar" and (shipped.act("P3_Town") or {}).get("title") == "Interludes"


def test_upgrades_fixture_has_the_shape_the_server_produces():
    state = json.loads((WEB_DIR / "fixtures" / "upgrades.json").read_text(encoding="utf-8"))["state"]
    ups = state["upgrades"]
    assert set(ups) == UPGRADE_KEYS
    items = ups["items"] + [item for group in ups["earlier"] for item in group["items"]]
    assert all(set(item) == ITEM_KEYS for item in items)
    assert {item["status"] for item in ups["items"]} == {"done", "here", "open", "missed"}, "the example shows every state"
    assert ups["earlier"], "and something missed in an earlier act"
