"""A small cross-platform exclusive file lock.

On Linux and macOS it is fcntl.flock, as before. Windows has no fcntl, so there it locks the first byte
of the lock file with msvcrt.locking. Either way a lock that cannot be taken without waiting raises
BlockingIOError when blocking is false, which is what the callers already catch.
"""

from __future__ import annotations

import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Iterator

if os.name == "nt":  # pragma: no cover - exercised on the Windows CI runner
    import msvcrt

    def _acquire(handle: IO[str], blocking: bool) -> None:
        handle.seek(0)
        while True:
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if not blocking:
                    raise BlockingIOError("the lock is held by another process") from None
                time.sleep(0.05)

    def _release(handle: IO[str]) -> None:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass

else:
    import fcntl

    def _acquire(handle: IO[str], blocking: bool) -> None:
        fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))

    def _release(handle: IO[str]) -> None:
        # Closing the file releases a flock; nothing to do before that.
        pass


@contextmanager
def file_lock(path: Path, blocking: bool = True) -> Iterator[IO[str]]:
    """Hold an exclusive lock on path (created if missing) for the duration of the block. Yields the
    open lock file, whose descriptor a child process may inherit to keep the lock (POSIX only)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as handle:
        _acquire(handle, blocking)
        try:
            yield handle
        finally:
            _release(handle)
