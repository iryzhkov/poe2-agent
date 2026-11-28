"""The shared stash rule source: RePoE tiers, the owner's rules, the league stage setting and the bulk
constants that moved into data/stash_rules.yaml."""

import json
from decimal import Decimal

import pytest

from poe2agent import settings, stash_rules
from stash_data import GOLDEN, snapshot


def test_bulk_searches_compile_exactly_as_before_the_move(stash_data, stash_repoe, monkeypatch):
    # Jackpot searches read the game data through POE2AGENT_REPOE, like the companion.
    monkeypatch.setenv("POE2AGENT_REPOE", str(stash_repoe))
    assert snapshot(stash_data) == json.loads(GOLDEN.read_text(encoding="utf-8"))


def test_rules_file_is_valid_and_names_every_open_question():
    data = stash_rules.rules_data()
    assert stash_rules.validate(data) == []
    assert set(stash_rules.unverified()) == {"breach-provenance", "breach-identified-drops", "breach-genesis-pool",
                                             "corrupted-tablet-mods", "t15-tablets"}
    broken = {**data, "stages": {"early": data["stages"]["early"]}, "desirable": {"Rings": ["no-such-family"]}}
    problems = stash_rules.validate(broken)
    assert any("stages must be exactly" in p for p in problems)
    assert any("no-such-family" in p for p in problems)


RING_T1 = {
    "flat-life": ("Virile", 54), "flat-mana": ("Zaffre", 75), "fire-resistance": ("of Tzteosh", 82),
    "cold-resistance": ("of Haast", 82), "lightning-resistance": ("of Ephij", 82),
    "chaos-resistance": ("of Bameth", 81), "all-resistances": ("of the Rainbow", 68),
    "intelligence": ("of the Virtuoso", 74), "strength": ("of the Titan", 74), "dexterity": ("of the Phantom", 74),
    "all-attributes": ("of the Comet", 33), "cast-speed": ("of Legerdemain", 60),
    "mana-regeneration": ("of Nirvana", 79), "accuracy": ("Ranger's", 67),
}
AMULET_T1 = {
    "flat-life": ("Athlete's", 60), "percent-life": ("Confident", 75), "flat-mana": ("Ultramarine", 82),
    "percent-mana": ("Mnemonic", 75), "flat-es": ("Incandescent", 80), "global-es-percent": ("Unassailable", 75),
    "spirit": ("Countess'", 54), "spell-damage": ("Incanter's", 75), "all-resistances": ("of the Span", 80),
    "all-attributes": ("of the Infinite", 82), "cast-speed": ("of Prestidigitation", 66),
    "spell-levels": ("of the Sorcerer", 75), "crit-chance": ("of Unmaking", 72), "crit-bonus": ("of Destruction", 74),
    "minion-levels": ("of the Overseer", 75), "melee-levels": ("of Battle", 75),
    "projectile-levels": ("of the Sharpshooter", 75),
}


@pytest.mark.parametrize("item_class, table", [("Rings", RING_T1), ("Amulets", AMULET_T1)])
def test_top_tiers_match_the_repoe_table(stash_data, item_class, table):
    tiers = stash_rules.top_tiers(stash_data, item_class, list(table), "late")
    found = {tier.family: (tier.name, tier.required_level) for tier in tiers}
    assert found == table
    assert all(tier.rank == 1 and not tier.genesis for tier in tiers)


def test_affix_names_are_scoped_by_class(stash_data):
    # "of the Sorcerer" is +3 on amulets but +(5-6) on staves and +3 (tier 2) on wands.
    amulet, = stash_rules.top_tiers(stash_data, "Amulets", ["spell-levels"], "late")
    staff, = stash_rules.top_tiers(stash_data, "Staves", ["spell-levels"], "late")
    wand = stash_rules.top_tiers(stash_data, "Wands", ["spell-levels"], "early")
    assert (amulet.name, amulet.text) == ("of the Sorcerer", "+3 to Level of all Spell Skills")
    assert (staff.name, staff.text) == ("of the Sorcerer", "+(5-6) to Level of all Spell Skills")
    assert [(t.name, t.rank, t.low) for t in wand] == [("of the Wizard", 1, 4), ("of the Sorcerer", 2, 3)]


def test_spell_level_thresholds_by_stage(stash_data):
    def table(item_class, stage):
        return {line.label: line.minimum for line in stash_rules.spell_level_lines(stash_data, item_class, stage)}

    late_wand, late_staff = table("Wands", "late"), table("Staves", "late")
    assert late_wand["to Level of all Spell Skills"] == 4
    assert late_wand["to Level of all Lightning Spell Skills"] == 5
    # Staff all-spell T1 rolls 5-6; late league keeps only the maximum roll.
    assert late_staff["to Level of all Spell Skills"] == 6
    assert late_staff["to Level of all Lightning Spell Skills"] == 7
    assert set(late_wand) == {f"to Level of all {e}Spell Skills" for e in ("", "Lightning ", "Fire ", "Cold ", "Chaos ",
                                                                         "Physical ")}
    early_wand, early_staff = table("Wands", "early"), table("Staves", "early")
    assert (early_wand["to Level of all Spell Skills"], early_wand["to Level of all Cold Spell Skills"]) == (3, 4)
    assert (early_staff["to Level of all Spell Skills"], early_staff["to Level of all Fire Spell Skills"]) == (4, 5)
    lightning = stash_rules.spell_level_lines(stash_data, "Wands", "late", "lightning")
    assert [line.names for line in lightning] == [("of the Wizard",), ("of Thunder",)]


def test_valuable_rules(stash_data):
    rules = {rule.id: rule for rule in stash_rules.valuable_rules(stash_data, "late")}
    amulet = rules["amulet-spell-levels"]
    line, = amulet.groups[0].lines
    assert (line.minimum, line.names, amulet.scope.rarity) == (Decimal(3), ("of the Sorcerer",), ("Magic", "Rare"))
    rings = rules["breach-bases-rings"]
    assert rings.scope.bases[:3] == ("Refined Breach Ring", "Breach Ring", "Mnemonic Ring")
    assert rings.unverified == ("breach-provenance",)
    verified = {base["name"] for base in stash_rules.special_bases() if base.get("verified")}
    assert verified == {"Breach Ring", "Refined Breach Ring", "Mnemonic Ring"}
    jackpot = rules["tablet-jackpots-breach"]
    assert jackpot.scope.bases == ("Breach Tablet",) and len(jackpot.groups) == 3
    assert {rule.intent for rule in rules.values()} == {"check"}


def test_genesis_pool_only_for_breach_bases(stash_data):
    ordinary = stash_rules.top_tiers(stash_data, "Rings", ["spell-damage"], "late")
    breach, = stash_rules.top_tiers(stash_data, "Rings", ["spell-damage"], "late", breach=True)
    assert ordinary == []
    assert (breach.name, breach.required_level, breach.genesis, breach.low) == ("Runic", 82, True, 35)
    belt = stash_rules.top_tiers(stash_data, "Belts", ["minion-levels"], "early", breach=True)
    assert [(t.name, t.low) for t in belt] == [("of the Despot", 2), ("of the Taskmaster", 1)]
    rules = stash_rules.intent_rules(stash_data, "Rings", "craft", "late", variant_name="breach ring")
    assert all("breach-genesis-pool" in rule.unverified for rule in rules)
    assert all(rule.scope.bases == ("Breach Ring",) for rule in rules)
    stalking = stash_rules.intent_rules(stash_data, "Belts", "craft", "late", variant_name="Stalking Belt")
    assert "breach-provenance" in stalking[0].unverified


def test_intent_rules_cover_every_class(stash_data):
    build = stash_rules.archetype("caster-lightning-ci")
    for stage in stash_rules.STAGES:
        for item_class in (*stash_rules.CLASSES, "Waystones"):
            for intent in stash_rules.INTENTS:
                variant = {"Tablet": "Breach", "Jewels": "Sapphire"}.get(item_class)
                try:
                    rules = stash_rules.intent_rules(stash_data, item_class, intent, stage, build=build,
                                                     variant_name=variant)
                except ValueError as exc:
                    assert item_class == "Waystones" and intent in ("craft", "trash"), exc
                    continue
                for rule in rules:
                    assert rule.intent == intent and rule.stage == stage
                    assert rule.bulk or rule.groups or rule.exclude or rule.scope.bases or rule.scope.min_item_level
                    for group in rule.groups:
                        assert group, (rule.id, group.label)


def test_craft_rules(stash_data):
    early = {r.id: r for r in stash_rules.intent_rules(stash_data, "Rings", "craft", "early")}
    late = {r.id: r for r in stash_rules.intent_rules(stash_data, "Rings", "craft", "late")}
    assert early["craft-rings-base"].scope.min_item_level == 68  # the top all-resistances tier
    assert late["craft-rings-base"].scope.min_item_level == 82
    prefixes, suffixes = late["craft-rings-pair"].groups
    assert {"prefix"} <= {g for line in prefixes.lines for g in line.generations}
    assert all("suffix" in line.generations for line in suffixes.lines)
    top = {line.label: line for line in late["craft-rings-top"].groups[0].lines}
    assert top["to Fire Resistance"].minimum == 41 and top["to Fire Resistance"].ranks == (1,)
    assert early["craft-rings-top"].groups[0].lines[1].ranks == (1, 2)
    wands = stash_rules.intent_rules(stash_data, "Wands", "craft", "late", element="lightning")
    base = next(rule for rule in wands if rule.id == "craft-wands-base")
    assert "Withered Wand" in base.scope.exclude_bases and "Galvanic Wand" not in base.scope.exclude_bases
    tablet = stash_rules.intent_rules(stash_data, "Tablet", "craft", "late", variant_name="Breach")
    assert tablet[0].scope.bases == ("Breach Tablet",) and "corrupted-tablet-mods" in tablet[0].unverified
    # One-tier tablet mods keep the upper half of the range late in the league.
    hiveblood = next(line for line in tablet[0].groups[0].lines if "Hiveblood" in line.label)
    low, high = hiveblood.tiers[0].ranges[0]
    assert low < hiveblood.minimum <= high


def test_trash_and_keep_rules(stash_data):
    trash, = stash_rules.intent_rules(stash_data, "Staves", "trash", "late")
    assert {line.minimum for line in trash.exclude.lines} == {6, 7}
    rings, = stash_rules.intent_rules(stash_data, "Rings", "trash", "late")
    assert "Breach Ring" in rings.scope.exclude_bases and rings.scope.skip_uniques
    with pytest.raises(ValueError, match="build template"):
        stash_rules.intent_rules(stash_data, "Rings", "keep", "late")
    keep, = stash_rules.intent_rules(stash_data, "Amulets", "keep", "late",
                                     build=stash_rules.archetype("caster-lightning-ci"))
    families = {line.family for group in keep.groups for line in group.lines}
    assert "spell-levels" in families and "flat-life" not in families and "chaos-resistance" not in families
    waystones, = stash_rules.intent_rules(stash_data, "Waystones", "keep", "late")
    assert waystones.bulk == "run-waystones"


def test_league_stage_setting(tmp_path):
    path = tmp_path / "config.toml"
    assert settings.load(path, environ={}).get("stash.league_stage") == "early"
    path.write_text("schema = 1\n\n[stash]\n# a comment that stays\nleague_stage = \"early\"\n", encoding="utf-8")
    updated = settings.set_value("stash.league_stage", "late", path)
    assert updated.get("stash.league_stage") == "late"
    assert "# a comment that stays" in path.read_text(encoding="utf-8")
    assert path.read_text(encoding="utf-8").count("league_stage") == 1
    with pytest.raises(settings.SettingsError, match='one of "early", "late"'):
        settings.set_value("stash.league_stage", "mid", path)
    assert settings.load(path, environ={}).get("stash.league_stage") == "late"
    settings.set_value("stash.archetype", "caster-lightning-ci", path)
    with pytest.raises(settings.SettingsError, match="stash.archetype"):
        settings.set_value("stash.archetype", "no-such-build", path)
    fresh = tmp_path / "new" / "config.toml"
    assert settings.set_value("stash.league_stage", "late", fresh).get("stash.league_stage") == "late"
    assert settings.validate(fresh) == []
    with pytest.raises(ValueError, match="League stage"):
        stash_rules.stage_name("mid")
