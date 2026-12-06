"""craft_plan on a small made-up ring: rarity order, special sources, and blockers scored by the odds."""
import pytest

from poe2agent import affix_weights, craft_plan
from poe2agent.gamedata import GameData


def make_mod(name, text, level, group, side, domain="item", tags=(), lo=1, hi=2, spawn="ring"):
    # Craft of Exile weights are matched by group and value range.
    return {"name": name, "text": text, "generation_type": side, "required_level": level, "domain": domain,
            "groups": [group], "stats": [{"id": group, "min": lo, "max": hi}], "implicit_tags": list(tags),
            "spawn_weights": [{"tag": spawn, "weight": 1}, {"tag": "default", "weight": 0}]}


ESSENCES = ('["Metadata/E1"] = { name = "Greater Essence of Sparks", type = 1, mods = { ["Ring"] = "LowLightning", }, },\n'
            '["Metadata/E2"] = { name = "Perfect Essence of Guarding", type = 1, mods = { ["Ring"] = "Guard", }, },\n')
RUNES = ('return {\n\t["Archer Rune"] = {\n\t\t["ring"] = {\n\t\t\t\ttype = "Rune",\n'
         '\t\t\t\t"+1 to Level of all Projectile Skills",\n\t\t},\n\t},\n'
         '\t["Test Hunt"] = {\n\t\t["ring"] = {\n\t\t\t\ttype = "Rune",\n'
         '\t\t\t\t"Can roll Marksman modifiers",\n\t\t},\n\t},\n}\n')


@pytest.fixture
def ring(monkeypatch, tmp_path):
    game = GameData()
    game.bases = {"ring": {"name": "Sapphire Ring", "domain": "item", "item_class": "Ring", "tags": ["ring"]}}
    game.mods = {
        "HighLightning": make_mod("of Lightning", "+(41-45)% to Lightning Resistance", 82, "lr", "suffix", lo=41, hi=45),
        "LowLightning": make_mod("of Sparks", "+(36-40)% to Lightning Resistance", 71, "lr", "suffix", lo=36, hi=40),
        "HighLife": make_mod("Hearty", "+(20-30) to maximum Life", 60, "life", "prefix", lo=20, hi=30),
        "LowLife": make_mod("Healthy", "+(10-20) to maximum Life", 20, "life", "prefix", lo=10, hi=20),
        "Dex": make_mod("of the Fox", "+(1-5) to Dexterity", 5, "dex", "suffix", lo=1, hi=5),
        "Mana": make_mod("Blue", "+(5-9) to maximum Mana", 10, "mana", "prefix", lo=5, hi=9),
        "Armour": make_mod("Plated", "+(5-9) to Armour", 10, "armour", "prefix", lo=5, hi=9),
        "Guard": make_mod("of Guarding", "+(5-8)% to all Elemental Resistances", 50, "guard", "suffix"),
        "Spell": make_mod("Kurgal's", "+1 to Level of all Spell Skills", 65, "spell", "suffix", "desecrated",
                          ("kurgal_mod",)),
        "Abyss": make_mod("Ulaman's", "(15-25)% increased Attack Damage while on Low Life", 65, "abyss", "prefix",
                          "desecrated", ("ulaman_mod",)),
        "AlloySpellMana": make_mod("Verisium", "+(20-30) to maximum Mana\n+1 to Level of all Spell Skills", 65, "alloy",
                                  "prefix", spawn="default"),
        "MarkLow": make_mod("of Marking", "+1 to Level of all Mark Skills", 45, "mark", "suffix", spawn="marksman"),
        "MarkHigh": make_mod("of the Hunt", "+2 to Level of all Mark Skills", 65, "mark", "suffix", lo=2, hi=3,
                             spawn="marksman"),
    }
    meta = [{"id_modifier": "1", "affix": "suffix", "modgroups": ["lr"]},
            {"id_modifier": "2", "affix": "prefix", "modgroups": ["life"]},
            {"id_modifier": "3", "affix": "suffix", "modgroups": ["dex"]},
            {"id_modifier": "4", "affix": "prefix", "modgroups": ["mana"]},
            {"id_modifier": "5", "affix": "prefix", "modgroups": ["armour"]}]
    data = {"bases": {"seq": [{"name_base": "Ring", "id_base": 1}]}, "modifiers": {"seq": meta}, "tiers": {}}
    for mod_id, rows in (("1", [(82, 1, 41, 45), (71, 2, 36, 40)]), ("2", [(60, 5, 20, 30), (20, 10, 10, 20)]),
                         ("3", [(5, 20, 1, 5)]), ("4", [(10, 30, 5, 9)]), ("5", [(10, 30, 5, 9)])):
        data["tiers"][mod_id] = {"1": [{"ilvl": level, "weighting": w, "nvalues": [[lo, hi]]}
                                       for level, w, lo, hi in rows]}
    weights = affix_weights.AffixWeights(data, {"fetched": "2026-11-26"})
    monkeypatch.setattr(affix_weights, "load", lambda: weights)
    pob = tmp_path / "pob"
    (pob / "src" / "Data").mkdir(parents=True)
    (pob / "src" / "Data" / "Essence.lua").write_text(ESSENCES, encoding="utf-8")
    (pob / "src" / "Data" / "ModRunes.lua").write_text(RUNES, encoding="utf-8")
    craft_plan.essence_table.cache_clear()
    craft_plan.rune_table.cache_clear()
    return game, pob


def test_special_sources_lead_and_natural_rolls_go_hardest_first(ring):
    game, pob = ring
    result = craft_plan.craft_plan(game, pob, "Sapphire Ring", [
        "maximum life T1", "lightning res T1", "spell skills", "projectile skills", "chaos resistance"], detail="full")
    kinds = {row["want"]: row["kind"] for row in result["wants"]}
    assert kinds == {"maximum life T1": "natural", "lightning res T1": "natural", "spell skills": "desecration only",
                     "projectile skills": "rune only", "chaos resistance": "not on this base"}
    order = [line.split(" (")[0].split(" -")[0] for line in result["hardestFirst"]]
    # Lightning T1 has weight 1 of 23 suffix weight; life T1 has 5 of 75 prefix weight.
    assert order[-2:] == ["lightning res T1", "maximum life T1"]
    assert "1 in 23 rolls" in result["hardestFirst"][-2]
    assert "Omen of the Blackblooded" in " ".join(result["hardestFirst"])
    assert "Archer Rune" in " ".join(result["order"])
    assert any("only desecration gives it" in step for step in result["order"])
    assert result["blockers"].startswith("Give the item as it is now")
    levels = {row["want"]: row.get("minItemLevel") for row in result["wants"]}
    assert levels["maximum life T1"] == 60 and levels["spell skills"] == 65 and levels["lightning res T1"] == 82
    assert result["minItemLevel"] == 82 and "Minimum item level 82 (set by lightning res T1)" in result["answer"]
    assert "[item level 60+]" in result["hardestFirst"][-1]
    # A reveal shows two ordinary suffixes of level 40 and up: lightning T1 is 1 of 3 weight there.
    offer = next(row for row in result["wants"] if row["want"] == "lightning res T1")["desecrationOffer"]
    assert offer["perBone"] == pytest.approx(5 / 9, abs=1e-3) and offer["omen"] == "Omen of Dextral Necromancy"
    assert any("desecration offers it about 1 in 1.8" in line for line in result["hardestFirst"])


def test_a_rune_that_opens_a_pool_is_named_with_the_level_its_tier_needs(ring):
    game, pob = ring
    result = craft_plan.craft_plan(game, pob, "Sapphire Ring", ["mark level T1", "maximum T1"], detail="full")
    rows = {row["want"]: row for row in result["wants"]}
    mark = rows["mark level T1"]
    assert mark["kind"] == "rune unlock" and mark["minItemLevel"] == 65
    assert [(u["rune"], u["pool"]) for u in mark["runeUnlocks"]] == [("Test Hunt", "marksman")]
    assert any("socket Test Hunt first" in line and "no Craft of Exile weight" in line for line in result["hardestFirst"])
    assert any(step.startswith("mark level T1: socket Test Hunt before rolling") for step in result["order"])
    # An ambiguous name is reported, not matched to a stray essence or desecration.
    assert rows["maximum T1"]["kind"] == "unclear" and not rows["maximum T1"]["essences"]
    socketed = craft_plan.craft_plan(game, pob, {"base": "Sapphire Ring", "runes": ["Test Hunt"], "mods": ["Dex"]},
                                     ["mark level T2"])
    assert socketed["hardestFirst"][0].startswith("mark level T2 (suffix) [item level 45+]")
    assert socketed["blockers"].startswith("Craft of Exile has no weight for mark level T2")
    with pytest.raises(ValueError, match="Archer Rune opens no modifier pool"):
        craft_plan.craft_plan(game, pob, {"base": "Sapphire Ring", "runes": ["Archer Rune"]}, ["mark level"])


def test_wants_that_cannot_share_an_item_are_named_first(ring):
    game, pob = ring
    result = craft_plan.craft_plan(game, pob, "Sapphire Ring", [
        "maximum life T1", "mana maximum", "armour", "attack damage while on low life", "lightning res T1"])
    assert result["order"][0].startswith("Cannot fit: 4 prefixes wanted")
    assert "Cannot fit: 4 prefixes wanted" in result["answer"]
    grouped = craft_plan.craft_plan(game, pob, "Sapphire Ring", ["maximum life T1", "Healthy"])
    assert any("share a modifier group" in step for step in grouped["order"])


def test_an_alloy_modifier_is_named_as_its_only_source(ring):
    game, pob = ring
    result = craft_plan.craft_plan(game, pob, "Sapphire Ring", ["spell level and mana", "maximum life T1"],
                                   detail="full")
    alloy = next(row for row in result["wants"] if row["want"] == "spell level and mana")
    assert alloy["kind"] == "alloy only" and alloy["minItemLevel"] == 65 and alloy["side"] == "prefix"
    assert any("only a Verisium alloy gives it" in step and "Sinistral" in step for step in result["order"])


def test_player_shorthand_matches_the_modifier_text():
    from poe2agent.crafting_tools import _words
    assert _words("mana regen") == "mana regeneration"
    assert _words("cold res") == "cold resistance"


def test_a_tier_above_the_item_level_reports_the_level_it_needs(ring):
    game, pob = ring
    result = craft_plan.craft_plan(game, pob, "Sapphire Ring", ["lightning res T1", "lightning res T2"], item_level=75)
    assert result["minItemLevel"] == 82
    assert any("needs item level 82" in line for line in result["hardestFirst"])
    assert result["answer"].startswith("lightning res T1: higher item level.")
    assert any("[item level 71+]" in line for line in result["hardestFirst"])


def test_an_essence_that_reaches_the_tier_is_named(ring):
    game, pob = ring
    result = craft_plan.craft_plan(game, pob, "Sapphire Ring", ["lightning res T2", "lightning res T1"], detail="full")
    t2, t1 = result["wants"]
    assert [(e["essence"], e["tier"], e["enough"]) for e in t2["essences"]] == [("Greater Essence of Sparks", 2, True)]
    assert [e["enough"] for e in t1["essences"]] == [False]
    assert any("Greater Essence of Sparks gives it for certain" in step and "magic item" in step for step in result["order"])


def test_a_prefix_blocker_helps_suffix_erasure_and_is_scored_against_the_item_as_it_is(ring):
    game, pob = ring
    item = {"base": "Sapphire Ring", "item_level": 82, "mods": ["HighLife", "LowLife", "Dex"]}
    with pytest.raises(ValueError):
        craft_plan.craft_plan(game, pob, item, ["maximum life T1"])  # Two life tiers share a group.
    # Erasure removes only suffixes. Without a blocker a roll can land in the open prefix, and then
    # there is no suffix left to erase; the desecrated prefix closes that slot.
    item["mods"] = ["HighLife", "Mana", "Dex"]
    result = craft_plan.craft_plan(game, pob, item, ["maximum life T1", "lightning res T1"],
                                   methods=["chaos+suffix-erasure"], detail="full")
    plan, = result["blockerOdds"]
    labels = [row["blocker"] for row in plan["options"]]
    assert any("Omen of Sinistral Necromancy and Omen of the Sovereign" in label for label in labels)
    abyss = next(row for row in plan["options"] if "Attack Damage while on Low Life" in row["blocker"])
    assert abyss["usesPerSuccess"] < plan["baseline"]["usesPerSuccess"]
    assert "Best blocker" in result["blockers"][0]["answer"]
    assert abyss["success"] == pytest.approx(1) and plan["baseline"]["success"] < 0.1
    # A Perfect essence on the suffix side would be erased by the same omen, so it never helps here.
    guard = [row for row in plan["options"] if "Perfect Essence of Guarding" in row["blocker"]]
    assert all(row["usesPerSuccess"] is None or row["usesPerSuccess"] > abyss["usesPerSuccess"] for row in guard)


def test_reasons_when_the_currency_cannot_finish(ring):
    game, pob = ring
    short = craft_plan.craft_plan(game, pob, {"base": "Sapphire Ring", "mods": ["Dex"]},
                                  ["maximum life T1", "lightning res T1"], methods=["chaos"])
    assert any("Chaos keeps the count" in reason for reason in short["blockers"][0]["why"])
    lowest = craft_plan.craft_plan(game, pob, {"base": "Sapphire Ring", "mods": ["LowLife", "LowLightning"]},
                                   ["maximum life T2", "lightning res T1"], methods=["chaos+whittling"])
    assert any("Whittling removes the lowest-level modifier first" in reason and "maximum Life (level 20)" in reason
               for reason in lowest["blockers"][0]["why"])


def test_cli_and_mcp_give_the_same_plan(ring, monkeypatch, capsys):
    import json

    from poe2agent import cli, mcp_server, paths, search_goals

    game, pob = ring
    monkeypatch.setattr(search_goals, "game_data", lambda: game)
    monkeypatch.setattr(paths, "pob_dir", lambda: pob)
    assert cli.main(["craft", "plan", "Sapphire Ring", "lightning res T1", "spell skills"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed == mcp_server.craft_plan("Sapphire Ring", ["lightning res T1", "spell skills"])
