"""Economy archive and coach, on small fixture histories. No test reaches poe.ninja."""

import hashlib
import json
import os
import time
from datetime import date, timedelta

import pytest

from poe2agent import economy, economy_coach, economy_history, paths

START = date(2026, 1, 1)
DAYS = 60


def _day(n):
    return (START + timedelta(days=n)).isoformat()


def _rate(n):
    """Exalted per Divine: 50 on day 0, rising to 400 by day 30, flat after."""
    return 50 + 350 * min(n, 30) / 30


def _shapes():
    def sell_fast(n):
        return 1.0 if n <= 3 else max(0.2, 1.0 - 0.8 * (n - 3) / 8)

    def chase(n):
        return 1.0 + 9.0 * n / (DAYS - 1)

    def dip(n):
        if n <= 3:
            return 1.0
        if n <= 14:
            return 1.0 - 0.5 * (n - 3) / 11
        return min(1.0, 0.5 + 0.5 * (n - 14) / 26)

    def fade(n):
        if n <= 3:
            return 1.0
        if n <= 14:
            return 1.0 - 0.2 * (n - 3) / 11
        return max(0.4, 0.8 - 0.4 * (n - 14) / 16)

    return {
        "Essence of Alpha": ("Essences", lambda n: 0.5 * sell_fast(n)),
        "Essence of Beta": ("Essences", lambda n: 0.3 * sell_fast(n)),
        "Chase Orb": ("Currency", lambda n: 2.0 * chase(n)),
        "Omen of Dipping": ("Ritual", lambda n: 0.4 * dip(n)),
        "Basic Orb": ("Currency", lambda n: 0.1 * fade(n)),
        "Steady Rune": ("Runes", lambda n: 0.05),
    }


def _raw():
    items = {
        name: {"category": category, "history": [{"timestamp": f"{_day(n)}T00:00:00Z", "rate": shape(n), "volumePrimaryValue": 50} for n in range(DAYS)]}
        for name, (category, shape) in _shapes().items()
    }
    items["Exalted Orb"] = {
        "category": "Currency",
        "history": [{"timestamp": f"{_day(n)}T00:00:00Z", "rate": 1 / _rate(n), "volumePrimaryValue": 999} for n in range(DAYS)],
    }
    return {"league": "Fixture League", "source": "test", "fetched": _day(DAYS - 1), "items": items}


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A fresh poe2-agent home per test, inside pytest's scratch directory."""
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path / "home"))
    assert paths.home() == tmp_path / "home"
    return tmp_path / "home"


@pytest.fixture
def league(home):
    economy_history.import_history(_raw(), start=START.isoformat())
    return home


def _files(root):
    return {path for path in root.rglob("*") if path.is_file()}


def test_league_day():
    assert economy_coach.league_day("2026-05-30", "2026-05-30") == 0
    assert economy_coach.league_day("2026-06-13", "2026-05-30") == 14
    assert economy_coach.league_day(date(2026, 6, 29), date(2026, 5, 30)) == 30


def test_import_converts_history_to_daily_points_and_rates(league):
    archive = economy_history.load("Fixture League")
    assert archive["start"] == "2026-01-01"
    assert archive["rates"][0] == ["2026-01-01", 50.0]
    assert archive["rates"][30][1] == pytest.approx(400.0)
    assert archive["items"]["Essence of Alpha"]["points"][0] == ["2026-01-01", 0.5, 50]
    assert "Divine Orb" not in archive["items"], "the Divine Orb is implied by the rate"
    assert economy_history.archive_path("Fixture League").name == "fixture-league.json"


def test_raw_dumps_in_the_economy_folder_are_imported_and_kept(home):
    raw_path = home / "economy" / "fixture-league-history.json"
    raw_path.parent.mkdir(parents=True)
    raw_path.write_text(json.dumps(_raw()))
    status = economy_history.status()
    assert [league["league"] for league in status["leagues"]] == ["Fixture League"]
    assert raw_path.exists(), "the raw dump is never deleted"
    first = status["leagues"][0]
    assert first["items"] == 7 and first["daysWithData"] == DAYS and first["leagueDays"] == DAYS - 1
    assert first["categories"]["Essences"] == 2
    assert status["current"] == "Fixture League"


def test_archive_status_when_empty(home):
    assert economy_history.status()["leagues"] == []
    with pytest.raises(RuntimeError, match="refresh"):
        economy_coach.advise(2)


def test_price_lookups_record_a_daily_point_only_under_the_home(home, monkeypatch):
    overview = {
        "core": {"rates": {"exalted": 120.0, "chaos": 30.0}},
        "items": [{"id": "ess", "name": "Essence of Alpha", "detailsId": "essence-of-alpha"}],
        "lines": [{"id": "ess", "primaryValue": 0.25, "volumePrimaryValue": 12}],
    }
    monkeypatch.setattr(economy, "overview", lambda league, kind, max_age=0, stale_ok=True: overview if kind == "Essences" else {})
    snapshot = economy.prices("Fixture League", ["Essences"])
    day = snapshot["fetched"][:10]
    archive = economy_history.load("Fixture League")
    assert archive["items"]["Essence of Alpha"]["points"] == [[day, 0.25, 12]]
    assert archive["items"]["Essence of Alpha"]["detailsId"] == "essence-of-alpha"
    assert archive["rates"] == [[day, 120.0]]
    assert all(path.is_relative_to(home) for path in _files(home))


def test_refresh_is_polite_and_writes_only_under_the_home(home, tmp_path):
    raw = _raw()
    overviews = {
        "Currency": {
            "core": {"rates": {"exalted": 400.0}},
            "items": [
                {"id": "divine", "name": "Divine Orb", "detailsId": "divine-orb"},
                {"id": "exalted", "name": "Exalted Orb", "detailsId": "exalted-orb"},
                {"id": "chase", "name": "Chase Orb", "detailsId": "chase-orb"},
            ],
            "lines": [{"id": "divine", "primaryValue": 1}, {"id": "exalted", "primaryValue": 0.0025}, {"id": "chase", "primaryValue": 20}],
        },
        "Essences": {
            "core": {"rates": {"exalted": 400.0}},
            "items": [{"id": "a", "name": "Essence of Alpha", "detailsId": "essence-of-alpha"}],
            "lines": [{"id": "a", "primaryValue": 0.1}],
        },
    }
    by_id = {"exalted-orb": "Exalted Orb", "chase-orb": "Chase Orb", "essence-of-alpha": "Essence of Alpha"}
    requests, pauses = [], []

    def details(league, kind, details_id):
        requests.append(details_id)
        return {"pairs": [{"id": "chaos", "history": []}, {"id": "divine", "history": raw["items"][by_id[details_id]]["history"]}]}

    before = _files(tmp_path)
    result = economy_history.refresh(
        "Fixture League", ["Currency", "Essences"], delay=0.5,
        overview=lambda league, kind: overviews[kind], details=details, sleep=pauses.append,
    )
    assert requests == ["exalted-orb", "chase-orb", "essence-of-alpha"], "one request per item, Divine Orb skipped"
    assert pauses == [0.5] * 4, "a pause before every request but the first, overviews included"
    assert result["errors"] == [] and result["requests"] == 5 and result["complete"]
    archive = economy_history.load("Fixture League")
    assert len(archive["items"]["Chase Orb"]["points"]) == DAYS
    assert archive["rates"][0] == ["2026-01-01", 50.0]
    written = _files(tmp_path) - before
    assert written and all(path.is_relative_to(home) for path in written)
    assert all(path.is_relative_to(economy_history.archive_dir()) for path in written)


def _utc_day(seconds):
    return time.strftime("%Y-%m-%d", time.gmtime(seconds))


def test_price_lookups_date_each_category_by_its_own_fetch(home):
    """An old unrelated cache file must not backdate fresh prices (they were once archived under 2020-01-01)."""
    cache = home / "prices"
    cache.mkdir(parents=True)
    unrelated = cache / economy.overview_cache_name("Other League", "Currency")
    unrelated.write_text("{}")
    os.utime(unrelated, (1577836800, 1577836800))  # 2020-01-01
    now = time.time()
    fresh, older = now - 60, now - 2 * 86400
    responses = {
        "Currency": (older, {
            "core": {"rates": {"exalted": 100.0}},
            "items": [{"id": "chase", "name": "Chase Orb"}],
            "lines": [{"id": "chase", "primaryValue": 3.0}],
        }),
        "Essences": (fresh, {
            "core": {"rates": {"exalted": 120.0}},
            "items": [{"id": "ess", "name": "Essence of Alpha"}],
            "lines": [{"id": "ess", "primaryValue": 0.25, "volumePrimaryValue": 12}],
        }),
    }
    for kind, (mtime, data) in responses.items():
        path = cache / economy.overview_cache_name("Fixture League", kind)
        path.write_text(json.dumps(data))
        os.utime(path, (mtime, mtime))
    snapshot = economy.prices("Fixture League", ["Currency", "Essences"], max_age=7 * 86400)  # both cached: no network
    assert snapshot["fetched"][:10] == _utc_day(older)
    archive = economy_history.load("Fixture League")
    assert archive["items"]["Chase Orb"]["points"] == [[_utc_day(older), 3.0, None]]
    assert archive["items"]["Essence of Alpha"]["points"] == [[_utc_day(fresh), 0.25, 12]]
    assert archive["rates"] == [[_utc_day(older), 100.0]], "the rate is dated by the response it came from"
    assert "2020-01-01" not in json.dumps(archive)


def test_a_price_lookup_before_the_first_coach_command_does_not_block_seeding(home):
    raw_path = home / "economy" / "fixture-league-history.json"
    raw_path.parent.mkdir(parents=True)
    raw_path.write_text(json.dumps(_raw()))
    economy_history.record_prices({
        "league": "Fixture League",
        "fetched": f"{_day(5)}T12:00:00Z",
        "rates": {"exalted per divine": 999.0},
        "items": {"Essence of Alpha": {"category": "Essences", "divine": 7.0, "volume": 1}},
    })
    assert economy_history.archive_path("Fixture League").exists(), "the lookup created the archive first"
    first = economy_history.status()["leagues"][0]
    assert first["items"] == 7 and first["daysWithData"] == DAYS
    assert first["start"] == _day(0), "the start moves back to the imported history"
    archive = economy_history.load("Fixture League")
    alpha = {row[0]: row[1:] for row in archive["items"]["Essence of Alpha"]["points"]}
    assert len(alpha) == DAYS and alpha[_day(5)] == [7.0, 1], "the raw dump fills days but keeps recorded points"
    assert dict((row[0], row[1]) for row in archive["rates"])[_day(5)] == 999.0
    identity = {"file": raw_path.name, "sha256": hashlib.sha256(raw_path.read_bytes()).hexdigest()}
    assert archive["imported"] == [identity]
    assert economy_history.import_pending() == [], "an imported dump is not merged again"
    changed = _raw()
    changed["items"]["Basic Orb"]["history"].append({"timestamp": f"{_day(DAYS)}T00:00:00Z", "rate": 0.01, "volumePrimaryValue": 5})
    raw_path.write_text(json.dumps(changed))
    assert len(economy_history.import_pending()) == 1, "a changed dump is merged"
    archive = economy_history.load("Fixture League")
    assert len(archive["items"]["Basic Orb"]["points"]) == DAYS + 1 and len(archive["imported"]) == 2
    assert raw_path.exists(), "the raw dump is never deleted"


def test_refresh_paces_failures_backs_off_and_stops(home):
    lines = {
        "core": {},
        "items": [{"id": f"i{n}", "name": f"Orb {n}", "detailsId": f"orb-{n}"} for n in range(6)],
        "lines": [{"id": f"i{n}", "primaryValue": 1} for n in range(6)],
    }
    requests, pauses = [], []

    def overview(league, kind):
        requests.append(kind)
        return lines

    def rate_limited(league, kind, details_id):
        requests.append(details_id)
        raise economy.FetchError("Could not fetch prices from poe.ninja: HTTP Error 429: Too Many Requests", 429, 7.0)

    result = economy_history.refresh("Fixture League", ["Currency", "Essences"], delay=0.5, overview=overview, details=rate_limited, sleep=pauses.append)
    assert requests == ["Currency", "orb-0", "orb-1", "orb-2"], "stops after three failures in a row"
    assert pauses == [0.5, 7.0, 7.0], "paced before failed requests too, honouring Retry-After"
    assert not result["complete"] and "3 failed requests" in result["stopped"]
    assert result["requests"] == 4 and result["failedRequests"] == 3
    assert result["categoriesDone"] == [] and result["categoriesNotDone"] == ["Currency", "Essences"]

    requests.clear()
    pauses.clear()

    def down(league, kind):
        requests.append(kind)
        raise RuntimeError("Could not fetch prices from poe.ninja: timed out")

    kinds = ["Currency", "Essences", "Runes", "Ritual"]
    result = economy_history.refresh("Fixture League", kinds, delay=0.5, overview=down, details=rate_limited, sleep=pauses.append)
    assert requests == ["Currency", "Essences", "Runes"], "failed overviews count and are paced"
    assert pauses == [economy_history.BACKOFF, 2 * economy_history.BACKOFF], "backoff doubles without Retry-After"
    assert result["categoriesNotDone"] == kinds and "timed out" in result["stopped"]


def test_refresh_sees_rate_limits_behind_expired_caches(home, monkeypatch):
    import io
    import os
    import urllib.error

    # Expired cached overviews exist, and poe.ninja answers every request with 429.
    for kind in ("Currency", "Essences", "Runes", "Ritual"):
        cache = economy._cache_dir() / economy.overview_cache_name("Fixture League", kind)
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"core": {}, "items": [], "lines": []}))
        os.utime(cache, (1_000_000_000, 1_000_000_000))
    calls = []

    def rate_limited(request, timeout=30):
        calls.append(request.full_url)
        raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", {"Retry-After": "9"}, io.BytesIO(b""))

    monkeypatch.setattr(economy.urllib.request, "urlopen", rate_limited)
    pauses = []
    result = economy_history.refresh("Fixture League", ["Currency", "Essences", "Runes", "Ritual"], delay=0.5, sleep=pauses.append)
    assert len(calls) == 3 and pauses == [9.0, 9.0], "each 429 is seen, Retry-After honoured, then it stops"
    assert not result["complete"] and result["failedRequests"] == 3
    # Ordinary price lookups still fall back to the expired copy.
    assert economy.overview("Fixture League", "Currency") == {"core": {}, "items": [], "lines": []}


def test_classification_rules():
    flat = [1.0] * 60
    assert economy_coach.classify(flat) == "stable"
    assert economy_coach.classify(flat, is_divine=True) == "store-of-value"
    assert economy_coach.classify([1.0] * 10 + [0.3] * 50) == "sell-fast"
    assert economy_coach.classify([1.0] * 10 + [0.5] * 10 + [1.0] * 40) == "dip-recover"
    assert economy_coach.classify([1.0] * 20 + [0.5] * 40) == "slow-fade"
    assert economy_coach.classify([1.0] * 30 + [3.0] * 30) == "hold"
    assert economy_coach.classify([1.0] * 5) == "insufficient-data"


def test_item_classes_and_category_medians(league):
    model = economy_coach.model()
    classes = {name: item["class"] for name, item in model.items.items()}
    assert classes == {
        "Basic Orb": "slow-fade",
        "Chase Orb": "hold",
        "Divine Orb": "store-of-value",
        "Essence of Alpha": "sell-fast",
        "Essence of Beta": "sell-fast",
        "Exalted Orb": "sell-fast",
        "Omen of Dipping": "dip-recover",
        "Steady Rune": "stable",
    }
    divine, exalted, count = model.category_curves("Essences")
    assert count == 2
    assert divine[14] == pytest.approx(0.2)
    assert exalted[14] == pytest.approx(0.2 * _rate(14) / _rate(3), rel=0.02), "Exalted curve includes the rate"
    assert model.items["Steady Rune"]["classInExalted"] == "hold", "in Exalted terms a flat item rises with the Divine Orb"


def test_outlook_reports_curve_peak_and_current_value(league):
    view = economy_coach.outlook(item="chase", today=date(2026, 2, 10))
    assert view["item"] == "Chase Orb" and view["class"] == "hold"
    assert view["inDivine"]["peakDay"] >= DAYS - 3
    assert view["current"]["leagueDay"] == DAYS - 1 and view["current"]["divine"] == pytest.approx(20.0)
    assert view["currentLeagueDay"] == 40
    assert view["reference"]["leaguesUsed"] == 1 and view["reference"]["confidence"] == "low"
    assert view["confidence"] == "low"
    category = economy_coach.outlook(category="essences")
    assert category["class"] == "sell-fast" and category["inDivine"]["day14"] == pytest.approx(0.2)
    market = economy_coach.outlook()
    assert market["divineOrb"]["exaltedPerDivine"][0]["day"] == 0
    assert {c["category"] for c in market["categories"]} == {"Currency", "Essences", "Ritual", "Runes"}
    with pytest.raises(KeyError):
        economy_coach.outlook(item="Nonexistent Orb")


def test_advice_early_in_the_league(league):
    advice = economy_coach.advise(2, today=date(2026, 1, 3))
    assert advice["leagueDay"] == 2
    assert advice["convert"][0]["action"] == "convert" and "Exalted Orbs to Divine" in advice["convert"][0]["what"]
    sell = {line["item"] for line in advice["sellNow"]}
    assert {"Essence of Alpha", "Essence of Beta"} <= sell
    assert "Chase Orb" in {line["item"] for line in advice["hold"]}
    assert "Steady Rune" not in sell | {line["item"] for line in advice["hold"]}
    line = next(line for line in advice["sellNow"] if line["item"] == "Essence of Alpha")
    assert line["evidence"]["inDivine"]["in14Days"] < 0.5 and line["confidence"] == "low"
    crafting = {group["group"]: group for group in advice["crafting"]}
    assert crafting["essences"]["action"] == "use-or-sell-now"
    assert crafting["omens"]["action"] == "use-now-buy-the-dip"
    assert any("1.0" in note and "free-to-play" in note for note in advice["caveats"])
    assert any("1 archived league" in note for note in advice["caveats"])


def test_advice_late_in_the_league(league):
    advice = economy_coach.advise(40)
    assert advice["convert"][0]["action"] == "none", "the rate is flat after day 30"
    assert "Essence of Alpha" not in {line["item"] for line in advice["sellNow"]}
    crafting = {group["group"]: group for group in advice["crafting"]}
    assert crafting["essences"]["action"] == "use-as-needed"
    beyond = economy_coach.advise(200)
    assert "beyond" in beyond["note"]


def test_advice_for_holdings(league):
    advice = economy_coach.advise(2, holdings={"Exalted Orb": 100, "Essence of Alpha": 10, "Divine Orb": 2, "Mystery Orb": 1})
    by_item = {line["item"]: line for line in advice["holdings"]}
    assert by_item["Exalted Orb"]["action"] == "convert"
    assert by_item["Essence of Alpha"]["action"] == "sell"
    assert by_item["Essence of Alpha"]["totalValue"]["divine"] == pytest.approx(5.0)
    assert by_item["Essence of Alpha"]["expectedInDivine"]["in14Days"] < 2.0
    assert by_item["Divine Orb"]["action"] == "hold"
    assert by_item["Mystery Orb"]["action"] == "unknown"
    assert advice["holdingsValueDivine"] > 7


def test_portfolio_shares_without_holdings(league):
    plan = economy_coach.portfolio(2, horizon_days=7)
    goods = {line["item"]: line for line in plan["goods"]}
    assert "Chase Orb" in goods and "Essence of Alpha" not in goods
    assert goods["Chase Orb"]["share"] <= economy_coach.PORTFOLIO_ITEM_SHARE
    assert goods["Chase Orb"]["gainOverHorizon"] >= economy_coach.PORTFOLIO_EDGE
    assert plan["divineOrbs"]["share"] == pytest.approx(1 - sum(line["share"] for line in plan["goods"]))
    assert plan["exaltedOrbs"]["valueOverHorizon"] < 1, "the Divine Orb gains on Exalted Orbs early"
    assert any("few trades" in note for note in plan["caveats"])
    assert "Omen of Dipping" in {line["item"] for line in plan["buyLater"]}


def test_portfolio_trades_from_holdings(league):
    plan = economy_coach.portfolio(
        2, holdings={"Exalted Orb": 1000, "Essence of Alpha": 10, "Steady Rune": 20, "Mystery Orb": 1}, spend_exalted=100
    )
    trades = {trade["item"]: trade for trade in plan["trades"]}
    assert trades["Essence of Alpha"]["target"] == 0 and "sell" in trades["Essence of Alpha"]["why"]
    assert trades["Steady Rune"]["change"] == 0, "a flat good outside the plan is kept"
    assert trades["Exalted Orb"]["target"] == pytest.approx(120)
    assert trades["Chase Orb"]["change"] > 0
    assert trades["Divine Orb"]["change"] > 0
    assert plan["notValued"][0]["item"] == "Mystery Orb"
    chase = next(line for line in plan["goods"] if line["item"] == "Chase Orb")
    assert chase["value"]["divine"] <= economy_coach.PORTFOLIO_VOLUME_SHARE * 50 + 1e-9
    kept = plan["divineOrbs"]["keep"] + sum(line["value"]["divine"] for line in plan["goods"])
    exalted_value = 120 * trades["Exalted Orb"]["changeDivine"] / trades["Exalted Orb"]["change"]
    rune_value = 20 * 0.05
    assert kept + exalted_value + rune_value == pytest.approx(plan["wealth"]["divine"], rel=1e-3)
    with pytest.raises(ValueError):
        economy_coach.portfolio(2, horizon_days=0)


def _wave_store(days=6):
    """Hourly rows: Wave Orb swings 10% over the day (cheapest at 18:00 UTC), Flat Orb does not."""
    import math

    from poe2agent import economy_snapshots

    from datetime import datetime, timezone

    start = int(datetime(START.year, START.month, START.day, tzinfo=timezone.utc).timestamp())
    rows = []
    for hour in range(days * 24):
        when = start + hour * 3600
        wave = 100 * (1 + 0.1 * math.sin(2 * math.pi * (hour % 24) / 24))
        for name, value in (("Wave Orb", wave), ("Flat Orb", 50.0), ("Quiet Orb", 10.0)):
            volume = 1.0 if name == "Quiet Orb" else 50.0
            rows.append((when, None, "Fixture League", "Currency", name, name, value, 100.0, volume, "hourly"))
    with economy_snapshots._connect() as connection:
        assert connection is not None
        connection.executemany("INSERT INTO prices VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        connection.commit()


def test_hour_of_day_cycle(home):
    from poe2agent import economy_cycles

    assert economy_cycles.cycles(by="hour")["scanned"] == 0
    _wave_store()
    wave = economy_cycles.cycles("wave", by="hour")
    assert wave["found"] and wave["cheapest"] == "18:00 UTC" and wave["dearest"] == "06:00 UTC"
    assert wave["swingPct"] > 15 and wave["source"]["league"] == "Fixture League"
    assert economy_cycles.cycles("Flat Orb", by="hour")["found"] is False
    market = economy_cycles.cycles(by="hour")
    assert [line["item"] for line in market["cycles"]] == ["Wave Orb"]
    assert market["scanned"] == 2, "Quiet Orb trades too little to scan"
    with pytest.raises(KeyError):
        economy_cycles.cycles("Nonexistent", by="hour")
    with pytest.raises(KeyError):
        economy_cycles.cycles("wave", by="hour", league="Other League")


def test_weekday_cycle(home):
    from poe2agent import economy_cycles

    start = date(2026, 3, 2)  # a Monday
    history = []
    for n in range(70):
        day = start + timedelta(days=n)
        value = 1.1 if day.weekday() == 5 else 1.0
        history.append({"timestamp": f"{day.isoformat()}T00:00:00Z", "rate": value, "volumePrimaryValue": 50})
    exalted = [{"timestamp": f"{(start + timedelta(days=n)).isoformat()}T00:00:00Z", "rate": 0.01, "volumePrimaryValue": 999}
               for n in range(70)]
    raw = {"league": "Weekday League", "source": "test", "fetched": (start + timedelta(days=69)).isoformat(),
           "items": {"Weekend Orb": {"category": "Currency", "history": history},
                     "Exalted Orb": {"category": "Currency", "history": exalted}}}
    economy_history.import_history(raw, start=start.isoformat())
    weekend = economy_cycles.cycles("weekend", by="weekday")
    assert weekend["found"] and weekend["dearest"] == "Saturday" and weekend["weeks"] >= 4
    assert economy_cycles.cycles("Divine Orb", by="weekday")["found"] is False, "a flat rate has no cycle"
    with pytest.raises(ValueError):
        economy_cycles.cycles(by="month")


def test_cli_and_mcp_entry_points(league, capsys):
    from poe2agent import cli, mcp_server

    assert cli.main(["economy", "archive"]) == 0
    assert json.loads(capsys.readouterr().out)["current"] == "Fixture League"
    assert cli.main(["economy", "advice", "--day", "2", "--holdings", '{"Essence of Alpha": 3}', "--categories", "Essences"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert {line["category"] for line in printed["sellNow"]} == {"Essences"}
    assert printed["holdings"][0]["item"] == "Essence of Alpha"
    assert cli.main(["economy", "outlook", "--item", "Steady Rune"]) == 0
    assert json.loads(capsys.readouterr().out)["class"] == "stable"
    assert mcp_server.economy_outlook(category="Runes")["items"] == 1
    assert mcp_server.economy_advice(league_day=2)["leagueDay"] == 2
    assert mcp_server.economy_archive()["leagues"][0]["league"] == "Fixture League"
    assert "Economy." in mcp_server.INSTRUCTIONS
