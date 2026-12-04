"""Crafting smoke examples with the installed RePoE export and optional local CoE data."""

from shutil import copy2
from time import perf_counter

import pytest

from poe2agent import affix_weights, crafting_tools, economy, paths
from poe2agent.gamedata import GameData


DATA = paths.home()
WEIGHTS = affix_weights.cache_path()


pytestmark = pytest.mark.skipif(
    not (paths.repoe_dir() / "mods.json").is_file() or not WEIGHTS.is_file(),
    reason="RePoE or the optional Craft of Exile cache is missing",
)


def _item(base, *mods, rarity="rare"):
    return {"base": base, "rarity": rarity, "item_level": 82, "mods": list(mods)}


def _rows(result):
    return [{key: row[key] for key in ("method", "next", "loseKeepNext", "loseKeepOnNextWhittleGivenMiss",
                                     "continue", "stopOnLoss", "unavailable") if key in row}
            for row in result["methods"]]


@pytest.fixture
def installed_game(scratch_home):
    destination = affix_weights.cache_path()
    assert destination.is_relative_to(scratch_home)
    destination.parent.mkdir(exist_ok=True)
    if not destination.is_file():
        copy2(WEIGHTS, destination)
    prices = scratch_home / "prices"
    prices.mkdir(exist_ok=True)
    for kind in ("Currency", "Ritual"):
        cached = DATA / "prices" / f"Forbidden_Rites_{kind}.json"
        if cached.is_file():
            copy2(cached, prices)
    return GameData()


def test_real_crafting_examples(installed_game):
    game = installed_game
    addition = crafting_tools.craft_mods(game, "Sapphire Ring", 82, "lightning resistance", method="perfect-exalt")
    tiers = [row for family in addition["families"] for row in family]
    assert [row["level"] for row in tiers] == [82, 71, 60]
    assert sum(row["chance"] for row in tiers) < 1
    print("ring pool", [(row["tier"], row["level"], row["weight"], row["chance"]) for row in tiers],
          addition["weightCoverage"])

    start = perf_counter()
    ring = crafting_tools.craft_odds(
        game, _item("Sapphire Ring", "IncreasedLife8", "IncreasedMana12", "ColdResist8", "FireResist8"),
        ["lightning res T2"], methods=["chaos", "greater-chaos", "perfect-chaos"], league="Forbidden Rites", detail="full",
    )
    assert all(row["next"] > 0 for row in ring["methods"])
    rare_target = crafting_tools.craft_odds(
        game, _item("Sapphire Ring", "IncreasedLife8", "IncreasedMana12", "ColdResist8", "FireResist8",
                    "IncreasedAccuracy8", "Strength8"), ["T3 lightning res", "chaos resistance tier 3"],
        methods=["chaos", "greater-chaos", "perfect-chaos"], detail="full",
    )
    assert all(row["continue"]["mean"] and row["continue"]["quantiles"]["0.9"] for row in rare_target["methods"])
    elapsed = perf_counter() - start
    print("chaos ring", round(elapsed, 2), ring["answer"], _rows(ring))

    wand = crafting_tools.craft_odds(
        game, _item("Siphoning Wand", "GlobalSpellGemsLevelWeapon4", "IncreasedCastSpeed2",
                    "IncreasedMana10", "ManaRegeneration2"),
        ["GlobalSpellGemsLevelWeapon4", "increased cast speed T2"], methods=["perfect-chaos", "perfect-exalt"],
        fractured=["GlobalSpellGemsLevelWeapon4"], league="Forbidden Rites", detail="full",
    )
    assert wand["withoutFracture"]["fracturingOrb"]["wantedHitChance"] == 0.25
    print("wand fracture", _rows(wand), "without", _rows(wand["withoutFracture"]))

    start = perf_counter()
    robe = crafting_tools.craft_odds(
        game, _item("Sacramental Robe", "LocalIncreasedEnergyShield11", "LocalIncreasedEnergyShieldPercent8",
                    "IncreasedSpirit8", "Intelligence8", "ChaosResist5", "StunThreshold1"),
        ["lightning resistance T2"],
        methods=["chaos+whittling", "greater-chaos+whittling", "perfect-chaos+whittling"], league="Forbidden Rites", detail="full",
    )
    assert all(row["loseKeepNext"] == 0 for row in robe["methods"])
    elapsed = perf_counter() - start
    assert len({row["stopOnLoss"]["success"] for row in robe["methods"]}) == 1
    assert all("continue" not in row for row in robe["methods"])
    print("robe whittle", round(elapsed, 2), robe["answer"], robe.get("cheapestWhittleStoppingOnLoss"), _rows(robe))

    magic = crafting_tools.craft_odds(
        game, _item("Sapphire Ring", "IncreasedLife8", rarity="magic"), [">=40% lightning resistance"],
        methods=["perfect-augment", "perfect-regal"], league="Forbidden Rites", detail="full",
    )
    values = {row["method"]: row["next"] for row in magic["methods"]}
    assert values["perfect-augment"] > values["perfect-regal"] > 0
    print("magic ring", _rows(magic))


def test_review_headlines(installed_game, monkeypatch):
    values = {"Chaos Orb": 0.1461, "Greater Chaos Orb": 0.3519, "Perfect Chaos Orb": 5.79, "Omen of Whittling": 12.4}
    monkeypatch.setattr(economy, "prices", lambda *a, **kw: {
        "items": {currency: {"divine": price} for currency, price in values.items()},
        "rates": {"exalted per divine": None},
    })
    game = installed_game
    methods = ["chaos", "greater-chaos", "perfect-chaos"]
    wand = _item("Siphoning Wand", "FireDamagePrefixOnWeapon5_", "IncreasedMana8", "IncreasedCastSpeed2",
                 "IgniteChanceIncrease2", "Intelligence5")
    cast = crafting_tools.craft_odds(game, wand, ["WeaponCasterDamagePrefix T3", "increased cast speed T3"],
                                     methods=methods, detail="full")
    assert cast["answer"].startswith("Cheapest: Greater Chaos Orb")
    assert all(row["continue"]["mean"] for row in cast["methods"])
    assert cast["methods"][0]["continue"]["mean"] == pytest.approx(236, rel=0.25)
    assert "e+" not in cast["answer"]

    extras = [f"damage as extra {element} damage T2" for element in ("fire", "cold", "lightning")]
    triple = crafting_tools.craft_odds(game, wand, extras, methods=methods, detail="full")
    assert "orbs on average" in triple["answer"]
    assert all(row["continue"]["mean"] and row["continue"]["meanEstimateSE"] for row in triple["methods"])

    attuned = _item("Attuned Wand", "GlobalLightningSpellGemsLevelWeapon2", "LifeGainedFromEnemyDeath2",
                    "LightRadiusAndManaRegeneration1", "SpellDamageGainedAsFire3", "SpellDamageGainedAsCold4")
    attuned["item_level"] = 60
    result = crafting_tools.craft_odds(game, attuned, ["SpellDamageOnWeapon5", "reduced attribute requirements T2"],
                                     methods=methods, detail="full")
    assert "orbs on average" in result["answer"]
    assert all(row.get("unavailable") or row["continue"]["mean"] for row in result["methods"])

    good = ["IncreasedLife8", "IncreasedMana12", "AddedFireDamage9", "ColdResist8", "FireResist8"]
    ring = _item("Sapphire Ring", *good, "Strength2")
    for want, keep in [(["lightning res T2", "cold res T1", "fire res T1"], None), (["lightning res T2"], good)]:
        result = crafting_tools.craft_odds(game, ring, want, keep=keep, detail="full")
        assert "when stopping on loss" in result["answer"]
        assert "Greater Chaos Orb + Omen of Whittling" in result["answer"]
        assert "Divine per success" in result["answer"] and "all 5 kept modifiers" in result["answer"]
        plain = next(row for row in result["methods"] if row["method"] == "chaos")
        assert plain["stopOnLoss"]["success"] == pytest.approx(0.00523, rel=0.02)
        best = min(row["stopOnLoss"]["divinePerSuccess"] for row in result["methods"]
                   if "divinePerSuccess" in row.get("stopOnLoss", {}))
        assert result["methods"][0]["stopOnLoss"]["divinePerSuccess"] == best
