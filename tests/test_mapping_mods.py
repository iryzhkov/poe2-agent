"""The mapping keep search (mapping_mods.py) against the RePoE tablet and waystone excerpt.

tests/fixtures/mapping_repoe.json.gz comes from scripts/mapping_fixture.py: every tablet modifier and
every waystone prefix and suffix of game 0.5.5, and the text of every other item a stash tab can
hold (the searches have no item class term), so the proofs run without a RePoE export.
"""

import os
import re
import sys

import gzip
import json
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from poe2agent import mapping_mods, paths, search_goals, settings, vendor
from poe2agent.companion import maps, server
from poe2agent.filter_store import PlanStore
from poe2agent.gamedata import GameData
from poe2agent.item_check import search_matches
from test_companion import content, make  # noqa: F401 - content is a fixture

EXCERPT = Path(__file__).resolve().parent / "fixtures" / "mapping_repoe.json.gz"


def _write(directory: Path, *excerpts: dict) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    merged: dict[str, dict] = {}
    # The first excerpt wins: the mapping excerpt keeps only a few fields of other items.
    for excerpt in excerpts:
        for name, rows in excerpt.items():
            for key, row in rows.items():
                merged.setdefault(name, {}).setdefault(key, row)
    for name, rows in merged.items():
        (directory / name).write_text(json.dumps(rows), encoding="utf-8")
    return directory


def _excerpt() -> dict:
    return json.loads(gzip.decompress(EXCERPT.read_bytes()))


@pytest.fixture(scope="module")
def mapping_data(tmp_path_factory):
    return GameData(_write(tmp_path_factory.mktemp("mapping-repoe"), _excerpt()))


def _tablet(base: str, *mods: str) -> list[str]:
    return ["Item Class: Tablet", "Rarity: Magic", f"Lucky {base} Tablet of Testing", "Item Level: 80",
            "9 uses remaining", *mods]


def _waystone(tier: int, *properties: str, corrupted: bool = True) -> list[str]:
    return ["Item Class: Waystones", "Rarity: Rare", "Doom Road", f"Waystone (Tier {tier})",
            "Revives Available: 0", *properties, "Item Level: 81",
            "Monsters have 20% chance to inflict Bleeding on Hit", *(["Corrupted"] if corrupted else [])]


def test_every_fragment_is_proven_against_the_tablet_and_waystone_lines(mapping_data):
    proofs = mapping_mods.prove(mapping_data)
    entries = mapping_mods.entries()
    assert [proof["id"] for proof in proofs] == [entry.id for entry in entries]
    for proof, entry in zip(proofs, entries):
        assert not proof["absent"], proof
        # A tablet fragment finds exactly the modifiers it names; a waystone property no modifier line.
        assert set(proof["mods"]) == set(entry.mods), proof
    corpus = mapping_mods.corpus(mapping_data)
    assert any(mod_id == "TowerBreachHivebloodQuantity" for _, mod_id in corpus)
    assert any(mod_id.startswith("MapPlayerMaximumResists") for _, mod_id in corpus)
    # The other stash items are in the proof too: equipment, currency text and Wombgift bases.
    sources = {source for _, source in mapping_mods.foreign(mapping_data)}
    assert "mod:IncreasedLife1" in sources and any(source.startswith("description:") for source in sources)
    assert any(line == "Ornate Wombgift" for line, _ in mapping_mods.foreign(mapping_data))


def test_fixture_covers_the_stash_domains():
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
    import mapping_fixture

    assert set(mapping_fixture.STASH_DOMAINS) == mapping_mods.STASH_DOMAINS


def test_waystone_properties_stay_below_the_floor_limit(mapping_data):
    """A floor has no alternative for four-digit values: even eight modifiers with the largest roll
    of every reward stat stay far below 1000."""
    tags = mapping_mods._map_tags(mapping_data)
    largest: dict[str, list[int]] = {}
    for mod in mapping_data.mods.values():
        if mapping_mods._waystone_mod(mod, tags):
            for stat in mod.get("stats", ()):
                largest.setdefault(stat["id"], []).append(stat["max"])
    rewards = [stat for stat in largest if stat.endswith("_final_from_map")]
    assert len(rewards) >= 4
    for stat in rewards:
        assert sum(sorted(largest[stat])[-8:]) < mapping_mods.PROPERTY_LIMIT / 2, stat


@pytest.mark.parametrize("minimum", [1, 8, 10, 25, 55, 60, 99, 100, 105, 250, 999])
def test_floor_accepts_exactly_the_values_from_its_minimum(minimum):
    for prefix in (r"y: \+", "y.+"):
        pattern = re.compile(prefix + mapping_mods.floor(minimum))
        wrong = [value for value in range(mapping_mods.PROPERTY_LIMIT)
                 if bool(pattern.search(f"Item Rarity: +{value}%")) != (value >= minimum)]
        assert not wrong, (prefix, mapping_mods.floor(minimum), wrong[:5])
    assert mapping_mods.floor(60) == r"([6-9]|\d\d)\d"
    assert mapping_mods.floor(55) == r"(5[5-9]|[6-9]\d|\d{3})"
    assert mapping_mods.floor(100) == r"\d{3}"
    assert mapping_mods.floor(10) == r"\d\d"


def test_tablet_patterns_are_at_least_four_characters():
    """A rare item's random name could contain a shorter piece ("p g" in "Deep Gloom"). Waystone
    totals need a number after their prefix, which no name has."""
    for entry in mapping_mods.entries(enabled_only=False):
        if entry.waystone:
            continue
        for piece in entry.pattern.split("|"):
            words = re.sub(r"\\S\+|\.\+|[\^$\\]", "", piece)
            assert len(words) >= 4, (entry.id, piece)


@pytest.mark.parametrize("entry", mapping_mods.entries(), ids=lambda entry: entry.id)
def test_each_entry_finds_its_example_and_skips_its_counter_example(entry):
    keep = search_goals._quote([entry.pattern])
    assert search_matches(keep, [entry.match])
    assert not search_matches(keep, [entry.miss])


def test_a_fragment_that_matches_another_modifier_is_rejected(mapping_data):
    loose = [entry for entry in mapping_mods.entries() if entry.id == "hiveblood"]
    loose = [mapping_mods.Entry(**{**entry.__dict__, "pattern": "Quantity of"}) for entry in loose]
    with pytest.raises(mapping_mods.CompileError, match="also matches"):
        mapping_mods.prove(mapping_data, loose)
    strict = [mapping_mods.Entry(**{**entry.__dict__, "pattern": "Hiveblood f", "mods": ("TowerBreachHivebloodQuantity",
              "TowerBreachWombgiftQuantity")}) for entry in loose]
    with pytest.raises(mapping_mods.CompileError, match="misses TowerBreachWombgiftQuantity"):
        mapping_mods.prove(mapping_data, strict)


def test_keep_card_highlights_wanted_tablets_and_good_waystones(mapping_data):
    cards = mapping_mods.compile_cards(mapping_data)["cards"]
    assert [card["id"] for card in cards] == ["mapping-keep"], "the whole keep search fits in one stash search"
    assert all(card["length"] <= vendor.SEARCH_LIMIT for card in cards)
    keep = cards[0]["regex"]
    assert keep.count('"') == 2, "the keep card is one block of alternatives"

    wanted = [
        _tablet("Breach", "45(30-60)% increased Quantity of Hiveblood found in Map"),
        _tablet("Breach", "Unstable Breaches in Map spawn 2 additional Rare Monsters when Stabilised"),
        _tablet("Breach", "Wombgifts have 12% chance to drop one Level higher in Map"),
        _tablet("Ritual", "Ritual Altars in Map allow rerolling Favours 2 additional times"),
        _tablet("Ritual", "Monsters Sacrificed at Ritual Altars in Map grant 25% increased Tribute"),
        _tablet("Irradiated", "35(30-40)% increased Quantity of Waystones found in Map"),
        _tablet("Abyss", "Map has 2 additional random Modifiers"),
        _waystone(16, "Waystone Drop Chance: +115%"),
        _waystone(16, "Waystone Drop Chance: +100%"),
        _waystone(16, "Item Rarity: +62%", "Waystone Drop Chance: +90%"),
        _waystone(15, "Pack Size: +31%", "Waystone Drop Chance: +80%", corrupted=False),
        _waystone(16, "Monster Rarity: +62%", "Waystone Drop Chance: +90%"),
        _tablet("Delirium", "25% increased Stack size of Simulacrum Splinters found in Map"),
        _tablet("Overseer", "15% increased Quantity of Items dropped by Map Bosses"),
        _tablet("Expedition", "20% increased Quantity of Expedition Logbooks dropped by Runic Monsters in Map"),
        # "logb" lights up the Logbooks themselves too, which are worth keeping as well.
        ["Item Class: Expedition Logbooks", "Rarity: Normal", "Expedition Logbook"],
    ]
    for item in wanted:
        assert search_matches(keep, item), item
    unwanted = [
        _tablet("Breach", "Breaches in Map have 10% increased Pack Size", "(5-7)% increased Pack Size in Map"),
        _tablet("Ritual", "Deferring Favours at Ritual Altars in Map costs 25% reduced Tribute"),
        _tablet("Irradiated", "Monsters have 12% increased Effectiveness"),
        _waystone(16, "Item Rarity: +40%", "Pack Size: +14%", "Monster Rarity: +41%", "Waystone Drop Chance: +95%",
                  "Magic Monsters: +59%", "Rare Monsters: +41%", "Monster Effectiveness: +90%"),
        # Rounded floors (Item Rarity 60, Pack Size 30, Drop Chance 100); Magic and Rare Monsters are off.
        _waystone(16, "Item Rarity: +58%", "Pack Size: +29%", "Waystone Drop Chance: +99%",
                  "Magic Monsters: +70%", "Rare Monsters: +70%"),
        _waystone(1, "Waystone Drop Chance: +15%", corrupted=False),
    ]
    for item in unwanted:
        assert not search_matches(keep, item), item

    # Items the old whole-word fragments lit up: the Wombgifts, splinters and currency named in
    # tablet lines.
    others = [
        ["Item Class: Wombgifts", "Rarity: Normal", "Ornate Wombgift"],
        ["Item Class: Stackable Currency", "Rarity: Currency", "Breach Splinter",
         "Combine 300 Splinters to create a Revelatory Wombgift."],
        ["Item Class: Stackable Currency", "Rarity: Currency", "Orb of Augmentation",
         "Augments a Magic item with a new random modifier"],
        ["Item Class: Stackable Currency", "Rarity: Currency", "Chaos Orb",
         "Removes a random modifier and augments a Rare item with a new random modifier"],
    ]
    for item in others:
        assert not search_matches(keep, item), item


def test_eight_modifier_waystones_are_found_through_drop_chance():
    drop = next(entry for entry in mapping_mods.entries() if entry.eight_mods)
    catalogue = mapping_mods.catalogue()
    assert drop.minimum == catalogue["eight_mods"]["minimum"] == 100
    keep = search_goals._quote([drop.pattern])
    for value in (100, 105, 109, 110, 135, 999, 1200):
        assert search_matches(keep, [f"Waystone Drop Chance: +{value}%"]), value
    for value in (5, 10, 95, 99):
        assert not search_matches(keep, [f"Waystone Drop Chance: +{value}%"]), value
    assert "8-modifier" in drop.describe()
    assert any(question["id"] == "eight-mod-proxy" for question in catalogue["unverified"])


def test_switching_an_entry_off_packs_the_rest_again(monkeypatch):
    catalogue = mapping_mods.catalogue()
    before = mapping_mods.compile_cards()["cards"]
    rows = {row["id"]: row for row in mapping_mods.lengths()}
    assert rows["monster-effectiveness"]["enabled"] is False and rows["monster-effectiveness"]["saves"] == 0
    assert rows["hiveblood"]["search"] == 1 and rows["hiveblood"]["saves"] == len("vebl|")
    # Folded waystone totals share their floor: switching one off saves its prefix and one |.
    assert rows["monster-rarity"]["saves"] == len("r R.+|")
    assert rows["waystone-magic-monsters"]["enabled"] is False and rows["waystone-magic-monsters"]["saves"] == 0
    groups = [{**group, "mods": [{**row, "enabled": row["id"] != "extra-modifiers"} for row in group["mods"]]}
              for group in catalogue["groups"]]
    monkeypatch.setattr(mapping_mods, "catalogue", lambda: {**catalogue, "groups": groups})
    after = mapping_mods.compile_cards()["cards"]
    assert "extra-modifiers" in before[0]["entries"] and all("extra-modifiers" not in card["entries"] for card in after)
    assert sum(card["length"] for card in after) < sum(card["length"] for card in before)
    assert len(after) == 1


def test_without_game_data_the_cards_are_unproven_but_identical(mapping_data, tmp_path):
    proven = mapping_mods.compile_cards(mapping_data)
    bare = mapping_mods.compile_cards(GameData(tmp_path / "missing"))
    assert [card["regex"] for card in bare["cards"]] == [card["regex"] for card in proven["cards"]]
    assert bare["notes"] and not proven["notes"]


def _settings(*, entries=None, floors=None):
    return {"mapping": {"keep_search": {"entries": entries or {}, "floors": floors or {}}}}


def test_shared_settings_can_enable_and_disable_entries(mapping_data):
    shared = _settings(entries={"hiveblood": False, "waystone-magic-monsters": True})
    cards = mapping_mods.compile_cards(mapping_data, shared=shared)["cards"]
    ids = {entry for card in cards for entry in card["entries"]}
    assert "hiveblood" not in ids
    assert "waystone-magic-monsters" in ids
    assert all(card["length"] <= vendor.SEARCH_LIMIT for card in cards)


def test_exact_floors_with_two_entries_off(mapping_data):
    floors = {"item-rarity": 56, "pack-size": 23}
    shared = _settings(entries={"extra-modifiers": False, "ritual-rerolls": False}, floors=floors)
    result = mapping_mods.compile_cards(mapping_data, shared=shared)
    card, = result["cards"]
    assert card["length"] <= 250
    assert r"em R.+(5[6-9]|[6-9]\d|\d{3})" in card["regex"]
    assert result["roundedFloors"] == []
    for label, minimum in (("Item Rarity", 56), ("Pack Size", 23)):
        assert search_matches(card["regex"], _waystone(16, f"{label}: +{minimum}%"))
        assert not search_matches(card["regex"], _waystone(16, f"{label}: +{minimum - 1}%"))


def test_rounding_prefers_to_keep_higher_priority_floors_exact(mapping_data):
    floors = {"item-rarity": 56, "pack-size": 23, "drop-chance": 105}
    shared = _settings(entries={"extra-modifiers": False, "ritual-rerolls": False}, floors=floors)
    result = mapping_mods.compile_cards(mapping_data, shared=shared)
    card, = result["cards"]
    assert result["roundedFloors"] == [{"id": "drop-chance", "requested": 105, "used": 110}]
    assert r"em R.+(5[6-9]|[6-9]\d|\d{3})" in card["regex"]
    assert search_matches(card["regex"], _waystone(16, "Pack Size: +23%"))
    assert not search_matches(card["regex"], _waystone(16, "Waystone Drop Chance: +109%"))
    assert search_matches(card["regex"], _waystone(16, "Waystone Drop Chance: +110%"))
    assert card["length"] <= 250


def test_full_search_reports_rounded_floors(mapping_data):
    shared = _settings(floors={"item-rarity": 59, "pack-size": 29})
    result = mapping_mods.compile_cards(mapping_data, shared=shared)
    card, = result["cards"]
    assert card["length"] <= 250
    assert result["roundedFloors"] == [
        {"id": "item-rarity", "requested": 59, "used": 60},
        {"id": "pack-size", "requested": 29, "used": 30},
    ]
    assert result["notes"] == ["item-rarity: rounded 59% up to 60%.", "pack-size: rounded 29% up to 30%."]


@pytest.mark.parametrize("shared, message", [
    (_settings(entries={"unknown": True}), "keep_search.entries.unknown"),
    (_settings(floors={"pack-size": 1000}), "keep_search.floors.pack-size"),
])
def test_invalid_shared_overrides_are_reported(mapping_data, shared, message):
    with pytest.raises(mapping_mods.CompileError, match=message):
        mapping_mods.compile_cards(mapping_data, shared=shared)


def test_unprovable_override_is_reported(mapping_data, monkeypatch):
    catalogue = mapping_mods.catalogue()
    totals = [{**row, "prefix": "r R.+"} if row["id"] == "item-rarity" else row
              for row in catalogue["waystones"]["totals"]]
    monkeypatch.setattr(mapping_mods, "catalogue",
                        lambda: {**catalogue, "waystones": {**catalogue["waystones"], "totals": totals}})
    with pytest.raises(mapping_mods.CompileError, match="item-rarity"):
        mapping_mods.compile_cards(mapping_data, shared=_settings(floors={"item-rarity": 56}))


def test_mapping_keep_is_the_default_goal(mapping_data, tmp_path):
    store = search_goals.SearchGoals(mapping_data, tmp_path)
    listing = store.listing()
    assert listing["selected"] == mapping_mods.GOAL
    goal = next(row for row in listing["goals"] if row["id"] == mapping_mods.GOAL)
    assert goal["kind"] == "mapping"
    result = store.compile()
    assert result["regex"] == mapping_mods.compile_cards(mapping_data)["cards"][0]["regex"]
    assert any("8-modifier" in note for note in result["notes"])
    store.select("generic-loot")
    assert store.listing()["selected"] == "generic-loot"


@pytest.fixture
def mapping_home(scratch_home, monkeypatch, tmp_path):
    from stash_data import EXCERPT as STASH_EXCERPT

    repoe = _write(tmp_path / "repoe", json.loads(gzip.decompress(STASH_EXCERPT.read_bytes())), _excerpt())
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("POE2AGENT_REPOE", str(repoe))
    monkeypatch.setenv("POE2AGENT_CONFIG", str(tmp_path / "config.toml"))
    assert paths.home().is_relative_to(tmp_path) and settings.config_path().is_relative_to(tmp_path)
    settings._cache.clear()
    yield tmp_path
    settings._cache.clear()


def test_keep_switch_refreshes_when_policy_content_changes_with_same_mtime(mapping_home):
    store = PlanStore()
    store.dir.mkdir(parents=True, exist_ok=True)
    path = store.dir / store.SHARED_FILE
    assert maps.keep_switch(mapping_mods.GOAL) is None
    path.write_text(json.dumps(_settings(entries={"waystone-rare-monsters": True})))
    stamp = path.stat()
    switch = maps.keep_switch(mapping_mods.GOAL)
    assert switch is not None and len(switch["cards"]) == 2
    path.write_text(json.dumps(_settings(entries={"waystone-rare-monsters": False})))
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert maps.keep_switch(mapping_mods.GOAL) is None


def test_disabled_profile_tier_floor_does_not_change_the_account_search(mapping_home):
    from poe2agent.filters import FilterError

    with pytest.raises(FilterError, match="overrides are disabled"):
        PlanStore().save({"name": "Maps", "policy": {"overrides": {"mapping": {
            "waystones": {"min_tier": 16},
        }}}})
    cards = mapping_mods.compile_cards(search_goals.game_data())["cards"]
    card, = cards
    assert card["length"] == 250
    assert search_matches(card["regex"], _waystone(15, "Item Rarity: +100%"))


@pytest.mark.parametrize("mapping, omitted", [
    ({"waystones": {"relative_to_current": -2}}, False),
    ({"waystones": {"min_tier": 5}}, True),
])
def test_default_search_one_card_with_tier_settings(mapping_data, mapping, omitted):
    result = mapping_mods.compile_cards(mapping_data, shared={"mapping": mapping})
    card, = result["cards"]
    assert card["length"] == 250
    assert any("tier guard left out" in note for note in result["notes"]) == omitted


@pytest.mark.parametrize("exact", [False, True])
def test_each_mapping_band_search_keeps_its_own_absolute_floor(mapping_data, exact):
    shared = _settings(entries={"extra-modifiers": False, "ritual-rerolls": False})
    shared["mapping"].update(waystones={"min_tier": 8}, bands=[
        {"from": 10, "overrides": {"waystones": {"min_tier": 5}}},
    ])
    shared["mapping"]["keep_search"]["exact_floors"] = exact
    result = mapping_mods.compile_cards(mapping_data, shared=shared)
    early, late, tablets = result["cards"]
    assert any("Exact percentage floors are retained across 3 search cards" in note for note in result["notes"]) == exact
    assert all(card["length"] <= 250 for card in result["cards"])
    assert "T1–9 maps · T8+" in early["title"]
    assert "T10–16 maps · T5+" in late["title"]
    assert not search_matches(early["regex"], _waystone(5, "Item Rarity: +100%"))
    assert search_matches(early["regex"], _waystone(8, "Item Rarity: +100%"))
    assert not search_matches(late["regex"], _waystone(4, "Item Rarity: +100%"))
    assert search_matches(late["regex"], _waystone(5, "Item Rarity: +100%"))
    assert search_matches(tablets["regex"], _tablet("Breach", "45% increased Quantity of Hiveblood found in Map"))


def test_relative_mapping_band_title(mapping_data):
    shared = _settings()
    shared["mapping"].update(waystones={"relative_to_current": -1}, bands=[
        {"from": 14, "overrides": {"waystones": {"min_tier": 11}}},
    ])
    cards = mapping_mods.compile_cards(mapping_data, shared=shared)["cards"]
    assert any(card["title"] == "Relative waystone cutoff" for card in cards)
    assert all(card["length"] <= 250 for card in cards)


def test_overflow_notes_name_the_entry_or_floor(mapping_data):
    enabled = mapping_mods.compile_cards(mapping_data, shared=_settings(entries={"waystone-rare-monsters": True}))
    assert len(enabled["cards"]) > 1
    assert any("250-character limit" in note and "waystone-rare-monsters" in note for note in enabled["notes"])
    shared = _settings(floors={"drop-chance": 991})
    shared["mapping"]["waystones"] = {"min_tier": 5}
    changed = mapping_mods.compile_cards(mapping_data, shared=shared)
    assert any("No higher rounded floor up to 999% fits in one search" in note for note in changed["notes"])
    assert any("tier guard left out for the split search cards" in note for note in changed["notes"])
    assert len(changed["cards"]) > 1
    assert any("250-character limit" in note and "drop-chance 991%" in note for note in changed["notes"])


def test_keep_switch_logs_bad_shared_settings(mapping_home, caplog):
    store = PlanStore()
    store.dir.mkdir(parents=True, exist_ok=True)
    (store.dir / store.SHARED_FILE).write_text(json.dumps(_settings(entries={"unknown": True})))
    assert maps.keep_switch(mapping_mods.GOAL) is None
    assert "could not load shared settings" in caplog.text
    assert "keep_search.entries.unknown" in caplog.text


def test_keep_switch_handles_non_utf8_shared_settings(mapping_home, caplog):
    store = PlanStore()
    store.dir.mkdir(parents=True, exist_ok=True)
    (store.dir / store.SHARED_FILE).write_bytes(b"\xff")
    assert maps.keep_switch(mapping_mods.GOAL) is None
    assert "could not load shared settings" in caplog.text
    assert "expected UTF-8" in caplog.text


def test_keep_switch_logs_proof_failures(mapping_home, monkeypatch, caplog):
    def fail(*args, **kwargs):
        raise mapping_mods.CompileError("item-rarity failed its proof")

    monkeypatch.setattr(mapping_mods, "compile_cards", fail)
    assert maps.keep_switch(mapping_mods.GOAL) is None
    assert "could not compile: item-rarity failed its proof" in caplog.text


def test_stash_tab_serves_and_copies_the_mapping_cards(mapping_home, content, monkeypatch):
    companion = make(mapping_home, content, [])
    copied = []
    monkeypatch.setattr(vendor, "copy_to_clipboard", lambda text: copied.append(text))
    with TestClient(server.create_app(companion)) as client:
        flows = client.get("/api/stash/flows").json()
        assert [card["id"] for card in flows["mapping"]] == ["mapping-keep"]
        assert flows["mappingDefault"] is True and flows["mappingNotes"] == []
        keep = flows["mapping"][0]
        assert keep["receipt"] is None and keep["unverified"]
        sent = client.post("/api/stash/copy", json={"source": "mapping", "card": "mapping-keep"}).json()
        assert sent["copied"] and copied == [keep["regex"]]
        assert client.get("/api/stash/flows").json()["mapping"][0]["receipt"]["regex"] == keep["regex"]
        assert client.post("/api/stash/copy", json={"source": "mapping", "card": "nope"}).status_code == 409
        client.post("/api/searches/select", json={"goal": "generic-loot"})
        assert client.get("/api/stash/flows").json()["mappingDefault"] is False
        assert client.post("/api/searches/select", json={"goal": "mapping-keep"}).json()["selected"] == "mapping-keep"

        store = PlanStore()
        store.dir.mkdir(parents=True, exist_ok=True)
        (store.dir / store.SHARED_FILE).write_text(json.dumps(_settings(entries={"hiveblood": False})))
        updated, = client.get("/api/stash/flows").json()["mapping"]
        assert "hiveblood" not in updated["entries"]
        assert len(updated["regex"]) < len(keep["regex"])
        assert client.post("/api/stash/copy", json={"source": "mapping", "card": "mapping-keep"}).json()["copied"]
        assert copied[-1] == updated["regex"]
