"""The companion leads by itself: the zone's goal (views.zone_goal), runs paused by maps, clocks that stop
with the game, baselines that need proof, and zones nobody has written notes for. Every log line here is
synthetic and every name invented."""

import pytest

from poe2agent.companion import glasses, unknown
from poe2agent.companion.areas import act_of, act_title, place
from poe2agent.companion.logwatch import Event, parse_line
from poe2agent.companion.plan import base_class
from poe2agent.companion.server import WEB_DIR
from poe2agent.companion.tracker import QUIET_SECONDS
from poe2agent.companion.views import act_seconds, choose_baseline, live_state, route_steps, with_side_rewards, zone_exits, zone_goal
from test_companion_campaign_signals import HERO, SHIPPED, begun, companion_for

MAPPER = "ExampleMonk"


def state_of(tmp_path, log, after=0):
    tracker = companion_for(tmp_path, log).tracker
    return live_state(tracker, SHIPPED, now=tracker.last_line + after)


def goal_of(tmp_path, log):
    state = state_of(tmp_path, log)
    assert [step["index"] for step in state["steps"] if step["status"] == "current"] == ([] if state["goal"]["step"] is None else [state["goal"]["step"]])
    assert glasses.view(state)["do"] == state["goal"]["text"], "the tablet's current step and the glasses say the same"
    return state["goal"]["text"]


# ---------- the goal ----------


@pytest.mark.parametrize("zone_id", [zone_id for act in SHIPPED.acts if act.get("route") for zone_id in act["zones"]])
def test_no_zone_leads_with_a_hint_the_log_cannot_confirm(zone_id):
    zone = SHIPPED.zone(zone_id)
    steps = with_side_rewards(route_steps(None, SHIPPED, zone, None), SHIPPED.act(zone_id))
    goal = zone_goal(SHIPPED, zone, steps, zone_exits(SHIPPED, zone, [], steps))
    if goal["step"] is None:
        assert goal["text"] == zone["objective"]
        return
    step = zone["steps"][goal["step"]]
    assert step.get("zone") or step.get("doneWhen") or step.get("drop") or step.get("kind") == "boss"
    assert step.get("kind") != "waypoint" and goal["text"] == step["text"]


def test_a_boss_beaten_moves_the_goal_to_what_follows(tmp_path):
    log = begun().zone("G3_town", 44).zone("G3_17", 44)
    assert goal_of(tmp_path / "a", log) == "Kill Doryani, Royal Thaumaturge (act boss)"
    log.line("Doryani: The power of the Vaal!")
    assert goal_of(tmp_path / "b", log) == "Kill Doryani, Royal Thaumaturge (act boss)", "his voice is the fight, not its end"
    log.line("Doryani: Ugh... how could this happen...?")
    state = state_of(tmp_path / "c", log)
    assert state["goal"]["text"] == "Portal to town and talk to Doryani to trigger the Cataclysm"
    assert [step["status"] for step in state["steps"]][:4] == ["done", "done", "done", "current"], "the way to him is done with him"


def test_a_boss_beaten_without_a_word_before_is_confirmed_without_a_time(tmp_path):
    log = begun().zone("G4_town", 50).zone("G4_4_2", 52).line("Yama The White: Ahhh! Okay, okay. Yama sees you.")
    state = state_of(tmp_path, log, after=5)
    boss = next(boss for boss in state["run"]["bosses"] if boss["name"] == "Yama, the White")
    assert boss["defeated"] and boss["seconds"] is None and boss["at"] is None
    assert glasses.view(state)["note"]["text"] == "Boss defeated"


def test_a_reward_moves_the_goal_on(tmp_path):
    chapel = begun().zone("G4_town", 45).zone("G4_5_1", 46)
    assert goal_of(tmp_path / "a", chapel) == "Kill monsters until the Chapel Key drops"
    chapel.got("30% increased Life Recovery from [Flask|Flasks]")
    assert goal_of(tmp_path / "b", chapel) == "Find the Solitary Confinement entrance"
    altar = begun().zone("G3_town", 44).zone("G3_16", 44)
    # The heart drops in Aggorat itself, so finding it is the first goal there.
    assert goal_of(tmp_path / "c", altar) == "Kill Vaal Goliaths and Overseers until a Sacrificial Heart drops"
    altar.points()
    assert goal_of(tmp_path / "d", altar) == "Find the long stairs to The Black Chambers"


def test_an_item_to_kill_for_leads_first_and_is_a_note_after_the_boss(tmp_path):
    log = begun().zone("G2_town", 16).zone("G2_4_1", 22)
    state = state_of(tmp_path / "a", log)
    assert (state["goal"]["text"], state["goal"]["note"]) == ("Kill snakes until the Kabala Clan Relic drops", "Then: kill Kabala, Constrictor Queen")
    log.points()
    state = state_of(tmp_path / "b", log)
    assert state["goal"]["text"] == "Take the exit tile, usually the far corner"
    assert state["drop"] is None and state["verdict"]["kind"] != "drop", "nothing is left to tap away"
    assert glasses.view(state)["note"]["text"] == "If it has not dropped: Kabala Clan Relic"


def test_a_trip_to_town_proves_no_boss_beaten(tmp_path):
    log = begun().zone("G1_8", 10).zone("G1_town", 15).zone("G1_8", 10)
    assert goal_of(tmp_path / "a", log) == "Kill Draven, the Eternal Praetor and loot the key piece"
    # Draven has no known last words: going on as after a win is what shows it.
    log.line("Draven, the Eternal Praetor: Perish!").zone("G1_7", 9).zone("G1_8", 10)
    assert goal_of(tmp_path / "b", log) == "Go to Tomb of the Consort"


def seals(tmp_path, log):
    state = state_of(tmp_path, log)
    return next(step for step in state["steps"] if step["text"].startswith("Activate the 3 Runic Seals"))["status"]


def test_a_step_done_never_reopens_and_needs_what_comes_before_it(tmp_path):
    log = begun().zone("G1_4", 4).zone("G1_town", 15).zone("G1_4", 4).zone("G1_6", 5).zone("G1_4", 4)
    assert seals(tmp_path / "a", log) == "todo", "an early trip to town"
    log.zone("G1_5", 5).line("The Rust King: For the clan!").zone("G1_4", 4).zone("G1_town", 15).zone("G1_4", 4)
    assert seals(tmp_path / "b", log) == "current", "that trip was for Renly's spikes"
    log.zone("G1_town", 15).zone("G1_4", 4)
    assert seals(tmp_path / "c", log) == "done"
    log.zone("G1_5", 5).line("The Rust King: For the clan!").zone("G1_6", 5).zone("G1_4", 4)
    assert seals(tmp_path / "d", log) == "done"
    # A log that misses the trips to town: the Cemetery is closed until the seals are done.
    gaps = begun().zone("G1_4", 4).zone("G1_5", 5).line("The Rust King: For the clan!").zone("G1_4", 4).zone("G1_6", 5)
    assert seals(tmp_path / "f", gaps.zone("G1_4", 4)) == "current"
    assert seals(tmp_path / "g", gaps.zone("G1_6", 5).zone("G1_7", 7).zone("G1_4", 4)) == "done"
    # Ignagduk's spear: not before her skull, whatever the trips to town.
    bog = begun().zone("G3_town", 33).zone("G3_7", 36).zone("G3_town", 33).zone("G3_7", 36)
    assert [step["status"] for step in state_of(tmp_path / "e", bog)["steps"]][-1] == "todo"


@pytest.mark.parametrize("zone_id", [zone_id for act in SHIPPED.acts for zone_id, zone in act["zones"].items() if any(isinstance(step, dict) and (step.get("doneWhen") or {}).get("zone") for step in zone.get("steps") or [])])
def test_no_way_back_to_town_reopens(tmp_path, zone_id):
    """A trip out of the zone after each thing the log can confirm in it, and one before."""
    zone = SHIPPED.zone(zone_id)
    tracker = companion_for(tmp_path, begun()).tracker
    when, visits, seen, done = 100.0, [], {}, set()
    back = {step["doneWhen"]["zone"] for step in zone["steps"] if isinstance(step, dict) and (step.get("doneWhen") or {}).get("zone")}

    def visit(area):
        nonlocal when
        if visits:
            visits[-1]["left"] = when
        visits.append({"area": area, "entered": when, "left": None, "reason": None})
        when += 10

    def check():
        now = {step["index"] for step in route_steps(tracker, SHIPPED, zone, 1, visits, seen) if step["status"] == "done"}
        assert done <= now, f"reopened: {sorted(done - now)}"
        done.update(now)

    for step in [{}, *zone["steps"], {}]:
        visit(zone_id)
        what = step.get("doneWhen") or {} if isinstance(step, dict) else {}
        names = what.get("upgrade") or what.get("boss") or []
        for name in names if isinstance(names, list) else [names]:
            seen.setdefault(name, {"first_seen": when, "confirmed": when, "collected": when if what.get("upgrade") else None})
            when += 10
        check()
        for area in [step["zone"]] if isinstance(step, dict) and step.get("zone") else sorted(back):
            visit(area)
            check()
            visit(zone_id)
            check()


def test_every_surface_says_the_goal(tmp_path):
    farm = begun()
    farm.lines[1] = farm.lines[1].replace("level 70", "level 15")
    state = state_of(tmp_path / "farm", farm.zone("G2_town", 16).zone("G2_9_1", 29))
    assert state["verdict"]["kind"] == "farm-here" and state["goal"]["text"] == glasses.view(state)["do"] == "Farm here"
    assert state["goal"]["step"] is not None, "the route's step stays marked in the list"
    page = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    flash = page[page.index("function zoneFlashHtml"):page.index("function reducedMotion")]
    card = page[page.index("function zoneTileHtml"):page.index("function dropReward")]
    assert "state.goal.text" in flash and "esc(verdict.headline)" not in flash
    assert "st.goal.text" in card and "Push on" not in card


def test_a_boss_heard_outside_its_zone_is_not_met(tmp_path):
    log = begun().zone("G1_8", 10).line("Asinia, the Praetor's Consort: I am here, my beloved...")
    assert companion_for(tmp_path, log).tracker.bosses_seen(1) == {}


def test_a_way_out_opened_elsewhere_waits(tmp_path):
    log = begun().zone("G3_town", 33).zone("G3_3", 34).points().zone("G3_2_1", 35).zone("G3_3", 34)
    assert "Matlan" not in goal_of(tmp_path / "a", log)
    log.zone("G3_6_2", 38).zone("G3_3", 34)
    assert goal_of(tmp_path / "b", log) == "Use the Large Soul Core on the Stone Altar and enter The Matlan Waterways"


@pytest.mark.parametrize("before, zone_id, town, take, way_on", [
    ("G1_town", "G1_13_1", ("G1_town", 15), "Loot Una's Lute Box in her hut near a checkpoint", "Continue to the far wall and follow it to the Village exit"),
    ("G2_town", "G2_8", ("G2_town", 32), "Loot the letter from the Fallen Dekhara", "Exit on the far edge of the building section"),
])
def test_an_item_for_a_permanent_reward_leads_before_the_way_out(tmp_path, before, zone_id, town, take, way_on):
    log = begun().zone(before, 15).zone(zone_id, 12)
    state = state_of(tmp_path / "a", log, after=130)
    assert goal_of(tmp_path / "b", log) == take and state["goal"]["at"]
    assert glasses.view(state)["note"]["text"] == f"Then: go to {'Ogham Village' if zone_id == 'G1_13_1' else 'Path of Mourning'}"
    # Back in town it is to hand in; on the next visit only the way on is left.
    back = log.zone(*town).zone(zone_id, 12)
    assert goal_of(tmp_path / "c", back) == way_on


def test_a_hand_in_or_a_later_errand_never_leads_like_an_item_to_take():
    zone = SHIPPED.zone("G4_2_2")
    steps = [{"text": raw, "index": index, "status": "todo"} if isinstance(raw, str) else {**raw, "index": index, "status": "todo"} for index, raw in enumerate(zone["steps"])]
    for step in steps[:steps.index(next(step for step in steps if step["text"].startswith("Town: get Verisium")))]:
        step["status"] = "done"
    link = {"when": "now", "do": "Return to Freya and kill Omniphobia", "detect": None, "pickup": False}
    assert zone_goal(SHIPPED, zone, steps, None, None, link)["text"] == "Town: get Verisium Spikes from Dannig", "the spikes come first"
    marked = [link["do"] for act in SHIPPED.acts for chain in act.get("chains") or [] for link in chain["links"] if link.get("pickup")]
    assert marked == ["Loot Una's Lute Box in her hut near a checkpoint", "Loot the letter from the Fallen Dekhara"]


def test_what_can_be_skipped_is_listed_and_never_leads(tmp_path):
    # The Devourer's cave is not a goal, and its way in is not one to find.
    log = begun().zone("G1_town", 15).zone("G1_2", 2)
    state = state_of(tmp_path / "a", log)
    assert "Beira" in state["goal"]["text"]
    assert [item["name"] for item in state["exits"]["items"] if not item["optional"]] == ["The Grelwood"]
    here = [item["what"] for item in state["skips"] if item["here"]]
    assert sorted(here) == ["Abandoned Stash (Clearfell)", "The Devourer"]
    assert all(item["lose"] and item["zoneName"] for item in state["skips"])
    # Lachlann's ring can wait: the way on leads once he is beaten, and town has no errand for it.
    log.zone("G1_4", 4).zone("G1_5", 5).line("The Rust King: For the clan!").zone("G1_town", 15).zone("G1_7", 7).zone("G1_8", 7)
    log.zone("G1_7", 7).zone("G1_9", 8).zone("G1_7", 7).line("Lachlann of Endless Lament: Together... at last...")
    assert goal_of(tmp_path / "b", log).startswith("Exit to the Hunting Grounds")
    town = state_of(tmp_path / "c", log.zone("G1_town", 15))
    assert not any(chain["id"] == "runed-spikes" for chain in town["chains"])


def test_reminders_on_the_glasses(tmp_path):
    spikes = begun().zone("G1_5", 5).line("The Rust King: For the clan!").zone("G1_town", 15)
    town = glasses.view(state_of(tmp_path / "a", spikes))
    assert town["do"] == "Talk to Renly for the Runed Spikes" and "Left" not in town["note"]["text"]
    left = glasses.view(state_of(tmp_path / "b", spikes.zone("G1_6", 5)))
    assert left["note"]["text"] == "Not done: Talk to Renly for the Runed Spikes"
    errand = {"verdict": {"kind": "chain", "headline": "Give it back", "chain": {"detect": {"upgrade": "The Lute"}}}, "mode": "items"}
    behind = {"zoneName": "Farmlands", "upgrades": [], "exits": ["Village"], "links": []}
    assert glasses.view({**errand, "leftBehind": behind})["note"] is None, "an exit does not compete with a hand-in"
    assert glasses.view({"mode": "items", "leftBehind": behind})["note"]["text"] == "Left behind: an exit in Farmlands"
    lute = {**behind, "upgrades": [{"name": "The Lute", "upgrade": "+2 passives"}]}
    assert glasses.view({**errand, "leftBehind": lute})["note"] is None, "the errand brings that very reward"


# ---------- maps while a run is open ----------


def test_a_map_pauses_the_run_until_the_next_campaign_zone(tmp_path):
    log = begun().zone("G1_2", 2)
    log.lines[1] = log.lines[1].replace("level 70", "level 17")
    log.zone("HideoutExample", 65, stay=60).zone("MapExampleGrove", 74, stay=30)
    log.line(f": {MAPPER} has been slain.").line(f": {MAPPER} (Monk) is now level 83")
    log.line(": ExampleFriend has joined the area.").line(": ExampleFriend has been slain.")
    companion = companion_for(tmp_path / "a", log)
    tracker = companion.tracker
    state = live_state(tracker, SHIPPED, now=tracker.last_line + 5)
    assert state["run"] is None and state["maps"]["map"]["deaths"] == 1 and state["maps"]["character"]["level"] == 83
    assert glasses.view(state)["do"] != "Push on"
    run = tracker.active_run()
    assert (run["status"], run["character"], run["level"]) == ("active", HERO, 17)
    log.zone("HideoutExample", 65, stay=300).zone("G1_2", 2, stay=100).line(f": {HERO} (Sorceress) is now level 18")
    tracker = companion_for(tmp_path / "b", log).tracker
    assert tracker.active_run()["id"] == run["id"] and tracker.active_run()["level"] == 18
    assert [visit["area"] for visit in tracker.visits(run["id"])] == ["G1_1", "G1_2", "HideoutExample", "G1_2"]
    assert tracker.db.execute("select count(*) from deaths where run_id = ?", (run["id"],)).fetchone()[0] == 0
    assert tracker.played_seconds(run["id"], tracker.last_line) == 20 + 120 + 60 + 30 + 20, "no second of the map or of its hideout"


def test_idle_time_goes_on_across_a_switch_to_a_map_and_back(tmp_path):
    tracker = companion_for(tmp_path, begun()).tracker
    start = tracker.last_line

    def enter(area, when):
        tracker.note_time(when)
        tracker.handle(Event("zone", when, {"area": area, "areaLevel": 2, "seed": "1"}))

    def intervals():
        return [tuple(row) for row in tracker.db.execute("select run_id, started - ?, ended - ? from afk order by id", (start, start))]

    tracker.note_input(start, start + 100)
    assert tracker.afk and intervals() == [(1, 0, None)]
    enter("MapExampleGrove", start + 200)
    assert intervals() == [(1, 0, 200), (0, 200, None)]
    tracker.note_input(start, start + 300)  # still nothing pressed
    assert tracker.afk and tracker.afk_since() == start + 200
    enter("G1_2", start + 400)
    tracker.note_input(start, start + 500)
    assert tracker.afk and intervals() == [(1, 0, 200), (0, 200, 400), (1, 400, None)]
    tracker.note_input(start + 510, start + 510)
    assert not tracker.afk and intervals()[-1] == (1, 400, 510)


def test_only_a_real_map_finishes_a_run(tmp_path):
    future = begun().zone("G4_11_2", 54).zone("G6_3", 70).zone("Z9_1", 72)
    tracker = companion_for(tmp_path / "a", future).tracker
    assert tracker.active_run() is not None and [visit["area"] for visit in tracker.visits(1)][-2:] == ["G6_3", "Z9_1"]
    assert companion_for(tmp_path / "b", future.zone("MapExampleGrove", 65)).tracker.run(1)["status"] == "finished"


# ---------- baselines ----------


def test_an_act_is_a_baseline_only_with_proof_that_it_was_finished(tmp_path):
    log = begun().zone("G1_2", 2).zone("HideoutExample", 65)  # gave up, and idled in the hideout
    tracker = companion_for(tmp_path / "a", log).tracker
    assert act_seconds(tracker, SHIPPED, 1, "Act 1") is None and act_seconds(tracker, SHIPPED, 1, "Other") is None
    boss = begun().zone("G1_15", 15).line("The Hooded One: Allow me to clear your mind", gap=40)
    tracker = companion_for(tmp_path / "b", boss.zone("G1_town", 15)).tracker
    assert act_seconds(tracker, SHIPPED, 1, "Act 1") == 20 + 120 + 40, "up to the act boss's defeat"
    tracker.stop_run(tracker.last_line)
    assert choose_baseline(tracker, SHIPPED, -1, "Act 1")["run"] == 1
    moved = companion_for(tmp_path / "c", begun().zone("G2_1", 16)).tracker
    assert act_seconds(moved, SHIPPED, 1, "Act 1") == 20 + 120 and act_seconds(moved, SHIPPED, 1, "Act 2") is None


# ---------- clocks ----------


def test_the_afk_line_is_read_whatever_follows_it():
    stamp = "2026/11/24 10:00:00 123456 abcd1234 [INFO Client 1] "
    on = parse_line(stamp + ': AFK mode is now ON. Autoreply "back when the next patch is ON or OFF"')
    assert on.kind == "afk" and on.data == {"on": True}
    assert parse_line(stamp + ": AFK mode is now OFF.").data == {"on": False}


def test_chat_does_not_keep_the_clocks_going_while_away_or_after_the_game_was_closed(tmp_path):
    log = begun().zone("G1_3", 3)
    log.line(': AFK mode is now ON. Autoreply "away"', gap=300)
    for _ in range(60):  # ten hours of global chat, without a pause long enough to be a gap
        log.line("#ExampleTrader: selling", gap=595)
    companion = companion_for(tmp_path, log)
    tracker = companion.tracker
    state = live_state(tracker, SHIPPED, now=tracker.last_line + 5)
    assert state["zoneSeconds"] == 300 and state["run"]["seconds"] == 20 + 120 + 300 and state["game"]["ticking"] is False
    assert glasses.view(state)["clock"]["running"] is False
    log.line("#ExampleTrader: selling", gap=595)
    log.lines.append(log.lines[-1].split(" 123456")[0] + " ***** LOG FILE OPENING *****")
    log.line("#ExampleTrader: selling", gap=300).line("Precalc", gap=300)
    tracker = companion_for(tmp_path / "started", log).tracker
    assert tracker.played_seconds(1, tracker.last_line) == 20 + 120 + 300, "the character is in no zone until the log names one"


def test_a_game_start_without_the_flag_ends_the_visit_where_the_log_stopped(tmp_path):
    log = begun().zone("G1_3", 3).line("noise", gap=100)
    log.seconds += 400  # closed, and started again before the silence became a gap
    log.line("noise", gap=0)
    log.lines[-1] = log.lines[-1].split(" 123456")[0] + " ***** LOG FILE OPENING *****"
    log.zone("G1_3", 3, stay=50).line("noise", gap=10)
    tracker = companion_for(tmp_path, log).tracker
    assert tracker.played_seconds(1, tracker.last_line) == 20 + 120 + 100 + QUIET_SECONDS + 10


def test_no_clock_ever_goes_back(tmp_path):
    log = begun().zone("G1_3", 3).line("noise", gap=40)
    companion = companion_for(tmp_path, log)
    tracker = companion.tracker
    last, shown = tracker.last_line, []
    for after in (0, 30, 59, 61, 300, 599, 601, 5000):
        state = live_state(tracker, SHIPPED, now=last + after)
        shown.append((state["zoneSeconds"], state["run"]["seconds"], state["run"]["actSeconds"]))
    log.line("noise", gap=5000)
    with companion.tailer.path.open("a", encoding="utf-8") as handle:
        handle.write(log.lines[-1] + "\n")
    companion.poll()
    for after in (0, 30):
        state = live_state(tracker, SHIPPED, now=tracker.last_line + after)
        shown.append((state["zoneSeconds"], state["run"]["seconds"], state["run"]["actSeconds"]))
    assert shown == sorted(shown) and shown[-1][0] == 40 + QUIET_SECONDS + 30
    assert tracker.unknown_gaps(1)[0]["seconds"] == 5000 - QUIET_SECONDS


# ---------- zones without notes ----------


def test_one_function_places_every_area():
    areas = {
        "G1_1": ("campaign", "Act 1"), "G4_town": ("town", "Act 4"), "G5_1": ("campaign", "Act 5"), "G6_town": ("town", "Act 6"),
        "P1_1": ("campaign", "Interludes"), "P3_Town": ("town", "Interludes"), "P4_1": ("campaign", None),
        "HideoutExample": ("hideout", None), "G_Endgame_Town": ("town", None), "MapExampleGrove": ("map", None),
        "ExpeditionLogBook_Reef": ("expedition", None), "Sanctum_1_Foyer_1": ("sanctum", None),
        "Abyss_Hub": ("hub", None), "IncursionHub": ("hub", None), "Abyss_Intro": ("other", None), "Z5_2": ("other", None), None: ("other", None),
    }
    assert {area: tuple(place(area)) for area in areas} == areas
    assert (act_of("G5_1"), act_of("Z5_2"), act_title("G6_2"), act_title("P2_1"), act_title("Z5_2")) == ("Act 5", "Other", "Act VI", "Interludes", None)


@pytest.mark.parametrize(("area", "act"), [("G7_1", "Act VII"), ("G8_1", "Act VIII"), ("Z5_2", None), ("Abyss_Intro", None)])
def test_a_zone_without_notes_shows_its_name_level_and_clocks(tmp_path, area, act):
    log = begun().zone("G4_11_2", 54).line("The Hooded One: It is over, Tavakai.").zone(area, 74)
    log.line("[LOADING SCREEN] (The Example Reach) Duration = 1.5 seconds", gap=2)
    companion = companion_for(tmp_path, log)
    tracker = companion.tracker
    state = live_state(tracker, SHIPPED, now=tracker.last_line + 10)
    assert (state["zoneName"], state["act"], state["noNotes"], state["goal"]["text"]) == ("The Example Reach", act, True, "The Example Reach")
    view = glasses.view(state)
    assert view["do"] == "The Example Reach" and view["clock"]["seconds"] == 12 and view["facts"][0]["text"] == "70/74"
    assert "notes" not in f"{state['hero']}{state['verdict']['headline']}{view}"
    assert tracker.visits(1)[-1]["area"] == area, "it is part of the run"
    found = unknown.unknown_content(tracker, SHIPPED)["zones"]
    assert [(zone["area"], zone["name"]) for zone in found] == [(area, "The Example Reach")]


def test_the_name_of_a_new_zone_is_news_in_a_poll_of_its_own(tmp_path):
    log = begun().zone("G7_1", 54)
    companion = companion_for(tmp_path, log)
    assert companion.state()["goal"]["text"] == "Push on", "never the bare id"
    for again in (True, False):
        log.line("[LOADING SCREEN] (The Example Reach) Duration = 1.5 seconds", gap=1)
        with companion.tailer.path.open("a", encoding="utf-8") as handle:
            handle.write(log.lines[-1] + "\n")
        assert companion.poll(inputs=False, now=companion.tracker.last_line + 1) is again, "the page is told once"
    assert companion.state()["zoneName"] == "The Example Reach"


def test_the_classes_of_1_0():
    assert [base_class(name) for name in ("Shadow", "Assassin", "Infiltrator", "Duelist", "Knight", "Master-at-Arms")] == ["Shadow"] * 3 + ["Duelist"] * 3
    line = "2026/11/24 10:00:00 123456 abcd1234 [INFO Client 1] : Example (Master-at-Arms) is now level 40"
    assert parse_line(line).data["class"] == "Master-at-Arms"
