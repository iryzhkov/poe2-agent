"""Compare policy intent, rendered filter blocks and the English stash searches."""

import json
import os
import time
from dataclasses import replace
from pathlib import Path

import pytest

from poe2agent import economy, economy_history, economy_snapshots, loot_policy, loot_policy_styles, paths
from poe2agent.companion.stage import FilterStage
from poe2agent.filter_store import (
    FilterStore, GameItems, PlanCompiler, PlanStore, check_plan, edit_plan, make_item, new_plan, rule_block,
)
from poe2agent.filters import Filter, FilterError, FilterItem, evaluate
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
    if item.waystone_tier:
        lines.append(f"Waystone Tier: {item.waystone_tier}")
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
        "keep", "keep", "keep", "keep", "keep", "keep", "keep", "keep", "keep", "keep", "keep", "keep",
        # Gear no rule picked out is hidden in maps by default.
        "keep", "keep", "keep", "sell", "salvage", "salvage", "keep", "sell", "ignore",
    ]
    rows = compare_policy(plan, compiler, samples)
    assert [row["verdict"] for row in rows] == expected
    assert all(row["disagreements"] == [] for row in rows), rows
    assert [row["visibility"] for row in rows[:3]] == ["Show", "Show", "Show"]
    # NeverSink's D tier starts at 0.2 Exalted Orbs, so both cheap orbs are on the way.
    assert [row["filter"]["style"]["SetFontSize"] for row in rows[:3]] == ["34", "34", "45"]
    assert rows[0]["tier"] == "on_the_way"
    assert "PlayEffect" not in rows[0]["filter"]["style"]
    assert rows[4]["filter"]["style"]["SetFontSize"] == "26"
    assert rows[9]["visibility"] == "Show" and rows[9]["searchMatches"] == ["keep"]
    assert rows[14]["noOpinion"] == "base-defences"
    assert rows[-1]["tier"] == "hidden"

    cards = compile_policy_searches(plan, compiler, 16)
    assert all(len(regex) <= SEARCH_LIMIT for group in cards["searches"].values() for regex in group)
    assert all(cards["searches"][kind] for kind in ("keep", "salvage", "sell"))


def test_salvage_crafting_windows_and_actions(store, ladder):
    plan = new_plan("Craft", "storm-caster")
    gear = FilterItem("Bows", "Basic Bow", rarity="Rare", quality=10, area_level=16)
    compiler = PlanCompiler(store, ladder, _prices, {})
    campaign = plan["policy"]["campaign"]
    campaign["rares"]["to"] = "act:3"
    campaign["crafting"].update({"from": "act:2", "to": "act:3", "action": "minimal"})
    samples = [_sample(replace(gear, area_level=area)) for area in (15, 16, 32, 33)]
    rows = compare_policy(plan, compiler, samples)
    assert [(row["verdict"], row["visibility"], row["searchMatches"]) for row in rows] == [
        ("sell", "Show", ["sell"]),
        ("salvage", "Show", ["salvage"]),
        ("salvage", "Show", ["salvage"]),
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


def test_campaign_crafting_currency_ignores_explicit_hides(store, ladder, game):
    plan = new_plan("Caster", "storm-caster")
    plan["policy"]["overrides"] = {"campaign": {"currency": {
        "always_show": {"bases": ["Orb of Transmutation"], "level": "on_the_way"},
        "hide": {"bases": ["Orb of Transmutation", "Orb of Augmentation"]},
    }}}
    compiler = PlanCompiler(store, ladder, _prices, loot_policy.default_shared_policy())
    rows = compare_policy(plan, compiler, [
        _sample(make_item("Orb of Transmutation", game=game), 0.049, "Currency"),
        _sample(make_item("Orb of Augmentation", game=game), 0.05, "Currency"),
    ])
    pinned, shown = rows
    assert pinned["verdict"] == "keep" and pinned["filter"]["style"]["SetFontSize"] == "34"
    assert shown["verdict"] == "keep" and shown["filter"]["visibility"] == "Show"
    assert pinned["searchMatches"] == shown["searchMatches"] == ["keep"]
    assert all(row["noOpinion"] is None and not row["disagreements"] for row in rows), [
        (row["item"], row["noOpinion"], row["disagreements"], row["filter"]["comment"]) for row in rows]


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
    assert [entry["name"] for entry in report["rules"][:3]] == [
        "policy-quest", "policy-campaign-uncut-gems", "hide-wands",
    ]
    assert all(row["generated"] and row["name"].startswith("policy-") for row in report["rules"][3:])
    assert plan["rules"] == [rule]
    rows = compare_policy(plan, compiler, [_sample(make_item({"base_type": "Bone Wand", "area_level": 4}, game=game))])
    assert rows[0]["verdict"] == "keep" and rows[0]["filter"]["visibility"] == "Hide"
    assert rows[0]["customOverride"] and rows[0]["noOpinion"] == "custom-rule"
    assert rows[0]["disagreements"] == []


def test_mapping_bands_and_relative_waystone_floor(store, ladder):
    shared = {
        "mapping": {
            "waystones": {"relative_to_current": -1},
            "tablets": {"rarities": ["Magic"]},
            "magic_tiers": [4, 5],
            "magic_classes": ["Wands"],
            "exceptional": True,
            "keep_search": {"entries": {"waystone-quantity": True}},
        },
    }
    plan = {"name": "Maps", "policy": {"overrides": {"mapping": {"bands": [
        {"from": 6, "to": 11, "overrides": {"tablets": {"rarities": ["Rare"]}}},
        {"from": 16, "overrides": {"tablets": {"rarities": ["Rare"]}}},
    ]}}}}
    shared["mapping"]["bands"] = plan["policy"]["overrides"]["mapping"].pop("bands")
    compiler = PlanCompiler(store, ladder, _prices, shared)
    compiled, ranges, _ = compiler.build(plan)
    tablet_normal = [entry for entry in ranges if entry["rule"]["name"].startswith("policy-mapping-tablets-normal-")]
    assert [(entry["from"], entry["to"]) for entry in tablet_normal] == [(65, None)]
    for area, tablet_rarity in ((69, "Magic"), (70, "Rare"), (74, "Rare"), (75, "Magic"), (79, "Magic"), (80, "Rare")):
        current = area - 64
        assert evaluate(compiled, FilterItem("Waystones", "Waystone", area_level=area, waystone_tier=current - 1))["shown"]
        assert not evaluate(compiled, FilterItem("Waystones", "Waystone", area_level=area, waystone_tier=current - 2))["shown"]
        for rarity in ("Magic", "Rare"):
            item = FilterItem("Precursor Tablets", "Test Tablet", rarity=rarity, area_level=area)
            assert evaluate(compiled, item)["shown"] == (rarity == tablet_rarity)

    samples = [
        _sample(FilterItem("Wands", "Acrid Wand", rarity="Magic", area_level=80, unidentified_tier=4)),
        _sample(FilterItem("Body Armours", "Rusted Cuirass", rarity="Rare", area_level=80, quality=25)),
        *(_sample(FilterItem("Waystones", "Waystone", area_level=70, waystone_tier=tier)) for tier in (4, 5)),
    ]
    rows = compare_policy(plan, compiler, samples)
    assert [row["tier"] for row in rows] == ["detour", "detour", "hidden", "detour"]
    assert rows[-1]["searchMatches"] == ["keep"]
    assert not any(row["disagreements"] for row in rows)
    report = compiler.compile(plan, write=False)
    assert not any("keep-search overrides" in warning for warning in report["warnings"])


def test_mapping_keep_consistency_with_tier_bands_and_tablets(store, ladder):
    shared = {"mapping": {
        "waystones": {"relative_to_current": -2},
        "bands": [{"from": 15, "overrides": {"waystones": {"min_tier": 15}}}],
        "tablets": {"rarities": ["Magic"]},
        "keep_search": {"entries": {"hiveblood": False, "extra-modifiers": False}},
    }}
    plan = {"name": "Maps", "policy": {"overrides": {"mapping": {}}}}
    compiler = PlanCompiler(store, ladder, _prices, shared)

    def stone(tier, *lines, area=80):
        return PolicySample(FilterItem("Waystones", "Waystone", area_level=area, waystone_tier=tier),
                            ["Item Class: Waystones", "Rarity: Normal", *lines])

    def tablet(mod):
        return PolicySample(FilterItem("Tablet", "Breach Tablet", rarity="Magic", area_level=80),
                            ["Item Class: Tablet", "Rarity: Magic", mod])

    samples = [
        stone(14, "Waystone (Tier 14)", "Item Rarity: +100%"),
        stone(15, "Waystone Tier: 15", "Item Rarity: +100%"),
        stone(15, "Waystone (Tier 15)", "Item Rarity: +1%"),
        stone(8, "Waystone (Tier 8)", "Item Rarity: +100%", area=74),
        stone(14, "Item Rarity: +100%"),
        tablet("Unstable Breaches in Map spawn 2 additional Rare Monsters when Stabilised"),
        tablet("45% increased Quantity of Hiveblood found in Map"),
    ]
    rows = compare_policy(plan, compiler, samples)
    assert [row["visibility"] for row in rows] == ["Hide", "Show", "Show", "Show", "Hide", "Show", "Show"]
    assert [row["mappingKeep"] for row in rows] == [None, True, False, True, None, True, False]
    assert rows[0]["mappingKeepNoOpinion"] == "current-map-tier"
    assert rows[4]["mappingKeepNoOpinion"] == "missing-waystone-tier"
    assert not any(row["disagreements"] for row in rows)


def test_mapping_keep_comparison_abstains_when_the_absolute_guard_is_omitted(store, ladder):
    plan = {"name": "Maps", "policy": {"overrides": {"mapping": {}}}}
    shared = {"mapping": {"waystones": {"min_tier": 5}}}
    compiler = PlanCompiler(store, ladder, _prices, shared)
    item = FilterItem("Waystones", "Waystone", area_level=70, waystone_tier=4)
    sample = PolicySample(item, ["Item Class: Waystones", "Waystone Tier: 4", "Item Rarity: +100%"])
    row, = compare_policy(plan, compiler, [sample])
    assert row["visibility"] == "Hide"
    assert row["mappingKeep"] is None
    assert row["mappingKeepNoOpinion"] == "waystone-tier-guard-omitted"
    assert row["disagreements"] == []


def test_keep_search_validation_and_schema_allow_only_shared_mapping():
    from jsonschema import Draft202012Validator
    from poe2agent.loot_policy_schema import export_schemas

    schemas = export_schemas()
    keep = {"entries": {"hiveblood": False}}
    shared = {"mapping": {"keep_search": keep}}
    band = {"mapping": {"bands": [{"from": 1, "overrides": {"keep_search": keep}}]}}
    profile = {"overrides": shared}
    loot_policy.validate_shared_policy(shared)
    assert Draft202012Validator(schemas["shared"]).is_valid(shared)
    for name, value, validate in (
        ("shared", band, loot_policy.validate_shared_policy),
        ("policy", profile, loot_policy.validate_policy),
        ("policy", {"overrides": band}, loot_policy.validate_policy),
    ):
        with pytest.raises(FilterError, match=r"keep_search belongs in shared mapping settings"):
            validate(value)
        assert not Draft202012Validator(schemas[name]).is_valid(value)


@pytest.mark.parametrize("below_floor, currency_tier", [("hide", "hidden"), ("quiet", "quiet")])
def test_mapping_currency_below_the_floor(store, ladder, game, below_floor, currency_tier):
    plan = new_plan("Stack guard", "storm-caster")
    prices = _prices(None)
    prices["items"]["Orb of Transmutation"].update(exalted=0.01, divine=0.0001)
    prices["items"]["Iron Ring"] = {"name": "Iron Ring", "category": "Fragments",
                                    "exalted": 0.01, "divine": 0.0001, "volume": 100}
    shared = loot_policy.default_shared_policy()
    shared["mapping"]["fragments"] = {"hide_below": {"value": 1, "unit": "exalted"}}
    shared["mapping"]["currency"] = {"below_floor": below_floor}
    compiler = PlanCompiler(store, ladder, lambda _: prices, shared)
    for area in (70, 80):
        samples = [
            _sample(make_item({"base_type": name, "stack_size": count, "area_level": area}, game=game))
            for name, count in (("Orb of Transmutation", 5), ("Orb of Transmutation", 1),
                                ("Iron Ring", 5), ("Iron Ring", 1))
        ]
        rows = compare_policy(plan, compiler, samples)
        # Fragments keep their own floor, which shows stacks quietly.
        assert [row["tier"] for row in rows] == [currency_tier, currency_tier, "quiet", "hidden"]
        assert not any(row["disagreements"] for row in rows)


@pytest.mark.parametrize("unique_floor,relic_floor,unique_tier,relic_tier", [
    (2.5, 1.5, "on_the_way", "detour"),
    (1.5, 2.5, "detour", "on_the_way"),
])
def test_mapping_fragments_use_their_own_floor(store, ladder, unique_floor, relic_floor, unique_tier, relic_tier):
    shared = loot_policy.default_shared_policy()
    shared["mapping"]["fragments"] = {"hide_below": {"value": 0.5, "unit": "exalted"}}
    shared["mapping"]["uniques"] = {"detour_at": {"value": unique_floor, "unit": "exalted"}}
    shared["relics"]["unique_detour_at"] = {"value": relic_floor, "unit": "exalted"}
    prices = _prices(None)
    prices["items"].update({
        name: {"name": name, "category": category, "exalted": amount, "divine": amount / 100, "volume": 100}
        for name, category, amount in (("Iron Ring", "Fragments", 2), ("Bone Wand", "Fragments", 0.25),
                                       ("Twig Focus", "Currency", 2))
    })
    uniques = [{"name": name, "base": base} for name, base in (("Ring Unique", "Iron Ring"), ("Relic Unique", "Twig Focus"))]
    stash_prices = {
        row["name"]: {**row, "category": "UniqueItems", "exalted": 2, "divine": 0.02, "listingCount": 100}
        for row in uniques
    }
    compiler = PlanCompiler(store, ladder, lambda _: prices, shared, unique_source=lambda: uniques,
                            stash_price_source=lambda *_: stash_prices)
    plan = new_plan("Separate floors", "storm-caster")
    samples = [
        _sample(FilterItem(item_class, base, rarity=rarity, area_level=80))
        for item_class, base, rarity in (
            ("Rings", "Iron Ring", "Normal"), ("Wands", "Bone Wand", "Normal"),
            ("Foci", "Twig Focus", "Normal"), ("Rings", "Iron Ring", "Unique"),
            ("Relics", "Twig Focus", "Unique"),
        )
    ]
    rows = compare_policy(plan, compiler, samples)
    assert [row["tier"] for row in rows] == ["quiet", "hidden", "hidden", unique_tier, relic_tier]
    assert not any(row["disagreements"] for row in rows), rows


@pytest.mark.parametrize("value, error", [
    ({"campaign": {}, "overrides": {"campaign": {"currency": {"hide_below": {"value": float("nan"), "unit": "exalted"}}}}}, "nonnegative"),
    ({"campaign": {"offhand": ["Wands"]}}, "offhand"),
    ({"campaign": {"defence": [{"allow": ["armour/quantum"]}]}}, "unknown defence"),
    ({"overrides": {"mapping": {"bands": [{"from": 15, "overrides": {}}, {"from": 16, "overrides": {}}]}}}, "without overlap"),
    ({"overrides": {"mapping": {"waystones": {"min_tier": 14, "relative_to_current": -1}}}}, "overrides are disabled"),
    ({"overrides": {"mapping": {"magic_tiers": [6]}}}, "magic_tiers"),
    ({"overrides": {"mapping": {"keep_search": {"floors": {"waystone-quantity": 9}}}}}, "belongs in shared mapping settings"),
])
def test_check_plan_validates_policy(value, error):
    with pytest.raises(FilterError, match=error):
        check_plan({"name": "Invalid", "policy": value})


def test_tier_signals_and_category_accents():
    categories = loot_policy_styles.CATEGORIES
    # The beam and minimap icon colour with the icon shape names the type.
    markers = [(values["colour"], values["shape"]) for name, values in categories.items()
               if "shape" in values and name != "quest"]
    assert len(markers) == len(set(markers))
    backgrounds = [values["background"] for name, values in categories.items() if "background" in values]
    assert len(backgrounds) == len(set(backgrounds))
    assert "shape" not in categories["salvage"]
    tiers = loot_policy_styles.LEVELS
    assert list(tiers) == ["hidden", "quiet", "on_the_way", "notable", "detour", "valuable", "wanted", "top"]
    assert sorted(tier["font"] for tier in tiers.values()) == [tier["font"] for tier in tiers.values()]
    assert sorted(tier["volume"] for tier in tiers.values()) == [tier["volume"] for tier in tiers.values()]
    # Only the levels worth changing the route for carry a beam, a minimap icon and an alert sound.
    assert [level for level, tier in tiers.items() if "size" in tier] == ["wanted", "top"]
    assert [level for level, tier in tiers.items() if tier["volume"]] == ["wanted", "top"]
    for category, colors in categories.items():
        if category == "quest":
            continue
        for level in list(tiers)[1:-1]:
            style = loot_policy_styles.filter_style(category, level, "Rare")
            assert style["SetTextColor"] == loot_policy_styles.RARITY_COLOURS["Rare"]
            if level not in ("quiet", "wanted"):
                assert style["SetBorderColor"] == colors.get("border", colors.get("text"))
            assert ("PlayEffect" in style) == ("size" in tiers[level] and "colour" in colors)
            assert ("MinimapIcon" in style) == ("size" in tiers[level] and "colour" in colors)


def test_confidence_map_bands_and_base_coverage(store, ladder, game):
    shared = loot_policy.default_shared_policy()
    plan = new_plan("With maps", "storm-caster", base="Default")
    prices = _prices(None)
    prices["items"]["Orb of Augmentation"]["volume"] = 0

    def history(league, hours, min_volume):
        assert (league, hours, min_volume) == ("Fixture", 48, 1)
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
    # Area level 69 is Waystone Tier 5, the first tier of the second default band.
    # A live price under each band's floor hides the drop. The Augmentation price is only a recent
    # average, which never hides a drop, so it stays barely shown.
    assert [row["tier"] for row in rows] == [
        "on_the_way", "hidden", "hidden", "hidden", "hidden", "hidden", "hidden", "hidden", "quiet", "top", "hidden",
    ]
    assert not rows[-1]["decidedByBase"] and rows[-1]["tier"] == "hidden"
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
        {"class": "Wands", "rarity": "Rare", "min_item_level": 20, "to": "act:3", "note": "An upgrade"},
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
    assert [row["tier"] for row in rows[3:]] == ["detour", "wanted", "wanted", "detour", "on_the_way"], rows
    assert all(not row["disagreements"] for row in rows), rows


def test_breach_caster_jewellery_uses_top_two_drop_tiers_on_breach_bases(tmp_path):
    (tmp_path / "item_classes.json").write_text(json.dumps({"Ring": {"name": "Rings"}}), encoding="utf-8")
    bases = {key: {"name": name, "item_class": "Ring", "domain": "item", "release_state": "released", "tags": ["ring"]}
             for key, name in (("Breach", "Breach Ring"), ("Iron", "Iron Ring"))}
    (tmp_path / "base_items.json").write_text(json.dumps(bases), encoding="utf-8")
    specs = [
        ("DamageRemovedFromManaBeforeLife", "base_damage_removed_from_mana_before_life_%",
         "of Damage is taken from Mana before Life",
         [("Taxing", 23, "4-6"), ("Draining", 39, "7-9"), ("Exhausting", 52, "10-12"), ("Enervating", 77, "13-15")]),
        ("ArcaneSurgeEffect", "arcane_surge_effect_on_self_+%", "increased effect of Arcane Surge on you",
         [("Eager", 24, "12-18"), ("Enthusiastic", 47, "19-25"), ("Spirited", 61, "26-32"), ("Passionate", 79, "33-39")]),
    ]
    mods = {}
    for group, stat, text, tiers in specs:
        for rank, (affix, level, roll) in enumerate(tiers, 1):
            mods[f"{group}{rank}"] = {
                "name": affix, "domain": "item", "generation_type": "prefix", "groups": [group],
                "stats": [{"id": stat}], "text": f"({roll})% {text}", "required_level": level,
                "spawn_weights": [{"tag": "genesis_tree_caster", "weight": 1}],
            }
    template = mods["DamageRemovedFromManaBeforeLife4"]
    mods["GenesisTreeRingDamageTakenFromManaBeforeLifeCrafted"] = {
        **template, "name": "Crafted Mana", "required_level": 95,
    }
    mods["OrdinaryMana"] = {
        **template, "name": "Ordinary Mana", "required_level": 93,
        "spawn_weights": [{"tag": "ring", "weight": 1}],
    }
    (tmp_path / "mods.json").write_text(json.dumps(mods), encoding="utf-8")

    config = loot_policy.default_shared_policy()["jewellery"]
    rules = loot_policy.jewellery_rules(config, GameItems(tmp_path))
    compiled = Filter(blocks=[rule_block(rule, rule["from"], rule["to"]) for rule in rules])
    for affix in ("Exhausting", "Enervating", "Spirited", "Passionate",
                  "Taxing", "Draining", "Eager", "Enthusiastic", "Crafted Mana", "Ordinary Mana"):
        for base in ("Breach Ring", "Iron Ring"):
            item = FilterItem("Rings", base, rarity="Magic", item_level=82, identified=True, explicit_mods=[affix])
            result = evaluate(compiled, item)
            matched = (result["comment"] or "").startswith("poe2-agent rule: policy-jewellery-mod-")
            assert matched == (base == "Breach Ring" and affix in {"Exhausting", "Enervating", "Spirited", "Passionate"})
            if matched:
                assert result["style"]["SetFontSize"] == "34"


def test_shared_base_uniques_and_chance_search(store, ladder, game):
    plan = new_plan("Chance bases", "storm-caster")
    shared = loot_policy.default_shared_policy()
    # dropLevel is the optional path: the PoB unique catalogue has no unique drop level, so in
    # production the chance floor is the base's own drop level.
    uniques = [
        {"name": "Cheap Ring", "base": "Iron Ring"},
        {"name": "Rare Ring", "base": "Iron Ring", "dropLevel": 40},
    ]
    market = {
        row["name"]: {**row, "category": "UniqueAccessories", "listingCount": 10,
                      "divine": value, "exalted": value * 100}
        for row, value in zip(uniques, (0.001, 5))
    }
    compiler = PlanCompiler(store, ladder, _prices, shared, history_source=lambda *_, **kwargs: {},
                            unique_source=lambda: uniques, stash_price_source=lambda *_: market)
    samples = [
        _sample(make_item({"base_type": "Iron Ring", "rarity": "Unique", "area_level": 75}, game=game)),
        _sample(make_item({"base_type": "Iron Ring", "rarity": "Normal", "item_level": 39}, game=game)),
        _sample(make_item({"base_type": "Iron Ring", "rarity": "Normal", "item_level": 40}, game=game)),
        _sample(make_item({"base_type": "Iron Ring", "rarity": "Normal", "item_level": 40, "corrupted": True}, game=game)),
    ]
    rows = compare_policy(plan, compiler, samples)
    assert [row["tier"] for row in rows] == ["on_the_way", "quiet", "detour", "quiet"]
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
    # The shipped unidentified rules put magic above rare: a Tier 5 rare is on the way and a
    # Tier 4 magic item is worth a detour.
    assert [row["tier"] for row in rows] == [
        "detour", "on_the_way", "on_the_way", "detour", "wanted", "detour", "quiet", "on_the_way", "hidden",
        "detour", "hidden", "wanted", "hidden", "wanted", "top",
    ]
    for index, flow in ((2, "unidentified"), (11, "reroll"), (13, "crafting")):
        assert flow in rows[index]["searchFlows"], rows[index]
    assert all(not row["disagreements"] for row in rows), rows


def test_store_copy_and_active_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("POE2AGENT_FILTER_DIR", str(tmp_path / "game-filters"))
    plans = PlanStore()
    shared = {"campaign": {"currency": {"ladder": [{"at": {"value": 0.2, "unit": "exalted"}, "tier": "detour"}]}}}
    plans.save_shared_policy(shared)
    plan = new_plan("Mage policy", "storm-caster", output="Mage filter", classes=["Staves", "Foci"])
    plans.save(plan)
    clone = plans.copy_profile("Mage policy", "Second mage")
    assert [plan["name"] for plan in plans.all()] == ["Mage policy", "Second mage"]
    assert clone["policy"] == plan["policy"] and clone["output"] == "Second mage"
    assert clone["policy"]["campaign"]["weapons"] == ["Staves"]
    assert clone["policy"]["campaign"]["offhand"] == ["Foci"]
    assert "currency" not in clone["policy"]["campaign"]
    assert plans.shared_policy()["campaign"]["currency"]["ladder"] == shared["campaign"]["currency"]["ladder"]
    assert plans.shared_policy()["mapping"]["bands"]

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

def test_render_priced_legacy_matches_main(store, ladder, monkeypatch):
    monkeypatch.setattr("poe2agent.filter_store._now", lambda: "2026-02-01T00:00:00Z")
    (store.dir / "Golden base.filter").write_text("Show\n\tClass == \"Wands\"\n\tSetFontSize 30\n")
    plan = {"name": "Priced legacy", "base": "Golden base", "rules": [
        {"name": "worth", "action": "show", "price": {"min": 0.05, "unit": "exalted"},
         "match": {"Class": ["Stackable Currency"]}, "style": "currency", "from": "act:2"},
    ]}
    snapshot = {"league": "Fixture", "fetched": "2026-02-01T00:00:00Z", "items": {
        name: {"name": name, "category": "Currency", "exalted": value, "divine": value / 100}
        for name, value in (("Orb of Transmutation", 0.049), ("Orb of Augmentation", 0.05), ("Divine Orb", 100))
    }}
    built, _, _ = PlanCompiler(store, ladder, lambda _: snapshot).build(plan)
    golden = Path(__file__).parent / "fixtures" / "priced_legacy.filter"
    assert built.render() == golden.read_text(encoding="utf-8")


def test_overlapping_affix_names_cannot_count_as_two():
    first, second = "Countess'", "Viscountess'"
    raw = Filter.parse(f'Show\n\tHasExplicitMod >=2 "{first}" "{second}"\nHide\n')
    item = FilterItem("Amulets", "Test", explicit_mods=[second])
    assert evaluate(raw, item)["shown"]
    assert loot_policy.unambiguous_affixes({first, second}, set()) == {second}
    assert loot_policy.unambiguous_affixes({first}, {second}) == set()


def test_dry_compile_and_searches_cannot_refresh_or_write(store, ladder, tmp_path, monkeypatch):
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path))

    def unexpected(*_, **kwargs):
        pytest.fail("read-only compilation attempted a refresh or write")

    monkeypatch.setattr(economy, "_request", unexpected)
    monkeypatch.setattr(economy_history, "record_prices", unexpected)
    monkeypatch.setattr(economy_snapshots, "record_stash_prices", unexpected)
    monkeypatch.setattr(loot_policy, "_unique_catalogue", unexpected)
    compiler = PlanCompiler(store, ladder, shared_policy=loot_policy.default_shared_policy())
    plan = new_plan("Read only", "storm-caster") | {"league": "Fixture"}
    report = compiler.compile(plan, write=False)
    searches = compile_policy_searches(plan, compiler, 70)
    assert report["generatedRuleCount"]
    assert searches["searches"]["keep"]
    assert report["priceCache"]["exchange"]["Currency"] == "missing"
    assert searches["priceCache"]["stash"]["UniqueAccessories"] == "missing"
    assert any("price cache is missing" in note for note in searches["warnings"])
    assert not (tmp_path / "prices").exists()
    assert not economy_snapshots.db_path().exists()

    cache = tmp_path / "prices"
    cache.mkdir()
    for category in ("Currency", "stash-UniqueAccessories"):
        path = cache / economy.overview_cache_name("Fixture", category)
        path.write_text('{"lines": []}', encoding="utf-8")
        past = time.time() - economy.CACHE_SECONDS - 10
        os.utime(path, (past, past))
    report = compiler.compile(plan, write=False)
    timeline = compiler.timeline(plan, levels=[70])
    assert report["priceCache"]["exchange"]["Currency"] == "stale"
    assert timeline["priceCache"]["stash"]["UniqueAccessories"] == "stale"
    assert any("price cache is stale" in note for note in report["warnings"])
    assert not economy_snapshots.db_path().exists()


def test_live_stage_collapses_policy_without_calling_unique_library(ladder, monkeypatch):
    def unexpected():
        pytest.fail("The live stage called the Unique catalogue.")

    monkeypatch.setattr(loot_policy, "_unique_catalogue", unexpected)
    stage = FilterStage(use_settings=False)
    stage._ladder = ladder
    plan = new_plan("Stage probe", "storm-caster")
    plan["policy"]["wanted"] = [
        {"unique": "Uncached Unique", "to": "act:2"}, {"class": "Wands"}, {"class": "Foci", "from": "act:3"},
    ]
    early = stage._compute(plan["name"], 15, [plan])
    later = stage._compute(plan["name"], 16, [plan])
    assert early["active"] == ["Loot policy", "Uncached Unique"]
    assert early["next"]["ends"] == ["Uncached Unique"]
    assert later["active"] == ["Loot policy"]
    assert later["next"]["starts"] == ["Foci"]
    assert stage._compute(plan["name"], 33, [plan])["active"] == ["Loot policy", "Foci"]


def test_default_generated_rules_have_no_equivalent_adjacent_windows(store, ladder):
    compiler = PlanCompiler(store, ladder, _prices, loot_policy.default_shared_policy())
    _, ranges, _ = compiler.build(new_plan("Default rules", "storm-caster"))
    rules = [entry["rule"] for entry in ranges if entry["rule"].get("generated")]

    def body(rule):
        return {key: value for key, value in rule.items() if key not in {"name", "from", "to"}}

    assert not [(left["name"], right["name"]) for left in rules for right in rules
                if left["to"] == right["from"] and body(left) == body(right)]
    top = [rule for rule in rules if rule.get("price") == {"min": 1, "unit": "divine"}]
    assert len(top) == 24
    assert all((rule["from"], rule["to"]) == (1, None) for rule in top)


def test_campaign_unique_tier_and_map_fallback(store, ladder):
    shared = loot_policy.default_shared_policy()
    shared["campaign"]["levels"] = {"unique": "wanted"}
    shared["campaign"]["currency"]["hide"] = {"classes": ["Rings"]}
    plan = new_plan("Unique tiers", "storm-caster", base="Hiding")
    (store.dir / "Hiding.filter").write_text("Hide\n\tRarity Unique\n", encoding="utf-8")
    compiler = PlanCompiler(store, ladder, _prices, shared)
    samples = [_sample(FilterItem("Rings", "Iron Ring", rarity="Unique", area_level=area)) for area in (50, 70)]
    rows = compare_policy(plan, compiler, samples)
    assert [row["tier"] for row in rows] == ["wanted", "on_the_way"]
    assert all(row["verdict"] == "keep" and row["filter"]["shown"] for row in rows)
    assert not any(row["disagreements"] for row in rows)


def test_base_filter_route_signals_stay_only_for_apex_drops(store, ladder):
    (store.dir / "Loud.filter").write_text(
        "Show\n\tBaseType == \"Minor Base\"\n\tSetFontSize 40\n\tPlayAlertSound 2 300\n\tPlayEffect White\n"
        "\tMinimapIcon 1 White Cross\n"
        "Show\n\tBaseType == \"Apex Base\"\n\tPlayAlertSound 1 300\n\tMinimapIcon 0 Red Diamond\n"
        "Show\n\tBaseType == \"Loud Base\"\n\tPlayAlertSound 6 300\n", encoding="utf-8")
    compiler = PlanCompiler(store, ladder, _prices, loot_policy.default_shared_policy())
    bases = {}
    wizard, *_ = compiler.build(new_plan("Wizard", "storm-caster", base="Loud"), bases=bases)

    def look(compiled, name):
        # The base filter's own block, since the generated campaign rules come first.
        block = next(block for block in compiled.blocks if f'"{name}"' in block.text())
        return {keyword: " ".join(values) for keyword, values in block.style().items()}

    # A minor base signal loses its sound, beam and icon but keeps its look.
    assert look(wizard, "Minor Base") == {"SetFontSize": "40"}
    assert look(wizard, "Apex Base") == {"PlayAlertSound": "1 300", "MinimapIcon": "0 Red Diamond"}
    assert look(wizard, "Loud Base") == {"PlayAlertSound": "6 300"}
    # The cached base filter is not changed, and a hand-written plan keeps the base as it is.
    hand, *_ = compiler.build({"name": "Hand", "base": "Loud", "rules": []}, bases=bases)
    assert look(hand, "Minor Base")["MinimapIcon"] == "1 White Cross"


def test_shared_saves_store_deltas_and_null_resets(tmp_path, monkeypatch):
    store = PlanStore(tmp_path)
    path = tmp_path / PlanStore.SHARED_FILE
    original = loot_policy.default_shared_policy
    store.save_shared_policy({"confidence": {"min_volume": 30}, "gems": {"lineage_wanted_at": {"value": 0.5}}})
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "confidence": {"min_volume": 30}, "gems": {"lineage_wanted_at": {"value": 0.5, "unit": "divine"}},
    }

    def future_defaults():
        settings = original()
        settings["confidence"]["min_volume"] = 25
        settings["gems"]["min_gem_level"] = 22
        settings["gems"]["lineage_wanted_at"]["unit"] = "exalted"
        return settings

    monkeypatch.setattr(loot_policy, "default_shared_policy", future_defaults)
    current = store.shared_policy()
    assert current["confidence"]["min_volume"] == 30
    assert current["gems"]["min_gem_level"] == 22
    assert current["gems"]["lineage_wanted_at"] == {"value": 0.5, "unit": "divine"}
    reset = store.save_shared_policy({"confidence": {"min_volume": None}, "gems": None})
    assert reset == future_defaults()
    assert json.loads(path.read_text(encoding="utf-8")) == {}


def test_schema_and_partial_shared_saves(tmp_path):
    from jsonschema import Draft202012Validator
    from poe2agent.loot_policy_schema import export_schemas

    schemas = export_schemas()
    for schema in schemas.values():
        Draft202012Validator.check_schema(schema)
    Draft202012Validator(schemas["shared"]).validate(loot_policy.default_shared_policy())
    Draft202012Validator(schemas["policy"]).validate(new_plan("Caster", "storm-caster")["policy"])
    store = PlanStore(tmp_path)
    first = store.save_shared_policy({"confidence": {"min_volume": 30}})
    second = store.save_shared_policy({"gems": {"min_gem_level": 21}})
    assert second["confidence"]["min_volume"] == first["confidence"]["min_volume"] == 30
    assert second["mapping"] == loot_policy.default_shared_policy()["mapping"]
    assert second["gems"]["min_gem_level"] == 21
    assert second["gems"]["lineage_wanted_at"] == loot_policy.default_shared_policy()["gems"]["lineage_wanted_at"]
    with pytest.raises(FilterError, match="not a policy field"):
        check_plan({"name": "Wrong owner", "policy": {"campaign": {"currency": {}}}})
