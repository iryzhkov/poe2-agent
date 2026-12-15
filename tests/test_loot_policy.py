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
    # price is ignored: filters no longer use prices.
    return PolicySample(item, lines)


def _prices(league):
    items = {
        name: {"name": name, "category": "Currency", "exalted": value, "divine": value / 100, "volume": 100}
        for name, value in (("Orb of Transmutation", 0.049), ("Orb of Augmentation", 0.05), ("Divine Orb", 100))
    }
    return {"league": "Fixture", "fetched": "2026-01-01T00:00:00Z", "items": items}


def test_campaign_invariant(store, ladder, game):
    plan = new_plan("Caster", "storm-caster")
    compiler = PlanCompiler(store, ladder, shared_policy=loot_policy.default_shared_policy())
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
        _sample(make("Twig Circlet", rarity="Rare", area_level=69)),
        _sample(make("Twig Circlet", rarity="Rare", area_level=70)),
        _sample(make("Twig Circlet", rarity="Rare", area_level=82, item_level=82)),
        _sample(make("Twig Circlet", rarity="Rare", area_level=70, identified=False, unidentified_tier=2)),
    ]
    expected = [
        "keep", "keep", "keep", "keep", "keep", "keep", "keep", "keep", "keep", "keep", "keep", "keep",
        # In a new league the campaign's Rare gear stays up to Waystone Tier 5. After that a small
        # Rare that no rule picked out is barely shown, to sell for gold, but only from item level 82
        # or unidentified tier 2: a lower one is not worth the inventory space.
        "keep", "keep", "keep", "sell", "salvage", "salvage", "keep", "sell", "keep", "ignore", "sell", "sell",
    ]
    rows = compare_policy(plan, compiler, samples)
    assert [row["verdict"] for row in rows] == expected
    assert [(row["item"], row["areaLevel"], row["disagreements"]) for row in rows if row["disagreements"]] == []
    assert [row["visibility"] for row in rows[:3]] == ["Show", "Show", "Show"]
    # Currency takes its level from the base filter's tiers; on the Riverbank everything is shown.
    assert all(row["filter"]["shown"] for row in rows[:7])
    assert rows[9]["visibility"] == "Show" and rows[9]["searchMatches"] == ["keep"]
    assert rows[14]["noOpinion"] == "base-defences"
    assert rows[-1]["tier"] == "quiet"

    cards = compile_policy_searches(plan, compiler, 16)
    assert all(len(regex) <= SEARCH_LIMIT for group in cards["searches"].values() for regex in group)
    assert all(cards["searches"][kind] for kind in ("keep", "salvage", "sell"))


def test_salvage_crafting_windows_and_actions(store, ladder):
    plan = new_plan("Craft", "storm-caster")
    gear = FilterItem("Bows", "Basic Bow", rarity="Rare", quality=10, area_level=16)
    compiler = PlanCompiler(store, ladder, shared_policy={})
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
    # Salvage shows on the way: the rarity's colour as text, without a border or fill.
    assert row["filter"]["style"] == loot_policy_styles.filter_style("salvage", "on_the_way", "Rare")
    assert row["searchMatches"] == ["salvage"]


def test_campaign_crafting_currency_ignores_explicit_hides(store, ladder, game):
    plan = new_plan("Caster", "storm-caster")
    plan["policy"]["overrides"] = {"campaign": {"currency": {
        "always_show": {"bases": ["Orb of Transmutation"], "level": "on_the_way"},
        "hide": {"bases": ["Orb of Transmutation", "Orb of Augmentation"]},
    }}}
    compiler = PlanCompiler(store, ladder, shared_policy=loot_policy.default_shared_policy())
    rows = compare_policy(plan, compiler, [
        _sample(make_item("Orb of Transmutation", game=game), 0.049, "Currency"),
        _sample(make_item("Orb of Augmentation", game=game), 0.05, "Currency"),
    ])
    pinned, shown = rows
    assert pinned["verdict"] == "keep" and pinned["tier"] == "on_the_way"
    assert shown["verdict"] == "keep" and shown["filter"]["visibility"] == "Show"
    assert pinned["searchMatches"] == shown["searchMatches"] == ["keep"]
    assert all(row["noOpinion"] is None and not row["disagreements"] for row in rows), [
        (row["item"], row["noOpinion"], row["disagreements"], row["filter"]["comment"]) for row in rows]


def test_custom_precedence_and_legacy_compile(store, ladder, game, monkeypatch):
    monkeypatch.setattr("poe2agent.filter_store._now", lambda: "2026-02-01T00:00:00Z")
    rule = {"name": "hide-wands", "action": "hide", "match": {"Class": {"op": "==", "values": ["Wands"]}}}
    legacy = {"name": "Old plan", "rules": [rule]}
    compiler = PlanCompiler(store, ladder, shared_policy={})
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
    compiler = PlanCompiler(store, ladder, shared_policy=shared)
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
    compiler = PlanCompiler(store, ladder, shared_policy=shared)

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
    compiler = PlanCompiler(store, ladder, shared_policy=shared)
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


@pytest.mark.parametrize("value, error", [
    ({"campaign": {}, "overrides": {"mapping": {"hide_below": "great"}}}, "hide_below"),
    ({"campaign": {}, "overrides": {"signals_from": "quiet"}}, "signals_from"),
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
               if name != "quest"]
    assert len(markers) == len(set(markers))
    assert not any("background" in values for values in categories.values())
    tiers = loot_policy_styles.LEVELS
    assert list(tiers) == ["hidden", "quiet", "on_the_way", "notable", "detour", "valuable", "wanted", "top"]
    assert sorted(tier["font"] for tier in tiers.values()) == [tier["font"] for tier in tiers.values()]
    volumes = [tier["signal"]["volume"] for tier in tiers.values() if "signal" in tier]
    assert sorted(volumes) == volumes
    # Every shown level from on the way up can carry the route signals; signals_from chooses which do.
    assert [level for level, tier in tiers.items() if "signal" in tier] == list(loot_policy_styles.SIGNAL_LEVELS)
    for category, colors in categories.items():
        if category == "quest":
            continue
        for level in list(tiers)[1:-1]:
            style = loot_policy_styles.filter_style(category, level, "Rare")
            # The label has the rarity's colour, as text or as the wanted fill, and the type's border
            # from notable up (a white one for a plain type at wanted).
            if level == "wanted":
                assert style["SetBackgroundColor"] == loot_policy_styles.RARITY_COLOURS["Rare"]
            else:
                assert style["SetTextColor"] == loot_policy_styles.RARITY_COLOURS["Rare"]
                assert style.get("SetBackgroundColor") == tiers[level].get("background")
            if level in ("notable", "detour", "valuable") or level == "wanted" and colors.get("gear"):
                assert style["SetBorderColor"] == colors.get("border", colors.get("text"))
            elif level == "wanted":
                assert style["SetBorderColor"] == "255 255 255 255"
            else:
                assert "SetBorderColor" not in style
            route = loot_policy_styles.has_signals(level)
            # The short beam of valuable drops is part of their look; the lasting beam is a signal.
            assert style.get("PlayEffect") == (colors["colour"] if route else f"{colors['colour']} Temp"
                                               if level == "valuable" else None)
            assert ("MinimapIcon" in style) == route


def test_map_bands_hide_below_and_base_coverage(store, ladder, game):
    shared = loot_policy.default_shared_policy()
    plan = new_plan("With maps", "storm-caster", base="Default")
    (store.dir / "Default.filter").write_text('Show\n\tSetFontSize 41\n')
    compiler = PlanCompiler(store, ladder, shared_policy=shared)
    samples = [
        _sample(make_item({"base_type": "Orb of Transmutation", "area_level": level}, game=game))
        for level in (64, 70, 80)
    ]
    samples.append(_sample(make_item({"base_type": "Iron Ring", "area_level": 80}, game=game)))
    rows = compare_policy(plan, compiler, samples)
    # Currency is left to the base filter, which has no tier tags here, so nothing hides it, but
    # from Waystone Tier 11 the shipped bands hide a single Orb of Transmutation.
    assert [row["tier"] for row in rows] == [None, None, "hidden", "hidden"]
    assert all(row["filter"]["shown"] for row in rows[:2]) and rows[0]["decidedByBase"]
    assert not rows[2]["filter"]["shown"]
    assert not rows[-1]["decidedByBase"]
    assert all(not row["disagreements"] for row in rows), rows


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
    compiler = PlanCompiler(store, ladder, shared_policy={}, unique_source=library)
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


def test_defence_backgrounds_are_gone_and_early_talismans(ladder):
    """Campaign armour looks like any wanted gear whatever defence_colours says; Talismans show up to The Red Vale."""
    profile = {"campaign": {"defence": [{"allow": ["armour", "evasion", "energy_shield", "armour/energy_shield"]}],
                             "gear_rarities": ["Magic", "Rare"]}}
    shared = loot_policy.default_shared_policy()
    assert "defence_colours" not in shared["campaign"]
    from poe2agent.filter_store import Milestones

    resolve = Milestones(ladder).level
    looks = []
    for colours in (None, True, False):
        campaign = profile["campaign"] if colours is None else {**profile["campaign"], "defence_colours": colours}
        # The key is still accepted, so saved settings that have it keep loading.
        loot_policy.validate_policy({"campaign": campaign})
        loot_policy.validate_shared_policy({"campaign": {"defence_colours": bool(colours)}})
        rules = loot_policy.rules_for(loot_policy.effective_policy({"campaign": campaign}, shared), resolve)
        defence = [rule for rule in rules if rule["name"].startswith("policy-defence-")]
        assert len(defence) == 8 and not any("defence" in rule for rule in defence)
        for rule in defence:
            assert rule["style"] == loot_policy_styles.filter_style("wanted_gear", rule["tier"], rule["rarity"])
        looks.append([rule["style"] for rule in defence])
    assert looks[0] == looks[1] == looks[2]
    assert not hasattr(loot_policy_styles, "DEFENCE_COLOURS") and not hasattr(loot_policy_styles, "defence_style")
    with pytest.raises(FilterError):
        loot_policy.validate_policy({"campaign": {"defence_colours": "yes"}})
    effective = loot_policy.effective_policy(profile, shared)
    rules = loot_policy.rules_for(effective, resolve)

    talisman = [rule for rule in rules if rule["kind"] == "wanted" and rule["wanted"]["name"] == "Talismans"]
    assert talisman and all(rule["from"] == 1 and rule["to"] == 6 and rule["tier"] == "wanted" for rule in talisman)


def test_relics_and_identified_jewellery(stash_repoe, tmp_path, ladder):
    game = GameItems(stash_repoe)
    store = FilterStore(tmp_path, game)
    shared = loot_policy.default_shared_policy()
    shared["relics"] = {"rarities": ["Magic", "Unique"], "levels": {"Magic": "detour"}}
    plan = new_plan("Trial and Breach", "storm-caster")
    compiler = PlanCompiler(store, ladder, shared_policy=shared)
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
    # A Unique relic is left to NeverSink's Unique tiers.
    assert [row["tier"] for row in rows[:3]] == ["hidden", "detour", None]
    # A chase mod (spell skill levels) makes the amulet top on its own; Breach rings are wanted.
    assert [row["tier"] for row in rows[3:]] == ["detour", "top", "top", "detour", "wanted"], rows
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
    mods["RingSpellLevels1"] = {
        **template, "name": "of Jordan", "generation_type": "suffix", "groups": ["RingSpellLevels"],
        "stats": [{"id": "spell_skill_gem_level_+"}], "text": "+1 to Level of all Spell Skills", "required_level": 45,
    }
    (tmp_path / "mods.json").write_text(json.dumps(mods), encoding="utf-8")

    defaults = loot_policy.default_shared_policy()["jewellery"]
    shipped = loot_policy.jewellery_rules(defaults, GameItems(tmp_path))
    names = {f"poe2-agent rule: {rule['name']}": rule["tier"] for rule in shipped}
    filter_ = Filter(blocks=[rule_block(rule, rule["from"], rule["to"]) for rule in shipped])
    # A Breach ring is wanted whatever its mods: one or two wanted mods never lower it. The chase
    # mod alone makes it top, with the route signals.
    for affixes, level in (([], "wanted"), (["Exhausting"], "wanted"), (["Exhausting", "Spirited"], "wanted"),
                           (["of Jordan"], "top")):
        result = evaluate(filter_, FilterItem("Rings", "Breach Ring", rarity="Rare", item_level=82, identified=True,
                                              explicit_mods=affixes))
        assert names[result["comment"]] == level, (affixes, result)
        assert {"PlayAlertSound", "PlayEffect", "MinimapIcon"} <= result["style"].keys()

    # Without a base level the modifier counts decide, which shows the tiers the Genesis pool admits.
    config = {**defaults, "bases": {}}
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
                assert result["style"]["SetFontSize"] == str(loot_policy_styles.LEVELS["on_the_way"]["font"])


def test_shared_base_uniques_and_chance_search(store, ladder, game):
    plan = new_plan("Chance bases", "storm-caster")
    shared = loot_policy.default_shared_policy()
    # Only the account's own chance bases are generated rules; NeverSink's chancing tiers cover
    # the rest. The Unique's drop level, when the library has it, sets the item level.
    shared["chance_bases"]["always_include"].append({"base": "Iron Ring", "unique": "Rare Ring"})
    uniques = [
        {"name": "Cheap Ring", "base": "Iron Ring"},
        {"name": "Rare Ring", "base": "Iron Ring", "dropLevel": 40},
    ]
    compiler = PlanCompiler(store, ladder, shared_policy=shared, unique_source=lambda: uniques)
    samples = [
        _sample(make_item({"base_type": "Iron Ring", "rarity": "Unique", "area_level": 75}, game=game)),
        _sample(make_item({"base_type": "Iron Ring", "rarity": "Normal", "item_level": 39}, game=game)),
        _sample(make_item({"base_type": "Iron Ring", "rarity": "Normal", "item_level": 40}, game=game)),
        _sample(make_item({"base_type": "Iron Ring", "rarity": "Normal", "item_level": 40, "corrupted": True}, game=game)),
    ]
    rows = compare_policy(plan, compiler, samples)
    # Uniques are left to the base filter's tiers.
    assert [row["tier"] for row in rows] == [None, "quiet", "detour", "quiet"]
    assert [row.get("searchChance", False) for row in rows] == [False, False, True, False]
    assert all(not row["disagreements"] for row in rows), rows
    report = compiler.compile(plan, write=False)
    assert "uniqueBases" not in report and "chanceBases" not in report


def test_map_collection_and_crafting_flows(store, ladder, game):
    plan = new_plan("Map collection", "storm-caster")
    shared = loot_policy.default_shared_policy()
    shared["crafting_bases"]["add"] = ["Twig Circlet"]
    compiler = PlanCompiler(store, ladder, shared_policy=shared)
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
    # Tier 4 magic item is a top drop.
    assert [row["tier"] for row in rows] == [
        # Small Gold is hidden from Waystone Tier 15.
        "detour", "on_the_way", "on_the_way", "top", "wanted", "detour", "hidden", "on_the_way", "hidden",
        # Quality above 20% is no longer exceptional by default: only extra sockets are.
        # Item level 82 crafting bases show at valuable for every class. A rare boot below the
        # reroll item level is quiet in its band; from the next one it is below item level 82, so hidden.
        "detour", "hidden", "wanted", "hidden", "valuable", "valuable",
    ]
    for index, flow in ((2, "unidentified"), (11, "reroll"), (13, "crafting")):
        assert flow in rows[index]["searchFlows"], rows[index]
    assert all(not row["disagreements"] for row in rows), rows


def test_store_copy_and_active_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("POE2AGENT_FILTER_DIR", str(tmp_path / "game-filters"))
    plans = PlanStore()
    shared = {"campaign": {"currency": {"hide": {"bases": ["Scroll of Wisdom"]}}}}
    plans.save_shared_policy(shared)
    plan = new_plan("Mage policy", "storm-caster", output="Mage filter", classes=["Staves", "Foci"])
    plans.save(plan)
    clone = plans.copy_profile("Mage policy", "Second mage")
    assert [plan["name"] for plan in plans.all()] == ["Mage policy", "Second mage"]
    assert clone["policy"] == plan["policy"] and clone["output"] == "Second mage"
    assert clone["policy"]["campaign"]["weapons"] == ["Staves"]
    assert clone["policy"]["campaign"]["offhand"] == ["Foci"]
    assert "currency" not in clone["policy"]["campaign"]
    assert plans.shared_policy()["campaign"]["currency"] == shared["campaign"]["currency"]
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

def test_legacy_price_rules_are_left_out(store, ladder, monkeypatch):
    monkeypatch.setattr("poe2agent.filter_store._now", lambda: "2026-02-01T00:00:00Z")
    (store.dir / "Golden base.filter").write_text("Show\n\tClass == \"Wands\"\n\tSetFontSize 30\n")
    plan = {"name": "Priced legacy", "base": "Golden base", "rules": [
        {"name": "worth", "action": "show", "price": {"min": 0.05, "unit": "exalted"},
         "match": {"Class": ["Stackable Currency"]}, "style": "currency", "from": "act:2"},
    ]}
    compiler = PlanCompiler(store, ladder)
    built, _, _ = compiler.build(plan)
    # Filters no longer use prices: the old price rule is left out and the base filter stays.
    assert "worth" not in built.render() and 'Class == "Wands"' in built.render()
    report = compiler.compile_built(plan, (built, *compiler.build(plan)[1:]), mapping_coverage=False)
    assert any("worth" in warning and "price" in warning for warning in report["warnings"])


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
    timeline = compiler.timeline(plan, levels=[70])
    assert report["generatedRuleCount"]
    assert searches["searches"]["keep"]
    assert not {"priceCache", "priceSources", "prices"} & (report.keys() | searches.keys() | timeline.keys())
    assert not (tmp_path / "prices").exists()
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
    compiler = PlanCompiler(store, ladder, shared_policy=loot_policy.default_shared_policy())
    _, ranges, _ = compiler.build(new_plan("Default rules", "storm-caster"))
    rules = [entry["rule"] for entry in ranges if entry["rule"].get("generated")]

    def body(rule):
        return {key: value for key, value in rule.items() if key not in {"name", "from", "to"}}

    assert not [(left["name"], right["name"]) for left in rules for right in rules
                if left["to"] == right["from"] and body(left) == body(right)]
    # No generated rule chooses items by price any more.
    assert not [rule["name"] for rule in rules if "price" in rule]


def test_campaign_unique_tier_and_map_fallback(store, ladder):
    shared = loot_policy.default_shared_policy()
    shared["campaign"]["levels"] = {"unique": "wanted"}
    shared["campaign"]["currency"] = {"hide": {"classes": ["Rings"]}}
    plan = new_plan("Unique tiers", "storm-caster", base="Hiding")
    (store.dir / "Hiding.filter").write_text("Hide\n\tRarity Unique\n", encoding="utf-8")
    compiler = PlanCompiler(store, ladder, shared_policy=shared)
    samples = [_sample(FilterItem("Rings", "Iron Ring", rarity="Unique", area_level=area)) for area in (50, 70)]
    rows = compare_policy(plan, compiler, samples)
    # The campaign level wins in the campaign. In maps the base filter's Unique tiers decide, and
    # its Hide blocks do not hide a Unique.
    assert [row["tier"] for row in rows] == ["wanted", None]
    assert rows[0]["verdict"] == "keep" and rows[1]["decidedByBase"]
    assert all(row["filter"]["shown"] for row in rows)
    assert not any(row["disagreements"] for row in rows)


def test_base_filter_route_signals_stay_only_for_apex_drops(store, ladder):
    (store.dir / "Loud.filter").write_text(
        "Show\n\tBaseType == \"Minor Base\"\n\tSetFontSize 40\n\tPlayAlertSound 2 300\n\tPlayEffect White\n"
        "\tMinimapIcon 1 White Cross\n"
        "Show\n\tBaseType == \"Apex Base\"\n\tPlayAlertSound 1 300\n\tMinimapIcon 0 Red Diamond\n"
        "Show\n\tBaseType == \"Loud Base\"\n\tPlayAlertSound 6 300\n"
        "Show # $type->currency $tier->restex !utility_unknownitem\n\tBaseType == \"New Base\"\n\tSetFontSize 45\n"
        "\tPlayAlertSound 3 300\n\tPlayEffect Pink\n\tMinimapIcon 0 Pink Pentagon\n"
        "Show # $type->questlikeexception $tier->questitems\n\tBaseType == \"Quest Base\"\n\tPlayAlertSound 3 300\n"
        "\tMinimapIcon 0 Green Pentagon\n", encoding="utf-8")
    compiler = PlanCompiler(store, ladder, shared_policy=loot_policy.default_shared_policy())
    bases = {}
    wizard, *_ = compiler.build(new_plan("Wizard", "storm-caster", base="Loud"), bases=bases)

    def look(compiled, name):
        # The base filter's own block, since the generated campaign rules come first.
        block = next(block for block in compiled.blocks if f'"{name}"' in block.text())
        return {keyword: " ".join(values) for keyword, values in block.style().items()}

    # A minor base signal loses its sound, beam and icon but keeps its look.
    assert look(wizard, "Minor Base") == {"SetFontSize": "40"}
    # An apex drop keeps its icon and gets the one top sound, whatever NeverSink chose.
    assert look(wizard, "Apex Base") == {"PlayAlertSound": "6 300", "MinimapIcon": "0 Red Diamond"}
    assert look(wizard, "Loud Base") == {"PlayAlertSound": "6 300"}
    # NeverSink's unknown items are loud to be noticed, not for their worth: they stay shown, silent.
    assert look(wizard, "New Base") == {"SetFontSize": "45"}
    assert look(wizard, "Quest Base") == {"PlayAlertSound": "3 300", "MinimapIcon": "0 Green Pentagon"}
    # The cached base filter is not changed, and a hand-written plan keeps the base as it is.
    hand, *_ = compiler.build({"name": "Hand", "base": "Loud", "rules": []}, bases=bases)
    assert look(hand, "Minor Base")["MinimapIcon"] == "1 White Cross"


def test_shared_saves_store_deltas_and_null_resets(tmp_path, monkeypatch):
    store = PlanStore(tmp_path)
    path = tmp_path / PlanStore.SHARED_FILE
    original = loot_policy.default_shared_policy
    store.save_shared_policy({"signals_from": "detour", "gold": {"large_stack": 700}})
    assert json.loads(path.read_text(encoding="utf-8")) == {"signals_from": "detour", "gold": {"large_stack": 700}}

    def future_defaults():
        settings = original()
        settings["signals_from"] = "valuable"
        settings["gold"]["quiet_from"] = "waystone:12"
        return settings

    monkeypatch.setattr(loot_policy, "default_shared_policy", future_defaults)
    current = store.shared_policy()
    assert current["signals_from"] == "detour"
    assert current["gold"] == {"large_stack": 700, "quiet_from": "waystone:12", "hide_small_from": "waystone:15"}
    reset = store.save_shared_policy({"signals_from": None, "gold": None})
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
    first = store.save_shared_policy({"signals_from": "valuable"})
    second = store.save_shared_policy({"gems": {"min_gem_level": 21}})
    assert second["signals_from"] == first["signals_from"] == "valuable"
    assert second["mapping"] == loot_policy.default_shared_policy()["mapping"]
    assert second["gems"] == {"min_gem_level": 21}
    with pytest.raises(FilterError, match="signals_from"):
        store.save_shared_policy({"signals_from": "quiet"})
    with pytest.raises(FilterError, match="not a policy field"):
        check_plan({"name": "Wrong owner", "policy": {"campaign": {"currency": {}}}})
