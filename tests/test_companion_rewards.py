"""Campaign companion: the permanent rewards the game announces in its log, matched to upgrades and
counted as quest passive points; samples are real lines from a 0.5.5 Client.txt."""

from starlette.testclient import TestClient

from poe2agent.companion.content import Content
from poe2agent.companion.logwatch import is_chat, parse_line
from poe2agent.companion.server import create_app
from poe2agent.companion.views import live_state, reward_matches
from test_companion import info, make, stamp, zone

REAL = {
    "2026/11/23 15:26:53 2947029297 3ef23348 [INFO Client 332] : You have received 2 Passive Skill Points.": ("passives", 2, None),
    "2026/11/23 15:26:53 2947029297 3ef23348 [INFO Client 332] : You have received 2 Weapon Set Passive Skill Points.": ("weaponSet", 2, None),
    "2026/11/26 22:46:28 3232610106 3ef23348 [INFO Client 328] : ExampleSorceress has received +30 to [Spirit|Spirit].": ("spirit", 30, "ExampleSorceress"),
    "2026/11/26 11:43:08 3192809165 3ef23348 [INFO Client 332] : ExampleSorceress has received +10% to [Resistances|Cold Resistance].": ("cold", 10, "ExampleSorceress"),
    "2026/11/27 11:59:06 3280169645 3ef23348 [INFO Client 352] : ExampleSorceress has received +10% to [Resistances|Fire Resistance].": ("fire", 10, "ExampleSorceress"),
    "2026/11/26 22:59:21 3233383142 3ef23348 [INFO Client 328] : ExampleSorceress has received +20 to maximum Life.": ("life", 20, "ExampleSorceress"),
    "2026/11/27 02:27:19 3245861331 3ef23348 [INFO Client 328] : ExampleSorceress has received +1 [Charm] Slot.": ("charm", 1, "ExampleSorceress"),
    "2026/11/27 02:27:19 3245861328 3ef23348 [INFO Client 328] : ExampleSorceress has received 30% increased [Charm] Effect Duration.": ("boon", 30, "ExampleSorceress"),
    "2026/11/27 11:07:40 3277083367 3ef23348 [INFO Client 352] : ExampleSorceress has received 25% increased [StunThreshold|Stun Threshold].": ("boon", 25, "ExampleSorceress"),
    "2026/11/27 11:46:07 3279390439 3ef23348 [INFO Client 352] The Trialmaster: Your merits are not without reward; approach the Altar and receive Chaos' blessing.": ("ascendancy", 2, None),
}


def test_real_reward_lines_parse_with_their_markup_removed():
    for line, (kind, amount, character) in REAL.items():
        event = parse_line(line)
        assert event is not None and event.kind == "reward", line
        assert (event.data["kind"], event.data["amount"], event.data["character"]) == (kind, amount, character), line
        assert "[" not in event.data["text"] and "|" not in event.data["text"]
        assert not is_chat(line), "a reward line is never chat"
    assert parse_line(next(iter(REAL)).replace("You have received 2", "You have received 1").replace("Points.", "Point.")).data["amount"] == 1
    assert parse_line(f"{stamp(1)} [INFO Client 1] : Hero has received +5% to [Resistances|Lightning Resistance].").data["kind"] == "lightning"
    assert parse_line(f"{stamp(1)} [INFO Client 1] : Hero has received 5% increased maximum Mana.").data["kind"] == "mana"
    chat = "2026/11/25 10:21:12 3101491442 3ef23348 [INFO Client 332] #ExamplePlayer: i have received a message saying a citadel was in the nearby"
    assert parse_line(chat) is None and is_chat(chat)
    assert parse_line("2026/11/26 23:44:13 3236075612 3ef23348 [INFO Client 328] Sekhema Asala: You received the death you deserved!") is None


def points(minute: int) -> list[str]:
    return [info(minute, ": You have received 2 Passive Skill Points."), info(minute, ": You have received 2 Weapon Set Passive Skill Points.")]


def test_announced_rewards_mark_upgrades_and_count_the_points(tmp_path):
    content = Content()
    lines = [
        zone(0, "G1_1", 1),
        info(1, ": Hero (Sorceress) is now level 4"),  # 3 points from levels
        zone(2, "G1_2", 2),
        info(3, ": Hero has received +10% to [Resistances|Cold Resistance]."),
        info(3, ": Friend has received +10% to [Resistances|Cold Resistance].", 30),  # a party member's
        zone(5, "G1_11", 10),
        *points(6),  # the Crowbell's book, read where it dropped
        zone(8, "G1_13_1", 12),
        zone(10, "G1_town", 15),
        *points(14),  # Una's Lute handed in in town, minutes later
    ]
    companion = make(tmp_path, content, lines)
    tracker = companion.tracker
    run_id = tracker.active_run()["id"]
    assert [row["kind"] for row in tracker.rewards(run_id)] == ["cold", "passives", "weaponSet", "passives", "weaponSet"], "not the friend's"
    matches = reward_matches(content, tracker.rewards(run_id), tracker.visits(run_id))
    assert {name: row["how"] for name, row in matches.items()} == {"Beira of the Rotten Pack": "zone", "The Crowbell": "zone", "Una's Lute": "act"}
    state = live_state(tracker, content, now=tracker.entered + 10)
    items = {item["name"]: item for item in state["upgrades"]["items"]}
    assert items["Beira of the Rotten Pack"]["status"] == "done" and items["Beira of the Rotten Pack"]["auto"] is True
    assert items["Una's Lute"]["status"] == "done" and items["The King in the Mists"]["status"] != "done", "no Spirit was announced"
    points_now = state["run"]["passivePoints"]
    assert (points_now["source"], points_now["earned"], points_now["unspent"], points_now["unconfirmed"]) == ("log", 3 + 4, 7, 0)
    assert points_now["weaponSet"]["earned"] == 4

    with TestClient(create_app(companion)) as client:
        client.post("/api/bosses", json={"name": "Una's Lute", "status": "open"})
        state = client.get("/api/state").json()
    items = {item["name"]: item for item in state["upgrades"]["items"]}
    assert items["Una's Lute"]["status"] != "done", "the player's tap wins over the log"
    assert state["run"]["passivePoints"]["earned"] == 7, "the announced points still count: they are the game's own"


def test_points_from_the_log_spill_into_the_weapon_sets(tmp_path):
    content = Content()
    allocate = [info(4, f"Successfully allocated passive skill id: n{index}, name: N{index}") for index in range(6)]
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), info(1, ": Hero (Sorceress) is now level 3"), *points(2), *allocate])
    state = live_state(companion.tracker, content, now=companion.tracker.entered + 10)
    figures = state["run"]["passivePoints"]
    # 2 from levels + 2 announced = 4 shared points for 6 nodes: two must be weapon set nodes.
    assert (figures["earned"], figures["spent"], figures["inferredWeaponSet"], figures["overspent"]) == (4, 4, 2, 0)
    assert figures["weaponSet"]["perSet"] == [1, 1] and figures["weaponSet"]["unspent"] == 1


def test_backfill_reads_rewards_from_the_part_of_the_log_already_read(tmp_path):
    content = Content()
    lines = [zone(0, "G1_1", 1), zone(2, "G1_2", 2), info(3, ": Hero has received +10% to [Resistances|Cold Resistance]."), zone(5, "G1_4", 4)]
    companion = make(tmp_path, content, lines)
    tracker = companion.tracker
    run_id = tracker.active_run()["id"]
    assert len(tracker.rewards(run_id)) == 1
    # As on a database from before rewards were parsed: none stored, the offset past them.
    tracker.db.execute("delete from rewards")
    tracker.db.execute("delete from meta where key = 'rewards_backfill'")
    companion.backfill_rewards()
    rows = tracker.rewards(run_id)
    assert [(row["kind"], row["area"]) for row in rows] == [("cold", "G1_2")], "the zone whose visit was open"
    assert tracker.backfill_rewards((tmp_path / "Client.txt").read_text(encoding="utf-8").splitlines()) == 0, "never twice"
    tracker.db.execute("delete from rewards")
    companion.backfill_rewards()
    assert tracker.rewards(run_id) == [], "once per database"
