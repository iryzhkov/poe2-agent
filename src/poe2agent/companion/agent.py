"""The companion as the MCP tools and the CLI see it: the same snapshot and reports as the page,
read from the database the server writes, with the connection closed after each call.

These functions never follow the log themselves. Without a running server (`poe2 companion`) the
data is as old as observation.ageSeconds says, and observation.serverRunning is false.
"""

from __future__ import annotations

import json
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator

import yaml

from .. import paths
from .content import Content
from .journal import PRIORITIES
from .stage import FilterStage
from .tracker import Tracker
from .views import compact_report, resolve_run, run_report, snapshot

RUN_STATUSES = ("active", "finished", "stopped", "abandoned")
DETAILS = ("compact", "full")
MCP_MAX_WAIT_SECONDS = 50  # an MCP call that waits longer than this risks the client's timeout
POLL_SECONDS = 1.0  # how often a waiting reader looks for new journal entries (one indexed query)
RECENT_EVENTS = 5  # context given to a reader that starts without a cursor


@contextmanager
def opened(content: Content | None = None) -> Iterator[tuple[Tracker, Content]]:
    """The companion database and the zone notes, closed again afterwards."""
    tracker = Tracker(paths.home() / "companion.db")
    try:
        yield tracker, content or Content()
    finally:
        tracker.close()


@contextmanager
def opened_tracker() -> Iterator[Tracker]:
    """The companion database alone, for readers that do not need the zone notes."""
    tracker = Tracker(paths.home() / "companion.db")
    try:
        yield tracker
    finally:
        tracker.close()


def _detail(detail: str) -> str:
    if detail not in DETAILS:
        raise ValueError("detail must be 'compact' or 'full'")
    return detail


def state(detail: str = "compact") -> dict[str, Any]:
    with opened() as (tracker, content):
        return snapshot(tracker, content, filter_stage=FilterStage(), detail=_detail(detail))


def runs(limit: int = 20, status: str | None = None) -> dict[str, Any]:
    if not 1 <= int(limit) <= 200:
        raise ValueError("limit must be from 1 to 200")
    if status is not None and status not in RUN_STATUSES:
        raise ValueError(f"status must be one of {', '.join(RUN_STATUSES)}")
    with opened() as (tracker, _content):
        rows = tracker.runs(limit=int(limit), status=status)
        total = tracker.db.execute(
            "select count(*) from runs" + (" where status = ?" if status else ""), (status,) if status else ()
        ).fetchone()[0]
        return {"runs": rows, "shown": len(rows), "total": total, "observation": tracker.observation()}


def report(run: str | int = "last", baseline: int | None = None, detail: str = "compact", act: str | int | None = None) -> dict[str, Any]:
    _detail(detail)
    with opened() as (tracker, content):
        full = run_report(tracker, content, resolve_run(tracker, run), None if baseline is None else int(baseline))
        if detail == "compact":
            return compact_report(full, content, act)
        if act is not None:
            wanted = f"Act {act}" if str(act).isdigit() else str(act)
            full["zones"] = [row for row in full["zones"] if row["act"] == wanted]
            full["splits"] = [split for split in full["splits"] if split["act"] == wanted]
        return full


def overrides(action: str = "list", area: str | None = None, seed: str | None = None) -> Any:
    """Corrections made on the tablet: list them, reset one (the general one for an area, or one
    instance's with seed, or every scope with seed='*'), or export them as a YAML patch."""
    with opened() as (tracker, content):
        if action == "list":
            return tracker.overrides()
        if action == "export":
            return export_overrides(tracker, content)
        if action != "reset":
            raise ValueError("action must be list, reset or export")
        if not area:
            raise ValueError("area is required to reset a correction")
        key = content.canonical(area)
        removed = tracker.reset_override(key, None if seed == "*" else seed, every_scope=seed == "*")
        tracker.commit()
        return {"area": key, "removed": removed}


# The coaching journal


def _event(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "time": row["time"],
        "kind": row["kind"],
        "priority": PRIORITIES[row["priority"]],
        "runId": row["run_id"],
        "area": row["area"],
        **json.loads(row["data"]),
    }


def collapse(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Consecutive zone entries of one run become the last of them, listing the zones passed
    through, so a reader that fell behind gets one entry for where the player is now. High
    priority entries are never folded."""
    out: list[dict[str, Any]] = []
    for event in events:
        previous = out[-1] if out else None
        if (
            previous is not None
            and event["kind"] == previous["kind"] == "zone_entered"
            and event["priority"] != "high"
            and previous["priority"] != "high"
            and event["runId"] == previous["runId"]
        ):
            out.pop()
            passed = [*previous.get("passedThrough", []), previous["snapshot"].get("zone") or previous["area"]]
            event = {**event, "passedThrough": passed}
        out.append(event)
    return out


Cursor = str | int
BAD_CURSOR = "since must be a cursor returned by an earlier call (or a plain event id, 0 or more) or left out"


def parse_cursor(since: Cursor | None) -> tuple[str | None, int] | None:
    """A cursor is "<journal id>:<event id>": the journal it belongs to and the last entry read.
    A plain event id (an int or digits) is accepted too and taken to mean the current journal."""
    if since is None:
        return None
    if isinstance(since, bool):
        raise ValueError(BAD_CURSOR)
    if isinstance(since, int):
        journal, number = None, since
    else:
        journal, separator, digits = str(since).strip().rpartition(":")
        if separator and not journal:
            raise ValueError(BAD_CURSOR)
        try:
            number = int(digits)
        except ValueError:
            raise ValueError(BAD_CURSOR) from None
        journal = journal if separator else None
    if number < 0:
        raise ValueError(BAD_CURSOR)
    return journal, number


def make_cursor(journal_id: str, event_id: int) -> str:
    return f"{journal_id}:{event_id}"


def _check_events(since: Cursor | None, min_priority: str, limit: int) -> tuple[tuple[str | None, int] | None, str, int]:
    position = parse_cursor(since)
    if min_priority not in PRIORITIES:
        raise ValueError(f"min_priority must be one of {', '.join(PRIORITIES)}")
    if not 1 <= int(limit) <= 200:
        raise ValueError("limit must be from 1 to 200")
    return position, min_priority, int(limit)


def _reset_start(tracker: Tracker, rank: int, top: int) -> int:
    """Where a reader whose cursor belongs to another journal starts in this one: before the
    current run's first entry, or before the last few entries when no run is active, so entries
    the reader has not seen are not skipped."""
    run = tracker.active_run()
    if run is not None:
        first = tracker.db.execute("select min(id) from events where run_id = ?", (run["id"],)).fetchone()[0]
        if first is not None:
            return int(first) - 1
    rows = tracker.db.execute("select id from events where priority >= ? order by id desc limit ?", (rank, RECENT_EVENTS)).fetchall()
    return int(rows[-1]["id"]) - 1 if rows else top


def read_events(tracker: Tracker, since: Cursor | None, min_priority: str = "normal", limit: int = 20) -> dict[str, Any]:
    """Journal entries after the cursor since (None: from the current end), at min_priority or
    above, oldest first. The returned cursor skips entries below min_priority too, so passing it
    back never repeats or misses one; more says entries were left for the next call. A cursor
    from another journal (the database was replaced) restarts at this journal's current run and
    the result says cursorReset."""
    position = parse_cursor(since)
    rank = PRIORITIES.index(min_priority)
    journal_id = tracker.journal_id()
    top = int(tracker.db.execute("select coalesce(max(id), 0) from events").fetchone()[0])
    reset = False
    if position is None:
        start = top
    else:
        journal, start = position
        # A plain id beyond the end can only come from another journal; an older one cannot be
        # told apart, which is why cursors carry the journal id.
        if (journal is not None and journal != journal_id) or start > top:
            start, reset = _reset_start(tracker, rank, top), True
    rows = tracker.db.execute(
        "select * from events where id > ? and id <= ? and priority >= ? order by id limit ?", (start, top, rank, limit + 1)
    ).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    last = rows[-1]["id"] if more else max(top, start)
    out: dict[str, Any] = {"events": [_event(row) for row in rows], "cursor": make_cursor(journal_id, last), "more": more}
    if reset:
        out["cursorReset"] = True
    return out


def wait_for_events(
    tracker: Tracker,
    since: Cursor | None = None,
    wait_seconds: float = 0,
    min_priority: str = "normal",
    limit: int = 20,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """The entries after since, or, when there are none, the first ones written within
    wait_seconds, looking every POLL_SECONDS. Without since, the reader starts at the current end
    and gets the last few entries as recent context. A database file replaced during the wait is
    opened again and the cursor restarts in the new journal (cursorReset)."""
    position, min_priority, limit = _check_events(since, min_priority, limit)
    wait_seconds = max(float(wait_seconds), 0.0)
    deadline = clock() + wait_seconds
    recent: list[dict[str, Any]] | None = None
    tracker.reopen_if_replaced()
    cursor: Cursor | None = since
    if position is None:
        rank = PRIORITIES.index(min_priority)
        rows = tracker.db.execute("select * from events where priority >= ? order by id desc limit ?", (rank, RECENT_EVENTS)).fetchall()
        recent = [_event(row) for row in reversed(rows)]
    elif position[0] is None:  # a plain id names an entry of the journal open now
        cursor = make_cursor(tracker.journal_id(), position[1])
    started = clock()
    reset = False
    while True:
        result = read_events(tracker, cursor, min_priority, limit)
        cursor = result["cursor"]
        reset = reset or bool(result.get("cursorReset"))
        remaining = deadline - clock()
        if result["events"] or remaining <= 0:
            break
        sleep(min(POLL_SECONDS, remaining))
        tracker.reopen_if_replaced()  # one stat call; the cursor's journal id tells the rest
    tracker.reload_last_line()
    if reset:
        result["cursorReset"] = True
    result["timedOut"] = not result["events"]
    result["waitedSeconds"] = round(clock() - started, 1)
    result["observation"] = tracker.observation()
    if recent is not None:
        result["recent"] = recent
    return result


def next_events(
    since: Cursor | None = None,
    wait_seconds: float = 0,
    min_priority: str = "normal",
    limit: int = 20,
    collapse_zones: bool = True,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """One read of the coaching journal for an agent: events, cursor, more, timedOut and
    observation (gameRunning, serverRunning, ageSeconds), with routine zone entries collapsed."""
    _check_events(since, min_priority, limit)
    with opened_tracker() as tracker:
        result = wait_for_events(tracker, since, wait_seconds, min_priority, limit, clock, sleep)
    if collapse_zones:
        result["events"] = collapse(result["events"])
    return result


def follow_events(
    since: Cursor | None = None,
    min_priority: str = "normal",
    wait_seconds: float = 60,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> Iterator[dict[str, Any]]:
    """Every journal entry from since on (from now without it), as they are written, until the
    caller stops. The database stays open between reads and is opened again if the file is
    replaced, continuing at the new journal's current run."""
    _check_events(since, min_priority, 200)
    cursor: Cursor | None = since  # None until the first read sets it at the current end
    with opened_tracker() as tracker:
        while True:
            result = wait_for_events(tracker, cursor, wait_seconds, min_priority, 200, clock, sleep)
            cursor = result["cursor"]
            yield from result["events"]


def export_overrides(tracker: Tracker, content: Content) -> str:
    """General corrections as a YAML patch for the act files, to review and copy in by hand.
    Corrections for one instance only are listed as comments: they describe one seed's layout."""
    patch: dict[str, Any] = {}
    instance_lines = []
    for row in tracker.overrides():
        act = content.act(row["area"])
        if row["scope"] == "instance":
            note = " ".join((row["note"] or "").split())  # one line, so the comment stays a comment
            what = ", ".join(part for part in (f"exit {row['exit_at']}" if row["exit_at"] else "", note) if part)
            instance_lines.append(f"#   {row['area']} (seed {row['seed']}): {what}")
            continue
        entry: dict[str, Any] = {}
        if row["exit_at"]:
            entry["layout"] = {"exit": {"direction": row["exit_at"], "rule": "marked on the tablet", "confidence": "medium"}}
        if row["note"]:
            entry["tips"] = [row["note"]]
        file_name = act.get("_file", "unknown.yaml") if act else "unknown.yaml"
        patch.setdefault(file_name, {"zones": {}})["zones"][row["area"]] = entry
    header = [
        "# Corrections recorded on the companion tablet, as a patch for src/poe2agent/companion/content.",
        "# Review each one and merge it into the zone by hand: layout.exit replaces the exit, tips are added.",
        f"# Content revision: {content.revision}",
    ]
    if instance_lines:
        header += ["# For one instance only (not suggested for the shared notes):", *instance_lines]
    body = yaml.safe_dump(patch, sort_keys=True, allow_unicode=True) if patch else "{}\n"
    return "\n".join(header) + "\n" + body
