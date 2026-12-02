"""Unauthenticated trade2 requests, cache and cross-process rate accounting."""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from email.utils import parsedate_to_datetime
from datetime import timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from tempfile import NamedTemporaryFile


from . import paths
from ._lock import file_lock  # noqa: F401  (callers use trade_client.file_lock)

BASE = "https://www.pathofexile.com/api/trade2"
try:
    VERSION = version("poe2-agent")
except PackageNotFoundError:
    VERSION = "dev"
USER_AGENT = f"poe2-agent/{VERSION} (personal tool)"


def user_agent() -> str:
    """USER_AGENT, with trade.contact from the settings when one is set, so the site can reach the user."""
    from . import settings

    contact = settings.user_agent_contact()
    return f"poe2-agent/{VERSION} (contact: {contact})" if contact else USER_AGENT

TTL = 24 * 3600
# Conservative bootstrap until the endpoint announces its policy.
BOOTSTRAP = {"ip": [[5, 10, 60], [15, 60, 300], [30, 300, 1800], [600, 21600, 3600]]}
RETENTION = 86400
# Use at most a third of every announced window, and space requests out. Staying at half of the
# announced windows with bursts of five fetches a second still drew a 429 from the trade site.
SHARE = 3
MIN_GAP = 2.0
# A 429 without rate-limit headers blocks for its Retry-After plus this margin.
RETRY_MARGIN = 60
# The trade site also enforces search limits it does not announce: two studies that kept to a
# third of every announced window (one search per ~11 s) drew a 600 s 429 after 16-26 searches.
# Searches are therefore spaced SEARCH_GAP apart, and every 429 doubles all spacing (up to
# MAX_SLOWDOWN), halving again for each SLOWDOWN_DECAY seconds without one.
SEARCH_GAP = 30.0
MAX_SLOWDOWN = 8
SLOWDOWN_DECAY = 21600


def _slowdown(state: dict, now: float) -> float:
    entry = state.get("slowdown") or {}
    factor, since = entry.get("factor", 1), entry.get("since", now)
    return max(1.0, factor / 2 ** max(0, int((now - since) // SLOWDOWN_DECAY)))


def _note_429(state: dict, now: float) -> None:
    state["slowdown"] = {"factor": min(MAX_SLOWDOWN, _slowdown(state, now) * 2), "since": now}
CLOCK_ANCHOR = (time.time(), time.monotonic())


class TradeError(RuntimeError):
    pass


class TradePaused(TradeError):
    pass


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temp = Path(file.name)
        try:
            json.dump(value, file, ensure_ascii=False, separators=(",", ":"))
            file.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def _triples(value: str) -> dict[int, tuple[int, int]]:
    windows = {}
    for row in value.split(","):
        if not re.fullmatch(r"[0-9]+:[1-9][0-9]*:[0-9]+", row.strip()):
            raise ValueError("Invalid rate-limit window")
        count, seconds, penalty = map(int, row.split(":"))
        if seconds in windows:
            raise ValueError("Duplicate rate-limit window")
        windows[seconds] = (count, penalty)
    return windows


def _http_timestamp(value: str) -> float:
    stamp = parsedate_to_datetime(value)
    return (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).timestamp()


def _retry_until(value: str, now: float, server_date: str = "") -> float:
    if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value.strip()):
        delay = float(value)
        return now + delay if math.isfinite(delay) else now
    try:
        deadline = _http_timestamp(value)
    except (ValueError, TypeError, OverflowError):
        return now
    try:
        reference = _http_timestamp(server_date)
    except (ValueError, TypeError, OverflowError):
        reference = now
    return now + max(0, deadline - reference)


def _bucket(state: dict, endpoint: str) -> dict:
    policy = state["endpoints"].get(endpoint, endpoint)
    return state["policies"].setdefault(policy, {"rules": BOOTSTRAP, "hits": [], "debt": {}})


def _observe(state: dict, endpoint: str, headers, now: float, status: int) -> None:
    headers = {k.lower(): v for k, v in headers.items()}
    old = _bucket(state, endpoint)
    # The public catalogs omit rate-limit headers. Account for them using
    # bootstrap windows, and still require a valid policy on a rate-limit reply.
    rate_headers = {key for key in headers if key.startswith("x-rate-limit-")}
    if (endpoint in ("leagues", "stats") and endpoint not in state["endpoints"]
            and status == 200 and not rate_headers and "retry-after" not in headers):
        old["hits"][-1] = now
        return
    retry = _retry_until(headers.get("retry-after", ""), now, headers.get("date", ""))
    if status == 429:
        _note_429(state, now)
    try:
        policy = headers["x-rate-limit-policy"].strip()
        names = [name.strip() for name in headers["x-rate-limit-rules"].lower().split(",")]
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", policy):
            raise ValueError("Invalid rate-limit policy")
        if set(names) - {"ip", "account"} or len(set(names)) != len(names):
            raise ValueError("Unknown or duplicate rate-limit rule")
        expected = {"x-rate-limit-policy", "x-rate-limit-rules"}
        rules = {}
        usage = {}
        for name in names:
            prefix = "x-rate-limit-" + name
            expected.update((prefix, prefix + "-state"))
            announced = _triples(headers[prefix])
            usage[name] = _triples(headers[prefix + "-state"])
            if announced.keys() != usage[name].keys():
                raise ValueError("Rate-limit windows and state disagree")
            rules[name] = [[limit, seconds, penalty]
                           for seconds, (limit, penalty) in announced.items()]
        if rate_headers != expected:
            raise ValueError("Unexpected rate-limit header")
    except (KeyError, ValueError) as exc:
        if status == 429 and retry > now:
            # The server names the penalty; it sends no rate-limit headers with it.
            state["blocked"] = max(state["blocked"], retry + RETRY_MARGIN)
            raise TradePaused(f"The trade site rate-limited this IP (HTTP 429) for {round(retry - now)}s") from exc
        fallback = max(seconds for rows in old["rules"].values() for _, seconds, _ in rows)
        state["blocked"] = max(state["blocked"], retry + 1, now + fallback + 1)
        raise TradePaused(f"Trade paused because {endpoint} returned invalid rate-limit headers") from exc

    old["hits"].pop()
    state["endpoints"][endpoint] = policy
    bucket = _bucket(state, endpoint)
    bucket["hits"].append(now)
    bucket["rules"] = rules
    for name, windows in usage.items():
        for seconds, (used, penalty) in windows.items():
            if penalty:
                retry = max(retry, now + penalty)
            local = sum(hit + seconds + 1 > now for hit in bucket["hits"])
            key = f"{name}:{seconds}"
            if used > local:
                bucket["debt"][key] = [used - local, now + seconds + 1]
            else:
                bucket["debt"].pop(key, None)
    if status == 429 and retry <= now:
        retry = now + max(max(seconds, penalty) for rows in rules.values() for _, seconds, penalty in rows)
    if retry > now:
        state["blocked"] = max(state["blocked"], retry + 1)


def _wait_until(state: dict, endpoint: str, now: float) -> float:
    bucket = _bucket(state, endpoint)
    # Unknown endpoints could share an already discovered policy.
    buckets = [bucket] if endpoint in state["endpoints"] else list(state["policies"].values())
    latest = max((hit for policy in state["policies"].values() for hit in policy["hits"]), default=0)
    slow = _slowdown(state, now)
    ready = max(state["blocked"], latest + MIN_GAP * slow)
    if endpoint == "search":
        ready = max(ready, max(bucket["hits"], default=0) + SEARCH_GAP * slow)
    for policy in buckets:
        hits = policy["hits"]
        for name, rows in policy["rules"].items():
            for limit, seconds, _ in rows:
                expiries = [hit + seconds + 1 for hit in hits if hit + seconds + 1 > now]
                debt, until = policy["debt"].get(f"{name}:{seconds}", (0, 0))
                if until > now:
                    expiries.extend([until] * min(debt, limit))
                if limit == 0:
                    raise TradePaused(f"Trade rule {name} prohibits requests for this policy.")
                share = limit // SHARE
                if share == 0:
                    raise TradePaused(f"Trade rule {name} allows {limit} requests per {seconds}s. "
                                      f"A one-in-{SHARE} budget admits none.")
                if len(expiries) >= share:
                    ready = max(ready, sorted(expiries)[-share])
    return ready


# A league that a check finds new started that day only if the previous check was this recent.
LEAGUE_CHECK_GAP = 2 * 86400


def _league_starts(previous, data, now: float) -> dict[str, str | None]:
    """The UTC day each listed league was first seen, or None when that says nothing about its start."""
    if not previous:
        return {}
    known = dict.fromkeys((row["id"] for row in previous["data"].get("result", [])), None)
    starts = {**known, **previous.get("starts", {})}
    recent = known and 0 <= now - previous["at"] <= LEAGUE_CHECK_GAP
    for row in data.get("result", []):
        starts.setdefault(row["id"], time.strftime("%Y-%m-%d", time.gmtime(now)) if recent else None)
    return starts


def _is_online(value):
    # The trade site includes AFK sellers in its online search.
    return value is True or isinstance(value, dict)


def _cache_listing(row):
    if row is None:
        return None
    item = row["item"]
    listing = row["listing"]
    return {
        "id": row["id"],
        "listing": {"indexed": listing.get("indexed"), "price": listing.get("price"),
                    "account": {"online": _is_online(listing.get("account", {}).get("online"))}},
        "item": {key: value for key, value in item.items() if key in ("baseType", "corrupted", "properties")
                 or key.endswith("Mods")},
    }


class TradeClient:
    def __init__(self, directory: Path | None = None, ttl: float = TTL,
                 opener=None, clock=None, sleep=None, monotonic=None):
        if ttl < 0 or not math.isfinite(ttl):
            raise ValueError("Trade cache TTL must be finite and nonnegative")
        self.directory = directory or paths.home() / "trade"
        self.ttl = ttl
        self.open = opener or urllib.request.urlopen
        self.clock = clock or time.time
        self.sleep = sleep or time.sleep
        self.monotonic = monotonic or time.monotonic
        # All production clients in this process share the same clock reference.
        self._clock_anchor = CLOCK_ANCHOR if clock is None and monotonic is None else (self.clock(), self.monotonic())

    def _cache(self, route: str, payload: bytes | None = None) -> Path:
        key = hashlib.sha256(route.encode() + b"\0" + (payload or b"")).hexdigest()
        return self.directory / "responses" / f"{key}.json"

    def request(self, endpoint: str, route: str, body=None, *, ttl: float | None = None,
                cache_only: bool = False):
        payload = None if body is None else json.dumps(body, sort_keys=True).encode()
        cache = self._cache(route, payload)
        state_path = self.directory / "limits.json"
        max_age = self.ttl if ttl is None else ttl
        if cache_only:
            cached = read_json(cache, None)
            if cached is not None and 0 <= self.clock() - cached["at"] < max_age:
                return self._response_data(endpoint, cached["data"], cached["at"])
            raise TradeError(f"No fresh cached trade {endpoint} response")
        while True:
            with file_lock(self.directory / "queue.lock"):
                now = self._limit_clock()
                cached = read_json(cache, None)
                if cached is not None and 0 <= self.clock() - cached["at"] < max_age:
                    return self._response_data(endpoint, cached["data"], cached["at"])
                state = read_json(state_path, {"endpoints": {}, "policies": {}, "blocked": 0})
                ready = _wait_until(state, endpoint, now)
                if ready <= now:
                    return self._send(endpoint, route, payload, state, state_path, cache, now)
                if state["blocked"] > now:
                    deadline = self.clock() + state["blocked"] - now
                    try:
                        stamp = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(deadline))
                    except (OverflowError, OSError):
                        raise TradePaused("Trade requests paused by the server.") from None
                    raise TradePaused(f"Trade requests paused until {stamp}. Resume after that time.")
            # Wait for admission only. A failed HTTP operation is never retried here.
            self.sleep(min(ready - now, 60))

    def _limit_clock(self):
        wall, monotonic = self._clock_anchor
        return wall + max(0, self.monotonic() - monotonic)

    def _record_limits(self, state, endpoint, headers, status, state_path):
        try:
            _observe(state, endpoint, headers, self._limit_clock(), status)
        finally:
            write_json(state_path, state)

    def _send(self, endpoint, route, payload, state, state_path, cache, now):
        for bucket in state["policies"].values():
            retention = max(RETENTION, *(seconds for rows in bucket["rules"].values()
                                         for _, seconds, _ in rows))
            bucket["hits"] = [hit for hit in bucket["hits"] if hit > now - retention]
        # Reserve through the socket timeout if the process exits mid-request.
        _bucket(state, endpoint)["hits"].append(now + 30)
        write_json(state_path, state)
        request = urllib.request.Request(BASE + route, data=payload, headers={
            "User-Agent": user_agent(), "Accept": "application/json", "Content-Type": "application/json",
        })
        try:
            with self.open(request, timeout=30) as response:
                observed = self.clock()
                self._record_limits(state, endpoint, response.headers, response.status, state_path)
                data = json.loads(response.read())
        except urllib.error.HTTPError as exc:
            try:
                self._record_limits(state, endpoint, exc.headers or {}, exc.code, state_path)
            finally:
                exc.close()
            error = TradePaused if exc.code == 429 else TradeError
            raise error(f"Official trade {endpoint} returned HTTP {exc.code}") from exc
        except (OSError, ValueError) as exc:
            raise TradeError(f"Official trade {endpoint} failed: {exc}") from exc
        if endpoint == "fetch":
            data = {"result": [_cache_listing(row) for row in data.get("result", [])]}
        starts = {"starts": _league_starts(read_json(cache, None), data, observed)} if endpoint == "leagues" else {}
        write_json(cache, {"at": observed, "data": data, **starts})
        return self._response_data(endpoint, data, observed)

    @staticmethod
    def _response_data(endpoint, data, observed):
        if endpoint == "fetch":
            return {**data, "fetchedAt": observed}
        if endpoint == "search":
            return {**data, "searchedAt": observed}
        return data

    def leagues(self, ttl: float = TTL, *, cache_only: bool = False):
        return self.request("leagues", "/data/leagues", ttl=ttl, cache_only=cache_only)

    def league_start(self, league: str) -> str | None:
        """The UTC day the cached league list first had this league, when that is its start."""
        return (read_json(self._cache("/data/leagues"), None) or {}).get("starts", {}).get(league)

    def stats(self):
        return self.request("stats", "/data/stats")

    def search(self, league: str, body: dict):
        return self.request("search", "/search/poe2/" + urllib.parse.quote(league, safe=""), body)

    def fetch(self, ids: list[str], query_id: str):
        if not 1 <= len(ids) <= 10:
            raise ValueError("Fetch takes one to ten trade listing IDs")
        joined = ",".join(urllib.parse.quote(key, safe="") for key in ids)
        return self.request("fetch", f"/fetch/{joined}?" + urllib.parse.urlencode({"query": query_id}))
