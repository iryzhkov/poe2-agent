"""A new game version: names it removes, items it adds, and game data and base filters of different ages.

The game refuses a whole filter that names one item class or base it does not know, so with a full
game export every name our rules write must come from the game data or the base filter.
"""

import json
from pathlib import Path

import pytest

from poe2agent import loot_policy
from poe2agent.filter_store import FilterStore, GameItems, PlanCompiler, map_level_warnings, new_plan
from poe2agent.filters import FilterItem, evaluate
from poe2agent.library import Area, AreaLadder
from test_loot_real_data import real_game
from test_loot_styles import BASE, game_items

LADDER = AreaLadder([Area("G1_1", "The Riverbank (Act 1)", 1, 1), Area("G1_4", "The Grelwood (Act 1)", 1, 4),
                     Area("G2_1", "Vastiri Outskirts (Act 2)", 2, 16), Area("G3_1", "Sandswept Marsh (Act 3)", 3, 33),
                     Area("G4_1", "Kingsmarch (Act 4)", 4, 45)])
# A campaign currency hide list makes the campaign write Class != with the crafting material classes.
SETTINGS = loot_policy.merge_shared(loot_policy.default_shared_policy(),
                                    {"campaign": {"currency": {"hide": {"bases": ["Orb of Transmutation"]}}}})


def compiler_for(game, tmp_path: Path, base: str | None = None, settings: dict | None = None) -> PlanCompiler:
    folder = tmp_path / "filters"
    folder.mkdir(exist_ok=True)
    if base is not None:
        (folder / "NS Test.filter").write_text(base, encoding="utf-8")
    return PlanCompiler(FilterStore(folder, game), LADDER, shared_policy=settings or SETTINGS, unique_source=lambda: [])


def written_names(compiled) -> set[tuple[str, str]]:
    """Every item class and base type the filter writes, by keyword, in lower case."""
    return {(line.keyword, value.lower()) for block in compiled.blocks for line in block.lines
            if line.keyword in ("Class", "BaseType") for value in line.values}


def full_export_without(monkeypatch, game: GameItems, written: set[tuple[str, str]],
                        missing: set[tuple[str, str]]) -> GameItems:
    """The game data of a new game version as a full export: it has every name our rules write
    today, apart from the missing ones, which the new version removed or renamed."""
    gone = {name.lower() for _, name in missing}
    bases = json.loads((game.dir / "base_items.json").read_text())
    classes = json.loads((game.dir / "item_classes.json").read_text())
    (game.dir / "base_items.json").write_text(json.dumps(
        {key: base for key, base in bases.items() if (base.get("name") or "").lower() not in gone}))
    (game.dir / "item_classes.json").write_text(json.dumps(
        {key: info for key, info in classes.items() if (info.get("name") or "").lower() not in gone}))
    game = GameItems(game.dir)
    monkeypatch.setattr(GameItems, "complete", property(lambda self: True))
    for keyword, attribute in (("BaseType", "lower_any_base_names"), ("Class", "lower_class_names")):
        names = set(getattr(game, attribute)) | {name for kind, name in written if kind == keyword}
        monkeypatch.setattr(game, attribute, frozenset(names - {name.lower() for kind, name in missing if kind == keyword}))
    return game


@pytest.mark.parametrize("keyword, name", [
    ("BaseType", loot_policy.CHEAP_SHARDS[0]),
    ("BaseType", loot_policy.SANCTUM_KEYS[2]),
    ("BaseType", loot_policy.TRIAL_KEYS[0]),
    ("BaseType", loot_policy.CHEAP_SPLINTERS[0]),
    ("BaseType", loot_policy.LOW_ORBS[1]),
    ("BaseType", "Gold"),
    ("Class", "Bucklers"),
    ("Class", "Tablet"),
    ("Class", "Waystones"),
    ("Class", "Life Flasks"),
    ("Class", loot_policy.QUEST),
    ("Class", loot_policy.UNCUT_GEM_CLASSES[2]),
    ("Class", loot_policy.CRAFTING_MATERIAL_CLASSES[2]),
])
def test_a_name_the_new_game_data_lacks_is_never_written(stash_repoe, tmp_path, monkeypatch, keyword, name):
    game = real_game(stash_repoe, tmp_path)
    plan = new_plan("New league", "storm-caster")
    compiler = compiler_for(game, tmp_path)
    written = written_names(compiler.build(plan)[0])
    assert (keyword, name.lower()) in written, "the rules must write the name for the test to mean anything"
    compiler = compiler_for(full_export_without(monkeypatch, game, written, {(keyword, name)}), tmp_path)
    built = compiler.build(plan)
    assert (keyword, name.lower()) not in written_names(built[0])
    report = compiler.compile_built(plan, built, mapping_coverage=False)
    assert report["errors"] == []
    assert any("left out names" in warning and name in warning for warning in report["warnings"])


def test_an_exclusion_left_without_known_classes_excludes_nothing(stash_repoe, tmp_path, monkeypatch):
    game = real_game(stash_repoe, tmp_path)
    plan = new_plan("New league", "storm-caster")
    compiler = compiler_for(game, tmp_path)
    written = written_names(compiler.build(plan)[0])
    missing = {("Class", name) for name in loot_policy.CRAFTING_MATERIAL_CLASSES}
    compiler = compiler_for(full_export_without(monkeypatch, game, written, missing), tmp_path)
    built = compiler.build(plan)
    hide = next(block for block in built[0].blocks if (block.comment or "").startswith("poe2-agent rule: policy-currency-hide-bases"))
    assert hide.get("Class") is None and hide.get("BaseType").values == ["Orb of Transmutation"]
    assert compiler.compile_built(plan, built, mapping_coverage=False)["errors"] == []


def test_game_data_newer_than_the_base_filter(stash_repoe, tmp_path):
    """The game data knows a new currency that the base filter only catches with its unknown items block."""
    game = real_game(stash_repoe, tmp_path)
    bases = json.loads((game.dir / "base_items.json").read_text())
    bases["Metadata/Items/Currency/Unmaking"] = {"name": "Orb of Unmaking", "item_class": "StackableCurrency",
                                                "drop_level": 1, "release_state": "released"}
    (game.dir / "base_items.json").write_text(json.dumps(bases))
    game = GameItems(game.dir)
    compiler = compiler_for(game, tmp_path, BASE)
    for plan in ({**new_plan("New league", "storm-caster"), "base": "NS Test"}, {"name": "Plain", "base": "NS Test", "rules": []}):
        built = compiler.build(plan)
        report = compiler.compile_built(plan, built, mapping_coverage=False)
        assert report["errors"] == []
        assert "Orb of Unmaking" in report["unknownItems"]["notInBaseFilter"]
        assert report["unknownItems"]["notInGameData"] == {"Class": [], "BaseType": []}
        for area in (10, 70, 80):
            assert evaluate(built[0], FilterItem("Stackable Currency", "Orb of Unmaking", area_level=area))["shown"]


def test_base_filter_newer_than_the_game_data(tmp_path, monkeypatch):
    """NeverSink already names items of the new version that the game data does not have yet."""
    monkeypatch.setattr(GameItems, "complete", property(lambda self: True))
    newer = (BASE.replace("Show\n\tSetFontSize 32\n", "")
             + 'Show # $type->currency $tier->a\n\tBaseType == "Orb of 1.0"\n\tSetFontSize 44\n\n'
             + 'Show # $type->newleague $tier->a\n\tClass == "Abyssal Lures"\n\tSetFontSize 44\n\n'
             + "Show\n\tSetFontSize 32\n")
    compiler = compiler_for(game_items(tmp_path / "repoe", ["Divine Orb", "Chaos Orb", "Exalted Orb", "Scroll of Wisdom",
                                                            "Armourer's Scrap", "Medved's Saga", "Omen of Light",
                                                            "Breach Splinter", "Gnawed Jawbone", "Iron Rune",
                                                            "Orb of Augmentation", "Iron Ring", "Topaz Ring", "Ruby Ring"]),
                            tmp_path, newer)
    mine = {"name": "mine", "match": {"BaseType": {"op": "==", "values": ["Orb of 1.0"]}}, "style": {"SetFontSize": 45}}
    for plan in ({**new_plan("New league", "storm-caster"), "base": "NS Test", "rules": [mine]},
                 {"name": "Plain", "base": "NS Test", "rules": [mine]}):
        built = compiler.build(plan)
        report = compiler.compile_built(plan, built, mapping_coverage=False)
        assert report["errors"] == []
        assert report["unknownItems"]["notInGameData"] == {"Class": ["Abyssal Lures"], "BaseType": ["Orb of 1.0"]}
        assert any("names 2 item classes or bases the game data does not have" in warning for warning in report["warnings"])
        # The base filter knows the name, so the rule keeps it.
        rule = next(block for block in built[0].blocks if block.comment == "poe2-agent rule: mine")
        assert rule.get("BaseType").values == ["Orb of 1.0"]
        assert evaluate(built[0], FilterItem("Abyssal Lures", "Lure of the Deep", area_level=70))["shown"]


def waystones(tmp_path: Path, offset: int) -> GameItems:
    repoe = tmp_path / f"waystones-{offset}"
    repoe.mkdir()
    bases = {f"Waystone{tier}": {"name": f"Waystone (Tier {tier})", "item_class": "Map", "release_state": "released",
                                 "drop_level": 58 if tier == 1 else offset + tier} for tier in range(1, 17)}
    (repoe / "base_items.json").write_text(json.dumps(bases))
    (repoe / "item_classes.json").write_text(json.dumps({"Map": {"name": "Waystones"}}))
    return GameItems(repoe)


def test_a_moved_first_map_is_reported(tmp_path):
    assert map_level_warnings(waystones(tmp_path, loot_policy.WAYSTONE_TIER_OFFSET), LADDER) == []
    assert map_level_warnings(GameItems(tmp_path / "none"), LADDER) == []
    moved = map_level_warnings(waystones(tmp_path, loot_policy.WAYSTONE_TIER_OFFSET + 2), LADDER)
    assert len(moved) == 1 and "Waystone Tier N at Area Level 66 + N" in moved[0]
    longer = AreaLadder([*LADDER.campaign, Area("G5_1", "A New Act (Act 5)", 5, loot_policy.MAPS_AREA_LEVEL)])
    assert "the last campaign zones get the map rules" in map_level_warnings(None, longer)[0]
