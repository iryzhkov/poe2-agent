"""The mapping keep search (mapping_mods.py) against the RePoE tablet and waystone excerpt.

tests/fixtures/mapping_repoe.json.gz comes from scripts/mapping_fixture.py: every tablet modifier and
every waystone prefix and suffix of game 0.5.5, so the proofs run without a RePoE export.
"""

import gzip
import json
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from poe2agent import mapping_mods, paths, search_goals, settings, vendor
from poe2agent.companion import server
from poe2agent.gamedata import GameData
from poe2agent.item_check import search_matches
from test_companion import content, make  # noqa: F401 - content is a fixture

EXCERPT = Path(__file__).resolve().parent / "fixtures" / "mapping_repoe.json.gz"


def _write(directory: Path, *excerpts: dict) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    merged: dict[str, dict] = {}
    for excerpt in excerpts:
        for name, rows in excerpt.items():
            merged.setdefault(name, {}).update(rows)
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
    assert [card["id"] for card in cards] == ["mapping-keep", "mapping-more"]
    assert all(card["length"] <= vendor.SEARCH_LIMIT for card in cards)
    keep, more = cards[0]["regex"], cards[1]["regex"]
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
        _waystone(16, "Item Rarity: +58%", "Waystone Drop Chance: +90%"),
        _waystone(15, "Pack Size: +26%", "Waystone Drop Chance: +80%", corrupted=False),
        _waystone(16, "Monster Rarity: +62%", "Waystone Drop Chance: +90%"),
    ]
    for item in wanted:
        assert search_matches(keep, item), item
    unwanted = [
        _tablet("Breach", "Breaches in Map have 10% increased Pack Size", "(5-7)% increased Pack Size in Map"),
        _tablet("Ritual", "Deferring Favours at Ritual Altars in Map costs 25% reduced Tribute"),
        _tablet("Irradiated", "Monsters have 12% increased Effectiveness"),
        _waystone(16, "Item Rarity: +40%", "Pack Size: +14%", "Monster Rarity: +41%", "Waystone Drop Chance: +95%"),
        _waystone(1, "Waystone Drop Chance: +15%", corrupted=False),
    ]
    for item in unwanted:
        assert not search_matches(keep, item), item
        assert not search_matches(more, item), item

    # The second card holds the other tablet types and needs the tablet class line.
    delirium = _tablet("Delirium", "25% increased Stack size of Simulacrum Splinters found in Map")
    assert search_matches(more, delirium) and not search_matches(keep, delirium)
    assert search_matches(more, _tablet("Overseer", "15% increased Quantity of Items dropped by Map Bosses"))
    assert not search_matches(more, ["Item Class: Logbooks", "25% increased Stack size of Simulacrum Splinters"])


def test_eight_modifier_waystones_are_found_through_drop_chance():
    drop = next(entry for entry in mapping_mods.entries() if entry.eight_mods)
    catalogue = mapping_mods.catalogue()
    assert drop.minimum == catalogue["eight_mods"]["minimum"] == 105
    keep = search_goals._quote([drop.pattern])
    for value in (105, 109, 110, 135, 999, 1200):
        assert search_matches(keep, [f"Waystone Drop Chance: +{value}%"]), value
    for value in (5, 10, 95, 100, 104):
        assert not search_matches(keep, [f"Waystone Drop Chance: +{value}%"]), value
    assert "8-modifier" in drop.describe()
    assert any(question["id"] == "eight-mod-proxy" for question in catalogue["unverified"])


def test_without_game_data_the_cards_are_unproven_but_identical(mapping_data, tmp_path):
    proven = mapping_mods.compile_cards(mapping_data)
    bare = mapping_mods.compile_cards(GameData(tmp_path / "missing"))
    assert [card["regex"] for card in bare["cards"]] == [card["regex"] for card in proven["cards"]]
    assert bare["notes"] and not proven["notes"]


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


def test_stash_tab_serves_and_copies_the_mapping_cards(mapping_home, content, monkeypatch):
    companion = make(mapping_home, content, [])
    copied = []
    monkeypatch.setattr(vendor, "copy_to_clipboard", lambda text: copied.append(text))
    with TestClient(server.create_app(companion)) as client:
        flows = client.get("/api/stash/flows").json()
        assert [card["id"] for card in flows["mapping"]] == ["mapping-keep", "mapping-more"]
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
