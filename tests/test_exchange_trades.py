"""Exchange trades: Exalted and Chaos three-way trades, small Chaos ratios and breaking down
Greater and Perfect orbs. No test reaches poe.ninja."""

import pytest

from poe2agent import arbitrage, economy, exchange_trades as ex, paths

UNITS = {"divine": 1.0, "exalted": 400.0, "chaos": 10.0}  # 40 Exalted per Chaos


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A fresh poe2-agent home per test, inside pytest's scratch directory, and no network."""
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path / "home"))
    assert paths.home() == tmp_path / "home"
    monkeypatch.setattr(economy.urllib.request, "urlopen", lambda *args, **kwargs: pytest.fail("unmocked request to poe.ninja"))
    monkeypatch.setattr(arbitrage, "_latest", None)
    return tmp_path / "home"


def row(name, exalted, chaos, volume=50.0, category="Currency"):
    return {"item": name, "category": category, "rates": {"exalted": exalted, "chaos": chaos, "divine": exalted / 400},
            "volumes": {"exalted": volume, "chaos": volume, "divine": volume}}


@pytest.mark.parametrize(("price", "words", "off"), [
    (1 / 3, "3 : 1", 0.0),  # three items for one Chaos
    (0.32, "3 : 1", 4.0),
    (2.5, "2 : 5", 0.0),
    (7, "1 : 7", 0.0),
    (3.55, "2 : 7", 1.43),
    (14.37, "1 : 14", 2.64),  # dearer than ten Chaos: the nearest whole number
])
def test_simple_ratio_finds_the_nearest_small_ratio(price, words, off):
    ratio = ex.simple_ratio(price)
    assert ratio["words"] == words and ratio["offPct"] == pytest.approx(off, abs=0.01)
    assert ex.simple_ratio(0) is None and ex.simple_ratio(None) is None


def test_three_way_trades_both_directions_after_the_fee():
    rows = ex.exalted_chaos([
        row("Cheap Orb", 50.0, 1.5),  # 1.5 Chaos = 60 Exalted against 50: +20%, buy with Exalted
        row("Dear Orb", 44.0, 1.0),  # 1 Chaos = 40 Exalted against 44: buy with Chaos, +10%
        row("Even Orb", 40.2, 1.0),  # 0.5%: under the fee allowance, but 1 : 1 exactly
        row("Thin Orb", 50.0, 3.0, volume=0.1),
        row("Chaos Orb", 40.0, 1.0),  # the currencies themselves are not trades
        row("Stale Orb", 100.0, 10.0),  # 400 Exalted against 100: a stale listing, not a rounding gap
        row("Big Orb", 600.0, 15.0),  # 15 Chaos: whole, but too dear for rounding to matter
    ], UNITS, min_volume=1.0)
    by_name = {item["item"]: item for item in rows}
    assert set(by_name) == {"Cheap Orb", "Dear Orb", "Even Orb", "Big Orb"}, "thin, suspect and the Chaos Orb itself are left out"
    assert by_name["Big Orb"]["chaosRatio"]["words"] == "1 : 15" and not by_name["Big Orb"]["nearRound"]
    cheap, dear, even = by_name["Cheap Orb"], by_name["Dear Orb"], by_name["Even Orb"]
    assert cheap["route"] == "Exalted -> Cheap Orb -> Chaos -> Exalted" and cheap["gainPct"] == pytest.approx(20.0)
    assert cheap["edgePct"] == pytest.approx(18.0) and cheap["chaosInExalted"] == 60.0 and cheap["pays"]
    assert cheap["chaosRatio"]["words"] == "2 : 3" and cheap["nearRound"]
    assert dear["route"] == "Exalted -> Chaos -> Dear Orb -> Exalted" and dear["gainPct"] == pytest.approx(10.0)
    assert even["pays"] is False and even["nearRound"] and even["score"] == 0
    assert [item["item"] for item in rows][:2] == ["Cheap Orb", "Dear Orb"], "ranked by edge times volume"


def test_breaking_down_greater_and_perfect_orbs():
    values = {
        "Chaos Orb": {"divine": 0.1, "volume": 900.0},
        "Greater Chaos Orb": {"divine": 0.25, "volume": 30.0},  # 3 x 0.1 = 0.3: +20%
        "Perfect Chaos Orb": {"divine": 1.0, "volume": 5.0},  # 3 x 0.25 = 0.75: -25%
        "Lesser Jeweller's Orb": {"divine": 0.01, "volume": 40.0},
        "Greater Jeweller's Orb": {"divine": 0.05, "volume": 20.0},
        "Greater Mystery Orb": {"divine": 1.0, "volume": 1.0},  # no lower tier priced
    }
    rows = {item["item"]: item for item in ex.disenchant(values, UNITS)}
    assert set(rows) == {"Greater Chaos Orb", "Perfect Chaos Orb", "Greater Jeweller's Orb"}
    greater = rows["Greater Chaos Orb"]
    assert greater["lower"] == "Chaos Orb" and greater["gainPct"] == pytest.approx(20.0) and greater["pays"]
    assert greater["priceExalted"] == 100.0 and greater["lowerExalted"] == 40.0
    assert rows["Perfect Chaos Orb"]["lower"] == "Greater Chaos Orb" and not rows["Perfect Chaos Orb"]["pays"]
    assert rows["Greater Jeweller's Orb"]["lower"] == "Lesser Jeweller's Orb"
    assert list(rows)[0] == "Greater Chaos Orb", "best gain first"


def test_build_without_a_scan_says_why():
    result = ex.build(None)
    assert result["threeWay"] == [] and "exchange" in result["reason"]
    assert ex.build({"scannedAt": "x", "league": "L", "spot": {"routes": []}})["reason"], "an old scan without exchange data"


def test_spot_scan_keeps_what_the_exchange_page_needs(home):
    market = {
        "cheap": ("Cheap Orb", 0.125, 200.0, [{"id": "exalted", "rate": 50.0, "volumePrimaryValue": 60.0},
                                             {"id": "chaos", "rate": 1.5, "volumePrimaryValue": 60.0}]),
        "even": ("Even Orb", 0.1, 150.0, [{"id": "exalted", "rate": 40.2, "volumePrimaryValue": 80.0},
                                          {"id": "chaos", "rate": 1.0, "volumePrimaryValue": 80.0}]),
        "chaos": ("Chaos Orb", 0.1, 900.0, [{"id": "exalted", "rate": 40.0, "volumePrimaryValue": 500.0}]),
        "greater-chaos": ("Greater Chaos Orb", 0.25, 30.0, []),
    }

    def overview(league, kind):
        members = market if kind == "Currency" else {}
        return {"core": {"rates": {"exalted": 400.0, "chaos": 10.0}},
                "items": [{"id": key, "name": name, "category": kind, "detailsId": key + "-d"} for key, (name, *_) in members.items()],
                "lines": [{"id": key, "primaryValue": value, "volumePrimaryValue": volume}
                          for key, (_, value, volume, _) in members.items()]}

    def details(league, kind, details_id):
        return {"core": {"rates": {"exalted": 400.0, "chaos": 10.0}}, "pairs": market[details_id[:-2]][3]}

    spot = arbitrage.spot("Fixture League", fetch_overview=overview, fetch_details=details, sleep=lambda _: None,
                          now=1_800_000_000, previous={})
    assert spot["units"] == UNITS
    assert spot["currencyValues"]["Greater Chaos Orb"] == {"divine": 0.25, "volume": 30.0}
    assert {entry["item"] for entry in spot["exchange"]} >= {"Cheap Orb", "Even Orb"}
    page = ex.build({"scannedAt": "2027-01-15T08:00:00Z", "league": "Fixture League", "spot": spot})
    assert [item["item"] for item in page["threeWay"]] == ["Cheap Orb"]
    assert [item["item"] for item in page["watch"]] == ["Even Orb"]
    assert [item["item"] for item in page["disenchant"]] == ["Greater Chaos Orb"]
    assert page["exaltedPerChaos"] == 40.0 and page["league"] == "Fixture League" and "reason" not in page


def test_exchange_kind_and_spot_output(home, monkeypatch):
    spot_result = {"league": "L", "units": UNITS, "minVolumeDivine": 0.0, "routes": [],
                   "exchange": [row("Cheap Orb", 50.0, 1.5)], "currencyValues": {}}
    monkeypatch.setattr(arbitrage, "spot", lambda *args, **kwargs: dict(spot_result))
    exchange = arbitrage.arbitrage("exchange")
    assert exchange["kind"] == "exchange" and exchange["threeWay"][0]["item"] == "Cheap Orb"
    plain = arbitrage.arbitrage("spot")
    assert "exchange" not in plain and "currencyValues" not in plain, "raw page inputs stay out of the spot answer"
