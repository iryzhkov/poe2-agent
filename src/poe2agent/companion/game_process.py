"""Read-only detection of the local Path of Exile client."""

import sys
from pathlib import Path
from time import monotonic


def scan_game_process(proc_root: Path) -> bool | None:
    """Return None if procfs cannot be inspected reliably."""
    unreadable = False
    try:
        for entry in proc_root.iterdir():
            if not entry.name.isdecimal():
                continue
            comm_unreadable = False
            try:
                if (entry / "comm").read_bytes().lower().startswith(b"pathofexile"):
                    return True
            except (FileNotFoundError, ProcessLookupError):
                continue
            except OSError:
                comm_unreadable = True
            try:
                args = (entry / "cmdline").read_bytes().lower().split(b"\0")
            except (FileNotFoundError, ProcessLookupError):
                continue
            except OSError:
                unreadable = True
                continue
            unreadable |= comm_unreadable
            executable, *arguments = (arg.replace(b"\\", b"/").rsplit(b"/", 1)[-1] for arg in args)
            if executable.startswith(b"pathofexile"):
                return True
            # Wine can pass the Windows executable as a separate argument.
            if any(arg.startswith(b"pathofexile") and arg.endswith(b".exe") for arg in arguments):
                return True
    except OSError:
        return None
    return None if unreadable else False


class GameProcess:
    def __init__(self, proc_root: Path = Path("/proc")) -> None:
        self.proc_root = proc_root
        self._checked_at = float("-inf")
        self._running: bool | None = None

    def running(self) -> bool | None:
        if sys.platform != "linux":
            return None
        now = monotonic()
        if now - self._checked_at >= 3:
            self._running = scan_game_process(self.proc_root)
            self._checked_at = now
        return self._running
