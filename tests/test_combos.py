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


POUNCE = Skill("Pounce", "Leap to a target. Predator's Mark will be Triggered targeting the highest Rarity enemy Hit.",
               types=frozenset({"Attack", "Meta", "Slam"}), weapons=frozenset({"Talisman"}))
MARKED = Skill("Mark for Death", "Supports Mark Skills. Enemies affected by Supported Marks will have their Armour Broken by Physical Damage they take.",
               requires_types=("Mark",))
OPENING = Skill("Opening Move", "Supports Travel Skills which Hit enemies.", requires_types=("Attack", "Damage", "OR", "Travel", "AND"))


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


def test_a_state_only_brings_about_the_parts_of_its_element():
    assert combos.part_fits("Spark", "Cold-Infused", "Cold Infusion")
    assert not combos.part_fits("Spark", "Cold-Infused", "Lightning Infusion") and not combos.part_fits("Spark", "Cold-Infused", "Power Charge")
    assert combos.part_fits("Snap", "Fire", "Ignited enemy") and not combos.part_fits("Snap", "Cold", "Ignited enemy")
    assert not combos.part_fits("Firestorm", "Ice Bolts", "Lightning Infusion")
    assert combos.part_fits("Explosive Spear", "Frenzy-Charged", "Frenzy Charge") and combos.part_fits("Rend", "Lightning-Charged", "Power Charge")
    assert not combos.part_fits("Explosive Spear", "Frenzy-Charged", "Something to detonate")
    assert not combos.part_fits("Oil Barrage", "Oil Ground", "Power Charge")
    assert combos.part_fits("Falling Thunder", "Projectile", "Power Charge") and combos.part_fits("Ice Nova", "Ice Nova", "Shocked enemy")


def test_what_expires_first_has_to_run_out():
    orb = Skill("Orb", "", ("Fires a bolt every 4 seconds, and when you cast a Spell near the Orb", "Orb expires after firing 6 bolts",
                            "Orb duration is 12 seconds"))
    assert combos.delay(orb, None) == 12 and combos.delay(orb, 1) == pytest.approx(4.8)
    assert combos.delay(Skill("Bomb", "", ("Detonation Time is 4 seconds", "Exposure duration is 8 seconds")), 0.5) == 4
    assert combos.delay(ARC, 0.5) == 0
    storms = Skill(ORB.name, ORB.text, orb.lines)
    assert combos.Round([storms, ARC]).wait(1) == pytest.approx(4.8) and combos.Round([storms, SPARK]).wait(1) == 0


def test_a_skill_in_between_can_use_the_state_up():
    assert combos.takes("Lightning Infusion", ARC) and not combos.takes("Cold Infusion", ARC)
    assert combos.takes("Shocked enemy", STRIKE) and not combos.takes("Lightning Infusion", ORB)


def test_charges_from_kills_and_background_buffs_are_marked():
    palm = Skill("Killing Palm", "Strike them. Each enemy killed by this strike grants a Power Charge.")
    frenzy = Skill("Combat Frenzy", "While active, grants you a Frenzy Charge when you Freeze an enemy.", types=frozenset({"Persistent"}))
    user = Skill("Rain", "Consumes a Frenzy Charge to fire more arrows.")
    found = {(row["first"].name, row["then"].name): row["unreliable"] for row in combos.links((palm, frenzy, user, STRIKE, THUNDER))}
    assert "only for a kill" in found["Killing Palm", "Falling Thunder"] and "in the background" in found["Combat Frenzy", "Rain"]
    assert found["Siphoning Strike", "Falling Thunder"] is None
    wing = Skill("Wing Blast", "Enemies Primed for Heavy Stun will be stunned and have a chance to grant you a Power Charge.")
    assert "only by chance" in combos.unreliable(wing, "Power Charge")


def test_a_support_gem_brings_its_debuff_to_a_skill_that_triggers_a_mark():
    broken = combos.state_named("Fully Broken Armour")
    assert combos.supports(MARKED, POUNCE) and not combos.supports(MARKED, ARC)
    pounce = combos.with_support(POUNCE, MARKED)
    assert pounce.name == "Pounce + Mark for Death" and pounce.gem == "Pounce" and pounce.weapons == POUNCE.weapons
    assert combos.makes(broken, pounce) and not combos.makes(broken, POUNCE)
    assert combos.Round([pounce, ARC]).has(ARC, "Fully Broken Armour")
    # AND and OR join the two skill types before them.
    assert not combos.supports(OPENING, POUNCE)
    assert combos.supports(OPENING, Skill("Leap Slam", "Jump.", types=frozenset({"Attack", "Travel"})))


def test_bonuses_for_using_a_skill_again():
    # 50% more for each use in a row, up to 300%: one use every 5 seconds averages 3.125 over a minute.
    assert combos.in_a_row("Kelari's Deception", 0.2) == (3.125, 7)
    assert combos.in_a_row("Arc", 1.0) == (1.0, 0)
    assert combos.per_skill_recently("Ruzhan, the Blazing Sword") == 10 and combos.per_skill_recently(None) == 0


def test_debuffs_name_their_pob_settings():
    assert combos.settings(combos.state_named("Shocked enemy")) == {"conditionEnemyShocked": True}
    assert len(combos.settings(combos.state_named("Exposure"))) == 3
    assert combos.settings(combos.state_named("Withered enemy")) == {"multiplierWitheredStackCount": 5}
    assert combos.settings(combos.state_named("Corpse")) == {}


def test_a_round_has_to_give_every_skill_what_it_needs():
    nova = Skill("Ice Nova", "Conjure a wave of ice. Consumes a Cold Infusion if possible to leave a patch of Chilled Ground.")
    fracture = Skill("Fracture", "Command her to fracture all nearby areas of Chilled Ground, doing high damage with extreme Freeze potential.")
    bomb = Skill("Bomb", "Detonates when the duration ends, leaving behind a Cold Infusion.", ("Detonation Time is 4 seconds",))
    every = (*KNOWN, nova, fracture, bomb)
    dependent = frozenset({"Snap", "Fracture"})

    def through(main, *setups):
        order = combos.Round([*setups, main], dependent)
        return [link["state"] for row in combos.setups(every, main.name) if combos.partner(row) in setups for link in order.working(row)]

    # The three feed each other, and the bomb can start the round as well. Ice Nova alone leaves no Chilled Ground.
    assert through(fracture, nova) == [] and through(fracture, SNAP, nova) == through(fracture, bomb, nova) == ["Chilled Ground"]
    assert through(SNAP, fracture) == [] and through(SNAP, bomb, nova, fracture) == ["Frozen enemy"]
    assert "Cold Infusion" in combos.Round([nova, fracture], dependent).lacking(nova)[0]
    assert [one.name for one in combos.helpers(every, nova, [row for row in combos.setups(every, "Fracture")])] == ["Snap", "Bomb"]
    # Arc Shocks for Snap, unless something takes the Shock first, and what Snap leaves has to reach Arc.
    assert through(ARC, SNAP) == ["Lightning Infusion"] and through(ARC, STRIKE, SNAP) == []
    assert through(SPARK, SNAP) == [] and through(SPARK, RAISE, SNAP) == ["Cold Infusion"]
    assert through(THUNDER, STRIKE) == [] and through(THUNDER, ARC, STRIKE) == ["Power Charge"]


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
    result = starter.check(paths.pob_dir(), game, combo=["orb of storms"], **arguments)
    stage = result["stages"][0]
    rotation = stage["rotation"]
    assert result["name"] == "Stormweaver Arc with orb of storms"
    assert [row["skill"] for row in rotation["skills"]] == ["Orb of Storms", "Arc"] and rotation["through"] == ["Lightning Infusion"]
    between = rotation["mainSkillWithoutSetup"]
    total, seconds = (sum(row[key] for row in [*rotation["skills"], between]) for key in ("damage", "seconds"))
    assert stage["dps"] == pytest.approx(total / seconds, rel=0.03) and seconds == pytest.approx(rotation["roundSeconds"], abs=0.03)
    # The Orb gives its Infusion only after six bolts, so most casts are not set up.
    assert between["seconds"] > 2 * rotation["skills"][1]["seconds"]
    assert plain["dps"] < stage["dps"] < 0.6 * rotation["mainSkillNonstop"]
    assert any("one use of Orb of Storms for every Arc" in line for line in result["verdict"]["why"])


@needs_engine
@pytest.mark.skipif(not (paths.repoe_dir() / "mods.json").exists(), reason="Game data is not installed")
def test_auto_finds_the_third_skill_that_closes_a_round():
    from poe2agent.gamedata import GameData
    stage = starter.check(paths.pob_dir(), GameData(paths.repoe_dir()), ascendancy="Disciple of Varashta", skill="Navira, the Last Mirage",
                          minion_skill="Navira's Fracturing", combo=["auto"], levels=[68], seconds=2, save=False)["stages"][0]
    rounds = [[row["skill"] for row in stage["rotation"]["skills"][:-1]], *(row["skills"] for row in stage["rotation"]["otherSetups"])]
    assert ["Snap", "Ice Nova"] in rounds and ["Frost Bomb", "Ice Nova"] in rounds and ["Ice Nova"] not in rounds
    main = stage["rotation"]["skills"][-1]
    assert not any("Arctic Howl" in names or "Fangs of Frost" in names for names in rounds)  # These need another weapon.
    # Each use needs new Chilled Ground, so it counts once per round.
    assert main["damage"] < stage["rotation"]["mainSkillNonstop"] * stage["rotation"]["roundSeconds"]


@needs_engine
@pytest.mark.skipif(not (paths.repoe_dir() / "mods.json").exists(), reason="Game data is not installed")
def test_only_a_setup_that_works_is_counted():
    from poe2agent.gamedata import GameData
    game = GameData(paths.repoe_dir())

    def check(skill, combo, ascendancy="Stormweaver", level=68):
        result = starter.check(paths.pob_dir(), game, ascendancy=ascendancy, skill=skill, combo=combo, levels=[level], seconds=2, save=False)
        return result["stages"][0]

    # Arc leaves no Cold Infusion, but its Shock helps Spark like any other hit.
    spark = check("Spark", ["Arc"])
    assert "Infused" not in (spark["part"] or "") and spark["rotation"]["through"] == ["Shocked enemy"]
    early = check("Arc", ["Comet"], level=28)
    assert not early["usable"] and early["why"] == "Comet needs character level 41."
    # Frost Wall takes the Infusion of the Orb before Arc can.
    assert check("Arc", ["Orb of Storms", "Frost Wall"])["rotation"]["through"] == []
    # Snap turns a Shock into a Lightning Infusion. Here that Shock can only come from Arc itself.
    assert check("Arc", ["Snap", "Ice Nova"])["rotation"]["through"] == ["Lightning Infusion"]
    solar = check("Snap", ["Solar Orb"])
    assert solar["part"] == "Fire" and solar["rotation"]["through"] == ["Ignited enemy"]
    # A skill of the ascendancy can set up another one, but this one hits nothing without Chilled Ground.
    alone = check("Snap", ["Navira's Fracturing"], "Disciple of Varashta")["rotation"]
    assert alone["through"] == [] and alone["skills"][0]["damage"] == 0
    granted = check("Snap", ["Frost Bomb", "Ice Nova", "Navira's Fracturing"], "Disciple of Varashta")
    assert granted["part"] == "Cold" and granted["rotation"]["through"] == ["Frozen enemy"]
    assert granted["rotation"]["skills"][2]["damage"] > 0 and granted["rotation"]["buildsUp"]
    # Spark is slower than its base cast time here, which is no cooldown.
    assert check("Spark", ["Frost Bomb"])["rotation"]["mainSkillWithoutSetup"]["damage"] > 0
    # Contagion goes on for the whole round, however long casting it takes.
    drain = check("Essence Drain", ["contagion"], "Lich")["rotation"]
    assert sum(row["damage"] for row in drain["skills"]) / drain["roundSeconds"] == pytest.approx(drain["dps"], rel=0.01)
    # Shock helps every hit, also Kelari's, whose text does not use it.
    kelari = starter.check(paths.pob_dir(), game, ascendancy="Disciple of Varashta", skill="Kelari, the Tainted Sands",
                           minion_skill="Kelari's Deception", combo=["Thunderstorm"], levels=[68], seconds=2, save=False)
    storm = kelari["stages"][0]["rotation"]
    assert storm["through"] == ["Shocked enemy"] and storm["debuffTimesTheDamage"] > 1 and storm["buildsUp"]
    # Pounce triggers a Mark, and Mark for Death on it breaks Armour for the Physical damage of Kelari. Pounce needs a Talisman.
    marked = starter.check(paths.pob_dir(), game, ascendancy="Disciple of Varashta", skill="Kelari, the Tainted Sands",
                           minion_skill="Kelari's Deception", combo=["Pounce + Mark for Death", "Thunderstorm"], levels=[68],
                           seconds=2, save=False)["stages"][0]
    pounce = marked["rotation"]
    assert marked["weapon"].endswith("Talisman") and pounce["skills"][0]["damage"] > 0
    assert pounce["through"] == ["Shocked enemy", "Fully Broken Armour"] and pounce["debuffTimesTheDamage"] > storm["debuffTimesTheDamage"]
    # The debuffs help every command of Kelari, which the ranking counts together.
    plain = starter.check(paths.pob_dir(), game, ascendancy="Disciple of Varashta", skill="Kelari, the Tainted Sands",
                          minion_skill="Kelari's Deception", weapon=marked["weapon"], levels=[68], seconds=2, save=False)["stages"][0]
    assert marked["dpsUsingAllCommands"] > plain["dpsUsingAllCommands"] * 1.2
    # Kelari's Deception gains for every use in a row, which PoB does not count. Other commands in between start it over.
    assert plain["dps"] > 3 * plain["dpsUsingAllCommands"] / 2 and any("in a row" in line for line in plain["problems"])
    with pytest.raises(ValueError, match="Mark for Death cannot go on Arc"):
        check("Spark", ["Arc + Mark for Death"])
    with pytest.raises(ValueError, match="Siphoning Strike cannot be used with this weapon"):
        check("Arc", ["Siphoning Strike"])
    with pytest.raises(ValueError, match="comes from Disciple of Varashta"):
        check("Snap", ["Navira's Fracturing"])
    with pytest.raises(ValueError, match="Unknown skill in combo: Nothing"):
        check("Arc", ["Nothing"])
    with pytest.raises(ValueError, match="without the main skill"):
        check("Arc", ["Arc"])
