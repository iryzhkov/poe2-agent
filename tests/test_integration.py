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
    saved_mtime = session.state_file.stat().st_mtime_ns
    result = session.call("tree_optimize", maxSteps=2, maxRespec=4)
    assert session.state_file.stat().st_mtime_ns == saved_mtime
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
