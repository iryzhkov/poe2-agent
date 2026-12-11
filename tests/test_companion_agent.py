"""Campaign companion as agents see it: the MCP tools and the CLI share one snapshot builder and
report, say how fresh the data is, and manage the tablet's corrections."""

import inspect

import pytest
import yaml
from starlette.testclient import TestClient

from poe2agent import paths
from poe2agent.companion import agent
from poe2agent.companion.content import Content
from poe2agent.companion.server import Companion, create_app
from test_companion import info, stamp, zone


def seeded(tmp_path, monkeypatch):
    """An earlier run that finished Act 1, and a slower current run with a death and a re-entry."""
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path / "home"))
    assert paths.home() == tmp_path / "home", "agent tests write only under their own scratch home"
    lines = [
        zone(0, "G1_1", 1), zone(2, "G1_2", 2), zone(4, "G1_4", 3), zone(6, "G2_1", 16),
        zone(10, "G1_1", 1), info(10, ": Hero (Witch) is now level 2", 30),
        zone(15, "G1_2", 2), info(16, ": Hero has been slain."), zone(17, "G1_town", 15), zone(18, "G1_2", 2),
        zone(25, "G1_4", 4),
    ]
    log = tmp_path / "Client.txt"
    log.write_text("\n".join(lines) + "\n")
    companion = Companion(db_path=paths.home() / "companion.db", log=log, content=Content())
    companion.catch_up()
    runs = companion.tracker.runs()
    return companion, runs[0]["id"], runs[1]["id"]


def test_agent_runs_and_state_say_how_fresh_they_are(tmp_path, monkeypatch):
    companion, current, earlier = seeded(tmp_path, monkeypatch)
    listed = agent.runs(limit=1)
    assert (listed["shown"], listed["total"], listed["runs"][0]["id"]) == (1, 2, current)
    assert listed["observation"]["serverRunning"] is True, "the server just polled the log"
    assert agent.runs(status="abandoned")["runs"][0]["id"] == earlier
    with pytest.raises(ValueError):
        agent.runs(limit=0)
    with pytest.raises(ValueError):
        agent.runs(status="lost")
    companion.tracker.db.execute("delete from meta where key = 'server_seen'")
    companion.tracker.commit()
    state = agent.state()
    observation = state["observation"]
    assert observation["serverRunning"] is False and observation["gameRunning"] is False and observation["quiet"] is True
    assert observation["ageSeconds"] > 3600, "the synthetic log is a day old"
    assert state["area"] == "G1_4" and state["run"]["id"] == current and state["run"]["baselineRun"] == earlier
    assert set(state["run"]) >= {"identity", "partial", "versusBest", "passivePoints", "seconds", "actSeconds"}
    assert all(set(step) == {"id", "text", "status"} for step in state["steps"])
    full = agent.state("full")
    assert "layout" in full and set(full["observation"]) == set(observation) and full["run"]["splits"]["baselineRun"] == earlier
    with TestClient(create_app(companion)) as client:
        page = client.get("/api/state").json()
    assert page["run"]["baselineRun"] == full["run"]["baselineRun"] and "observation" in page, "one builder for page and agents"
    with pytest.raises(ValueError):
        agent.state("everything")


def test_compact_report_ranks_differences_against_the_baseline(tmp_path, monkeypatch):
    _companion, current, earlier = seeded(tmp_path, monkeypatch)
    report = agent.report("current")
    assert set(report) == {"run", "totals", "acts", "baselineRun", "baselineRuns", "differences", "sumOfBest", "contentRevision", "limits"}
    assert report["baselineRuns"] == {"Act 1": earlier} and report["baselineRun"] is None
    assert report["totals"]["deaths"] == 1 and report["totals"]["townSeconds"] == 60
    act = report["acts"][0]
    assert (act["act"], act["field"], act["town"], act["total"]) == ("Act 1", 15 * 60, 60, 16 * 60)
    top = report["differences"][0]
    assert (top["area"], top["seconds"], top["baselineSeconds"], top["lost"]) == ("G1_2", 9 * 60, 120, 7 * 60)
    assert top["evidence"] == {"reentries": 1, "deaths": 1}
    assert top["route"] == "required" and top["objective"], "the zone's route advice from the notes"
    assert any("unknown gap" in line for line in report["limits"])
    assert report["contentRevision"] == "0.5.5 r5, 1.0 r1"
    assert agent.report("current", baseline=earlier)["baselineRun"] == earlier
    full = agent.report(current, detail="full", act=1)
    assert {row["act"] for row in full["zones"]} == {"Act 1"} and "reentries" in full and "actBreakdown" in full
    assert agent.report(current, act="Act 2")["differences"] == []


def test_mcp_tools_have_the_documented_shapes(tmp_path, monkeypatch):
    from poe2agent import mcp_server

    seeded(tmp_path, monkeypatch)
    assert list(inspect.signature(mcp_server.companion_run_report).parameters) == ["run", "baseline", "detail", "act"]
    assert list(inspect.signature(mcp_server.companion_state).parameters) == ["detail"]
    assert list(inspect.signature(mcp_server.companion_runs).parameters) == ["limit", "status"]
    assert "unknown gaps" in mcp_server.companion_run_report.__doc__ and "serverRunning" in mcp_server.companion_state.__doc__
    assert mcp_server.companion_runs(limit=5)["total"] == 2
    assert mcp_server.companion_run_report()["run"]["status"] == "abandoned", "'last' is the latest run that is not active"


def other_seed(minute, area, level, seed):
    return f'{stamp(minute)} [DEBUG Client 1] Generating level {level} area "{area}" with seed {seed}'


def test_corrections_by_instance_or_general_and_their_export(tmp_path, monkeypatch, capsys):
    companion, _current, _earlier = seeded(tmp_path, monkeypatch)
    with TestClient(create_app(companion)) as client:
        assert client.post("/api/notes", json={"area": "G1_4", "exitAt": "W", "scope": "instance"}).json() == {"ok": True}
        assert client.post("/api/notes", json={"area": "G1_4", "note": "exit behind the bridge"}).json() == {"ok": True}
        assert client.post("/api/notes", json={"area": "G1_4", "note": "x", "scope": "everywhere"}).status_code == 400
        state = client.get("/api/state").json()
        assert state["layout"]["exit"]["direction"] == "W" and state["yourNote"] == "exit behind the bridge"
        with (tmp_path / "Client.txt").open("a") as handle:
            handle.write(other_seed(26, "G1_4", 4, 77) + "\n")
        companion.poll()
        state = client.get("/api/state").json()
    assert state["layout"]["exit"].get("confidence") != "yours", "another instance does not get this seed's exit"
    assert state["yourNote"] == "exit behind the bridge" and state["yourNoteScope"] == "general"
    listed = agent.overrides()
    assert [(row["area"], row["scope"], row["exit_at"], row["note"]) for row in listed] == [
        ("G1_4", "general", None, "exit behind the bridge"),
        ("G1_4", "instance", "W", None),
    ]
    from poe2agent import cli

    assert cli.main(["companion", "export-overrides"]) == 0
    text = capsys.readouterr().out
    assert "# For one instance only" in text and "G1_4 (seed 42): exit W" in text
    assert yaml.safe_load(text) == {"act1.yaml": {"zones": {"G1_4": {"tips": ["exit behind the bridge"]}}}}
    assert agent.overrides("reset", "G1_4", "42") == {"area": "G1_4", "removed": 1}
    assert agent.overrides("reset", "G1_4") == {"area": "G1_4", "removed": 1}
    assert agent.overrides() == []
    with pytest.raises(ValueError):
        agent.overrides("reset")
