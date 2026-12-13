"""Mapping searches against rendered RePoE lines and the companion HTTP routes."""

import json
import re
from decimal import Decimal
from queue import Queue

import pytest
from starlette.testclient import TestClient

from poe2agent import cli, mcp_server, paths, search_goals, vendor
from poe2agent.companion import server
from poe2agent.gamedata import GameData
from test_companion import append, content, info, make, zone  # noqa: F401 - content is a fixture


@pytest.fixture
def searches(scratch_home, monkeypatch, request):
    data_dir = scratch_home / request.node.name
    monkeypatch.setenv("POE2AGENT_HOME", str(data_dir))
    assert paths.home().is_relative_to(scratch_home)
    data = GameData(data_dir)
    data.item_classes = {
        "Amulet": {"name": "Amulets"},
        "Body Armour": {"name": "Body Armours"},
        "Boots": {"name": "Boots"},
        "Gloves": {"name": "Gloves"},
        "Helmet": {"name": "Helmets"},
        "Wand": {"name": "Wands"},
        "Staff": {"name": "Staves"},
        "Jewel": {"name": "Jewels"},
        "HiddenItem": {"name": "Hidden Items"},
        "Ring": {"name": "Rings"},
    }
    data.bases = {
        name: {"name": name, "item_class": item_class, "domain": "item", "tags": tags}
        for name, item_class, tags in [
            ("Silk Robe", "Body Armour", ["int_armour", "body_armour"]),
            ("Armoured Vest", "Body Armour", ["str_int_armour", "body_armour"]),
            ("Other Silk Robe", "Body Armour", ["int_armour", "body_armour"]),
            ("Woven Shoes", "Boots", ["int_armour", "boots"]),
            ("Silk Hood", "Helmet", ["int_armour", "helmet"]),
            ("Linen Wraps", "Gloves", ["int_armour", "gloves"]),
            ("Armoured Wraps", "Gloves", ["str_int_armour", "gloves"]),
            ("Frigid Wand", "Wand", ["wand"]),
            ("Ashen Staff", "Staff", ["staff"]),
            ("Lapis Amulet", "Amulet", ["amulet"]),
            ("Sapphire", "Jewel", ["intjewel"]),
            ("Random Ring", "HiddenItem", ["default"]),
            ("Ring", "Ring", ["ring"]),
            ("Ruby Ring", "Ring", ["ring"]),
            ("Time-Lost Sapphire", "Jewel", ["int_radius_jewel"]),
            ("Other Sapphire", "Jewel", ["variant_jewel"]),
        ]
    }
    data.mods = {
        "AdditionalMonstersDistractor": {"text": "Map has (1-2) additional random Monsters"},
        "FocusESDistractor": {"text": "(20-100)% increased Energy Shield from Equipped Focus"},
        "ColdSpellDistractor": {"text": "+(1-9) to Level of all Cold Spell Skills"},
        "ConditionalManaDistractor": {"text": "+(20-100) to maximum Mana while you have Energy Shield"},
    }

    def add(key, group, stat_ids, text, level, tags, kind="prefix"):
        data.mods[key] = {
            "domain": "item", "generation_type": kind, "required_level": level,
            "groups": [group], "stats": [{"id": item} for item in stat_ids.split(",")],
            "text": text, "spawn_weights": [{"tag": tag, "weight": weight} for tag, weight in tags],
        }

    add("MovementVelocity4", "MovementVelocity", "base_movement_velocity_+%",
        "25% increased Movement Speed", 46, [("boots", 1)])
    add("MovementVelocity5", "MovementVelocity", "base_movement_velocity_+%",
        "30% increased Movement Speed", 65, [("boots", 1)])
    add("MovementVelocity6", "MovementVelocity", "base_movement_velocity_+%",
        "35% increased Movement Speed", 82, [("boots", 1)])
    add("LocalIncreasedEnergyShield7", "BaseLocalDefences", "local_energy_shield",
        "+(48-60) to maximum [EnergyShield|Energy Shield]", 54, [("int_armour", 1)])
    add("LocalIncreasedEnergyShield11", "BaseLocalDefences", "local_energy_shield",
        "+(91-96) to maximum [EnergyShield|Energy Shield]", 79, [("boots", 0), ("int_armour", 1)])
    add("LocalIncreasedEnergyShieldPercent7_", "DefencesPercent", "local_energy_shield_+%",
        "(92-100)% increased [EnergyShield|Energy Shield]", 65, [("int_armour", 1)])
    add("LocalIncreasedEnergyShieldPercent8", "DefencesPercent", "local_energy_shield_+%",
        "(101-110)% increased [EnergyShield|Energy Shield]", 75, [("body_armour", 1)])
    add("LocalIncreasedArmourAndEnergyShield8", "DefencesPercent", "local_armour_and_energy_shield_+%",
        "(101-110)% increased [Armour|Armour] and [EnergyShield|Energy Shield]", 75, [("str_int_armour", 1)])
    for resource, low in [("Life", 42), ("Mana", 33)]:
        add(f"HybridES{resource}", f"BaseLocalDefencesAnd{resource}",
            f"local_energy_shield_+%,base_maximum_{resource.lower()}",
            f"(39-42)% increased Energy Shield\n+({low}-{low + 7}) to maximum {resource}",
            78, [("boots", 0), ("int_armour", 1)])
        add(f"HybridES{resource}Low", f"BaseLocalDefencesAnd{resource}",
            f"local_energy_shield_+%,base_maximum_{resource.lower()}",
            f"(6-13)% increased Energy Shield\n+(6-10) to maximum {resource}",
            8, [("boots", 0), ("int_armour", 1)])
    add("FlatArmourESLow", "BaseLocalDefences",
        "local_base_physical_damage_reduction_rating,local_energy_shield",
        "+(9-16) to Armour\n+(5-8) to maximum Energy Shield", 1, [("str_int_armour", 1)])
    add("RelativeArmourESLow", "DefencesPercent", "local_armour_and_energy_shield_+%",
        "(15-26)% increased Armour and Energy Shield", 1, [("str_int_armour", 1)])
    add("FlatArmourES", "BaseLocalDefences",
        "local_base_physical_damage_reduction_rating,local_energy_shield",
        "+(80-90) to Armour\n+(40-50) to maximum Energy Shield", 75, [("str_int_armour", 1)])
    add("HybridArmourESLifeLow", "BaseLocalDefencesAndLife",
        "local_armour_and_energy_shield_+%,base_maximum_life",
        "(6-13)% increased Armour and Energy Shield\n+(7-10) to maximum Life",
        8, [("str_int_armour", 1)])
    add("HybridArmourESLife", "BaseLocalDefencesAndLife",
        "local_armour_and_energy_shield_+%,base_maximum_life",
        "(39-42)% increased Armour and Energy Shield\n+(42-49) to maximum Life",
        78, [("str_int_armour", 1)])
    add("EnergyShieldAmulet5", "GlobalEnergyShield", "base_maximum_energy_shield",
        "+(80-89) to maximum [EnergyShield|Energy Shield]", 80, [("amulet", 1)])
    add("EnergyShieldPercentAmulet", "GlobalEnergyShieldPercent", "maximum_energy_shield_+%",
        "(45-50)% increased maximum [EnergyShield|Energy Shield]", 75, [("amulet", 1)])
    add("Mana1", "IncreasedMana", "base_maximum_mana",
        "+(15-19) to maximum Mana", 1, [("wand", 1)])
    add("Mana9", "IncreasedMana", "base_maximum_mana",
        "+(150-164) to maximum Mana", 70, [("wand", 1)])
    add("ManaRegen", "ManaRegeneration", "mana_regeneration_rate_+%",
        "(60-69)% increased Mana Regeneration Rate", 79, [("wand", 1)], "suffix")
    add("JewelleryManaRegen", "ManaRegeneration", "mana_regeneration_rate_+%",
        "(60-69)% increased Mana Regeneration Rate", 79, [("ring", 1), ("amulet", 1)], "suffix")
    add("ManaOnKill", "ManaGainedFromEnemyDeath", "base_mana_gained_on_enemy_death",
        "Gain (18-20) Mana per enemy killed", 70, [("ring", 1)], "suffix")
    add("HybridManaRegen", "HybridManaRegeneration", "base_maximum_mana,mana_regeneration_rate_+%",
        "+(31-45) to maximum Mana\n(29-35)% increased Mana Regeneration Rate", 60, [("wand", 1)])
    add("GlobalSpellGemsLevelWeapon4", "IncreaseSocketedGemLevel", "spell_skill_gem_level_+",
        "+4 to Level of all [Spell|Spell] Skills", 78, [("wand", 1), ("staff", 1)], "suffix")
    add("AmuletSpirit", "Spirit", "base_spirit_from_equipment",
        "+(40-50) to Spirit", 75, [("amulet", 1)])
    add("AmuletSpellLevels", "IncreaseSocketedGemLevel", "spell_skill_gem_level_+",
        "+3 to Level of all [Spell|Spell] Skills", 78, [("amulet", 1)], "suffix")
    add("LightningSpellLevels", "LightningSpellLevels", "lightning_spell_skill_gem_level_+",
        "+4 to Level of all Lightning Spell Skills", 78, [("wand", 1), ("staff", 1)], "suffix")
    add("FireSpellLevels", "FireSpellLevels", "fire_spell_skill_gem_level_+",
        "+4 to Level of all Fire Spell Skills", 78, [("wand", 1), ("staff", 1)], "suffix")
    add("AAA_VariantSpellDamage", "SpellDamage", "spell_damage_+%",
        "(2-3)% increased Spell Damage", 1, [("variant_jewel", 1)])
    add("AAA_RadiusSpellDamage", "SpellDamage", "spell_damage_+%",
        "(1-2)% increased Spell Damage", 1, [("int_radius_jewel", 1)])
    add("JewelSpellDamage", "SpellDamage", "spell_damage_+%",
        "(5-15)% increased Spell Damage", 1, [("intjewel", 1)])
    add("IncreasedLife13", "IncreasedLife", "base_maximum_life",
        "+(150-169) to maximum Life", 81, [("body_armour", 1)])
    add("FireResist9", "FireResistance", "base_fire_damage_resistance_%",
        "+(41-45)% to Fire Resistance", 76, [("body_armour", 1)], "suffix")
    add("Intelligence", "Intelligence", "additional_intelligence",
        "+(40-45) to Intelligence", 70, [("ring", 1), ("amulet", 1), ("gloves", 1)], "suffix")
    add("AllAttributes", "AllAttributes", "additional_all_attributes",
        "+(10-12) to all Attributes", 70, [("ring", 1), ("amulet", 1)], "suffix")
    add("RingMana", "IncreasedMana", "base_maximum_mana",
        "+(165-179) to maximum Mana", 75, [("ring", 1)])
    add("AmuletMana", "IncreasedMana", "base_maximum_mana",
        "+(180-189) to maximum Mana", 82, [("amulet", 1)])
    add("HybridManaAndRegenOverlap", "HybridManaOverlap", "base_maximum_mana,mana_regeneration_rate_+%",
        "+(31-45) to maximum Mana\n(29-35)% increased Mana Regeneration Rate", 60, [("wand", 1)])
    monkeypatch.setattr(search_goals, "game_data", lambda: data)

    # Keep the generic test fixture small while selecting the built-in rules we need to exercise.
    original = search_goals.presets()
    monkeypatch.setattr(search_goals, "presets", lambda: {
        **original, "generic": [
            original["generic"][0],
            {"name": "Defences", "classes": ["Body Armour", "Boots"], "stats": ["local-es-percent"]},
            {"name": "Movement speed", "classes": ["Boots"], "stats": ["movement-speed"]},
        ],
    })
    return search_goals.SearchGoals(data)


def matches(result, *lines):
    """Each quoted term searches independently across the item's displayed lines."""
    for block in re.findall(r'"([^"]+)"', result["regex"]):
        negate = block.startswith("!")
        present = any(re.search(block.removeprefix("!"), line, re.IGNORECASE) for line in lines)
        if present == negate:
            return False
    return True


def test_each_offered_guided_goal_matches_high_tier_repoe_rolls(searches):
    offered = set()
    for slot in searches.guided_classes():
        if slot["id"] in search_goals.COMBINED_SLOTS:
            continue
        for base in slot["bases"] or [{"id": None, "name": ""}]:
            defence = base["id"]
            for goal in searches.guided_options(slot["id"], defence)["goals"]:
                offered.add(goal)
                for strictness in ("top", "good", "any"):
                    result = searches.compile_guided({
                        "item_class": slot["id"], "defence": defence,
                        "goals": [goal], "strictness": strictness,
                    })
                    assert result["length"] > 0
                    if result["length"] > result["limit"]:
                        assert not result["regex"]  # Preserve the guided budget controls.
                        continue
                    assert result["regex"], (slot, base, goal, result["notes"])
                    lines = [f"Item Class: {searches.classes[slot['id']]}"]
                    lines.extend(f"{'Evasion Rating' if label == 'Evasion' else label}: 150"
                                 for label in base["name"].split(" + ") if label)
                    for include in result["includes"]:
                        mod = searches.data.mods[include["tiers"][0]["id"]]
                        for words, numbers in search_goals._translations(mod):
                            lines.append("".join(word + str(high) for word, (_, high)
                                                 in zip(words, numbers)) + words[-1])
                    assert matches(result, *lines), (slot, base, goal, lines)
    assert {"Top defence", "Life + resistances", "Movement speed", "Spell levels", "Mana"} <= offered

    # Spell levels means all, lightning or fire spells; cold stays dark.
    wand = searches.compile_guided({"item_class": "Wand", "goals": ["Spell levels"], "strictness": "any"})
    assert matches(wand, "Item Class: Wands", "+9 to Level of all Spell Skills")
    if any(stat.get("id") == "fire_spell_skill_gem_level_+" for mod in searches.data.mods.values()
           for stat in mod.get("stats", ()) if mod.get("domain") == "item"):
        assert matches(wand, "Item Class: Wands", "+9 to Level of all Fire Spell Skills")
    assert not matches(wand, "Item Class: Wands", "+9 to Level of all Cold Spell Skills")
    if any(stat.get("id") == "lightning_spell_skill_gem_level_+" for mod in searches.data.mods.values()
           for stat in mod.get("stats", ()) if mod.get("domain") == "item"):
        assert matches(wand, "Item Class: Wands", "+9 to Level of all Lightning Spell Skills")

    result = searches.compile_guided({
        "item_class": "Body Armour", "defence": "int_armour",
        "goals": ["Life + resistances"], "strictness": "top",
    })
    scope = ("Item Class: Body Armours", "Energy Shield: 150")
    assert matches(result, *scope, "+169 to maximum Life", "+45% to Fire Resistance")
    assert not matches(result, *scope, "+169 to maximum Life")
    assert not matches(result, *scope, "+45% to Fire Resistance")


@pytest.mark.parametrize("slot", ["Wand", "Staff", "Amulet"])
def test_guided_spell_level_alternatives(searches, slot):
    result = searches.compile_guided({"item_class": slot, "goals": ["Spell levels"], "strictness": "any"})
    assert result["regex"]
    scope = f"Item Class: {searches.classes[slot]}"
    assert matches(result, scope, "+9 to Level of all Spell Skills")
    assert not matches(result, scope, "+9 to Level of all Cold Spell Skills")
    for element in ("Lightning", "Fire"):
        assert matches(result, scope, f"+9 to Level of all {element} Spell Skills") == (slot != "Amulet")


@pytest.mark.parametrize("slot", ["Ring", "Amulet"])
def test_guided_mana_alternatives(searches, slot):
    result = searches.compile_guided({"item_class": slot, "goals": ["Mana"], "strictness": "top"})
    assert result["regex"]
    scope = f"Item Class: {searches.classes[slot]}"
    assert matches(result, scope, "+200 to maximum Mana")
    assert matches(result, scope, "69% increased Mana Regeneration Rate")
    if slot == "Ring":
        assert matches(result, scope, "Gain 20 Mana per enemy killed")
        assert not matches(result, scope, "Gain 17 Mana per enemy killed")
    assert not matches(result, scope, "+20 to maximum Mana")
    assert not matches(result, scope, "59% increased Mana Regeneration Rate")
    assert not matches(result, scope, "+100 to Intelligence")


@pytest.mark.parametrize("slot", ["Ring", "Amulet", "Gloves"])
def test_guided_intelligence(searches, slot):
    defence = "int_armour" if slot == "Gloves" else None
    options = searches.guided_options(slot, defence)
    assert "Intelligence" in options["goals"]
    result = searches.compile_guided({"item_class": slot, "defence": defence,
                                      "goals": ["Intelligence"], "strictness": "top"})
    assert result["regex"]
    scope = [f"Item Class: {searches.classes[slot]}"]
    if defence:
        scope.append("Energy Shield: 150")
    assert matches(result, *scope, "+45 to Intelligence")
    assert not matches(result, *scope, "+39 to Intelligence")
    assert not matches(result, *scope, "+45 to Dexterity")
    if slot != "Gloves":
        assert matches(result, *scope, "+12 to all Attributes")
        assert not matches(result, *scope, "+9 to all Attributes")
    assert all(mod["curated"] for mod in options["mods"]
               if mod["label"] in ("+# to Intelligence", "+# to all Attributes"))


def test_guided_preview_copy_and_back_end_validation(searches, content, monkeypatch):
    directory = searches.path.parent
    directory.mkdir()
    companion = make(directory, content, [])
    copied = []
    monkeypatch.setattr(vendor, "copy_to_clipboard", copied.append)
    with TestClient(server.create_app(companion)) as client:
        root = "/api/searches"
        slots = client.get(root + "/options?guided=1").json()["slots"]
        assert next(slot for slot in slots if slot["id"] == "Wand")["bases"] == []
        assert "Movement speed" in client.get(root + "/options", params={
            "guided": 1, "item_class": "Boots", "defence": "int_armour",
        }).json()["goals"]
        guided = {"item_class": "Boots", "defence": "int_armour", "goals": ["Movement speed"]}
        for strictness, floor in [("top", 35), ("good", 30), ("any", 25)]:
            body = {"guided": {**guided, "strictness": strictness}}
            result = client.post(root + "/preview", json=body).json()
            speed = f"{floor}% increased Movement Speed"
            assert matches(result, "Item Class: Boots", "Energy Shield: 20", speed)
            assert not matches(result, "Item Class: Boots", "Armour: 25", "Energy Shield: 20", speed)
            assert not matches(result, "Item Class: Boots", "Energy Shield: 20",
                               f"{floor - 1}% increased Movement Speed")
        body["guided"]["goals"].append("Top defence")
        result = client.post(root + "/preview", json=body).json()
        assert matches(result, "Item Class: Boots", "Energy Shield: 20",
                       "25% increased Movement Speed", "92% increased Energy Shield", "+60 to maximum Energy Shield")
        assert not matches(result, "Item Class: Boots", "Energy Shield: 20",
                           "25% increased Movement Speed")
        sent = client.post(root + "/copy", json=body).json()
        assert sent["copied"] and copied == [result["regex"]]
        assert sent["lastSent"]["depth"] is None
        assert client.post(root + "/copy", json={"guided": {
            **body["guided"], "defence": "dex_armour",
        }}).status_code == 400
        assert copied == [result["regex"]]
    companion.tracker.close()


def test_guided_per_selector_depth_and_advanced_handoff(searches):
    guided = {"item_class": "Boots", "defence": "int_armour",
              "goals": ["Movement speed", "Top defence"], "strictness": "top"}
    initial = searches.compile_guided(guided)
    speed = next(row for row in initial["requirements"] if row["choices"] == ["MovementVelocity6"])
    result = searches.compile_guided({**guided, "depths": {speed["key"]: 2}})
    scope = ("Item Class: Boots", "Energy Shield: 150")
    assert not matches(initial, *scope, "30% increased Movement Speed", "92% increased Energy Shield", "+60 to maximum Energy Shield")
    assert matches(result, *scope, "30% increased Movement Speed", "92% increased Energy Shield", "+60 to maximum Energy Shield")
    assert not matches(result, *scope, "25% increased Movement Speed", "92% increased Energy Shield", "+60 to maximum Energy Shield")
    assert searches.compile(spec=result["advancedSpec"])["regex"] == result["regex"]


@pytest.mark.parametrize(("slot", "defence", "goal", "items"), [
    ("All armour pieces", "int_armour", "Top defence", [
        ("Body Armours", "Energy Shield: 150", "101% increased Energy Shield", "+91 to maximum Energy Shield", "+49 to maximum Life"),
        ("Boots", "Energy Shield: 150", "92% increased Energy Shield", "+60 to maximum Energy Shield", "+49 to maximum Life"),
    ]),
    ("Ring + Amulet", None, None, [
        ("Rings", "+165 to maximum Mana"),
        ("Amulets", "+180 to maximum Mana"),
    ]),
])
def test_guided_combined_slot_rolls(searches, slot, defence, goal, items):
    options = searches.guided_options(slot, defence)
    mana = [mod["id"] for mod in options["mods"] if mod["label"] == "+# to maximum Mana"]
    result = searches.compile_guided({"item_class": slot, "defence": defence, "strictness": "top",
                                      "goals": [goal] if goal else [], "added": [] if goal else mana})
    assert 0 < result["length"] <= result["limit"]
    assert "Movement speed" not in options["goals"]
    for item_class, *lines in items:
        assert matches(result, f"Item Class: {item_class}", *lines)
    assert not matches(result, "Item Class: Wands", *items[0][1:])
    assert searches.compile(spec=result["advancedSpec"])["regex"] == result["regex"]


def test_guided_examples_follow_real_tiers_and_defence_exclusions(searches):
    result = searches.compile_guided({"item_class": "Boots", "defence": "int_armour",
                                      "goals": ["Movement speed"], "strictness": "good"})
    example, = result["examples"]
    assert example["name"] == "Woven Shoes"
    assert matches(result, *example["scope"], *example["mods"])
    assert "25% increased Movement Speed" in example["alternatives"][0]
    assert not matches(result, *example["scope"], "25% increased Movement Speed")
    assert not matches(result, *example["scope"], "Armour: 150", *example["mods"])


@pytest.mark.parametrize(("slot", "name"), [
    ("Boots", "Woven Shoes"), ("Gloves", "Linen Wraps"), ("Body Armour", "Silk Robe"),
])
def test_guided_examples_check_base_properties_and_class(searches, slot, name):
    # A broadly tagged base must not present evasion as an ES example.
    wrong = {"name": "Evasion base", "item_class": slot, "domain": "item",
             "tags": ["int_armour"], "properties": {"evasion": {"min": 20, "max": 20}}}
    searches.data.bases = {"Wrong": wrong, **searches.data.bases}
    result = searches.compile_guided({"item_class": slot, "defence": "int_armour",
                                      "goals": ["Top defence"], "strictness": "any"})
    example, = result["examples"]
    assert example["name"] == name
    assert example["scope"] == [f"Item Class: {searches.classes[slot]}", "Energy Shield: 150"]
    assert matches(result, *example["scope"], *example["mods"])


def test_save_update_and_copy_guided_preset(searches, content, monkeypatch):
    directory = searches.path.parent
    directory.mkdir()
    companion = make(directory, content, [])
    copied = []
    monkeypatch.setattr(vendor, "copy_to_clipboard", copied.append)
    guided = {"item_class": "Boots", "defence": "int_armour",
              "goals": ["Movement speed"], "strictness": "top"}
    with TestClient(server.create_app(companion)) as client:
        root = "/api/searches"
        saved = client.post(root + "/save", json={"name": "My boots", "guided": guided}).json()
        key = saved["selected"]
        entry = next(row for row in client.get(root).json()["goals"] if row["id"] == key)
        assert entry["guided"]["strictness"] == "top"
        body = {"name": "My boots", "goal": key, "guided": {**guided, "strictness": "good"}}
        assert client.post(root + "/save", json=body).json()["selected"] == key
        result = client.post(root + "/copy", json={"goal": key}).json()
        assert result["lastSent"]["name"] == "My boots"
        assert copied == [result["regex"]]
        assert matches(result, "Item Class: Boots", "Energy Shield: 150", "30% increased Movement Speed")
    companion.tracker.close()


def test_tiers_use_item_level_spawn_weights_and_global_depth(searches):
    spec = {"item_class": "Boots", "stats": ["MovementVelocity", "local-es"]}
    default = searches.compile(spec=spec)
    assert default["depth"] == 2
    assert matches(default, "Item Class: Boots", "30% increased Movement Speed", "+48 to maximum Energy Shield")
    assert matches(default, "Item Class: Boots", "35% increased Movement Speed", "+60 to maximum Energy Shield")
    assert not matches(default, "Item Class: Boots", "25% increased Movement Speed", "+48 to maximum Energy Shield")
    assert matches(default, "Item Class: Boots", "35% increased Movement Speed", "+91 to maximum Energy Shield")
    assert default["includes"][1]["tiers"][0]["id"] == "LocalIncreasedEnergyShield7"
    searches.set_depth(1)
    strict = searches.compile(spec=spec)
    assert strict["depth"] == 1
    assert not matches(strict, "Item Class: Boots", "30% increased Movement Speed", "+48 to maximum Energy Shield")
    assert matches(strict, "Item Class: Boots", "35% increased Movement Speed", "+48 to maximum Energy Shield")
    at_81 = searches.compile(spec={**spec, "item_level": 81})
    assert matches(at_81, "Item Class: Boots", "30% increased Movement Speed", "+48 to maximum Energy Shield")
    pinned = searches.compile(spec={**spec, "depth": 3})
    assert matches(pinned, "Item Class: Boots", "25% increased Movement Speed", "+48 to maximum Energy Shield")


def test_es_requires_full_local_lines_and_right_base(searches):
    result = searches.compile(spec={"item_class": "Body Armour", "base": "Silk Robe",
                                    "stats": ["local-es-percent", "local-es"], "depth": 1})
    scope = ("Item Class: Body Armours", "Silk Robe")
    assert matches(result, *scope, "101% increased Energy Shield", "+91 to maximum Energy Shield")
    assert matches(result, *scope, "143% increased Energy Shield", "+120 to maximum Energy Shield")
    assert matches(result, scope[0], "Resplendent Silk Robe of the Seal",
                   "101% increased Energy Shield", "+91 to maximum Energy Shield")
    assert not matches(result, scope[0], "Other Silk Robe of the Seal",
                       "101% increased Energy Shield", "+91 to maximum Energy Shield")
    assert not matches(result, *scope, "101% increased Armour and Energy Shield", "+91 to maximum Energy Shield")
    assert not matches(result, *scope, "101% increased maximum Energy Shield", "+91 to maximum Energy Shield")
    assert not matches(result, *scope, "101% increased Energy Shield from Equipped Focus", "+91 to maximum Energy Shield")
    assert not matches(result, *scope, "101% increased Energy Shield", "+90 to maximum Energy Shield")
    assert not matches(result, "Item Class: Amulets", "101% increased Energy Shield", "+91 to maximum Energy Shield")
    assert not matches(result, "Item Class: Body Armours", "Armoured Vest",
                       "101% increased Energy Shield", "+91 to maximum Energy Shield")
    with pytest.raises(ValueError, match="several modifier families"):
        searches.compile(spec={"item_class": "Body Armour", "stats": ["DefencesPercent"]})


@pytest.mark.parametrize("resource,amount", [("Life", 49), ("Mana", 39)])
def test_top_defence_helmet_requires_flat_relative_and_hybrid(searches, resource, amount):
    result = searches.compile_guided({"item_class": "Helmet", "defence": "int_armour",
                                      "goals": ["Top defence"], "strictness": "any"})
    scope = ("Item Class: Helmets", "Energy Shield: 150")
    # A pure Life/Mana prefix also meets the visible mixed-affix requirement.
    assert matches(result, *scope, "+96 to maximum Energy Shield",
                   "142% increased Energy Shield", f"+{amount + 100} to maximum {resource}")
    assert any("mixed affix requirement is also met" in note for note in result["notes"])
    prefixes = ("+96 to maximum Energy Shield", "142% increased Energy Shield",
                f"+{amount} to maximum {resource}")
    assert result["regex"] and result["length"] <= result["limit"]
    assert matches(result, *scope, *prefixes)
    for missing in range(3):
        assert not matches(result, *scope, *(line for i, line in enumerate(prefixes) if i != missing))
    assert searches.compile(spec=result["advancedSpec"])["regex"] == result["regex"]
    hybrid = next(row for row in result["requirements"] if len(row["choices"]) == 2)
    assert {mod["stat"] for mod in hybrid["mods"]} == {"HybridESLife", "HybridESMana"}
    assert all(mod["curated"] for mod in searches.guided_options("Helmet", "int_armour")["mods"]
               if mod["id"] in {"HybridESLife", "HybridESMana", "LocalIncreasedEnergyShield11"})
    looser = searches.compile_guided({"item_class": "Helmet", "defence": "int_armour",
                                      "goals": ["Top defence"], "strictness": "top",
                                      "depths": {hybrid["key"]: None}})
    assert looser["regex"]


def test_amulet_spirit_and_spell_levels_is_first_and_requires_both(searches):
    options = searches.guided_options("Amulet", None)
    assert options["goals"][0] == "Spirit + spell levels"
    result = searches.compile_guided({"item_class": "Amulet", "goals": ["Spirit + spell levels"],
                                      "strictness": "top"})
    assert result["regex"]
    assert matches(result, "Item Class: Amulets", "+50 to Spirit", "+3 to Level of all Spell Skills")
    assert not matches(result, "Item Class: Amulets", "+50 to Spirit")
    assert not matches(result, "Item Class: Amulets", "+3 to Level of all Spell Skills")
    assert search_goals.presets()["goals"]["amulet"]["stats"][:2] == ["spirit", "spell-levels"]


@pytest.mark.parametrize("line, wanted", [
    ("30% increased Movement Speed", True),
    ("35% increased Movement Speed", True),
    ("25% increased Movement Speed", False),
    ("88% more Spell Damage", True),
    ("91% more Spell Fire Damage", True),
    ("77% more Spell Damage", False),
    ("95% increased Spell Damage", False),
    ("+3 to Level of all Spell Skills", True),
    ("+4 to Level of all Spell Skills", True),
    ("+3 to Level of all Minion Skills", True),
    ("+2 to Level of all Spell Skills", False),
    ("+13 to Level of all Spell Skills", False),
])
def test_sell_candidates_is_a_fixed_search_for_one_good_roll(searches, line, wanted):
    result = searches.compile("sell-candidates")
    assert result["name"] == "Mapping · sell candidates"
    assert result["length"] <= result["limit"]
    assert matches(result, "Item Class: Staves", line) is wanted
    assert "sell-candidates" in {goal["id"] for goal in searches.listing()["goals"]}


def test_top_defence_boots_need_speed_flat_and_relative(searches):
    result = searches.compile_guided({"item_class": "Boots", "defence": "int_armour",
                                      "goals": ["Top defence"], "strictness": "top"})
    scope = ("Item Class: Boots", "Energy Shield: 150")
    prefixes = ("35% increased Movement Speed", "+60 to maximum Energy Shield",
                "100% increased Energy Shield")
    assert result["regex"] and result["length"] <= result["limit"]
    assert matches(result, *scope, *prefixes)
    for missing in range(3):
        assert not matches(result, *scope, *(line for i, line in enumerate(prefixes) if i != missing))


@pytest.mark.parametrize("strictness", ["top", "any"])
def test_mid_defence_needs_two_of_flat_relative_and_mixed(searches, strictness):
    assert "Mid defence" in searches.guided_options("Helmet", "int_armour")["goals"]
    result = searches.compile_guided({"item_class": "Helmet", "defence": "int_armour",
                                      "goals": ["Mid defence"], "strictness": strictness})
    assert result["regex"] and result["length"] <= result["limit"]
    scope = ("Item Class: Helmets", "Energy Shield: 150")
    flat, percent = "+96 to maximum Energy Shield", "142% increased Energy Shield"
    life, mana = "+49 to maximum Life", "+39 to maximum Mana"
    # Flat + relative, relative + mixed, flat + mixed (whose % line is visible).
    for lines in ((flat, percent), (percent, life), (percent, mana), (flat, percent, life)):
        assert matches(result, *scope, *lines), lines
    for lines in ((flat,), (percent,), (life,), (flat, life)):
        assert not matches(result, *scope, *lines), lines
    assert matches(result, *scope, "+96(89-97) to maximum Energy Shield", "142(131-145)% increased Energy Shield")
    assert any("weaker pure percentage roll" in note for note in result["notes"])
    assert searches.compile(spec=result["advancedSpec"])["regex"] == result["regex"]


def test_mid_defence_boots_need_speed_and_one_defence(searches):
    result = searches.compile_guided({"item_class": "Boots", "defence": "int_armour",
                                      "goals": ["Mid defence"], "strictness": "top"})
    scope = ("Item Class: Boots", "Energy Shield: 150")
    speed, flat, percent = ("35% increased Movement Speed", "+60 to maximum Energy Shield",
                            "100% increased Energy Shield")
    assert result["regex"]
    assert matches(result, *scope, speed, flat)
    assert matches(result, *scope, speed, percent)
    assert not matches(result, *scope, flat, percent)
    assert not matches(result, *scope, speed)


def test_mid_defence_not_offered_for_two_line_flat_affix(searches):
    assert "Mid defence" not in searches.guided_options("Gloves", "str_int_armour")["goals"]


def test_top_defence_hybrid_base_uses_exact_stat_sets(searches):
    result = searches.compile_guided({"item_class": "Gloves", "defence": "str_int_armour",
                                      "goals": ["Top defence"], "strictness": "any"})
    scope = ("Item Class: Gloves", "Armour: 150", "Energy Shield: 150")
    prefixes = ("+90 to Armour", "+50 to maximum Energy Shield",
                "152% increased Armour and Energy Shield", "+49 to maximum Life")
    assert result["regex"] and result["length"] <= result["limit"]
    assert matches(result, *scope, *prefixes)
    assert not matches(result, *scope, *prefixes[:-1])
    assert {mod["stat"] for mod in result["includes"]} == {
        "FlatArmourES", "LocalIncreasedArmourAndEnergyShield8", "HybridArmourESLife"}
    pure = searches.compile(spec={"item_class": "Helmet", "stats": ["local-es-percent"], "depth": 1})
    assert {mod["tiers"][0]["id"] for mod in pure["includes"]} == {"LocalIncreasedEnergyShieldPercent7_"}
    assert not matches(pure, "Item Class: Helmets", "42% increased Energy Shield")


def test_flat_mana_exclusion_ignores_tier_and_other_mana_mods(searches):
    result = searches.compile(spec={
        "item_class": "Wand", "stats": ["spell-levels"], "exclude": ["flat-mana"],
    })
    assert '"!' in result["regex"]
    assert result["excludes"] == ["flat-mana"]
    wand = ("Item Class: Wands", "+4 to Level of all Spell Skills")
    for bad in ("+15 to maximum Mana", "+164 to maximum Mana"):
        assert not matches(result, *wand, bad)
    for wanted in ("8% increased maximum Mana", "60% increased Mana Regeneration Rate",
                   "+25 to maximum Mana while you have Energy Shield", "+40 to maximum Life"):
        assert matches(result, *wand, wanted)
    result = searches.compile(spec={
        "item_class": "Wand", "stats": ["spell-levels"], "exclude": ["flat-mana", "ManaRegen"],
    })
    assert result["regex"].count('"!') == 1
    assert not matches(result, *wand, "60% increased Mana Regeneration Rate")
    assert not matches(result, *wand, "+164 to maximum Mana")


def test_generic_loot_matches_magic_and_each_rule(searches):
    # The mapping keep search is the default; generic loot stays one tap away.
    assert searches.listing()["selected"] == "mapping-keep"
    assert searches.listing()["goals"][0]["id"] == "generic-loot"
    searches.select("generic-loot")
    assert searches.listing()["selected"] == "generic-loot"
    searches.set_depth(1)
    result = searches.compile()
    assert result["length"] <= 250
    assert matches(result, "Rarity: Magic", "35% increased Movement Speed")
    assert matches(result, "Rarity: Magic", "143% increased Energy Shield")
    # The search reads rolled values with their tier range.
    assert matches(result, "Rarity: Magic", "143(130-145)% increased Energy Shield")
    assert not matches(result, "101(91-104)% increased maximum Energy Shield")
    assert matches(result, "Rarity: Rare", "+4 to Level of all Spell Skills")
    assert matches(result, "Item Class: Wands", "+4 to Level of all Lightning Spell Skills")
    assert matches(result, "Item Class: Wands", "+4 to Level of all Fire Spell Skills")
    assert not matches(result, "Item Class: Wands", "+4 to Level of all Cold Spell Skills")
    assert not matches(result, "Item Class: Wands", "+1 to Level of all Spell Skills")
    assert not matches(result, "30% increased Movement Speed")
    assert not matches(result, "101% increased Armour and Energy Shield")
    assert not matches(result, "101% increased maximum Energy Shield")


def test_over_limit_drops_lowest_priority_requirements_only(searches, monkeypatch):
    monkeypatch.setattr(vendor, "SEARCH_LIMIT", 105)
    result = searches.compile(spec={
        "item_class": "Wand",
        "stats": ["spell-levels", "mana-regeneration"],
        "exclude": ["flat-mana"],
    })
    assert result["length"] <= 105
    assert result["excludes"] == ["flat-mana"]
    assert [entry["stat"] for entry in result["includes"]] == ["spell-levels"]
    assert any("Left out mana-regeneration" in note for note in result["notes"])
    monkeypatch.setattr(vendor, "SEARCH_LIMIT", 10)
    with pytest.raises(ValueError, match="exclusions and item scope"):
        searches.compile(spec={"item_class": "Wand", "exclude": ["flat-mana"]})


def test_exclusion_fails_when_no_safe_pattern_exists(searches):
    for selector in ("HybridManaRegen", "nonexistent"):
        with pytest.raises(ValueError, match=f"Cannot exclude {selector}"):
            searches.compile(spec={
                "item_class": "Wand", "stats": ["spell-levels"], "exclude": [selector],
            })


@pytest.mark.parametrize("lower", [0, 1, 9, 30, 48, 99, 105, 299, 998, 1022])
def test_integer_minimum(lower):
    check = re.compile(search_goals._minimum(Decimal(lower))).fullmatch
    assert all(bool(check(str(n))) == (lower <= n) for n in range(1100))
    assert check("100000")


def test_decimal_minimum():
    check = re.compile(search_goals._minimum(Decimal("8.15"))).fullmatch
    assert all(check(value) for value in ("8.15", "8.151", "8.2", "8.99", "9", "9.10", "89"))
    assert all(not check(value) for value in ("8.1", "8.14", "8", "7.999"))


def test_catalysed_roll_and_jewel_tier_tie(searches):
    result = searches.compile(spec={"item_class": "Amulet", "stats": ["flat-mana"]})
    assert matches(result, "Item Class: Amulets", "+226 to maximum Mana")
    assert not matches(result, "Item Class: Amulets", "+179 to maximum Mana")
    assert "HiddenItem" not in searches.classes
    spec = {"item_class": "Jewel", "stats": ["spell-damage"], "depth": 1}
    standard = searches.compile(spec=spec)
    assert standard["includes"][0]["tiers"][0]["id"] == "JewelSpellDamage"
    assert not matches(standard, "Item Class: Jewels", "2% increased Spell Damage")
    radius = searches.compile(spec={**spec, "base": "Time-Lost Sapphire"})
    assert matches(radius, "Item Class: Jewels", "Time-Lost Sapphire", "2% increased Spell Damage")


def test_generic_ring_base_uses_exact_line(searches):
    result = searches.compile(spec={"item_class": "Ring", "base": "Ring", "stats": ["flat-mana"]})
    assert result["regex"] and result["length"] < 250
    assert matches(result, "Item Class: Rings", "Ring", "+200 to maximum Mana")
    assert not matches(result, "Item Class: Rings", "Ruby Ring", "+200 to maximum Mana")


def test_corrupt_settings_and_custom_goal_limit(searches, monkeypatch):
    searches.path.parent.mkdir()
    searches.path.write_text('{"depth": "bad", "goals": {"broken": 5}, "selected": []}')
    assert searches.listing()["selected"] == search_goals.DEFAULT_GOAL
    assert searches.listing()["depth"] == 2
    searches.path.write_text("{")
    spec = {"item_class": "Boots", "stats": ["movement-speed"]}
    key = searches.save_goal("Boots one", spec)["selected"]
    monkeypatch.setattr(search_goals, "CUSTOM_GOAL_LIMIT", 1)
    with pytest.raises(ValueError, match="Delete one"):
        searches.save_goal("Boots two", spec)
    assert searches.delete_goal(key)["selected"] == search_goals.DEFAULT_GOAL
    assert key not in [entry["id"] for entry in searches.listing()["goals"]]


def test_cli_and_mcp_share_persisted_goals(searches, monkeypatch, capsys):
    result = searches.save_goal("ES boots", {"item_class": "Boots", "stats": ["movement-speed"], "depth": 3})
    key = result["selected"]
    copied = []
    monkeypatch.setattr(vendor, "copy_to_clipboard", copied.append)
    assert cli.main(["search", key, "--json", "--copy"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["depth"] == 3 and output["copied"]
    assert copied == [output["regex"]]
    assert mcp_server.search_goal_regex(goal=key)["regex"] == output["regex"]
    assert mcp_server.list_search_goals()["selected"] == key
    searches.set_depth(1)
    assert searches.compile()["depth"] == 3


def test_campaign_and_hideout_copy_current_mapping_choice(searches, content, monkeypatch):
    copied, observed = Queue(), Queue()
    now = 100.0
    monkeypatch.setenv("POE2AGENT_VENDOR_AUTO_COPY", "1")
    monkeypatch.setattr(vendor, "copy_to_clipboard", copied.put)
    monkeypatch.setattr(server, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(server, "monotonic", lambda: now)
    directory = searches.path.parent
    directory.mkdir()
    companion = make(directory, content, [zone(0, "G1_1", 1), info(1, ": Hero (Sorceress) is now level 65")])
    last_area = None

    def observe():
        nonlocal last_area
        state = companion.state()
        if state["area"] != last_area:
            last_area = state["area"]
            observed.put(state)

    monkeypatch.setattr(companion, "broadcast", observe)
    with TestClient(server.create_app(companion)) as client:
        assert copied.get(timeout=3) == vendor.vendor_regex(65)
        append(directory, zone(2, "G3_1", 40))
        assert not observed.get(timeout=3)["mapping"]
        append(directory, zone(3, "MapTest", 65))
        assert observed.get(timeout=3)["mapping"]
        assert copied.empty()
        now += 4
        append(directory, zone(4, "HideoutCoastal", 60))
        assert "vendorSearch" not in observed.get(timeout=3)
        assert copied.get(timeout=3) == searches.compile("mapping-keep")["regex"]

        root = "/api/searches"
        assert client.post(root + "/copy").status_code == 415
        assert client.post(root + "/depth", json={"depth": 1}).json()["depth"] == 1
        options = client.get(root + "/options", params={"item_class": "Boots", "item_level": 82, "base": ""}).json()
        move = next(entry["id"] for entry in options["mods"] if "Movement Speed" in entry["label"])
        saved = client.post(root + "/save", json={"name": "Fast boots", "spec": {
            "item_class": "Boots", "base": "Woven Shoes", "stats": [move],
        }}).json()
        selected = saved["selected"]
        assert client.get(root).json()["selected"] == selected
        result = client.post(root + "/preview", json={"goal": selected}).json()
        assert result["depth"] == 1
        assert matches(result, "Item Class: Boots", "Woven Shoes", "35% increased Movement Speed")
        assert not matches(result, "Item Class: Boots", "Woven Shoes", "30% increased Movement Speed")
        assert copied.empty()
        sent = client.post(root + "/copy", json={"goal": selected}).json()
        assert sent["copied"] and sent["lastSent"] == {"name": "Fast boots", "depth": 1}
        assert copied.get(timeout=3) == result["regex"]
        assert client.post(root + "/depth", json={"depth": 2}).json()["depth"] == 2
        assert client.get("/api/state").json()["lastSearchSent"] == sent["lastSent"]
        with monkeypatch.context() as failed:
            failed.setattr(vendor, "copy_to_clipboard", lambda _: "Clipboard unavailable")
            assert client.post(root + "/copy", json={"goal": "generic-loot"}).status_code == 503
        assert client.get("/api/state").json()["lastSearchSent"] == sent["lastSent"]
        assert client.post(root + "/depth", json={"depth": 1}).status_code == 200

        append(directory, zone(5, "MapTest", 65))
        assert observed.get(timeout=3)["mapping"]
        now += 4
        append(directory, zone(6, "HideoutCoastal", 60))
        assert observed.get(timeout=3)["mapping"]
        assert copied.get(timeout=3) == result["regex"]
        # An existing campaign alt can load into a field zone without a new Riverbank entry.
        append(directory, zone(7, "G2_1", 18))
        assert not observed.get(timeout=3)["mapping"]
        now += 4
        append(directory, zone(8, "HideoutForest", 60))
        assert not observed.get(timeout=3)["mapping"]
        assert copied.get(timeout=3) == vendor.vendor_regex(65)
        append(directory, zone(9, "G1_1", 1))
        assert not observed.get(timeout=3)["mapping"]
        assert copied.get(timeout=3) == vendor.vendor_regex(1)
    companion.tracker.close()
