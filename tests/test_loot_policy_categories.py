"""Quality currency, relic size, mapping always-show, unidentified tier and chance base settings."""

import json
from pathlib import Path

import pytest

from poe2agent import loot_policy
from poe2agent.filter_store import FilterStore, GameItems, Milestones, PlanCompiler, PlanStore, new_plan, plan_rules
from poe2agent.filters import FilterError, FilterItem
from poe2agent.loot_policy_schema import validate_document
from poe2agent.loot_policy_search import compare_policy
from test_filters import ladder  # noqa: F401
from test_loot_policy import _sample

MAPS = loot_policy.MAPS_AREA_LEVEL
T16 = loot_policy.WAYSTONE_TIER_OFFSET + 16


@pytest.fixture
def game(tmp_path: Path) -> GameItems:
    repoe = tmp_path / "repoe"
    repoe.mkdir()
    classes = {"StackableCurrency": {"name": "Stackable Currency"}, "Relic": {"name": "Relics"},
               "SoulCore": {"name": "Augment"}, "Jewel": {"name": "Jewels"}, "TowerAugmentation": {"name": "Tablet"},
               "QuestItem": {"name": "Quest Items"}, "UncutSkillGemStackable": {"name": "Uncut Skill Gems"},
               "Ring": {"name": "Rings"}, "Belt": {"name": "Belts"}, "Boots": {"name": "Boots"}}
    bases = {}
    for name, item_class, width, height in (
        ("Blacksmith's Whetstone", "StackableCurrency", 1, 1), ("Glassblower's Bauble", "StackableCurrency", 1, 1),
        ("Exalted Orb", "StackableCurrency", 1, 1), ("Orb of Transmutation", "StackableCurrency", 1, 1),
        ("Urn Relic", "Relic", 1, 2), ("Amphora Relic", "Relic", 1, 3), ("Tapestry Relic", "Relic", 3, 1),
        ("Coffer Relic", "Relic", 2, 2), ("Iron Rune", "SoulCore", 1, 1), ("Emerald", "Jewel", 1, 1),
        ("Breach Tablet", "TowerAugmentation", 1, 1), ("Quest token", "QuestItem", 1, 1),
        ("Uncut Skill Gem", "UncutSkillGemStackable", 1, 1), ("Gold Ring", "Ring", 1, 1),
        ("Heavy Belt", "Belt", 2, 1), ("Rattling Sabatons", "Boots", 2, 2),
    ):
        bases[name] = {"name": name, "item_class": item_class, "drop_level": 1, "release_state": "released",
                       "inventory_width": width, "inventory_height": height}
    (repoe / "base_items.json").write_text(json.dumps(bases))
    (repoe / "item_classes.json").write_text(json.dumps(classes))
    return GameItems(repoe)


@pytest.fixture(autouse=True)
def _milestones(ladder):  # noqa: F811
    global LEVEL
    LEVEL = Milestones(ladder).level


LEVEL = None


def decide(shared: dict, game, item: FilterItem, price=None, campaign: bool = True):
    """The first policy decision for an item, with the storm caster campaign or a mapping-only profile."""
    profile = loot_policy.storm_caster_policy() if campaign else {"overrides": {"mapping": {}}}
    effective = loot_policy.effective_policy(profile, shared)
    rules = loot_policy.rules_for(effective, LEVEL, catalogue=lambda: [], game=game)
    return loot_policy.policy_decision(loot_policy.decision_blocks(rules), item, price)


def shared(**changes) -> dict:
    return loot_policy.merge_shared(loot_policy.default_shared_policy(), changes)


def tier(decision) -> str | None:
    return None if decision is None else decision["tier"]


def test_small_gold_can_be_hidden_in_maps(game):
    def gold(stack, area, settings):
        item = FilterItem("Stackable Currency", "Gold", stack_size=stack, area_level=area)
        return tier(decide(shared(gold=settings), game, item, {"fixed": True}))

    default = {"large_stack": 500, "quiet_from": "waystone:11"}
    assert gold(100, T16, default) == "quiet"
    hiding = {**default, "hide_small_from": "waystone:11"}
    assert gold(100, T16, hiding) == "hidden"
    assert gold(500, T16, hiding) == "on_the_way"
    # Earlier in maps small gold still shows; the campaign is untouched.
    assert gold(100, loot_policy.WAYSTONE_TIER_OFFSET + 5, hiding) == "on_the_way"
    assert gold(100, 30, hiding) == "on_the_way"


# 1. Quality currency

def test_quality_currency_is_hidden_below_the_hide_floor(game):
    item = FilterItem("Stackable Currency", "Glassblower's Bauble", area_level=T16)
    cheap = {"exalted": 0.5, "source": "live"}
    decision = decide(shared(), game, item, cheap)
    assert decision["tier"] == "hidden" and decision["name"].startswith("policy-currency-protected-quality-below")
    # The same worth hides other drops under the Waystone Tier 16 floor of 3 Exalted Orbs.
    assert tier(decide(shared(), game, FilterItem("Rings", "Gold Ring", area_level=T16), cheap)) == "hidden"
    # Without a live price the floor cannot tell, so the drop stays barely shown.
    assert tier(decide(shared(), game, item, {"exalted": 0.5, "source": "last-good"})) == "quiet"
    # below_floor: quiet restores the earlier behaviour.
    quiet = shared(mapping={"currency": {"below_floor": "quiet"}})
    decision = decide(quiet, game, item, cheap)
    assert decision["tier"] == "quiet" and decision["name"].startswith("policy-currency-protected-quality")


def test_quality_currency_follows_the_worth_ladder(game):
    item = FilterItem("Stackable Currency", "Blacksmith's Whetstone", area_level=T16)
    assert tier(decide(shared(), game, item, {"exalted": 3, "source": "live"})) == "detour"
    assert tier(decide(shared(), game, item, {"exalted": 6, "source": "live"})) == "valuable"
    # A base listed in always_show with a level is pinned at that level, even below the floor.
    pinned = shared(mapping={"currency": {"always_show": {"bases": ["Blacksmith's Whetstone"], "level": "top"}}})
    assert tier(decide(pinned, game, item, {"exalted": 3, "source": "live"})) == "top"
    scrap = FilterItem("Stackable Currency", "Armourer's Scrap", area_level=T16)
    wanted = shared(mapping={"currency": {"always_show": {"bases": ["Armourer's Scrap"], "level": "wanted"}}})
    assert tier(decide(wanted, game, scrap, {"exalted": 0.5, "source": "live"})) == "wanted"
    # Without a level the base is only priced, so under the floor it is hidden.
    unlevelled = shared(mapping={"currency": {"always_show": {"bases": ["Armourer's Scrap"]}}})
    assert tier(decide(unlevelled, game, scrap, {"exalted": 0.5, "source": "live"})) == "hidden"


def test_quality_currency_switch_restores_previous_behaviour(game):
    bauble = FilterItem("Stackable Currency", "Glassblower's Bauble", area_level=T16)
    off = shared(mapping={"bands": [{"from": 16, "overrides": {"currency": {
        "quality_never_hide": False, "hide_below": {"value": 3, "unit": "exalted"}}}}]})
    decision = decide(off, game, bauble, {"exalted": 0.5, "source": "live"})
    assert "quality" not in decision["name"]
    pinned = shared(mapping={"bands": [{"from": 16, "overrides": {"currency": {
        "quality_never_hide": False, "hide_below": {"value": 3, "unit": "exalted"},
        "always_show": {"bases": ["Blacksmith's Whetstone"], "level": "top"}}}}]})
    whetstone = FilterItem("Stackable Currency", "Blacksmith's Whetstone", area_level=T16)
    assert tier(decide(pinned, game, whetstone, {"exalted": 0.5, "source": "live"})) == "top"


def test_class_wide_always_show_does_not_pin_quality_currency(game):
    pinned = shared(mapping={"currency": {"always_show": {"classes": ["Stackable Currency"], "level": "top"}}})
    whetstone = FilterItem("Stackable Currency", "Blacksmith's Whetstone", area_level=T16)
    assert tier(decide(pinned, game, whetstone, {"exalted": 0.5, "source": "live"})) == "hidden"
    assert tier(decide(pinned, game, whetstone, {"exalted": 3, "source": "live"})) == "detour"
    other = FilterItem("Stackable Currency", "Orb of Transmutation", area_level=T16)
    assert tier(decide(pinned, game, other, {"exalted": 0.5, "source": "live"})) == "top"
    hidden = shared(mapping={"currency": {"always_show": {"classes": ["Stackable Currency"], "level": "top"},
                                          "hide": {"bases": ["Blacksmith's Whetstone"]}}})
    assert tier(decide(hidden, game, whetstone, {"exalted": 6, "source": "live"})) == "hidden"


def test_quality_currency_settings_ignore_case(game):
    whetstone = FilterItem("Stackable Currency", "Blacksmith's Whetstone", area_level=T16)
    pinned = shared(mapping={"currency": {"always_show": {"bases": ["blacksmith's whetstone"], "level": "top"}}})
    assert tier(decide(pinned, game, whetstone, {"exalted": 3, "source": "live"})) == "top"
    hidden = shared(mapping={"currency": {"hide": {"bases": ["BLACKSMITH'S WHETSTONE"]}}})
    assert tier(decide(hidden, game, whetstone, {"exalted": 0.5, "source": "live"})) == "hidden"


def test_compiled_filter_agrees_with_policy_for_quality_currency(game, ladder, tmp_path):  # noqa: F811
    settings = shared(mapping={"currency": {"always_show": {"classes": ["Stackable Currency"]},
                                            "hide": {"classes": ["Stackable Currency"]}}})
    prices = {"league": "Fixture", "fetched": "2026-01-01T00:00:00Z", "items": {
        name: {"name": name, "category": "Currency", "exalted": value, "divine": value / 100, "volume": 10**6}
        for name, value in (("Blacksmith's Whetstone", 6), ("Glassblower's Bauble", 0.5), ("Exalted Orb", 1))}}
    compiler = PlanCompiler(FilterStore(tmp_path, game), ladder, lambda _: prices, settings,
                            history_source=lambda *args, **kwargs: {}, unique_source=lambda: [],
                            stash_price_source=lambda *args: {})
    samples = [_sample(FilterItem("Stackable Currency", name, area_level=T16), value, "Currency")
               for name, value in (("Blacksmith's Whetstone", 6), ("Glassblower's Bauble", 0.5))]
    rows = compare_policy(new_plan("Maps", "storm-caster"), compiler, samples)
    # NeverSink's B tier starts at 6 Exalted Orbs.
    assert [row["tier"] for row in rows] == ["valuable", "hidden"]
    assert all(not row["disagreements"] for row in rows), rows
    assert rows[0]["filter"]["style"]["SetFontSize"] == "43" and rows[1]["filter"]["visibility"] == "Hide"


def test_exalted_orbs_follow_the_floor_unless_pinned_with_a_level(game):
    item = FilterItem("Stackable Currency", "Exalted Orb", area_level=T16)
    cheap = {"exalted": 1, "source": "live"}
    assert tier(decide(shared(), game, item, cheap)) == "hidden"
    assert tier(decide(shared(mapping={"currency": {"below_floor": "quiet"}}), game, item, cheap)) == "quiet"
    pinned = shared(mapping={"currency": {"always_show": {"bases": ["Exalted Orb"], "level": "on_the_way"}}})
    assert tier(decide(pinned, game, item, cheap)) == "on_the_way"
    # The campaign has no floor, so nothing there is hidden for its price.
    assert tier(decide(shared(), game, FilterItem("Stackable Currency", "Exalted Orb", area_level=40), cheap)) != "hidden"


def test_campaign_floor_never_hides_crafting_currency(game):
    # A campaign floor only applies its old quiet treatment; floor hides are for maps.
    floored = shared(campaign={"currency": {"hide_below": {"value": 2, "unit": "exalted"}}})
    for name in ("Exalted Orb", "Blacksmith's Whetstone", "Orb of Transmutation"):
        item = FilterItem("Stackable Currency", name, area_level=40)
        assert tier(decide(floored, game, item, {"exalted": 1, "source": "live"})) != "hidden", name
    # Other priced drops under a campaign floor are not decided by a floor rule either; the
    # campaign's own rules decide them.
    fragment = FilterItem("Map Fragments", "Crisis Fragment", area_level=40)
    decision = decide(floored, game, fragment, {"exalted": 0.5, "source": "live"})
    assert "below" not in decision["name"], decision["name"]
    assert not [rule for rule in loot_policy.rules_for(loot_policy.effective_policy(loot_policy.storm_caster_policy(), floored),
                                                       LEVEL, catalogue=lambda: [], game=game)
                if rule["action"] == "hide" and rule.get("price", {}).get("live_only") and rule["from"] < MAPS]


def test_socketables_stay_shown_below_the_floor(game):
    rune = FilterItem("Augment", "Iron Rune", area_level=T16)
    assert tier(decide(shared(), game, rune, {"exalted": 0.1, "source": "live"})) == "on_the_way"
    # A Divine Orb's worth is still top.
    whetstone = FilterItem("Stackable Currency", "Blacksmith's Whetstone", area_level=T16)
    assert tier(decide(shared(), game, whetstone, {"exalted": 500, "divine": 1.2, "source": "live"})) == "top"


def test_below_floor_validation():
    with pytest.raises(FilterError, match="below_floor"):
        loot_policy.validate_shared_policy(shared(mapping={"currency": {"below_floor": "minimal"}}))
    validate_document("shared", {"mapping": {"currency": {"below_floor": "quiet"}}})
    with pytest.raises(FilterError):
        validate_document("shared", {"mapping": {"currency": {"below_floor": "show"}}})


def test_quality_switch_validation():
    with pytest.raises(FilterError, match="quality_never_hide"):
        loot_policy.validate_shared_policy(shared(mapping={"currency": {"quality_never_hide": "yes"}}))


# 2. Relic size

@pytest.mark.parametrize("name, rarity, area, expected", [
    ("Amphora Relic", "Magic", T16, "hidden"),
    ("Tapestry Relic", "Rare", T16, "hidden"),
    ("Urn Relic", "Magic", T16, "on_the_way"),
    ("Coffer Relic", "Normal", T16, "on_the_way"),
    ("Amphora Relic", "Magic", 40, "on_the_way"),
])
def test_default_hides_three_cell_relics_in_maps(game, name, rarity, area, expected):
    item = FilterItem("Relics", name, rarity=rarity, area_level=area)
    assert tier(decide(shared(), game, item)) == expected


def test_relic_size_never_hides_uniques_and_is_configurable(game):
    unique = FilterItem("Relics", "Amphora Relic", rarity="Unique", area_level=T16)
    assert tier(decide(shared(), game, unique)) != "hidden"
    four = shared(relics={"hide_non_unique_sizes": [4]})
    assert tier(decide(four, game, FilterItem("Relics", "Coffer Relic", rarity="Magic", area_level=T16))) == "hidden"
    assert tier(decide(four, game, FilterItem("Relics", "Amphora Relic", rarity="Magic", area_level=T16))) == "on_the_way"
    with pytest.raises(FilterError, match="hide_non_unique_sizes"):
        loot_policy.validate_shared_policy(shared(relics={"hide_non_unique_sizes": [9]}))


# 3. Mapping always-show

def test_quest_items_show_in_maps(game, ladder):  # noqa: F811
    item = FilterItem("Quest Items", "Quest token", area_level=T16)
    assert tier(decide(shared(), game, item)) == "detour"
    assert tier(decide(shared(), game, item, campaign=False)) == "detour"
    off = shared(mapping={"always_show": {"quest": False}})
    assert decide(off, game, item) is None
    plan = {"name": "Plan", "policy": loot_policy.storm_caster_policy(), "rules": [
        {"name": "hide-all", "action": "hide", "match": {}}]}
    rules = plan_rules(plan, Milestones(ladder), shared(), game=game, catalogue=lambda: [])
    assert rules[0]["name"] == "policy-quest" and (rules[0]["from"], rules[0]["to"]) == (1, None)


def test_price_floors_do_not_hide_always_shown_categories(game):
    cheap = {"exalted": 0.1, "source": "live"}
    rune = FilterItem("Augment", "Iron Rune", area_level=T16)
    assert tier(decide(shared(), game, rune, cheap)) == "on_the_way"
    assert tier(decide(shared(mapping={"always_show": {"socketables": False}}), game, rune, cheap)) == "hidden"
    gem = FilterItem("Uncut Skill Gems", "Uncut Skill Gem", area_level=T16)
    assert tier(decide(shared(), game, gem, cheap)) == "on_the_way"
    rules = loot_policy.rules_for(loot_policy.effective_policy(loot_policy.storm_caster_policy(), shared()), LEVEL,
                                  catalogue=lambda: [], game=game)
    names = {rule["name"] for rule in rules if rule["kind"] == "always_show"}
    assert {"policy-always-uncut_gems-65", "policy-always-socketables-65", "policy-always-jewels-65",
            "policy-always-tablets-65"} <= names
    assert all(rule["from"] >= MAPS for rule in rules if rule["kind"] == "always_show")


def test_always_show_keeps_higher_tiers_and_explicit_choices(game):
    rune = FilterItem("Augment", "Iron Rune", area_level=T16)
    assert tier(decide(shared(), game, rune, {"exalted": 6, "source": "live"})) == "valuable"
    jewel = FilterItem("Jewels", "Emerald", rarity="Rare", area_level=T16)
    assert tier(decide(shared(), game, jewel)) == "detour"
    # A disabled jewel highlight falls back to the hidden gear rule, which always-show lifts.
    no_jewels = shared(mapping={"collectables": {"jewels": False}})
    assert tier(decide(no_jewels, game, jewel)) == "on_the_way"
    assert tier(decide(shared(mapping={"collectables": {"jewels": False}, "always_show": {"jewels": False}}),
                       game, jewel)) == "hidden"
    # Gear can still be kept barely shown instead.
    assert tier(decide(shared(mapping={"other_gear": "quiet", "collectables": {"jewels": False},
                                       "always_show": {"jewels": False}}), game, jewel)) == "quiet"
    # Tablet rarities remain an explicit choice.
    tablet = FilterItem("Tablet", "Breach Tablet", rarity="Normal", area_level=T16)
    assert tier(decide(shared(), game, tablet)) == "hidden"
    assert tier(decide(shared(), game, FilterItem("Tablet", "Breach Tablet", rarity="Magic", area_level=T16))) == "detour"


def test_always_show_tablets_without_atlas_highlights(game):
    no_atlas = shared(mapping={"collectables": {"atlas": False}})
    tablet = FilterItem("Tablet", "Breach Tablet", rarity="Magic", area_level=T16)
    assert tier(decide(no_atlas, game, tablet)) == "on_the_way"
    both_off = shared(mapping={"collectables": {"atlas": False}, "always_show": {"tablets": False}})
    assert tier(decide(both_off, game, tablet)) == "quiet"
    # The rarity selection still hides unselected tablets without atlas highlights.
    magic_only = shared(mapping={"collectables": {"atlas": False}, "tablets": {"rarities": ["Magic"]}})
    normal = FilterItem("Tablet", "Breach Tablet", rarity="Normal", area_level=T16)
    assert tier(decide(magic_only, game, normal)) == "hidden"
    assert tier(decide(magic_only, game, tablet)) == "on_the_way"


def test_always_show_follows_mapping_bands(game):
    banded = shared(mapping={"bands": [
        *loot_policy.default_shared_policy()["mapping"]["bands"][:-1],
        {"from": 16, "overrides": {**loot_policy.default_shared_policy()["mapping"]["bands"][-1]["overrides"],
                                   "always_show": {"socketables": False}}},
    ]})
    cheap = {"exalted": 0.1, "source": "live"}
    assert tier(decide(banded, game, FilterItem("Augment", "Iron Rune", area_level=T16), cheap)) == "hidden"
    assert tier(decide(banded, game, FilterItem("Augment", "Iron Rune", area_level=T16 - 1), cheap)) == "on_the_way"
    with pytest.raises(FilterError, match="always_show"):
        loot_policy.validate_shared_policy(shared(mapping={"always_show": {"maps": True}}))


# 4. Unidentified tiers by rarity

def test_magic_and_rare_tiers_are_chosen_separately(game):
    settings = shared(mapping={"magic_tiers": [5], "rare_tiers": [3, 4], "rare_level": "wanted", "magic_level": "on_the_way"})
    def item(rarity, rank):
        return FilterItem("Rings", "Gold Ring", rarity=rarity, area_level=T16, unidentified_tier=rank)
    assert tier(decide(settings, game, item("Magic", 5))) == "on_the_way"
    assert tier(decide(settings, game, item("Rare", 3))) == "wanted"
    # The shared unidentified rules put a Tier 5 rare on the way, below magic of the same tier.
    assert tier(decide(settings, game, item("Rare", 5))) == "on_the_way"
    assert tier(decide(settings, game, item("Magic", 3))) != "wanted"


def test_unidentified_defaults_and_saved_rules_without_rarities(game):
    defaults = loot_policy.default_shared_policy()
    assert "rare_tiers" not in defaults["mapping"] and "magic_tiers" not in defaults["mapping"]

    def levels(settings):
        return {(rarity, rank): tier(decide(settings, game, FilterItem(
            "Rings", "Gold Ring", rarity=rarity, area_level=T16, unidentified_tier=rank)))
            for rarity in ("Magic", "Rare") for rank in (4, 5)}

    shipped = levels(defaults)
    assert (shipped["Magic", 5], shipped["Magic", 4], shipped["Rare", 5]) == ("wanted", "detour", "on_the_way")
    # A list saved before rules could name rarities still covers Magic and Rare alike.
    saved = shared(unidentified={"rules": [{"item_tier": 4, "tier": "on_the_way"}, {"item_tier": 5, "tier": "detour"}]})
    loot_policy.validate_shared_policy(saved)
    assert levels(saved) == {("Magic", 4): "on_the_way", ("Magic", 5): "detour",
                             ("Rare", 4): "on_the_way", ("Rare", 5): "detour"}
    legacy = shared(mapping={"magic_tiers": [4]})
    magic = FilterItem("Rings", "Gold Ring", rarity="Magic", area_level=T16, unidentified_tier=4)
    assert tier(decide(legacy, game, magic)) == "detour"
    with pytest.raises(FilterError, match="rare_tiers"):
        loot_policy.validate_shared_policy(shared(mapping={"rare_tiers": [6]}))
    with pytest.raises(FilterError, match="rare_level"):
        loot_policy.validate_shared_policy(shared(mapping={"rare_level": "hidden"}))


# 5. Chance bases

def test_chance_base_list_defaults_and_validation():
    defaults = loot_policy.default_shared_policy()["chance_bases"]["always_include"]
    assert {entry["base"]: entry["unique"] for entry in defaults} == {
        "Heavy Belt": "Headhunter", "Utility Belt": "Mageblood", "Stellar Amulet": "Astramentis",
        "Gold Ring": "Andvarius"}
    edited = shared(chance_bases={"always_include": [{"base": "Heavy Belt", "unique": "Headhunter", "note": "chase"}]})
    assert list(loot_policy.chance_includes(edited["chance_bases"])) == ["Heavy Belt"]
    loot_policy.validate_shared_policy(edited)
    for bad in ([{"base": "Heavy Belt"}], [{"base": "Heavy Belt", "unique": "A"}, {"base": "heavy belt", "unique": "B"}],
                {"Heavy Belt": "Headhunter"}):
        with pytest.raises(FilterError):
            loot_policy.validate_shared_policy(shared(chance_bases={"always_include": bad}))


def test_curated_chance_base_beats_reroll_base(game):
    settings = shared(chance_bases={"always_include": [{"base": "Rattling Sabatons", "unique": "Example"}]})
    boots = FilterItem("Boots", "Rattling Sabatons", area_level=T16 - 6, item_level=70)
    assert tier(decide(settings, game, boots, {"chance": "detour"})) == "detour"
    assert tier(decide(settings, game, boots, {})) == "on_the_way"  # the reroll base still applies


def test_legacy_chance_object_dedupes_base_names_by_case(tmp_path):
    store = PlanStore(tmp_path)
    (store.dir / store.SHARED_FILE).write_text(json.dumps(
        {"chance_bases": {"always_include": {"heavy belt": "Example"}}}))
    entries = store.shared_policy()["chance_bases"]["always_include"]
    assert entries == [{"base": "Heavy Belt", "unique": "Example"}, {"base": "Utility Belt", "unique": "Mageblood"}]


def test_saved_chance_object_is_migrated(tmp_path):
    store = PlanStore(tmp_path)
    (store.dir / store.SHARED_FILE).write_text(json.dumps({"chance_bases": {"always_include": {"Gold Ring": "Andvarius"}}}))
    entries = store.shared_policy()["chance_bases"]["always_include"]
    assert entries == [{"base": "Heavy Belt", "unique": "Headhunter"}, {"base": "Utility Belt", "unique": "Mageblood"},
                       {"base": "Gold Ring", "unique": "Andvarius"}]


def test_schema_exposes_the_new_settings():
    validate_document("shared", {
        "mapping": {"always_show": {"quest": False}, "rare_tiers": [4], "rare_level": "detour",
                    "magic_level": "wanted", "currency": {"quality_never_hide": True}},
        "relics": {"hide_non_unique_sizes": [3]},
        "chance_bases": {"always_include": [{"base": "Gold Ring", "unique": "Andvarius", "note": "rarity"}]},
    })
    with pytest.raises(FilterError):
        validate_document("shared", {"mapping": {"always_show": {"quest": 1}}})
