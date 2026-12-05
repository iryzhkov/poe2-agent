from collections import Counter
from random import Random
from types import SimpleNamespace

import pytest

from poe2agent import craft_profit, craft_sim, crafting, paths

needs_data = pytest.mark.skipif(not (paths.repoe_dir() / "mods.json").exists(), reason="Game data is not installed")


def affix(name, group, weight=1, side="prefix", level=1):
    return crafting.Affix(name, side, level, (side, group), group, weight)


def fake_item(pool):
    limits = {"normal": 0, "magic": 1, "rare": 3}
    return SimpleNamespace(state=(), rarity="normal", pool=pool, rare_limit=3, limit=limits.__getitem__, level=82,
                           base={"item_class": "Ring"}, game=SimpleNamespace(mods={}))


def fake_bench(affixes, *wanted, **extra):
    pool = crafting.Pool(affixes, set())
    return craft_sim.Bench(fake_item(pool), pool, tuple(frozenset({row}) for row in wanted), **extra)


def bench_with(state, affixes, *wanted, **extra):
    """An unfinished rare item with exactly these modifiers on it."""
    bench = fake_bench(affixes, *wanted, **extra)
    work = craft_sim.Work(bench, craft_sim.Buy("rare"), Random(1))
    work.state = tuple(state)
    return bench, work


def one_use(bench, code):
    return craft_sim._uses(bench, code, 0)[0]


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
    bench = fake_bench([target, affix("b", 2), affix("c", 4), affix("d", 8)], target)
    recipe = craft_sim.read_recipe(bench, [{"use": "transmute", "until": 1, "max": 1}, {"use": "regal"}])
    run = craft_sim.simulate(bench, recipe, seconds=60)
    prices = {"Orb of Transmutation": {"divine": 0.5}, "Regal Orb": {"divine": 0}}
    row = craft_profit.cost(run, prices, 1.5, 20)
    assert run["finished"] == craft_sim.ENOUGH_FINISHED
    assert row["successPerBase"] == pytest.approx(0.25, abs=0.02)
    assert row["cost"] == pytest.approx(8, rel=0.08) and row["cost"] < row["costAtWorst"] < row["cost"] * 1.12
    assert row["uses"] == pytest.approx(row["basesPerItem"] + 1)
    assert row["breakEvenBase"] == pytest.approx((20 - 2) / 4, rel=0.08)
    assert craft_sim.simulate(bench, recipe, seconds=60) == run
    unpriced = craft_profit.cost(run, prices, None)
    assert unpriced["cost"] is None and unpriced["currencyCost"] == pytest.approx(2, rel=0.08)


def test_a_removal_without_an_addition_is_paid_for_and_changes_the_item():
    wanted, others = affix("wanted", 1), [affix("p2", 2), affix("p3", 4)]
    suffix = affix("suffix", 8, side="suffix")
    bench, work = bench_with((wanted, *others, suffix), [wanted, *others, suffix], suffix)
    spent = Counter()
    assert work.apply(one_use(bench, "annul-exalt+suffix-annulment+prefix-exaltation"), spent)
    assert spent == {"Orb of Annulment": 1, "Omen of Dextral Annulment": 1} and suffix not in work.state


def test_chaos_repeats_on_the_same_base_and_unpriced_currency_gives_no_cost():
    target = affix("target", 1)
    bench = fake_bench([target, *(affix(str(n), 2 ** n, side=side) for n, side in
                                  ((1, "prefix"), (2, "prefix"), (3, "suffix"), (4, "suffix")))], target)
    recipe = craft_sim.read_recipe(bench, [{"use": "transmute"}, {"use": "regal"}, {"use": "chaos", "until": "all"}])
    spent = Counter()
    assert all(craft_sim.run_once(bench, recipe, Random(seed), spent)[0] for seed in range(40))
    assert spent["Orb of Transmutation"] == spent["Regal Orb"] == 40 and spent["Chaos Orb"] > 0
    run = {"basesTried": 40, "finished": 40, "clicks": 90, "spent": spent, "batches": []}
    row = craft_profit.cost(run, {"Chaos Orb": {"divine": 1}}, 0)
    assert row["cost"] is None and "Regal Orb" in row["note"]
    assert "too few" in craft_profit.cost({"basesTried": 100, "finished": 2, "spent": Counter()}, {}, 0)["note"]


def test_a_bought_base_has_the_named_modifiers_and_no_free_wanted_ones():
    first, second = affix("first", 1), affix("second", 2, side="suffix")
    others = [affix(f"p{n}", 2 ** (n + 2)) for n in range(4)] + [affix(f"s{n}", 2 ** (n + 8), side="suffix") for n in range(4)]
    bench = fake_bench([first, second, *others], first, second)
    buy = craft_sim.read_recipe(bench, [{"buy": "rare", "with": 1, "mods": 4}, {"use": "exalt"}]).buy
    for seed in range(30):
        work = craft_sim.Work(bench, buy, Random(seed))
        assert first in work.state and second not in work.state and len(work.state) == 4


def test_only_the_wanted_fracture_is_kept_and_nothing_removes_it():
    wanted, rest = affix("wanted", 1), [affix("a", 2), affix("b", 4, side="suffix"), affix("c", 8, side="suffix")]
    extra = [affix("d", 16), affix("e", 32, side="suffix")]
    hits = 0
    for seed in range(400):
        bench, work = bench_with((wanted, *rest), [wanted, *rest, *extra], wanted)
        work.rng = Random(seed)
        # A desecrated modifier counts to the four but is never the fractured one.
        work.desecrated = rest[0]
        hit = work.apply(one_use(bench, "fracture"), Counter())
        assert work.fractured is not rest[0] and hit == (work.fractured is wanted)
        hits += hit
        if hit:
            assert not work.possible(one_use(bench, "fracture"), False)
            for _ in range(6):
                work.apply(one_use(bench, "chaos"), Counter())
            assert wanted in work.state
    assert hits / 400 == pytest.approx(1 / 3, abs=0.07)


def test_a_fracture_that_cannot_happen_ends_the_base():
    wanted, rest = affix("wanted", 1), [affix("a", 2), affix("b", 4, side="suffix"), affix("c", 8, side="suffix")]
    bench = fake_bench([wanted, *rest], wanted)
    for mods, possible, uses in ((3, False, 1), (4, True, 1), (4, True, 2)):
        recipe = craft_sim.read_recipe(bench, [{"buy": "rare", "with": 1, "mods": mods}, {"use": "fracture", "max": uses}])
        spent = Counter()
        finished = sum(craft_sim.run_once(bench, recipe, Random(seed), spent)[0] for seed in range(40))
        assert (finished > 0) == possible
        assert spent["Fracturing Orb"] == (40 if possible else 0)


def test_the_essence_is_chosen_by_what_the_item_still_needs():
    life, fire = affix("life", 1), affix("fire", 2, side="suffix")
    mods = {"Greater Essence of the Body": ((life, 0.5), (affix("low", 1, weight=2), 0.5)), "Greater Essence of Fire": ((fire, 1.0),)}
    bench, work = bench_with((fire,), [life, fire], life, fire, essences=mods, table=dict.fromkeys(mods, {}))
    work.rarity = "magic"
    uses = tuple(craft_sim._uses(bench, "essence", 0))
    assert [list(use.costs) for use in uses] == [["Greater Essence of Fire"], ["Greater Essence of the Body"]]
    assert work.choose(uses, False) is uses[1]
    work.state = (life,)
    assert work.choose(uses, False) is uses[0]


def test_the_second_reveal_is_paid_for_only_when_it_is_used():
    base, junk = affix("base", 1), affix("junk", 2, side="suffix")
    lord = affix("lord", 4, weight=None, side="suffix", level=65)
    for abyssal, omens in (((((lord, 1.0),),), 0), ((), 1)):
        bench, work = bench_with((base,), [base, junk], lord, abyssal=abyssal)
        spent = Counter()
        work.apply(one_use(bench, "desecrate+suffix-necromancy+echoes"), spent)
        assert spent["Omen of Abyssal Echoes"] == omens and spent["Preserved Collarbone"] == 1


def test_essences_give_their_modifier_once_and_never_into_a_taken_group():
    life, junk = affix("life", 1), [affix("a", 2), affix("b", 4), affix("c", 8, side="suffix"), affix("d", 16, side="suffix")]
    mods = {"Greater Essence of the Body": ((life, 1.0),), "Perfect Essence of the Body": ((life, 1.0),)}
    bench, work = bench_with(junk, [life, *junk], life, essences=mods, table=dict.fromkeys(mods, {}))
    assert list(one_use(bench, "essence").costs) == ["Greater Essence of the Body"]
    use = one_use(bench, "perfect-essence+suffix-crystallisation")
    assert set(use.costs) == {"Perfect Essence of the Body", "Omen of Dextral Crystallisation"}
    work.apply(use, Counter())
    assert life in work.state and len(work.state) == 4 and set(junk[:2]) < set(work.state)
    assert not work.possible(use, False)
    # With all prefixes taken, the essence has to remove a prefix.
    prefixes = (affix("x", 32), affix("y", 64), affix("z", 128))
    bench, work = bench_with((*prefixes, junk[2]), [life, *junk, *prefixes], life, essences=mods, table=dict.fromkeys(mods, {}))
    assert set(work.losses(one_use(bench, "perfect-essence"))) == set(prefixes)
    with pytest.raises(ValueError, match="No essence gives"):
        one_use(fake_bench([life], junk[0], essences=mods, table=dict.fromkeys(mods, {})), "essence")


def test_desecration_offers_an_abyssal_modifier_on_the_chosen_side_and_light_replaces_a_bad_one():
    base, plain = affix("base", 1), [affix(f"s{n}", 2 ** n, side="suffix") for n in range(1, 8)]
    lord = affix("lord", 2 ** 10, weight=None, side="suffix", level=65)
    bench, work = bench_with((base,), [base, *plain], lord, abyssal=(((lord, 1.0),),))
    prefix, suffix = craft_sim._uses(bench, "desecrate+side", 0)
    assert suffix.costs == {"Preserved Collarbone": 1, "Omen of Dextral Necromancy": 1}
    assert not work.possible(prefix, False) and work.choose((prefix, suffix), False) is suffix
    spent = Counter()
    work.apply(suffix, spent)
    assert work.desecrated is lord and "Omen of Light" not in spent
    # A bad one stays until a step repeats the desecration, and then costs an annulment and the omen.
    bench, work = bench_with((base, plain[0]), [base, *plain], lord, abyssal=(((lord, 1.0),),))
    work.desecrated = plain[0]
    assert not work.possible(suffix, False) and work.possible(suffix, True)
    work.apply(suffix, spent)
    assert work.state == (base, lord) and spent["Omen of Light"] == spent["Orb of Annulment"] == 1


def test_chaos_waits_until_one_side_is_full_and_the_lowest_modifier_is_junk():
    prefixes = [affix(f"p{n}", 2 ** n, level=60) for n in range(3)]
    junk, high = affix("junk", 8, side="suffix", level=20), affix("high", 16, side="suffix", level=70)
    target, last = affix("target", 32, side="suffix", level=50), affix("last", 64)
    bench, work = bench_with((prefixes[0], prefixes[1], junk), [*prefixes, junk, high, target, last], prefixes[0], target, last)
    codes = ("greater-chaos+whittling", "greater-exalt+fill", "greater-exalt")
    uses = tuple(use for code in codes for use in craft_sim._uses(bench, code, 0))

    def chosen():
        return set(work.choose(uses, False).costs)

    work.last = 2
    # Two prefixes: a new modifier could be a prefix, so the prefixes are filled first.
    assert chosen() == {"Greater Exalted Orb", "Omen of Sinistral Exaltation"}
    work.state = (*prefixes, junk)
    assert chosen() == {"Greater Chaos Orb", "Omen of Whittling"}
    # The lowest modifier is now a wanted one, so something lower has to come first.
    work.state = (*prefixes, high)
    assert chosen() == {"Greater Exalted Orb"}
    # Something is missing on both sides, so chaos still waits for a full one.
    work.last, work.state = 0, (prefixes[1], junk)
    work.bench.goal = (frozenset({prefixes[1]}), frozenset({target}), frozenset({last}))
    assert "Greater Exalted Orb" in chosen()
    work.last, work.bench.goal = 2, (frozenset({prefixes[0]}), frozenset({target}), frozenset({last}))
    # One modifier beside the fractured one can be rolled without preparation.
    work.state, work.fractured = (prefixes[0], junk), prefixes[0]
    assert chosen() == {"Greater Chaos Orb", "Omen of Whittling"}


def test_the_hardest_modifier_is_left_for_the_bone_and_a_lucky_bone_does_not_count_as_the_rest():
    common, rare, lord = affix("common", 1, weight=90), affix("rare", 2, weight=1), affix("lord", 4, weight=None)
    bench = fake_bench([common, rare], common, rare)
    assert craft_sim.left_for_last(bench, 0) == 1 and craft_sim.left_for_last(bench, 1) == 1
    bench, work = bench_with((common,), [common, rare], common, rare, lord, abyssal=(((lord, 1.0),),))
    assert work.last == 2
    step, = craft_sim.read_recipe(bench, [{"buy": "rare", "mods": 1}, {"use": "exalt", "until": "rest"}]).steps
    assert not work.reached(step)
    work.state, work.desecrated = (common, rare), rare
    assert not work.reached(step)
    work.desecrated = None
    assert work.reached(step)


@pytest.mark.parametrize(("recipe", "message"), [
    ([], "list of steps"),
    ([{"use": "chaos"}], "needs a rare item"),
    ([{"use": "transmute"}, {"use": "exalt"}], "needs a rare item, but it is magic"),
    ([{}], "must name a crafting method"),
    (["chaos"], "must name a crafting method"),
    ([{"use": "transmute", "until": 0}], "until"),
    ([{"use": "transmute", "max": 0}], "max"),
    ([{"use": "transmute", "typo": 1}], "typo"),
    ([{"use": "polish"}], "Unknown crafting method"),
    ([{"use": "transmute"}], "ends with a magic item"),
    ([{"buy": "rare"}, {"use": "chaos"}], "needs with or mods"),
    ([{"buy": "magic", "mods": 3}, {"use": "regal"}], "cannot have 3"),
    ([{"buy": "magic", "with": 2}, {"use": "regal"}], "only 1 are wanted"),
    ([{"buy": "magic", "mods": 1}, {"use": "chaos"}], "needs a rare item"),
    ([{"buy": "rare", "mods": 4}, {"use": "ruby-desecrate"}], "Unknown crafting method"),
    ([{"buy": "rare", "mods": 4}, {"use": "chaos+liege"}], "cannot be used"),
    ([{"buy": "rare", "mods": 4}, {"use": "Essence of Nothing"}], "Unknown essence"),
    ([{"buy": "rare", "mods": 4}, {"use": "fracture+side"}], "side cannot be used"),
    ([{"buy": "rare", "mods": 4}, {"use": "chaos+fill"}], "fill cannot be used"),
])
def test_impossible_recipes_are_refused(recipe, message):
    with pytest.raises(ValueError, match=message):
        craft_sim.read_recipe(fake_bench([], affix("a", 1)), recipe)


def test_built_in_recipes_are_legal_and_own_ones_are_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "home", lambda: tmp_path)
    for name, rows in craft_profit.recipes().items():
        craft_profit.save_recipe(f"copy of {name}", rows)
    for broken in ([{}], [{"use": "transmute"}]):
        with pytest.raises(ValueError, match="crafting method|ends with a magic item"):
            craft_profit.save_recipe("broken", broken)
    assert "broken" not in craft_profit.recipes()
    mine = [{"use": "transmute"}, {"use": "regal"}]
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
            {"id": "explicit.coldres", "text": "#% to [Resistances|Cold Resistance]"},
            {"id": "explicit.cold", "text": "Adds # to # Cold damage to Attacks"},
            {"id": "explicit.phys", "text": "Adds # to # Physical Damage"},
            {"id": "explicit.local", "text": "Adds # to # Physical Damage (Local)"}]},
            {"id": "desecrated", "entries": [{"id": "desecrated.speed", "text": "#% increased [SkillSpeed|Skill Speed]"},
                                             {"id": "desecrated.fire", "text": "#% to [Resistances|Fire Resistance]"}]}]}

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
    monkeypatch.setattr(craft_sim, "essence_table", lambda folder: {"Greater Essence of Insulation": {"Ring": "FireResist6"}})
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
def test_profit_prices_the_roll_it_crafts_and_falls_back_to_any_base(game):
    market = Market([9], [4, 4.1, 4.2], [0.1, 0.1, 0.1])
    result = craft_profit.evaluate(game, "Sapphire Ring", 82, [">=34 #% to Fire Resistance", "cold damage to attacks T3"],
                                   recipe="greater slam", client=market, seconds=1)
    first, second, plain = market.bodies
    assert first["type"] == "Sapphire Ring" and "type" not in second and plain["type"] == "Sapphire Ring"
    assert second["filters"]["type_filters"]["filters"]["category"]["option"] == "accessory.ring"
    stats = {row["id"]: row["value"]["min"] for row in second["stats"][0]["filters"]}
    assert set(stats) == {"explicit.fire", "explicit.cold"}
    assert stats["explicit.fire"] == 34
    assert plain["filters"]["type_filters"]["filters"]["rarity"]["option"] == "normal"
    assert (result["sale"]["divine"], result["cheapest"]["basePrice"]) == (4, 0.1)
    best = result["cheapest"]
    assert result["profit"] == pytest.approx(4 - best["cost"])
    assert result["profitAtWorst"] < result["profit"] and best is result["ways"][0]
    assert best["cost"] >= 0.1 * best["basesPerItem"]
    craft_profit.evaluate(game, "Sapphire Ring", 82, ["cold resistance"], recipe="slam", sell_price=0.01, base_price=0.1, name="Bad", seconds=1)
    ranked = craft_profit.compare()["crafts"]
    assert [row["name"] for row in ranked][-1] == "Bad" and ranked[-1]["profit"] < 0


@needs_data
def test_only_rolls_at_or_above_the_minimum_count(game):
    item = craft_profit.CraftItem(game, {"base": "Sapphire Ring", "item_level": 82, "rarity": "normal"})
    want = craft_sim.wish(item, ">=44 #% to Fire Resistance")
    top, = want.tiers
    assert craft_sim.roll_chance(item, top, 44) == pytest.approx(2 / 5)  # 41 to 45
    assert craft_sim.roll_chance(item, top, 41) == 1
    bench = craft_sim.bench(item, [want], {}, {})
    good, = bench.goal
    total = sum(affix.weight for affix in bench.pool.tiers if affix.id == top.id)
    assert sum(affix.weight for affix in good) / total == pytest.approx(2 / 5)
    assert total == top.weight * craft_sim.ROLL_PARTS


@needs_data
def test_an_unlisted_plain_base_is_nearly_free_and_the_reply_says_so(game):
    market = Market([4, 4.1, 4.2], [])
    want = ["cold resistance"]
    result = craft_profit.evaluate(game, "Sapphire Ring", 82, want, recipe="slam", client=market, seconds=1)
    best = result["cheapest"]
    assert best["basePrice"] == craft_profit.WHITE_PRICE and best["basePriceFrom"] == "assumed"
    assert any("No plain base of item level 82 is listed" in note for note in result["notes"])
    assert result["breakEvenBase"] == pytest.approx((4 - best["currencyCost"]) / best["basesPerItem"])
    priced = craft_profit.evaluate(game, "Sapphire Ring", 82, want, recipe="slam", sell_price=4,
                                   base_price=result["breakEvenBase"], seconds=1)
    assert priced["profit"] == pytest.approx(0, abs=0.5)
    craft_profit.evaluate(game, "Sapphire Ring", 75, want, recipe="slam", sell_price=4, base_price=0, seconds=1)
    assert craft_profit.compare()["total"] == 2


@needs_data
def test_rolling_an_unlisted_magic_base_looks_up_the_plain_one(game):
    recipe = [{"buy": "magic", "with": 1}, {"use": "regal"}]
    market = Market([], [3, 3, 3])
    result = craft_profit.evaluate(game, "Sapphire Ring", 82, ["cold resistance"], recipe=recipe, sell_price=4, client=market, seconds=1)
    assert [body["filters"]["type_filters"]["filters"]["rarity"]["option"] for body in market.bodies] == ["magic", "normal"]
    assert result["cheapest"]["basePriceFrom"] == "rolling it yourself" and result["cheapest"]["basePrice"] > 3
    assert not any("No plain base" in note for note in result["notes"])


@needs_data
def test_a_brief_reply_keeps_the_least_roll_of_every_choice(game):
    result = craft_profit.evaluate(game, "Sapphire Ring", 82, ["40 life or 100 mana"], recipe="slam", sell_price=4, base_price=0, seconds=0.5)
    choice, = craft_profit.brief(result)["accepts"]
    assert [(row["modifier"], row["atLeast"]) for row in choice["anyOf"]] == [("+# to maximum Life", 40), ("+# to maximum Mana", 100)]


@needs_data
def test_each_recipe_is_priced_with_the_base_it_buys(game, monkeypatch):
    prices = craft_profit.economy.prices()
    for name in ("Preserved Collarbone", "Omen of Dextral Necromancy", "Omen of Sinistral Necromancy", "Greater Essence of Insulation"):
        prices["items"][name] = {"divine": 0.001}
    monkeypatch.setattr(craft_profit.economy, "prices", lambda *args, **kwargs: prices)
    known = craft_profit.recipes()
    monkeypatch.setattr(craft_profit, "recipes", lambda: {name: known[name] for name in ("greater slam", "essence, bone, cheap exalts")})
    want = ["cold damage to attacks T3", ">=31 #% to Fire Resistance"]
    market = Market([4, 4.1, 4.2], [0.5, 0.5, 0.5], [0.1, 0.1, 0.1])
    result = craft_profit.evaluate(game, "Sapphire Ring", 82, want, client=market, seconds=1)
    searched = {body["filters"]["type_filters"]["filters"]["rarity"]["option"]: body for body in market.bodies[1:]}
    assert "magic" in searched
    assert [row["id"] for row in searched["magic"]["stats"][0]["filters"]] == ["explicit.cold", "pseudo.pseudo_number_of_affix_mods"]
    way = next(row for row in result["ways"] if row["recipe"].startswith("essence"))
    assert way["buys"] == {"rarity": "magic", "wanted": 1, "mods": 1, "fractured": False} and way["basePrice"] in (0.5, 0.1)
    assert way["currency"]["Greater Essence of Insulation"] == pytest.approx(way["basesPerItem"])
    # Without a listed magic base it costs what rolling it from normal ones costs, and a cheaper one is worth a note.
    for sale in (4000, 4):
        given = craft_profit.evaluate(game, "Sapphire Ring", 82, want, sell_price=sale, base_price=1, seconds=1)
        magic = next(row for row in given["ways"] if row["recipe"].startswith("essence"))
        assert magic["basePrice"] > 1 and magic["basePriceFrom"] == "rolling it yourself"
        assert given["cheapest"]["cost"] == pytest.approx(min(row["cost"] for row in given["ways"]), rel=0.2)
        assert any("essence, bone" in note for note in given["notes"])
    # Plain bases that nobody lists are nearly free, so the cheap way still has a cost and leads.
    empty = craft_profit.evaluate(game, "Sapphire Ring", 82, want, sell_price=4, client=Market(*[[]] * 4), seconds=1)
    assert all(row["cost"] is not None for row in empty["ways"]) and empty["profit"] is not None
    shown = craft_profit.brief(empty)
    assert shown["accepts"][1] == {"modifier": "+#% to Fire Resistance", "atLeast": 31, "howMany": 1}
    assert shown["cheapest"]["steps"] and "steps" not in shown["ways"][0] and len(shown["ways"]) == len(empty["ways"]) - 1


@needs_data
def test_abyssal_modifiers_can_be_wanted(game):
    item = craft_profit.CraftItem(game, {"base": "Sapphire Ring", "item_level": 82, "rarity": "normal"})
    special = craft_sim.abyssal_mods(item)
    want = craft_sim.wish(item, ">=4 #% increased Skill Speed", special)
    assert craft_sim.wish(item, "increased Skill Speed", special).tiers == want.tiers
    bench = craft_sim.bench(item, [want], {}, {})
    recipe = craft_sim.read_recipe(bench, [{"buy": "rare", "mods": 2}, {"use": "desecrate+side+lord+echoes", "until": "all"}])
    use = recipe.steps[0].uses[0]
    assert set(use.costs) == {"Preserved Collarbone", "Omen of Sinistral Necromancy", "Omen of the Sovereign"}
    assert use.reroll == "Omen of Abyssal Echoes"
    done, _ = craft_sim.run_once(bench, recipe, Random(3), spent := Counter())
    assert done and spent["Omen of Light"] == spent["Preserved Collarbone"] - 1
    low = craft_profit.CraftItem(game, {"base": "Sapphire Ring", "item_level": 60, "rarity": "normal"})
    assert craft_sim.abyssal_mods(low) == ()


@needs_data
def test_the_bought_base_is_searched_with_its_modifier_count(game):
    item = craft_profit.CraftItem(game, {"base": "Sapphire Ring", "item_level": 82, "rarity": "normal"})
    want = craft_sim.wish(item, ">=31 #% to Fire Resistance")
    market = Market([1, 1, 1])
    craft_profit.base_market(market, "Test", {"divine": 1.0}, item, craft_sim.Buy("rare", 1, 4), [want])
    body, = market.bodies
    assert body["stats"][0]["filters"] == [{"id": "explicit.fire", "value": {"min": 31}},
                                           {"id": "pseudo.pseudo_number_of_affix_mods", "value": {"min": 4, "max": 4}}]
    assert body["filters"]["misc_filters"]["filters"]["fractured_item"] == {"option": "false"}


@needs_data
def test_hybrid_modifiers_search_every_line(game):
    item = craft_profit.CraftItem(game, {"base": "Sapphire Ring", "item_level": 82, "rarity": "normal"})
    hybrid = next(affix for affix in item.tiers if len(item.rows[affix.id]) == 2)
    texts = ["#".join(words) for words, _ in item.rows[hybrid.id]]
    ids = {craft_profit.trade_study._stat_text(text): f"explicit.{index}" for index, text in enumerate(texts)}
    filters = craft_profit._stat_filters(item, craft_profit.Want(frozenset({hybrid}), 1), ids)
    assert [row["id"] for row in filters] == ["explicit.0", "explicit.1"]


@needs_data
def test_local_weapon_damage_uses_the_local_search(game):
    item = craft_profit.CraftItem(game, {"base": "Aegis Quarterstaff", "item_level": 82, "rarity": "normal"})
    want = craft_sim.wish(item, ">=20 Adds # to # Physical Damage")
    ids = craft_profit._stat_ids(Market().stats())
    assert craft_profit._stat_filters(item, want, ids) == [{"id": "explicit.local", "value": {"min": 20}}]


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
