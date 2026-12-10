"""Level-tiered search strings for the English PoE2 vendor and stash UI.

Profiles ship in data/vendor_profiles.yaml; the settings file can add its own under
[vendor.profiles] and choose one with vendor.profile (see settings.py).
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import warnings
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from pathlib import Path

import yaml

from . import settings

# The profile used when neither a command nor the settings choose one (settings key vendor.profile).
DEFAULT_PROFILE = "sorceress-campaign"
SEARCH_LIMIT = 250
# Bloodthirsty increased physical damage and Gleaming added physical damage
# are the first high physical tiers in the RePoE weapon pools.
PHYSICAL_AFFIX_MIN_LEVEL = 46
# The campaign town search shows increased Spell Damage only in Act 1. Act 2 starts at Vastiri
# Outskirts, area level 16, and the search knows only the character level, so a character of
# this level or higher counts as past Act 1. From there only spell and minion levels stay.
CAMPAIGN_SPELL_DAMAGE_BEFORE = 16
# The largest value a placeholder's line can show, so a minimum needs no alternative for longer
# numbers. Movement speed rolls at most 35% on boots (tests/test_vendor_targets.py checks the data).
MAXIMUMS = {"movement": 99}
PROC_ROOT = Path("/proc")
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class VendorSearch:
    regex: str
    min_level: int
    max_level: int | None

    @property
    def band(self) -> str:
        return f"{self.min_level}–{self.max_level}" if self.max_level else f"{self.min_level}+"


@cache
def shipped_profiles() -> dict:
    return yaml.safe_load(
        files("poe2agent").joinpath("data", "vendor_profiles.yaml").read_text(encoding="utf-8")
    )


def profiles() -> dict:
    """The shipped profiles with the settings file's profiles over them."""
    return {**shipped_profiles(), **settings.current().vendor_profiles}


def _digit_range(first: int, last: int) -> str:
    if first == last:
        return str(first)
    if last - first == 1:
        return f"[{first}{last}]"
    return r"\d" if (first, last) == (0, 9) else rf"[{first}-{last}]"


def _at_least(minimum: int, maximum: int = 999) -> str:
    """Match canonical, unpadded integers from minimum through the largest number with as many
    digits as maximum (999 by default; 99 for a stat that never reaches 100).

    Walk the cutoff's digits from right to left. For each position, keep the
    preceding digits, admit a larger digit here, and allow any remaining digits.
    """
    widest = len(str(maximum))
    if not 1 <= minimum <= 10 ** widest - 1:
        raise ValueError(f"Vendor minimum must be between 1 and {10 ** widest - 1}, got {minimum}")
    if minimum == 1:
        return r"[1-9]" + r"\d?" * (widest - 1)
    if minimum == 10:
        return r"[1-9]\d" + r"\d?" * (widest - 2)
    digits = str(minimum)
    # Trailing zeroes already allow any digit at those positions.
    prefix = digits.rstrip("0")
    alternatives = []
    for index in range(len(prefix) - 1, -1, -1):
        first = int(prefix[index]) + (index != len(prefix) - 1)
        if first <= 9:
            alternatives.append(
                prefix[:index] + _digit_range(first, 9) + r"\d" * (len(digits) - index - 1)
            )
    for width in range(len(digits) + 1, widest + 1):
        alternatives.append(r"[1-9]" + r"\d" * (width - 1))
    return "(" + "|".join(alternatives) + ")" if len(alternatives) > 1 else alternatives[0]


def band_for(level: int, profile: str | None = None) -> tuple[str, dict, dict, int | None]:
    """(profile name, profile, band, last level of the band or None) for a character level; profile
    defaults to the settings' vendor.profile."""
    if level < 1:
        raise ValueError("Character level must be at least 1")
    name = str(profile or settings.get("vendor.profile"))
    config = profiles().get(name)
    if config is None:
        raise ValueError(f"Unknown vendor profile: {name}")
    upper = None
    for band in reversed(config["bands"]):
        if level >= band["level"]:
            return name, config, band, upper
        upper = band["level"] - 1
    raise ValueError(f"No vendor band for level {level} in {name}")


def vendor_search(level: int, profile: str | None = None) -> VendorSearch:
    """The search for a character level; profile defaults to the settings' vendor.profile."""
    profile, config, band, upper = band_for(level, profile)
    return compile_band(profile, config, band["level"], upper)


def spell_skill_pattern(minimum: int, element: str = r"(\w+ )?") -> str:
    return rf"\+{_at_least(minimum, 99)} to level of all {element}spell skills$"


def campaign_search(level: int, families: frozenset[str], profile: str | None = None,
                    *, spell_minimum: int = 0) -> VendorSearch:
    """The vendor text search corresponding to a campaign loot profile.

    Every kind of + skill levels matches whatever the profile's weapons are. spell_minimum only
    raises the roll that spell levels need. In Act 1 (below CAMPAIGN_SPELL_DAMAGE_BEFORE) spell
    weapons also show any increased Spell Damage roll; after it only the skill levels stay. Spirit
    is left out, the player judges it by eye.
    """
    _, _, band, upper = band_for(level, profile)
    terms = [r"\b(ring|amulet)\b", "veridical chain", "abyssal signet", "increased movement"]
    if spell_minimum:
        # Attack, Mark, Melee, Minion and Projectile: one word before Skills, unlike the spell lines.
        # Spell levels golfed for room: in the item text the short form adds only the corrupted
        # spell skill gem level line.
        terms += [rf"\+{_at_least(spell_minimum, 99)} to.*spell s", r"f all [amp]\w+ skills"]
    else:
        terms.append("to level of all")
    if "spell" in families and level < CAMPAIGN_SPELL_DAMAGE_BEFORE:
        # "#% increased Spell Damage", alone or with mana. In the item text only "...on Hit with Spell
        # Damage" and "Triggered Spells deal #% increased Spell Damage" also end this way, not
        # "Critical Spell Damage Bonus" or "Spell Physical Damage".
        terms.append("ll damage$")
    if "attack" in families:
        # Vendor text exposes the roll, not the affix name. Added damage floors
        # overlap across tiers and classes, so use the lowest accepted upper roll.
        terms += [rf"\b{_at_least(110)}% increased phys",
                  rf"to {_at_least(18, 199)} physical damage"]
    regex = '"' + "|".join(terms) + '"'
    if len(regex) > SEARCH_LIMIT:
        raise ValueError(f"Campaign vendor search exceeds {SEARCH_LIMIT} characters")
    return VendorSearch(regex, band["level"], upper)


def compile_band(profile: str, config: dict, start: int, upper: int | None) -> VendorSearch:
    """The search for the profile's band that starts at level start. KeyError names a placeholder
    the patterns use and the band does not set; ValueError says the search is too long."""
    return _compile_search(profile, json.dumps(config, sort_keys=True), start, upper)


def band_values(band: dict) -> dict[str, str]:
    """A band's placeholder values: numbers are minimum values (up to the placeholder's MAXIMUMS
    entry); text is inserted as written (for band-specific alternatives)."""
    return {name: value if isinstance(value, str) else _at_least(value, MAXIMUMS.get(name, 999))
            for name, value in band.items() if name != "level"}


@cache
def _compile_search(profile: str, config_json: str, start: int, upper: int | None) -> VendorSearch:
    config = json.loads(config_json)
    band = next(band for band in config["bands"] if band["level"] == start)
    ranges = band_values(band)
    terms = ["|".join(pattern.format_map(ranges) for pattern in config["patterns"]),
             *(gate.format_map(ranges) for gate in config.get("gates", ()))]
    regex = " ".join(f'"{term}"' for term in terms)
    if len(regex) > SEARCH_LIMIT:
        raise ValueError(f"Vendor profile {profile}, level {start}: {len(regex)} characters exceeds {SEARCH_LIMIT}")
    return VendorSearch(regex, start, upper)


def _game_display() -> str | None:
    """Use the newest Path of Exile process with a local X display."""
    candidates: list[tuple[int, int, str]] = []
    try:
        processes = list(PROC_ROOT.iterdir())
    except OSError:
        return None
    for process in processes:
        if not process.name.isdecimal():
            continue
        try:
            args = (process / "cmdline").read_bytes().lower().split(b"\0")
            if not any(
                re.fullmatch(rb"pathofexile(?:[a-z0-9_-]*\.exe)?", re.split(rb"[/\\]", arg.strip(b'"'))[-1])
                for arg in args
            ):
                continue
            # The command name in stat can contain spaces and parentheses.
            # Start time is field 22, counted from the PID in field 1.
            start = int((process / "stat").read_bytes().rsplit(b")", 1)[1].split()[19])
            for entry in (process / "environ").read_bytes().split(b"\0"):
                if re.fullmatch(rb"DISPLAY=(unix/|unix)?:\d+(\.\d+)?", entry):
                    candidates.append((start, int(process.name), entry[8:].decode("ascii")))
                    break
        except (OSError, ValueError, IndexError):
            continue  # process exited, access denied, or stat was incomplete
    return max(candidates)[2] if candidates else None


def read_game_clipboard() -> str:
    display = _game_display()
    if display is None:
        raise ValueError("No Path of Exile process with a local X display")
    try:
        return subprocess.run(
            ["xclip", "-selection", "clipboard", "-out"],
            env={**os.environ, "DISPLAY": display}, capture_output=True,
            text=True, timeout=2, check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Could not read the game clipboard with xclip") from exc


def _copy_to_game(text: str) -> None:
    display = _game_display()
    if display is None:
        logger.debug("No Path of Exile process with a local X display")
        return
    try:
        # xclip forks a clipboard owner by default. Open a new session and
        # discard output so the owner can outlive the caller and its streams.
        subprocess.run(
            ["xclip", "-selection", "clipboard"],
            input=text,
            text=True,
            env={**os.environ, "DISPLAY": display},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            timeout=1,
            check=True,
        )
    except FileNotFoundError:
        logger.debug("xclip is unavailable, skipping the game clipboard")
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("Could not set the game clipboard on %s: %s", display, exc)


def copy_to_clipboard(text: str) -> str | None:
    """Copy to Wayland and the game's X clipboard. Return any Wayland error."""
    if not sys.platform.startswith("linux"):
        # Windows and macOS clipboard backends come later; until then the text is only printed.
        return "Copying to the clipboard is only supported on Linux for now"
    error = _copy_to_wayland(text)
    _copy_to_game(text)
    return error


def _copy_to_wayland(text: str) -> str | None:
    env = os.environ.copy()
    env["XDG_RUNTIME_DIR"] = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    if not env.get("WAYLAND_DISPLAY"):
        runtime = Path(env["XDG_RUNTIME_DIR"])
        try:
            sockets = [
                path.name
                for path in runtime.glob("wayland-*")
                if re.fullmatch(r"wayland-\d+", path.name) and path.is_socket()
            ]
        except OSError:
            sockets = []
        if not sockets:
            return f"No Wayland display socket found in {runtime}"
        env["WAYLAND_DISPLAY"] = min(sockets, key=lambda name: int(name.split("-")[1]))
    try:
        subprocess.run(
            ["wl-copy", "--type", "text/plain"],
            input=text,
            text=True,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=1,
            check=True,
        )
    except FileNotFoundError:
        return "wl-copy is unavailable. Install wl-clipboard to copy to Wayland."
    except subprocess.TimeoutExpired:
        return "wl-copy timed out"
    except subprocess.CalledProcessError as exc:
        return f"wl-copy failed for {env['WAYLAND_DISPLAY']} (exit {exc.returncode})"
    except OSError as exc:
        return f"Could not run wl-copy: {exc}"
    return None


def vendor_regex(level: int, profile: str | None = None, copy: bool = False) -> str:
    """Return the quoted search string, optionally copying it to the desktop and game clipboards."""
    regex = vendor_search(level, profile).regex
    if copy and (error := copy_to_clipboard(regex)):
        warnings.warn(error, RuntimeWarning, stacklevel=2)
    return regex
