"""Verify planning without PoB, plus the authored and inferred paths against a real install."""

import json
import os
import shutil
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from stat import S_IMODE

import pytest

from poe2agent import build_plan, paths, plan_check
from poe2agent.bridge import PobBridge
from poe2agent.companion.content import Content, quest_points
from poe2agent.service import Session


FIXTURES = Path(__file__).with_name("fixtures")
NEEDS_POB = pytest.mark.skipif(
    shutil.which("luajit") is None or not (paths.pob_dir() / "src" / "Launch.lua").is_file(),
    reason="Path of Building PoE2 and LuaJIT are not installed",
)
EMBER = "Metadata/Items/Gems/SkillGemEmberFusillade"
FIRE_MASTERY = "Metadata/Items/Gems/SupportGemFireMastery"


def node(pob_id, links, game_id=None, kind="Normal", weapon_set=0, ascendancy=None):
    return {"id": pob_id, "gameId": game_id, "links": links, "name": f"Node {pob_id}",
            "type": kind, "weaponSet": weapon_set, "ascendancy": ascendancy}


def gem(game_id, name, tier, level, *, support=False):
    return {"id": game_id, "name": name, "tier": tier, "level": level, "support": support, "main": not support}


@pytest.fixture
def sample():
    return {
        "class": "Sorceress", "ascendancy": "Sorceress1", "ascendancyName": "Stormweaver",
        "root": 1, "rootLinks": [2], "ascendancyRoot": 10, "ascendancyRootLinks": [11],
        "nodes": [
            node(2, [1, 3, 4, 5, 7], "spells18"),
            node(3, [2], "cast_speed40", "Notable"),
            node(4, [2, 6], "spells19", weapon_set=1),
            node(5, [2], "spells20", weapon_set=2),
            node(6, [4], "spells21", weapon_set=2),
            node(7, [2, 8]),
            node(8, [7], "spells22"),
            node(11, [10], "AscendancySorceress1Small3", ascendancy="Stormweaver"),
        ],
        "groups": [{"index": 1, "isMain": True, "gems": [
            gem(EMBER, "Ember Fusillade", 5, 14),
            gem(FIRE_MASTERY, "Fire Mastery", 3, 0, support=True),
        ]}],
        "items": [{"rarity": "UNIQUE", "title": "Ingenuity", "slot": "Belt", "base": "Utility Belt"}],
    }


@pytest.fixture
def rewards():
    return [{"level": 3, "points": 2, "weapon_set_points": 2, "name": "A reward"}]


def assert_connected(plan, snapshot):
    graph = {node["id"]: node["links"] for node in snapshot["nodes"]}
    active = {0: {snapshot["root"]}, 1: set(), 2: set()}
    ascendancy = {snapshot.get("ascendancyRoot")}
    points = Counter()
    previous = 0
    for entry in plan.passives:
        node_id = entry["pob_id"]
        level = entry["level_interval"][0]
        if entry["ascendancy"]:
            assert ascendancy.intersection(graph[node_id])
            ascendancy.add(node_id)
            continue
        mode = entry.get("weapon_set", 0)
        assert (active[0] | active[mode]).intersection(graph[node_id])
        active[mode].add(node_id)
        points[mode] += 1
        total, special = build_plan.passive_budget(level, plan.rewards)
        set_points = max(points[1], points[2])
        assert set_points <= special
        assert points[0] + set_points <= total
        assert level >= previous
        previous = level


def test_inferred_plan_is_connected_and_budgeted(sample, rewards):
    plan = build_plan.make_plan(sample, rewards, {}, [])
    assert_connected(plan, sample)
    assert {row["pob_id"] for row in plan.passives} == {2, 3, 4, 5, 11}
    assert {row["pob_id"] for row in plan.unmapped if row["kind"] == "passive"} == {6, 7, 8}
    budgets = [build_plan.passive_budget(level, rewards) for level in range(1, 101)]
    assert all(a[0] < b[0] and a[1] <= b[1] for a, b in zip(budgets, budgets[1:]))
    assert budgets[:3] == [(0, 0), (1, 0), (4, 2)]
    assert plan.skills[0]["level_interval"] == [14, 100]
    assert plan.supports[0]["level_interval"] == [33, 100]


@pytest.mark.parametrize(("title", "expected"), [
    ("0.5 Endgame", None), ("0.4.0 Stormweaver", None), ("4000 ES", None),
    ("100% Crit", None), ("1.5m DPS", None), ("20k DPS", None), ("Lvl 101", None),
    ("level 0", None), ("Plan (28) notes", None), ("Level 12", 12), ("Lvl 12", 12),
    ("Lv 12", 12), ("L12", 12), ("(28)", 28), ("Act 2 (28)", 28), ("100", 100),
    ("12 early", 12),
])
def test_parse_stage_titles(title, expected):
    assert build_plan.title_level(title) == expected


def test_single_titled_tree_does_not_start_an_authored_plan():
    xml = '<PathOfBuilding2><Tree><Spec title="Endgame (95)" /></Tree></PathOfBuilding2>'
    assert build_plan._authored_variants(xml, Path("unused")) == {}


def test_missing_authored_set_id_has_actionable_error():
    xml = '<PathOfBuilding2><Skills><SkillSet title="Level 12" /></Skills></PathOfBuilding2>'
    with pytest.raises(ValueError, match="SkillSet.*missing its id"):
        build_plan._authored_variants(xml, Path("unused"))


def test_weapon_branch_leaves_earlier_levels_available_for_shared_nodes(sample):
    shared = [node(i, [i - 1, i + 1], f"shared{i}") for i in range(2, 29)]
    specialize = [
        node(30, [1, 31], "weapon30", weapon_set=1),
        node(31, [30], "weapon31", "Notable", weapon_set=1),
    ]
    snapshot = {**sample, "rootLinks": [2, 30], "ascendancyRoot": None, "nodes": shared + specialize}
    rewards = [
        {"level": 10, "points": 0, "weapon_set_points": 1},
        {"level": 25, "points": 0, "weapon_set_points": 1},
    ]
    plan = build_plan.make_plan(snapshot, rewards, {}, [])
    assert_connected(plan, snapshot)
    due = {row["pob_id"]: row["level_interval"][0] for row in plan.passives}
    assert due[30] == 10
    assert due[31] == 25
    assert all(level in {due[i] for i in range(2, 29)} for level in range(11, 25))


def test_mixed_case_metadata_ids_are_recognized_and_preserved(sample, rewards):
    skill_id = EMBER.replace("/Items/", "/items/")
    support_id = FIRE_MASTERY.replace("/Items/", "/items/")
    sample["groups"][0]["gems"][0]["id"] = skill_id
    sample["groups"][0]["gems"][1].update(id=support_id, lineage=True)
    plan = build_plan.make_plan(sample, rewards, {FIRE_MASTERY: {"drop_level": 65}}, [])
    row = plan.to_build_file()["skills"][0]
    assert row["id"] == skill_id
    assert row["support_skills"] == [{"id": support_id, "level_interval": [65, 100]}]


def test_campaign_content_uses_pob_zone_levels():
    content = Content()
    combat_rewards = [boss for act, boss in content.side_bosses.values() if act["act"] <= 4 and quest_points(boss)[0]]
    levels = {boss["zone"]: 40 for boss in combat_rewards}
    later = [{"level": 62, "points": 2, "weapon_set_points": 2, "name": "Later reward"}]
    content.side_bosses["Later reward"] = (
        {"act": 5}, {"name": "Later reward", "reward": "+2 Weapon Set Passive Skill Points"},
    )
    rewards = build_plan.campaign_rewards(content, levels, later)
    assert len(combat_rewards) == 8
    assert build_plan.passive_budget(39, rewards) == (38, 0)
    assert build_plan.passive_budget(40, rewards) == (55, 16)
    assert build_plan.passive_budget(62, rewards) == (79, 18)


def test_authored_intervals_reopen_and_follow_parent_skill(sample, rewards):
    varied = {**sample, "nodes": sample["nodes"][:1], "groups": [], "items": []}
    authored = {
        "tree": [("Lv 12", sample), ("Act 2 (28)", varied), ("40 - Return", sample)],
        "skills": [("Level 12", sample), ("Level 30", varied), ("40 - Return", sample)],
        "items": [("12 pre-campaign", varied), ("Act 2 (28)", sample), ("Level 40", varied)],
    }
    library = [{"name": "Ingenuity", "base": "Utility Belt", "levelRequirement": 55}]
    plan = build_plan.make_plan(sample, rewards, {}, library, authored)
    exported = plan.to_build_file()
    assert [row["level_interval"] for row in exported["passives"] if row["id"] == "cast_speed40"] == [
        [12, 27], [40, 100],
    ]
    assert exported["skills"] == [
        {"id": EMBER, "level_interval": [14, 29], "support_skills": [{"id": FIRE_MASTERY, "level_interval": [14, 29]}]},
        {"id": EMBER, "level_interval": [40, 100], "support_skills": [{"id": FIRE_MASTERY, "level_interval": [40, 100]}]},
    ]
    assert exported["inventory_slots"] == [
        {"inventory_id": "Belt1", "slot_x": 0, "unique_name": "Ingenuity", "level_interval": [28, 39]},
    ]
    removal = plan.report([12, 28, 30])["stages"][1]["removed"]
    assert any(row["pob_id"] == 3 for row in removal["passives"])


def test_authored_skill_removed_before_unlock_is_omitted(sample, rewards):
    empty = {**sample, "groups": []}
    plan = build_plan.make_plan(sample, rewards, {}, [], {
        "skills": [("Level 1", sample), ("Level 6", empty), ("Level 20", sample)]})
    assert [row["level_interval"] for row in plan.skills] == [[20, 100]]
    assert [row["level_interval"] for row in plan.supports] == [[20, 100]]


def test_authored_skill_unlocks_between_stages(sample, rewards):
    plan = build_plan.make_plan(sample, rewards, {}, [], {
        "skills": [("Level 1", sample), ("Level 20", sample)]})
    assert plan.skills[0]["level_interval"] == [14, 100]
    assert plan.supports[0]["level_interval"] == [14, 100]


def test_granted_skills_keep_stage_links_outside_game_build(sample, rewards, tmp_path, monkeypatch):
    sample["groups"][0]["gems"][0].update(
        name="Elemental Storm", tier=None, sources=["Tempest Caller"], level=1)
    later = {**sample, "groups": [{**sample["groups"][0], "gems": [
        sample["groups"][0]["gems"][0]]}]}
    plan = build_plan.make_plan(sample, rewards, {}, [], {
        "skills": [("Level 20", sample), ("Level 40", later)]})
    assert plan.granted_skills == [
        {"name": "Elemental Storm", "sources": ["Tempest Caller"], "supports": ["Fire Mastery"],
         "level_interval": [20, 39]},
        {"name": "Elemental Storm", "sources": ["Tempest Caller"], "supports": [],
         "level_interval": [40, 100]}]
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path / "agent"))
    monkeypatch.setenv("POE2AGENT_FILTER_DIR", str(tmp_path / "game"))
    result = build_plan.export(plan, "Granted")
    state = json.loads(paths.last_build_plan_file().read_text())
    assert state["granted_skills"] == plan.granted_skills
    game = json.loads(Path(result["path"]).read_text())
    assert "granted_skills" not in game and game["skills"] == []
    assert state["supports"] == []


def test_granted_rows_merge_explicit_and_generated_groups(sample):
    active = gem("Metadata/Items/Gem/Storm", "Elemental Storm", 0, 1)
    active.update(sources=["Tempest Caller"], grantingNodes=[{"id": 11, "name": "Tempest Caller"}])
    manual = {"index": 1, "isMain": False, "gems": [
        active, gem(FIRE_MASTERY, "Fire Mastery", 1, 1, support=True)]}
    generated = {"index": 2, "isMain": False, "source": "Tree:11", "gems": [active]}
    snapshot = {**sample, "groups": [manual, generated]}
    rows = build_plan._granted_rows(snapshot)
    assert len(rows) == 1
    assert rows[0]["sources"] == ["Tempest Caller"]
    assert rows[0]["supports"] == ["Fire Mastery"]
    assert build_plan._granted_rows({**snapshot, "nodes": []}) == []


def test_granted_passive_follows_tree_changes_between_skill_sets(sample, rewards):
    active = gem("Metadata/Items/Gem/Storm", "Elemental Storm", 0, 1)
    active.update(sources=["Tempest Caller"], grantingNodes=[{"id": 11, "name": "Tempest Caller"}])
    manual = {"index": 1, "isMain": False, "gems": [
        active, gem(FIRE_MASTERY, "Fire Mastery", 1, 1, support=True)]}
    generated = {"index": 2, "isMain": False, "source": "Tree:11", "gems": [active]}
    final = {**sample, "groups": [manual, generated]}
    early = {**sample, "nodes": [], "groups": []}
    plan = build_plan.make_plan(final, rewards, {}, [], {
        "tree": [("Level 1", early), ("Level 16", final), ("Level 40", early), ("Level 50", final)],
        "skills": [("Level 1", final), ("Level 60", final)]})
    assert [(row["name"], row["sources"], row["supports"], row["level_interval"])
            for row in plan.granted_skills] == [
        ("Elemental Storm", ["Tempest Caller"], ["Fire Mastery"], [16, 39]),
        ("Elemental Storm", ["Tempest Caller"], ["Fire Mastery"], [50, 100])]


@pytest.mark.parametrize("resolved_id,source,sources,expected", [
    (None, None, [], False),
    (None, "Item:1", ["Wand"], False),
    ("resolved", None, [], False),
    ("resolved", "Item:1", [], True),
    ("resolved", None, ["Wand"], True),
])
def test_granted_requires_resolved_gem_and_source(sample, resolved_id, source, sources, expected):
    active = gem(resolved_id, "Misspelled skill", None, 1)
    active["sources"] = sources
    snapshot = {**sample, "groups": [{"source": source, "gems": [active]}]}
    assert bool(build_plan._granted_rows(snapshot)) is expected


def test_unresolved_gem_stays_unmapped(sample, rewards):
    sample["groups"][0]["gems"][0].update(id=None, name="Misspelled skill", tier=None)
    plan = build_plan.make_plan(sample, rewards, {}, [])
    assert not plan.granted_skills
    assert any(row["name"] == "Misspelled skill" for row in plan.unmapped)


def test_granted_weapon_does_not_require_passive_allocation(sample):
    active = gem("Metadata/Items/Gem/ManaDrain", "Mana Drain", 0, 1)
    active.update(sources=["Attuned Wand"], grantingNodes=[])
    snapshot = {**sample, "nodes": [], "groups": [{"index": 1, "gems": [active]}]}
    assert build_plan._granted_rows(snapshot)[0]["sources"] == ["Attuned Wand"]


def test_authored_unique_without_library_requirement_uses_stage_level(sample, rewards):
    authored = {"items": [("Level 35", sample), ("Level 55", {**sample, "items": []})]}
    plan = build_plan.make_plan(sample, rewards, {}, [], authored)
    assert plan.to_build_file()["inventory_slots"] == [
        {"inventory_id": "Belt1", "slot_x": 0, "unique_name": "Ingenuity", "level_interval": [35, 54]},
    ]
    assert not any(row["kind"] == "unique" for row in plan.unmapped)


def test_later_stage_nodes_start_once_the_budget_covers_them(sample):
    def stage(*ids):
        return {**sample, "rootLinks": [2], "ascendancyRoot": None, "nodes": [nodes[i] for i in ids]}

    nodes = {
        2: node(2, [1, 3, 6, 7, 8], "n2"), 3: node(3, [2, 4], "n3"), 4: node(4, [3, 5], "n4"),
        5: node(5, [4], "n5", "Notable"), 6: node(6, [2], "n6", weapon_set=1),
        7: node(7, [2], "n7"), 8: node(8, [2], "n8"),
    }
    rewards = [{"level": 5, "points": 1, "weapon_set_points": 1, "name": "Book"}]
    authored = {"tree": [("Level 1", stage(2, 7, 8)), ("Level 10", stage(2, 3, 4, 5, 6)), ("Level 20", stage(2, 3, 4, 5, 6, 8))]}
    plan = build_plan.make_plan(stage(2, 3, 4, 5, 6, 8), rewards, {}, [], authored)
    intervals: dict[str, list] = {}
    for row in plan.passives:
        intervals.setdefault(row["id"], []).append(row["level_interval"])
    assert intervals == {
        "n2": [[1, 100]], "n7": [[1, 9]], "n8": [[1, 9], [20, 100]],
        "n3": [[5, 100]], "n4": [[5, 100]], "n5": [[6, 100]], "n6": [[7, 100]],
    }, "stage 10's nodes start as soon as the points allow, in path order; removals and a node taken again keep their levels"
    weapon = next(row for row in plan.passives if row["id"] == "n6")
    assert weapon["weapon_set"] == 1, "a weapon set node waits for the weapon set point at level 5 and a free total point"
    for level in range(1, 21):
        active = [row for row in plan.passives if row["level_interval"][0] <= level <= row["level_interval"][1]]
        shared = sum(not row.get("weapon_set") for row in active)
        specialized = sum(row.get("weapon_set") == 1 for row in active)
        total, special = build_plan.passive_budget(level, rewards)
        assert specialized <= special or level < 7
        if 1 < level < 10:
            assert shared + specialized <= total or level < 5, level
    assert plan.assumptions["stage_gaps"]


def test_a_stage_already_over_budget_moves_nothing(sample):
    nodes = [node(2, [1, 3], "n2"), node(3, [2, 4], "n3"), node(4, [3], "n4")]
    early = {**sample, "rootLinks": [2], "ascendancyRoot": None, "nodes": nodes}
    later = {**early, "nodes": nodes + [node(5, [4], "n5")]}
    plan = build_plan.make_plan(later, [], {}, [], {"tree": [("Level 1", early), ("Level 4", later)]})
    assert {row["id"]: row["level_interval"][0] for row in plan.passives} == {"n2": 1, "n3": 1, "n4": 1, "n5": 4}, (
        "the three nodes of level 1 need the points of level 4 already, so the fourth has no room earlier"
    )
    plan = build_plan.make_plan(later, [], {}, [], {"tree": [("Level 1", early), ("Level 8", later)]})
    assert {row["id"]: row["level_interval"][0] for row in plan.passives}["n5"] == 5, "the fourth point comes at level 5"


def test_untitled_tree_uses_budget_and_pob_order(sample, rewards):
    early = {**sample, "nodes": sample["nodes"][:1]}
    later = {**sample, "nodes": sample["nodes"][:3]}
    plan = build_plan.make_plan(sample, rewards, {}, [], {"tree": [("Early", early), ("Later", later)]})
    stages = plan.assumptions["authored_stages"]["tree"]
    assert stages == [{"level": 2, "title": "Early"}, {"level": 3, "title": "Later"}]


@pytest.mark.linux_only  # asserts POSIX file modes
def test_export_creates_build_backup_and_last_plan(sample, rewards, tmp_path, monkeypatch):
    target = tmp_path / "game" / "BuildPlanner"
    monkeypatch.setattr(paths, "build_planner_dir", lambda: target)
    plan = build_plan.make_plan(sample, rewards, {}, [])
    preview = build_plan.export(plan, "My guide.build", write=False)
    assert not target.exists()
    assert set(preview["build"]) == {"name", "ascendancy", "passives", "skills", "inventory_slots"}
    assert preview["build"]["skills"][0]["id"] == EMBER
    with pytest.raises(ValueError, match="valid filename"):
        build_plan.export(plan, "../other")
    first = build_plan.export(plan, "My guide")
    destination = Path(first["path"])
    assert destination == target / "My guide.build"
    assert S_IMODE(destination.stat().st_mode) == 0o644
    assert json.loads(destination.read_bytes()) == preview["build"]
    destination.chmod(0o640)
    old = destination.read_bytes()
    second = build_plan.export(plan, "My guide")
    assert S_IMODE(destination.stat().st_mode) == 0o640
    assert Path(second["backup_path"]).read_bytes() == old
    saved = json.loads(Path(second["last_plan_path"]).read_bytes())
    assert saved["path"] == str(destination)
    assert saved["build"] == preview["build"]
    assert len(saved["stages"]) == 100


def test_export_sanitizes_generated_name_and_caps_timestamped_backups(sample, rewards, tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "build_planner_dir", lambda: tmp_path)
    monkeypatch.setattr(build_plan, "_BUILD_BACKUP_LIMIT", 2)
    plan = build_plan.make_plan(sample, rewards, {}, [])
    plan.name = "Spectre: Example"
    result = build_plan.export(plan)
    assert Path(result["path"]).name == "Spectre- Example.build"
    exports = [build_plan.export(plan) for _ in range(3)]
    backups = [Path(result["backup_path"]) for result in exports]
    assert not backups[0].exists()
    assert set(backups[1].parent.glob("*.build")) == set(backups[1:])
    assert all(len(path.name.split("Z-", 1)[0]) == 21 for path in backups[1:])


# A full level 98 Path of Building export of a real build. It is not shipped in the repository; point
# POE2AGENT_STORMWEAVER_XML at a local copy to run this test.
STORMWEAVER_XML = os.environ.get("POE2AGENT_STORMWEAVER_XML")


@NEEDS_POB
@pytest.mark.skipif(not (STORMWEAVER_XML and Path(STORMWEAVER_XML).is_file()),
                    reason="set POE2AGENT_STORMWEAVER_XML to a local level 98 Stormweaver PoB export")
def test_real_stormweaver_has_game_ids_and_connected_prefixes():
    with PobBridge() as bridge:
        session = Session(bridge=bridge, persist=False)
        session.load(str(STORMWEAVER_XML))
        snapshot = session.call("build_plan_input")
        plan = build_plan.from_session(session)
        checked = plan_check.check(session, [65], plan=plan)["stages"][0]
    assert checked["gear"]["mode"] == "items" and checked["gear"]["equipped_items"] >= 2
    assert not checked["gear"]["elemental_resistances_assumed"]
    assert_connected(plan, snapshot)
    exported = plan.to_build_file()
    assert exported["ascendancy"] == "Sorceress1"
    assert len(plan.passives) == len(snapshot["nodes"]) == 133
    assert sum("weapon_set" in row for row in exported["passives"]) == 6
    assert any(row["id"] == "spells18" for row in exported["passives"])
    assert exported["skills"][0]["id"] == EMBER
    assert exported["skills"][0]["level_interval"] == [14, 100]
    assert len(exported["inventory_slots"]) == 3


@NEEDS_POB
def test_real_authored_specs_use_respec_and_set_boundaries():
    with PobBridge() as bridge:
        session = Session(bridge=bridge, persist=False)
        session.load(str(FIXTURES / "authored-leveling.xml"))
        before = session.call("build_plan_input")
        ember = session.call("gem_info", name="Ember Fusillade")
        tier = ember["gem"]["tier"]
        first_ember_level = session.call("gem_info", name="Ember Fusillade", level=tier)["levelData"]["levelRequirement"]
        plan = build_plan.from_session(session)
        assert session.call("build_plan_input") == before
    exported = plan.to_build_file()
    assert exported["name"] == "Sorceress Frost Bomb"
    assert [row["level_interval"] for row in exported["passives"] if row["id"] == "spells18"] == [
        [12, 27], [40, 100],
    ]
    skill = next(row for row in exported["skills"] if row["id"] == EMBER)
    expected = [max(12, first_ember_level), 29]
    assert skill["level_interval"] == expected
    assert any(row["id"] == FIRE_MASTERY and row["level_interval"] == expected for row in skill["support_skills"])
    assert exported["inventory_slots"] == [
        {"inventory_id": "Belt1", "slot_x": 0, "unique_name": "Ingenuity", "level_interval": [55, 100]},
    ]


@NEEDS_POB
def test_check_uses_stage_level_and_gems_without_editing_loaded_build(scratch_home):
    with PobBridge() as bridge:
        session = Session(bridge=bridge, persist=False)
        session.load(str(FIXTURES / "authored-leveling.xml"))
        original_xml = session.build_xml()
        result = plan_check.check(session, [12, 14, 30], "act2-boss")
        raw = plan_check.check(session, [14], "act2-boss", gear="none")["stages"][0]
        assert session.build_xml() == original_xml
        assert paths.home() == scratch_home
        plan_check.export(session, "Checked stages")
    early, unlocked, later = result["stages"]
    assert early["main_skill"] == unlocked["main_skill"] == "Ember Fusillade"
    assert early["dps"] is None and not early["main_skill_usable"]
    assert early["verdict"] == "danger" and "requires character level 14" in early["reasons"][0]
    assert unlocked["gem_level"] == 5 and unlocked["dps"] > 0 and unlocked["dps_model"]
    assert unlocked["gear"]["mode"] == "baseline" and raw["gear"]["mode"] == "none"
    assert unlocked["life"] > raw["life"] and unlocked["energy_shield"] > raw["energy_shield"]
    assert unlocked["evasion"] > raw["evasion"] and unlocked["ehp"] > raw["ehp"]
    assert unlocked["resistances"]["Fire"]["shortfall"] == 0 < raw["resistances"]["Fire"]["shortfall"]
    assert unlocked["gear_needs"]["attributes"] == raw["gear_needs"]["attributes"]
    assert unlocked["gear_needs"]["main_skill_attributes"]["Int"] > 0
    assert all("Int" not in reason for reason in unlocked["danger_reasons"])
    assert later["main_skill"] == "Frost Bomb"
    assert later["gem_level"] < 20
    assert result["presets"]["act2-boss"]["resistancePenalty"] == -10
    assert result["presets"]["interlude-early-boss"]["resistancePenalty"] == -40
    assert result["presets"]["interlude-late-boss"]["resistancePenalty"] == -50
    saved = json.loads(paths.last_build_plan_file().read_text())
    assert saved["schema_version"] == 1 and saved["checks"][0]["level"] == 12
    assert saved["checks"][0]["verdict"] == "danger"
    assert saved["checks"][0]["gearMode"] == "baseline"
    assert "checks" not in json.loads((paths.build_planner_dir() / "Checked stages.build").read_text())


def test_display_tree_defers_keystones_to_later_playable_tree(sample):
    ci = {**node(99, [1], "ci", kind="Keystone"), "name": "Chaos Inoculation"}
    eb = {**node(100, [1], "eb", kind="Keystone"), "name": "Eldritch Battery"}
    early = {**sample, "nodes": [*sample["nodes"], ci, eb], "variant_id": "1"}
    final = {**early, "variant_id": "2"}
    authored = {"tree": [("Level 52 - full planned tree", early), ("Level 65", final)]}
    plan = build_plan.make_plan(sample, [], {}, [], authored)
    assert {row["id"]: row["level_interval"] for row in plan.passives if row["id"] in {"ci", "eb"}} == {
        "ci": [65, 100], "eb": [65, 100],
    }
    xml = ET.fromstring('<PathOfBuilding2><Build/><Tree activeSpec="2"><Spec nodes="1,99,100"/>'
                        '<Spec nodes="1,99,100"/></Tree></PathOfBuilding2>')
    for level in (52, 58):
        staged, deferred = plan_check._stage_xml(xml, plan, level)
        assert 'nodes="1"' in staged and deferred == ["Chaos Inoculation", "Eldritch Battery"]
    staged, deferred = plan_check._stage_xml(xml, plan, 65)
    assert 'nodes="1,99,100"' in staged and not deferred


def test_skill_promotion_updates_main_without_reopening_interval():
    skill = {"id": EMBER, "name": "Ember Fusillade"}
    rows = build_plan._intervals([(14, [skill]), (24, [{**skill, "main": True}])], ("id",))
    assert rows == [{**skill, "main": True, "level_interval": [14, 100]}]


def test_check_compares_stage_values_without_mutating_cached_result():
    previous = {"level": 20, "dps": 100, "ehp": 100}
    stage = {"level": 24, "dps": 90, "ehp": 120, "verdict": "ok", "reasons": []}
    result = plan_check._comparison(stage, previous)
    assert result["dps_change_pct"] == -10
    assert result["ehp_change_pct"] == 20
    assert result["verdict"] == "warn" and "stage 20" in result["reasons"][0]
    assert stage["verdict"] == "ok" and not stage["reasons"]
