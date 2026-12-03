"""Mapping mode: map instances, the map card, the session, experience per hour, the map notes and
the hideout's Trade panel. Every log line here is synthetic: the character is ExampleSorceress and
no line comes from a real player."""

from __future__ import annotations

import pytest

from poe2agent.companion import maps, trade
from poe2agent.companion.areas import place
from poe2agent.companion.views import live_state
from test_companion_campaign_signals import HERO, SHIPPED, Log, begun, companion_for


class MapLog(Log):
    def enter(self, area: str, level: int, stay: int = 120, seed: int = 1) -> MapLog:
        self.line(f'Generating level {level} area "{area}" with seed {seed}', "DEBUG", gap=stay)
        return self


def test_a_bare_patch_number_in_the_notes_is_labelled():
    assert maps.patch_labelled('Abyss tier C, "fan favorite, but inefficient" (0.4)') == 'Abyss tier C, "fan favorite, but inefficient" (patch 0.4)'
    assert maps.patch_labelled("breach list (S+); Abyss tier B (0.3.1)") == "breach list (S+); Abyss tier B (patch 0.3.1)"
    assert maps.patch_labelled("no patch here (S+)") == "no patch here (S+)"
    assert maps.patch_labelled(None) is None


def after_campaign() -> MapLog:
    """A character past the campaign: the run finishes on entering the first map."""
    log = MapLog()
    log.lines, log.seconds = begun().lines, begun().seconds
    log.enter("G4_11_2", 50, seed=7).enter("HideoutCanal", 65, seed=8)
    return log


def mapping_log() -> MapLog:
    log = after_campaign()
    log.enter("MapAugury", 79, stay=60, seed=11)  # 60 s in the hideout first
    log.enter("HideoutCanal", 65, stay=200, seed=8)  # Augury: 200 s, then a portal out
    log.enter("MapAugury", 79, stay=30, seed=11)  # back into the same Augury
    log.enter("HideoutCanal", 65, stay=100, seed=8)  # Augury: 300 s in all
    log.enter("MapWillow", 78, stay=40, seed=12)
    log.line(f": {HERO} has been slain.", gap=90)
    log.enter("HideoutCanal", 65, stay=160, seed=8)  # Willow: 250 s, one death
    log.enter("MapAugury", 80, stay=50, seed=13)  # a second Augury, being played
    return log


def test_instances_join_portal_trips_and_count_deaths(tmp_path):
    companion = companion_for(tmp_path, mapping_log())
    tracker = companion.tracker
    assert tracker.active_run() is None, "the campaign run finished on the first map"
    visits = tracker.db.execute("select * from visits where run_id = 0 order by entered").fetchall()
    deaths = tracker.db.execute("select time, area from deaths where run_id = 0").fetchall()
    found = maps.instances(list(visits), deaths, tracker.cutoff(tracker.entered + 20))
    assert [(i["area"], round(i["seconds"]), i["entries"], i["deaths"]) for i in found] == [
        ("MapAugury", 300, 2, 0), ("MapWillow", 250, 1, 1), ("MapAugury", 20, 1, 0)]
    assert found[0]["hideoutBefore"] is None and found[1]["hideoutBefore"] == 40 and found[2]["hideoutBefore"] == 50


def test_the_map_card_times_the_map_against_the_players_own_average(tmp_path):
    companion = companion_for(tmp_path, mapping_log())
    tracker = companion.tracker
    state = live_state(tracker, SHIPPED, now=tracker.entered + 20)
    mapping = state["maps"]
    card = mapping["map"]
    assert mapping["kind"] == "map" and card["area"] == "MapAugury"
    assert card["tier"] == 16 and card["tierWords"] == "T16"
    assert card["name"] in ("Augury",), "the game's base name, or the one made from the id"
    assert (card["count"], card["ordinal"], card["average"], card["best"]) == (1, 2, 300, 300)
    assert card["record"] == "2nd time · avg 5:00 · best 5:00"
    assert card["pace"] == "good" and card["deaths"] == 0 and card["special"] is None
    session = mapping["session"]
    assert session["maps"] == 3 and session["deaths"] == 1 and session["averageSeconds"] == 275
    assert session["slowest"]["seconds"] == 300 and session["hideoutSeconds"] == 45


def test_the_hideout_shows_the_last_map_and_a_long_pause_starts_a_new_session(tmp_path):
    log = mapping_log().enter("HideoutCanal", 65, stay=240, seed=8)
    companion = companion_for(tmp_path, log)
    tracker = companion.tracker
    mapping = live_state(tracker, SHIPPED, now=tracker.entered + 5)["maps"]
    assert mapping["kind"] == "hideout" and mapping["map"] is None
    assert mapping["lastMap"]["area"] == "MapAugury" and mapping["lastMap"]["seconds"] == 240
    assert mapping["lastMap"]["pace"] == "good", "4:00 against the first Augury's 5:00"
    log.enter("MapWillow", 78, stay=3600, seed=14)  # an hour later
    companion = companion_for(tmp_path / "later", log)
    later = live_state(companion.tracker, SHIPPED, now=companion.tracker.entered + 5)["maps"]
    assert later["session"]["maps"] == 1, "the pause started a new session"
    assert later["map"]["record"].startswith("2nd time"), "averages reach across sessions"


def test_the_hideout_offers_both_mapping_keep_searches(tmp_path, monkeypatch):
    from poe2agent import mapping_mods

    # The shipped catalogue fits in one search: no switch, the hideout entry copy is enough.
    assert len(mapping_mods.compile_cards()["cards"]) == 1 and maps.keep_switch(mapping_mods.GOAL) is None
    in_hideout = companion_for(tmp_path / "one", mapping_log().enter("HideoutCanal", 65, stay=240, seed=8)).state()["maps"]
    assert in_hideout["kind"] == "hideout" and not in_hideout.get("keepSearch")
    # A catalogue that needs two searches gets the switch.
    cards = [{"id": "mapping-keep", "short": "Tablets & waystones", "length": 246},
             {"id": "mapping-more", "short": "More rewards", "length": 95}]
    monkeypatch.setattr(maps, "_keep_cards", lambda *_: tuple((card["id"], card["short"], card["length"]) for card in cards))
    switch = maps.keep_switch(mapping_mods.GOAL)
    assert switch["auto"] is True, "search 1 is copied on hideout entry while it is the selected goal"
    assert [(c["id"], c["number"], c["label"]) for c in switch["cards"]] == [
        ("mapping-keep", 1, "Tablets & waystones"), ("mapping-more", 2, "More rewards")]
    assert [c["length"] for c in switch["cards"]] == [card["length"] for card in cards]
    assert all("regex" not in card for card in switch["cards"]), "the server compiles the search from its ID"
    assert maps.keep_switch("generic-loot")["auto"] is False, "another goal: the switch copies only on a tap"
    # The server adds the switch in the hideout (the scratch home selects the default goal), not in a map.
    hideout = companion_for(tmp_path, mapping_log().enter("HideoutCanal", 65, stay=240, seed=8)).state()["maps"]
    assert hideout["kind"] == "hideout" and hideout["keepSearch"] == switch
    in_map = companion_for(tmp_path / "map", mapping_log()).state()["maps"]
    assert in_map["kind"] == "map" and "keepSearch" not in in_map


def test_a_pinnacle_map_gets_its_bosses_and_only_a_documented_sketch(tmp_path):
    companion = companion_for(tmp_path, after_campaign().enter("MapUberBoss_JadeCitadel", 80, seed=21))
    card = live_state(companion.tracker, SHIPPED, now=companion.tracker.entered + 5)["maps"]["map"]
    assert card["special"] == "pinnacle" and "Manoki, the Chosen" in card["bosses"]
    assert card["layout"] is None, "the Jade Isles' layout is not documented"
    companion = companion_for(tmp_path / "ritual", after_campaign().enter("MapUberBoss_Ritual", 80, seed=22))
    card = live_state(companion.tracker, SHIPPED, now=companion.tracker.entered + 5)["maps"]["map"]
    assert card["layout"]["shape"] == "ring" and card["notes"]["sources"]
    companion = companion_for(tmp_path / "plain", after_campaign().enter("MapAugury", 79, seed=23))
    card = live_state(companion.tracker, SHIPPED, now=companion.tracker.entered + 5)["maps"]["map"]
    assert card["special"] is None and card["bosses"] == [] and card["layout"] is None


def test_xp_per_hour_leaves_out_afk_and_gaps():
    levels = [
        {"time": 0.0, "character": HERO, "level": 90},
        {"time": 3600.0, "character": HERO, "level": 91},
        {"time": 9000.0, "character": HERO, "level": 92},
        {"time": 9500.0, "character": "Someone", "level": 50},
    ]
    need90 = maps.XP_TOTAL[90] - maps.XP_TOTAL[89]
    need91 = maps.XP_TOTAL[91] - maps.XP_TOTAL[90]
    assert maps.xp_for_level(90) == need90 and maps.xp_for_level(100) is None
    away = [(4000.0, 5800.0)]  # 30 minutes AFK in the second level
    rate = maps.xp_rate(levels, HERO, away, now=9000.0 + 600)
    assert rate["level"] == 92 and rate["levels"] == 2
    assert rate["rate"] == round((need90 + need91) / (3600 + 3600) * 3600)
    need92 = maps.XP_TOTAL[92] - maps.XP_TOTAL[91]
    assert rate["minutes"] == round((need92 / rate["rate"] * 3600 - 600) / 60, 1)
    assert "death" in rate["note"]
    assert maps.xp_rate(levels[:1], HERO, [], now=100.0)["rate"] is None
    assert maps.xp_rate([], HERO, [], now=1.0) is None


def test_area_kinds_names_and_tiers():
    assert [place(a).kind for a in ("MapAugury", "HideoutCanal", "MapHideoutPrison_Claimable", "Abyss_Hub", "SanctumFoyer_1_1", "G4_town", "G2_3")] == [
        "map", "hideout", "hideout", "hub", "sanctum", "town", "campaign"]
    assert maps.special("MapUberBoss_JadeCitadel") == "pinnacle" and maps.special("MapUniqueUntaintedParadise") == "unique"
    assert maps.special("MapAugury") is None
    assert maps.tier(79) == 15 and maps.tier(60) is None
    assert maps.ordinal(1) == "1st" and maps.ordinal(12) == "12th" and maps.ordinal(23) == "23rd"
    assert maps.pace(100, None) is None and maps.pace(105, 100) == "even" and maps.pace(80, 100) == "good"


def test_map_name_falls_back_to_the_id(monkeypatch):
    monkeypatch.setattr(maps, "world_areas", lambda: {})
    assert maps.map_name("MapUberBoss_JadeCitadel") == "The Jade Isles", "the notes' name before the id"
    monkeypatch.setattr(maps, "notes_at", lambda path: {"maps": {}})
    assert maps.map_name("MapRazedFields") == "Razed Fields"
    assert maps.map_name("MapUberBoss_JadeCitadel") == "Jade Citadel"


def test_map_notes_need_sources_and_sketches_need_a_fixed_layout(tmp_path):
    good = {"maps": {"MapAugury": {"layout": "open", "sources": ["https://example.org/a"]}}}
    assert maps.notes_problems(good) == []
    assert maps.notes_problems({"maps": {"MapAugury": {"layout": "open"}}}) == ["MapAugury: needs the sources it comes from"]
    sketch = {"maps": {"MapAugury": {"sources": ["https://example.org"], "layout_sketch": {"shape": "arena", "boss": "centre"}}}}
    assert maps.notes_problems(sketch) == ["MapAugury: a layout sketch is only for a unique, pinnacle or fixed-layout map"]
    entry = {"layout_sketch": {"shape": "arena", "entrance": "south", "boss": "centre", "note": "boss in the middle"}, "confidence": "high"}
    layout = maps.sketch_layout("MapUberBoss_X", entry)
    assert layout == {"shape": "arena", "entrance": "south", "boss": "centre", "note": "boss in the middle", "confidence": "high"}
    assert maps.sketch_layout("MapAugury", entry) is None, "random layouts get no sketch"
    assert maps.sketch_layout("MapAugury", {**entry, "fixedLayout": True}) is not None
    path = tmp_path / "maps.yaml"
    path.write_text("maps:\n  MapAugury:\n    layout: open\n")
    with pytest.raises(Exception, match="sources"):
        maps.load_notes(path=path)


def test_shipped_map_notes_are_valid():
    loaded = maps.load_notes(SHIPPED)
    for area, entry in loaded["maps"].items():
        assert area.startswith("Map") and entry["sources"]


def test_the_map_card_carries_a_traced_layout_only_where_one_exists(tmp_path):
    companion = companion_for(tmp_path, after_campaign().enter("MapAugury", 79, seed=31))
    card = live_state(companion.tracker, SHIPPED, now=companion.tracker.entered + 5)["maps"]["map"]
    trace = card["trace"]
    assert trace["caption"] == "Layout as of 0.1 · PoE forum" and trace["patch"] == "0.1"
    assert trace["reference"].startswith("https://") and trace["path"].startswith("M") and trace["viewBox"].startswith("0 0 200 ")
    assert "same" in trace["fixed"], "the card knows why the layout counts as fixed"
    assert card["layout"] is None, "a traced layout is not a documented sketch"
    companion = companion_for(tmp_path / "willow", after_campaign().enter("MapWillow", 78, seed=32))
    card = live_state(companion.tracker, SHIPPED, now=companion.tracker.entered + 5)["maps"]["map"]
    assert card["trace"] is None, "nobody has traced Willow yet"


def test_traced_layouts_need_their_references_a_fixed_reason_and_closed_outlines(tmp_path):
    entry = {"viewBox": "0 0 200 94", "path": "M3 46 5 50 3 66Z", "references": ["https://www.poe2wiki.net/wiki/Augury"],
             "images": ["https://i.imgur.com/X6X3l03.png"], "fixed": "two screenshots show the same shape",
             "source": "poe2wiki", "captured": "2024-12-17", "patch": "0.1"}
    assert maps.layouts_problems({"layouts": {"MapAugury": entry}}) == []
    assert maps.layouts_problems({"layouts": {"MapAugury": {**entry, "path": "M3 46 5 50Z M1 2 3 4Z"}}}) == [
        "MapAugury: path must be closed M...Z outlines of at most 4000 bytes"], "no spaces between subpaths"
    no_fixed = {key: value for key, value in entry.items() if key != "fixed"}
    assert maps.layouts_problems({"layouts": {"MapAugury": no_fixed}}) == ["MapAugury: needs fixed"], "only fixed layouts, with the reason"
    for references in ([], ["poe2wiki"], "https://www.poe2wiki.net/wiki/Augury"):
        assert maps.layouts_problems({"layouts": {"MapAugury": {**entry, "references": references}}}) == [
            "MapAugury: needs the reference pages it was redrawn from (https URLs)"]
    assert maps.layouts_problems({"layouts": {"MapAugury": {**entry, "images": ["imgur"]}}}) == [
        "MapAugury: images must be the https URLs of the reference screenshots"]
    problems = maps.layouts_problems({"layouts": {"Augury": {**entry, "viewBox": "0 0 200", "path": "M1 2 3 4 L5 6Z", "art": "x"}}})
    assert problems == [
        "Augury: not a map area id", "Augury: unknown keys ['art']", "Augury: viewBox must be '0 0 width height'",
        "Augury: path must be closed M...Z outlines of at most 4000 bytes"]
    assert maps.layouts_problems({"layouts": {"MapAugury": {**entry, "path": "M" + " 1" * 2500 + "Z"}}}), "a silhouette, not a pixel copy"
    path = tmp_path / "map-layouts.yaml"
    path.write_text("layouts:\n  MapAugury:\n    viewBox: 0 0 200 94\n    path: M3 46 5 50 3 66Z\n")
    with pytest.raises(Exception, match="needs fixed"):
        maps.load_layouts(path)
    assert maps.layouts_at(path) == {}, "a bad file never breaks the page"
    assert maps.load_layouts(tmp_path / "missing.yaml") == {}


def test_shipped_traced_layouts_are_fixed_valid_small_and_name_known_maps():
    layouts = maps.load_layouts(SHIPPED.dir / "map-layouts.yaml")
    notes = maps.load_notes(SHIPPED)["maps"]
    assert len(layouts) >= 6
    for area, entry in layouts.items():
        assert area in notes, f"{area} is a map the notes know"
        assert entry["patch"] and entry["captured"] and entry["fixed"]
        assert len(entry["images"]) >= 2 or maps.special(area) == "unique", f"{area}: fixed needs two screenshots or a unique map"
        assert len(entry["path"]) <= 2500, f"{area}: a glanceable silhouette stays small"
    for variable in ("MapRustbowl", "MapRavine", "MapBloodwood", "MapDeserted", "MapPenitentiary", "MapRiverside"):
        assert variable not in layouts, f"{variable}'s screenshots differ: its layout is not fixed"


def test_ready_to_sell_reads_the_stash_bands_fresh_first():
    def bands(item_class):
        if item_class != "Waystones":
            raise ValueError("no study")
        return {"groups": [{"name": "Waystones", "freshness": {"state": "fresh", "hours": 1.0}, "bands": [
            {"id": "w:0", "band": "≥1 div", "listAt": "1 divine", "priceDivine": 1.0, "freshness": {"state": "fresh", "hours": 1.0}},
            {"id": "w:1", "band": "≥2 div", "listAt": "2 divine", "priceDivine": 2.0, "freshness": {"state": "stale", "hours": 30.0}},
        ]}]}

    result = trade.ready_to_sell(bands)
    assert [row["id"] for row in result["bands"]] == ["w:0", "w:1"] and result["ready"] == 1
    assert result["bands"][0]["label"] == "Waystones ≥1 div" and result["bands"][1]["freshness"] == "stale"
    assert trade.ready_to_sell(lambda item_class: {"groups": []}) == {"bands": [], "ready": 0, "total": 0}


def test_study_status_says_what_is_priced_and_when_it_is_stale():
    now = 1_800_000_000.0
    from datetime import datetime, timezone

    stamp = lambda hours: datetime.fromtimestamp(now - hours * 3600, timezone.utc).isoformat()  # noqa: E731
    running = trade.study_status(now, lambda: {"targets": [{"study": {"date": stamp(1)}}], "progress": {"status": "running", "kind": "waystones", "done": 3, "planned": 10}})
    assert running["running"] and running["words"] == "Pricing waystones · 3 of 10 · prices from 1 h ago" and not running["attention"]
    stale = trade.study_status(now, lambda: {"targets": [{"study": {"date": stamp(5)}}], "progress": {"status": "complete"}})
    assert stale["attention"] and stale["words"].startswith("Study idle")
    none = trade.study_status(now, lambda: {"targets": [], "progress": None})
    assert none["attention"] is False and none["hours"] is None
