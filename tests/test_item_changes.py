"""A patch's announced item changes: applied while the game data export is older than the patch,
and afterwards to the old names a filter written before the patch still uses."""

import json
from pathlib import Path

from poe2agent import item_changes
from poe2agent.filter_store import FilterStore, GameItems, PlanCompiler
from poe2agent.filters import Filter

CHANGES = item_changes.ItemChanges.from_data({
    "version": "1.0",
    "class_splits": {"Shields": ["Tower Shields", "Targes"]},
    "class_suffixes": {"Tower Shields": " Tower Shield", "Targes": " Targe"},
    "new_items": {"Targes": ["Hardwood Targe", "Golden Targe"], "Wands": ["Searing Wand"]},
    "renamed": {"Sword Spear": "Bladed Spear"},
    "removed": ["Ceremonial Robe", "Vision Rune"],
    "removed_prefixes": ["[DNT]"],
    "class_like": {"Traps": "Crossbows"},
})


def test_versions_decide_whether_changes_apply():
    assert CHANGES.applies_to("0.5.5.10")
    assert not CHANGES.applies_to("1.0")
    assert not CHANGES.applies_to("1.0.0.1")
    assert not CHANGES.applies_to(None)


def test_translate_splits_classes_renames_and_removes_bases():
    assert CHANGES.translate("Class", "==", ["Foci", "Shields"]) == ["Foci", "Tower Shields", "Targes"]
    assert CHANGES.translate("Class", None, ["shields"]) == ["Tower Shields", "Targes"]
    assert CHANGES.translate("BaseType", "==", ["Sword Spear", "Ceremonial Robe", "Silk Robe"]) == ["Bladed Spear", "Silk Robe"]
    # Without ==, a removed name stays while another item still contains it.
    assert CHANGES.translate("BaseType", None, ["Vision Rune"], {"lesser vision rune"}) == ["Vision Rune"]
    assert CHANGES.translate("BaseType", None, ["Vision Rune"], set()) == []
    assert CHANGES.translate("Rarity", None, ["Rare"]) == ["Rare"]
    # A name removed by how it starts goes the same way.
    assert CHANGES.translate("BaseType", "==", ["[DNT] Ferric Flail", "Silk Robe"]) == ["Silk Robe"]
    # A new class joins every rule that names the class it is like, once.
    assert CHANGES.translate("Class", "==", ["Bows", "Crossbows", "Wands"]) == ["Bows", "Crossbows", "Traps", "Wands"]
    assert CHANGES.translate("Class", "==", ["Crossbows", "Traps"]) == ["Crossbows", "Traps"]
    assert CHANGES.translate("Class", "==", ["Bows"]) == ["Bows"]
    assert item_changes.shipped().class_like == {"Traps": "Crossbows"}


def test_bases_take_new_names_and_classes():
    bases = [{"name": "Hardwood Targe", "itemClass": "Shields"}, {"name": "Braced Tower Shield", "itemClass": "Shields"},
             {"name": "Golden Shield", "itemClass": "Shields"}, {"name": "Sword Spear", "itemClass": "Spears"},
             {"name": "Ceremonial Robe", "itemClass": "Body Armours"}, {"name": "[DNT] Rider Blade", "itemClass": "One Hand Swords"}]
    assert [(base["name"], base["itemClass"]) for base in CHANGES.bases(bases)] == [
        ("Hardwood Targe", "Targes"), ("Braced Tower Shield", "Tower Shields"), ("Bladed Spear", "Spears")]
    assert CHANGES.class_names({"Shields", "Foci"}) == {"Foci", "Tower Shields", "Targes", "Wands"}
    names = CHANGES.base_names({"Sword Spear", "Ceremonial Robe", "Silk Robe", "[DNT] Wide Greatsword"})
    assert names == {"Bladed Spear", "Silk Robe", "Hardwood Targe", "Golden Targe", "Searing Wand"}


def test_shipped_changes_hold_the_1_0_filter_information():
    changes = item_changes.shipped()
    assert changes.version == "1.0"
    assert changes.class_splits["Shields"] == ("Tower Shields", "Crest Shields", "Targes")
    assert changes.renamed["Sword Spear"] == "Bladed Spear"
    assert {"Ceremonial Robe", "Omen of Chaotic Rarity", "Arrayed Focus", "Grand Mitts"} <= changes.removed
    assert changes.gone("[DNT] Towering Axe") and not changes.gone("Titan Mitts")
    assert "Searing Wand" in changes.new_items["Wands"]
    assert len(changes.new_items["Tower Shields"]) >= 17
    # A name is never both removed and the result of a rename or a new item.
    added = set(changes.renamed.values()) | {name for items in changes.new_items.values() for name in items}
    assert not added & changes.removed


def export(folder: Path, game_version: str) -> GameItems:
    folder.mkdir(parents=True)
    bases = {
        f"Metadata/{index}": {"name": name, "item_class": item_class, "release_state": "released", "drop_level": 10,
                              "properties": {}}
        for index, (name, item_class) in enumerate([
            ("Braced Tower Shield", "Shield"), ("Hardwood Targe", "Shield"), ("Sword Spear", "Spear"),
            ("Ceremonial Robe", "Body"), ("Silk Robe", "Body")])
    }
    classes = {"Shield": {"name": "Shields"}, "Spear": {"name": "Spears"}, "Body": {"name": "Body Armours"}}
    (folder / "base_items.json").write_text(json.dumps(bases), encoding="utf-8")
    (folder / "item_classes.json").write_text(json.dumps(classes), encoding="utf-8")
    (folder / "version.json").write_text(json.dumps({"gameVersion": game_version}), encoding="utf-8")
    return GameItems(folder)


def test_game_items_show_the_patch_while_the_export_is_older(tmp_path, monkeypatch):
    monkeypatch.setattr(item_changes, "shipped", lambda: CHANGES)
    old = export(tmp_path / "old", "0.5.5.10")
    assert old.changes is CHANGES
    assert {"Bladed Spear", "Silk Robe"} <= old.any_base_names
    assert not {"Sword Spear", "Ceremonial Robe"} & old.any_base_names
    assert "Shields" not in old.class_names and "Targes" in old.class_names
    assert old.base("Hardwood Targe")["itemClass"] == "Targes"
    new = export(tmp_path / "new", "1.0.0")
    assert new.changes is None
    assert "Shields" in new.class_names and "Sword Spear" in new.any_base_names


BASE_FILTER = """\
Show # $type->armour $tier->robes
\tClass == "Body Armours"
\tBaseType == "Ceremonial Robe" "Silk Robe"
#\tBaseType == "Ceremonial Robe"
\tSetFontSize 40

Show # $type->armour $tier->gone
\tBaseType == "Ceremonial Robe"
\tSetFontSize 40

Show # $type->offhand
\tClass == "Shields" "Foci"
\tClass != "Shields"
\tSetFontSize 30

Show # $type->spears
\tBaseType "Sword Spear"
\tSetFontSize 30
"""


def test_compiler_rewrites_base_filter_names(tmp_path, monkeypatch):
    monkeypatch.setattr(item_changes, "shipped", lambda: CHANGES)
    game = export(tmp_path / "repoe", "0.5.5.10")
    folder = tmp_path / "filters"
    folder.mkdir()
    compiler = PlanCompiler(FilterStore(folder, game))
    patched = compiler._patched(Filter.parse(BASE_FILTER))
    text = patched.render()
    assert len(patched.blocks) == 3
    assert '\tBaseType == "Silk Robe"' in text
    # A comment line inside a block is kept as it was.
    assert '#\tBaseType == "Ceremonial Robe"' in text
    assert '\tClass == "Tower Shields" "Targes" "Foci"' in text
    assert '\tClass != "Tower Shields" "Targes"' in text
    assert '\tBaseType "Bladed Spear"' in text
    assert "Sword Spear" not in text
    parsed = Filter.parse(text)
    assert [line.values for line in parsed.blocks[0].lines if line.keyword == "BaseType"] == [["Silk Robe"]]


def test_compiler_still_rewrites_an_old_base_filter_once_the_export_has_the_patch(tmp_path, monkeypatch):
    # NeverSink's filter for the previous version keeps the old names after the export catches up.
    monkeypatch.setattr(item_changes, "shipped", lambda: CHANGES)
    folder = tmp_path / "repoe"
    export(folder, "1.0.1")
    bases = {f"Metadata/{index}": {"name": name, "item_class": item_class, "release_state": "released",
                                   "drop_level": 10, "properties": {}}
             for index, (name, item_class) in enumerate([
                 ("Braced Tower Shield", "Tower"), ("Hardwood Targe", "Targe"), ("Bladed Spear", "Spear"),
                 ("Ceremonial Robe", "Body"), ("Silk Robe", "Body")])}
    classes = {"Tower": {"name": "Tower Shields"}, "Targe": {"name": "Targes"}, "Spear": {"name": "Spears"},
               "Body": {"name": "Body Armours"}}
    (folder / "base_items.json").write_text(json.dumps(bases), encoding="utf-8")
    (folder / "item_classes.json").write_text(json.dumps(classes), encoding="utf-8")
    game = GameItems(folder)
    assert game.changes is None
    filters = tmp_path / "filters"
    filters.mkdir()
    text = PlanCompiler(FilterStore(filters, game))._patched(Filter.parse(BASE_FILTER)).render()
    assert '\tClass == "Tower Shields" "Targes" "Foci"' in text
    assert '\tBaseType "Bladed Spear"' in text
    # Removed bases stay out even though the export keeps the row.
    assert '\tBaseType == "Silk Robe"' in text


def test_names_the_export_still_has_are_not_rewritten(tmp_path, monkeypatch):
    monkeypatch.setattr(item_changes, "shipped", lambda: CHANGES)
    game = export(tmp_path / "repoe", "1.0.1")
    assert game.changes is None
    folder = tmp_path / "filters"
    folder.mkdir()
    text = PlanCompiler(FilterStore(folder, game))._patched(Filter.parse(BASE_FILTER)).render()
    assert '\tClass == "Shields" "Foci"' in text
    assert '\tBaseType "Sword Spear"' in text
    assert '\tBaseType == "Silk Robe"' in text
    # A new class still joins the rules of the class it is like, although the export knows both.
    assert CHANGES.for_old_filters(set(), {"Crossbows", "Traps"}).class_like == {"Traps": "Crossbows"}
    # An export older than the patch gets the patch; one without a version gets nothing.
    unversioned = export(tmp_path / "plain", "")
    assert unversioned.filter_changes is None
