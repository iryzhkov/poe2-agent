"""End-to-end checks against a real Path of Building install. Skipped when PoB or LuaJIT is missing."""

import json
import shutil
import xml.etree.ElementTree as ET

import pytest

from poe2agent import build_plan, paths, tree_growth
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


def test_support_options_rank_named_loaded_skill_and_restore_main(session):
    session.call("add_socket_group", text="Orb of Storms 7/0", makeMain=True)
    before = session.build_xml()
    ranked = build_plan.support_options(session, "Ember Fusillade", level=16, limit=100)
    assert ranked["group"] == 1
    calculated = [row for row in ranked["results"] if "gain" in row]
    gains = [row["gain"]["delta"] for row in calculated]
    assert gains == sorted(gains, reverse=True)
    assert all(row["level"] <= 16 for row in ranked["results"] if "level" in row)
    assert all(row.get("note") == "PoB does not calculate this."
               for row in ranked["results"][len(calculated):])
    assert session.build_xml() == before
    assert session.call("summary")["mainSkill"]["name"] == "Orb of Storms"

    chosen = next(row for row in calculated if row["name"] == "Controlled Destruction")
    session.call("set_main_skill", group=1)
    applied = session.call("gem_apply", group=1, add=[chosen["name"]])
    assert chosen["gain"]["after"] == pytest.approx(applied["offence"]["CombinedDPS"])
    assert chosen["manaCost"]["after"] == applied["offence"]["ManaCost"]
    assert chosen["effects"]


def test_support_ranking_shows_cooldown_and_empty_stat_mappings(session):
    session.call("add_socket_group", text="Orb of Storms 7/0", makeMain=True)
    options = build_plan.support_options(session, level=1, limit=100)
    hourglass = next(row for row in options["results"] if row["name"] == "Hourglass")
    assert any("more Damage" in line for line in hourglass["effects"])
    assert any("Cooldown" in line for line in hourglass["effects"])
    applied = session.call("gem_apply", group=2, add=["Hourglass"])
    assert hourglass["sideEffects"]["Cooldown"]["after"] == applied["offence"]["Cooldown"]
    barbs = session.call("gem_info", name="Barbs I")["statSets"][0]
    assert barbs["note"] == "PoB does not calculate this."
    assert any("Thorns" in line for line in barbs["notCalculated"])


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
    saved_mtime = session.state_file.stat().st_mtime_ns
    result = session.call("tree_optimize", maxSteps=2, maxRespec=4)
    assert session.state_file.stat().st_mtime_ns == saved_mtime
    assert "error" not in result
    tiny = session.call("tree_optimize", maxSeconds=0.000001)
    assert tiny["testedSwaps"] == 0
    assert "no swap was tested" in tiny["searchStopped"]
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


def test_restart_recovers_committed_build(session):
    saved = session.state_file.read_bytes()
    process = session.bridge._process
    process.kill()
    process.wait()
    assert session.call("summary")["mainSkill"]["name"] == "Ember Fusillade"
    assert session.state_file.read_bytes() == saved
    session.call("config_set", values={"buffOnslaught": True})
    assert session.call("summary")["mainSkill"]["name"] == "Ember Fusillade"


def test_replacement_history_and_conflict(session, tmp_path):
    initial = session.state_file.read_bytes()
    other = Session(state_dir=tmp_path)
    try:
        other.call("new_build", className="sorceress", ascendancy="stormweaver", level=36)
        saved = other.state_file.read_bytes()
        session.close()  # Losing the engine must not silently adopt another session's build.
        with pytest.raises(BridgeError, match="Another session changed"):
            session.call("summary")
        with pytest.raises(BridgeError, match="Another session changed"):
            session.call("config_set", values={"buffOnslaught": True})
        assert session.state_file.read_bytes() == saved
        assert session.restore("current")["character"]["level"] == 36
        entry, = session.history()
        assert entry["class"] and entry["level"] == "1" and entry["date"]
        assert session.restore(entry["id"])["mainSkill"]["name"] == "Ember Fusillade"
        assert session.state_file.read_bytes() == initial
    finally:
        other.close()


def test_recovery_can_replace_damaged_or_missing_shared_build(session):
    from poe2agent.buildcode import decode_code, encode_xml

    saved = session.state_file.read_bytes()
    session.call("new_build", level=12)
    first, = session.history()
    session.state_file.write_bytes(b"<broken")
    assert "PathOfBuilding2" in decode_code(session.export_code())
    assert session.restore(first["id"])["mainSkill"]["name"] == "Ember Fusillade"
    assert session.state_file.read_bytes() == saved
    assert any("error" in row for row in session.history())
    for index in range(7):
        (session.state_dir / "build-history" / f"junk-{index}.xml").write_text("<")
    session.state_file.unlink()
    session.close()
    assert session.call("summary")["mainSkill"]["name"] == "Ember Fusillade"
    assert decode_code(session.export_code()).encode() == saved
    session.call("new_build", level=35)
    assert any(row.get("level") == "1" for row in session.history())
    assert sum("error" in row for row in session.history()) == 5
    session.state_file.write_bytes(b"<broken")
    assert session.load(encode_xml(saved.decode()))["mainSkill"]["name"] == "Ember Fusillade"


def test_multiline_quest_option_survives_save_restart_and_history(session):
    config = session.call("config_list", query="Medallion")["options"]
    option = next(row for row in config if row["var"].startswith("quest"))
    value = next(row["value"] for row in option["choices"] if "\n" in row["value"] and "Charm Slot" in row["value"])
    name = option["var"]
    before = session.output("CharmLimit")["player"]["CharmLimit"]
    session.call("config_set", values={name: value})
    assert session.output("CharmLimit")["player"]["CharmLimit"] == before + 1
    saved = session.state_file.read_bytes()
    assert value.encode() in saved
    session.close()
    assert session.output("CharmLimit")["player"]["CharmLimit"] == before + 1
    assert session.call("config_list", query="Medallion")["options"][0]["value"] == value
    session.call("new_build")
    entry, = session.history()
    session.restore(entry["id"])
    assert session.state_file.read_bytes() == saved
    assert session.output("CharmLimit")["player"]["CharmLimit"] == before + 1


def test_gem_level_quality_and_support_selection(session):
    before = session.state_file.read_bytes()
    preview = session.call("gem_whatif", group=1, set=[{"name": "Ember Fusillade", "level": 10, "quality": 9}])
    assert preview["mainSkillAfter"]["level"] == 10
    assert preview["mainSkillAfter"]["quality"] == 9
    assert session.state_file.read_bytes() == before
    for level in (19, 21):
        session.call("gem_apply", group=1, set=[{"name": "Ember Fusillade", "level": level, "quality": 17}])
        gem, = session.call("skills")["groups"][0]["gems"]
        assert (gem["level"], gem["quality"]) == (level, 17)
    result = session.call("gem_apply", group=1, add=["Unleash"])
    added, = result["addedGems"]
    assert added["support"]
    assert session.call("gem_info", name=added["id"])["support"]
    saved = session.state_file.read_bytes()
    with pytest.raises(BridgeError, match="Valid skills: 1"):
        session.call("set_main_skill", group=1, activeSkill=999)
    with pytest.raises(BridgeError, match="Valid stat sets:"):
        session.call("set_main_skill", group=1, statSet=999)
    assert session.state_file.read_bytes() == saved


def test_socket_group_validates_all_lines(session):
    before = session.state_file.read_bytes()
    with pytest.raises(BridgeError, match="Did you mean Fireball"):
        session.call("add_socket_group", text="Spark\nFierball")
    with pytest.raises(BridgeError, match="Ambiguous gem"):
        session.call("add_socket_group", text="Spark\nFire")
    assert session.state_file.read_bytes() == before
    assert len(session.call("skills")["groups"]) == 1


def test_tree_conversion_keeps_its_own_history_entry(session):
    if session.call("summary")["latestTreeVersion"] != "0_5":
        pytest.skip("this fixture uses the pinned 0.5 engine")
    session.call("tree_convert", version="0_4")
    before = session.state_file.read_bytes()
    peers = {row["id"] for row in session.history()}
    assert session.call("tree_convert")["converted"]
    entry, = [row for row in session.history() if row["id"] not in peers]
    session.restore(entry["id"])
    assert session.state_file.read_bytes() == before
    assert session.call("summary")["treeVersion"] == "0_4"


def test_flask_defaults_and_focus_slots(session):
    for base, slot in (("Lesser Life Flask", "Flask 1"), ("Lesser Mana Flask", "Flask 2")):
        text = f"Rarity: Normal\n{base}"
        assert session.call("item_whatif", text=text)["slot"] == slot
        assert session.call("equip_item", text=text, slot=slot.lower())["equipped"]["slot"] == slot
    with pytest.raises(BridgeError, match="cannot be equipped"):
        session.call("equip_item", text="Rarity: Normal\nLesser Mana Flask", slot="Flask 1")
    assert session.call("parse_item", text="Rarity: Normal\nTwig Focus")["slot"] == "Weapon 2"


def test_failed_changes_keep_xml_and_output(session):
    import re

    from poe2agent.buildcode import BuildSourceError, encode_xml

    xml = session.build_xml()
    saved = session.state_file.read_bytes()
    before = session.call("summary")
    with pytest.raises(BridgeError, match="Unknown gem"):
        session.call("gem_whatif", group=1, set=[{"name": "Ember Fusillade", "level": 1}], add=["Unknown Gem"])
    with pytest.raises(BridgeError, match="Valid values: None, Boss, Pinnacle, Uber"):
        session.call("config_set", values={"buffOnslaught": True, "enemyIsBoss": "Pinacle"})
    with pytest.raises(BuildSourceError, match="incomplete"):
        session.load(encode_xml(xml[:len(xml) // 2]))
    with pytest.raises(BridgeError, match="needs a newer Path of Building.*data_update"):
        session.load(encode_xml(re.sub(r'treeVersion="[^"]+"', 'treeVersion="99_0"', xml)))
    assert session.state_file.read_bytes() == saved
    assert session.call("summary") == before


def test_import_reports_unknown_gem_and_passive(session):
    import xml.etree.ElementTree as ET

    from poe2agent.buildcode import encode_xml

    root = ET.fromstring(session.build_xml())
    gem = root.find(".//Gem")
    gem.set("nameSpec", "Future Test Gem")
    gem.set("gemId", "Metadata/Items/Gems/SkillGemFutureTest")
    gem.set("skillId", "FutureTestPlayer")
    spec = root.find("./Tree/Spec")
    spec.set("nodes", spec.get("nodes", "") + ",7777777")
    result = session.load(encode_xml(ET.tostring(root, encoding="unicode")))
    assert any(row.get("name") == "Future Test Gem" for row in result["unmapped"])
    assert any(row.get("pob_id") == 7777777 for row in result["unmapped"])


def test_recalc_failure_and_timeout_recover_the_same_build(scratch_home, monkeypatch):
    script = paths.bridge_script()
    probe = scratch_home / "bridge-faults.lua"
    fault = """
commands.test_calc_error = function()
	getBuild().calcsTab.BuildOutput = function() error("injected calculation failure") end
	return {}
end
commands.test_timeout = function()
	while true do end
end

"""
    marker = "respond({ id = 0, ok = true"
    probe.write_text(script.read_text().replace(marker, fault + marker), encoding="utf-8")
    monkeypatch.setattr(paths, "bridge_script", lambda: probe)
    with PobBridge() as bridge:
        session = Session(bridge=bridge)
        session.call("new_build", level=36)
        before = session.call("summary")
        saved = session.state_file.read_bytes()
        bridge.call("test_calc_error")
        with pytest.raises(BridgeError, match="injected calculation failure"):
            session.call("config_set", values={"buffOnslaught": True})
        assert session.call("summary") == before
        process = bridge._process
        bridge.request_timeout = 0.25
        with pytest.raises(BridgeError, match="did not answer"):
            bridge.call("test_timeout")
        assert process.poll() is not None
        bridge.request_timeout = 10
        assert session.call("summary") == before
        assert session.state_file.read_bytes() == saved


def test_mcp_client_receives_a_readable_error(session, monkeypatch):
    import asyncio

    from mcp.client import Client

    from poe2agent import mcp_server

    monkeypatch.setattr(mcp_server, "_session", session)

    async def call():
        async with Client(mcp_server.mcp) as client:
            tools = {tool.name: tool.annotations for tool in (await client.list_tools()).tools}
            for name in ("tree_grow", "trade_study", "search_goal_regex", "stash_search", "vendor_regex"):
                assert tools[name].read_only_hint is False
            response = await client.call_tool("gem_info", {"name": "No Such Gem Anywhere"})
            assert response.is_error
            message, = response.content
            assert "Unknown gem: No Such Gem Anywhere" in message.text
            assert "\n" not in message.text and ".lua:" not in message.text
            invalid = await client.call_tool("new_build", {"level": "high"})
            assert invalid.is_error
            message, = invalid.content
            assert "level" in message.text and "\n" not in message.text and "http" not in message.text
            bad_pattern = await client.call_tool("build_output", {"pattern": "["})
            assert bad_pattern.is_error
            assert "Invalid output filter" in bad_pattern.content[0].text

    asyncio.run(call())


def test_item_whatif_compares_both_rings_without_saving(session):
    before = session.state_file.read_bytes()
    text = "Rarity: Rare\nTest Loop\nSapphire Ring\n30% increased Fire Damage"
    result = session.call("item_whatif", text=text)
    assert {result["slot"], result["alternate"]["slot"]} == {"Ring 1", "Ring 2"}
    assert result["warnings"] and "changed" not in result
    explicit = session.call("item_whatif", text=text, slot="ring 2", detail="full")
    assert explicit["slot"] == "Ring 2" and explicit["changed"]
    assert session.state_file.read_bytes() == before


def test_duplicate_gem_names_can_be_addressed_by_id(session):
    rows = [entry for entry in session.call("gem_search", query="Unleash")["results"] if entry["name"] == "Unleash"]
    assert {row["support"] for row in rows} == {True, False}
    assert session.call("gem_info", name="Unleash")["support"] is False
    explicit = next(row["id"] for row in rows if row["support"])
    assert session.call("gem_info", name=explicit)["support"] is True


def test_pinned_calculation_numbers(session):
    from poe2agent.versions import describe_pob

    if describe_pob(session.bridge.pob_dir)["commit"] != "601768bd105869618c3d6581b883e5d7aeec91b2":
        pytest.skip("exact numbers are for the pinned CI engine")
    session.call("new_build", className="Sorceress", level=36)
    session.call("add_socket_group", text="Spark 20/0", makeMain=True)
    summary = session.call("summary")
    assert summary["treeVersion"] == "0_5"
    assert summary["defence"]["Life"] == 506
    assert summary["offence"]["CombinedDPS"] == pytest.approx(88.367857142857)
    assert summary["offence"]["Speed"] == pytest.approx(1.4285714285714)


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
    retry = session.call("tree_alloc", add=[node], weaponSet=2)
    assert "weapon set is unchanged" in retry["note"]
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


def test_radius_jewels_do_not_reuse_previous_socket_results(session):
    session.load('{"ascendancy":"Sorceress1"}')
    session.call("add_socket_group", text="Fireball 20/0", makeMain=True)
    slots = [61419, 7960]
    session.call("tree_alloc", add=slots)
    compact = session.call("jewel_sockets")
    assert len(json.dumps(compact, separators=(",", ":"))) < 6000
    for slot in slots:
        radius = session.call("jewel_sockets", socket=slot)["sockets"][0]["radii"][0]
        session.call("tree_alloc", add=[node["id"] for node in radius["notables"][:2]])
    before = session.build_xml()

    def item(value):
        return ("Rarity: Rare\nTest Jewel\nTime-Lost Sapphire\n--------\nRadius: Small\n--------\n"
                f"Small Passive Skills in Radius also grant {value}% increased maximum Life\n"
                f"Notable Passive Skills in Radius also grant {value}% increased Spell Damage")

    cases = [(item(value), f"Jewel {slot}") for value in (3, 40) for slot in slots]
    previews = [session.call("item_whatif", text=text, slot=slot)["summary"]["Life"]["after"]
                for text, slot in cases]
    assert session.build_xml() == before
    assert previews[0] != previews[1] and previews[0] < previews[2]
    for expected, (text, slot) in zip(previews, cases, strict=True):
        session.call("load_xml", xml=before)
        assert session.call("equip_item", text=text, slot=slot)["summary"]["defence"]["Life"] == expected


def test_granted_gem_preview_and_allocation_use_the_settled_level(session):
    session.load('{"ascendancy":"Sorceress1"}')
    xml = ET.fromstring(session.build_xml())
    xml.find("Build").set("level", "90")
    xml.find("Build").set("characterLevelAutoMode", "false")
    session.call("load_xml", xml=ET.tostring(xml, encoding="unicode"))
    intelligence = session.call("summary")["defence"]["Int"]
    threshold = session.call("gem_info", name="Firebolt", level=20)["gem"]["reqInt"]
    travel = session.call("tree_search", query="+5 to any Attribute")["results"][0]["id"]
    staff = ("Rarity: Rare\nTest Staff\nAshen Staff\n--------\nImplicits: 1\n"
             "Grants Skill: Level 20 Firebolt")
    session.call("equip_item", slot="Weapon 1", text=staff)
    group = next(group["index"] for group in session.call("skills")["groups"]
                 if any(skill["name"] == "Firebolt" for skill in group["activeSkills"]))
    session.call("set_main_skill", group=group)
    ring = f"Rarity: Rare\nTest Ring\nSapphire Ring\n+{threshold - intelligence - 5} to Intelligence"
    session.call("equip_item", slot="Ring 1", text=ring)
    initial = session.call("tree_alloc", add=[travel], attribute="Int")
    assert initial["mainSkill"]["level"] == 20
    before = session.build_xml()
    gem_preview = session.call("gem_whatif", group=group, set=[{"name": "Firebolt", "level": 1}])
    assert gem_preview["summary"]["CombinedDPS"]["delta"] == 0
    assert any("Firebolt" in warning and "granted skill" in warning for warning in gem_preview["warnings"])
    assert "changed" not in gem_preview
    assert session.build_xml() == before
    preview = session.call("tree_whatif", remove=[travel])["summary"]["CombinedDPS"]
    assert session.build_xml() == before
    assert session.call("summary")["offence"]["CombinedDPS"] == initial["offence"]["CombinedDPS"]
    applied = session.call("tree_alloc", remove=[travel])
    assert applied["mainSkill"]["level"] < 20
    assert preview["after"] == pytest.approx(applied["offence"]["CombinedDPS"])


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
    assert info["additionalQualityAdds"]
    assert any("fire" in line.lower() for line in info["statSets"][0]["lines"])
    assert "levelData" not in info and "qualityStats" not in info
    assert session.call("gem_info", name="Fireball", raw=True)["altQualityStats"]
    session.call("tree_alloc", add=["Advanced Thaumaturgy"])
    assert session.call("gem_info", name="Fireball")["additionalQualityActive"]


def test_ascendancies_browse_tree_without_loading_build(tmp_path, session):
    with PobBridge() as fresh:
        empty = Session(bridge=fresh, state_dir=tmp_path / "empty", persist=False)
        classes = empty.call("ascendancies", className="Witch")["classes"]
        assert "Abyssal Lich" in classes[0]["ascendancies"]
        with pytest.raises(BridgeError, match="Nearby names: Abyssal Lich"):
            empty.call("ascendancies", name="Abyssal Lihc")
        lich = empty.call("ascendancies", name="Abyssal Lich")
        gemling = empty.call("ascendancies", name="Gemling Legionnaire")
        infernalist = empty.call("ascendancies", name="Infernalist")
        with pytest.raises(BridgeError, match="No build is loaded"):
            empty.build_xml()
    session.load('{"ascendancy":"Witch3b"}')
    well = next(row for row in lich["nodes"] if row["name"] == "Umbral Well")
    detail = session.call("tree_node", node=well["id"], radius=0)
    assert well["stats"] == detail["stats"]
    assert well["via"][0]["id"] == detail["pathFromTree"][0]["id"]
    implants = next(row for row in gemling["nodes"] if row["name"] == "Implanted Gems")
    assert {choice["name"] for choice in implants["choices"]} == {
        "Bolstering Implants", "Motoric Implants", "Neurological Implants",
    }
    assert any(row.get("grantedSkills") == ["Virtuous Barrier"] for row in gemling["nodes"])
    pact = next(row for row in infernalist["nodes"] if row["name"] == "Pyromantic Pact")
    assert any("Infernal Flame" in line for line in pact["notCalculated"])


def test_anoint_ranking_matches_replacing_first_anoint(session):
    base = "Rarity: Rare\nTest Amulet\nLapis Amulet\n{anoint} (enchant)\n+12 to maximum Life"
    session.call("equip_item", slot="Amulet", text=base.format(anoint="Allocates Touch the Arcane"))
    before = session.build_xml()
    ranked = session.call("tree_suggest", source="anoint", maxCost=0, limit=3)
    assert ranked["evaluated"] > 100
    for row in ranked["results"]:
        assert row["score"] == pytest.approx(row["deltas"]["CombinedDPS"]["delta"])
    assert session.build_xml() == before
    best = ranked["results"][0]
    recipe = session.call("tree_node", node=best["node"]["id"], radius=0)["recipe"]
    assert best["recipe"] == recipe
    applied = session.call("equip_item", slot="Amulet",
                           text=base.format(anoint=f"Allocates {best['node']['name']}"))["summary"]
    assert best["deltas"]["CombinedDPS"]["after"] == pytest.approx(applied["offence"]["CombinedDPS"])


def test_anoint_budget_filters_before_ranking(session):
    prices = {"Ire": 0.01, "Guilt": 0.02, "Greed": 0.04, "Paranoia": 0.08, "Envy": 0.16,
              "Disgust": 0.32, "Despair": 0.64, "Fear": 1.28, "Suffering": 2.56, "Isolation": 5.12}
    everything = session.call("tree_suggest", source="anoint", limit=2000, emotionPrices=prices)
    capped = session.call("tree_suggest", source="anoint", limit=2000, emotionPrices=prices, maxDivine=2)
    assert capped["unpriced"] > 0  # recipes with a Potent emotion
    assert capped["evaluated"] + capped["overBudget"] + capped["unpriced"] == everything["evaluated"]
    affordable = {row["node"]["id"]: row for row in everything["results"] if row.get("divine", 99) <= 2}
    assert [row["node"]["id"] for row in capped["results"]] == list(affordable)
    for row in capped["results"]:
        assert row["divine"] == pytest.approx(sum(prices[word] for word in row["recipe"]))
    ladder = capped["bestByPrice"]
    assert ladder[0]["gain"] == capped["results"][0]["score"]
    for dearer, cheaper in zip(ladder, ladder[1:]):
        assert cheaper["divine"] < dearer["divine"] and cheaper["gain"] < dearer["gain"]
    found = session.call("tree_suggest", source="anoint", limit=2000, query="Mana Regeneration")
    assert 0 < found["evaluated"] < everything["evaluated"]
    assert all("mana regeneration" in " ".join([row["node"]["name"], *row["stats"]]).lower() for row in found["results"])


def test_minion_metrics_match_raw_engine_and_actual_changes(session):
    session.call("add_socket_group", text="Skeletal Sniper 20/0", makeMain=True)
    raw = session.call("output")
    assert raw["player"]["CombinedDPS"] == 0 < raw["minion"]["CombinedDPS"]
    summary = session.call("summary")
    assert summary["damageSource"] == "minion"
    assert summary["offence"]["CombinedDPS"] == raw["minion"]["CombinedDPS"]
    skill = next(row for row in session.call("all_skills")["skills"] if row["group"] == 2)
    assert skill["damageSource"] == "minion"
    assert skill["offence"]["CombinedDPS"] == raw["minion"]["CombinedDPS"]
    for key in ("Speed", "CritChance", "HitChance"):
        assert summary["offence"].get(key) == raw["minion"].get(key)
        assert skill["offence"].get(key) == raw["minion"].get(key)

    text = "Rarity: Rare\nTest Ring\nSapphire Ring\nMinions deal 30% increased Damage"
    before = session.build_xml()
    preview = session.call("item_whatif", text=text, slot="Ring 1")["summary"]["CombinedDPS"]
    assert session.build_xml() == before
    assert preview["delta"] > 0
    assert preview["afterSource"] == "minion"
    session.call("equip_item", text=text, slot="Ring 1")
    assert preview["after"] == pytest.approx(session.call("output")["minion"]["CombinedDPS"])

    gem = "Uul-Netol's Embrace"
    preview = session.call("gem_whatif", group=2, add=[gem])["summary"]["CombinedDPS"]
    assert preview["delta"] > 0
    session.call("gem_apply", group=2, add=[gem])
    assert preview["after"] == pytest.approx(session.call("output")["minion"]["CombinedDPS"])


def test_pob_warnings_follow_temporary_spirit_and_lineage_changes(session):
    for gem in ("Skeletal Sniper", "Skeletal Arsonist", "Skeletal Frost Mage", "Skeletal Reaver"):
        session.call("add_socket_group", text=f"{gem} 20/0", makeMain=True)
    warnings = session.call("summary")["warnings"]
    assert any("Intelligence requirement" in line for line in warnings)
    spirit = "Your unreserved Spirit is negative"
    assert spirit in warnings

    amulet = "Rarity: Rare\nTest Amulet\nLapis Amulet\n+100 to Spirit"
    session.call("equip_item", slot="Amulet", text=amulet)
    assert spirit not in session.call("summary")["warnings"]
    baseline = session.build_xml()
    preview = session.call("item_whatif", slot="Amulet", text=amulet.replace("+100 to Spirit", "+1 to maximum Life"))
    assert spirit in preview["warnings"]
    assert session.build_xml() == baseline

    gem = "Uul-Netol's Embrace"
    session.call("gem_apply", group=2, add=[gem])
    before = set(session.call("summary")["warnings"])
    preview = session.call("gem_whatif", group=3, add=[gem])
    assert any(gem in line and "lineage" in line for line in preview["warnings"])
    assert set(session.call("summary")["warnings"]) == before
    applied = session.call("gem_apply", group=3, add=[gem])
    assert set(applied["warnings"]) - before <= set(preview["warnings"])


def test_pob_jewel_limit_warning_matches_equipped_jewel(session):
    session.load('{"ascendancy":"Sorceress1"}')
    sockets = session.call("jewel_sockets")["sockets"]
    first, second = [row for row in sockets if row.get("points") and not row["sinister"]][:2]
    session.call("tree_alloc", add=[first["id"], second["id"]])
    jewel = ("Rarity: UNIQUE\nControlled Metamorphosis\nDiamond\n--------\n"
             "Limited to: 1\nRadius: Variable\n--------\nOnly affects Passives in Large Ring\n"
             "Passives in Radius can be Allocated without being connected to your tree\n"
             "-10% to all Elemental Resistances\n")
    session.call("equip_item", slot=first["slot"], text=jewel)
    before = session.build_xml()
    preview = session.call("item_whatif", slot=second["slot"], text=jewel)
    assert session.build_xml() == before
    assert any("exceeding jewel limit" in line for line in preview["warnings"])
    actual = session.call("equip_item", slot=second["slot"], text=jewel)["summary"]
    limits = [line for line in preview["warnings"] if "exceeding jewel limit" in line]
    assert set(limits) <= set(actual["warnings"])


def test_gem_studded_warns_only_for_an_allocated_tie(session):
    session.load('{"ascendancy":"Mercenary3"}')
    session.call("add_socket_group", text="Fireball 1/0\nControlled Destruction\nChain I", makeMain=True)
    assert not any("Gem Studded" in line for line in session.call("summary")["warnings"])
    warnings = session.call("tree_alloc", add=["Gem Studded"])["warnings"]
    tie = next(line for line in warnings if "Gem Studded" in line)
    assert "green, blue tie" in tie
    assert "applies only green" in tie
    applied = session.call("gem_apply", group=1, remove=["Chain I"])
    assert not any("Gem Studded" in line for line in applied["warnings"])
