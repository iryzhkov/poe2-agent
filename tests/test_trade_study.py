"""Bulk trade fixtures never contact trade2 or write outside the scratch home."""

import io
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError

import pytest

from poe2agent import bulk_items as bulk, economy, paths, search_goals, trade_study as study
from poe2agent import study_queue, trade_client as tc
from poe2agent.trade_client import TradeClient, TradePaused, read_json
from test_companion import content  # noqa: F401 - fixture
from test_search_goals import matches, searches  # noqa: F401 - fixture


class Response(io.BytesIO):
    def __init__(self, value, headers=None):
        super().__init__(json.dumps(value).encode())
        self.headers = headers or {}
        self.status = 200


class Clock:
    now = 1_800_000_000

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture(autouse=True)
def offline(scratch_home, monkeypatch, request):
    home = scratch_home / request.node.name
    monkeypatch.setenv("POE2AGENT_HOME", str(home))
    assert paths.home() == home and home.is_relative_to(scratch_home)

    def deny(*args, **kwargs):
        pytest.fail("An unmocked HTTP request reached the network")
    monkeypatch.setattr("urllib.request.urlopen", deny)


def limit(policy, rule, state):
    return {"X-Rate-Limit-Policy": policy, "X-Rate-Limit-Rules": "Ip",
            "X-Rate-Limit-Ip": rule, "X-Rate-Limit-Ip-State": state}


def test_uses_a_third_of_all_windows_with_gaps_restarts_and_cache():
    clock = Clock()
    calls = []

    def open_mock(request, timeout):
        calls.append((request.get_method(), clock.now))
        assert request.get_header("User-agent").startswith("poe2-agent/")
        if request.get_method() == "POST":
            return Response({"id": "abc"}, limit("search", "6:10:60,9:30:300", "1:10:0,1:30:0"))
        return Response({"result": []}, limit("fetch", "12:4:10", "1:4:0"))

    def client(ttl=100):
        return TradeClient(ttl=ttl, opener=open_mock, clock=clock, sleep=clock.sleep, monotonic=clock)

    client().fetch(["one"], "a")  # Discover each endpoint's policy independently.
    for n in range(4):
        client().fetch([str(n)], "b")
        client().search("Test League", {"n": n})
    sent = len(calls)
    client().search("Test League", {"n": 1})  # Shared cache costs no network request.
    assert len(calls) == sent
    times = [time for _, time in calls]
    assert all(later - earlier >= tc.MIN_GAP for earlier, later in zip(times, times[1:]))
    for method, rules in (("POST", ((6, 10), (9, 30))), ("GET", ((12, 4),))):
        sent_at = [time for kind, time in calls if kind == method]
        for count, seconds in rules:
            for start in sent_at:
                assert sum(start <= time < start + seconds for time in sent_at) <= count // tc.SHARE
    state = read_json(paths.home() / "trade" / "limits.json", {})
    assert state["policies"]["search"]["rules"]["ip"][1] == [9, 30, 300]
    assert state["policies"]["fetch"]["rules"]["ip"] == [[12, 4, 10]]


def test_searches_are_spaced_and_each_429_slows_them_down():
    clock = Clock()
    calls = []
    fail = []

    def open_mock(request, timeout):
        calls.append(clock.now)
        if fail:
            fail.clear()
            raise HTTPError(request.full_url, 429, "rate limit", {"Retry-After": "10"}, io.BytesIO())
        return Response({"id": "a", "result": []}, limit("search", "30:300:1800", "1:300:0"))

    def search(n):
        TradeClient(opener=open_mock, clock=clock, monotonic=clock, sleep=clock.sleep).search("Test", {"n": n})

    search(1)
    search(2)
    assert calls[1] - calls[0] == pytest.approx(tc.SEARCH_GAP)
    fail.append(True)
    with pytest.raises(TradePaused, match="429"):
        search(3)
    state = read_json(paths.home() / "trade" / "limits.json", {})
    assert state["slowdown"]["factor"] == 2
    clock.now = state["blocked"] + 1
    search(4)
    search(5)  # After the penalty, searches are twice as far apart.
    assert calls[4] - calls[3] == pytest.approx(2 * tc.SEARCH_GAP)
    clock.now += tc.SLOWDOWN_DECAY
    search(6)
    search(7)  # A quiet decay period restores the normal spacing.
    assert calls[6] - calls[5] == pytest.approx(tc.SEARCH_GAP)


def test_bare_429_blocks_for_retry_after_plus_margin():
    clock = Clock()

    def open_mock(request, timeout):
        raise HTTPError(request.full_url, 429, "rate limit", {"Retry-After": "587"}, io.BytesIO())

    with pytest.raises(TradePaused, match="HTTP 429"):
        TradeClient(opener=open_mock, clock=clock, monotonic=clock).fetch(["x"], "y")
    state = read_json(paths.home() / "trade" / "limits.json", {})
    assert state["blocked"] == clock.now + 587 + tc.RETRY_MARGIN


def test_server_count_and_penalty_survive_restart():
    clock = Clock()
    calls = []

    def open_mock(request, timeout):
        calls.append(clock.now)
        if len(calls) == 1:
            return Response({"id": "1"}, limit("search", "5:10:60", "2:10:0"))
        headers = {**limit("search", "5:10:60", "2:10:180"), "Retry-After": "120"}
        raise HTTPError(request.full_url, 429, "rate limit", headers, io.BytesIO())

    def client():
        return TradeClient(opener=open_mock, clock=clock, sleep=clock.sleep, monotonic=clock)

    start = clock.now
    client().search("Test", {"n": 1})
    with pytest.raises(TradePaused, match="429"):
        client().search("Test", {"n": 2})
    assert calls == [start, pytest.approx(start + 11)]
    clock.now += 179
    with pytest.raises(TradePaused, match="paused until"):
        client().fetch(["x"], "y")
    assert len(calls) == 2


@pytest.mark.parametrize("headers", [
    {},
    limit("search", "5:10:60,broken", "1:10:0"),
    limit("search", "5.5:10:60", "1:10:0"),
    limit("search", "5:10:60", "invalid"),
    limit("search", "5:10:60", "1:30:0"),
    {**limit("search", "5:10:60", "1:10:0"), "X-Rate-Limit-Rules": "Ip,Account"},
    {**limit("search", "5:10:60", "1:10:0"), "X-Rate-Limit-Rules": "Ip,Unknown"},
])
def test_invalid_headers_pause_and_persist_block(headers):
    clock = Clock()
    calls = []

    def open_mock(*args, **kwargs):
        calls.append(clock.now)
        return Response({}, headers)

    client = TradeClient(opener=open_mock, clock=clock, monotonic=clock)
    with pytest.raises(TradePaused, match="invalid rate-limit headers"):
        client.search("Test", {})
    state = read_json(paths.home() / "trade" / "limits.json", {})
    assert state["blocked"] > clock.now
    with pytest.raises(TradePaused, match="paused until"):
        TradeClient(opener=open_mock, clock=clock, monotonic=clock).fetch(["x"], "y")
    assert len(calls) == 1


def test_zero_limit_pauses_that_policy():
    clock = Clock()
    client = TradeClient(clock=clock, monotonic=clock, sleep=clock.sleep,
                         opener=lambda *args, **kwargs: Response({}, limit("search", "0:10:0", "1:10:0")))
    client.search("Test", {})
    with pytest.raises(TradePaused, match="prohibits requests"):
        client.search("Test", {"next": True})


@pytest.mark.parametrize(("extra", "delay"), [
    ({"Retry-After": "12.5"}, 12.5),
    ({"Date": "Wed, 21 Oct 2015 07:28:00 GMT",
      "Retry-After": "Wed, 21 Oct 2015 07:28:23 GMT"}, 23),
    ({}, 60),
])
def test_429_penalty_resists_forward_wall_clock_jump(extra, delay, monkeypatch):
    monkeypatch.setattr(tc, "SEARCH_GAP", 0)  # This test measures the penalty alone.
    wall, monotonic = Clock(), Clock()
    calls = []

    def open_mock(request, timeout):
        calls.append(monotonic.now)
        if len(calls) == 1:
            headers = {**limit("search", "9:60:0", "1:60:0"), **extra}
            raise HTTPError(request.full_url, 429, "rate limit", headers, io.BytesIO())
        return Response({}, limit("search", "9:60:0", "1:60:0"))

    client = TradeClient(opener=open_mock, clock=wall, monotonic=monotonic, sleep=monotonic.sleep)
    with pytest.raises(TradePaused, match="429"):
        client.search("Test", {})
    start = wall.now
    state = read_json(paths.home() / "trade" / "limits.json", {})
    assert state["blocked"] == start + delay + 1
    wall.now += 3600
    monotonic.now += delay + .5
    with pytest.raises(TradePaused, match="paused until"):
        client.search("Test", {})
    monotonic.now += .5
    client.search("Test", {})
    assert calls == [start, start + delay + 1]


def test_official_league_precedes_indexed_previous_league(monkeypatch):
    def open_mock(request, timeout):
        assert request.full_url.endswith("/data/leagues")
        return Response({"result": [{"id": "Standard"}, {"id": "HC Current"},
                                    {"id": "Current"}, {"id": "Previous"}]})
    monkeypatch.setattr("urllib.request.urlopen", open_mock)
    monkeypatch.setattr(economy, "leagues", lambda *args, **kwargs: [{"name": "Previous", "indexed": True, "hardcore": False}])
    assert economy.default_league() == "Current"
    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: pytest.fail("Expected cached league"))
    assert economy.default_league() == "Current"
    # The companion reads the cache only; a stale official list still beats poe.ninja.
    assert economy.default_league(0, cache_only=True) == "Current"


def test_waystone_clipboard_and_disabled_plan(searches):
    store = searches
    result = store.compile("keep-waystones-15")
    assert len(result["regex"]) <= 250
    item = ("Item Class: Waystones", "Waystone (Tier 15)", "Item Rarity: +54%", "Corrupted")
    assert matches(result, *item)
    assert not matches(result, *item[:-1])
    assert not matches(result, *item, "Unidentified")
    assert not matches(result, *item, "Rarity: Unique")
    assert matches(result, *item[:2], "Waystone Drop Chance: +1000%", "Corrupted")
    for penalty in bulk.DEFAULT_PENALTIES:
        assert not matches(result, *item, penalty)
    assert matches(result, *item, "-7% maximum Player Resistances")
    assert not matches(store.compile("keep-waystones-15", penalties=["exposure"]),
                       *item, "-7% maximum Player Resistances")
    prism = "+32(30-34)% Monster Elemental Resistances"
    assert matches(result, *item, prism)
    every = store.compile("keep-waystones-15", penalties=list(bulk.OPTIONAL_PENALTIES))
    assert len(every["regex"]) <= 250
    assert not matches(every, *item, prism)
    assert matches(every, *item, "Monster Damage Penetrates 15% Elemental Resistances")
    run = store.compile("run-waystones")
    assert len(run["regex"]) <= 250
    assert not {"prism", "exposure"} & run["penaltyOptions"].keys()
    good = ("Waystone (Tier 7)", "Item Rarity: +31%")
    for tier in (3, 15):
        assert matches(run, "Item Class: Waystones", f"Waystone (Tier {tier})", "Pack Size: +16%",
                       "Monsters deal 12% of Damage as Extra Chaos")
    assert not matches(run, "Waystone (Tier 7)", "Item Rarity: +12%")
    for bad in (prism, "Unidentified", "-7% maximum Player Resistances",
                "Monster Damage Penetrates 15% Elemental Resistances", *bulk.DEFAULT_PENALTIES):
        assert not matches(run, *good, bad)
    assert not matches(run, "Item Class: Tablet", "Overseer Tablet", "25% increased Waystones found in Map")
    every_run = store.compile("run-waystones", penalties=list(run["penaltyOptions"]))
    assert len(every_run["regex"]) <= 250
    assert matches(every_run, *good)
    assert not matches(every_run, *good, "Players have 25% less Cooldown Recovery Rate")
    assert "Unverified" in " ".join(result["notes"])
    report = store.learn_item("\n".join((*item, "Pack Size: +30%", "Monster Rarity: +55%", "Monster Effectiveness: +45%")))
    assert report["labels"]["Pack Size"]
    assert "Unverified" not in " ".join(store.compile("keep-waystones-15")["notes"])
    study.targets(disable=["t1", "t7", "t11"])
    plans = study.plan("waystones", data=searches.data)
    assert {scope.tier for scope in plans} == {15, 16}
    assert [t["id"] for t in study.targets() if not t["enabled"]] == ["waystones-1", "waystones-7", "waystones-11"]
    with pytest.raises(ValueError, match="120 searches"):
        study.plan("waystones", budget=10, data=searches.data)


def test_jewel_fragment_matches_rendered_repoe_template(searches):
    result = searches.compile("keep-jewels-sapphire")
    assert matches(result, "Item Class: Jewels", "Sapphire", "12% increased Spell Damage")
    assert not matches(result, "Item Class: Jewels", "Time-Lost Sapphire", "14% increased Spell Damage")
    assert not matches(result, "Item Class: Jewels", "Sapphire", "5% increased Spell Damage")


def test_tablet_fragment_matches_rendered_repoe_template(searches):
    data = searches.data
    data.item_classes["TowerAugmentation"] = {"name": "Tablet"}
    data.bases["Ritual Tablet"] = {"name": "Ritual Tablet", "item_class": "TowerAugmentation",
                                  "domain": "tablet", "tags": ["ritual"]}
    data.mods["TowerRitualAdditionalReroll"] = {
        "domain": "tablet", "generation_type": "suffix", "required_level": 1,
        "groups": ["Reroll"], "stats": [{"id": "rerolls"}],
        "text": "Ritual Altars in Map allow rerolling Favours (1-3) additional times",
        "spawn_weights": [{"tag": "ritual", "weight": 1}],
    }
    result = searches.compile("keep-tablets-ritual")
    assert matches(result, "Ritual Tablet", "Ritual Altars in Map allow rerolling Favours 2 additional times")
    assert not matches(result, "Ritual Tablet", "Ritual Altars in Map allow rerolling Favours an additional time")
    assert not matches(result, "Irradiated Tablet", "Ritual Altars in Map allow rerolling Favours 3 additional times")


@pytest.mark.parametrize("base", bulk.TABLETS)
def test_tablet_keep_matches_shared_repoe_mod_in_both_forms(searches, base):
    data = searches.data
    data.item_classes["TowerAugmentation"] = {"name": "Tablet"}
    name = f"{base} Tablet"
    data.bases[name] = {"name": name, "item_class": "TowerAugmentation",
                       "domain": "tablet", "tags": ["tablet"]}
    data.mods["TowerMapAdditionalModifier"] = {
        "domain": "tablet", "generation_type": "suffix", "required_level": 1,
        "groups": ["AdditionalModifier"], "stats": [{"id": "map_additional_modifiers"}],
        "text": "Map has (1-2) additional random Modifiers",
        "spawn_weights": [{"tag": "tablet", "weight": 1}],
    }
    top_two = bulk.keep(bulk.select_scopes("tablets", base)[0], data, 2)
    assert matches(top_two, name, "Map has 1 additional random Modifier")
    assert matches(top_two, name, "Map has 2 additional random Modifiers")
    assert not matches(top_two, name, "Map has 2 additional random Monsters")
    top_one = bulk.keep(bulk.select_scopes("tablets", base)[0], data, 1)
    assert matches(top_one, name, "Map has 2 additional random Modifiers")
    assert not matches(top_one, name, "Map has 1 additional random Modifier")


# Cleaned English templates and roll cutoffs from the local RePoE snapshot.
# Pin the input to the compiler so these cases run without downloading RePoE.
REPOE_KEEP = json.loads((Path(__file__).parent / "fixtures" / "bulk_keep_repoe.json").read_text())


@pytest.mark.parametrize("scope", bulk.scopes(), ids=lambda scope: scope.id)
@pytest.mark.parametrize("depth", [1, 2])
def test_all_keep_patterns_match_real_rolls(scope, depth, monkeypatch):
    if scope.tier:
        features = bulk.features(scope, None)
    else:
        features = [bulk.Feature(template, template, tuple(floors))
                    for template, floors in REPOE_KEEP[scope.id]]
        monkeypatch.setattr(bulk, "features", lambda *_: features)
    result = bulk.keep(scope, None, depth)
    assert result["regex"] and result["length"] <= result["limit"]
    count = next((int(match[1]) for note in result["notes"]
                  if (match := re.match(r"Included (\d+) of", note))), len(features))
    headers = [f"Item Class: {scope.item_class}", "Rarity: Rare"]
    if scope.tier:
        headers.extend([f"Waystone (Tier {scope.tier})", "Corrupted"])
    elif scope.base:
        headers.append(scope.base)
    assert not matches(result, *headers)
    for feature in features[:count]:
        if scope.tier:
            floor = feature.floors[2 if depth == 1 else 1]
            positive = f"{feature.label}: +{floor}%"
            negative = f"{feature.label}: +{floor - 1}%"
        else:
            floor = feature.floors[max(0, len(feature.floors) - depth)]
            positive = feature.template.replace("#", str(floor))
            negative = feature.template.replace("#", str(floor - 1)) if floor else positive + " (unrelated)"
        assert matches(result, *headers, positive), positive
        assert not matches(result, *headers, negative), negative


@pytest.mark.parametrize("variant", bulk.TABLET_JACKPOTS)
def test_tablet_jackpot_matches_all_three_mechanic_mods(variant):
    scope = bulk.select_scopes("tablets", variant)[0]
    jackpot, = bulk.jackpots(scope)
    search = jackpot.json(scope, {})
    # The leading three entries are the selected mechanic mods in the RePoE fixture.
    lines = [template.replace("#", str(floors[-1])) for template, floors in REPOE_KEEP[scope.id][:3]]
    assert len(search["regex"]) <= 250
    assert matches(search, scope.base, *lines)
    assert not matches(search, "Irradiated Tablet", *lines)
    for i in range(len(lines)):
        assert not matches(search, scope.base, *lines[:i], *lines[i + 1:])
    row = {"id": "a", "divine": 7.5, "properties": {}, "mods": {"explicitMods": lines}}
    assert study._jackpot_hints(scope, [(None, {"rows": [row]})]) == {jackpot.id: 7.5}


@pytest.mark.parametrize("tier", bulk.WAYSTONE_TIERS)
def test_waystone_jackpot_covers_each_top_property(tier):
    scope = bulk.select_scopes("waystones", str(tier))[0]
    jackpot, = bulk.jackpots(scope)
    search = jackpot.json(scope, {})
    assert len(search["regex"]) <= 250
    header = [f"Waystone (Tier {tier})", "Corrupted"]
    for label, _, _, floors in bulk.TOTALS:
        assert matches(search, *header, f"{label}: +{floors[-1]}%")
        assert not matches(search, *header, f"{label}: +{floors[-1] - 1}%")
        assert not matches(search, *header, "Unidentified", f"{label}: +{floors[-1]}%")
    if tier == 15:
        assert not matches(search, header[0], "Pack Size: +30%")


def test_trade_query_price_scope_and_count():
    scope = bulk.select_scopes("waystones", "t15")[0]
    feature = bulk.features(scope, None)[0]
    query = study.query_for(scope, study.Probe("rare", "single", ((feature, 35),)), {}, {})["query"]
    assert query["status"] == {"option": "securable"}
    assert query["filters"]["misc_filters"]["filters"]["corrupted"] == {"option": "true"}
    assert query["filters"]["map_filters"]["filters"] == {"map_tier": {"min": 15, "max": 15}, "map_iir": {"min": 35}}
    assert query["filters"]["trade_filters"]["filters"]["indexed"] == {"option": "3days"}
    band = study.Probe("divine band", "band", band="around-1-divine")
    filters = study.query_for(scope, band, {}, {"divine": 1})["query"]["filters"]
    assert filters["trade_filters"]["filters"]["price"] == {"option": "divine", "min": 1, "max": 1}

    amulet = bulk.select_scopes("amulets")[0]
    life = bulk.Feature("life", "+# to maximum Life", (100,))
    spirit = bulk.Feature("spirit", "+# to Spirit", (30,))
    probe = study.Probe("count", "count", ((life, 100), (spirit, 30)), 2)
    payload = study.query_for(amulet, probe, {"# to maximum life": "explicit.life", "# to spirit": "explicit.spirit"}, {})
    assert payload["query"]["stats"] == [{"type": "count", "value": {"min": 2},
                                           "filters": [{"id": "explicit.life", "value": {"min": 100}},
                                                       {"id": "explicit.spirit", "value": {"min": 30}}]}]


def observation(rows, depth=20, turnover=.25):
    return {"rows": rows, "depth": depth, "turnoverPerDay": turnover,
            "freshCount": 0, "fetchedCount": len(rows), "skipped": False}


def test_tiers_group_prices_and_preserve_t15_scope():
    scope = bulk.select_scopes("waystones", "15")[0]
    rarity, drop, pack, *_ = bulk.features(scope, None)

    def rows(feature, amount):
        return [{"id": feature.label + str(i), "divine": amount + i * 0.005,
                 "properties": {feature.label: "+112%"}, "mods": {}} for i in range(5)]

    observations = [(study.Probe(f.label, "single", ((f, f.floors[0]),)), observation(rows(f, price)))
                    for f, price in ((rarity, .2), (drop, .23), (pack, 11))]
    tiers = study.sell_ladder(scope, observations, "2026-11-25")
    assert tiers[0]["name"] == "Price individually"
    assert tiers[1]["priceDivine"] == pytest.approx(.2)
    assert tiers[1]["samples"] == 10 and tiers[1]["lossDivine"] > 0
    assert all(len(row["regex"]) <= 250 and "Corrupted" in row["regex"] for row in tiers[1:])


def test_depth_and_ceiling_gate_bulk_tiers():
    scope = bulk.select_scopes("waystones", "16")[0]
    rarity, drop, pack, *_ = bulk.features(scope, None)

    def rows(feature, amount):
        return [{"id": feature.label + str(i), "divine": amount, "properties": {feature.label: "+112%"},
                 "mods": {}} for i in range(5)]

    observations = [(study.Probe("Market floor", "floor"), observation(rows(rarity, .4)))] + [
        (study.Probe(f.label, "single", ((f, f.floors[0]),)), observation(rows(f, price)))
        for f, price in ((rarity, 1.2), (pack, 10), (drop, 10.1))]
    tiers = study.sell_ladder(scope, observations, "2026-11-26")
    assert [row["priceDivine"] for row in tiers] == [None, 10, 1.2, .4]
    observations[1][1]["depth"] = 19
    tiers = study.sell_ladder(scope, observations, "2026-11-26", bulk_ceiling=2)
    assert [row["priceDivine"] for row in tiers] == [None, .4]
    assert tiers[1]["depth"] == 20 and tiers[1]["turnoverPerDay"] == .25


def test_each_price_step_becomes_one_search():
    scope = bulk.select_scopes("waystones", "16")[0]
    rarity, drop, pack, *_ = bulk.features(scope, None)

    def rows(feature, amount):
        return [{"id": feature.label + str(i), "divine": amount, "properties": {feature.label: "+112%"},
                 "mods": {}} for i in range(5)]

    rates = {"alch": .0125}
    observations = [(study.Probe("Market floor", "floor"), observation(rows(rarity, .05)))] + [
        (study.Probe(f.label, "single", ((f, f.floors[0]),)), observation(rows(f, price)))
        for f, price in ((rarity, 2.5), (pack, 3.5), (drop, .2))]
    tiers = study.sell_ladder(scope, observations, "2026-11-26", rates=rates)
    assert [(row.get("step"), row["name"]) for row in tiers] == [
        (None, "Price individually"), ("2 div", f"{pack.label} / {rarity.label}"),
        ("10 alch", drop.label), ("1 alch", "Market floor")]
    assert "|" in tiers[1]["regex"]
    assert [name for name, _ in study.price_steps(rates)] == [
        "5 div", "2 div", "1 div", "10 alch", "5 alch", "1 alch"]
    steps = study.price_steps(rates)
    assert study.price_step(.001, steps) == (6, "Under 1 alch")
    assert study.price_step(.95, steps) == (2, "1 div")
    assert study.price_step(.90, steps) == (2, "1 div")
    assert study.price_step(.899, steps) == (3, "10 alch")
    # A predicate in the floor's own step adds nothing: the floor search already matches it.
    observations[3][1]["rows"] = rows(drop, .055)
    assert [row["name"] for row in study.sell_ladder(scope, observations, "d", rates=rates)][-1] == "Market floor"
    assert len(study.sell_ladder(scope, observations, "d", rates=rates)) == 3


def test_market_floor_above_ceiling_goes_into_manual_note():
    scope = bulk.select_scopes("waystones", "15")[0]
    rows = [{"id": str(i), "divine": 11, "properties": {}, "mods": {}} for i in range(3)]
    tiers = study.sell_ladder(scope, [(study.Probe("baseline", "floor"), observation(rows))], "2026-11-25")
    assert [(row["name"], row["priceDivine"]) for row in tiers] == [("Price individually", None)]


def test_refresh_budget_counts_calls_across_kinds(monkeypatch, capsys):
    from poe2agent import cli

    def one_probe(kind, *args):
        scope = bulk.select_scopes(kind)[0]
        return {scope: ([], [study.Probe("market floor", "floor")])}

    monkeypatch.setattr(study, "plan", one_probe)
    assert cli.main(["trade", "refresh", "--plan", "--budget", "24"]) == 1
    assert "20 searches and up to 25" in capsys.readouterr().err
    assert cli.main(["trade", "refresh", "--plan", "--budget", "25"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["planned"] == 20 and summary["plannedHttpCalls"] == 25


def test_t16_floor_uses_lowest_cluster():
    asks = (.32, .4, .4, .4, .79, .85, .87, .9, .95, 1)
    assert study.quick_sale_price([{"divine": ask} for ask in asks]) == .4
    assert study.quick_sale_price([{"divine": ask} for ask in (1, 2, 3, 4, 5, 6)]) == 3


@pytest.mark.parametrize(("asks", "expected", "fresh", "dropped"), [
    ([(.05, 30), *[(.4, 301)] * 3], .4, 1, 1),
    ([(.4, 30)] * 10, .4, 10, 0),
    ([(.4, 301)] * 3 + [(.4, 30), (.5, 30)], .4, 2, 0),
])
def test_fresh_listing_filter(asks, expected, fresh, dropped):
    now = Clock.now
    ids = [str(i) for i in range(len(asks))]

    class Client:
        def search(self, league, query):
            return {"id": "query", "result": ids, "total": 42, "searchedAt": now}

        def fetch(self, listing_ids, query_id):
            assert listing_ids == ids and query_id == "query"
            return {"fetchedAt": now, "result": [
                {"id": id_, "item": {}, "listing": {
                    "indexed": datetime.fromtimestamp(now - age, timezone.utc).isoformat(),
                    "price": {"amount": ask, "currency": "divine"},
                }} for id_, (ask, age) in zip(ids, asks)]}

    scope = bulk.select_scopes("waystones", "16")[0]
    entry = study.take_sample(Client(), "Test", {}, {"divine": 1}, scope)
    assert study.quick_sale_price(entry["rows"]) == expected
    assert entry["depth"] == 42 and entry["fetchedCount"] == len(asks)
    assert entry["freshCount"] == fresh and entry["freshDropped"] == dropped
    assert len(entry["listings"]) == len(asks)


def test_merchant_listing_from_offline_seller_is_sampled():
    now = 1_800_000_000.0
    row = {"id": "m", "item": {"properties": []},
           "listing": {"indexed": datetime.fromtimestamp(now - 60, timezone.utc).isoformat(),
                       "account": {"online": False}, "price": {"type": "~b/o", "amount": 20, "currency": "vaal"}}}
    sample = study.sample_row(row, {"vaal": 0.016}, now)
    assert sample and abs(sample["divine"] - 0.32) < 1e-9


def test_sample_age_uses_cached_fetch_timestamp():
    clock = Clock()
    item = {"corrupted": True}
    listing = {"indexed": datetime.fromtimestamp(clock.now - 301, timezone.utc).isoformat(),
               "account": {"online": {}}, "price": {"amount": 1, "currency": "divine"}}

    def open_mock(request, timeout):
        if request.get_method() == "POST":
            return Response({"id": "a", "result": ["x"]}, limit("search", "10:10:60", "1:10:0"))
        return Response({"result": [{"id": "x", "item": item, "listing": listing}]},
                        limit("fetch", "10:10:60", "1:10:0"))

    client = TradeClient(opener=open_mock, clock=clock, monotonic=clock, sleep=clock.sleep, ttl=2 * study.TTL)
    scope = bulk.select_scopes("waystones", "15")[0]
    first = study.take_sample(client, "Test", {}, {"divine": 1}, scope)
    clock.now += study.TTL + 10
    assert first["rows"] and study.take_sample(client, "Test", {}, {"divine": 1}, scope) == first


@pytest.mark.parametrize("queue_id", [None, "queue-request"])
def test_study_checkpoints_and_resumes_without_repeating_finished_probes(monkeypatch, searches, queue_id):
    scope = bulk.select_scopes("waystones", "15")[0]
    feature = bulk.features(scope, None)[0]
    probes = [study.Probe("baseline", "floor"), study.Probe("rarity", "single", ((feature, 30),))]
    plans = {scope: ([feature], probes)}
    calls = []
    clock = Clock()

    class Client:
        def clock(self):
            return clock()

        def search(self, league, body):
            calls.append(body)
            if len(calls) == 2:
                raise TradePaused("pause")
            ids = ["a", "b", "c"] if clock.now == Clock.now else ["b", "c", "d"]
            return {"id": "fixture", "result": ids, "total": 25}

        def fetch(self, ids, query):
            return {"result": [{"id": key, "item": {"corrupted": True, "properties": [
                {"name": "[ItemRarity|Item Rarity]", "values": [["+40%", 1]]}]},
                "listing": {"indexed": datetime.fromtimestamp(clock(), timezone.utc).isoformat(),
                            "account": {"online": True}, "price": {"amount": 1, "currency": "chaos"}}}
                    for key in ids]}

    monkeypatch.setattr(study, "exchange_rates", lambda league: {"chaos": .02})
    def run(request_id):
        if request_id is None:
            return study.study("waystones", plans, league="Fixture", client=Client())
        return study._run("waystones", plans, study.describe(plans), "Fixture", Client(), 10, request_id)

    first = run(queue_id)
    assert first["status"] == "paused" and first["done"] == 1
    second = run(queue_id)
    assert second["id"] == first["id"] and second["status"] == "complete" and second["done"] == 2
    assert calls[1] == calls[2] and len(calls) == 3
    history = study.sell_tiers("waystones", "15", history=True)["history"]
    assert len(history) == 1
    assert history[0]["observations"][scope.id]["0"]["rows"][0]["divine"] == .02
    assert second["results"][scope.id]["tiers"][-1]["turnoverPerDay"] is None
    clock.now += 2 * study.DAY_SECONDS
    third = run("new-request" if queue_id else None)
    assert third["results"][scope.id]["tiers"][-1]["turnoverPerDay"] == pytest.approx(1 / 6)


def test_price_band_counts_resume_and_set_price(monkeypatch, searches):
    scope = bulk.select_scopes("waystones", "16")[0]
    plans = {scope: ([], [study.Probe("market floor", "floor")])}
    clock = Clock()
    calls = []

    class Client:
        def clock(self):
            return clock()

        def search(self, league, body):
            price = body["query"]["filters"]["trade_filters"]["filters"].get("price")
            calls.append(price)
            if price is None:
                ids = ["a", "b", "c"] if clock.now == Clock.now else ["b", "c", "d"]
                return {"id": "query", "result": ids, "total": 100}
            maximum = price["max"]
            if maximum == 20 and len(calls) == 3:
                raise TradePaused("pause")
            return {"total": {16: 4, 20: 8, 24: 24}[maximum]}

        def fetch(self, ids, query):
            return {"result": [
                {"id": id_, "item": {}, "listing": {
                    "indexed": datetime.fromtimestamp(clock.now - 301, timezone.utc).isoformat(),
                    "price": {"amount": .4, "currency": "divine"},
                }} for id_ in ids]}

    monkeypatch.setattr(study, "exchange_rates", lambda league: {"divine": 1, "exalted": .025})
    first = study.study("waystones", plans, league="Fixture", client=Client())
    assert (first["status"], first["done"], first["planned"], first["plannedHttpCalls"]) == ("paused", 2, 4, 5)
    resumed = study.study("waystones", plans, league="Fixture", client=Client())
    assert resumed["status"] == "complete" and resumed["id"] == first["id"]
    assert calls == [None, {"max": 16}, {"max": 20}, {"max": 20}, {"max": 24}]
    tier = resumed["results"][scope.id]["tiers"][-1]
    assert tier["priceDivine"] == .5 and tier["competitionDepth"] == 8
    assert tier["estimatedSellDays"] is None
    clock.now += study.DAY_SECONDS
    next_study = study.study("waystones", plans, league="Fixture", client=Client())
    tier = next_study["results"][scope.id]["tiers"][-1]
    assert tier["estimatedSellDays"] == pytest.approx(.24)


def test_sell_tiers_use_cached_current_league_or_latest_study(capsys):
    from poe2agent import cli, mcp_server

    scope_id = "waystones-16"
    study_id = "20261125T010000-old"
    tc.write_json(study._study_path(study_id), {
        "id": study_id, "kind": "waystones", "league": "Old", "status": "complete",
        "planned": 1, "done": 1, "error": None, "finished": "2026-11-25T01:00:00Z",
        "results": {scope_id: {"tiers": [{"priceDivine": .4}]}},
    })
    assert mcp_server.sell_tiers("waystones", "16")["targets"][0]["study"]["league"] == "Old"
    client = TradeClient(opener=lambda *args, **kwargs: Response({"result": [{"id": "Current"}]}))
    client.leagues()  # Seed the same official catalog cache used by the read-only views.

    view = mcp_server.sell_tiers("waystones", "16", history=True)
    assert view["league"] == "Current" and view["history"] == []
    assert view["targets"][0]["study"] is None
    assert cli.main(["trade", "sell-tiers", "waystones", "--tier", "16"]) == 0
    assert json.loads(capsys.readouterr().out)["targets"][0]["study"] is None
    assert cli.main(["trade", "sell-tiers", "waystones", "--tier", "16", "--league", "Old"]) == 0
    assert json.loads(capsys.readouterr().out)["targets"][0]["study"]["league"] == "Old"


def test_progress_follows_the_most_recently_written_study():
    import os

    def record(study_id, status, done, mtime):
        path = study._study_path(study_id)
        tc.write_json(path, {"id": study_id, "kind": "waystones", "league": "L", "status": status,
                             "planned": 60, "done": done, "error": None, "finished": None, "results": {}})
        os.utime(path, (mtime, mtime))

    # An older study resumed after a newer one finished keeps its older name.
    record("20261126T004942-resumed", "paused", 17, 2_000)
    record("20261126T005332-finished", "complete", 30, 1_000)
    assert study.sell_tiers("waystones", league="L")["progress"]["id"] == "20261126T004942-resumed"


@pytest.mark.linux_only
@pytest.mark.parametrize("invocation", [None, "abc"])
def test_worker_gets_its_own_scope_with_user_bus(monkeypatch, invocation):
    monkeypatch.setattr(study.shutil, "which", lambda name: "/usr/bin/" + name)
    if invocation:
        monkeypatch.setenv("INVOCATION_ID", invocation)
    else:
        monkeypatch.delenv("INVOCATION_ID", raising=False)
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/scratch/runtime")
    monkeypatch.setattr(study.Path, "exists", lambda path: str(path) == "/scratch/runtime/bus")
    command = study._own_scope()
    assert command[:5] == ["systemd-run", "--user", "--scope", "--quiet", "--collect"]
    assert command[-1].startswith("--unit=poe2-study-")
    assert study._own_scope()[-1] != command[-1]

    monkeypatch.setattr(study.Path, "exists", lambda path: False)
    assert study._own_scope() == []
    monkeypatch.setattr(study.Path, "exists", lambda path: True)
    monkeypatch.setattr(study.shutil, "which", lambda name: None)
    assert study._own_scope() == []
    monkeypatch.setattr(study.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    assert study._own_scope() == []


def test_study_never_resumes_or_measures_turnover_across_leagues(monkeypatch):
    scope = bulk.select_scopes("waystones", "16")[0]
    plans = {scope: ([], [study.Probe("market floor", "floor")])}
    clock = Clock()
    calls = []
    current = "Old"

    class Client:
        def clock(self):
            return clock()

        def search(self, league, query):
            calls.append(league)
            return {"id": "query", "result": [f"{league}-{i}" for i in range(3)], "total": 20}

        def fetch(self, ids, query):
            return {"result": [
                {"id": id_, "item": {}, "listing": {
                    "indexed": datetime.fromtimestamp(clock.now - 301, timezone.utc).isoformat(),
                    "price": {"amount": .4, "currency": "divine"},
                }} for id_ in ids]}

    monkeypatch.setattr(study.economy, "default_league", lambda **kwargs: current)
    monkeypatch.setattr(study, "exchange_rates", lambda league: {"divine": 1})
    old = study.study("waystones", plans, client=Client())
    old_record = read_json(study._study_path(old["id"]), {})
    paused = {**old_record, "id": "20261126T000000-paused", "status": "paused", "results": {}, "finished": None}
    tc.write_json(study._study_path(paused["id"]), paused)

    current = "Current"
    clock.now += study.DAY_SECONDS
    new = study.study("waystones", plans, client=Client())
    assert new["league"] == "Current" and new["id"] not in (paused["id"], old["id"])
    assert calls == ["Old", "Current"]
    assert new["results"][scope.id]["tiers"][-1]["turnoverPerDay"] is None
    assert read_json(study._study_path(paused["id"]), {}) == paused


@pytest.fixture
def queue_plans(monkeypatch):
    # The minimal search fixture lacks the full ring and tablet class catalog.
    monkeypatch.setattr(bulk, "features", lambda scope, data: [])


def test_queue_order_eta_and_legacy_flags(searches, queue_plans, monkeypatch):
    study.targets(enable=["t16"], disable=["breach"])
    assert study_queue.queue_status() == []
    now = 1_800_000_000
    monkeypatch.setattr(TradeClient, "_limit_clock", lambda self: now)
    monkeypatch.setattr(tc, "SEARCH_GAP", 20)
    tc.write_json(study.directory() / "limits.json", {"slowdown": {"factor": 2, "since": now}})
    study_queue.change_queue("add", "t16")
    study_queue.change_queue("add", "tablets-breach")
    entries = study_queue.change_queue("add", "t16")
    first, second = entries
    assert [first["target"], second["target"]] == ["waystones-16", "tablets-breach"]
    assert read_json(study.directory() / "study-queue.json", None)[0]["id"] == first["id"]
    assert first["etaSeconds"] == first["planned"] * 40
    assert second["etaSeconds"] == (first["planned"] + second["planned"]) * 40
    assert study_queue.change_queue("front", "tablets-breach")[0]["id"] == second["id"]
    assert [row["id"] for row in study_queue.change_queue("remove", "tablets-breach")] == [first["id"]]


def test_queue_runner_waits_and_resumes_the_same_study(searches, queue_plans, monkeypatch):
    first, = study_queue.change_queue("add", "t16")
    study_queue.change_queue("add", "tablets-breach")
    clock = Clock()
    monkeypatch.setattr(TradeClient, "_limit_clock", lambda self: clock())
    calls = []
    monkeypatch.setattr(study, "start_background", lambda *args, **kwargs: calls.append((args, kwargs)))
    with tc.file_lock(study.directory() / "study.lock"):
        study_queue.run_next()
    assert not calls
    study_queue.run_next()
    study_queue.run_next()
    assert len(calls) == 1
    assert calls[0][0] == ("waystones", "16")
    assert calls[0][1]["queue_id"] == first["id"]

    checkpoint = {"id": "sample", "kind": "waystones", "league": "Fixture",
                  "queueId": first["id"], "status": "paused", "planned": first["planned"],
                  "done": 3, "error": "Rate limit", "results": {}}
    tc.write_json(study.directory() / "studies" / "sample.json", checkpoint)
    tc.write_json(study.directory() / "limits.json", {"blocked": clock() + 60})
    clock.sleep(30)
    study_queue.run_next()
    assert len(calls) == 1
    paused = study_queue.queue_status()[0]
    assert paused["id"] == first["id"] and paused["status"] == "paused" and paused["done"] == 3
    assert paused["etaSeconds"] == 30 + (first["planned"] - 3) * tc.SEARCH_GAP
    clock.sleep(30)
    study_queue.run_next()
    assert calls[0] == calls[1]
    tc.write_json(study.directory() / "studies" / "sample.json", {**checkpoint, "status": "complete"})
    study_queue.run_next()
    assert calls[2][0] == ("tablets", "breach")


def test_companion_queue_api(searches, content, queue_plans):
    from starlette.testclient import TestClient

    from poe2agent.companion import server
    from test_companion import make

    with tc.file_lock(study.directory() / "study.lock"), TestClient(server.create_app(make(paths.home(), content, []))) as client:
        assert client.get("/api/sell?kind=tablets").json()["queue"] == []
        for target in ("rings-all", "tablets-breach"):
            response = client.post("/api/sell/queue", json={"operation": "add", "target": target})
            assert response.status_code == 202
        response = client.post("/api/sell/queue", json={"operation": "front", "target": "tablets-breach"})
        assert response.status_code == 200 and response.json()[0]["target"] == "tablets-breach"
        rows = client.get("/api/sell?kind=rings").json()["queue"]
        assert [entry["position"] for entry in rows] == [1, 2]
        assert client.post("/api/sell/queue", json={"operation": "remove", "target": "rings-all"}).is_success
        assert client.post("/api/sell/queue", json={"operation": "add", "target": "invalid"}).status_code == 400


def test_companion_targets_progress_and_clipboard(searches, content, monkeypatch):
    from starlette.testclient import TestClient

    from poe2agent import cli, mcp_server, vendor
    from poe2agent.companion import server
    from poe2agent.trade_client import write_json
    from test_companion import make

    assert cli.main(["trade", "targets", "--disable", "t7", "--disable", "t11"]) == 0
    mcp_server.trade_targets(disable=["t1"])
    assert mcp_server.trade_study("waystones")["planned"] == 120
    date = "2026-11-25T23:00:00Z"
    search = searches.compile("keep-waystones-15")["regex"]
    write_json(study.directory() / "studies" / "20261125T230000.json", {
        "id": "fixture", "kind": "waystones", "league": "Fixture", "status": "complete",
        "planned": 1, "done": 1, "error": None, "finished": date,
        "results": {
            "waystones-15": {"tiers": [{"name": "First", "regex": search},
                                      {"name": "Second", "regex": "second"}]},
            "waystones-16": {"tiers": [{"name": "Other target", "regex": "other"}]},
        },
    })
    write_json(study.directory() / "studies" / "20261125T230001.json", {
        "id": "paused", "kind": "waystones", "league": "Fixture", "status": "paused",
        "planned": 36, "done": 1, "error": "Paused", "finished": None, "results": {},
    })
    write_json(study.directory() / "studies" / "20261125T230002.json", {
        "id": "later", "kind": "tablets", "league": "Fixture", "status": "complete",
        "planned": 1, "done": 1, "error": None, "finished": date, "results": {},
    })
    copied = []
    monkeypatch.setattr(vendor, "copy_to_clipboard", copied.append)
    monkeypatch.setattr(study, "start_background", lambda kind, *, bulk_ceiling, explicit: {"status": "queued", "planned": 36, "kind": kind})
    companion = make(paths.home(), content, [])
    with TestClient(server.create_app(companion)) as client:
        first = client.get("/api/sell?kind=waystones&plan=true").json()
        assert first["plan"]["planned"] == 300
        assert first["progress"]["status"] == "paused"
        queued = client.post("/api/sell/run", json={"kind": "waystones"})
        assert queued.status_code == 202 and queued.json()["status"] == "queued"
        copy_body = {"target": "waystones-15", "index": 0, "date": date}
        result = client.post("/api/sell/copy", json=copy_body).json()
        receipt = result["sentProgress"]["sent"]["0"]
        assert result["copied"] and result["sentProgress"]["latest"] == receipt
        assert receipt["tier"] == "First" and receipt["regex"] == search and receipt["date"] == date
        assert datetime.fromisoformat(receipt["sentAt"]).tzinfo is not None
        assert copied == [search]
        assert client.post("/api/sell/copy", json={**copy_body, "index": 1}).is_success
        assert client.post("/api/sell/copy", json={**copy_body, "target": "waystones-16"}).is_success

        def sent(target):
            rows = client.get("/api/sell?kind=waystones").json()["targets"]
            return next(row["sentProgress"] for row in rows if row["id"] == target)

        assert set(sent("waystones-15")["sent"]) == {"0", "1"}
        assert set(sent("waystones-16")["sent"]) == {"0"}
        assert client.post("/api/sell/reset", json={**copy_body, "date": "stale"}).status_code == 409
        assert client.post("/api/sell/reset", json=copy_body).is_success
        assert sent("waystones-15") is None and sent("waystones-16") is not None
        assert client.post("/api/sell/target", json={"target": "waystones-15", "enabled": False}).is_success
        assert client.post("/api/sell/copy", json=copy_body).is_success
        updated = client.get("/api/sell?kind=waystones&plan=true").json()
        assert updated["plan"]["planned"] == 300
        target = next(t for t in updated["targets"] if t["id"] == "waystones-15")
        assert target["study"]["date"] == date and not target["enabled"]

        TradeClient(opener=lambda *args, **kwargs: Response({"result": [{"id": "Current"}]})).leagues()
        current = client.get("/api/sell?kind=waystones").json()
        assert current["league"] == "Current" and current["progress"] is None
        assert all(row["study"] is None and row["sentProgress"] is None for row in current["targets"])
        target = next(row for row in current["targets"] if row["id"] == "waystones-15")
        jackpot, = target["jackpots"]
        result = client.post("/api/sell/copy", json={"target": target["id"], "jackpot": jackpot["id"]})
        assert result.status_code == 200 and result.json()["sentProgress"]["latest"]["jackpot"] == jackpot["id"]
        assert copied[-1] == jackpot["regex"]
