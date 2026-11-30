"""Exercise setup against the same scratch stores and guards as the filter manager."""

from copy import deepcopy

from poe2agent import paths
from poe2agent.companion import filter_setup
from poe2agent.filter_store import FilterStore, PlanStore
from poe2agent.filters import FilterItem, evaluate

from test_filter_manager import API, PIN, create, desk, post, preview  # noqa: F401
from test_filters import game, ladder  # noqa: F401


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

    def items(session, command):
        assert command == "items"
        assert session.state_file == current
        return {"items": equipped}

    monkeypatch.setattr(filter_setup.Session, "call", items)
    options = client.get(API + "setup/campaign").json()
    assert options["profile"] is None
    assert options["build"] == {"weapons": ["Wands"], "offhand": ["Foci"], "defences": ["armour"]}
    campaign = {key: options["build"][key] for key in ("weapons", "offhand")}
    campaign.update(defence=[{"allow": options["build"]["defences"]}],
                    rares={"before_action": "show", "from": "act:2", "action": "minimal"})
    body = {"mode": "campaign-setup", "newName": "Fixture campaign", "document": {"campaign": campaign}}
    invalid = post(client, "preview", {**body, "newName": "../outside"}, {}).json()
    assert invalid["fields"][0]["path"] == ["newName"]
    report, apply = preview(client, body)
    assert report["profiles"][0]["bands"][0]["label"] == "Act 1"
    assert any(band["label"] == "Act 2" for band in report["profiles"][0]["bands"])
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
    assert evaluate(compiled, rare)["visibility"] == "Minimal"

    monkeypatch.setattr(companion.filter_stage, "loaded", lambda *_: {"filter": body["newName"], "time": 1})
    options = client.get(API + "setup/campaign").json()
    assert options["build"] is None and options["profile"] == body["newName"]
    assert options["policy"] == stored["policy"]
    changed = deepcopy(stored["policy"])
    changed["campaign"]["rares"]["action"] = "hide"
    _, apply = preview(client, {"mode": "campaign-setup", "profile": body["newName"],
                               "baseDocument": stored["policy"], "document": changed})
    assert post(client, "apply", apply).status_code == 200
    assert evaluate(FilterStore().load(body["newName"]), rare)["visibility"] == "Hide"


def test_setup_currency_examples_use_live_prices_and_report_observation(desk, monkeypatch):
    client, _ = desk

    def prices(league, *, types, cache_only):
        assert types == ["Currency", "Fragments"]
        assert not cache_only
        return {"league": "Fixtures", "observed": {"Fragments": "2026-11-30T00:00:00Z"},
                "items": {"Breach Splinter": {"category": "Fragments", "exalted": 2.5}}}

    monkeypatch.setattr(filter_setup.economy, "prices", prices)
    response = client.get(API + "setup/mapping/prices")
    assert response.status_code == 200
    assert response.json() == {"league": "Fixtures", "prices": [
        {"name": "Breach Splinter", "value": 2.5, "observed": "2026-11-30T00:00:00Z"},
    ]}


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
    changed = {"overrides": {"mapping": {"waystones": {"min_tier": 12}}}}
    body = {"mode": "mapping-setup", "document": shared, "baseDocument": options["shared"],
            "profile": options["profile"], "profileDocument": changed, "baseProfile": original}
    invalid = deepcopy(body)
    invalid["profileDocument"]["overrides"]["mapping"]["waystones"]["min_tier"] = 0
    issue = post(client, "preview", invalid, {}).json()["fields"][0]
    assert issue["path"] == ["profile", "overrides", "mapping", "waystones", "min_tier"]
    report, apply = preview(client, body)
    assert {row["plan"] for row in report["profiles"]} == {"First mapper", "Second mapper"}
    with companion.price_previews.lock:
        assert companion.price_previews.editing("Second mapper")
    assert post(client, "apply", apply, {}).status_code == 401
    write = FilterStore.write

    def fail_second(self, name, text, reason):
        if name == "Second mapper":
            raise OSError("output failure")
        return write(self, name, text, reason)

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
    with companion.price_previews.lock:
        assert not companion.price_previews.editing("Second mapper")
