"""Exercise the Desk's policy edits against a scratch plan and filter store."""

import json
import socket
from copy import deepcopy
from os import linesep
from threading import get_ident
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

from poe2agent import economy, economy_snapshots, filter_store, paths, settings
from poe2agent.companion import filter_auth, filter_manager
from poe2agent.companion.filter_manager import FilterManager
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
    assert post(client, "profiles", {"name": "Caster copy", "source": "Caster"}).status_code == 200
    assert client.get(API + "profiles/Caster%20copy").json()["document"] == plan["policy"]
    assert client.get(API + "profiles/Caster/wanted").json() == {"wanted": []}
    assert "Wands" in client.get(API + "options").json()["classes"]
    options = client.get(API + "options?class=Wands").json()
    assert "Bone Wand" in options["bases"]
    assert {"act:1", "maps", "waystone:16"} <= set(options["milestones"])
    assert client.request("DELETE", API + "profiles/Caster", json={}, headers=PIN).status_code == 422
    assert client.request("DELETE", API + "profiles/Caster", json={"confirm": True}, headers=PIN).status_code == 200
    assert client.get(API + "profiles/Caster").status_code == 404

    monkeypatch.delenv("POE2AGENT_EDIT_PIN")
    config = tmp_path / "config.toml"
    monkeypatch.setenv("POE2AGENT_CONFIG", str(config))
    assert post(client, "profiles", {"name": "Default", "preset": "mapping"}, {"X-Edit-Pin": "0000"}).status_code == 200
    config.write_text('[companion]\nedit_pin = "0085"\n')
    assert post(client, "profiles", {"name": "Configured", "preset": "mapping"}, {"X-Edit-Pin": "0085"}).status_code == 200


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
    body = {"profile": "Caster", "document": candidate, "output": "/arbitrary/path", "path": "Other.filter"}
    result, apply = preview(client, body)
    report = result["profiles"][0]
    assert report["consistency"]["samples"] > 10
    assert report["coverage"]["base"] == "Base"
    assert report["coverage"]["after"]["unmatched"] == 0
    assert "Waystone Tier" in report["bands"][1]["label"]
    assert any(row["changed"] for group in report["bands"] for row in group["rows"])
    assert any(row["after"]["style"] for group in report["bands"] for row in group["rows"])
    assert "+++ After" in report["rawDiff"]
    assert plan_store.get("Caster")["policy"] == original
    assert not store._local("Caster").exists()
    missing = post(client, "apply", body)
    assert missing.status_code == 409
    assert missing.json()["error"] == "Preview the change before applying it."
    saved = post(client, "apply", apply)
    assert saved.status_code == 200, saved.text
    assert "Reload" in saved.json()["inGame"]
    assert store._local("Caster").exists() and not store._local("Other").exists()
    assert plan_store.get("Caster")["policy"] == candidate
    stale = post(client, "apply", apply)
    assert stale.status_code == 409
    assert stale.json()["error"] == "The filter or settings changed. Preview the change again."

    versions = client.get(API + "history?profile=Caster").json()["versions"]
    assert versions[0]["document"] == original
    undo = {"profile": "Caster", "mode": "undo", "version": versions[0]["id"]}
    _, apply = preview(client, undo)
    assert post(client, "undo", apply).status_code == 200
    assert plan_store.get("Caster")["policy"] == original
    assert store.history("Caster")[0]["reason"] == "before: compile loot policy from Desk"
    assert store.undo("Caster")["name"] == "Caster"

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


def test_base_options_reads_stems_and_online_headers_without_parsing(desk, monkeypatch):
    client, _ = desk
    folder = paths.filter_dir()
    online = folder / filter_store.ONLINE_DIR
    online.mkdir(parents=True)
    (folder / "Local.filter").write_text("#name: Different Name\nShow\n")
    (online / "subscription").write_text("#Online Item Filter\n#name: Subscription\nHide\n")

    def parse(_):
        pytest.fail("Listing base filters should not parse filter rules")

    monkeypatch.setattr(filter_store.Filter, "parse", parse)
    schema = client.get(API + "schema")
    assert schema.status_code == 200
    assert schema.json()["baseFilters"] == {"Local": "Local", "online:subscription": "Subscription (subscription)"}


@pytest.mark.parametrize("expired", [False, True])
def test_apply_reuses_preview_or_rebuilds_identical_output(desk, monkeypatch, expired):
    client, companion = desk
    document = create(client)["policy"]
    body = {"profile": "Caster", "document": document}
    store = FilterStore()
    store.dir.mkdir()
    base = store.dir / "Base.filter"
    base.write_text("Show\n")
    plans = PlanStore()
    plans.save(plans.get("Caster") | {"base": "Base"})
    expected = FilterManager(companion.filter_stage).prepare(body, "edit", details=False)[6]
    path = store._local("Caster")
    if expired:
        monkeypatch.setattr(filter_manager, "PREVIEW_CACHE_SECONDS", 0)
    _, request = preview(client, body)
    assert post(client, "apply", request, {}).status_code == 401
    assert not path.exists()

    original = filter_store.PlanCompiler.build
    builds = []

    def build(self, *args, **kwargs):
        builds.append(True)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(filter_store.PlanCompiler, "build", build)
    saved = post(client, "apply", request)
    assert saved.status_code == 200, saved.text
    assert len(builds) == int(expired)
    assert path.read_bytes() == expected[path][1].replace("\n", linesep).encode()


@pytest.mark.parametrize("dependency", ["base", "output", "price", "game"])
def test_apply_rechecks_preview_dependencies(desk, monkeypatch, dependency):
    client, _ = desk
    document = create(client)["policy"]
    store, plans = FilterStore(), PlanStore()
    store.dir.mkdir()
    base = store.dir / "Base.filter"
    base.write_text("Show\n")
    plans.save(plans.get("Caster") | {"base": "Base"})
    body = {"profile": "Caster", "document": document}
    _, request = preview(client, body)

    if dependency == "base":
        base.write_text("Hide\n")
    elif dependency == "output":
        store._local("Caster").write_text("Hide\n")
    elif dependency == "price":
        prices = paths.home() / "prices"
        prices.mkdir(exist_ok=True)
        (prices / "fixture.json").write_text("{}")
    else:
        data = paths.repoe_dir() / "version.json"
        data.write_text("{}")

    original = filter_store.PlanCompiler.build
    builds = []

    def build(self, *args, **kwargs):
        builds.append(True)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(filter_store.PlanCompiler, "build", build)
    response = post(client, "apply", request)
    assert response.status_code == (409 if dependency in ("base", "output") else 200), response.text
    assert len(builds) == 1


def test_apply_rebuilds_when_history_observation_expires(desk, monkeypatch, tmp_path):
    client, _ = desk
    config = tmp_path / "league.toml"
    monkeypatch.setenv("POE2AGENT_CONFIG", str(config))
    config.write_text('[game]\nleague = "Fixture"\n')
    now = 1_800_000_000
    clock = SimpleNamespace(time=lambda: now)
    monkeypatch.setattr(economy_snapshots, "time", clock)
    shared = PlanStore().shared_policy()
    hours = shared["confidence"]["history_hours"]
    with economy_snapshots._connect() as connection:
        connection.execute(
            "INSERT INTO prices (fetched_at, league, category, item_id, name, value_exalted,"
            " divine_rate, volume, resolution) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (now - hours * 3600 + 1, "Fixture", "Currency", "fixture", "Exalted Orb",
             5.0, 100.0, 10_000, "hourly"),
        )
        connection.commit()
    economy_snapshots.recent_good_prices("Fixture", hours, 0)
    report, request = preview(client, {"mode": "campaign-setup", "newName": "History caster",
                                       "document": {"campaign": {}}})
    assert report["profiles"][0]["priceSources"]["Exalted Orb"]["source"] == "last-good"
    dependencies = filter_manager._compile_dependencies()
    now += 2
    assert filter_manager._compile_dependencies() == dependencies
    original = filter_store.PlanCompiler.build
    with (patch.object(filter_store.PlanCompiler, "build", autospec=True, side_effect=original) as build,
          patch.object(FilterManager, "apply", autospec=True, side_effect=FilterManager.apply) as apply):
        result = post(client, "apply", request)
    assert result.status_code in (200, 409), result.text
    assert apply.call_args_list[0].kwargs == {"cached": True}
    assert build.call_count == 1


def test_apply_rebuilds_when_default_league_changes(desk, monkeypatch, tmp_path):
    client, _ = desk
    config = tmp_path / "league.toml"
    monkeypatch.setenv("POE2AGENT_CONFIG", str(config))
    config.write_text('[game]\nleague = "First fixture"\n')
    cache = economy._cache_dir()
    cache.mkdir(parents=True)
    for league in ("First fixture", "Second fixture"):
        (cache / economy.overview_cache_name(league, "Currency")).write_text(json.dumps({
            "core": {"rates": {"exalted": 100}},
            "items": [{"id": "fixture", "name": "Exalted Orb"}],
            "lines": [{"id": "fixture", "primaryValue": 0.01, "volumePrimaryValue": 10_000}],
        }))
    report, request = preview(client, {"mode": "campaign-setup", "newName": "League caster",
                                       "document": {"campaign": {}}})
    assert report["profiles"][0]["priceSources"]["Exalted Orb"]["source"] == "live"
    dependencies = filter_manager._compile_dependencies()
    config.write_text('[game]\nleague = "Second fixture"\n')
    assert economy.default_league(cache_only=True) == "Second fixture"
    assert filter_manager._compile_dependencies() == dependencies
    original = filter_store.PlanCompiler.build
    with patch.object(filter_store.PlanCompiler, "build", autospec=True, side_effect=original) as build:
        result = post(client, "apply", request)
    assert result.status_code == 200, result.text
    assert build.call_count == 1


def test_apply_rebuilds_then_rejects_a_changed_request(desk):
    client, _ = desk
    policy = create(client)["policy"]
    _, request = preview(client, {"profile": "Caster", "document": policy})
    original = filter_store.PlanCompiler.build
    with patch.object(filter_store.PlanCompiler, "build", autospec=True, side_effect=original) as build:
        response = post(client, "apply", {**request, "path": "Other.filter"})
    assert response.status_code == 409
    assert build.call_count == 1
    assert not FilterStore()._local("Caster").exists()


def test_apply_rejects_replay_even_when_nothing_was_written(desk):
    client, _ = desk
    original = PlanStore().shared_policy()
    _, request = preview(client, {"document": original})
    assert post(client, "apply", request).status_code == 200
    _, fresh = preview(client, {"document": original})
    assert post(client, "apply", request).status_code == 409
    assert post(client, "apply", fresh).status_code == 200


def test_http_preview_holds_and_releases_refresh_token(desk):
    client, companion = desk
    create(client)
    document = client.get(API + "profiles/Caster").json()["document"]
    body = {"profile": "Caster", "document": document}
    previews = companion.price_previews
    for action in ("apply", "close"):
        result, apply = preview(client, body)
        with previews.lock:
            assert previews.editing("Caster")
        if action == "apply":
            assert post(client, "apply", apply).status_code == 200
        else:
            assert client.request("DELETE", API + "preview", json={"token": result["token"]}).status_code == 200
        with previews.lock:
            assert not previews.editing("Caster")


def test_profile_refresh_status_uses_current_hash_and_is_deleted(desk):
    from poe2agent.companion.filter_manager import _file_hash
    from poe2agent.companion.price_refresh import read_state, write_state

    client, _ = desk
    create(client)
    plans = PlanStore()
    output = FilterStore()._local("Caster")
    output.parent.mkdir(exist_ok=True)
    output.write_text("Show\n")
    status = {"lastRun": "2026-11-30T12:00:00Z", "lastError": "Price data unavailable"}
    write_state(plans, "Caster", {**status, "filterHash": _file_hash(output)})
    assert client.get(API + "profiles").json()["profiles"][0]["priceRefresh"] == status
    output.write_text("Hide\n")
    assert "priceRefresh" not in client.get(API + "profiles").json()["profiles"][0]
    assert client.request("DELETE", API + "profiles/Caster", json={"confirm": True}, headers=PIN).status_code == 200
    assert read_state(plans, "Caster") == {}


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
    monkeypatch.setattr(filter_store, "MAX_BACKUPS", 1)
    store = FilterStore()
    store.dir.mkdir()
    store._local("Caster").write_text("Show\n")
    store.write("Caster", "Hide\n", "before failed apply")
    backups = store.history("Caster")
    _, apply = preview(client, {"document": changed})
    write = FilterStore.write

    def fail_second(self, name, text, reason, **kwargs):
        if name == "Other":
            raise OSError("output failure")
        return write(self, name, text, reason, **kwargs)

    monkeypatch.setattr(FilterStore, "write", fail_second)
    history = client.get(API + "history").json()
    assert post(client, "apply", apply).status_code == 503
    assert client.get(API + "history").json() == history
    assert client.get(API + "shared").json()["document"] == original
    assert store._local("Caster").read_text() == "Hide\n"
    assert not store._local("Other").exists()
    assert store.history("Caster") == backups
    assert (store._backup_dir("Caster") / backups[0]["file"]).read_text() == "Show\n"
    assert len(list(store._backup_dir("Caster").glob("*.filter"))) == 1


def test_write_content_type_origin_and_header(desk):
    client, _ = desk
    body = {"name": "Caster", "preset": "mapping", "pin": PIN["X-Edit-Pin"]}
    assert client.post(API + "profiles", content=json.dumps(body),
                       headers={"Content-Type": "text/plain"}).status_code == 415
    for origin in ("https://foreign.example", "http://testserver:0", "https://testserver"):
        assert post(client, "profiles", body, {**PIN, "Origin": origin}).status_code == 403
    assert post(client, "profiles", body, {"Origin": "http://testserver"}).status_code == 401
    assert client.get(API + "profiles").json()["profiles"] == []
    assert post(client, "profiles", body, {**PIN, "Origin": "http://testserver"}).status_code == 200
    for endpoint, method in [
        ("profiles", "POST"), ("apply", "POST"), ("undo", "POST"),
        ("profiles/Caster/wanted", "POST"), ("profiles/Caster", "DELETE"),
    ]:
        url = API + endpoint
        assert client.request(method, url, headers=PIN, content="{}").status_code == 415
        assert client.request(method, url, json={}, headers={**PIN, "Origin": "null"}).status_code == 403
        assert client.request(method, url, json={}).status_code == 401


def test_host_allowlist(desk, monkeypatch):
    client, _ = desk
    monkeypatch.setenv("POE2AGENT_COMPANION_ALLOWED_HOSTS", "extra.example, desk.example")
    for host in ("192.168.1.10:8099", "[fd00::1]:8099", "localhost", "desk.example", "extra.example"):
        assert client.get("/", headers={"Host": host}).status_code == 200
    hostname = socket.gethostname().rstrip(".")
    for host in (hostname, hostname + ".local"):
        assert client.get("/", headers={"Host": host}).status_code == 200
    for method, url in (("GET", "/"), ("POST", "/api/runs/start")):
        assert client.request(method, url, headers={"Host": "foreign.example"}).status_code == 400


@pytest.mark.parametrize("route", [
    "/api/runs/start", "/api/runs/stop", "/api/runs/1/label",
    "/api/notes", "/api/steps", "/api/chains", "/api/bosses", "/api/trials/dismiss",
    "/api/stash/plan", "/api/sell/queue", "/api/searches/select",
    "/api/vendor-regex/copy", "/api/vendor-targets", "/api/item-check",
    "/api/filter/preview", "/api/filter/keep-preview",
    "DELETE /api/filter/profiles/Caster", "DELETE /api/filter/preview",
])
def test_write_routes_check_request_headers(desk, route):
    client, _ = desk
    method, _, path = route.partition(" ") if " " in route else ("POST", "", route)
    assert client.request(method, path, json={}, headers={"Sec-Fetch-Site": "same-site"}).status_code == 403
    assert client.request(method, path, json={}, headers={"Origin": "https://example.org"}).status_code == 403
    assert client.request(method, path, headers={"Content-Type": "text/plain"}).status_code == 415
    headers = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}
    body = {"text": "Example"} if path == "/api/item-check" else {}
    assert client.request(method, path, json=body, headers=headers).status_code not in (404, 405)


def test_same_origin_run_requests_need_no_pin(desk):
    client, _ = desk
    headers = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}
    assert client.post("/api/runs/start", json={"label": "From Desk"}, headers=headers).status_code == 200
    assert client.post("/api/runs/stop", json={}, headers=headers).status_code == 200


def test_fqdn_host_short_name_and_invalid_authorities(desk, monkeypatch):
    client, _ = desk
    monkeypatch.setattr(socket, "gethostname", lambda: "desk.example.net")
    from poe2agent.companion.trusted_hosts import TrustedHosts

    def host_status(*hosts):
        async def ok(scope, receive, send):
            await send({"type": "http.response.start", "status": 200})
        messages = []

        async def send(message):
            messages.append(message)

        import asyncio
        scope = {"type": "http", "method": "GET",
                 "headers": [(b"host", host.encode()) for host in hosts]}
        asyncio.run(TrustedHosts(ok)(scope, None, send))
        return messages

    for host in ("DESK", "desk.", "desk.example.net"):
        assert host_status(host)[0]["status"] == 200
    for hosts in ((), ("desk", "desk"), ("1.2.3.4.evil.example",)):
        assert host_status(*hosts)[0]["status"] == 400
    rejected = client.get("/", headers={"Host": "1.2.3.4.evil.example"})
    for detail in ("1.2.3.4.evil.example", "companion.allowed_hosts", "POE2AGENT_COMPANION_ALLOWED_HOSTS"):
        assert detail in rejected.text


def test_wrong_pins_are_throttled_per_client(desk, monkeypatch):
    client, _ = desk
    now = [100.0]
    monkeypatch.setattr(filter_auth, "monotonic", lambda: now[0])
    body = {"name": "Caster", "preset": "mapping"}
    wrong = {"X-Edit-Pin": "9999"}
    for index in range(5):
        now[0] = 100 + index
        assert post(client, "profiles", body, wrong).status_code == 401
    blocked = post(client, "profiles", body)
    assert blocked.status_code == 429
    assert blocked.headers["Retry-After"] == "60"
    other = TestClient(client.app, client=("other-device", 1234))
    assert post(other, "profiles", body).status_code == 200
    now[0] = 465
    for _ in range(5):
        assert post(client, "profiles", body, wrong).status_code == 401
    assert post(client, "profiles", body).headers["Retry-After"] == "120"
    now[0] = 4184  # One second before the penalty from the last lockout expires.
    for _ in range(5):
        assert post(client, "profiles", body, wrong).status_code == 401
    retry = int(post(client, "profiles", body).headers["Retry-After"])
    assert retry > 60
    now[0] += retry + 3600
    for _ in range(5):
        assert post(client, "profiles", body, wrong).status_code == 401
    assert post(client, "profiles", body).headers["Retry-After"] == "60"
    now[0] += 60
    assert post(client, "profiles", {**body, "name": "Other"}).status_code == 200


def test_normalized_names_and_url_validation(desk):
    client, _ = desk
    assert create(client, "Caster.FILTER.filter")["name"] == "Caster"
    duplicate = post(client, "profiles", {"name": "caSter.filter.FILTER", "preset": "mapping"})
    assert duplicate.status_code == 409
    assert duplicate.json()["error"] == "That name is already in use."
    plans = PlanStore()
    plans.save({**plans.get("Caster"), "output": "Alternate.filter.filter"})
    assert post(client, "profiles", {"name": "alternate.FILTER", "preset": "mapping"}).status_code == 409
    store = FilterStore()
    store.dir.mkdir(exist_ok=True)
    (store.dir / "EXISTING.filter.FILTER").write_text("Show\n")
    duplicate = post(client, "profiles", {"name": "existing.filter.filter", "preset": "mapping"})
    assert duplicate.status_code == 409
    assert duplicate.json()["error"] == "A filter output already uses that name."
    for name in ("CON", "prn.txt", "AuX.filter.filter", "NUL.txt.filter", "COM1", "com9.save", "LPT1", "lpt9.txt"):
        assert post(client, "profiles", {"name": name, "preset": "mapping"}).status_code == 422
    for encoded in ("%2e%2e", "%2eloot-policy"):
        url = API + "profiles/" + encoded
        assert client.get(url).status_code == 422
        assert client.get(url + "/wanted").status_code == 422
        assert client.post(url + "/wanted", json={}, headers=PIN).status_code == 422
        assert client.request("DELETE", url, json={"confirm": True}, headers=PIN).status_code == 422


def test_invalid_pin_value_is_redacted(desk, monkeypatch, tmp_path):
    monkeypatch.delenv("POE2AGENT_EDIT_PIN")
    config = tmp_path / "invalid.toml"
    config.write_text("[companion]\nedit_pin = 12345678\n")
    with pytest.raises(settings.SettingsError) as exc:
        settings.load(config)
    assert "companion.edit_pin" in str(exc.value)
    assert "12345678" not in str(exc.value)


def test_delete_uses_url_and_detaches_corrupt_history(desk):
    client, _ = desk
    original = create(client)
    create(client, "Other")
    plans = PlanStore()
    path = plans._path("Caster")
    path.write_text(json.dumps({**original, "name": "Other"}))
    history = plans.dir / ".policy-history" / "profile-Caster.json"
    history.parent.mkdir()
    history.write_text("{broken")
    response = client.get(API + "history?profile=Caster")
    assert response.status_code == 422
    assert response.json()["error"] == "Policy history is corrupt."
    response = client.request("DELETE", API + "profiles/Caster", json={"confirm": True}, headers=PIN)
    assert response.json() == {"deleted": "Caster"}
    assert plans.get("Other")["name"] == "Other"
    assert len(list(history.parent.glob("profile-Caster.deleted-*.json"))) == 1
    create(client)
    assert client.get(API + "history?profile=Caster").json() == {"versions": []}


def test_apply_rechecks_files_after_worker_compile(desk, monkeypatch):
    client, _ = desk
    policy = create(client)["policy"]
    monkeypatch.setattr(filter_manager, "PREVIEW_CACHE_SECONDS", 0)
    _, body = preview(client, {"profile": "Caster", "document": policy})
    prepare, apply = FilterManager.prepare, FilterManager.apply
    thread_ids = {}

    def changed_after_compile(self, body, mode, **kwargs):
        result = prepare(self, body, mode, **kwargs)
        thread_ids["prepare"] = get_ident()
        self.store.dir.mkdir(exist_ok=True)
        self.store._local("Caster").write_text("Hide\n")
        return result

    def check_apply(self, *args):
        thread_ids["apply"] = get_ident()
        return apply(self, *args)

    monkeypatch.setattr(FilterManager, "prepare", changed_after_compile)
    monkeypatch.setattr(FilterManager, "apply", check_apply)
    response = post(client, "apply", body)
    assert response.status_code == 409
    assert response.json()["error"] == "The filter or settings changed. Preview the change again."
    event_loop_thread = client.portal.call(get_ident)
    assert thread_ids["prepare"] != event_loop_thread
    assert thread_ids["apply"] != event_loop_thread
    assert FilterStore()._local("Caster").read_text() == "Hide\n"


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


def _backups(name):
    index = paths.filter_backups_dir() / name / "index.json"
    return json.loads(index.read_text()) if index.exists() else []


def test_profile_delete_can_remove_its_compiled_filter(desk):
    client, _ = desk
    assert paths.filter_backups_dir().is_relative_to(paths.home())
    create(client)
    create(client, "Other")
    folder = paths.filter_dir()
    folder.mkdir(exist_ok=True)
    (folder / "Caster.filter").write_text("Show\n")
    (folder / "Other.filter").write_text("Hide\n")
    url = API + "profiles/Caster"
    response = client.request("DELETE", url, json={"confirm": True, "deleteFilter": "yes"}, headers=PIN)
    assert response.status_code == 422
    response = client.request("DELETE", url, json={"confirm": True, "deleteFilter": True}, headers=PIN)
    assert response.status_code == 200, response.text
    assert response.json() == {"deleted": "Caster", "filterDeleted": "Caster"}
    assert not (folder / "Caster.filter").exists()
    backups = _backups("Caster")
    assert [entry["reason"] for entry in backups] == ["before: delete"]
    assert (paths.filter_backups_dir() / "Caster" / backups[0]["file"]).read_text() == "Show\n"
    PlanStore().save(filter_store.new_plan("Based", "empty", base="Other"))
    response = client.request("DELETE", API + "profiles/Other", json={"confirm": True, "deleteFilter": True}, headers=PIN)
    assert response.status_code == 409
    assert "Based" in response.json()["error"]
    assert PlanStore().get("Other")
    response = client.request("DELETE", API + "profiles/Other", json={"confirm": True}, headers=PIN)
    assert response.json() == {"deleted": "Other"}
    assert (folder / "Other.filter").read_text() == "Hide\n"


def test_local_filters_list_and_delete(desk, monkeypatch):
    client, companion = desk
    create(client)
    folder = paths.filter_dir()
    online = folder / filter_store.ONLINE_DIR
    online.mkdir(parents=True)
    (folder / "Caster.filter").write_text("Show\n")
    (folder / "Old league.filter").write_text("Show\n")
    (folder / "Spare.filter").write_text("Hide\n")
    (online / "subscription").write_text("#Online Item Filter\n#name: Subscription\nHide\n")
    (folder.parent / "outside.filter").write_text("Show\n")
    monkeypatch.setattr(companion.filter_stage, "loaded", lambda *_: {"filter": "Old league.filter", "time": 1})
    listing = client.get(API + "filters").json()
    assert [(item["name"], item["selected"]) for item in listing["local"]] == [("Old league", True), ("Spare", False)]
    assert all(isinstance(item["modified"], float) for item in listing["local"])
    assert listing["online"] == [{"name": "Subscription", "id": "subscription", "readOnly": True, "selected": False}]

    url = API + "filters/Spare"
    assert client.request("DELETE", url, json={"confirm": True}).status_code == 401
    assert client.request("DELETE", url, json={}, headers=PIN).status_code == 422
    response = client.request("DELETE", API + "filters/Caster", json={"confirm": True}, headers=PIN)
    assert response.status_code == 409
    assert (folder / "Caster.filter").exists()
    for name in ("online%3Asubscription", "subscription", "%2e%2e", "..%2Foutside", "Missing"):
        response = client.request("DELETE", API + "filters/" + name, json={"confirm": True}, headers=PIN)
        assert response.status_code in (404, 405, 422), (name, response.status_code)
    assert (online / "subscription").exists()
    assert (folder.parent / "outside.filter").exists()
    for name in ("spare", "Spare.filter", "Spare.filter.filter", "%20Spare"):
        response = client.request("DELETE", API + "filters/" + name, json={"confirm": True}, headers=PIN)
        assert response.status_code in (404, 422), (name, response.status_code)
    assert (folder / "Spare.filter").exists()
    response = client.request("DELETE", API + "filters/Spare", json={"confirm": True}, headers=PIN)
    assert response.status_code == 200, response.text
    assert response.json()["deleted"] == "Spare"
    assert not (folder / "Spare.filter").exists()
    assert [entry["reason"] for entry in _backups("Spare")] == ["before: delete"]
    assert [item["name"] for item in client.get(API + "filters").json()["local"]] == ["Old league"]


def test_local_filters_use_exact_names_ownership_and_bases(desk):
    client, _ = desk
    plans = PlanStore()
    plans.save({**filter_store.new_plan("Odd", "empty"), "output": "Spare.filter"})
    plans.save(filter_store.new_plan("Based", "empty", base="Old league.filter"))
    folder = paths.filter_dir()
    folder.mkdir()
    for name in ("Spare", "Old league", "Double.filter", "Linked", "Twin", "twin"):
        (folder / f"{name}.filter").write_text("Show\n")
    twins = len([path for path in folder.glob("*.filter") if path.stem.casefold() == "twin"]) == 2
    listing = {item["name"]: item for item in client.get(API + "filters").json()["local"]}
    assert "Spare" not in listing
    assert listing["Old league"]["baseFor"] == ["Based"] and not listing["Old league"]["deletable"]
    assert not listing["Double.filter"]["deletable"] and listing["Linked"]["deletable"]
    if twins:
        assert not listing["Twin"]["deletable"] and not listing["twin"]["deletable"]

    def delete(name):
        return client.request("DELETE", API + "filters/" + name, json={"confirm": True}, headers=PIN)

    assert delete("Spare").status_code == 409
    response = delete("Old league")
    assert response.status_code == 409 and "Based" in response.json()["error"]
    assert delete("Double.filter").status_code == 422
    if twins:
        assert delete("Twin").status_code == 409
    for name in ("Spare", "Old league", "Double.filter", "Twin"):
        assert (folder / f"{name}.filter").exists()
    outside = folder.parent / "elsewhere"
    outside.mkdir()
    backups = paths.filter_backups_dir()
    backups.mkdir(parents=True)
    try:
        (backups / "Linked").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Symbolic links are unavailable")
    assert delete("Linked").status_code == 422
    assert (folder / "Linked.filter").exists()
    assert not list(outside.iterdir())


def _case_sensitive(folder):
    probe = folder / "Case-probe.tmp"
    probe.write_text("")
    try:
        return not (folder / "case-probe.tmp").exists()
    finally:
        probe.unlink()


def test_delete_refuses_a_case_twin_symlink(desk):
    client, _ = desk
    folder = paths.filter_dir()
    folder.mkdir()
    if not _case_sensitive(folder):
        pytest.skip("The filter folder ignores letter case")
    (folder / "Spare.filter").write_text("Show\n")
    try:
        (folder / "spare.filter").symlink_to(folder / "missing-target")
    except OSError:
        pytest.skip("Symbolic links are unavailable")
    response = client.request("DELETE", API + "filters/Spare", json={"confirm": True}, headers=PIN)
    assert response.status_code == 409
    assert (folder / "Spare.filter").read_text() == "Show\n"
    assert (folder / "spare.filter").is_symlink()
    assert _backups("Spare") == []
    with pytest.raises(filter_store.FilterError):
        FilterStore().delete("spare", path=folder / "spare.filter")
    assert (folder / "spare.filter").is_symlink()


def test_rename_follows_compiler_resolution_for_output_and_bases(desk):
    client, _ = desk
    create(client, "Spare")
    plans = PlanStore()
    plans.save(filter_store.new_plan("Exact", "empty", base="Spare.filter.filter"))
    plans.save(filter_store.new_plan("Suffixed", "empty", base="Spare.filter"))
    folder = paths.filter_dir()
    folder.mkdir()
    (folder / "Spare.filter").write_text("Hide\n")
    (folder / "Spare.filter.filter").write_text("Show\n")
    response = post(client, "profiles/Spare/rename", {"newName": "Renamed"})
    assert response.status_code == 200, response.text
    assert response.json()["rebased"] == ["Suffixed"]
    assert plans.get("Exact")["base"] == "Spare.filter.filter"
    assert plans.get("Suffixed")["base"] == "Renamed"
    assert (folder / "Renamed.filter").read_text() == "Hide\n"
    assert sorted(path.name for path in folder.glob("*.filter")) == ["Renamed.filter", "Spare.filter.filter"]


def test_profile_does_not_claim_a_filter_differing_in_case(desk):
    client, _ = desk
    create(client, "Spare")
    PlanStore().save({**filter_store.new_plan("Other", "storm-caster"), "output": "Spare"})
    folder = paths.filter_dir()
    folder.mkdir()
    if not _case_sensitive(folder):
        pytest.skip("The filter folder ignores letter case")
    standalone = folder / "spare.filter"
    standalone.write_text("Show\n")
    assert [item["name"] for item in client.get(API + "filters").json()["local"]] == ["spare"]
    response = client.request("DELETE", API + "profiles/Other", json={"confirm": True, "deleteFilter": True}, headers=PIN)
    assert response.json() == {"deleted": "Other"}
    response = post(client, "profiles/Spare/rename", {"newName": "Renamed"})
    assert response.status_code == 200, response.text
    assert "inGame" not in response.json()
    assert standalone.read_text() == "Show\n"
    assert [path.name for path in folder.glob("*.filter")] == ["spare.filter"]


def test_rename_profile_moves_plan_history_state_and_filter(desk):
    from poe2agent.companion.filter_manager import _file_hash
    from poe2agent.companion.price_refresh import read_state, state_path, write_state

    client, _ = desk
    policy = create(client)["policy"]
    create(client, "Other")
    folder = paths.filter_dir()
    folder.mkdir(exist_ok=True)
    (folder / "Unowned.filter").write_text("Show\n")
    store = FilterStore()
    store.write("Caster", "Show\n", "first")
    generated = "# Generated by poe2-agent from the filter plan '{}' on 2026-11-30.\nHide\n"
    store.write("Caster", generated.format("Caster"), "second")
    plans = PlanStore()
    plans.save(filter_store.new_plan("Based", "empty", base="Caster"))
    based_mtime = plans._path("Based").stat().st_mtime_ns
    desk_manager = FilterManager(None)
    desk_manager.record("Caster", policy, [])
    output = folder / "Caster.filter"
    write_state(plans, "Caster", {"lastRun": "2026-11-30T12:00:00Z", "filterHash": _file_hash(output)})
    plan_mtime = plans._path("Caster").stat().st_mtime_ns

    url = API + "profiles/Caster/rename"
    assert post(client, "profiles/Caster/rename", {"newName": "Mapper"}, {}).status_code == 401
    for name, status in (("other", 409), ("Unowned", 409), ("../outside", 422), (None, 422)):
        assert client.post(url, json={"newName": name}, headers=PIN).status_code == status, name
    assert post(client, "profiles/Missing/rename", {"newName": "Fresh"}).status_code == 404

    _, _body = preview(client, {"profile": "Caster", "document": policy})
    response = post(client, "profiles/Caster/rename", {"newName": "Mapper"})
    assert response.status_code == 409
    assert client.request("DELETE", API + "preview", json={"token": _body["token"]}).status_code == 200

    response = post(client, "profiles/Caster/rename", {"newName": "Mapper"})
    assert response.status_code == 200, response.text
    assert response.json()["name"] == "Mapper"
    assert response.json()["rebased"] == ["Based"]
    assert "Mapper" in response.json()["inGame"]
    assert plans.get("Based")["base"] == "Mapper"
    assert plans._path("Based").stat().st_mtime_ns == based_mtime
    renamed = plans.get("Mapper")
    assert (renamed["name"], renamed["output"], renamed["policy"]) == ("Mapper", "Mapper", policy)
    assert plans._path("Mapper").stat().st_mtime_ns == plan_mtime
    assert not plans._path("Caster").exists()
    assert client.get(API + "profiles/Caster").status_code == 404
    assert (folder / "Mapper.filter").read_text() == generated.format("Mapper")
    assert read_state(plans, "Mapper")["filterHash"] == _file_hash(folder / "Mapper.filter")
    assert not output.exists()
    assert [entry["reason"] for entry in _backups("Mapper")] == ["before: second"]
    assert not (paths.filter_backups_dir() / "Caster").exists()
    assert desk_manager.history("Mapper")[0]["document"] == policy
    assert desk_manager.history("Caster") == []
    assert read_state(plans, "Mapper")["lastRun"] == "2026-11-30T12:00:00Z"
    assert not state_path(plans, "Caster").exists()
    profiles = {row["name"]: row for row in client.get(API + "profiles").json()["profiles"]}
    assert {"Mapper", "Other"} <= set(profiles) and "Caster" not in profiles
    assert profiles["Mapper"]["output"] == "Mapper"
    assert profiles["Mapper"]["priceRefresh"]["lastRun"] == "2026-11-30T12:00:00Z"
    assert "Mapper" not in [item["name"] for item in client.get(API + "filters").json()["local"]]
