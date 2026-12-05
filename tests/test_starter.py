import json

import pytest

from poe2agent import paths, starter
from poe2agent.bridge import PobBridge
from poe2agent.service import Session

needs_engine = pytest.mark.skipif(not (paths.pob_dir() / "src" / "HeadlessWrapper.lua").exists(),
                                  reason="Path of Building is not installed")
KELARI = "Kelari, the Tainted Sands"


def stage(level, **changes):
    row = {"level": level, "usable": True, "dps": 1000.0, "monsterLivesPerSecond": 2.0, "damageGrade": "fine", "ehp": 5000,
           "survival": "ok", "mana": "free", "problems": [], "doubts": [], "missingAttributes": None, "dpsWithoutEasyItems": 500.0,
           "easyItems": [{"slot": "Helmet", "lines": ["+2 to Level of all Minion Skills"]}]}
    return {**row, **changes}


def write(tmp_path, name, stages, source="direction"):
    folder = tmp_path / "starters"
    folder.mkdir(exist_ok=True)
    (folder / f"{starter.slug(name)}.json").write_text(json.dumps({
        "name": name, "direction": {"skill": name}, "source": source, "verdict": starter.verdict(stages), "stages": stages,
        "checked": "2026-12-04", "engine": "test"}))


def test_skills_that_cannot_be_used_nonstop_are_doubted():
    glory = "Build Glory by Heavy Stunning enemies. When you have maximum Glory you may entreat the Ancestors."
    assert "Glory" in starter.not_nonstop(glory, None)[0]
    assert "Corpse" in starter.not_nonstop("Mark a Corpse with a profane rune.", None)[0]
    assert "Perfect Timing" in starter.not_nonstop("Channel to charge up your weapon with Fire.", "Perfect Strike")[0]
    assert not starter.not_nonstop("Attack enemies with a melee Strike.", "Initial Strike")
    assert not starter.not_nonstop(None, None)
    assert not starter.always_happens("Stormblast Bolts", "Explosion")


def test_verdict_names_what_is_wrong():
    assert starter.verdict([stage(28), stage(68)]) == {"viable": "yes", "why": [
        "50% of its level 68 damage comes from two single-modifier items (Helmet: +2 to Level of all Minion Skills)."]}
    early = starter.verdict([{"level": 14, "usable": False, "why": "Needs the trial."}, stage(68)])
    assert early["viable"] == "with caveats" and early["why"][0] == "Not usable at level 14: Needs the trial."
    thirsty = starter.verdict([stage(68, mana="empty after 2s of nonstop use")])
    assert thirsty["viable"] == "with caveats" and "Needs Mana" in thirsty["why"][0]
    # A flask covers a skill that empties the Mana slowly.
    slow = starter.verdict([stage(68, mana="empty after 9.5s of nonstop use")])
    assert slow["viable"] == "yes" and "Needs Mana" in slow["why"][0]
    doubtful = starter.verdict([stage(68, doubts=["PoB guesses."])])
    assert doubtful["viable"] == "with caveats" and doubtful["why"][0] == "PoB guesses."
    assert starter.verdict([stage(28), stage(68, damageGrade="weak")])["viable"] == "no"
    infused = stage(68, damageGrade="weak", monsterLivesPerSecond=1.1, strongerPartWithSetup={"part": "Cold-Infused", "timesTheDamage": 2.0})
    assert starter.verdict([infused])["viable"] == "with caveats"
    assert starter.verdict([{**infused, "monsterLivesPerSecond": 0.5}])["viable"] == "no"
    assert starter.verdict([{"level": 28, "usable": False, "why": "No."}]) == {"viable": "no", "why": ["No."]}


def test_grades_expect_more_in_maps():
    assert [starter.grade(level, 1.0) for level in (28, 68)] == ["fine", "weak"]
    assert starter.grade(68, 4.0) == "strong"


def test_compare_ranks_filters_and_reads_one(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "home", lambda: tmp_path)
    assert starter.compare()["starters"] == []
    write(tmp_path, "Weak", [stage(68, damageGrade="weak", monsterLivesPerSecond=1.0)])
    write(tmp_path, "Thirsty", [stage(68, mana="empty after 2s of nonstop use", monsterLivesPerSecond=9.0)])
    write(tmp_path, "Good", [stage(68)])
    assert "poe2 starter scan" in starter.compare()["note"]
    write(tmp_path, "Scan: Better", [stage(68, monsterLivesPerSecond=3.0)], source="scan")
    (tmp_path / "starters" / "broken.json").write_text("{")
    result = starter.compare()
    assert [row["name"] for row in result["starters"]] == ["Scan: Better", "Good", "Thirsty", "Weak", "broken"]
    assert result["note"] is None
    assert [row["name"] for row in starter.compare(query="thirsty")["starters"]] == ["Thirsty"]
    assert [row["name"] for row in starter.compare(limit=1, source="direction")["starters"]] == ["Good"]
    # The text of unused options does not make a build match.
    write(tmp_path, "Archer", [stage(68, easyItems=[], otherSkills=[{"skill": "Skeletal Sniper"}])])
    write(tmp_path, "Summoner", [stage(68, easyItems=[], helpers=[{"name": "Skeletal Sniper"}])])
    assert [row["name"] for row in starter.compare(query="skeletal")["starters"]] == ["Summoner"]
    assert starter.saved("good")["name"] == "Good"
    with pytest.raises(ValueError, match="No saved starter"):
        starter.saved("missing")


@needs_engine
@pytest.mark.skipif(not (paths.repoe_dir() / "mods.json").exists(), reason="Game data is not installed")
def test_check_says_when_gear_must_make_the_main_skill_usable():
    from poe2agent.gamedata import GameData

    result = starter.check(paths.pob_dir(), GameData(), ascendancy="Titan", skill="Fireball", levels=[68],
                           seconds=1, save=False)
    late = result["stages"][0]
    assert late["missingAttributes"]["Int"] > 0
    assert any("main skill only works" in doubt for doubt in late["doubts"])
    assert result["verdict"]["viable"] != "yes"


def test_parts_that_need_a_setup_are_recognised():
    assert not any(starter.always_happens(*row) for row in (
        ("Vaulting Impact", "Vs Dazed"), ("Spark", "Cold-Infused"), ("Boneshatter", "Shockwave"), ("Lightning Arrow", "Beam")))
    assert all(starter.always_happens(*row) for row in (
        ("Spark", "Base"), ("Earthquake", "Aftershock"), ("Perfect Strike", "Perfect Strike"), ("Essence Drain", "Damage over Time")))
    with pytest.raises(ValueError, match="both wanted and avoided"):
        starter.check(None, None, ascendancy="x", skill="y", passives=["Beef"], avoid=["beef"])


@needs_engine
@pytest.mark.skipif(not (paths.repoe_dir() / "mods.json").exists(), reason="Game data is not installed")
def test_automatic_picks_work_in_normal_play():
    from poe2agent.gamedata import GameData

    def one(**direction):
        result = starter.check(paths.pob_dir(), GameData(), seconds=5, save=False, **direction)
        return result, result["stages"][-1]

    bow, archer = one(ascendancy="Deadeye", skill="lightning arrow", levels=[28, 68], avoid=["Agile Succession"],
                      supports=["Elemental Armament III"])
    assert "Hit and Run" not in {row["name"] for row in archer["supports"]}
    assert archer["part"] == "Projectile" and "strongerPartWithSetup" not in archer
    marks = [row["name"] for row in archer["helpers"] if row["name"].endswith("Mark")]
    assert len(marks) <= 1 and "Voltaic Mark" not in marks
    assert not any("within 2m" in line for pick in archer["passiveOrder"] for line in pick["stats"])
    assert "Agile Succession" not in archer["notables"] and "Lightning Rod" in {row["name"] for row in archer["worksWith"]}
    assert bow["class"] == "Ranger" and "refundedSinceLastLevel" in archer
    early, late = ([row["name"] for row in level["supports"]] for level in bow["stages"])
    assert early[0].startswith("Elemental Armament") and early[0] != late[0]
    # One use of Earthquake is counted as often as it is used.
    _, slam = one(ascendancy="Titan", skill="Earthquake", levels=[68])
    assert slam["otherSkills"][0]["dps"] == pytest.approx(slam["dps"], rel=0.01)
    assert ["Aftershock" in doubt for doubt in slam["doubts"]] == [True] and any("once per use" in note for note in slam["problems"])
    _, caster = one(ascendancy="Lich", skill="Essence Drain", levels=[68])
    assert [row["name"] for row in caster["worksWith"]] == ["Contagion"]
    assert "Soul Offering" not in {row["name"] for row in caster["helpers"]}
    _, infused = one(ascendancy="Stormweaver", skill="Spark", levels=[68])
    assert infused["part"] == "Base" and infused["strongerPartWithSetup"]["timesTheDamage"] > 1


@needs_engine
def test_ascendancies_that_fit_a_gem():
    fits = {row["ascendancy"] for row in starter.ascendancies_for(paths.pob_dir(), "Earthquake")}
    assert {"Titan", "Warbringer", "Shaman", "Tactician"} <= fits and not fits & {"Deadeye", "Stormweaver", "Invoker"}
    with pytest.raises(ValueError, match="Name the ascendancy"):
        starter.ascendancies_for(paths.pob_dir(), "Chaos Bolt")


@pytest.mark.parametrize("levels", [[1], [101], [True], [10, 20, 30, 40, 50]])
def test_levels_are_checked_before_any_engine_starts(levels):
    with pytest.raises(ValueError, match="[Ll]evels"):
        starter.check(None, None, ascendancy="x", skill="y", levels=levels)


@pytest.fixture(scope="module")
def engine():
    with PobBridge(request_timeout=300) as bridge:
        yield bridge


@pytest.fixture
def djinn(engine):
    session = Session(bridge=engine, persist=False)
    session.call("new_build", className="Sorceress", ascendancy="Disciple of Varashta", level=68)
    session.call("tree_alloc", add=["Barya of Kelari", "Kelari's Deception"])
    group = next(row for row in session.call("skills")["groups"]
                 if any(skill["name"] == KELARI for skill in row["activeSkills"]))
    active = next(skill["index"] for skill in group["activeSkills"] if skill["name"] == KELARI)
    session.call("set_main_skill", group=group["index"], activeSkill=active, minionSkill="Kelari's Deception")
    return session, group["index"], active


@needs_engine
def test_minion_skill_is_chosen_and_survives_a_reload(djinn):
    session, group, active = djinn
    chosen = session.call("summary")["mainSkill"]
    assert chosen["minionSkill"]["name"] == "Kelari's Deception" and chosen["minionSkill"]["cooldown"] > 0
    assert "minionSkillWarning" not in chosen
    xml = session.call("export_xml")["xml"]

    rows = session.call("all_skills")["skills"]
    assert {row.get("minionSkill") for row in rows} >= {"Kelari's Deception", "Kelari's Judgment"}
    assert next(row for row in rows if row.get("minionSkill") == "Kelari's Judgment")["requiresPassive"] == "Kelari's Judgment"
    assert session.call("export_xml")["xml"] == xml

    session.call("load_xml", xml=xml)
    assert session.call("summary")["mainSkill"]["minionSkill"]["name"] == "Kelari's Deception"
    other = session.call("set_main_skill", group=group, activeSkill=active, minionSkill="Kelari's Judgment")
    assert "not allocated" in other["mainSkill"]["minionSkillWarning"]
    with pytest.raises(RuntimeError, match="Valid minion skills"):
        session.call("set_main_skill", group=group, activeSkill=active, minionSkill="Fireball")


@needs_engine
def test_skills_that_only_items_grant_are_not_gems(engine):
    assert starter._is_gem(engine.call("gem_info", name="Comet"))
    assert not starter._is_gem(engine.call("gem_info", name="Chaos Bolt"))


@needs_engine
def test_helper_scan_reports_gains_and_leaves_the_build_alone(djinn):
    session = djinn[0]
    xml = session.call("export_xml")["xml"]
    # Scavenged Plating grants a second group of its own.
    rows = session.call("helper_scan", names=["Pain Offering", "Scavenged Plating", "Spectre: Frost Wraith"])["results"]
    assert next(row for row in rows if row["name"] == "Pain Offering")["percent"] > 5
    assert session.call("export_xml")["xml"] == xml
    minions = {row["name"] for row in session.call("helper_scan", minions=True)["results"]}
    assert "Skeletal Sniper" in minions
    assert not minions & {"Cast on Minion Death", "Grim Feast", "Raging Spirits"}


@needs_engine
def test_tree_fill_stays_in_budget_and_repeats(djinn):
    session = djinn[0]
    xml = session.call("export_xml")["xml"]
    before = session.call("summary")
    results = []
    for _ in range(2):
        session.call("load_xml", xml=xml)
        filled = session.call("tree_fill", points=12, weights={"CombinedDPS": 1}, maxSeconds=60)
        used = filled["summary"]["character"]["passivePointsUsed"] - before["character"]["passivePointsUsed"]
        assert used == 12 - filled["unspent"] == sum(pick["cost"] for pick in filled["picks"]) <= 12
        assert filled["summary"]["offence"]["CombinedDPS"] > before["offence"]["CombinedDPS"]
        results.append([pick["id"] for pick in filled["picks"]])
    assert results[0] == results[1]


@needs_engine
@pytest.mark.skipif(not (paths.repoe_dir() / "mods.json").exists(), reason="Game data is not installed")
def test_check_finds_minion_levels_and_muster_for_a_djinn(tmp_path, monkeypatch):
    from poe2agent.gamedata import GameData

    directory = paths.repoe_dir()
    monkeypatch.setattr(paths, "home", lambda: tmp_path)
    result = starter.check(paths.pob_dir(), GameData(directory), ascendancy="Disciple of Varashta", skill=KELARI,
                           minion_skill="kelari's deception", name="Djinn", levels=[14, 68])
    early, late = result["stages"]
    assert not early["usable"] and "ascendancy" in early["why"]
    assert late["weapon"].endswith("Sceptre")
    assert all("Level of all Minion Skills" in item["lines"][0] for item in late["easyItems"])
    assert "Muster" in {row["name"] for row in late["supports"]}
    assert {"Skeletal Sniper", "Skeletal Arsonist"} <= {row["name"] for row in late["helpers"]}
    # Kelari's Deception used in a row gains more than mixing in the other commands, which starts it over.
    assert late["dps"] > late["dpsUsingAllCommands"] > 0
    assert late["mana"] == "free" and late["dps"] > late["dpsWithoutEasyItems"]
    assert starter.compare()["starters"][0]["name"] == "Djinn"
    assert "Kelari's Deception" in late["ascendancyPassives"] and not late["doubts"]
    mine = starter.check(paths.pob_dir(), GameData(directory), ascendancy="Disciple of Varashta", skill=KELARI,
                         minion_skill="Kelari's Deception", levels=[68], save=False,
                         passives=["Dampening Shield", "At your Command"], helpers=["Skeletal Sniper", "Skeletal Arsonist"])["stages"][0]
    names = [row["name"] for row in mine["helpers"]]
    assert len(names) == len(set(names)) and {"Skeletal Sniper", "Pain Offering"} <= set(names)
    assert mine["dps"] > late["dps"] * 0.9 and mine["spirit"]["total"] > mine["spirit"]["unreserved"] >= 0
    assert [row["name"] for row in mine["passiveOrder"][:2]] == ["Dampening Shield", "At your Command"]
    assert mine["passiveOrder"][0]["stats"] and "At your Command" in mine["notables"]
    with PobBridge() as bridge:
        session = Session(bridge=bridge, persist=False)
        session.load(result["builds"]["68"])
        # PoB leaves out the bonus for using Kelari's Deception in a row.
        assert session.call("summary")["offence"]["CombinedDPS"] * late["repeatTimesTheDamage"] == pytest.approx(late["dps"], rel=0.02)
