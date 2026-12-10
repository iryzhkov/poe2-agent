"""Early gold in the campaign filter, and spell damage in the campaign vendor search by act.

Rares for gold shows every Magic and Rare gear drop from the start of the campaign up to
campaign.rares.all_gear_until. The campaign town vendor search keeps increased Spell Damage in
Act 1 only; from Act 2 only the spell and minion levels stay.
"""

import pytest

from poe2agent import loot_policy, loot_policy_schema, vendor, vendor_targets
from poe2agent.filter_store import PlanCompiler, new_plan
from poe2agent.filters import FilterError, FilterItem, evaluate
from poe2agent.item_check import search_matches
from poe2agent.loot_policy_styles import LEVELS

from test_filters import game, ladder, store  # noqa: F401

ON_THE_WAY = str(LEVELS["on_the_way"]["font"])
QUIET = str(LEVELS["quiet"]["font"])
DETOUR = str(LEVELS["detour"]["font"])
# The gear the build did not choose: wands and energy shield armour are the build's own.
OTHER_GEAR = (("Body Armours", "Rusted Cuirass", {"base_armour": 45}), ("Bows", "Short Bow", {}),
              ("Gloves", "Stocky Mitts", {"base_evasion": 10}), ("Life Flasks", "Lesser Life Flask", {}))


def plan_with(rares: dict, crafting_action: str = "hide") -> dict:
    plan = new_plan("Early gold", "empty")
    plan["policy"] = {"campaign": {
        "weapons": ["Wands"], "hide_other_armour": True, "defence": [{"allow": ["energy_shield"]}],
        "rares": rares, "crafting": {"action": crafting_action, "to": "maps"},
    }}
    return plan


def font(compiled, item_class: str, base: str, rarity: str, area_level: int, **fields) -> str | None:
    """The label's font size, or None when the drop is hidden."""
    result = evaluate(compiled, FilterItem(item_class, base, rarity=rarity, area_level=area_level, **fields))
    return result["style"].get("SetFontSize") if result["visibility"] == "Show" else None


# Early gold ---------------------------------------------------------------------------


@pytest.mark.parametrize("crafting_action", ["hide", "show"])
def test_every_magic_and_rare_gear_drop_shows_until_the_default_end(store, ladder, crafting_action):
    compiled, *_ = PlanCompiler(store, ladder).build(plan_with({"action": "minimal"}, crafting_action))
    assert loot_policy.DEFAULT_ALL_GEAR_UNTIL == 11
    for item_class, base, fields in OTHER_GEAR:
        for rarity in ("Magic", "Rare"):
            # From The Riverbank up to and including The Hunting Grounds (area level 10).
            for area_level in (1, 2, 4, 10):
                assert font(compiled, item_class, base, rarity, area_level, **fields) == ON_THE_WAY, \
                    (item_class, rarity, area_level)
        # From Freythorn (area level 11) the campaign's own rules decide again: other Magic gear is
        # hidden and other Rare gear is barely shown for gold.
        assert font(compiled, item_class, base, "Magic", 11, **fields) is None, item_class
        assert font(compiled, item_class, base, "Rare", 11, **fields) == QUIET, item_class
    # Normal gear is left to the campaign's rules.
    assert font(compiled, "Bows", "Short Bow", "Normal", 5) is None


def test_higher_levels_keep_their_level_in_the_window(store, ladder):
    compiled, *_ = PlanCompiler(store, ladder).build(plan_with({"action": "minimal"}))
    for rarity in ("Magic", "Rare"):
        assert font(compiled, "Wands", "Bone Wand", rarity, 5) == DETOUR
        assert font(compiled, "Helmets", "Twig Circlet", rarity, 5, base_energy_shield=19) == DETOUR
        assert int(font(compiled, "Rings", "Iron Ring", rarity, 5)) >= int(ON_THE_WAY)


def test_the_window_ends_at_the_configured_milestone(store, ladder):
    compiled, *_ = PlanCompiler(store, ladder).build(plan_with({"action": "minimal", "all_gear_until": "G1_4"}))
    assert font(compiled, "Bows", "Short Bow", "Magic", 3) == ON_THE_WAY
    assert font(compiled, "Bows", "Short Bow", "Magic", 4) is None
    assert font(compiled, "Bows", "Short Bow", "Rare", 4) == QUIET


def test_the_window_follows_the_gold_switch(store, ladder):
    compiled, *_ = PlanCompiler(store, ladder).build(plan_with({"action": "hide"}))
    for rarity in ("Magic", "Rare"):
        assert font(compiled, "Bows", "Short Bow", rarity, 5) is None
    rules = loot_policy.campaign_rules({"rares": {"action": "hide"}}, lambda value: value)
    assert not any("early-all-gear" in rule["name"] for rule in rules)


def test_the_window_comes_before_the_campaign_hide_rules():
    rules = loot_policy.campaign_rules({
        "weapons": ["Wands"], "hide_other_armour": True, "rares": {"action": "minimal"},
        "crafting": {"action": "hide", "to": "maps"},
    }, lambda value: value if isinstance(value, int) else 65)
    names = [rule["name"] for rule in rules]
    early = [names.index(f"policy-early-all-gear-{rarity}") for rarity in ("magic", "rare")]
    assert max(names.index(f"policy-weapons-{rarity}") for rarity in ("normal", "magic", "rare")) < min(early)
    for name in ("policy-salvage-quality-magic", "policy-other-rares", "policy-other-armour", "policy-ignore"):
        assert max(early) < names.index(name), name
    window = rules[early[0]]
    assert (window["from"], window["to"], window["tier"]) == (1, 11, "on_the_way")
    assert set(window["match"]["Class"]["values"]) == set(loot_policy.CAMPAIGN_GEAR_CLASSES)


@pytest.mark.parametrize("value", [True, "", 0, ["G1_4"]])
def test_the_end_milestone_is_validated(value):
    policy = {"campaign": {"rares": {"action": "minimal", "all_gear_until": value}}}
    with pytest.raises(FilterError, match="all_gear_until"):
        loot_policy.validate_policy(policy)
    with pytest.raises(FilterError):
        loot_policy_schema.validate_document("policy", policy)


def test_the_end_milestone_must_resolve_after_the_start(store, ladder):
    for value in ("nowhere", 1):
        with pytest.raises(FilterError):
            PlanCompiler(store, ladder).build(plan_with({"action": "minimal", "all_gear_until": value}))
    loot_policy.validate_policy({"campaign": {"rares": {"action": "minimal", "all_gear_until": "act:2"}}})
    loot_policy_schema.validate_document("policy", {"campaign": {"rares": {"action": "minimal",
                                                                         "all_gear_until": "act:2"}}})


# Spell damage in the campaign vendor search -------------------------------------------

SPELL_DAMAGE = ["Withered Wand", "40% increased Spell Damage"]
LEVEL_LINES = (["+3 to Level of all Spell Skills"], ["+3 to Level of all Lightning Spell Skills"],
               ["+1 to Level of all Minion Skills"])


@pytest.mark.parametrize("spell_minimum", [0, 3])
def test_campaign_search_drops_spell_damage_from_act_2(spell_minimum):
    families = frozenset({"spell"})
    assert vendor.CAMPAIGN_SPELL_DAMAGE_BEFORE == 16
    act_one = vendor.campaign_search(15, families, spell_minimum=spell_minimum).regex
    act_two = vendor.campaign_search(16, families, spell_minimum=spell_minimum).regex
    assert search_matches(act_one, SPELL_DAMAGE)
    assert not search_matches(act_two, SPELL_DAMAGE)
    assert not search_matches(vendor.campaign_search(40, families, spell_minimum=spell_minimum).regex, SPELL_DAMAGE)
    for regex in (act_one, act_two):
        for lines in LEVEL_LINES:
            assert search_matches(regex, lines), lines
        assert search_matches(regex, ["Iron Ring"]) and search_matches(regex, ["15% increased Movement Speed"])


def test_a_picked_spell_damage_target_is_dropped_after_act_1():
    picks = ["spell-damage", "cast-speed"]
    act_one = vendor_targets.compile_picks(10, picks, campaign=True)
    act_two = vendor_targets.compile_picks(20, picks, campaign=True)
    assert act_one.dropped == () and act_two.dropped == ("spell-damage",)
    assert any(search_matches(card.regex, SPELL_DAMAGE) for card in act_one.cards)
    assert not any(search_matches(card.regex, SPELL_DAMAGE) for card in act_two.cards)
    for found in (act_one, act_two):
        assert any(search_matches(card.regex, ["20% increased Cast Speed"]) for card in found.cards)
    # Outside the campaign search the pick is kept.
    assert vendor_targets.compile_picks(20, picks).dropped == ()
    assert any(search_matches(card.regex, SPELL_DAMAGE) for card in vendor_targets.compile_picks(20, picks).cards)


def test_the_campaign_vendor_view_names_the_dropped_pick(monkeypatch):
    monkeypatch.setattr(vendor_targets, "load_picks", lambda _class: ["spell-damage", "spell-all"])
    families = frozenset({"spell"})
    early = vendor_targets.search(10, "Sorceress", families=families)
    late = vendor_targets.search(20, "Sorceress", families=families)
    assert early.json()["dropped"] == []
    assert late.json()["dropped"] == ["Spell damage"]
    assert "spell-damage" in late.picks
    assert not any(search_matches(card.regex, SPELL_DAMAGE) for card in late.cards)
    for lines in LEVEL_LINES:
        assert any(search_matches(card.regex, lines) for card in late.cards), lines
