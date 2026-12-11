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


@pytest.fixture
def shown_as_endgame(monkeypatch):
    """Only endgame trials take the page over. The logs here have the shape of campaign trials, so a
    test of the trial screens shows campaign trials too."""
    monkeypatch.setattr(trials, "SHOW_CAMPAIGN_TRIALS", True)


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


def test_the_live_view_follows_the_countdown_and_holds_a_finished_room(tmp_path, shown_as_endgame):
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


def test_a_room_just_done_stays_on_the_view_for_a_few_seconds(tmp_path, shown_as_endgame):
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


def test_the_live_chaos_view_shows_the_round_and_the_modifiers_as_warnings(tmp_path, shown_as_endgame):
    log = chaos(TrialLog())
    log.lines = log.lines[: next(i for i, line in enumerate(log.lines) if "01:40:44" in line) + 1]
    companion = companion_for(tmp_path, log)
    trial = live_state(companion.tracker, SHIPPED, now=stamp("01:41:00"))["trial"]
    assert trial["kind"] == "chaos" and trial["round"]["n"] == 3 and trial["round"]["label"] == "Kill all"
    assert trial["round"]["seconds"] == 16 and trial["roundsTotal"] == 4
    assert [m["warning"] for m in trial["modifiers"]] == ["Monsters add chaos damage", "Monster hits always crit", "Monsters add chaos damage"]
    assert trial["rounds"][0]["best"] == 189, "the lost attempt's won round is the best for its encounter"
    assert trial["rounds"][0]["pb"]
    assert trial["paceWords"] == "Attempt vs median", "the header's median figure is the attempt's pace"
    assert trial["paceScope"] == "rounds 1–2", "and names the rounds it covers"


def test_a_chaos_death_shows_as_failed_until_the_player_is_ejected(tmp_path, shown_as_endgame):
    log = chaos(TrialLog())
    log.lines = log.lines[: next(i for i, line in enumerate(log.lines) if "Better luck" in line) + 1]
    companion = companion_for(tmp_path, log)
    trial = live_state(companion.tracker, SHIPPED, now=stamp("01:31:52"))["trial"]
    assert trial["result"] == "failed" and trial["deaths"] == 1 and not trial["running"]
    assert trial["lastRound"]["result"] == "died"
    # The header says where it failed and shows the attempt's final time, with no pace: round 1's
    # delta stays on its own chip only.
    assert trial["failedRound"] == 2 and trial["pace"] is None and trial["checkpoint"] is None
    assert trial["seconds"] == 325, "entering to the death, the clock stopped"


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
    assert compare.key_best("ritual@1") == {"overall": 81, "class": 111}
    view = trials.summary(fifth, compare)
    assert view["delta"] == {"overall": 40, "class": 10} and not view["pb"]


def test_room_type_statistics_cover_the_characters_last_trials(tmp_path):
    companion = several(tmp_path)
    store = companion.trials
    fifth = store.get(5)
    view = trials.summary(fifth, trials.Comparison(fifth, store._comparable(fifth)))
    types = {row["key"]: row for row in view["types"]}
    ritual = types["ritual@1"]
    assert ritual["trials"] == 5, "the warrior's run is not this character's"
    assert [point["seconds"] for point in ritual["series"]] == [171, 151, 131, 111, 121]
    assert ritual["series"][-1]["current"] and not ritual["series"][0]["current"]
    assert (ritual["count"], ritual["median"], ritual["best"]) == (5, 131, 111)
    assert ritual["trend"] == "faster"
    assert types["escape@1"]["count"] == 20 and types["escape@1"]["trend"] == "flat"
    assert not any(key.startswith("unknown") for key in types), "segments that said nothing have no type to compare"
    assert view["whole"]["series"][-1] == {"id": 5, "seconds": 753, "current": True, "tone": "even"}, "753 against the median 763"
    rows = {row["key"]: row for row in view["segments"]}
    assert rows["ritual@1"]["delta"] == -10, "121 against the median 131"
    assert view["trials"] == 5 and view["historyWords"] == "your last 5 trials" and "Example League" in view["version"]


def test_the_summary_colours_every_delta_by_one_band_and_words_spread_and_trend_apart(tmp_path):
    companion = several(tmp_path)
    store = companion.trials
    fifth = store.get(5)
    view = trials.summary(fifth, trials.Comparison(fifth, store._comparable(fifth)))
    ritual = {row["key"]: row for row in view["types"]}["ritual@1"]
    assert ritual["band"] == 10, "8% of the median 131"
    assert ritual["consistency"] == "loose", "half the middle half (45 s) is 17% of the median"
    assert ritual["recent"] == {"trials": 5, "low": 111, "high": 171, "spread": 30, "consistent": False}
    assert ritual["series"][-1]["tone"] == "even", "the chart's end dot: 121 against 131, inside the band"
    row = {row["key"]: row for row in view["segments"]}["ritual@1"]
    assert (row["median"], row["delta"], row["tone"], row["fallback"]) == (131, -10, "even", False)
    # A best has no wide band: 40 s and 10 s behind runs of 713 and 743 s are both red.
    assert view["tone"] == {"overall": "bad", "class": "bad"}
    assert view["floors"][0]["tone"]["overall"] == "bad"
    # The coloured headline is against the median (the whole-run chart's dashed line), not the best;
    # its band is 8% of the median capped at 20 s.
    assert view["par"] == {"median": 763, "band": 20, "delta": -10, "tone": "even"}, "753 against 803, 783, 763, 743 and 753"
    assert view["floors"][0]["par"]["delta"] == -10 and view["floors"][0]["par"]["tone"] == "even"
    assert not view["pb"] and not view["pbClass"]
    boss = {row["key"]: row for row in view["types"]}["boss1"]
    assert boss["label"] == "Rattlecage", "the icon says boss; the name stands alone"


def test_live_chips_compare_with_the_median_and_the_run_keeps_a_running_pace(tmp_path, shown_as_endgame):
    log = TrialLog(hours=1)
    for index, slow in enumerate((60, 40, 20, 0)):
        log.lines += sekhema(TrialLog(hours=1 + index), slow=slow).lines
    part = sekhema(TrialLog(hours=6), slow=60)
    part.lines = part.lines[: next(i for i, line in enumerate(part.lines) if "Good riddance" in line) + 1]
    log.lines += part.lines
    companion = companion_for(tmp_path, log)
    trial = live_state(companion.tracker, SHIPPED, now=stamp("01:21:50", hours=6))["trial"]
    escape, ritual = trial["rooms"]
    # The ritual took 171 s; its type's median over the character's trials (this one's included) is
    # 151, so the chip says +0:20 in red; its best before was 111, which the room just done would show.
    assert (ritual["seconds"], ritual["median"], ritual["delta"], ritual["band"], ritual["tone"]) == (171, 151, 20, 12, "bad")
    assert (ritual["best"], ritual["bestDelta"], ritual["bestTone"], ritual["pb"]) == (111, 60, "bad", False)
    assert (escape["delta"], escape["tone"]) == (0, "even")
    assert trial["pace"] == {"seconds": 20, "rooms": 2, "band": 15, "tone": "bad"}, "the rooms' deltas summed, the band of their medians' sum"
    assert trial["room"]["median"] is None and not trial["room"]["known"], "the next room's type is not known yet"


def test_the_live_run_is_compared_with_the_best_run_at_its_last_room_exit(tmp_path, shown_as_endgame):
    log = TrialLog(hours=1)
    for index, slow in enumerate((60, 40, 20, 0)):
        log.lines += sekhema(TrialLog(hours=1 + index), slow=slow).lines
    part = sekhema(TrialLog(hours=6), slow=60)
    part.lines = part.lines[: next(i for i, line in enumerate(part.lines) if "Good riddance" in line) + 1]
    log.lines += part.lines
    companion = companion_for(tmp_path, log)
    trial = live_state(companion.tracker, SHIPPED, now=stamp("01:21:50", hours=6))["trial"]
    # The fastest earlier run to the floor's end (the slow=0 one) left its second room 152 s in; this
    # run left it at 212 s.
    # The header labels it as the run's split at that boundary ("Run at room 2 exit", "behind best
    # Sorceress"), so it never reads as the room's own time against its type's best.
    assert trial["checkpoint"] == {"label": "room 2 exit", "split": "Run at room 2 exit", "seconds": 212, "best": 152, "delta": 60, "band": 2,
                                   "tone": "bad", "which": "class", "whichWords": "best Sorceress", "versusWords": "behind best Sorceress"}
    assert trial["best"]["overall"] == 743
    assert trial["target"] == {"label": "best run", "floor": None, "seconds": 743, "which": "class", "whichWords": "best Sorceress"}, \
        "the floor-end caption"
    assert (trial["paceWords"], trial["paceScope"]) == ("Run vs median", "rooms so far")


def test_a_finished_floor_is_compared_with_the_best_run_at_the_floor_end_and_its_median(tmp_path, shown_as_endgame):
    log = TrialLog(hours=1)
    for index, slow in enumerate((60, 40, 20, 0)):
        log.lines += sekhema(TrialLog(hours=1 + index), slow=slow).lines
    part = sekhema(TrialLog(hours=6), slow=10)
    part.lines = part.lines[: next(i for i, line in enumerate(part.lines) if "I knew you would succeed" in line) + 1]
    log.lines += part.lines
    companion = companion_for(tmp_path, log)
    trial = live_state(companion.tracker, SHIPPED, now=stamp("01:30:40", hours=6))["trial"]
    assert trial["floor"]["done"]
    # 10 s behind the best run at the floor's end is red: a best gets no share-wide band.
    assert trial["checkpoint"] == {"label": "floor 1 end", "split": "Run at floor 1 end", "seconds": 753, "best": 743, "delta": 10, "band": 2,
                                   "tone": "bad", "which": "class", "whichWords": "best Sorceress", "versusWords": "behind best Sorceress"}
    assert trial["target"] is None, "the one floor's end is behind the run: no caption to chase"
    assert trial["paceWords"] == "Floor 1 vs median", "a floor done: the median figure is the floor's"
    assert trial["paceScope"] == "whole floor"
    # The floor's coloured result is against the median floor (803, 783, 763, 743 and this 753), in
    # the band the header's rooms-so-far figure had.
    assert trial["floor"]["par"] == {"median": 763, "band": trial["pace"]["band"], "delta": -10, "tone": "even"}
    assert trial["pace"]["band"] == 20


def test_vs_best_prefers_the_best_run_of_the_same_class_and_says_which(tmp_path, shown_as_endgame):
    log = TrialLog(hours=1)
    for index, slow in enumerate((60, 40, 20, 0)):
        log.lines += sekhema(TrialLog(hours=1 + index), slow=slow).lines
    log.lines += sekhema(TrialLog(hours=5), slow=-30, hero="ExampleWarrior", named="Warrior").lines
    mine = sekhema(TrialLog(hours=7), slow=60)
    mine.lines = mine.lines[: next(i for i, line in enumerate(mine.lines) if "Good riddance" in line) + 1]
    companion = companion_for(tmp_path / "b", _joined(log, mine))
    trial = live_state(companion.tracker, SHIPPED, now=stamp("01:21:50", hours=7))["trial"]
    # The warrior's run left room 2 at 122 s, faster than any sorceress run (152 s), but a run of the
    # same class is preferred and named.
    assert (trial["checkpoint"]["best"], trial["checkpoint"]["which"], trial["checkpoint"]["whichWords"]) == (152, "class", "best Sorceress")
    assert trial["target"]["seconds"] == 743
    # A character of a class with no earlier run is compared with the best run overall.
    monk = sekhema(TrialLog(hours=7), slow=60, hero="ExampleMonk", named="Monk")
    monk.lines = monk.lines[: next(i for i, line in enumerate(monk.lines) if "Good riddance" in line) + 1]
    other = companion_for(tmp_path / "c", _joined(log, monk))
    trial = live_state(other.tracker, SHIPPED, now=stamp("01:21:50", hours=7))["trial"]
    assert (trial["checkpoint"]["best"], trial["checkpoint"]["which"], trial["checkpoint"]["whichWords"]) == (122, "overall", "best overall")
    assert trial["target"] == {"label": "best run", "floor": None, "seconds": 713, "which": "overall", "whichWords": "best overall"}


def _joined(*logs: TrialLog) -> TrialLog:
    out = TrialLog()
    for log in logs:
        out.lines += log.lines
    return out


def test_a_room_of_unknown_type_carries_a_ladder_of_the_types_it_may_be(tmp_path):
    companion = floors_log(tmp_path)
    store = companion.trials
    third = store.get(3)
    compare = trials.Comparison(third, store._comparable(third))
    first = trials.ladder(compare, 1, 5)
    assert [(row["type"], row["best"], row["median"], row["fallback"]) for row in first] == [
        ("escape", 30, 30, False), ("hourglass", 50, 50, False)], "this floor's types, fastest median first"
    assert first[0]["until"] == trials.ESCAPE_GRACE_SECONDS and first[1]["until"] is None
    assert [row["type"] for row in trials.ladder(compare, 1, trials.ESCAPE_GRACE_SECONDS + 1)] == ["hourglass"], "no countdown came: not an Escape room"
    second = trials.ladder(compare, 2, 5)
    assert [(row["type"], row["median"], row["fallback"]) for row in second] == [("hourglass", 51, True), ("escape", 90, False)], \
        "no Hourglass on floor 2 before this run: all floors, marked"


def test_the_live_view_puts_the_ladder_on_an_unknown_room_only(tmp_path, shown_as_endgame):
    log = TrialLog(hours=1)
    for index, slow in enumerate((60, 40, 20, 0)):
        log.lines += sekhema(TrialLog(hours=1 + index), slow=slow).lines
    part = sekhema(TrialLog(hours=6), slow=60)
    part.lines = part.lines[: next(i for i, line in enumerate(part.lines) if "Good riddance" in line) + 1]
    log.lines += part.lines
    trial = live_state(companion_for(tmp_path, log).tracker, SHIPPED, now=stamp("01:21:50", hours=6))["trial"]
    ladder = trial["room"]["ladder"]
    assert [row["type"] for row in ladder] == ["ritual"], "Escape is out after the grace; Ritual is the only other type timed"
    escape = sekhema(TrialLog(hours=6))
    escape.lines = escape.lines[: next(i for i, line in enumerate(escape.lines) if "06:18:13" in line) + 1]
    room = live_state(companion_for(tmp_path / "b", escape).tracker, SHIPPED, now=stamp("01:18:20", hours=6))["trial"]["room"]
    assert room["type"] == "escape" and room["ladder"] is None, "a countdown names it: no ladder"


def test_a_type_repeated_in_a_run_is_charted_as_its_rooms_average(tmp_path):
    companion = several(tmp_path)
    store = companion.trials
    fifth = store.get(5)
    view = trials.summary(fifth, trials.Comparison(fifth, store._comparable(fifth)))
    point = {row["key"]: row for row in view["types"]}["escape@1"]["series"][-1]
    assert (point["seconds"], point["rooms"], point["current"]) == (48, 4, True), "41, 89, 30 and 33 s averaged"


def test_consistency_and_the_range_beside_a_chart_use_one_window():
    steady = trials.recent_window([100, 140, 90, 120, 100, 60, 61, 60, 62, 61])
    assert steady == {"trials": 5, "low": 60, "high": 62, "spread": 1, "consistent": True}, "older scatter does not count"
    assert trials.recent_window([60, 70, 60, 70, 60])["consistent"] is False, "±5 s on 60 s varies"
    assert trials.recent_window([60])["consistent"] is None and trials.recent_window([]) is None
    row = trials.stats([100, 140, 90, 120, 100, 60, 61, 60, 62, 61], [100, 140, 90, 120, 100, 60, 61, 60, 62, 61])
    assert row["recent"] == steady


def test_the_route_plan_shares_a_rank_on_a_tie_and_lists_the_steadier_first(tmp_path):
    log = TrialLog()
    log.lines += endgame_run(1, [("Impressive endurance.", 30), ("That was close.", 30)], [("Impressive endurance.", 90)]).lines
    log.lines += endgame_run(3, [("Impressive endurance.", 20), ("That was close.", 30)], [("Impressive endurance.", 90)]).lines
    log.lines += endgame_run(5, [("Impressive endurance.", 40), ("That was close.", 30)], [("Impressive endurance.", 90)]).lines
    companion = companion_for(tmp_path, log)
    for row in companion.trials.recent():
        companion.trials.dismiss(row["id"])
    trial = live_state(companion.tracker, SHIPPED, now=stamp("01:10:00", hours=5) + 120)["trial"]
    rooms = trial["floors"][0]["rooms"]
    assert [(row["type"], row["median"], row["rank"], row["tied"]) for row in rooms] == [
        ("hourglass", 30, 1, True), ("escape", 30, 1, True)], "the same median: the steadier Hourglass first, both 1="


def test_a_running_escape_room_carries_its_median_for_the_room_clock(tmp_path, shown_as_endgame):
    log = TrialLog(hours=1)
    log.lines += sekhema(TrialLog(hours=1)).lines
    part = sekhema(TrialLog(hours=3))
    part.lines = part.lines[: next(i for i, line in enumerate(part.lines) if "03:18:13" in line) + 1]
    log.lines += part.lines
    companion = companion_for(tmp_path, log)
    room = live_state(companion.tracker, SHIPPED, now=stamp("01:18:20", hours=3))["trial"]["room"]
    assert room["type"] == "escape" and room["median"] == 37 and room["band"] == 3, "the earlier run's four Escape rooms: 41, 89, 30 and 33 s"


def endgame_run(hours: int, floor1: list[tuple[str, int]], floor2: list[tuple[str, int]]) -> TrialLog:
    """A two-floor endgame run from 01:01:00: each floor its rooms (completion line, seconds) and its
    boss (60 s), then back to the lobby."""
    log = TrialLog(hours=hours)
    character(log, "01:00:00", named="Stormweaver", level=80)
    log.zone("01:00:00", "G2_13", 65)
    at = 3660
    clock = lambda s: f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}"  # noqa: E731
    for number, rooms_, boss in ((1, floor1, BOSS1), (2, floor2, BOSS2)):
        log.zone(clock(at), f"Sanctum_{number}_Foyer_{number}", 70 + number, seed=hours * 10 + number)
        for line, seconds in rooms_:
            at += seconds
            log.balbala(clock(at), line)
        log.balbala(clock(at + 10), boss[0])
        at += 60
        log.balbala(clock(at), boss[1])
        at += 30
    log.zone(clock(at), "G2_13", 65)
    return log


BOSS1 = ("The foe ahead is formidable. Steel yourself.", "I knew you would succeed!")
BOSS2 = ("Two ancient guardians await you ahead.", "That was an impressive display!")


def floors_log(tmp_path: Path) -> Companion:
    """Two runs with Escape rooms quick on floor 1 and slow on floor 2 and an Hourglass on floor 1
    only, then a run with an Hourglass on floor 2 too."""
    log = TrialLog()
    for hours in (1, 3):
        log.lines += endgame_run(hours, [("Impressive endurance.", 30), ("That was close.", 50)], [("Impressive endurance.", 90)]).lines
    log.lines += endgame_run(5, [("Impressive endurance.", 32), ("That was close.", 52)], [("Impressive endurance.", 88), ("That was close.", 70)]).lines
    return companion_for(tmp_path, log)


def test_room_types_are_compared_on_their_own_floor_with_a_marked_fallback(tmp_path):
    companion = floors_log(tmp_path)
    store = companion.trials
    third = store.get(3)
    compare = trials.Comparison(third, store._comparable(third))
    assert compare.versus("escape@1", 32)["median"] == 30 and compare.versus("escape@2", 88)["median"] == 90, "each floor its own median"
    assert compare.resolve("hourglass@2") == ("hourglass", True), "no Hourglass on floor 2 before: all floors"
    view = trials.summary(third, compare)
    rows = {(row["floor"], row["key"]): row for row in view["segments"]}
    hourglass2 = rows[(2, "hourglass@2")]
    assert hourglass2["fallback"] and hourglass2["median"] == 51, "50, 50, 52 and 70 across floors"
    assert not rows[(1, "escape@1")]["fallback"]
    types = [(row["key"], row["floor"], row["fallback"]) for row in view["types"]]
    assert types == [("escape@1", 1, False), ("hourglass@1", 1, False), ("boss1", 1, False), ("escape@2", 2, False),
                     ("boss2", 2, False), ("hourglass", None, True)], "grouped by floor, the fallback last"


def test_the_lobby_shows_a_route_plan_ranked_by_floor(tmp_path):
    companion = floors_log(tmp_path)
    assert live_state(companion.tracker, SHIPPED, now=stamp("01:10:00", hours=5) + 60)["trial"]["phase"] == "summary"
    for row in companion.trials.recent():
        companion.trials.dismiss(row["id"])
    trial = live_state(companion.tracker, SHIPPED, now=stamp("01:10:00", hours=5) + 120)["trial"]
    assert trial["phase"] == "plan" and trial["mode"] == "endgame" and trial["trials"] == 3
    floor1, floor2 = trial["floors"]
    assert [(room["type"], room["median"]) for room in floor1["rooms"]] == [("escape", 30), ("hourglass", 50)], "fastest first"
    assert floor1["boss"]["label"] == "Rattlecage" and floor1["rooms"][0]["count"] == 3
    assert [(room["type"], room["median"]) for room in floor2["rooms"]] == [("hourglass", 70), ("escape", 90)]


def test_a_room_that_names_no_type_is_another_room_and_a_footnote_in_the_plan(tmp_path):
    assert trials.key_label("room@2") == "Other room", "no map node is called 'Room'"
    log = TrialLog()
    for hours in (1, 3):
        log.lines += endgame_run(hours, [("Impressive endurance.", 30), ("Onward!", 40), ("That was close.", 50)], [("Impressive endurance.", 90)]).lines
    companion = companion_for(tmp_path, log)
    for row in companion.trials.recent():
        companion.trials.dismiss(row["id"])
    trial = live_state(companion.tracker, SHIPPED, now=stamp("01:10:00", hours=3) + 120)["trial"]
    floor1 = trial["floors"][0]
    assert [room["type"] for room in floor1["rooms"]] == ["escape", "hourglass"], "not ranked with the named types"
    assert floor1["other"]["label"] == "Other (likely Gauntlet)" and floor1["other"]["median"] == 40
    assert floor1["other"]["confidence"] == "data" and trial["floors"][1]["other"] is None
    # Unranked, but listed at its place by time: after the 30 s Escape, before the 50 s Hourglass.
    assert floor1["other"]["at"] == 1 and "rank" not in floor1["other"]


def test_a_new_best_point_on_a_chart_is_marked(tmp_path):
    companion = several(tmp_path)
    store = companion.trials
    fourth = store.get(4)
    view = trials.summary(fourth, trials.Comparison(fourth, store._comparable(fourth)))
    point = next(p for p in view["whole"]["series"] if p["current"])
    assert point["seconds"] == 743 and point["pb"], "faster than 803, 783 and 763 before it"
    assert not view["pb"] and view["pbClass"], "the warrior's 713 is the best overall; 743 is this class's best"


def test_the_lobby_plan_says_plainly_when_there_is_no_history(tmp_path, shown_as_endgame):
    log = TrialLog()
    character(log, "01:00:00")
    log.zone("01:00:10", "G2_13", 22)
    trial = live_state(companion_for(tmp_path, log).tracker, SHIPPED, now=stamp("01:00:20"))["trial"]
    assert trial["phase"] == "plan" and trial["mode"] == "campaign" and trial["trials"] == 0 and trial["floors"] == []


def test_a_campaign_trial_is_recorded_but_never_takes_the_page_over(tmp_path):
    # In the campaign the trial is one step of the run: no route plan in the lobby, no live trial
    # screen racing earlier trials, no summary after it. The run is still stored.
    lobby = TrialLog()
    character(lobby, "01:00:00")
    lobby.zone("01:00:10", "G2_13", 22)
    assert live_state(companion_for(tmp_path / "lobby", lobby).tracker, SHIPPED, now=stamp("01:00:20"))["trial"] is None
    log = sekhema(TrialLog())
    playing = TrialLog()
    playing.lines = log.lines[: next(i for i, line in enumerate(log.lines) if "01:21:47" in line) + 1]
    live = companion_for(tmp_path / "live", playing)
    assert live.trials.active()["mode"] == "campaign"
    assert live_state(live.tracker, SHIPPED, now=stamp("01:21:49"))["trial"] is None
    done = companion_for(tmp_path / "done", log)
    assert done.trials.get(1)["outcome"] == "completed"
    assert live_state(done.tracker, SHIPPED, now=stamp("01:32:30"))["trial"] is None


def test_band_and_tone_are_one_rule_both_ways():
    assert trials.band(40) == 3 and trials.band(10) == 2 and trials.band(None) is None
    # The median band is capped, so a long floor's or run's deficit is never swallowed by it.
    assert trials.band(100) == 8 and trials.band(250) == 20 and trials.band(613) == 20 and trials.band(1100) == 20
    assert [trials.tone(delta, 3) for delta in (-4, -3, 0, 3, 4)] == ["good", "even", "even", "even", "bad"]
    assert trials.tone(None, 3) is None
    assert trials.stats([40, 41, 39, 40], [40, 41, 39, 40])["consistency"] == "tight"
    assert trials.stats([60, 100, 140, 80], [60, 100, 140, 80])["consistency"] == "loose"


def test_a_best_has_a_small_fixed_band_not_a_share_of_it():
    # Any time under a best is green (a record), level or up to two seconds over grey, further over red,
    # however long the best is: a new floor record 6 s under a 9:28 best is green, not grey.
    assert [trials.best_tone(delta) for delta in (-6, -1, 0, 2, 3, 40)] == ["good", "good", "even", "even", "bad", "bad"]
    assert trials.best_tone(None) is None
    assert trials._versus_best(562, 568)["bestTone"] == "good"
    assert trials._versus_best(571, 568)["bestTone"] == "bad"


def test_a_growing_deficit_stays_red_through_the_floor_and_at_its_finish(tmp_path, shown_as_endgame):
    # Four earlier floors of 743 s; this run loses 40 s in its Ritual room and keeps the deficit.
    log = TrialLog(hours=1)
    for index in range(4):
        log.lines += sekhema(TrialLog(hours=1 + index), slow=0).lines
    part = sekhema(TrialLog(hours=6), slow=40)
    mid = TrialLog()
    mid.lines = log.lines + part.lines[: next(i for i, line in enumerate(part.lines) if "Good riddance" in line) + 1]
    trial = live_state(companion_for(tmp_path / "mid", mid).tracker, SHIPPED, now=stamp("01:21:30", hours=6))["trial"]
    assert trial["pace"]["seconds"] > trial["pace"]["band"] and trial["pace"]["tone"] == "bad", "behind the medians mid-floor"
    end = TrialLog()
    end.lines = log.lines + part.lines[: next(i for i, line in enumerate(part.lines) if "I knew you would succeed" in line) + 1]
    trial = live_state(companion_for(tmp_path / "end", end).tracker, SHIPPED, now=stamp("01:31:20", hours=6))["trial"]
    par = trial["floor"]["par"]
    # 783 s against the median floor of 743 s: 40 s behind, which the uncapped 8% band (59 s) would
    # have called level. The floor's result keeps the rooms-so-far band, capped at 20 s.
    assert (par["median"], par["delta"], par["tone"]) == (743, 40, "bad")
    assert par["band"] == trial["pace"]["band"] <= trials.BAND_MAX_SECONDS


def test_the_summary_floor_header_carries_its_deltas_to_each_best(tmp_path):
    companion = several(tmp_path)
    store = companion.trials
    runs = sorted((store.get(row["id"]) for row in store.recent()), key=lambda run: run["started"])
    fifth = runs[4]
    floor = trials.summary(fifth, trials.Comparison(fifth, store._comparable(fifth)))["floors"][0]
    # 753 s against the best floor overall (713 s, the warrior's) and of the class (743 s).
    assert floor["best"] == {"overall": 713, "class": 743}
    assert floor["delta"] == {"overall": 40, "class": 10}
    assert floor["tone"] == {"overall": "bad", "class": "bad"} and floor["pb"] == {"overall": False, "class": False}
    # A folded floor's one gap to a best: the class's when there is one.
    assert floor["record"] == {"which": "class", "best": 743, "delta": 10, "tone": "bad", "pb": False}
    # The warrior's 713 s beat every earlier floor (743 s at best): a green new best overall, and no
    # earlier run of its class to compare with.
    warrior = runs[5]
    floor = trials.summary(warrior, trials.Comparison(warrior, store._comparable(warrior)))["floors"][0]
    assert floor["delta"] == {"overall": -30, "class": None}
    assert floor["tone"] == {"overall": "good", "class": None} and floor["pb"] == {"overall": True, "class": False}
    # No earlier floor of its class: the folded floor's gap is to the best overall, a new best.
    assert floor["record"] == {"which": "overall", "best": 743, "delta": -30, "tone": "good", "pb": True}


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


def test_the_header_figures_name_what_they_cover_and_against_what():
    # The split is the run's (the attempt's) time at a boundary, never a room's own time.
    assert trials.split_words("room 3 exit") == "Run at room 3 exit"
    assert trials.split_words("round 6 end", "chaos") == "Attempt at round 6"
    assert trials.split_words("floor 1 end") == "Run at floor 1 end"
    assert trials.versus_words(18, "best Stormweaver") == "behind best Stormweaver"
    assert trials.versus_words(-4, "best overall") == "ahead of best overall"
    assert trials.versus_words(0, "best Stormweaver") == "level with best Stormweaver"
    # The median figure is run pace too, its caption what it covers.
    assert (trials.pace_words("sekhema", 3), trials.pace_scope("sekhema", 3)) == ("Run vs median", "rooms so far")
    assert (trials.pace_words("sekhema", 8, floor=2), trials.pace_scope("sekhema", 8, floor=2)) == ("Floor 2 vs median", "whole floor")
    assert (trials.pace_words("chaos", 0), trials.pace_scope("chaos", 0)) == ("Attempt vs median", "rounds so far")
    assert trials.pace_scope("chaos", 1) == "round 1"
    assert trials.pace_scope("chaos", 6) == "rounds 1–6"


def test_the_unknown_rooms_clock_is_tinted_by_its_ladder():
    rows = [
        {"type": "escape", "best": 30, "median": 40, "until": 12},
        {"type": "room", "best": 50, "median": 57, "until": None},
        {"type": "ritual", "best": 91, "median": 114, "until": None},
    ]
    # Never green, even under every candidate's best: the type is a guess.
    assert trials.ladder_tone(rows, 10) == "even"
    assert trials.ladder_tone(rows, 40) == "even"
    # Past the Escape room's grace its median no longer counts: 41 s is past it but still white.
    assert trials.ladder_tone(rows, 41) == "even"
    # White up to the slowest median, red past every median.
    assert trials.ladder_tone(rows, 60) == "even"
    assert trials.ladder_tone(rows, 114) == "even"
    assert trials.ladder_tone(rows, 115) == "bad"
    assert trials.ladder_tone([], 30) == "even"


def test_a_segment_without_a_completion_line_is_an_untimed_gap():
    assert trials.key_label("unknown@1") == "Untimed gap"
    assert trials.key_icon("unknown@1") == "unknown", "its own glyph, not the other room's doorway"
    assert trials.key_label("room@1") == "Other room" and trials.key_icon("room@1") == "room"


def test_a_rows_verdict_is_its_trend_else_its_consistency():
    # The trend measures the recent half's median against the earlier half's, not the chart's ends:
    # 1400 → 1060 at the ends is −5:40, but the halves' medians are 1300 and 1068, −3:52.
    series = [1400, 1300, 1200, 1100, 1068, 1060]
    assert trials.trend_change(series) == 1068 - 1300
    row = trials.stats(series, series)
    assert row["verdict"] == {"kind": "faster", "tone": "good", "by": -232, "flat": False}
    assert trials.stats([80, 80, 100, 100], [80, 80, 100, 100])["verdict"]["kind"] == "slower"
    assert trials.stats([60, 61, 60, 61], [60, 61, 60, 61])["verdict"] == {"kind": "consistent", "tone": "good", "by": None, "flat": True}
    assert trials.stats([60, 70, 60, 70], [60, 70, 60, 70])["verdict"] == {"kind": "varies", "tone": "even", "by": 5, "flat": True}
    # Too few trials for a trend: the consistency alone; one trial says nothing.
    assert trials.stats([60, 61], [60, 61])["verdict"] == {"kind": "consistent", "tone": "good", "by": None, "flat": False}
    assert trials.stats([60], [60])["verdict"] is None and trials.stats([], [])["verdict"] is None


BOSS3 = ("Beware the scorpion's sting.", "This was the end of the Trial in my time... But I sense another being resides here.")
BOSS4 = ("This battle is our sacred duty.", "I understand now. Perhaps my purpose was to be here, to aid you in this, all along.")


def four_floor_run(hours: int, slow: int = 0, floors: int = 4) -> TrialLog:
    """A whole endgame run from 01:01:00 through Caverns, Ruins, Depths and the Abyss (or its first
    floors): two rooms and the boss on each, the later floors slower; slow adds seconds to each room."""
    log = TrialLog(hours=hours)
    character(log, "01:00:00", named="Stormweaver", level=82)
    log.zone("01:00:00", "G2_13", 65)
    at = 3660
    clock = lambda s: f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}"  # noqa: E731
    for number, boss in list(zip((1, 2, 3, 4), (BOSS1, BOSS2, BOSS3, BOSS4)))[:floors]:
        log.zone(clock(at), f"Sanctum_{number}_Foyer_{min(number, 3)}", 80, seed=hours * 10 + number)
        for line, seconds in (("Impressive endurance.", 30 + 10 * number), ("Good riddance.", 60 + 15 * number)):
            at += seconds + slow
            log.balbala(clock(at), line)
        log.balbala(clock(at + 10), boss[0])
        at += 60 + 20 * number
        log.balbala(clock(at), boss[1])
        at += 30
    log.zone(clock(at), "G2_13", 65)
    return log


def test_a_four_floor_summary_opens_the_last_floor_and_heads_each_with_its_own_median(tmp_path):
    companion = companion_for(tmp_path, _joined(*(four_floor_run(hours, slow) for hours, slow in ((1, 30), (3, 20), (5, 10), (7, 0)))))
    store = companion.trials
    last = store.get(4)
    assert [floor["number"] for floor in last["data"]["floors"]] == [1, 2, 3, 4]
    view = trials.summary(last, trials.Comparison(last, store._comparable(last)))
    assert view["collapsed"] and view["openFloor"] == 4, "four floors: one open at a time, the last played"
    rows = {row["key"]: row for row in view["floorRows"]}
    assert list(rows) == ["floor1", "floor2", "floor3", "floor4"]
    depths = rows["floor3"]
    assert (depths["label"], depths["floor"], depths["trials"]) == ("Depths", 3, 4)
    # Depths: two rooms of 60 and 105 s, the boss's 120 s, each run 2 × slow longer.
    assert [point["seconds"] for point in depths["series"]] == [345, 325, 305, 285]
    assert depths["verdict"]["kind"] == "faster" and depths["series"][-1]["current"]
    assert {row["floor"] for row in view["types"]} == {1, 2, 3, 4}
    assert [row["label"] for row in view["types"] if row["key"].startswith("boss")] == ["Rattlecage", "Terracotta Sentinels", "Ashar", "Zarokh"]
    two = trials.summary(store.get(1), trials.Comparison(store.get(1), store._comparable(store.get(1))))
    assert two["collapsed"] and two["openFloor"] == 4
    short = floors_log(tmp_path / "two")
    third = short.trials.get(3)
    view = trials.summary(third, trials.Comparison(third, short.trials._comparable(third)))
    assert view["collapsed"] and view["openFloor"] == 2, "two floors: one open at a time too, so the summary fits a landscape screen"


def test_a_four_floor_lobby_leads_with_the_first_floor_and_keeps_the_rest_compact(tmp_path):
    companion = companion_for(tmp_path, _joined(*(four_floor_run(hours, slow) for hours, slow in ((1, 30), (3, 20), (5, 10)))))
    for row in companion.trials.recent():
        companion.trials.dismiss(row["id"])
    plan = live_state(companion.tracker, SHIPPED, now=stamp("01:00:00", hours=7))["trial"]
    assert plan["phase"] == "plan" and plan["compact"] and plan["next"] == 1
    assert [(floor["number"], floor["name"], floor["lead"]) for floor in plan["floors"]] == [
        (1, "Caverns", True), (2, "Ruins", False), (3, "Depths", False), (4, "Abyss", False)]
    assert plan["floors"][3]["boss"]["label"] == "Zarokh" and plan["floors"][2]["boss"]["label"] == "Ashar"
    assert [room["type"] for room in plan["floors"][3]["rooms"]] == ["escape", "ritual"], "fastest first on every floor"
    two = floors_log(tmp_path / "two")
    for row in two.trials.recent():
        two.trials.dismiss(row["id"])
    plan = live_state(two.tracker, SHIPPED, now=stamp("01:10:00", hours=5) + 120)["trial"]
    assert not plan["compact"] and plan["floors"][0]["lead"], "two floors: both full size, the first leading"


def test_a_finished_floor_moves_the_run_clock_caption_to_the_next_floor_end(tmp_path):
    log = _joined(*(four_floor_run(hours, slow) for hours, slow in ((1, 20), (3, 0))))
    part = four_floor_run(5, 10)
    part.lines = part.lines[: next(i for i, line in enumerate(part.lines) if "I knew you would succeed" in line) + 1]
    companion = companion_for(tmp_path, _joined(log, part))
    trial = live_state(companion.tracker, SHIPPED, now=stamp("01:05:00", hours=5))["trial"]
    assert trial["floor"]["done"] and trial["checkpoint"]["split"] == "Run at floor 1 end"
    # Floor 1's end is behind the run; the caption is the best run's time to the end of floor 2.
    assert (trial["target"]["label"], trial["target"]["floor"]) == ("best to floor 2 end", 2)
    assert trial["target"]["seconds"] == 40 + 75 + 80 + 30 + 50 + 90 + 100


def test_statistics_helpers():
    assert trials.trend([100, 100, 90, 80]) == "faster"
    assert trials.trend([100, 101, 100, 99]) == "flat"
    assert trials.trend([80, 80, 100, 100]) == "slower"
    assert trials.trend([1, 2, 3]) is None
    assert trials.spread([10, 20]) == 10 and trials.spread([5]) is None
    assert trials.stats([], [])["count"] == 0


# ---------- the summary on the page ----------


def test_the_summary_shows_after_the_trial_until_closed_or_played_past(tmp_path, shown_as_endgame):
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


def test_trial_fixtures_have_the_shape_the_server_produces(tmp_path, shown_as_endgame):
    companion = companion_for(tmp_path, sekhema(TrialLog()))
    summary = live_state(companion.tracker, SHIPPED, now=stamp("01:32:30"))["trial"]
    names = sorted(path.stem for path in (WEB_DIR / "fixtures").glob("trial-*.json"))
    assert len(names) >= 10
    for name in names:
        doc = json.loads((WEB_DIR / "fixtures" / f"{name}.json").read_text(encoding="utf-8"))
        assert doc["example"] is True
        trial = doc["state"]["trial"]
        assert trial["phase"] in ("live", "summary", "plan") and trial["kind"] in ("sekhema", "chaos")
        assert trial["character"]["name"].startswith("Example"), "fixtures use made-up characters only"
        if trial["phase"] == "summary" and trial["kind"] == "sekhema":
            assert set(trial) == set(summary), name
