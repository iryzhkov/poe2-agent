"""Exercise setup against the same scratch stores and guards as the filter manager."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
from threading import Event
from types import SimpleNamespace

import pytest

from poe2agent import loot_policy, loot_policy_styles, mapping_mods, paths, vendor, vendor_targets
from poe2agent.companion import filter_preview, filter_setup
from poe2agent.companion.filter_manager import FilterManager
from poe2agent.filter_store import FilterStore, PlanCompiler, PlanStore, new_plan, rule_block
from poe2agent.filters import Filter, FilterItem, evaluate
from poe2agent.item_check import search_matches

from test_filter_manager import API, PIN, create, desk, post, preview  # noqa: F401
from test_filters import game, ladder, store  # noqa: F401


def test_campaign_setup_explains_missing_area_data(desk, monkeypatch):
    client, companion = desk

    def missing_ladder():
        raise FileNotFoundError("/missing/WorldAreas.lua")

    monkeypatch.setattr(companion.filter_stage, "ladder", missing_ladder)
    response = client.get(API + "setup/campaign")
    assert response.status_code == 422
    assert response.json()["error"] == "Campaign area data is missing. Run poe2 data update, then reopen setup."


def test_campaign_setup_prefers_neversink_campaign_as_its_automatic_base(desk):
    client, _ = desk
    folder = paths.filter_dir()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "NeverSink A Mapping.filter").write_text("Show\n", encoding="utf-8")
    (folder / "NeverSink Campaign.filter").write_text("Show\n", encoding="utf-8")
    body = {"mode": "campaign-setup", "newName": "Automatic base", "document": {"campaign": {}}}
    report, apply = preview(client, body)
    assert report["profiles"][0]["coverage"]["base"] == "NeverSink Campaign"
    saved = post(client, "apply", apply)
    assert saved.status_code == 200
    assert saved.json()["createdProfile"]["name"] == "Automatic base"
    assert saved.json()["createdProfile"]["compiledAt"]
    assert saved.json()["inGame"] == "Select Automatic base in Options → Game → Item Filter."
    assert client.get(API + "profiles").json()["profiles"][0]["name"] == "Automatic base"
    assert PlanStore().get("Automatic base")["base"] == "NeverSink Campaign"


def test_campaign_setup_copies_loaded_gear_and_applies_through_guards(desk, monkeypatch):
    client, companion = desk
    equipped = [
        {"slot": "Weapon 1", "base": "Bone Wand"},
        {"slot": "Weapon 2", "base": "Twig Focus"},
        {"slot": "Body Armour", "base": "Rusted Cuirass"},
    ]
    current = paths.state_dir() / "current.xml"
    current.parent.mkdir(parents=True)
    current.write_text('<PathOfBuilding buildName="Campaign fixture"/>')

    reads = []

    def items(session, command):
        reads.append(command)
        assert command == "items"
        assert session.state_file == current
        return {"items": equipped}

    monkeypatch.setattr(filter_setup.Session, "call", items)
    options = client.get(API + "setup/campaign").json()
    assert options["profile"] is None
    assert options["build"] is None and options["buildPending"]
    prefill = client.get(API + "setup/campaign/build")
    assert prefill.status_code == 200
    options = client.get(API + "setup/campaign").json()
    assert not options["buildPending"] and prefill.json()["build"] == options["build"]
    assert reads == ["items"]
    assert client.get(API + "setup/campaign/build").json() == prefill.json()
    assert reads == ["items"]
    current.write_text('<PathOfBuilding buildName="Other campaign fixture"/>')
    assert client.get(API + "setup/campaign").json()["buildPending"]
    assert client.get(API + "setup/campaign/build").json() == prefill.json()
    assert reads == ["items", "items"]
    (paths.repoe_dir() / "version.json").write_text("{}")
    assert client.get(API + "setup/campaign").json()["buildPending"]
    assert client.get(API + "setup/campaign/build").json() == prefill.json()
    assert reads == ["items", "items", "items"]
    assert options["build"] == {"weapons": ["Wands"], "offhand": ["Foci"], "defences": ["armour"],
                                "unresolvedWeapons": []}
    campaign = {key: options["build"][key] for key in ("weapons", "offhand")}
    campaign.update(defence=[{"allow": options["build"]["defences"]}],
                    rares={"before_action": "show", "from": "act:2", "action": "minimal"})
    body = {"mode": "campaign-setup", "newName": "Fixture campaign", "document": {"campaign": campaign}}
    invalid = post(client, "preview", {**body, "newName": "../outside"}, {}).json()
    assert invalid["fields"][0]["path"] == ["newName"]
    report, apply = preview(client, body)
    assert report["profiles"][0]["bands"][0]["label"] == "Act 1"
    assert any(band["label"] == "Act 2" for band in report["profiles"][0]["bands"])
    assert all("Waystone" not in band["label"] for band in report["profiles"][0]["bands"])
    assert PlanStore().all() == []
    assert post(client, "apply", apply, {}).status_code == 401
    assert post(client, "apply", apply, {**PIN, "Origin": "https://foreign.example"}).status_code == 403
    assert not FilterStore()._local(body["newName"]).exists()
    current.unlink()
    assert post(client, "apply", apply).status_code == 200
    stored = PlanStore().get(body["newName"])
    assert stored["policy"] == body["document"]
    compiled = FilterStore().load(body["newName"])
    rare = FilterItem("Rings", "Iron Ring", rarity="Rare", area_level=5)
    assert evaluate(compiled, rare)["visibility"] == "Show"
    rare.area_level = 25
    assert evaluate(compiled, rare)["visibility"] == "Show"

    monkeypatch.setattr(companion.filter_stage, "loaded", lambda *_: {"filter": body["newName"], "time": 1})
    options = client.get(API + "setup/campaign").json()
    assert options["build"] is None and options["profile"] == body["newName"]
    assert options["policy"] == stored["policy"]
    changed = deepcopy(stored["policy"])
    changed["campaign"]["rares"]["action"] = "hide"
    update = {"mode": "campaign-setup", "profile": body["newName"], "document": changed}
    missing = post(client, "preview", update, {})
    assert missing.status_code == 409 and missing.json()["code"] == "stale-base"
    clash = post(client, "preview", body, {})
    assert clash.status_code == 422 and "code" not in clash.json()
    assert clash.json()["fields"] == [{"path": ["newName"], "message": "That name is already in use."}]
    _, apply = preview(client, {**update, "baseDocument": stored["policy"]})
    assert post(client, "apply", apply).status_code == 200
    assert evaluate(FilterStore().load(body["newName"]), rare)["visibility"] == "Show"


@pytest.mark.parametrize("weapons, bases, expected", [
    (["Iron Greatsword"], {"Iron Greatsword": "Two Hand Swords"}, (["Two Hand Swords"], [], [])),
    (["Shortbow", "Piercing Quiver"], {"Shortbow": "Bows", "Piercing Quiver": "Quivers"}, (["Bows"], ["Quivers"], [])),
    (["Unknown Edge"], {}, ([], [], ["Unknown Edge"])),
])
def test_build_defaults_resolves_equipped_weapon_bases(monkeypatch, tmp_path, weapons, bases, expected):
    class Game:
        def base(self, name):
            return {"itemClass": bases[name]} if name in bases else None

    state = tmp_path / "current.xml"
    state.touch()
    class BuildSession:
        state_file = state

        def call(self, command):
            assert command == "items"
            return {"items": [
                {"slot": f"Weapon {index}", "base": name} for index, name in enumerate(weapons, start=1)
            ]}

        def close(self):
            pass

    monkeypatch.setattr(filter_setup, "Session", lambda **_: BuildSession())
    result = filter_setup.build_defaults(Game())
    assert tuple(result[key] for key in ("weapons", "offhand", "unresolvedWeapons")) == expected


def test_mapping_setup_can_preview_again_with_current_shared_document(desk, monkeypatch):
    client, companion = desk
    original = create(client, "Mapper", preset="mapping")["policy"]
    monkeypatch.setattr(companion.filter_stage, "loaded", lambda *_: {"filter": "Mapper", "time": 1})
    options = client.get(API + "setup/mapping").json()
    draft = deepcopy(options["shared"])
    draft["mapping"]["waystones"] = {"relative_to_current": -2}
    body = {"mode": "mapping-setup", "profile": "Mapper", "baseProfile": original,
            "baseDocument": options["shared"], "document": draft}
    latest = deepcopy(options["shared"])
    latest["mapping"]["tablets"] = {"rarities": ["Rare"]}
    PlanStore().replace_shared_policy(latest)

    stale = post(client, "preview", body, {})
    assert stale.status_code == 409 and stale.json()["code"] == "stale-base"
    options = client.get(API + "setup/mapping").json()
    rebased = deepcopy(options["shared"])
    rebased["mapping"]["waystones"] = draft["mapping"]["waystones"]
    report, apply = preview(client, {**body, "baseDocument": options["shared"], "document": rebased})
    assert report["keepSearch"]["cards"]
    assert post(client, "apply", apply).status_code == 200
    assert PlanStore().shared_policy() == rebased
    assert PlanStore().get("Mapper")["policy"] == original


@pytest.mark.parametrize("weapons, spell, attack", [
    ([], False, False), (["Wands"], True, False), (["Bows"], False, True),
    (["Sceptres", "Bows"], True, True),
])
def test_campaign_filter_and_vendor_weapon_families(weapons, spell, attack, game, monkeypatch):
    class Game:
        dir = game.dir
        class_names = {"Wands", "Sceptres", "Bows"}

    spell_names = ("of the Mage", "of Snow", "of Sparks", "of Coals", "of Anarchy", "of Agony")
    affixes = {
        "Wands": [(family, name, 2) for family, name in zip(loot_policy.SPELL_AFFIXES, spell_names)],
        "Sceptres": [("local_spirit_+%", "Lord's", 1)],
        "Bows": [(loot_policy.ATTACK_PHYSICAL_AFFIXES[0], "Bloodthirsty", 46),
                 (loot_policy.ATTACK_PHYSICAL_AFFIXES[0], "Vicious", 33),
                 (loot_policy.ATTACK_PHYSICAL_AFFIXES[1], "Gleaming", 46),
                 ("projectile-levels", "of the Fletcher", 18)],
    }
    monkeypatch.setattr(loot_policy.stash_rules, "class_pool", lambda *_: {})
    monkeypatch.setattr(loot_policy.stash_rules, "top_tiers", lambda _, cls, *args, **kw: [
        SimpleNamespace(family=family, name=name, required_level=level)
        for family, name, level in affixes[cls]
    ])
    rules = loot_policy.campaign_weapon_rules({"weapons": weapons}, Game())
    compiled = Filter(blocks=[rule_block(rule, rule["from"], rule["to"]) for rule in rules])
    for cls, data in affixes.items():
        expected = spell if cls in ("Wands", "Sceptres") else attack
        for _, name, _ in data:
            item = FilterItem(cls, "Sample", rarity="Magic", area_level=50,
                              identified=True, explicit_mods=[name])
            assert (evaluate(compiled, item)["block"] is not None) == (expected and name != "Vicious")
            item.identified = False
            assert evaluate(compiled, item)["block"] is None
            item.identified = True
            item.area_level = loot_policy.MAPS_AREA_LEVEL
            assert evaluate(compiled, item)["block"] is None

    families = vendor_targets.weapon_families(weapons)
    view = vendor_targets.view(50, families=families)
    regex = view["cards"][0]["regex"]
    assert len(regex) <= 250
    for text in ("Iron Ring", "Amber Amulet", "Abyssal Signet", "Veridical Chain",
                 "15% increased Movement Speed"):
        assert search_matches(regex, [text])
    # Spell damage is an Act 1 term of the campaign search; level 50 is long past it.
    assert not search_matches(regex, ["40% increased Spell Damage"])
    act_one = vendor_targets.view(10, families=families)["cards"][0]["regex"]
    assert search_matches(act_one, ["40% increased Spell Damage"]) == spell
    for text in ("+15 to Spirit", "21% increased Spirit"):
        assert not search_matches(regex, [text])
    for text in ("110% increased Physical Damage", "Adds 10 to 18 Physical Damage"):
        assert search_matches(regex, [text]) == attack
    assert not search_matches(regex, ["109% increased Physical Damage"])


def test_quick_campaign_armour_windows_and_salvage(store, ladder):
    plan = new_plan("Quick", "empty")
    campaign = {
        "gear_rarities": ["Magic", "Rare"], "hide_other_armour": True, "weapons": ["Wands"],
        "defence": [{"to": "act:2", "allow": ["armour/energy_shield"]},
                    {"from": "act:2", "allow": ["evasion"]}],
        "rares": {"action": "hide"}, "crafting": {"action": "show"},
    }
    plan["policy"] = {"campaign": campaign}
    compiler = PlanCompiler(store, ladder)
    for action in ("show", "hide"):
        campaign["crafting"] = {"action": action,
                                "rarities": ["Normal", "Magic", "Rare"] if action == "show" else ["Normal", "Magic"]}
        compiled, *_ = compiler.build(plan)
        for rarity in ("Magic", "Rare"):
            hybrid = FilterItem("Body Armours", "Hybrid", rarity=rarity, area_level=15,
                                base_armour=10, base_energy_shield=10)
            assert evaluate(compiled, hybrid)["visibility"] == "Show"
            for armour, shield in ((10, 0), (0, 10)):
                pure = FilterItem("Body Armours", "Pure", rarity=rarity, area_level=15,
                                  base_armour=armour, base_energy_shield=shield)
                assert evaluate(compiled, pure)["visibility"] == "Hide"
            hybrid.area_level = 16
            assert evaluate(compiled, hybrid)["visibility"] == "Hide"
            evasion = FilterItem("Boots", "Evasion", rarity=rarity, area_level=16, base_evasion=10)
            assert evaluate(compiled, evasion)["visibility"] == "Show"
        for item in (FilterItem("Wands", "Normal Wand", area_level=15, quality=5),
                     FilterItem("Boots", "Socketed Boot", rarity="Magic", area_level=15, sockets=1),
                     FilterItem("Boots", "Quality Boot", rarity="Rare", area_level=15, quality=5),
                     FilterItem("Boots", "Socketed Boot", rarity="Rare", area_level=15, sockets=1)):
            result = evaluate(compiled, item)
            assert result["shown"] == (action == "show")
            if action == "show":
                # Salvage text keeps the rarity's colour; its border shows from notable up.
                assert result["style"]["SetTextColor"] == loot_policy_styles.RARITY_COLOURS[item.rarity]
                assert result["style"].get("SetBorderColor", "105 135 100 255") == "105 135 100 255"
        matching = FilterItem("Wands", "Quality Wand", rarity="Rare", area_level=15, quality=15)
        assert evaluate(compiled, matching)["style"]["SetFontSize"] == str(loot_policy_styles.LEVELS["detour"]["font"])


@pytest.mark.parametrize("show", [False, True])
def test_campaign_gold_rares_use_quiet_fallback_without_overriding_build(store, ladder, show):
    plan = new_plan("Gold rares", "empty")
    plan["policy"] = {"campaign": {
        "weapons": ["Wands"], "hide_other_armour": True, "defence": [{"allow": ["armour/energy_shield"]}],
        "rares": {"action": "minimal" if show else "hide"},
        "crafting": {"action": "hide", "rarities": ["Normal", "Magic"]},
    }}
    compiled, *_ = PlanCompiler(store, ladder).build(plan)
    for cls, name in (("Bows", "Bow"), ("Boots", "Boots"), ("Claws", "Claw")):
        result = evaluate(compiled, FilterItem(cls, name, rarity="Rare", area_level=15, sockets=1))
        # The game refuses Minimal blocks, so barely shown rares are a quiet Show block.
        assert result["visibility"] == ("Show" if show else "Hide")
        if show:
            assert result["style"]["SetFontSize"] == "26"
            assert result["style"]["SetTextColor"] == loot_policy_styles.RARITY_COLOURS["Rare"]
    for item in (FilterItem("Wands", "Wand", rarity="Rare", area_level=15),
                 FilterItem("Boots", "Hybrid", rarity="Rare", area_level=15, base_armour=5, base_energy_shield=5),
                 FilterItem("Rings", "Iron Ring", rarity="Rare", area_level=15)):
        assert evaluate(compiled, item)["style"]["SetFontSize"] == str(loot_policy_styles.LEVELS["detour"]["font"])


def test_generated_gear_blocks_keep_the_rarity_colour(store, ladder, game):
    plan = new_plan("Gear colours", "storm-caster")
    plan["policy"]["wanted"] = [{"class": "Wands"}]
    compiler = PlanCompiler(store, ladder)
    compiled, *_ = compiler.build(plan)
    gear_bases = {base["name"] for base in game.bases if base["itemClass"] in loot_policy.GEAR_CLASSES}
    found = set()
    for block in Filter.parse(compiled.render()).blocks:
        name = block.comment or ""
        if not name.startswith("poe2-agent rule: policy-") or block.visibility == "Hide":
            continue
        classes = block.get("Class")
        bases = block.get("BaseType")
        if name == "poe2-agent rule: policy-riverbank":
            assert classes is None and block.get("Rarity") is None and not block.style()
        elif name.startswith("poe2-agent rule: policy-riverbank-"):
            assert classes is not None and set(classes.values) == loot_policy.GEAR_CLASSES
        if not ((classes and loot_policy.GEAR_CLASSES.intersection(classes.values))
                or (bases and gear_bases.intersection(bases.values))
                or any(label in name for label in ("policy-riverbank-", "policy-other-rares", "policy-always-unique"))):
            continue
        rarity = block.get("Rarity")
        assert rarity is not None and rarity.op in (None, "=", "==") and len(rarity.values) == 1, name
        rank, = rarity.values
        # As text, or as the fill at the wanted level. Top drops have the top look or, with an
        # extra socket, NeverSink's look for it.
        text, behind = (block.get(key) for key in ("SetTextColor", "SetBackgroundColor"))
        filled = [loot_policy_styles.RARITY_COLOURS[rank], loot_policy_styles.TOP_STYLE["SetBackgroundColor"],
                  loot_policy_styles.exceptional_style()["SetBackgroundColor"]]
        assert (text is not None and " ".join(text.values) == loot_policy_styles.RARITY_COLOURS[rank]
                or behind is not None and " ".join(behind.values) in filled), name
        found.add(rank)
    assert found == set(loot_policy_styles.RARITY_COLOURS)


def test_campaign_essentials_and_riverbank_with_optional_choices_off(store, ladder):
    plan = new_plan("All off", "empty")
    plan["policy"] = {"campaign": {"weapons": [], "offhand": [], "defence": [{"allow": []}],
                                  "hide_other_armour": True, "rares": {"action": "hide"},
                                  "crafting": {"action": "hide"}}}
    compiler = PlanCompiler(store, ladder)
    compiled, *_ = compiler.build(plan)
    for cls, name in (("Quest Items", "Book of Specialisation"), ("Quest Items", "Permanent reward"),
                      ("Instance Local Items", "Quest token")):
        quest = evaluate(compiled, FilterItem(cls, name, area_level=50))
        assert quest["style"] == {"SetFontSize": "42", "SetTextColor": "74 230 58 255",
                                  "PlayAlertSound": "3 300", "PlayEffect": "Green",
                                  "MinimapIcon": "0 Green Pentagon"}
        assert quest["shown"]
    for cls in ("Rings", "Amulets"):
        results = [evaluate(compiled, FilterItem(cls, "Jewellery", rarity=rarity, area_level=50))
                   for rarity in ("Normal", "Magic", "Rare")]
        assert all(row["shown"] for row in results)
        sizes = [int(row["style"]["SetFontSize"]) for row in results]
        assert sizes[0] < sizes[1] < sizes[2]
    for cls in loot_policy.CRAFTING_MATERIAL_CLASSES:
        assert evaluate(compiled, FilterItem(cls, "Crafting material", area_level=50))["shown"]
    for cls in loot_policy.UNCUT_GEM_CLASSES:
        for area in (1, 50):
            gem = evaluate(compiled, FilterItem(cls, "Uncut Gem", area_level=area))
            assert gem["visibility"] == "Show"
            assert gem["style"].keys() >= {"SetFontSize", "PlayEffect", "PlayAlertSound", "MinimapIcon"}
            assert gem["style"]["SetFontSize"] == str(loot_policy_styles.LEVELS["wanted"]["font"])
    assert evaluate(compiled, FilterItem("Bows", "Unique Bow", rarity="Unique", area_level=50))["shown"]
    for rarity in ("Normal", "Magic", "Rare"):
        item = FilterItem("Bows", "Socketed Bow", rarity=rarity, sockets=1, area_level=1)
        assert evaluate(compiled, item)["visibility"] == "Show"
        item.area_level = 2
        assert not evaluate(compiled, item)["shown"]


def test_riverbank_preserves_low_tier_currency_colour(store, ladder):
    plan = new_plan("Riverbank currency", "empty")
    plan["policy"] = {"campaign": {}}
    plan["rules"] = [{"name": "low-tier currency", "action": "hide",
                      "match": {"BaseType": loot_policy.exact(["Orb of Augmentation"])}}]
    compiled, *_ = PlanCompiler(store, ladder).build(plan)
    item = FilterItem(loot_policy.CURRENCY, "Orb of Augmentation", area_level=1)
    drop = evaluate(compiled, item)
    # Everything shows on the Riverbank; currency keeps the base filter's look there.
    assert drop["visibility"] == "Show"
    item.area_level = 2
    assert not evaluate(compiled, item)["shown"]


def test_default_mapping_rules_match_main_golden():
    shared = loot_policy.default_shared_policy()
    mapping = loot_policy.effective_policy({"overrides": {"mapping": {}}}, shared)["mapping"]
    rules = loot_policy.mapping_rules(mapping)
    rendered = Filter(blocks=[block for _, block in loot_policy.decision_blocks(rules)]).render()
    # Rendered from the same shipped policy with the shared value steps of loot_types.yaml. The rules
    # themselves are unchanged from main at bbf1ec2; only their styles differ, and tablets are
    # now shown at the wanted level.
    assert sha256(rendered.encode()).hexdigest() == "5d7ed3ec064ebd0ea78f60e0d14fdb461990798ce4d1b590e11d8a1905ca8c78"


def test_untouched_mapping_setup_keeps_compiled_filter_bytes(desk):
    client, _ = desk
    create(client, "Mapper", preset="mapping")
    output = paths.filter_dir() / "Mapper.filter"
    shared = client.get(API + "setup/mapping").json()["shared"]
    _, initial = preview(client, {"mode": "mapping-setup", "baseDocument": shared, "document": shared})
    assert post(client, "apply", initial).status_code == 200
    original = output.read_bytes()
    document = deepcopy(shared)
    document["mapping"]["keep_search"] = {"exact_floors": False, **shared["mapping"].get("keep_search", {})}
    report, apply = preview(client, {"mode": "mapping-setup", "baseDocument": shared, "document": document})
    assert report["profiles"][0]["rawDiff"] == ""
    assert post(client, "apply", apply).status_code == 200
    assert output.read_bytes() == original


def test_mapping_atlas_off_shows_waystones_and_tablets_quietly():
    mapping = {**loot_policy.default_shared_policy()["mapping"], "collectables": {"atlas": False}}
    compiled = Filter(blocks=[block for _, block in loot_policy.decision_blocks(loot_policy.mapping_rules(mapping))])
    for item_class in ("Waystones", "Tablets"):
        for rarity in ("Normal", "Magic", "Rare"):
            drop = evaluate(compiled, FilterItem(item_class, item_class, rarity=rarity, area_level=80))
            if item_class == "Tablets" and rarity == "Normal":
                # The default tablet rarity selection, Magic and Rare, still applies.
                assert not drop["shown"]
                continue
            assert drop["shown"] and drop["style"]["SetFontSize"] == str(loot_policy_styles.LEVELS["quiet"]["font"])


def test_campaign_vendor_ignores_shared_mapping_spell_minimum(desk, monkeypatch):
    client, companion = desk
    monkeypatch.setattr(companion.tracker, "mapping", lambda: False)
    monkeypatch.setattr(companion, "vendor_level", lambda: 42)
    monkeypatch.setattr(companion, "campaign_vendor_families", lambda: frozenset({"spell"}))
    baseline = client.get("/api/vendor-targets")
    assert baseline.status_code == 200
    shared = PlanStore().shared_policy()
    shared["mapping"]["spell_levels"] = 3
    PlanStore().replace_shared_policy(shared)
    assert client.get("/api/vendor-targets").json() == baseline.json()
    assert companion.mapping_spell_minimum() == 0
    monkeypatch.setattr(companion.tracker, "mapping", lambda: True)
    assert companion.mapping_spell_minimum() == 3

    shared["mapping"]["bands"] = [{"from": 14, "to": 16, "overrides": {"spell_levels": 5}}]
    PlanStore().replace_shared_policy(shared)
    monkeypatch.setattr(companion.tracker, "mapping_area_level", lambda: 78)
    assert companion.mapping_spell_minimum() == 5


def test_mapping_band_waystones_and_search_share_cutoffs():
    shared = loot_policy.default_shared_policy()
    shared["mapping"]["bands"] = [
        {"from": 1, "to": 14, "overrides": {"waystones": {"min_tier": 3}}},
        {"from": 14, "to": 16, "overrides": {"waystones": {"min_tier": 11}}},
        {"from": 16, "overrides": {"waystones": {"min_tier": 15}}},
    ]
    mapping = loot_policy.effective_policy({"overrides": {"mapping": {}}}, shared)["mapping"]
    rules = loot_policy.mapping_rules(mapping)
    search = mapping_mods.compile_cards(shared=shared)
    assert all(card["length"] <= vendor.SEARCH_LIMIT for card in search["cards"])
    for tier, minimum in ((1, 3), (14, 11), (16, 15)):
        assert any(rule["match"].get("WaystoneTier") == f">= {minimum}"
                   and rule["from"] <= 64 + tier < (rule["to"] or 100) for rule in rules)
        card = next(card for card in search["cards"] if f"T{minimum}+ waystones" in card["title"])
        pattern = mapping_mods._tier_guard(minimum)
        assert pattern in card["regex"]
    shared["mapping"]["collectables"] = {"atlas": False}
    assert not mapping_mods.compile_cards(shared=shared)["cards"]


@pytest.mark.parametrize("key", loot_policy.MAPPING_COLLECTABLES)
def test_mapping_collectable_switch_preserves_campaign_and_other_bands(key):
    rule = loot_policy.make_rule("sample", {}, 1, None)
    mapping = {"collectables": {key: False}, "bands": [
        {"from": 14, "to": 16, "overrides": {"collectables": {key: True}}}
    ]}
    windows = loot_policy.mapping_collectable_rules([rule], loot_policy.mapping_disabled_tiers(mapping)[key])
    assert [(row["from"], row["to"]) for row in windows] == [(1, 65), (78, 80)]


def test_mapping_spell_highlight_preserves_rarity_and_uses_guaranteed_roll(monkeypatch):
    pool = SimpleNamespace(mods={})
    game = SimpleNamespace(dir=None, class_names={"Wands"})
    monkeypatch.setattr(loot_policy, "game_data", lambda _dir: pool)
    monkeypatch.setattr(loot_policy.stash_rules, "class_pool", lambda *_: {})
    monkeypatch.setattr(loot_policy.stash_rules, "top_tiers", lambda *_, **__: [
        SimpleNamespace(name="of the Novice", low=2, ranges=((2, 3),)),
        SimpleNamespace(name="of the Magus", low=3, ranges=((3, 3),)),
    ])
    rules = loot_policy.mapping_spell_rules({"spell_levels": 3}, game)
    assert {rule["match"]["Rarity"] for rule in rules} == {"Magic", "Rare"}
    for rule in rules:
        assert rule["from"] == 65 and rule["to"] is None
        assert rule["match"]["HasExplicitMod"]["values"] == [1, "of the Magus"]
        assert rule["style"]["SetBackgroundColor"] == loot_policy_styles.RARITY_COLOURS[rule["match"]["Rarity"]]


def test_mapping_spell_minimum_in_vendor_search():
    search = vendor.campaign_search(65, frozenset({"spell"}), spell_minimum=3)
    assert search_matches(search.regex, ["+3 to Level of all Fire Spell Skills"])
    assert not search_matches(search.regex, ["+2 to Level of all Fire Spell Skills"])


@pytest.mark.parametrize("families", [{"spell"}, {"spell", "attack"}])
@pytest.mark.parametrize("spell_minimum", [0, 3])
def test_campaign_vendor_search_shows_any_spell_damage_on_spell_weapons(families, spell_minimum):
    # Act 1 only: tests/test_early_gold_and_vendor_levels.py covers Act 2 on.
    regex = vendor.campaign_search(10, frozenset(families), spell_minimum=spell_minimum).regex
    assert search_matches(regex, ["Withered Wand", "15% increased Spell Damage", "+17 to maximum Mana"])
    assert search_matches(regex, ["Withered Wand", "105% increased Spell Damage"])
    assert not search_matches(regex, ["Withered Wand", "35% increased Critical Spell Damage Bonus",
                                      "40% increased Spell Physical Damage"])
    assert not search_matches(regex, ["Shrine Sceptre", "+15 to Spirit", "21% increased Spirit"])


def test_campaign_vendor_search_leaves_spell_damage_out_for_attack_weapons():
    assert not search_matches(vendor.campaign_search(20, frozenset({"attack"})).regex,
                              ["Withered Wand", "40% increased Spell Damage"])


@pytest.mark.parametrize("families", [{"spell"}, {"attack"}, {"spell", "attack"}, set()])
@pytest.mark.parametrize("spell_minimum", [0, 3])
def test_campaign_vendor_search_matches_every_kind_of_skill_levels(families, spell_minimum):
    search = vendor.campaign_search(20, frozenset(families), spell_minimum=spell_minimum)
    for kind in ("Attack", "Mark", "Melee", "Minion", "Projectile"):
        assert search_matches(search.regex, [f"+1 to Level of all {kind} Skills"])
    for kind in ("", "Chaos ", "Cold ", "Fire ", "Lightning ", "Physical "):
        assert search_matches(search.regex, [f"+3 to Level of all {kind}Spell Skills"])
    assert not search_matches(search.regex, ["Grants Skill: Level 5 Firebolt", "Requires: Level 20",
                                             "10% increased Effect of Small Passive Skills in Radius"])


def test_state_responds_while_campaign_preview_runs(desk, monkeypatch):
    client, _ = desk
    computing = Event()
    release = Event()
    prepare = FilterManager.prepare

    def wait_for_state(*args, **kwargs):
        computing.set()
        assert release.wait(5), "/api/state did not complete while preview was running"
        return prepare(*args, **kwargs)

    monkeypatch.setattr(FilterManager, "prepare", wait_for_state)
    body = {"mode": "campaign-setup", "newName": "Responsive setup", "document": {"campaign": {}}}
    with ThreadPoolExecutor() as workers:
        pending = workers.submit(post, client, "preview", body, {})
        try:
            assert computing.wait(3)
            assert workers.submit(client.get, "/api/state").result(timeout=3).status_code == 200
            assert not pending.done()
        finally:
            release.set()
        assert pending.result(timeout=15).status_code == 200


def test_preview_reason_falls_back_to_wanted_tier():
    row = {"filter": {"visibility": "Show", "style": {}, "block": 0}, "filterTier": "wanted", "tier": "wanted",
           "verdict": "keep", "searchMatches": [], "noOpinion": None, "disagreements": [],
           "customOverride": False, "decidedByBase": False}
    assert filter_preview._outcome(row)["reason"] == "Wanted item"


def test_setup_offers_level_choices_instead_of_prices(desk):
    client, _ = desk
    options = client.get(API + "setup/mapping").json()
    assert "prices" not in options
    assert [row["value"] for row in options["signalLevels"]] == list(loot_policy_styles.SIGNAL_LEVELS)
    assert [row["value"] for row in options["hideLevels"]] == list(loot_policy.SHOW_LEVELS)
    assert [row["label"] for row in options["signalLevels"]] == [
        "On the way (E)", "Notable (D)", "Detour (C)", "Valuable (B)", "Wanted (A)", "Top (S)"]
    assert [row["label"] for row in options["hideLevels"]] == [
        "Nothing extra", "Below On the way (E)", "Below Notable (D)", "Below Detour (C)", "Below Valuable (B)",
        "Below Wanted (A)", "Below Top (S)"]
    assert options["shared"]["signals_from"] == "wanted"
    assert client.get(API + "setup/mapping/prices").status_code in (404, 405)


def test_mapping_setup_keep_search_and_atomic_profile_override(desk, monkeypatch):
    client, companion = desk
    original = create(client, "First mapper", preset="mapping")["policy"]
    create(client, "Second mapper", preset="mapping")
    monkeypatch.setattr(companion.filter_stage, "loaded", lambda *_: {"filter": "First mapper", "time": 1})
    options = client.get(API + "setup/mapping").json()
    assert options["profile"] == "First mapper" and options["policy"] == original
    floor = next(entry for entry in options["keep"] if entry["minimum"] is not None)
    shared = deepcopy(options["shared"])
    shared["mapping"].update(waystones={"relative_to_current": -1},
                             keep_search={"floors": {floor["id"]: 57}, "exact_floors": True})
    response = post(client, "keep-preview", {"document": shared}, {})
    assert response.status_code == 200, response.text
    compiled = response.json()
    assert compiled["cards"] and all(card["length"] == len(card["regex"]) <= 250 for card in compiled["cards"])
    assert not compiled["roundedFloors"]
    assert {condition["id"] for condition in compiled["conditions"]} == {
        entry for card in compiled["cards"] for entry in card["entries"]
    }
    assert next(row["minimum"] for row in compiled["conditions"] if row["id"] == floor["id"]) == 57
    changed = {"overrides": {"mapping": {"magic_tiers": [4]}}}
    body = {"mode": "mapping-setup", "document": shared, "baseDocument": options["shared"],
            "profile": options["profile"], "profileDocument": changed, "baseProfile": original}
    assert post(client, "preview", {key: value for key, value in body.items() if key != "baseDocument"}, {}).status_code == 409
    stale = post(client, "preview", {**body, "baseProfile": {}}, {})
    assert stale.status_code == 409 and stale.json()["code"] == "stale-base"
    invalid = deepcopy(body)
    invalid["profileDocument"]["overrides"]["mapping"]["magic_tiers"] = [0]
    issue = post(client, "preview", invalid, {}).json()["fields"][0]
    assert issue["path"] == ["profile", "overrides", "mapping", "magic_tiers", 0]
    report, apply = preview(client, body)
    assert {row["plan"] for row in report["profiles"]} == {"First mapper", "Second mapper"}
    with companion.previews.lock:
        assert companion.previews.editing("Second mapper")
    assert post(client, "apply", apply, {}).status_code == 401
    write = FilterStore.write

    def fail_second(self, name, text, reason, **kwargs):
        if name == "Second mapper":
            raise OSError("output failure")
        return write(self, name, text, reason, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(FilterStore, "write", fail_second)
        assert post(client, "apply", apply).status_code == 503
        assert PlanStore().shared_policy() == options["shared"]
        assert PlanStore().get("First mapper")["policy"] == original
        assert not FilterStore()._local("First mapper").exists()
    assert post(client, "apply", apply).status_code == 200
    assert PlanStore().shared_policy() == shared
    assert PlanStore().get("First mapper")["policy"] == changed
    assert PlanStore().get("Second mapper")["policy"] == original
    with companion.previews.lock:
        assert not companion.previews.editing("Second mapper")


def test_setup_uniques_lists_chance_targets_with_their_base(desk, monkeypatch):
    client, _ = desk
    rows = [
        {"name": "Wand Ego", "base": "bone wand"},
        {"name": "Boss Wand", "base": "Bone Wand", "source": "Drops from {Some Boss}"},
        {"name": "Ghost", "base": "Base That Does Not Exist"},
        {"name": "Wand Ego", "base": "Bone Wand", "variant": 2},
    ]
    monkeypatch.setattr(filter_setup, "unique_catalogue", lambda: rows)
    response = client.get(API + "setup/uniques")
    assert response.status_code == 200
    uniques = {entry["name"]: entry for entry in response.json()["uniques"]}
    assert set(uniques) == {"Boss Wand", "Wand Ego"}, "unknown bases and repeated variants are left out"
    assert uniques["Wand Ego"]["base"] == "Bone Wand", "the base uses the game's spelling"
    assert uniques["Wand Ego"]["chanceable"] is True and "restrictedSource" not in uniques["Wand Ego"]
    assert uniques["Boss Wand"]["chanceable"] is False
    assert uniques["Boss Wand"]["restrictedSource"]
    assert response.json()["ready"] is True


def test_setup_uniques_never_starts_path_of_building(desk, monkeypatch):
    client, _ = desk

    def no_pob():
        raise AssertionError("the picker must not start Path of Building")

    monkeypatch.setattr(loot_policy, "_unique_catalogue", no_pob)
    # No compile has cached the catalogue in this scratch home yet.
    assert client.get(API + "setup/uniques").json() == {"ready": False, "uniques": []}
    cache = paths.home() / "loot-unique-catalogue.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text('[{"name": "Wand Ego", "base": "Bone Wand"}]', encoding="utf-8")
    listed = client.get(API + "setup/uniques").json()
    assert listed["ready"] is True and [entry["name"] for entry in listed["uniques"]] == ["Wand Ego"]


def test_chance_bases_target_normal_uncorrupted_items_everywhere(game):
    shared = loot_policy.default_shared_policy()
    shared["chance_bases"]["always_include"] = [{"base": "Iron Ring", "unique": "Example Ring"}]
    effective = loot_policy.effective_policy({"overrides": {"mapping": {}}}, shared)
    uniques = [{"name": "Example Ring", "base": "Iron Ring", "dropLevel": 30}]
    rules = loot_policy.rules_for(effective, lambda _milestone: 66, catalogue=lambda: uniques, game=game)
    chance = [rule for rule in rules if rule["kind"] == "chance"]
    # The Unique's drop level sets the item level a chanced base needs.
    assert chance and all(rule["match"] == {"BaseType": loot_policy.exact(["Iron Ring"]), "Rarity": "Normal",
                                            "Corrupted": False, "ItemLevel": ">= 30"} for rule in chance)
    # From the first area with no end: the campaign and maps alike.
    assert all(rule["from"] == 1 and rule["to"] is None for rule in chance)
