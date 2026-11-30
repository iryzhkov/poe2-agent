"""Exercise the Desk's policy edits against a scratch plan and filter store."""

from copy import deepcopy

import pytest
from starlette.testclient import TestClient

from poe2agent import paths, settings
from poe2agent.companion.server import Companion, create_app
from poe2agent.filter_store import FilterStore, PlanStore
from test_filters import game, ladder  # noqa: F401

API = "/api/filter/"
PIN = {"X-Edit-Pin": "0042"}


@pytest.fixture
def desk(tmp_path, monkeypatch, game, ladder):
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("POE2AGENT_FILTER_DIR", str(tmp_path / "filters"))
    monkeypatch.setenv("POE2AGENT_REPOE", str(game.dir))
    monkeypatch.setenv("POE2AGENT_EDIT_PIN", PIN["X-Edit-Pin"])
    assert paths.home().is_relative_to(tmp_path)
    assert paths.filter_dir().is_relative_to(tmp_path)
    companion = Companion(tmp_path / "tracker.db", log=tmp_path / "Client.txt")
    companion.filter_stage._ladder = ladder
    with TestClient(create_app(companion)) as client:
        yield client, companion


def post(client, path, body, headers=PIN):
    return client.post(API + path, json=body, headers=headers)


def create(client, name="Caster", **extras):
    response = post(client, "profiles", {"name": name, "preset": "storm-caster", **extras})
    assert response.status_code == 200, response.text
    return response.json()


def preview(client, body):
    response = post(client, "preview", body, headers={})
    assert response.status_code == 200, response.text
    data = response.json()
    return data, {**body, "token": data["token"]}


def test_schema_profiles_and_pin(desk, monkeypatch, tmp_path):
    client, _ = desk
    schema = client.get(API + "schema").json()
    assert schema["signal"]["levels"]["on_the_way"]["label"] == "Pick up if on the way"
    shared_mapping = schema["schemas"]["shared"]["properties"]["mapping"]["properties"]
    profile_mapping = schema["schemas"]["policy"]["properties"]["overrides"]["properties"]["mapping"]["properties"]
    assert "keep_search" in shared_mapping and "keep_search" not in profile_mapping
    assert "keep_search" not in shared_mapping["bands"]["items"]["properties"]["overrides"]["properties"]
    assert client.get(API + "shared").status_code == 200
    assert client.get(API + "profiles").json() == {"active": None, "profiles": []}
    for endpoint in ("profiles", "apply", "undo", "profiles/Caster/wanted"):
        assert post(client, endpoint, {}, {}).status_code == 401
        assert post(client, endpoint, {}, {"X-Edit-Pin": "42"}).status_code == 401
    assert client.request("DELETE", API + "profiles/Caster", json={"confirm": True}).status_code == 401
    assert "0042" not in repr(settings.effective())
    assert post(client, "profiles", {"name": "../outside", "preset": "storm-caster"}).status_code == 422
    plan = create(client, output=str(tmp_path / "outside"), base="../../outside", path=str(tmp_path / "outside"))
    assert plan["output"] == "Caster"
    assert plan["base"] is None
    assert client.get(API + "profiles/Caster").json()["document"] == plan["policy"]
    assert post(client, "profiles", {"name": "Caster copy", "source": "Caster", "pin": "0042"}, {}).status_code == 200
    assert client.get(API + "profiles/Caster%20copy").json()["document"] == plan["policy"]
    assert client.get(API + "profiles/Caster/wanted").json() == {"wanted": []}
    assert "Wands" in client.get(API + "options").json()["classes"]
    assert "Bone Wand" in client.get(API + "options?class=Wands").json()["bases"]
    assert client.request("DELETE", API + "profiles/Caster", json={}, headers=PIN).status_code == 422
    assert client.request("DELETE", API + "profiles/Caster", json={"confirm": True}, headers=PIN).status_code == 200
    assert client.get(API + "profiles/Caster").status_code == 404

    monkeypatch.delenv("POE2AGENT_EDIT_PIN")
    config = tmp_path / "config.toml"
    monkeypatch.setenv("POE2AGENT_CONFIG", str(config))
    assert post(client, "profiles", {"name": "Default", "preset": "mapping", "pin": "0000"}, {}).status_code == 200
    config.write_text('[companion]\nedit_pin = "0085"\n')
    assert post(client, "profiles", {"name": "Configured", "preset": "mapping", "pin": "0085"}, {}).status_code == 200


def test_preview_apply_history_and_wanted(desk, monkeypatch):
    client, companion = desk
    original = create(client)["policy"]
    candidate = deepcopy(original)
    candidate["campaign"]["weapons"] = ["Foci"]
    invalid = deepcopy(candidate)
    invalid["campaign"]["weapons"] = 8
    error = post(client, "preview", {"profile": "Caster", "document": invalid}, {}).json()
    assert error["fields"][0]["path"] == ["campaign", "weapons"]

    plan_store = PlanStore()
    store = FilterStore()
    store.dir.mkdir()
    (store.dir / "Base.filter").write_text("Hide\n")
    plan_store.save(plan_store.get("Caster") | {"base": "Base"})
    body = {"profile": "Caster", "document": candidate}
    result, apply = preview(client, body)
    report = result["profiles"][0]
    assert report["consistency"]["samples"] > 10
    assert report["coverage"]["base"] == "Base"
    assert report["coverage"]["after"]["decidedByBase"] > 0
    assert "Waystone Tier" in report["bands"][1]["label"]
    assert any(row["changed"] for group in report["bands"] for row in group["rows"])
    assert any(row["after"]["style"] for group in report["bands"] for row in group["rows"])
    assert "+++ After" in report["rawDiff"]
    assert plan_store.get("Caster")["policy"] == original
    assert not store._local("Caster").exists()
    assert post(client, "apply", body).status_code == 409
    saved = post(client, "apply", {**apply, "output": "/arbitrary/path", "path": "Other.filter"})
    assert saved.status_code == 200, saved.text
    assert "Reload" in saved.json()["inGame"]
    assert store._local("Caster").exists() and not store._local("Other").exists()
    assert plan_store.get("Caster")["policy"] == candidate
    assert post(client, "apply", apply).status_code == 409

    versions = client.get(API + "history?profile=Caster").json()["versions"]
    assert versions[0]["document"] == original
    undo = {"profile": "Caster", "mode": "undo", "version": versions[0]["id"]}
    _, apply = preview(client, undo)
    assert post(client, "undo", apply).status_code == 200
    assert plan_store.get("Caster")["policy"] == original
    assert list((plan_store.dir / ".compiled-backups" / "Caster").glob("*.filter"))

    invalid_wanted = {"profile": "Caster", "mode": "wanted", "add": {}}
    assert post(client, "preview", invalid_wanted, {}).json()["fields"][0]["path"] == ["wanted", 0, "class"]
    wanted = {"profile": "Caster", "mode": "wanted", "add": {"base": "Bone Wand", "note": "Upgrade", "to": "maps"}}
    _, apply = preview(client, wanted)
    assert post(client, "profiles/Caster/wanted", apply).status_code == 200
    entries = client.get(API + "profiles/Caster/wanted").json()["wanted"]
    assert entries == [wanted["add"]]
    _, apply = preview(client, {"profile": "Caster", "mode": "wanted", "remove": 0, "entry": entries[0]})
    assert post(client, "profiles/Caster/wanted", apply).status_code == 200
    assert client.get(API + "profiles/Caster/wanted").json()["wanted"] == []

    monkeypatch.setattr(companion.filter_stage, "loaded", lambda *_: {"filter": "Caster", "time": 1})
    listed = client.get(API + "profiles").json()
    assert listed["active"] == "Caster"
    assert listed["profiles"][0]["needsReload"]


def test_shared_history_and_failed_output_rollback(desk, monkeypatch):
    client, _ = desk
    original = client.get(API + "shared").json()["document"]
    changed = deepcopy(original)
    changed["gold"]["large_stack"] = 1000
    result, apply = preview(client, {"document": changed})
    assert result["profiles"] == []
    assert post(client, "apply", apply).status_code == 200
    assert client.get(API + "shared").json()["document"] == changed
    assert client.get(API + "history").json()["versions"][0]["document"] == original
    _, apply = preview(client, {"mode": "undo"})
    assert post(client, "undo", apply).status_code == 200
    assert client.get(API + "shared").json()["document"] == original

    create(client)
    create(client, "Other", preset="mapping")
    _, apply = preview(client, {"document": changed})
    write = FilterStore.write

    def fail_second(self, name, text, reason):
        if name == "Other":
            raise OSError("output failure")
        return write(self, name, text, reason)

    monkeypatch.setattr(FilterStore, "write", fail_second)
    history = client.get(API + "history").json()
    assert post(client, "apply", apply).status_code == 503
    assert client.get(API + "history").json() == history
    assert client.get(API + "shared").json()["document"] == original
    assert not list(paths.filter_dir().glob("*.filter"))


def test_reminder_follows_the_trackers_known_character(desk, monkeypatch):
    client, companion = desk
    create(client, "Caster")
    create(client, "Mapping", preset="mapping")
    selected = ["Caster"]
    monkeypatch.setattr(companion.filter_stage, "loaded", lambda *_: {"filter": selected[0]})
    tracker = companion.tracker
    tracker.set_meta("char", "FirstFixture")
    reminder = companion.filter_reminder
    assert reminder.observe(tracker)
    assert reminder.message(tracker) is None
    tracker.set_meta("char", "SecondFixture")
    selected[0] = "Mapping"
    reminder.observe(tracker)
    tracker.set_meta("char", "FirstFixture")
    reminder.observe(tracker)
    assert reminder.message(tracker) == "Caster"
    selected[0] = "Caster"
    reminder.observe(tracker)
    assert reminder.message(tracker) is None
