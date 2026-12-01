"""Exercise scheduled policy price refresh against a scratch filter store."""

import os
import time
from threading import Event

import pytest
from types import SimpleNamespace

from poe2agent import economy_snapshots, loot_policy, paths
from poe2agent.companion import price_refresh, server
from poe2agent.companion.tracker import Tracker
from poe2agent.filters import Filter, FilterError
from poe2agent.companion.filter_manager import FilterManager
from poe2agent.companion.price_refresh import (Hysteresis, PreviewTokens, ReloadPrompt, read_state,
                                              refresh_profile, write_state)
from poe2agent.filter_store import PlanCompiler, new_plan
from test_filters import game, ladder, store  # noqa: F401


def test_profile_refresh(store, ladder, tmp_path, monkeypatch):
    monkeypatch.setattr("poe2agent.filter_store._now", lambda: "2026-01-01T00:00:00Z")
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path))
    assert paths.home() == tmp_path
    desk = FilterManager(SimpleNamespace(ladder=lambda: ladder))
    desk.store = store
    plan = desk.plans.save(new_plan("Refresh", "storm-caster"))
    shared = desk.plans.shared_policy()
    value = 0.04

    def prices(_league):
        return {"league": "Fixture", "fetched": "2026-01-01T00:00:00Z", "items": {"orb": {
            "name": "Orb of Transmutation", "category": "Currency", "exalted": value,
            "divine": value / 100, "volume": 100}}}

    options = {"price_source": prices, "history_source": lambda *args: {}}
    PlanCompiler(store, ladder, shared_policy=shared, **options).compile(plan)
    output = store._local(plan["name"])
    original = output.read_bytes()
    previews = PreviewTokens()

    def run():
        return refresh_profile(desk, plan, shared, previews, compiler_options=options)

    monkeypatch.setattr("poe2agent.filter_store._now", lambda: "2026-01-02T00:00:00Z")
    assert run()["count"] == 0
    assert output.read_bytes() == original
    value = 0.056
    previews.hold("open", plan["name"])
    assert run()["skip"] == "Preview open"
    assert output.read_bytes() == original
    previews.release("open")
    result = run()
    assert result["compiled"] and result["count"] == 1
    assert output.read_bytes() != original
    assert desk.history(plan["name"]) == []
    assert len(store.history(plan["name"])) == 1
    assert read_state(desk.plans, plan["name"])["tiers"]
    value = 0.048
    assert run()["count"] == 0
    assert len(store.history(plan["name"])) == 1


def test_profile_refresh_continues_after_rename(store, ladder, tmp_path, monkeypatch):
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path))
    assert paths.home() == tmp_path
    desk = FilterManager(SimpleNamespace(ladder=lambda: ladder))
    desk.store = store
    plan = desk.plans.save(new_plan("Refresh", "storm-caster"))
    shared = desk.plans.shared_policy()
    value = 0.04

    def prices(_league):
        return {"league": "Fixture", "fetched": "2026-01-01T00:00:00Z", "items": {"orb": {
            "name": "Orb of Transmutation", "category": "Currency", "exalted": value,
            "divine": value / 100, "volume": 100}}}

    options = {"price_source": prices, "history_source": lambda *args: {}}
    PlanCompiler(store, ladder, shared_policy=shared, **options).compile(plan)
    assert desk.rename("Refresh", "Renamed")["name"] == "Renamed"
    renamed = desk.plans.get("Renamed")
    value = 0.056
    result = refresh_profile(desk, renamed, shared, PreviewTokens(), compiler_options=options)
    assert result["compiled"] and result["count"] == 1
    assert "filter plan 'Renamed'" in store._local("Renamed").read_text()


@pytest.mark.parametrize("config", [
    {"margin_percent": "10"}, {"margin_percent": True}, {"margin_percent": -1},
    {"margin_percent": 101}, {"margin_percent": float("nan")},
    {"repeat_prompt_items": 0}, {"repeat_prompt_items": 1.5}, {"repeat_prompt_items": True},
])
def test_invalid_price_refresh_settings(config):
    with pytest.raises(FilterError, match="price_refresh"):
        loot_policy.validate_shared_policy({"price_refresh": config})


@pytest.mark.parametrize("margin", [0, 9.5, 100])
def test_valid_price_refresh_settings(margin):
    loot_policy.validate_shared_policy({"price_refresh": {"margin_percent": margin, "repeat_prompt_items": 1}})


def test_price_backups_keep_manual_versions(store):
    store.write("Caster", "Show\n", "original")
    for _ in range(40):
        store.write("Caster", "Show\n", "manual compile")
    for _ in range(11):
        store.write("Caster", "Show\n", "price refresh")
    entries = store.history("Caster")
    assert len(entries) == 50
    assert [entry["reason"] for entry in entries].count("before: price refresh") == 10
    assert [entry["reason"] for entry in entries].count("before: manual compile") == 40


def test_refresh_checks_all_profiles_when_one_fails(store, ladder, tmp_path, monkeypatch):
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path))
    assert paths.home() == tmp_path
    stage = SimpleNamespace(ladder=lambda: ladder)
    desk = FilterManager(stage)
    desk.plans.save(new_plan("Broken", "storm-caster"))
    desk.plans.save(new_plan("Working", "storm-caster"))

    def check(desk, plan, shared, previews, **options):
        if plan["name"] == "Broken":
            raise RuntimeError("Deliberate failure")
        return {"count": 0}

    monkeypatch.setattr(price_refresh, "refresh_profile", check)
    price_refresh.refresh(stage, PreviewTokens(), {})
    broken = read_state(desk.plans, "Broken")
    working = read_state(desk.plans, "Working")
    assert broken["lastRun"] and broken["lastError"] == "Deliberate failure"
    assert working["lastRun"] and working["lastError"] is None


def test_snapshot_callback_receives_only_successes():
    stop = Event()
    result = {"ok": True, "changed": ["Currency"]}
    outcomes = iter([None, {"ok": False}, result, result])
    received = []

    def callback(snapshot):
        received.append(snapshot)
        if len(received) == 1:
            raise RuntimeError("Deliberate callback failure")
        stop.set()

    thread = economy_snapshots.start_thread(
        stop, SimpleNamespace(tick=lambda: next(outcomes)), poll=0, on_snapshot=callback)
    thread.join(timeout=2)
    assert not thread.is_alive()
    assert received == [result, result]


def test_companion_state_replaces_refresh_warning(tmp_path, monkeypatch):
    companion = server.Companion(tmp_path / "tracker.db", log=tmp_path / "Client.txt")
    try:
        companion.tracker.area = "Hideout"
        companion.tracker.game_start = 30
        warning = {"kind": "reload", "compiled": 100, "plan": "Maps"}
        rewrite = {"compiledAt": 100, "count": 12, "repeatItems": 10}
        monkeypatch.setattr(server, "snapshot", lambda *args, **kwargs: {"game": {}, "filterWarning": warning})
        monkeypatch.setattr(companion.game_process, "running", lambda: True)
        monkeypatch.setattr(companion, "current_vendor_search", lambda: None)
        monkeypatch.setattr(price_refresh, "read_state", lambda *_: {"lastRewrite": rewrite})

        state = companion.state()
        assert state["filterWarning"] is None
        assert state["priceReload"] == {"id": "30:Maps:100", "count": 12}
        rewrite["compiledAt"] = 99
        assert companion.state()["filterWarning"] == warning
    finally:
        companion.tracker.close()


def test_reload_prompt_keeps_session_across_restart(tmp_path):
    database = tmp_path / "tracker.db"
    tracker = Tracker(database)
    warning = {"kind": "reload", "compiled": 100, "plan": "Maps"}
    rewrite = {"compiledAt": 100, "count": 12, "repeatItems": 10}
    first = ReloadPrompt(tracker).message(rewrite, warning, "Hideout", 30)
    tracker.close()

    tracker = Tracker(database)
    try:
        prompt = ReloadPrompt(tracker)
        assert prompt.message(rewrite, warning, "Hideout", 30) == first
        rewrite["compiledAt"] = warning["compiled"] = 200
        assert prompt.message(rewrite, warning, "Hideout", 30)
        assert prompt.message(rewrite, warning, "Hideout", 40)
    finally:
        tracker.close()


@pytest.mark.parametrize("hourly, has_snapshot, age, live", [
    ("0", False, None, True), ("0", True, 0, False), ("0", False, 86401, True), ("0", False, 0, False),
    ("1", False, 86401, False),
])
def test_game_start_refreshes_custom_price_without_restarting_margin(
    store, ladder, tmp_path, monkeypatch, hourly, has_snapshot, age, live,
):
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("POE2AGENT_FILTER_DIR", str(store.dir))
    monkeypatch.setenv("POE2AGENT_REPOE", str(store.game.dir))
    monkeypatch.setenv("POE2AGENT_ECONOMY_HOURLY_SNAPSHOTS", hourly)
    companion = server.Companion(tmp_path / "tracker.db", log=tmp_path / "Client.txt")
    companion.filter_stage._ladder = ladder
    plan = new_plan("Caster", "storm-caster")
    plan["rules"] = [
        {"name": "Custom price", "price": {"min": 0.045, "unit": "exalted", "categories": ["Currency"]},
         "style": "highlight"},
    ]
    desk = FilterManager(companion.filter_stage)
    plan = desk.plans.save(plan)
    value = 0.04
    cache_only = []

    def prices(*args, **kwargs):
        if "cache_only" in kwargs:
            cache_only.append(kwargs["cache_only"])
        row = {"name": "Orb of Transmutation", "category": "Currency", "exalted": value,
               "divine": value / 100, "volume": 100}
        return {"league": "Fixture", "fetched": "2026-01-01T00:00:00Z", "items": {"orb": row}}

    try:
        monkeypatch.setattr(price_refresh.economy, "prices", prices)
        monkeypatch.setattr(price_refresh.economy, "stash_unique_prices", lambda *_: {})
        monkeypatch.setattr(price_refresh.economy_snapshots, "last_fetch", lambda: None if age is None else time.time() - age)
        PlanCompiler(store, ladder, price_source=prices).compile(plan)
        output = store._local("Caster")
        assert "poe2-agent rule: Custom price" not in output.read_text()
        value = 0.054
        if has_snapshot:
            companion.economy_snapshotter.last_result = {"league": "Fixture", "changed": ["Currency"]}
        companion.price_previews.hold("open", "Caster")
        assert companion._watchdog_refresh()["skipped"] == ["Caster"]
        assert read_state(desk.plans, "Caster")["lastSkip"] == "Preview open"
        assert not cache_only
        companion.price_previews.release("open")
        outcome = companion._watchdog_refresh()
        assert cache_only and all(cached != live for cached in cache_only)
        assert outcome["ok"] and outcome["compiled"][0]["plan"] == "Caster"
        assert "poe2-agent rule: Custom price" in output.read_text()
        state = read_state(desk.plans, "Caster")
        assert state["marginRestarted"] is False
        assert any(group.get("Orb of Transmutation", [None])[0] == "quiet"
                   for name, group in state["tiers"].items() if name != "Custom price")
        assert state["tiers"]["Custom price"]["Orb of Transmutation"][0] == "custom"
    finally:
        companion.tracker.close()


def test_unique_detour_can_inherit_top_margin():
    matcher = Hysteresis({"policy-unique-top-rings": {"Iron Ring": ["top", None]}}, 0.1)
    rule = {"name": "policy-unique-detour-rings-1", "tier": "detour",
            "price": {"unique_tier": "detour", "floor": {"unit": "divine", "value": 0.95}}}
    reading = {"name": "Iron Ring", "source": "live", "divine": 0.89}
    assert matcher.matches(rule, "Iron Ring", reading, False)
    assert not Hysteresis({}, 0.1).matches(rule, "Iron Ring", reading, False)


@pytest.mark.parametrize("trigger, reason", [
    ("profile", "Profile changed - Apply in Desk"),
    ("shared", "Shared settings changed - Apply in Desk"),
    ("game", "Game data changed - Apply in Desk"),
    ("failure", "Price refresh failed - see Desk"),
    ("old", "Prices are over a day old - refresh prices in Desk"),
])
def test_active_policy_stale_warning(trigger, reason, tmp_path, monkeypatch):
    import time
    from poe2agent.companion.stage import FilterStage

    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("POE2AGENT_FILTER_DIR", str(tmp_path / "filters"))
    monkeypatch.setenv("POE2AGENT_REPOE", str(tmp_path / "repoe"))
    monkeypatch.setenv("POE2AGENT_ECONOMY_HOURLY_SNAPSHOTS", "1")
    desk = FilterManager(None)
    plan = desk.plans.save(new_plan("Caster", "storm-caster"))
    output = desk.store._local(plan["name"])
    output.parent.mkdir()
    output.write_text("Show\n")
    now = time.time()
    inputs = {"profile": desk.plans._path("Caster"), "shared": desk.plans.dir / desk.plans.SHARED_FILE,
              "game": paths.repoe_dir() / "base_items.json"}
    if trigger in inputs:
        path = inputs[trigger]
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text("{}")
        os.utime(path, (now + 1, now + 1))
    elif trigger == "failure":
        write_state(desk.plans, "Caster", {"lastError": "Offline"})
    else:
        write_state(desk.plans, "Caster", {"pricesFetched": "2000-01-01T00:00:00Z"})
        monkeypatch.setenv("POE2AGENT_ECONOMY_HOURLY_SNAPSHOTS", "0")
    warning = FilterStage(use_settings=False).warning({"filter": "Caster", "time": now, "source": "log"})
    assert warning["kind"] == "stale" and warning["reason"] == reason


def test_compile_and_refresh_staleness(store, ladder, tmp_path, monkeypatch):
    import json

    from poe2agent import versions
    from poe2agent.companion.stage import FilterStage

    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("POE2AGENT_FILTER_DIR", str(store.dir))
    monkeypatch.setenv("POE2AGENT_REPOE", str(store.game.dir))
    monkeypatch.setenv("POE2AGENT_ECONOMY_HOURLY_SNAPSHOTS", "1")
    registry = {"active": "new", "versions": {
        key: {"id": key, "repoe": str(store.game.dir), "pob": str(tmp_path / key)}
        for key in ("old", "new")
    }}
    paths.registry_file().write_text(json.dumps(registry))
    stage = FilterStage(use_settings=False)
    stage._ladder = ladder
    desk = FilterManager(stage)
    plan = desk.plans.save(new_plan("Caster", "storm-caster"))
    other = desk.plans.save(new_plan("Other", "storm-caster"))
    loaded = {"filter": "Caster", "time": time.time(), "source": "log"}
    assert stage.warning(loaded)["reason"] == "Filter has not been compiled - Apply in Desk"
    price = 0.01

    def prices(_):
        return {"items": {"orb": {"name": "Orb of Transmutation", "exalted": price,
                                  "divine": price / 100, "volume": 100, "category": "Currency"}},
                "league": "Fixture", "fetched": price_refresh.economy.utc_stamp(time.time())}

    options = {"price_source": prices, "history_source": lambda *a: {}}
    PlanCompiler(store, ladder, **options).compile(plan)
    assert stage.warning(loaded) is None
    assert stage.stale_reason(other["name"], None) and stage.warning(loaded) is None
    price = 1
    assert refresh_profile(desk, plan, desk.plans.shared_policy(), PreviewTokens(),
                           compiler_options=options)["compiled"]
    assert stage.warning(loaded) is None
    versions.use("old")
    assert stage.warning(loaded)["reason"] == "Game data changed - Apply in Desk"


def test_stale_warning_keeps_town_reload_prompt(store, ladder, tmp_path, monkeypatch):
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("POE2AGENT_FILTER_DIR", str(store.dir))
    monkeypatch.setenv("POE2AGENT_REPOE", str(store.game.dir))
    companion = server.Companion(tmp_path / "tracker.db", log=tmp_path / "Client.txt")
    companion.filter_stage.use_settings = False
    companion.filter_stage._ladder = ladder
    desk = FilterManager(companion.filter_stage)
    desk.plans.save(new_plan("Caster", "storm-caster"))
    output = store._local("Caster")
    output.write_text("Show\n")
    stamp = output.stat().st_mtime
    companion.tracker.last_filter = {"filter": "Caster", "time": stamp - 30}
    companion.tracker.area = "G2_Town"
    monkeypatch.setattr(companion.game_process, "running", lambda: True)
    write_state(desk.plans, "Caster", {"lastRewrite": {"compiledAt": stamp, "count": 13, "repeatItems": 10},
                                       "lastError": "Offline"})
    try:
        view = companion.state()
        assert view["filterWarning"]["kind"] == "stale"
        assert view["priceReload"]["count"] == 13
    finally:
        companion.tracker.close()


@pytest.mark.parametrize("source", ["missing", "fixed"])
def test_missing_readings_keep_shown_memberships(source):
    matcher = Hysteresis({"shown": {"Orb": ["top", None]}}, 0.1)
    reading = {"name": "Orb", "source": source, "level": "quiet"}
    shown = {"name": "shown", "tier": "top", "price": {"min": 1, "unit": "divine"}}
    assert matcher.matches(shown, "Orb", reading, True)
    quiet_floor = {**shown, "tier": "quiet", "price": {"max": 1, "live_only": True}}
    assert matcher.matches(quiet_floor, "Orb", reading, True)
    hidden = {**shown, "tier": "hidden", "price": {"max": 1}}
    assert not matcher.matches(hidden, "Orb", reading, True)
    assert not matcher.matches(hidden, "Orb", reading, False)


def test_fallback_cannot_hide():
    previous = {"floor": {"orb": ["hidden", None]}}
    matcher = Hysteresis(previous, 0.1)
    rule = {"name": "floor", "tier": "hidden", "price": {"max": 1, "live_only": True}}
    assert matcher(rule, {"orb": {"name": "orb", "source": "last-good", "exalted": 0.1}}) == []


def test_automatic_history_preserves_restorable_versions(tmp_path, monkeypatch):
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path))
    assert paths.home() == tmp_path
    desk = FilterManager(None)
    desk.record("Caster", {"before": True}, [])
    for _ in range(11):
        desk.record("Caster", {}, desk.history("Caster"), reason="price refresh")
    entries = desk.history("Caster")
    assert len(entries) == 11
    assert entries[-1]["document"] == {"before": True}


def test_refresh_state_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path))
    assert paths.home() == tmp_path
    desk = FilterManager(None)
    state = {"tiers": {"policy-top": {"Orb": ["top", None]}}, "filterHash": "example"}
    assert read_state(desk.plans, "Caster") == {}
    write_state(desk.plans, "Caster", state)
    assert read_state(desk.plans, "Caster") == state


def test_reload_prompt_only_in_safe_zones_and_once_per_session():
    prompt = ReloadPrompt()
    warning = {"kind": "reload", "compiled": 100, "plan": "Maps"}
    rewrite = {"compiledAt": 100, "count": 5, "repeatItems": 10}
    assert prompt.message(rewrite, warning, "MapCrypt", 30) is None
    assert prompt.message(rewrite, warning, "G2_1", 30) is None
    first = prompt.message(rewrite, warning, "G2_Town", 30)
    assert first["count"] == 5
    assert prompt.message(rewrite, warning, "Hideout", 30) == first
    warning["compiled"] = rewrite["compiledAt"] = 200
    rewrite["count"] = 10
    assert prompt.message(rewrite, warning, "Hideout", 30) is None
    rewrite["count"] = 11
    assert prompt.message(rewrite, warning, "Hideout", 30)["count"] == 11
    warning["compiled"] = rewrite["compiledAt"] = 300
    rewrite["count"] = 1
    assert prompt.message(rewrite, warning, "Hideout", 40)["count"] == 1
