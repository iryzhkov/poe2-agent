"""The hourly poe.ninja store, its scheduler and the economy pulse. No test reaches poe.ninja."""

import csv
import email.utils
import hashlib
import io
import json
import random
import sqlite3
import urllib.error
import urllib.parse

import pytest

from poe2agent import cli, economy, economy_history, economy_snapshots as snaps, paths

T = 1_800_000_000 - 1_800_000_000 % 3600 + 7 * 60  # seven minutes past an hour
LEAGUE = "Fixture League"


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A fresh poe2-agent home per test, inside pytest's scratch directory, and no network."""
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path / "home"))
    assert paths.home() == tmp_path / "home"
    monkeypatch.setattr(economy.urllib.request, "urlopen", lambda *args, **kwargs: pytest.fail("unmocked request to poe.ninja"))
    return tmp_path / "home"


def _files(root):
    return {path for path in root.rglob("*") if path.is_file()}


def overview(rate, exalted):
    """A poe.ninja exchange overview whose items are worth the given Exalted values at this rate."""
    ids = {name: name.lower().replace(" ", "-").replace("'", "") for name in exalted}
    return {
        "core": {"rates": {"exalted": rate, "chaos": 10.0}, "primary": "divine"},
        "items": [{"id": ids[name], "name": name, "category": "x"} for name in exalted],
        "lines": [{"id": ids[name], "primaryValue": value / rate, "volumePrimaryValue": 5.0,
                   "sparkline": {"data": [1, 2]}} for name, value in exalted.items()],
    }


class Response:
    def __init__(self, data, headers):
        self.body = json.dumps(data).encode()
        self.headers = headers

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeNinja:
    """Answers overview requests from self.data, with ETags and 304s like poe.ninja's CDN."""

    def __init__(self, data):
        self.data = data
        self.calls = []
        self.limit_on = None

    def etag(self, kind):
        return 'W/"' + hashlib.sha256(json.dumps(self.data[kind], sort_keys=True).encode()).hexdigest()[:16] + '"'

    def __call__(self, request, timeout=30):
        kind = urllib.parse.parse_qs(urllib.parse.urlparse(request.full_url).query)["type"][0]
        sent = request.get_header("If-none-match")
        self.calls.append((kind, sent, request.get_header("User-agent")))
        if kind == self.limit_on:
            raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", {"Retry-After": "120"}, io.BytesIO(b""))
        etag = self.etag(kind)
        if sent == etag:
            raise urllib.error.HTTPError(request.full_url, 304, "Not Modified", {"ETag": etag}, io.BytesIO(b""))
        headers = {"ETag": etag, "Date": "Sat, 28 Nov 2026 11:37:29 GMT", "Age": "29"}
        return Response(self.data[kind], headers)


def _count(table="prices", where="1"):
    with sqlite3.connect(snaps.db_path()) as connection:
        return connection.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}").fetchone()[0]


def test_snapshot_inserts_then_skips_unchanged_data(home, monkeypatch):
    ninja = FakeNinja({
        "Currency": overview(400.0, {"Exalted Orb": 1.0, "Mirror of Kalandra": 800_000.0}),
        "Ritual": overview(400.0, {"Omen of Light": 20.0, "Sacred Bloom": 50.0}),
    })
    monkeypatch.setattr(economy.urllib.request, "urlopen", ninja)
    pauses = []
    first = snaps.snapshot_once(LEAGUE, T, categories=["Currency", "Ritual"], sleep=pauses.append)
    assert first["changed"] == ["Currency", "Ritual"] and first["inserted"] == 5, "two items each, plus the Divine Orb"
    assert pauses == [snaps.REQUEST_DELAY], "requests are spaced out"
    assert all(agent == economy.USER_AGENT for _, _, agent in ninja.calls)
    with sqlite3.connect(snaps.db_path()) as connection:
        connection.row_factory = sqlite3.Row
        divine = connection.execute("SELECT * FROM prices WHERE name = 'Divine Orb'").fetchone()
        omen = connection.execute("SELECT * FROM prices WHERE name = 'Omen of Light'").fetchone()
    assert (divine["value_exalted"], divine["divine_rate"], divine["resolution"]) == (400.0, 400.0, "hourly")
    assert omen["value_exalted"] == pytest.approx(20.0) and omen["volume"] == 5.0 and omen["fetched_at"] == T
    built = int(email.utils.parsedate_to_datetime("Sat, 28 Nov 2026 11:37:29 GMT").timestamp()) - 29
    assert omen["ninja_updated_at"] == built, "Date minus Age"
    # The ordinary hour-long cache is refreshed for other price lookups.
    assert economy.is_fresh(economy.overview_cache_name(LEAGUE, "Ritual"), economy.CACHE_SECONDS)

    # Same data an hour later: the conditional request gets a 304 and nothing new is stored.
    second = snaps.snapshot_once(LEAGUE, T + 3600, categories=["Currency", "Ritual"], sleep=lambda s: None)
    assert second["inserted"] == 0 and second["unchanged"] == ["Currency", "Ritual"]
    assert [sent for _, sent, _ in ninja.calls[2:]] == [ninja.etag("Currency"), ninja.etag("Ritual")]

    # A new response (new ETag) whose prices are the same is recognised by its digest.
    ninja.data["Ritual"]["lines"][0]["sparkline"] = {"data": [3, 4]}
    third = snaps.snapshot_once(LEAGUE, T + 7200, categories=["Currency", "Ritual"], sleep=lambda s: None)
    assert third["inserted"] == 0 and third["unchanged"] == ["Currency", "Ritual"]

    # A changed price stores only that category.
    ninja.data["Ritual"] = overview(400.0, {"Omen of Light": 25.0, "Sacred Bloom": 50.0})
    fourth = snaps.snapshot_once(LEAGUE, T + 10800, categories=["Currency", "Ritual"], sleep=lambda s: None)
    assert fourth["changed"] == ["Ritual"] and fourth["inserted"] == 2
    assert _count() == 7 and _count("checks") == 8 and _count("checks", "changed = 0") == 5
    status = snaps.status()
    assert status["rows"] == 7 and status["hourlyRows"] == 7 and status["fetchRounds"] == 4
    assert status["lastFetch"] == economy.utc_stamp(T + 10800) and status["bytes"] > 0 and status["bytesPerDay"] > 0
    assert all(path.is_relative_to(home) for path in _files(home))


def test_rate_limit_stops_the_round_and_keeps_what_was_stored(home, monkeypatch):
    ninja = FakeNinja({kind: overview(300.0, {f"{kind} Thing": 2.0}) for kind in ("Currency", "Runes", "Essences")})
    ninja.limit_on = "Runes"
    monkeypatch.setattr(economy.urllib.request, "urlopen", ninja)
    with pytest.raises(economy.FetchError) as caught:
        snaps.snapshot_once(LEAGUE, T, categories=["Currency", "Runes", "Essences"], sleep=lambda s: None)
    assert caught.value.status == 429 and caught.value.retry_after == 120.0
    assert [kind for kind, _, _ in ninja.calls] == ["Currency", "Runes"], "no request after the 429"
    assert _count() == 2, "Currency (and its Divine Orb row) is kept"


def test_every_request_failing_raises(home, monkeypatch):
    def unreachable(*args, **kwargs):
        raise OSError("network is unreachable")

    monkeypatch.setattr(economy.urllib.request, "urlopen", unreachable)
    with pytest.raises(economy.FetchError):
        snaps.snapshot_once(LEAGUE, T, categories=["Currency", "Runes"], sleep=lambda s: None)


def test_scheduled_snapshot_keeps_the_current_league_only(home, monkeypatch):
    data = {"Currency": overview(400.0, {"Mirror of Kalandra": 4_000_000.0})}
    fetch = lambda league, kind, etag: (data[kind], {})  # noqa: E731
    snaps.snapshot_once("Old League", T, categories=["Currency"], fetch=fetch, sleep=lambda s: None)
    explicit = snaps.snapshot_once(LEAGUE, T + 3600, categories=["Currency"], fetch=fetch, sleep=lambda s: None)
    assert "pruned" not in explicit, "a league named explicitly prunes nothing"
    assert {row["league"] for row in snaps.status()["leagues"]} == {"Old League", LEAGUE}

    monkeypatch.setattr(economy, "default_league", lambda *args, **kwargs: LEAGUE)
    data["Currency"] = overview(410.0, {"Mirror of Kalandra": 4_100_000.0})
    scheduled = snaps.snapshot_once(None, T + 7200, categories=["Currency"], fetch=fetch, sleep=lambda s: None)
    assert scheduled["pruned"] == {"leagues": ["Old League"], "rows": 2}
    assert [row["league"] for row in snaps.status()["leagues"]] == [LEAGUE]
    with sqlite3.connect(snaps.db_path()) as connection:
        assert connection.execute("SELECT COUNT(*) FROM checks WHERE league = 'Old League'").fetchone()[0] == 0
    again = snaps.snapshot_once(None, T + 10800, categories=["Currency"], fetch=fetch, sleep=lambda s: None)
    assert "pruned" not in again


def test_scheduled_snapshot_between_leagues_stores_standard_and_prunes_nothing(home, monkeypatch):
    data = {"Currency": overview(400.0, {"Fracturing Orb": 4000.0})}
    fetch = lambda league, kind, etag: (data[kind], {})  # noqa: E731
    snaps.snapshot_once(LEAGUE, T, categories=["Currency"], fetch=fetch, sleep=lambda s: None)

    def no_league(*args, **kwargs):
        raise RuntimeError("poe.ninja lists no league with prices.")

    monkeypatch.setattr(economy, "default_league", no_league)
    asked = []
    scheduled = snaps.snapshot_once(None, T + 3600, categories=["Currency"], sleep=lambda s: None,
                                    fetch=lambda league, kind, etag: (asked.append(league), fetch(league, kind, etag))[1])
    assert asked == ["Standard"] and scheduled["league"] == "Standard" and "pruned" not in scheduled
    assert {row["league"] for row in snaps.status()["leagues"]} == {LEAGUE, "Standard"}
    result = snaps.pulse(now=T + 3600)
    assert result["league"] == "Standard" and result["stale"] is False
    assert result["rows"][2]["value"] == pytest.approx(10.0)


def _raw_history():
    days = ["2026-01-01", "2026-01-02", "2026-01-03"]
    return {
        "league": LEAGUE,
        "source": "test",
        "items": {
            "Exalted Orb": {"category": "Currency", "history": [{"timestamp": f"{day}T00:00:00Z", "rate": 1 / (100 + 10 * n)} for n, day in enumerate(days)]},
            "Omen of Light": {"category": "Ritual", "history": [{"timestamp": f"{day}T00:00:00Z", "rate": 0.1, "volumePrimaryValue": 3} for day in days]},
        },
    }


def test_backfill_imports_the_daily_archive_idempotently(home):
    economy_history.import_history(_raw_history())
    first = snaps.backfill(LEAGUE)
    # Three Divine rows from the rates, three Exalted Orb and three Omen of Light points.
    assert first["rows"] == 9 and first["written"] == 9 and first["from"] == "2026-01-01T00:00:00Z"
    again = snaps.backfill(LEAGUE)
    assert again["written"] == 0 and _count() == 9
    with sqlite3.connect(snaps.db_path()) as connection:
        value, rate, resolution = connection.execute(
            "SELECT value_exalted, divine_rate, resolution FROM prices WHERE name = 'Omen of Light' ORDER BY fetched_at DESC").fetchone()
    assert (value, rate, resolution) == (pytest.approx(12.0), pytest.approx(120.0), "daily")
    # A changed day in the archive is updated in place, not duplicated.
    archive = economy_history.load(LEAGUE)
    archive["items"]["Omen of Light"]["points"][-1][1] = 0.2
    economy_history.save(archive)
    assert snaps.backfill(LEAGUE)["written"] == 1 and _count() == 9
    assert snaps.status()["dailyRows"] == 9
    assert snaps.backfill("Unknown League")["note"].startswith("No daily archive")
    assert all(path.is_relative_to(home) for path in _files(home))


# Scheduler --------------------------------------------------------------------------


class Recorder:
    def __init__(self):
        self.calls = []
        self.fail_with = None

    def __call__(self, league, now=None):
        self.calls.append(now)
        if self.fail_with is not None:
            raise self.fail_with
        return {"league": league or LEAGUE, "inserted": 1}


def test_scheduler_runs_hourly_after_the_update_with_jitter():
    run = Recorder()
    on = {"value": True}
    scheduler = snaps.Snapshotter(snapshot=run, is_enabled=lambda: on["value"], last=lambda: None, rng=random.Random(3))
    assert scheduler.tick(T) is None, "the first run waits for the server to settle"
    first = scheduler.next_at
    assert T + 30 <= first <= T + 120
    assert scheduler.tick(first)["ok"] and run.calls == [first]
    previous = first
    for _ in range(30):
        due = scheduler.next_at
        assert due - previous >= snaps.MIN_GAP
        assert snaps.UPDATE_OFFSET <= due % 3600 <= snaps.UPDATE_OFFSET + snaps.JITTER
        assert not scheduler.due(due - 1)
        assert scheduler.tick(due)["ok"]
        previous = due
    assert len(run.calls) == 31
    hours = [int(call // 3600) for call in run.calls[1:]]
    assert hours == list(range(hours[0], hours[0] + 30)), "exactly one snapshot per hour"
    on["value"] = False
    assert not scheduler.due(scheduler.next_at + 10) and scheduler.tick(scheduler.next_at + 10) is None


def test_scheduler_waits_for_the_next_slot_after_a_recent_fetch():
    scheduler = snaps.Snapshotter(snapshot=Recorder(), is_enabled=lambda: True, last=lambda: T - 600, rng=random.Random(1))
    assert not scheduler.due(T)
    assert scheduler.next_at >= T - 600 + snaps.MIN_GAP
    assert snaps.UPDATE_OFFSET <= scheduler.next_at % 3600 <= snaps.UPDATE_OFFSET + snaps.JITTER


def test_scheduler_backs_off_and_never_raises():
    run = Recorder()
    scheduler = snaps.Snapshotter(snapshot=run, is_enabled=lambda: True, last=lambda: None, rng=random.Random(5))
    scheduler.next_at = T
    run.fail_with = economy.FetchError("down")
    waits = []
    now = T
    for _ in range(6):
        result = scheduler.tick(now)
        assert result["ok"] is False and "down" in result["error"]
        waits.append(scheduler.next_at - now)
        now = scheduler.next_at
    assert waits == [300, 600, 1200, 2400, 3600, 3600]
    run.fail_with = economy.FetchError("slow down", status=429)
    scheduler.failures = 0
    scheduler.tick(now)
    assert scheduler.next_at - now == snaps.RATE_LIMITED_MIN, "a 429 without Retry-After waits at least 15 minutes"
    now = scheduler.next_at
    run.fail_with = economy.FetchError("slow down", status=429, retry_after=7200)
    scheduler.tick(now)
    assert scheduler.next_at - now == 7200, "Retry-After is honoured"
    now = scheduler.next_at
    run.fail_with = ValueError("unexpected")
    assert scheduler.tick(now)["ok"] is False, "any error backs off instead of raising"
    now = scheduler.next_at
    run.fail_with = None
    assert scheduler.tick(now)["ok"] and scheduler.failures == 0
    broken = snaps.Snapshotter(snapshot=run, is_enabled=lambda: 1 / 0, last=lambda: None)
    assert broken.tick(T) is None and not broken.due(T)


def test_start_thread_stops_on_the_event():
    import threading

    stop = threading.Event()
    ticks = []

    class Once:
        def tick(self):
            ticks.append(1)
            stop.set()

    thread = snaps.start_thread(stop, Once(), poll=0.01)
    thread.join(5)
    assert not thread.is_alive() and thread.daemon and ticks == [1]


# Pulse maths ------------------------------------------------------------------------


def test_median_mean_and_change():
    assert snaps.median([3, None, 1, 2]) == 2
    assert snaps.median([4, 1, 3, 2]) == 2.5
    assert snaps.median([]) is None and snaps.mean([None]) is None
    assert snaps.mean([1, 2, None, 6]) == 3
    assert snaps.change_pct(110, 100) == 10.0
    assert snaps.change_pct(1, 3) == -66.67
    assert snaps.change_pct(5, 0) is None and snaps.change_pct(None, 1) is None and snaps.change_pct(1, None) is None


def test_movers_pick_three_up_and_three_down():
    current = {"a": 20, "b": 15, "c": 11, "d": 10, "e": 9, "f": 5, "g": 1, "h": 7, "new": 3}
    earlier = {"a": 10, "b": 10, "c": 10, "d": 10, "e": 10, "f": 10, "g": 10, "h": 10, "gone": 4}
    result = snaps.movers(current, earlier)
    assert [move["name"] for move in result["up"]] == ["a", "b", "c"]
    assert [move["name"] for move in result["down"]] == ["g", "f", "h"]
    assert result["up"][0] == {"name": "a", "value": 20, "earlier": 10, "changePct": 100.0}
    assert snaps.movers({"x": 1}, {}) == {"up": [], "down": []}


def test_unchanged_checks_carry_values_forward_and_sparkline_gaps():
    hour = 3600
    points = [(0, 1.0), (2 * hour, 2.0)]
    checks = [(0, True), (hour, False), (2 * hour, True), (3 * hour, False), (4 * hour, True)]
    series = snaps.effective_series(points, checks)
    assert series == [(0, 1.0), (hour, 1.0), (2 * hour, 2.0), (3 * hour, 2.0)], "a changed check without the item ends it"
    assert snaps.value_at(series, 3.5 * hour, 5400) == 2.0
    assert snaps.value_at(series, 5 * hour, 5400) is None
    line = snaps.sparkline(series, 5 * hour, points=6)
    assert line == [1.0, 1.0, 2.0, 2.0, 2.0, None]


def _fill_store(hours=26, categories=("Currency", "Ritual")):
    """Hourly snapshots from T-(hours-1)h to T; the rate climbs 4 an hour to 500 at T."""
    def data(step):
        rate = 500.0 - 4 * (hours - 1 - step)
        return {
            "Currency": overview(rate, {"Exalted Orb": 1.0, "Mirror of Kalandra": 2000 * rate,
                                        "Fracturing Orb": (8.0 if step >= 2 else 10.0) * rate}),
            "Ritual": overview(rate, {
                "Omen of Alpha": 10.0,
                "Omen of Beta": 40.0 if step >= 13 else 20.0,
                "Omen of Gamma": 15.0 if step >= 20 else 30.0,
                "Sacred Bloom": 1000.0,
            }),
        }

    for step in range(hours):
        current = data(step)
        snaps.snapshot_once(LEAGUE, T - (hours - 1 - step) * 3600, categories=list(categories),
                            fetch=lambda league, kind, etag: (current[kind], {}), sleep=lambda s: None)


def test_pulse_rows(home):
    _fill_store()
    result = snaps.pulse(LEAGUE, now=T)
    assert result["league"] == LEAGUE and result["lastFetch"] == economy.utc_stamp(T)
    mirror_lock, divine, fracturing, omens, desecration = result["rows"]
    assert [row["key"] for row in result["rows"]] == ["mirror_lock", "divine", "fracturing", "omens", "desecration"]
    assert result["stale"] is False
    assert fracturing["unit"] == "divine" and fracturing["value"] == pytest.approx(8.0)
    assert fracturing["changePct"] == -20.0, "10 divines a day ago, 8 now"
    assert mirror_lock["label"] == "Mirror · Lock" and mirror_lock["unit"] == "divine"
    assert mirror_lock["value"] == pytest.approx(2000) and mirror_lock["changePct"] == 0.0
    mirror, lock = mirror_lock["parts"]
    assert mirror["name"] == "Mirror of Kalandra" and len(mirror["sparkline"]) == 24
    assert lock["name"] == "Hinekora's Lock" and lock["value"] is None and lock["note"] == "no data" and "reason" in lock
    assert "note" not in mirror_lock

    assert divine["value"] == 500 and divine["unit"] == "exalted"
    assert divine["changePct"] == snaps.change_pct(500, 404)
    assert divine["sparkline"][0] == 408 and divine["sparkline"][-1] == 500 and len(divine["sparkline"]) == 24
    week = divine["week"]
    assert len(week) == 42 and week[-1] == 500 and week[-2] == 484, "one point every 4 hours"
    assert week[-7] == 404 and week[:35] == [None] * 35, "26 hours of history fill the last 7 points"
    assert [len(row["week"]) for row in result["rows"]] == [42] * 5
    assert omens["week"][-1] == pytest.approx(15.0)

    assert omens["category"] == "Ritual" and omens["items"] == 3, "Sacred Bloom is not an omen"
    assert omens["value"] == pytest.approx(15.0) and omens["mean"] == pytest.approx(65 / 3, rel=1e-4)
    assert omens["valueDivine"] == pytest.approx(0.03)
    assert omens["changePct"] == -25.0, "median 20 a day ago, 15 now"
    assert [move["name"] for move in omens["movers"]["up"]] == ["Omen of Beta"]
    assert [move["name"] for move in omens["movers"]["down"]] == ["Omen of Gamma"]
    assert omens["movers"]["up"][0]["changePct"] == 100.0
    assert omens["sparkline"][0] == pytest.approx(20.0) and omens["sparkline"][-1] == pytest.approx(15.0)

    assert desecration["value"] is None and desecration["note"] == "no data" and desecration["changePct"] is None
    assert desecration["sparkline"] == [None] * 24 and desecration["movers"] == {"up": [], "down": []}


def test_pulse_without_a_store_has_five_rows_without_data(home):
    result = snaps.pulse(LEAGUE, now=T)
    assert len(result["rows"]) == 5 and result["stale"] is False
    assert all(row["value"] is None and row["note"] == "no data" for row in result["rows"])
    assert not snaps.db_path().exists(), "reading never creates the store"


@pytest.mark.parametrize("asked", [LEAGUE, "Next League"])
def test_pulse_between_leagues_shows_the_last_stored_prices(home, asked):
    """Two days after the last fetch, or for a new league poe.ninja does not price yet, the
    pulse is the one at the last fetch, marked stale, instead of five empty rows."""
    _fill_store()
    later = T + 48 * 3600
    result = snaps.pulse(asked, now=later)
    assert result["stale"] is True and result["league"] == LEAGUE
    assert result["lastFetch"] == economy.utc_stamp(T) and result["generatedAt"] == economy.utc_stamp(later)
    assert result["rows"] == snaps.pulse(LEAGUE, now=T)["rows"]


def test_pulse_falls_back_to_daily_rows_for_the_day_before(home):
    _fill_store(hours=3)
    assert snaps.pulse(LEAGUE, now=T)["rows"][1]["changePct"] is None, "no point a day ago yet"
    with sqlite3.connect(snaps.db_path()) as connection:
        connection.execute(
            "INSERT INTO prices VALUES (?, NULL, ?, 'Currency', 'divine', 'Divine Orb', 400.0, 400.0, NULL, 'daily')",
            (T - 24 * 3600 - 7 * 60, LEAGUE))
    divine = snaps.pulse(LEAGUE, now=T)["rows"][1]
    assert divine["changePct"] == 25.0
    assert divine["week"][35] == 400.0 and divine["week"][34] is None, "the week chart uses the daily point too"


def test_export_csv(home, tmp_path):
    _fill_store(hours=3)
    out = home / "exports" / "divine.csv"
    result = snaps.export_csv("Divine Orb", out, resolution="hourly")
    assert result["rows"] == 3
    rows = list(csv.DictReader(out.open(encoding="utf-8")))
    assert [float(row["value_exalted"]) for row in rows] == [492.0, 496.0, 500.0]
    assert rows[-1]["fetched_at_utc"] == economy.utc_stamp(T) and rows[-1]["value_divine"] == "1.0"
    assert snaps.export_csv("Nothing", home / "none.csv")["rows"] == 0
    with pytest.raises(ValueError):
        snaps.export_csv("Divine Orb", out, resolution="weekly")


def test_cli_snapshots(home, capsys):
    _fill_store(hours=2)
    assert cli.main(["economy", "snapshots", "status"]) == 0
    assert '"hourlyRows"' in capsys.readouterr().out
    out = home / "omen.csv"
    assert cli.main(["economy", "snapshots", "export", "--name", "Omen of Alpha", "--category", "Ritual", "--out", str(out)]) == 0
    assert len(out.read_text(encoding="utf-8").splitlines()) == 3
