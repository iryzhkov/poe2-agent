"""Breakpoint crafting bases: item level breakpoints, base windows, hide below top and extra sockets."""

import re

import pytest

from poe2agent import loot_policy, loot_policy_bases as bases, paths, stash_rules
from poe2agent.filter_store import Milestones, PlanCompiler, new_plan
from poe2agent.filters import FilterError, FilterItem, evaluate
from poe2agent.library import Area, AreaLadder
from test_filters import game, ladder, store  # noqa: F401

HELMET_POINTS = [16, 33, 46, 65, 82]


def _mod(level, text="text", generation="prefix"):
    return {"required_level": level, "text": text, "domain": "item", "generation_type": generation}


def test_caster_bases_group_by_spell_element():
    locked = {"tags": [f"no_{element}_spell_mods" for element in ("fire", "lightning", "chaos", "physical")]}
    assert bases._spell_element(locked) == "cold"
    assert bases._spell_element({"tags": ["staff", "twohand"]}) == "unrestricted"


def test_class_breakpoints_floor_merge_and_currency():
    mods = {f"MovementVelocity{n}": _mod(level, f"{n}% movement speed")
            for n, level in enumerate((1, 16, 33, 46, 65, 82), 1)}
    mods["MovementVelocity7_"] = _mod(5)
    mods["IncreasedLife9"] = _mod(81, "+life")
    mods["MovementVelocityOther1"] = _mod(40)
    mods["MovementVelocity8"] = {**_mod(50), "domain": "crafted"}
    currency = [{"item_level": 55, "label": "Greater"}, {"item_level": 70, "label": "Perfect"}]
    points = bases.class_breakpoints(mods, None, ["MovementVelocity", "IncreasedLife"], currency)
    assert [point["level"] for point in points] == [16, 33, 46, 55, 65, 70, 82]
    # 81 is less than two levels below 82, so 82 unlocks both.
    assert [row["text"] for row in points[-1]["unlocks"]] == ["+life (T1)", "6% movement speed (T1)"]
    assert points[3]["unlocks"] == [{"level": 55, "text": "Greater"}]
    # Only the class pool counts.
    pool = {"MovementVelocity2", "MovementVelocity3"}
    assert [p["level"] for p in bases.class_breakpoints(mods, pool, ["MovementVelocity"])] == [16, 33]


def test_ladder_bases_keep_and_near_best():
    rows = [("Helmets", "es", 10, 1, "A", ""), ("Helmets", "es", 9.5, 1, "B", ""),
            ("Helmets", "es", 5, 1, "C", ""), ("Helmets", "es", 20, 70, "D", ""),
            ("Helmets", "es", 30, 1, "[DNT] E", ""), ("Boots", "es", 99, 1, "F", "")]
    assert sorted(bases.ladder_bases(rows, "Helmets", 16, 33, keep=2, near_best=0.9)) == ["A", "B"]
    assert sorted(bases.ladder_bases(rows, "Helmets", 16, 33, keep=1, near_best=0.9)) == ["A"]
    assert sorted(bases.ladder_bases(rows, "Helmets", 16, 33, keep=3, near_best=0.4)) == ["A", "B", "C"]
    picks = bases.ladder_bases(rows, "Helmets", 65, None, keep=2, near_best=0.9)
    assert sorted(picks) == ["A", "B", "D"] and picks["D"] == ["es 100%"]


@pytest.fixture
def act_ladder():
    return AreaLadder([Area("G1_1", "The Riverbank (Act 1)", 1, 1), Area("G2_1", "Vastiri Outskirts (Act 2)", 2, 16),
                       Area("G3_1", "Sandswept Marsh (Act 3)", 3, 33), Area("G4_1", "Kingsmarch (Act 4)", 4, 46)])


@pytest.fixture
def helmets(monkeypatch, game):
    """Helmet breakpoints and one helmet base, without modifier data."""
    table = {"Helmets": [{"level": level, "unlocks": [{"level": level, "text": f"tier at {level}"}]}
                         for level in HELMET_POINTS]}
    monkeypatch.setattr(bases, "breakpoint_table", lambda config, game: table if config.get("breakpoints") else {})
    monkeypatch.setattr(bases, "_candidates", lambda game, implicits, plain=False: (
        [("Helmets", "es", 19, 1, "Twig Circlet", "")], {}))
    return table


def _rules(game, act_ladder, shared=None, profile=None, campaign=True, mapping=True):
    shared = shared or loot_policy.default_shared_policy()
    profile = profile or new_plan("Test", "storm-caster")["policy"]
    if not campaign:
        profile.pop("campaign", None)
    if not mapping:
        shared.pop("mapping", None)
    effective = loot_policy.effective_policy(profile, shared)
    resolve = Milestones(act_ladder, None).level
    rules = loot_policy.rules_for(effective, resolve, catalogue=lambda: [], game=game)
    return rules, loot_policy.decision_blocks(rules)


def _decide(decisions, **fields):
    fields.setdefault("item_level", fields.get("area_level", 1))
    item = FilterItem(fields.pop("item_class", "Helmets"), fields.pop("base_type", "Twig Circlet"), **fields)
    return loot_policy.policy_decision(decisions, item)


def _name(rule):
    return rule["name"].removeprefix("policy-") if rule else ""


def test_breakpoint_rules_windows_and_slack(game, act_ladder, helmets):
    rules, decisions = _rules(game, act_ladder)
    windows = [rule for rule in rules if _name(rule).startswith("crafting-breakpoint-")]
    assert windows and all(rule["match"]["Rarity"] in ("Normal", "Magic") and rule["match"]["Corrupted"] is False
                           and rule["kind"] == "crafting" for rule in windows)
    # The Area Level windows of each rarity are contiguous from Act 4 to the end of maps.
    for rarity in ("Normal", "Magic"):
        spans = sorted((rule["from"], rule["to"]) for rule in windows if rule["match"]["Rarity"] == rarity)
        assert spans[0][0] == 46 and spans[-1][1] is None
        assert all(left[1] == right[0] for left, right in zip(spans, spans[1:])), spans

    def shown(**fields):
        return _name(_decide(decisions, **fields))

    # Act 3 is before the campaign windows start.
    assert not shown(rarity="Normal", area_level=44, item_level=44).startswith("crafting-breakpoint")
    # In Act 4, where 46 can drop, one breakpoint of slack still shows item level 33.
    assert shown(rarity="Normal", area_level=46, item_level=33).startswith("crafting-breakpoint")
    assert not shown(rarity="Normal", area_level=46, item_level=32).startswith("crafting-breakpoint")
    assert shown(rarity="Normal", area_level=46, item_level=46).startswith("crafting-breakpoint")
    # Magic ranks above Normal, and a Rare is left to the other rules.
    magic = _decide(decisions, rarity="Magic", area_level=46, item_level=46)
    normal = _decide(decisions, rarity="Normal", area_level=46, item_level=46)
    assert loot_policy.SHOW_LEVELS.index(magic["tier"]) > loot_policy.SHOW_LEVELS.index(normal["tier"])
    assert not shown(rarity="Rare", area_level=46, item_level=46).startswith("crafting-breakpoint")
    assert not shown(rarity="Normal", area_level=46, item_level=46, corrupted=True).startswith("crafting-breakpoint")

    strict = loot_policy.default_shared_policy()
    strict["crafting_bases"]["slack_breakpoints"] = 0
    _, decisions = _rules(game, act_ladder, shared=strict)
    assert not shown(rarity="Normal", area_level=46, item_level=33).startswith("crafting-breakpoint")

    later = new_plan("Test", "storm-caster")["policy"]
    later.setdefault("overrides", {})["crafting_bases"] = {"breakpoints_in_campaign": False}
    rules, _ = _rules(game, act_ladder, profile=later)
    assert min(rule["from"] for rule in rules if _name(rule).startswith("crafting-breakpoint-")) == 65


def test_hide_below_top_only_late_below_top_and_never_exceptional(game, act_ladder, helmets):
    shared = loot_policy.default_shared_policy()
    shared["chance_bases"] = {"always_include": [{"base": "Rusted Cuirass", "unique": "Test Unique"}]}
    shared["crafting_bases"]["hide_below_top"]["classes"] = ["Helmets", "Body Armours"]
    profile = new_plan("Test", "storm-caster")["policy"]
    profile["wanted"] = [{"base": "Twig Circlet", "rarity": "Magic"}]
    helmets["Body Armours"] = helmets["Helmets"]
    _, decisions = _rules(game, act_ladder, shared=shared, profile=profile)
    hide = "crafting-hide-helmets"
    # Only from Waystone Tier 15 (Area Level 79), only below the top breakpoint, only Normal and Magic.
    assert _name(_decide(decisions, rarity="Normal", area_level=78, item_level=80)) != hide
    assert _name(_decide(decisions, rarity="Normal", area_level=79, item_level=80)) == hide
    assert _name(_decide(decisions, rarity="Normal", area_level=80, item_level=81)) == hide
    # The item level 82 rule or the top window shows it.
    assert _name(_decide(decisions, rarity="Normal", area_level=80, item_level=82)).startswith(
        ("crafting-base-", "crafting-breakpoint-"))
    assert _name(_decide(decisions, rarity="Rare", area_level=80, item_level=70)) != hide
    # Extra sockets, wanted entries and Orb of Chance bases still show.
    socketed = _decide(decisions, rarity="Normal", area_level=80, item_level=70, sockets=2)
    assert _name(socketed).startswith("exceptional-sockets-") and socketed["tier"] == "top"
    assert _decide(decisions, rarity="Magic", area_level=80, item_level=70)["kind"] == "wanted"
    chance = _decide(decisions, item_class="Body Armours", base_type="Rusted Cuirass", rarity="Normal",
                     area_level=80, item_level=70)
    assert chance["kind"] == "chance"
    assert _name(_decide(decisions, item_class="Body Armours", base_type="Rusted Cuirass", rarity="Magic",
                         area_level=80, item_level=70)) == "crafting-hide-body-armours"
    # One socket on a Body Armour is normal; two is not extra either.
    assert _name(_decide(decisions, item_class="Body Armours", base_type="Rusted Cuirass", rarity="Magic",
                         area_level=80, item_level=70, sockets=2)) == "crafting-hide-body-armours"
    assert _decide(decisions, item_class="Body Armours", base_type="Rusted Cuirass", rarity="Magic",
                   area_level=80, item_level=70, sockets=3)["tier"] == "top"


def test_extra_sockets_always_show_in_campaign_and_maps(store, ladder, game):
    shared = loot_policy.default_shared_policy()
    shared["mapping"]["bands"] = [{"from": 1, "overrides": {"hide_below": "top"}}]
    shared["mapping"]["other_gear"] = "hide"
    shared["items"] = {"Twig Circlet": "hidden"}
    compiler = PlanCompiler(store, ladder, shared_policy=shared)
    compiled, _, _ = compiler.build(new_plan("Sockets", "storm-caster"))
    for area in (5, 40, 70, 80):
        for rarity in ("Normal", "Magic", "Rare"):
            extra = FilterItem("Helmets", "Twig Circlet", rarity=rarity, item_level=1, area_level=area, sockets=2)
            assert evaluate(compiled, extra)["shown"], (area, rarity)
        plain = FilterItem("Helmets", "Twig Circlet", rarity="Magic", item_level=1, area_level=area, sockets=1)
        assert not evaluate(compiled, plain)["shown"], area
    heavy = FilterItem("Body Armours", "Rusted Cuirass", rarity="Magic", item_level=1, area_level=80, sockets=3)
    assert evaluate(compiled, heavy)["shown"]
    corrupted = FilterItem("Helmets", "Twig Circlet", rarity="Magic", item_level=1, area_level=80, sockets=2,
                           corrupted=True)
    assert not evaluate(compiled, corrupted)["shown"]


def test_normal_socket_counts():
    assert loot_policy.normal_sockets("Body Armours") == 2
    assert loot_policy.normal_sockets("Two Hand Maces") == 2
    assert loot_policy.normal_sockets("Quarterstaves") == 2
    assert loot_policy.normal_sockets("Helmets") == 1
    assert loot_policy.normal_sockets("Wands") == 1
    sockets = bases.exceptional_rules()
    assert {rule["match"]["Sockets"] for rule in sockets} == {">= 2", ">= 3"}
    assert all("Quality" not in rule["match"] and rule["tier"] == "top" for rule in sockets)


@pytest.mark.parametrize("crafting, message", [
    ({"slack_breakpoints": 4}, "slack_breakpoints"),
    ({"keep_per_family": 0}, "keep_per_family"),
    ({"near_best": 1.5}, "near_best"),
    ({"breakpoints": [{"class": "Boots", "mods": ["A"]}, {"class": "Boots", "mods": ["B"]}]}, "more than once"),
    ({"breakpoints": [{"class": "Boots", "mods": []}]}, "mods"),
    ({"breakpoint_levels": {"preferred": {"Magic": "nope"}}}, "breakpoint_levels"),
    ({"hide_below_top": {"classes": "Boots"}}, "hide_below_top"),
    ({"breakpoints_in_campaign": "yes"}, "breakpoints_in_campaign"),
])
def test_validation_errors(crafting, message):
    with pytest.raises(FilterError, match=message):
        loot_policy.validate_shared_policy({"crafting_bases": crafting})


REAL = (paths.repoe_dir() / "mods.json").is_file()


@pytest.mark.skipif(not REAL, reason="the installed RePoE export is missing")
def test_default_prefixes_match_real_modifiers():
    from poe2agent.search_goals import game_data

    data = game_data(paths.repoe_dir())
    for item_class, prefixes in loot_policy.DEFAULT_BREAKPOINT_MODS.items():
        pool = {row[0] for rows in stash_rules.class_pool(data, item_class).values() for row in rows}
        for prefix in prefixes:
            pattern = re.compile(re.escape(prefix) + bases.MOD_SUFFIX)
            assert any(pattern.fullmatch(mod_id) for mod_id in pool), (item_class, prefix)
    boots = bases.class_breakpoints(data.mods, None, ["MovementVelocity"])
    assert [point["level"] for point in boots] == [16, 33, 46, 65, 82]


POB_BASES = paths.pob_dir() / "src" / "Data" / "Bases"


@pytest.mark.skipif(not POB_BASES.is_dir(), reason="Path of Building is not installed")
def test_normal_socket_counts_match_path_of_building():
    from poe2agent.filter_store import GameItems

    game = GameItems(paths.repoe_dir())
    limits: dict[str, set[int]] = {}
    for path in POB_BASES.glob("*.lua"):
        for name, body in re.findall(r'itemBases\["([^"]+)"\] = \{(.*?)\n\}', path.read_text(encoding="utf-8"), re.S):
            limit = re.search(r"socketLimit = (\d+)", body)
            base = game.base(name)
            if limit and base and base["itemClass"] in loot_policy.SALVAGE_CLASSES:
                limits.setdefault(base["itemClass"], set()).add(int(limit.group(1)))
    assert limits
    for item_class, found in limits.items():
        # The socket limit is the normal count plus one from corruption and one from rarer sources.
        assert max(found) - 2 == loot_policy.normal_sockets(item_class), (item_class, found)
