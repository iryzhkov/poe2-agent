"""The colour language of generated rules: type by hue, value by intensity, valid Path of Exile 2 values."""

import copy
import json
import os
import time
from importlib.resources import files
from pathlib import Path

import pytest
import yaml

from poe2agent import economy, loot_policy, loot_policy_styles as styles
from poe2agent.filter_store import FilterStore, GameItems, Milestones, PlanCompiler, new_plan
from poe2agent.filters import ACTIONS, Filter, FilterItem, evaluate
from poe2agent.loot_policy_search import compare_policy
from test_filters import ladder  # noqa: F401
from test_loot_policy import _sample

T15 = loot_policy.WAYSTONE_TIER_OFFSET + 15
EXALTED_PER_DIVINE = 530
# Exchange category and worth in Exalted Orbs, close to Runes of Aldur prices.
PRICES = {
    "Armourer's Scrap": ("Currency", 4), "Chaos Orb": ("Currency", 67), "Medved's Saga": ("Expedition", 31),
    "Aldur's Saga": ("Expedition", 26000), "Omen of Light": ("Ritual", 3900), "Breach Splinter": ("Breach", 0.5),
    "Distilled Isolation": ("Delirium", 2.5), "Gnawed Jawbone": ("Abyss", 12), "Iron Rune": ("Runes", 1),
    "Orb of Augmentation": ("Currency", 0.19),
}
CLASSES = {"Medved's Saga": "Omen", "Aldur's Saga": "Omen", "Omen of Light": "Omen", "Iron Rune": "SoulCore"}
CLASS_NAMES = {"StackableCurrency": "Stackable Currency", "Omen": "Omen", "SoulCore": "Augment"}


@pytest.fixture
def game(tmp_path: Path) -> GameItems:
    repoe = tmp_path / "repoe"
    repoe.mkdir()
    bases = {name: {"name": name, "item_class": CLASSES.get(name, "StackableCurrency"), "drop_level": 1,
                    "release_state": "released", "inventory_width": 1, "inventory_height": 1}
             for name in [*PRICES, "Divine Orb"]}
    (repoe / "base_items.json").write_text(json.dumps(bases))
    (repoe / "item_classes.json").write_text(json.dumps({key: {"name": name} for key, name in CLASS_NAMES.items()}))
    return GameItems(repoe)


def snapshot() -> dict:
    items = {name: {"name": name, "category": category, "exalted": value, "divine": value / EXALTED_PER_DIVINE,
                    "volume": 1000} for name, (category, value) in PRICES.items()}
    return {"league": "Fixture", "fetched": "2026-12-01T00:00:00Z", "items": items}


def compiler_for(game, ladder, tmp_path, shared=None):  # noqa: F811
    return PlanCompiler(FilterStore(tmp_path, game), ladder, lambda _: snapshot(),
                        shared or loot_policy.default_shared_policy(), history_source=lambda *args, **kwargs: {},
                        unique_source=lambda: [], stash_price_source=lambda *args: {})


def item(game, name, area=T15) -> FilterItem:
    return FilterItem(game.base(name)["itemClass"], name, area_level=area)


def test_every_generated_style_is_valid_path_of_exile_2_syntax():
    styles_seen = [styles.TOP_STYLE, *styles.style_ladder()["samples"].values()]
    for category in styles.CATEGORIES:
        for level in styles.LEVELS:
            for rarity in styles.RARITY_COLOURS:
                styles_seen.append(styles.filter_style(category, level, rarity))
    for style in styles_seen:
        assert not styles.style_problems(style), style
        assert set(style) <= ACTIONS | {"DisableDropSound"}
    for bad in ({"PlayEffect": "Gold"}, {"PlayEffect": "Red Short"}, {"MinimapIcon": "3 Red Star"},
                {"MinimapIcon": "0 Gold Star"}, {"MinimapIcon": "0 Red Heart"}, {"SetTextColor": "256 0 0"},
                {"SetBorderColor": "1 2"}, {"PlayAlertSound": "17 300"}, {"PlayAlertSound": "6 301"},
                {"SetFontSize": "46"}, {"SetFontSize": "0"}, {"Minimal": ""}):
        assert styles.style_problems(bad), bad


def test_value_levels_look_different_and_only_route_levels_carry_markers():
    shown = [level for level in styles.LEVELS if level != "hidden"]
    for category, palette in styles.CATEGORIES.items():
        if category == "quest":
            continue
        looks = [styles.filter_style(category, level) for level in shown]
        assert len({json.dumps(look, sort_keys=True) for look in looks}) == len(shown), category
        for level, look in zip(shown, looks):
            route = level in ("wanted", "top")
            assert ("MinimapIcon" in look) == (route and ("colour" in palette or level == "top")), (category, level)
            assert ("PlayEffect" in look) == ("MinimapIcon" in look), (category, level)
            # A sound always comes with the minimap icon; only quiet also drops the game's drop sound.
            assert ("PlayAlertSound" in look) == route, (category, level)
            assert ("DisableDropSound" in look) == (level == "quiet"), (category, level)
    currency = {level: styles.filter_style("currency", level) for level in shown}
    # Like NeverSink's currency tiers: the background grows stronger with value.
    assert "SetBackgroundColor" not in currency["on_the_way"]
    assert [currency[level]["SetBackgroundColor"] for level in ("notable", "detour", "valuable", "wanted")] == [
        "250 180 172 255", "248 142 131 255", "245 105 90 255", "245 105 90 255"]
    assert currency["wanted"]["SetTextColor"] == "255 255 255 255"
    assert currency["valuable"]["SetTextColor"] == "0 0 0 255"
    assert currency["top"] == styles.TOP_STYLE


@pytest.mark.parametrize("item_class, name, category, expected", [
    ("Omen", "Medved's Saga", "Expedition", "sagas"),
    ("Omen", "Uhtred's Saga", None, "sagas"),
    ("Omen", "Omen of Light", "Ritual", "ritual"),
    ("Stackable Currency", "Distilled Isolation", None, "delirium"),
    ("Stackable Currency", "Breach Splinter", None, "breach"),
    ("Stackable Currency", "Gnawed Jawbone", None, "abyss"),
    ("Stackable Currency", "Broken Circle Artifact", None, "expedition"),
    ("Stackable Currency", "Simulacrum Splinter", None, "delirium"),
    ("Stackable Currency", "Crescent Splinter", None, "fragments"),
    ("Augment", "Iron Rune", None, "socketables"),
    ("Stackable Currency", "Chaos Orb", "Currency", "currency"),
    ("Stackable Currency", "Essence of Ice", "Essences", "currency"),
])
def test_item_types(item_class, name, category, expected):
    assert styles.item_category(item_class, name, category) == expected


def _shipped_loot_types() -> dict:
    return yaml.safe_load(files("poe2agent").joinpath("data", "loot_types.yaml").read_text(encoding="utf-8"))


def test_loot_types_file_is_valid_and_feeds_the_module():
    data = _shipped_loot_types()
    assert styles.load_loot_types(yaml.safe_dump(data, sort_keys=False)) == data
    assert styles.CATEGORIES == data["types"] and styles.LEVELS == data["levels"]
    assert styles.SOCKETABLE_CLASSES == ("Augment", "Delve Socketable Currency", "Delve Stackable Socketable Currency")
    assert styles.FRAGMENT_CLASSES == ("Map Fragments", "Misc Map Items", "Vault Keys", "Breachstones")


@pytest.mark.parametrize("change, expected", [
    # Keys filter_style() needs for the kind of type.
    (lambda d: d["types"]["sagas"].pop("background"), "types.sagas.background is missing"),
    (lambda d: d["types"]["sagas"].pop("text"), "types.sagas.text is missing"),
    (lambda d: d["types"]["salvage"].pop("background"), "types.salvage.background is missing"),
    (lambda d: d["types"]["salvage"].pop("border"), "types.salvage.border is missing"),
    (lambda d: d["types"]["quest"].pop("text"), "types.quest.text is missing"),
    (lambda d: d["levels"]["wanted"].pop("sound"), "levels.wanted.sound is missing"),
    (lambda d: d["levels"]["quiet"].pop("font"), "levels.quiet.font is missing"),
    # Wrong types.
    (lambda d: d["types"]["currency"].update(background=[245, 105, 90, 255]), "types.currency.background must be a colour"),
    (lambda d: d["types"]["currency"].update(colour=["Yellow"]), "types.currency.colour must be one of"),
    (lambda d: d["types"].update(currency=None), "types.currency must be a mapping"),
    (lambda d: d.update(types=[]), "types must be a mapping"),
    (lambda d: d["levels"]["wanted"].update(font="44"), "levels.wanted.font must be a number"),
    (lambda d: d["levels"]["wanted"].update(volume=[240]), "levels.wanted.volume must be a number"),
    (lambda d: d["levels"].update(wanted=5), "levels.wanted must be a mapping"),
    (lambda d: d["rarity_colours"].update(Rare=255), "rarity_colours.Rare must be a colour"),
    (lambda d: d["top_style"].update(SetTextColor=[255, 0, 0]), "top_style.SetTextColor"),
    (lambda d: d.update(top_dark={}), "top_dark must be a colour"),
    (lambda d: d["classification"].update(default=["currency"]), "classification.default must name a type"),
    (lambda d: d["classification"].update(rules={}), "classification.rules must be a list"),
    (lambda d: d["classification"]["rules"].insert(0, {"type": ["breach"], "names": ["X"]}),
     "classification.rules[0].type must name a type"),
    (lambda d: d["classification"]["rules"].insert(0, {"type": "breach", "names": "X"}),
     "classification.rules[0].names must be a list"),
    (lambda d: d["classification"]["rules"].insert(0, {"economy_category": {"Breach": ["breach"]}}),
     "classification.rules[0].economy_category.Breach must name a type"),
    # Unknown keys and flags that are not booleans.
    (lambda d: d.update(level={}), "level is not a known key"),
    (lambda d: d["levels"]["wanted"].update(colour="Red"), "levels.wanted.colour is not a known key"),
    (lambda d: d["rarity_colours"].update(Currency="1 2 3"), "rarity_colours.Currency is not a known key"),
    (lambda d: d["top_style"].update(FontSize=45), "top_style.FontSize"),
    (lambda d: d["types"]["sagas"].update(icon="Star"), "types.sagas.icon is not a known key"),
    (lambda d: d["classification"].update(defualt="currency"), "classification.defualt is not a known key"),
    (lambda d: d["types"]["salvage"].update(gear="false"), "types.salvage.gear must be true or false"),
    # Values the game refuses, and types that could not be told apart.
    (lambda d: d["types"]["sagas"].update(colour="Gold"), "types.sagas.colour must be one of"),
    (lambda d: d["types"]["sagas"].update(colour="Pink", shape="Moon"), "same colour and shape as types.sagas"),
    (lambda d: d["types"]["sagas"].update(background=d["types"]["currency"]["background"]),
     "types.sagas.background is the same"),
    (lambda d: d["types"]["sagas"].update(text="256 0 0 255"), "types.sagas.text"),
    (lambda d: d["levels"]["wanted"].update(font=60), "levels.wanted.font"),
    (lambda d: d["levels"]["wanted"].update(sound=17), "levels.wanted.sound"),
    (lambda d: d["levels"].pop("notable"), "levels must list exactly"),
    (lambda d: d["types"].pop("currency"), "types.currency is missing"),
    (lambda d: d["classification"]["rules"].append({"type": "nothing", "names": ["X"]}), "type must name a type"),
    (lambda d: d["classification"]["rules"].append({"type": "breach", "name_contains": ["X"]}),
     "name_contains is not a known key"),
    (lambda d: d["classification"]["rules"].append({"type": "breach"}), "needs a condition"),
    (lambda d: d["top_style"].update(PlayEffect="Gold"), "top_style.PlayEffect"),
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
    assert styles.item_category("Stackable Currency", "Chaos Orb", "Currency") == "breach"
    monkeypatch.setitem(styles.CLASSIFICATION, "default", "abyss")
    assert styles.item_category("Stackable Currency", "Exalted Orb", None) == "abyss"


def test_compiled_filter_shows_type_by_hue_and_value_by_intensity(game, ladder, tmp_path):  # noqa: F811
    compiler = compiler_for(game, ladder, tmp_path)
    plan = new_plan("Colours", "storm-caster")
    built = compiler.build(plan)
    compiled = built[0]
    # Hiding cheap currency under the floor is intended, so the safety probe does not warn about it.
    assert not evaluate(compiled, item(game, "Orb of Augmentation"))["shown"]
    report = compiler.compile_built(plan, built)
    assert not report["errors"]
    assert not [warning for warning in report["warnings"] if "Orb of Augmentation" in warning], report["warnings"]
    expected = {
        # NeverSink's cutoffs: notable (D) at 0.2, detour (C) 1.5, valuable (B) 6 and wanted (A) 40
        # Exalted Orbs, top at a Divine Orb. The T15 floor of 2 Exalted Orbs hides cheaper drops.
        "Armourer's Scrap": ("currency", "detour"), "Medved's Saga": ("sagas", "valuable"),
        "Chaos Orb": ("currency", "wanted"), "Distilled Isolation": ("delirium", "detour"),
        "Gnawed Jawbone": ("abyss", "valuable"), "Aldur's Saga": (None, "top"), "Omen of Light": (None, "top"),
    }
    for name, (category, level) in expected.items():
        result = evaluate(compiled, item(game, name))
        assert result["shown"], name
        want = styles.TOP_STYLE if level == "top" else styles.filter_style(category, level)
        assert result["style"] == want, name
    # A Saga no longer looks like currency of the same worth.
    saga = evaluate(compiled, item(game, "Medved's Saga"))["style"]
    orb = styles.filter_style("currency", "valuable")
    assert saga["SetBackgroundColor"] != orb["SetBackgroundColor"]
    assert styles.filter_style("sagas", "wanted")["MinimapIcon"] != styles.filter_style("currency", "wanted")["MinimapIcon"]
    # The Saga is worth more than the Scrap, so it is larger and on a stronger background. Neither
    # is worth a route change, so neither sounds an alert or shows a minimap icon.
    scrap = evaluate(compiled, item(game, "Armourer's Scrap"))["style"]
    assert int(saga["SetFontSize"]) > int(scrap["SetFontSize"])
    assert not {"PlayAlertSound", "MinimapIcon"} & (saga.keys() | scrap.keys())
    # Below the T15 floor of 2 Exalted Orbs a live price hides the drop.
    assert not evaluate(compiled, item(game, "Breach Splinter"))["shown"]
    # At Waystone Tier 6 the floor is 0.05 Exalted Orbs and the same splinter is notable.
    splinter = evaluate(compiled, item(game, "Breach Splinter", loot_policy.WAYSTONE_TIER_OFFSET + 6))
    assert splinter["style"] == styles.filter_style("breach", "notable")
    # Socketables stay at least on the way in maps.
    assert evaluate(compiled, item(game, "Iron Rune"))["shown"]
    for block in Filter.parse(compiled.render()).blocks:
        if (block.comment or "").startswith("poe2-agent rule:"):
            style = {keyword: " ".join(values) for keyword, values in block.style().items()}
            assert not styles.style_problems(style), (block.comment, style)
    samples = [_sample(item(game, name)) for name in PRICES]
    rows = compare_policy(plan, compiler, samples)
    assert not [row for row in rows if "filter" in row["disagreements"]], rows


def test_stale_quotes_set_levels_but_never_hide(game, ladder, tmp_path):  # noqa: F811
    stale = {**snapshot(), "cacheStatus": {"Currency": "stale"}}
    compiler = PlanCompiler(FilterStore(tmp_path, game), ladder, lambda _: stale, loot_policy.default_shared_policy(),
                            history_source=lambda *args, **kwargs: {}, unique_source=lambda: [],
                            stash_price_source=lambda *args: {})
    plan = new_plan("Stale", "storm-caster")
    compiled, *_ = compiler.build(plan)
    assert compiler.policy_prices["Orb of Augmentation"]["source"] == "stale"
    # 0.19 Exalted Orbs is under the T15 floor, but an expired quote cannot hide the drop.
    assert evaluate(compiled, item(game, "Orb of Augmentation"))["shown"]
    # A stale quote above the floor still takes its level.
    assert evaluate(compiled, item(game, "Chaos Orb"))["style"] == styles.filter_style("currency", "wanted")
    # Categories whose cache is fresh still hide under the floor.
    assert compiler.policy_prices["Breach Splinter"]["source"] == "live"
    assert not evaluate(compiled, item(game, "Breach Splinter"))["shown"]
    rows = compare_policy(plan, compiler, [_sample(item(game, name)) for name in PRICES])
    assert not [row for row in rows if "filter" in row["disagreements"]], rows


def test_network_failure_fallback_quotes_are_stale(monkeypatch, game, ladder, tmp_path):  # noqa: F811
    cache = economy._cache_dir()
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / economy.overview_cache_name("Fixture", "Currency")
    path.write_text(json.dumps({"core": {"rates": {"exalted": 530}},
                                "items": [{"id": "a", "name": "Orb of Augmentation"}],
                                "lines": [{"id": "a", "primaryValue": 0.0004, "volumePrimaryValue": 10}]}))
    expired = time.time() - 10 * economy.CACHE_SECONDS
    os.utime(path, (expired, expired))

    def unreachable(*args, **kwargs):
        raise OSError("network is unreachable")

    monkeypatch.setattr(economy.urllib.request, "urlopen", unreachable)
    # A refreshing compile asks poe.ninja, fails and falls back to the expired copy.
    snapshot = economy.prices("Fixture", types=["Currency"])
    assert snapshot["cacheStatus"] == {"Currency": "stale"}
    compiler = PlanCompiler(FilterStore(tmp_path, game), ladder, history_source=lambda *args, **kwargs: {})
    readings = compiler._policy_prices(snapshot, Filter(), loot_policy.PRICE_CONFIDENCE)
    assert readings["Orb of Augmentation"]["source"] == "stale"
    below = {"max": 2, "unit": "exalted", "live_only": True}
    assert not loot_policy.price_matches(below, readings["Orb of Augmentation"], "Orb of Augmentation")


def test_campaign_sagas_and_omens_have_their_own_colours(game, ladder, tmp_path):  # noqa: F811
    rules = loot_policy.rules_for(loot_policy.effective_policy(loot_policy.storm_caster_policy(),
                                                               loot_policy.default_shared_policy()),
                                  Milestones(ladder).level, catalogue=lambda: [], game=game)
    materials = {rule["name"]: rule for rule in rules if rule["name"].startswith("policy-campaign-materials-")}
    assert list(materials) == [f"policy-campaign-materials-{name}" for name in
                               ("sagas", "ritual", "socketables", "currency")]
    decisions = loot_policy.decision_blocks(list(materials.values()))
    saga = loot_policy.policy_decision(decisions, FilterItem("Omen", "Medved's Saga", area_level=30))
    omen = loot_policy.policy_decision(decisions, FilterItem("Omen", "Omen of Light", area_level=30))
    assert saga["category"] == "sagas" and omen["category"] == "ritual"
    assert saga["style"] != omen["style"]


def test_old_default_ladders_migrate_to_the_value_levels():
    def legacy(steps):
        return loot_policy._legacy_ladder(steps)

    saved = {"campaign": {"currency": legacy((0, 0.05))}, "mapping": {"bands": [
        {"from": 5, "to": 11, "overrides": {"currency": legacy((0.05, 0.15))}},
        {"from": 11, "to": 15, "overrides": {"currency": legacy((1, 2))}},
        {"from": 15, "to": 16, "overrides": {"currency": legacy((2, 3))}},
        {"from": 16, "overrides": {"currency": legacy((3, 5))}},
    ]}}
    changed = copy.deepcopy(saved)
    changed["mapping"]["bands"][2]["overrides"]["currency"] = legacy((2, 4))
    defaults = loot_policy.default_shared_policy()
    migrated = loot_policy.migrate_settings(copy.deepcopy(saved))
    assert migrated["campaign"]["currency"] == defaults["campaign"]["currency"]
    assert migrated["mapping"]["bands"] == defaults["mapping"]["bands"]
    kept = loot_policy.migrate_settings(copy.deepcopy(changed))
    assert kept["mapping"]["bands"] == changed["mapping"]["bands"]
    assert [row["tier"] for row in defaults["campaign"]["currency"]["ladder"]] == [
        "on_the_way", "notable", "detour", "valuable", "wanted"]
    # Bands keep the ladder and only raise the hide floor.
    assert defaults["mapping"]["bands"][2]["overrides"] == {"currency": {"hide_below": {"value": 2, "unit": "exalted"}}}
    loot_policy.validate_shared_policy(loot_policy.merge_shared(defaults, migrated))
