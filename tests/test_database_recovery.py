import sqlite3

from poe2agent.companion.server import Companion


def test_corrupt_database_is_preserved_and_rebuilt(tmp_path):
    db = tmp_path / "companion.db"
    broken = b"this is not a SQLite database"
    db.write_bytes(broken)
    log = tmp_path / "Client.txt"
    log.write_text('2026/12/01 12:00:00 1 af [INFO Client 1] Generating level 1 area "G1_1" with seed 42\n')

    companion = Companion(db_path=db, log=log)
    companion.catch_up()

    assert companion.tracker.area == "G1_1"
    assert any(path.read_bytes() == broken for path in tmp_path.glob("companion.db.corrupt-*"))
    assert "rebuilt" in companion.state()["databaseRecovery"]


def test_corrupt_database_restores_latest_good_backup(tmp_path):
    db = tmp_path / "companion.db"
    log = tmp_path / "Client.txt"
    companion = Companion(db_path=db, log=log)
    companion.tracker.set_meta("fixture", "keep")
    companion.tracker.commit()
    companion.catch_up()
    companion.tracker.close()

    db.write_bytes(b"this is not a SQLite database")
    restored = Companion(db_path=db, log=log)
    assert restored.tracker._meta("fixture") == "keep"
    assert "restored" in restored.state()["databaseRecovery"]
