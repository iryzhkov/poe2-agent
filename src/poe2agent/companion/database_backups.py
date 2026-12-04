"""SQLite snapshots and recovery for the companion service."""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from uuid import uuid4

KEEP_BACKUPS = 5
_CORRUPTION = (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)
_SIDECARS = ("-wal", "-shm", "-journal")


class FailedQuickCheck(sqlite3.DatabaseError):
    pass


def _corrupt(exc: sqlite3.DatabaseError) -> bool:
    return isinstance(exc, FailedQuickCheck) or getattr(exc, "sqlite_errorcode", 0) & 0xFF in _CORRUPTION


def _reader(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)


def _check(db: sqlite3.Connection) -> None:
    if db.execute("pragma quick_check").fetchone()[0] != "ok":
        raise FailedQuickCheck("database failed SQLite quick_check")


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

    def _backups(self, pattern: str = "*.db") -> list[Path]:
        return sorted(self.directory.glob(pattern), key=lambda path: path.stat().st_mtime_ns, reverse=True)

    def _backup(self, source: sqlite3.Connection, name: str, pattern: str) -> None:
        target = self.directory / name
        if target.is_file():
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        _copy(source, target)
        for old in self._backups(pattern)[KEEP_BACKUPS:]:
            old.unlink(missing_ok=True)

    def before_change(self, version: str) -> None:
        key = hashlib.sha256(version.encode()).hexdigest()[:20]
        if not (self.directory / f"before-{key}.db").is_file():
            with closing(_reader(self.path)) as source:
                self._backup(source, f"before-{key}.db", "before-*.db")

    def prepare(self) -> str | None:
        """Restore a corrupt database without opening or changing its original sidecars."""
        family = [self.path, *(self.path.with_name(self.path.name + suffix) for suffix in _SIDECARS)]
        existing = [path for path in family if path.is_file()]
        if self.path.is_file():
            try:
                if len(existing) == 1:
                    # Immutable opens never create or rewrite WAL sidecars.
                    with closing(sqlite3.connect(self.path.resolve().as_uri() + "?immutable=1", uri=True)) as db:
                        _check(db)
                else:
                    with TemporaryDirectory(dir=self.path.parent, prefix=".db-check-") as folder:
                        snapshot = Path(folder)
                        source_files = [path for path in existing if not path.name.endswith("-shm")]
                        stamps = [path.stat() for path in source_files]
                        for path in source_files:
                            shutil.copyfile(path, snapshot / path.name)
                        for path, before in zip(source_files, stamps):
                            after = path.stat()
                            if (after.st_ino, after.st_size, after.st_mtime_ns) != (before.st_ino, before.st_size, before.st_mtime_ns):
                                raise sqlite3.OperationalError("database changed during the recovery check")
                        with closing(sqlite3.connect(snapshot / self.path.name)) as db:
                            _check(db)
                return None
            except sqlite3.DatabaseError as exc:
                if not _corrupt(exc):
                    raise
        elif not (self._backups() and any(self.path.parent.glob(f"{self.path.name}.corrupt-*"))):
            return None

        saved = self.path.with_name(f"{self.path.name}.corrupt-{uuid4().hex}")
        kept = saved
        if not self.path.is_file():
            quarantined = self.path.parent.glob(f"{self.path.name}.corrupt-*")
            kept = next((path for path in quarantined if not path.name.endswith(_SIDECARS)), saved)
        with TemporaryDirectory(dir=self.path.parent, prefix=".db-restore-") as folder:
            replacement = Path(folder) / self.path.name
            restored_from = None
            for backup in self._backups():
                with closing(_reader(backup)) as source:
                    try:
                        _check(source)
                    except sqlite3.DatabaseError as exc:
                        if _corrupt(exc):
                            continue
                        raise
                    _copy(source, replacement)
                restored_from = backup.name
                break
            if restored_from is None:
                with closing(sqlite3.connect(replacement)) as empty:
                    empty.execute("pragma user_version=0")
                    _check(empty)

            moved: list[tuple[Path, Path]] = []
            try:
                # Keep the main file until its replacement is fully checked.
                for original in reversed(existing):
                    destination = saved.with_name(saved.name + original.name[len(self.path.name):])
                    original.rename(destination)
                    moved.append((original, destination))
                replacement.replace(self.path)
            except OSError:
                for original, destination in reversed(moved):
                    destination.rename(original)
                raise

        if restored_from:
            return f"Companion database restored from {restored_from}. The damaged database is saved as {kept.name}."
        return f"Companion database rebuilt from the available game log. The damaged database is saved as {kept.name}."

    def daily(self) -> None:
        day = datetime.now(timezone.utc).date()
        if self._day == day:
            return
        name = f"daily-{day.isoformat()}.db"
        if not (self.directory / name).is_file():
            with closing(_reader(self.path)) as source:
                self._backup(source, name, "daily-*.db")
        self._day = day
