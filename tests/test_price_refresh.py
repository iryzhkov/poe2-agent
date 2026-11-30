"""Exercise scheduled policy price refresh against a scratch filter store."""

import os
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
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path))
    assert paths.home() == tmp_path
    desk = FilterManager(SimpleNamespace(ladder=lambda: ladder))
    desk.store = store
    plan = new_plan("Price refresh test", "storm-caster")
    plan["rules"] = [{"name": "My wand", "action": "show", "match": {"BaseType": ["Bone Wand"]}}]
    plan = desk.plans.save(plan)
    shared = desk.plans.save_shared_policy({"mapping": {"bands": []}})
    value = 0.04
    good = True

    def prices(_league):
        row = {"name": "Orb of Transmutation", "category": "Currency", "exalted": value,
               "divine": value / 100, "volume": 100 if good else 0}
        return {"league": "Fixture", "fetched": "2026-01-01T00:00:00Z", "items": {"orb": row}}

    def history(*args, **kwargs):
        return {}

    compiler_options = {"price_source": prices, "history_source": history}
    PlanCompiler(store, ladder, shared_policy=shared, **compiler_options).compile(plan)
    output = store._local(plan["name"])
    initial = output.read_text()
    custom = "Show  # My hand-written rule\n  BaseType == \"Twig Focus\"\n"
    first_rule = initial.index("# Rule policy-")
    inside_policy = initial.index("# Rule policy-", first_rule + 1)
    output.write_text(initial[:inside_policy] + custom + "\n" + initial[inside_policy:])
    initial = output.read_bytes()
    previews = PreviewTokens()

    def run():
        return refresh_profile(desk, plan, shared, previews, compiler_options=compiler_options)

    assert run()["count"] == 0
    value = 0.054
    assert run()["count"] == 0
    assert output.read_bytes() == initial
    assert store.history(plan["name"]) == []
    assert read_state(desk.plans, plan["name"]) == {}

    value = 0.056
    previews.hold("open", plan["name"])
    assert run() is None
    assert output.read_bytes() == initial
    previews.release("open")
    write = store.write

    def concurrent_write(name, text, reason, *, expected_hash=None):
        output.write_bytes(initial + b"\n# CLI update\n")
        return write(name, text, reason, expected_hash=expected_hash)

    with monkeypatch.context() as patch:
        patch.setattr(store, "write", concurrent_write)
        assert run() is None
    assert output.read_bytes().endswith(b"# CLI update\n")
    assert store.history(plan["name"]) == []
    output.write_bytes(initial)
    promoted = run()
    assert promoted["count"] == 1
    assert promoted["changes"][0]["old"] == ["quiet"]
    assert promoted["changes"][0]["new"] == ["detour"]
    upgraded = output.read_bytes()
    assert upgraded != initial
    assert custom.replace("\n", os.linesep).encode() in upgraded
    assert b"poe2-agent rule: My wand" in upgraded
    assert desk.history(plan["name"])[0]["reason"] == "price refresh"
    assert len(store.history(plan["name"])) == 1

    value = 0.048
    assert run()["count"] == 0
    assert output.read_bytes() == upgraded
    good = False
    value = 0.020
    assert run()["count"] == 0
    assert output.read_bytes() == upgraded
    good = True
    assert run()["count"] == 1
    assert len(store.history(plan["name"])) == 2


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


def test_merge_updates_generated_chance_without_moving_handwritten_rule():
    chance = "policy-chance-wands"
    static = "policy-static"
    tag = "# poe2-agent rule: "
    before = Filter.parse(f"Show {tag}{chance}\n  BaseType == \"Bone Wand\"\n  ItemLevel >= 10\n\n"
                          f"Show # Handwritten\n  BaseType == \"Twig Focus\"\n\n"
                          f"Show {tag}{static}\n  Class == \"Wands\"\n")
    built = Filter.parse(f"# Rule {chance}\nShow {tag}{chance}\n  BaseType == \"Bone Wand\"\n  ItemLevel >= 15\n\n"
                         f"Show {tag}{static}\n  Class == \"Wands\"\n")
    rules = {chance: {"tier": "detour", "price": {"chance": True}}}
    after = price_refresh.memberships(built.blocks, rules)
    merged = price_refresh._merge(before, built, rules, after, {chance: 0, static: 1})
    result = Filter.parse(merged)
    assert price_refresh.memberships(result.blocks, rules) == after
    assert "ItemLevel >= 15" in merged
    assert merged.index("Handwritten") < merged.index(static)


def test_companion_state_replaces_refresh_warning(tmp_path, monkeypatch):
    companion = server.Companion(tmp_path / "tracker.db", log=tmp_path / "Client.txt")
    try:
        companion.tracker.area = "Hideout"
        companion.tracker.game_start = 30
        warning = {"kind": "reload", "compiled": 100, "plan": "Maps"}
        rewrite = {"compiledAt": 100, "count": 2, "repeatItems": 10}
        monkeypatch.setattr(server, "snapshot", lambda *args, **kwargs: {"game": {}, "filterWarning": warning})
        monkeypatch.setattr(companion.game_process, "running", lambda: True)
        monkeypatch.setattr(companion, "current_vendor_search", lambda: None)
        monkeypatch.setattr(price_refresh, "read_state", lambda *_: {"lastRewrite": rewrite})

        state = companion.state()
        assert state["filterWarning"] is None
        assert state["priceReload"] == {"id": "30:Maps:100", "count": 2}
        rewrite["compiledAt"] = 99
        assert companion.state()["filterWarning"] == warning
    finally:
        companion.tracker.close()


def test_reload_prompt_keeps_session_across_restart(tmp_path):
    database = tmp_path / "tracker.db"
    tracker = Tracker(database)
    warning = {"kind": "reload", "compiled": 100, "plan": "Maps"}
    rewrite = {"compiledAt": 100, "count": 2, "repeatItems": 10}
    first = ReloadPrompt(tracker).message(rewrite, warning, "Hideout", 30)
    tracker.close()

    tracker = Tracker(database)
    try:
        prompt = ReloadPrompt(tracker)
        assert prompt.message(rewrite, warning, "Hideout", 30) == first
        rewrite["compiledAt"] = warning["compiled"] = 200
        assert prompt.message(rewrite, warning, "Hideout", 30) is None
        assert prompt.message(rewrite, warning, "Hideout", 40)
    finally:
        tracker.close()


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
