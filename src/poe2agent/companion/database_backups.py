"""SQLite snapshots and recovery for the companion service."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

KEEP_BACKUPS = 5
_CORRUPTION = (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


def _reader(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)


def _check(db: sqlite3.Connection) -> None:
    if db.execute("pragma quick_check").fetchone() != ("ok",):
        raise sqlite3.DatabaseError("database failed SQLite quick_check")


def _copy(source: sqlite3.Connection, target: Path) -> None:
    def progress(status: int, remaining: int, total: int) -> None:
        if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise sqlite3.OperationalError("database is busy during backup")

    with NamedTemporaryFile(dir=target.parent, prefix=f".{target.name}-", delete=False) as file:
        temp = Path(file.name)
    try:
        with closing(sqlite3.connect(temp)) as dest:
            source.backup(dest, pages=128, progress=progress)
            _check(dest)
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)


class DatabaseBackups:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.directory = path.parent / f"{path.name}.backups"
        self._day: date | None = None

    def _backups(self) -> list[Path]:
        return sorted(self.directory.glob("*.db"), key=lambda path: path.stat().st_mtime_ns, reverse=True)

    def _backup(self, source: sqlite3.Connection, name: str) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        _copy(source, self.directory / name)
        for old in self._backups()[KEEP_BACKUPS:]:
            old.unlink(missing_ok=True)

    def prepare(self) -> str | None:
        """Check and back up the existing database before the tracker can change it."""
        if not self.path.is_file():
            return None
        corrupt = False
        try:
            with closing(_reader(self.path)) as source:
                corrupt = source.execute("pragma quick_check").fetchone() != ("ok",)
                if not corrupt:
                    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
                    self._backup(source, f"before-start-{stamp}.db")
        except sqlite3.DatabaseError as exc:
            if getattr(exc, "sqlite_errorcode", 0) & 0xFF not in _CORRUPTION:
                raise
            corrupt = True
        if not corrupt:
            return None

        saved = self.path.with_name(f"{self.path.name}.corrupt-{uuid4().hex}")
        self.path.rename(saved)
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = self.path.with_name(self.path.name + suffix)
            if sidecar.exists():
                sidecar.rename(saved.with_name(saved.name + suffix))
        for backup in self._backups():
            try:
                with closing(_reader(backup)) as source:
                    _check(source)
                    _copy(source, self.path)
            except sqlite3.DatabaseError:
                continue  # try the next older snapshot
            return f"Companion database restored from {backup.name}. The damaged database is saved as {saved.name}."
        return f"Companion database rebuilt from the available game log. The damaged database is saved as {saved.name}."

    def daily(self) -> None:
        day = datetime.now(timezone.utc).date()
        if self._day == day:
            return
        name = f"daily-{day.isoformat()}.db"
        if not (self.directory / name).is_file():
            with closing(_reader(self.path)) as source:
                self._backup(source, name)
        self._day = day
