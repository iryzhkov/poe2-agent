"""Item filter parsing, evaluation, the filter store and staged plans.

Everything here runs on scratch copies: the store's folder is a temporary directory, never the
game's filter folder, and game data comes from a small fixture.
"""

import json
import threading
from pathlib import Path

import pytest

from poe2agent import paths
from poe2agent.filter_store import (
    FilterStore,
    GameItems,
    Milestones,
    PlanCompiler,
    PlanStore,
    apply_operations,
    campaign_rush_plan,
    check_plan,
    edit_plan,
    make_item,
)
from poe2agent.filters import Filter, FilterError, FilterItem, evaluate, validate
from poe2agent.library import Area, AreaLadder

SAMPLE = """\
#===== header =====
# VERSION:  1.2.3

# gold section
Show # gold
\tBaseType == "Gold"
\tSetFontSize 40

Show # tag only
\tClass "Wands"
\tSetBorderColor 255 0 0
\tContinue

Hide # junk normal
\tRarity Normal
\tAreaLevel >= 10
\tClass "Wands" "Foci"

Show # good mods
\tHasExplicitMod >=1 "of the Wizard"  # comment with "quotes"
\tRarity >= Magic
\tSetFontSize 45

Show # unknown condition
\tFancyNewCondition True

Show
\tRarity Rare
\tSetFontSize 38
"""

CLIPBOARD = """\
Item Class: Wands
Rarity: Rare
Gale Spire
Acrid Wand
--------
Requires: Level 20
--------
Item Level: 24
--------
Adds 3 to 7 Lightning Damage to Spells
+21 to maximum Mana
"""


@pytest.fixture
def game(tmp_path: Path) -> GameItems:
    repoe = tmp_path / "repoe"
    repoe.mkdir()
    classes = {
        "Wand": {"name": "Wands"},
        "Focus": {"name": "Foci"},
        "StackableCurrency": {"name": "Stackable Currency"},
        "UncutSkillGemStackable": {"name": "Uncut Skill Gems"},
        "Ring": {"name": "Rings"},
        "Body Armour": {"name": "Body Armours"},
        "Helmet": {"name": "Helmets"},
    }
    bases = {}
    for key, name, item_class, level in (
        ("w1", "Withered Wand", "Wand", 1),
        ("w2", "Bone Wand", "Wand", 5),
        ("w3", "Acrid Wand", "Wand", 20),
        ("f1", "Twig Focus", "Focus", 1),
        ("g", "Gold", "StackableCurrency", 1),
        ("t", "Orb of Transmutation", "StackableCurrency", 1),
        ("a", "Orb of Augmentation", "StackableCurrency", 1),
        ("d", "Divine Orb", "StackableCurrency", 35),
        ("u", "Uncut Skill Gem", "UncutSkillGemStackable", 1),
        ("r", "Iron Ring", "Ring", 1),
        ("ba", "Rusted Cuirass", "Body Armour", 1),
        ("he", "Twig Circlet", "Helmet", 1),
    ):
        bases[key] = {
            "name": name,
            "item_class": item_class,
            "drop_level": level,
            "release_state": "released",
            "inventory_width": 1,
            "inventory_height": 3 if item_class == "Wand" else 1,
        }
    bases["ba"]["properties"] = {"armour": {"min": 45, "max": 45}}
    bases["he"]["properties"] = {"energy_shield": {"min": 19, "max": 19}}
    (repoe / "base_items.json").write_text(json.dumps(bases))
    (repoe / "item_classes.json").write_text(json.dumps(classes))
    return GameItems(repoe)


@pytest.fixture
def store(game: GameItems) -> FilterStore:
    folder = paths.filter_dir()
    assert folder.is_relative_to(paths.home()), "tests must not touch the game's filter folder"
    folder.mkdir(parents=True, exist_ok=True)
    for path in folder.glob("*.filter"):
        path.unlink()
    online = folder / "OnlineFilters"
    online.mkdir(exist_ok=True)
    (online / "AbCd1234").write_text("#Online Item Filter\n#name:rush\n#version:0.1\n#realm:poe2\n" + SAMPLE)
    return FilterStore(folder, game)


@pytest.fixture
def ladder() -> AreaLadder:
    return AreaLadder(
        [
            Area("G1_1", "The Riverbank (Act 1)", 1, 1),
            Area("G1_4", "The Grelwood (Act 1)", 1, 4),
            Area("G2_1", "Vastiri Outskirts (Act 2)", 2, 16),
            Area("G2_4", "Traitor's Passage (Act 2)", 2, 19),
            Area("G3_1", "Sandswept Marsh (Act 3)", 3, 33),
        ]
    )


def wand(rarity: str, area_level: int = 12) -> FilterItem:
    return FilterItem("Wands", "Bone Wand", rarity=rarity, item_level=area_level)


# Parsing and rendering ----------------------------------------------------------------


def test_round_trip_is_lossless():
    assert Filter.parse(SAMPLE).render() == SAMPLE


def test_parse_structure():
    parsed = Filter.parse(SAMPLE)
    assert [block.visibility for block in parsed.blocks] == ["Show", "Show", "Hide", "Show", "Show", "Show"]
    assert parsed.blocks[1].continues
    mod = parsed.blocks[3].get("HasExplicitMod")
    assert (mod.op, mod.values, mod.comment) == (">=", ["1", "of the Wizard"], 'comment with "quotes"')
    assert parsed.header_info()["version"] == "1.2.3"


def test_edited_block_is_rendered_and_others_untouched():
    parsed = Filter.parse(SAMPLE)
    parsed.blocks[0].set("SetFontSize", [45])
    parsed.blocks[3].set("PlayEffect", ["Red"])
    text = parsed.render()
    assert '\tBaseType == "Gold"\n\tSetFontSize 45' in text
    assert '\tHasExplicitMod >=1 "of the Wizard" # comment with "quotes"' in text
    assert text.index("PlayEffect Red") > text.index("SetFontSize 45\n\tPlayEffect") - 1
    assert "Hide # junk normal\n\tRarity Normal\n\tAreaLevel >= 10" in text


# Evaluation ------------------------------------------------------------------------


def test_first_match_and_continue():
    parsed = Filter.parse(SAMPLE)
    normal = evaluate(parsed, wand("Normal"))
    assert normal["shown"] is False and normal["comment"] == "junk normal"
    assert normal["continuedThrough"] == [1]
    rare = evaluate(parsed, wand("Rare"))
    assert rare["shown"] and rare["style"]["SetBorderColor"] == "255 0 0" and rare["style"]["SetFontSize"] == "38"
    low = evaluate(parsed, wand("Normal", area_level=5))
    assert low["shown"], "AreaLevel >= 10 must not hide drops from lower zones"


def test_exact_and_substring_matching():
    parsed = Filter.parse(SAMPLE)
    assert evaluate(parsed, FilterItem("Stackable Currency", "Gold"))["comment"] == "gold"
    assert evaluate(parsed, FilterItem("Stackable Currency", "Gold Key"))["comment"] != "gold"


def test_explicit_mod_count_and_rarity_operator():
    parsed = Filter.parse(SAMPLE)
    item = FilterItem("Rings", "Iron Ring", rarity="Magic", explicit_mods=["+10 to Intelligence of the Wizard"])
    assert evaluate(parsed, item)["comment"] == "good mods"
    item.rarity = "Normal"
    assert evaluate(parsed, item)["comment"] != "good mods"


def test_unknown_condition_does_not_match_and_is_reported():
    parsed = Filter.parse(SAMPLE)
    result = evaluate(parsed, FilterItem("Rings", "Iron Ring"))
    assert result["comment"] == "no block matched; the game shows unmatched items" and result["shown"]
    assert result["uncertain"][0]["conditions"] == ["FancyNewCondition True"]


def test_tiered_unidentified_item_from_clipboard_text():
    item = FilterItem.from_text("Item Class: Helmets\nRarity: Rare\nTwig Circlet\n--------\nItem Level: 70\n--------\nUnidentified (Tier 4)\n")
    assert not item.identified and item.unidentified_tier == 4 and item.explicit_mods == []
    rules = Filter.parse("Show\n\tUnidentifiedItemTier >= 4\n\nHide\n")
    assert evaluate(rules, item)["block"] == 0


def test_item_from_clipboard_text():
    item = FilterItem.from_text(CLIPBOARD, area_level=24)
    assert (item.item_class, item.base_type, item.rarity, item.item_level) == ("Wands", "Acrid Wand", "Rare", 24)
    assert item.identified and "+21 to maximum Mana" in item.explicit_mods


def test_validate_reports_bad_values(game):
    bad = Filter.parse('Show\n\tRarity Epic\n\tSetFontSize 99\n\tSetTextColor 300 0 0\n\tBaseType == "Nope"\n\tBogus 1\n')
    messages = [problem["message"] for problem in validate(bad, game.base_names, game.class_names)]
    assert any("Unknown rarity" in m for m in messages)
    assert any("SetFontSize" in m for m in messages)
    assert any("SetTextColor" in m for m in messages)
    assert any("'Nope'" in m for m in messages)
    assert any("Unknown keyword 'Bogus'" in m for m in messages)


# Edit operations ----------------------------------------------------------------------


def test_operations_use_numbers_from_before_the_edit():
    parsed = Filter.parse(SAMPLE)
    apply_operations(
        parsed,
        [
            {"op": "delete", "block": 0},
            {"op": "set_visibility", "block": 2, "visibility": "show"},
            {"op": "insert", "at": "top", "text": 'Show # divines\n\tBaseType == "Divine Orb"'},
            {"op": "move", "block": 5, "after": 3},
        ],
    )
    comments = [block.comment for block in parsed.blocks]
    assert comments == ["divines", "tag only", "junk normal", "good mods", None, "unknown condition"]
    assert parsed.blocks[2].visibility == "Show"
    text = parsed.render()
    assert text.startswith("#===== header ====="), "inserting at the top keeps the header comments first"
    assert Filter.parse(text).render() == text


def test_edits_that_would_not_read_back_are_refused(store):
    store.create("Quotes")
    before = (store.dir / "Quotes.filter").read_text()
    with pytest.raises(FilterError):
        store.edit("Quotes", [{"op": "set", "block": 0, "keyword": "Class", "values": ['Wands"']}])
    with pytest.raises(FilterError):
        store.edit("Quotes", [{"op": "set", "block": 0, "keyword": "SetFontSzie", "values": [40]}])
    assert (store.dir / "Quotes.filter").read_text() == before


def test_plans_with_unknown_keywords_are_refused(store, ladder):
    with pytest.raises(FilterError):
        check_plan({"name": "Typo", "rules": [{"name": "typo", "match": {"Claas": ["Wands"]}}]})
    with pytest.raises(FilterError):
        check_plan({"name": "Typo", "rules": [{"name": "typo", "style": {"SetFontSzie": 40}}]})
    compiler = PlanCompiler(store, ladder)
    with pytest.raises(FilterError):
        compiler.compile({"name": "Quote", "rules": [{"name": "q", "match": {"BaseType": ['Gold"']}}]})
    assert not (store.dir / "Typo.filter").exists() and not (store.dir / "Quote.filter").exists()


def test_select_and_bad_operations():
    parsed = Filter.parse(SAMPLE)
    apply_operations(parsed, [{"op": "set", "select": {"query": "Wands"}, "keyword": "SetFontSize", "values": [30]}])
    assert [block.get("SetFontSize").values for block in parsed.blocks[1:3]] == [["30"], ["30"]]
    with pytest.raises(FilterError):
        apply_operations(parsed, [{"op": "delete", "block": 99}])
    with pytest.raises(FilterError):
        apply_operations(parsed, [{"op": "delete", "block": 0}, {"op": "comment", "block": 0, "text": "x"}])
    with pytest.raises(FilterError):
        apply_operations(parsed, [{"op": "explode"}])


# Store -----------------------------------------------------------------------------


def test_fork_online_then_edit_and_undo(store):
    listing = store.list()
    assert listing["online"][0]["name"] == "rush" and listing["local"] == []
    with pytest.raises(FilterError):
        store.edit("online:rush", [{"op": "delete", "block": 0}])
    store.fork("online:rush", "My Rush")
    text = (store.dir / "My Rush.filter").read_text()
    assert text.startswith("# Forked by poe2-agent from online filter rush")
    assert "#name:rush" not in text and "#Online Item Filter" not in text
    assert store.list()["local"][0]["forkedFrom"] == "online filter rush"

    preview = store.edit("My Rush", [{"op": "set_visibility", "block": 0, "visibility": "Hide"}], dry_run=True)
    assert "written" not in preview and (store.dir / "My Rush.filter").read_text() == text
    store.edit("My Rush", [{"op": "set_visibility", "block": 0, "visibility": "Hide"}])
    assert store.simulate("My Rush", ["Gold"])[0]["shown"] is False
    assert store.diff("My Rush")["changedLines"] == 2
    with pytest.raises(FilterError):
        store.edit("My Rush", [{"op": "set", "block": 0, "keyword": "SetFontSize", "values": [99]}])
    assert store.history("My Rush")[0]["reason"].startswith("before: edit")
    store.undo("My Rush")
    assert (store.dir / "My Rush.filter").read_text() == text


def test_create_delete_and_names(store):
    store.create("Starter")
    assert store.simulate("Starter", [{"baseType": "Orb of Transmutation"}])[0]["comment"] == "currency"
    with pytest.raises(FilterError):
        store.create("Starter")
    store.delete("Starter")
    assert not (store.dir / "Starter.filter").exists()
    store.undo("Starter")
    assert (store.dir / "Starter.filter").exists()
    for bad in ("../escape", "a/b", "", ".hidden"):
        with pytest.raises(FilterError):
            store.create(bad)


def test_make_item_fills_class_and_base(game):
    item = make_item({"itemClass": "Wands", "rarity": "Rare"}, area_level=6, game=game)
    assert item.base_type == "Bone Wand" and item.item_level == 6 and item.height == 3
    assert make_item("Divine Orb", 40, game).item_class == "Stackable Currency"
    # A class and a base, or copied item text, still take the base's defences (BaseArmour etc.).
    named = make_item({"itemClass": "Body Armours", "rarity": "Rare", "baseType": "Rusted Cuirass"}, 7, game)
    assert named.base_armour == 45 and named.base_energy_shield == 0
    copied = make_item("Item Class: Helmets\nRarity: Rare\nDoom Crown\nTwig Circlet\n--------\nEnergy Shield: 19\n--------\nItem Level: 7", 7, game)
    assert copied.base_energy_shield == 19 and copied.base_armour == 0
    with pytest.raises(FilterError):
        make_item("Not A Base", 1, game)


def test_copied_items_expose_modifier_names(game):
    # A magic name holds the base and the affix names, which HasExplicitMod matches.
    magic = make_item("Item Class: Wands\nRarity: Magic\nVolatile Bone Wand of Static\n--------\nItem Level: 20\n--------\n"
                      "+2 to Level of all Lightning Spell Skills", 20, game)
    assert magic.base_type == "Bone Wand"
    assert {"Volatile", "of Static"} <= set(magic.explicit_mods)
    rules = Filter.parse('Show\n\tBaseType == "Bone Wand"\n\tHasExplicitMod "of Static"\n\nHide\n')
    assert evaluate(rules, magic)["block"] == 0
    # An advanced copy names each modifier, also on rares.
    rare = FilterItem.from_text("Item Class: Wands\nRarity: Rare\nBlight Song\nBone Wand\n--------\nItem Level: 20\n--------\n"
                                '{ Suffix Modifier "of Static" (Tier: 5) — Caster, Gem }\n'
                                "+2 to Level of all Lightning Spell Skills")
    assert "of Static" in rare.explicit_mods


# Plans -------------------------------------------------------------------------------


def test_milestones(ladder):
    milestones = Milestones(ladder, {"rush_end": "act:3", "loop": "loop"})
    assert milestones.level("act:2") == 16
    assert milestones.level("maps") == 65
    assert milestones.level("waystone:3") == 67
    assert milestones.level("waystone:40") == 80
    assert milestones.level("level:12") == 12
    assert milestones.level("G2_4") == 19
    assert milestones.level("sandswept") == 33
    assert milestones.level("rush_end") == 33
    assert milestones.level(7) == 7 and milestones.level(None) is None
    for bad in ("act:9", "nowhere", "loop"):
        with pytest.raises(FilterError):
            milestones.level(bad)
    assert "first zone at or above it" in milestones.where(17)


def test_a_compile_lets_others_write_and_starts_again_when_its_plan_changed(store, ladder, monkeypatch):
    plans = PlanStore()
    rule = {"name": "first", "action": "hide", "match": {"Class": ["Claws"]}}
    plans.save({"name": "Shared", "base": None, "rules": [rule]})
    compiler, compile_built, waited = PlanCompiler(store, ladder), PlanCompiler.compile_built, []

    def slow(self, plan, built, **options):
        if len(waited) < 1:
            # Another process edits the plan while this one compiles; it must not have to wait.
            other = threading.Thread(target=lambda: plans.edit("Shared", [{"op": "update_rule", "name": "first", "fields": {"match": {"Class": ["Bows"]}}}], PlanCompiler(store, ladder)))
            other.start()
            other.join(20)
            waited.append(other.is_alive())
        return compile_built(self, plan, built, **options)

    monkeypatch.setattr(PlanCompiler, "compile_built", slow)
    report = plans.compile("Shared", compiler)
    assert waited == [False] and report["written"] and "Shared" in report["inGame"]
    written = store.load("Shared")
    assert not evaluate(written, FilterItem("Bows", "Bow"))["shown"] and evaluate(written, FilterItem("Claws", "Claw"))["shown"]
    assert "written" not in plans.compile("Shared", compiler, write=False)


def test_campaign_rush_compile_and_timeline(store, ladder):
    store.fork("online:rush", "Base")
    plan = campaign_rush_plan("Rush", base="Base", classes=["Wands"], gear_windows=[["act:2", "G2_4"]], rush_until="act:3")
    PlanStore().save(plan)
    compiler = PlanCompiler(store, ladder)
    report = compiler.compile(plan)
    # The base filter has a condition this version does not know, so the preview cannot be sure.
    assert report["errors"] == [] and len(report["warnings"]) == 1 and "FancyNewCondition" in report["warnings"][0]
    window = next(rule for rule in report["rules"] if rule["name"] == "gear-window-1")
    assert window["areaLevels"] == [16, 18] and window["from"].startswith("Vastiri Outskirts")
    text = (store.dir / "Rush.filter").read_text()
    assert text.startswith("# Generated by poe2-agent from the filter plan 'Rush'")
    assert "Hide # poe2-agent rule: rush-hide\n\tAreaLevel <= 32" in text
    assert text.index("rule: gear-window-1") < text.index("rule: rush-hide") < text.index("===== base filter =====")

    compiled = Filter.parse(text)
    assert not evaluate(compiled, wand("Rare", 10))["shown"], "gear is hidden before the window"
    assert evaluate(compiled, wand("Rare", 17))["shown"], "gear shows during the window"
    assert not evaluate(compiled, wand("Magic", 20))["shown"], "gear is hidden again after the window"
    assert evaluate(compiled, FilterItem("Stackable Currency", "Orb of Augmentation", item_level=10))["shown"]
    after = evaluate(compiled, wand("Rare", 40))
    assert after["shown"] and after["comment"] is None, "after the rush the base filter decides"

    timeline = compiler.timeline(plan)
    levels = [stage["areaLevel"] for stage in timeline["stages"]]
    assert levels == [1, 16, 19, 33]
    assert "now shown: Rare Wands" in timeline["stages"][1]["changes"]
    assert "now hidden: Rare Wands" in timeline["stages"][2]["changes"]
    assert store.list()["local"][1]["compiledFromPlan"] == "Rush"


def test_hide_rule_above_currency_is_warned(store, ladder):
    plan = {"name": "Strict", "rules": [{"name": "hide-all", "action": "hide", "to": 10, "match": {}}]}
    report = PlanCompiler(store, ladder).compile(plan, write=False)
    assert any("Gold" in warning for warning in report["warnings"])
    assert not (store.dir / "Strict.filter").exists()


def test_hide_warning_names_only_the_rule_that_hides_by_accident(store, ladder):
    # Gold is hidden on purpose by a rule that names it; a later rule for wands must not be
    # blamed for that, because the probe never reaches it.
    plan = {"name": "Gold", "rules": [
        {"name": "hide-gold", "action": "hide", "match": {"BaseType": ["Gold"]}},
        {"name": "hide-wands", "action": "hide", "match": {"Class": ["Wands"]}},
    ]}
    report = PlanCompiler(store, ladder).compile(plan, write=False)
    assert not [warning for warning in report["warnings"] if "hides" in warning]


def test_plan_rules_leave_out_names_the_game_does_not_know(store, ladder, monkeypatch):
    # The game refuses a whole filter over one unknown exact BaseType or Class, so with a full
    # game export the compiler leaves such names out and says so.
    monkeypatch.setattr(GameItems, "complete", property(lambda self: True))
    plan = {"name": "Names", "rules": [
        {"name": "mixed", "match": {"BaseType": {"op": "==", "values": ["Withered Wand", "Lesser Exalted Orb"]}}},
        {"name": "unknown-only", "match": {"Class": {"op": "==", "values": ["Sanctum Relics"]}}},
    ]}
    compiler = PlanCompiler(store, ladder)
    built = compiler.build(plan)
    rules = {block.comment: block for block in built[0].blocks if (block.comment or "").startswith("poe2-agent rule:")}
    assert rules["poe2-agent rule: mixed"].get("BaseType").values == ["Withered Wand"]
    assert store.game.any_base_names >= store.game.base_names
    assert "poe2-agent rule: unknown-only" not in rules, "an emptied list would match everything"
    report = compiler.compile_built(plan, built)
    for rule, name in (("mixed", "Lesser Exalted Orb"), ("unknown-only", "Sanctum Relics")):
        assert any(repr(rule) in warning and name in warning for warning in report["warnings"])


def test_minimal_rule_without_style_is_quiet(store, ladder):
    plan = {"name": "Quiet", "rules": [{"name": "quiet-rares", "action": "minimal", "match": {"Rarity": "Rare"}}]}
    built = PlanCompiler(store, ladder).build(plan)
    block = next(block for block in built[0].blocks if block.comment == "poe2-agent rule: quiet-rares")
    assert block.visibility == "Show"
    assert block.get("SetFontSize").values == ["26"] and block.get("DisableDropSound") is not None


def test_plan_checks_and_edits(ladder, store):
    plan = campaign_rush_plan("Edit Me", classes=["Wands"])
    edit_plan(
        plan,
        [
            {"op": "add_rule", "before": "rush-hide", "rule": {"name": "rings", "match": {"Class": ["Rings"]}, "style": "highlight"}},
            {"op": "update_rule", "name": "gold", "fields": {"style": "quiet"}},
            {"op": "remove_rule", "name": "quest-items"},
            {"op": "set_milestone", "name": "rush_end", "value": "act:3"},
        ],
    )
    names = [rule["name"] for rule in plan["rules"]]
    assert names.index("rings") == names.index("rush-hide") - 1 and "quest-items" not in names
    with pytest.raises(FilterError):
        edit_plan(plan, [{"op": "add_rule", "rule": {"name": "gold"}}])
    with pytest.raises(FilterError):
        check_plan({"name": "Loop", "base": "Loop", "rules": []})
    with pytest.raises(FilterError):
        check_plan({"name": "X", "rules": [{"name": "a", "match": {"AreaLevel": ">= 3"}}]})
    with pytest.raises(FilterError):
        PlanCompiler(store, ladder).ranges({"name": "X", "rules": [{"name": "a", "from": 20, "to": 10}]})


def test_deleting_a_plan_keeps_a_backup(tmp_path):
    plans = PlanStore(tmp_path / "plans")
    plans.save(campaign_rush_plan("Gone", classes=["Wands"]))
    saved = plans._path("Gone").read_text(encoding="utf-8")
    result = plans.delete("Gone")
    assert not plans._path("Gone").exists()
    assert [plan["name"] for plan in plans.all()] == [], "the backup is not listed as a plan"
    backup = Path(result["backup"])
    assert backup.parent == tmp_path / "plans" / ".deleted" and backup.read_text(encoding="utf-8") == saved
    # A second deletion in the same instant gets its own backup.
    plans.save(campaign_rush_plan("Gone", classes=["Bows"]))
    second = Path(plans.delete("Gone")["backup"])
    assert second != backup and backup.read_text(encoding="utf-8") == saved and second.exists()
    with pytest.raises(FilterError, match="No plan named") as missing:
        plans.delete("Gone")
    assert str(tmp_path) not in str(missing.value)


def fake_prices(league):
    items = {
        "Divine Orb": {"name": "Divine Orb", "category": "Currency", "divine": 1.0, "exalted": 500.0},
        "Orb of Augmentation": {"name": "Orb of Augmentation", "category": "Currency", "divine": 0.001, "exalted": 0.5},
        "Orb of Transmutation": {"name": "Orb of Transmutation", "category": "Currency", "divine": 0.02, "exalted": 10.0},
        "Omen of Nothing": {"name": "Omen of Nothing", "category": "Ritual", "divine": 0.5, "exalted": 250.0},
    }
    return {"league": league or "Test League", "fetched": "2026-11-25T00:00:00Z", "items": items}


def test_price_rules_are_left_out(store, ladder):
    plan = {
        "name": "Priced",
        "rules": [
            {"name": "valuable", "price": {"min": 5, "unit": "exalted"}, "style": "highlight"},
            {"name": "hide-currency", "action": "hide", "match": {"Class": ["Stackable Currency"]}},
        ],
    }
    # Filters no longer use prices: an old price rule still loads, but compiling leaves it out.
    check_plan(plan)
    report = PlanCompiler(store, ladder).compile(plan)
    assert "prices" not in report
    assert any("valuable" in warning for warning in report["warnings"])
    compiled = Filter.parse((store.dir / "Priced.filter").read_text())
    assert not evaluate(compiled, FilterItem("Stackable Currency", "Divine Orb"))["shown"]


def _real_online_filters() -> list[Path]:
    folder = (
        Path.home() / ".local/share/Steam/steamapps/compatdata/2694490/pfx/drive_c/users/steamuser/Documents"
        / "My Games/Path of Exile 2/OnlineFilters"
    )
    return sorted(path for path in folder.glob("*") if path.is_file()) if folder.is_dir() else []


@pytest.mark.skipif(not _real_online_filters(), reason="no subscribed online filters on this machine")
def test_real_filters_round_trip_and_evaluate():
    for path in _real_online_filters():  # read only
        text = path.read_text(encoding="utf-8", errors="replace")
        parsed = Filter.parse(text)
        assert parsed.render() == text
        assert len(parsed.blocks) > 50
        evaluate(parsed, FilterItem("Wands", "Bone Wand", rarity="Rare", item_level=10))
