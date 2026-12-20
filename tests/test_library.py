"""Item library: pure helpers always, and PoB-backed checks when PoB, LuaJIT and RePoE are installed."""

import shutil
import xml.etree.ElementTree as ET

import pytest

from poe2agent import paths
from poe2agent.bridge import BridgeError, PobBridge
from poe2agent.library import Area, AreaLadder, ItemLibrary, clean_source, level_requirement, roll_text
from poe2agent.service import Session


def test_roll_text_resolves_ranges():
    assert roll_text("+(10-19) to maximum Life", 1.0) == "+19 to maximum Life"
    assert roll_text("+(10-19) to maximum Life", 0.0) == "+10 to maximum Life"
    assert roll_text("(25-50)% increased Armour", 0.5) == "38% increased Armour"
    assert roll_text("(1.5-2.5)% of Damage Leeched", 0.5) == "2% of Damage Leeched"
    assert roll_text("(-10-10)% to Chaos Resistance", 1.0) == "10% to Chaos Resistance"
    assert roll_text("No range here", 0.3) == "No range here"


def test_level_requirement_uses_base_or_mod_share():
    assert level_requirement(10, []) == 10
    assert level_requirement(10, [82]) == 65
    assert level_requirement(70, [20]) == 70


def test_clean_source_drops_markup():
    assert clean_source("Drops from unique{Xesht} in normal{Twisted Domain}") == "Drops from Xesht in Twisted Domain"
    assert clean_source(None) is None


def test_area_ladder_campaign_then_waystones():
    ladder = AreaLadder([Area("G1_1", "Riverbank", 1, 1), Area("G2_1", "Outskirts", 2, 16), Area("G3_1", "Jungle", 3, 33)])
    assert ladder.where(10)["zone"] == "Outskirts"
    assert ladder.where(33)["act"] == 3
    assert ladder.where(70)["waystoneTier"] == 6
    assert ladder.where(82)["waystoneTier"] == 16
    assert ladder.acts() == [{"act": 1, "areaLevels": [1, 1]}, {"act": 2, "areaLevels": [16, 16]}, {"act": 3, "areaLevels": [33, 33]}]


def test_area_ladder_skips_act_world_maps(tmp_path):
    data = tmp_path / "src" / "Data"
    data.mkdir(parents=True)
    blocks = [("G1_1", "The Riverbank", 1, 1), ("G2_WorldMap", "Act 2", 2, 1), ("G2_1", "Vastiri Outskirts", 2, 16),
              ("G3_WorldMap", "Act 3", 3, 1), ("G3_1", "Sandswept Marsh", 3, 33)]
    (data / "WorldAreas.lua").write_text("local worldAreas = {}\n" + "".join(
        f'\nworldAreas["{key}"] = {{\n\tname = "{name}",\n\tact = {act},\n\tlevel = {level},\n'
        f'\tisMap = false,\n\tisHideout = false,\n}}\n' for key, name, act, level in blocks), encoding="utf-8")
    ladder = AreaLadder.from_pob(tmp_path)
    assert ladder.acts() == [{"act": 1, "areaLevels": [1, 1]}, {"act": 2, "areaLevels": [16, 16]},
                             {"act": 3, "areaLevels": [33, 33]}]


needs_pob = pytest.mark.skipif(
    shutil.which("luajit") is None
    or not (paths.pob_dir() / "src" / "Launch.lua").is_file()
    or not (paths.repoe_dir() / "mods.json").is_file(),
    reason="Path of Building PoE2, LuaJIT or RePoE data are not installed",
)


@pytest.fixture(scope="module")
def library():
    with PobBridge() as bridge:
        session = Session(bridge=bridge, persist=False)
        session.call("new_build")
        session.call("add_socket_group", text="Spark 20/0 1", makeMain=True)
        yield ItemLibrary(session)


@needs_pob
def test_real_ladder_covers_the_campaign():
    ladder = AreaLadder.from_pob()
    assert ladder.campaign_max >= 50
    assert ladder.where(1)["act"] == 1


@needs_pob
def test_unique_has_current_variant_and_availability(library):
    unique = library.unique("Astramentis", roll=1.0)
    assert unique["variant"] == "Current"
    assert unique["levelRequirement"] > 0
    assert unique["availability"]["baseDropsFrom"]["areaLevel"] >= 1
    assert "(" not in unique["text"].split("\n", 4)[-1]
    found = library.uniques("all attributes", slot="Amulet")
    assert any(result["name"] == "Astramentis" for result in found["results"])
    assert all(result["levelRequirement"] <= 20 for result in library.uniques(max_level=20, limit=500)["results"])


@needs_pob
def test_affix_tiers_report_availability(library):
    tiers = library.affix_tiers("Solar Amulet", query="maximum Life")
    family = tiers["families"][0]
    assert family["tiers"][0]["itemLevel"] >= family["tiers"][-1]["itemLevel"]
    assert all("firstDrops" in tier and "wearableAtLevel" in tier for tier in family["tiers"])


@needs_pob
def test_ranking_and_ideal_rare_leave_build_unchanged(library):
    before = library.session.call("summary")
    ranked = library.rank_uniques("Amulet", limit=5)
    assert ranked["evaluated"] > 0 and ranked["results"]
    affixes = library.rank_affixes("Amulet", base="Solar Amulet", limit=5)
    assert affixes["results"][0]["score"] >= affixes["results"][-1]["score"]
    ideal = library.ideal_rare("Amulet", base="Solar Amulet", item_level=40, char_level=40, required=["Cold Resistance"])
    kinds = [modifier["kind"] for modifier in ideal["modifiers"]]
    assert kinds.count("prefix") <= 3 and kinds.count("suffix") <= 3
    assert any("Cold Resistance" in line for modifier in ideal["modifiers"] for line in modifier["lines"])
    assert ideal["levelRequirement"] <= 40
    assert library.session.call("summary") == before


@needs_pob
def test_rank_uniques_accepts_lowercase_ring_slot(library):
    result = library.rank_uniques("ring 1", limit=3)
    assert result["slot"] == "Ring 1"
    assert result["evaluated"] > 0 and result["results"]


@needs_pob
def test_progression_respects_levels(library):
    report = library.progression("Amulet", base="Solar Amulet", stages=[20, 60])
    assert [stage["characterLevel"] for stage in report["stages"]] == [20, 60]
    assert report["stages"][0]["rare"]["levelRequirement"] <= 20
    assert all(u["levelRequirement"] <= 20 for u in report["stages"][0]["topUniques"])


@needs_pob
def test_ideal_rare_keeps_the_winning_spell_level_family(library):
    session = library.session
    before = session.build_xml()
    try:
        session.call("add_socket_group", text="Comet 18/0", makeMain=True)
        result = library.ideal_rare("Weapon 1", "Attuned Wand", metrics=["CombinedDPS"], weights={"CombinedDPS": 1})
        lines = [line for mod in result["modifiers"] for line in mod["lines"]]
        groups = [mod["group"] for mod in result["modifiers"]]
        assert "+5 to Level of all Cold Spell Skills" in lines
        assert len(set(groups)) == len(groups)
        equipped = session.call("equip_item", text=result["text"], slot="Weapon 1")
        assert result["versusEquipped"]["summary"]["CombinedDPS"]["after"] == pytest.approx(
            equipped["summary"]["offence"]["CombinedDPS"]
        )
        with pytest.raises(ValueError, match="conflicts"):
            library.ideal_rare("Weapon 1", "Attuned Wand", required=["Cold Spell Skills", "Fire Spell Skills"])
        with pytest.raises(BridgeError, match="cannot be equipped in Gloves"):
            library.rank_affixes("Gloves", "Vile Robe")
    finally:
        session.call("load_xml", xml=before)


@needs_pob
def test_progression_presets_and_defence_are_valid(library):
    from poe2agent.plan_check import _presets, preset_for_level

    session = library.session
    before = session.build_xml()
    summary = library.build_summary()
    assert summary["enemy"]["level"] > 0
    assert summary["enemy"]["boss"] == "Pinnacle"
    assert summary["enemy"]["resistancePenalty"] < 0
    assert "act1-boss" in summary["enemy"]["warning"]
    result = library.progression("Body Armour", "Vile Robe", stages=[12, 30, 65])
    presets, boundaries = _presets(session)
    for stage in result["stages"]:
        level = stage["characterLevel"]
        preset = preset_for_level(level, boundaries)
        config = presets[preset]
        assert stage["enemy"] == {
            "preset": preset, "level": config["enemyLevel"],
            "boss": config["enemyIsBoss"], "resistancePenalty": config["resistancePenalty"],
        }
        base = stage["rare"]["base"]
        assert "[DNT]" not in base
        _, data = library.gamedata.base_by_name(base)
        assert data["release_state"] == "released"
        assert data["properties"]["energy_shield"]
        assert data["properties"]["armour"] is None
        assert data["properties"]["evasion"] is None
    assert session.build_xml() == before


@needs_pob
def test_rare_ranking_checks_affix_swaps(library):
    session = library.session
    before = session.build_xml()
    try:
        root = ET.fromstring(before)
        root.find("Build").attrib.update(level="70", characterLevelAutoMode="false")
        session.call("load_xml", xml=ET.tostring(root, encoding="unicode"))
        session.call("add_socket_group", text="Lightning Arrow 15/0", makeMain=True)
        bow = "Rarity: RARE\nFixture\nWarmonger Bow\nImplicits: 0\nAdds 10 to 20 Physical Damage"
        session.call("equip_item", text=bow, slot="Weapon 1")
        weights = {"CombinedDPS": 1, "TotalEHP": 0.5}
        result = library.ideal_rare("Ring 1", "Gold Ring", weights=weights)
        assert any("replaced" in step for step in result["rounds"])
        actual = session.call("equip_item", text=result["text"], slot="Ring 1")
        predicted = result["versusEquipped"]["summary"]
        assert predicted["CombinedDPS"]["after"] == pytest.approx(actual["summary"]["offence"]["CombinedDPS"])
        assert predicted["TotalEHP"]["after"] == pytest.approx(actual["summary"]["defence"]["TotalEHP"])
        assert result["pobLevelRequirement"] == actual["equipped"]["levelRequirement"] == 40
    finally:
        session.call("load_xml", xml=before)


@needs_pob
def test_rare_ranking_carries_only_runes_wearable_at_the_stage(library):
    session = library.session
    before = session.build_xml()
    try:
        text = ("Rarity: RARE\nFixture\nVile Robe\nSockets: S S\nRune: Perfect Iron Rune\n"
                "Rune: None\nImplicits: 0")
        session.call("equip_item", text=text, slot="Body Armour")
        early = library.ideal_rare("Body Armour", "Hexer's Robe", item_level=12, char_level=12)
        assert early["carryOver"]["skippedRunes"] == ["Perfect Iron Rune"]
        assert early["levelRequirement"] <= 12
        assert "Perfect Iron Rune" not in early["text"]
        late = library.ideal_rare("Body Armour", "Hexer's Robe", item_level=12, char_level=60)
        assert late["carryOver"]["runes"] == ["Perfect Iron Rune"]
        equipped = session.call("equip_item", text=late["text"], slot="Body Armour")
        assert late["pobLevelRequirement"] == equipped["equipped"]["levelRequirement"] == 50
        assert late["levelRequirement"] == 50
    finally:
        session.call("load_xml", xml=before)


@needs_pob
@pytest.mark.parametrize("base", ["Ruby", "Time-Lost Ruby", "Ultimate Life Flask", "Golden Charm"])
def test_affix_tiers_cover_jewels_flasks_and_charms(library, base):
    tiers = library.affix_tiers(base)
    assert tiers["familyCounts"]["prefix"] > 0
    assert tiers["familyCounts"]["suffix"] > 0
    _, raw = library.gamedata.base_by_name(base)
    for family in tiers["families"]:
        mod = library.gamedata.mods[family["tiers"][0]["id"]]
        assert mod["domain"] == raw["domain"]
        assert library.gamedata.spawn_weight(mod, set(raw["tags"])) > 0
