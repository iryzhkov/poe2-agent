"""Crafting log: recording, the profit and pricing report, and the Mirror projection."""

import json
from datetime import date, timedelta

import pytest

from poe2agent import crafting_log, economy_history, paths

RATE = 100.0  # Exalted Orbs per Divine Orb in these tests
T0 = 1_800_000_000.0
HOUR = 3600.0


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path / "home"))
    assert paths.home() == tmp_path / "home"
    return tmp_path / "home"


def _sold(recipe, outcome, cost, made, price_div, listed, hours):
    entry = crafting_log.add(recipe, cost, outcome, divine_rate=RATE, now=made)["added"][0]
    crafting_log.list_item(entry, f"{price_div}div", divine_rate=RATE, now=listed)
    crafting_log.sell(entry, now=listed + hours * HOUR)
    return entry


def _log():
    """Ten misses at 10 Exalted (0.1 Divine) each and two hits; dearer listings waited longer."""
    sales = [(0.10, 0.5), (0.10, 0.7), (0.12, 1.0), (0.12, 1.4), (0.14, 3.0), (0.14, 4.0), (0.16, 8.0), (0.16, 10.0)]
    for index, (price, hours) in enumerate(sales):
        made = T0 + index * 120
        _sold("dagger flat", "miss", 10, made, price, made + 60, hours)
    stale = crafting_log.add("dagger flat", "10ex", "miss", divine_rate=RATE, now=T0 + 8 * 120)["added"][0]
    crafting_log.list_item(stale, "0.13div", divine_rate=RATE, now=T0 + HOUR)
    fresh = crafting_log.add("dagger flat", 10, "miss", list_price="13ex", divine_rate=RATE, now=T0 + 9 * 120)["added"][0]
    crafting_log.list_item(fresh, "13", divine_rate=RATE, now=T0 + 39.5 * HOUR)
    _sold("dagger flat", "hit", 10, T0 + 10 * 120, 2.0, T0 + 10 * 120 + 60, 0.5)
    _sold("dagger flat", "hit", 10, T0 + 11 * 120, 2.4, T0 + 11 * 120 + 60, 2.0)
    return stale, fresh


def test_amounts():
    assert crafting_log.amount("3div", RATE) == 300
    assert crafting_log.amount("3 Divine", RATE) == 300
    assert crafting_log.amount("40ex", RATE) == 40
    assert crafting_log.amount(12, RATE) == 12
    with pytest.raises(ValueError):
        crafting_log.amount("three", RATE)


def test_recording_stays_in_the_home_and_needs_a_rate(home):
    with pytest.raises(ValueError, match="divine_rate"):
        crafting_log.add("dagger flat", 10, "miss")
    with pytest.raises(ValueError, match="outcome"):
        crafting_log.add("dagger flat", 10, "maybe", divine_rate=RATE)
    added = crafting_log.add("dagger flat", "0.2div", "miss", count=3, divine_rate=RATE, now=T0)
    assert len(added["added"]) == 3 and added["costExalted"] == 20
    assert crafting_log.db_path().is_relative_to(home)
    # The rate of the last entry is reused when none is given.
    entry = crafting_log.add("dagger flat", 5, "hit", now=T0 + 60)["added"][0]
    with pytest.raises(ValueError, match="never listed"):
        crafting_log.sell(entry)
    assert crafting_log.list_item(entry, "1div", now=T0 + 120)["relists"] == 0
    assert crafting_log.list_item(entry, "0.9div", now=T0 + 180)["relists"] == 1
    sold = crafting_log.sell(entry, now=T0 + 180 + 2 * HOUR)
    assert sold["priceDivine"] == 0.9 and sold["hoursListed"] == 2.0 and sold["profitDivine"] == 0.85
    with pytest.raises(ValueError, match="already sold"):
        crafting_log.sell(entry, 1)
    assert [line["id"] for line in crafting_log.show(unsold=True, now=T0)["entries"]] == added["added"][::-1]
    crafting_log.delete(added["added"][0])
    with pytest.raises(KeyError):
        crafting_log.delete(added["added"][0])


def test_report_profit_pace_and_markups(home):
    stale, fresh = _log()
    now = T0 + 40 * HOUR
    rich = crafting_log.report("dagger flat", wealth_divine=1000, divine_rate=RATE, now=now)["recipes"][0]
    assert rich["attempts"] == 12 and rich["rough"] is True
    assert rich["outcomes"]["miss"]["usualPriceDivine"] == 0.13
    assert rich["outcomes"]["hit"]["usualPriceDivine"] == 2.2
    # 10/12 x 0.13 + 2/12 x 2.2 - 0.1: misses sell near their cost, so they are not losses.
    assert rich["expectedProfitPerAttemptDivine"] == pytest.approx(0.375, abs=0.001)
    assert rich["attemptsPerHour"] == 30.0
    assert rich["holdModel"]["source"] == "fitted"
    day, night = rich["day"], rich["night"]
    assert day["capitalBound"] is False and day["expectedHoursToSell"] <= crafting_log.DAY_MAX_HOLD
    assert night["markup"] > day["markup"], "overnight listings can ask more: nothing is crafted while asleep"
    assert night["expectedHoursToSell"] <= 8.0
    assert day["prices"]["hit"]["exalted"] == pytest.approx(2.2 * day["markup"] * RATE, abs=0.1)
    assert [line["id"] for line in rich["stale"]] == [stale]
    assert rich["unsold"] == 2 and rich["tiedUpDivine"] == 0.2

    poor = crafting_log.report("dagger flat", wealth_divine=0.3, divine_rate=RATE, now=now)["recipes"][0]
    assert poor["day"]["capitalBound"] is True
    assert poor["day"]["markup"] < day["markup"], "short of currency, a faster sale beats a bigger margin"
    assert poor["day"]["profitPerAttemptDivine"] >= crafting_log.MIN_MARGIN * 0.1


def test_report_without_prices_and_with_no_entries(home):
    with pytest.raises(KeyError):
        crafting_log.report(divine_rate=RATE)
    crafting_log.add("ring", 30, "miss", divine_rate=RATE, now=T0)
    crafting_log.add("ring", 30, "hit", list_price="2div", divine_rate=RATE, now=T0 + 60)
    line = crafting_log.report("ring", divine_rate=RATE, now=T0 + HOUR)["recipes"][0]
    assert line["expectedProfitPerAttemptDivine"] is None and "miss" in line["note"]
    assert line["holdModel"]["source"] == "prior"
    assert line["paceBasis"].startswith("assumed")


def _archive_with_mirror(days=60):
    start = date(2026, 1, 1)

    def day(n):
        return f"{(start + timedelta(days=n)).isoformat()}T00:00:00Z"

    items = {
        "Mirror of Kalandra": {"category": "Currency", "history": [
            {"timestamp": day(n), "rate": 200.0 + 50 * n, "volumePrimaryValue": 500} for n in range(days)]},
        "Exalted Orb": {"category": "Currency", "history": [
            {"timestamp": day(n), "rate": 1 / (50 + 5 * min(n, 30)), "volumePrimaryValue": 999} for n in range(days)]},
    }
    economy_history.import_history({"league": "Fixture League", "source": "test", "fetched": day(days - 1)[:10],
                                    "items": items}, start=start.isoformat())


def test_projection_against_the_mirror_price(home):
    _log()
    now = T0 + 40 * HOUR
    without = crafting_log.report("dagger flat", wealth_divine=5, league_day=0, divine_rate=RATE, now=now)
    assert "note" in without["recipes"][0]["projection"]
    _archive_with_mirror()
    projection = crafting_log.report("dagger flat", wealth_divine=5, league_day=0, hours_per_day=7,
                                     divine_rate=RATE, now=now)["recipes"][0]["projection"]
    assert [line["leagueDay"] for line in projection["days"]] == [7, 14, 21, 30]
    wealth = [line["wealthDivine"] for line in projection["days"]]
    assert wealth == sorted(wealth) and wealth[0] > 5
    assert projection["days"][0]["mirrorDivine"] == pytest.approx(550, abs=1)
    first = projection["firstMirrorDay"]
    reached = [line for line in projection["days"] if line["mirrors"] and line["mirrors"] >= 1]
    assert first is None or (reached and first <= reached[0]["leagueDay"])


def test_cli_and_mcp_entry_points(home, capsys):
    from poe2agent import cli, mcp_server

    assert cli.main(["economy", "craftlog", "add", "--recipe", "dagger flat", "--cost", "0.1div",
                     "--outcome", "miss", "--count", "2", "--rate", "100"]) == 0
    assert json.loads(capsys.readouterr().out)["costExalted"] == 10
    assert cli.main(["economy", "craftlog", "list", "--id", "1", "--price", "12"]) == 0
    assert cli.main(["economy", "craftlog", "sell", "--id", "1"]) == 0
    capsys.readouterr()
    shown = mcp_server.craft_log(action="show")
    assert shown["recipes"] == ["dagger flat"] and len(shown["entries"]) == 2
    assert mcp_server.craft_log(action="report", recipe="dagger flat")["recipes"][0]["attempts"] == 2
    with pytest.raises(ValueError, match="needs id"):
        mcp_server.craft_log(action="sell")
    assert "craft_log" in mcp_server.INSTRUCTIONS
