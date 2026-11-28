"""Round-trip Build Planner stages and check passive planning constraints."""

import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from poe2agent import build_plan, paths
from poe2agent.buildcode import BuildSourceError, resolve
from poe2agent.service import Session
from poe2agent.tree_growth import GrowthTree, grow


NEEDS_POB = pytest.mark.skipif(
    shutil.which("luajit") is None or not (paths.pob_dir() / "src" / "Launch.lua").is_file(),
    reason="Path of Building PoE2 and LuaJIT are not installed",
)


def test_resolve_planner_sources(scratch_home):
    planner = {"name": "Example", "passives": ["spells18"]}
    path = scratch_home / "example.build"
    path.write_text(json.dumps(planner), encoding="utf-8-sig")
    assert resolve(str(path)).planner_json == planner
    assert resolve(json.dumps(planner)).planner_json == planner
    assert resolve('["spells18", 18845]').planner_json == {"passives": ["spells18", 18845]}
    assert resolve('{"class":"Witch"}').planner_json == {"class": "Witch"}
    with pytest.raises(BuildSourceError, match="Invalid build JSON"):
        resolve('{"passives": [')


def test_grow_waits_for_unlock_and_keystone_and_respects_budgets():
    graph = GrowthTree({"ascendancy": "Oracle", "nodes": [
        {"id": 1, "name": "Druid", "type": "ClassStart", "mode": 0, "links": [2]},
        {"id": 2, "name": "Travel", "type": "Normal", "links": [1, 3]},
        {"id": 3, "name": "Secret", "type": "Keystone", "links": [2],
         "unlock": {"ascendancy": "Oracle", "nodes": [11]}},
        {"id": 10, "name": "Oracle", "type": "AscendClassStart", "mode": 0,
         "links": [11], "ascendancy": "Oracle"},
        {"id": 11, "name": "Unlock", "type": "Notable", "links": [10], "ascendancy": "Oracle"},
    ]})
    locked, unreached = graph.plan([3], None, [], 1, 40)
    assert locked == [(1, {1: 0, 10: 0})]
    assert unreached == [3]
    stages, unreached = graph.plan([3, 11], None, [], 1, 40)
    assert [(level, set(nodes)) for level, nodes in stages] == [
        (1, {1, 10}), (22, {1, 2, 10, 11}), (40, {1, 2, 3, 10, 11}),
    ]
    assert not unreached


def test_grow_can_reach_choice_parent_and_standalone_free_node():
    graph = GrowthTree({"ascendancy": "Oracle", "nodes": [
        {"id": 1, "name": "Druid", "type": "ClassStart", "mode": 0, "links": []},
        {"id": 10, "name": "Oracle", "type": "AscendClassStart", "mode": 0,
         "links": [11], "ascendancy": "Oracle"},
        {"id": 11, "name": "Travel", "type": "Normal", "links": [10, 12], "ascendancy": "Oracle"},
        {"id": 12, "name": "Parent", "type": "Notable", "links": [11, 13, 14],
         "ascendancy": "Oracle", "choiceParent": True},
        {"id": 13, "name": "Choice", "type": "Normal", "links": [12], "ascendancy": "Oracle",
         "choice": True, "free": True},
        {"id": 14, "name": "Other choice", "type": "Normal", "links": [12], "ascendancy": "Oracle",
         "choice": True, "free": True},
        {"id": 15, "name": "Standalone", "type": "Notable", "links": [], "ascendancy": "Oracle", "free": True},
    ]})
    final = dict.fromkeys([11, 12, 13, 15], 0)
    expected = (22, {1: 0, 10: 0, **final})
    for destination in (None, final):
        stages, unreached = graph.plan([13, 15], destination, [], 1, 1)
        assert stages[-1] == expected
        assert not unreached
    assert not graph.connected_final(final | {14: 0}, 100, 1)


def test_support_options_uses_game_data_and_pages_tiered_families(monkeypatch):
    monkeypatch.setattr(build_plan, "GameData", lambda: SimpleNamespace(bases={
        "Metadata/Items/Gems/SupportGemUncut2": {"drop_level": 21},
    }))
    supports = [
        {"name": "Alpha I", "family": "Alpha", "tier": 2, "lineage": False},
        {"name": "Beta I", "family": "Beta", "tier": 1, "lineage": False},
        {"name": "Gamma III", "family": "Gamma", "tier": 3, "lineage": False},
        {"name": "Untiered", "family": "Untiered", "tier": 0, "lineage": False},
        {"name": "Lineage", "family": "Alpha", "tier": 0, "lineage": True},
    ]
    session = SimpleNamespace(call=lambda *_args, **_kwargs: {"skill": "Example", "supports": supports})
    first = build_plan.support_options(session, "Example", limit=1)
    second = build_plan.support_options(session, "Example", limit=1, offset=1)
    filtered = build_plan.support_options(session, "Example", 20)
    assert first["total_families"] == 3
    assert list(first["families"]) == ["Beta"]
    assert second["families"] == {"Alpha": [{"name": "Alpha I", "tier": 2, "level": 21}]}
    assert list(filtered["families"]) == ["Beta"]
    assert first["lineage"] == filtered["lineage"] == ["Lineage"]


def _passives(build):
    return sorted((row["id"], row.get("weapon_set", 0), tuple(row["level_interval"])) for row in build["passives"])


def _skills(build):
    return sorted((row["id"], tuple(row["level_interval"]),
                   sorted((link["id"], tuple(link["level_interval"])) for link in row["support_skills"]))
                  for row in build["skills"])


@NEEDS_POB
def test_export_import_export_preserves_passives_skills_and_intervals(scratch_home):
    source = Path(__file__).with_name("fixtures") / "authored-leveling.xml"
    session = Session()
    try:
        session.load(str(source))
        before = build_plan.from_session(session).to_build_file()
        # The game accepts both spellings. Force the alias and case-insensitive path through the importer.
        pasted = json.loads(json.dumps(before).replace("Metadata/Items/Gems/", "metadata/items/gem/"))
        path = scratch_home / "roundtrip.build"
        path.write_text(json.dumps(pasted), encoding="utf-8")
        summary = session.load(str(path))
    finally:
        session.close()

    # CLI invocations and MCP restarts resume the staged XML from disk.
    session = Session()
    try:
        after = build_plan.from_session(session).to_build_file()
    finally:
        session.close()
    assert {row["kind"] for row in summary["unmapped"]} == {"class", "inventory"}
    assert before.get("ascendancy") == after.get("ascendancy")
    assert _passives(before) == _passives(after)
    assert _skills(before) == _skills(after)


@NEEDS_POB
def test_tree_introspection_and_support_options():
    session = Session(persist=False)
    try:
        session.load('{"ascendancy":"Sorceress1","passives":["spells18"]}')
        hidden = session.call("tree_node", node="Hidden Forms", radius=0)
        assert hidden["unlockConstraint"]["ascendancy"] == "Oracle"
        assert hidden["unlockConstraint"]["nodes"][0]["id"] == 5571
        assert hidden["unlockConstraint"]["met"] is False
        assert "pathCost" not in hidden
        assert not session.call("tree_path", to="Hidden Forms")["reachable"]
        hit = session.call("tree_search", query="Hidden Forms")["results"][0]
        assert hit["id"] == hidden["id"]
        assert hit["region"] == hidden["region"]["label"]
        assert hit["unlock"] == "Requires Oracle: The Unseen Path"
        assert "connections" not in hit and "position" not in hit
        assert len(session.call("tree_search", query="spell")["results"]) == 20
        arcane = session.call("tree_node", node="Touch the Arcane", radius=0)
        assert arcane["recipe"] == ["Despair", "Isolation", "Suffering"]
        assert "position" in arcane and "region" in arcane and arcane["connections"]
        path = session.call("tree_path", to="Touch the Arcane", **{"from": "Raw Power"})
        assert path["reachable"] and path["path"][-1]["id"] == arcane["id"]
        assert session.call("tree_node", node="Touch the Arcane", radius=0) == arcane
        same = session.call("tree_path", to="Touch the Arcane", **{"from": "Touch the Arcane"})
        assert same["cost"] == 1 and same["path"] == [{"id": arcane["id"], "name": arcane["name"]}]
        session.load('{"ascendancy":"Druid1"}')
        session.call("tree_alloc", add=["The Unseen Path"])
        assert session.call("tree_node", node="Hidden Forms", radius=0)["unlockConstraint"]["met"]
        assert session.call("tree_path", to="Hidden Forms")["reachable"]
        supports = build_plan.support_options(session, "Ember Fusillade", 33)
        assert supports["families"] and supports["lineage"]
        assert all(gem["level"] <= 33 for family in supports["families"].values() for gem in family)
    finally:
        session.close()


@NEEDS_POB
def test_import_conflicts_and_grow_preserves_build_name():
    session = Session()
    try:
        assert session.load('{"class":"wItCh"}')["character"]["class"] == "Witch"
        summary = session.load(json.dumps({"class": "Witch", "passives": [
            {"id": "spells18", "level_interval": [1, 10], "weapon_set": 1},
            {"id": 4739, "level_interval": [10, 20], "weapon_set": 2},
        ]}))
        conflict = next(row for row in summary["unmapped"] if "weapon_sets" in row)
        assert conflict["level_interval"] == [10, 10] and conflict["weapon_sets"] == [1, 2]

        name = 'Named "Chayula" & plan'
        session.load(json.dumps({"name": name, "ascendancy": "Monk3"}))
    finally:
        session.close()
    session = Session()
    try:
        plan = grow(session, ["Choice of Power"], apply=True)
        assert plan["applied"] and not plan["unreached"]
        assert any(node["name"] == "Choice of Power" for stage in plan["stages"] for node in stage["add"])
        assert session.call("build_plan_input")["name"] == name
        assert session.call("summary")["character"]["level"] == plan["stages"][-1]["level"]
        session.load('{"ascendancy":"Huntress2"}')
        with pytest.raises(ValueError, match="unmet unlock prerequisites"):
            grow(session, [28254], final=[28254])
        sacred = grow(session, [28254, "Vivid Stampede", "Wild Protector", "Primal Bounty"], apply=True)
        assert sacred["applied"]
        final = [node["id"] for node in session.call("build_plan_input")["nodes"]]
        assert 28254 in final
        assert not grow(session, [28254], final=final)["unreached"]
    finally:
        session.close()
