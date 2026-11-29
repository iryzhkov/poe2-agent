"""Trials mode: the Trial of the Sekhemas and the Trial of Chaos read from the log, stored, compared
and shown. Every log line here is synthetic, modelled on the shape and timing of real trial logs:
the character is ExampleSorceress, and no line comes from a real player or carries anyone's chat."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from poe2agent.companion import trials
from poe2agent.companion.server import WEB_DIR, Companion, create_app
from poe2agent.companion.views import live_state
from test_companion_campaign_signals import SHIPPED

HERO = "ExampleSorceress"
DAY = dt.datetime(2026, 11, 24)


@pytest.fixture(autouse=True)
def version(monkeypatch):
    """Every trial here is played in one made-up league and patch unless a test says otherwise."""
    monkeypatch.setattr(trials, "league_version", lambda: ("Example League", "0.4"))


class TrialLog:
    """A synthetic Client.txt written at given clock times (HH:MM:SS on one day), hour offsets allowed."""

    def __init__(self, hours: int = 1) -> None:
        self.lines: list[str] = []
        self.hours = hours

    def at(self, clock: str, text: str, level: str = "INFO") -> TrialLog:
        hour, minute, second = (int(part) for part in clock.split(":"))
        when = DAY + dt.timedelta(hours=hour + self.hours - 1, minutes=minute, seconds=second)
        self.lines.append(f"{when.strftime('%Y/%m/%d %H:%M:%S')} 123456 abcd1234 [{level} Client 1] {text}")
        return self

    def zone(self, clock: str, area: str, level: int, seed: int = 7) -> TrialLog:
        return self.at(clock, f'Generating level {level} area "{area}" with seed {seed}', "DEBUG")

    def balbala(self, clock: str, words: str) -> TrialLog:
        return self.at(clock, f"Balbala, the Advisor: {words}")

    def master(self, clock: str, words: str) -> TrialLog:
        return self.at(clock, f"The Trialmaster: {words}")

    def crystals(self, start: str, count: int, step: int = 6) -> TrialLog:
        hour, minute, second = (int(part) for part in start.split(":"))
        base = hour * 3600 + minute * 60 + second
        for index, left in enumerate(range(count, -1, -1)):
            moment = base + index * step
            self.at(f"{moment // 3600:02d}:{moment // 60 % 60:02d}:{moment % 60:02d}", f": {left} Death Crystals remaining")
        return self


def stamp(clock: str, hours: int = 1) -> float:
    hour, minute, second = (int(part) for part in clock.split(":"))
    return (DAY + dt.timedelta(hours=hour + hours - 1, minutes=minute, seconds=second)).timestamp()


def character(log: TrialLog, clock: str = "01:10:00", named: str = "Sorceress", level: int = 25, hero: str = HERO) -> TrialLog:
    return log.at(clock, f": {hero} ({named}) is now level {level}")


def sekhema(log: TrialLog, slow: int = 0, hero: str = HERO, named: str = "Sorceress") -> TrialLog:
    """One campaign floor with the shape of a real one: an Escape room straight away, a Ritual with a
    fountain, two Escape rooms, a key room that says nothing, a long walk, a third Escape room and
    Rattlecage, then the reward room's locked caches and back to the altar. slow adds seconds to the
    Ritual room, to tell runs apart."""
    character(log, named=named, hero=hero)
    log.zone("01:16:48", "G2_13", 22)
    log.at("01:16:48", "[SCENE] Set Source [Trial of the Sekhemas]")
    log.balbala("01:17:29", "I will serve...").balbala("01:17:57", "Nothing will stop us!")
    log.zone("01:18:03", "Sanctum_1_Foyer_1", 28, seed=23)
    log.crystals("01:18:07", 6).balbala("01:18:44", "Impressive endurance.")
    log.balbala("01:18:52", "I would give anything for a sip.")
    ritual_end = 1 * 3600 + 20 * 60 + 35 + slow
    clock = lambda s: f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}"  # noqa: E731
    log.balbala(clock(ritual_end), "Good riddance.")
    shift = lambda s: clock(s + slow)  # noqa: E731
    log.at(shift(1 * 3600 + 20 * 60 + 59), "[SCENE] Set Source [(unknown)]")
    log.at(shift(1 * 3600 + 21 * 60 + 31), "[SCENE] Set Source [Trial of the Sekhemas]")
    log.crystals(shift(1 * 3600 + 21 * 60 + 35), 5).balbala(shift(1 * 3600 + 22 * 60 + 4), "Impressive endurance.")
    log.at(shift(1 * 3600 + 22 * 60 + 10), ": Collected a Silver Key")
    log.at(shift(1 * 3600 + 24 * 60 + 19), ": Collected a Bronze Key")
    log.crystals(shift(1 * 3600 + 24 * 60 + 40), 5).balbala(shift(1 * 3600 + 25 * 60 + 10), "Stand tall.")
    log.crystals(shift(1 * 3600 + 28 * 60 + 11), 5).balbala(shift(1 * 3600 + 28 * 60 + 44), "Impressive endurance.")
    log.balbala(shift(1 * 3600 + 29 * 60 + 10), "The foe ahead is formidable. Steel yourself.")
    log.balbala(shift(1 * 3600 + 29 * 60 + 31), "Beware of the burst!")
    log.balbala(shift(1 * 3600 + 30 * 60 + 26), "I knew you would succeed!")
    log.at(shift(1 * 3600 + 30 * 60 + 59), ": Requires a Silver Key to open")
    log.at(shift(1 * 3600 + 31 * 60 + 12), ": Requires a Bronze Key to open")
    log.zone(shift(1 * 3600 + 32 * 60 + 18), "G2_13", 22)
    return log


def chaos(log: TrialLog) -> TrialLog:
    """Two campaign attempts with the shape of real ones: lost in round 2 (Survive), then won in
    four rounds, the last against Uxmal."""
    character(log, "01:20:00", "Stormweaver", 34)
    log.zone("01:26:08", "G3_10_Airlock", 38, seed=1)
    log.master("01:26:23", "A woman that rejected her destiny comes to forge another...")
    log.zone("01:26:25", "G3_10", 38, seed=2)
    log.master("01:26:34", "It's not too late to turn back, you know...")
    log.master("01:26:54", "Your protection decays...")
    log.master("01:27:02", "Challenger... Prove yourself worthy of Chaos.")
    log.master("01:30:11", "Don't give up so early...")
    log.master("01:30:25", "Lightning descends.")
    log.master("01:30:39", "Don't die.")
    log.at("01:31:50", f": {HERO} has been slain.")
    log.master("01:31:50", "Better luck next time...")
    log.zone("01:31:55", "G3_10_Airlock", 38, seed=1)
    log.zone("01:32:16", "G3_town", 44, seed=1)
    log.zone("01:35:17", "G3_10_Airlock", 38, seed=1)
    log.master("01:35:23", "Where will your choices bring you this time?")
    log.zone("01:35:25", "G3_10", 38, seed=3)
    log.master("01:35:29", "I hope you have learned since your previous attempt.")
    log.master("01:35:45", "They bring night's madness.")
    log.master("01:35:53", "Challenger... Prove yourself worthy of Chaos.")
    log.master("01:36:45", "Oh wipe that smile off your face...")
    log.master("01:37:11", "An overwhelming assault.")
    log.master("01:37:17", "Offer up their lives...")
    log.master("01:40:18", "This is just a warm up...")
    log.master("01:40:36", "Naught stands before them.")
    log.master("01:40:44", "Slay them all.")
    log.master("01:42:16", "This is just the beginning.")
    log.master("01:42:27", "Slay them amongst the flames.")
    log.master("01:42:49", "The Vaal engineered some of the fiercest creatures to ever exist!")
    log.master("01:44:21", "You lose some... You win some...")
    log.master("01:46:07", "Your merits are not without reward; approach the Altar and receive Chaos' blessing.")
    log.zone("01:46:31", "G3_10_Airlock", 38, seed=1)
    return log


def companion_for(tmp_path: Path, log: TrialLog) -> Companion:
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "Client.txt"
    path.write_text("\n".join(log.lines) + "\n")
    companion = Companion(db_path=tmp_path / "companion.db", log=path, content=SHIPPED)
    companion.catch_up()
    return companion


def rooms(run: dict) -> list[tuple[str, int]]:
    return [(room["type"], round(room["seconds"])) for floor in run["data"]["floors"] for room in floor["rooms"]]


# ---------- voice lines ----------


def test_voice_lines_match_loosely_but_never_across_speakers():
    assert trials.classify(trials.BALBALA, "The foe ahead is formidable. Steel yourself.") == "BeforeRattlecageFight"
    assert trials.classify(trials.BALBALA, "impressive   ENDURANCE") == "CompleteTimerRoom"
    assert trials.classify(trials.BALBALA, "And so it begins...") == "PlacingCoinInsideDoor"
    assert trials.classify(trials.BALBALA, "And so it begins... A true test of your mettle! Ready yourself!") == "RattlecageEmerge"
    assert trials.classify(trials.TRIALMASTER, "They bring night's madness.") == "ModSelectionIncreasedDamageAsChaosTier"
    assert trials.classify(trials.TRIALMASTER, "Lightning descends.") == "DaemonStormcallerRunes"
    assert trials.classify(trials.TRIALMASTER, "Those who best the Trials of Chaos are worthy of shaping their destiny; which will you choose?") == "ApproachInRewardRoomUnascended"
    assert trials.classify(trials.TRIALMASTER, "Impressive endurance.") is None
    assert trials.classify(trials.BALBALA, "Live.") is None


def test_room_completion_groups_map_to_room_types():
    assert trials.ROOM_COMPLETE["CompleteTimerRoom"] == trials.ESCAPE, "the countdown's room, seen in a log"
    assert trials.ROOM_COMPLETE["CompleteHourglassRoom"] == trials.HOURGLASS
    assert trials.ROOM_COMPLETE["CompleteSanctumRoomGeneric"] == trials.ROOM, "the generic line names no type"
    assert trials.COUNTER_ROOM_TYPE == trials.ESCAPE


# ---------- Sekhemas ----------


def test_a_sekhema_floor_splits_into_rooms_with_types_and_unknown_gaps(tmp_path):
    companion = companion_for(tmp_path, sekhema(TrialLog()))
    store = companion.trials
    [run] = [store.get(row["id"]) for row in store.recent()]
    assert run["kind"] == "sekhema" and run["mode"] == "campaign" and run["outcome"] == "completed"
    assert (run["character"], run["class"], run["ascendancy"]) == (HERO, "Sorceress", None)
    assert (run["league"], run["patch"]) == ("Example League", "0.4")
    # Room A from the floor's start, the Ritual from A's end, then a room whose countdown came long
    # after the last completion: the time before it is a segment that said nothing (the key room).
    assert rooms(run) == [
        ("escape", 41), ("ritual", 111), ("escape", 89), ("unknown", 156), ("escape", 30), ("unknown", 181), ("escape", 33), ("boss", 102)]
    assert round(run["seconds"]) == 743, "floor start to Rattlecage's death"
    floor = run["data"]["floors"][0]
    assert floor["boss"] == "Rattlecage" and floor["name"] == "Caverns"
    assert run["data"]["keys"] == {"silver": 1, "bronze": 1}
    assert [event["kind"] for event in floor["after"]] == ["cache", "cache"], "the reward room's caches are not a room"
    assert {event["kind"] for room in floor["rooms"] for event in room["events"]} >= {"well", "key"}
    assert floor["rooms"][3]["events"][0]["colour"] == "silver"


def test_the_live_view_follows_the_countdown_and_holds_a_finished_room(tmp_path):
    log = sekhema(TrialLog())
    log.lines = log.lines[: next(i for i, line in enumerate(log.lines) if "01:21:47" in line) + 1]
    companion = companion_for(tmp_path, log)
    state = live_state(companion.tracker, SHIPPED, now=stamp("01:21:49"))
    trial = state["trial"]
    assert trial["phase"] == "live" and trial["kind"] == "sekhema"
    assert trial["room"]["seq"] == 3 and trial["room"]["type"] == "escape" and trial["room"]["provisional"]
    assert trial["room"]["objective"] == {"remaining": 3, "start": 5}
    assert trial["room"]["seconds"] == 74, "from the Ritual's completion"
    assert [room["type"] for room in trial["rooms"]] == ["escape", "ritual"]
    assert trial["floor"]["seconds"] == 226 and trial["seconds"] == 226 and trial["running"]
    assert trial["justDone"] is None


def test_a_room_just_done_stays_on_the_view_for_a_few_seconds(tmp_path):
    log = sekhema(TrialLog())
    log.lines = log.lines[: next(i for i, line in enumerate(log.lines) if "Good riddance" in line) + 1]
    companion = companion_for(tmp_path, log)
    trial = live_state(companion.tracker, SHIPPED, now=stamp("01:20:40"))["trial"]
    assert trial["justDone"]["type"] == "ritual" and trial["justDone"]["seconds"] == 111
    assert trial["room"] == {**trial["room"], "seq": 3, "known": False, "seconds": 5}
    later = live_state(companion.tracker, SHIPPED, now=stamp("01:20:50"))["trial"]
    assert later["justDone"] is None


def test_the_scene_panel_line_is_not_a_room_change(tmp_path):
    base = companion_for(tmp_path / "a", sekhema(TrialLog()))
    log = sekhema(TrialLog())
    log.lines = [line for line in log.lines if "(unknown)" not in line]
    without = companion_for(tmp_path / "b", log)
    assert rooms(base.trials.get(1)) == rooms(without.trials.get(1))


def test_dying_ends_the_run_as_died_and_keeps_the_room_it_happened_in(tmp_path):
    log = TrialLog()
    character(log)
    log.zone("01:18:03", "Sanctum_1_Foyer_1", 28)
    log.crystals("01:18:07", 6).balbala("01:18:44", "Impressive endurance.")
    log.at("01:19:40", f": {HERO} has been slain.")
    log.balbala("01:19:41", "Death is different here. You will have another chance.")
    log.zone("01:19:50", "G2_13", 22)
    run = companion_for(tmp_path, log).trials.get(1)
    assert run["outcome"] == "died" and run["deaths"] == 1
    assert rooms(run) == [("escape", 41), ("unknown", 66)]
    assert round(run["seconds"]) == 97, "to the death"


def test_leaving_mid_room_abandons_the_run_without_dropping_the_room(tmp_path):
    log = TrialLog()
    character(log)
    log.zone("01:18:03", "Sanctum_1_Foyer_1", 28)
    log.crystals("01:18:07", 6).balbala("01:18:44", "Impressive endurance.")
    log.crystals("01:19:00", 3)
    log.zone("01:19:30", "G2_town", 32, seed=1)
    run = companion_for(tmp_path, log).trials.get(1)
    assert run["outcome"] == "abandoned"
    floor = run["data"]["floors"][0]
    assert rooms(run) == [("escape", 41), ("unknown", 46)]
    assert floor["rooms"][-1]["provisional"] == "escape", "a countdown ran, so it was probably the Escape room"


def test_a_restart_mid_trial_abandons_it_at_the_last_line(tmp_path):
    log = TrialLog()
    character(log)
    log.zone("01:18:03", "Sanctum_1_Foyer_1", 28)
    log.crystals("01:18:07", 6).balbala("01:18:44", "Impressive endurance.")
    log.lines.append("2026/11/24 01:30:00 ***** LOG FILE OPENING *****")
    run = companion_for(tmp_path, log).trials.get(1)
    assert run["outcome"] == "abandoned" and run["ended"] == stamp("01:18:44")


def test_the_merchant_is_a_segment_of_its_own(tmp_path):
    log = TrialLog()
    character(log)
    log.zone("01:18:03", "Sanctum_1_Foyer_1", 28)
    log.balbala("01:19:00", "Good riddance.")
    log.balbala("01:19:20", "Rest awhile.").balbala("01:19:40", "Ancient power.").balbala("01:19:50", "Use that well.")
    log.balbala("01:21:00", "A great challenge, overcome.")
    log.balbala("01:22:00", "Onward!")
    run = companion_for(tmp_path, log).trials.active()
    assert rooms(run) == [("ritual", 57), ("merchant", 50), ("chalice", 70), ("room", 60)]


def test_a_second_floor_in_the_same_run(tmp_path):
    log = TrialLog()
    character(log, "01:00:00", level=80)
    log.zone("01:00:00", "G2_13", 65)
    log.zone("01:01:00", "Sanctum_1_Foyer_1", 70, seed=1)
    log.balbala("01:02:00", "Good riddance.")
    log.balbala("01:03:00", "The foe ahead is formidable. Steel yourself.").balbala("01:04:00", "I knew you would succeed!")
    log.zone("01:05:00", "Sanctum_2_Foyer_2", 72, seed=2)
    log.balbala("01:06:00", "That was close.")
    log.zone("01:06:00", "Sanctum_2_Foyer_2", 72, seed=2)  # the same instance again: not a new floor
    log.balbala("01:07:00", "Two ancient guardians await you ahead.").balbala("01:08:30", "That was an impressive display!")
    log.zone("01:09:00", "G2_13", 65)
    run = companion_for(tmp_path, log).trials.get(1)
    assert run["mode"] == "endgame" and run["outcome"] == "completed"
    assert [(f["number"], f["name"], round(f["finish"] - f["started"])) for f in run["data"]["floors"]] == [(1, "Caverns", 180), (2, "Ruins", 210)]
    assert rooms(run) == [("ritual", 60), ("boss", 120), ("hourglass", 60), ("boss", 150)]
    assert round(run["seconds"]) == 450


# ---------- Chaos ----------


def test_chaos_attempts_split_into_rounds_with_modifiers_and_outcomes(tmp_path):
    companion = companion_for(tmp_path, chaos(TrialLog()))
    first, second = companion.trials.get(1), companion.trials.get(2)
    assert first["kind"] == "chaos" and first["outcome"] == "failed" and first["deaths"] == 1
    assert first["data"]["lobby"] == "G3_10_Airlock"
    assert [(r["encounter"], round(r["seconds"]), r["result"]) for r in first["data"]["rounds"]] == [("unnamed", 189, "won"), ("survive", 71, "died")]
    assert [m["id"] for m in first["data"]["modifiers"]] == ["ModSelectionLessGlobalDefences", "DaemonStormcallerRunes"]
    assert round(first["seconds"]) == 325
    assert second["outcome"] == "won" and (second["class"], second["ascendancy"]) == ("Sorceress", "Stormweaver")
    assert [(r["encounter"], round(r["seconds"])) for r in second["data"]["rounds"]] == [("unnamed", 52), ("circles", 181), ("kill", 92), ("chimera", 92)]
    assert second["data"]["rounds"][3]["modifiers"] == ["DaemonProjectileTurretsFire"]
    assert round(second["seconds"]) == 536, "entering to the reward room"


def test_the_live_chaos_view_shows_the_round_and_the_modifiers_as_warnings(tmp_path):
    log = chaos(TrialLog())
    log.lines = log.lines[: next(i for i, line in enumerate(log.lines) if "01:40:44" in line) + 1]
    companion = companion_for(tmp_path, log)
    trial = live_state(companion.tracker, SHIPPED, now=stamp("01:41:00"))["trial"]
    assert trial["kind"] == "chaos" and trial["round"]["n"] == 3 and trial["round"]["label"] == "Kill all"
    assert trial["round"]["seconds"] == 16 and trial["roundsTotal"] == 4
    assert [m["warning"] for m in trial["modifiers"]] == ["Monsters add chaos damage", "Monster hits always crit", "Monsters add chaos damage"]
    assert trial["rounds"][0]["best"] == 189, "the lost attempt's won round is the best for its encounter"
    assert trial["rounds"][0]["pb"]


def test_a_chaos_death_shows_as_failed_until_the_player_is_ejected(tmp_path):
    log = chaos(TrialLog())
    log.lines = log.lines[: next(i for i, line in enumerate(log.lines) if "Better luck" in line) + 1]
    companion = companion_for(tmp_path, log)
    trial = live_state(companion.tracker, SHIPPED, now=stamp("01:31:52"))["trial"]
    assert trial["result"] == "failed" and trial["deaths"] == 1 and not trial["running"]
    assert trial["lastRound"]["result"] == "died"


# ---------- storage, comparisons and statistics ----------


def several(tmp_path: Path) -> Companion:
    """Five runs of one character getting faster, one of another character of another class, and
    one played in another patch."""
    log = TrialLog(hours=1)
    for index, slow in enumerate((60, 40, 20, 0, 10)):
        part = sekhema(TrialLog(hours=1 + index), slow=slow)
        log.lines += part.lines
    other = sekhema(TrialLog(hours=7), slow=-30, hero="ExampleWarrior", named="Warrior")
    log.lines += other.lines
    return companion_for(tmp_path, log)


def test_comparisons_are_best_overall_and_best_for_the_class_and_ascendancy(tmp_path):
    companion = several(tmp_path)
    store = companion.trials
    runs = sorted((store.get(row["id"]) for row in store.recent()), key=lambda run: run["started"])
    assert [round(run["seconds"]) for run in runs] == [803, 783, 763, 743, 753, 713]
    fifth = runs[4]
    compare = trials.Comparison(fifth, store._comparable(fifth))
    assert compare.whole() == {"overall": 713, "class": 743}, "overall the warrior's, for the class the sorceress's own"
    assert compare.floor(1) == {"overall": 713, "class": 743}
    assert compare.key_best("ritual") == {"overall": 81, "class": 111}
    view = trials.summary(fifth, compare)
    assert view["delta"] == {"overall": 40, "class": 10} and not view["pb"]


def test_room_type_statistics_cover_the_characters_last_trials(tmp_path):
    companion = several(tmp_path)
    store = companion.trials
    fifth = store.get(5)
    view = trials.summary(fifth, trials.Comparison(fifth, store._comparable(fifth)))
    types = {row["key"]: row for row in view["types"]}
    ritual = types["ritual"]
    assert ritual["trials"] == 5, "the warrior's run is not this character's"
    assert [point["seconds"] for point in ritual["series"]] == [171, 151, 131, 111, 121]
    assert ritual["series"][-1]["current"] and not ritual["series"][0]["current"]
    assert (ritual["count"], ritual["median"], ritual["best"]) == (5, 131, 111)
    assert ritual["trend"] == "faster"
    assert types["escape"]["count"] == 20 and types["escape"]["trend"] == "flat"
    assert "unknown" not in types, "segments that said nothing have no type to compare"
    assert view["whole"]["series"][-1] == {"id": 5, "seconds": 753, "current": True}
    rows = {row["key"]: row for row in view["segments"]}
    assert rows["ritual"]["delta"] == -10, "121 against the median 131"
    assert view["trials"] == 5 and "Example League" in view["historyWords"]


def test_runs_of_another_league_version_are_never_compared(tmp_path, monkeypatch):
    log = sekhema(TrialLog(hours=1), slow=-50)
    companion = companion_for(tmp_path, log)
    monkeypatch.setattr(trials, "league_version", lambda: ("Example League", "0.5"))
    later = sekhema(TrialLog(hours=3))
    path = tmp_path / "Client.txt"
    path.write_text("\n".join(log.lines + later.lines) + "\n")
    companion.catch_up()
    newer = companion.trials.get(2)
    assert newer["patch"] == "0.5"
    compare = trials.Comparison(newer, companion.trials._comparable(newer))
    assert compare.whole() == {"overall": None, "class": None}
    assert trials.summary(newer, compare)["first"]


def test_statistics_helpers():
    assert trials.trend([100, 100, 90, 80]) == "faster"
    assert trials.trend([100, 101, 100, 99]) == "flat"
    assert trials.trend([80, 80, 100, 100]) == "slower"
    assert trials.trend([1, 2, 3]) is None
    assert trials.spread([10, 20]) == 10 and trials.spread([5]) is None
    assert trials.stats([], [])["count"] == 0


# ---------- the summary on the page ----------


def test_the_summary_shows_after_the_trial_until_closed_or_played_past(tmp_path):
    log = sekhema(TrialLog())
    companion = companion_for(tmp_path, log)
    state = live_state(companion.tracker, SHIPPED, now=stamp("01:32:30"))
    assert state["trial"]["phase"] == "summary" and state["trial"]["outcome"] == "completed"
    assert state["trial"]["first"] and state["trial"]["seconds"] == 743
    log.zone("01:33:00", "G2_town", 32, seed=1)
    (tmp_path / "Client.txt").write_text("\n".join(log.lines) + "\n")
    companion.catch_up()
    assert live_state(companion.tracker, SHIPPED, now=stamp("01:33:10"))["trial"]["phase"] == "summary", "town keeps it"
    client = TestClient(create_app(companion))
    assert client.get("/api/trials").json()["trials"][0]["outcome"] == "completed"
    assert client.post("/api/trials/dismiss", json={"id": "one"}).status_code == 400
    assert client.post("/api/trials/dismiss", json={"id": 1}).json() == {"ok": True}
    assert live_state(companion.tracker, SHIPPED, now=stamp("01:33:20"))["trial"] is None


def test_the_summary_goes_once_the_player_plays_elsewhere(tmp_path):
    log = sekhema(TrialLog())
    log.zone("01:33:00", "G2_8", 28, seed=5)
    companion = companion_for(tmp_path, log)
    assert live_state(companion.tracker, SHIPPED, now=stamp("01:33:10"))["trial"] is None


def test_trial_fixtures_have_the_shape_the_server_produces(tmp_path):
    companion = companion_for(tmp_path, sekhema(TrialLog()))
    summary = live_state(companion.tracker, SHIPPED, now=stamp("01:32:30"))["trial"]
    names = sorted(path.stem for path in (WEB_DIR / "fixtures").glob("trial-*.json"))
    assert len(names) >= 10
    for name in names:
        doc = json.loads((WEB_DIR / "fixtures" / f"{name}.json").read_text(encoding="utf-8"))
        assert doc["example"] is True
        trial = doc["state"]["trial"]
        assert trial["phase"] in ("live", "summary") and trial["kind"] in ("sekhema", "chaos")
        assert trial["character"]["name"].startswith("Example"), "fixtures use made-up characters only"
        if trial["phase"] == "summary" and trial["kind"] == "sekhema":
            assert set(trial) == set(summary), name
