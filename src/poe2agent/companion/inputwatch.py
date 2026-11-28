"""When the player last touched a controller, read from the kernel's input devices.

The companion uses this to notice a player who has walked away: no button or stick for a few
minutes counts as AFK even before the game says so. Only gamepads are watched (devices that have
the south face button), which leaves out keyboards, mice, racing wheels and a controller's own
motion sensor and touchpad. Only devices the user can already read are opened, read-only.

Nothing about the input is kept except the time of the last one: not the button, not the value.
"""

from __future__ import annotations

import os
import re
import struct
import time
from pathlib import Path
from typing import Callable

try:
    import fcntl
except ImportError:  # Windows has no evdev devices and no fcntl: no controller is ever found there
    fcntl = None  # type: ignore[assignment]

EVENT = struct.Struct("llHHi")  # struct input_event: time (two longs), type, code, value
EV_KEY, EV_ABS = 1, 3
BTN_GAMEPAD = 0x130  # BTN_SOUTH: the A or cross button
RESCAN_SECONDS = 30  # how often to look for controllers that were connected or removed
STICK_FRACTION = 0.15  # a stick or trigger must travel this much of its range to count, so drift does not
DEFAULT_AXIS_RANGE = 255
MAX_READS = 16  # per device and poll; a controller cannot hold the loop
_LONG_HEX = struct.calcsize("l") * 2


def is_gamepad(sysfs: Path, name: str) -> bool:
    """Whether an input device reports the gamepad face button, from its key capability bitmap."""
    try:
        words = (sysfs / name / "device" / "capabilities" / "key").read_text().split()
    except OSError:
        return False
    try:
        # The kernel prints the bitmap as hexadecimal machine words, most significant first.
        bits = int("".join(word.rjust(_LONG_HEX, "0") for word in words) or "0", 16)
    except ValueError:
        return False
    return bool(bits >> BTN_GAMEPAD & 1)


def _axis_info(fd: int, code: int) -> tuple[int, int]:
    """An axis's current value and range, asked from the device (EVIOCGABS)."""
    request = (2 << 30) | (24 << 16) | (ord("E") << 8) | (0x40 + code)
    try:
        value, low, high, *_rest = struct.unpack("6i", fcntl.ioctl(fd, request, bytes(24)))
    except OSError:
        return 0, DEFAULT_AXIS_RANGE
    return value, (high - low) or DEFAULT_AXIS_RANGE


class ControllerWatch:
    """Remembers the time of the last gamepad input. poll() is cheap and never blocks."""

    def __init__(
        self,
        directory: Path = Path("/dev/input"),
        sysfs: Path = Path("/sys/class/input"),
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.directory = directory
        self.sysfs = sysfs
        self.clock = clock
        self.devices: dict[str, int] = {}
        self.last_input: float | None = None
        self._axes: dict[tuple[int, int], tuple[int, float]] = {}
        self._scanned: float | None = None

    def poll(self) -> float | None:
        """The time of the last controller input, or None while no readable controller is connected."""
        now = self.clock()
        if self._scanned is None or now - self._scanned >= RESCAN_SECONDS:
            self._scan(now)
        for name, fd in list(self.devices.items()):
            try:
                if self._drain(fd):
                    self.last_input = now
            except OSError:
                self._drop(name)  # unplugged or switched off
        return self.last_input if self.devices else None

    def close(self) -> None:
        for name in list(self.devices):
            self._drop(name)

    def _scan(self, now: float) -> None:
        self._scanned = now
        try:
            present = {name for name in os.listdir(self.directory) if re.fullmatch(r"event\d+", name)} if fcntl else set()
        except OSError:
            present = set()
        for name in set(self.devices) - present:
            self._drop(name)
        for name in sorted(present - set(self.devices)):
            path = self.directory / name
            if not is_gamepad(self.sysfs, name) or not os.access(path, os.R_OK):
                continue
            try:
                self.devices[name] = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError:
                continue
            self.last_input = now  # connecting a controller is something the player did

    def _drop(self, name: str) -> None:
        fd = self.devices.pop(name, None)
        if fd is None:
            return
        self._axes = {key: value for key, value in self._axes.items() if key[0] != fd}
        try:
            os.close(fd)
        except OSError:
            pass

    def _drain(self, fd: int) -> bool:
        """Read what the device has queued; True when any of it was a press or a real stick movement."""
        touched = False
        for _ in range(MAX_READS):
            try:
                data = os.read(fd, EVENT.size * 64)
            except BlockingIOError:
                break
            if not data:
                break
            for offset in range(0, len(data) - EVENT.size + 1, EVENT.size):
                _seconds, _micros, kind, code, value = EVENT.unpack_from(data, offset)
                if kind == EV_KEY or (kind == EV_ABS and self._axis_moved(fd, code, value)):
                    touched = True
        return touched

    def _axis_moved(self, fd: int, code: int, value: int) -> bool:
        known = self._axes.get((fd, code))
        if known is None:
            start, span = _axis_info(fd, code)
            known = (start, max(span * STICK_FRACTION, 0.5))
        resting, threshold = known
        moved = abs(value - resting) > threshold
        self._axes[(fd, code)] = (value if moved else resting, threshold)
        return moved
