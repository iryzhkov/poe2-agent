"""Late map settings: rares by size, the rising Gold threshold, low tier socketables and small currency stacks."""

import json
from pathlib import Path

import pytest

from poe2agent import loot_policy
from poe2agent.filter_store import GameItems, Milestones, plan_rules, socketable_levels
from poe2agent.filters import Filter, FilterError, FilterItem
from poe2agent.loot_policy_schema import validate_document
from test_filters import ladder  # noqa: F401

OFFSET = loot_policy.WAYSTONE_TIER_OFFSET
CAMPAIGN = 40
SOCKETABLES = {"Iron Rune": "on_the_way", "Lesser Iron Rune": "on_the_way", "Greater Iron Rune": "notable",
               "Soul Core of Tacati": "top"}


def area(tier: int) -> int:
    return OFFSET + tier


@pytest.fixture
def game(tmp_path: Path) -> GameItems:
    repoe = tmp_path / "repoe"
    repoe.mkdir()
    classes = {"StackableCurrency": {"name": "Stackable Currency"}, "SoulCore": {"name": "Augment"},
               "Ring": {"name": "Rings"}, "Boots": {"name": "Boots"}, "Gloves": {"name": "Gloves"}, "Wand": {"name": "Wands"},
               "BodyArmour": {"name": "Body Armours"}, "Bow": {"name": "Bows"}, "Jewel": {"name": "Jewels"}}
    bases = {}
    for name, item_class, width, height in (
        ("Orb of Transmutation", "StackableCurrency", 1, 1), ("Orb of Augmentation", "StackableCurrency", 1, 1),
        ("Greater Orb of Transmutation", "StackableCurrency", 1, 1), ("Breach Splinter", "StackableCurrency", 1, 1),
        ("Splinter of Xoph", "StackableCurrency", 1, 1), ("Gold", "StackableCurrency", 1, 1),
        ("Iron Rune", "SoulCore", 1, 1), ("Lesser Iron Rune", "SoulCore", 1, 1), ("Greater Iron Rune", "SoulCore", 1, 1),
        ("Soul Core of Tacati", "SoulCore", 1, 1), ("Iron Ring", "Ring", 1, 1), ("Rattling Sabatons", "Boots", 2, 2),
        ("Stocky Mitts", "Gloves", 2, 2),
        ("Withered Wand", "Wand", 1, 3), ("Wide Wand", "Wand", 2, 3), ("Plate Vest", "BodyArmour", 2, 3),
        ("Short Bow", "Bow", 2, 4), ("Emerald", "Jewel", 1, 1),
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


def shared(**changes) -> dict:
    return loot_policy.merge_shared(loot_policy.default_shared_policy(), changes)


def decide(settings: dict, game, item: FilterItem, profile: dict | None = None):
    """The level of the first policy decision for an item, or None when the base filter decides."""
    effective = loot_policy.effective_policy(profile or loot_policy.storm_caster_policy(), settings)
    rules = loot_policy.rules_for(effective, LEVEL, catalogue=lambda: [], game=game, socketables=SOCKETABLES)
    decision = loot_policy.policy_decision(loot_policy.decision_blocks(rules), item)
    return None if decision is None else decision["tier"]


def rare(item_class: str, name: str, level: int, **fields) -> FilterItem:
    # Item level 82 by default: a map rare below it shows only from unidentified tier 2.
    return FilterItem(item_class, name, rarity="Rare", area_level=level, **{"item_level": 82, **fields})


def stack(name: str, size: int, level: int) -> FilterItem:
    return FilterItem("Stackable Currency", name, stack_size=size, area_level=level, item_level=level)


def rune(name: str, level: int) -> FilterItem:
    return FilterItem("Augment", name, area_level=level, item_level=level)


def test_shipped_bands_make_late_maps_quieter():
    defaults = loot_policy.default_shared_policy()
    mapping = defaults["mapping"]
    assert (mapping["small_rares"], mapping["big_rares"]) == ("quiet", "quiet")
    assert defaults["gold"] == {"large_stack": 500, "quiet_from": "waystone:11", "hide_small_from": "waystone:15"}
    by_start = {band["from"]: band["overrides"] for band in mapping["bands"]}
    assert by_start[5] == {"hide_below": "quiet"}
    late = {"big_rares": "hide", "socketables_hide_below": "notable", "orb_min_stack": 3, "splinter_min_stack": 5}
    assert by_start[11] == {"hide_below": "notable", **late, "gold_large_stack": 1000}
    assert by_start[15] == by_start[16] == {"hide_below": "detour", **late, "gold_large_stack": 2000}
    loot_policy.validate_shared_policy(defaults)
    # The hide_below bands work as before.
    windows = loot_policy.hide_below_windows(loot_policy.effective_policy(loot_policy.storm_caster_policy(), defaults))
    assert windows == [(area(11), area(15), "notable"), (area(15), None, "detour")]


def test_new_settings_validate_in_shared_settings_and_bands():
    good = {"small_rares": "hide", "big_rares": "quiet", "gold_large_stack": 750, "socketables_hide_below": "detour",
            "orb_min_stack": 2, "splinter_min_stack": 10}
    loot_policy.validate_shared_policy(shared(mapping=good))
    loot_policy.validate_shared_policy(shared(mapping={"bands": [{"from": 3, "overrides": good}]}))
    validate_document("shared", shared(mapping={"bands": [{"from": 3, "overrides": good}]}))
    for field, value in (("small_rares", "show"), ("big_rares", "minimal"), ("gold_large_stack", 0),
                         ("socketables_hide_below", "hidden"), ("orb_min_stack", 0), ("splinter_min_stack", 101)):
        with pytest.raises(FilterError, match=field):
            loot_policy.validate_shared_policy(shared(mapping={field: value}))
        with pytest.raises(FilterError, match=field):
            loot_policy.validate_shared_policy(shared(mapping={"bands": [{"from": 2, "overrides": {field: value}}]}))
    # A profile can override them too.
    loot_policy.validate_policy({**loot_policy.storm_caster_policy(), "overrides": {"mapping": {"big_rares": "hide"}}})


# 1. Rares by size

def test_small_rares_stay_quiet_and_big_rares_hide_from_tier_11(game):
    # Boots are left out because the default reroll_bases rule shows rare boots.
    small = [("Gloves", "Stocky Mitts"), ("Rings", "Iron Ring"), ("Wands", "Withered Wand")]
    big = [("Body Armours", "Plate Vest"), ("Bows", "Short Bow"), ("Wands", "Wide Wand")]
    for tier in (6, 10, 11, 15, 16):
        for item_class, name in small:
            assert decide(shared(), game, rare(item_class, name, area(tier))) == "quiet", (name, tier)
        for item_class, name in big:
            expected = "hidden" if tier >= 11 else "quiet"
            assert decide(shared(), game, rare(item_class, name, area(tier))) == expected, (name, tier)
    # Magic and Normal gear is still other_gear's to decide.
    magic = FilterItem("Gloves", "Stocky Mitts", rarity="Magic", area_level=area(16))
    assert decide(shared(), game, magic) == "hidden"
    assert decide(shared(mapping={"other_gear": "quiet"}), game, magic) == "quiet"


def test_rares_by_size_leave_the_campaign_alone(game):
    for item_class, name in (("Bows", "Short Bow"), ("Gloves", "Stocky Mitts")):
        item = rare(item_class, name, CAMPAIGN)
        assert decide(shared(), game, item) == decide(shared(mapping={"small_rares": "hide", "big_rares": "hide"}), game, item)
    rules = loot_policy.rare_size_rules(loot_policy.default_shared_policy()["mapping"], game)
    assert rules and all(rule["from"] >= loot_policy.MAPS_AREA_LEVEL for rule in rules)


def test_map_rares_below_item_level_82_show_only_from_unidentified_tier_2(game):
    gloves = ("Gloves", "Stocky Mitts")
    for tier in (6, 16):
        assert decide(shared(), game, rare(*gloves, area(tier), item_level=81)) == "hidden"
        assert decide(shared(), game, rare(*gloves, area(tier), item_level=81, identified=False,
                                           unidentified_tier=1)) == "hidden"
        assert decide(shared(), game, rare(*gloves, area(tier), item_level=81, identified=False,
                                           unidentified_tier=2)) == "quiet"
        assert decide(shared(), game, rare(*gloves, area(tier), item_level=82)) == "quiet"
    # other_gear quiet still shows the rest.
    assert decide(shared(mapping={"other_gear": "quiet"}), game, rare(*gloves, area(6), item_level=70)) == "quiet"


def test_rares_by_size_follow_band_overrides(game):
    bands = shared(mapping={"bands": [{"from": 5, "to": 12, "overrides": {"small_rares": "hide"}},
                                      {"from": 12, "overrides": {"big_rares": "hide"}}]})
    gloves, bow = ("Gloves", "Stocky Mitts"), ("Bows", "Short Bow")
    assert decide(bands, game, rare(*gloves, area(4))) == "quiet"
    assert decide(bands, game, rare(*gloves, area(5))) == "hidden"
    assert decide(bands, game, rare(*bow, area(11))) == "quiet"
    assert decide(bands, game, rare(*bow, area(12))) == "hidden"
    # The shared value applies where no band changes it.
    assert decide(shared(mapping={"big_rares": "hide", "bands": []}), game, rare(*bow, area(1))) == "hidden"


def test_better_reasons_win_over_rare_size(game):
    bow = ("Bows", "Short Bow")
    by_class = shared(mapping={"rares_by_class": {"Bows": "detour"}})
    assert decide(by_class, game, rare(*bow, area(16))) == "detour"
    # The default unidentified tier rule shows Tier 5 rares.
    assert decide(shared(), game, rare(*bow, area(16), unidentified_tier=5)) == "on_the_way"
    # Extra sockets are always top.
    assert decide(shared(), game, rare("Body Armours", "Plate Vest", area(16), sockets=3)) == "top"
    wanted = {**loot_policy.storm_caster_policy(), "wanted": [{"class": "Bows", "rarity": "Rare"}]}
    assert decide(shared(), game, rare(*bow, area(16)), wanted) not in (None, "hidden", "quiet")
    # The early league keeps the campaign's last gear up to Waystone Tier 5.
    assert decide(shared(), game, rare("Wands", "Withered Wand", area(1))) == "on_the_way"
    # Jewels keep their own levels.
    assert decide(shared(mapping={"small_rares": "hide"}), game, rare("Jewels", "Emerald", area(16))) == "detour"


def test_unset_rare_sizes_fall_back_to_other_gear(game):
    assert loot_policy.rare_size_rules({"other_gear": "hide", "bands": []}, game) == []
    only_small = loot_policy.rare_size_rules({"other_gear": "quiet", "small_rares": "hide", "bands": []}, game)
    assert {(rule["name"].split("-")[3], rule["action"]) for rule in only_small} == {("big", "minimal"), ("small", "hide")}
    # Without game data every rare counts as small.
    assert {rule["name"].split("-")[3] for rule in loot_policy.rare_size_rules({"small_rares": "quiet"}, None)} == {"small"}


# 2. The rising Gold threshold

def test_large_gold_stack_rises_with_the_tier(game):
    def gold(size, level, settings=None):
        return decide(settings or shared(), game, stack("Gold", size, level))

    assert (gold(499, CAMPAIGN), gold(500, CAMPAIGN)) == ("on_the_way", "detour")
    assert (gold(499, area(10)), gold(500, area(10))) == ("on_the_way", "detour")
    assert (gold(999, area(11)), gold(1000, area(11))) == ("quiet", "on_the_way")
    assert (gold(999, area(14)), gold(1000, area(14))) == ("quiet", "on_the_way")
    assert (gold(1999, area(15)), gold(2000, area(15))) == ("hidden", "on_the_way")
    assert (gold(1999, area(16)), gold(2000, area(16))) == ("hidden", "on_the_way")
    assert loot_policy.gold_large_stacks({"large_stack": 500}, loot_policy.default_shared_policy()["mapping"]) == {
        1: 500, area(11): 1000, area(15): 2000}


def test_large_gold_stack_follows_band_overrides(game):
    own = shared(mapping={"gold_large_stack": 800, "bands": [{"from": 3, "to": 6, "overrides": {"gold_large_stack": 300}}]})
    assert decide(own, game, stack("Gold", 799, area(1))) == "on_the_way"
    assert decide(own, game, stack("Gold", 800, area(1))) == "detour"
    assert decide(own, game, stack("Gold", 300, area(3))) == "detour"
    assert decide(own, game, stack("Gold", 300, area(6))) == "on_the_way"
    # The campaign keeps gold.large_stack.
    assert decide(own, game, stack("Gold", 499, CAMPAIGN)) == "on_the_way"
    assert decide(own, game, stack("Gold", 500, CAMPAIGN)) == "detour"


# 3. Low tier socketables

def test_low_tier_socketables_hide_from_tier_11(game):
    for name in ("Iron Rune", "Lesser Iron Rune"):
        assert decide(shared(), game, rune(name, CAMPAIGN)) is None
        assert decide(shared(), game, rune(name, area(10))) is None
        assert decide(shared(), game, rune(name, area(11))) == "hidden"
        assert decide(shared(), game, rune(name, area(16))) == "hidden"
    for name in ("Greater Iron Rune", "Soul Core of Tacati"):
        assert decide(shared(), game, rune(name, area(16))) is None
    # Without the base filter's tiers nothing is hidden.
    effective = loot_policy.effective_policy(loot_policy.storm_caster_policy(), shared())
    rules = loot_policy.rules_for(effective, LEVEL, catalogue=lambda: [], game=game)
    assert not [rule for rule in rules if rule["kind"] == "socketable_hide"]


def test_low_tier_socketables_follow_band_overrides(game):
    stricter = shared(mapping={"bands": [{"from": 2, "overrides": {"socketables_hide_below": "detour"}}]})
    assert decide(stricter, game, rune("Greater Iron Rune", area(1))) is None
    assert decide(stricter, game, rune("Greater Iron Rune", area(2))) == "hidden"
    assert decide(stricter, game, rune("Soul Core of Tacati", area(2))) is None
    nothing = shared(mapping={"socketables_hide_below": "quiet", "bands": []})
    assert decide(nothing, game, rune("Iron Rune", area(16))) is None


def test_item_levels_and_currency_always_show_win_over_socketable_hides(game):
    assert decide(shared(items={"Iron Rune": "valuable"}), game, rune("Iron Rune", area(16))) == "valuable"
    kept = shared(mapping={"currency": {"always_show": {"bases": ["Iron Rune"]}}})
    assert decide(kept, game, rune("Iron Rune", area(16))) is None
    assert decide(kept, game, rune("Lesser Iron Rune", area(16))) == "hidden"
    pinned = shared(mapping={"currency": {"always_show": {"classes": ["Augment"], "level": "notable"}}})
    assert decide(pinned, game, rune("Iron Rune", area(16))) == "notable"


def test_socketable_levels_come_from_the_base_filters_tiers():
    base = Filter.parse("\n".join((
        'Show # $type->sockets->general $tier->socketleveling1 !currency_d',
        '\tClass == "Augment"', '\tBaseType == "Iron Rune" "Greater Iron Rune"', '\tAreaLevel <= 64', '',
        'Show # %H8 $type->sockets->general $tier->a !currency_a',
        '\tClass == "Augment"', '\tBaseType == "Soul Core of Tacati"', '',
        'Show # %H5 $type->sockets->general $tier->d !currency_d',
        '\tClass == "Augment"', '\tBaseType == "Greater Iron Rune"', '',
        'Hide # %H3 $type->sockets->general $tier->supplylow !currency_supply2',
        '\tClass == "Augment"', '\tBaseType == "Iron Rune" "Greater Iron Rune"', '',
        'Show # %H4 $type->currency $tier->e !currency_e',
        '\tBaseType == "Orb of Transmutation"', '',
    )))
    assert socketable_levels(base) == {"Soul Core of Tacati": "wanted", "Greater Iron Rune": "notable",
                                       "Iron Rune": "on_the_way"}


def test_plan_rules_pass_the_socketable_tiers_on(game, ladder):  # noqa: F811
    plan = {"name": "Plan", "policy": loot_policy.storm_caster_policy()}
    rules = plan_rules(plan, Milestones(ladder), shared(), game=game, catalogue=lambda: [], socketables=SOCKETABLES)
    hides = [rule for rule in rules if rule["kind"] == "socketable_hide"]
    assert [(rule["from"], rule["to"]) for rule in hides] == [(area(11), None)]
    assert hides[0]["match"]["BaseType"]["values"] == ["Iron Rune", "Lesser Iron Rune"]


# 4. Small stacks of cheap currency

def test_small_stacks_of_cheap_orbs_and_splinters_hide_from_tier_11(game):
    for name, minimum in (("Orb of Transmutation", 3), ("Orb of Augmentation", 3), ("Breach Splinter", 5)):
        assert decide(shared(), game, stack(name, 1, CAMPAIGN)) is None
        assert decide(shared(), game, stack(name, 1, area(10))) is None
        for tier in (11, 15, 16):
            assert decide(shared(), game, stack(name, minimum - 1, area(tier))) == "hidden", (name, tier)
            assert decide(shared(), game, stack(name, minimum, area(tier))) is None, (name, tier)
    # Valuable currency is never hidden by stack size.
    for name in ("Greater Orb of Transmutation", "Splinter of Xoph"):
        assert decide(shared(), game, stack(name, 1, area(16))) is None


def test_small_currency_stacks_follow_band_overrides(game):
    own = shared(mapping={"orb_min_stack": 2, "bands": [{"from": 8, "overrides": {"orb_min_stack": 1, "splinter_min_stack": 10}}]})
    assert decide(own, game, stack("Orb of Transmutation", 1, area(1))) == "hidden"
    assert decide(own, game, stack("Orb of Transmutation", 2, area(1))) is None
    assert decide(own, game, stack("Orb of Transmutation", 1, area(8))) is None
    assert decide(own, game, stack("Breach Splinter", 9, area(8))) == "hidden"
    assert decide(own, game, stack("Breach Splinter", 1, area(7))) is None


def test_currency_always_show_and_item_levels_win_over_stack_hides(game):
    single = stack("Orb of Transmutation", 1, area(16))
    pinned = shared(mapping={"currency": {"always_show": {"bases": ["Orb of Transmutation"], "level": "notable"}}})
    assert decide(pinned, game, single) == "notable"
    kept = shared(mapping={"currency": {"always_show": {"bases": ["Orb of Transmutation"]}}})
    assert decide(kept, game, single) is None
    assert decide(kept, game, stack("Orb of Augmentation", 1, area(16))) == "hidden"
    by_class = shared(mapping={"currency": {"always_show": {"classes": ["Stackable Currency"]}}})
    assert decide(by_class, game, stack("Breach Splinter", 1, area(16))) is None
    assert decide(shared(items={"Orb of Transmutation": "detour"}), game, single) == "detour"
