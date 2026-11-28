"""The exported build plan against the running character: what the companion says is due now."""

import json
from pathlib import Path

import pytest

from poe2agent import build_plan, passive_tree, paths
from poe2agent.companion import plan as plan_view
from poe2agent.companion import views
from poe2agent.companion.server import WEB_DIR
from poe2agent.companion.views import live_state
from test_companion import content, info, make, zone  # noqa: F401  (content is a fixture)


def passive(node_id, name, start, end=100, **extra):
    return {"id": node_id, "name": name, "pob_id": 1, "level_interval": [start, end], "ascendancy": False, **extra}


def gem(game_id, name, start, end=100, **extra):
    return {"id": game_id, "name": name, "level_interval": [start, end], **extra}


ORB, BOMB = "Metadata/Items/Gems/SkillGemOrbOfStorms", "Metadata/Items/Gems/SkillGemFrostBomb"
PLAN = {
    "schema_version": 1,
    "path": "unused",
    "name": "Test Stormweaver",
    "ascendancy": "Sorceress1",
    "sequence": [
        passive("spells18", "Spell Damage", 2),
        passive("intelligence11", "Intelligence", 3),
        passive("mana_flow1", "Mana Flow", 3, 5),  # an authored plan that drops the node at level 6
        passive("cast_speed40", "Hastening Barrier", 4, notable=True),
        passive("witch_sorceress_notable1", "Raw Power", 5),  # an older export: the id says it is a notable
        passive("duration7", "Reduced Duration", 6, weapon_set=1),
        passive("spells20", "Spell Damage", 9),
        passive("AscendancySorceress1Small10", "Remnant Range", 22) | {"ascendancy": True},
    ],
    "skills": [
        gem(BOMB, "Frost Bomb", 1),
        gem("Metadata/Items/Gems/SkillGemSpark", "Spark", 1, 5),
        gem(ORB, "Orb of Storms", 6),
        gem("Metadata/Items/Gems/SkillGemEmberFusillade", "Ember Fusillade", 14, main=True),
    ],
    "supports": [
        gem("Metadata/Items/Gems/SupportGemUnleash", "Unleash", 6, skill_id=ORB, skill="Orb of Storms"),
        gem("Metadata/Items/Gems/SupportGemSpellEcho", "Spell Echo", 5, skill_id=BOMB, skill="Frost Bomb"),
    ],
    "uniques": [{"inventory_id": "Flask1", "slot_x": 2, "unique_name": "Example Charm", "level_interval": [6, 100]}],
}


@pytest.fixture(autouse=True)
def no_tree(monkeypatch):
    """The plan's own order unless a test gives a tree: the installed Path of Building's tree differs
    from one machine to another."""
    monkeypatch.setattr(plan_view, "_tree", lambda: None)


def tree(links: dict[str, list[str]], start: str | None = None):
    """A passive tree with these node ids (numbered in order) and links; `start` is the Sorceress start."""
    names = list(links) + ([start] if start and start not in links else [])
    number = {name: index for index, name in enumerate(names, start=1)}
    nodes = {
        str(number[name]): {"stringId": name, "connections": [{"id": number[other]} for other in links.get(name, [])]}
        for name in names
    }
    if start:
        nodes[str(number[start])]["classesStart"] = ["Witch", "Sorceress"]
    return passive_tree.PassiveTree({"nodes": nodes, "classes": [], "groups": {}, "constants": {}})


@pytest.fixture
def plan_file(tmp_path, monkeypatch) -> Path:
    """Where the companion looks for the last export, inside this test's own scratch home."""
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path / "home"))
    path = paths.last_build_plan_file()
    assert paths.home() == tmp_path / "home" and path.is_relative_to(tmp_path), "plan tests write only under their scratch home"
    path.parent.mkdir(parents=True)
    return path


def write(path: Path, plan: dict) -> dict:
    path.write_text(json.dumps(plan))
    loaded = plan_view.load(path)
    assert loaded is not None
    return loaded


def test_checks_follow_current_and_upcoming_breakpoints(plan_file):
    early = {"level": 24, "verdict": "warn", "gearMode": "baseline", "gearNeeds": "+16 Int by 24"}
    later = {"level": 28, "verdict": "ok", "gearMode": "baseline", "gearNeeds": "+8 Int by 28"}
    plan = write(plan_file, {**PLAN, "checks": [later, early],
                            "skills": [*PLAN["skills"], gem("skill-later", "Fireball", 28)]})
    assert "check" not in plan_view.due_now(plan, 22, set())
    assert plan_view.due_now(plan, 23, set())["gearCheck"] == early
    current = plan_view.due_now(plan, 24, set())
    assert current["check"] == current["gearCheck"] == early
    assert current["nextCheck"] == later
    assert "gearCheck" not in plan_view.due_now(plan, 26, set())
    upcoming = plan_view.due_now(plan, 27, set())
    assert upcoming["check"] == early and upcoming["gearCheck"] == upcoming["nextCheck"] == later
    assert upcoming["next"]["level"] == 28
    assert "gearCheck" not in plan_view.due_now(plan, 29, set())


@pytest.mark.parametrize("extra", [{}, {"checks": None}, {"checks": "broken"}, {"checks": []}])
def test_missing_checks_leave_no_check_state(plan_file, extra):
    plan = write(plan_file, {**PLAN, **extra})
    due = plan_view.due_now(plan, 24, set())
    assert not {"check", "nextCheck", "gearCheck"} & due.keys()


def test_malformed_checks_are_dropped_and_older_rows_still_load(plan_file):
    old = {"level": 24, "verdict": "warn", "gearNeeds": "elemental caps assumed", "showGearInField": False}
    bad_rows = [
        "broken", None, {}, {"level": 12}, {"level": True, "verdict": "ok"},
        {"level": 101, "verdict": "ok"}, {"level": 11, "verdict": []},
        {"level": 12, "verdict": "warn", "reasons": "bad list"},
        {"level": 13, "verdict": "warn", "reasons": [42]},
        {"level": 14, "verdict": "warn", "gearNeeds": []},
        {"level": 15, "verdict": "warn", "gearMode": "other"},
        {"level": 16, "verdict": "danger", "danger": {}},
        {"level": 17, "verdict": "warn", "shortfall": 2},
        {"level": 18, "verdict": "warn", "shortfall": True},
        {"level": 19, "verdict": "warn", "dpsChangePct": float("inf")},
    ]
    plan = write(plan_file, {**PLAN, "checks": [*bad_rows, old]})
    assert plan["checks"] == [old]
    early = plan_view.due_now(plan, 12, set())
    assert "check" not in early and early["nextCheck"] == old
    current = plan_view.due_now(plan, 24, set())
    assert current["check"] == old and "gearCheck" not in current


def test_due_now_lists_missing_passives_new_gems_and_the_next_change(plan_file):
    plan = write(plan_file, PLAN)
    due = plan_view.due_now(plan, 6, {"spells18", "mana_flow1", "not_in_the_plan"}, unspent=2)
    assert due["name"] == "Test Stormweaver" and due["level"] == 6
    passives = due["passives"]
    assert (passives["planned"], passives["taken"], passives["due"], passives["offPlan"], passives["unspent"]) == (5, 1, 4, 1, 2)
    assert passives["next"] == [
        {"name": "Intelligence", "level": 3, "notable": False},
        {"name": "Hastening Barrier", "level": 4, "notable": True},
        {"name": "Raw Power", "level": 5, "notable": True},
        {"name": "Reduced Duration", "level": 6, "notable": False, "weaponSet": 1},
    ], "the plan's order, without the node the log saw and without the one planned for level 9"
    assert passives["refund"] == [{"name": "Mana Flow", "level": 3, "notable": False}], "taken, and the plan had it only up to level 5"
    assert passives["refundDue"] == 1 and passives["move"] == []
    assert due["ascendancy"] is None, "the first trial is levels away"
    assert due["gems"] == {
        "since": 3,
        "new": [
            {"skill": "Orb of Storms", "cut": True, "level": 6, "supports": ["Unleash"]},
            {"skill": "Frost Bomb", "cut": False, "level": 5, "supports": ["Spell Echo"]},
        ],
        "drop": [{"skill": "Spark", "cut": True, "level": 1, "supports": []}],
    }, "Frost Bomb itself is from level 1, so only its new support is listed"
    assert due["uniques"] == [{"name": "Example Charm", "slot": "Charm", "level": 6}]
    assert due["next"] == {
        "level": 14,
        "gems": [{"skill": "Ember Fusillade", "cut": True, "level": 14, "supports": [], "main": True}],
        "drop": [], "uniques": [], "ascendancy": 0, "refund": 0, "move": 0,
    }, "an ordinary passive at level 9 is not a change worth announcing"

    early = plan_view.due_now(plan, 4, set())
    assert early["gems"]["new"] == [{"skill": "Frost Bomb", "cut": True, "level": 1, "supports": []}, {"skill": "Spark", "cut": True, "level": 1, "supports": []}]
    assert early["next"]["level"] == 5 and early["next"]["gems"][0]["supports"] == ["Spell Echo"]
    assert plan_view.due_now(plan, 5, set())["next"] == {
        "level": 6,
        "gems": [{"skill": "Orb of Storms", "cut": True, "level": 6, "supports": ["Unleash"]}],
        "drop": [{"skill": "Spark", "cut": True, "level": 1, "supports": []}],
        "uniques": [{"name": "Example Charm", "slot": "Charm", "level": 6}],
        "ascendancy": 0, "refund": 1, "move": 0,
    }

    trial = plan_view.due_now(plan, 22, {"spells18"})
    assert trial["ascendancy"] == {"due": 1, "next": [{"name": "Remnant Range", "level": 22, "notable": False}]}
    assert plan_view.due_now(plan, 21, set())["next"]["ascendancy"] == 1
    assert plan_view.due_now(plan, 22, {"AscendancySorceress1Small10"})["ascendancy"] is None, "the log saw it allocated"
    done = plan_view.due_now(plan, 100, {row["id"] for row in PLAN["sequence"]} - {"mana_flow1"})
    assert done["passives"]["next"] == [] and done["passives"]["due"] == 0 and done["next"] is None


def test_a_weapon_set_move_is_one_action_and_a_refund_names_its_node(plan_file):
    plan = write(plan_file, {**PLAN, "sequence": [
        passive("spells18", "Spell Damage", 2),
        passive("duration7", "Reduced Duration", 3, 9),
        passive("duration7", "Reduced Duration", 10, weapon_set=1),  # the same node, in one weapon set from level 10
        passive("mana_recoup1", "Mana Recoup", 4, 9),
        passive("mana_recoup2", "Mana Recoup", 10),  # another node of the same name
    ]})
    taken = {"spells18", "duration7", "mana_recoup1"}
    before = plan_view.due_now(plan, 9, taken)
    assert before["passives"]["due"] == 0 and before["passives"]["refund"] == [] and before["passives"]["move"] == []
    assert (before["next"]["level"], before["next"]["move"], before["next"]["refund"]) == (10, 1, 1)

    passives = plan_view.due_now(plan, 10, taken, unspent=1)["passives"]
    assert passives["move"] == [{"name": "Reduced Duration", "notable": False, "from": 0, "to": 1, "level": 10}]
    assert passives["refund"] == [{"name": "Mana Recoup", "level": 4, "notable": False}] and passives["refundDue"] == 1
    assert passives["next"] == [{"name": "Mana Recoup", "level": 10, "notable": False}], "the moved node is neither refunded nor asked for"
    assert plan_view.due_now(plan, 14, taken)["passives"]["move"] == [], "like a new gem, a move is listed for four levels"

    never = plan_view.due_now(plan, 10, {"spells18"})["passives"]
    assert never["move"] == [] and never["refund"] == [], "a node that was not taken has nothing to move: it is just one to take"
    assert never["next"][0] == {"name": "Reduced Duration", "level": 10, "notable": False, "weaponSet": 1}


def test_live_state_carries_the_plan_for_the_running_character(tmp_path, content, plan_file):
    lines = [
        zone(0, "G1_1", 1),
        info(1, ": Hero (Sorceress) is now level 2"),
        info(2, ": Hero (Sorceress) is now level 4"),
        info(2, "Successfully allocated passive skill id: spells18, name: Spell Damage"),
        info(2, "Successfully allocated passive skill id: intelligence11, name: Attribute"),
        info(3, "Successfully unallocated passive skill id: intelligence11, name: Attribute"),
        info(3, "Successfully allocated passive skill id: spells18, name: Spell Damage", 30),  # taken in the other weapon set too
        zone(5, "G1_town", 15),
    ]
    companion = make(tmp_path, content, lines)
    now = companion.tracker.entered + 10
    run = companion.tracker.active_run()
    assert run is not None
    assert companion.tracker.passives_allocated(run["id"]) == {"spells18"}, "the last line about a node decides"
    assert live_state(companion.tracker, content, now=now)["buildPlan"] is None, "no export yet: nothing to show, and no error"

    write(plan_file, PLAN)
    state = live_state(companion.tracker, content, now=now)
    plan = state["buildPlan"]
    assert plan["level"] == 4 and plan["name"] == "Test Stormweaver"
    assert [node["name"] for node in plan["passives"]["next"]] == ["Intelligence", "Mana Flow", "Hastening Barrier"]
    assert plan["passives"]["taken"] == 1 and plan["passives"]["planned"] == 4
    assert plan["passives"]["unspent"] == state["run"]["passivePoints"]["unspent"] == 3, "a node in both weapon sets costs no shared point"
    assert state["run"]["passivePoints"]["weaponSet"]["perSet"] == [1, 1]
    compact = views.snapshot(companion.tracker, content, now=now, detail="compact")
    assert compact["buildPlan"] == plan, "agents get the same plan view as the page"

    # A newer export replaces the one already read.
    write(plan_file, {**PLAN, "name": "Second export", "sequence": PLAN["sequence"][:1]})
    plan = live_state(companion.tracker, content, now=now)["buildPlan"]
    assert plan["name"] == "Second export" and plan["passives"]["next"] == [] and plan["passives"]["planned"] == 1

    # A plan for another base class says only that.
    write(plan_file, {**PLAN, "ascendancy": "Witch2"})
    assert live_state(companion.tracker, content, now=now)["buildPlan"] == {
        "name": "Test Stormweaver", "mismatch": {"plan": "Witch", "character": "Sorceress"},
    }


def test_weapon_set_nodes_and_ascendancy_nodes_do_not_cost_shared_points(tmp_path, content, plan_file):
    write(plan_file, PLAN)
    allocate = [
        info(2, f"Successfully allocated passive skill id: {node}, name: {node}")
        for node in ("spells18", "duration7", "cast_speed40", "cast_speed40", "AscendancySorceress1Small10", "AscendancySorceress1Notable9", "not_in_the_plan")
    ]
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), info(1, ": Hero (Sorceress) is now level 6"), *allocate])
    points = live_state(companion.tracker, content, now=companion.tracker.entered + 10)["run"]["passivePoints"]
    assert (points["earned"], points["spent"], points["unspent"], points["overspent"]) == (5, 2, 3, 0), (
        "spells18 and the node the plan does not know are shared; the ascendancy nodes are free"
    )
    assert points["weaponSet"] == {"earned": 0, "spent": 2, "perSet": [2, 1], "unspent": 0, "unconfirmed": 0, "assumed": 0}, (
        "duration7 is in weapon set 1 in the plan, and cast_speed40, taken twice, is in both sets"
    )


def test_next_nodes_start_next_to_what_is_allocated_and_lead_to_a_notable(plan_file, monkeypatch):
    sequence = [
        passive("far1", "Far", 2),
        passive("far2", "Farther", 2),
        passive("near1", "Near", 3),
        passive("path1", "Path", 3),
        passive("big", "Big Notable", 4, notable=True),
        passive("loose", "Unlinked", 2),
        passive("unknown", "Not in the tree", 2),
    ]
    plan = write(plan_file, {**PLAN, "sequence": [row | {"pob_id": 1000 + i} for i, row in enumerate(sequence)]})
    monkeypatch.setattr(plan_view, "_tree", lambda: tree({
        "origin": ["taken"], "taken": ["near1", "path1"], "near1": ["far1"], "far1": ["far2"],
        "path1": ["big"], "big": [], "far2": [], "loose": [],
    }, start="origin"))
    names = [node["name"] for node in plan_view.due_now(plan, 6, {"taken"})["passives"]["next"]]
    assert names == ["Path", "Big Notable", "Near", "Far"], "the path to the notable first, then outward from the taken node"
    due = plan_view._take_order(plan, [row for row in plan["passives"]], {"taken"})
    assert [row["id"] for row in due] == ["path1", "big", "near1", "far1", "far2", "loose", "unknown"], (
        "nodes the taken ones do not reach keep the plan's order at the end"
    )
    monkeypatch.setattr(plan_view, "_tree", lambda: tree({"origin": ["far1"], "far1": ["far2"], "far2": []}, start="origin"))
    assert [row["id"] for row in plan_view._take_order(plan, plan["passives"][:3], set())][:2] == ["far1", "far2"], (
        "with nothing taken yet the class start is where the path begins"
    )


@pytest.mark.parametrize("text", [
    "", "{not json", "[]", "null", '{"schema_version": 2, "sequence": []}', '{"schema_version": 1, "sequence": "none"}', "\xff\xfe",
])
def test_an_unreadable_plan_is_no_plan(tmp_path, content, plan_file, text):
    plan_file.write_bytes(text.encode("latin-1"))
    assert plan_view.load(plan_file) is None
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), info(1, ": Hero (Sorceress) is now level 2")])
    state = live_state(companion.tracker, content, now=companion.tracker.entered + 10)
    assert state["buildPlan"] is None and state["run"]["level"] == 2, "the rest of the state is unaffected"


def test_malformed_rows_are_left_out_and_the_rest_is_used(plan_file):
    broken = {
        **PLAN,
        "sequence": [*PLAN["sequence"][:2], {"id": "x", "name": "No interval"}, {"name": "No id", "level_interval": [2, 100]}, "text", None,
                     passive("y", "Bad interval", 2) | {"level_interval": ["2", 100]}],
        "skills": [gem(ORB, "Orb of Storms", 6), {"level_interval": [1, 100]}],
        "supports": "none",
        "uniques": [{"unique_name": "Ingenuity", "level_interval": [3, 100]}],
    }
    plan = write(plan_file, broken)
    assert [row["id"] for row in plan["passives"]] == ["spells18", "intelligence11"]
    due = plan_view.due_now(plan, 6, set())
    assert due["passives"]["due"] == 2 and due["gems"]["new"] == [{"skill": "Orb of Storms", "cut": True, "level": 6, "supports": []}]
    assert due["uniques"] == [{"name": "Ingenuity", "slot": "", "level": 3}]


def test_an_export_is_read_back_with_its_notables(tmp_path, monkeypatch, plan_file):
    """The real writer and the reader agree: build_plan.export() leaves what the companion reads."""
    monkeypatch.setenv("POE2AGENT_FILTER_DIR", str(tmp_path / "game"))
    assert paths.build_planner_dir().is_relative_to(tmp_path)

    def node(pob_id, links, game_id, kind="Normal"):
        return {"id": pob_id, "gameId": game_id, "links": links, "name": f"Node {pob_id}", "type": kind, "weaponSet": 0, "ascendancy": None}

    snapshot = {
        "class": "Sorceress", "ascendancy": "Sorceress1", "ascendancyName": "Stormweaver", "root": 1, "rootLinks": [2],
        "nodes": [node(2, [1, 3], "spells18"), node(3, [2, 4], "cast_speed40", "Notable"), node(4, [3], "spells19")],
        "groups": [{"index": 1, "isMain": True, "gems": [
            {"id": "Metadata/Items/Gems/SkillGemEmberFusillade", "name": "Ember Fusillade", "tier": 5, "level": 14, "support": False, "main": True},
        ]}],
        "items": [],
    }
    result = build_plan.export(build_plan.make_plan(snapshot, [], {}, []), "Read back")
    assert Path(result["last_plan_path"]) == plan_file
    assert "notable" not in json.dumps(json.loads(Path(result["path"]).read_text(encoding="utf-8"))), "the game's file keeps its own fields only"
    plan = plan_view.load()
    assert plan is not None
    due = plan_view.due_now(plan, 3, {"spells18"}, unspent=1)
    assert due["name"] == "Read back" and due["passives"]["next"] == [{"name": "Node 3", "level": 3, "notable": True}]
    assert due["next"]["level"] == 14 and due["next"]["gems"][0]["main"] is True
    assert plan_view.plan_class(plan) == "Sorceress"


def test_granted_skills_follow_current_stage(plan_file):
    data = {**PLAN, "granted_skills": [
        {"name": "Mana Drain", "sources": ["Attuned Wand"], "supports": ["Efficiency I"],
         "level_interval": [6, 15]},
        {"name": "Elemental Storm", "sources": ["Tempest Caller"], "supports": [],
         "level_interval": [16, 100]},
        {"name": "Bad", "level_interval": [1, 100], "sources": "bad", "supports": []}]}
    loaded = write(plan_file, data)
    assert "grantedSkills" not in plan_view.due_now(write(plan_file, PLAN), 6, set())
    loaded = write(plan_file, data)
    assert plan_view.due_now(loaded, 6, set())["grantedSkills"][0]["sources"] == ["Attuned Wand"]
    assert [row["name"] for row in plan_view.due_now(loaded, 16, set())["grantedSkills"]] == ["Elemental Storm"]


def test_plan_fixtures_have_the_shape_the_reader_produces(plan_file):
    shape = plan_view.due_now(write(plan_file, PLAN), 6, set(), unspent=1)
    for name in ("town-plan", "clearfell-plan"):
        state = json.loads((WEB_DIR / "fixtures" / f"{name}.json").read_text(encoding="utf-8"))["state"]
        plan = state["buildPlan"]
        assert set(plan) == set(shape), name
        assert set(plan["passives"]) == set(shape["passives"]) and set(plan["gems"]) == set(shape["gems"]), name
        assert set(plan["next"]) == set(shape["next"]), name
        assert {"overspent", "assumed", "weaponSet"} <= set(state["run"]["passivePoints"]), name
        assert plan["level"] == state["run"]["level"] and plan["passives"]["unspent"] == state["run"]["passivePoints"]["unspent"], name
    for name in ("town", "clearfell"):
        assert "buildPlan" not in json.loads((WEB_DIR / "fixtures" / f"{name}.json").read_text(encoding="utf-8"))["state"], "the page must draw without a plan"
