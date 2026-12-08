from collections import Counter
from random import Random

import pytest
from test_craft_profit import affix, bench_with, fake_bench, game, needs_data  # noqa: F401

from poe2agent import craft_cost, craft_profit, craft_sim, craft_words


def thing(game, base="Sapphire Ring"):  # noqa: F811
    return craft_profit.CraftItem(game, {"base": base, "item_level": 82, "rarity": "normal"})


def test_two_of_several_modifiers_need_two_different_ones():
    fire, cold, light = (affix(name, 2 ** n, side="suffix") for n, name in enumerate(("fire", "cold", "light")))
    bench, work = bench_with((), [fire, cold, light], fire)
    bench.goal = (frozenset({fire, cold, light}),) * 2
    work.place = [0, 1]
    assert len(work.missing()) == 2
    work.state = (fire,)
    assert len(work.missing()) == 1 and work.wanted(fire)
    work.state = (fire, cold)
    assert not work.missing() and work.wanted(fire)
    # A third one is spare, so it may be lost.
    work.state = (fire, cold, light)
    assert not work.wanted(light)
    assert craft_sim.left_for_last(bench, 0) == 1


def test_a_fractured_base_keeps_its_modifier_and_is_not_fractured_again():
    wanted, rest = affix("wanted", 1), [affix("a", 2), affix("b", 4, side="suffix"), affix("c", 8, side="suffix")]
    bench = fake_bench([wanted, *rest, affix("d", 16)], wanted, rest[0])
    start = {"buy": "rare", "with": 1, "mods": 4, "fractured": True}
    recipe = craft_sim.read_recipe(bench, [start, {"use": "chaos", "until": "all"}])
    assert all(craft_sim.run_once(bench, recipe, Random(seed), Counter())[0] for seed in range(30))
    with pytest.raises(ValueError, match="fractured base is rare"):
        craft_sim.read_recipe(bench, [{"buy": "magic", "with": 1, "fractured": True}, {"use": "regal"}])


def test_a_desecrated_modifier_does_not_count_towards_a_fracture():
    # Since 1.0 a Fracturing Orb needs 4 fracturable modifiers, and a desecrated one is not.
    mods = [affix("a", 1), affix("b", 2), affix("c", 4, side="suffix"), affix("d", 8, side="suffix"), affix("e", 16)]
    bench, work = bench_with(mods[:4], mods, mods[0])
    fracture = craft_sim.read_recipe(bench, [{"buy": "rare", "with": 1, "mods": 4}, {"use": "fracture"}]).steps[-1].uses[0]
    assert work.possible(fracture, False)
    work.desecrated = mods[3]
    assert not work.possible(fracture, False)
    work.state = tuple(mods)
    assert work.possible(fracture, False)


def test_a_base_costs_what_rolling_it_costs():
    # One of four modifiers is wanted.
    target = affix("target", 1)
    bench = fake_bench([target, affix("b", 2), affix("c", 4, side="suffix"), affix("d", 8, side="suffix")], target)
    prices = {name: {"divine": 1.0} for name in ("Orb of Transmutation", "Orb of Augmentation")}
    assert craft_profit.base_estimate(bench, craft_sim.Buy("magic", 1, 1), prices, 1.0, 5) == pytest.approx(2 * 4, rel=0.1)
    # With two modifiers there is a second chance when the first one was a suffix.
    assert craft_profit.base_estimate(bench, craft_sim.Buy("magic", 1, 2), prices, 1.0, 5) == pytest.approx(3 * 2, rel=0.1)
    assert craft_profit.base_estimate(bench, craft_sim.Buy("magic", 0, 1), prices, 1.0, 5) == pytest.approx(2)


@needs_data
@pytest.mark.parametrize(("base", "said", "means", "least"), [
    ("Sapphire Ring", "life", "+# to maximum Life", 70),
    ("Sapphire Ring", "60+ life", "+# to maximum Life", 60),
    ("Sapphire Ring", "decent mana", "+# to maximum Mana", None),
    ("Sapphire Ring", "fire res T2", "+#% to Fire Resistance", 36),
    ("Lunar Amulet", "+3 to all minion skill levels", "+# to Level of all Minion Skills", 3),
    ("Aegis Quarterstaff", "high % phys", "#% increased Physical Damage", None),
    ("Aegis Quarterstaff", "phys", "#% increased Physical Damage", None),
    ("Aegis Quarterstaff", "flat phys", "Adds # to # Physical Damage", None),
    ("Aegis Quarterstaff", "Adds # to # Physical Damage T3", "Adds # to # Physical Damage", None),
    ("Twisted Wand", "+3 spell levels", "+# to Level of all Spell Skills", 3),
    ("Wayfarer Shoes", "30% movement speed or more", "#% increased Movement Speed", 30),
])
def test_player_words_find_the_modifier(game, base, said, means, least):  # noqa: F811
    item = thing(game, base)
    (want,), (row,) = craft_words.read_wants(item, [said], craft_sim.abyssal_mods(item))
    assert row["means"] == means and least in (None, row["atLeast"])
    assert want.floor == row["atLeast"]


@needs_data
def test_choices_count_and_leave_out_what_is_named(game):  # noqa: F811
    item = thing(game)
    wants, rows = craft_words.read_wants(item, ["two resistances"], ())
    assert len(wants) == 2 and wants[0] == wants[1] and len(wants[0].options) == 3 and rows[0]["need"] == "2 of 3"
    wants, _ = craft_words.read_wants(item, ["fire res", "2 of fire res, cold res, chaos res"], ())
    assert [len(want.options) for want in wants] == [0, 2, 2]
    _, rows = craft_words.read_wants(item, ["fire res", "two resistances"], ())
    assert [(row["means"], row.get("need")) for row in rows] == [
        ("+#% to Fire Resistance", None), ("+#% to Cold Resistance", "2 of 2"), ("+#% to Lightning Resistance", "2 of 2")]
    # An exact modifier is not one of a choice either.
    wants = craft_profit.read_wants(item, ["two resistances", ">=20 +#% to Fire Resistance"], ())
    assert [len(want.options) for want in wants] == [2, 2, 0]
    # One modifier cannot fill two choices.
    wants, _ = craft_words.read_wants(item, ["fire res or cold res", "fire res or lightning res"], ())
    with pytest.raises(ValueError, match="Fire Resistance is in two of your choices"):
        craft_sim.bench(item, wants, {}, {})
    # "Any" leaves the element open, not the roll.
    _, rows = craft_words.read_wants(item, ["any res"], ())
    assert {row["atLeast"] for row in rows} == {31}
    wants, _ = craft_words.read_wants(item, ["life or mana"], ())
    assert len(wants) == 1 and len(wants[0].options) == 2
    for said, message in (("banana", "fits 'banana'"), ("4 of life, mana", "4 of 2"), ("life T30", "tiers, not 30"), ("900 life", "at most")):
        with pytest.raises(ValueError, match=message):
            craft_words.read_wants(item, [said], ())
    # A choice is one counted group on the trade site.
    ids = {craft_profit.trade_study._stat_text(text): text for text in ("#% to Fire Resistance", "#% to Cold Resistance",
                                                                        "#% to Lightning Resistance", "# to maximum Life")}
    wants, _ = craft_words.read_wants(item, ["life", "two resistances"], ())
    named, choice = craft_profit._stat_groups(item, wants, ids)
    assert len(named["filters"]) == 1 and choice["type"] == "count" and choice["value"] == {"min": 2} and len(choice["filters"]) == 3


@needs_data
def test_fractured_bases_are_searched_by_the_fractured_modifier(game, monkeypatch):  # noqa: F811
    def entries(kind):
        return {"id": kind, "entries": [{"id": f"{kind}.life", "text": "# to maximum Life"}, {"id": f"{kind}.fire", "text": "#% to Fire Resistance"}]}

    asked = []
    monkeypatch.setattr(craft_profit, "_asking", lambda client, league, query, rates, base: asked.append(query["query"]))
    client = type("Client", (), {"stats": lambda self: {"result": [entries("explicit"), entries("fractured")]}})()
    item = thing(game)
    wants, _ = craft_words.read_wants(item, ["life", "fire res"], ())
    craft_profit.base_market(client, "Test", {}, item, craft_sim.Buy("rare", 2, 4, True), wants)
    ids = [row["id"] for row in asked[0]["stats"][0]["filters"]]
    assert ids == ["explicit.life", "explicit.fire", "fractured.life", "pseudo.pseudo_number_of_affix_mods"]
    assert asked[0]["filters"]["misc_filters"]["filters"]["fractured_item"] == {"option": "true"}
    # The fractured one of a choice is one of the two the base needs. The wording of a choice does not matter.
    wants, _ = craft_words.read_wants(item, ["life or fire res", "fire res or life"], ())
    craft_profit.base_market(client, "Test", {}, item, craft_sim.Buy("rare", 2, 4, True), wants)
    assert [(row["value"]["min"], row["filters"][0]["id"].split(".")[0]) for row in asked[1]["stats"][1:]] == [(2, "explicit"), (1, "fractured")]


@pytest.mark.parametrize(("asks", "price"), [((1, 2, 10, 10, 10), 10), ((4, 6, 9, 30), 6)])
def test_agreeing_sellers_set_the_sale_price(monkeypatch, asks, price):
    sample = {"rows": [{"divine": ask} for ask in asks], "depth": len(asks)}
    monkeypatch.setattr(craft_profit.trade_study, "take_sample", lambda *args: sample)
    assert craft_profit._asking(None, "Test", {}, {}, None, selling=True)["divine"] == price


@needs_data
def test_replacements_for_the_players_base_are_not_free(game, monkeypatch):  # noqa: F811
    monkeypatch.setattr(craft_profit, "base_estimate", lambda *args: None)
    result = craft_cost.estimate(game, "Sapphire Ring", ["mana", "two resistances"], have=["life"], seconds=0.3)
    assert result["bases"]["priceEach"] is None and "currency only" in result["notes"][0]


@needs_data
def test_kinds_of_items_become_a_base(game):  # noqa: F811
    def tags(text, wants=""):
        return set(game.base_by_name(craft_words.read_base(game, text, 82, craft_profit.CATEGORIES, wants)[0])[1]["tags"])

    assert {"int_armour", "body_armour"} <= tags("ES chest") & tags("energy shield body armour") and "shield" in tags("armour shield")
    assert "boots" in tags("evasion boots")
    assert "int_armour" in tags("helmets", "high ES") and "dex_armour" in tags("evasion boots")
    assert "str_dex_armour" in tags("armour and evasion gloves") and "warstaff" in tags("quarterstaves")
    assert craft_words.read_base(game, "sapphire ring", 82, craft_profit.CATEGORIES) == ("Sapphire Ring", None)
    with pytest.raises(ValueError, match="No base or kind"):
        craft_words.read_base(game, "toaster", 82, craft_profit.CATEGORIES)


@needs_data
def test_a_ballpark_needs_no_trade_site(game, monkeypatch):  # noqa: F811
    def no_trade(*args, **kwargs):
        raise AssertionError("The trade site was used.")

    monkeypatch.setattr(craft_profit, "TradeClient", no_trade)
    prices = craft_profit.economy.prices()
    for name in ("Greater Essence of Insulation", "Preserved Collarbone", "Omen of Dextral Necromancy", "Omen of Sinistral Necromancy",
                 "Omen of Abyssal Echoes", "Orb of Annulment", "Omen of Light", "Fracturing Orb"):
        prices["items"][name] = {"divine": 0.001}
    monkeypatch.setattr(craft_profit.economy, "prices", lambda *args, **kwargs: prices)
    result = craft_cost.estimate(game, "Sapphire Ring", ["life", "a resistance"], seconds=0.3)
    cost = result["cost"]
    assert 0 < cost["halfOfTheTimeUnder"] <= cost["average"] < cost["nineOfTenUnder"]
    assert all(row["average"] >= cost["average"] for row in result["otherWays"])
    assert result["steps"] and not list(craft_profit._folder().glob("craft-*.json"))
    # The order in which the player names the modifiers does not matter.
    again = craft_cost.estimate(game, "Sapphire Ring", ["a resistance", "life"], seconds=0.3)
    assert again["cost"]["average"] == pytest.approx(cost["average"], rel=0.35)
    easier = craft_cost.estimate(game, "Sapphire Ring", ["life", "a resistance"], quality="any", seconds=0.3)
    assert easier["cost"]["average"] < cost["average"]
    mine = craft_cost.estimate(game, "Sapphire Ring", ["a resistance"], have=["life"], fractured=True, seconds=0.3)
    assert mine["cost"]["average"] < cost["average"] and mine["alreadyOnIt"][0]["means"] == "+# to maximum Life"
    assert mine["bases"]["kind"].startswith("yours")
    # The finished item may name what is already there.
    again = craft_cost.estimate(game, "Sapphire Ring", ["good life", "a resistance"], have=["life"], fractured=True, seconds=0.3)
    assert len(again["understood"]) == len(mine["understood"]) and again["alreadyOnIt"] == mine["alreadyOnIt"]
    with pytest.raises(ValueError, match="already has everything"):
        craft_cost.estimate(game, "Sapphire Ring", ["life"], have=["life"])
    with pytest.raises(ValueError, match="lower roll than you want"):
        craft_cost.estimate(game, "Sapphire Ring", ["fire res T1"], have=["fire res T4"], fractured=True)
    with pytest.raises(ValueError, match="fractured modifier first"):
        craft_cost.estimate(game, "Sapphire Ring", ["life"], fractured=True)
