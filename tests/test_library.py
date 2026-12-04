"""Item library: pure helpers always, and PoB-backed checks when PoB, LuaJIT and RePoE are installed."""

import shutil

import pytest

from poe2agent import paths
from poe2agent.bridge import PobBridge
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
