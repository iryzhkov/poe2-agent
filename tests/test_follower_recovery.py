import sqlite3

import pytest

from poe2agent.companion.server import Companion


@pytest.mark.parametrize("message", ["database or disk is full", "database is locked"])
def test_follower_retries_failed_commit(tmp_path, monkeypatch, message):
    log = tmp_path / "Client.txt"
    companion = Companion(db_path=tmp_path / "companion.db", log=log)
    log.write_text('2026/12/01 12:00:00 1 af [INFO Client 1] Generating level 1 area "G1_1" with seed 42\n')
    commit = companion.tracker.commit

    def fail():
        raise sqlite3.OperationalError(message)

    monkeypatch.setattr(companion.tracker, "commit", fail)
    with pytest.raises(sqlite3.OperationalError, match=message):
        companion.poll(inputs=False, live=False)
    assert not companion.tracker.db.in_transaction
    assert companion.tracker.area is None
    assert not companion.tailer.offset

    monkeypatch.setattr(companion.tracker, "commit", commit)
    companion.poll(inputs=False, live=False)
    assert companion.tracker.area == "G1_1"
    assert int(companion.tracker._meta("log_offset")) == log.stat().st_size


@pytest.mark.parametrize("error", [sqlite3.OperationalError, OSError])
def test_follower_retries_environment_failure_in_line(tmp_path, monkeypatch, error):
    log = tmp_path / "Client.txt"
    companion = Companion(db_path=tmp_path / "companion.db", log=log)
    log.write_text('2026/12/01 12:00:00 1 af [INFO Client 1] Generating level 1 area "G1_1" with seed 42\n')
    apply = companion._apply_line

    def fail(line):
        apply(line)
        raise error("injected line failure")

    monkeypatch.setattr(companion, "_apply_line", fail)
    with pytest.raises(error, match="injected line failure"):
        companion.poll(inputs=False, live=False)

    monkeypatch.setattr(companion, "_apply_line", apply)
    companion.poll(inputs=False, live=False)
    assert companion.tracker.area == "G1_1"


def test_loading_without_readable_zones_warns_until_zone_returns(tmp_path):
    log = tmp_path / "Client.txt"
    companion = Companion(db_path=tmp_path / "companion.db", log=log)
    log.write_text(
        '2026/12/01 12:00:00 1 af [INFO Client 1] [LOADING SCREEN] (Fixture) Duration = 1.0 seconds\n'
        '2026/12/01 12:00:30 1 af [INFO Client 1] [LOADING SCREEN] (Fixture) Duration = 1.0 seconds\n'
        '2026/12/01 12:01:00 1 af [INFO Client 1] [LOADING SCREEN] (Fixture) Duration = 1.0 seconds\n'
    )
    companion.poll(inputs=False, live=False)
    assert companion.state()["game"]["logWarning"] == "The game log changed: zones are not being read"

    with log.open("a") as handle:
        handle.write('2026/12/01 12:01:30 1 af [INFO Client 1] Generating level 1 area "G1_1" with seed 42\n')
    companion.poll(inputs=False, live=False)
    assert not companion.state()["game"].get("logWarning")


def test_trials_backfilled_from_saved_prefix_without_doubling_active_attempt(tmp_path):
    db = tmp_path / "companion.db"
    log = tmp_path / "Client.txt"
    companion = Companion(db_path=db, log=log)
    log.write_text(
        '2026/12/01 12:00:00 1 af [INFO Client 1] Generating level 28 area "Sanctum_1_Foyer_1" with seed 42\n'
        '2026/12/01 12:01:00 1 af [INFO Client 1] Generating level 27 area "G2_13" with seed 43\n'
        '2026/12/01 12:02:00 1 af [INFO Client 1] Generating level 38 area "G3_10" with seed 44\n'
    )
    companion.poll(inputs=False, live=False)
    # Simulate a database that followed the first trial before trial tracking was available.
    companion.tracker.db.execute("delete from trial_runs where outcome != 'active'")
    companion.tracker.commit()
    companion.tracker.close()

    restarted = Companion(db_path=db, log=log)
    restarted.catch_up()
    restarted.catch_up()
    rows = restarted.tracker.db.execute("select kind, outcome from trial_runs order by started")
    assert [tuple(row) for row in rows] == [("sekhema", "abandoned"), ("chaos", "active")]
