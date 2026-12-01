"""Quality currency, relic size, mapping always-show, unidentified tier and chance base settings."""

import json
from pathlib import Path

import pytest

from poe2agent import loot_policy
from poe2agent.filter_store import GameItems, Milestones, PlanStore, plan_rules
from poe2agent.filters import FilterError, FilterItem
from poe2agent.loot_policy_schema import validate_document
from test_filters import ladder  # noqa: F401

MAPS = loot_policy.MAPS_AREA_LEVEL
T16 = loot_policy.WAYSTONE_TIER_OFFSET + 16


@pytest.fixture
def game(tmp_path: Path) -> GameItems:
    repoe = tmp_path / "repoe"
    repoe.mkdir()
    classes = {"StackableCurrency": {"name": "Stackable Currency"}, "Relic": {"name": "Relics"},
               "SoulCore": {"name": "Augment"}, "Jewel": {"name": "Jewels"}, "TowerAugmentation": {"name": "Tablet"},
               "QuestItem": {"name": "Quest Items"}, "UncutSkillGemStackable": {"name": "Uncut Skill Gems"},
               "Ring": {"name": "Rings"}, "Belt": {"name": "Belts"}}
    bases = {}
    for name, item_class, width, height in (
        ("Blacksmith's Whetstone", "StackableCurrency", 1, 1), ("Glassblower's Bauble", "StackableCurrency", 1, 1),
        ("Exalted Orb", "StackableCurrency", 1, 1), ("Orb of Transmutation", "StackableCurrency", 1, 1),
        ("Urn Relic", "Relic", 1, 2), ("Amphora Relic", "Relic", 1, 3), ("Tapestry Relic", "Relic", 3, 1),
        ("Coffer Relic", "Relic", 2, 2), ("Iron Rune", "SoulCore", 1, 1), ("Emerald", "Jewel", 1, 1),
        ("Breach Tablet", "TowerAugmentation", 1, 1), ("Quest token", "QuestItem", 1, 1),
        ("Uncut Skill Gem", "UncutSkillGemStackable", 1, 1), ("Gold Ring", "Ring", 1, 1),
        ("Heavy Belt", "Belt", 2, 1),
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


# 1. Quality currency

def test_quality_currency_is_quiet_below_the_hide_floor(game):
    item = FilterItem("Stackable Currency", "Glassblower's Bauble", area_level=T16)
    cheap = {"exalted": 0.5, "source": "live"}
    decision = decide(shared(), game, item, cheap)
    assert decision["tier"] == "quiet" and decision["name"].startswith("policy-currency-protected-quality-below")
    # The same worth hides other drops under the Waystone Tier 16 floor of 3 Exalted Orbs.
    assert tier(decide(shared(), game, FilterItem("Rings", "Gold Ring", area_level=T16), cheap)) == "hidden"


def test_quality_currency_follows_the_worth_ladder(game):
    item = FilterItem("Stackable Currency", "Blacksmith's Whetstone", area_level=T16)
    assert tier(decide(shared(), game, item, {"exalted": 3, "source": "live"})) == "on_the_way"
    assert tier(decide(shared(), game, item, {"exalted": 6, "source": "live"})) == "detour"
    # An always_show level no longer pins quality currency.
    pinned = shared(mapping={"currency": {"always_show": {"bases": ["Blacksmith's Whetstone"], "level": "top"}}})
    assert tier(decide(pinned, game, item, {"exalted": 3, "source": "live"})) == "on_the_way"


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


def test_exalted_orbs_keep_their_protection(game):
    item = FilterItem("Stackable Currency", "Exalted Orb", area_level=T16)
    assert tier(decide(shared(), game, item, {"exalted": 1, "source": "live"})) == "quiet"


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
    assert tier(decide(shared(), game, rune, {"exalted": 6, "source": "live"})) == "detour"
    jewel = FilterItem("Jewels", "Emerald", rarity="Rare", area_level=T16)
    assert tier(decide(shared(), game, jewel)) == "detour"
    # A disabled jewel highlight falls back to the quiet gear rule, which always-show lifts.
    no_jewels = shared(mapping={"collectables": {"jewels": False}})
    assert tier(decide(no_jewels, game, jewel)) == "on_the_way"
    assert tier(decide(shared(mapping={"collectables": {"jewels": False}, "always_show": {"jewels": False}}),
                       game, jewel)) == "quiet"
    # Tablet rarities remain an explicit choice.
    tablet = FilterItem("Tablet", "Breach Tablet", rarity="Normal", area_level=T16)
    assert tier(decide(shared(), game, tablet)) == "hidden"
    assert tier(decide(shared(), game, FilterItem("Tablet", "Breach Tablet", rarity="Magic", area_level=T16))) == "detour"


def test_always_show_follows_mapping_bands(game):
    banded = shared(mapping={"bands": [
        *loot_policy.default_shared_policy()["mapping"]["bands"][:2],
        {"from": 16, "overrides": {**loot_policy.default_shared_policy()["mapping"]["bands"][2]["overrides"],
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
    assert tier(decide(settings, game, item("Rare", 5))) == "detour"  # shared unidentified rule
    assert tier(decide(settings, game, item("Magic", 3))) != "wanted"


def test_default_unidentified_behaviour_is_unchanged(game):
    defaults = loot_policy.default_shared_policy()
    assert "rare_tiers" not in defaults["mapping"] and "magic_tiers" not in defaults["mapping"]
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
