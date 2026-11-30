"""The filter watchdog: a game start read live from the log refreshes prices and recompiles the
filter plans with price rules, off the event loop, and the outcome shows in the companion state.

Everything runs on scratch folders with fake prices: no network, never the game's filter folder.
"""

import asyncio
import calendar
import datetime as dt
import json
import os
import threading
import time

import pytest

from poe2agent import cli, economy, filter_watchdog, paths
from poe2agent.companion import agent
from poe2agent.companion.logwatch import is_chat, parse_line
from poe2agent.companion.server import Companion
from poe2agent.companion.tracker import Tracker
from poe2agent.filter_store import PlanCompiler, PlanStore, new_plan
from test_companion import content, zone  # noqa: F401 - content is a fixture
from test_filters import fake_prices, game, ladder, store  # noqa: F401 - fixtures

MAPPING = {
    "name": "Mapping",
    "rules": [
        {"name": "valuable", "price": {"min": 5, "unit": "exalted"}, "style": "highlight"},
        {"name": "hide-currency", "action": "hide", "match": {"Class": ["Stackable Currency"]}},
    ],
}
CAMPAIGN = {"name": "Sorceress Campaign - ES from Act 4", "rules": [{"name": "rares", "match": {"Rarity": "Rare"}}]}
FETCHED = "2026-11-25T00:00:00Z"
NOW = calendar.timegm(time.strptime("2026-11-25T00:10:00Z", "%Y-%m-%dT%H:%M:%SZ"))


def opening(when: float) -> str:
    return dt.datetime.fromtimestamp(when).strftime("%Y/%m/%d %H:%M:%S") + " ***** LOG FILE OPENING *****"


@pytest.fixture
def plans(tmp_path):
    store = PlanStore(tmp_path / "plans")
    store.save(json.loads(json.dumps(MAPPING)))
    store.save(json.loads(json.dumps(CAMPAIGN)))
    return store


def run_refresh(plans, store, ladder, prices=fake_prices, **kwargs):
    return filter_watchdog.refresh(
        plans=plans,
        store=store,
        price_source=prices,
        compiler_factory=lambda filters, lookup: PlanCompiler(filters, ladder, price_source=lookup),
        clock=lambda: NOW,
        **kwargs,
    )


def test_game_start_line_is_an_event_and_not_chat():
    event = parse_line("2026/09/07 12:03:18 ***** LOG FILE OPENING *****\r\n")
    assert event is not None and event.kind == "game_start"
    assert event.time == dt.datetime(2026, 9, 7, 12, 3, 18).timestamp()
    assert not is_chat("2026/09/07 12:03:18 ***** LOG FILE OPENING *****")
    assert parse_line("2026/09/07 12:03:18 123 abc [INFO Client 1] ***** LOG FILE OPENING ***** later") is None


def test_only_plans_with_price_rules_are_compiled(plans, store, ladder):
    calls = []

    def prices(league):
        calls.append(league)
        return fake_prices(league)

    plans.save({**json.loads(json.dumps(MAPPING)), "name": "Mapping Two", "output": "Mapping2"})
    outcome = run_refresh(plans, store, ladder, prices)
    assert sorted(entry["plan"] for entry in outcome["compiled"]) == ["Mapping", "Mapping Two"]
    assert outcome["skipped"] == ["Sorceress Campaign - ES from Act 4"]
    assert calls == [None], "one price lookup for every plan of the same league"
    assert (outcome["league"], outcome["pricesFetched"], outcome["pricesStale"], outcome["ok"]) == ("Test League", FETCHED, False, True)
    assert outcome["compiled"][0]["priceItems"] == 2
    assert (store.dir / "Mapping.filter").exists() and (store.dir / "Mapping2.filter").exists()
    assert not (store.dir / "Sorceress Campaign - ES from Act 4.filter").exists(), "plans without prices are left alone"
    assert filter_watchdog.uses_prices(MAPPING) and not filter_watchdog.uses_prices(CAMPAIGN)
    disabled = {"name": "x", "rules": [{"name": "p", "price": {"min": 1}, "disabled": True}]}
    assert not filter_watchdog.uses_prices(disabled)


def test_game_start_keeps_policy_filter_unchanged(plans, store, ladder):
    plans.save({**new_plan("Desk mapping", "storm-caster"), "rules": MAPPING["rules"]})
    result = run_refresh(plans, store, ladder, trigger="game start")
    assert result["ok"]
    assert "Desk mapping" in result["skipped"]
    assert not store._local("Desk mapping").exists()
    assert store._local("Mapping").exists()


def test_stale_prices_are_flagged(plans, store, ladder):
    old = lambda league: {**fake_prices(league), "fetched": "2026-11-24T20:00:00Z"}  # noqa: E731
    assert run_refresh(plans, store, ladder, old)["pricesStale"] is True


def test_failures_leave_the_previous_filter_and_are_recorded(plans, store, ladder, tmp_path):
    assert run_refresh(plans, store, ladder)["ok"]
    before = (store.dir / "Mapping.filter").read_text()

    def offline(league):
        raise economy.FetchError("Could not fetch prices from poe.ninja: timed out")

    plans.save({**json.loads(json.dumps(MAPPING)), "name": "Broken", "base": "No Such Filter"})
    outcome = run_refresh(plans, store, ladder, offline)
    assert outcome["ok"] is False and outcome["compiled"] == []
    assert {error["plan"] for error in outcome["errors"]} == {"Broken", "Mapping"}
    assert any("timed out" in error["error"] for error in outcome["errors"])
    assert (store.dir / "Mapping.filter").read_text() == before, "a failed refresh keeps the filter the game has"

    plans.delete("Broken")
    tracker = Tracker(tmp_path / "companion.db")
    filter_watchdog.record(tracker, outcome)
    shown = filter_watchdog.last(tracker)
    assert shown["ok"] is False and shown["plans"] == [] and shown["errors"][0]["plan"] in ("Broken", "Mapping")
    tracker.close()


def test_a_broken_plan_folder_is_an_error_not_a_crash(store, ladder):
    class Unreadable:
        def all(self):
            raise OSError("permission denied")

    outcome = run_refresh(Unreadable(), store, ladder)
    assert outcome["ok"] is False and "permission denied" in outcome["errors"][0]["error"]


def test_offline_poe_ninja_with_expired_cache_keeps_the_filter(plans, store, ladder, tmp_path, monkeypatch):
    """The production price source must not fall back to expired cached prices: a refresh while
    poe.ninja is unreachable fails, keeps the filter the game has and says so."""
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path / "home"))
    assert run_refresh(plans, store, ladder)["ok"]
    before = (store.dir / "Mapping.filter").read_text()
    cache = economy._cache_dir()
    cache.mkdir(parents=True)
    (cache / "index-state.json").write_text(json.dumps({"economyLeagues": [{"name": "Test League", "indexed": True}]}))
    for kind in economy.FILTER_TYPES:
        (cache / economy.overview_cache_name("Test League", kind)).write_text(json.dumps({"core": {"rates": {"exalted": 100}}, "items": [], "lines": []}))
    for entry in cache.iterdir():
        expired = time.time() - 10 * economy.CACHE_SECONDS
        os.utime(entry, (expired, expired))

    def unreachable(*args, **kwargs):
        raise OSError("network is unreachable")

    monkeypatch.setattr(economy.urllib.request, "urlopen", unreachable)
    outcome = filter_watchdog.refresh(
        plans=plans,
        store=store,
        compiler_factory=lambda filters, lookup: PlanCompiler(filters, ladder, price_source=lookup),
        clock=lambda: NOW,
    )
    assert outcome["ok"] is False and outcome["compiled"] == []
    assert any("unreachable" in error["error"] for error in outcome["errors"])
    assert (store.dir / "Mapping.filter").read_text() == before


def test_a_malformed_plan_does_not_stop_the_others(plans, store, ladder):
    class WithJunk:
        def all(self):
            return ["not a plan", {"name": "Bad rules", "rules": 7}, {"name": "Bad rule", "rules": ["invalid"]}, *plans.all()]

    outcome = run_refresh(WithJunk(), store, ladder)
    assert [entry["plan"] for entry in outcome["compiled"]] == ["Mapping"]
    assert {error["plan"] for error in outcome["errors"]} == {"?", "Bad rules", "Bad rule"}
    assert outcome["ok"] is False


def companion_with(tmp_path, content, lines, run=None):  # noqa: F811 - content is the fixture's value
    log = tmp_path / "Client.txt"
    log.write_text("".join(line + "\n" for line in lines))
    watchdog = filter_watchdog.Watchdog(run or (lambda: {"compiled": [], "errors": [], "ok": True}))
    companion = Companion(db_path=tmp_path / "companion.db", log=log, content=content, watchdog=watchdog)
    companion.catch_up()
    return companion, log


def test_game_start_acts_only_on_live_lines_and_once(tmp_path, content):  # noqa: F811
    now = time.time()
    companion, log = companion_with(tmp_path, content, [opening(now - 5), zone(0, "G1_1", 1)])
    assert not companion.due_refresh(now), "a game start in the backlog read at startup is history"

    with log.open("a") as handle:
        handle.write(opening(now) + "\n")
    companion.poll(now=now)
    assert companion.due_refresh(now)
    assert not companion.due_refresh(now), "one game start, one refresh"

    companion.watchdog.started(now)
    companion.watchdog.finished()
    with log.open("a") as handle:
        handle.write(opening(now + 60) + "\n")
    companion.poll(now=now + 60)
    assert not companion.due_refresh(now + 60), "a restart within the cooldown does not refresh again"

    with log.open("a") as handle:
        handle.write(opening(now - 3600) + "\n")
    companion.poll(now=now + 400)
    assert not companion.due_refresh(now + 400), "a line written long ago is not a game starting now"

    with log.open("a") as handle:
        handle.write(opening(now + 400) + "\n")
    companion.poll(now=now + 400)
    assert companion.due_refresh(now + 400), "after the cooldown a new start refreshes again"
    companion.tracker.close()


def test_refresh_runs_off_the_event_loop_and_shows_in_the_state(tmp_path, content):  # noqa: F811
    threads = []

    def run():
        threads.append(threading.get_ident())
        return {"time": FETCHED, "trigger": "game start", "compiled": [{"plan": "Mapping"}], "league": "Test League", "pricesFetched": FETCHED, "errors": [], "ok": True}

    companion, log = companion_with(tmp_path, content, [zone(0, "G1_1", 1)], run)
    assert companion.state()["filterRefresh"] is None

    async def scenario():
        with log.open("a") as handle:
            handle.write(opening(time.time()) + "\n")
        companion.poll()
        task = companion.start_refresh_if_due()
        assert task is not None and companion.watchdog.running
        assert companion.start_refresh_if_due() is None
        await task
        return threading.get_ident()

    loop_thread = asyncio.run(scenario())
    assert threads and threads[0] != loop_thread, "the compile runs on a worker thread"
    assert not companion.watchdog.running
    shown = companion.state()["filterRefresh"]
    assert shown == {
        "time": FETCHED, "trigger": "game start", "ok": True, "plans": ["Mapping"], "league": "Test League",
        "pricesFetched": FETCHED, "pricesStale": False, "errors": [],
    }
    companion.tracker.close()


def test_a_crashing_refresh_is_recorded(tmp_path, content):  # noqa: F811
    def run():
        raise RuntimeError("boom")

    companion, _log = companion_with(tmp_path, content, [], run)
    outcome = asyncio.run(companion.refresh_filters())
    assert outcome["ok"] is False and companion.state()["filterRefresh"]["errors"][0]["error"] == "boom"
    companion.tracker.close()


def test_watchdog_can_be_turned_off(tmp_path, content, monkeypatch):  # noqa: F811
    monkeypatch.setenv("POE2AGENT_FILTER_WATCHDOG", "0")
    companion = Companion(db_path=tmp_path / "companion.db", log=tmp_path / "Client.txt", content=content)
    assert companion.watchdog is None and not companion.due_refresh()
    companion.tracker.close()
    monkeypatch.setenv("POE2AGENT_FILTER_WATCHDOG", "1")
    assert filter_watchdog.enabled()


def test_cli_refresh_prices_and_runs_state(tmp_path, monkeypatch, capsys, store, ladder):
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path / "home"))
    assert paths.home() == tmp_path / "home", "the CLI test writes only under its own scratch home"
    plan_dir = tmp_path / "plans"
    PlanStore(plan_dir).save(json.loads(json.dumps(MAPPING)))
    PlanStore(plan_dir).save(json.loads(json.dumps(CAMPAIGN)))
    ages = []

    def prices(league, max_age=None, stale_ok=True):
        assert stale_ok is False, "the refresh must not accept expired prices"
        ages.append(max_age)
        return fake_prices(league)

    monkeypatch.setattr(economy, "prices", prices)
    monkeypatch.setattr(filter_watchdog, "PlanStore", lambda: PlanStore(plan_dir))
    monkeypatch.setattr(filter_watchdog, "FilterStore", lambda: store)
    monkeypatch.setattr(filter_watchdog, "PlanCompiler", lambda filters, price_source: PlanCompiler(filters, ladder, price_source=price_source))

    assert cli.main(["filter", "refresh-prices"]) == 0
    outcome = json.loads(capsys.readouterr().out)
    assert [entry["plan"] for entry in outcome["compiled"]] == ["Mapping"] and outcome["trigger"] == "manual"
    assert ages == [1800], "cached prices younger than 30 minutes are reused"
    assert (store.dir / "Mapping.filter").exists()

    assert cli.main(["filter", "refresh-prices", "--max-age", "0"]) == 0
    capsys.readouterr()
    assert ages[-1] == 0

    assert agent.state()["filterRefresh"]["plans"] == ["Mapping"]
    assert cli.main(["runs", "state"]) == 0
    assert json.loads(capsys.readouterr().out)["filterRefresh"]["league"] == "Test League"
