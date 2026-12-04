"""Reading Path of Exile 2's Client.txt log as a stream of game events.

The game appends a line for every zone it generates (with the zone id, area level and seed), every
loading screen, level-up, death, passive point and every line an NPC or boss speaks. Player chat
is also in the log; it is recognised and dropped here so it is never stored or shown.

Each start of the game writes a "***** LOG FILE OPENING *****" line, read as a game_start event.

The tailer polls the file for new bytes, which costs almost nothing while the game runs, and
handles the file being truncated or replaced.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, Iterator

# Which Client.txt to follow is decided by paths.client_log (settings, then detection).

LOG_FORMAT_WARNING = "The game log changed: zones are not being read"
UNMATCHED_LOADING_LIMIT = 3

_PREFIX = re.compile(r"^(\d{4})/(\d\d)/(\d\d) (\d\d):(\d\d):(\d\d) \d+ \w+ \[(\w+) Client \d+\] (.*)$")
_ZONE = re.compile(r'^Generating level (\d+) area "([^"]+)" with seed (\d+)')
_LOADING = re.compile(r"^\[LOADING SCREEN\] \((.*)\) Duration = ([\d.]+) seconds")
_LEVEL = re.compile(r"^: (.+) \(([\w -]+)\) is now level (\d+)$")
_SLAIN = re.compile(r"^: (.+) has been slain\.$")
_JOINED = re.compile(r"^: (.+) has joined the area\.$")  # written for other players only
# ": AFK mode is now ON. Autoreply ...": the reply the player set follows the flag.
_AFK = re.compile(r"^: AFK mode is now (ON|OFF)\b")
_PASSIVE = re.compile(r"^Successfully (allocated|unallocated) passive skill id: ([^,]+), name: (.+)$")
# "... Result: false. Hash: 1b46. Type: Normal. Message: why the game refused it"
_FILTER = re.compile(r"^\[Item Filter\] Finished reloading (?:online filter )?(.+?)\. Result: (\w+)"
                     r"(?:.*?\. Type: (.*?)\. Message: ?(.*))?")
# The first line the game writes each time it starts; it has no "[INFO Client]" part.
_OPENING = re.compile(r"^(\d{4})/(\d\d)/(\d\d) (\d\d):(\d\d):(\d\d) \*+ LOG FILE OPENING \*+\s*$")
_SPEAKER = re.compile(r"^([A-Z][^:#@$&%\[\]]{1,60}?): (.+)$")
# The Wounded Man's first words on The Riverbank, heard once per character, when it wakes on the
# shore: the earliest sign in the log that a new character is playing (its name only appears at
# its first level-up).
NEW_CHARACTER_LINE = "Wounded Man: By the First Ones! You're alive!"
# Character creation asks for a name; with a controller the game opens its virtual keyboard titled
# 'Name' and logs it. It comes before the new character's first zone, so a run can start on entry.
NAMING_LINE = re.compile(r"OpenVirtualKeyboard called with .*title 'Name'")
# Permanent rewards the game announces: quest passive points ("You have received 2 Passive Skill
# Points.", and the same for weapon set points), and buffs ("Hero has received +30 to
# [Spirit|Spirit]."), whose words carry markup: [Tag|Shown words] or [Words]. The Trial of Chaos
# says its reward in the Trialmaster's voice.
_POINTS = re.compile(r"^: You have received (\d+) (Weapon Set )?Passive Skill Points?\.$")
_RECEIVED = re.compile(r"^: (\w+) has received (.+?)\.?$")
# A picked buff that can be changed later (the Goddess of Justice's flask recovery, the Seven Pillars'
# boons) is announced as lost when it is swapped: "Hero has lost 30% increased Life Recovery from
# [Flask|Flasks]." It is kept as a reward row with lost set, so the pick on the page follows the swap.
_LOST = re.compile(r"^: (\w+) has lost (.+?)\.?$")
_MARKUP = re.compile(r"\[(?:[^\]|]*\|)?([^\]]*)\]")
TRIAL_REWARD_LINE = "The Trialmaster: Your merits are not without reward"
# What a received buff is, for matching it to a permanent upgrade: (pattern, kind). The first match
# wins. Buffs known to be picked from a choice (Stun Threshold, Charm Effect Duration, Rakiata's
# armour and deflection, the Seven Pillars' boons) are "boon"; anything else is "other", a reward the
# companion does not recognise, which the page lists rather than drops.
_REWARD_KINDS = (
    (re.compile(r"^\+(\d+) to Spirit$", re.IGNORECASE), "spirit"),
    (re.compile(r"^\+(\d+)% to Fire Resistance$", re.IGNORECASE), "fire"),
    (re.compile(r"^\+(\d+)% to Cold Resistance$", re.IGNORECASE), "cold"),
    (re.compile(r"^\+(\d+)% to Lightning Resistance$", re.IGNORECASE), "lightning"),
    (re.compile(r"^\+?(\d+)%? (?:to|increased) maximum Life$", re.IGNORECASE), "life"),
    (re.compile(r"^\+?(\d+)%? (?:to|increased) maximum Mana$", re.IGNORECASE), "mana"),
    (re.compile(r"^\+(\d+) Charm Slots?$", re.IGNORECASE), "charm"),
    (re.compile(r"^(\d+)% increased (?:Life|Mana) Recovery from Flasks$", re.IGNORECASE), "flask"),
    (re.compile(r"^(\d+)% increased (?:Global )?(?:Defences|Armour, Evasion and Energy Shield)$", re.IGNORECASE), "defences"),
)
_BOONS = re.compile(
    r"Stun Threshold|Ailment Threshold|Mana Regeneration|Charm|Armour also applies|Deflection|Energy Shield Recharge"
    r"|Elemental Resistances|all Attributes|to (?:Strength|Dexterity|Intelligence)$|Movement Speed|Presence|Cooldown Recovery"
    r"|Experience|Defences",
    re.IGNORECASE,
)
_NUMBER = re.compile(r"(\d+)")
# Dialogue carries emphasis markup: "I am the true <i>{Ngakuramakoi!}".
_MARKUP_TAGS = re.compile(r"<\w+>\{|\}")


def reward_kind(words: str) -> tuple[str, int | None]:
    """The kind and amount of a received buff from its words, markup already removed."""
    for pattern, kind in _REWARD_KINDS:
        if found := pattern.match(words.strip()):
            return kind, int(found.group(1))
    number = _NUMBER.search(words)
    return "boon" if _BOONS.search(words) else "other", int(number.group(1)) if number else None


# Lines that look like "Name: text" but are engine output, not speech.
_NOT_SPEECH = ("Tile hash", "Doodad hash", "Enumerated", "Successfully", "Connect time", "Got Instance", "Connecting to")


_TIME = re.compile(r"^(\d{4})/(\d\d)/(\d\d) (\d\d):(\d\d):(\d\d) ")


def line_time(line: str) -> float | None:
    """The timestamp of any log line, including ones the companion otherwise ignores."""
    match = _TIME.match(line)
    if not match:
        return None
    return dt.datetime(*(int(part) for part in match.groups())).timestamp()  # type: ignore[misc]


_CHARACTER = re.compile(r"^\w+$")
_CHAT = re.compile(r"^[#@$&%]?[^\s:#@$&%\[][^:]{0,60}: ")


def is_chat(line: str, known_speakers: set[str] | None = None) -> bool:
    """Whether a log line is a chat message (global, trade, guild, whisper or local), as opposed
    to game output or a known boss or NPC speaking. Chat is never stored and never counts as play."""
    match = _PREFIX.match(line.rstrip("\r\n"))
    if not match:
        return False
    body = match.group(8)
    if body.startswith(("#", "@", "$", "&", "%")):
        return True
    if not _CHAT.match(body):
        return False
    # Local chat is "Name: text". Character names are one word (letters, digits, underscores);
    # engine output ("Tile hash: ...", "Successfully allocated passive skill id: ...") and boss
    # titles have spaces, so they never look like a character name.
    speaker = body.split(":", 1)[0].strip()
    return bool(_CHARACTER.match(speaker)) and speaker not in (known_speakers or set())


@dataclass
class Event:
    kind: str
    time: float
    data: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "time": self.time, **self.data}


def parse_line(
    line: str, known_speakers: set[str] | None = None, defeats: dict[tuple[str, str], dict[str, Any]] | None = None
) -> Event | None:
    """One log line as an event, or None for lines the companion does not use.

    Speech is kept only for names in known_speakers (bosses and NPCs from the zone content),
    so a player talking in local chat is never mistaken for a boss and never stored. defeats
    (Content.defeat_lines) maps (speaker, start of a line) to the boss whose defeat that line
    proves: such a line is a defeat event ({boss, zones}) instead of plain speech.
    """
    if opening := _OPENING.match(line.rstrip("\r\n")):
        return Event("game_start", dt.datetime(*(int(part) for part in opening.groups())).timestamp())  # type: ignore[misc]
    match = _PREFIX.match(line.rstrip("\r\n"))
    if not match:
        return None
    year, month, day, hour, minute, second, _level, body = match.groups()
    when = dt.datetime(int(year), int(month), int(day), int(hour), int(minute), int(second)).timestamp()
    if found := _ZONE.match(body):
        return Event("zone", when, {"areaLevel": int(found.group(1)), "area": found.group(2), "seed": found.group(3)})
    if found := _LOADING.match(body):
        return Event("loading", when, {"zoneName": found.group(1), "seconds": float(found.group(2))})
    if found := _LEVEL.match(body):
        return Event("level", when, {"character": found.group(1), "class": found.group(2), "level": int(found.group(3))})
    if found := _SLAIN.match(body):
        return Event("death", when, {"character": found.group(1)})
    if found := _JOINED.match(body):
        return Event("joined", when, {"character": found.group(1)})
    if found := _PASSIVE.match(body):
        return Event("passive", when, {"allocated": found.group(1) == "allocated", "id": found.group(2), "name": found.group(3)})
    if found := _FILTER.match(body):
        details = {"type": (found.group(3) or "").strip(), "message": (found.group(4) or "").strip()}
        return Event("filter", when, {"filter": found.group(1), "ok": found.group(2).lower() == "true",
                                      **{key: value for key, value in details.items() if value}})
    if found := _POINTS.match(body):
        kind = "weaponSet" if found.group(2) else "passives"
        return Event("reward", when, {"kind": kind, "amount": int(found.group(1)), "text": body[2:], "character": None})
    if found := _RECEIVED.match(body):
        words = _MARKUP.sub(r"\1", found.group(2))
        kind, amount = reward_kind(words)
        return Event("reward", when, {"kind": kind, "amount": amount, "text": words, "character": found.group(1)})
    if found := _LOST.match(body):
        words = _MARKUP.sub(r"\1", found.group(2))
        kind, amount = reward_kind(words)
        return Event("reward", when, {"kind": kind, "amount": amount, "text": words, "character": found.group(1), "lost": True})
    if body.startswith(TRIAL_REWARD_LINE):
        return Event("reward", when, {"kind": "ascendancy", "amount": 2, "text": body, "character": None})
    if found := _AFK.match(body):
        return Event("afk", when, {"on": found.group(1) == "ON"})
    if body.strip() == NEW_CHARACTER_LINE:
        return Event("new_character", when, {})
    if NAMING_LINE.search(body):
        return Event("naming", when, {})
    if known_speakers and (found := _SPEAKER.match(body)):
        speaker = found.group(1).strip()
        if speaker in known_speakers and not speaker.startswith(_NOT_SPEECH):
            said = _MARKUP_TAGS.sub("", found.group(2)).strip()
            for (who, start), boss in (defeats or {}).items():
                if who == speaker and said.startswith(start):
                    return Event("defeat", when, {"speaker": speaker, "boss": boss["name"], "zones": sorted(boss.get("zones") or [])})
            return Event("speech", when, {"speaker": speaker})
    return None


class LogTailer:
    """Reads complete new lines from a growing log file.

    The offset is always the end of the last complete line that was handed out and processed: a
    line the game has only half written stays in the file and is read again in full next time.
    So the offset can be saved at any moment, and a restart never loses or splits a line. The
    offset moves past a line only when the caller asks for the next one (or the read ends), so a
    caller that stops early has not consumed the line it stopped on.
    """

    ANCHOR_BYTES = 4096

    def __init__(self, path: Path, offset: int | None = None, max_bytes: int = 4_000_000) -> None:
        self.path = path
        self.offset = offset
        self.max_bytes = max_bytes
        self.inode: int | None = None
        self.anchor: str | None = None

    def start_at_end(self) -> None:
        self.anchor = None
        try:
            with self.path.open("rb") as handle:
                stat = os.fstat(handle.fileno())
                self.offset, self.inode = stat.st_size, stat.st_ino
                length = min(self.offset, self.ANCHOR_BYTES)
                handle.seek(self.offset - length)
                self.anchor = hashlib.sha256(handle.read(length)).hexdigest()
        except FileNotFoundError:
            self.offset = 0

    def _seek(self, handle: BinaryIO) -> bytes:
        stat = os.fstat(handle.fileno())
        self.offset = self.offset or 0
        length = min(self.offset, self.ANCHOR_BYTES)
        handle.seek(self.offset - length)
        prefix = handle.read(length)
        # A replacement can preserve the already-read bytes, while a truncation can regrow
        # without changing the inode. Check the bytes just before the cursor in both cases.
        matches = (hashlib.sha256(prefix).hexdigest() == self.anchor if self.anchor is not None
                   else self.inode is None or self.inode == stat.st_ino)
        if not matches or stat.st_size < self.offset:
            self.offset, prefix = 0, b""
        self.inode = stat.st_ino
        self.anchor = hashlib.sha256(prefix).hexdigest()
        handle.seek(self.offset)
        return prefix

    def validate_offset(self) -> None:
        """Check the cursor before backfilling the already-read part of this log."""
        try:
            with self.path.open("rb") as handle:
                self._seek(handle)
        except FileNotFoundError:
            pass

    def read(self, max_bytes: int | None = None) -> Iterator[str]:
        limit = max_bytes or self.max_bytes
        try:
            with self.path.open("rb") as handle:
                prefix = self._seek(handle)
                chunk = handle.read(limit)
        except FileNotFoundError:
            return
        end = chunk.rfind(b"\n")
        consumed = 0
        try:
            if end < 0:
                if len(chunk) >= limit:
                    consumed = len(chunk)  # one line longer than a whole read must not stall the tailer
                    self.offset += consumed
                return
            for raw in chunk[:end].split(b"\n"):
                yield raw.rstrip(b"\r").decode("utf-8", errors="replace")
                consumed += len(raw) + 1
                self.offset += len(raw) + 1
        finally:
            if consumed:
                start = max(0, consumed - self.ANCHOR_BYTES)
                remaining = self.ANCHOR_BYTES - consumed
                preceding = prefix[-remaining:] if remaining > 0 else b""
                self.anchor = hashlib.sha256(preceding + chunk[start:consumed]).hexdigest()
