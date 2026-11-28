"""Persistent, user-requested studies consumed by the companion."""

import asyncio
import logging
from uuid import uuid4

from . import settings, trade_client, trade_study

POLL_SECONDS = 30


def _path():
    return trade_study.directory() / "study-queue.json"


def _lock():
    return trade_client.file_lock(_path().with_suffix(".lock"))


def _state():
    return trade_client.read_json(_path(), [])


def _locked():
    try:
        with trade_client.file_lock(trade_study.directory() / "study.lock", blocking=False):
            return False
    except BlockingIOError:
        return True


def _records():
    records = {}
    for path in sorted((trade_study.directory() / "studies").glob("*.json"), reverse=True):
        record = trade_client.read_json(path, {})
        if queue_id := record.get("queueId"):
            records.setdefault(queue_id, record)
    return records


def _waiting(entries, records):
    return [entry for entry in entries if records.get(entry["id"], {}).get("status") != "complete"]


def _limits():
    return trade_client.read_json(trade_study.directory() / "limits.json", {})


def queue_status(active=None):
    with _lock():
        records = _records()
        entries = _waiting(_state(), records)
        if not entries:
            return []
        if active is None:
            active = trade_study.sell_tiers()["progress"]
            if active and active["status"] not in ("queued", "running"):
                active = None
        limits = _limits()
        now = trade_client.TradeClient()._limit_clock()
        spacing = trade_client.SEARCH_GAP * trade_client._slowdown(limits, now)
        seconds = max(0, limits.get("blocked", 0) - now)
        if active and not any(entry["id"] == active.get("queueId") for entry in entries):
            seconds += max(0, active["planned"] - active["done"]) * spacing
        result = []
        for entry in entries:
            record = records.get(entry["id"], {})
            planned = record.get("planned", entry["planned"])
            done = record.get("done", 0)
            seconds += max(0, planned - done) * spacing
            running = active is not None and active.get("queueId") == entry["id"]
            status = "running" if running else "paused" if entry.get("started") else "queued"
            result.append({**entry, "position": len(result) + 1, "etaSeconds": round(seconds),
                           "planned": planned, "done": done, "status": status,
                           "error": record.get("error") if status == "paused" else None})
        return result


def change_queue(action, target, bulk_ceiling=trade_study.BULK_CEILING_DIVINE):
    if not isinstance(target, str):
        raise ValueError("Choose a study target")
    key, = trade_study._ids([target])
    scope = next(row for row in trade_study.targets() if row["id"] == key)
    with _lock():
        entries = _waiting(_state(), _records())
        entry = next((row for row in entries if row["target"] == key), None)
        if action == "add":
            trade_study.validate_bulk_ceiling(bulk_ceiling)
            trade_study.require_enabled()
            if entry is None:
                plans = trade_study.plan(scope["kind"], scope["variant"], explicit=True)
                entries.append({"id": uuid4().hex, "target": key, "kind": scope["kind"],
                                "variant": scope["variant"], "name": scope["name"],
                                "bulkCeilingDivine": bulk_ceiling,
                                "planned": trade_study.describe(plans)["planned"]})
        elif action in ("remove", "front"):
            if entry is None:
                raise ValueError("Target is not queued")
            if entry.get("started") and _locked():
                raise trade_study.TradeError("The study is running")
            entries.remove(entry)
            if action == "front":
                position = int(bool(entries and entries[0].get("started")))
                entries.insert(position, entry)
        else:
            raise ValueError("Unknown queue action")
        trade_client.write_json(_path(), entries)
    return queue_status()


def run_next():
    if not settings.trade_studies()[0]:
        return  # studies are off: queued entries wait until they are turned on
    with _lock():
        entries = _state()
        if not entries or _locked():
            return
        waiting = _waiting(entries, _records())
        if waiting != entries:
            trade_client.write_json(_path(), waiting)
        if not waiting:
            return
        now = trade_client.TradeClient()._limit_clock()
        entry = waiting[0]
        if now < max(_limits().get("blocked", 0), entry.get("retryAt", 0)):
            return
        # A dispatch interrupted before spawn is retried with the same queue ID.
        entry.update(started=True, retryAt=now + POLL_SECONDS)
        trade_client.write_json(_path(), waiting)
        trade_study.start_background(entry["kind"], entry["variant"], queue_id=entry["id"],
                                     ttl_hours=0, bulk_ceiling=entry["bulkCeilingDivine"])


async def watch():
    while True:
        try:
            await asyncio.to_thread(run_next)
        except (OSError, RuntimeError, ValueError):
            logging.getLogger(__name__).exception("Could not dispatch the next bulk study")
        await asyncio.sleep(POLL_SECONDS)
