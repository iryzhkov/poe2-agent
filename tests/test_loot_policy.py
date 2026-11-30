"""Compare policy intent, rendered filter blocks and the English stash searches."""

from dataclasses import replace

import pytest

from poe2agent import economy_snapshots, loot_policy, loot_policy_styles, paths
from poe2agent.companion.stage import FilterStage
from poe2agent.filter_store import FilterStore, GameItems, Milestones, PlanCompiler, PlanStore, check_plan, edit_plan, make_item, new_plan
from poe2agent.filters import FilterError, FilterItem, evaluate
from poe2agent.loot_policy_search import PolicySample, compare_policy, compile_policy_searches
from poe2agent.vendor import SEARCH_LIMIT
from test_filters import game, ladder, store  # noqa: F401


def _sample(item, price=None, rarity_text=None):
    lines = [f"Item Class: {item.item_class}", f"Rarity: {rarity_text or item.rarity}", item.base_type]
    if item.quality:
        lines.append(f"Quality: +{item.quality}% (augmented)")
    if item.sockets:
        lines.append("Sockets: " + " ".join(["S"] * item.sockets))
    if item.stack_size > 1:
        lines.append(f"Stack Size: {item.stack_size}/20")
    if item.item_level > 1:
        lines.append(f"Item Level: {item.item_level}")
    if item.unidentified_tier:
        lines.append(f"Unidentified (Tier {item.unidentified_tier})")
    if item.corrupted:
        lines.append("Corrupted")
    return PolicySample(item, lines, price)


def _prices(league):
    items = {
        name: {"name": name, "category": "Currency", "exalted": value, "divine": value / 100, "volume": 100}
        for name, value in (("Orb of Transmutation", 0.049), ("Orb of Augmentation", 0.05), ("Divine Orb", 100))
    }
    return {"league": "Fixture", "fetched": "2026-01-01T00:00:00Z", "items": items}


def test_campaign_invariant(store, ladder, game):
    plan = new_plan("Caster", "storm-caster")
    compiler = PlanCompiler(store, ladder, _prices, loot_policy.default_shared_policy())
    resolve = Milestones(ladder).level
    make = lambda base, **fields: make_item({"base_type": base, **fields}, game=game)  # noqa: E731
    samples = [
        _sample(make("Orb of Transmutation"), 0.049, "Currency"),
        _sample(make("Orb of Augmentation"), 0.05, "Currency"),
        _sample(make("Divine Orb"), 100, "Currency"),
        _sample(make("Gold"), rarity_text="Currency"),
        _sample(FilterItem("Stackable Currency", "Greater Exalted Orb"), rarity_text="Currency"),
        _sample(FilterItem("Stackable Currency", "Armourer's Scrap"), rarity_text="Currency"),
        _sample(make("Uncut Skill Gem"), rarity_text="Currency"),
        _sample(FilterItem("Quest Items", "Quest token")),
        _sample(make("Iron Ring", rarity="Unique", sockets=1)),
        _sample(make("Iron Ring", rarity="Rare"), rarity_text="Rare"),
        _sample(make("Iron Ring", stack_size=2)),
        _sample(make("Iron Ring")),
        _sample(make("Bone Wand", rarity="Magic", area_level=5)),
        _sample(make("Twig Focus", quality=12, area_level=5)),
        _sample(make("Twig Circlet", rarity="Rare", area_level=15)),
        _sample(make("Rusted Cuirass", rarity="Rare", area_level=15)),
        _sample(make("Rusted Cuirass", rarity="Rare", sockets=2, area_level=15)),
        _sample(make("Rusted Cuirass", rarity="Magic", quality=12, area_level=16)),
        _sample(make("Twig Circlet", rarity="Rare", area_level=16, base_evasion=12)),
        _sample(make("Twig Circlet", rarity="Rare", area_level=15, base_evasion=12)),
        _sample(make("Twig Circlet", rarity="Rare", area_level=65)),
    ]
    expected = [
        "keep", "keep", "keep", "keep", "keep", "keep", "keep", "keep", "keep", "sell", "keep", "ignore",
        "keep", "keep", "keep", "sell", "salvage", "salvage", "keep", "sell", None,
    ]
    rows = compare_policy(plan, compiler, samples)
    assert [row["verdict"] for row in rows] == expected
    assert all(row["disagreements"] == [] for row in rows), rows
    assert [row["visibility"] for row in rows[:3]] == ["Show", "Show", "Show"]
    assert [row["filter"]["style"]["SetFontSize"] for row in rows[:3]] == ["26", "42", "45"]
    assert rows[0]["filter"]["style"]["DisableDropSound"] == ""
    assert "PlayEffect" not in rows[0]["filter"]["style"]
    assert rows[4]["filter"]["style"]["SetFontSize"] == "26"
    assert rows[9]["visibility"] == "Minimal" and rows[9]["searchMatches"] == ["sell"]
    assert rows[14]["noOpinion"] == "base-defences"
    assert rows[-1]["noOpinion"] == "base-filter"
    assert all(
        loot_policy.policy_verdict(plan["policy"], sample.item, resolve, price=sample.price) == verdict
        for sample, verdict in zip(samples, expected) if verdict is not None
    )

    cards = compile_policy_searches(plan, compiler, 16)
    assert all(len(regex) <= SEARCH_LIMIT for group in cards["searches"].values() for regex in group)
    assert all(cards["searches"][kind] for kind in ("keep", "salvage", "sell"))


def test_salvage_crafting_windows_and_actions(store, ladder):
    plan = new_plan("Craft", "storm-caster")
    gear = FilterItem("Bows", "Basic Bow", rarity="Rare", quality=10, area_level=16)
    compiler = PlanCompiler(store, ladder, _prices, {})
    campaign = plan["policy"]["campaign"]
    campaign["rares"]["until"] = "act:3"
    campaign["crafting"].update({"from": "act:2", "to": "act:3", "action": "minimal"})
    samples = [_sample(replace(gear, area_level=area)) for area in (15, 16, 32, 33)]
    rows = compare_policy(plan, compiler, samples)
    assert [(row["verdict"], row["visibility"], row["searchMatches"]) for row in rows] == [
        ("sell", "Minimal", ["sell"]),
        ("salvage", "Minimal", ["salvage"]),
        ("salvage", "Minimal", ["salvage"]),
        ("ignore", "Hide", ["ignore"]),
    ]
    assert not any(row["disagreements"] for row in rows)

    campaign["crafting"]["action"] = "hide"
    row, = compare_policy(plan, compiler, samples[1:2])
    assert row["verdict"] == "ignore" and row["searchMatches"] == ["ignore"]
    campaign["crafting"]["action"] = "show"
    row, = compare_policy(plan, compiler, samples[1:2])
    assert row["filter"]["style"]["SetBorderColor"] == "105 135 100 255"
    assert row["searchMatches"] == ["salvage"]


def test_protected_currency_and_explicit_hide(store, ladder, game):
    plan = new_plan("Caster", "storm-caster")
    plan["policy"]["campaign"]["currency"] = {
        "always_show": {"bases": ["Orb of Transmutation"], "level": "on_the_way"},
        "hide": {"bases": ["Orb of Transmutation", "Orb of Augmentation"]},
    }
    compiler = PlanCompiler(store, ladder, _prices, loot_policy.default_shared_policy())
    rows = compare_policy(plan, compiler, [
        _sample(make_item("Orb of Transmutation", game=game), 0.049, "Currency"),
        _sample(make_item("Orb of Augmentation", game=game), 1, "Currency"),
    ])
    pinned, hidden = rows
    assert pinned["verdict"] == "keep" and pinned["filter"]["style"]["SetFontSize"] == "34"
    assert hidden["verdict"] == "ignore" and hidden["filter"]["visibility"] == "Hide"
    assert pinned["searchMatches"] == ["keep"] and hidden["searchMatches"] == ["ignore"]
    assert all(row["noOpinion"] is None and not row["disagreements"] for row in rows)


def test_custom_precedence_and_legacy_compile(store, ladder, game, monkeypatch):
    monkeypatch.setattr("poe2agent.filter_store._now", lambda: "2026-02-01T00:00:00Z")
    rule = {"name": "hide-wands", "action": "hide", "match": {"Class": {"op": "==", "values": ["Wands"]}}}
    legacy = {"name": "Old plan", "rules": [rule]}
    compiler = PlanCompiler(store, ladder, _prices, {})
    built, ranges, _ = compiler.build(legacy)
    assert built.render() == (
        "# Generated by poe2-agent from the filter plan 'Old plan' on 2026-02-01.\n"
        "# Edit the plan and compile again: changes made to this file by hand are lost.\n"
        "# No base filter: items that match no rule are shown.\n\n"
        "# ===== poe2-agent plan rules (checked before the base filter) =====\n"
        "# Rule hide-wands: area level 1 to end\n"
        'Hide # poe2-agent rule: hide-wands\n\tClass == "Wands"\n'
    )
    assert [entry["rule"] for entry in ranges] == [rule]
    assert evaluate(built, make_item("Iron Ring", game=game))["shown"]

    plan = new_plan("Caster", "storm-caster")
    plan["rules"] = [rule]
    report = compiler.compile(plan, write=False)
    assert report["rules"][0]["name"] == "hide-wands"
    assert all(row["generated"] and row["name"].startswith("policy-") for row in report["rules"][1:])
    assert plan["rules"] == [rule]
    rows = compare_policy(plan, compiler, [_sample(make_item("Bone Wand", game=game))])
    assert rows[0]["verdict"] == "keep" and rows[0]["filter"]["visibility"] == "Hide"
    assert rows[0]["customOverride"] and rows[0]["noOpinion"] == "custom-rule"
    assert rows[0]["disagreements"] == []


def test_mapping_schema_shared_bands_and_pending_compiler(store, ladder):
    shared = {
        "campaign": {"currency": {"highlight_at": {"value": 0.05, "unit": "exalted"}}},
        "mapping": {
            "waystones": {"relative_to_current": -1},
            "tablets": {"rarities": ["Magic", "Rare"]},
            "fragments": {"hide_below": {"value": 1, "unit": "exalted"}},
            "uniques": {"detour_at": {"value": 0.1, "unit": "divine"}},
            "magic_tiers": [4, 5],
            "exceptional": True,
            "keep_search": {"entries": {"waystone-quantity": True}, "floors": {"pack-size": 55}},
            "bands": [{"from": 15, "overrides": {
                "currency": {"highlight_at": {"value": 2, "unit": "exalted"}},
                "tablets": {"rarities": ["Rare"]},
            }}],
        },
    }
    profile = {
        "campaign": {},
        "mapping": {"bands": [{"from": 16, "overrides": {
            "crafting_bases": {"bases": ["Acrid Wand"], "min_item_level": 82},
        }}]},
    }
    effective = loot_policy.effective_policy(profile, shared)
    assert effective["mapping"]["currency"] == shared["campaign"]["currency"]
    assert effective["mapping"]["bands"][0]["from"] == 15
    assert effective["mapping"]["bands"][0]["to"] == 16
    assert effective["mapping"]["bands"][1]["overrides"]["tablets"] == {"rarities": ["Rare"]}
    assert effective["mapping"]["bands"][1]["overrides"]["crafting_bases"]["min_item_level"] == 82

    compiler = PlanCompiler(store, ladder, _prices, shared)
    combined = {"name": "All stages", "policy": profile}
    assert any("Mapping policy compilation" in warning for warning in compiler.compile(combined, write=False)["warnings"])
    mapping = {"name": "Maps", "policy": {"mapping": profile["mapping"]}}
    check_plan(mapping)
    with pytest.raises(FilterError, match="mapping loot policy is not yet implemented"):
        compiler.build(mapping)
    examples = [
        FilterItem("Waystones", "Waystone (Tier 15)", area_level=80, waystone_tier=15),
        FilterItem("Precursor Tablets", "Precursor Tablet", rarity="Rare", area_level=80),
        FilterItem("Wands", "Acrid Wand", rarity="Magic", area_level=80, item_level=82, unidentified_tier=5),
    ]
    rows = compare_policy(mapping, compiler, [_sample(item) for item in examples])
    assert all(row["noOpinion"] == "mapping" and row["verdict"] is None for row in rows)


@pytest.mark.parametrize("value, error", [
    ({"campaign": {"currency": {"highlight_at": {"value": float("nan"), "unit": "exalted"}}}}, "nonnegative"),
    ({"campaign": {"offhand": ["Wands"]}}, "offhand"),
    ({"campaign": {"defence": [{"allow": ["armour/quantum"]}]}}, "unknown defence"),
    ({"mapping": {"bands": [{"from": 15, "overrides": {}}, {"from": 16, "overrides": {}}]}}, "without overlap"),
    ({"mapping": {"waystones": {"min_tier": 14, "relative_to_current": -1}}}, "exactly one"),
    ({"mapping": {"magic_tiers": [6]}}, "magic_tiers"),
    ({"mapping": {"keep_search": {"floors": {"waystone-quantity": 9}}}}, "not a policy field"),
])
def test_check_plan_validates_policy(value, error):
    with pytest.raises(FilterError, match=error):
        check_plan({"name": "Invalid", "policy": value})


def test_tier_signals_and_category_accents():
    categories = loot_policy_styles.CATEGORIES
    borders = [values["border"] for values in categories.values()]
    assert len(borders) == len(set(borders))
    shapes = [values["shape"] for category, values in categories.items() if "shape" in values and category != "relics"]
    assert len(shapes) == len(set(shapes)) == 12
    assert categories["relics"]["shape"] == categories["waystones"]["shape"]
    assert "shape" not in categories["salvage"]
    tiers = loot_policy_styles.LEVELS
    assert list(tiers) == ["hidden", "quiet", "on_the_way", "detour", "wanted", "top"]
    assert sorted(tier["font"] for tier in tiers.values()) == [tier["font"] for tier in tiers.values()]
    assert sorted(tier["volume"] for tier in tiers.values()) == [tier["volume"] for tier in tiers.values()]
    assert [tier["size"] for tier in tiers.values() if "size" in tier] == [2, 2, 1, 0]
    for category, colors in categories.items():
        for level in list(tiers)[1:]:
            style = loot_policy_styles.filter_style(category, level, "Rare")
            assert style["SetBorderColor"] == colors["border"]
            assert style["SetTextColor"] == loot_policy_styles.RARITY_COLOURS["Rare"]


def test_confidence_map_bands_and_base_coverage(store, ladder, game):
    shared = loot_policy.default_shared_policy()
    plan = new_plan("With maps", "storm-caster", base="Default")
    prices = _prices(None)
    prices["items"]["Orb of Augmentation"]["volume"] = 1

    def history(league, hours, min_volume):
        assert (league, hours, min_volume) == ("Fixture", 48, 20)
        return {"Orb of Augmentation": {"category": "Currency", "divine": 0.0001, "exalted": 0.01}}

    (store.dir / "Default.filter").write_text('Show\n\tSetFontSize 41\n')
    compiler = PlanCompiler(store, ladder, lambda _: prices, shared, history_source=history)
    samples = [
        _sample(make_item({"base_type": "Orb of Transmutation", "area_level": level}, game=game))
        for level in (64, 69, 70, 74, 75, 79, 80, 82)
    ]
    samples += [
        _sample(make_item({"base_type": "Orb of Augmentation", "area_level": 80}, game=game)),
        _sample(make_item({"base_type": "Divine Orb", "area_level": 82}, game=game)),
        _sample(make_item({"base_type": "Iron Ring", "area_level": 80}, game=game)),
    ]
    rows = compare_policy(plan, compiler, samples)
    assert [row["tier"] for row in rows] == [
        "quiet", "quiet", "hidden", "hidden", "hidden", "hidden", "hidden", "hidden", "quiet", "top", None,
    ]
    assert rows[-1]["decidedByBase"] and rows[-1]["filter"]["style"]["SetFontSize"] == "41"
    assert all(not row["disagreements"] for row in rows), rows
    sources = compiler.compile(plan, write=False)["priceSources"]
    assert sources["Orb of Transmutation"]["source"] == "live"
    assert sources["Orb of Augmentation"]["source"] == "last-good"
    assert sources["Gold"] == {"source": "fixed", "level": "on_the_way"}


def test_hourly_history_has_volume_and_time_guards():
    with economy_snapshots._connect() as db:
        day = 100 * 3600
        entries = [
            (day, "Policy fixture", 20, "hourly", 2, 10),
            (day - 3600, "Policy fixture", 50, "hourly", 8, 20),
            (day - 3600 * 49, "Policy fixture", 50, "hourly", 100, 10),
            (day - 3600 * 4, "Policy fixture", 1, "hourly", 100, 10),
            (day - 3600 * 3, "Policy fixture", 100, "daily", 100, 10),
            (day - 3600 * 2, "Other league", 100, "hourly", 100, 10),
        ]
        db.executemany(
            """INSERT INTO prices (fetched_at, league, volume, resolution, value_exalted, divine_rate,
                                    category, item_id, name) VALUES (?, ?, ?, ?, ?, ?, 'Currency', 'x', 'Test Orb')""",
            entries,
        )
        db.commit()
    result = economy_snapshots.recent_good_prices("Policy fixture", 48, 20, now=day)
    assert result["Test Orb"]["exalted"] == 5
    assert result["Test Orb"]["divine"] == pytest.approx(0.3)


def test_wanted_expiry_and_unique_ambiguity(store, ladder, game):
    plan = new_plan("Wanted items", "storm-caster")
    plan["policy"]["wanted"] = [
        {"class": "Wands", "rarity": "Rare", "min_item_level": 20, "until": "act:3", "note": "An upgrade"},
        {"unique": "First Ring"},
    ]
    library = lambda: [{"name": name, "base": "Iron Ring"} for name in ("First Ring", "Second Ring")]  # noqa: E731
    compiler = PlanCompiler(store, ladder, _prices, {}, unique_source=library)
    samples = [
        _sample(make_item({"base_type": "Bone Wand", "rarity": "Rare", "item_level": level, "area_level": area}, game=game))
        for level, area in ((19, 20), (20, 20), (20, 33))
    ]
    for name in ("First Ring", "Second Ring"):
        sample = _sample(FilterItem("Rings", "Iron Ring", rarity="Unique", identified=True, label=name))
        samples.append(replace(sample, lines=[*sample.lines, name]))
    rows = compare_policy(plan, compiler, samples)
    assert [row["tier"] for row in rows] == ["detour", "wanted", "detour", "wanted", "wanted"]
    assert [row["searchWanted"] for row in rows] == [False, True, False, True, False]
    assert not any(row["disagreements"] for row in rows), rows
    report = compiler.compile(plan, write=False)
    assert [rule["wanted"]["also"] for rule in report["rules"] if rule.get("wanted", {}).get("selector") == "unique"] == [["Second Ring"]]


def test_relics_and_identified_jewellery(stash_repoe, tmp_path, ladder):
    game = GameItems(stash_repoe)
    store = FilterStore(tmp_path, game)
    shared = loot_policy.default_shared_policy()
    shared["relics"] = {"rarities": ["Magic", "Unique"], "levels": {"Magic": "detour"}}
    plan = new_plan("Trial and Breach", "storm-caster")
    compiler = PlanCompiler(store, ladder, _prices, shared, history_source=lambda *_: {})
    amulet = next(base for base in game.bases if base["itemClass"] == "Amulets")
    base = dict(item_class="Amulets", base_type=amulet["name"], rarity="Rare", item_level=82, area_level=64)
    samples = [
        _sample(FilterItem("Relics", "Trial Relic", rarity=rarity, area_level=50))
        for rarity in ("Normal", "Magic", "Unique")
    ]
    samples += [
        _sample(FilterItem(**base, identified=True, explicit_mods=["Countess'"])),
        _sample(FilterItem(**base, identified=True, explicit_mods=["of the Sorcerer"])),
        _sample(FilterItem(**base, identified=True, explicit_mods=["of the Sorcerer", "Countess'"])),
        _sample(FilterItem(**base, explicit_mods=["of the Sorcerer"])),
        _sample(FilterItem("Rings", "Breach Ring", rarity="Rare", identified=True, area_level=64)),
    ]
    rows = compare_policy(plan, compiler, samples)
    assert [row["tier"] for row in rows[:3]] == ["hidden", "detour", "on_the_way"]
    assert [row["tier"] for row in rows[3:]] == ["on_the_way", "wanted", "wanted", "quiet", "on_the_way"], rows
    assert all(not row["disagreements"] for row in rows), rows


def test_shared_base_uniques_and_chance_search(store, ladder, game):
    plan = new_plan("Chance bases", "storm-caster")
    shared = loot_policy.default_shared_policy()
    uniques = [
        {"name": "Cheap Ring", "base": "Iron Ring"},
        {"name": "Rare Ring", "base": "Iron Ring", "dropLevel": 40},
    ]
    market = {
        row["name"]: {**row, "category": "UniqueAccessories", "listingCount": 10,
                      "divine": value, "exalted": value * 100}
        for row, value in zip(uniques, (0.001, 5))
    }
    compiler = PlanCompiler(store, ladder, _prices, shared, history_source=lambda *_: {},
                            unique_source=lambda: uniques, stash_price_source=lambda *_: market)
    samples = [
        _sample(make_item({"base_type": "Iron Ring", "rarity": "Unique", "area_level": 75}, game=game)),
        _sample(make_item({"base_type": "Iron Ring", "rarity": "Normal", "item_level": 39}, game=game)),
        _sample(make_item({"base_type": "Iron Ring", "rarity": "Normal", "item_level": 40}, game=game)),
        _sample(make_item({"base_type": "Iron Ring", "rarity": "Normal", "item_level": 40, "corrupted": True}, game=game)),
    ]
    rows = compare_policy(plan, compiler, samples)
    assert [row["tier"] for row in rows] == ["on_the_way", "hidden", "detour", "hidden"]
    assert [row["searchChance"] for row in rows] == [False, False, True, False]
    assert all(not row["disagreements"] for row in rows), rows
    report = compiler.compile(plan, write=False)
    assert report["uniqueBases"]["Iron Ring"]["mayBe"] == ["Rare Ring"]
    assert report["chanceBases"]["Iron Ring"]["unique"] == "Rare Ring"


def test_map_collection_and_crafting_flows(store, ladder, game):
    plan = new_plan("Map collection", "storm-caster")
    shared = loot_policy.default_shared_policy()
    shared["crafting_bases"]["add"] = ["Twig Circlet"]
    compiler = PlanCompiler(store, ladder, _prices, shared, history_source=lambda *_: {})
    specs = [
        FilterItem("Jewels", "Test Jewel", rarity="Rare", area_level=70),
        FilterItem("Jewels", "Test Jewel", rarity="Magic", area_level=70),
        FilterItem("Rings", "Iron Ring", rarity="Rare", area_level=50, unidentified_tier=5),
        FilterItem("Rings", "Iron Ring", rarity="Magic", area_level=50, unidentified_tier=4),
        FilterItem("Uncut Skill Gems", "Uncut Skill Gem", item_level=19),
        FilterItem("Stackable Currency", "Gold", stack_size=500, area_level=69),
        FilterItem("Stackable Currency", "Gold", stack_size=499, area_level=80),
        FilterItem("Life Flasks", "Test Flask", quality=15, area_level=70),
        FilterItem("Life Flasks", "Test Flask", quality=14, area_level=70),
        FilterItem("Boots", "Test Boots", rarity="Rare", item_level=81, area_level=79),
        FilterItem("Boots", "Test Boots", rarity="Rare", item_level=81, area_level=80),
        FilterItem("Boots", "Test Boots", rarity="Rare", item_level=82, area_level=80),
        FilterItem("Boots", "Test Boots", rarity="Magic", item_level=82, area_level=80, corrupted=True),
        make_item({"base_type": "Twig Circlet", "item_level": 82, "area_level": 80}, game=game),
        make_item({"base_type": "Twig Circlet", "item_level": 82, "area_level": 80, "quality": 25}, game=game),
    ]
    rows = compare_policy(plan, compiler, [_sample(item) for item in specs])
    assert [row["tier"] for row in rows] == [
        "detour", "on_the_way", "detour", "on_the_way", "detour", "detour", "quiet", "on_the_way", "hidden",
        "detour", "hidden", "wanted", None, "wanted", "top",
    ]
    for index, flow in ((2, "unidentified_jewellery"), (11, "reroll"), (13, "crafting")):
        assert flow in rows[index]["searchFlows"], rows[index]
    assert all(not row["disagreements"] for row in rows), rows


def test_store_copy_and_active_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("POE2AGENT_FILTER_DIR", str(tmp_path / "game-filters"))
    plans = PlanStore()
    shared = {"campaign": {"currency": {"highlight_at": {"value": 0.2, "unit": "exalted"}}}}
    plans.save_shared_policy(shared)
    plan = new_plan("Mage policy", "storm-caster", output="Mage filter", classes=["Staves", "Foci"])
    plans.save(plan)
    clone = plans.copy_profile("Mage policy", "Second mage")
    assert [plan["name"] for plan in plans.all()] == ["Mage policy", "Second mage"]
    assert clone["policy"] == plan["policy"] and clone["output"] == "Second mage"
    assert clone["policy"]["campaign"]["weapons"] == ["Staves"]
    assert clone["policy"]["campaign"]["offhand"] == ["Foci"]
    assert "currency" not in clone["policy"]["campaign"]
    assert plans.shared_policy() == shared

    config = paths.filter_dir() / "poe2_production_Config.ini"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text("item_filter_loaded_successfully=Mage filter.filter\n")
    stage = FilterStage()
    assert stage.active_profile(stage.loaded(None, None))["name"] == "Mage policy"
    assert stage.active_profile({"filter": "Second mage.filter"})["name"] == "Second mage"

    with pytest.raises(FilterError, match="already used"):
        plans.copy_profile("Mage policy", "Mage filter")
    edit_plan(clone, [{"op": "set", "field": "policy", "value": {"campaign": {"weapons": ["Wands"]}}}])
    assert clone["policy"] == {"campaign": {"weapons": ["Wands"]}}
    edit_plan(clone, [{"op": "set", "field": "policy", "value": None}])
    assert "policy" not in clone
