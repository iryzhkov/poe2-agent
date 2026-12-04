from collections import Counter
from dataclasses import replace
from random import Random

import pytest

from poe2agent import affix_weights, crafting, crafting_chain, crafting_tools, economy
from poe2agent.gamedata import GameData


CALC = {"seed": 2, "trials": 3000, "horizon": 70, "quantiles": [0.5, 0.9], "confidence_z": 1.96}


def affix(name, level, group, weight=1, side="prefix", **kwargs):
    return crafting.Affix(name, side, level, (side, group), group, weight, **kwargs)


def test_mixed_sides_fallback_group_and_tag_rules():
    low = affix("low", 20, 1, 50)
    high = affix("high", 40, 1, 5)
    fallback = affix("fallback", 25, 2, 10, "suffix")
    blocked = affix("blocked", 40, 4, 50, "suffix", spawn=(("stop", 0), ("base", 1)))
    present = affix("present", 30, 8, tags=frozenset({"stop"}))
    pool = crafting.Pool([low, high, fallback, blocked], {"base"}, [present])
    method = crafting.Method(35, 2, removes=True)
    assert set(pool.eligible((present,), method)) == {high, fallback}
    assert set(pool.eligible((present, high), method)) == {fallback}
    assert not list(pool.vacancies((present,), method))
    offered = {row[-1]: p for row, _, p in pool.step((present,), replace(method, removes=False))}
    assert offered == {high: pytest.approx(1 / 3), fallback: pytest.approx(2 / 3)}


def test_geometric_quantiles_and_independent_simulation():
    scratch = affix("scratch", 4, 1, 3)
    target = affix("target", 15, 2)
    pool = crafting.Pool([scratch, target], set())
    goal = crafting.Goal((frozenset({target}),))
    method = crafting.Method(0, 1, removes=True, repeat=True)
    odds = crafting.odds(pool, (scratch,), method, goal, frozenset(), CALC)
    assert odds["next"] == 0.25
    assert odds["continue"]["mean"] == 4
    assert odds["continue"]["quantiles"] == {"0.5": 3, "0.9": 9}

    rng = Random(12)
    attempts = Counter()
    for _ in range(20_000):
        uses = 1
        while rng.randrange(4) != 0:
            uses += 1
        attempts[uses] += 1
    assert sum(t * n for t, n in attempts.items()) / 20_000 == pytest.approx(odds["continue"]["mean"], abs=0.07)
    assert sum(attempts[n] for n in (1, 2, 3)) / 20_000 == pytest.approx(1 - 0.75**3, abs=0.01)


def test_whittling_ties_and_loss_policy_against_independent_simulation():
    filler = affix("filler", 1, 1)
    tied = affix("ties with keep", 10, 1)
    kept = affix("kept", 10, 2)
    target = affix("target", 20, 4)
    method = crafting.Method(0, 2, removes=True, lowest=True, repeat=True)
    goal = crafting.Goal((frozenset({target}),))
    odds = crafting.odds(crafting.Pool([filler, tied, kept, target], set()), (filler, kept),
                         method, goal, frozenset({kept}), CALC)
    assert odds["next"] == pytest.approx(1 / 3)
    assert odds["loseKeepNext"] == 0
    assert odds["loseKeepOnNextWhittleGivenMiss"] == pytest.approx(1 / 4)
    # Per cycle one draw hits, one rolls filler, and one leads to a 50/50 removal.
    # The stop-on-loss branch is a renewal race with 1/3 success and 1/6 loss.
    assert odds["stopOnLoss"]["success"] == pytest.approx(2 / 3)
    assert odds["stopOnLoss"]["mean"] == pytest.approx(7 / 3)

    rng = Random(13)
    wins, used = 0, 0
    for _ in range(20_000):
        while True:
            used += 1
            draw = rng.randrange(3)
            if draw == 0:
                wins += 1
                break
            if draw == 1 and rng.randrange(2) == 0:
                used += 1
                break
    assert wins / 20_000 == pytest.approx(odds["stopOnLoss"]["success"], abs=0.01)
    assert used / 20_000 == pytest.approx(odds["stopOnLoss"]["mean"], abs=0.04)
    assert "continue" not in odds


def test_double_exalt_recalculates_the_second_pool():
    a, b, c = (affix(name, 1, 1 << i) for i, name in enumerate("abc"))
    goal = crafting.Goal((frozenset({a}), frozenset({b})))
    method = crafting.Method(0, 2, additions=2)
    result = crafting.odds(crafting.Pool([a, b, c], set()), (), method, goal, frozenset(), CALC)
    assert result["next"] == pytest.approx(1 / 3)
    assert result["continue"]["mean"] == 1


def make_mod(name, text, level, group, side, lo, hi):
    return {"name": name, "text": text, "generation_type": side, "required_level": level, "domain": "item",
            "groups": [group], "stats": [{"id": group, "min": lo, "max": hi}],
            "spawn_weights": [{"tag": "ring", "weight": 1}]}


@pytest.fixture
def ring(monkeypatch):
    game = GameData()
    game.bases = {"ring": {"name": "Sapphire Ring", "domain": "item", "item_class": "Ring", "tags": ["ring"]}}
    game.mods = {
        "HighLightning": make_mod("of Lightning", "+(41-45)% to Lightning Resistance", 82, "lr", "suffix", 41, 45),
        "LowLightning": make_mod("of Sparks", "+(36-40)% to Lightning Resistance", 71, "lr", "suffix", 36, 40),
        "HighLife": make_mod("Hearty", "+(20-30) to maximum Life", 60, "life", "prefix", 20, 30),
        "LowLife": make_mod("Healthy", "+(10-20) to maximum Life", 20, "life", "prefix", 10, 20),
    }
    meta = [{"id_modifier": "1", "affix": "suffix", "modgroups": ["lr"]},
            {"id_modifier": "2", "affix": "prefix", "modgroups": ["life"]}]
    data = {"bases": {"seq": [{"name_base": "Ring", "id_base": 1}]}, "modifiers": {"seq": meta}, "tiers": {}}
    for mod_id, rows in (("1", [(82, 1, 41, 45), (71, 2, 36, 40), (12, 1, 5, 7)]),
                         ("2", [(60, 5, 20, 30), (20, 10, 10, 20)])):
        data["tiers"][mod_id] = {"1": [{"ilvl": level, "weighting": w, "nvalues": [[lo, hi]]}
                                       for level, w, lo, hi in rows]}
    weights = affix_weights.AffixWeights(data, {"fetched": "2026-11-26"})
    monkeypatch.setattr(affix_weights, "load", lambda: weights)

    def prices(league, types, cache_only):
        assert cache_only
        return {"items": {"Chaos Orb": {"divine": 0.02}, "Greater Chaos Orb": {"divine": 0.01}},
                "rates": {"exalted per divine": 100}, "fetched": "2026-11-26", "source": "poe.ninja"}
    monkeypatch.setattr(economy, "prices", prices)
    return game


def test_tiers_do_not_renumber_at_low_item_level_and_filter_keeps_denominator(ring):
    result = crafting_tools.craft_mods(ring, "Sapphire Ring", 80, "lightning res", method="perfect-exalt")
    assert len(result["families"]) == 1
    tier, = result["families"][0]
    assert tier["tier"] == 2
    assert tier["chance"] == pytest.approx(2/7, abs=0.0005)
    assert result["weightCoverage"]["unmatchedWeight"] == 1
    assert result["weightCoverage"]["eligibleUnmatchedWeight"] == 0
    normal = crafting_tools.craft_mods(ring, "Sapphire Ring", 80, "lightning res", method="exalt")
    assert normal["weightCoverage"]["eligibleUnmatchedWeight"] == 1
    assert normal["families"][0][0]["chance"] == pytest.approx(2 / 18, abs=0.0005)


def test_pasted_roll_ambiguity_and_advanced_fracture(ring):
    plain = "Item Class: Rings\nRarity: Rare\nTest Ring\nSapphire Ring\n--------\nItem Level: 82\n--------\n"
    ambiguous = crafting_tools.craft_odds(ring, plain + "+20 to maximum Life", ["lightning res T2"], methods=["chaos"], detail="full")
    assert "ambiguous" in ambiguous["answer"]
    assert {row[0]["tier"] for row in ambiguous["alternatives"]} == {1, 2}
    copied = plain + '{ Fractured Prefix Modifier "Healthy" (Tier: 2) }\n+20(10-20) to maximum Life'
    result = crafting_tools.craft_odds(ring, copied, ["lightning res T2"], methods=["chaos", "exalt"], detail="full")
    assert result["fractured"][0]["id"] == "LowLife"
    assert result["methods"][0]["method"] == "exalt"
    assert result["methods"][0]["next"] == 0.75
    assert "no removable" in result["methods"][1]["unavailable"]
    assert result["withoutFracture"]["methods"][0]["method"] == "chaos"


def test_prices_impossible_tier_and_missing_target_weight(ring):
    item = {"base": "Sapphire Ring", "item_level": 82, "mods": ["maximum life T2"]}
    result = crafting_tools.craft_odds(ring, item, ["lightning res T2"], methods=["chaos", "greater-chaos"], detail="full")
    assert result["methods"][0]["method"] == "greater-chaos"
    assert "Cheapest" in result["answer"] and "Greater Chaos Orb" in result["answer"]
    assert result["methods"][0]["continue"]["expectedCurrencies"] == {"Greater Chaos Orb": 2.67}

    item["item_level"] = 80
    result = crafting_tools.craft_odds(ring, item, [">=40% lightning resistance"], methods=["chaos"], detail="full")
    assert "level 82" in result["answer"] and result["methods"][0]["unavailable"]

    ring.mods["NewLightning"] = make_mod("of Storms", "+(46-50)% to Lightning Resistance", 80, "lr", "suffix", 46, 50)
    result = crafting_tools.craft_odds(ring, item, ["NewLightning"], methods=["chaos"], detail="full")
    assert "no matched" in result["methods"][0]["unavailable"] and "next" not in result["methods"][0]


def test_one_use_and_side_replacement_methods(ring):
    normal = {"base": "Sapphire Ring", "item_level": 82, "rarity": "normal"}
    results = crafting_tools.craft_odds(ring, normal, ["lightning res T2"], methods=["perfect-transmute", "chaos"], detail="full")
    assert results["methods"][0]["method"] == "perfect-transmute"
    assert results["methods"][0]["next"] == 3 / 8
    assert "requires a rare" in results["methods"][1]["unavailable"]

    rare = {"base": "Sapphire Ring", "item_level": 82, "mods": ["LowLife", "LowLightning"]}
    rows = crafting_tools.craft_odds(ring, rare, [">=40% lightning resistance"], methods=[
        "perfect-annul-exalt+suffix-annulment+suffix-exaltation",
        "perfect-annul-exalt+prefix-annulment+suffix-exaltation",
        "chaos+prefix-erasure",
    ], detail="full")["methods"]
    rows = {row["method"]: row for row in rows}
    suffix = rows["perfect-annul-exalt+suffix-annulment+suffix-exaltation"]
    assert suffix["next"] == pytest.approx(1 / 3, abs=0.001)
    assert suffix["continue"]["mean"] == 3
    assert len(suffix["currencyPerUse"]) == 4
    assert not rows["perfect-annul-exalt+prefix-annulment+suffix-exaltation"]["repeat"]
    assert rows["chaos+prefix-erasure"]["unavailable"]


def test_known_hybrid_is_one_affix_and_unrevealed_is_unknown(ring):
    ring.mods["Hybrid"] = make_mod("Vigorous", "(10-20)% increased Damage\n+(10-19) to maximum Mana",
                                  12, "damage_and_mana", "prefix", 10, 20)
    text = ("Item Class: Rings\nRarity: Rare\nTest Ring\nSapphire Ring\n--------\nItem Level: 82\n--------\n"
            '{ Prefix Modifier "Vigorous" (Tier: 1) }\n16(10-20)% increased Damage\n+13(10-19) to maximum Mana\n')
    item = crafting_tools.CraftItem(ring, text)
    assert [a.id for a in item.state] == ["Hybrid"]
    with pytest.raises(ValueError, match="unrevealed modifier is unknown"):
        crafting_tools.CraftItem(ring, text + "{ Unrevealed Desecrated Modifier }\n")


def test_cli_and_mcp_use_the_same_pool(ring, monkeypatch, capsys):
    import json

    from poe2agent import cli, mcp_server, search_goals

    monkeypatch.setattr(search_goals, "game_data", lambda: ring)
    assert cli.main(["craft", "mods", "Sapphire Ring", "--ilvl", "80",
                     "--query", "lightning resistance", "--method", "perfect-exalt"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed == mcp_server.craft_mods("Sapphire Ring", 80, "lightning resistance", method="perfect-exalt")


@pytest.mark.parametrize(("limit", "add_side"), [(1, ""), (2, "suffix")])
def test_markov_chain_against_independent_enumeration_with_group_and_side_locks(limit, add_side):
    fixed = affix("fixed", 1, 1)
    protected_group = affix("blocked", 1, 1, 50, "suffix")
    competing_prefix = affix("full or wrong side", 1, 2, 50)
    wrong = affix("wrong tier", 1, 4, 1, "suffix")
    right = affix("right tier", 5, 4, 1, "suffix")
    other = affix("other", 3, 8, 1, "suffix")
    pool = crafting.Pool([fixed, protected_group, competing_prefix, wrong, right, other], set(), [fixed])
    state = (fixed, wrong)
    goal = crafting.Goal((frozenset({right}),))
    method = crafting.Method(0, limit, removes=True, remove_side="suffix", add_side=add_side, repeat=True)
    first = tuple(pool.step(state, method))
    expected = crafting_chain.replacement(pool, state, method, goal, frozenset(), first, CALC)
    # All three equally weighted suffix rolls remain possible after either miss.
    # The fractured prefix keeps its group blocked at both limits.
    assert expected["success"] == 1
    assert expected["mean"] == pytest.approx(3)
    assert expected["quantiles"] == {"0.5": 2, "0.9": 6}
    assert sum(chance for row, _, chance in first if right in row) == pytest.approx(1 / 3)

    rng = Random(93)
    times = []
    for _ in range(6000):
        used = 1
        while rng.choice(("wrong", "right", "other")) != "right":
            used += 1
        times.append(used)
    assert sum(times) / len(times) == pytest.approx(expected["mean"], abs=0.12)
    sampled, _, _ = crafting.simulate(pool, state, method, goal, frozenset(), CALC)
    assert sampled["mean"] == pytest.approx(expected["mean"], abs=0.12)
    assert sampled["quantiles"] == expected["quantiles"]


def test_plain_sum_and_granted_skill_and_reversed_range(ring):
    ring.mods["Hybrid"] = make_mod("Hybrid Name", "(10-20)% increased Damage\n+(10-19) to maximum Mana",
                                  12, "hybrid", "prefix", 10, 20)
    ring.mods["OnlyDamage"] = make_mod("Pure Damage", "(20-30)% increased Damage",
                                      12, "damage", "prefix", 20, 30)
    ring.mods["LowDamage"] = make_mod("Small Damage", "(5-10)% increased Damage",
                                     12, "small_damage", "prefix", 5, 10)
    ring.mods["OnlyMana"] = make_mod("Pure Mana", "+(10-19) to maximum Mana",
                                    12, "mana", "prefix", 10, 19)
    ring.mods["Reduced"] = make_mod("Reduced", "(50-46)% reduced Poison Duration",
                                   12, "reduction", "suffix", 46, 50)
    base = ("Item Class: Rings\nRarity: Rare\nTest Ring\nSapphire Ring\n--------\nItem Level: 82\n"
            "--------\nGrants Skill: Level 18 Mana Drain\n--------\n")
    ambiguous = crafting_tools.craft_odds(ring, base + "25% increased Damage\n+15 to maximum Mana",
                                         ["T2 lightning res"], methods=["chaos"])
    assert "ambiguous" in ambiguous["answer"]
    alternatives = {frozenset(row["id"] for row in found) for found in ambiguous["alternatives"]}
    assert {frozenset(("Hybrid", "LowDamage")), frozenset(("OnlyDamage", "OnlyMana"))} <= alternatives
    advanced = base + '{ Suffix Modifier "Reduced" (Tier: 99) }\n49(50-46)% reduced Poison Duration'
    item = crafting_tools.CraftItem(ring, advanced)
    assert [a.id for a in item.state] == ["Reduced"]


def test_tier_grammar_and_missing_price_in_compact_answer(ring):
    import json

    item = {"base": "Sapphire Ring", "item_level": 82, "mods": ["maximum life T2"]}
    for selector in ("lightning resistance tier 2", "T2 lightning res"):
        result = crafting_tools.craft_odds(ring, item, [selector], methods=["chaos", "perfect-chaos"])
        assert result["methods"][0].startswith("chaos: ")
        assert "among comparable methods" in result["answer"]
        assert "Cached prices missing for perfect-chaos" in result["answer"]
        assert len(json.dumps(result)) < 4096
    with pytest.raises(ValueError, match="suffix.*has 2 tiers"):
        crafting_tools.craft_odds(ring, item, ["lightning res T9"])


def test_censored_trials_estimate_uses_per_hit_and_extend_the_horizon():
    junk = affix("junk", 1, 1, 20)
    target = affix("target", 1, 2)
    method = crafting.Method(0, 1, removes=True, repeat=True)
    goal = crafting.Goal((frozenset({target}),))
    config = CALC | {"trials": 100, "horizon": 2, "transition_budget": 1000, "minimum_hits": 50}
    estimate, _, _ = crafting.simulate(crafting.Pool([junk, target], set()), (junk,), method,
                                        goal, frozenset(), config)
    assert estimate["horizon"] > config["horizon"]
    assert estimate["unfinished"] > 0 and estimate["hits"] > 0
    assert estimate["mean"] == pytest.approx(estimate["meanUsesThroughHorizon"] * 100 / estimate["hits"])
    assert estimate["mean"] == pytest.approx(21, rel=0.3)
    assert 0 < estimate["meanEstimateSE"] < 9
    no_hits, _, _ = crafting.simulate(crafting.Pool([junk], set()), (junk,), method,
                                       goal, frozenset(), config)
    assert no_hits["hits"] == 0 and no_hits["mean"] is None
    assert no_hits["meanUsesThroughHorizon"] == no_hits["horizon"]


def test_impossible_headline_names_the_slot_and_group_conflicts(ring):
    item = {"base": "Sapphire Ring", "item_level": 82, "mods": ["maximum life T2"]}
    result = crafting_tools.craft_odds(ring, item, ["HighLightning", "LowLightning"], methods=["chaos"])
    assert result["answer"].startswith("The goal cannot be reached")
    assert "conflicting modifier groups" in result["answer"]
    for i in range(4):
        ring.mods[f"Suffix{i}"] = make_mod(f"Suffix {i}", f"+(10-20) to Test Value {i}", 1, f"test_{i}", "suffix", 10, 20)
    result = crafting_tools.craft_odds(ring, item, [f"Suffix{i}" for i in range(4)], methods=["chaos"])
    assert "more open slots on one side" in result["answer"]


def test_unknown_item_field_is_refused(ring):
    with pytest.raises(ValueError, match="Unknown item field modifiers"):
        crafting_tools.craft_odds(ring, {"base": "Sapphire Ring", "item_level": 82, "modifiers": []}, ["life T1"])


def test_goal_with_mutual_spawn_tags_cannot_be_added():
    fire = affix("fire", 1, 1, tags=frozenset({"no_cold"}), spawn=(("no_fire", 0), ("base", 1)))
    cold = affix("cold", 1, 2, tags=frozenset({"no_fire"}), spawn=(("no_cold", 0), ("base", 1)))
    assert crafting_tools._can_coexist([(fire,), (cold,)], (), 2)
    assert not crafting_tools._can_coexist([(fire,), (cold,)], (), 2, frozenset({"base"}))


def test_no_prices_still_reports_counts_and_ambiguous_names_show_each_family(ring, monkeypatch):
    monkeypatch.setattr(economy, "prices", lambda *a, **kw: {"items": {}, "rates": {"exalted per divine": None}})
    item = {"base": "Sapphire Ring", "item_level": 82, "mods": ["maximum life T2"]}
    result = crafting_tools.craft_odds(ring, item, ["lightning res T2"], methods=["chaos", "greater-chaos"])
    assert "Fewest estimated uses" in result["answer"] and "orbs on average" in result["answer"]
    assert "Cached prices missing" in result["answer"]
    for i in range(3):
        ring.mods[f"Damage{i}"] = make_mod("Plain Damage", "(10-20)% increased Damage", 12+i, "plain", "prefix", 10, 20)
    ring.mods["HybridDamage"] = make_mod("Hybrid Damage", "(10-20)% increased Damage\n+15 to maximum Mana",
                                        12, "hybrid", "prefix", 10, 20)
    ring.mods["AttackDamage"] = make_mod("Attack Damage", "(10-20)% increased Attack Damage", 12, "attack", "prefix", 10, 20)
    assert crafting_tools.craft_odds(ring, item, ["increased damage T1"])["answer"]
    with pytest.raises(ValueError, match=r"Plain Damage.*Hybrid Damage.*Attack Damage") as exc:
        crafting_tools.craft_odds(ring, item, ["% increased T1"])
    assert str(exc.value).count("Plain Damage") == 1
