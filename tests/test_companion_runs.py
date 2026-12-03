"""Campaign companion: run identity, manual starts, baselines, side boss progress, steps, the
silence rule and act totals, on synthetic logs."""

import pytest
from starlette.testclient import TestClient

from poe2agent.companion.content import Content
from poe2agent.companion.server import create_app
from poe2agent.companion.tracker import SILENCE_SECONDS
from poe2agent.companion.views import choose_baseline, live_state, run_report
from test_companion import ACT1, append, content, info, make, stamp, zone  # noqa: F401 - content is a fixture


def test_back_on_the_riverbank_waits_for_a_character(tmp_path, content):
    companion = make(
        tmp_path,
        content,
        [zone(0, "G1_1", 1), info(1, ": Hero (Sorceress) is now level 5"), zone(2, "G1_2", 2), zone(4, "G1_3", 3), zone(6, "G1_1", 1)],
    )
    tracker = companion.tracker
    runs = tracker.runs()
    assert len(runs) == 1 and runs[0]["status"] == "active", "walking back is not evidence of a new character"
    state = live_state(tracker, content, now=tracker.entered + 5)
    assert state["run"]["identity"]["status"] == "uncertain"
    append(tmp_path, info(7, ": Hero (Sorceress) is now level 6"))
    companion.poll()
    assert len(tracker.runs()) == 1 and tracker.identity(runs[0]["id"]) == {"status": "confirmed"}


def test_a_new_character_on_the_riverbank_starts_a_run_from_that_entry(tmp_path, content):
    companion = make(
        tmp_path,
        content,
        [zone(0, "G1_1", 1), info(1, ": Hero (Sorceress) is now level 5"), zone(2, "G1_2", 2), zone(4, "G1_3", 3), zone(6, "G1_1", 1), info(8, ": Hero (Sorceress) is now level 2")],
    )
    runs = companion.tracker.runs()
    assert [(run["character"], run["level"], run["status"]) for run in runs] == [("Hero", 2, "active"), ("Hero", 5, "abandoned")], "a level reset"
    assert [row["area"] for row in companion.tracker.visits(runs[0]["id"])] == ["G1_1"]
    assert runs[0]["partial"] is False and runs[0]["start_area"] == "G1_1"


def test_a_party_member_levelling_is_not_a_new_run(tmp_path, content):
    companion = make(
        tmp_path,
        content,
        [zone(0, "G1_1", 1), info(1, ": Hero (Sorceress) is now level 5"), zone(2, "G1_2", 2), zone(6, "G1_1", 1), info(8, ": Friend (Warrior) is now level 9")],
    )
    runs = companion.tracker.runs()
    assert len(runs) == 1 and runs[0]["character"] == "Hero"
    assert companion.tracker.identity(runs[0]["id"])["status"] == "uncertain", "still waiting for the player's own level-up"


def test_manual_start_mid_campaign_opens_a_visit_and_is_partial(tmp_path, content):
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), zone(2, "G1_3", 3), info(3, "noise")])
    tracker = companion.tracker
    when = tracker.last_line + 10
    run_id = tracker.start_run(when, label="practice", here=True)
    run = tracker.runs()[0]
    assert (run["id"], run["partial"], run["start_area"]) == (run_id, True, "G1_3")
    assert [(row["area"], row["reason"]) for row in tracker.visits(run_id)] == [("G1_3", "manual-start")]
    state = live_state(tracker, content, now=when + 60)
    assert state["run"]["seconds"] == 60 and state["run"]["partial"] is True


def test_manual_start_with_the_game_closed_waits_for_the_next_zone(tmp_path, content):
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), zone(2, "G1_3", 3)])
    tracker = companion.tracker
    run_id = tracker.start_run(tracker.last_line + 2 * SILENCE_SECONDS, here=True)
    assert tracker.visits(run_id) == [] and tracker.runs()[0]["start_area"] is None
    append(tmp_path, zone(30, "G1_2", 2))
    companion.poll()
    run = tracker.runs()[0]
    assert (run["start_area"], run["partial"]) == ("G1_2", True)


def practice_history(tmp_path, content):
    """A slow full run, a fast partial practice run of Act 1, then a new full run in progress."""
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), zone(5, "G1_2", 2), zone(10, "G1_3", 3), zone(15, "G2_1", 16)])
    tracker = companion.tracker
    slow = tracker.runs()[0]["id"]
    fast = tracker.start_run(tracker.last_line + 1, here=True)  # practice from Act 2's first zone ...
    append(tmp_path, zone(20, "G1_2", 2), zone(21, "G1_3", 3), zone(22, "G2_1", 16))  # ... going back over Act 1 quickly
    append(tmp_path, zone(25, "G1_1", 1), info(25, ": Other (Witch) is now level 2", 30), zone(27, "G1_2", 2))
    companion.poll()
    current = tracker.active_run()["id"]
    return companion, slow, fast, current


def test_baseline_prefers_full_runs_and_never_the_run_itself(tmp_path, content):
    companion, slow, fast, current = practice_history(tmp_path, content)
    tracker = companion.tracker
    assert tracker.run(fast)["partial"] == 1 and len({slow, fast, current}) == 3
    choice = choose_baseline(tracker, content, current, "Act 1")
    assert (choice["run"], choice["seconds"], choice["chosen"]) == (slow, 15 * 60, "auto"), "the full run, though slower"
    assert choose_baseline(tracker, content, slow, "Act 1")["run"] == fast, "partial runs only when no full run finished the act"
    with pytest.raises(ValueError):
        choose_baseline(tracker, content, current, "Act 1", explicit=current)
    state = live_state(tracker, content, now=tracker.entered + 30)
    assert state["run"]["baselineRun"] == slow and state["run"]["splits"]["baselineRun"] == slow
    assert state["run"]["versusBest"]["zoneBest"] == 5 * 60 and state["run"]["best"] == 15 * 60, "zone and act from the same run"


def test_report_takes_an_explicit_baseline_and_keeps_sum_of_best_apart(tmp_path, content):
    companion, slow, fast, current = practice_history(tmp_path, content)
    tracker = companion.tracker
    report = run_report(tracker, content, current, baseline=fast)
    assert report["baselineRun"] == fast and report["baselineRuns"] == {"Act 1": fast}
    by_area = {row["area"]: row for row in report["zones"]}
    assert by_area["G1_1"]["best"] is None, "the practice run never entered The Riverbank"
    auto = run_report(tracker, content, current)
    assert auto["baselineRun"] is None and auto["baselineRuns"] == {"Act 1": slow}
    assert {row["area"]: row["best"] for row in auto["zones"]} == {"G1_1": 300, "G1_2": 300}
    assert isinstance(auto["sumOfBest"], int) and "no single run" in auto["sumOfBestNote"]
    with TestClient(create_app(companion)) as client:
        assert client.get(f"/api/runs/{current}?baseline={fast}").json()["baselineRun"] == fast
        assert client.get(f"/api/runs/{current}?baseline={current}").status_code == 400
        assert client.get(f"/api/runs/{current}?baseline=x").status_code == 400


def test_side_bosses_are_encountered_confirmed_and_collected(tmp_path):
    folder = tmp_path / "content"
    folder.mkdir()
    altar = '  - {id: altar, name: The Old Altar, zone: G1_3, reward: "+2 skill points", verdict: recommended, detect: manual}\n'
    (folder / "act1.yaml").write_text(ACT1.replace("zones:\n", altar + "zones:\n", 1).replace("bosses: [The Rust King]", "bosses: [The Rust King, The Old Altar]"))
    content = Content(folder)
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), zone(2, "G1_3", 3), info(3, "The Rust King: Rust!"), info(3, "The Old Altar: hums", 30), zone(4, "G1_town", 15)])
    with TestClient(create_app(companion)) as client:
        state = client.get("/api/state").json()
        progress = {boss["name"]: boss["progress"] for boss in state["sideBosses"]}
        assert progress == {"The Rust King": "confirmed", "The King in the Mists": "open", "The Old Altar": "open"}, "heard counts as beaten; an altar never does"
        assert state["run"]["passivePoints"]["earned"] == 1
        assert [reward["name"] for reward in state["rewardsToCollect"]] == ["The Rust King"]
        assert client.post("/api/bosses", json={"name": "Nobody", "status": "confirmed"}).status_code == 400
        assert client.post("/api/bosses", json={"name": "The Rust King", "status": "dead"}).status_code == 400
        assert client.post("/api/bosses", json={"name": "The Rust King", "status": "confirmed"}).json() == {"ok": True}
        assert client.post("/api/bosses", json={"name": "The Old Altar", "status": "collected"}).json() == {"ok": True}
        state = client.get("/api/state").json()
        assert state["run"]["passivePoints"]["earned"] == 1 + 2
        assert [boss["status"] for boss in state["sideBosses"]] == ["done", "pending", "done"]
        assert [reward["status"] for reward in state["rewardsToCollect"]] == ["confirmed"], "collected rewards leave the reminder"
        client.post("/api/bosses", json={"name": "The Rust King", "status": "open"})
        state = client.get("/api/state").json()
    assert state["sideBosses"][0]["progress"] == "open", "the player's undo wins over the log"


def test_steps_by_canonical_zone_after_entering_and_marked_by_hand(tmp_path, content):
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), zone(1, "G1_3a", 3), zone(2, "G1_2", 2)])
    tracker = companion.tracker
    steps = lambda: [(step["id"], step["status"], step["auto"]) for step in live_state(tracker, content)["steps"]]  # noqa: E731
    assert steps() == [("0", "current", False), ("1", "todo", False), ("2", "todo", False)], "a visit before this zone does not count"
    append(tmp_path, zone(3, "G1_3a", 3), zone(4, "G1_2", 2))
    companion.poll()
    assert steps()[0] == ("0", "done", True), "G1_3a is the Red Vale under another id"
    with TestClient(create_app(companion)) as client:
        assert client.post("/api/steps", json={"area": "G1_2", "step": "0", "done": False}).json() == {"ok": True}
        assert [s["status"] for s in client.get("/api/state").json()["steps"]] == ["current", "todo", "todo"], "undo beats the log"
        client.post("/api/steps", json={"area": "G1_2", "step": 2, "done": True})
        assert [s["status"] for s in client.get("/api/state").json()["steps"]] == ["current", "todo", "done"]
        client.post("/api/steps", json={"area": "G1_2", "step": "0", "done": None})
        assert [s["status"] for s in client.get("/api/state").json()["steps"]] == ["done", "todo", "done"], "back to automatic"
        assert client.post("/api/steps", json={"area": "G1_2", "step": "9", "done": True}).status_code == 400
        assert client.post("/api/steps", json={"area": "G1_2", "step": "1", "done": "yes"}).status_code == 400


def test_one_silence_rule_for_clocks_and_reports(tmp_path, content):
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), info(1, "noise")])
    tracker = companion.tracker
    last = tracker.last_line
    short = live_state(tracker, content, now=last + SILENCE_SECONDS - 60)
    assert short["game"]["running"] is True and short["game"]["ticking"] is False and short["zoneSeconds"] == 120, "the clocks wait after a minute"
    long = live_state(tracker, content, now=last + SILENCE_SECONDS + 100)
    assert long["game"]["running"] is False and long["zoneSeconds"] == 120, "and never go back"
    assert long["game"]["quietSeconds"] == SILENCE_SECONDS + 100
    append(tmp_path, info(5, "back after four quiet minutes"))
    companion.poll()
    run_id = tracker.runs()[0]["id"]
    assert tracker.played_seconds(run_id, tracker.last_line) == 5 * 60, "a short silence counts in full once the log goes on"
    append(tmp_path, info(20, "back after fifteen quiet minutes"), zone(21, "G1_2", 2))
    companion.poll()
    report = run_report(tracker, content, run_id)
    assert report["unknownGaps"] == {"seconds": 14 * 60, "count": 1, "counted": False}
    riverbank = next(row for row in report["zones"] if row["area"] == "G1_1")
    assert (riverbank["seconds"], riverbank["entries"], riverbank["resumes"]) == (7 * 60, 1, 1), "a resume is not a re-entry"
    assert report["reentries"] == []


def test_act_clock_and_report_agree(tmp_path, content):
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), zone(3, "G1_town", 15), zone(5, "G1_2", 2), zone(9, "G1_town", 15), zone(10, "G1_2", 2)])
    tracker = companion.tracker
    now = tracker.entered + 60
    state = live_state(tracker, content, now=now)
    assert state["run"]["actSeconds"] == 11 * 60 and state["run"]["actTownSeconds"] == 3 * 60
    tracker.stop_run(now)
    report = run_report(tracker, content, tracker.runs()[0]["id"])
    assert report["actBreakdown"]["Act 1"] == {"field": 8 * 60, "town": 3 * 60, "total": 11 * 60, "afk": 0}
    assert report["acts"]["Act 1"] == state["run"]["actSeconds"] == report["run"]["seconds"]
    assert [row["area"] for row in report["reentries"]] == ["G1_2"]


def test_the_run_being_played_has_one_time_in_the_state_the_list_and_the_report(tmp_path, content):
    # The Run view shows the run being played in three places: the header's Now (state.run.seconds),
    # its row under All runs (/api/runs) and its act rows (the report). At one moment they are one
    # figure; the page then ticks all of them from the state's clock, so the list fetched earlier
    # never shows an older time beside Now.
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), zone(3, "G1_town", 15), zone(5, "G1_2", 2), info(7, "noise")])
    tracker = companion.tracker
    later = tracker.last_line + SILENCE_SECONDS + 600  # the log is quiet, so every clock stops a minute after its last line
    state = live_state(tracker, content, now=later)
    listed = next(run for run in tracker.runs() if run["status"] == "active")
    report = run_report(tracker, content, listed["id"])
    assert state["run"]["id"] == listed["id"] == report["run"]["id"]
    assert state["run"]["seconds"] == listed["seconds"] == report["run"]["seconds"] == 8 * 60
    act = next(split for split in report["splits"] if not split.get("finished"))
    assert state["run"]["actSeconds"] == act["seconds"] == 8 * 60, "the act being played: the same figure as its row"


def test_live_state_reuses_history_and_skips_work_without_listeners(tmp_path, content):
    lines = []
    for index in range(20):  # twenty finished runs, each a new character
        base = index * 3
        lines += [zone(base, "G1_1", 1), info(base, f": Hero{index} (Witch) is now level 2", 30), zone(base + 1, "G1_2", 2), zone(base + 2, "G2_1", 16)]
    lines += [zone(59, "G1_1", 1), info(59, ": Last (Witch) is now level 2", 30)]
    companion = make(tmp_path, content, lines)
    tracker = companion.tracker
    assert len(tracker.runs(limit=100)) == 21
    first = live_state(tracker, content, now=tracker.entered + 10)
    statements = []
    tracker.db.set_trace_callback(statements.append)
    again = live_state(tracker, content, now=tracker.entered + 10)
    tracker.db.set_trace_callback(None)
    assert again["run"]["baselineRun"] == first["run"]["baselineRun"] is not None
    assert len(statements) < 40, f"earlier runs are summarised once, not on every push ({len(statements)} queries)"
    companion.state = lambda: pytest.fail("no state is built without listeners")
    companion.broadcast()


def test_filter_stage_reads_plans_again_only_when_they_change(monkeypatch):
    from poe2agent.companion import stage as stage_module
    from poe2agent.filter_store import PlanStore
    from poe2agent.library import Area, AreaLadder

    PlanStore().save({"name": "Cache Test", "rules": []})
    calls = []
    real = PlanStore.all
    monkeypatch.setattr(PlanStore, "all", lambda self: calls.append(1) or real(self))
    stage = stage_module.FilterStage(use_settings=False)
    stage._ladder = AreaLadder([Area("G1_1", "The Riverbank", 1, 1)])
    assert stage("Cache Test.filter", 5)["plan"] == "Cache Test"
    stage("Cache Test.filter", 5)
    stage("Cache Test.filter", 6)
    assert len(calls) == 1
