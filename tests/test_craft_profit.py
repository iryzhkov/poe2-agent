from collections import Counter
from random import Random
from types import SimpleNamespace

import pytest

from poe2agent import craft_profit, crafting, paths

needs_data = pytest.mark.skipif(not (paths.repoe_dir() / "mods.json").exists(), reason="Game data is not installed")


def affix(name, group, weight=1, side="prefix", level=1):
    return crafting.Affix(name, side, level, (side, group), group, weight)


def fake_item(pool):
    limits = {"normal": 0, "magic": 1, "rare": 3}
    return SimpleNamespace(state=(), rarity="normal", pool=pool, rare_limit=3, limit=limits.__getitem__)


def worn(name, base, *lines, item_class="Ring", rarity="RARE"):
    return {"class": item_class, "base": base, "rarity": rarity, "name": name, "lines": list(lines)}


def test_demand_counts_shared_modifiers_and_usual_rolls():
    builds = [
        [worn("A", "Sapphire Ring", "Adds 20 to 30 Cold damage to Attacks", "+40% to Fire Resistance")],
        [worn("B", "Sapphire Ring", "Adds 10 to 20 Cold damage to Attacks", "+20% to Fire Resistance")],
        [worn("C", "Ruby Ring", "+30% to Fire Resistance"), worn("Kalandra", "Ring", rarity="UNIQUE"),
         worn("D", "Wrath Sceptre", "+3 to Level of all Minion Skills", item_class="Sceptre")],
    ]
    rings, sceptres = craft_profit.summarise(builds)
    assert (rings["itemClass"], rings["worn"], rings["rares"]) == ("Ring", 4, 3)
    assert rings["uniques"] == [("Kalandra", 1)] and rings["bases"][0] == ("Sapphire Ring", 2)
    fire, cold = rings["modifiers"]
    assert (fire["modifier"], fire["share"], fire["median"], fire["best"]) == ("#% to Fire Resistance", 1.0, 30, 40)
    assert (cold["modifier"], cold["share"], cold["best"]) == ("Adds # to # Cold damage to Attacks", 0.67, 25)
    assert rings["oftenTogether"][0]["items"] == 2
    assert sceptres["modifiers"][0]["want"] == ">=3 # to Level of all Minion Skills"
    assert [row["itemClass"] for row in craft_profit.summarise(builds, "Sceptre")] == ["Sceptre"]


def test_recipe_cost_matches_the_exact_odds():
    # One wanted modifier out of four equally likely ones, and a single use per base.
    target = affix("target", 1)
    pool = crafting.Pool([target, affix("b", 2), affix("c", 4), affix("d", 8)], set())
    item = fake_item(pool)
    steps = craft_profit.recipe_steps(item, [{"use": "transmute", "until": 1, "max": 1}], 1)
    run = craft_profit.simulate(item, steps, (frozenset({target}),), seconds=60)
    row = craft_profit.cost(run, {"Orb of Transmutation": {"divine": 0.5}}, 1.5)
    assert row["successPerBase"] == pytest.approx(0.25, abs=0.015)
    assert row["cost"] == pytest.approx(8, rel=0.06)
    assert row["uses"] == pytest.approx(row["basesPerItem"])
    again = craft_profit.simulate(item, steps, (frozenset({target}),), seconds=60)
    assert again == run


def test_chaos_repeats_on_the_same_base_and_unpriced_currency_gives_no_cost():
    target = affix("target", 1)
    pool = crafting.Pool([target, *(affix(str(n), 2 ** n, side=side) for n, side in
                                    ((1, "prefix"), (2, "prefix"), (3, "suffix"), (4, "suffix")))], set())
    item = fake_item(pool)
    recipe = [{"use": "transmute"}, {"use": "regal"}, {"use": "chaos", "until": "all"}]
    steps = craft_profit.recipe_steps(item, recipe, 1)
    spent = Counter()
    assert all(craft_profit.run_once(item, steps, (frozenset({target}),), Random(seed), spent) for seed in range(40))
    assert spent["Orb of Transmutation"] == spent["Regal Orb"] == 40 and spent["Chaos Orb"] > 0
    run = {"basesTried": 40, "finished": 40, "spent": spent}
    row = craft_profit.cost(run, {"Chaos Orb": {"divine": 1}}, 0)
    assert row["cost"] is None and "Regal Orb" in row["note"]
    assert "too few" in craft_profit.cost({"basesTried": 100, "finished": 2, "spent": Counter()}, {}, 0)["note"]


@pytest.mark.parametrize(("recipe", "message"), [
    ([], "list of steps"),
    ([{"use": "chaos"}], "needs a rare item"),
    ([{"use": "transmute"}, {"use": "exalt"}], "needs a rare item, but it is magic"),
    ([{"use": "transmute", "until": 0}], "until"),
    ([{"use": "transmute", "max": 0}], "max"),
    ([{"use": "transmute", "typo": 1}], "typo"),
    ([{"use": "polish"}], "Unknown crafting method"),
])
def test_impossible_recipes_are_refused(recipe, message):
    with pytest.raises(ValueError, match=message):
        craft_profit.recipe_steps(fake_item(crafting.Pool([], set())), recipe, 1)


def test_built_in_recipes_are_legal_and_own_ones_are_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "home", lambda: tmp_path)
    for rows in craft_profit.recipes().values():
        assert craft_profit.recipe_steps(fake_item(crafting.Pool([], set())), rows, 3)
    mine = [{"use": "transmute"}]
    craft_profit.save_recipe("mine", mine)
    assert craft_profit.recipes()["mine"] == mine
    craft_profit.save_recipe("mine", None)
    assert "mine" not in craft_profit.recipes()
    with pytest.raises(ValueError, match="no own recipe"):
        craft_profit.save_recipe("slam", None)


class Market:
    """Answers searches with asking prices and remembers what was searched."""

    def __init__(self, *prices):
        self.prices, self.bodies = list(prices), []

    def clock(self):
        return 1_800_000_000.0

    def stats(self):
        return {"result": [{"id": "explicit", "entries": [
            {"id": "explicit.fire", "text": "#% to [Resistances|Fire Resistance]"},
            {"id": "explicit.cold", "text": "Adds # to # Cold damage to Attacks"},
            {"id": "explicit.phys", "text": "Adds # to # Physical Damage"},
            {"id": "explicit.local", "text": "Adds # to # Physical Damage (Local)"}]}]}

    def search(self, league, body):
        self.bodies.append(body["query"])
        asks = self.prices.pop(0)
        return {"id": "q", "result": [str(value) for value in asks], "total": len(asks)}

    def fetch(self, ids, query_id):
        base = self.bodies[-1].get("type", "Any")
        return {"result": [{"id": f"{index}", "item": {"baseType": base}, "listing": {
            "indexed": "2027-01-15T07:00:00Z", "price": {"amount": float(value), "currency": "divine"}}}
            for index, value in enumerate(ids)]}


@pytest.fixture
def game(tmp_path, monkeypatch):
    from poe2agent import crafting_tools
    from poe2agent.gamedata import GameData

    game = GameData(paths.repoe_dir())
    monkeypatch.setattr(paths, "home", lambda: tmp_path)
    currencies = {"Orb of Transmutation", "Orb of Augmentation", "Regal Orb", "Exalted Orb", "Chaos Orb", "Divine Orb"}
    names = {prefix + name for prefix in ("", "Greater ", "Perfect ") for name in currencies} | {"Omen of Whittling"}
    monkeypatch.setattr(craft_profit.economy, "prices", lambda *args, **kwargs: {
        "league": "Test", "items": {name: {"divine": 0.001} for name in names}})
    monkeypatch.setattr(craft_profit.trade_study, "require_enabled", lambda: None)
    # Every tier equally likely, so the test does not need Craft of Exile's file.
    original = crafting_tools.CraftItem.__init__

    def even(self, *args, **kwargs):
        monkeypatch.setattr(crafting_tools.affix_weights, "load", lambda: SimpleNamespace(
            source="test", mapped=lambda game, base, level: {
                "weights": {key: 100 for key, mod in game.mods.items() if mod.get("generation_type") in ("prefix", "suffix")},
                "unmatchedRows": []}))
        original(self, *args, **kwargs)

    monkeypatch.setattr(crafting_tools.CraftItem, "__init__", even)
    return game


@needs_data
def test_profit_uses_the_worst_accepted_roll_and_falls_back_to_any_base(game):
    market = Market([9], [4, 4.1, 4.2], [0.1, 0.1, 0.1])
    result = craft_profit.evaluate(game, "Sapphire Ring", 82, [">=30 #% to Fire Resistance", "cold damage to attacks T3"],
                                   client=market, seconds=1)
    first, second, plain = market.bodies
    assert first["type"] == "Sapphire Ring" and "type" not in second and plain["type"] == "Sapphire Ring"
    assert second["filters"]["type_filters"]["filters"]["category"]["option"] == "accessory.ring"
    stats = {row["id"]: row["value"]["min"] for row in second["stats"][0]["filters"]}
    assert set(stats) == {"explicit.fire", "explicit.cold"}
    assert 25 < stats["explicit.fire"] <= 32
    assert plain["filters"]["type_filters"]["filters"]["rarity"]["option"] == "normal"
    assert (result["sale"]["divine"], result["basePrice"]["divine"]) == (4, 0.1)
    best = result["cheapest"]
    assert result["profit"] == pytest.approx(4 - best["cost"])
    assert best["cost"] == min(way["cost"] for way in result["ways"] if way["cost"] is not None)
    assert best["cost"] >= 0.1 * best["basesPerItem"]
    craft_profit.evaluate(game, "Sapphire Ring", 82, ["cold resistance"], sell_price=0.01, base_price=0.1, name="Bad", seconds=1)
    ranked = craft_profit.compare()["crafts"]
    assert [row["name"] for row in ranked][-1] == "Bad" and ranked[-1]["profit"] < 0


@needs_data
def test_local_weapon_damage_uses_the_local_search(game):
    item = craft_profit.CraftItem(game, {"base": "Aegis Quarterstaff", "item_level": 82, "rarity": "normal"})
    options = craft_profit.choices(item, ">=20 Adds # to # Physical Damage")
    ids = craft_profit.trade_study.stat_ids(Market().stats())
    assert craft_profit._stat_filter(item, options, ids)["id"] == "explicit.local"


@needs_data
@pytest.mark.parametrize(("want", "message"), [
    ([">=500 #% to Fire Resistance"], "reaches at most"),
    (["# to Level of all Minion Skills"], "cannot roll on Sapphire Ring"),
    (["cold resistance T3", "cold resistance T2"], "cannot all be on one item"),
    ([], "one to six"),
])
def test_impossible_wants_are_refused(game, want, message):
    with pytest.raises(ValueError, match=message):
        craft_profit.evaluate(game, "Sapphire Ring", 82, want, sell_price=1, base_price=0)
