"""Arbitrage scans (spot, temporal, momentum, seasonal), the companion's background scan and its panel.
No test reaches poe.ninja."""

import json
import math
import threading
import time
from datetime import date, datetime, timedelta, timezone

import pytest

from poe2agent import arbitrage, cli, economy, economy_history, economy_snapshots as snaps, mcp_server, paths
from poe2agent.companion import trade

T = 1_800_000_000 - 1_800_000_000 % 3600 + 7 * 60  # seven minutes past an hour
LEAGUE = "Fixture League"
RATES = {"exalted": 400.0, "chaos": 10.0}


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A fresh poe2-agent home per test, inside pytest's scratch directory, and no network."""
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path / "home"))
    assert paths.home() == tmp_path / "home"
    monkeypatch.setattr(economy.urllib.request, "urlopen", lambda *args, **kwargs: pytest.fail("unmocked request to poe.ninja"))
    monkeypatch.setattr(arbitrage, "_latest", None)
    return tmp_path / "home"


# Spot ---------------------------------------------------------------------------------


def pair(currency, rate, volume, history=None):
    return {"id": currency, "rate": rate, "volumePrimaryValue": volume, "history": history or []}


# id: (category, name, overview volume, pairs)
MARKET = {
    "exalted": ("Currency", "Exalted Orb", 900.0, [
        pair("divine", 0.0025, 500, [{"timestamp": "2026-12-07T00:00:00Z", "rate": 0.0033},
                                     {"timestamp": "2026-12-08T00:00:00Z", "rate": 0.0025}]),
        pair("chaos", 0.025, 500),
    ]),
    "omen-light": ("Ritual", "Omen of Light", 300.0, [pair("divine", 1.0, 50), pair("exalted", 480.0, 40)]),
    "inflated-rune": ("Runes", "Inflated Rune", 200.0, [pair("divine", 1.0, 50), pair("exalted", 300.0, 50)]),
    "thin-orb": ("Currency", "Thin Orb", 150.0, [pair("divine", 2.0, 100), pair("exalted", 1000.0, 0.2)]),
    "close-orb": ("Currency", "Close Orb", 120.0, [pair("divine", 1.0, 100), pair("exalted", 440.0, 100)]),
    "broken-orb": ("Currency", "Broken Orb", 110.0, [pair("divine", 1.0, 100), pair("chaos", 0, 100)]),
    "quiet-orb": ("Currency", "Quiet Orb", 0.1, [pair("divine", 1.0, 0.1), pair("exalted", 900.0, 0.1)]),
}


class FakeNinja:
    def __init__(self, market=None, rates=None):
        self.market = market or MARKET
        self.rates = rates or RATES
        self.overviews = []
        self.details = []

    def overview(self, league, kind):
        self.overviews.append(kind)
        members = {key: value for key, value in self.market.items() if value[0] == kind}
        return {
            "core": {"rates": self.rates},
            "items": [{"id": key, "name": name, "category": kind, "detailsId": key + "-d"} for key, (_, name, _, _) in members.items()],
            "lines": [{"id": key, "primaryValue": 1.0, "volumePrimaryValue": volume} for key, (_, _, volume, _) in members.items()],
        }

    def detail(self, league, kind, details_id):
        self.details.append(details_id)
        return {"core": {"rates": self.rates}, "pairs": self.market[details_id[:-2]][3]}


def _spot(ninja, **options):
    sleeps = []
    result = arbitrage.spot(LEAGUE, fetch_overview=ninja.overview, fetch_details=ninja.detail, sleep=sleeps.append,
                            now=T, **options)
    return result, sleeps


def test_spot_reports_real_routes_and_drops_thin_and_small_ones(home):
    ninja = FakeNinja()
    result, sleeps = _spot(ninja, previous={})
    routes = {route["route"]: route for route in result["routes"]}
    omen = routes["Divine -> Omen of Light -> Exalted"]
    # One Divine buys one omen, sold for 480 Exalted; converting directly gives 400: 480 / 400 - 1.
    assert omen["spreadPct"] == pytest.approx(20.0)
    assert (omen["buyRate"], omen["sellRate"], omen["marketRate"]) == (1.0, 480.0, 400.0)
    assert omen["marketRateUnit"] == "Exalted per Divine" and omen["minLegVolumeDivine"] == 40.0
    assert omen["buyVolumeDivine"] == 50.0 and omen["sellVolumeDivine"] == 40.0
    assert "order-book" in omen["note"] and omen["category"] == "Ritual"
    names = {route["item"] for route in result["routes"]}
    assert "Thin Orb" not in names, "a leg of 0.2 Divine (80 Exalted) a day is under the 150-Exalted bar"
    assert result["minVolumeExalted"] == 150 and result["minVolumeDivine"] == 0.375 and result["exaltedPerDivine"] == 400
    assert "Close Orb" not in names, "10% is under the minimum spread"
    assert "Quiet Orb" not in names and "Quiet Orb" not in str(ninja.details), "too little volume to fetch"
    assert result["skippedRates"] == 1, "Broken Orb's chaos rate of 0"
    assert all(route["spreadPct"] >= 15 for route in result["routes"])
    # Every category asked once, every liquid item's details once, paced between requests.
    assert len(ninja.overviews) == len(economy.ARCHIVE_TYPES) and len(ninja.details) == 6
    assert result["requests"] == len(ninja.overviews) + len(ninja.details) and len(sleeps) == result["requests"] - 1
    assert any("order book" in note for note in result["notes"])


def test_spot_flags_inflation_without_demoting_it(home):
    result, _ = _spot(FakeNinja(), previous={})
    assert result["drift"]["exalted"] == {"pct": pytest.approx(-24.24, abs=0.01), "source": "poe.ninja daily history"}
    first, last = result["routes"][0], result["routes"][-1]
    # 400 / 300 - 1 = 33%: it starts in the inflating Exalted Orb, is flagged, and still leads by spread.
    assert first["route"] == "Exalted -> Inflated Rune -> Divine" and first["spreadPct"] == pytest.approx(33.33, abs=0.01)
    assert first["withInflation"] is True and first["drift"] < -10
    assert last["route"] == "Divine -> Omen of Light -> Exalted" and last["withInflation"] is False and last["drift"] == 0.0
    assert all(loop["withInflation"] for loop in result["loops"]), "every loop starts in the falling Exalted Orb"
    assert any("act fast" in note for note in result["notes"])


UNITS = {"divine": 1.0, "exalted": 47.0, "chaos": 10.0}  # the first day of Forbidden Rites


def test_loops_through_both_bridges_in_both_directions():
    omen = [pair("divine", 1.45, 30), pair("exalted", 35.0, 30), pair("chaos", 5.0, 30)]
    loops = {(loop["bridge"], loop["direction"]): loop for loop in arbitrage.item_loops("Omen of Light", "Ritual", "omen", omen, UNITS, 0.05, 3.0)}
    assert set(loops) == {("divine", "item first"), ("chaos", "currency first")}, "the other two lose"
    divine = loops[("divine", "item first")]
    # 35 Exalted buy an omen, sold for 1.45 Divine, which is 1.45 * 47 = 68.15 Exalted.
    assert divine["loop"] == "Exalted -> Omen of Light -> Divine -> Exalted"
    assert (divine["costExalted"], divine["backExalted"]) == (35.0, 68.15)
    assert divine["profitExalted"] == pytest.approx(33.15) and divine["gainPct"] == pytest.approx(94.71, abs=0.01)
    # 30 Divine a day at 1.45 Divine an omen is 20.7 omens; a quarter of them is the capacity.
    assert divine["itemsPerDay"] == pytest.approx(20.7, abs=0.05) and divine["capacityPerDay"] == pytest.approx(5.17, abs=0.01)
    assert divine["exaltedPerDay"] == pytest.approx(33.15 * 30 / 1.45 * 0.25, rel=1e-3)
    chaos = loops[("chaos", "currency first")]
    # 5 Chaos an omen is 5 * 47 / 10 = 23.5 Exalted; the omen sells for 35.
    assert chaos["loop"] == "Exalted -> Chaos -> Omen of Light -> Exalted"
    assert (chaos["costExalted"], chaos["backExalted"], chaos["profitExalted"]) == (23.5, 35.0, 11.5)
    assert chaos["gainPct"] == pytest.approx(48.94, abs=0.01)
    cheap = [pair("divine", 0.001, 1000), pair("exalted", 0.02, 1000)]
    assert arbitrage.item_loops("Cheap Shard", "Currency", "shard", cheap, UNITS, 0.05, 3.0)[0]["capacityPerDay"] == 50, "capped"
    assert arbitrage.item_loops("Omen of Light", "Ritual", "omen", omen, UNITS, 0.05, 31.0) == [], "legs too thin"
    assert len(arbitrage.item_loops("Omen of Light", "Ritual", "omen", omen, UNITS, 0.5, 3.0)) == 1, "48.9% is under 50%"


def test_leg_minimum_is_in_exalted_at_the_scans_own_rate(home):
    def market(exalted_per_divine):
        return {"edge": ("Runes", "Edge Rune", 5.0, [pair("divine", 1.0, 3), pair("exalted", 1.5 * exalted_per_divine, 3)])}

    rich, _ = _spot(FakeNinja(market(400.0)), previous={})
    assert [route["route"] for route in rich["routes"]] == ["Divine -> Edge Rune -> Exalted"], "3 Divine is 1200 Exalted"
    assert [loop["loop"] for loop in rich["loops"]] == ["Exalted -> Divine -> Edge Rune -> Exalted"]
    scarce = {"exalted": 47.0, "chaos": 10.0}
    day_zero, _ = _spot(FakeNinja(market(47.0), scarce), previous={})
    assert day_zero["routes"] == [] and day_zero["loops"] == [], "3 Divine is 141 Exalted, under 150"
    assert day_zero["minVolumeDivine"] == pytest.approx(150 / 47, abs=0.001)
    lowered, _ = _spot(FakeNinja(market(47.0), scarce), previous={}, min_volume_exalted=100)
    assert len(lowered["routes"]) == 1
    fixed, _ = _spot(FakeNinja(market(47.0), scarce), previous={}, min_volume=1.0)
    assert len(fixed["routes"]) == 1 and fixed["minVolumeExalted"] is None and fixed["minVolumeDivine"] == 1.0


def test_outliers_go_to_suspect_and_lists_sort_by_profit(home):
    market = {
        "wild": ("Currency", "Wild Orb", 500.0, [pair("divine", 1.0, 100), pair("exalted", 2000.0, 100)]),
        "small": ("Currency", "Small Orb", 400.0, [pair("divine", 0.1, 100), pair("exalted", 46.4, 100)]),
        "big": ("Currency", "Big Orb", 300.0, [pair("divine", 2.0, 100), pair("exalted", 880.0, 100)]),
    }
    result, _ = _spot(FakeNinja(market), previous={})
    assert {(entry["kind"], entry["item"]) for entry in result["suspect"]} == {("route", "Wild Orb"), ("loop", "Wild Orb")}
    assert "Wild Orb" not in {route["item"] for route in result["routes"] + result["loops"]}
    # Small Orb gains 16% (6.4 Exalted an orb, capped at 50 a day), Big Orb 10% (80 Exalted an orb,
    # 12.5 a day): Big earns more a day.
    assert [loop["item"] for loop in result["loops"]] == ["Big Orb", "Small Orb"]
    assert result["loops"][0]["exaltedPerDay"] > result["loops"][1]["exaltedPerDay"]
    assert [route["item"] for route in result["routes"]] == ["Small Orb"], "routes need 15%; Big Orb's 10% is a loop only"
    assert any("300%" in note for note in result["notes"])


def test_spot_respects_max_items_and_thresholds(home):
    ninja = FakeNinja()
    result, sleeps = _spot(ninja, max_items=2, previous={})
    assert ninja.details == ["exalted-d", "omen-light-d"], "the two most traded items only"
    assert result["scanned"]["items"] == 2 and result["requests"] == len(economy.ARCHIVE_TYPES) + 2
    assert [route["item"] for route in result["routes"]] == ["Omen of Light"]
    higher, _ = _spot(FakeNinja(), min_spread=0.25, previous={})
    assert [route["item"] for route in higher["routes"]] == ["Inflated Rune"]
    thin_ok, _ = _spot(FakeNinja(), min_volume=0.1, previous={})
    assert "Thin Orb" in {route["item"] for route in thin_ok["routes"]}, "with the bar lowered the fake spread shows"


def test_spot_marks_routes_seen_in_the_previous_scan(home):
    previous = {"league": LEAGUE, "routes": [{"item": "Omen of Light", "from": "divine", "to": "exalted", "spreadPct": 21.0}]}
    result, _ = _spot(FakeNinja(), previous=previous)
    seen = {route["item"]: route["seenBefore"] for route in result["routes"]}
    assert seen == {"Omen of Light": True, "Inflated Rune": False}
    # Without previous, the stored scan file is read; another league's scan does not count.
    arbitrage.scan_path().parent.mkdir(parents=True)
    arbitrage.scan_path().write_text(json.dumps({"spot": previous}))
    from_file, _ = _spot(FakeNinja())
    assert {route["item"]: route["seenBefore"] for route in from_file["routes"]} == seen
    arbitrage.scan_path().write_text(json.dumps({"spot": {**previous, "league": "Other"}}))
    other, _ = _spot(FakeNinja())
    assert not any(route["seenBefore"] for route in other["routes"])


def test_spot_without_liquid_items_says_why(home):
    ninja = FakeNinja()
    result, _ = _spot(ninja, min_volume=10_000, previous={})
    assert result["routes"] == [] and "10000 Divine Orbs a day" in result["reason"] and ninja.details == []


def test_spot_falls_back_to_standard_between_leagues(home, monkeypatch):
    def no_league(*args, **kwargs):
        raise RuntimeError("poe.ninja lists no league with prices.")

    monkeypatch.setattr(economy, "default_league", no_league)
    ninja = FakeNinja()
    result = arbitrage.spot(fetch_overview=ninja.overview, fetch_details=ninja.detail, sleep=lambda s: None, previous={})
    assert result["league"] == snaps.STANDARD


# Temporal -----------------------------------------------------------------------------


def _overview(values):
    """A Currency overview from Exalted values at RATES, each item trading 50 Divine a day."""
    ids = {name: name.lower().replace(" ", "-") for name in values}
    return {
        "core": {"rates": RATES},
        "items": [{"id": ids[name], "name": name, "category": "Currency"} for name in values],
        "lines": [{"id": ids[name], "primaryValue": value / RATES["exalted"], "volumePrimaryValue": 50.0}
                   for name, value in values.items()],
    }


def _fill_store(hours=72):
    """Hourly snapshots up to T: Wave Orb swings 20% either way on a 6-hour cycle, Flat Orb stays,
    Rising Orb climbs a quarter over the whole span, and the Chaos Orb is worth 30 Exalted."""
    for step in range(hours):
        values = {
            "Exalted Orb": 1.0,
            "Chaos Orb": 30.0,
            "Wave Orb": 400.0 * (1 + 0.2 * math.sin(2 * math.pi * step / 6)),
            "Flat Orb": 200.0,
            "Rising Orb": 400.0 * (1 + 0.25 * step / (hours - 1)),
        }
        current = {"Currency": _overview(values)}
        snaps.snapshot_once(LEAGUE, T - (hours - 1 - step) * 3600, categories=["Currency"],
                            fetch=lambda league, kind, etag: (current[kind], {}), sleep=lambda s: None)


def test_temporal_reports_the_swinging_item_not_the_flat_one(home, monkeypatch):
    start = (datetime.fromtimestamp(T, timezone.utc).date() - timedelta(days=3)).isoformat()
    monkeypatch.setitem(economy_history.KNOWN_STARTS, LEAGUE, start)
    _fill_store()
    result = arbitrage.temporal(LEAGUE, now=T)
    assert result["league"] == LEAGUE and "reason" not in result and result["leagueDay"] == 3
    items = {line["item"]: line for line in result["items"]}
    assert set(items) == {"Wave Orb"}, "Flat Orb does not move, Rising Orb moves 1% in 3 hours"
    wave = items["Wave Orb"]
    # From the crest (1.2) to the trough (0.8) is a third; the 90th percentile of 3-hour moves is near it.
    assert 25 < wave["move3hPct"] < 45
    assert wave["cycle"]["swingPct"] > 15 and wave["readings"] == 72
    assert "buy" not in wave["signal"], "below the median is information, not a buy suggestion"
    assert result["scanned"] == 6, "five Currency items and the Divine Orb (in Exalted Orbs)"
    chaos = result["chaosExalted"]
    assert chaos["unit"] == "Exalted per Chaos" and chaos["current"] == pytest.approx(30.0)
    assert chaos["move3hPct"] == pytest.approx(0.0) and chaos["reportable"] is False
    momentum = result["momentum"]
    assert momentum["source"] == "hourly store" and [line["item"] for line in momentum["items"]] == ["Rising Orb"]
    rising = momentum["items"][0]
    assert rising["risePct"] == pytest.approx((1.25 / (1 + 0.25 * 23 / 71) - 1) * 100, abs=0.1)
    assert rising["weekOne"] is True and rising["leagueDay"] == 3 and rising["volumeDivine"] == 50.0
    assert "first week" in momentum["note"]
    assert result["seasonal"]["reason"] and result["seasonal"]["items"] == [], "no archived league to compare with"


def test_temporal_with_too_little_data_says_why(home):
    assert "no readings" in arbitrage.temporal(LEAGUE, now=T)["reason"]
    _fill_store(hours=10)
    result = arbitrage.temporal(LEAGUE, now=T)
    assert result["items"] == [] and result["scanned"] == 0
    assert "48 hourly readings" in result["reason"] and "has is 10" in result["reason"]
    assert "reason" in result["chaosExalted"]


def test_momentum_falls_back_to_the_daily_archive(home):
    today = datetime.fromtimestamp(T, timezone.utc).date()
    days = [(today - timedelta(days=n)).isoformat() for n in (3, 2, 1, 0)]

    def history(values, volume=50):
        return [{"timestamp": f"{day}T00:00:00Z", "rate": value, "volumePrimaryValue": volume} for day, value in zip(days, values)]

    raw = {"league": LEAGUE, "source": "test", "fetched": days[-1], "items": {
        "Rising Rune": {"category": "Runes", "history": history([1.0, 1.0, 1.1, 1.3])},
        "Thin Rune": {"category": "Runes", "history": history([1.0, 1.0, 1.1, 1.5], volume=2)},
        "Steady Rune": {"category": "Runes", "history": history([1.0, 1.0, 1.0, 1.05])},
        "Exalted Orb": {"category": "Currency", "history": history([1 / 300] * 4, volume=999)},
    }}
    economy_history.import_history(raw, start=days[0])
    result = arbitrage.momentum(LEAGUE, T, items={})
    assert result["source"] == "daily archive"
    assert [(line["item"], line["risePct"]) for line in result["items"]] == [("Rising Rune", pytest.approx(30.0))]


# Seasonal -----------------------------------------------------------------------------


def _archive(league, start, shapes, days=40):
    items = {
        name: {"category": "Runes", "history": [{"timestamp": f"{start + timedelta(days=n)}T00:00:00Z", "rate": shape(n),
                                                 "volumePrimaryValue": volume} for n in range(days)]}
        for name, (shape, volume) in shapes.items()
    }
    items["Exalted Orb"] = {"category": "Currency", "history": [
        {"timestamp": f"{start + timedelta(days=n)}T00:00:00Z", "rate": 1 / 300, "volumePrimaryValue": 999} for n in range(days)]}
    economy_history.import_history({"league": league, "source": "test", "fetched": str(start + timedelta(days=days - 1)),
                                    "items": items}, start=start.isoformat())


def test_seasonal_needs_the_gain_in_every_archived_league(home):
    def climb(n, by=0.2):
        return 1.0 + by * min(max(n - 5, 0), 3)  # flat to day 5, up a fifth a day to day 8, flat after

    flat = (lambda n: 1.0, 50)
    _archive("League A", date(2026, 1, 1), {"Season Rune": (climb, 50), "Once Rune": (climb, 50),
                                             "Thin Rune": (climb, 3), "Flat Rune": flat})
    _archive("League B", date(2026, 4, 1), {"Season Rune": (lambda n: climb(n, 0.3), 50), "Once Rune": flat,
                                             "Thin Rune": (climb, 3), "Flat Rune": flat})
    result = arbitrage.seasonal(5)
    assert result["leagues"] == ["League A", "League B"] and "reason" not in result
    assert [line["item"] for line in result["items"]] == ["Season Rune"], "Once Rune rose in one league only"
    season = result["items"][0]
    # Three-day medians: day 5 is 1.0, day 8 is 1.6 (League A) and 1.9 (League B).
    assert season["gainPct"] == {"League A": pytest.approx(60.0), "League B": pytest.approx(90.0)}
    assert season["minGainPct"] == pytest.approx(60.0) and season["leagues"] == 2
    assert arbitrage.seasonal(20)["items"] == [], "nothing moves after day 8"
    assert "unknown" in arbitrage.seasonal(None)["reason"]


# Background scan and the panel ---------------------------------------------------------


def _spot_result(league=LEAGUE, **options):
    return {"kind": "spot", "league": league, "minSpreadPct": 15.0, "routes": [
        {"item": "Omen of Light", "from": "divine", "to": "exalted", "route": "Divine -> Omen of Light -> Exalted",
         "spreadPct": 22.0, "buyVolumeDivine": 50.0, "sellVolumeDivine": 40.0, "minLegVolumeDivine": 40.0,
         "drift": 0.0, "withInflation": False, "seenBefore": True}]}


def test_background_scan_runs_once_per_snapshot_and_never_twice_at_once(home):
    release, started, calls = threading.Event(), threading.Event(), []

    def scan(league):
        calls.append(league)
        started.set()
        release.wait(5)

    done = []
    scanner = arbitrage.BackgroundScan(scan=scan, on_done=lambda: done.append(True), enabled=lambda: True)
    first = {"ok": True, "league": LEAGUE, "fetchedAt": "2027-01-15T08:07:00Z"}
    second = {**first, "fetchedAt": "2027-01-15T09:07:00Z"}
    assert scanner.trigger(first) is True
    assert started.wait(5)
    assert scanner.trigger(second) is False, "a scan is still running"
    release.set()
    scanner.thread.join(5)
    assert scanner.trigger(first) is False, "that snapshot was scanned already"
    assert scanner.trigger({"ok": False, "error": "429"}) is False
    assert scanner.trigger(second) is True
    scanner.thread.join(5)
    assert calls == [LEAGUE, LEAGUE] and done == [True, True]
    off = arbitrage.BackgroundScan(scan=scan, enabled=lambda: False)
    assert off.trigger(second) is False and off.thread is None


def test_snapshot_thread_triggers_the_scan_after_a_success(home):
    class OneSnapshot:
        def __init__(self):
            self.results = [{"ok": True, "league": LEAGUE, "fetchedAt": "2027-01-15T08:07:00Z"}]

        def tick(self):
            return self.results.pop() if self.results else None

    scanned = threading.Event()
    scanner = arbitrage.BackgroundScan(scan=lambda league: scanned.set(), enabled=lambda: True)
    stop = threading.Event()
    thread = snaps.start_thread(stop, OneSnapshot(), poll=0.01, on_snapshot=scanner.trigger)
    try:
        assert scanned.wait(5)
    finally:
        stop.set()
        thread.join(5)


def test_run_scan_stores_the_result_and_a_failure_keeps_it(home):
    scan = arbitrage.run_scan(LEAGUE, now=T, spot_scan=_spot_result)
    stored = json.loads(arbitrage.scan_path().read_text())
    assert stored["league"] == LEAGUE and stored["scannedAt"] == economy.utc_stamp(T)
    assert stored["spot"]["routes"][0]["item"] == "Omen of Light" and stored["temporal"]["kind"] == "temporal"
    assert arbitrage.latest_scan() == scan

    def broken(league, now=None):
        raise economy.FetchError("poe.ninja is down")

    scanner = arbitrage.BackgroundScan(scan=lambda league: arbitrage.run_scan(league, spot_scan=broken), enabled=lambda: True)
    assert scanner.trigger({"ok": True, "league": LEAGUE, "fetchedAt": "x"})
    scanner.thread.join(5)
    assert arbitrage.latest_scan() == scan and json.loads(arbitrage.scan_path().read_text()) == stored
    arbitrage._latest = None  # a restart: the stored file is read
    assert arbitrage.latest_scan()["scannedAt"] == scan["scannedAt"]


def test_trade_panel_includes_arbitrage_with_a_reason_when_empty(home, monkeypatch):
    panel = trade.panel(now=T)
    assert panel["arbitrage"]["routes"] == [] and "No arbitrage scan yet" in panel["arbitrage"]["reason"]
    monkeypatch.setattr(arbitrage, "scan_enabled", lambda: False)
    assert "economy.arbitrage_scan" in trade.arbitrage_panel(now=T)["reason"]
    monkeypatch.setattr(arbitrage, "scan_enabled", lambda: True)

    arbitrage.run_scan(LEAGUE, now=T, spot_scan=lambda league, now=None: {**_spot_result(), "routes": [], "reason": "No item trades."})
    empty = trade.arbitrage_panel(now=T)
    assert empty["routes"] == [] and "No item trades." in empty["reason"] and empty["scannedAt"] == economy.utc_stamp(T)

    arbitrage.run_scan(LEAGUE, now=T, spot_scan=_spot_result)
    shown = trade.arbitrage_panel(now=T + 2 * 3600)
    route = shown["routes"][0]
    assert route["label"] == "Divine -> Omen of Light -> Exalted +22%" and route["seenBefore"] is True
    assert (route["buyVolumeDivine"], route["sellVolumeDivine"]) == (50.0, 40.0)
    assert shown["ageHours"] == 2.0 and shown["league"] == LEAGUE and "reason" not in shown
    assert shown["caveat"] == "poe.ninja averages, check the exchange"
    assert [key for key in shown if key in ("momentum", "seasonal", "routes", "temporal")] == ["momentum", "seasonal", "routes", "temporal"]


def test_trade_panel_shows_momentum_only_in_week_one(home, monkeypatch):
    def scan_with(week_one):
        return {"scannedAt": economy.utc_stamp(T), "league": LEAGUE, "spot": {"routes": []}, "temporal": {
            "items": [], "momentum": {"items": [{"item": "Rising Orb", "risePct": 20.0, "volumeDivine": 50.0,
                                                 "leagueDay": 3 if week_one else 12, "weekOne": week_one}]},
            "seasonal": {"items": [{"item": "Season Rune", "minGainPct": 60.0, "gainPct": {"A": 60.0}, "leagues": 1}]}}}

    monkeypatch.setattr(arbitrage, "_latest", scan_with(True))
    assert [line["item"] for line in trade.arbitrage_panel(now=T)["momentum"]] == ["Rising Orb"]
    monkeypatch.setattr(arbitrage, "_latest", scan_with(False))
    later = trade.arbitrage_panel(now=T)
    assert later["momentum"] == [] and later["seasonal"][0]["item"] == "Season Rune"


def test_trade_panel_puts_loops_first_in_week_one(home, monkeypatch):
    loop = {"item": "Omen of Light", "bridge": "divine", "direction": "item first",
            "loop": "Exalted -> Omen of Light -> Divine -> Exalted", "costExalted": 35.0, "profitExalted": 33.15,
            "gainPct": 94.7, "capacityPerDay": 9.2, "exaltedPerDay": 305.0, "withInflation": True}
    covered = {"item": "Omen of Light", "from": "exalted", "to": "divine", "route": "Exalted -> Omen of Light -> Divine",
               "spreadPct": 94.7}
    other = {"item": "Edge Rune", "from": "divine", "to": "exalted", "route": "Divine -> Edge Rune -> Exalted", "spreadPct": 50.0}

    def scan_on(day):
        return {"scannedAt": economy.utc_stamp(T), "league": LEAGUE,
                "spot": {"routes": [covered, other], "loops": [loop], "suspect": [{"kind": "route"}, {"kind": "loop"}]},
                "temporal": {"items": [], "leagueDay": day}}

    monkeypatch.setattr(arbitrage, "_latest", scan_on(0))
    panel = trade.arbitrage_panel(now=T)
    assert panel["loopsFirst"] is True and panel["suspectCount"] == 2
    shown = panel["loops"][0]
    assert shown["label"] == "+33 ex per Omen of Light" and shown["capacityWords"] == "~9/day" and shown["withInflation"]
    assert [route["item"] for route in panel["routes"]] == ["Edge Rune"], "the omen route is the loop's first half"
    monkeypatch.setattr(arbitrage, "_latest", scan_on(12))
    assert trade.arbitrage_panel(now=T)["loopsFirst"] is False


# Entry points -------------------------------------------------------------------------


def test_cli_and_mcp_entry_points(home, capsys):
    _fill_store()
    assert cli.main(["economy", "arbitrage", "temporal", "--league", LEAGUE, "--min-spread", "0.2"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["kind"] == "temporal" and printed["minSpreadPct"] == 20.0
    assert mcp_server.economy_arbitrage(kind="temporal", league=LEAGUE)["league"] == LEAGUE
    assert "economy_arbitrage" in mcp_server.INSTRUCTIONS
    with pytest.raises(ValueError):
        arbitrage.arbitrage("weekly")
