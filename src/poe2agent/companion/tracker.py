"""Campaign runs built from game events: zone visits, splits, deaths, loading time and bosses.

A run is one character's trip through the campaign. It starts when a character enters The
Riverbank (G1_1) with no run active, when a new character is seen on The Riverbank, or when started
by hand, and finishes when the character first enters an endgame map. Another character's maps during
a run only pause it (playing_run): they go to the endgame's history, and the next campaign zone takes
the run up again. Everything is stored in one SQLite file so runs survive restarts and can be compared.

Time model, used by the live clocks and the reports alike:

- Observed play time is the time between log lines while the log keeps moving. The live clocks run on
  for QUIET_SECONDS after the last line and then wait, so they never have to go back. A silence
  shorter than SILENCE_SECONDS counts in full once the next line has come: a zone can be played for
  minutes without one.
- A silence of SILENCE_SECONDS or more is an unknown gap: the game may have been closed, or left
  running with nothing happening. Beyond its first QUIET_SECONDS, which the clocks had shown, it is
  not counted, and it is recorded (table gaps) and shown as uncertain.
- While the game's own AFK flag is on nothing is played: the visit ends there and goes on when the flag
  goes off. It ends as well when the game starts again, until a zone is entered. The log alone does not
  stop for either, because chat keeps coming.
- A controller left alone (AFK_IDLE_SECONDS) is a breakdown of observed time: it still counts in every
  timer, because the player may have gone over to the keyboard.

SILENCE_SECONDS, AFK_IDLE_SECONDS and UNDER_LEVEL_MARGIN are defaults: the settings file can change
them (companion.silence_seconds, companion.afk_idle_seconds, companion.under_level_margin).
"""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any

from .. import settings
from .areas import act_of, is_campaign, is_endgame, is_town, place
from .logwatch import Event
from .database_backups import DatabaseBackups

FIRST_ZONE = "G1_1"
EARLY_ZONES = frozenset({FIRST_ZONE, "G1_2", "G1_town"})  # where a character a few minutes old can be
UNDER_LEVEL_MARGIN = 3  # character more than this many levels below the zone counts as under-levelled
SILENCE_SECONDS = 600  # a log silence this long is an unknown gap: not counted
QUIET_SECONDS = 60  # the live clocks run on this long after the last line, then wait for the next one
STALE_SECONDS = IDLE_GAP_SECONDS = SILENCE_SECONDS  # older names for the same rule
AFK_IDLE_SECONDS = 90  # no controller input for this long counts as AFK, like the game's own AFK flag
HEARTBEAT_SECONDS = 30  # how often a running server says so in the database
NAMING_SECONDS = 1800  # a name prompt this recent makes the next Riverbank entry a new character
BOSS_STATUSES = ("confirmed", "collected", "open")


def silence_seconds() -> int:
    """companion.silence_seconds in the settings (default SILENCE_SECONDS)."""
    return settings.get("companion.silence_seconds")


def afk_idle_seconds() -> int:
    """companion.afk_idle_seconds in the settings (default AFK_IDLE_SECONDS)."""
    return settings.get("companion.afk_idle_seconds")

SCHEMA = """
create table if not exists runs (
  id integer primary key, character text, class text, label text,
  started real not null, ended real, status text not null default 'active', level integer default 1,
  partial integer not null default 0, start_area text, content_rev text
);
create table if not exists visits (
  id integer primary key, run_id integer not null, area text not null, area_level integer,
  seed text, entered real not null, left real, char_level integer, reason text
);
create table if not exists deaths (run_id integer, time real, area text, char_level integer);
create table if not exists loads (run_id integer, time real, seconds real);
create table if not exists bosses (
  run_id integer, name text, area text, first_seen real, confirmed real, collected real, primary key (run_id, name)
);
create table if not exists meta (key text primary key, value text);
create table if not exists passives (run_id integer, time real, allocated integer, node text, name text);
create table if not exists overrides (area text primary key, exit_at text, note text, updated real);
create table if not exists zone_overrides (
  area text not null, seed text not null default '', exit_at text, note text, updated real, primary key (area, seed)
);
create table if not exists afk (id integer primary key, run_id integer not null, started real not null, ended real, reason text);
create table if not exists gaps (run_id integer not null, started real not null, ended real not null);
create table if not exists step_marks (
  run_id integer not null, area text not null, step text not null, done integer not null, updated real,
  primary key (run_id, area, step)
);
-- Permanent rewards the game announced ("You have received 2 Passive Skill Points."): kind is
-- passives, weaponSet, ascendancy, spirit, fire, cold, lightning, life, mana, charm, flask,
-- defences, boon or other (not recognised); character is the name in "<name> has received ..." (null
-- for "You"); lost is 1 for "<name> has lost ...", a picked buff given up for another one.
create table if not exists rewards (
  run_id integer not null, time real not null, area text, kind text not null, amount integer, text text not null,
  character text, lost integer not null default 0
);
create unique index if not exists rewards_once on rewards(run_id, time, text);
-- The coaching journal (journal.py): notable moments, read by agents after a cursor (the id).
create table if not exists events (
  id integer primary key, time real not null, run_id integer, kind text not null, priority integer not null,
  area text, data text not null
);
create index if not exists afk_run on afk(run_id);
-- Every level-up the log shows, any character, inside a run or not (mapping's XP per hour reads them).
create table if not exists levels (time real not null, character text, class text, level integer not null);
create index if not exists levels_time on levels(time);
create index if not exists visits_run on visits(run_id);
create index if not exists gaps_run on gaps(run_id);
create index if not exists events_run on events(run_id);
"""

# Columns added after the first release; older databases get them on open.
_ADDED_COLUMNS = {
    "runs": (("partial", "integer not null default 0"), ("start_area", "text"), ("content_rev", "text")),
    "visits": (("reason", "text"),),
    # heard: when the boss first spoke. first_seen is the first sign of any kind, which can be its defeat.
    "bosses": (("confirmed", "real"), ("collected", "real"), ("heard", "real")),
    "rewards": (("lost", "integer not null default 0"),),
}


def quiet_seconds() -> int:
    return min(QUIET_SECONDS, silence_seconds())


def boss_status(row: Any) -> str:
    """collected, confirmed or open.

    A side boss whose lines were in the log counts as beaten: the player fights a boss that has
    started talking and almost always kills it shortly after, and the log never shows the kill. The
    player can still say it was not beaten (confirmed = 0), which wins over the log."""
    if row is None:
        return "open"
    if row["collected"] is not None:
        return "collected"
    if row["confirmed"] == 0:
        return "open"
    if row["confirmed"] is not None:
        return "confirmed"
    return "confirmed" if row["first_seen"] is not None else "open"


# What the server keeps in memory about the game, and the part independent readers need.
REMEMBERED = ("area", "area_level", "entered", "seed", "last_filter", "game_start", "last_line", "line_before", "others", "afk_flag", "idle", "afk", "controller", "last_action")
PERSISTED_OBSERVATION = ("afk_flag", "idle", "afk", "controller", "last_action")
_RETIRED: list[sqlite3.Connection] = []  # connections to replaced files that must not be closed


class Tracker:
    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.path = db_path
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        try:
            self._backup_before_migration()
        except Exception:
            self.db.close()
            raise
        self.db.execute("pragma journal_mode=wal")  # the CLI and MCP tools can read while the server writes
        self.db.executescript(SCHEMA)
        self._migrate()
        # The file this connection reads, so a reader that keeps it open can notice a replaced file.
        self.inode = db_path.stat().st_ino
        self.area: str | None = self._meta("area")
        self.area_level = int(self._meta("area_level") or 0)
        self.entered = float(self._meta("entered") or 0)
        self.seed: str | None = self._meta("seed")
        saved_filter = self._meta("last_filter")
        self.last_filter: dict[str, Any] | None = json.loads(saved_filter) if saved_filter else None
        # The last time the game started, when it loads the selected item filter afresh.
        saved_start = self._meta("game_start")
        self.game_start: float | None = float(saved_start) if saved_start else None
        saved_line = self._meta("last_line")
        self.last_line: float | None = float(saved_line) if saved_line else None
        self.line_before: float | None = None  # the line before it: the last one before the game started
        self.others: frozenset[str] = frozenset()  # players the log said joined the area: never the character playing
        # AFK is the game's own flag, which stops the clocks, or a controller left alone, whose time
        # still counts. Both are recorded as intervals.
        self.afk_flag = False  # the game said "AFK mode is now ON"
        self.idle = False  # no controller input for AFK_IDLE_SECONDS
        self.afk = False  # either of the two
        self.controller = False  # whether a controller is being watched at all
        self.last_action: float | None = None  # last log line that only a present player causes
        self.content_revision: str | None = None  # stored with each new run, set by the server
        self.boss_zones: dict[str, set[str]] = {}  # where each boss is (Content.boss_zones), set by the server
        # Independent readers (the MCP tools and the CLI) see what the server last observed.
        saved = self._meta("observation")
        if saved:
            for key, value in json.loads(saved).items():
                if key in PERSISTED_OBSERVATION:
                    setattr(self, key, value)
        # Bumped by every write that changes runs other than the active one, so summaries of
        # earlier runs can be cached until then.
        self.history_version = 0

    def memory(self) -> dict[str, Any]:
        """The in-memory observations, so a log line that fails can be undone completely."""
        return {**{key: getattr(self, key) for key in REMEMBERED}, "history_version": self.history_version}

    def restore(self, memory: dict[str, Any]) -> None:
        for key, value in memory.items():
            setattr(self, key, value)

    def save_observation(self) -> None:
        self.set_meta("observation", json.dumps({key: getattr(self, key) for key in PERSISTED_OBSERVATION}))

    def _backup_before_migration(self) -> None:
        names = {row[0] for row in self.db.execute("select name from sqlite_schema where name not like 'sqlite_%'")}
        if not names:
            return  # new database
        expected = set(re.findall(r"create (?:table|index) if not exists (\w+)", SCHEMA, re.IGNORECASE))
        missing = expected - names
        changed = any({name for name, _ in columns} - {row[1] for row in self.db.execute(f"pragma table_info({table})")}
                      for table, columns in _ADDED_COLUMNS.items())
        if missing or changed:
            DatabaseBackups(self.path).before_change(f"tracker schema:{SCHEMA}:{_ADDED_COLUMNS}")

    def _migrate(self) -> None:
        for table, columns in _ADDED_COLUMNS.items():
            present = {row[1] for row in self.db.execute(f"pragma table_info({table})")}
            for name, kind in columns:
                if name not in present:
                    self.db.execute(f"alter table {table} add column {name} {kind}")
                    if name == "heard":
                        # A defeat line alone stored one time as both; after an undo (confirmed = 0)
                        # nothing tells the two apart, so such a row has no time heard.
                        self.db.execute("update bosses set heard = first_seen where confirmed is null or confirmed not in (0, first_seen)")
        # Corrections made before they could be scoped to one instance are general ones.
        self.db.execute(
            "insert or ignore into zone_overrides (area, seed, exit_at, note, updated) select area, '', exit_at, note, updated from overrides"
        )
        self.db.execute("delete from overrides")
        # The journal's identity, part of every reader cursor: a database replaced by another one
        # (a restored backup, a fresh start) has a different id, so a cursor never carries over.
        self.db.execute("insert or ignore into meta (key, value) values ('journal_id', ?)", (secrets.token_hex(8),))
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def journal_id(self) -> str:
        """The journal's identity, read again on every call because the file can change under a reader."""
        return self._meta("journal_id") or ""

    def reopen_if_replaced(self) -> bool:
        """For a reader that keeps the database open: when the file at the path is no longer the
        one this connection reads (replaced by a backup or a new database), open the new one."""
        try:
            inode = self.path.stat().st_ino
        except FileNotFoundError:
            return False
        if inode == self.inode:
            return False
        # Closing the last connection to a WAL database checkpoints and deletes the WAL file by
        # name, and that name now belongs to the new file. Turn that off before closing; without
        # the setting (Python before 3.12) keep the old connection open for the process's life.
        no_checkpoint = getattr(sqlite3, "SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE", None)
        if no_checkpoint is not None:
            self.db.setconfig(no_checkpoint, True)
            self.db.close()
        else:
            _RETIRED.append(self.db)
        self.__init__(self.path)  # type: ignore[misc]
        return True

    def __enter__(self) -> Tracker:
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    # Storage helpers

    def _meta(self, key: str) -> str | None:
        row = self.db.execute("select value from meta where key = ?", (key,)).fetchone()
        return row[0] if row else None

    def log_format_warning(self) -> str | None:
        from .logwatch import LOG_FORMAT_WARNING, UNMATCHED_LOADING_LIMIT

        if int(self._meta("unmatched_loading") or 0) >= UNMATCHED_LOADING_LIMIT:
            return LOG_FORMAT_WARNING
        return None

    def set_meta(self, key: str, value: Any) -> None:
        self.db.execute("insert or replace into meta (key, value) values (?, ?)", (key, str(value)))

    def commit(self) -> None:
        self.db.commit()

    def run(self, run_id: int) -> sqlite3.Row | None:
        return self.db.execute("select * from runs where id = ?", (run_id,)).fetchone()

    def active_run(self) -> sqlite3.Row | None:
        return self.db.execute("select * from runs where status = 'active' order by id desc limit 1").fetchone()

    def playing_run(self) -> sqlite3.Row | None:
        """The active run while it is being played: None when none is active, and while a map has paused
        it, from that map until the next campaign zone."""
        return self.db.execute(
            "select * from runs where status = 'active' and not exists (select 1 from meta where key = 'mapping' and value = '1') order by id desc limit 1"
        ).fetchone()

    def last_run(self) -> sqlite3.Row | None:
        """The run the page falls back on while none is active (stopped by hand, finished, between
        sessions): the active one if any, else the latest one that was not abandoned, else the latest."""
        return (
            self.active_run()
            or self.db.execute("select * from runs where status != 'abandoned' order by started desc, id desc limit 1").fetchone()
            or self.db.execute("select * from runs order by started desc, id desc limit 1").fetchone()
        )

    def mapping(self) -> bool:
        if is_endgame(self.area):
            return True
        if place(self.area).kind != "hideout" or self.playing_run() is not None:
            return False
        mapped = self._meta("mapping")
        if mapped is not None:
            return mapped == "1"
        latest = self.db.execute("select status from runs order by id desc limit 1").fetchone()
        return latest is not None and latest["status"] == "finished"

    def mapping_area_level(self) -> int | None:
        if is_endgame(self.area):
            return self.area_level
        if self.mapping() and (level := self._meta("mapping_area_level")):
            return int(level)
        return None

    def last_character_level(self) -> int | None:
        run = self.db.execute("select level from runs where level is not null order by id desc limit 1").fetchone()
        return run["level"] if run is not None else None

    def _run_areas(self, run_id: int) -> set[str]:
        return {row[0] for row in self.db.execute("select distinct area from visits where run_id = ?", (run_id,))}

    # The game and the server

    def reload_last_line(self) -> None:
        """Read the last log line's time again, for a reader that keeps the database open while the server writes."""
        saved = self._meta("last_line")
        self.last_line = float(saved) if saved else None

    def is_running(self, now: float | None = None) -> bool:
        """Whether the game wrote to the log less than SILENCE_SECONDS ago."""
        now = now or time.time()
        return bool(self.last_line and now - self.last_line < silence_seconds())

    def cutoff(self, now: float | None = None) -> float:
        """The moment played time runs up to: now while the log moves, otherwise QUIET_SECONDS after its
        last line. Used everywhere an open visit is measured, so an unknown gap never counts."""
        now = now or time.time()
        return min(now, max(self.last_line, self.entered or 0) + quiet_seconds()) if self.last_line else now

    def ticking(self, now: float | None = None) -> bool:
        """Whether the clocks run: not once the log is quiet (cutoff), while the game says the player is
        away, or after the game started and before a zone is entered."""
        now = now or time.time()
        return self.cutoff(now) >= now and not self.afk_flag and (self.game_start or 0) <= (self.entered or 0)

    def stay_seconds(self, now: float | None = None, visits: list[Any] | None = None) -> float | None:
        """The time played in the zone since it was entered: its visit and the ones that took it up again.
        visits are those of the run being played; without one, the endgame's are read."""
        if not self.entered:
            return None
        end, total = self.cutoff(now), 0.0
        for visit in reversed(visits) if visits else self.db.execute("select * from visits where run_id = 0 order by id desc"):
            if visit["entered"] < self.entered:
                break
            total += max((visit["left"] if visit["left"] is not None else end) - visit["entered"], 0)
            if visit["reason"] != "resume":
                return total
        return end - self.entered  # no visit is kept after a run was stopped by hand

    def observation(self, now: float | None = None) -> dict[str, Any]:
        """How fresh the data is: the last log line, its age, and whether a server is following the log."""
        now = now or time.time()
        seen = self._meta("server_seen")
        server_seen = float(seen) if seen else None
        age = now - self.last_line if self.last_line else None
        return {
            "lastLine": self.last_line,
            "ageSeconds": round(age, 1) if age is not None else None,
            "gameRunning": self.is_running(now),
            # Past SILENCE_SECONDS the log is quiet: the game may be closed or idle, which the log cannot tell apart.
            "quiet": age is not None and age >= silence_seconds(),
            "serverRunning": server_seen is not None and now - server_seen < 3 * HEARTBEAT_SECONDS,
            "serverSeen": server_seen,
        }

    def heartbeat(self, now: float | None = None) -> bool:
        """Record that a server is following the log; written at most every HEARTBEAT_SECONDS."""
        now = now or time.time()
        seen = self._meta("server_seen")
        if seen and now - float(seen) < HEARTBEAT_SECONDS:
            return False
        self.set_meta("server_seen", now)
        return True

    def note_time(self, when: float) -> bool:
        """Called with the time of every log line. A silence of SILENCE_SECONDS or more is an
        unknown gap: the open zone visit ends at the last line before it, the gap is recorded, and
        a resume visit in the same zone starts now."""
        last = self.last_line
        self.line_before, self.last_line = last, when
        if last is None or when - last < silence_seconds():
            return False
        end = last + quiet_seconds()
        self.close_afk(end)
        if self.afk:
            self._open_afk(when, "flag" if self.afk_flag else "idle")
        open_visit = self.db.execute("select run_id from visits where left is null order by id desc limit 1").fetchone()
        if open_visit is None:
            return False
        self._close_visit(end)
        self.db.execute("insert into gaps (run_id, started, ended) values (?, ?, ?)", (open_visit["run_id"], end, when))
        self._resume_visit(when)
        return True

    def _resume_visit(self, when: float) -> None:
        """Go on with the visit that was interrupted by a gap or the AFK flag, in the same zone. Not after
        the game has started again: the character is in no zone until the log names one."""
        run = self.playing_run()
        visit = self.db.execute("select * from visits where run_id = ? order by id desc limit 1", (run["id"] if run is not None else 0,)).fetchone()
        if visit is None or visit["left"] is None or visit["area"] != self.area or (self.game_start or 0) >= visit["left"]:
            return
        self.db.execute(
            "insert into visits (run_id, area, area_level, seed, entered, char_level, reason) values (?, ?, ?, ?, ?, ?, 'resume')",
            (visit["run_id"], visit["area"], visit["area_level"], visit["seed"], when, run["level"] if run is not None else visit["char_level"]),
        )

    # Runs

    def _last_activity(self, run_id: int) -> float | None:
        row = self.db.execute("select max(coalesce(left, entered)) from visits where run_id = ?", (run_id,)).fetchone()
        return row[0]

    def start_run(
        self,
        when: float | None = None,
        label: str | None = None,
        close_open: bool = True,
        here: bool = False,
        start_area: str | None = None,
    ) -> int:
        """Start a run, ending any active one. here=True is a start by hand: when the game is
        running, a visit to the current zone opens at once, and a run that does not start on The
        Riverbank is marked partial (practice from that zone on)."""
        when = when or time.time()
        if close_open:
            # The previous run's open zone visit ends now (or at the last log line if the game is quiet).
            self._close_visit(min(when, self.cutoff(when)))
        self.close_afk(min(when, self.cutoff(when)))
        for run in self.db.execute("select id, started from runs where status = 'active'").fetchall():
            ended = self._last_activity(run["id"]) or run["started"]
            self.db.execute("update runs set status = 'abandoned', ended = ? where id = ?", (min(ended, when), run["id"]))
        in_zone = here and self.area and self.is_running(when) and (is_campaign(self.area) or is_town(self.area))
        if here:
            start_area = self.area if in_zone else None  # with the game closed, the next zone entered decides
        partial = 1 if start_area not in (None, FIRST_ZONE) else 0
        cursor = self.db.execute(
            "insert into runs (started, label, partial, start_area, content_rev) values (?, ?, ?, ?, ?)",
            (when, label, partial, start_area, self.content_revision),
        )
        run_id = int(cursor.lastrowid or 0)
        self.set_meta("mapping", "0")
        if in_zone:
            self.db.execute(
                "insert into visits (run_id, area, area_level, seed, entered, char_level, reason) values (?, ?, ?, ?, ?, null, 'manual-start')",
                (run_id, self.area, self.area_level, self.seed, when),
            )
            # The zone clock follows the run's open visit, so it agrees with the run's own split.
            self.entered = when
            self.set_meta("entered", when)
        self._clear_identity_check()
        self.history_version += 1
        if self.afk:
            self._open_afk(when, "flag" if self.afk_flag else "idle")
        return run_id

    def stop_run(self, when: float | None = None) -> None:
        when = self.cutoff(when)
        if self.playing_run() is not None:
            self._close_visit(when)
            self.close_afk(when)
        elif (run := self.active_run()) is not None:  # paused by a map, which goes on
            when = self._last_activity(run["id"]) or run["started"]
        self.db.execute("update runs set status = 'stopped', ended = ? where status = 'active'", (when,))
        self._clear_identity_check()
        self.history_version += 1

    def label_run(self, run_id: int, label: str) -> None:
        self.db.execute("update runs set label = ? where id = ?", (label, run_id))

    def _close_visit(self, when: float) -> None:
        self.db.execute("update visits set left = max(entered, ?) where left is null", (when,))

    # Whether the active run is still the same character

    def _identity_check(self) -> dict[str, Any] | None:
        saved = self._meta("identity_check")
        return json.loads(saved) if saved else None

    def _clear_identity_check(self) -> None:
        self.db.execute("delete from meta where key = 'identity_check'")

    def identity(self, run_id: int) -> dict[str, Any]:
        """Whether the run's character is known to be the one playing now. Entering The Riverbank
        again could be this character walking back or a new character; the log only tells them
        apart once someone levels up."""
        check = self._identity_check()
        if check and check["run"] == run_id:
            return {
                "status": "uncertain",
                "since": check["since"],
                "reason": "Entered The Riverbank again: a new character's first level-up would start a new run. Start one by hand to decide now.",
            }
        return {"status": "confirmed"}

    # Events

    def handle(self, event: Event) -> bool:
        """Apply one event; returns True when the live state changed."""
        handler = getattr(self, f"_on_{event.kind}", None)
        return bool(handler(event)) if handler else False

    def _on_zone(self, event: Event) -> bool:
        area, area_level, when = event.data["area"], event.data["areaLevel"], event.time
        self._close_visit(when)
        self.last_action = when
        if self.afk_flag:
            # Nobody changes zone while away: the game was restarted or the "OFF" line was missed.
            self.afk_flag = False
            self._sync_afk(when, "flag")
        run = self.active_run()
        naming = self._meta("naming")
        if naming:
            self.db.execute("delete from meta where key = 'naming'")
        named_now = bool(naming) and when - float(naming) < NAMING_SECONDS
        if area == FIRST_ZONE:
            if run is None or named_now:
                # A character was just named: this is a new one, so its run starts on this entry.
                run_id = self.start_run(when, start_area=FIRST_ZONE)
                run = self.run(run_id)
            else:
                # The same character walking back, or a new one: decided by the next level-up.
                self.set_meta("identity_check", json.dumps({"run": run["id"], "since": when}))
        elif area not in EARLY_ZONES:
            self._clear_identity_check()  # a character a few minutes old cannot be here
        paused = self._meta("mapping") == "1"
        if is_endgame(area):
            if (
                run is not None
                and place(area).kind == "map"
                and any(act_of(name) != "Act 1" for name in self._run_areas(run["id"]) if is_campaign(name))
                and (run["level"] or 1) >= 40
            ):
                self.db.execute("update runs set status = 'finished', ended = ? where id = ?", (when, run["id"]))
                self.close_afk(when)
                self.history_version += 1
                self.set_meta("endgame_character", json.dumps([run["character"], run["class"], run["level"]]))
                run = None
            if run is not None and not paused:
                # Another character's map: the run waits for the next campaign zone. Which character
                # it is shows at its next level-up or death; until then it is the one that mapped last.
                self.close_afk(when)
                self._set_character(*json.loads(self._meta("endgame_character") or "[null, null, null]"))
            self.set_meta("mapping", "1")
            self.set_meta("mapping_area_level", area_level)
        elif is_campaign(area) or (run is not None and place(area).act):
            if run is not None and paused:
                self.close_afk(when)
                self._set_character(run["character"], run["class"], run["level"])
            self.set_meta("mapping", "0")
        run = run and self.playing_run()
        if self.afk:
            # Idle is still idle across the switch: the interval closed for one history goes on in the other.
            self._open_afk(when, "idle")
        if run is not None:
            if run["start_area"] is None and (is_campaign(area) or is_town(area)) and not self._run_areas(run["id"]):  # started by hand while the game was closed
                self.db.execute("update runs set start_area = ?, partial = ? where id = ?", (area, int(area != FIRST_ZONE), run["id"]))
            self.db.execute(
                "insert into visits (run_id, area, area_level, seed, entered, char_level) values (?, ?, ?, ?, ?, ?)",
                (run["id"], area, area_level, event.data.get("seed"), when, run["level"]),
            )
        else:
            # Outside a run (mapping, hideouts, hubs): the visit is kept under run 0, the endgame's own
            # history, so maps can be timed and counted (companion.maps).
            level = self._meta("char_level")
            self.db.execute(
                "insert into visits (run_id, area, area_level, seed, entered, char_level) values (0, ?, ?, ?, ?, ?)",
                (area, area_level, event.data.get("seed"), when, int(level) if level else None),
            )
        self.area, self.area_level, self.entered, self.seed = area, area_level, when, event.data.get("seed")
        self.set_meta("area", area)
        self.set_meta("area_level", area_level)
        self.set_meta("entered", when)
        self.set_meta("seed", self.seed or "")
        return True

    def _set_character(self, name: str | None, role: str | None, level: int | None) -> None:
        """The character playing, as far as the log has said."""
        for key, value in (("char", name), ("char_class", role), ("char_level", level)):
            if value is None:
                self.db.execute("delete from meta where key = ?", (key,))
            else:
                self.set_meta(key, value)

    def _on_level(self, event: Event) -> bool:
        run = self.playing_run()
        name, level = event.data["character"], event.data["level"]
        self.db.execute("insert into levels (time, character, class, level) values (?, ?, ?, ?)", (event.time, name, event.data["class"], level))
        if run is None:
            # Mapping: the character the log last levelled is the one playing.
            if name in self.others:
                return False
            self._set_character(name, event.data["class"], level)
            self.set_meta("endgame_character", json.dumps([name, event.data["class"], level]))
            return True
        check = self._identity_check()
        if check and check["run"] == run["id"]:
            other = run["character"] is not None and run["character"] != name
            reset = level < (run["level"] or 1)
            # A run with no level-up yet that has gone past Act 1's start cannot be a level 1 character.
            unnamed = run["character"] is None and bool(self._run_areas(run["id"]) - EARLY_ZONES)
            if level <= 3 and (other or reset or unnamed):
                run = self._split_for_new_character(run, check["since"])
            elif other:
                return False  # another character levelled, for example in a party
            else:
                self._clear_identity_check()  # the same character: the run goes on
        elif run["character"] not in (None, name):
            return False  # another character levelled, for example in a party
        self.db.execute(
            "update runs set character = ?, class = ?, level = ? where id = ?",
            (name, event.data["class"], level, run["id"]),
        )
        self._set_character(name, event.data["class"], level)
        return True

    def _on_joined(self, event: Event) -> bool:
        self.others |= {event.data["character"]}
        return False

    def _on_naming(self, event: Event) -> bool:
        """The character-creation name prompt: the next Riverbank entry is a new character."""
        self.set_meta("naming", event.time)
        return False

    def _on_new_character(self, event: Event) -> bool:
        """The Wounded Man's greeting: a new character has just woken on The Riverbank, so the
        question the Riverbank entry raised is settled without waiting for a level-up."""
        run = self.active_run()
        check = self._identity_check()
        if run is None or not check or check["run"] != run["id"]:
            return False  # a run started on this very entry already belongs to the new character
        self._split_for_new_character(run, check["since"])
        return True

    def _split_for_new_character(self, run: sqlite3.Row, start: float) -> sqlite3.Row:
        """Give the new character its own run from the Riverbank entry that raised the question."""
        new_id = self.start_run(start, close_open=False, start_area=FIRST_ZONE)  # the open visit moves to the new run below
        moves = (("visits", "entered"), ("deaths", "time"), ("loads", "time"), ("passives", "time"), ("bosses", "first_seen"), ("afk", "started"), ("gaps", "started"))
        for table, column in moves:
            self.db.execute(f"update {table} set run_id = ? where run_id = ? and {column} >= ?", (new_id, run["id"], start))
        return self.db.execute("select * from runs where id = ?", (new_id,)).fetchone()

    def _on_death(self, event: Event) -> bool:
        run = self.playing_run()
        if run is None:
            # Outside a run the death is the endgame's (run 0), unless it is another player's. A name not
            # known yet is a character that was chosen without the log saying so.
            name = event.data["character"]
            if name in self.others:
                return False
            if self._meta("char") != name:
                self._set_character(name, None, None)
                self.set_meta("endgame_character", json.dumps([name, None, None]))
            level = self._meta("char_level")
            self.db.execute(
                "insert into deaths (run_id, time, area, char_level) values (0, ?, ?, ?)",
                (event.time, self.area, int(level) if level else None),
            )
            return True
        if run["character"] not in (None, event.data["character"]):
            return False
        self.db.execute(
            "insert into deaths (run_id, time, area, char_level) values (?, ?, ?, ?)",
            (run["id"], event.time, self.area, run["level"]),
        )
        return True

    def area_name(self, area: str) -> str | None:
        """The name the game's loading screen gave an area, for areas the content does not
        describe (hideouts, maps)."""
        saved = self._meta("area_names")
        return json.loads(saved).get(area) if saved else None

    def _on_loading(self, event: Event) -> bool:
        """The name of the zone just entered. It can come in a later poll than the zone, so a new one is a
        change of its own.

        A loading screen that follows another one with no zone line between them (the companion
        counts them in unmatched_loading) is not for the zone last read: when the game changes how
        it writes zone lines, the names of the zones it cannot read must not be saved under the last
        zone it could."""
        name = event.data.get("zoneName")
        unmatched = int(self._meta("unmatched_loading") or 0)
        renamed = bool(self.area and name and unmatched <= 1 and self.area_name(self.area) != name)
        if renamed:
            saved = self._meta("area_names")
            names = json.loads(saved) if saved else {}
            names[self.area] = name
            self.set_meta("area_names", json.dumps(names))
        run = self.playing_run()
        if run is not None:
            self.db.execute("insert into loads (run_id, time, seconds) values (?, ?, ?)", (run["id"], event.time, event.data["seconds"]))
        return renamed

    def _on_speech(self, event: Event) -> bool:
        """A boss's lines in the log prove an encounter, not a kill or a collected reward. Some also talk
        in the zones around their own, which proves nothing."""
        run = self.playing_run()
        zones = self.boss_zones.get(event.data["speaker"])
        if run is None or (zones and self.area not in zones):
            return False
        before = self.db.execute("select first_seen from bosses where run_id = ? and name = ?", (run["id"], event.data["speaker"])).fetchone()
        if before is not None and before["first_seen"] is not None:
            return False
        self.db.execute(
            "insert into bosses (run_id, name, area, first_seen, heard) values (?, ?, ?, ?, ?) "
            "on conflict (run_id, name) do update set first_seen = excluded.first_seen, heard = excluded.heard, "
            "area = coalesce(bosses.area, excluded.area)",
            (run["id"], event.data["speaker"], self.area, event.time, event.time),
        )
        return True

    def _on_defeat(self, event: Event) -> bool:
        """A line the content names as a boss's defeat (Content.defeat_lines): the boss is beaten, in
        the log's own words, so it counts as confirmed without a tap. Heard outside the boss's zone
        (zones, when the content gives them) it proves nothing. The player's word that the boss is
        not beaten (confirmed = 0) still wins."""
        run = self.playing_run()
        zones = event.data.get("zones") or []
        if run is None or (zones and self.area not in zones):
            return False
        self.db.execute(
            "insert into bosses (run_id, name, area, first_seen, confirmed) values (?, ?, ?, ?, ?) "
            "on conflict (run_id, name) do update set first_seen = coalesce(bosses.first_seen, excluded.first_seen), "
            "area = coalesce(bosses.area, excluded.area), "
            "confirmed = case when bosses.confirmed = 0 then 0 else coalesce(bosses.confirmed, excluded.confirmed) end",
            (run["id"], event.data["boss"], self.area, event.time, event.time),
        )
        return True

    def set_boss(self, run_id: int, name: str, status: str, when: float | None = None) -> None:
        """The player's word on a side boss: confirmed (beaten), collected (reward taken) or open
        (undo). The log's own evidence (first_seen) is kept either way."""
        if status not in BOSS_STATUSES:
            raise ValueError(f"status must be one of {', '.join(BOSS_STATUSES)}")
        when = when or time.time()
        # "open" is stored as confirmed = 0: the player's word that it was not beaten, which also
        # overrides a boss heard in the log (see boss_status).
        confirmed = 0 if status == "open" else when
        collected = when if status == "collected" else None
        self.db.execute(
            "insert into bosses (run_id, name, area, first_seen, confirmed, collected) values (?, ?, null, null, ?, ?) "
            "on conflict (run_id, name) do update set confirmed = case when excluded.confirmed = 0 then 0 "
            "else coalesce(nullif(bosses.confirmed, 0), excluded.confirmed) end, collected = excluded.collected",
            (run_id, name, confirmed, collected),
        )

    def _on_passive(self, event: Event) -> bool:
        run = self.playing_run()
        if run is None:
            return False
        self.last_action = event.time
        self.db.execute(
            "insert into passives (run_id, time, allocated, node, name) values (?, ?, ?, ?, ?)",
            (run["id"], event.time, 1 if event.data["allocated"] else 0, event.data["id"], event.data["name"]),
        )
        return True

    def _on_reward(self, event: Event) -> bool:
        """A permanent reward the game announced, kept with the zone it came in."""
        run = self.playing_run()
        if run is None:
            return False
        return self._store_reward(run["id"], self.area, event)

    def _store_reward(self, run_id: int, area: str | None, event: Event) -> bool:
        cursor = self.db.execute(
            "insert or ignore into rewards (run_id, time, area, kind, amount, text, character, lost) values (?, ?, ?, ?, ?, ?, ?, ?)",
            (run_id, event.time, area, event.data["kind"], event.data.get("amount"), event.data["text"], event.data.get("character"), int(bool(event.data.get("lost")))),
        )
        return cursor.rowcount > 0

    def rewards(self, run_id: int) -> list[dict[str, Any]]:
        """The run's announced rewards in time order. A reward announced for another character (a
        party member's "has received" line) is left out once the run's character is known."""
        run = self.run(run_id)
        character = run["character"] if run is not None else None
        rows = self.db.execute("select * from rewards where run_id = ? order by time, rowid", (run_id,)).fetchall()
        return [dict(row) for row in rows if not (character and row["character"] and row["character"] != character)]

    def backfill_rewards(self, lines: Any) -> int:
        """Store the rewards in log lines read before rewards were parsed (an older database whose
        log offset is past them): each goes to the run and zone whose visit was open at its time.
        Already stored rewards are skipped. Returns how many were added."""
        from .logwatch import parse_line

        added = 0
        for line in lines:
            if "received" not in line and "has lost" not in line and "Trialmaster" not in line:
                continue
            event = parse_line(line)
            if event is None or event.kind != "reward":
                continue
            visit = self.db.execute(
                "select run_id, area from visits where entered <= ? and (left is null or left >= ?) order by entered desc limit 1",
                (event.time, event.time),
            ).fetchone()
            if visit is not None and self._store_reward(visit["run_id"], visit["area"], event):
                added += 1
        return added

    def backfill_defeats(self, lines: Any, speakers: set[str], defeats: dict[tuple[str, str], dict[str, Any]], run_id: int) -> int:
        """Store the boss defeats (Content.defeat_lines) in log lines read before those lines were
        parsed, for one run only: a defeat counts when it falls inside one of the run's visits to the
        boss's zone, as _on_defeat would have counted it live. A boss already confirmed, or that the
        player said is not beaten (confirmed = 0), is left alone, so running it again changes nothing.
        Returns how many defeats were added."""
        from .logwatch import parse_line

        who = {speaker for speaker, _start in defeats}
        added = 0
        for line in lines:
            if not any(f"{speaker}:" in line for speaker in who):
                continue
            event = parse_line(line, speakers, defeats)
            if event is None or event.kind != "defeat":
                continue
            visit = self.db.execute(
                "select area from visits where run_id = ? and entered <= ? and (left is null or left >= ?) order by entered desc limit 1",
                (run_id, event.time, event.time),
            ).fetchone()
            zones = event.data.get("zones") or []
            if visit is None or (zones and visit["area"] not in zones):
                continue
            row = self.db.execute("select confirmed from bosses where run_id = ? and name = ?", (run_id, event.data["boss"])).fetchone()
            if row is not None and row["confirmed"] is not None:
                continue
            self.db.execute(
                "insert into bosses (run_id, name, area, first_seen, confirmed) values (?, ?, ?, ?, ?) "
                "on conflict (run_id, name) do update set first_seen = coalesce(bosses.first_seen, excluded.first_seen), "
                "area = coalesce(bosses.area, excluded.area), confirmed = excluded.confirmed",
                (run_id, event.data["boss"], visit["area"], event.time, event.time),
            )
            added += 1
        return added

    def passives_spent(self, run_id: int) -> int:
        row = self.db.execute(
            "select coalesce(sum(case when allocated then 1 else -1 end), 0) from passives where run_id = ?", (run_id,)
        ).fetchone()
        return int(row[0])

    def passive_counts(self, run_id: int) -> dict[str, int]:
        """How many times each node is allocated now, from 0 to 2: the allocations the log saw minus
        the refunds. A node of the shared tree can be allocated only once, so a node at 2 is taken
        in both weapon sets."""
        rows = self.db.execute("select node, allocated from passives where run_id = ? order by time, rowid", (run_id,))
        counts: dict[str, int] = {}
        for row in rows:
            counts[row["node"]] = min(max(counts.get(row["node"], 0) + (1 if row["allocated"] else -1), 0), 2)
        return {node: count for node, count in counts.items() if count}

    def passives_allocated(self, run_id: int) -> set[str]:
        """The node ids the log left allocated: for each node its last line decides, so a node the
        log names twice (a respec, a weapon set swap) is counted once."""
        rows = self.db.execute("select node, allocated from passives where run_id = ? order by time, rowid", (run_id,))
        last = {row["node"]: row["allocated"] for row in rows}
        return {node for node, allocated in last.items() if allocated}

    def _on_filter(self, event: Event) -> bool:
        self.last_filter = {**event.data, "time": event.time}
        self.set_meta("last_filter", json.dumps(self.last_filter))
        return True

    def _on_game_start(self, event: Event) -> bool:
        """The game was closed before this, so nothing was played from its last line until a zone is entered."""
        closed = min(event.time, (self.line_before or event.time) + quiet_seconds())
        self._close_visit(closed)
        self.close_afk(closed)
        self.afk_flag = False
        self.afk = self.idle
        self.game_start = event.time
        self.set_meta("game_start", event.time)
        return True

    # Steps ticked or unticked by hand; they override the automatic state of that one step.

    def set_step(self, run_id: int, area: str, step: str, done: bool | None) -> None:
        if done is None:
            self.db.execute("delete from step_marks where run_id = ? and area = ? and step = ?", (run_id, area, step))
            return
        self.db.execute(
            "insert or replace into step_marks (run_id, area, step, done, updated) values (?, ?, ?, ?, ?)",
            (run_id, area, step, 1 if done else 0, time.time()),
        )

    def step_marks(self, run_id: int, area: str) -> dict[str, bool]:
        rows = self.db.execute("select step, done from step_marks where run_id = ? and area = ?", (run_id, area))
        return {row["step"]: bool(row["done"]) for row in rows}

    # Corrections from the tablet: general for a zone, or for one instance (its seed) only.

    def set_override(self, area: str, exit_at: str | None, note: str | None, seed: str | None = None) -> None:
        scope = seed or ""
        current = self.db.execute("select exit_at, note from zone_overrides where area = ? and seed = ?", (area, scope)).fetchone()
        exit_at = exit_at if exit_at is not None else (current["exit_at"] if current else None)
        note = note if note is not None else (current["note"] if current else None)
        if not exit_at and not note:
            self.db.execute("delete from zone_overrides where area = ? and seed = ?", (area, scope))
            return
        self.db.execute(
            "insert or replace into zone_overrides (area, seed, exit_at, note, updated) values (?, ?, ?, ?, ?)",
            (area, scope, exit_at or None, note or None, time.time()),
        )

    def override(self, area: str, seed: str | None = None) -> dict[str, Any] | None:
        """The correction for a zone: the general one with this instance's own fields on top."""
        rows = {
            row["seed"]: row
            for row in self.db.execute("select seed, exit_at, note from zone_overrides where area = ? and seed in ('', ?)", (area, seed or ""))
        }
        if not rows:
            return None
        out: dict[str, Any] = {"exit_at": None, "note": None, "scope": {}}
        for scope in ("", seed or ""):
            row = rows.get(scope)
            if row is None:
                continue
            for key in ("exit_at", "note"):
                if row[key]:
                    out[key] = row[key]
                    out["scope"][key] = "instance" if scope else "general"
        return out

    def overrides(self) -> list[dict[str, Any]]:
        rows = self.db.execute("select area, seed, exit_at, note, updated from zone_overrides order by area, seed")
        return [{**dict(row), "scope": "instance" if row["seed"] else "general"} for row in rows]

    def reset_override(self, area: str, seed: str | None = None, every_scope: bool = False) -> int:
        """Remove a correction: the general one, one instance's (seed) or, with every_scope, all of them."""
        if every_scope:
            cursor = self.db.execute("delete from zone_overrides where area = ?", (area,))
        else:
            cursor = self.db.execute("delete from zone_overrides where area = ? and seed = ?", (area, seed or ""))
        return cursor.rowcount

    # AFK

    def _on_afk(self, event: Event) -> bool:
        self.afk_flag = bool(event.data["on"])
        self._sync_afk(event.time, "flag")
        if self.afk_flag:
            self._close_visit(event.time)
        else:
            self._resume_visit(event.time)
        return True

    def note_input(self, last_input: float | None, now: float | None = None) -> bool:
        """Called with the time of the last controller input (None when no controller is watched).
        The player is idle once nothing was pressed for AFK_IDLE_SECONDS; a zone change or passive
        point in the log also counts as the player being there. The AFK interval then starts at the
        last input, not when the threshold passed, so the whole time away is counted as AFK.
        Returns True when AFK changed."""
        now = now or time.time()
        self.controller = last_input is not None
        if last_input is None:
            idle, since = False, now
        else:
            active = max(last_input, self.last_action or 0)
            limit = afk_idle_seconds()
            idle = now - active >= limit
            since = active
        if idle == self.idle:
            return False
        self.idle = idle
        return self._sync_afk(min(since, now), "idle")

    def _sync_afk(self, when: float, reason: str) -> bool:
        """Open or close the stored AFK interval to match the flag and the idle state."""
        on = self.afk_flag or self.idle
        changed = on != self.afk
        self.afk = on
        if on:
            self._open_afk(when, reason)
        else:
            self.close_afk(when)
        return changed

    def _open_afk(self, when: float, reason: str) -> None:
        if self.afk_since() is not None:
            return
        run = self.playing_run()
        # Outside a run AFK still counts, for the endgame (run 0): mapping's XP per hour leaves it out.
        self.db.execute("insert into afk (run_id, started, reason) values (?, ?, ?)", (run["id"] if run is not None else 0, when, reason))

    def close_afk(self, when: float) -> None:
        """End the open AFK interval, if any. It never ends before it started."""
        self.db.execute("update afk set ended = max(started, ?) where ended is null", (when,))

    def afk_since(self) -> float | None:
        row = self.db.execute("select started from afk where ended is null order by id desc limit 1").fetchone()
        return row[0] if row else None

    def afk_pieces(self, run_id: int, until: float | None = None, visits: list[Any] | None = None) -> list[dict[str, Any]]:
        """A run's AFK time as the parts of its AFK intervals that fall inside zone visits, oldest
        first. AFK outside observed play time (an unknown gap, or quiet past the cutoff) is left
        out, so these seconds are always part of the zone, act and run times they are shown next to."""
        end = until or self.cutoff()
        visits = visits if visits is not None else self.visits(run_id)
        pieces = []
        for row in self.db.execute("select started, ended, reason from afk where run_id = ? order by started", (run_id,)).fetchall():
            stop = row["ended"] if row["ended"] is not None else end
            for visit in visits:
                low = max(row["started"], visit["entered"])
                high = min(stop, visit["left"] if visit["left"] is not None else end)
                if high > low:
                    pieces.append({"start": low, "end": high, "seconds": high - low, "area": visit["area"], "reason": row["reason"]})
        return pieces

    def afk_seconds(self, run_id: int, until: float | None = None) -> float:
        return sum(piece["seconds"] for piece in self.afk_pieces(run_id, until))

    # Reading runs back

    def visits(self, run_id: int) -> list[sqlite3.Row]:
        return self.db.execute("select * from visits where run_id = ? order by entered, id", (run_id,)).fetchall()

    def unknown_gaps(self, run_id: int) -> list[dict[str, Any]]:
        """Silences of SILENCE_SECONDS or more inside a run: not counted, and not known to be breaks."""
        rows = self.db.execute("select started, ended from gaps where run_id = ? order by started", (run_id,))
        return [{"start": row["started"], "end": row["ended"], "seconds": row["ended"] - row["started"]} for row in rows]

    def played_seconds(self, run_id: int, now: float | None = None) -> float:
        """Observed play time in a run: the sum of zone visits, so unknown gaps and days between sessions do not count."""
        now = self.cutoff(now)
        row = self.db.execute(
            "select coalesce(sum(max(coalesce(left, ?) - entered, 0)), 0) from visits where run_id = ?", (now, run_id)
        ).fetchone()
        return float(row[0])

    def played_until(self, run_id: int, moment: float) -> float:
        """Time played in a run before a moment (sum of visit time up to it)."""
        row = self.db.execute(
            "select coalesce(sum(min(coalesce(left, ?), ?) - entered), 0) from visits where run_id = ? and entered < ?",
            (moment, moment, run_id, moment),
        ).fetchone()
        return float(row[0])

    def first_entry(self, run_id: int, area: str) -> float | None:
        row = self.db.execute("select min(entered) from visits where run_id = ? and area = ?", (run_id, area)).fetchone()
        return row[0]

    def runs(self, limit: int = 50, status: str | None = None) -> list[dict[str, Any]]:
        out = []
        query = "select * from runs" + (" where status = ?" if status else "") + " order by id desc limit ?"
        for run in self.db.execute(query, (status, limit) if status else (limit,)).fetchall():
            deaths = self.db.execute("select count(*) from deaths where run_id = ?", (run["id"],)).fetchone()[0]
            row = {**dict(run), "partial": bool(run["partial"]), "seconds": round(self.played_seconds(run["id"])), "deaths": deaths}
            out.append(row)
        return out

    def bosses_seen(self, run_id: int) -> dict[str, dict[str, Any]]:
        return {row["name"]: {**dict(row), "status": boss_status(row)} for row in self.db.execute("select * from bosses where run_id = ?", (run_id,))}

    def act_start(self, run_id: int, act: str) -> float | None:
        for visit in self.visits(run_id):
            if act_of(visit["area"]) == act:
                return visit["entered"]
        return None

    def zone_times(self, run_id: int, until: float | None = None) -> dict[str, dict[str, Any]]:
        """Per area: total seconds, entries (resume visits after an unknown gap are not entries), and first entry, for one run."""
        now = until or self.cutoff()
        out: dict[str, dict[str, Any]] = {}
        for visit in self.visits(run_id):
            seconds = (visit["left"] if visit["left"] is not None else now) - visit["entered"]
            entry = out.setdefault(
                visit["area"],
                {"area": visit["area"], "seconds": 0.0, "entries": 0, "resumes": 0, "first": visit["entered"], "areaLevel": visit["area_level"], "charLevel": visit["char_level"]},
            )
            entry["seconds"] += max(seconds, 0)
            if visit["reason"] == "resume":
                entry["resumes"] += 1
            else:
                entry["entries"] += 1
        return out
