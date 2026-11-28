"""Guide builds need only a small PoB gem catalogue. The guides are synthetic fixtures under
tests/fixtures/guides; no published guide ships with the package or the tests."""
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from poe2agent import guide_build, paths

FIXTURE_GUIDES = Path(__file__).parent / "fixtures" / "guides"


def _gems_lua(path: Path) -> Path:
    entries = [("Spark", "Active", None), ("Pierce I", "Support", 1), ("Pierce II", "Support", 2)]
    path.write_text("".join(
        f'["Metadata/Items/Gems/{i}"] = {{\n\t\tname = "{name}",\n\t\tgemType = "{kind}",\n'
        f'\t\tgameId = "id{i}",\n\t\tvariantId = "v{i}",\n\t\tgrantedEffectId = "e{i}",\n'
        + (f'\t\tTier = {tier},\n\t\tgemFamily = "Pierce",\n' if tier else "")
        + '\n\t},' for i, (name, kind, tier) in enumerate(entries)))
    return path


def test_render_orders_hand_picks_and_available_family_tiers(tmp_path):
    gems = _gems_lua(tmp_path / "Gems.lua")
    metadata = guide_build.load_guide("example", FIXTURE_GUIDES)["tree_metadata"]
    guide = {"build": {"className": "Sorceress"}, "tree_metadata": metadata, "support_plan": {"Spark": ["Pierce"]}, "stages": [
        {"title": f"Level {level}", "level": level, "tree": ["54447", "1"],
         "ascendancy": "Sorceress1", "weapon_sets": {"1": ["2"]},
         "gems": [{"skill": "Spark", "supports": ["Pierce I"]}]} for level in (1, 16)]}
    xml = ET.fromstring(guide_build.render(guide, gems))
    assert [[g.get("nameSpec") for g in stage.findall("Skill/Gem")]
            for stage in xml.findall("Skills/SkillSet")] == [
                ["Spark", "Pierce I"], ["Spark", "Pierce I", "Pierce II"]]
    spec = xml.find("Tree/Spec")
    assert spec.get("ascendancyInternalId") == "Sorceress1"
    assert spec.find("WeaponSet1").get("nodes") == "2"


def test_tree_identity_comes_from_guide(tmp_path):
    gems = tmp_path / "Gems.lua"
    gems.write_text("")
    guide = {
        "build": {"className": "Ranger"}, "support_plan": {},
        "tree_metadata": {
            "treeVersion": "future", "className": "Ranger", "classId": "1",
            "classInternalId": "ranger", "startNode": "123",
            "ascendancies": {"Ranger3": {"id": "2", "name": "Pathfinder"}}},
        "stages": [{"title": "Start", "tree": ["456"], "ascendancy": "Pathfinder"},
                   {"title": "Before ascendancy", "tree": ["123"]}],
    }
    specs = ET.fromstring(guide_build.render(guide, gems)).findall("Tree/Spec")
    assert specs[0].attrib == {
        "title": "Start", "treeVersion": "future", "classId": "1", "classInternalId": "ranger",
        "ascendClassId": "2", "secondaryAscendClassId": "nil", "masteryEffects": "",
        "nodes": "123,456", "ascendancyInternalId": "Ranger3"}
    assert specs[1].get("ascendClassId") == "0"
    assert specs[1].get("nodes") == "123"
    guide["stages"][0]["ascendancy"] = "Unknown"
    with pytest.raises(ValueError, match="Unknown ascendancy"):
        guide_build.render(guide, gems)
    guide["build"]["className"] = "Unknown"
    with pytest.raises(ValueError, match="Unknown guide class"):
        guide_build.render(guide, gems)


def test_no_guides_ship_with_the_package():
    import poe2agent

    assert not list((Path(poe2agent.__file__).parent / "data").glob("guides/*.json"))


def test_guides_folder_defaults_under_data_dir_and_follows_settings(tmp_path, monkeypatch):
    monkeypatch.delenv("POE2AGENT_GUIDES_DIR", raising=False)
    assert paths.guides_dir() == paths.home() / "guides"
    monkeypatch.setenv("POE2AGENT_GUIDES_DIR", str(tmp_path / "mine"))
    assert paths.guides_dir() == tmp_path / "mine"


def test_empty_guides_folder_explains_what_to_do(tmp_path, monkeypatch):
    monkeypatch.setenv("POE2AGENT_GUIDES_DIR", str(tmp_path / "missing"))
    result = guide_build.catalogue()
    assert result["guides"] == [] and result["folder"] == str(tmp_path / "missing")
    assert "No guides found" in result["message"] and "paths.guides_dir" in result["message"]
    with pytest.raises(ValueError, match="No guides found"):
        guide_build.load_guide("example")


def test_catalogue_build_and_cli(tmp_path, monkeypatch):
    from poe2agent.cli import build_parser

    folder = tmp_path / "guides"
    shutil.copytree(FIXTURE_GUIDES, folder)
    monkeypatch.setenv("POE2AGENT_GUIDES_DIR", str(folder))
    result = guide_build.catalogue()
    assert result["guides"] == [{"id": "example", "name": "Example Spark Sorceress"},
                                {"id": "second", "name": "Second Example"}]
    assert "message" not in result
    with pytest.raises(ValueError, match="known guides: example, second"):
        guide_build.load_guide("missing")

    pob = tmp_path / "pob"
    (pob / "src" / "Data").mkdir(parents=True)
    _gems_lua(pob / "src" / "Data" / "Gems.lua")
    monkeypatch.setenv("POE2AGENT_POB", str(pob))
    built = guide_build.build("example")
    assert built == folder / "example.xml"
    xml = ET.fromstring(built.read_text(encoding="utf-8"))
    assert [spec.get("title") for spec in xml.findall("Tree/Spec")] == ["Level 1", "Level 16"]
    assert xml.findall("Tree/Spec")[1].get("ascendancyInternalId") == "Sorceress1"

    args = build_parser().parse_args(["guide", "build", "example", "--export", "--plan-name", "Example"])
    assert args.export and args.plan_name == "Example"
