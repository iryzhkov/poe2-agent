"""A per-league archive of daily exchange prices, kept because poe.ninja forgets past leagues.

poe.ninja's exchange details endpoint returns about 180 days of daily prices for the current league
only; once a league ends its history is gone (index-state lists no old economy leagues). This module
keeps one JSON file per league under <poe2-agent home>/economy/archive/:

    {"format": 1, "league": "Runes of Aldur", "start": "2026-05-30", "updated": "...",
     "sources": [...],
     "imported": [{"file": "runes-of-aldur-history.json", "sha256": "..."}],  # raw dumps merged in
     "rates": [["2026-05-30", 34.6], ...],              # Exalted Orbs per Divine Orb, per day
     "items": {"Essence of Horror": {"category": "Essences", "detailsId": "...",
                                     "points": [["2026-05-30", 0.21, 1520.0], ...]}}}

Each point is [date, value in Divine Orbs, traded volume]. The Divine Orb itself is not stored as an
item: it is worth one Divine by definition and its Exalted value is the day's rate.

Three ways fill the archive:
- refresh() asks poe.ninja for every item's full daily history (one request at a time, with a
  pause before every request that reaches the site, a longer backoff after failures, and a stop
  after a few failures in a row; responses are cached under the prices cache);
- record_prices() adds a point from any price overview the tool fetched anyway (filter compiles,
  economy_prices), dated on the UTC day each category's response was fetched, and snapshot()
  fetches the overviews on purpose; so a league is archived even if it ends before anyone runs a
  full refresh;
- import_history() converts a raw dump of the details endpoint ({league, items: {name: {category,
  history}}}). Raw dumps named *-history.json directly under <home>/economy are merged in
  automatically when the archive is read, once per file content (recorded under "imported"),
  filling only days the archive does not have yet; the raw file is kept.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import economy, paths

FORMAT = 1
DETAILS_MAX_AGE = 12 * 3600
REQUEST_DELAY = 1.0
# After a failed request refresh waits BACKOFF seconds (doubling with each further failure in a
# row, or what a Retry-After header asks for) and stops after MAX_FAILURES failures in a row.
BACKOFF = 30.0
MAX_BACKOFF = 600.0
MAX_FAILURES = 3
# League launch dates (UTC), used as league day 0. A league missing here starts on the first day
# its archive has a Divine-to-Exalted rate.
KNOWN_STARTS = {
    "Runes of Aldur": "2026-05-30",
    "Forbidden Rites": "2026-09-04",
    "Conquerors of Wraeclast": "2026-12-11",
}


def economy_dir() -> Path:
    return paths.home() / "economy"


def archive_dir() -> Path:
    return economy_dir() / "archive"


def slug(league: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", league.lower()).strip("-") or "league"


def archive_path(league: str) -> Path:
    return archive_dir() / f"{slug(league)}.json"


def _day(timestamp: str) -> str:
    return timestamp[:10]


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def league_age() -> dict[str, Any] | None:
    """{league, day} of the current league from cached data only, or None without a reliable start:
    the known launch date, or the day the official league list first had it.

    The archive's first day is no start: it only says when price tracking began.
    """
    from .trade_client import TradeClient

    try:
        league = economy.default_league(cache_only=True)
        start = KNOWN_STARTS.get(league) or TradeClient().league_start(league)
    except (RuntimeError, OSError, ValueError, KeyError, TypeError):
        return None
    if start is None:
        return None
    day = (date.fromisoformat(_today()) - date.fromisoformat(start)).days
    return {"league": league, "day": day} if day >= 0 else None


def new_archive(league: str, start: str | None = None) -> dict[str, Any]:
    return {
        "format": FORMAT,
        "league": league,
        "start": start or KNOWN_STARTS.get(league),
        "updated": None,
        "sources": [],
        "imported": [],
        "rates": [],
        "items": {},
    }


def load(league: str) -> dict[str, Any] | None:
    path = archive_path(league)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def save(archive: dict[str, Any]) -> Path:
    """Write an archive atomically (a temporary file renamed over the old one).

    A start that is not known is not stored: status_of derives it from the data each time, so it
    moves back when older history (an imported dump) arrives after the first price lookup.
    """
    archive["updated"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    path = archive_path(archive["league"])
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(archive, separators=(",", ":")), encoding="utf-8")
    os.replace(temporary, path)
    return path


def _merge_series(series: list[list[Any]], new: dict[str, list[Any]], fill_only: bool = False) -> list[list[Any]]:
    """Merge {date: [values...]} into a sorted [[date, values...]] list.

    New values win on days both have, unless fill_only, which adds only days the series lacks.
    """
    existing = {row[0]: row[1:] for row in series}
    merged = {**existing, **new} if not fill_only else {**new, **existing}
    return [[day, *values] for day, values in sorted(merged.items())]


def merge_points(archive: dict[str, Any], name: str, category: str, points: dict[str, list[Any]], details_id: str | None = None, fill_only: bool = False) -> None:
    item = archive["items"].setdefault(name, {"category": category, "points": []})
    if not fill_only or not item["points"]:
        item["category"] = category
    if details_id and (not fill_only or not item.get("detailsId")):
        item["detailsId"] = details_id
    item["points"] = _merge_series(item["points"], points, fill_only)


def merge_rates(archive: dict[str, Any], rates: dict[str, float], fill_only: bool = False) -> None:
    archive["rates"] = _merge_series(archive["rates"], {day: [round(rate, 4)] for day, rate in rates.items()}, fill_only)


def _add_source(archive: dict[str, Any], source: str) -> None:
    if source not in archive["sources"]:
        archive["sources"].append(source)


def _history_points(history: list[dict[str, Any]]) -> dict[str, list[Any]]:
    points = {}
    for entry in history or []:
        rate = entry.get("rate")
        if rate is None or not entry.get("timestamp"):
            continue
        points[_day(entry["timestamp"])] = [float(rate), entry.get("volumePrimaryValue")]
    return points


def _rates_from_exalted(points: dict[str, list[Any]]) -> dict[str, float]:
    """Exalted per Divine from the Exalted Orb's value in Divine Orbs."""
    return {day: 1.0 / values[0] for day, values in points.items() if values[0]}


# Filling the archive ------------------------------------------------------------


def _raw_identity(path: Path, data: bytes) -> dict[str, str]:
    return {"file": path.name, "sha256": hashlib.sha256(data).hexdigest()}


def import_history(raw: dict[str, Any] | Path | str, start: str | None = None, fill_only: bool = False) -> dict[str, Any]:
    """Convert a raw details dump ({league, items: {name: {category, history}}}) into an archive and save it.

    Points already in the archive for other days are kept; the dump wins on days both have, unless
    fill_only, in which case the archive's own points win and the dump only fills missing days.
    """
    identity = None
    if isinstance(raw, (str, Path)):
        data = Path(raw).read_bytes()
        identity = _raw_identity(Path(raw), data)
        raw = json.loads(data)
    assert isinstance(raw, dict)
    return _import(raw, start, fill_only, identity)


def _import(raw: dict[str, Any], start: str | None, fill_only: bool, identity: dict[str, str] | None) -> dict[str, Any]:
    league = raw["league"]
    archive = load(league) or new_archive(league, start)
    if start:
        archive["start"] = start
    for name, entry in raw.get("items", {}).items():
        points = _history_points(entry.get("history", []))
        if name == "Divine Orb" or not points:
            continue
        merge_points(archive, name, entry.get("category", "Unknown"), points, entry.get("detailsId"), fill_only)
        if name == "Exalted Orb":
            merge_rates(archive, _rates_from_exalted(points), fill_only)
    _add_source(archive, f"import: {raw.get('source', 'poe.ninja exchange details')} ({raw.get('fetched', 'unknown date')})")
    imported = archive.setdefault("imported", [])
    if identity and identity not in imported:
        imported.append(identity)
    save(archive)
    return status_of(archive)


def import_pending() -> list[dict[str, Any]]:
    """Merge raw *-history.json dumps under <home>/economy that the league's archive has not taken in yet.

    A dump counts as taken in once its file name and content hash are listed under the archive's
    "imported"; a changed dump is merged again. The archive may already exist (a price lookup
    creates it), so the dump only fills days it lacks and never replaces a recorded point.
    """
    imported = []
    for raw_path in sorted(economy_dir().glob("*-history.json")):
        try:
            data = raw_path.read_bytes()
            raw = json.loads(data)
        except (OSError, ValueError):
            continue
        if not isinstance(raw, dict) or not raw.get("league"):
            continue
        identity = _raw_identity(raw_path, data)
        archive = load(raw["league"])
        if archive and identity in archive.get("imported", []):
            continue
        imported.append(_import(raw, None, True, identity))
    return imported


def record_prices(snapshot: dict[str, Any]) -> dict[str, Any] | None:
    """Add one daily point per item from an economy.prices() result.

    Each category's values are dated on the UTC day its response was fetched from poe.ninja
    (snapshot["observed"]), and the rate on the day its response was fetched ("ratesObserved").
    """
    league = snapshot.get("league")
    items = snapshot.get("items") or {}
    if not league or not items:
        return None
    fallback = snapshot.get("fetched") or _today()
    observed = snapshot.get("observed") or {}
    archive = load(league) or new_archive(league)
    days: set[str] = set()
    for name, item in items.items():
        if name == "Divine Orb" or item.get("divine") is None:
            continue
        day = _day(observed.get(item.get("category")) or fallback)
        days.add(day)
        merge_points(archive, name, item.get("category", "Unknown"), {day: [float(item["divine"]), item.get("volume")]}, item.get("detailsId"))
    rate = (snapshot.get("rates") or {}).get("exalted per divine")
    if rate:
        day = _day(snapshot.get("ratesObserved") or fallback)
        days.add(day)
        merge_rates(archive, {day: float(rate)})
    _add_source(archive, "daily overview snapshots")
    save(archive)
    return {"league": league, "days": sorted(days), "items": len(items)}


def snapshot(league: str | None = None, prices: Callable[..., dict[str, Any]] | None = None) -> dict[str, Any]:
    """Fetch today's overviews of every archived category and record them (13 cached requests)."""
    fetch = prices or economy.prices
    result = fetch(league, list(economy.ARCHIVE_TYPES))
    recorded = record_prices(result)
    return {"action": "snapshot", "recorded": recorded, "archive": status_of(load(result["league"]) or new_archive(result["league"]))}


def refresh(
    league: str | None = None,
    categories: list[str] | None = None,
    delay: float = REQUEST_DELAY,
    overview: Callable[[str, str], dict[str, Any]] | None = None,
    details: Callable[[str, str, str], dict[str, Any]] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Fetch the full daily history of every item in the current league and merge it into its archive.

    One request at a time: every request that actually reaches poe.ninja (overviews and details,
    successful or not) waits `delay` seconds after the previous one, and a failed request makes the
    next one wait longer (Retry-After when the site sends it, otherwise BACKOFF doubling). After
    MAX_FAILURES failures in a row the refresh stops and reports what it did not do. Responses are
    cached for 12 hours, so an interrupted refresh resumes cheaply, and the archive is saved after
    each category, so a failure keeps what was fetched. About 400 requests for every category; pass
    categories to refresh only some.
    """
    league = league or economy.default_league()
    # stale_ok=False: a failed request must reach the pacer, not be hidden behind an expired cache.
    get_overview = overview or (lambda lg, kind: economy.overview(lg, kind, stale_ok=False))
    get_details = details or (lambda lg, kind, did: economy.details(lg, kind, did, DETAILS_MAX_AGE, stale_ok=False))
    archive = load(league) or new_archive(league)
    kinds = categories or list(economy.ARCHIVE_TYPES)
    pacer = _Pacer(delay, sleep)
    errors: list[str] = []
    done: list[str] = []
    for kind in kinds:
        overview_cache = economy.overview_cache_name(league, kind)
        try:
            data = pacer.call(get_overview, league, kind, cached=economy.is_fresh(overview_cache, economy.CACHE_SECONDS))
        except RuntimeError as exc:
            errors.append(f"{kind}: {exc}")
            if pacer.stopped:
                break
            continue
        day = _day(economy.utc_stamp(economy.fetched_at(overview_cache) or time.time()))
        names = {item["id"]: item for item in data.get("items", [])}
        rate = (data.get("core") or {}).get("rates", {}).get("exalted")
        if rate:
            merge_rates(archive, {day: float(rate)})
        for line in data.get("lines", []):
            item = names.get(line.get("id"))
            if not item or item["name"] == "Divine Orb" or not item.get("detailsId"):
                continue
            cached = economy.is_fresh(economy.details_cache_name(league, kind, item["detailsId"]), DETAILS_MAX_AGE)
            try:
                response = pacer.call(get_details, league, kind, item["detailsId"], cached=cached)
            except RuntimeError as exc:
                errors.append(f"{item['name']}: {exc}")
                if pacer.stopped:
                    break
                continue
            pair = next((pair for pair in response.get("pairs", []) if pair.get("id") == "divine"), None)
            points = _history_points(pair.get("history", []) if pair else [])
            if not points and line.get("primaryValue") is not None:
                points = {day: [float(line["primaryValue"]), line.get("volumePrimaryValue")]}
            if not points:
                continue
            merge_points(archive, item["name"], kind, points, item["detailsId"])
            if item["name"] == "Exalted Orb":
                merge_rates(archive, _rates_from_exalted(points))
        _add_source(archive, "poe.ninja exchange details")
        save(archive)
        if pacer.stopped:
            break
        done.append(kind)
    result = {
        "action": "refresh",
        "league": league,
        "categories": kinds,
        "complete": not pacer.stopped and not errors,
        "requests": pacer.requests,
        "failedRequests": pacer.failures,
        "errors": errors[:20],
        "archive": status_of(archive),
    }
    if pacer.stopped:
        result["stopped"] = pacer.stopped
        result["categoriesDone"] = done
        result["categoriesNotDone"] = [kind for kind in kinds if kind not in done]
    return result


class _Pacer:
    """Spaces out the requests that reach poe.ninja, backs off after failures, and gives up after a few."""

    def __init__(self, delay: float, sleep: Callable[[float], None], max_failures: int = MAX_FAILURES):
        self.delay = delay
        self.sleep = sleep
        self.max_failures = max_failures
        self.requests = 0
        self.failures = 0
        self.in_a_row = 0
        self.wait = delay
        self.stopped: str | None = None

    def call(self, fetch: Callable[..., Any], *args: Any, cached: bool = False) -> Any:
        """fetch(*args); cached calls are read from the prices cache and are not paced."""
        if cached:
            return fetch(*args)
        if self.requests and self.wait > 0:
            self.sleep(self.wait)
        self.requests += 1
        try:
            result = fetch(*args)
        except RuntimeError as exc:
            self._failed(exc)
            raise
        self.in_a_row = 0
        self.wait = self.delay
        return result

    def _failed(self, exc: RuntimeError) -> None:
        self.failures += 1
        self.in_a_row += 1
        retry_after = getattr(exc, "retry_after", None)
        status = getattr(exc, "status", None)
        if retry_after is not None and retry_after > MAX_BACKOFF:
            self.stopped = f"poe.ninja asked to wait {retry_after:.0f} seconds (HTTP {status}); stopped instead. Run refresh again later; fetched responses are cached."
            return
        backoff = retry_after if retry_after is not None else BACKOFF * 2 ** (self.in_a_row - 1)
        self.wait = min(MAX_BACKOFF, max(self.delay, backoff))
        if self.in_a_row >= self.max_failures:
            self.stopped = (
                f"Stopped after {self.in_a_row} failed requests to poe.ninja in a row (last: {exc}). "
                "The archive keeps everything fetched so far; run refresh again later to continue (fetched responses are cached)."
            )


# Reading the archive --------------------------------------------------------------


def status_of(archive: dict[str, Any]) -> dict[str, Any]:
    days = sorted({row[0] for item in archive["items"].values() for row in item["points"]} | {row[0] for row in archive["rates"]})
    start = archive.get("start") or (archive["rates"][0][0] if archive["rates"] else days[0] if days else None)
    last = days[-1] if days else None
    span = (date.fromisoformat(last) - date.fromisoformat(start)).days if start and last else None
    categories: dict[str, int] = {}
    for item in archive["items"].values():
        categories[item["category"]] = categories.get(item["category"], 0) + 1
    return {
        "league": archive["league"],
        "start": start,
        "firstDay": days[0] if days else None,
        "lastDay": last,
        "leagueDays": span,
        "daysWithData": len(days),
        "rateDays": len(archive["rates"]),
        "items": len(archive["items"]),
        "categories": dict(sorted(categories.items())),
        "updated": archive.get("updated"),
        "sources": archive.get("sources", []),
        "file": str(archive_path(archive["league"])),
    }


def load_all() -> list[dict[str, Any]]:
    """Every archived league, oldest start first (raw dumps waiting under <home>/economy are imported first)."""
    import_pending()
    archives = []
    for path in sorted(archive_dir().glob("*.json")):
        try:
            archive = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(archive, dict) and archive.get("format") == FORMAT:
            archives.append(archive)
    return sorted(archives, key=lambda archive: status_of(archive)["start"] or "")


def run_action(action: str = "status", league: str | None = None, categories: list[str] | None = None) -> dict[str, Any]:
    """status, refresh (full daily history from poe.ninja) or snapshot (today's overviews)."""
    if action == "status":
        return status()
    if action == "refresh":
        return refresh(league, categories)
    if action == "snapshot":
        return snapshot(league)
    raise ValueError("action must be status, refresh or snapshot.")


def status() -> dict[str, Any]:
    leagues = [status_of(archive) for archive in load_all()]
    current = max(leagues, key=lambda league: league["lastDay"] or "", default=None)
    return {
        "directory": str(archive_dir()),
        "leagues": leagues,
        "current": current["league"] if current else None,
        "note": (
            "poe.ninja keeps no history for past leagues, so this archive is the only record. "
            "Run refresh during a league for full daily history; every price lookup also adds a daily point."
        ),
    }
