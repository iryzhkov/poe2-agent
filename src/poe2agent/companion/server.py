"""The companion web server: follows the game log and serves the live page to an iPad.

One process: a background task reads new log lines twice a second and updates the run tracker,
and connected pages get the new state pushed over Server-Sent Events. Between events it does
nothing, so it stays out of the game's way.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import sqlite3
import stat
import sys
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Any, AsyncIterator

from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .. import arbitrage, economy_snapshots, loot_policy
from ..library import MAX_WAYSTONE_TIER
from ..filter_store import PlanStore, recover_filter_writes
from .. import (bulk_items, item_check, mapping_mods, paths, search_goals, search_plan, settings,
               stash_bands, study_queue, trade_study, vendor, vendor_targets)
from . import glasses
from . import maps as maps_view
from . import plan as build_plan_view
from . import trade as trade_panel
from .areas import is_town
from .content import Content
from .database_backups import DatabaseBackups
from .filter_manager import PreviewTokens, manager_routes
from .filter_reminder import FilterReminder
from .game_process import GameProcess
from .trusted_hosts import TrustedHosts
from .inputwatch import ControllerWatch
from .journal import Journal
from .logwatch import UNMATCHED_LOADING_LIMIT, LogTailer, is_chat, line_time, parse_line
from .stage import FilterStage
from .tracker import BOSS_STATUSES, PERSISTED_OBSERVATION, Tracker
from .trials import for_tracker as trials_for, historical_trial_version
from .views import run_report, snapshot

WEB_DIR = Path(__file__).parent / "web"
POLL_SECONDS = 0.5
HEARTBEAT_SECONDS = 10
# How long a stream may hold up a restart: a page reconnects by itself, so open streams are cut.
SHUTDOWN_GRACE_SECONDS = 2
VENDOR_COPY_INTERVAL = 3
# How much of the log before the saved offset the boss-defeat backfill reads: a whole campaign run's
# lines fit with room to spare, and an old log of many leagues is never read in full.
DEFEAT_BACKFILL_BYTES = 256 * 1024 * 1024


def log_path() -> Path:
    """The game log to follow: POE2AGENT_CLIENT_LOG, game.client_log in the settings, or detected."""
    return paths.client_log()


class Companion:
    def __init__(
        self,
        db_path: Path | None = None,
        log: Path | None = None,
        content: Content | None = None,
        controller: ControllerWatch | None = None,
    ) -> None:
        recover_filter_writes()
        db_path = db_path or paths.home() / "companion.db"
        self.backups = DatabaseBackups(db_path)
        try:
            recovery = self.backups.prepare()
        except (sqlite3.Error, OSError):
            print("companion: database recovery could not finish; startup will retry with the existing files", flush=True)
            raise
        self.tracker = Tracker(db_path)
        if recovery:
            self.tracker.set_meta("database_recovery", recovery)
            self.tracker.set_meta("database_recovery_at", time.time())
            self.tracker.commit()
            print(f"companion: {recovery}", flush=True)
        # Anything with poll() returning the time of the last controller input (or None). Without
        # one, AFK comes from the game's own flag alone.
        self.controller = controller
        # The stored AFK interval is reconciled after the log backlog is read (catch_up), because
        # only the backlog says whether the game kept running while the server was stopped.
        self.content = content or Content()
        self.tracker.content_revision = self.content.revision
        self.tracker.boss_zones = self.content.boss_zones()
        self.speakers = self.content.known_speakers()
        self.defeats = self.content.defeat_lines()
        offset = self.tracker._meta("log_offset")
        self.tailer = LogTailer(log or log_path(), int(offset) if offset else None)
        self._resolve_log = log is None
        self._log_warning = None
        inode = self.tracker._meta("log_inode")
        self.tailer.inode = int(inode) if inode else None
        self.tailer.anchor = self.tracker._meta("log_anchor")
        self.listeners: set[asyncio.Queue[str]] = set()
        # Notable moments for agents that follow the run; written only when something changes.
        self.journal = Journal(self.tracker, self.content)
        # The Trial of the Sekhemas and the Trial of Chaos: runs, floors, rooms and rounds (companion.trials).
        self.trials = trials_for(self.tracker)
        self.filter_stage = FilterStage()
        self.filter_reminder = FilterReminder(self.filter_stage)
        self.previews = PreviewTokens()
        self.economy_snapshotter = economy_snapshots.Snapshotter()
        self.game_process = GameProcess()
        self._saved = self._cursor()
        self._observed = tuple(getattr(self.tracker, key) for key in PERSISTED_OBSERVATION)
        self._running = self._clocks()
        self._live = True  # False while catch_up reads the backlog
        self._tasks: set[asyncio.Task[Any]] = set()
        # vendor.auto_copy in the settings; POE2AGENT_VENDOR_AUTO_COPY=0 turns it off as before.
        self._vendor_auto_copy = bool(settings.get("vendor.auto_copy"))
        self._vendor_band: tuple[int, str] | None = None  # (run id, first vendor search) last copied
        self._last_vendor_copy: tuple[str, float] | None = None
        self._vendor_copy_lock = asyncio.Lock()
        self.last_search_sent: dict[str, Any] | None = None
        self.sell_progress: dict[tuple[str, str | None], dict[str, Any]] = {}
        # Copy receipts of stash search cards, by card id; a receipt counts only while the card's
        # search is unchanged.
        self.stash_receipts: dict[str, dict[str, Any]] = {}
        # Path of Building starts on the first item check, not with the server.
        self.item_checker = item_check.PobCheck()

    def poll(self, now: float | None = None, inputs: bool = True, live: bool = True) -> bool:
        """Process new log lines and the controller's idle time; True when the page should update.
        live is False for the backlog read at startup, whose game starts are history."""
        memory, journal_memory = self.tracker.memory(), self.journal.memory()
        cursor = self.tailer.offset, self.tailer.inode, self.tailer.anchor
        try:
            return self._poll(now, inputs, live)
        except Exception:
            self.tracker.db.rollback()
            self.tracker.restore(memory)
            self.journal.restore(journal_memory)
            self.tailer.offset, self.tailer.inode, self.tailer.anchor = cursor
            raise

    def _cursor(self) -> tuple[int, float | None, int | None, str | None]:
        return self.tailer.offset or 0, self.tracker.last_line, self.tailer.inode, self.tailer.anchor

    def _log_problem(self) -> str | None:
        path = self.tailer.path
        try:
            mode = path.stat().st_mode
        except FileNotFoundError:
            return "Waiting for the game log"
        except OSError:
            return "The game log cannot be read"
        if not stat.S_ISREG(mode) or not os.access(path, os.R_OK):
            return "The game log cannot be read"
        return None

    def _poll(self, now: float | None, inputs: bool, live: bool) -> bool:
        changed = False
        self._live = live
        self._entered_vendor_zone = False
        self._activity = 0  # lines in this poll that are not player chat
        db = self.tracker.db
        warn_before = self.tracker.log_format_warning()
        log_warning = self._log_problem()
        skipped = []
        for line in (() if log_warning else self.tailer.read()):
            # Each line is applied on its own savepoint inside one transaction that also saves the
            # log offset below: a line that fails is skipped without undoing the others, and the
            # saved offset never points past a line whose changes were not stored.
            if not db.in_transaction:
                db.execute("begin")
            db.execute("savepoint line")
            memory, journal_memory = self.tracker.memory(), self.journal.memory()
            activity, town_entry = self._activity, self._entered_vendor_zone
            try:
                changed = self._apply_line(line) or changed
            except (OSError, sqlite3.OperationalError, MemoryError):
                raise  # the batch can succeed when its environment recovers
            except Exception:
                db.execute("rollback to line")
                self.tracker.restore(memory)  # undo the in-memory part too, such as the line's time
                self.journal.restore(journal_memory)
                self._activity, self._entered_vendor_zone = activity, town_entry
                try:
                    event = parse_line(line, self.speakers, self.defeats)
                except (ValueError, OverflowError, OSError):
                    event = None
                skipped.append(event.kind if event else "unrecognised")
            db.execute("release line")
        self.tracker.heartbeat(now)  # lets the MCP tools and the CLI tell a live server from stale data
        if inputs and self.controller is not None:
            watched = self.tracker.controller
            changed = self.tracker.note_input(self.controller.poll(), now or time.time()) or changed
            changed = changed or watched != self.tracker.controller
            self.journal.check_afk(now or time.time())
        if self._activity and self.tracker.is_running(now):
            # Time-based reminders only on new log activity: a quiet log writes nothing to the journal.
            self.journal.tick(now or time.time())
        observed = tuple(getattr(self.tracker, key) for key in PERSISTED_OBSERVATION)
        if observed != self._observed:  # the MCP tools and the CLI read this from the database
            self.tracker.save_observation()
        saved = self._cursor()
        if saved != self._saved:  # nothing is written while the log is quiet
            self.tracker.set_meta("log_offset", saved[0])
            if self.tailer.inode is not None:
                self.tracker.set_meta("log_inode", self.tailer.inode)
            if saved[1] is not None:
                self.tracker.set_meta("last_line", saved[1])
            if saved[3] is not None:
                self.tracker.set_meta("log_anchor", saved[3])
        if live:
            changed = self.filter_reminder.observe(self.tracker) or changed
        warning = self.tracker.log_format_warning()
        running = self._clocks(now)
        if self.tracker.db.in_transaction:
            self.tracker.commit()
        self._observed, self._saved = observed, saved
        for kind in skipped:
            print(f"companion: skipped a log line ({kind})", flush=True)
        if log_warning != self._log_warning:
            self._log_warning = log_warning
            changed = True
            print(f"companion: {log_warning or 'Following the game log again'} ({self.tailer.path})", flush=True)
        if warning != warn_before:
            changed = True
            if warning:
                print(f"companion: {warning}", flush=True)
        if running != self._running:  # the game went quiet or came back, or its clocks did: the page must know
            self._running, changed = running, True
        return changed

    def _clocks(self, now: float | None = None) -> tuple[bool, bool]:
        return self.tracker.is_running(now), self.tracker.ticking(now)

    def _apply_line(self, line: str) -> bool:
        changed = False
        if is_chat(line, self.speakers):
            # Player chat is not stored, does not count as play and writes nothing to the journal;
            # its time only shows that the game is running.
            when = line_time(line)
            return self.tracker.note_time(when) if when is not None else False
        self._activity += 1
        when = line_time(line)
        if when is not None:
            changed = self.tracker.note_time(when)
        event = parse_line(line, self.speakers, self.defeats)
        if event is not None and event.kind in ("loading", "zone", "game_start"):
            unmatched = int(self.tracker._meta("unmatched_loading") or 0)
            count = min(UNMATCHED_LOADING_LIMIT, unmatched + 1) if event.kind == "loading" else 0
            if count != unmatched:
                self.tracker.set_meta("unmatched_loading", count)
        before = self.journal.before(event)
        # The trials read the line before the tracker, so a zone line still has the area it leaves.
        changed = trials_for(self.tracker).handle(line, event, when, self.tracker.area) or changed
        handled = False
        if event is not None:
            handled = self.tracker.handle(event)
            changed = handled or changed
        self.journal.after_line(event, handled, before, when, changed)
        if self._live and handled and event is not None and event.kind == "zone" and is_town(event.data["area"]):
            self._entered_vendor_zone = True
        return changed

    def backfill_rewards(self) -> None:
        """Once per database: the rewards in the part of the log read before rewards were parsed
        (up to the saved offset; what comes after is read as usual)."""
        if self.tracker._meta("rewards_backfill") == "1":
            return
        end = self.tailer.offset or 0
        if end:
            try:
                with self.tailer.path.open("rb") as handle:
                    head = handle.read(end)
            except OSError:
                return  # no log to read: try again on the next start
            self.backups.before_change("rewards backfill:1")
            self.tracker.backfill_rewards(raw.decode("utf-8", errors="replace") for raw in head.split(b"\n"))
        self.tracker.set_meta("rewards_backfill", "1")
        self.tracker.commit()

    def backfill_defeats(self) -> None:
        """Once per run and set of known defeat lines: the boss defeats in the part of the log read
        before those lines were parsed (up to the saved offset), for the current run or else the last
        one, so a campaign finished or a boss beaten in older lines counts too. Only the last
        DEFEAT_BACKFILL_BYTES before the offset are read, a line at a time."""
        run = self.tracker.active_run() or self.tracker.last_run()
        end = self.tailer.offset or 0
        if run is None or not end or not self.defeats:
            return
        digest = hashlib.sha1(repr(sorted(self.defeats)).encode("utf-8")).hexdigest()[:12]
        key = f"{run['id']}:{digest}"
        if self.tracker._meta("defeats_backfill") == key:
            return
        self.backups.before_change(f"defeats backfill:{digest}")
        start = max(0, end - DEFEAT_BACKFILL_BYTES)
        try:
            with self.tailer.path.open("rb") as handle:
                handle.seek(start)
                if start:
                    handle.readline()  # the part of a line before the window

                def lines() -> Any:
                    while handle.tell() < end:
                        raw = handle.readline()
                        if not raw:
                            return
                        yield raw.decode("utf-8", errors="replace").rstrip("\r\n")

                self.tracker.backfill_defeats(lines(), self.speakers, self.defeats, run["id"])
        except OSError:
            return  # no log to read: try again on the next start
        self.tracker.set_meta("defeats_backfill", key)
        self.tracker.commit()

    def backfill_trials(self) -> None:
        """Replay trials from before the saved cursor without changing the recorded campaign."""
        if self.tracker._meta("trials_backfill") == "1":
            return
        end = self.tailer.offset or 0
        if end:
            try:
                handle = self.tailer.path.open("rb")
            except OSError:
                return
            with handle, TemporaryDirectory(dir=self.tracker.path.parent, prefix=".trials-") as directory:
                self.backups.before_change("trials backfill:1")
                replay = Tracker(Path(directory) / "replay.db")
                try:
                    trials = trials_for(replay)
                    trials.version_at = historical_trial_version
                    while handle.tell() < end:
                        raw = handle.readline(end - handle.tell())
                        if not raw.endswith(b"\n"):
                            break
                        line = raw.rstrip(b"\r\n").decode("utf-8", errors="replace")
                        if is_chat(line, self.speakers):
                            continue
                        try:
                            when, event = line_time(line), parse_line(line)
                        except ValueError:
                            continue  # unreadable timestamp
                        if when is not None:
                            replay.note_time(when)
                        trials.handle(line, event, when, replay.area)
                        if event is not None:
                            replay.handle(event)
                    self._import_trials(replay.db)
                finally:
                    replay.close()
        self.tracker.set_meta("trials_backfill", "1")
        self.tracker.commit()

    def _import_trials(self, replay: sqlite3.Connection) -> None:
        db = self.tracker.db
        db.execute(
            "create temp table if not exists trial_backfill as select * from trial_runs where 0"
        )
        rows = replay.execute("select * from trial_runs order by started")
        placeholders = ", ".join("?" for _ in rows.description)
        db.executemany(f"insert into trial_backfill values ({placeholders})", rows)
        columns = ", ".join(col[0] for col in rows.description if col[0] != "id")
        db.execute(
            f"insert into trial_runs ({columns}) select {columns} from trial_backfill old "
            "where not exists (select 1 from trial_runs seen where seen.kind = old.kind and seen.started = old.started) "
            "and (old.outcome != 'active' or not exists (select 1 from trial_runs where outcome = 'active'))"
        )
        db.execute("drop table trial_backfill")

    def catch_up(self) -> None:
        """Read everything already in the log, so earlier runs are known on the first start."""
        if not self._log_problem():
            self.tailer.validate_offset()
            self.backfill_rewards()
            self.backfill_defeats()
            self.backfill_trials()
        while True:
            before = self._cursor()
            self.poll(inputs=False, live=False)  # old log lines say nothing about the controller now
            if self._cursor() == before:
                break
        self.reconcile_afk()
        self.backups.daily()

    def reconcile_afk(self) -> None:
        """Match the stored AFK interval to the AFK state restored from the last process, once the
        backlog is read. While the game keeps writing, an AFK interval carries on across a restart
        (gaps inside the backlog already ended it at the last line before them, in note_time);
        when the game is quiet it ends where played time does."""
        tracker = self.tracker
        open_since = tracker.afk_since()
        if not tracker.is_running():
            tracker.close_afk(tracker.cutoff())
        elif tracker.afk and open_since is None and tracker.last_line:
            tracker._open_afk(tracker.last_line, "flag" if tracker.afk_flag else "idle")
        elif not tracker.afk and open_since is not None:
            tracker.close_afk(tracker.cutoff())
        tracker.commit()

    def canonical_area(self, area: str) -> str:
        """The zone id the content uses for an area, so corrections made in an alias zone are found again."""
        if not area:
            raise HTTPException(400, "area is required")
        zone = self.content.zone(area)
        return zone["id"] if zone else area

    async def copy_search(self, regex: str) -> str | None:
        async with self._vendor_copy_lock:
            return await asyncio.to_thread(vendor.copy_to_clipboard, regex)

    async def _send_mapping_search(self, result: dict, name: str) -> str | None:
        error = await asyncio.to_thread(vendor.copy_to_clipboard, result["regex"])
        if error is None:
            self.last_search_sent = {"name": name, "depth": result["depth"]}
            self.broadcast()
        return error

    async def copy_mapping_search(self, result: dict, name: str) -> str | None:
        async with self._vendor_copy_lock:
            return await self._send_mapping_search(result, name)

    def _copy_recently(self, regex: str) -> bool:
        now = monotonic()
        if self._last_vendor_copy:
            previous, when = self._last_vendor_copy
            if previous == regex and now - when < VENDOR_COPY_INTERVAL:
                return True
        self._last_vendor_copy = (regex, now)
        return False

    async def _auto_copy_mapping_search(self) -> None:
        try:
            async with self._vendor_copy_lock:
                result = await asyncio.to_thread(_search_store().compile)
                if not self.tracker.mapping() or "hideout" not in (self.tracker.area or "").casefold():
                    return
                if not result["regex"]:
                    print(f"companion: mapping search: {', '.join(result['notes'])}", flush=True)
                elif not self._copy_recently(result["regex"]):
                    if error := await self._send_mapping_search(result, result["name"]):
                        print(f"companion: mapping search: {error}", flush=True)
        except (OSError, ValueError) as exc:
            print(f"companion: mapping search: {exc}", flush=True)

    async def copy_vendor_search(self, search: vendor.VendorSearch) -> str | None:
        return await self.copy_search(search.regex)

    async def _auto_copy_vendor_search(self, search: vendor.VendorSearch) -> None:
        if error := await self.copy_vendor_search(search):
            print(f"companion: vendor search: {error}", flush=True)

    def vendor_class(self) -> str | None:
        """The base class whose vendor targets apply: the run's character, else the last one seen."""
        run = self.tracker.playing_run()
        name = run["class"] if run is not None else self.tracker._meta("char_class")
        return build_plan_view.base_class(name) or name or None

    def vendor_level(self) -> int:
        run = self.tracker.playing_run()
        return (run["level"] if run is not None else self.tracker.last_character_level()) or 1

    def campaign_vendor_families(self) -> frozenset[str] | None:
        loaded = self.filter_stage.loaded(self.tracker.last_filter, self.tracker.game_start)
        plan = self.filter_stage.active_profile(loaded)
        campaign = (plan or {}).get("policy", {}).get("campaign")
        return vendor_targets.weapon_families(campaign.get("weapons", [])) if campaign is not None else None

    def mapping_spell_minimum(self) -> int:
        if not self.tracker.mapping():
            return 0
        mapping = PlanStore().shared_policy().get("mapping", {})
        tier = maps_view.tier(self.tracker.mapping_area_level())
        if tier is not None:
            mapping = loot_policy.mapping_settings_at(mapping, min(tier, MAX_WAYSTONE_TIER))
        return mapping.get("spell_levels", 0)

    def current_vendor_search(self) -> vendor_targets.TargetSearch | None:
        """The vendor search (vendor_targets: the class's picks, or the profile's search) during a run
        or in town; None while mapping."""
        if self.tracker.mapping():
            return None
        if self.tracker.playing_run() is not None or is_town(self.tracker.area or ""):
            return vendor_targets.search(self.vendor_level(), self.vendor_class(), families=self.campaign_vendor_families())
        return None

    def schedule_vendor_copy(self, town_entry: bool = False) -> None:
        if not self._vendor_auto_copy:
            return
        if self.tracker.mapping():
            self._vendor_band = None
            if town_entry and "hideout" in (self.tracker.area or "").casefold():
                self._track_copy(self._auto_copy_mapping_search())
            return
        run = self.tracker.playing_run()
        if run is None:
            self._vendor_band = None
            if not town_entry:
                return
        search = vendor_targets.search(self.vendor_level(), self.vendor_class(), families=self.campaign_vendor_families())
        if run is not None:
            # The first search changes with the band, with the picks and when a pick's mod starts to
            # roll at the character's level: each is a new search to copy.
            key = (run["id"], search.regex)
            band_changed = key != self._vendor_band
            self._vendor_band = key
            if not (band_changed or town_entry):
                return
        if search.regex and not self._copy_recently(search.regex):
            self._track_copy(self._auto_copy_vendor_search(search))

    async def check_item(self, text: str) -> dict[str, Any]:
        """Check copied item text against the companion's searches and the saved build. Both run on
        worker threads; PoB gets item_check.POB_TIMEOUT seconds, and a slow PoB only adds a note."""
        vendor_search = self.current_vendor_search()
        searches = asyncio.to_thread(item_check.collect_searches, _search_store, vendor_search)

        async def pob() -> tuple[dict[str, Any] | None, list[str]]:
            try:
                return await asyncio.wait_for(asyncio.to_thread(self.item_checker.run, text), item_check.POB_TIMEOUT), []
            except (TimeoutError, asyncio.TimeoutError):
                return None, [f"Path of Building did not answer within {item_check.POB_TIMEOUT:.0f} s. "
                              "It may still be starting; tap again in a moment."]
            except Exception as exc:  # noqa: BLE001 - the search part of the check is still useful
                return None, [f"Path of Building failed: {str(exc)[:200]}"]

        rows, (result, notes) = await asyncio.gather(searches, pob())
        return item_check.report(text, rows, result, notes)

    def _track_copy(self, copy: Any) -> None:
        task = asyncio.create_task(copy)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def state(self) -> dict[str, Any]:
        state = snapshot(self.tracker, self.content, filter_stage=self.filter_stage)
        process = self.game_process.running()
        state["game"].update(
            process=process,
            offline=process is False or (process is None and state["game"]["quietSeconds"] > 0),
            logPath=str(self.tailer.path),
            logWarning=self._log_warning or self.tracker.log_format_warning(),
        )
        if state["game"]["offline"] and (warning := state.get("filterWarning")):
            state["filterWarning"] = None if warning["kind"] == "reload" else {
                key: value for key, value in warning.items() if key != "reload"
            }
        recovery_at = float(self.tracker._meta("database_recovery_at") or 0)
        if time.time() - recovery_at < 3 * 86400:
            state["databaseRecovery"] = self.tracker._meta("database_recovery")
        if reminder := self.filter_reminder.message(self.tracker):
            state["filterReminder"] = reminder
        state["mapping"] = self.tracker.mapping()
        state["lastSearchSent"] = self.last_search_sent
        maps = state.get("maps")
        if maps and maps.get("kind") == "hideout":
            # The keep search switch: the mapping keep searches, the first of them copied on
            # hideout entry while it is the selected goal (_auto_copy_mapping_search).
            maps["keepSearch"] = maps_view.keep_switch(
                _search_store().settings.get("selected", search_goals.DEFAULT_GOAL))
        if search := self.current_vendor_search():
            state["vendorSearch"] = search.json()
        # Sound for a device that has not chosen yet; a device's own choice is kept in its browser.
        current = settings.current()
        state["prefsDefaults"] = {"on": current.get("companion.sound.enabled"), "volume": current.get("companion.sound.volume")}
        return state

    def broadcast(self) -> None:
        if not self.listeners:
            return  # nobody has the page open: do not build a state nobody reads
        payload = json.dumps(self.state())
        for queue in list(self.listeners):
            while queue.qsize() >= 5:  # a slow tablet gets the newest state, not old ones
                queue.get_nowait()
            queue.put_nowait(payload)

    async def watch(self) -> None:
        process = self.game_process.running()
        backup_check = monotonic() + 60
        log_check = monotonic()
        while True:
            try:
                if monotonic() >= log_check and self._log_warning:
                    log_check = monotonic() + 5
                    if self._resolve_log:
                        self.tailer.path = log_path()
                    if not self._log_problem():
                        self.catch_up()
                        self.broadcast()
                if monotonic() >= backup_check:
                    backup_check = monotonic() + 60
                    await asyncio.to_thread(self.backups.daily)
                # New lines arrive a few at a time, so polling on the event loop is cheap and keeps
                # every database access on one thread.
                changed = self.poll()
                if changed:
                    self.schedule_vendor_copy(town_entry=self._entered_vendor_zone)
                current_process = self.game_process.running()
                if changed or current_process != process:
                    process = current_process
                    self.broadcast()
            except Exception as exc:  # noqa: BLE001 - keep following the log after a bad line
                print(f"companion: {exc}", flush=True)
            await asyncio.sleep(POLL_SECONDS)


COMPASS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW", "C")


async def _body(request: Request) -> dict[str, Any]:
    """The JSON object in a request, or a 400 error."""
    raw = await request.body()
    if not raw:
        return {}
    try:
        body = json.loads(raw)
    except ValueError as exc:
        raise HTTPException(400, "body must be JSON") from exc
    if not isinstance(body, dict):
        raise HTTPException(400, "body must be a JSON object")
    return body


def _text(body: dict[str, Any], key: str, limit: int, required: bool = False) -> str | None:
    value = body.get(key)
    if value is None:
        if required:
            raise HTTPException(400, f"{key} is required")
        return None
    if not isinstance(value, str):
        raise HTTPException(400, f"{key} must be a string")
    return value[:limit]


def _search_store() -> search_goals.SearchGoals:
    return search_goals.SearchGoals(search_goals.game_data())


def _search_options(query: Any) -> dict:
    store = _search_store()
    item_class = query.get("item_class")
    if query.get("guided") == "1":
        if item_class is None:
            return {"slots": store.guided_classes()}
        return store.guided_options(item_class, query.get("defence"))
    if item_class is None:
        return {"classes": [{"id": key, "name": label} for key, label in store.classes.items()]}
    return {
        "bases": store.bases(item_class),
        "mods": store.available(item_class, query.get("base") or None, int(query.get("item_level", search_goals.DEFAULT_LEVEL))),
    }


def create_app(companion: Companion | None = None) -> Starlette:
    companion = companion or Companion(controller=ControllerWatch())

    def write(change: Any) -> Response:
        """Apply a change to companion data in one transaction: all of it or, on error, none."""
        journal_memory = companion.journal.memory()
        try:
            result = change()
            companion.journal.after_change()
            companion.tracker.commit()
        except Exception:
            companion.tracker.db.rollback()
            companion.journal.restore(journal_memory)  # what it remembers must match the database
            raise
        companion.schedule_vendor_copy()
        companion.broadcast()
        return JSONResponse(result)

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        await asyncio.to_thread(companion.catch_up)
        companion.schedule_vendor_copy()
        task = asyncio.create_task(companion.watch())
        queue_task = asyncio.create_task(study_queue.watch())
        # The hourly poe.ninja snapshots (economy_snapshots; economy.hourly_snapshots, checked on
        # every tick), on a daemon thread that never raises into the server.
        snapshots_stop = threading.Event()
        loop = asyncio.get_running_loop()

        def refresh_page():
            if not snapshots_stop.is_set():
                loop.call_soon_threadsafe(companion.broadcast)

        # After each successful snapshot, the arbitrage scan (arbitrage.py; economy.arbitrage_scan)
        # runs on a thread of its own: one per snapshot, never two at once, never on the event loop.
        arbitrage_scan = arbitrage.BackgroundScan(on_done=refresh_page)

        def refresh_snapshot_prices(result):
            if not snapshots_stop.is_set():
                loop.call_soon_threadsafe(companion.broadcast)
                arbitrage_scan.trigger(result)

        economy_snapshots.start_thread(snapshots_stop, companion.economy_snapshotter, on_snapshot=refresh_snapshot_prices)
        yield
        snapshots_stop.set()
        for running in (task, queue_task, *companion._tasks):
            running.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await running
        if companion.controller is not None and hasattr(companion.controller, "close"):
            companion.controller.close()  # release the /dev/input files
        await asyncio.to_thread(companion.item_checker.close)
        companion.tracker.db.execute("delete from meta where key = 'server_seen'")  # no longer following the log
        companion.tracker.commit()

    async def index(request: Request) -> Response:
        return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    async def state(request: Request) -> Response:
        return JSONResponse(companion.state())

    async def copy_vendor(request: Request) -> Response:
        # The shared middleware enforces JSON for writes.
        body = await _body(request)
        search = companion.current_vendor_search()
        if search is None:
            return JSONResponse({"error": "Vendor search is available during a run or in town"}, status_code=409)
        # {"card": n} copies the nth search (from 0) when the picks need more than one.
        card = body.get("card", 0)
        if isinstance(card, bool) or not isinstance(card, int) or not 0 <= card < max(1, len(search.cards)):
            return JSONResponse({"error": "card must be the index of one of the vendor searches"}, status_code=400)
        regex = search.cards[card].regex if search.cards else search.regex
        if not regex:
            return JSONResponse({"error": "No vendor targets are picked for this level"}, status_code=409)
        if error := await companion.copy_search(regex):
            return JSONResponse({"error": error}, status_code=503)
        return JSONResponse({"copied": True, "band": search.band, "card": card})

    async def vendor_targets_view(request: Request) -> Response:
        """GET: the picker (vendor_targets.view) for the current character. POST {"picks": [...]},
        {"preset": "caster"} or {"reset": true} saves the class's picks, then answers the same view;
        the page gets the new searches and, with vendor.auto_copy, the first is copied again."""
        if request.method == "POST":
            # The shared middleware enforces JSON for writes.
            body = await _body(request)
            try:
                if body.get("reset") is True:
                    picks = None
                elif "preset" in body:
                    picks = vendor_targets.presets().get(body["preset"]) if isinstance(body["preset"], str) else None
                    if picks is None:
                        raise ValueError("Choose one of the presets")
                elif isinstance(body.get("picks"), list) and len(body["picks"]) <= 100:
                    picks = body["picks"]
                else:
                    raise ValueError("Send picks, a preset or reset")
                await asyncio.to_thread(vendor_targets.save_picks, companion.vendor_class(), picks)
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
            companion.schedule_vendor_copy(town_entry=True)
            companion.broadcast()
        try:
            return JSONResponse(await asyncio.to_thread(
                vendor_targets.view, companion.vendor_level(), companion.vendor_class(),
                families=companion.campaign_vendor_families(),
                spell_minimum=companion.mapping_spell_minimum(),
            ))
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def check_item(request: Request) -> Response:
        """Check the item the player copied with Ctrl+C: {} reads the game's clipboard, and
        {"text": "..."} checks pasted item text instead (for tests, or when xclip fails). The
        clipboard is read only here, when the player taps; nothing is sent to the game."""
        # The shared middleware enforces JSON for writes.
        body = await _body(request)
        text = body.get("text")
        if text is not None:
            if not isinstance(text, str):
                return JSONResponse({"error": "text must be a string"}, status_code=400)
            if len(text) > item_check.TEXT_LIMIT:
                return JSONResponse({"error": f"Item text is longer than {item_check.TEXT_LIMIT} characters"}, status_code=413)
        else:
            try:
                text = await asyncio.to_thread(vendor.read_game_clipboard)
            except ValueError as exc:
                return JSONResponse({"checked": False, "error": str(exc),
                                     "hint": "Start the game, copy an item with Ctrl+C, then tap again."})
            text = text[:item_check.TEXT_LIMIT]
        if not item_check.is_item(text):
            return JSONResponse({"checked": False, "error": "The clipboard does not hold an item",
                                 "hint": "Hover an item in the game, press Ctrl+C, then tap again."})
        return JSONResponse(await companion.check_item(text))

    async def searches(request: Request) -> Response:
        try:
            return JSONResponse(await asyncio.to_thread(_search_store().listing))
        except (OSError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def search_options(request: Request) -> Response:
        try:
            return JSONResponse(await asyncio.to_thread(_search_options, request.query_params))
        except (OSError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def search_action(request: Request) -> Response:
        body = await _body(request)
        action = request.path_params["action"]
        goal, spec = body.get("goal"), body.get("spec")
        if (goal is not None and not isinstance(goal, str)) or (spec is not None and not isinstance(spec, dict)):
            return JSONResponse({"error": "Invalid search goal or specification"}, status_code=400)
        try:
            store = _search_store()
            if action == "depth":
                await asyncio.to_thread(store.set_depth, body.get("depth"))
                return JSONResponse(await asyncio.to_thread(store.listing))
            if action == "select" and goal:
                await asyncio.to_thread(store.select, goal)
                return JSONResponse(await asyncio.to_thread(store.listing))
            if action == "delete" and goal:
                return JSONResponse(await asyncio.to_thread(store.delete_goal, goal))
            guided = body.get("guided")
            if guided is not None and (not isinstance(guided, dict) or spec is not None):
                raise ValueError("Use a single guided search specification")
            if action == "save" and guided is not None:
                listing = await asyncio.to_thread(store.save_goal, body.get("name"), guided, guided=True, key=goal)
                return JSONResponse(listing)
            if action == "save" and spec is not None:
                return JSONResponse(await asyncio.to_thread(store.save_goal, body.get("name"), spec))
            if action not in ("preview", "copy"):
                return JSONResponse({"error": "Unknown or incomplete search action"}, status_code=400)
            if action == "preview" and "candidates" in body:
                candidates = body["candidates"]
                if (guided is not None or spec is not None or goal is not None or
                        not isinstance(candidates, list) or len(candidates) > 12 or
                        any(not isinstance(candidate, dict) for candidate in candidates)):
                    raise ValueError("Choose up to 12 guided previews")

                def fits(candidate):
                    result = store.compile_guided(candidate, examples=False)
                    return {"fits": bool(result["regex"]), "length": result["length"]}

                return JSONResponse({"candidates": await asyncio.to_thread(
                    lambda: [fits(candidate) for candidate in candidates])})
            if guided is not None:
                if goal is not None:
                    raise ValueError("Use a single guided search specification")
                result = await asyncio.to_thread(store.compile_guided, guided)
            else:
                result = await asyncio.to_thread(store.compile, goal, spec, penalties=body.get("penalties"))
            if action == "copy":
                if not result["regex"]:
                    return JSONResponse({"error": "No search to copy", **result}, status_code=400)
                name = (_text(body, "name", 60) or "").strip() if spec is not None else result["name"]
                if error := await companion.copy_mapping_search(result, name or result["name"]):
                    return JSONResponse({"error": error}, status_code=503)
                result["copied"] = True
                result["lastSent"] = companion.last_search_sent
            return JSONResponse(result)
        except (OSError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    def sell_view(kind: str | None, include_plan: bool) -> dict:
        result = trade_study.sell_tiers(kind)
        if kind:
            overall = trade_study.sell_tiers(league=result["league"])["progress"]
            if overall and overall["status"] in ("queued", "running"):
                result["activeProgress"] = overall
        result["queue"] = study_queue.queue_status(result.get("activeProgress"))
        result["verifiedLabels"] = trade_study.read_json(paths.home() / "waystone-labels.json", [])
        if include_plan and kind:
            result["plan"] = trade_study.describe(trade_study.plan(kind, explicit=True))
        return result

    async def sell(request: Request) -> Response:
        try:
            if request.method == "GET":
                kind = request.query_params.get("kind")
                result = await asyncio.to_thread(sell_view, kind, request.query_params.get("plan") == "true")
                for target in result["targets"]:
                    date = target["study"]["date"] if target["study"] else None
                    target["sentProgress"] = companion.sell_progress.get((target["id"], date))
                return JSONResponse(result)
            body = await _body(request)
            action = request.path_params["action"]
            if action == "queue":
                operation = body.get("operation")
                result = await asyncio.to_thread(
                    study_queue.change_queue, operation, body.get("target"),
                    body.get("bulkCeilingDivine", trade_study.BULK_CEILING_DIVINE),
                )
                return JSONResponse(result, status_code=202 if operation == "add" else 200)
            if action == "target":
                key, enabled = body.get("target"), body.get("enabled")
                if not isinstance(key, str) or type(enabled) is not bool:
                    raise ValueError("Choose a study target and whether it is enabled")
                arguments = {"enable" if enabled else "disable": [key]}
                return JSONResponse(await asyncio.to_thread(trade_study.targets, **arguments))
            if action == "run":
                kind = body.get("kind")
                if kind not in bulk_items.KINDS:
                    raise ValueError("Choose an item kind")
                ceiling = body.get("bulkCeilingDivine", trade_study.BULK_CEILING_DIVINE)
                result = await asyncio.to_thread(trade_study.start_background, kind, bulk_ceiling=ceiling, explicit=True)
                return JSONResponse(result, status_code=202)
            if action in ("copy", "reset"):
                rows = (await asyncio.to_thread(trade_study.sell_tiers))["targets"]
                target = next((row for row in rows if row["id"] == body.get("target")), None)
                if not target:
                    raise ValueError("Choose a sell target")
                study = target["study"]
                date = study["date"] if study else None
                key = (target["id"], date)
                if action == "reset":
                    if date != body.get("date"):
                        return JSONResponse({"error": "Study changed. Refresh the list to reset."}, status_code=409)
                    async with companion._vendor_copy_lock:
                        companion.sell_progress.pop(key, None)
                    return JSONResponse({"sentProgress": None})
                jackpot, index = body.get("jackpot"), body.get("index")
                if jackpot is not None:
                    tier = next((row for row in target["jackpots"] if row["id"] == jackpot), None)
                    if not tier:
                        raise ValueError("Choose a jackpot search")
                    selection = {"jackpot": jackpot}
                else:
                    if not study or type(index) is not int or not 0 <= index < len(study["tiers"]):
                        raise ValueError("Choose a saved sell tier")
                    if study["date"] != body.get("date"):
                        return JSONResponse({"error": "Sell tier changed. Refresh the list to copy."}, status_code=409)
                    tier = study["tiers"][index]
                    if not tier["regex"]:
                        raise ValueError("This tier needs individual pricing")
                    selection = {"index": index, "date": study["date"]}
                async with companion._vendor_copy_lock:
                    if error := await asyncio.to_thread(vendor.copy_to_clipboard, tier["regex"]):
                        return JSONResponse({"error": error}, status_code=503)
                    # Logged so a paste that shows something else can be traced.
                    print(f"sell copy: {target['id']} {tier['name']} (game display "
                          f"{vendor._game_display() or 'not found'}): {tier['regex']}", file=sys.stderr, flush=True)
                    receipt = {"tier": tier["name"], "regex": tier["regex"], **selection}
                    receipt["sentAt"] = datetime.now(timezone.utc).isoformat()
                    progress = companion.sell_progress.setdefault(key, {"sent": {}})
                    if jackpot is None:
                        progress["sent"][index] = receipt
                    progress["latest"] = receipt
                    return JSONResponse({"copied": True, "sentProgress": progress})
            return JSONResponse({"error": "Unknown sell action"}, status_code=400)
        except trade_study.TradeError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        except (OSError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def stream(request: Request) -> Response:
        queue: asyncio.Queue[str] = asyncio.Queue()
        companion.listeners.add(queue)

        async def events() -> AsyncIterator[str]:
            try:
                yield f"data: {json.dumps(companion.state())}\n\n"
                while True:
                    try:
                        payload = await asyncio.wait_for(queue.get(), HEARTBEAT_SECONDS)
                        yield f"data: {payload}\n\n"
                    except asyncio.TimeoutError:
                        yield "event: heartbeat\ndata: {}\n\n"
            finally:
                companion.listeners.discard(queue)

        return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    async def glasses_page(request: Request) -> Response:
        return FileResponse(WEB_DIR / "glasses.html", headers={"Cache-Control": "no-cache"})

    async def glasses_view(request: Request) -> Response:
        return JSONResponse(glasses.view(companion.state()), headers={"Cache-Control": "no-store"})

    async def glasses_stream(request: Request) -> Response:
        """The glasses' screen, sent on every change and again on each heartbeat: a page that hears
        nothing for longer knows its link is dead, and its clocks are set right."""
        queue: asyncio.Queue[str] = asyncio.Queue()
        companion.listeners.add(queue)

        async def events() -> AsyncIterator[str]:
            try:
                state = companion.state()
                while True:
                    yield f"data: {json.dumps(glasses.view(state))}\n\n"
                    try:
                        state = json.loads(await asyncio.wait_for(queue.get(), HEARTBEAT_SECONDS))
                    except asyncio.TimeoutError:
                        state = companion.state()
            finally:
                companion.listeners.discard(queue)

        return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    async def filter_plans(request: Request) -> Response:
        try:
            loaded = companion.filter_stage.loaded(companion.tracker.last_filter, companion.tracker.game_start)
            return JSONResponse(companion.filter_stage.plan_summaries(loaded))
        except (OSError, ValueError, KeyError, TypeError):
            return JSONResponse({"error": "Filter plans could not be read."}, status_code=503)

    async def runs(request: Request) -> Response:
        return JSONResponse(companion.tracker.runs())

    async def report(request: Request) -> Response:
        raw = request.query_params.get("baseline")
        if raw is not None and not raw.isdigit():
            raise HTTPException(400, "baseline must be a run id")
        try:
            return JSONResponse(
                run_report(companion.tracker, companion.content, int(request.path_params["run_id"]), int(raw) if raw else None)
            )
        except KeyError as exc:
            return JSONResponse({"error": exc.args[0] if exc.args else str(exc)}, status_code=404)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def start(request: Request) -> Response:
        label = _text(await _body(request), "label", 80)
        # here=True: a run started mid-campaign opens a visit for the zone the player is in.
        return write(lambda: {"run": companion.tracker.start_run(label=label, here=True)})

    async def stop(request: Request) -> Response:
        await _body(request)  # an empty body is fine; anything else must be a JSON object
        return write(lambda: (companion.tracker.stop_run(), {"stopped": True})[1])

    async def label(request: Request) -> Response:
        label = _text(await _body(request), "label", 80, required=True)
        run_id = int(request.path_params["run_id"])
        return write(lambda: (companion.tracker.label_run(run_id, label or ""), {"ok": True})[1])

    async def chains(request: Request) -> Response:
        """Mark one link of a round trip by hand: {"chain": "omniphobia", "link": 1, "done": true}.
        done null hands it back to what the log shows."""
        body = await _body(request)
        chain_id = _text(body, "chain", 60, required=True) or ""
        chain = next((chain for act in companion.content.acts for chain in act.get("chains") or [] if chain.get("id") == chain_id), None)
        if chain is None:
            raise HTTPException(400, "chain must be the id of one of the content's round trips")
        link = body.get("link")
        if isinstance(link, bool) or not isinstance(link, int) or not 0 <= link < len(chain["links"]):
            raise HTTPException(400, "link must be the index of one of the chain's links")
        done = body.get("done")
        if done is not None and not isinstance(done, bool):
            raise HTTPException(400, "done must be true, false or null")
        run = companion.tracker.active_run()
        if run is None:
            return JSONResponse({"error": "no active run"}, status_code=409)
        return write(lambda: (companion.tracker.set_step(run["id"], f"chain:{chain_id}", str(link), done), {"ok": True})[1])

    async def steps(request: Request) -> Response:
        """Mark one step by hand: {"area": "G1_2", "step": "1", "done": true}. done false keeps it
        open whatever the log says, and done null hands it back to the automatic state. The older
        form {"area": "G1_2", "done": 2} marks the first two steps done and the rest automatic."""
        body = await _body(request)
        area = companion.canonical_area(_text(body, "area", 40, required=True) or "")
        zone = companion.content.zone(area) or {}
        keys = [str(raw.get("id", index)) if isinstance(raw, dict) else str(index) for index, raw in enumerate(zone.get("steps") or [])]
        if "step" in body:
            step = body["step"]
            if isinstance(step, bool) or not isinstance(step, (int, str)) or str(step) not in keys:
                raise HTTPException(400, "step must be the id of one of the zone's steps")
            done = body.get("done")
            if done is not None and not isinstance(done, bool):
                raise HTTPException(400, "done must be true, false or null")
            marks = [(str(step), done)]
        else:
            count = body.get("done", 0)
            if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= 100:
                raise HTTPException(400, "done must be a whole number from 0 to 100")
            marks = [(key, True if index < count else None) for index, key in enumerate(keys)]
        run = companion.tracker.active_run()
        if run is None:
            return JSONResponse({"error": "no active run"}, status_code=409)

        def change() -> dict[str, Any]:
            for key, done in marks:
                companion.tracker.set_step(run["id"], area, key, done)
            return {"ok": True}

        return write(change)

    async def bosses(request: Request) -> Response:
        """The player's word on a side boss of the content: {"name": "...", "status": "confirmed"}.
        status is confirmed (beaten), collected (reward taken) or open (undo)."""
        body = await _body(request)
        name = _text(body, "name", 100, required=True) or ""
        if companion.content.side_boss(name) is None:
            raise HTTPException(400, "name must be a side boss from the zone notes")
        status = _text(body, "status", 20, required=True)
        if status not in BOSS_STATUSES:
            raise HTTPException(400, f"status must be one of {', '.join(BOSS_STATUSES)}")
        run = companion.tracker.active_run()
        if run is None:
            return JSONResponse({"error": "no active run"}, status_code=409)
        return write(lambda: (companion.tracker.set_boss(run["id"], name, status or ""), {"ok": True})[1])

    async def trials_list(request: Request) -> Response:
        """The latest trial runs and attempts (companion.trials), newest first."""
        return JSONResponse({"trials": trials_for(companion.tracker).recent()})

    async def trial_dismiss(request: Request) -> Response:
        """Close a finished trial's summary card: {"id": 12}."""
        body = await _body(request)
        run_id = body.get("id")
        if not isinstance(run_id, int) or isinstance(run_id, bool):
            raise HTTPException(400, "id must be a trial's id")
        return write(lambda: {"ok": trials_for(companion.tracker).dismiss(run_id)})

    async def notes(request: Request) -> Response:
        """Corrections from the tablet: {"area": "G1_2", "exitAt": "NE", "note": "..."}; either field may be left out."""
        body = await _body(request)
        area = companion.canonical_area(_text(body, "area", 40, required=True) or "")
        exit_at = _text(body, "exitAt", 10)  # not cut short, so "NEW" is refused rather than read as "NE"
        if exit_at is not None and exit_at.upper() not in ("", *COMPASS):
            raise HTTPException(400, "exitAt must be a compass point")
        note = _text(body, "note", 300)
        scope = _text(body, "scope", 20) or "general"
        if scope not in ("general", "instance"):
            raise HTTPException(400, "scope must be general or instance")
        seed = companion.tracker.seed if scope == "instance" else None
        if scope == "instance" and not seed:
            raise HTTPException(409, "the current zone instance is not known yet")
        return write(
            lambda: (companion.tracker.set_override(area, exit_at.upper() if exit_at is not None else None, note, seed), {"ok": True})[1]
        )

    def with_receipts(cards: list[dict]) -> list[dict]:
        for card in cards:
            receipt = companion.stash_receipts.get(card["id"])
            card["receipt"] = receipt if receipt and receipt["regex"] == card["regex"] else None
        return cards

    def stash_flow(body: Any) -> dict[str, Any]:
        """A plan request: item class, intent and the optional stage, variant and element."""
        if not isinstance(body, dict):
            raise ValueError("Choose an item class and what to do")
        values = {key: body.get(key) for key in ("itemClass", "intent", "stage", "variant", "element")}
        if any(value is not None and (not isinstance(value, str) or len(value) > 60) for value in values.values()):
            raise ValueError("Invalid stash search choice")
        if not values["itemClass"] or not values["intent"]:
            raise ValueError("Choose an item class and what to do")
        values["itemClass"] = search_plan.item_class(values["itemClass"])
        if values["element"] is not None and values["element"] not in search_plan.ELEMENTS:
            raise ValueError("Choose a spell element")
        return values

    def stash_plan(flow: dict[str, Any]) -> dict[str, Any]:
        result = search_plan.plan(search_goals.game_data(), flow["itemClass"], flow["intent"], flow["stage"],
                                  element=flow["element"], variant=flow["variant"],
                                  spell_minimum=companion.mapping_spell_minimum())
        with_receipts(result["cards"])
        return result

    async def stash_flows(request: Request) -> Response:
        try:
            result = await asyncio.to_thread(search_plan.flows, search_goals.game_data())
            check = await asyncio.to_thread(search_plan.check_first, search_goals.game_data(),
                                            spell_minimum=companion.mapping_spell_minimum())
            result["check"] = with_receipts(check["cards"])
            result["checkUnavailable"] = check["unavailable"]
            try:
                mapping = await asyncio.to_thread(mapping_mods.compile_cards, search_goals.game_data())
                result["mapping"] = with_receipts(mapping["cards"])
                result["mappingNotes"] = mapping["notes"]
                result["mappingDefault"] = await asyncio.to_thread(
                    lambda: _search_store().listing()["selected"] == mapping_mods.GOAL)
            except ValueError as exc:
                result["mapping"], result["mappingNotes"], result["mappingDefault"] = [], [str(exc)], False
            return JSONResponse(result)
        except (OSError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def stash_bands_view(request: Request) -> Response:
        try:
            item_class = search_plan.item_class(request.query_params.get("class") or "")
            result = await asyncio.to_thread(stash_bands.bands, item_class, request.query_params.get("variant") or None)
            for group in result["groups"]:
                with_receipts(group["bands"])
                with_receipts([card for card in group["individual"] if card.get("regex")])
            return JSONResponse(result)
        except (OSError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def stash_action(request: Request) -> Response:
        # The shared middleware enforces JSON for writes.
        body = await _body(request)
        action = request.path_params["action"]
        try:
            if action == "plan":
                return JSONResponse(await asyncio.to_thread(stash_plan, stash_flow(body)))
            if action == "stage":
                stage = body.get("stage")
                if stage not in ("early", "late"):
                    raise ValueError("Choose early or late")
                await asyncio.to_thread(settings.set_value, "stash.league_stage", stage)
                return JSONResponse({"stage": stage})
            if action != "copy":
                return JSONResponse({"error": "Unknown stash action"}, status_code=400)
            card_id = body.get("card")
            if not isinstance(card_id, str) or not card_id or len(card_id) > 120:
                raise ValueError("Choose a search card")
            # The search is recompiled here, never taken from the request, so only the companion's
            # own searches reach the clipboard.
            source = body.get("source", "plan")
            if source == "check":
                cards = (await asyncio.to_thread(search_plan.check_first, search_goals.game_data(),
                                            spell_minimum=companion.mapping_spell_minimum()))["cards"]
            elif source == "mapping":
                cards = (await asyncio.to_thread(mapping_mods.compile_cards, search_goals.game_data()))["cards"]
            elif source == "band":
                flow = body.get("band") if isinstance(body.get("band"), dict) else {}
                item_class = search_plan.item_class(_text(flow, "itemClass", 60) or "")
                card = await asyncio.to_thread(stash_bands.find, item_class, _text(flow, "variant", 60), card_id)
                cards = [{**card, "title": card.get("title") or card.get("name")}]
            elif source == "plan":
                cards = (await asyncio.to_thread(stash_plan, stash_flow(body.get("flow"))))["cards"]
            else:
                raise ValueError("Unknown search source")
            card = next((card for card in cards if card["id"] == card_id), None)
            if card is None or not card.get("regex"):
                return JSONResponse({"error": "That search changed. Refresh to copy the current one."}, status_code=409)
            async with companion._vendor_copy_lock:
                if error := await asyncio.to_thread(vendor.copy_to_clipboard, card["regex"]):
                    return JSONResponse({"error": error, "regex": card["regex"]}, status_code=503)
                receipt = {"card": card_id, "title": card["title"], "regex": card["regex"],
                           "sentAt": datetime.now(timezone.utc).isoformat()}
                companion.stash_receipts[card_id] = receipt
            return JSONResponse({"copied": True, "receipt": receipt})
        except settings.SettingsError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        except (OSError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def trade(request: Request) -> Response:
        """The hideout's Trade panel (companion.trade.panel): the economy pulse, sell bands ready to
        list, the study status and the last arbitrage scan. Read from saved data only; nothing asks a
        market."""
        return JSONResponse(await asyncio.to_thread(trade_panel.panel))

    async def exchange_page(request: Request) -> Response:
        return FileResponse(WEB_DIR / "exchange.html", headers={"Cache-Control": "no-cache"})

    async def exchange_view(request: Request) -> Response:
        """The Exchange page (exchange_trades.build) from the last arbitrage scan. Nothing asks a market."""
        from .. import exchange_trades

        return JSONResponse(await asyncio.to_thread(lambda: exchange_trades.build(arbitrage.latest_scan())),
                            headers={"Cache-Control": "no-store"})

    routes = [
        Route("/api/trade", trade),
        Route("/exchange", exchange_page),
        Route("/api/exchange", exchange_view),
        Route("/api/stash/flows", stash_flows),
        Route("/api/stash/bands", stash_bands_view),
        Route("/api/stash/{action:str}", stash_action, methods=["POST"]),
        Route("/api/notes", notes, methods=["POST"]),
        Route("/api/steps", steps, methods=["POST"]),
        Route("/api/chains", chains, methods=["POST"]),
        Route("/api/bosses", bosses, methods=["POST"]),
        Route("/api/trials", trials_list),
        Route("/api/trials/dismiss", trial_dismiss, methods=["POST"]),
        Route("/", index),
        Route("/api/state", state),
        Route("/api/vendor-regex/copy", copy_vendor, methods=["POST"]),
        Route("/api/vendor-targets", vendor_targets_view, methods=["GET", "POST"]),
        Route("/api/item-check", check_item, methods=["POST"]),
        Route("/api/searches", searches),
        Route("/api/searches/options", search_options),
        Route("/api/sell", sell),
        Route("/api/sell/{action:str}", sell, methods=["POST"]),
        Route("/api/searches/{action:str}", search_action, methods=["POST"]),
        Route("/api/stream", stream),
        Route("/glasses", glasses_page),
        Route("/api/glasses", glasses_view),
        Route("/api/glasses/stream", glasses_stream),
        Route("/api/filter/plans", filter_plans),
        *manager_routes(companion, write, _body),
        Route("/api/runs", runs),
        Route("/api/runs/start", start, methods=["POST"]),
        Route("/api/runs/stop", stop, methods=["POST"]),
        Route("/api/runs/{run_id:int}", report),
        Route("/api/runs/{run_id:int}/label", label, methods=["POST"]),
        Mount("/static", RevalidatedStaticFiles(directory=WEB_DIR), name="static"),
    ]
    return Starlette(routes=routes, lifespan=lifespan, middleware=[Middleware(TrustedHosts), Middleware(FilterApiGzip)])


class FilterApiGzip:
    """Gzip for the filter API's JSON answers, which reach several hundred KB for a setup
    preview. Only /api/filter/ is compressed: the event streams and every other route pass
    through unchanged."""

    def __init__(self, app) -> None:
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=1024)

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http" and scope["path"].startswith("/api/filter/"):
            await self.gzip(scope, receive, send)
        else:
            await self.app(scope, receive, send)


class RevalidatedStaticFiles(StaticFiles):
    """Static files that browsers recheck on every load.

    Without Cache-Control, iPad Safari caches by heuristic and keeps serving
    an old stylesheet or script after a deploy. The ETag keeps rechecks cheap.
    """

    def file_response(self, *args, **kwargs) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


def serve(host: str | None = None, port: int | None = None) -> None:
    """Serve the page; host and port default to companion.host and companion.port in the settings."""
    import uvicorn

    current = settings.current()
    host = host or current.get("companion.host")
    port = port or current.get("companion.port")
    uvicorn.run(create_app(), host=host, port=port, log_level="warning", access_log=False,
                timeout_graceful_shutdown=SHUTDOWN_GRACE_SECONDS)
