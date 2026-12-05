"""Chains of skills, read from game texts."""

import pytest

from poe2agent import combos, paths, starter
from poe2agent.combos import Skill

needs_engine = pytest.mark.skipif(not (paths.pob_dir() / "src" / "HeadlessWrapper.lua").exists(), reason="Path of Building is not installed")

ORB = Skill("Orb of Storms", "Create an Orb. The Orb leaves behind a Lightning Infusion Remnant when it expires.")
ARC = Skill("Arc", "Lightning Chains. Consumes a Lightning Infusion if possible to deal more damage and Chain further.",
            ("200% more damage when Lightning Infused", "50% increased Magnitude of Shock inflicted"))
STRIKE = Skill("Siphoning Strike", "Dash to a target. If the target is Shocked, Consume their Shock to release a shockwave and grant you a Power Charge.",
               types=frozenset({"SkillConsumesShock", "Melee", "Attack"}), weapons=frozenset({"Staff"}))
THUNDER = Skill("Falling Thunder", "Slam. Consumes your Power Charges to fire Lightning Projectiles.", weapons=frozenset({"Staff"}))
SNAP = Skill("Snap", "Consume the elemental energy from a Frozen, Shocked or Ignited enemy, creating a blast that leaves behind an Infusion Remnant.")
SPARK = Skill("Spark", "Launch Projectiles. Consumes a Cold Infusion if possible to fire many sparks in a circle.")
DRAIN = Skill("Essence Drain", "Fire a projectile.", types=frozenset({"Chaos", "DamageOverTime"}))
CONTAGION = Skill("Contagion", "If the enemy dies while affected by Contagion, it spreads itself, Curses, and other Chaos damage over time Debuffs.",
                  types=frozenset({"Chaos", "DamageOverTime"}))
RAISE = Skill("Ice Shot", "Fire an arrow.", ("100% more Freeze Buildup",), weapons=frozenset({"Bow"}))
KNOWN = (ORB, ARC, STRIKE, THUNDER, SNAP, SPARK, DRAIN, CONTAGION, RAISE)


@pytest.fixture
def known(monkeypatch):
    monkeypatch.setattr(combos, "skills", lambda pob_dir: KNOWN)


def pairs():
    return {(row["first"].name, row["then"].name): row for row in combos.links(KNOWN)}


def test_links_go_from_what_is_left_to_what_uses_it():
    found = pairs()
    assert found["Orb of Storms", "Arc"]["state"] == "Lightning Infusion"
    assert found["Arc", "Siphoning Strike"]["state"] == "Shocked enemy"
    assert found["Siphoning Strike", "Falling Thunder"]["state"] == "Power Charge"
    assert ("Siphoning Strike", "Snap") not in found  # It uses Shock and does not cause it.
    assert ("Ice Shot", "Siphoning Strike") not in found and ("Ice Shot", "Snap") in found
    spread = found["Essence Drain", "Contagion"]
    assert spread["payoff"] is DRAIN and combos.partner(spread) is CONTAGION


def test_the_bonus_is_read_from_the_text():
    assert ARC.bonus() == 3
    assert STRIKE.bonus() == 1
    assert ARC.bonus("Lightning Infusion") == ARC.bonus("Infusion of the ailment") == 3 and ARC.bonus("Power Charge") == 1
    cascade = Skill("Cascade", "", ("Consumes Freeze on Non-Unique enemies to deal 250% more Damage",
                                    "Consumes Freeze on Unique enemies to deal 425% more Damage"))
    assert cascade.bonus() == cascade.bonus("Frozen enemy") == 3.5 and cascade.bonus("Ice Crystal") == 1


def test_chains_use_each_state_once_and_keep_the_element(known):
    result = combos.find(paths.pob_dir(), "siphoning strike")
    assert {"skills": ["Arc", "Siphoning Strike", "Falling Thunder"], "through": ["Shocked enemy", "Power Charge"]} in result["chains"]
    chains = combos.find(paths.pob_dir(), "Snap")["chains"]
    # Shock leaves a Lightning Infusion, so it feeds Arc again but not Spark. Freeze feeds Spark.
    assert any(set(row["skills"][:2]) == {"Ice Shot", "Snap"} and "Spark" in row["skills"][2] for row in chains)
    assert not any(row["skills"][:2] == ["Arc", "Snap"] and "Spark" in row["skills"][2] for row in chains)


def test_the_list_can_be_narrowed(known):
    everything = combos.find(paths.pob_dir())
    assert "Power Charge" in [row["state"] for row in everything["states"]]
    shocked, = combos.find(paths.pob_dir(), state="shocked")["states"]
    assert shocked["first"] == ["Arc"] and set(shocked["then"]) == {"Siphoning Strike", "Snap"}
    assert not combos.find(paths.pob_dir(), "Arc", weapon="Bow")["after"][0]["skills"].count("Siphoning Strike")
    with pytest.raises(ValueError, match="No skill needs the weapon"):
        combos.find(paths.pob_dir(), weapon="Spoon")
    with pytest.raises(ValueError, match="No skill named"):
        combos.find(paths.pob_dir(), "Nothing")
    with pytest.raises(ValueError, match="2 to 4"):
        combos.find(paths.pob_dir(), "Arc", length=9)


@needs_engine
def test_known_combos_are_found_in_the_game_data():
    pob = paths.pob_dir()
    found = {(row["first"].name, row["then"].name) for row in combos.links(combos.skills(pob))}
    assert found >= {("Essence Drain", "Contagion"), ("Orb of Storms", "Arc"), ("Frost Bomb", "Spark"), ("Living Bomb", "Comet"),
                     ("Ice Nova", "Navira's Fracturing"), ("Navira's Fracturing", "Snap"), ("Gas Grenade", "Explosive Grenade"),
                     ("Whirling Slash", "Twister"), ("Parry", "Fangs of Frost"), ("Despair", "Hexblast"), ("Solar Orb", "Flameblast"),
                     ("Lightning Arrow", "Lightning Rod"), ("Siphoning Strike", "Falling Thunder"), ("Wind Blast", "Vaulting Impact")}
    assert ("Freezing Mark", "Glacial Cascade") not in found
    users = {one.name for one in combos.skills(pob) if "Corpse" in combos.needs(one)}
    assert users >= {"Detonate Dead", "Profane Ritual", "Raise Zombie"} and "Contagion" not in users
    loop = combos.find(pob, "Navira's Fracturing", ascendancy="disciple of varashta")["chains"][0]
    assert set(loop["skills"]) == {"Ice Nova", "Navira's Fracturing", "Snap"} and loop["startsOverThrough"]
    assert "Navira" not in str(combos.find(pob, "Snap", ascendancy="Lich"))


@needs_engine
@pytest.mark.skipif(not (paths.repoe_dir() / "mods.json").exists(), reason="Game data is not installed")
def test_a_combo_counts_the_time_of_every_skill():
    from poe2agent.gamedata import GameData
    game = GameData(paths.repoe_dir())
    arguments = {"ascendancy": "Stormweaver", "skill": "Arc", "levels": [68], "seconds": 3, "save": False}
    plain = starter.check(paths.pob_dir(), game, **arguments)["stages"][0]
    result = starter.check(paths.pob_dir(), game, combo=["auto"], **arguments)
    stage = result["stages"][0]
    rotation = stage["rotation"]
    assert result["name"] == "Stormweaver Arc combo"
    assert [row["skill"] for row in rotation["skills"]] == ["Orb of Storms", "Arc"] and rotation["through"] == ["Lightning Infusion"]
    total, seconds = (sum(row[key] for row in rotation["skills"]) for key in ("damage", "seconds"))
    assert stage["dps"] == pytest.approx(total / seconds, rel=0.03)
    assert plain["dps"] < stage["dps"] < rotation["mainSkillNonstop"]
    assert any("one use of Orb of Storms for every Arc" in line for line in result["verdict"]["why"])
