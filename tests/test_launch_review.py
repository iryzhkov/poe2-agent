import sqlite3
from contextlib import closing

import pytest

from poe2agent import filter_store, paths
from poe2agent.companion import database_backups, trials
from poe2agent.companion.server import Companion
from poe2agent.companion.tracker import Tracker


@pytest.mark.parametrize("startup", [False, True])
@pytest.mark.parametrize("error", [KeyError, sqlite3.IntegrityError])
def test_bad_application_line_does_not_hold_good_zone(tmp_path, monkeypatch, capsys, startup, error):
    log = tmp_path / "Client.txt"
    log.write_text(
        '2026/12/01 12:00:00 1 af [INFO Client 1] Generating level 1 area "G1_1" with seed 42\n'
        '2026/12/01 12:01:00 1 af [INFO Client 1] Generating level 2 area "G1_2" with seed 43\n'
    )
    c = Companion(db_path=tmp_path / "db", log=log)
    original = c._apply_line

    def apply(line):
        changed = original(line)
        if "G1_1" in line:
            raise error("private fixture text")
        return changed

    monkeypatch.setattr(c, "_apply_line", apply)
    if startup:
        c.catch_up()
    else:
        c.poll(inputs=False)
    assert c.tracker.area == "G1_2"
    output = capsys.readouterr().out
    assert output.count("skipped a log line (zone)") == 1
    assert "private fixture text" not in output


def test_restore_io_failure_preserves_original_and_retries(tmp_path, monkeypatch):
    db = tmp_path / "db"
    backups = database_backups.DatabaseBackups(db)
    backups.directory.mkdir()
    with closing(sqlite3.connect(backups.directory / "daily-test.db")) as conn:
        conn.execute("create table kept (value)")
    original = b"broken source"
    db.write_bytes(original)
    wal = db.with_name("db-wal")
    shm = db.with_name("db-shm")
    wal.write_bytes(b"wal evidence")
    shm.write_bytes(b"shm evidence")

    def fail(*args):
        raise sqlite3.OperationalError("database or disk is full")

    with monkeypatch.context() as patch:
        patch.setattr(database_backups, "_copy", fail)
        with pytest.raises(sqlite3.OperationalError, match="disk is full"):
            backups.prepare()
    assert db.read_bytes() == original
    assert shm.read_bytes() == b"shm evidence"
    assert "restored" in backups.prepare()
    assert next(tmp_path.glob("db.corrupt-*-wal")).read_bytes() == b"wal evidence"
    assert next(tmp_path.glob("db.corrupt-*-shm")).read_bytes() == b"shm evidence"


def test_restart_does_not_replace_daily_backups(tmp_path):
    db = tmp_path / "db"
    c = Companion(db_path=db, log=tmp_path / "missing")
    c.catch_up()
    c.tracker.close()
    before = set(c.backups.directory.glob("*.db"))
    for _ in range(6):
        Companion(db_path=db, log=tmp_path / "missing").tracker.close()
    assert set(c.backups.directory.glob("*.db")) == before


def test_direct_tracker_open_backs_up_legacy_schema(tmp_path):
    db = tmp_path / "db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("create table runs (id integer primary key, character text, class text, label text, started real not null, ended real, status text, level integer)")
    Tracker(db).close()
    backup, = database_backups.DatabaseBackups(db).directory.glob("*.db")
    with closing(sqlite3.connect(backup)) as conn:
        assert "partial" not in {row[1] for row in conn.execute("pragma table_info(runs)")}


def test_filter_recovery_keeps_later_edits(tmp_path, monkeypatch):
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path / "home"))
    folder = tmp_path / "game"
    folder.mkdir()
    monkeypatch.setenv("POE2AGENT_FILTER_DIR", str(folder))
    target = folder / "Fixture.filter"
    target.write_bytes(b"Show\n")
    with pytest.raises(SystemExit), filter_store._recover_files([target]):
        filter_store._replace(target, b"Hide\n")
        raise SystemExit
    target.write_bytes(b"Show # hand edit\n")
    filter_store.recover_filter_writes()
    assert target.read_bytes() == b"Show # hand edit\n"
    journal = paths.home() / ".filter-recovery"
    journal.mkdir()
    (journal / "files.json").write_text("")
    filter_store.recover_filter_writes()
    assert not journal.exists()


def test_backfill_does_not_assign_current_league_or_patch(tmp_path, monkeypatch):
    log = tmp_path / "Client.txt"
    log.write_text(
        '2026/12/01 12:00:00 1 af [INFO Client 1] Generating level 28 area "Sanctum_1_Foyer_1" with seed 42\n'
        '2026/12/01 12:01:00 1 af [INFO Client 1] Generating level 27 area "G2_13" with seed 43\n'
    )
    c = Companion(db_path=tmp_path / "db", log=log)
    c.tailer.start_at_end()
    monkeypatch.setattr(trials, "league_version", lambda: ("Fixture Future League", "1.0"))
    c.backfill_trials()
    assert tuple(c.tracker.db.execute("select league, patch from trial_runs").fetchone()) == ("Forbidden Rites", None)
    historical_id = c.tracker.db.execute("select id from trial_runs").fetchone()[0]
    historical = c.trials.get(historical_id)
    assert c.trials._comparable({**historical, "id": historical_id + 1}) == []


def test_database_recovery_message_expires(tmp_path, monkeypatch):
    db = tmp_path / "db"
    db.write_bytes(b"not a database")
    c = Companion(db_path=db, log=tmp_path / "missing")
    assert c.state().get("databaseRecovery")
    original = __import__("time").time
    monkeypatch.setattr("time.time", lambda: original() + 7 * 86400)
    assert not c.state().get("databaseRecovery")


def test_windows_lock_retries_past_ten_seconds(monkeypatch):
    import errno
    from types import SimpleNamespace

    clock = [0]

    def locking(fd, mode, length):
        if clock[0] < 15:
            raise OSError(errno.EACCES, "fixture contention")

    fake_msvcrt = SimpleNamespace(LK_NBLCK=2, locking=locking)
    lock = SimpleNamespace(fileno=lambda: 7)
    monkeypatch.setattr(filter_store.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(filter_store.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + 1))
    filter_store._lock_windows(lock, fake_msvcrt)
    assert clock[0] == 15
    fake_msvcrt.locking = lambda *_: (_ for _ in ()).throw(OSError(errno.EACCES, "still busy"))
    with pytest.raises(filter_store.FilterError, match="Another filter change is running"):
        filter_store._lock_windows(lock, fake_msvcrt)


def test_plan_edit_locks_read_validate_and_save(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from types import SimpleNamespace

    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path))
    plans = filter_store.PlanStore()
    plans.save(filter_store.new_plan("Fixture", "empty"))
    checking = Event()
    release = Event()

    def validate(plan):
        if plan["rules"][0]["name"] == "first":
            checking.set()
            assert release.wait(5)

    compiler = SimpleNamespace(ranges=validate)

    def edit(name):
        return plans.edit("Fixture", [{"op": "add_rule", "rule": {"name": name, "action": "show"}}], compiler)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(edit, "first")
        try:
            assert checking.wait(5)
            second = pool.submit(edit, "second")
        finally:
            release.set()
        first.result()
        second.result()
    assert [rule["name"] for rule in plans.get("Fixture")["rules"]] == ["first", "second"]


def test_filter_recovery_does_not_recreate_missing_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path / "home"))
    game = tmp_path / "game"
    game.mkdir()
    target = game / "Fixture.filter"
    target.write_bytes(b"Show\n")
    with pytest.raises(SystemExit), filter_store._recover_files([target]):
        filter_store._replace(target, b"Hide\n")
        raise SystemExit
    game.rename(tmp_path / "moved")
    filter_store.recover_filter_writes()
    assert not game.exists()


def test_missing_database_with_quarantine_resumes_restore(tmp_path):
    db = tmp_path / "db"
    backups = database_backups.DatabaseBackups(db)
    backups.directory.mkdir()
    with closing(sqlite3.connect(backups.directory / "daily-test.db")) as conn:
        conn.execute("create table kept (value)")
    damaged = tmp_path / "db.corrupt-fixture"
    damaged.write_bytes(b"broken source")

    assert "restored" in backups.prepare()
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("select count(*) from kept").fetchone()[0] == 0
    assert damaged.read_bytes() == b"broken source"
