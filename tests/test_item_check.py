"""Item check: search evaluation, the PoB comparison, the verdict and the companion route."""

import os
import time

import pytest
from starlette.testclient import TestClient

from poe2agent import item_check, trade_study, vendor
from poe2agent.bridge import BridgeError
from poe2agent.companion import server
from poe2agent.service import Session
from test_companion import content, info, make, zone  # noqa: F401 - content is a fixture

BOOTS = """Item Class: Boots
Rarity: Rare
Gale Stride
Velvet Slippers
--------
Energy Shield: 30
--------
Requires: Level 20
--------
Item Level: 24
--------
15(10-15)% increased Movement Speed
+27(21-28)% to Cold Resistance
+40 to maximum Energy Shield
"""


def lines(text=BOOTS):
    return item_check.item_lines(text)


def test_quoted_terms_are_anded_and_case_insensitive():
    assert item_check.search_matches('"COLD RES" "movement speed"', lines())
    assert not item_check.search_matches('"cold res" "fire res"', lines())
    assert item_check.search_matches('"^item class: boots$"', lines())


def test_ranged_roll_matches_a_threshold_written_for_the_plain_value():
    # "+27(21-28)%" is read as "+27%" too, as the game reads the displayed value.
    assert item_check.search_matches(r'"\+2[5-9]% to Cold"', lines())
    assert not item_check.search_matches(r'"\+(29|3\d)% to Cold"', lines())
    # A term that expects the range still matches the copied line as it is.
    assert item_check.search_matches(r'"27\(21-28\)%"', lines())


def test_negated_term_must_match_no_line():
    assert item_check.search_matches('"cold res" "!^corrupted$"', lines())
    assert not item_check.search_matches('"cold res" "!^corrupted$"', lines(BOOTS + "--------\nCorrupted\n"))
    assert not item_check.search_matches('"!movement"', lines())


def test_invalid_pattern_is_an_error_row_not_a_crash():
    rows = item_check.evaluate([{"kind": "goal", "name": "Broken", "regex": '"(cold"'},
                                {"kind": "goal", "name": "Missing data", "error": "no RePoE"}], BOOTS)
    assert [row["matched"] for row in rows] == [False, False]
    assert "not a valid pattern" in rows[0]["error"] and rows[1]["error"] == "no RePoE"


def test_vendor_search_for_the_level_band_lights_up_ranged_movement_speed():
    search = vendor.vendor_search(20)
    rows = item_check.evaluate([{"kind": "vendor", "name": "Vendor", "regex": search.regex}], BOOTS)
    assert rows == [{"kind": "vendor", "name": "Vendor", "matched": True}]
    slow = "Item Class: Boots\nRarity: Magic\nVelvet Slippers\n--------\nItem Level: 24\n--------\n14(10-15)% increased Movement Speed\n"
    assert not item_check.search_matches(search.regex, lines(slow))
    assert item_check.search_matches(search.regex, lines(slow.replace("14(10-15)", "15(10-15)")))


def test_vendor_search_skips_resistances_and_stats_but_keeps_spell_levels_and_charms():
    search = vendor.vendor_search(20)

    def item(item_class, *mods, base="Thing"):
        return lines(f"Item Class: {item_class}\nRarity: Magic\n{base}\n--------\nItem Level: 24\n--------\n" + "\n".join(mods) + "\n")

    assert not item_check.search_matches(search.regex, item("Rings", "+25(21-28)% to Fire Resistance"))
    assert not item_check.search_matches(search.regex, item("Amulets", "+40(35-44) to maximum Life", "+12(9-12) to Intelligence"))
    assert not item_check.search_matches(search.regex, item("Wands", "+12(9-12) to Intelligence", "12(9-12)% increased Cast Speed"))
    assert item_check.search_matches(search.regex, item("Wands", "+1 to Level of all Lightning Spell Skills"))
    assert item_check.search_matches(search.regex, item("Staves", "+2 to Level of all Spell Skills"))
    assert not item_check.search_matches(search.regex, item("Wands", "+1 to Level of all Cold Spell Skills"))
    assert item_check.search_matches(search.regex, item("Charms", "Used when you become Stunned", base="Stone Charm"))


def test_parse_text_reads_class_rarity_level_and_mods():
    item = item_check.parse_text(BOOTS + "--------\nCorrupted\n")
    assert item["itemClass"] == "Boots" and item["rarity"] == "Rare" and item["itemLevel"] == 24
    assert item["name"] == "Gale Stride" and item["base"] == "Velvet Slippers" and item["corrupted"]
    assert [mod["line"] for mod in item["mods"]] == [
        "15(10-15)% increased Movement Speed", "+27(21-28)% to Cold Resistance", "+40 to maximum Energy Shield"]


def build(dps=(100, 100), ehp=(1000, 1000), slot="Boots"):
    return item_check.build_changes({"slot": slot, "summary": {
        "CombinedDPS": {"before": dps[0], "after": dps[1]},
        "TotalEHP": {"before": ehp[0], "after": ehp[1]},
        "ColdResist": {"before": 40, "after": 67},
    }})


KEEP = {"kind": "keep", "name": "Stash keep search · Boots", "matched": True}
VENDOR = {"kind": "vendor", "name": "Vendor search", "matched": True}


def test_verdict_equips_a_meaningful_upgrade():
    result = item_check.verdict(build(dps=(100, 110)), [KEEP])
    assert result["action"] == "equip" and result["reason"] == "DPS +10%, EHP +0% in Boots"
    assert item_check.verdict(build(ehp=(1000, 1100), dps=(100, 98)), [])["action"] == "equip"


def test_verdict_keeps_a_matched_search_when_the_upgrade_costs_too_much():
    result = item_check.verdict(build(dps=(100, 120), ehp=(1000, 800)), [KEEP, VENDOR])
    assert result == {"action": "keep", "label": "Keep", "reason": "Matches Stash keep search · Boots"}
    sell = {"kind": "sell", "name": "T15 · High", "matched": True}
    assert item_check.verdict(None, [sell])["action"] == "keep"


def test_verdict_sells_the_rest():
    assert item_check.verdict(build(dps=(100, 102)), [VENDOR]) == {
        "action": "sell", "label": "Sell", "reason": "No keep search or sell tier matches; not an upgrade for the build"}
    # The vendor search alone does not keep an item; without a build it says to compare by hand.
    assert "vendor search" in item_check.verdict(None, [VENDOR])["reason"]
    assert item_check.verdict(None, [{**KEEP, "matched": False}])["action"] == "sell"


class FakeBridge:
    pob_dir = None
    generation = 1

    def __init__(self, fail=None):
        self.calls, self.fail, self.closed = [], fail, False

    def transaction(self):
        from contextlib import nullcontext

        return nullcontext()

    def call(self, cmd, **params):
        self.calls.append(cmd)
        if cmd == self.fail:
            raise BridgeError("PoB could not recognise the item base.\nmore detail")
        if cmd == "parse_item":
            return {"rarity": "RARE", "base": "Velvet Slippers", "unsupportedLines": ["Odd line"],
                    "modLines": [{"kind": "explicit", "line": "Odd line", "understood": False}]}
        if cmd == "item_whatif":
            assert params["metrics"] == list(item_check.METRICS)
            return {"slot": "Boots", "summary": {"CombinedDPS": {"before": 100, "after": 120}}}
        return {}

    def close(self):
        self.closed = True


def checker(tmp_path, bridge):
    session = Session(bridge=bridge, state_dir=tmp_path / "state", persist=False)
    return item_check.PobCheck(session_factory=lambda: session), session


def test_without_a_saved_build_only_the_item_is_parsed(tmp_path):
    bridge = FakeBridge()
    check, _ = checker(tmp_path, bridge)
    result = check.run(BOOTS)
    assert bridge.calls == ["parse_item"]
    assert result["whatif"] is None and result["notes"] == [item_check.NO_BUILD]
    report = item_check.report(BOOTS, [], result)
    assert report["build"] is None and report["item"]["unsupported"] == ["Odd line"]
    assert report["item"]["parsedBy"] == "pob" and report["verdict"]["action"] == "sell"
    assert report["notes"] == [item_check.NO_BUILD]
    check.close()
    assert bridge.closed


def test_saved_build_is_compared_and_reloaded_when_it_changes(tmp_path):
    bridge = FakeBridge()
    check, session = checker(tmp_path, bridge)
    session.state_dir.mkdir(parents=True)
    session.state_file.write_text('<PathOfBuilding2 buildName="Test"/>')
    result = check.run(BOOTS)
    assert bridge.calls == ["parse_item", "load_xml", "item_whatif"]
    assert item_check.report(BOOTS, [], result)["verdict"]["action"] == "equip"
    check.run(BOOTS)
    assert bridge.calls.count("load_xml") == 1
    stat = session.state_file.stat()
    os.utime(session.state_file, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    check.run(BOOTS)
    assert bridge.calls.count("load_xml") == 2
    assert not session.state_file.with_suffix(".tmp").exists()  # the companion never saves the build


def test_copied_roll_is_shown_instead_of_pobs_range_template():
    text = ("Item Class: Wands\nRarity: Magic\nVolatile Wand\n--------\nItem Level: 40\n--------\n"
            "+2(1-2) to Level of all Lightning Spell Skills")
    pob_item = {"modLines": [{"line": "+(1-2) to Level of all Lightning Spell Skills", "understood": True}]}
    mods = item_check.describe_item(text, pob_item)["mods"]
    assert mods == [{"line": "+2(1-2) to Level of all Lightning Spell Skills", "kind": "explicit", "understood": True}]


def test_pob_failures_become_notes(tmp_path):
    check, _ = checker(tmp_path, FakeBridge(fail="parse_item"))
    result = check.run(BOOTS)
    assert result["item"] is None
    assert result["notes"] == ["Path of Building could not read the item: PoB could not recognise the item base."]
    assert item_check.report(BOOTS, [], result)["item"]["parsedBy"] == "text"


class FakeStore:
    settings = {"selected": "boots", "goals": {"boots": {"name": "Boots"}, "fast": {"name": "Fast boots"},
                                                 "broken": {"name": "Broken"}}}

    def compile(self, goal=None):
        if goal is None:
            return {"name": "Boots", "regex": '"cold res"'}
        if goal == "broken":
            raise ValueError("Unknown modifier")
        return {"name": "Fast boots", "regex": '"movement speed" "!^corrupted$"'}


class FakeChecker:
    def __init__(self, result=None, delay=0.0):
        self.result = result or {"item": None, "whatif": None, "notes": [item_check.NO_BUILD]}
        self.delay, self.texts = delay, []

    def run(self, text):
        self.texts.append(text)
        time.sleep(self.delay)
        return self.result

    def close(self):
        pass


@pytest.fixture
def companion(tmp_path, content, monkeypatch):
    monkeypatch.setattr(server, "_search_store", FakeStore)
    monkeypatch.setattr(trade_study, "sell_tiers", lambda: {"targets": [
        {"name": "T15 corrupted", "study": {"tiers": [{"name": "High", "regex": '"Tier 15\\)$"'}]}, "jackpots": []}]})
    companion = make(tmp_path, content, [zone(0, "G1_1", 1), info(1, ": Hero (Sorceress) is now level 20")])
    companion.item_checker = FakeChecker()
    yield companion
    companion.tracker.close()


PATH = "/api/item-check"


def test_route_accepts_json_only_and_limits_pasted_text(companion):
    with TestClient(server.create_app(companion)) as client:
        assert client.post(PATH, content=BOOTS, headers={"Content-Type": "text/plain"}).status_code == 415
        assert client.post(PATH, data={"text": BOOTS}).status_code == 415
        assert client.post(PATH, json={"text": 5}).status_code == 400
        assert client.post(PATH, json={"text": "x" * (item_check.TEXT_LIMIT + 1)}).status_code == 413
        response = client.post(PATH, json={"text": "not an item"})
        assert response.status_code == 200 and response.json()["checked"] is False
    assert companion.item_checker.texts == []


def test_route_checks_pasted_text_without_a_build(companion, monkeypatch):
    monkeypatch.setattr(vendor, "read_game_clipboard", lambda: pytest.fail("pasted text must not read the clipboard"))
    with TestClient(server.create_app(companion)) as client:
        result = client.post(PATH, json={"text": BOOTS}).json()
    assert result["checked"] and result["build"] is None
    assert result["item"]["itemClass"] == "Boots" and result["item"]["itemLevel"] == 24
    matched = {row["name"]: row["matched"] for row in result["searches"]}
    assert matched == {"Stash keep search · Boots": True, "Fast boots": True, "Broken": False,
                       "T15 corrupted · High": False, "Vendor search · levels 16–32": True}
    assert next(row for row in result["searches"] if row["name"] == "Broken")["error"] == "Unknown modifier"
    assert result["verdict"] == {"action": "keep", "label": "Keep",
                                 "reason": "Matches Stash keep search · Boots and 1 more"}
    assert result["notes"] == [item_check.NO_BUILD]


def test_route_reads_the_clipboard_on_tap_and_handles_a_missing_one_softly(companion, monkeypatch):
    def missing():
        raise ValueError("No Path of Exile process with a local X display")

    monkeypatch.setattr(vendor, "read_game_clipboard", missing)
    with TestClient(server.create_app(companion)) as client:
        response = client.post(PATH, json={})
        assert response.status_code == 200
        assert response.json() == {"checked": False, "error": "No Path of Exile process with a local X display",
                                   "hint": "Start the game, copy an item with Ctrl+C, then tap again."}
        monkeypatch.setattr(vendor, "read_game_clipboard", lambda: BOOTS)
        assert client.post(PATH, json={}).json()["checked"] is True
    assert companion.item_checker.texts == [BOOTS]


def test_route_verdict_uses_the_pob_comparison(companion):
    companion.item_checker = FakeChecker({"item": None, "notes": [], "whatif": {"slot": "Boots", "summary": {
        "CombinedDPS": {"before": 100, "after": 100}, "TotalEHP": {"before": 1000, "after": 1200}}}})
    with TestClient(server.create_app(companion)) as client:
        result = client.post(PATH, json={"text": BOOTS}).json()
    assert result["verdict"] == {"action": "equip", "label": "Equip", "reason": "EHP +20%, DPS +0% in Boots"}
    assert [row["key"] for row in result["build"]["changes"]] == ["CombinedDPS", "TotalEHP"]


def test_slow_pob_times_out_into_a_note(companion, monkeypatch):
    monkeypatch.setattr(item_check, "POB_TIMEOUT", 0.05)
    companion.item_checker = FakeChecker(delay=0.5)
    with TestClient(server.create_app(companion)) as client:
        result = client.post(PATH, json={"text": BOOTS}).json()
    assert result["checked"] and result["build"] is None
    assert "did not answer" in result["notes"][0]
    assert result["verdict"]["action"] == "keep"
