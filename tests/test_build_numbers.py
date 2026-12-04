"""Regressions checked against the installed PoB engine."""

import shutil
import xml.etree.ElementTree as ET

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
def build(bridge):
    session = Session(bridge=bridge, persist=False)
    session.call("new_build")
    xml = ET.fromstring(session.build_xml())
    xml.find("Build").attrib.update(level="60", characterLevelAutoMode="false", viewMode="ITEMS")
    session.call("load_xml", xml=ET.tostring(xml, encoding="unicode"))
    return session


def item(base, *lines):
    return "\n".join(("Rarity: RARE", "Fixture", base, *lines))


def group(build, text):
    return build.call("add_socket_group", text=text, makeMain=True)["groups"][-1]["index"]


def test_stat_set_matches_xml_and_all_skills_restores_selection(build):
    index = group(build, "Essence Drain 10/0")
    effect = build.call("summary")["mainSkill"]["id"]
    root = ET.fromstring(build.build_xml())
    gem = root.find(".//Gem[@nameSpec='Essence Drain']")
    ET.SubElement(gem, "StatSetIndex", grantedEffect=effect, index="2")
    expected = build.call("load_xml", xml=ET.tostring(root, encoding="unicode"))["offence"]["TotalDotDPS"]
    assert expected > 0

    build.call("set_main_skill", group=index, part="Projectile")
    before = build.call("summary")
    assert before["mainSkill"]["statSet"]["index"] == 1
    rows = [row for row in build.call("all_skills")["skills"] if row["group"] == index]
    assert [row["statSet"]["label"] for row in rows] == ["Projectile", "Damage over Time"]
    assert rows[0]["offence"]["TotalDotDPS"] == 0
    assert rows[1]["offence"]["TotalDotDPS"] == pytest.approx(expected)
    assert build.call("summary") == before
    chosen = build.call("set_main_skill", group=index, part="Damage over Time")
    assert chosen["offence"]["TotalDotDPS"] == pytest.approx(expected)
    restored = build.call("load_xml", xml=build.build_xml())
    assert restored["mainSkill"]["statSet"] == chosen["mainSkill"]["statSet"]
    assert restored["offence"]["TotalDotDPS"] == pytest.approx(expected)


def test_all_skills_uses_minion_damage(build):
    index = group(build, "Skeletal Arsonist 14/0")
    rows = [row for row in build.call("all_skills")["skills"] if row["group"] == index]
    assert rows and all(row["damageSource"] == "minion" for row in rows)
    for row in rows:
        selected = build.call("set_main_skill", group=index, activeSkill=row["activeSkill"],
                              minionSkill=row["minionSkill"], statSet=row.get("statSet", {}).get("index"))
        assert row["offence"]["CombinedDPS"] == pytest.approx(selected["offence"]["CombinedDPS"])


def test_breakdown_uses_the_main_skill_after_load_and_remove(build):
    first = group(build, "Spark 5/0")
    main = group(build, "Comet 14/0")
    group(build, "Fireball 10/0")
    build.call("set_main_skill", group=main)
    root = ET.fromstring(build.build_xml())
    calc_input = root.find("./Calcs/Input[@name='skill_number']")
    if calc_input is None:
        calc_input = ET.SubElement(root.find("Calcs"), "Input", name="skill_number")
    calc_input.set("number", str(first))
    summary = build.call("load_xml", xml=ET.tostring(root, encoding="unicode"))
    detail = build.call("breakdown", stat="ManaCost")
    assert detail["skill"]["name"] == summary["mainSkill"]["name"] == "Comet"
    assert detail["breakdown"][-1] == f"= {summary['offence']['ManaCost']}"

    build.call("remove_socket_group", group=first)
    assert build.call("summary")["mainSkill"]["name"] == "Comet"


@pytest.mark.parametrize("carry", [False, True])
def test_item_comparison_matches_equipping_at_pasted_quality(build, carry):
    original = item("Vile Robe", "Quality: 10", "Sockets: S S", "Rune: Perfect Iron Rune", "Rune: None", "Implicits: 0")
    replacement = item("Vile Robe", "Quality: 5", "Implicits: 0", "+50 to maximum Energy Shield")
    build.call("equip_item", text=original, slot="Body Armour")
    preview = build.call("item_whatif", text=replacement, slot="Body Armour", carryOver=carry)
    actual = build.call("equip_item", text=replacement, slot="Body Armour", carryOver=carry)
    assert preview["item"]["quality"] == actual["equipped"]["quality"] == 5
    assert bool(preview["carryOver"].get("runes")) is carry
    assert preview["carryOver"] == actual["carryOver"]
    assert preview["summary"]["EnergyShield"]["after"] == pytest.approx(actual["summary"]["defence"]["EnergyShield"])

    build.call("equip_item", text=original, slot="Body Armour")
    twenty = build.call("equip_item", text=replacement.replace("Quality: 5", "Quality: 20"),
                        slot="Body Armour", carryOver=carry)
    assert preview["at20Quality"]["EnergyShield"]["after"] == pytest.approx(twenty["summary"]["defence"]["EnergyShield"])
    game_text = "Item Class: Body Armours\nRarity: Rare\nFixture\nVile Robe\n--------\nItem Level: 80"
    assert build.call("parse_item", text=game_text)["quality"] == 0


def test_anoint_carry_is_explicit(build):
    worn = item("Solar Amulet", "Implicits: 2", "{enchant}Allocates Pure Power",
                "{enchant}Allocates Deep Trance", "Can have an additional Instilled Modifier")
    replacement = item("Solar Amulet", "Implicits: 0", "+20 to maximum Mana")
    build.call("equip_item", text=worn, slot="Amulet")
    for carry in (False, True):
        preview = build.call("item_whatif", text=replacement, slot="Amulet", carryOver=carry)
        assert ("Allocates Pure Power" in preview["item"]["raw"]) is carry
        assert "Allocates Deep Trance" not in preview["item"]["raw"]
        equipped = build.call("equip_item", text=replacement, slot="Amulet", carryOver=carry)
        assert preview["item"]["raw"] == equipped["equipped"]["raw"]
        build.call("equip_item", text=worn, slot="Amulet")


def test_illegal_swap_preserves_equipment_and_offhand_displacement_matches(build):
    group(build, "Comet 14/0")
    focus = item("Twig Focus", "Implicits: 0", "+100 to maximum Energy Shield")
    staff = item("Ashen Staff", "Implicits: 0", "100% increased Cold Damage")
    build.call("equip_item", text=item("Attuned Wand", "Implicits: 0"), slot="Weapon 1")
    build.call("equip_item", text=focus, slot="Weapon 2")
    before = build.call("items")
    for command in ("item_whatif", "equip_item"):
        with pytest.raises(BridgeError, match="cannot be equipped in Weapon 2"):
            build.call(command, text=staff, slot="Weapon 2")
    assert build.call("items") == before
    preview = build.call("item_whatif", text=staff, slot="Weapon 1")
    actual = build.call("equip_item", text=staff, slot="Weapon 1")
    assert preview["displaced"] == actual["displaced"] == {"slot": "Weapon 2", "name": "Fixture"}
    assert preview["summary"]["EnergyShield"]["after"] == actual["summary"]["defence"]["EnergyShield"]
    assert all(worn["slot"] != "Weapon 2" for worn in build.call("items")["items"])


def test_weapon_swap_reports_lost_main_skill(build):
    group(build, "Comet 14/0")
    ice = "Rarity: UNIQUE\nThe Whispering Ice\nPermafrost Staff\nImplicits: 1\nGrants Skill: Level 10 Icestorm"
    build.call("equip_item", text=ice, slot="Weapon 1")
    ice_index = next(row["index"] for row in build.call("skills")["groups"]
                     if any(skill["name"] == "Icestorm" for skill in row["activeSkills"]))
    build.call("set_main_skill", group=ice_index)
    wand = item("Attuned Wand", "Implicits: 0")
    preview = build.call("item_whatif", text=wand, slot="Weapon 1")
    assert preview["mainSkillLost"] == "Icestorm"
    assert "summary" not in preview
    actual = build.call("equip_item", text=wand, slot="Weapon 1")
    assert actual["mainSkillChanged"] == {"before": "Icestorm", "after": actual["summary"]["mainSkill"]["name"]}
    assert actual["mainSkillChanged"]["after"] != "Icestorm"


def test_sceptre_keeps_the_focus_and_swap_staff_removes_its_buff(build):
    group(build, "Comet 14/0")
    build.call("equip_item", text=item("Attuned Wand", "Implicits: 0"), slot="Weapon 1")
    focus = item("Twig Focus", "Implicits: 0", "+200 to maximum Energy Shield")
    build.call("equip_item", text=focus, slot="Weapon 2")
    sceptre = item("Rattling Sceptre", "Implicits: 0")
    preview = build.call("item_whatif", text=sceptre, slot="Weapon 1")
    actual = build.call("equip_item", text=sceptre, slot="Weapon 1")
    assert preview["summary"]["EnergyShield"]["delta"] == 0
    assert preview["summary"]["EnergyShield"]["after"] == actual["summary"]["defence"]["EnergyShield"]

    staff = item("Chiming Staff", "Implicits: 1", "Grants Skill: Level 15 Sigil of Power")
    build.call("equip_item", text=staff, slot="Weapon 1 Swap")
    build.call("config_set", values={"sigilOfPowerStages": 4})
    replacement = item("Ashen Staff", "Implicits: 0")
    before = build.build_xml()
    preview = build.call("item_whatif", text=replacement, slot="Weapon 1 Swap")
    assert build.build_xml() == before
    actual = build.call("equip_item", text=replacement, slot="Weapon 1 Swap")
    assert preview["skillsLost"] == actual["skillsLost"] == ["Sigil of Power"]
    assert preview["summary"]["CombinedDPS"]["delta"] < 0
    assert preview["summary"]["CombinedDPS"]["after"] == pytest.approx(actual["summary"]["offence"]["CombinedDPS"])
    regained = build.call("item_whatif", text=staff, slot="Weapon 1 Swap")
    actual = build.call("equip_item", text=staff, slot="Weapon 1 Swap")
    assert regained["summary"]["CombinedDPS"]["delta"] > 0
    assert regained["summary"]["CombinedDPS"]["after"] == pytest.approx(actual["summary"]["offence"]["CombinedDPS"])


def test_replacement_grant_keeps_the_same_main_skill(build):
    group(build, "Comet 14/0")
    ice = "Rarity: UNIQUE\nThe Whispering Ice\nPermafrost Staff\nImplicits: 1\nGrants Skill: Level 10 Icestorm"
    build.call("equip_item", text=ice, slot="Weapon 1")
    index = next(row["index"] for row in build.call("skills")["groups"]
                 if any(skill["name"] == "Icestorm" for skill in row["activeSkills"]))
    build.call("set_main_skill", group=index)
    replacement = ice.replace("Level 10", "Level 18") + "\n80% increased Cold Damage"
    preview = build.call("item_whatif", text=replacement, slot="Weapon 1")
    actual = build.call("equip_item", text=replacement, slot="Weapon 1")
    assert preview.get("mainSkillLost") is None
    assert actual["summary"]["mainSkill"]["name"] == "Icestorm"
    assert preview["summary"]["CombinedDPS"]["delta"] > 0
    assert preview["summary"]["CombinedDPS"]["after"] == pytest.approx(actual["summary"]["offence"]["CombinedDPS"])


def test_full_dps_is_calculated_when_requested_second(build):
    group(build, "Comet 14/0")
    xml = ET.fromstring(build.build_xml())
    xml.find("Build").set("viewMode", "ITEMS")
    xml.find(".//Skill[Gem]").set("includeInFullDPS", "true")
    build.call("load_xml", xml=ET.tostring(xml, encoding="unicode"))
    text = item("Gold Ring", "Implicits: 0", "25% increased Cold Damage")
    preview = build.call("item_whatif", text=text, slot="Ring 1", metrics=["TotalEHP", "FullDPS"])
    actual = build.call("equip_item", text=text, slot="Ring 1")["summary"]["offence"]["FullDPS"]
    assert actual > 0
    assert preview["summary"]["FullDPS"]["after"] == pytest.approx(actual)


def test_cost_warning_uses_the_payable_pool(build):
    group(build, "Comet 14/0")
    ring = item("Gold Ring", "Implicits: 0", "200% reduced maximum Mana")
    preview = build.call("item_whatif", text=ring, slot="Ring 1")
    assert preview["costWarnings"]["ManaCostWarningList"]
    build.call("equip_item", text=ring, slot="Ring 1")
    assert build.sustain(scan_config=False)["costWarnings"]["ManaCostWarningList"]

    robe = item("Vile Robe", "Implicits: 0", "+150 to maximum Energy Shield")
    xml = ET.fromstring(build.build_xml())
    config = xml.find("Config")
    ET.SubElement(config, "Input", name="customMods", string="Energy Shield protects Mana instead of Life")
    build.call("load_xml", xml=ET.tostring(xml, encoding="unicode"))
    preview = build.call("item_whatif", text=robe, slot="Body Armour")
    build.call("equip_item", text=robe, slot="Body Armour")
    assert not preview["costWarnings"]
    assert not build.sustain(scan_config=False)["costWarnings"]


def test_gems_without_levels_follow_character_level(build):
    xml = ET.fromstring(build.build_xml())
    xml.find("Build").set("level", "12")
    build.call("load_xml", xml=ET.tostring(xml, encoding="unicode"))
    index = group(build, "Spark")
    result = build.call("skills")["groups"][-1]
    level = result["gems"][0]["level"]
    available = build.call("gem_info", name="Spark", level=level, raw=True)["levelData"]
    next_level = build.call("gem_info", name="Spark", level=level + 1, raw=True)["levelData"]
    assert available["levelRequirement"] <= 12 < next_level["levelRequirement"]

    build.call("gem_apply", group=index, add=["Essence Drain", {"name": "Comet", "level": 12}])
    gems = {gem["name"]: gem["level"] for gem in build.call("skills")["groups"][-1]["gems"]}
    assert gems["Essence Drain"] < 20
    assert gems["Comet"] == 12
    group(build, "Comet")
    summary = build.call("summary")
    assert summary["mainSkill"]["level"] < 20
    warning = summary["gemRequirements"][-1]
    assert warning["requiresLevel"] > 12
    assert "cannot be used until character level" in warning["warning"]
    assert warning["missingAttributes"]["Int"] > 0


def test_triggered_comet_has_no_nonstop_casting_verdict(build):
    index = group(build, "Cast on Critical 10/0\nComet 10/0")
    skill = build.call("set_main_skill", group=index, activeSkill=2)["mainSkill"]
    assert skill["triggered"]
    result = build.sustain(scan_config=False)
    assert result["triggered"]
    assert result["verdict"] == skill["triggerWarning"]
    assert "castsPerSecond" not in result


def test_tree_optimization_repeats_the_same_plan_and_matches_apply(build):
    group(build, "Comet 14/0")
    for _ in range(4):
        option = build.call("tree_suggest", metrics=["TotalEHP"], maxCost=2, limit=1)["results"][0]
        build.call("tree_alloc", add=[str(option["node"]["id"])])
    params = {"metrics": ["TotalEHP"], "maxSteps": 2, "maxRespec": 4}
    preview = build.call("tree_optimize", **params)
    repeat = build.call("tree_optimize", **params)
    applied = build.call("tree_optimize", apply=True, **params)
    assert preview["plan"] == repeat["plan"] == applied["plan"]
    for direction in ("add", "remove"):
        ids = [node["id"] for node in preview["plan"][direction]]
        assert ids == sorted(ids)
    assert applied["applied"]
    assert applied["summary"]["TotalEHP"]["after"] == pytest.approx(build.call("summary")["defence"]["TotalEHP"])
