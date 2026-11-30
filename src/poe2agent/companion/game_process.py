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
            for name in ("comm", "cmdline"):
                try:
                    args = (entry / name).read_bytes().lower().split(b"\0")
                except FileNotFoundError:
                    continue
                except OSError:
                    unreadable = True
                    continue
                # Wine may carry the Windows executable as an argument. Ignore directory names.
                if any(b"pathofexile" in arg.replace(b"\\", b"/").rsplit(b"/", 1)[-1] for arg in args):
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
