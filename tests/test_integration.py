"""End-to-end checks against a real Path of Building install. Skipped when PoB or LuaJIT is missing."""

import shutil

import pytest

from poe2agent import paths, tree_growth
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


def test_variant_ascendancy_is_visible_and_allocates(session):
    session.load('{"ascendancy":"Witch3b"}')
    assert session.call("summary")["character"]["ascendancy"] == "Abyssal Lich"
    node = session.call("tree_search", query="Umbral Well")["results"][0]
    assert node["pathCost"] == 2
    suggestions = session.call("tree_suggest", includeAscendancy=True, limit=500)["results"]
    assert any(row["node"]["id"] == node["id"] for row in suggestions)
    assert not tree_growth.grow(session, ["Umbral Well"])["unreached"]
    assert session.call("tree_alloc", add=[node["id"]])["character"]["ascendancyPointsUsed"] == 2


def test_locked_and_leap_allocations_match_pob(session):
    session.load('{"ascendancy":"Druid1"}')
    blocked = session.call("tree_whatif", add=["Hidden Forms"])
    assert blocked["reachable"] is False
    assert "The Unseen Path" in blocked["reason"]
    assert "summary" not in blocked and "points" in blocked
    hypothetical = session.call("tree_whatif", add=["Hidden Forms"], hypothetical=True)
    assert hypothetical["hypothetical"] and hypothetical["addedNodes"] == ["Hidden Forms"]
    assert session.call("tree_whatif", add=["Earthbreaker"])["reachable"] is False

    session.call("tree_alloc", add=["Entwined Realities", "Scarred Faith"])
    before = session.build_xml()
    path = session.call("tree_path", to="One For All")
    assert path["cost"] == 1
    assert [node["name"] for node in path["path"]] == ["One For All"]
    preview = session.call("tree_whatif", add=["One For All"])
    assert preview["addedNodes"] == ["One For All"]
    assert session.build_xml() == before
    growth = tree_growth.grow(session, ["One For All"])
    assert [node["name"] for stage in growth["stages"] for node in stage["add"]] == ["One For All"]
    applied = session.call("tree_alloc", add=["One For All"])
    assert preview["points"]["after"]["passive"] == applied["character"]["passivePointsUsed"]
    assert applied["character"]["passivePointsUsed"] == preview["points"]["before"]["passive"] + 1
    path = session.call("tree_path", to="9018")
    growth = tree_growth.grow(session, [9018])
    assert sum(len(stage["add"]) for stage in growth["stages"]) == path["cost"]


def test_attribute_preview_and_suggestion_match_allocation(session):
    session.load('{"ascendancy":"Sorceress1"}')
    metrics = ["Dex"]
    rows = session.call("tree_suggest", attribute="Dex", metrics=metrics, types=["Normal"], limit=40)["results"]
    row = next(row for row in rows if row["node"].get("isAttribute"))
    node = row["node"]["id"]
    before = session.build_xml()
    preview = session.call("tree_whatif", add=[node], attribute="Dex", metrics=metrics)
    assert session.build_xml() == before
    applied = session.call("tree_alloc", add=[node], attribute="Dex", weaponSet=1)
    # The active skill uses set 1. That set receives the allocated attribute.
    assert applied["character"]["weaponSet1PointsUsed"] > 0
    assert session.call("tree_node", node=node, radius=0)["weaponSet"] == 1
    assert applied["defence"]["Dex"] == preview["summary"]["Dex"]["after"]
    assert row["deltas"]["Dex"]["delta"] == preview["summary"]["Dex"]["delta"] > 0


def test_ascendancy_choice_preview_replaces_other_option(session):
    session.load('{"ascendancy":"Mercenary3"}')
    session.call("add_socket_group", text="Fireball 20/20 1", makeMain=True)
    session.call("tree_alloc", add=["Bolstering Implants"])
    before = session.build_xml()
    assert session.call("tree_path", to="Neurological Implants")["cost"] == 0
    preview = session.call("tree_whatif", add=["Neurological Implants"])
    assert preview["removedNodes"] == ["Bolstering Implants"]
    assert preview["points"]["before"] == preview["points"]["after"]
    assert session.build_xml() == before
    applied = session.call("tree_alloc", add=["Neurological Implants"])
    assert preview["summary"]["CombinedDPS"]["after"] == pytest.approx(applied["offence"]["CombinedDPS"])


def test_unmodelled_passive_lines_are_visible(session):
    session.load('{"ascendancy":"Witch1"}')
    info = session.call("tree_node", node="Pyromantic Pact", radius=0)
    assert any("Infernal Flame" in line for line in info["notCalculated"])
    hit = session.call("tree_search", query="Pyromantic Pact")["results"][0]
    preview = session.call("tree_whatif", add=[info["id"]])
    assert hit["notCalculated"] == info["notCalculated"]
    assert preview["notCalculated"] == info["notCalculated"]


def test_jewel_preview_includes_socket_path_and_default_radius(session):
    session.load('{"ascendancy":"Sorceress1"}')
    session.call("add_socket_group", text="Fireball 20/20 1", makeMain=True)
    text = ("Rarity: Rare\nTest Star\nTime-Lost Sapphire\n--------\n"
            "Small Passive Skills in Radius also grant 3% increased Spell Damage\n")
    explicit = text.replace("--------\n", "--------\nRadius: Small\n--------\n", 1)
    socket = "Jewel 61419"
    radii = session.call("jewel_sockets", socket=61419)["sockets"][0]["radii"]
    small, medium = radii[:2]
    assert small["radius"] == "Small" and medium["radius"] == "Medium"
    assert {row["id"] for row in medium["notables"] if not row.get("added")} == {
        row["id"] for row in small["notables"]
    }
    before = session.build_xml()
    preview = session.call("item_whatif", slot=socket, text=text)
    assert preview["points"] > 0 and preview["radius"] == "Small"
    assert session.build_xml() == before
    upgraded = text.replace("Small Passive Skills", "Upgrades Radius to Large\nSmall Passive Skills")
    assert session.call("jewel_sockets", socket=61419, jewel=upgraded)["sockets"][0]["radius"] == "Large"
    session.call("tree_alloc", add=[61419])
    applied = session.call("equip_item", slot=socket, text=explicit)["summary"]
    assert preview["summary"]["CombinedDPS"]["after"] == pytest.approx(applied["offence"]["CombinedDPS"])
    assert preview["summary"]["Life"]["after"] == applied["defence"]["Life"]
    assert preview["summary"]["Life"]["delta"] > 0
    assert session.call("item_whatif", text=text)["slot"] == socket


def test_tree_changing_jewel_is_socketed_and_restored(session):
    session.load('{"ascendancy":"Sorceress1"}')
    session.call("add_socket_group", text="Fireball 20/20 1", makeMain=True)
    session.call("tree_alloc", add=[61419, 60878, 10398, 47441])
    text = ("Rarity: UNIQUE\nUndying Hate\nTimeless Jewel\n--------\n"
            "Limited to: 1 Historic\nRadius: Very Large\n--------\n"
            "Glorifying the defilement of 2000 souls in tribute to Amanamu\n"
            "Passives in radius are Conquered by the Abyssals\nHistoric\n")
    socket = "Jewel 61419"
    before = session.build_xml()
    preview = session.call("item_whatif", slot=socket, text=text)
    assert session.build_xml() == before
    assert "Seed-specific" in preview["note"]
    applied = session.call("equip_item", slot=socket, text=text)["summary"]
    metric = preview["summary"]["CombinedDPS"]
    assert metric["after"] == pytest.approx(applied["offence"]["CombinedDPS"])
    assert metric["after"] != metric["before"]


def test_controlled_metamorphosis_reports_opened_passives(session):
    session.load('{"ascendancy":"Sorceress1"}')
    session.call("add_socket_group", text="Fireball 20/20 1", makeMain=True)
    slot = "Jewel 61419"
    text = ("Rarity: UNIQUE\nControlled Metamorphosis\nDiamond\n--------\n"
            "Limited to: 1\nRadius: Variable\n--------\nOnly affects Passives in Large Ring\n"
            "Passives in Radius can be Allocated without being connected to your tree\n"
            "-10% to all Elemental Resistances\n")
    before = session.build_xml()
    row = session.call("jewel_sockets", socket=slot, jewel=text, metrics=["Life"])["sockets"][0]
    assert row["radius"] == "Large Ring"
    assert session.build_xml() == before
    opened = row["opened"][0]
    assert opened["points"] == 1
    assert session.call("tree_path", to=opened["node"]["id"])["cost"] > 1
    session.call("tree_alloc", add=[61419])
    equipped = session.call("equip_item", slot=slot, text=text)["summary"]["defence"]["Life"]
    allocated = session.call("tree_alloc", add=[opened["node"]["id"]])["defence"]["Life"]
    assert opened["gain"] == allocated - equipped


def test_gem_info_translates_both_qualities_and_requirements(session):
    session.load('{"ascendancy":"Mercenary3"}')
    session.call("add_socket_group", text="Fireball 20/20 1", makeMain=True)
    info = session.call("gem_info", name="Fireball", level=20)
    assert info["gem"]["reqInt"] == 157
    assert info["requiredLevel"] == 90
    assert not info["additionalQualityActive"]
    assert any("10%" in row["at20"] and "0.5%" in row["per1"] for row in info["quality"])
    assert info["additionalQuality"]
    assert any("fire" in line.lower() for line in info["statSets"][0]["lines"])
    assert "levelData" not in info and "qualityStats" not in info
    assert session.call("gem_info", name="Fireball", raw=True)["altQualityStats"]
    session.call("tree_alloc", add=["Advanced Thaumaturgy"])
    assert session.call("gem_info", name="Fireball")["additionalQualityActive"]
