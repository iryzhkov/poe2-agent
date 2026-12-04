from poe2agent.companion.logwatch import LogTailer


def test_log_replaced_with_already_read_prefix(tmp_path):
    log = tmp_path / "Client.txt"
    log.write_bytes(b"zone first\ncharacter slain\n")
    tailer = LogTailer(log)
    assert list(tailer.read()) == ["zone first", "character slain"]
    replacement = tmp_path / "replacement"
    replacement.write_bytes(log.read_bytes() + b"zone next\n")
    replacement.replace(log)

    assert list(tailer.read()) == ["zone next"]


def test_log_truncated_and_regrown_between_polls(tmp_path):
    log = tmp_path / "Client.txt"
    log.write_bytes(b"zone first\n")
    tailer = LogTailer(log)
    assert list(tailer.read()) == ["zone first"]
    log.write_bytes(b"zone second\nloading screen\n")

    assert list(tailer.read()) == ["zone second", "loading screen"]


def test_log_recreated_after_a_missing_poll(tmp_path):
    log = tmp_path / "Client.txt"
    log.write_bytes(b"zone first\n")
    tailer = LogTailer(log)
    assert list(tailer.read()) == ["zone first"]
    log.unlink()
    assert list(tailer.read()) == []
    log.write_bytes(b"zone second\nloading screen\n")

    assert list(tailer.read()) == ["zone second", "loading screen"]


def test_companion_resumes_replaced_log_without_recounting_a_death(tmp_path):
    from poe2agent.companion.server import Companion

    db = tmp_path / "companion.db"
    log = tmp_path / "Client.txt"
    prefix = (
        b'2026/12/01 12:00:00 1 af [INFO Client 1] Generating level 1 area "G1_1" with seed 42\n'
        b'2026/12/01 12:00:01 1 af [INFO Client 1] : FixtureHero has been slain.\n'
    )
    log.write_bytes(prefix)
    companion = Companion(db_path=db, log=log)
    companion.catch_up()
    companion.tracker.close()
    replacement = tmp_path / "replacement"
    replacement.write_bytes(prefix + (
        b'2026/12/01 12:02:00 1 af [INFO Client 1] Generating level 3 area "G1_2" with seed 43\n'
    ))
    replacement.replace(log)

    restarted = Companion(db_path=db, log=log)
    restarted.catch_up()
    assert restarted.tracker.area == "G1_2"
    assert restarted.tracker.db.execute("select count(*) from deaths").fetchone()[0] == 1
