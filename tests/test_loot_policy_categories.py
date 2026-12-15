"""Currency choices, relic size, mapping always-show, unidentified tier and chance base settings."""

import json
from pathlib import Path

import pytest

from poe2agent import loot_policy
from poe2agent.filter_store import FilterStore, GameItems, Milestones, PlanCompiler, PlanStore, new_plan, plan_rules
from poe2agent.filters import FilterError, FilterItem, evaluate
from poe2agent.library import Area, AreaLadder
from poe2agent.loot_policy_schema import validate_document
from test_filters import ladder  # noqa: F401
from test_loot_real_data import real_game
from test_loot_styles import BASE

MAPS = loot_policy.MAPS_AREA_LEVEL
T1 = loot_policy.WAYSTONE_TIER_OFFSET + 1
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


def decide(shared: dict, game, item: FilterItem, campaign: bool = True):
    """The first policy decision for an item, with the storm caster campaign or a mapping-only profile.

    None means no generated rule decides: the base filter's tiers do.
    """
    profile = loot_policy.storm_caster_policy() if campaign else {"overrides": {"mapping": {}}}
    effective = loot_policy.effective_policy(profile, shared)
    rules = loot_policy.rules_for(effective, LEVEL, catalogue=lambda: [], game=game)
    return loot_policy.policy_decision(loot_policy.decision_blocks(rules), item)


def shared(**changes) -> dict:
    return loot_policy.merge_shared(loot_policy.default_shared_policy(), changes)


def tier(decision) -> str | None:
    return None if decision is None else decision["tier"]


def test_the_campaign_never_hides_what_it_does_not_know(game):
    for area in (2, 25, 60):
        for rarity in ("Normal", "Magic", "Rare"):
            # A class of a new patch, and drops of a campaign's end, are the base filter's to decide.
            for item_class in ("Some New Class", "Waystones", "Tablet", "Pinnacle Keys"):
                assert decide(shared(), game, FilterItem(item_class, "New Item", rarity=rarity, area_level=area)) is None
        assert tier(decide(shared(), game, FilterItem("Trial Coins", "Djinn Barya", area_level=area))) == "detour"
        assert tier(decide(shared(), game, FilterItem("Inscribed Ultimatum", "Inscribed Ultimatum", area_level=area))) == "detour"
    assert tier(decide(shared(), game, FilterItem("Bows", "New Bow", area_level=25))) == "hidden"
    # Nor do the maps, with or without the campaign, for a class or currency the data does not know.
    for campaign, areas in ((True, (2, 25, 60, T1, T1 + 10, T16)), (False, (T1, T1 + 10, T16, T16 + 3))):
        for area in areas:
            for rarity in ("Normal", "Magic", "Rare"):
                for item_class, name in (("Some New Class", "New Item"), *NEW_CLASSES, *NEW_CURRENCY):
                    item = FilterItem(item_class, name, rarity=rarity, area_level=area, item_level=area)
                    decision = decide(shared(), game, item, campaign)
                    assert tier(decision) != "hidden", (item_class, name, rarity, area, decision["name"])


# What a new league adds that today's data does not know: whole item classes (one of them with a
# name that contains "Flask", which some rules match by part of the name), currencies, a splinter,
# a rune, an omen, and a new base in a known gear class. Tablets are matched by part of the class
# name on purpose, so a new tablet class takes the tablet rarity choices.
NEW_CLASSES = (("Abyssal Lures", "Lure of the Deep"), ("Flask Infusions", "Gloom Infusion"))
NEW_CURRENCY = (("Stackable Currency", "Orb of Unmaking"), ("Stackable Currency", "Void Splinter"),
                ("Augment", "Abyssal Rune"), ("Omen", "Omen of Unmaking"))
NEW_GEAR = ("Rings", "Gloom Ring")
NEW_LEAGUE_LADDER = AreaLadder([Area("G1_1", "The Riverbank (Act 1)", 1, 1), Area("G1_4", "The Grelwood (Act 1)", 1, 4),
                                Area("G2_1", "Vastiri Outskirts (Act 2)", 2, 16), Area("G3_1", "Sandswept Marsh (Act 3)", 3, 33),
                                Area("G4_1", "Kingsmarch (Act 4)", 4, 45)])


def new_league_game(stash_repoe, tmp_path: Path, known: bool) -> GameItems:
    """The real data excerpt, with the new league's items in it when the game data already knows them."""
    game = real_game(stash_repoe, tmp_path)
    if not known:
        return game
    bases = json.loads((game.dir / "base_items.json").read_text())
    classes = json.loads((game.dir / "item_classes.json").read_text())
    ids = {info["name"]: key for key, info in classes.items() if info.get("name")}
    for item_class, name in (*NEW_CLASSES, *NEW_CURRENCY, NEW_GEAR):
        key = ids.setdefault(item_class, item_class.replace(" ", ""))
        classes.setdefault(key, {"name": item_class})
        bases[f"Metadata/Items/NewLeague/{name}"] = {"name": name, "item_class": key, "drop_level": 1,
                                                    "release_state": "released", "inventory_width": 1,
                                                    "inventory_height": 1}
    (game.dir / "base_items.json").write_text(json.dumps(bases))
    (game.dir / "item_classes.json").write_text(json.dumps(classes))
    return GameItems(game.dir)


@pytest.mark.parametrize("early_league", [True, False], ids=["early-league", "settled-league"])
@pytest.mark.parametrize("known", [True, False], ids=["in-game-data", "not-in-game-data"])
def test_compiled_rules_never_hide_a_new_class_or_currency(stash_repoe, tmp_path, known, early_league):
    """No rule of ours hides a class or currency of a new league, in the campaign or in maps.

    The compiled filter has every kind of hide: the campaign's ignore rule, the map fallback for
    other gear, the quieter late maps, the crafting hide-below-top rules, the flask and tablet
    hides and the restyled base filter's band hides. A new base of a known gear class may be
    hidden with its class, but only by the class, never by a list of names.
    """
    game = new_league_game(stash_repoe, tmp_path, known)
    folder = tmp_path / "filters"
    folder.mkdir()
    (folder / "NS Test.filter").write_text(BASE, encoding="utf-8")
    settings = {**loot_policy.default_shared_policy(), "early_league": early_league}
    compiler = PlanCompiler(FilterStore(folder, game), NEW_LEAGUE_LADDER, shared_policy=settings, unique_source=lambda: [])
    compiled = compiler.build({**new_plan("New league", "storm-caster"), "base": "NS Test"})[0]
    comments = [block.comment or "" for block in compiled.blocks]
    for rule in ("ignore", "mapping-other-gear-normal", "maps-cheap-shards", "maps-small-orbs", "maps-small-splinters",
                 "flasks-hide", "mapping-tablets-normal", "crafting-hide-rings"):
        assert any(comment.startswith(f"poe2-agent rule: policy-{rule}") for comment in comments), rule
    assert any("poe2-agent: hidden below" in comment for comment in comments)
    gear_hidden = False
    for area in (2, 12, 40, MAPS - 1, MAPS, T1 + 5, T1 + 10, T1 + 14, T16, T16 + 2):
        for rarity in ("Normal", "Magic", "Rare"):
            for item_class, name in (*NEW_CLASSES, *NEW_CURRENCY, NEW_GEAR):
                result = evaluate(compiled, FilterItem(item_class, name, rarity=rarity, area_level=area, item_level=area))
                block = compiled.blocks[result["block"]] if result["block"] is not None else None
                if result["shown"] or block is None or "poe2-agent" not in (block.comment or ""):
                    continue
                assert (item_class, name) == NEW_GEAR, (item_class, name, rarity, area, block.comment)
                assert block.get("BaseType") is None and item_class in block.get("Class").values, block.comment
                gear_hidden = True
    assert gear_hidden, "the test must reach the hides of a known gear class"


def test_trial_items_look_like_quest_items_and_never_top(game):
    for campaign, areas in ((True, (22, 45, T1)), (False, (T1, T16))):
        for area in areas:
            for key in loot_policy.SANCTUM_KEYS:
                decision = decide(shared(), game, FilterItem("Sanctum Keys", key, area_level=area), campaign)
                assert (tier(decision), decision["category"]) == ("detour", "quest"), (key, area)
    decision = decide(shared(), game, FilterItem("Trial Coins", "Djinn Barya", area_level=22))
    assert (tier(decision), decision["category"]) == ("detour", "quest")


def test_cheap_shards_show_in_the_campaign_and_hide_in_maps(game):
    for name in ("Transmutation Shard", "Regal Shard", "Chance Shard"):
        item = FilterItem("Stackable Currency", name, area_level=40)
        assert tier(decide(shared(), game, item)) != "hidden", name
        for area, campaign in ((T1, True), (T16, True), (T1, False)):
            item = FilterItem("Stackable Currency", name, area_level=area)
            assert tier(decide(shared(), game, item, campaign)) == "hidden", (name, area)
    # A valuable shard is not one of them.
    assert tier(decide(shared(), game, FilterItem("Stackable Currency", "Mirror Shard", area_level=T16))) != "hidden"


def test_first_acts_show_any_jewellery(game):
    act_3 = LEVEL("act:3")
    for item_class, later in (("Rings", "quiet"), ("Amulets", "quiet"), ("Belts", "hidden")):
        drop = FilterItem(item_class, "Plain", area_level=act_3 - 1)
        assert tier(decide(shared(), game, drop)) == "on_the_way"
        drop.area_level = act_3
        assert tier(decide(shared(), game, drop)) == later


def test_first_maps_of_a_league_keep_the_campaign_gear(game):
    last = loot_policy.WAYSTONE_TIER_OFFSET + loot_policy.EARLY_GEAR_MAX_TIER

    def gear(area, early=True, item_class="Wands", rarity="Rare", **fields):
        return tier(decide(shared(early_league=early), game, FilterItem(item_class, "Gear", rarity=rarity, area_level=area, **fields)))

    # After that, and for other gear, a Rare falls to the rules by size: the small ones in this
    # fixture are barely shown from item level 82, and hidden below it. Magic gear no rule picked
    # out is hidden.
    assert gear(T1) == gear(last) == "on_the_way" and gear(last + 1, item_level=82) == "quiet"
    assert gear(last + 1) == "hidden"
    assert gear(T1, early=False, item_level=82) == gear(T1, item_class="Bows", item_level=82) == "quiet"
    assert gear(T1, rarity="Magic") == "hidden"
    assert gear(T1, item_class="Rings") == "on_the_way"
    # The storm caster ends the campaign in energy shield, alone or with evasion.
    assert gear(T1, item_class="Boots", base_energy_shield=10) == "on_the_way"
    assert gear(T1, item_class="Boots", base_armour=10) == "hidden"
    # A campaign that did not look for Rare weapons does not start in maps.
    magic = loot_policy.effective_policy({"campaign": {"weapons": ["Wands"], "gear_rarities": ["Magic"]}}, shared())["campaign"]
    assert [rule["match"]["Class"]["values"] for rule in loot_policy.early_maps_rules(magic, LEVEL)] == [list(loot_policy.JEWELLERY_CLASSES)]


def test_uncut_gems_in_maps_are_valued_by_their_own_level(game):
    def gem(level, item_class="Uncut Skill Gems"):
        return tier(decide(shared(), game, FilterItem(item_class, "Uncut Gem", area_level=T16, item_level=T16, gem_level=level)))

    assert [gem(level) for level in (18, 19, 20)] == ["on_the_way", "valuable", "top"]


def test_every_charm_shows_and_flasks_show_the_best_only(tmp_path):
    repoe = tmp_path / "charms"
    repoe.mkdir()
    bases = {name: {"name": name, "item_class": item_class, "drop_level": level, "release_state": "released",
                    "inventory_width": 1, "inventory_height": 1}
             for name, item_class, level in (("Ruby Charm", "UtilityFlask", 5), ("Topaz Charm", "UtilityFlask", 5),
                                             ("Stone Charm", "UtilityFlask", 8), ("Old Life Flask", "LifeFlask", 1),
                                             ("New Life Flask", "LifeFlask", 10))}
    (repoe / "base_items.json").write_text(json.dumps(bases))
    (repoe / "item_classes.json").write_text(json.dumps({"UtilityFlask": {"name": "Charms"}, "LifeFlask": {"name": "Life Flasks"}}))
    game = GameItems(repoe)

    def drop(name, item_class, area=40):
        return tier(decide(shared(), game, FilterItem(item_class, name, rarity="Magic", area_level=area)))

    # A drop's item level can be above its area's, so a charm shows from the start.
    assert {drop(name, "Charms", area) for name in ("Ruby Charm", "Topaz Charm", "Stone Charm") for area in (4, 40)} == {"on_the_way"}
    assert (drop("Old Life Flask", "Life Flasks"), drop("New Life Flask", "Life Flasks")) == ("hidden", "on_the_way")


def test_unique_jewels_and_relics_take_neversinks_tiers(game):
    for item_class, name in (("Jewels", "Emerald"), ("Relics", "Urn Relic"), ("Tablet", "Breach Tablet")):
        assert decide(shared(), game, FilterItem(item_class, name, rarity="Unique", area_level=T16)) is None
    chosen = shared(relics={"levels": {"Unique": "top"}})
    assert tier(decide(chosen, game, FilterItem("Relics", "Urn Relic", rarity="Unique", area_level=T16))) == "top"


def test_small_gold_can_be_hidden_in_maps(game):
    def gold(stack, area, settings):
        item = FilterItem("Stackable Currency", "Gold", stack_size=stack, area_level=area)
        return tier(decide(shared(gold=settings), game, item))

    default = {"large_stack": 500, "quiet_from": "waystone:11", "hide_small_from": "waystone:15"}
    assert gold(100, T16, default) == "hidden"
    assert gold(100, loot_policy.WAYSTONE_TIER_OFFSET + 11, default) == "quiet"
    hiding = {**default, "hide_small_from": "waystone:11"}
    assert gold(100, loot_policy.WAYSTONE_TIER_OFFSET + 11, hiding) == "hidden"
    # The large stack rises to 2000 from Waystone Tier 15.
    assert gold(2000, T16, hiding) == "on_the_way"
    # Earlier in maps small gold still shows; the campaign is untouched.
    assert gold(100, loot_policy.WAYSTONE_TIER_OFFSET + 5, hiding) == "on_the_way"
    assert gold(100, 30, hiding) == "on_the_way"


# 1. Currency: the base filter's tiers decide, the account's lists can pin or hide.

def test_currency_is_left_to_the_base_filter_tiers(game):
    for name in ("Exalted Orb", "Blacksmith's Whetstone", "Orb of Transmutation"):
        for area in (40, T16):
            # From Waystone Tier 11 single cheap orbs are hidden; a stack of three is not.
            item = FilterItem("Stackable Currency", name, area_level=area, stack_size=3)
            assert decide(shared(), game, item) is None, (name, area)
    assert decide(shared(), game, FilterItem("Augment", "Iron Rune", area_level=T16)) is None


def test_currency_always_show_with_a_level_pins_and_hide_lists_hide(game):
    whetstone = FilterItem("Stackable Currency", "Blacksmith's Whetstone", area_level=T16)
    pinned = shared(mapping={"currency": {"always_show": {"bases": ["Blacksmith's Whetstone"], "level": "top"}}})
    assert tier(decide(pinned, game, whetstone)) == "top"
    hidden = shared(mapping={"currency": {"hide": {"bases": ["BLACKSMITH'S WHETSTONE"]}}})
    assert tier(decide(hidden, game, whetstone)) == "hidden"
    classes = shared(mapping={"currency": {"always_show": {"classes": ["Stackable Currency"], "level": "notable"}}})
    assert tier(decide(classes, game, whetstone)) == "notable"
    # The campaign never hides crafting materials by a class hide list.
    campaign = shared(campaign={"currency": {"hide": {"classes": ["Stackable Currency"]}}})
    assert decide(campaign, game, FilterItem("Stackable Currency", "Exalted Orb", area_level=40)) is None


def test_item_levels_from_settings_come_first(game):
    settings = shared(items={"Exalted Orb": "wanted", "Orb of Transmutation": "hidden"})
    assert tier(decide(settings, game, FilterItem("Stackable Currency", "Exalted Orb", area_level=40))) == "wanted"
    assert tier(decide(settings, game, FilterItem("Stackable Currency", "Orb of Transmutation", area_level=T16))) == "hidden"
    with pytest.raises(FilterError, match="items"):
        loot_policy.validate_shared_policy(shared(items={"Exalted Orb": "best"}))


def test_hide_below_and_signals_from_validation():
    with pytest.raises(FilterError, match="hide_below"):
        loot_policy.validate_shared_policy(shared(mapping={"hide_below": "hidden"}))
    with pytest.raises(FilterError, match="signals_from"):
        loot_policy.validate_shared_policy(shared(signals_from="quiet"))
    windows = loot_policy.hide_below_windows(loot_policy.effective_policy(loot_policy.storm_caster_policy(), shared()))
    offset = loot_policy.WAYSTONE_TIER_OFFSET
    # T1-10 hide nothing extra, T11-14 hide below notable, T15 and T16 below detour.
    assert windows == [(offset + 11, offset + 15, "notable"), (offset + 15, None, "detour")]


# 2. Relic size

@pytest.mark.parametrize("name, rarity, area, expected", [
    ("Amphora Relic", "Magic", T16, "on_the_way"),
    ("Tapestry Relic", "Rare", T16, "on_the_way"),
    ("Urn Relic", "Magic", T16, "on_the_way"),
    ("Coffer Relic", "Normal", T16, "on_the_way"),
    ("Amphora Relic", "Magic", 40, "on_the_way"),
])
def test_default_shows_every_relic_size(game, name, rarity, area, expected):
    item = FilterItem("Relics", name, rarity=rarity, area_level=area)
    assert tier(decide(shared(), game, item)) == expected


@pytest.mark.parametrize("name, rarity, area, expected", [
    ("Amphora Relic", "Magic", T16, "hidden"),
    ("Tapestry Relic", "Rare", T16, "hidden"),
    ("Urn Relic", "Magic", T16, "on_the_way"),
    ("Amphora Relic", "Magic", 40, "on_the_way"),
])
def test_three_cell_relics_can_be_hidden_in_maps(game, name, rarity, area, expected):
    item = FilterItem("Relics", name, rarity=rarity, area_level=area)
    assert tier(decide(shared(relics={"hide_non_unique_sizes": [3]}), game, item)) == expected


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


def test_always_shown_categories_have_their_catch_all_rules(game):
    gem = FilterItem("Uncut Skill Gems", "Uncut Skill Gem", area_level=T16)
    assert tier(decide(shared(), game, gem)) == "on_the_way"
    rules = loot_policy.rules_for(loot_policy.effective_policy(loot_policy.storm_caster_policy(), shared()), LEVEL,
                                  catalogue=lambda: [], game=game)
    names = {rule["name"] for rule in rules if rule["kind"] == "always_show"}
    assert {"policy-always-uncut_gems-65", "policy-always-jewels-65", "policy-always-tablets-65"} <= names
    # Socketables take NeverSink's tiers; restyling the base filter keeps them from being hidden.
    assert "policy-always-socketables-65" not in names
    assert all(rule["from"] >= MAPS for rule in rules if rule["kind"] == "always_show")


def test_always_show_keeps_higher_tiers_and_explicit_choices(game):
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
    assert tier(decide(shared(), game, FilterItem("Tablet", "Breach Tablet", rarity="Magic", area_level=T16))) == "wanted"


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
                                   "always_show": {"uncut_gems": False}}},
    ]})
    gem = "Uncut Skill Gems", "Uncut Skill Gem"
    assert decide(banded, game, FilterItem(*gem, area_level=T16)) is None
    assert tier(decide(banded, game, FilterItem(*gem, area_level=T16 - 1))) == "on_the_way"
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
    # Unidentified Magic items of Item Tier 4 and 5 are top drops.
    assert (shipped["Magic", 5], shipped["Magic", 4], shipped["Rare", 5]) == ("top", "top", "on_the_way")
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
    assert tier(decide(settings, game, boots)) == "detour"
    assert tier(decide(shared(), game, boots)) == "on_the_way"  # the reroll base applies without it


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
        "signals_from": "detour", "items": {"Exalted Orb": "hidden"},
        "mapping": {"always_show": {"quest": False}, "rare_tiers": [4], "rare_level": "detour",
                    "magic_level": "wanted", "hide_below": "notable",
                    "bands": [{"from": 15, "overrides": {"hide_below": "detour"}}]},
        "relics": {"hide_non_unique_sizes": [3]},
        "chance_bases": {"always_include": [{"base": "Gold Ring", "unique": "Andvarius", "note": "rarity"}]},
    })
    for bad in ({"mapping": {"always_show": {"quest": 1}}}, {"mapping": {"currency": {"quality_never_hide": True}}},
                {"signals_from": "quiet"}, {"confidence": {}}):
        with pytest.raises(FilterError):
            validate_document("shared", bad)
