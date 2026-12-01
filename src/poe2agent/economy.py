"""Currency and other stackable item prices from poe.ninja's PoE2 economy pages.

poe.ninja publishes exchange prices per league and category (Currency, Fragments, Runes,
Essences, Ritual omens, Soul Cores, and so on). Values are given in Divine Orbs together with the
current Divine Orb rate in Exalted and Chaos Orbs, so any price can be expressed in any of the
three. Responses are cached under the poe2-agent home for an hour so repeated compiles do not hit
the site; prices in a compiled filter are a snapshot and change only when it is compiled again.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import paths

BASE_URL = "https://poe.ninja/poe2/api"
USER_AGENT = "poe2-agent (personal theorycrafting tool)"
CACHE_SECONDS = 3600
UNITS = ("exalted", "divine", "chaos")
# Categories whose names are item base types, so they can go straight into a filter's BaseType.
FILTER_TYPES = ("Currency", "Fragments", "Runes", "Essences", "Ritual", "SoulCores", "Idols", "Abyss", "Delirium", "Breach", "Expedition")
# Every exchange category the price archive (economy_history.py) keeps.
ARCHIVE_TYPES = FILTER_TYPES + ("UncutGems", "LineageSupportGems")


class FetchError(RuntimeError):
    """poe.ninja could not be reached or refused a request.

    status is the HTTP status code when there was one (429 means the site asks us to slow down) and
    retry_after the number of seconds its Retry-After header asked for, if it sent one.
    """

    def __init__(self, message: str, status: int | None = None, retry_after: float | None = None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


def _retry_after(headers: Any) -> float | None:
    value = headers.get("Retry-After") if headers is not None else None
    try:
        return max(0.0, float(value)) if value is not None else None
    except (TypeError, ValueError):
        return None  # an HTTP date; the caller falls back to its own backoff


def _cache_dir() -> Path:
    return paths.home() / "prices"


def fetched_at(cache_name: str) -> float | None:
    """When the cached response was fetched from poe.ninja (its file time), or None if it is not cached."""
    try:
        return (_cache_dir() / cache_name).stat().st_mtime
    except FileNotFoundError:
        return None


def utc_stamp(seconds: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def is_fresh(cache_name: str, max_age: int) -> bool:
    """Whether a cached response is young enough to be used without asking poe.ninja."""
    cache = _cache_dir() / cache_name
    return cache.exists() and time.time() - cache.stat().st_mtime < max_age


def _headers(headers: Any) -> dict[str, str]:
    """Response headers as a dict with lower-case names (empty when there are none)."""
    try:
        return {str(name).lower(): str(value) for name, value in headers.items()} if headers is not None else {}
    except AttributeError:
        return {}


def _request(url: str, headers: dict[str, str] | None = None) -> tuple[Any, dict[str, str]]:
    """One GET to poe.ninja: the parsed JSON body and the response headers (lower-case names).

    Network and parse errors are raised as they are (OSError, urllib.error.HTTPError, ValueError);
    callers decide whether to fall back to a cached copy.
    """
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read()), _headers(getattr(response, "headers", None))


def _get(url: str, cache_name: str, max_age: int, stale_ok: bool = True) -> Any:
    """JSON from poe.ninja through the cache. On a failed request, stale_ok returns an expired
    cached copy (price lookups prefer old prices to none); without it the failure is raised, so
    a history refresh sees every failure and can back off."""
    cache = _cache_dir() / cache_name
    if is_fresh(cache_name, max_age):
        return json.loads(cache.read_text(encoding="utf-8"))
    try:
        data, _ = _request(url)
    except (OSError, ValueError) as exc:
        if stale_ok and cache.exists():
            return json.loads(cache.read_text(encoding="utf-8"))  # stale beats nothing
        raise FetchError(f"Could not fetch prices from poe.ninja: {exc}", getattr(exc, "code", None), _retry_after(getattr(exc, "headers", None))) from exc
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(data), encoding="utf-8")
    return data


def leagues(max_age: int = CACHE_SECONDS, *, cache_only: bool = False) -> list[dict[str, Any]]:
    if cache_only:
        if not is_fresh("index-state.json", max_age):
            return []
        data = json.loads((_cache_dir() / "index-state.json").read_text(encoding="utf-8"))
    else:
        data = _get(f"{BASE_URL}/data/index-state", "index-state.json", max_age)
    return [
        {"name": league["name"], "hardcore": league.get("hardcore", False), "indexed": league.get("indexed", False)}
        for league in data.get("economyLeagues", [])
    ]


def default_league(max_age: int = CACHE_SECONDS, *, cache_only: bool = False) -> str:
    """game.league from the settings when it names one; otherwise the official softcore challenge
    league, even before poe.ninja indexes it."""
    from . import settings
    from .trade_client import TradeClient, TradeError

    configured = settings.get("game.league")
    if configured != settings.AUTO:
        return configured

    try:
        # Without network access, an official list of any age beats poe.ninja's index, which can
        # still name the previous league as the newest one with prices.
        official = TradeClient().leagues(ttl=float("inf") if cache_only else max_age, cache_only=cache_only)
        for league in official["result"]:
            name = league["id"]
            normalized = name.casefold()
            if (league.get("realm", "poe2") == "poe2" and normalized != "standard"
                    and not normalized.startswith(("hc ", "hardcore", "ssf ", "ruthless"))):
                return name
    except (TradeError, KeyError, OSError, TypeError, ValueError):
        pass
    for league in leagues(max_age, cache_only=cache_only):
        if league["indexed"] and not league["hardcore"]:
            return league["name"]
    raise RuntimeError("poe.ninja lists no league with prices.")


def overview_cache_name(league: str, kind: str) -> str:
    safe = "".join(char if char.isalnum() else "_" for char in f"{league}-{kind}")
    return f"{safe}.json"


def overview(league: str, kind: str, max_age: int = CACHE_SECONDS, stale_ok: bool = True) -> dict[str, Any]:
    query = urllib.parse.urlencode({"league": league, "type": kind})
    return _get(f"{BASE_URL}/economy/exchange/current/overview?{query}", overview_cache_name(league, kind), max_age, stale_ok)


def overview_fresh(league: str, kind: str, etag: str | None = None) -> tuple[dict[str, Any] | None, dict[str, str]]:
    """An exchange overview straight from poe.ninja, ignoring the hour-long file cache.

    With etag (from an earlier response's ETag header) the request is conditional: when poe.ninja
    answers 304 Not Modified the result is (None, headers). New data is also written to the file
    cache, so other price lookups get it without asking again. Failures raise FetchError and never
    fall back to a cached copy, so a caller that paces itself sees every failure.
    """
    query = urllib.parse.urlencode({"league": league, "type": kind})
    url = f"{BASE_URL}/economy/exchange/current/overview?{query}"
    try:
        data, headers = _request(url, {"If-None-Match": etag} if etag else None)
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return None, _headers(exc.headers)
        raise FetchError(f"Could not fetch prices from poe.ninja: {exc}", exc.code, _retry_after(exc.headers)) from exc
    except (OSError, ValueError) as exc:
        raise FetchError(f"Could not fetch prices from poe.ninja: {exc}", getattr(exc, "code", None), _retry_after(getattr(exc, "headers", None))) from exc
    cache = _cache_dir() / overview_cache_name(league, kind)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(data), encoding="utf-8")
    return data, headers


def details_cache_name(league: str, kind: str, details_id: str) -> str:
    safe = "".join(char if char.isalnum() else "_" for char in f"{league}-{kind}-{details_id}")
    return f"details/{safe}.json"


def details(league: str, kind: str, details_id: str, max_age: int = CACHE_SECONDS, stale_ok: bool = True) -> dict[str, Any]:
    """One item's exchange details, including its daily price history for the current league.

    The pair with id "divine" has history: [{timestamp, rate (value in Divine Orbs), volumePrimaryValue}].
    """
    query = urllib.parse.urlencode({"league": league, "type": kind, "id": details_id})
    return _get(f"{BASE_URL}/economy/exchange/current/details?{query}", details_cache_name(league, kind, details_id), max_age, stale_ok)


def traded_count(item: dict) -> float:
    """Estimate traded items from primary-currency turnover and price in the same unit."""
    price, volume = item.get("divine"), item.get("volume")
    return volume / price if price and price > 0 and volume is not None and volume >= 0 else 0


def prices(league: str | None = None, types: list[str] | None = None, max_age: int = CACHE_SECONDS,
           stale_ok: bool = True, *, cache_only: bool = False) -> dict[str, Any]:
    """Prices of every item in the given categories, in Divine, Exalted and Chaos Orbs.

    "observed" gives, per category, when the response its prices came from was fetched from
    poe.ninja (it may come from the cache), and "ratesObserved" the same for the Divine Orb rates;
    "fetched" is the oldest of those.
    """
    if not league:
        try:
            league = default_league(max_age, cache_only=True) if cache_only else default_league(max_age)
        except RuntimeError:
            if not cache_only:
                raise
            league = ""
    rates: dict[str, float] = {}
    rates_observed: str | None = None
    observed: dict[str, str] = {}
    cache_status: dict[str, str] = {}
    items: dict[str, dict[str, Any]] = {}
    for kind in types or list(FILTER_TYPES):
        if cache_only:
            data = _cached_price_data(overview_cache_name(league, kind), kind, max_age, cache_status)
            if not data:
                continue
        else:
            data = overview(league, kind, max_age, stale_ok)
            # A failed request falls back to an expired cached copy; mark it so it never counts as live.
            if not is_fresh(overview_cache_name(league, kind), max_age):
                cache_status[kind] = "stale"
        observed[kind] = utc_stamp(fetched_at(overview_cache_name(league, kind)) or time.time())
        core = data.get("core", {})
        if not rates and core.get("rates"):
            rates = {"divine": 1.0, **{key: float(value) for key, value in core["rates"].items()}}
            rates_observed = observed[kind]
        names = {item["id"]: item["name"] for item in data.get("items", [])}
        detail_ids = {item["id"]: item.get("detailsId") for item in data.get("items", [])}
        for line in data.get("lines", []):
            name = names.get(line.get("id"))
            value = line.get("primaryValue")
            if not name or value is None:
                continue
            items[name] = {
                "name": name,
                "category": kind,
                "divine": float(value),
                "volume": line.get("volumePrimaryValue"),
            }
            if detail_ids.get(line.get("id")):
                items[name]["detailsId"] = detail_ids[line["id"]]
    items.setdefault("Divine Orb", {"name": "Divine Orb", "category": "Currency", "divine": 1.0, "volume": None})
    for item in items.values():
        for unit in ("exalted", "chaos"):
            if unit in rates:
                item[unit] = round(item["divine"] * rates[unit], 3)
    snapshot = {
        "league": league,
        "source": "poe.ninja",
        "rates": {"exalted per divine": rates.get("exalted"), "chaos per divine": rates.get("chaos")},
        "fetched": min(observed.values(), default=utc_stamp(time.time())),
        "observed": observed,
        "ratesObserved": rates_observed,
        "items": items,
    }
    if cache_only or cache_status:
        snapshot["cacheStatus"] = cache_status
    if not cache_only:
        try:  # keep a daily point in the league archive; never let that break a price lookup
            from . import economy_history

            economy_history.record_prices(snapshot)
        except Exception:  # noqa: BLE001 - the archive is a side effect
            pass
    return snapshot


UNIQUE_TYPES = (
    "UniqueWeapons", "UniqueArmours", "UniqueAccessories", "UniqueFlasks", "UniqueCharms",
    "UniqueJewels", "UniqueSanctumRelics", "UniqueTablets",
)


def _cached_json(name: str) -> dict:
    try:
        return json.loads((_cache_dir() / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _cached_price_data(name: str, category: str, max_age: int, status: dict[str, str] | None) -> dict:
    data = _cached_json(name)
    if status is not None:
        status[category] = "missing" if not data else "fresh" if is_fresh(name, max_age) else "stale"
    return data


def stash_unique_prices(league: str, rates: dict, *, cache_only: bool = False,
                        cache_status: dict[str, str] | None = None) -> dict[str, dict]:
    """Unique values grouped later by BaseType, which is all the ground filter can see."""
    items = {}
    divine_rate = rates.get("exalted per divine")
    chaos_rate = rates.get("chaos per divine")
    for category in UNIQUE_TYPES:
        query = urllib.parse.urlencode({"league": league, "type": category})
        cache_name = overview_cache_name(league, f"stash-{category}")
        try:
            if cache_only:
                data = _cached_price_data(cache_name, category, CACHE_SECONDS, cache_status)
            else:
                data = _get(f"{BASE_URL}/economy/stash/current/item/overview?{query}", cache_name, CACHE_SECONDS)
        except (OSError, ValueError, FetchError):
            continue
        for row in data.get("lines", []):
            name, base, value = row.get("name"), row.get("baseType"), row.get("primaryValue")
            if not name or not base or value is None:
                continue
            item = {"name": name, "base": base, "divine": value, "category": category,
                    "listingCount": row.get("listingCount"), "fetched_at": fetched_at(cache_name)}
            if divine_rate is not None:
                item["exalted"] = value * divine_rate
            if chaos_rate is not None:
                item["chaos"] = value * chaos_rate
            # Variants share the same name and ground-filter condition. A cheap
            # variant must not hide the more valuable one.
            prior = items.get(name)
            if prior is None or item["divine"] > prior["divine"]:
                items[name] = item
    return items


def select(snapshot: dict[str, Any], minimum: float | None = None, maximum: float | None = None, unit: str = "exalted", categories: list[str] | None = None) -> list[dict[str, Any]]:
    """Items whose price is at least minimum and below maximum (in unit), most valuable first."""
    if unit not in UNITS:
        raise ValueError(f"Price unit must be one of {', '.join(UNITS)}.")
    chosen = []
    for item in snapshot["items"].values():
        value = item.get(unit)
        if value is None or (categories and item["category"] not in categories):
            continue
        if minimum is not None and value < minimum:
            continue
        if maximum is not None and value >= maximum:
            continue
        chosen.append(item)
    return sorted(chosen, key=lambda item: -item["divine"])
