"""Keeping price-based item filters current: refresh poe.ninja prices and recompile every filter
plan that has a price rule.

The companion server calls this when the game starts (the log's "LOG FILE OPENING" line), so the
legacy filter the game loads at the login screen has recent prices. The companion routes policy
profiles through the same refresh it runs after hourly snapshots. `poe2 filter
refresh-prices` recompiles on demand. Plans without price rules are left alone, and a plan
whose compile fails keeps its previous filter: the compiler refuses to write a filter with errors,
and a failed price fetch stops the compile before anything is written.

The outcome is a small JSON record kept in the companion database's meta table (key
filter_refresh), shown as `filterRefresh` in the live state.
"""

from __future__ import annotations

import calendar
import json
import time
from typing import Any, Callable

from . import economy, settings
from .filter_store import FilterStore, PlanCompiler, PlanStore

# Prices fetched less than this long ago are used as they are; older ones are fetched again. It is
# below economy.CACHE_SECONDS, so a game start refreshes an hour-old cache without forcing a
# request for prices that are already recent.
FRESH_SECONDS = 1800
# A second game start within this long does not refresh again (a crash and a quick restart).
COOLDOWN_SECONDS = 300
# A game-start line older than this when it is read is history, not a game starting now.
LIVE_WINDOW_SECONDS = 120
META_KEY = "filter_refresh"
ENV = "POE2AGENT_FILTER_WATCHDOG"
ERROR_LIMIT = 300  # characters kept of each error message

PriceSource = Callable[[str | None], dict[str, Any]]


def enabled() -> bool:
    """Whether the companion refreshes filters when the game starts: filters.watchdog in the
    settings; POE2AGENT_FILTER_WATCHDOG=0 turns it off."""
    return bool(settings.get("filters.watchdog"))


def uses_prices(plan: dict[str, Any]) -> bool:
    """Whether compiling the plan looks up prices: it has an enabled rule with a price."""
    rules = plan.get("rules") or []
    if not isinstance(rules, list) or not all(isinstance(rule, dict) for rule in rules):
        raise ValueError("the plan's rules must be a list of objects")
    return any(rule.get("price") and not rule.get("disabled") for rule in rules)


def _stamp_seconds(stamp: str | None) -> float | None:
    try:
        return float(calendar.timegm(time.strptime(stamp or "", "%Y-%m-%dT%H:%M:%SZ")))
    except ValueError:
        return None


class _Prices:
    """One price lookup per league for all the plans of a refresh, failures included, so a site
    that is down is asked once rather than once per plan."""

    def __init__(self, source: PriceSource) -> None:
        self.source = source
        self.results: dict[str | None, dict[str, Any] | Exception] = {}

    def __call__(self, league: str | None) -> dict[str, Any]:
        if league not in self.results:
            try:
                self.results[league] = self.source(league)
            except Exception as exc:  # noqa: BLE001 - remembered and raised to each plan's compile
                self.results[league] = exc
        result = self.results[league]
        if isinstance(result, Exception):
            raise result
        return result


def refresh(
    plans: PlanStore | None = None,
    store: FilterStore | None = None,
    price_source: PriceSource | None = None,
    compiler_factory: Callable[[FilterStore, PriceSource], PlanCompiler] | None = None,
    max_age: int = FRESH_SECONDS,
    trigger: str = "manual",
    clock: Callable[[], float] = time.time,
    policy_refresh: Callable[[str], dict] | None = None,
) -> dict[str, Any]:
    """Fetch prices (cached ones younger than max_age are kept) and compile every plan with a
    price rule. Never raises: failures are listed under errors and those plans keep their filter."""
    started = clock()
    outcome: dict[str, Any] = {
        "time": economy.utc_stamp(started),
        "trigger": trigger,
        "compiled": [],
        "skipped": [],
        "league": None,
        "pricesFetched": None,
        "pricesStale": False,
        "errors": [],
    }
    try:
        plans = plans or PlanStore()
        store = store or FilterStore()
        # stale_ok=False: if poe.ninja cannot be reached, the compile fails and the plan keeps its
        # previous filter, rather than being rewritten from expired prices and reported as fine.
        source = price_source or (lambda league: economy.prices(league, max_age=max_age, stale_ok=False))
        prices = _Prices(source)
        compiler = (compiler_factory or (lambda filters, lookup: PlanCompiler(filters, price_source=lookup)))(store, prices)
        for plan in plans.all():
            name = plan.get("name", "?") if isinstance(plan, dict) else "?"
            # Everything about one plan, inspecting it included, stays inside its own error boundary.
            try:
                if trigger == "game start" and "policy" in plan:
                    result = policy_refresh(name) if policy_refresh else {}
                    if result.get("lastError"):
                        outcome["errors"].append({"plan": name, "error": result["lastError"][:ERROR_LIMIT]})
                    elif result.get("compiled"):
                        outcome["compiled"].append({"plan": name, "output": plan.get("output") or name,
                                                    "priceItems": result["count"]})
                    else:
                        outcome["skipped"].append(name)
                    continue
                if not uses_prices(plan):
                    outcome["skipped"].append(name)
                    continue
                report = compiler.compile(plan)
                notes = report.get("prices") or []
            except Exception as exc:  # noqa: BLE001 - one plan's failure must not stop the others
                outcome["errors"].append({"plan": name, "error": str(exc)[:ERROR_LIMIT]})
                continue
            outcome["compiled"].append({"plan": name, "output": report.get("output"), "priceItems": sum(note.get("items", 0) for note in notes)})
            if notes:
                outcome["league"] = outcome["league"] or notes[0].get("league")
                fetched = min(note["pricesFetched"] for note in notes if note.get("pricesFetched"))
                if outcome["pricesFetched"] is None or fetched < outcome["pricesFetched"]:
                    outcome["pricesFetched"] = fetched
    except Exception as exc:  # noqa: BLE001 - the plan folder itself could not be read
        outcome["errors"].append({"plan": None, "error": str(exc)[:ERROR_LIMIT]})
    fetched_at = _stamp_seconds(outcome["pricesFetched"])
    # poe.ninja unreachable: the price lookup falls back to an older cached copy, which is used but flagged.
    outcome["pricesStale"] = fetched_at is not None and started - fetched_at > max_age + 60
    outcome["ok"] = not outcome["errors"]
    outcome["seconds"] = round(clock() - started, 2)
    return outcome


def record(tracker: Any, outcome: dict[str, Any]) -> None:
    """Keep the outcome in the companion database for the live state and `poe2 runs state`."""
    tracker.set_meta(META_KEY, json.dumps(outcome))
    tracker.commit()


def last(tracker: Any) -> dict[str, Any] | None:
    """The last refresh as the live state shows it, or None before the first one."""
    raw = tracker._meta(META_KEY)
    if not raw:
        return None
    try:
        outcome = json.loads(raw)
    except ValueError:
        return None
    return {
        "time": outcome.get("time"),
        "trigger": outcome.get("trigger"),
        "ok": outcome.get("ok"),
        "plans": [entry.get("plan") for entry in outcome.get("compiled") or []],
        "league": outcome.get("league"),
        "pricesFetched": outcome.get("pricesFetched"),
        "pricesStale": outcome.get("pricesStale", False),
        "errors": outcome.get("errors") or [],
    }


class Watchdog:
    """Decides when a game-start line should refresh the filters: only for a line read live (not
    the backlog read at startup), written within LIVE_WINDOW_SECONDS, and not within
    COOLDOWN_SECONDS of the last refresh it started."""

    def __init__(self, run: Callable[[], dict[str, Any]] | None = None, cooldown: float = COOLDOWN_SECONDS) -> None:
        self.run = run or (lambda: refresh(trigger="game start"))
        self.cooldown = cooldown
        self.last_started: float | None = None
        self.running = False

    def should_run(self, line_time: float, now: float) -> bool:
        if self.running or now - line_time > LIVE_WINDOW_SECONDS:
            return False
        return self.last_started is None or now - self.last_started >= self.cooldown

    def started(self, now: float) -> None:
        self.last_started = now
        self.running = True

    def finished(self) -> None:
        self.running = False
