"""The coaching journal: notable moments of a campaign run, appended by the server as they happen.

Each entry has an increasing id, a kind, a priority (low, normal or high), a compact snapshot of
the run at that moment and hints: short factual suggestions worked out by the server, so an agent
following the run can comment without fetching the whole state. Entries are written only when a
log line or the player changes something; a quiet log writes nothing. Player chat never reaches
the journal, because the log reader drops it before the tracker sees it.

Kinds and priorities:

- run_started (normal), run_finished (high), run_abandoned and run_stopped (normal)
- zone_entered: normal the first time a run enters a campaign zone, low for towns and re-entries
- level_up (low), death (high), boss_encountered (normal, side bosses from the zone notes)
- act_finished (high): the first entry into a zone of an act the run has not been in yet
- passives_unspent (normal): UNSPENT_POINTS or more unspent for UNSPENT_SECONDS, once per occurrence
  (the occurrence is stored with the reminder, so a restarted server does not repeat it). Checked
  only when log lines arrive, so a quiet log never produces one
- behind_baseline: at a first zone entry, BEHIND_SECONDS or more behind the baseline run, and again
  each time the gap grows by BEHIND_STEP_SECONDS; high from BIG_DELTA_SECONDS
- under_levelled (normal): at a first zone entry, more than UNDER_LEVEL_MARGIN levels under
- boss_skipped (high): a must-do side boss the log can see was not met, and the run moved on to a
  zone later on the route than the boss's zone
- afk_started and afk_ended (low)

Readers (agent.next_events, `poe2 runs next-event`, `poe2 runs follow` and the MCP tool) open the
database on their own and ask for the entries after a cursor.
"""

from __future__ import annotations

import json
import time
from typing import Any

from .content import Content
from .logwatch import Event, is_campaign, is_town
from .tracker import Tracker, act_of
from .views import act_seconds, boss_progress, choose_baseline, live_state, passive_points

PRIORITIES = ("low", "normal", "high")
UNSPENT_POINTS = 2  # this many unspent passive points ...
UNSPENT_SECONDS = 120  # ... for this long is worth a reminder
BEHIND_SECONDS = 120  # behind the baseline by this much at a zone entry is worth saying
BEHIND_STEP_SECONDS = 120  # and again each time the gap grows by this much
BIG_DELTA_SECONDS = 300  # a gap this big is high priority
NOTABLE_SECONDS = 30  # smaller differences are left out of the hints
UNSPENT_KEY = "journal_unspent"  # meta: the unspent-points occurrence (run, since, told)
RUN_ENDS = {"finished": ("run_finished", "high"), "abandoned": ("run_abandoned", "normal"), "stopped": ("run_stopped", "normal")}


def clock(seconds: float) -> str:
    """A duration as m:ss or h:mm:ss, without a sign."""
    whole = int(round(abs(seconds)))
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def signed(seconds: float) -> str:
    return ("+" if seconds >= 0 else "-") + clock(seconds)


def compact_snapshot(state: dict[str, Any]) -> dict[str, Any]:
    """The few live facts an event carries: where, how far, and what is next."""
    run = state.get("run") or {}
    current = next((step for step in state.get("steps") or [] if step.get("status") == "current"), None)
    following = (state.get("nextZones") or [None])[0]
    delta = (run.get("versusBest") or {}).get("entryDelta")
    out = {
        "area": state.get("area") or None,
        "zone": state.get("zoneName") or None,
        "act": state.get("act") or None,
        "areaLevel": state.get("areaLevel") or None,
        "runId": run.get("id"),
        "level": run.get("level"),
        "runSeconds": round(run["seconds"]) if run.get("seconds") is not None else None,
        "actSeconds": round(run["actSeconds"]) if run.get("actSeconds") is not None else None,
        "deaths": run.get("deaths"),
        "baselineRun": run.get("baselineRun"),
        "deltaAtEntry": round(delta) if delta is not None else None,
        "unspentPassives": (run.get("passivePoints") or {}).get("unspent"),
        "nextStep": current.get("text") if current else None,
        "nextZone": following.get("name") if following else None,
    }
    return {key: value for key, value in out.items() if value is not None}


class Journal:
    """Turns tracker changes into journal entries. The server calls before() and after_line() around
    every log line, check_afk() and tick() after reading the controller, and after_change() after a
    change made from the page. Everything it remembers is in memory() so a failed line is undone."""

    MEMORY = ("run_id", "afk", "unspent", "unspent_since", "unspent_told", "behind_told", "unspent_saved")

    def __init__(self, tracker: Tracker, content: Content) -> None:
        self.tracker = tracker
        self.content = content
        run = tracker.active_run()
        self.run_id: int | None = run["id"] if run is not None else None
        self.afk = tracker.afk
        self.unspent = 0
        self.unspent_since: float | None = None
        self.unspent_told = False
        self.unspent_saved: tuple[int | None, float | None, bool] | None = None
        saved = tracker._meta(UNSPENT_KEY)
        if saved:  # the occurrence as the server left it: a reminder already given stays given
            stored = json.loads(saved)
            if stored.get("run") == self.run_id:
                self.unspent_since, self.unspent_told = stored.get("since"), bool(stored.get("told"))
                self.unspent_saved = (self.run_id, self.unspent_since, self.unspent_told)
        self.behind_told: float | None = self._last_behind()
        self._refresh_unspent(tracker.last_line or time.time())

    def memory(self) -> dict[str, Any]:
        return {key: getattr(self, key) for key in self.MEMORY}

    def restore(self, memory: dict[str, Any]) -> None:
        for key, value in memory.items():
            setattr(self, key, value)

    # Writing entries

    def append(self, kind: str, when: float, priority: str, hints: list[str], snapshot: dict[str, Any], run_id: int | None = None, **extra: Any) -> int:
        if priority not in PRIORITIES:
            raise ValueError(f"priority must be one of {', '.join(PRIORITIES)}")
        data = {"snapshot": snapshot, "hints": hints, **extra}
        cursor = self.tracker.db.execute(
            "insert into events (time, run_id, kind, priority, area, data) values (?, ?, ?, ?, ?, ?)",
            (when, run_id if run_id is not None else self.run_id, kind, PRIORITIES.index(priority), snapshot.get("area"), json.dumps(data, separators=(",", ":"))),
        )
        return int(cursor.lastrowid or 0)

    def _state(self, when: float) -> dict[str, Any]:
        return live_state(self.tracker, self.content, now=when)

    # Hooks called by the server

    def before(self, event: Event | None) -> dict[str, Any]:
        """What a line's effect is compared with: the run, the zone and, for a zone change, where the run has been."""
        out: dict[str, Any] = {"run": self.run_id, "area": self.tracker.area}
        if event is not None and event.kind == "zone" and self.run_id is not None:
            visits = self.tracker.visits(self.run_id)
            out["areas"] = {self.content.canonical(visit["area"]) for visit in visits}
            out["acts"] = [act_of(visit["area"]) for visit in visits if is_campaign(visit["area"])]
        return out

    def after_line(self, event: Event | None, handled: bool, before: dict[str, Any], when: float | None, changed: bool = False) -> None:
        if when is None:
            return
        if event is not None or changed:
            self._runs(when)
        run = self.tracker.active_run() if event is not None else None
        if event is not None and run is not None:
            if event.kind == "zone" and (is_campaign(event.data["area"]) or is_town(event.data["area"])):
                self._zone(run, event, before, when)
            elif handled and event.kind == "level":
                self.append("level_up", when, "low", [], compact_snapshot(self._state(when)), level=event.data["level"])
                self._refresh_unspent(when)
            elif handled and event.kind == "death":
                self._death(run, when)
            elif handled and event.kind == "speech":
                self._boss_met(event.data["speaker"], when)
            elif handled and event.kind == "passive":
                self._refresh_unspent(when)
        self.check_afk(when)
        self.tick(when)

    def after_change(self, when: float | None = None) -> None:
        """After a change made from the page: a run started or stopped by hand, a boss confirmed."""
        when = when or time.time()
        self._runs(when)
        self._refresh_unspent(when)

    def check_afk(self, when: float) -> None:
        if self.tracker.afk == self.afk:
            return
        self.afk = self.tracker.afk
        if self.run_id is not None:
            self.append("afk_started" if self.afk else "afk_ended", when, "low", [], compact_snapshot(self._state(when)))

    def tick(self, now: float) -> None:
        """The time-based reminder: unspent passive points left for UNSPENT_SECONDS. Compares
        remembered times only, so calling it while nothing happens costs nothing and writes nothing."""
        if self.unspent_since is None or self.unspent_told or self.run_id is None:
            return
        if now - self.unspent_since < UNSPENT_SECONDS:
            return
        self.unspent_told = True
        hint = f"{self.unspent} unspent passive points for {clock(now - self.unspent_since)}"
        self.append("passives_unspent", now, "normal", [hint], compact_snapshot(self._state(now)), unspent=self.unspent)
        self._save_unspent()  # in the same transaction as the reminder

    # Runs

    def _runs(self, when: float) -> None:
        run = self.tracker.active_run()
        current = run["id"] if run is not None else None
        if current == self.run_id:
            return
        if self.run_id is not None:
            old = self.tracker.run(self.run_id)
            if old is not None and old["status"] in RUN_ENDS:
                end = RUN_ENDS[old["status"]]
                summary = self._run_summary(old)
                deaths = summary["deaths"]
                hints = [f"Played {clock(summary['seconds'])} to level {summary['level'] or 1} with {deaths} death{'' if deaths == 1 else 's'}"]
                if end[0] == "run_finished":
                    hints.append(f"Full breakdown: companion_run_report(run={old['id']})")
                self.append(end[0], when, end[1], hints, {"runId": old["id"], **{k: v for k, v in summary.items() if v is not None}}, run_id=old["id"])
        self.run_id = current
        self.behind_told = None
        self.unspent_since, self.unspent_told = None, False
        if run is not None:
            hints = ["Practice run from " + self.content.zone_name(run["start_area"])] if run["partial"] and run["start_area"] else []
            self.append("run_started", when, "normal", hints, {"runId": run["id"], "area": self.tracker.area or None}, partial=bool(run["partial"]))
        self._refresh_unspent(when)

    def _run_summary(self, run: Any) -> dict[str, Any]:
        deaths = self.tracker.db.execute("select count(*) from deaths where run_id = ?", (run["id"],)).fetchone()[0]
        return {
            "character": run["character"],
            "class": run["class"],
            "level": run["level"],
            "seconds": round(self.tracker.played_seconds(run["id"], run["ended"])),
            "deaths": deaths,
            "status": run["status"],
        }

    # Zones

    def _zone(self, run: Any, event: Event, before: dict[str, Any], when: float) -> None:
        area = event.data["area"]
        same_run = before["run"] == run["id"]
        seen_areas: set[str] = before.get("areas", set()) if same_run else set()
        acts_before: list[str] = before.get("acts", []) if same_run else []
        first = not is_town(area) and self.content.canonical(area) not in seen_areas
        state = self._state(when)
        snapshot = compact_snapshot(state)
        if is_campaign(area) and acts_before and act_of(area) not in acts_before:
            self._act_finished(run, acts_before[-1], when, snapshot)
        if is_campaign(area) and first:
            self._skipped(run, area, seen_areas, when, snapshot)
        level_hint, delta_hints = self._level_hint(state), self._delta_hints(state, before.get("area"))
        hints = [hint for hint in (level_hint, *delta_hints, *self._zone_hints(state)) if hint]
        self.append("zone_entered", when, "normal" if first else "low", hints, snapshot, first=first, town=is_town(area))
        if not first:
            return
        if level_hint:
            self.append("under_levelled", when, "normal", [level_hint], snapshot)
        delta = (state["run"] or {}).get("versusBest", {}).get("entryDelta")
        if delta is None:
            return
        if delta < BEHIND_SECONDS / 2:
            self.behind_told = None  # caught up: a new gap is worth saying again
        elif delta >= BEHIND_SECONDS and (self.behind_told is None or delta - self.behind_told >= BEHIND_STEP_SECONDS):
            self.behind_told = delta
            priority = "high" if delta >= BIG_DELTA_SECONDS else "normal"
            self.append("behind_baseline", when, priority, delta_hints, snapshot, delta=round(delta))

    def _level_hint(self, state: dict[str, Any]) -> str | None:
        run = state.get("run") or {}
        # Without a level-up the level is not known (a run started by hand mid-campaign says 1).
        if run.get("levelState") != "under" or not run.get("character"):
            return None
        gap = state["areaLevel"] - run["level"]
        return f"{gap} levels under for this zone (area level {state['areaLevel']}, character level {run['level']})"

    def _delta_hints(self, state: dict[str, Any], previous: str | None) -> list[str]:
        run = state.get("run") or {}
        delta = (run.get("versusBest") or {}).get("entryDelta")
        out = []
        if delta is not None and abs(delta) >= NOTABLE_SECONDS:
            where = "behind" if delta > 0 else "ahead of"
            out.append(f"{signed(delta) if delta > 0 else clock(delta)} {where} your baseline at entry (run {run.get('baselineRun')})")
        if previous and not is_town(previous):
            key = self.content.canonical(previous)
            for zone in (run.get("splits") or {}).get("zones") or []:
                if zone["area"] == key and zone["seconds"] is not None and zone["best"]:
                    lost = zone["seconds"] - zone["best"]
                    if abs(lost) >= NOTABLE_SECONDS:
                        out.append(f"{zone['name']} cost {clock(lost)} {'more' if lost > 0 else 'less'} than baseline")
        return out

    def _zone_hints(self, state: dict[str, Any]) -> list[str]:
        out = []
        for boss in state.get("sideBosses") or []:
            if boss.get("here") and boss.get("verdict") == "must" and boss.get("progress") == "open":
                reward = f" ({boss['reward']})" if boss.get("reward") else ""
                out.append(f"{boss['name']}{reward} is a must-do here")
        unspent = ((state.get("run") or {}).get("passivePoints") or {}).get("unspent") or 0
        if unspent >= UNSPENT_POINTS:
            out.append(f"{unspent} unspent passive points")
        return out

    def _position(self, area: str) -> tuple[int, int] | None:
        """Where a zone sits in the campaign: (act, first place on the act's route)."""
        act = self.content.act(area)
        if act is None:
            return None
        route = act.get("route") or []
        key = self.content.canonical(area)
        if key not in route:
            return None
        index = next(i for i, doc in enumerate(self.content.acts) if doc is act)
        return index, route.index(key)

    def _must_dos(self) -> list[dict[str, Any]]:
        """Must-do side bosses the log can see."""
        return [
            boss
            for act in self.content.acts
            for boss in act.get("sideBosses") or []
            if boss.get("verdict") == "must" and boss.get("detect", "speech") == "speech" and boss.get("zone") and boss.get("name")
        ]

    def _skipped(self, run: Any, area: str, seen_areas: set[str], when: float, snapshot: dict[str, Any]) -> None:
        here = self._position(area)
        if here is None:
            return
        told = {
            json.loads(row[0]).get("boss")
            for row in self.tracker.db.execute("select data from events where run_id = ? and kind = 'boss_skipped'", (run["id"],))
        }
        seen = self.tracker.bosses_seen(run["id"])
        for boss in self._must_dos():
            zone = self.content.canonical(boss["zone"])
            if zone not in seen_areas or zone == self.content.canonical(area) or boss["name"] in told:
                continue
            position = self._position(zone)
            if position is None or position >= here or boss_progress(boss, seen.get(boss["name"])) != "open":
                continue
            reward = f" ({boss['reward']})" if boss.get("reward") else ""
            hint = f"Left {self.content.zone_name(zone)} without meeting {boss['name']}{reward}, a must-do; it is still there"
            self.append("boss_skipped", when, "high", [hint], snapshot, boss=boss["name"], bossZone=zone)

    def _act_finished(self, run: Any, act: str, when: float, snapshot: dict[str, Any]) -> None:
        seconds = act_seconds(self.tracker, run["id"], act)
        baseline = choose_baseline(self.tracker, run["id"], act)
        hints = []
        if seconds is not None:
            line = f"{act} took {clock(seconds)}"
            if baseline["seconds"] is not None:
                line += f", {signed(seconds - baseline['seconds'])} against your baseline (run {baseline['run']}, {clock(baseline['seconds'])})"
            hints.append(line)
        deaths = [row[0] for row in self.tracker.db.execute("select area from deaths where run_id = ?", (run["id"],))]
        in_act = sum(1 for area in deaths if area and act_of(area) == act)
        if in_act:
            hints.append(f"{in_act} death{'s' if in_act != 1 else ''} in {act}")
        seen = self.tracker.bosses_seen(run["id"])
        missed = [boss["name"] for boss in self._must_dos() if act_of(boss["zone"]) == act and boss_progress(boss, seen.get(boss["name"])) == "open"]
        if missed:
            hints.append("Must-do side bosses not met: " + ", ".join(missed))
        hints.append(f"Breakdown: companion_run_report(run={run['id']}, act='{act}')")
        self.append(
            "act_finished", when, "high", hints, snapshot, act=act, seconds=round(seconds) if seconds is not None else None,
            baselineSeconds=round(baseline["seconds"]) if baseline["seconds"] is not None else None, baselineRun=baseline["run"],
        )

    # Other moments

    def _death(self, run: Any, when: float) -> None:
        state = self._state(when)
        details = state.get("run") or {}
        hints = [f"Death {details.get('deaths')} this run, {details.get('deathsThisAct')} in this act"]
        level_hint = self._level_hint(state)
        if level_hint:
            hints.append(level_hint)
        self.append("death", when, "high", hints, compact_snapshot(state))

    def _boss_met(self, name: str, when: float) -> None:
        boss = self.content.side_boss(name)
        if boss is None:
            return  # a zone boss: its fight is part of the route
        hints = [f"Met {name}" + (f"; reward: {boss['reward']}" if boss.get("reward") else "")]
        if boss.get("verdict") == "must":
            hints.append("A must-do; mark it confirmed on the tablet once beaten so its reward counts")
        self.append("boss_encountered", when, "normal", hints, compact_snapshot(self._state(when)), boss=name, verdict=boss.get("verdict"))

    def _refresh_unspent(self, when: float) -> None:
        run = self.tracker.active_run()
        if run is None:
            self.unspent, self.unspent_since, self.unspent_told = 0, None, False
            self._save_unspent()
            return
        points = passive_points(self.tracker, self.content, run, self.tracker.bosses_seen(run["id"]))
        self.unspent = points["unspent"]
        if self.unspent >= UNSPENT_POINTS:
            if self.unspent_since is None:
                self.unspent_since = when
        else:
            self.unspent_since, self.unspent_told = None, False
        self._save_unspent()

    def _save_unspent(self) -> None:
        """Store the occurrence when it changed, inside the transaction of the change that caused it."""
        state = (self.run_id, self.unspent_since, self.unspent_told)
        if state == self.unspent_saved:
            return
        self.tracker.set_meta(UNSPENT_KEY, json.dumps({"run": state[0], "since": state[1], "told": state[2]}))
        self.unspent_saved = state

    def _last_behind(self) -> float | None:
        if self.run_id is None:
            return None
        row = self.tracker.db.execute(
            "select data from events where run_id = ? and kind = 'behind_baseline' order by id desc limit 1", (self.run_id,)
        ).fetchone()
        return json.loads(row[0]).get("delta") if row else None
