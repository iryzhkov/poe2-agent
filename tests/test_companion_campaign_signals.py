"""Campaign companion: choice upgrades, defeat lines, the known campaign's end, drop objectives,
round trips and content the notes do not know yet. Every log line here is synthetic: the character
is ExampleSorceress and no line comes from a real player."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from starlette.testclient import TestClient

from poe2agent.companion.content import CONTENT_DIR, Content, option_for, pick_words
from poe2agent.companion.logwatch import is_chat, parse_line
from poe2agent.companion.server import Companion, create_app
from poe2agent.companion.views import UNRECOGNISED, live_state, reward_matches, run_report

HERO = "ExampleSorceress"
START = dt.datetime(2026, 11, 24, 10, 0, 0)
SHIPPED = Content()


class Log:
    """A synthetic Client.txt, one line every few seconds."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.seconds = 0

    def line(self, text: str, level: str = "INFO", gap: int = 20) -> Log:
        self.seconds += gap
        when = (START + dt.timedelta(seconds=self.seconds)).strftime("%Y/%m/%d %H:%M:%S")
        self.lines.append(f"{when} 123456 abcd1234 [{level} Client 1] {text}")
        return self

    def zone(self, area: str, level: int, stay: int = 120) -> Log:
        self.line(f'Generating level {level} area "{area}" with seed 42', "DEBUG", gap=stay)
        return self

    def got(self, words: str, gap: int = 20) -> Log:
        return self.line(f": {HERO} has received {words}.", gap=gap)

    def lost(self, words: str, gap: int = 2) -> Log:
        return self.line(f": {HERO} has lost {words}.", gap=gap)

    def points(self) -> Log:
        self.line(": You have received 2 Passive Skill Points.")
        return self.line(": You have received 2 Weapon Set Passive Skill Points.", gap=0)


def begun() -> Log:
    """A log whose run has started on The Riverbank, as every run does, with a character levelled
    enough that no zone here reads as under level."""
    return Log().zone("G1_1", 1).line(f": {HERO} (Sorceress) is now level 70")


def companion_for(tmp_path: Path, log: Log, content: Content = SHIPPED) -> Companion:
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "Client.txt"
    path.write_text("\n".join(log.lines) + "\n")
    companion = Companion(db_path=tmp_path / "companion.db", log=path, content=content)
    companion.catch_up()
    return companion


def notes_before_1_0(folder: Path) -> Content:
    """The shipped notes without Acts V and VI (new in 1.0): the campaign as it ended in 0.5, with
    Tavakai, which is what the recorded 0.5 run below played."""
    folder.mkdir(parents=True, exist_ok=True)
    for path in CONTENT_DIR.glob("*.yaml"):
        if path.name not in ("act5.yaml", "act6.yaml"):
            (folder / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    return Content(folder)


def campaign() -> Log:
    """An anonymised copy of a whole Acts I-IV run's reward sequence: every permanent upgrade but the
    Sisters of Garukhan, hand-ins in town, a Goddess of Justice pick switched back and forth, Rakiata's
    three lines in one second, the three Hinekora tests and Yama."""
    log = Log()
    log.zone("G1_1", 1).line(f": {HERO} (Sorceress) is now level 2")
    log.zone("G1_2", 2).got("+10% to [Resistances|Cold Resistance]")
    log.zone("G1_11", 10).points()
    log.zone("G1_12", 11).got("+30 to [Spirit|Spirit]")
    log.zone("G1_13_1", 12).zone("G1_town", 15).points()  # Una's Lute, handed in in town
    log.zone("G1_15", 15).got("+20 to maximum Life")
    log.line("Geonor, the Putrid Wolf: The madness... It consumed my being. Oriana used it against me.")
    log.zone("G2_town", 16).zone("G2_4_1", 22).points()
    log.zone("G2_6", 25).got("30% increased [Charm] Effect Duration").got("+1 [Charm] Slot", gap=0)
    log.zone("G2_8", 28).zone("G2_town", 28).points()  # the Final Letter, back at the caravan
    log.zone("G2_13", 22)
    for node in ("AscendancyExample1", "AscendancyExample2"):
        log.line(f"Successfully allocated passive skill id: {node}, name: Example")
    log.zone("G2_12", 31).line("Jamanra, the Abomination: You have accomplished... nothing. Oriana will prevail.")
    log.zone("G3_town", 33).zone("G3_3", 34).points()
    log.zone("G3_4", 35).zone("G3_town", 35).got("25% increased [StunThreshold|Stun Threshold]")
    log.zone("G3_10", 38).line("The Trialmaster: Your merits are not without reward; approach the Altar and receive Chaos' blessing.")
    for node in ("AscendancyExample3", "AscendancyExample4"):
        log.line(f"Successfully allocated passive skill id: {node}, name: Example")
    log.zone("G3_6_1", 39).got("+10% to [Resistances|Fire Resistance]")
    log.zone("G3_7", 40).got("+30 to [Spirit|Spirit]")
    log.zone("G3_16", 44).points()
    log.zone("G3_17", 45).line("Doryani: Ugh... how could this happen...? All I have done.")
    log.zone("G4_town", 45).zone("G4_5_1", 46)
    log.got("30% increased Life Recovery from [Flask|Flasks]")
    for _ in range(3):
        log.lost("30% increased Life Recovery from [Flask|Flasks]").got("30% increased Mana Recovery from [Flask|Flasks]", gap=1)
        log.lost("30% increased Mana Recovery from [Flask|Flasks]").got("30% increased Life Recovery from [Flask|Flasks]", gap=1)
    log.zone("G4_3_1", 47).zone("G4_11_1a", 50)
    log.got("+15% of [Armour|Armour] also applies to [ElementalDamage|Elemental Damage]")
    log.got("12% [FasterESRechargeStart|faster start of Energy Shield Recharge]", gap=0)
    log.got("Gain [Deflect|Deflection Rating] equal to 12% of [Evasion|Evasion Rating]", gap=0)
    log.zone("G4_4_1", 48).got("5% increased maximum Mana")
    log.zone("G4_4_2", 49).got("+5% to [Resistances|Cold Resistance]").got("+5% to [Resistances|Fire Resistance]").got("+5% to [Resistances|Lightning Resistance]")
    log.zone("G4_4_3", 49).points()
    log.zone("G4_2_2", 51).line("Captain Hartlin: Do not... believe his lies...").zone("G4_town", 51).zone("G4_2_2", 51)
    log.zone("G4_town", 51).points()  # Omniphobia's reward from Tujen
    log.zone("G4_11_2", 53).line("Tavakai: What... what have I done?").line("The Hooded One: It is over, Tavakai.")
    log.zone("G4_town", 53).zone("P1_Town", 64, stay=30)
    return log


EXPECTED = {
    "Beira of the Rotten Pack": "Cold Resistance",
    "The Crowbell": "Passive Skill Points",
    "The King in the Mists": "Spirit",
    "Una's Lute": "Passive Skill Points",
    "Candlemass, the Living Rite": "maximum Life",
    "Kabala, Constrictor Queen": "Passive Skill Points",
    "Relic Altar (Ancient Vows)": "Charm Effect Duration",
    "Fallen Dekhara (Tradition's Toll)": "Passive Skill Points",
    "Mighty Silverfist": "Passive Skill Points",
    "Corpse-snake Venom (The Slithering Dead)": "Stun Threshold",
    "Blackjaw, the Remnant": "Fire Resistance",
    "Ignagduk, the Bog Witch": "Spirit",
    "Sacrificial Dais (Aggorat)": "Passive Skill Points",
    "The Trial of Chaos": "Trialmaster",
    "The Great White One": "Armour also applies",
    "Goddess of Justice (Chapel)": "Recovery from Flasks",
    "The Silent Hall (Navali's Gift)": "maximum Mana",
    "Tawhoa's Test (Hinekora totem)": "Resistance",
    "Tasalio's Test (Hinekora totem)": "Resistance",
    "Ngamahu's Test (Hinekora totem)": "Resistance",
    "Yama, the White": "Passive Skill Points",
    "Omniphobia, Fear Manifest": "Passive Skill Points",
}


def test_a_whole_campaign_matches_every_upgrade_taken_and_keeps_the_last_pick(tmp_path):
    notes = notes_before_1_0(tmp_path / "content")
    companion = companion_for(tmp_path / "run", campaign(), notes)
    tracker = companion.tracker
    run_id = tracker.active_run()["id"]
    matches = reward_matches(notes, tracker.rewards(run_id), tracker.visits(run_id))
    for name, words in EXPECTED.items():
        assert name in matches and words in matches[name]["text"], name
    assert UNRECOGNISED not in matches, "every line of the run is recognised"
    assert matches["Goddess of Justice (Chapel)"]["choice"] == "life", "the last pick at the altar wins"
    assert matches["The Great White One"]["choice"] == "rakiata"
    assert matches["Corpse-snake Venom (The Slithering Dead)"]["choice"] == "stun"
    assert matches["Relic Altar (Ancient Vows)"]["choice"] == "duration" and matches["Relic Altar (Ancient Vows)"]["with"] == ["+1 Charm Slot"]
    tests = {matches[name]["choice"] for name in EXPECTED if "Test" in name}
    assert tests == {"fire", "cold", "lightning"}, "the three totems tick one by one"
    for town in ("Una's Lute", "Fallen Dekhara (Tradition's Toll)", "Omniphobia, Fear Manifest"):
        assert notes.canonical(matches[town]["area"]).endswith("town"), town

    # The run is stopped by hand after the campaign: the page keeps the last run's upgrades.
    with TestClient(create_app(companion)) as client:
        assert client.post("/api/runs/stop", json={}).status_code == 200
        state = client.get("/api/state").json()
    assert state["run"] is None and state["lastRun"]["character"] == HERO
    assert state["verdict"]["kind"] == "campaign" and state["verdict"]["headline"] == "Known campaign done"
    missed = [item["name"] for group in state["upgrades"]["earlier"] for item in group["items"]]
    assert missed == ["Sisters of Garukhan"], "only the shrine that was never touched is missed"
    assert state["campaign"]["missed"] == ["+10% lightning res"] and state["campaign"]["how"] == "boss"
    assert state["campaign"]["acts"] == "Acts 1–4" and state["campaign"]["later"] == "Later acts: no notes yet"


def test_the_known_campaign_ends_at_the_last_boss_and_the_report_marks_it(tmp_path):
    notes = notes_before_1_0(tmp_path / "content")
    companion = companion_for(tmp_path / "run", campaign(), notes)
    tracker = companion.tracker
    run_id = tracker.active_run()["id"]
    rows = tracker.bosses_seen(run_id)
    assert {name for name, row in rows.items() if row.get("confirmed")} >= {"Count Geonor", "Jamanra, the Abomination", "Doryani", "Tavakai"}
    report = run_report(tracker, notes, run_id)
    assert [split["finished"] for split in report["splits"]] == [True, True, True, True]
    assert report["splits"][-1].get("campaignEnd") is True and report["campaign"]["words"] == "Known campaign done"


def test_defeat_lines_count_only_in_their_zone_and_one_word_bosses_are_not_chat():
    defeats = SHIPPED.defeat_lines()
    speakers = SHIPPED.known_speakers()
    line = "2026/11/24 10:00:00 1 abcd [INFO Client 1] Tavakai: What... what have I done?"
    assert not is_chat(line, speakers), "a one-word boss is not local chat"
    event = parse_line(line, speakers, defeats)
    assert event is not None and event.kind == "defeat" and event.data["boss"] == "Tavakai" and "G4_11_2" in event.data["zones"]
    other = parse_line("2026/11/24 10:00:00 1 abcd [INFO Client 1] Tavakai: Your head is mine!", speakers, defeats)
    assert other is not None and other.kind == "speech"
    markup = parse_line("2026/11/24 10:00:00 1 abcd [INFO Client 1] Yama The White: Ahhh! Okay, okay. Yama sees you. You are worthy.", speakers, defeats)
    assert markup is not None and markup.data["boss"] == "Yama, the White"
    chat = "2026/11/24 10:00:00 1 abcd [INFO Client 1] #ExamplePlayer: Tavakai: What... what have I done?"
    assert parse_line(chat, speakers, defeats) is None


def test_choice_options_read_their_words_and_say_them_in_one_line():
    goddess = SHIPPED.side_boss("Goddess of Justice (Chapel)")
    assert option_for(goddess, "30% increased Mana Recovery from Flasks")["id"] == "mana"
    assert option_for(goddess, "+10% to Cold Resistance") is None
    assert pick_words(SHIPPED.side_boss("The Great White One")) == "Pick 1 of 2: +30% defences · armour→ele/deflect"
    choices = [boss["name"] for act in SHIPPED.acts for boss in act.get("sideBosses") or [] if boss.get("options")]
    assert len(choices) == 8 and "Seven Pillars (Qimah)" in choices
    assert SHIPPED.problems() == []


def test_a_choice_upgrade_shows_its_options_then_the_pick(tmp_path):
    log = begun().zone("G4_town", 45).zone("G4_5_1", 46)
    before = companion_for(tmp_path / "a", log)
    item = next(item for item in live_state(before.tracker, SHIPPED)["upgrades"]["items"] if item["name"] == "Goddess of Justice (Chapel)")
    assert item["pick"] == "Pick 1 of 2: +30% life flasks · +30% mana flasks" and item["choice"] is None and item["status"] == "here"
    log.got("30% increased Mana Recovery from [Flask|Flasks]")
    after = companion_for(tmp_path / "b", log)
    item = next(item for item in live_state(after.tracker, SHIPPED)["upgrades"]["items"] if item["name"] == "Goddess of Justice (Chapel)")
    assert item["status"] == "done" and item["choice"] == {"id": "mana", "label": "+30% mana flasks"}


def test_drop_objectives_lead_the_zone_until_the_log_shows_the_item_used(tmp_path):
    log = begun().zone("G4_town", 45).zone("G4_5_1", 46)
    state = live_state(companion_for(tmp_path / "a", log).tracker, SHIPPED)
    assert state["drop"]["item"] == "Chapel Key" and state["verdict"]["kind"] == "drop"
    assert state["verdict"]["headline"] == "Kill monsters until the Chapel Key drops" and state["hero"]["kind"] == "drop"
    # Leaving without the key: the warning names it.
    left = begun().zone("G4_town", 45).zone("G4_5_1", 46).zone("G4_5_2", 47, stay=30)
    state = live_state(companion_for(tmp_path / "b", left).tracker, SHIPPED)
    assert "Chapel Key" in state["leftBehind"]["drops"]
    # The Goddess's reward proves the key was found.
    done = begun().zone("G4_town", 45).zone("G4_5_1", 46).got("30% increased Life Recovery from [Flask|Flasks]")
    state = live_state(companion_for(tmp_path / "c", done).tracker, SHIPPED)
    assert state["drop"] is None and state["verdict"]["kind"] != "drop"
    # Keth's relic, before Kabala.
    keth = begun().zone("G2_town", 16).zone("G2_4_1", 22)
    state = live_state(companion_for(tmp_path / "d", keth).tracker, SHIPPED)
    assert state["drop"]["item"] == "Kabala Clan Relic" and state["verdict"]["headline"] == "Kill snakes until the Kabala Clan Relic drops"


def test_a_round_trip_says_what_is_due_where_and_warns_on_leaving_town(tmp_path):
    start = begun().zone("G4_town", 50).zone("G4_2_1", 51).zone("G4_2_2", 51).line("Captain Hartlin: Do not... believe his lies...")
    state = live_state(companion_for(tmp_path / "a", start).tracker, SHIPPED)
    assert state["chainLink"]["when"] == "then" and state["chainLink"]["words"] == "Then: return to Kingsmarch"
    assert (state["chainLink"]["index"], state["chainLink"]["total"]) == (2, 4)
    in_town = begun().zone("G4_town", 50).zone("G4_2_2", 51).line("Captain Hartlin: Do not... believe his lies...").zone("G4_town", 51)
    state = live_state(companion_for(tmp_path / "b", in_town).tracker, SHIPPED)
    assert state["chainLink"]["words"] == "Before you leave: Get the Verisium Spikes from Dannig"
    assert any(item.get("chain") == "omniphobia" for item in state["rewardsToCollect"])
    assert state["verdict"]["kind"] == "chain"
    # Leaving town for somewhere else first: the link is still due and the warning says so.
    wrong = begun().zone("G4_town", 50).zone("G4_2_2", 51).line("Captain Hartlin: Do not... believe his lies...").zone("G4_town", 51).zone("G4_5_1", 46, stay=30)
    state = live_state(companion_for(tmp_path / "c", wrong).tracker, SHIPPED)
    assert state["leftBehind"]["links"][0]["do"] == "Get the Verisium Spikes from Dannig"
    # Going back to Freya counts the town link done; an untouched optional chain never shows.
    right = begun().zone("G4_town", 50).zone("G4_2_2", 51).line("Captain Hartlin: Do not... believe his lies...").zone("G4_town", 51).zone("G4_2_2", 51)
    state = live_state(companion_for(tmp_path / "d", right).tracker, SHIPPED)
    assert state["chainLink"]["words"] == "Return to Freya and kill Omniphobia" and state["chainLink"]["index"] == 3
    quiet = live_state(companion_for(tmp_path / "e", begun().zone("G4_town", 50)).tracker, SHIPPED)
    assert not any(chain["id"] == "omniphobia" for chain in quiet["chains"])
    # A tap marks a link by hand.
    companion = companion_for(tmp_path / "f", in_town)
    with TestClient(create_app(companion)) as client:
        assert client.post("/api/chains", json={"chain": "omniphobia", "link": 1, "done": True}).status_code == 200
        state = client.get("/api/state").json()
    assert state["chainLink"] is None or state["chainLink"]["index"] != 2


def test_an_unknown_zone_an_unknown_act_and_an_unknown_reward_degrade_calmly(tmp_path):
    log = begun().zone("G4_town", 45).zone("G4_77", 52)
    log.line("[LOADING SCREEN] (The Example Shore) Duration = 1.5 seconds", gap=2)
    log.got("12% increased [Example|Example Effect]")
    state = live_state(companion_for(tmp_path / "a", log).tracker, SHIPPED)
    assert state["noNotes"] and state["zoneName"] == "The Example Shore" and state["areaLevel"] == 52
    assert state["verdict"]["kind"] == "unknown" and state["verdict"]["headline"] == "The Example Shore"
    assert state["actDots"][-1]["unknown"] and state["actDots"][-1]["zone"] == "G4_77", "appended, not inserted"
    assert [item["text"] for item in state["upgrades"]["unrecognised"]] == ["12% increased Example Effect"]
    assert state["unrecognisedRewards"][0]["area"] == "G4_77"
    future = begun().zone("G4_town", 53).zone("G9_1", 66).zone("G9_2", 67)
    state = live_state(companion_for(tmp_path / "b", future).tracker, SHIPPED)
    assert state["act"] == "Act IX" and state["noNotes"]
    splits = state["run"]["splits"]
    assert splits["act"] == "Act IX" and [zone["area"] for zone in splits["zones"]] == ["G9_1", "G9_2"]
    report = run_report(companion_for(tmp_path / "c", future).tracker, SHIPPED, 1)
    assert report["splits"][-1]["title"] == "Act 9 (no notes)"
