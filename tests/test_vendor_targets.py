"""Vendor targets (data/vendor_targets.yaml, vendor_targets.py): the catalogue proven against the
RePoE text of every item a campaign vendor sells, the saved picks, the split into several searches
and the companion API.

The proof corpus is search_plan._corpus (every line an item of a class can show, rendered from the
RePoE templates with values above and below any threshold, with and without the roll range) for
every equipment class in tests/fixtures/vendor_repoe.json.gz, plus every base name. On that corpus
each target's short pattern must match exactly the lines its full wording matches, at every level
band and with every minimum at 1; and the item classes it names must be exactly the classes whose
RePoE spawn weights or implicits give that wording.
"""

import gzip
import json
import re
from collections import defaultdict
from pathlib import Path
from queue import Queue

import pytest
from starlette.testclient import TestClient

from poe2agent import item_check, paths, search_plan, vendor, vendor_targets
from poe2agent import search_goals as goals
from poe2agent.companion import server
from poe2agent.gamedata import GameData
from test_companion import append, content, info, make, zone  # noqa: F401 - content is a fixture

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "vendor_repoe.json.gz"
# The exact wordings write # for a rolled number; the game may show its range after it.
NUMBER = r"\d+(\(\d+-\d+\))?"
TARGETS = list(vendor_targets.targets())


@pytest.fixture(scope="session")
def vendor_data(scratch_home, tmp_path_factory):
    folder = tmp_path_factory.mktemp("vendor-repoe")
    for name, data in json.loads(gzip.decompress(FIXTURE.read_bytes())).items():
        (folder / name).write_text(json.dumps(data), encoding="utf-8")
    return GameData(folder)


@pytest.fixture(scope="session")
def corpus(vendor_data):
    lines = set()
    for name in goals.SearchGoals(vendor_data).classes.values():
        lines.update(search_plan._corpus(vendor_data, name))
    lines.update(base["name"].casefold() for base in vendor_data.bases.values() if base.get("name"))
    return sorted(lines)


def value_sets():
    """The shipped profile's bands, and every minimum at 1 so the corpus's small values count too."""
    bands = vendor.shipped_profiles()[vendor.DEFAULT_PROFILE]["bands"]
    return [vendor_targets.values(band) for band in bands] + [{name: vendor._at_least(1) for name in vendor_targets.PLACEHOLDERS}]


def exact(target, values):
    return target.exact.replace("#", NUMBER).format_map(values)


def highlighted(regex, *lines):
    # Quoted terms are ANDed; each must match some line of the item.
    return all(any(re.search(term, line, re.IGNORECASE) for line in lines) for term in re.findall(r'"([^"]*)"', regex))


def test_catalogue_is_valid():
    raw = vendor_targets.catalogue()
    assert vendor_targets.validate(raw) == []
    assert {target.group for target in vendor_targets.targets().values()} == {group["id"] for group in raw["groups"]}
    broken = {**raw, "presets": {"caster": ["no-such-target"]}, "targets": raw["targets"] + [raw["targets"][0]]}
    problems = vendor_targets.validate(broken)
    assert any("duplicate id boots-ms" in p for p in problems) and any("no-such-target" in p for p in problems)


@pytest.mark.parametrize("target_id", TARGETS)
def test_pattern_matches_exactly_its_wording(target_id, corpus):
    target = vendor_targets.targets()[target_id]
    for values in value_sets():
        short = re.compile(target.pattern.format_map(values), re.IGNORECASE)
        full = re.compile(exact(target, values), re.IGNORECASE)
        wrong = [line for line in corpus if bool(short.search(line)) != bool(full.search(line))]
        assert not wrong, (target.pattern.format_map(values), wrong[:8])
    ones = re.compile(target.pattern.format_map(value_sets()[-1]), re.IGNORECASE)
    assert any(ones.search(line) for line in corpus), "the wording is on no vendor item"
    assert ones.search(target.example), target.example
    assert not ones.search(target.near_miss), target.near_miss


def spawn_classes(data, rx) -> dict[str, int]:
    """{item class name: lowest item level} for the classes a vendor item with a line rx matches can
    be: prefixes and suffixes by their spawn weights on the class's bases, implicits by their bases,
    and base names themselves."""
    names = {key: value.get("name", key) for key, value in data.item_classes.items()}
    bases = [base for base in data.bases.values()
             if base.get("release_state", "released") == "released" and base.get("name") and base.get("item_class") in names]
    implicit_of = defaultdict(list)
    for base in bases:
        for key in base.get("implicits", ()):
            implicit_of[key].append(base)
    found: dict[str, int] = {}

    def note(base, level):
        name = names[base["item_class"]]
        found[name] = min(found.get(name, 999), level)

    for key, mod in data.mods.items():
        lines = [value.join(words) for words, _ in goals._translations(mod) for value in ("3", "25")]
        if not any(rx.search(line) for line in lines):
            continue
        level = mod.get("required_level") or 1
        for base in implicit_of.get(key, ()):
            note(base, max(level, base.get("drop_level") or 1))
        if mod.get("generation_type") in ("prefix", "suffix"):
            for base in bases:
                if base.get("domain") == mod.get("domain") and data.spawn_weight(mod, base.get("tags", ())) > 0:
                    note(base, level)
    for base in bases:
        if rx.search(base["name"]):
            note(base, base.get("drop_level") or 1)
    return found


@pytest.mark.parametrize("target_id", TARGETS)
def test_classes_and_first_level_come_from_repoe(target_id, vendor_data):
    target = vendor_targets.targets()[target_id]
    found = spawn_classes(vendor_data, re.compile(exact(target, value_sets()[-1]), re.IGNORECASE))
    assert sorted(found) == sorted(target.classes), sorted(found.items())
    assert min(found.values()) == target.min_level, sorted(found.items())


def test_presets_leave_noisy_targets_opt_in():
    """Elemental resistance rolls on nearly every armour and jewellery piece, and cast speed, spell
    damage and mana also light up caster weapons with nothing else: no preset or default picks them,
    and they stay in the catalogue to tick by hand."""
    noisy = {"res-ele", "cast-speed", "spell-damage", "mana"}
    assert noisy <= set(vendor_targets.targets())
    for name, picks in vendor_targets.presets().items():
        assert not noisy & set(picks), name
    assert not noisy & set(vendor_targets.default_picks())
    known = vendor_targets.targets()
    assert {pick for pick in vendor_targets.presets()["caster"] if known[pick].group == "caster"} == {
        "spell-all", "spell-fire", "spell-cold", "spell-lightning"}


@pytest.mark.parametrize("level", [1, 16, 33, 51, 90])
def test_every_preset_is_one_search(level):
    for name, picks in [("default", vendor_targets.default_picks()), *vendor_targets.presets().items()]:
        found = vendor_targets.compile_picks(level, picks)
        assert len(found.cards) <= 1 and len(found.regex) <= 125, (name, len(found.regex))
    assert len(vendor.vendor_regex(level)) <= 80


def test_capped_placeholders_cover_every_roll(vendor_data):
    """vendor.MAXIMUMS leaves longer numbers out of a minimum: no movement speed line rolls that high."""
    rolls = [stat["max"] for mod in vendor_data.mods.values() for words, _ in goals._translations(mod)
             if "#".join(words).casefold() == "#% increased movement speed" for stat in mod.get("stats", ())]
    assert rolls and max(rolls) <= vendor.MAXIMUMS["movement"]


def test_default_picks_keep_the_profile_search():
    assert vendor_targets.load_picks("Sorceress") is None
    # In catalogue order, like every list of picks.
    assert vendor_targets.default_picks() == ["boots-ms", "charms", "spell-all", "spell-fire", "spell-lightning",
                                              "projectile-levels"]
    for level in (1, 16, 33, 51, 90):
        found = vendor_targets.search(level, "Sorceress")
        assert found.default and found.regex == vendor.vendor_regex(level)
        assert [card.regex for card in found.cards] == [found.regex]


@pytest.mark.parametrize("level", [16, 33, 51])
def test_default_picks_compiled_find_what_the_profile_finds(level, corpus):
    """The same picks compiled from the catalogue highlight the same vendor lines as the profile,
    except movement speed while sprinting, which the target leaves out on purpose."""
    profile = re.findall(r'"([^"]*)"', vendor.vendor_regex(level))
    picked = re.findall(r'"([^"]*)"', vendor_targets.compile_picks(level, vendor_targets.default_picks()).regex)
    assert len(profile) == len(picked) == 1
    old, new = re.compile(profile[0], re.IGNORECASE), re.compile(picked[0], re.IGNORECASE)
    differ = [line for line in corpus if bool(old.search(line)) != bool(new.search(line))]
    assert all("sprinting" in line for line in differ), differ[:5]


def test_owner_example_compiles_into_one_search():
    """Wands and staves with spell levels, boots with speed, an amulet with Spirit."""
    found = vendor_targets.compile_picks(20, ["boots-ms", "spell-all", "spell-lightning", "spirit"])
    assert len(found.cards) == 1 and len(found.regex) <= 80
    # Cards list their picks by priority, then in catalogue order.
    assert found.cards[0].picks == ("boots-ms", "spirit", "spell-all", "spell-lightning")
    assert highlighted(found.regex, "Item Class: Wands", "+2 to Level of all Spell Skills")
    assert highlighted(found.regex, "Item Class: Boots", "15% increased Movement Speed")
    assert not highlighted(found.regex, "Item Class: Boots", "10% increased Movement Speed")
    assert highlighted(found.regex, "Item Class: Amulets", "+30 to Spirit")
    assert not highlighted(found.regex, "Item Class: Wands", "+2 to Level of all Cold Spell Skills")


def test_picks_wait_until_their_mods_can_roll():
    found = vendor_targets.compile_picks(3, ["boots-ms", "spell-all", "extra-projectile"])
    assert found.waiting == ("spell-all", "extra-projectile") and found.cards[0].picks == ("boots-ms",)
    assert not highlighted(found.regex, "+1 to Level of all Spell Skills")
    assert vendor_targets.compile_picks(3, ["spell-all"]).regex == ""
    later = vendor_targets.compile_picks(60, ["boots-ms", "spell-all", "extra-projectile"])
    assert later.waiting == () and later.cards[0].picks == ("boots-ms", "spell-all", "extra-projectile")


def test_bands_set_the_numbers():
    picks = ["boots-ms", "life", "res-ele"]
    early, late = vendor_targets.compile_picks(10, picks), vendor_targets.compile_picks(60, picks)
    assert highlighted(early.regex, "+12 to maximum Life") and not highlighted(late.regex, "+45 to maximum Life")
    assert highlighted(late.regex, "+65 to maximum Life") and highlighted(late.regex, "+21% to Cold Resistance")
    assert not highlighted(late.regex, "+20% to Cold Resistance") and highlighted(early.regex, "+6% to Cold Resistance")
    assert (early.band, late.band) == ("1–15", "51+")


def test_every_pick_splits_into_searches_in_priority_order():
    every = list(vendor_targets.targets())
    found = vendor_targets.compile_picks(70, list(reversed(every)))
    assert len(found.cards) >= 2
    assert all(len(card.regex) <= vendor.SEARCH_LIMIT for card in found.cards)
    assert sorted(pick for card in found.cards for pick in card.picks) == sorted(every)
    priority = {key: target.priority for key, target in vendor_targets.targets().items()}
    # The first search holds every top-priority pick, so the search copied on entering town has them.
    assert {pick for pick in every if priority[pick] <= 2} <= set(found.cards[0].picks)
    assert found.regex == found.cards[0].regex
    for card in found.cards:
        for pick in card.picks:
            assert highlighted(card.regex, vendor_targets.targets()[pick].example), pick


def test_gates_apply_to_every_card(monkeypatch):
    config = {"bands": [{"level": 1, "movement": 10}], "patterns": ["x"], "gates": ["!^Rarity: Unique$"]}
    monkeypatch.setattr(vendor, "profiles", lambda: {"gated-test": config})
    found = vendor_targets.compile_picks(70, list(vendor_targets.targets()), "gated-test")
    assert len(found.cards) >= 2
    assert all(card.regex.endswith(' "!^Rarity: Unique$"') and len(card.regex) <= 250 for card in found.cards)


def test_picks_are_saved_per_class_in_the_data_folder():
    path = paths.home() / vendor_targets.PICKS_FILE
    assert path.is_relative_to(paths.home())
    try:
        vendor_targets.save_picks("Mercenary", ["melee-levels", "boots-ms", "boots-ms"])
        vendor_targets.save_picks("Witch", [])
        assert vendor_targets.load_picks("Mercenary") == ["boots-ms", "melee-levels"]
        assert vendor_targets.load_picks("Witch") == [] and vendor_targets.search(20, "Witch").cards == ()
        assert vendor_targets.load_picks("Sorceress") is None
        # Picking exactly the defaults goes back to the profile's own search.
        vendor_targets.save_picks("Mercenary", list(reversed(vendor_targets.default_picks())))
        assert vendor_targets.load_picks("Mercenary") is None
        with pytest.raises(ValueError, match="Unknown vendor target: nope"):
            vendor_targets.save_picks("Witch", ["nope"])
        saved = json.loads(path.read_text(encoding="utf-8"))
        assert saved == {"version": 1, "classes": {"Witch": []}}
        vendor_targets.save_picks("Witch", None)
        assert vendor_targets.load_picks("Witch") is None
    finally:
        path.unlink(missing_ok=True)


def test_item_check_tries_every_vendor_search():
    found = vendor_targets.compile_picks(70, list(vendor_targets.targets()))
    rows = [row for row in item_check.collect_searches(lambda: None, found) if row["kind"] == "vendor"]
    assert [row["regex"] for row in rows] == [card.regex for card in found.cards]
    assert rows[1]["name"] == f"Vendor search · levels 51+ · search 2 of {len(found.cards)}"


def test_companion_api_saves_picks_and_recopies(tmp_path, content, monkeypatch):
    copied = Queue()
    monkeypatch.setenv("POE2AGENT_VENDOR_AUTO_COPY", "1")
    monkeypatch.setattr(vendor, "copy_to_clipboard", copied.put)
    monkeypatch.setattr(server, "POLL_SECONDS", 0.01)
    path = paths.home() / vendor_targets.PICKS_FILE
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), info(1, ": Hero (Stormweaver) is now level 12")])
    try:
        with TestClient(server.create_app(companion)) as client:
            assert copied.get(timeout=3) == vendor.vendor_regex(12)
            view = client.get("/api/vendor-targets").json()
            assert view["characterClass"] == "Sorceress" and view["default"] and view["band"] == "1–15"
            assert view["picks"] == view["defaultPicks"] == vendor_targets.default_picks()
            rows = {row["id"]: row for group in view["groups"] for row in group["targets"]}
            assert rows["spell-all"]["picked"] and rows["spell-all"]["ready"]
            assert not rows["spirit"]["picked"] and not rows["spirit"]["ready"] and rows["spirit"]["minLevel"] == 16

            target = "/api/vendor-targets"
            assert client.post(target, content=b"{}").status_code == 415
            assert client.post(target, json={"picks": ["nope"]}).status_code == 400
            assert client.post(target, json={"preset": "nope"}).status_code == 400
            picks = ["boots-ms", "spell-all", "spirit"]
            view = client.post(target, json={"picks": picks}).json()
            assert not view["default"] and view["picks"] == ["boots-ms", "spirit", "spell-all"] and len(view["cards"]) == 1
            regex = vendor_targets.compile_picks(12, picks).regex
            # Spirit cannot roll before level 16: it waits outside the search.
            assert view["cards"][0]["regex"] == regex and view["cards"][0]["labels"] == ["Movement speed", "Level of all spell skills"]
            assert view["waiting"] == ["Spirit"]
            assert copied.get(timeout=3) == regex
            state = client.get("/api/state").json()["vendorSearch"]
            assert state["regex"] == regex and state["cards"][0]["length"] == len(regex)

            every = list(vendor_targets.targets())
            view = client.post(target, json={"picks": every}).json()
            assert len(view["cards"]) >= 2 and copied.get(timeout=3) == view["cards"][0]["regex"]
            assert client.post("/api/vendor-regex/copy", json={"card": 1}).json()["card"] == 1
            assert copied.get(timeout=3) == view["cards"][1]["regex"]

            view = client.post(target, json={"preset": "minion"}).json()
            assert view["picks"] == [pick for pick in every if pick in vendor_targets.presets()["minion"]]
            assert client.post(target, json={"reset": True}).json()["default"]
            assert client.get("/api/state").json()["vendorSearch"]["regex"] == vendor.vendor_regex(12)
    finally:
        companion.tracker.close()
        path.unlink(missing_ok=True)
