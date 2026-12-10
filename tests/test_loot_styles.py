"""The colour language and levels: loot_types.yaml, NeverSink tier restyling, signals_from and hide_below."""

import json
import urllib.request
from importlib.resources import files
from pathlib import Path

import pytest
import yaml

from poe2agent import economy, economy_snapshots, loot_policy, loot_policy_styles as styles
from poe2agent.filter_store import FilterStore, GameItems, Milestones, PlanCompiler, PlanStore, new_plan
from poe2agent.filters import ACTIONS, Filter, FilterError, FilterItem, evaluate
from poe2agent.loot_policy_search import compare_policy
from test_filters import ladder  # noqa: F401
from test_loot_policy import _sample

T1 = loot_policy.WAYSTONE_TIER_OFFSET + 1
T15 = loot_policy.WAYSTONE_TIER_OFFSET + 15
T11 = loot_policy.WAYSTONE_TIER_OFFSET + 11
CLASSES = {"Medved's Saga": "Omen", "Omen of Light": "Omen", "Iron Rune": "SoulCore",
           "Iron Ring": "Ring", "Topaz Ring": "Ring", "Ruby Ring": "Ring"}
NAMES = ["Divine Orb", "Chaos Orb", "Exalted Orb", "Scroll of Wisdom", "Armourer's Scrap", "Medved's Saga",
         "Omen of Light", "Breach Splinter", "Gnawed Jawbone", "Iron Rune", "Orb of Augmentation"]
RINGS = ["Iron Ring", "Topaz Ring", "Ruby Ring"]
CLASS_NAMES = {"StackableCurrency": "Stackable Currency", "Omen": "Omen", "SoulCore": "Augment", "Ring": "Rings"}
# A small base filter tagged the way NeverSink tags its tiers. Tests never use the real NeverSink file.
BASE = """\
Show # $type->currency $tier->s
\tBaseType == "Divine Orb"
\tSetFontSize 45
\tPlayAlertSound 6 300
\tPlayEffect Red
\tMinimapIcon 0 Red Star

Show # $type->currency $tier->b
\tBaseType == "Chaos Orb" "Gnawed Jawbone"
\tSetFontSize 40
\tPlayAlertSound 2 300
\tPlayEffect Yellow
\tMinimapIcon 1 Yellow Circle

Show # $type->currency $tier->c
\tBaseType == "Armourer's Scrap"
\tSetFontSize 38

Show # $type->currency $tier->e
\tBaseType == "Exalted Orb" "Scroll of Wisdom"
\tSetFontSize 35

Show # $type->currency->omen $tier->a
\tBaseType == "Medved's Saga" "Omen of Light"
\tSetFontSize 44

Show # $type->currency->splinter $tier->t5
\tBaseType == "Breach Splinter"
\tSetFontSize 35

Hide # $type->sockets->general $tier->supplylow
\tBaseType == "Iron Rune"
\tSetFontSize 30

Show # $type->currency $tier->restex !utility_unknownitem
\tBaseType "Orb"
\tSetFontSize 30

Show # $type->currency $tier->zz
\tBaseType == "Orb of Augmentation"

Show # $type->newthing $tier->a
\tBaseType == "Orb of Augmentation"

Show # $type->uniques $tier->hideable
\tRarity Unique
\tBaseType == "Iron Ring"

Show # $type->uniques $tier->t3
\tRarity Unique
\tBaseType == "Topaz Ring"

Hide # $type->hidelayer $tier->final
\tClass == "Rings"

Show
\tSetFontSize 32
"""


@pytest.fixture
def game(tmp_path: Path) -> GameItems:
    return game_items(tmp_path / "repoe", [*NAMES, *RINGS])


def game_items(repoe: Path, names: list[str]) -> GameItems:
    repoe.mkdir()
    bases = {name: {"name": name, "item_class": CLASSES.get(name, "StackableCurrency"), "drop_level": 1,
                    "release_state": "released", "inventory_width": 1, "inventory_height": 1}
             for name in names}
    (repoe / "base_items.json").write_text(json.dumps(bases))
    (repoe / "item_classes.json").write_text(json.dumps({key: {"name": name} for key, name in CLASS_NAMES.items()}))
    return GameItems(repoe)


def compiler_for(game, ladder, tmp_path, shared=None, base=BASE):  # noqa: F811
    folder = tmp_path / "filters"
    folder.mkdir(exist_ok=True)
    (folder / "NS Test.filter").write_text(base, encoding="utf-8")
    return PlanCompiler(FilterStore(folder, game), ladder, shared_policy=shared or settled_league(),
                        unique_source=lambda: [])


def settled_league() -> dict:
    """The shipped settings with the early league switch off, so NeverSink's tiers decide alone."""
    return {**loot_policy.default_shared_policy(), "early_league": False}


def tagged_plan() -> dict:
    return {**new_plan("Colours", "storm-caster"), "base": "NS Test"}


def item(game, name, area=T15) -> FilterItem:
    return FilterItem(game.base(name)["itemClass"], name, area_level=area)


def test_every_generated_style_is_valid_path_of_exile_2_syntax():
    styles_seen = [styles.TOP_STYLE, *styles.style_ladder()["samples"].values()]
    for category in styles.CATEGORIES:
        for level in styles.LEVELS:
            for rarity in styles.RARITY_COLOURS:
                for signals_from in styles.SIGNAL_LEVELS:
                    styles_seen.append(styles.filter_style(category, level, rarity, signals_from))
    for style in styles_seen:
        assert not styles.style_problems(style), style
        assert set(style) <= ACTIONS | {"DisableDropSound"}
    for bad in ({"PlayEffect": "Gold"}, {"PlayEffect": "Red Short"}, {"MinimapIcon": "3 Red Star"},
                {"MinimapIcon": "0 Gold Star"}, {"MinimapIcon": "0 Red Heart"}, {"SetTextColor": "256 0 0"},
                {"SetBorderColor": "1 2"}, {"PlayAlertSound": "17 300"}, {"PlayAlertSound": "6 301"},
                {"SetFontSize": "46"}, {"SetFontSize": "0"}, {"Minimal": ""}):
        assert styles.style_problems(bad), bad


@pytest.mark.parametrize("signals_from", styles.SIGNAL_LEVELS)
def test_value_levels_look_different_and_route_signals_follow_signals_from(signals_from):
    shown = [level for level in styles.LEVELS if level != "hidden"]
    start = styles.LEVEL_NAMES.index(signals_from)
    for category, palette in styles.CATEGORIES.items():
        if category == "quest":
            continue
        looks = [styles.filter_style(category, level, signals_from=signals_from) for level in shown]
        assert len({json.dumps(look, sort_keys=True) for look in looks}) == len(shown), category
        for level, look in zip(shown, looks):
            route = level != "quiet" and styles.LEVEL_NAMES.index(level) >= start
            assert ("MinimapIcon" in look) == (route and ("colour" in palette or level == "top")), (category, level)
            # The alert sound, lasting beam and icon always come together; only quiet drops the drop
            # sound. Valuable drops below signals_from keep their short beam, which is not a signal.
            lasting = "PlayEffect" in look and not look["PlayEffect"].endswith(" Temp")
            assert lasting == ("MinimapIcon" in look), (category, level)
            assert look.get("PlayEffect", "").endswith(" Temp") == (level == "valuable" and not route), (category, level)
            assert ("PlayAlertSound" in look) == route, (category, level)
            assert ("DisableDropSound" in look) == (level == "quiet"), (category, level)
    currency = {level: styles.filter_style("currency", level) for level in shown}
    assert [currency[level].get("SetBackgroundColor") for level in ("on_the_way", "notable", "detour", "valuable", "wanted")] == [
        None, None, "55 55 60 255", "28 40 115 255", "240 207 132 255"]
    assert currency["wanted"]["SetBorderColor"] == "255 255 255 255"
    assert currency["wanted"]["SetTextColor"] == "0 0 0 255"
    assert currency["top"] == styles.TOP_STYLE


def brightness(colour: str) -> float:
    """Relative luminance, as WCAG defines it."""
    channels = [int(part) / 255 for part in colour.split()[:3]]
    red, green, blue = (part / 12.92 if part <= 0.03928 else ((part + 0.055) / 1.055) ** 2.4 for part in channels)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


@pytest.mark.parametrize("rarity", styles.RARITY_COLOURS)
@pytest.mark.parametrize("category", [name for name in styles.CATEGORIES if name != "quest"])
def test_worth_reads_without_the_type_and_without_colour_vision(category, rarity):
    looks = [styles.filter_style(category, level, rarity) for level in styles.SIGNAL_LEVELS]
    sizes = [int(look["SetFontSize"]) for look in looks]
    # Every step is larger, up to the game's largest label, and adds to the label's construction:
    # a border, then a dark grey fill, a navy fill with a short beam, and a fill of the colour.
    assert all(lower + 3 <= higher for lower, higher in zip(sizes[:-1], sizes[1:-1])) and sizes[-1] == 45
    construction = [("SetBorderColor" in look, look.get("SetBackgroundColor"), "PlayEffect" in look) for look in looks]
    assert len(set(construction)) == len(construction)
    for level, look in zip(styles.SIGNAL_LEVELS, looks):
        text, behind = (brightness(look[key]) + 0.05 if key in look else 0.05 for key in ("SetTextColor", "SetBackgroundColor"))
        # The darkest type colours (Unique brown, flask pink) on the dark grey fill are the floor.
        assert max(text, behind) / min(text, behind) > 2.5, level


@pytest.mark.parametrize("item_class, name, expected", [
    ("Omen", "Medved's Saga", "sagas"),
    ("Omen", "Uhtred's Saga", "sagas"),
    ("Omen", "Omen of Light", "ritual"),
    ("Stackable Currency", "Distilled Isolation", "delirium"),
    ("Stackable Currency", "Diluted Liquid Ire", "delirium"),
    ("Stackable Currency", "Breach Splinter", "breach"),
    ("Stackable Currency", "Gnawed Jawbone", "abyss"),
    ("Stackable Currency", "Gnawed Rib", "abyss"),
    ("Stackable Currency", "Broken Circle Artifact", "expedition"),
    ("Stackable Currency", "Simulacrum Splinter", "delirium"),
    ("Stackable Currency", "Crescent Splinter", "fragments"),
    ("Augment", "Iron Rune", "socketables"),
    ("Stackable Currency", "Chaos Orb", "currency"),
    ("Stackable Currency", "Essence of Ice", "currency"),
])
def test_item_types(item_class, name, expected):
    assert styles.item_category(item_class, name) == expected


def _shipped_loot_types() -> dict:
    return yaml.safe_load(files("poe2agent").joinpath("data", "loot_types.yaml").read_text(encoding="utf-8"))


def test_loot_types_file_is_valid_and_feeds_the_module():
    data = _shipped_loot_types()
    assert styles.load_loot_types(yaml.safe_dump(data, sort_keys=False)) == data
    assert styles.CATEGORIES == data["types"] and styles.LEVELS == data["levels"]
    assert styles.SOCKETABLE_CLASSES == ("Augment", "Delve Socketable Currency", "Delve Stackable Socketable Currency")
    assert styles.FRAGMENT_CLASSES == ("Map Fragments", "Misc Map Items", "Vault Keys", "Breachstones")
    # NeverSink's S to E tiers are our levels from top to on the way.
    assert [styles.neversink_level("currency", tier) for tier in "sabcde"] == [
        "top", "wanted", "valuable", "detour", "notable", "on_the_way"]
    assert styles.neversink_level("currency->splinter", "t5") == "on_the_way"
    assert styles.neversink_level("currency", "restex") is None
    assert styles.neversink_kept("leveling->rare->weapons") and not styles.neversink_kept("newthing")


@pytest.mark.parametrize("change, expected", [
    # Keys filter_style() needs for the kind of type.
    (lambda d: d["types"]["sagas"].pop("sound"), "types.sagas.sound is missing"),
    (lambda d: d["types"]["salvage"].pop("sound"), "types.salvage.sound is missing"),
    (lambda d: d.pop("exceptional_style"), "exceptional_style is missing"),
    (lambda d: d["types"]["sagas"].pop("text"), "types.sagas.text is missing"),
    (lambda d: d["types"]["salvage"].pop("border"), "types.salvage.border is missing"),
    (lambda d: d["types"]["quest"].pop("text"), "types.quest.text is missing"),
    (lambda d: d["levels"]["wanted"].pop("signal"), "levels.wanted.signal is missing"),
    (lambda d: d["levels"]["wanted"]["signal"].pop("size"), "levels.wanted.signal.size is missing"),
    (lambda d: d["levels"]["quiet"].pop("font"), "levels.quiet.font is missing"),
    # Wrong types.
    (lambda d: d["types"]["currency"].update(background="245 105 90 255"), "types.currency.background is not a known key"),
    (lambda d: d["types"]["currency"].update(sound=17), "types.currency.sound must be a number from 1 to 16"),
    (lambda d: d["types"]["currency"].update(sound="2"), "types.currency.sound must be a number"),
    (lambda d: d["levels"]["detour"].update(background=[55, 55, 60]), "levels.detour.background must be a colour"),
    (lambda d: d["types"]["currency"].update(colour=["Yellow"]), "types.currency.colour must be one of"),
    (lambda d: d["types"].update(currency=None), "types.currency must be a mapping"),
    (lambda d: d.update(types=[]), "types must be a mapping"),
    (lambda d: d["levels"]["wanted"].update(font="44"), "levels.wanted.font must be a number"),
    (lambda d: d["levels"]["wanted"].update(signal=[5, 240, 0]), "levels.wanted.signal must be a mapping"),
    (lambda d: d["levels"]["wanted"]["signal"].update(volume=[240]), "levels.wanted.signal.volume must be a number"),
    (lambda d: d["levels"].update(wanted=5), "levels.wanted must be a mapping"),
    (lambda d: d["rarity_colours"].update(Rare=255), "rarity_colours.Rare must be a colour"),
    (lambda d: d["top_style"].update(SetTextColor=[255, 0, 0]), "top_style.SetTextColor"),
    (lambda d: d["neversink"].update(bases="exoticbases"), "neversink.bases must be a mapping"),
    (lambda d: d["neversink"]["bases"]["exoticbases"].update(kalandrabases="great"),
     "neversink.bases.exoticbases.kalandrabases must be one of"),
    (lambda d: d["classification"].update(default=["currency"]), "classification.default must name a type"),
    (lambda d: d["classification"].update(rules={}), "classification.rules must be a list"),
    (lambda d: d["classification"]["rules"].insert(0, {"type": ["breach"], "names": ["X"]}),
     "classification.rules[0].type must name a type"),
    (lambda d: d["classification"]["rules"].insert(0, {"type": "breach", "names": "X"}),
     "classification.rules[0].names must be a list"),
    # Unknown keys and flags that are not booleans.
    (lambda d: d.update(level={}), "level is not a known key"),
    (lambda d: d["levels"]["wanted"].update(colour="Red"), "levels.wanted.colour is not a known key"),
    (lambda d: d["levels"]["wanted"]["signal"].update(beam="Red"), "levels.wanted.signal.beam is not a known key"),
    (lambda d: d["rarity_colours"].update(Currency="1 2 3"), "rarity_colours.Currency is not a known key"),
    (lambda d: d["top_style"].update(FontSize=45), "top_style.FontSize"),
    (lambda d: d["types"]["sagas"].update(icon="Star"), "types.sagas.icon is not a known key"),
    (lambda d: d["classification"].update(defualt="currency"), "classification.defualt is not a known key"),
    (lambda d: d["types"]["salvage"].update(gear="false"), "types.salvage.gear must be true or false"),
    # Values the game refuses, and types that could not be told apart.
    (lambda d: d["types"]["sagas"].update(colour="Gold"), "types.sagas.colour must be one of"),
    (lambda d: d["types"]["sagas"].update(colour="Pink", shape="Moon"), "same colour and shape as types.sagas"),
    # Red, the star and sound 6 are kept for top drops.
    (lambda d: d["types"]["sagas"].update(colour="Red"), "types.sagas.colour Red is kept for top drops"),
    (lambda d: d["types"]["unique"].update(shape="Star"), "types.unique.shape Star is kept for top drops"),
    (lambda d: d["types"]["gems"].update(sound=6), "types.gems.sound 6 is kept for top drops"),
    (lambda d: d["exceptional_style"].update(PlayEffect="Gold"), "exceptional_style.PlayEffect"),
    (lambda d: d["types"]["sagas"].update(text="256 0 0 255"), "types.sagas.text"),
    (lambda d: d["levels"]["wanted"].update(font=60), "levels.wanted.font"),
    (lambda d: d["levels"]["wanted"]["signal"].update(sound=5), "levels.wanted.signal.sound is not a known key"),
    (lambda d: d["levels"]["quiet"].update(signal={"volume": 100, "size": 2}),
     "levels.quiet.signal is not a known key"),
    (lambda d: d["levels"].pop("notable"), "levels must list exactly"),
    (lambda d: d["types"].pop("currency"), "types.currency is missing"),
    (lambda d: d["classification"]["rules"].append({"type": "nothing", "names": ["X"]}), "type must name a type"),
    (lambda d: d["classification"]["rules"].append({"type": "breach", "name_like": ["X"]}),
     "name_like is not a known key"),
    (lambda d: d["classification"]["rules"].append({"type": "breach"}), "needs a condition"),
    (lambda d: d["top_style"].update(PlayEffect="Gold"), "top_style.PlayEffect"),
    # The early league minimums.
    (lambda d: d.pop("early_league"), "early_league is missing"),
    (lambda d: d["early_league"].update({"except": "Gold"}), "early_league.except must be a list"),
    (lambda d: d["early_league"].update(minimum=[]), "early_league.minimum is not a known key"),
    (lambda d: d["early_league"].update(minimums={}), "early_league.minimums must be a list"),
    (lambda d: d["early_league"]["minimums"].insert(0, 5), "early_league.minimums[0] must be a mapping"),
    (lambda d: d["early_league"]["minimums"].insert(0, {"level": "top"}), "early_league.minimums[0] needs a condition"),
    (lambda d: d["early_league"]["minimums"].insert(0, {"names": ["X"]}), "early_league.minimums[0].level is missing"),
    (lambda d: d["early_league"]["minimums"].insert(0, {"level": "hidden", "names": ["X"]}),
     "early_league.minimums[0].level must be one of"),
    (lambda d: d["early_league"]["minimums"].insert(0, {"level": "top", "types": ["coins"]}),
     "early_league.minimums[0].types must name a type"),
    (lambda d: d["early_league"]["minimums"].insert(0, {"level": "top", "type": "sagas"}),
     "early_league.minimums[0].type is not a known key"),
    # Item levels and the NeverSink tier map.
    (lambda d: d["items"].update({"Chaos Orb": "great"}), "items.Chaos Orb must be one of"),
    (lambda d: d["items"].update({"Chaos Orb": ["top"]}), "items.Chaos Orb must be one of"),
    (lambda d: d.update(items=["Chaos Orb"]), "items must be a mapping"),
    (lambda d: d.pop("neversink"), "neversink is missing"),
    (lambda d: d["neversink"].update(kept=[]), "neversink.kept is not a known key"),
    (lambda d: d["neversink"].update(keep="gold"), "neversink.keep must be a list"),
    (lambda d: d["neversink"].update(tiers=[]), "neversink.tiers must be a mapping"),
    (lambda d: d["neversink"]["tiers"].update(s="best"), "neversink.tiers.s must be one of"),
    (lambda d: d["neversink"]["tiers"].update(s="hidden"), "neversink.tiers.s must be one of"),
    (lambda d: d["neversink"]["tiers"].update(s={}), "neversink.tiers.s must be one of"),
    (lambda d: d["neversink"]["types"]["currency"].update(type="coins"), "neversink.types.currency.type must name a type"),
    (lambda d: d["neversink"]["types"]["currency"].update(type=["currency"]), "neversink.types.currency.type must name"),
    (lambda d: d["neversink"]["types"]["currency"].update(tier={}), "neversink.types.currency.tier is not a known key"),
    (lambda d: d["neversink"]["types"]["uniques"]["tiers"].update(t1=1), "neversink.types.uniques.tiers.t1 must be one of"),
])
def test_bad_loot_types_name_the_file_and_the_key(change, expected):
    data = _shipped_loot_types()
    change(data)
    with pytest.raises(ValueError) as error:
        styles.load_loot_types(yaml.safe_dump(data, sort_keys=False))
    assert str(error.value).startswith("loot_types.yaml: ") and expected in str(error.value)


def test_unreadable_loot_types_name_the_file():
    for text in ("levels: [", "? [a]\n: b", "", "- levels"):
        with pytest.raises(ValueError, match="^loot_types.yaml: "):
            styles.load_loot_types(text)


def test_top_style_can_switch_the_sound_and_icon_off():
    data = _shipped_loot_types()
    data["top_style"].update(MinimapIcon=-1, PlayAlertSound="None")
    assert styles.load_loot_types(yaml.safe_dump(data, sort_keys=False))["top_style"]["MinimapIcon"] == -1
    for bad in ({"MinimapIcon": "-2"}, {"MinimapIcon": "-1 Red Star"}, {"PlayAlertSound": "None 300"}):
        assert styles.style_problems(bad), bad


def test_classification_rules_come_from_the_file(monkeypatch):
    rules = [{"type": "breach", "names": ["Chaos Orb"]}, *styles.CLASSIFICATION["rules"]]
    monkeypatch.setitem(styles.CLASSIFICATION, "rules", rules)
    assert styles.item_category("Stackable Currency", "Chaos Orb") == "breach"
    monkeypatch.setitem(styles.CLASSIFICATION, "default", "abyss")
    assert styles.item_category("Stackable Currency", "Exalted Orb") == "abyss"


def test_neversink_tiers_restyle_the_base_by_type_and_level(game, ladder, tmp_path):  # noqa: F811
    compiler = compiler_for(game, ladder, tmp_path)
    plan = tagged_plan()
    built = compiler.build(plan)
    report = compiler.compile_built(plan, built, mapping_coverage=False)
    compiled = built[0]
    assert not report["errors"]
    parsed = Filter.parse(compiled.render())
    assert not [block for block in parsed.blocks if block.visibility == "Minimal"]
    expected = {
        "Divine Orb": styles.TOP_STYLE,
        "Chaos Orb": styles.filter_style("currency", "valuable"),
        # One NeverSink block holds currency and an Abyss bone; each keeps its own colours.
        "Gnawed Jawbone": styles.filter_style("abyss", "valuable"),
        "Armourer's Scrap": styles.filter_style("currency", "detour"),
        # NeverSink tiers Sagas with Omens; a Saga still looks like a Saga.
        "Medved's Saga": styles.filter_style("sagas", "wanted"),
        "Omen of Light": styles.filter_style("ritual", "wanted"),
        # Exalted Orbs are on the shipped always_show list, so the T15 band never hides them.
        "Exalted Orb": styles.filter_style("currency", "on_the_way"),
    }
    for name, style in expected.items():
        result = evaluate(compiled, item(game, name))
        assert result["shown"] and result["style"] == style, (name, result)
    # Wanted drops carry the route signals with the default signals_from; valuable ones do not.
    assert "PlayAlertSound" in expected["Medved's Saga"] and "PlayAlertSound" not in expected["Chaos Orb"]
    # The T15 band hides drops below detour; at Waystone Tier 1 nothing extra is hidden.
    for name, level in (("Breach Splinter", "on_the_way"), ("Scroll of Wisdom", "on_the_way")):
        assert not evaluate(compiled, item(game, name))["shown"], name
        early = evaluate(compiled, item(game, name, T1))
        assert early["shown"] and early["style"] == styles.filter_style(styles.item_category(None, name), level), name
    # NeverSink hides plain runes, but socketables are always shown in maps, until the late map
    # bands hide the ones the base filter tiers below notable.
    assert not evaluate(compiled, item(game, "Iron Rune", 30))["shown"]
    rune = evaluate(compiled, item(game, "Iron Rune", T1))
    assert rune["shown"] and rune["style"] == styles.filter_style("socketables", "on_the_way")
    assert not evaluate(compiled, item(game, "Iron Rune"))["shown"]
    # Unknown items and unmapped tiers keep NeverSink's look and are listed. The block holds the
    # pattern "Orb"; the report names the one item no earlier block tiers.
    assert report["neversink"]["unknownItems"] == ["Orb of Augmentation"]
    assert {"currency zz", "newthing a"} <= set(report["neversink"]["unmapped"])
    assert any("currency zz" in warning for warning in report["warnings"])
    # A single orb is hidden by the late-map stack minimum, so look at it on Waystone Tier 1.
    augmentation = evaluate(compiled, item(game, "Orb of Augmentation", T1))
    assert augmentation["style"] == {"SetFontSize": "30"}
    for block in parsed.blocks:
        if "poe2-agent: " in (block.comment or ""):
            style = {keyword: " ".join(values) for keyword, values in block.style().items()}
            assert not styles.style_problems(style), (block.comment, style)
    rows = compare_policy(plan, compiler, [_sample(item(game, name)) for name in NAMES])
    assert not [row for row in rows if "filter" in row["disagreements"]], rows


def test_signals_from_hide_below_and_item_levels_are_the_only_choices(game, ladder, tmp_path):  # noqa: F811
    shared = settled_league()
    shared["signals_from"] = "detour"
    shared["items"] = {"Divine Orb": "hidden", "Breach Splinter": "wanted"}
    shared["mapping"]["bands"][2]["overrides"]["hide_below"] = "wanted"
    compiled, *_ = compiler_for(game, ladder, tmp_path, shared).build(tagged_plan())
    chaos = evaluate(compiled, item(game, "Chaos Orb", T1))
    assert chaos["style"] == styles.filter_style("currency", "valuable", signals_from="detour")
    assert {"PlayAlertSound", "PlayEffect", "MinimapIcon"} <= chaos["style"].keys()
    # Waystone Tier 15 now hides drops below wanted.
    assert not evaluate(compiled, item(game, "Chaos Orb"))["shown"]
    assert evaluate(compiled, item(game, "Chaos Orb", T15 + 1))["shown"]
    # Per-item levels win over NeverSink's tier and over band hiding.
    assert not evaluate(compiled, item(game, "Divine Orb", T1))["shown"]
    splinter = evaluate(compiled, item(game, "Breach Splinter"))
    assert splinter["shown"] and splinter["style"] == styles.filter_style("breach", "wanted", signals_from="detour")


def test_uniques_are_always_shown_unless_switched_off(game, ladder, tmp_path):  # noqa: F811
    defaults = loot_policy.default_shared_policy()
    assert defaults["mapping"]["always_show"]["uniques"] is True
    # A settings file saved before the switch existed has the other keys only.
    older = loot_policy.default_shared_policy()
    del older["mapping"]["always_show"]["uniques"]
    (tmp_path / PlanStore.SHARED_FILE).write_text(json.dumps(older), encoding="utf-8")
    off = loot_policy.default_shared_policy()
    off["mapping"]["always_show"]["uniques"] = False
    on_filter, older_filter, off_filter = (
        compiler_for(game, ladder, tmp_path, shared).build(tagged_plan())[0]
        for shared in (defaults, PlanStore(tmp_path).shared_policy(), off))

    def look(compiled, name, area):
        result = evaluate(compiled, FilterItem("Rings", name, rarity="Unique", area_level=area))
        return result["shown"] and result["style"]

    on_the_way = styles.filter_style("unique", "on_the_way", "Unique")
    # The Iron and Topaz Rings are in cheap Unique tiers; only the base filter's gear Hide block
    # catches the Ruby Ring.
    for name in RINGS:
        for area in (30, T1, T11, T15, T15 + 1):
            assert look(on_filter, name, area) == look(older_filter, name, area) == on_the_way, (name, area)
        for area in (T11, T15, T15 + 1):
            assert not look(off_filter, name, area), (name, area)
        # With the switch off the campaign still shows every Unique.
        assert look(off_filter, name, 30) == on_the_way
    assert look(off_filter, "Topaz Ring", T1) == on_the_way


def test_currency_always_show_exempts_only_its_own_band(game, ladder, tmp_path):  # noqa: F811
    shared = settled_league()
    band = next(band for band in shared["mapping"]["bands"] if band["from"] == 11)
    band["overrides"]["currency"] = {"always_show": {"bases": ["breach splinter"]}}
    compiled, *_ = compiler_for(game, ladder, tmp_path, shared).build(tagged_plan())
    shown = [evaluate(compiled, item(game, "Breach Splinter", area))["shown"] for area in (T11, T11 + 3, T15, T15 + 1)]
    assert shown == [True, True, False, False]
    # The band's list replaces the shipped one there, so it no longer keeps Exalted Orbs.
    shown = [evaluate(compiled, item(game, "Exalted Orb", area))["shown"] for area in (T11, T15)]
    assert shown == [False, True]


@pytest.mark.parametrize("condition", ['BaseType "Orb" "Scroll"', 'Class "Currency"', 'BaseType "Orb" "Scroll"\n\tClass "Currency"'])
def test_hide_below_keeps_exempt_drops_of_pattern_blocks(game, ladder, tmp_path, condition):  # noqa: F811
    base = f"Show # $type->currency $tier->e\n\t{condition}\n"
    compiled, *_ = compiler_for(game, ladder, tmp_path, base=base).build(tagged_plan())
    for area in (T1, T15):
        exalted = evaluate(compiled, item(game, "Exalted Orb", area))
        assert exalted["shown"] and exalted["style"] == styles.filter_style("currency", "on_the_way"), area
        for name in ("Orb of Augmentation", "Scroll of Wisdom"):
            assert evaluate(compiled, item(game, name, area))["shown"] == (area == T1), (name, area)


def test_hide_below_keeps_exempt_classes_of_pattern_blocks(game, ladder, tmp_path):  # noqa: F811
    shared = settled_league()
    shared["mapping"]["currency"] = {"always_show": {"classes": ["Omen"]}}
    base = 'Show # $type->currency $tier->e\n\tClass "Omen" "Currency" "Augment"\n'
    compiled, *_ = compiler_for(game, ladder, tmp_path, shared, base).build(tagged_plan())
    # Runes are kept by the always_show switch for socketables.
    assert [evaluate(compiled, item(game, name))["shown"] for name in ("Omen of Light", "Iron Rune", "Chaos Orb")] == [
        True, True, False]


@pytest.mark.parametrize("exempt, shown", [("Exalted Orb", [True, False]), ("Greater Exalted Orb", [False, True])])
def test_exemptions_do_not_need_the_item_in_the_game_data(game, ladder, tmp_path, exempt, shown):  # noqa: F811
    assert game.base("Exalted Orb") and not game.base("Greater Exalted Orb")
    shared = settled_league()
    shared["mapping"]["currency"] = {"always_show": {"bases": [exempt]}}
    base = 'Show # $type->currency $tier->e\n\tBaseType "Exalted"\n'
    compiled, *_ = compiler_for(game, ladder, tmp_path, shared, base).build(tagged_plan())
    names = ("Exalted Orb", "Greater Exalted Orb")
    drops = [FilterItem("Stackable Currency", name, area_level=T15) for name in names]
    assert [evaluate(compiled, drop)["shown"] for drop in drops] == shown


def test_salvage_gets_the_sound_beam_and_icon_together(game, ladder, tmp_path):  # noqa: F811
    plan = tagged_plan()
    plan["policy"]["campaign"]["crafting"].update(action="show")
    gear = FilterItem("Bows", "Basic Bow", rarity="Rare", quality=10, area_level=16)
    for signals_from in ("on_the_way", "wanted"):
        shared = {**loot_policy.default_shared_policy(), "signals_from": signals_from}
        result = evaluate(compiler_for(game, ladder, tmp_path, shared).build(plan)[0], gear)
        # Salvage shows on the way: the rarity's colour as text, without a border.
        assert result["style"] == styles.filter_style("salvage", "on_the_way", "Rare", signals_from)
        assert result["style"]["SetTextColor"] == styles.RARITY_COLOURS["Rare"] and "SetBorderColor" not in result["style"]
        signals = {"PlayAlertSound", "PlayEffect", "MinimapIcon"} & result["style"].keys()
        assert len(signals) == (3 if signals_from == "on_the_way" else 0), signals


def test_exotic_bases_come_before_the_rules_for_their_class(game, ladder, tmp_path):  # noqa: F811
    base = ('Show # $type->exoticbases $tier->kalandrabases\n\tRarity Normal Magic Rare\n\tBaseType == "Topaz Ring"\n\n'
            'Hide # $type->hidelayer $tier->final\n\tClass == "Rings"\n')

    def ring(shared, rarity="Rare", area=T15, name="Topaz Ring", plan=None):
        plan = plan or tagged_plan()
        compiler = compiler_for(game, ladder, tmp_path, shared, base)
        drop = FilterItem("Rings", name, rarity=rarity, area_level=area)
        built = compiler.build(plan)
        row, = compare_policy(plan, compiler, [_sample(drop)], built=built, check_searches=False)
        assert not row["disagreements"]
        return evaluate(built[0], drop)

    mapping_only = {**tagged_plan(), "policy": {"overrides": {"mapping": {}}}}
    no_floors = settled_league()
    no_floors["mapping"]["always_show"] = dict.fromkeys(loot_policy.MAPPING_ALWAYS_SHOW, False)
    for rarity in ("Normal", "Magic", "Rare"):
        for result in (ring(None, rarity), ring(None, rarity, 30), ring(no_floors, rarity, plan=mapping_only)):
            # In the colour of its own rarity, though NeverSink's block covers all three.
            assert result["shown"] and result["style"] == styles.filter_style("high_tier_or_exceptional", "wanted", rarity)
    # Other rings fall to the rules for their class: a small rare is barely shown, a Normal one hidden.
    assert ring(None, name="Iron Ring")["style"] == styles.filter_style("wanted_gear", "quiet", "Rare")
    assert not ring(None, "Normal", name="Iron Ring")["shown"]
    # The account's own choices still hide them.
    for hide in ({"bases": ["Topaz Ring"]}, {"classes": ["Rings"]}):
        hidden = settled_league()
        hidden["mapping"]["bands"][-2]["overrides"]["currency"] = {"hide": hide}  # Waystone Tier 15
        assert not ring(hidden)["shown"] and ring(hidden, area=T11)["shown"]
    for band in (bands := settled_league())["mapping"]["bands"]:
        band["overrides"]["hide_below"] = "top"
        # Small rares are quiet by default, so hide them as well.
        band["overrides"]["small_rares"] = "hide"
    assert not ring(bands)["shown"]
    assert not ring({**settled_league(), "items": {"Topaz Ring": "hidden"}})["shown"]


def test_continue_blocks_do_not_lend_their_signals(game, ladder, tmp_path):  # noqa: F811
    base = ("Show # $type->decorators $tier->apex\n\tBaseType == \"Chaos Orb\" \"Divine Orb\"\n\tPlayAlertSound 6 300\n"
            "\tPlayEffect Red\n\tMinimapIcon 0 Red Star\n\tContinue\n\n" + BASE)
    compiled, *_ = compiler_for(game, ladder, tmp_path, base=base).build(tagged_plan())
    assert evaluate(compiled, item(game, "Chaos Orb"))["style"] == styles.filter_style("currency", "valuable")
    assert evaluate(compiled, item(game, "Divine Orb"))["style"] == styles.TOP_STYLE


def test_account_item_levels_override_the_file_whatever_the_case(game, ladder, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(styles, "ITEM_LEVELS", {"Chaos Orb": "top", "Breach Splinter": "wanted"})
    shared = {**loot_policy.default_shared_policy(), "items": {"chaos orb": "notable", "BREACH SPLINTER": "hidden"}}
    compiled, *_ = compiler_for(game, ladder, tmp_path, shared).build(tagged_plan())
    assert evaluate(compiled, item(game, "Chaos Orb"))["style"] == styles.filter_style("currency", "notable")
    assert not evaluate(compiled, item(game, "Breach Splinter", T1))["shown"]


def test_a_chase_mod_is_top_whatever_else_the_item_rolled(stash_repoe, ladder, tmp_path):  # noqa: F811
    game = GameItems(stash_repoe)
    shared = loot_policy.default_shared_policy()
    shared["mapping"]["spell_levels"] = 1
    shared["wanted"] = [{"class": "Amulets"}]
    compiled, ranges, _ = compiler_for(game, ladder, tmp_path, shared).build(tagged_plan())
    rules = [entry["rule"] for entry in ranges if entry["rule"]["name"].startswith("policy-jewellery-mod-")]
    seen = set()
    for rule in rules:
        item_class, base = rule["match"]["Class"]["values"][0], rule["match"]["BaseType"]["values"][0]
        if rule["tier"] != "top" or item_class in seen:
            continue
        seen.add(item_class)
        chase = rule["match"]["HasExplicitMod"]["values"][1]
        others = [other for other in rules if other["match"]["BaseType"]["values"] == [base] and other["tier"] != "top"
                  and chase in other["match"]["HasExplicitMod"]["values"]]
        assert others, base
        for other in others:
            # The chase mod with enough of the other rule's mods that both rules match.
            mods = [chase, *(mod for mod in other["match"]["HasExplicitMod"]["values"][1:] if mod != chase)]
            drop = FilterItem(item_class, base, rarity="Rare", identified=True, item_level=86, area_level=T15,
                              explicit_mods=mods)
            result = evaluate(compiled, drop)
            assert result["style"]["MinimapIcon"] == styles.TOP_STYLE["MinimapIcon"], (base, other["name"])
            assert result["style"]["PlayAlertSound"] == styles.TOP_STYLE["PlayAlertSound"], (base, other["name"])
    assert {"Amulets", "Rings"} <= seen


EARLY_BASE = """\
Show # $type->currency->leveling $tier->jewellers !currency_c
\tAreaLevel <= 64
\tBaseType == "Orb of Alchemy"
\tSetFontSize 40

Show # $type->currency->leveling $tier->magic
\tAreaLevel <= 40
\tBaseType == "Orb of Transmutation" "Scroll of Wisdom"
\tSetFontSize 36

Show # $type->currency $tier->s !apex_stier
\tBaseType == "Divine Orb"

Show # $type->currency $tier->b !currency_b
\tBaseType == "Chaos Orb"

Show # $type->currency $tier->d !currency_d
\tBaseType == "Regal Orb" "Exalted Orb"

Show # $type->currency $tier->e !currency_e
\tStackSize >= 3
\tBaseType == "Orb of Transmutation" "Orb of Augmentation" "Orb of Alchemy"

Hide # $type->currency $tier->supplymagic
\tBaseType == "Orb of Transmutation" "Orb of Augmentation" "Orb of Alchemy"

Hide # $type->currency $tier->supplieslow
\tBaseType == "Scroll of Wisdom"

Hide # $type->currency $tier->exhide
\tBaseType == "Gnawed Rib"

Show # $type->currency->essence $tier->e
\tBaseType == "Lesser Essence of Abrasion" "Lesser Essence of the Body"

Show # $type->currency->omen $tier->e
\tBaseType == "Omen of Refreshment"

Show # $type->currency->splinter $tier->t3
\tStackSize >= 5
\tBaseType == "Breach Splinter"

Hide # $type->currency->splinter $tier->small
\tBaseType == "Breach Splinter"

Hide # $type->hidelayer $tier->final
\tClass "Currency"
"""
EARLY_AREAS = {"campaign": 30, "T1": T1, "T11": T11, "T16": T15 + 1}
# The levels with the switch off in the campaign, T1, T11 and T16, and the level with it on.
EARLY_ITEMS = {
    "Orb of Transmutation": (["look", "hidden", "hidden", "hidden"], "detour"),
    "Orb of Augmentation": (["hidden"] * 4, "detour"),
    "Regal Orb": (["notable", "notable", "notable", "hidden"], "valuable"),
    "Orb of Alchemy": (["look", "hidden", "hidden", "hidden"], "valuable"),
    # Exalted Orbs are on the shipped always_show list, so hide_below never hides them.
    "Exalted Orb": (["notable"] * 4, "wanted"),
    "Chaos Orb": (["valuable"] * 4, "wanted"),
    "Divine Orb": (["top"] * 4, "top"),
    "Gnawed Rib": (["hidden"] * 4, "wanted"),
    "Lesser Essence of Abrasion": (["on_the_way", "on_the_way", "hidden", "hidden"], "wanted"),
    "Lesser Essence of the Body": (["on_the_way", "on_the_way", "hidden", "hidden"], "valuable"),
    "Omen of Refreshment": (["on_the_way", "on_the_way", "hidden", "hidden"], "wanted"),
    "Breach Splinter": (["hidden"] * 4, "on_the_way"),
}


def early_levels(compiled, game, name, stack_size=1):
    """The level a drop is shown at in each of EARLY_AREAS: hidden, or look for NeverSink's own look."""
    item_class = (game.base(name) or {"itemClass": "Stackable Currency"})["itemClass"]
    category, out = styles.item_category(item_class, name), []
    for area in EARLY_AREAS.values():
        result = evaluate(compiled, FilterItem(item_class, name, area_level=area, stack_size=stack_size))
        out.append("hidden" if not result["shown"] else next(
            (level for level in styles.LEVEL_NAMES[1:] if result["style"] == styles.filter_style(category, level)), "look"))
    return out


@pytest.fixture
def early_game(tmp_path, monkeypatch) -> GameItems:
    monkeypatch.setitem(CLASSES, "Omen of Refreshment", "Omen")
    return game_items(tmp_path / "early", [*EARLY_ITEMS, "Scroll of Wisdom"])


def without_stack_hides(shared: dict) -> dict:
    """Settings whose bands hide no small currency stacks, so a single orb or splinter shows its level."""
    for band in shared["mapping"]["bands"]:
        band["overrides"].update(orb_min_stack=1, splinter_min_stack=1)
    return shared


def test_early_league_raises_and_shows_currency_everywhere(early_game, ladder, tmp_path):  # noqa: F811
    game = early_game
    off, on, older = (compiler_for(game, ladder, tmp_path, without_stack_hides(shared), EARLY_BASE).build(tagged_plan())[0]
                      for shared in (
        settled_league(), loot_policy.default_shared_policy(),
        # A settings file saved before the switch existed.
        {key: value for key, value in loot_policy.default_shared_policy().items() if key != "early_league"}))
    assert on.render() == older.render()
    for name, (before, level) in EARLY_ITEMS.items():
        assert early_levels(off, game, name) == before, name
        assert early_levels(on, game, name)[1:] == [level] * 3, name
    # In the campaign NeverSink shows Alchemy at tier C of its own, which is still below valuable.
    assert early_levels(on, game, "Orb of Alchemy")[0] == "valuable"
    assert early_levels(on, game, "Orb of Transmutation")[0] == "detour"
    # Larger stacks keep a higher tier, and are not lowered.
    assert early_levels(on, game, "Breach Splinter", 5) == ["detour"] * 4
    assert early_levels(on, game, "Orb of Alchemy", 5) == ["valuable"] * 4
    # Scrolls stay as NeverSink has them.
    assert early_levels(on, game, "Scroll of Wisdom") == early_levels(off, game, "Scroll of Wisdom") == [
        "look", "hidden", "hidden", "hidden"]
    # The shipped late map bands hide single cheap orbs and small splinter stacks from Tier 11, over
    # the early league raise; a stack at the minimum keeps its raised level.
    shipped = compiler_for(game, ladder, tmp_path, loot_policy.default_shared_policy(), EARLY_BASE).build(tagged_plan())[0]
    assert early_levels(shipped, game, "Orb of Transmutation") == ["detour", "detour", "hidden", "hidden"]
    assert early_levels(shipped, game, "Orb of Transmutation", 3) == ["detour"] * 4
    assert early_levels(shipped, game, "Breach Splinter", 4) == ["on_the_way", "on_the_way", "hidden", "hidden"]


def test_early_league_covers_drops_the_base_or_the_game_data_does_not_know(ladder, tmp_path):  # noqa: F811
    game = game_items(tmp_path / "early", ["Divine Orb", "Orb of Chance", "Orb of Annulment", "Scroll of Wisdom", "Gold"])
    base = 'Show # $type->currency $tier->s\n\tBaseType == "Divine Orb"\n'
    tail = '\nHide # $type->hidelayer $tier->any\n\tClass "Currency"\n'
    for text in (base, base + tail):
        compiled, *_ = compiler_for(game, ladder, tmp_path, loot_policy.default_shared_policy(), text).build(tagged_plan())
        for name in ("Orb of Chance", "An Orb of 1.0"):
            assert early_levels(compiled, game, name) == ["detour"] * 4, (name, text)
        assert early_levels(compiled, game, "Divine Orb") == ["top"] * 4


def exact_base_types(text: str) -> set[str]:
    return {value for block in Filter.parse(text).blocks for line in block.lines
            if line.keyword == "BaseType" and line.op == "==" for value in line.values}


@pytest.mark.parametrize("early_league", [True, False])
def test_shipped_names_the_game_data_lacks_are_not_written(game, ladder, tmp_path, early_league):  # noqa: F811
    known = game.any_base_names
    assert "Exalted Orb" in known and not known & {"Greater Exalted Orb", "Perfect Exalted Orb", "Greater Chaos Orb"}
    shared = {**loot_policy.default_shared_policy(), "early_league": early_league}
    tail = "\nHide # $type->hidelayer $tier->final\n\tClass == \"Stackable Currency\"\n"
    for condition in ('BaseType "Exalted"', 'Class "Currency"', 'BaseType "Orb"'):
        base = f"Show # $type->currency $tier->e\n\t{condition}\n{tail}"
        compiled, *_ = compiler_for(game, ladder, tmp_path, shared, base).build(tagged_plan())
        blocks = Filter.parse(compiled.render()).blocks
        added = [block for block in blocks if "poe2-agent rule: " not in (block.comment or "")]
        assert exact_base_types(Filter(blocks=added).render()) <= known, condition
        assert evaluate(compiled, item(game, "Exalted Orb"))["shown"]
        if condition == 'BaseType "Exalted"':
            # Every item the data knows is exempt, so the shipped settings add no Hide copy.
            assert not early_league or "wanted" in early_levels(compiled, game, "Greater Exalted Orb")
            assert not [block for block in added if block.visibility == "Hide" and "hidden below" in (block.comment or "")]
    # A name the user typed is written as typed.
    shared["mapping"]["currency"] = {"always_show": {"bases": ["Greater Exalted Orb"]}}
    base = 'Show # $type->currency $tier->e\n\tBaseType "Exalted"\n'
    compiled, *_ = compiler_for(game, ladder, tmp_path, shared, base).build(tagged_plan())
    assert "Greater Exalted Orb" in exact_base_types(compiled.render())


def test_early_league_leaves_a_class_of_exceptions_alone(ladder, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setitem(CLASSES, "Omen of Refreshment", "Omen")
    game = game_items(tmp_path / "early", ["Chaos Orb", "Scroll of Wisdom", "Gold", "Omen of Refreshment"])
    base = ('Show # $type->currency $tier->b\n\tBaseType == "Chaos Orb"\n\n'
            'Hide # $type->hidelayer $tier->final\n\tClass "Currency" "Omen"\n')
    off, on = (compiler_for(game, ladder, tmp_path, shared, base).build(tagged_plan())[0]
               for shared in (settled_league(), loot_policy.default_shared_policy()))
    assert early_levels(on, game, "Omen of Refreshment") == ["wanted"] * 4
    assert early_levels(on, game, "Chaos Orb") == ["wanted"] * 4
    assert early_levels(on, game, "Scroll of Wisdom") == early_levels(off, game, "Scroll of Wisdom") == ["hidden"] * 4
    gold = [[evaluate(compiled, FilterItem("Stackable Currency", "Gold", area_level=area, stack_size=stack))["style"]
             for area in EARLY_AREAS.values() for stack in (1, 1000)] for compiled in (off, on)]
    assert gold[0] == gold[1]


@pytest.mark.parametrize("signals_from", ["on_the_way", "detour", "wanted"])
@pytest.mark.parametrize("look", ["!currency_c", "!currency_d", "!apex_stier", ""])
def test_early_league_drops_get_the_signals_of_their_level(early_game, ladder, tmp_path, signals_from, look):  # noqa: F811
    base = (f'Show # $type->currency->leveling $tier->magic {look}\n\tAreaLevel <= 64\n'
            '\tBaseType == "Orb of Transmutation"\n\tSetFontSize 40\n\n' + EARLY_BASE)
    shared = without_stack_hides({**loot_policy.default_shared_policy(), "signals_from": signals_from})
    compiled, *_ = compiler_for(early_game, ladder, tmp_path, shared, base).build(tagged_plan())
    for name, (_, level) in EARLY_ITEMS.items():
        for area in EARLY_AREAS.values():
            if name == "Orb of Transmutation" and area <= 64 and look == "!apex_stier":
                level = "top"
            elif name == "Orb of Transmutation":
                level = "detour"
            result = evaluate(compiled, item(early_game, name, area))
            expected = styles.filter_style(styles.item_category(early_game.base(name)["itemClass"], name),
                                           level, signals_from=signals_from)
            assert result["shown"] and result["style"] == expected, (name, area)


def test_early_league_covers_items_the_game_data_lacks(ladder, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setitem(CLASSES, "Omen of Refreshment", "Omen")
    game = game_items(tmp_path / "early", ["Exalted Orb", "Omen of Refreshment"])
    for condition in ('BaseType "Exalted"', 'BaseType == "Exalted Orb" "Greater Exalted Orb"'):
        base = f"Hide # $type->currency $tier->exhide\n\t{condition}\n"
        compiled, *_ = compiler_for(game, ladder, tmp_path, loot_policy.default_shared_policy(), base).build(tagged_plan())
        assert early_levels(compiled, game, "Greater Exalted Orb") == ["wanted"] * 4, condition
    base = ('Hide # $type->currency->omen $tier->exhide\n\tBaseType == "Omen of Refreshment" "Omen of 1.0"\n\n'
            'Hide # $type->currency $tier->supplieslow\n\tBaseType "Scroll"\n')
    compiled, *_ = compiler_for(game, ladder, tmp_path, loot_policy.default_shared_policy(), base).build(tagged_plan())
    omen = evaluate(compiled, FilterItem("Omen", "Omen of 1.0", area_level=T15))
    assert omen["shown"] and omen["style"] == styles.filter_style("ritual", "wanted")
    # An exception the data lacks cannot be named, so no class copy may catch it.
    assert early_levels(compiled, game, "Scroll of Wisdom") == ["hidden"] * 4
    compiled, *_ = compiler_for(game, ladder, tmp_path, loot_policy.default_shared_policy(),
                                'Hide # $type->hidelayer $tier->final\n\tClass "Currency"\n').build(tagged_plan())
    assert early_levels(compiled, game, "Scroll of Wisdom") == ["hidden"] * 4
    assert early_levels(compiled, game, "Exalted Orb") == ["wanted"] * 4


def test_early_league_comes_after_account_and_file_item_choices(early_game, ladder, tmp_path, monkeypatch):  # noqa: F811
    game = early_game
    monkeypatch.setattr(styles, "ITEM_LEVELS", {"Regal Orb": "notable", "Chaos Orb": "hidden"})
    shared = loot_policy.default_shared_policy()
    shared["items"] = {"Chaos Orb": "on_the_way"}
    shared["mapping"]["currency"] = {"hide": {"bases": ["Gnawed Rib"]}}
    compiled, *_ = compiler_for(game, ladder, tmp_path, shared, EARLY_BASE).build(tagged_plan())
    assert early_levels(compiled, game, "Chaos Orb") == ["on_the_way"] * 4
    assert early_levels(compiled, game, "Regal Orb") == ["notable"] * 4
    # The mapping hide list applies in maps.
    assert early_levels(compiled, game, "Gnawed Rib") == ["wanted", "hidden", "hidden", "hidden"]


def test_early_league_is_a_boolean_and_a_profile_can_override_it(early_game, ladder, tmp_path):  # noqa: F811
    with pytest.raises(FilterError, match="early_league"):
        loot_policy.validate_shared_policy({"early_league": "yes"})
    plan = tagged_plan()
    plan["policy"]["overrides"] = {**plan["policy"].get("overrides", {}), "early_league": False}
    compiled, *_ = compiler_for(early_game, ladder, tmp_path, loot_policy.default_shared_policy(), EARLY_BASE).build(plan)
    assert early_levels(compiled, early_game, "Orb of Augmentation") == ["hidden"] * 4


def test_compiling_never_looks_up_prices(game, ladder, tmp_path, monkeypatch):  # noqa: F811
    def refuse(*args, **kwargs):
        raise AssertionError("compiling a filter used a price source")

    for module, name in ((economy, "prices"), (economy, "stash_unique_prices"), (economy, "select"),
                         (economy_snapshots, "recent_good_prices"), (urllib.request, "urlopen")):
        monkeypatch.setattr(module, name, refuse)
    compiler = compiler_for(game, ladder, tmp_path)
    plan = tagged_plan()
    compiler.compile_built(plan, compiler.build(plan, write=True), mapping_coverage=False)
    # A hand-written rule saved with a price by an older version is left out, not priced.
    legacy = {"name": "Legacy", "rules": [{"name": "cheap", "price": {"max": 1, "unit": "exalted"}, "action": "hide"}]}
    report = compiler.compile(legacy, write=False)
    assert any("cheap" in warning for warning in report["warnings"])


@pytest.mark.parametrize("floor, level", [
    ({"value": 0, "unit": "exalted"}, None), ({"value": 0.05, "unit": "exalted"}, None),
    ({"value": 0.2, "unit": "exalted"}, "notable"), ({"value": 1, "unit": "exalted"}, "notable"),
    ({"value": 1.5, "unit": "exalted"}, "detour"), ({"value": 3, "unit": "exalted"}, "detour"),
    ({"value": 6, "unit": "exalted"}, "valuable"), ({"value": 40, "unit": "exalted"}, "wanted"),
    ({"value": 2, "unit": "divine"}, None), ("nonsense", None),
])
def test_old_exalted_floors_become_levels(floor, level):
    assert loot_policy.level_for_floor(floor) == level


def test_old_price_settings_load_convert_and_are_backed_up_before_saving(tmp_path):
    worth = {"value": 1, "unit": "divine"}
    old = {
        "confidence": {"min_volume": 2}, "price_refresh": {"margin_percent": 5},
        "campaign": {"currency": {"ladder": [{"at": {"value": 0, "unit": "exalted"}, "tier": "on_the_way"}],
                                  "hide_below": {"value": 0, "unit": "exalted"}}},
        "mapping": {"uniques": {"detour_at": worth}, "currency": {"hide": {"bases": ["Scroll of Wisdom"]}},
                    "bands": [{"from": start, **({"to": end} if end else {}), "overrides": {
                        "currency": {"hide_below": {"value": floor, "unit": "exalted"}, "quality_never_hide": True},
                        "fragments": {"hide_below": {"value": floor, "unit": "exalted"}}}}
                              for (start, end), floor in (((5, 11), 0.05), ((11, 15), 1), ((15, 16), 2), ((16, None), 40))]},
        "chance_bases": {"detour_at": worth, "on_the_way_at": worth},
        "gems": {"lineage_wanted_at": worth, "min_gem_level": 18},
        "relics": {"unique_detour_at": worth},
        "unidentified": {"rules": [{"item_tier": 5, "tier": "wanted", "rarities": ["Magic"]}]},
    }
    plans = PlanStore(tmp_path)
    source = tmp_path / PlanStore.SHARED_FILE
    source.write_text(json.dumps(old), encoding="utf-8")
    shared = plans.shared_policy()
    assert [band["overrides"] for band in shared["mapping"]["bands"]] == [
        {"hide_below": level} for level in ("quiet", "notable", "detour", "wanted")]
    # The other settings stay.
    assert shared["mapping"]["currency"]["hide"]["bases"] == ["Scroll of Wisdom"]
    assert shared["gems"] == {"min_gem_level": 18}
    assert shared["unidentified"]["rules"] == old["unidentified"]["rules"]
    notes = " ".join(plans.migration_notes)
    for key in ("confidence", "price_refresh", "campaign.currency.ladder", "mapping.uniques", "lineage_wanted_at",
                "unique_detour_at", "chance_bases.detour_at", "mapping.bands[2].overrides.currency.hide_below"):
        assert key in notes, key
    # Saving drops the old keys, after a stamped copy of the file is kept next to it.
    plans.save_shared_policy({"signals_from": "detour"})
    backups = list(tmp_path.glob(PlanStore.SHARED_FILE + ".*.bak"))
    assert len(backups) == 1 and json.loads(backups[0].read_text(encoding="utf-8")) == old
    saved = json.loads(source.read_text(encoding="utf-8"))
    assert "confidence" not in saved and saved["signals_from"] == "detour"
    assert PlanStore(tmp_path).shared_policy()["mapping"]["bands"] == shared["mapping"]["bands"]
    # The next save has nothing left to drop and keeps no further copy.
    reloaded = PlanStore(tmp_path)
    reloaded.shared_policy()
    assert reloaded.migration_notes == []
    reloaded.save_shared_policy({"signals_from": "wanted"})
    assert len(list(tmp_path.glob(PlanStore.SHARED_FILE + ".*.bak"))) == 1


def test_jewellery_levels_share_the_signal_setting(stash_repoe, ladder):  # noqa: F811
    game = GameItems(stash_repoe)

    def jewellery(signals_from):
        shared = {**loot_policy.default_shared_policy(), "signals_from": signals_from}
        effective = loot_policy.effective_policy(loot_policy.storm_caster_policy(), shared)
        return [rule for rule in loot_policy.rules_for(effective, Milestones(ladder).level, catalogue=lambda: [], game=game)
                if rule["name"].startswith("policy-jewellery-")]

    def count(rule):
        return rule["match"]["HasExplicitMod"]["values"][0] if "HasExplicitMod" in rule["match"] else None

    def signals(rule):
        return {"PlayAlertSound", "PlayEffect", "MinimapIcon"} <= rule["style"].keys()

    rules = jewellery("wanted")
    by_tier = {}
    for rule in rules:
        by_tier.setdefault(rule["tier"], []).append(rule)
    # Three wanted mods are wanted and carry the route signals; two are a detour and carry none.
    assert by_tier["wanted"] and all(signals(rule) for rule in by_tier["wanted"])
    two = [rule for rule in by_tier["detour"] if count(rule) == 2]
    assert two and not any(signals(rule) for rule in two)
    # A chase mod alone makes the item top, with the top look and signals.
    chase = [rule for rule in by_tier["top"] if count(rule) == 1]
    assert chase and all(rule["style"]["MinimapIcon"] == styles.TOP_STYLE["MinimapIcon"] for rule in chase)
    # With signals from detour, the two-mod rule gets them too.
    detour = [rule for rule in jewellery("detour") if rule["tier"] == "detour" and count(rule) == 2]
    assert detour and all(signals(rule) for rule in detour)
    # Breach rings and amulets are wanted whatever their mods; every ring tier of the chase mods counts.
    defaults = loot_policy.default_shared_policy()["jewellery"]
    assert all(defaults["bases"][name] == "wanted" for name in loot_policy.BREACH_JEWELLERY)
    assert {name for name in loot_policy.BREACH_JEWELLERY if "Amulet" in name} == {
        "Lament Amulet", "Portent Amulet", "Absent Amulet", "Corona Amulet"}
    assert all(entry["min_tier"] == 1 for entry in defaults["wanted_mods"]
               if entry["class"] == "Rings" and entry.get("chase"))


RED = "255 0 0"


def red_or_star(style: dict) -> list[str]:
    """The parts of a look that are kept for top drops: red text, border, fill or beam, or a star."""
    found = [key for key in ("SetTextColor", "SetBorderColor", "SetBackgroundColor")
             if " ".join(str(style.get(key, "")).split()[:3]) == RED]
    if str(style.get("PlayEffect", "")).split()[:1] == ["Red"]:
        found.append("PlayEffect")
    if {"Red", "Star"} & set(str(style.get("MinimapIcon", "")).split()):
        found.append("MinimapIcon")
    return found


def test_red_and_the_star_are_only_for_top(game, ladder, tmp_path):  # noqa: F811
    assert red_or_star(styles.TOP_STYLE) and red_or_star(styles.exceptional_style())
    for category, palette in styles.CATEGORIES.items():
        assert palette["colour"] != "Red" and palette["shape"] != "Star", category
        for level in styles.LEVEL_NAMES[:-1]:
            for rarity in styles.RARITY_COLOURS:
                for signals_from in styles.SIGNAL_LEVELS:
                    style = styles.filter_style(category, level, rarity, signals_from)
                    assert not red_or_star(style), (category, level, rarity, signals_from, style)
    # Generated rules below top, with every setting that adds rules switched on.
    shared = {**loot_policy.default_shared_policy(), "signals_from": "on_the_way"}
    shared["mapping"] = {**shared["mapping"], "magic_tiers": [3], "rare_tiers": [5], "exceptional": True}
    effective = loot_policy.effective_policy(loot_policy.storm_caster_policy(), shared)
    rules = loot_policy.rules_for(effective, Milestones(ladder).level, catalogue=lambda: [], game=game)
    shown = [rule for rule in rules if rule["action"] != "hide"]
    assert any(rule["tier"] == "top" for rule in shown) and any(rule["tier"] != "top" for rule in shown)
    for rule in shown:
        assert bool(red_or_star(rule["style"])) == (rule["tier"] == "top"), (rule["name"], rule["style"])
    # Restyled NeverSink blocks below top lose any red or star they had.
    built = compiler_for(game, ladder, tmp_path, {**settled_league(), "signals_from": "on_the_way"}).build(tagged_plan())[0]
    restyled = [block for block in built.blocks if "poe2-agent: " in (block.comment or "") and block.visibility == "Show"]
    assert restyled
    for block in restyled:
        level = (block.comment or "").rsplit(" ", 1)[-1]
        style = {key: " ".join(values) for key, values in block.style().items()}
        assert bool(red_or_star(style)) == (level == "top"), (block.comment, style)


def test_each_level_has_its_own_construction():
    grey, navy, white, black = "55 55 60 255", "28 40 115 255", "255 255 255 255", "0 0 0 255"
    colour = styles.CATEGORIES["currency"]["text"]
    currency = {level: styles.filter_style("currency", level) for level in styles.LEVEL_NAMES[2:]}
    assert currency == {
        "on_the_way": {"SetFontSize": "32", "SetTextColor": colour},
        "notable": {"SetFontSize": "35", "SetTextColor": colour, "SetBorderColor": colour},
        "detour": {"SetFontSize": "38", "SetTextColor": colour, "SetBorderColor": colour, "SetBackgroundColor": grey},
        "valuable": {"SetFontSize": "42", "SetTextColor": colour, "SetBorderColor": colour, "SetBackgroundColor": navy,
                     "PlayEffect": "Yellow Temp"},
        "wanted": {"SetFontSize": "45", "SetTextColor": black, "SetBorderColor": white, "SetBackgroundColor": colour,
                   "PlayEffect": "Yellow", "MinimapIcon": "1 Yellow Circle", "PlayAlertSound": "2 250"},
        "top": styles.TOP_STYLE,
    }
    # Gear: the rarity's colour as text, the type's border, and a wanted fill in the rarity's colour.
    rare, border = styles.RARITY_COLOURS["Rare"], styles.CATEGORIES["wanted_gear"]["border"]
    gear = {level: styles.filter_style("wanted_gear", level, "Rare") for level in styles.LEVEL_NAMES[2:]}
    assert gear == {
        "on_the_way": {"SetFontSize": "32", "SetTextColor": rare},
        "notable": {"SetFontSize": "35", "SetTextColor": rare, "SetBorderColor": border},
        "detour": {"SetFontSize": "38", "SetTextColor": rare, "SetBorderColor": border, "SetBackgroundColor": grey},
        "valuable": {"SetFontSize": "42", "SetTextColor": rare, "SetBorderColor": border, "SetBackgroundColor": navy,
                     "PlayEffect": "Green Temp"},
        "wanted": {"SetFontSize": "45", "SetTextColor": black, "SetBorderColor": border, "SetBackgroundColor": rare,
                   "PlayEffect": "Green", "MinimapIcon": "1 Green Kite", "PlayAlertSound": "9 250"},
        "top": styles.TOP_STYLE,
    }
    # Below wanted, signals_from adds a smaller icon and a quieter type sound; the short beam gives way
    # to the lasting one.
    assert styles.filter_style("currency", "notable", signals_from="on_the_way") == {
        **currency["notable"], "PlayEffect": "Yellow", "MinimapIcon": "2 Yellow Circle", "PlayAlertSound": "2 180"}
    assert styles.filter_style("currency", "valuable", signals_from="valuable")["PlayEffect"] == "Yellow"
    # With signals only for top drops, wanted keeps its fill but has no beam, icon or sound.
    assert styles.filter_style("currency", "wanted", signals_from="top") == {
        key: value for key, value in currency["wanted"].items() if key not in ("PlayEffect", "MinimapIcon", "PlayAlertSound")}


def test_type_sounds():
    expected = {"currency": 2, "sagas": 5, "ritual": 5, "delirium": 5, "breach": 5, "expedition": 5, "abyss": 5,
                "socketables": 8, "fragments": 8, "gems": 7, "unique": 3, "wanted_gear": 9, "crafting_bases": 9,
                "high_tier_or_exceptional": 9, "salvage": 9, "waystones": 10, "tablets": 10, "relics": 10,
                "jewels": 12, "flasks_and_charms": 4}
    assert {name: palette.get("sound") for name, palette in styles.CATEGORIES.items() if name != "quest"} == expected
    for name, sound in expected.items():
        assert styles.filter_style(name, "wanted", "Rare")["PlayAlertSound"] == f"{sound} 250", name
        assert styles.filter_style(name, "detour", signals_from="detour")["PlayAlertSound"] == f"{sound} 200", name
    # Sound 6 is the top sound; quest items keep theirs.
    assert styles.TOP_STYLE["PlayAlertSound"] == "6 300" and 6 not in expected.values()
    assert styles.filter_style("quest", "detour")["PlayAlertSound"] == "3 300"


def test_extra_socket_gear_has_the_neversink_look(ladder):  # noqa: F811
    from poe2agent.loot_policy_bases import exceptional_rules

    look = {"SetFontSize": "45", "SetTextColor": "125 255 89 255", "SetBorderColor": "125 255 89 255",
            "SetBackgroundColor": "0 50 0 255", "PlayEffect": "Red", "MinimapIcon": "0 Red Star",
            "PlayAlertSound": "6 300"}
    assert styles.exceptional_style() == look and not styles.style_problems(look)
    sockets = exceptional_rules()
    assert sockets and all(rule["tier"] == "top" and rule["style"] == look for rule in sockets)
    shared = {**loot_policy.default_shared_policy(), "signals_from": "detour"}
    shared["mapping"] = {**shared["mapping"], "exceptional": True}
    effective = loot_policy.effective_policy(loot_policy.storm_caster_policy(), shared)
    rules = loot_policy.rules_for(effective, Milestones(ladder).level, catalogue=lambda: [])
    socket_rules = [rule for rule in rules if rule["name"].startswith("policy-exceptional-sockets-")]
    assert socket_rules and all(rule["style"] == look for rule in socket_rules)
    # More than 20% quality is not a top drop and keeps the ordinary look of its level.
    quality = [rule for rule in rules if "exceptional-quality-" in rule["name"]]
    assert quality and all(rule["style"] == styles.filter_style(rule["category"], rule["tier"], rule["rarity"], "detour")
                           for rule in quality)
    # A compiled filter shows a Rare bow with an extra socket in that look.
    compiled = Filter(blocks=[block for _, block in loot_policy.decision_blocks(rules)])
    bow = FilterItem("Bows", "Basic Bow", rarity="Rare", sockets=3, area_level=70)
    result = evaluate(compiled, bow)
    assert result["shown"] and result["style"] == look


def test_style_legend_comes_from_the_styles():
    legend = styles.style_ladder("detour")["legend"]
    assert [row["level"] for row in legend["ladder"]] == list(styles.LEVEL_NAMES[2:])
    assert all(row["style"] == styles.filter_style(legend["type"], row["level"], signals_from="detour")
               for row in legend["ladder"])
    plain = [name for name, palette in styles.CATEGORIES.items() if not palette.get("gear") and name != "quest"]
    assert [row["type"] for row in legend["types"]] == plain
    assert all(row["style"]["SetBackgroundColor"] == styles.CATEGORIES[row["type"]]["text"] for row in legend["types"])
    labels = [row["label"] for row in legend["gear"]]
    assert labels == ["Normal gear", "Magic gear", "Rare gear", "Crafting base", "Wanted gear",
                      "Top: unidentified tier 5", "Top: extra socket"]
    assert [row["style"] for row in legend["gear"][-2:]] == [styles.TOP_STYLE, styles.exceptional_style()]
    assert "Detour (C)" in legend["key"] and "Red and the star are only for top drops" in legend["key"]
