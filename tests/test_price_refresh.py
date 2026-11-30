"""Exercise scheduled policy price refresh against a scratch filter store."""

import os
from types import SimpleNamespace

from poe2agent import paths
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
