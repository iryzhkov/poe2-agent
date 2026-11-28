"""End-to-end checks against a real Path of Building install. Skipped when PoB or LuaJIT is missing."""

import shutil

import pytest

from poe2agent import paths
from poe2agent.bridge import BridgeError, PobBridge
from poe2agent.service import Session

pytestmark = pytest.mark.skipif(
    shutil.which("luajit") is None or not (paths.pob_dir() / "src" / "Launch.lua").is_file(),
    reason="Path of Building PoE2 and LuaJIT are not installed",
)


@pytest.fixture(scope="module")
def bridge():
    with PobBridge() as running:
        yield running


@pytest.fixture
def session(bridge, tmp_path):
    current = Session(bridge=bridge, state_dir=tmp_path)
    current.call("new_build")
    current.call("add_socket_group", text="Ember Fusillade 20/20 1", makeMain=True)
    return current


def test_main_skill_and_numbers(session):
    summary = session.call("summary")
    assert summary["mainSkill"]["name"] == "Ember Fusillade"
    assert summary["offence"]["TotalDPS"] > 0
    assert summary["defence"]["Life"] > 0


def test_build_is_saved_and_restored(session, bridge, tmp_path):
    assert (tmp_path / "current.xml").is_file()
    restored = Session(bridge=bridge, state_dir=tmp_path)
    assert restored.call("summary")["mainSkill"]["name"] == "Ember Fusillade"


def test_fusillade_model_reads_pob(session):
    result = session.skill_mechanics()
    assert result["fullVolley"]["embers"] == 10
    assert result["inputs"]["bonus_per_ember_pct"] == pytest.approx(7.0)


def test_tree_suggest_ranks_nodes(session):
    result = session.call("tree_suggest", maxCost=2, limit=3)
    assert result["evaluated"] > 0
    assert result["results"][0]["deltas"]["CombinedDPS"]["delta"] > 0


def test_item_whatif_reports_unsupported_lines(session):
    text = "Rarity: Rare\nTest Loop\nSapphire Ring\n30% increased Fire Damage\nA modifier that does not exist"
    result = session.call("item_whatif", text=text, slot="Ring 1")
    assert result["summary"]["CombinedDPS"]["delta"] > 0
    assert result["item"]["unsupportedLines"] == ["A modifier that does not exist"]


def test_gem_whatif_leaves_build_unchanged(session):
    before = session.call("summary")["offence"]["TotalDPS"]
    result = session.call("gem_whatif", group=1, add=["Controlled Destruction"])
    assert result["summary"]["TotalDPS"]["after"] > before
    assert session.call("summary")["offence"]["TotalDPS"] == pytest.approx(before)


def test_supports_for_a_named_skill(session):
    names = {s["name"] for s in session.call("supports_for", name="Ember Fusillade")["supports"]}
    assert "Controlled Destruction" in names


def test_bridge_log_stays_in_scratch_home(bridge, scratch_home):
    assert bridge._log_path.is_relative_to(scratch_home)


def test_add_group_accepts_short_gem_lines(session):
    session.call("add_socket_group", text="Ember Fusillade 20/20\nWildshards II", makeMain=True)
    result = session.skill_mechanics()
    assert result["wildshards"]["chancePct"] == 25
    assert result["wildshards"]["castsToFullVolley"]["expected"] < 10


def test_tree_node_describes_neighbours(session):
    suggestion = session.call("tree_suggest", maxCost=2, limit=1)["results"][0]["node"]
    info = session.call("tree_node", node=suggestion["id"], radius=3)
    assert info["id"] == suggestion["id"]
    assert info["neighbours"]
    assert info["pathFromTree"]


def test_tree_optimize_keeps_points_and_restores_build(session):
    for _ in range(4):
        best = session.call("tree_suggest", maxCost=2, limit=1)["results"][0]["node"]
        session.call("tree_alloc", add=[best["id"]])
    before = session.call("summary")
    result = session.call("tree_optimize", maxSteps=2, maxRespec=4)
    assert "error" not in result
    plan = result["plan"]
    assert len(plan["add"]) == len(plan["remove"]) - plan["unspentPoints"]
    after = session.call("summary")
    assert after["character"]["passivePointsUsed"] == before["character"]["passivePointsUsed"]
    assert after["offence"]["CombinedDPS"] == pytest.approx(before["offence"]["CombinedDPS"])


def test_sustain_reports_mana(session):
    result = session.sustain(scan_config=False)
    assert "Mana" in result["resources"]
    assert result["resources"]["Mana"]["costPerCast"] > 0
    assert result["verdict"]


def test_errors_come_back_as_bridge_errors(session):
    with pytest.raises(BridgeError, match="Unknown passive node"):
        session.call("tree_whatif", add=["No Such Node Anywhere"])
