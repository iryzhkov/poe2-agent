"""Bounded and resumable bulk price studies for the official PoE2 market."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from pathlib import Path
from statistics import median
from uuid import uuid4

from . import bulk_items as items, economy, paths, search_goals, settings, vendor
from .gamedata import clean_text
from .trade_client import TTL, TradeClient, TradeError, file_lock, read_json, write_json

BUDGET = 400
CHEAPEST = 5
FETCH_SAMPLE = 10
MIN_SAMPLE = 3
MIN_DEPTH = 20
BULK_CEILING_DIVINE = 10.0
INDEXED_OPTION = "3days"
DAY_SECONDS = 86400
MAX_LISTED_SECONDS = 3 * DAY_SECONDS
MIN_LISTED_SECONDS = 300
PRICE_BAND_MULTIPLIERS = (1.0, 1.25, 1.5)
THIN_DEPTH_SHARE = 0.10
CURRENCIES = {
    "chaos": "Chaos Orb", "alch": "Orb of Alchemy", "exalted": "Exalted Orb",
    "regal": "Regal Orb", "vaal": "Vaal Orb", "annul": "Orb of Annulment",
    "aug": "Orb of Augmentation", "transmute": "Orb of Transmutation",
    "mirror": "Mirror of Kalandra",
}
BANDS = ("under-1-chaos", "around-5-alchemy", "around-1-divine", "5-plus-divine")
# Fixed listing steps, highest first. Every priced predicate lands in one step,
# and each step becomes as few stash searches as the search language allows.
PRICE_STEPS_DIVINE = (("5 div", 5.0), ("2 div", 2.0), ("1 div", 1.0))
PRICE_STEPS_ALCH = (10, 5, 1)
MOD_FIELDS = ("explicitMods", "implicitMods", "fracturedMods", "desecratedMods",
              "enchantMods", "craftedMods", "runeMods", "mutatedMods")


def directory():
    return paths.home() / "trade"


def require_enabled():
    """Refuse to start a study unless trade.studies is on (see settings.trade_studies). Studies send
    many requests to the official trade site, so a new install has to opt in."""
    enabled, _why = settings.trade_studies()
    if not enabled:
        raise TradeError(
            "Bulk trade studies are off. They send many requests to the official trade site; to opt in, "
            f"set studies = true and contact = \"<your email or URL>\" under [trade] in {settings.config_path()}."
        )


def _ids(values: list[str]) -> set[str]:
    aliases = {}
    for scope in items.scopes():
        aliases[scope.id] = scope.id
        if scope.tier:
            aliases[f"t{scope.tier}"] = scope.id
        elif scope.kind in ("tablets", "jewels"):
            aliases[scope.variant] = scope.id
        elif scope.variant == "all":
            aliases[scope.kind] = scope.id
        else:
            aliases[scope.variant] = scope.id
    try:
        return {aliases[value.lower()] for value in values}
    except KeyError as exc:
        raise ValueError(f"Unknown study target: {exc.args[0]}") from None


def targets(enable: list[str] | None = None, disable: list[str] | None = None) -> list[dict]:
    enabled, disabled = _ids(enable or []), _ids(disable or [])
    if enabled & disabled:
        raise ValueError("Enable or disable each target once")
    config = directory() / "targets.json"
    if enabled or disabled:
        with file_lock(directory() / "targets.lock"):
            state = read_json(config, {})
            state.update({key: True for key in enabled})
            state.update({key: False for key in disabled})
            write_json(config, state)
    state = read_json(config, {})
    return [{"id": s.id, "kind": s.kind, "variant": s.variant, "name": s.label,
             "enabled": state.get(s.id, True)} for s in items.scopes()]


@dataclass(frozen=True)
class Probe:
    name: str
    group: str
    terms: tuple[tuple[items.Feature, int], ...] = ()
    minimum_count: int = 0
    band: str | None = None

    def json(self) -> dict:
        return {
            "name": self.name, "group": self.group, "minCount": self.minimum_count,
            "terms": [{"label": feature.label, "floor": floor} for feature, floor in self.terms],
        }


def _probes(scope, features) -> list[Probe]:
    result = [Probe("market floor", "floor")]
    if scope.tier:
        selected = features
        pairs = ((0, 1), (0, 2), (2, 3))
    elif scope.kind == "tablets":
        selected = features[:3]
        pairs = ((0, 1),) if scope.variant == "irradiated" else ()
        if scope.variant != "irradiated" and len(features) > 3:
            # Pair the leading mechanic with a shared effectiveness roll.
            shared = next((i for i, f in enumerate(features)
                           if f.template == "Monsters have #% increased Effectiveness"), 2)
            pairs = ((0, shared),)
    elif scope.kind == "jewels":
        selected = features[:3]
        pairs = ()
    else:
        # One representative per resistance/attribute subtype after keeping
        # the total, life, ES, caster, mana and rarity candidates in the run.
        selected = features[:11]
        pairs = ((0, 1), (0, 2), (1, 3))
    for feature in selected:
        for floor in feature.floors[-2:]:
            result.append(Probe(f"{feature.label} ≥ {floor}" if floor else feature.label,
                                "single", ((feature, floor),)))
    for first, second in pairs:
        if first != second and second < len(features):
            terms = tuple((features[i], features[i].floors[max(0, len(features[i].floors) - 2)])
                          for i in (first, second))
            result.append(Probe(" + ".join(f.label for f, _ in terms), "pair", terms))
    if scope.kind in ("jewels", "rings", "amulets"):
        terms = tuple((feature, feature.floors[max(0, len(feature.floors) - 2)]) for feature in features)
        if len(terms) >= 2:
            result.append(Probe("2+ strong rolls", "count", terms, 2))
        if scope.kind != "jewels" and len(terms) >= 3:
            result.append(Probe("3+ strong rolls", "count", terms, 3))
    result.extend(Probe(band, "band", band=band) for band in BANDS)
    return result


def plan(kind: str, variant: str | None = None, budget: int = BUDGET, data=None, *, explicit=False):
    if type(budget) is not int or not 1 <= budget <= BUDGET:
        raise ValueError(f"Study budget must be between 1 and {BUDGET}")
    selected = items.select_scopes(kind, variant)
    active = {row["id"] for row in targets() if row["enabled"]} if not explicit else set()
    data = data or search_goals.game_data()
    plans = {}
    for scope in selected:
        if explicit or scope.id in active:
            features = items.features(scope, data)
            plans[scope] = (features, _probes(scope, features))
    total = describe(plans)["planned"]
    if total > budget:
        raise ValueError(f"Study plans {total} searches, above the {budget}-search budget")
    return plans


def describe(plans) -> dict:
    first_pass = sum(len(probes) for _, probes in plans.values())
    counts = {
        scope.id: len(probes) + len(PRICE_BAND_MULTIPLIERS) * sum(
            probe.group in ("floor", "single", "pair") for probe in probes
        )
        for scope, (_, probes) in plans.items()
    }
    searches = sum(counts.values())
    return {"planned": searches, "plannedFirstPass": first_pass,
            "plannedBandSearches": searches - first_pass, "plannedHttpCalls": searches + first_pass,
            "targets": counts, "budgetLimit": BUDGET}


def _stat_text(text: str) -> str:
    # The trade catalog omits display plus signs from many explicit stats.
    return clean_text(text).strip().removeprefix("+").casefold()


def stat_ids(catalog: dict) -> dict[str, str]:
    ids = {}
    number_variants = {
        "map has # additional random modifier": "Map has # additional random Modifiers",
        "ritual altars in map allow rerolling favours an additional time":
            "Ritual Altars in Map allow rerolling Favours # additional times",
        "unstable breaches in map spawn an additional rare monster when stabilised":
            "Unstable Breaches in Map spawn # additional Rare Monsters when Stabilised",
    }
    for group in catalog["result"]:
        if group["id"] == "explicit":
            for row in group["entries"]:
                text = _stat_text(row["text"])
                ids.setdefault(text, row["id"])
                if variant := number_variants.get(text):
                    ids.setdefault(_stat_text(variant), row["id"])
    return ids


def _band_filter(band: str, rates: dict[str, float]) -> dict:
    currency, low, high = {
        "under-1-chaos": ("chaos", 0, 1),
        "around-5-alchemy": ("alch", 4, 6),
        "around-1-divine": ("divine", 1, 1),
        "5-plus-divine": ("divine", 5, None),
    }[band]
    if not rates.get(currency):
        return {}
    return {"option": currency, "min": low, **({"max": high} if high is not None else {})}


def query_for(scope, probe: Probe, ids: dict, rates: dict) -> dict | None:
    filters = {
        "type_filters": {"filters": {"category": {"option": scope.category},
                                     "rarity": {"option": "rare" if scope.kind in ("rings", "amulets") else "nonunique"}}},
        "trade_filters": {"filters": {"indexed": {"option": INDEXED_OPTION}}},
        "misc_filters": {"filters": {"identified": {"option": "true"}}},
    }
    stats = []
    group = []
    if scope.tier:
        filters["map_filters"] = {"filters": {"map_tier": {"min": scope.tier, "max": scope.tier}}}
        if scope.tier == 15:
            filters["misc_filters"]["filters"]["corrupted"] = {"option": "true"}
    for feature, floor in probe.terms:
        if feature.map_filter:
            filters["map_filters"]["filters"][feature.map_filter] = {"min": floor}
            continue
        stat_id = ids.get(_stat_text(feature.template))
        if not stat_id:
            if probe.minimum_count:
                continue
            return None
        group.append({"id": stat_id, **({"value": {"min": floor}} if floor else {})})
    if probe.minimum_count:
        if len(group) < probe.minimum_count:
            return None
        stats.append({"type": "count", "value": {"min": probe.minimum_count}, "filters": group})
    else:
        stats.append({"type": "and", "filters": group})
    if probe.band:
        if not (price_filter := _band_filter(probe.band, rates)):
            return None
        filters["trade_filters"]["filters"]["price"] = price_filter
    # Bulk items sell through merchant tabs (instant buyout): "securable" lists those whatever the
    # seller's online state. "online" leaves them out and finds almost nothing.
    query = {"status": {"option": "securable"}, "stats": stats, "filters": filters}
    if scope.base:
        query["type"] = scope.base
    return {"query": query, "sort": {"price": "asc"}}


def exchange_rates(league: str) -> dict[str, float]:
    snapshot = economy.prices(league, ["Currency"])
    return {"divine": 1.0, **{key: item["divine"] for key, name in CURRENCIES.items()
                             if (item := snapshot["items"].get(name)) and item["divine"] > 0}}


def _description(mod) -> str:
    return clean_text(mod if isinstance(mod, str) else mod["description"])


def _listing_age(listing: dict, now: float) -> float:
    try:
        return now - datetime.fromisoformat(listing["indexed"]).timestamp()
    except (KeyError, TypeError, ValueError):
        return float("inf")


def sample_row(row: dict, rates: dict, now: float) -> dict | None:
    listing, item = row["listing"], row["item"]
    age = _listing_age(listing, now)
    if not -5 <= age <= MAX_LISTED_SECONDS:
        return None
    try:
        price = listing["price"]
        value = float(price["amount"]) * rates[price["currency"]]
    except (KeyError, TypeError, ValueError):
        return None
    if not isfinite(value) or value <= 0:
        return None
    # Keep mod text intact, without stash coordinates, handles or whispers.
    props = {}
    for field in item.get("properties", []):
        if field.get("name") and field.get("values"):
            props[clean_text(field["name"])] = clean_text(field["values"][0][0])
    mods = {field: [_description(mod) for mod in item.get(field, [])] for field in MOD_FIELDS}
    return {"id": row["id"], "divine": value, "indexed": listing["indexed"], "fresh": age < MIN_LISTED_SECONDS,
            "properties": props, "mods": mods}


def agreed_price(rows):
    """The lowest price that several sellers ask, or None."""
    asks = sorted(row["divine"] for row in rows)
    return next((low for low, high in zip(asks, asks[MIN_SAMPLE - 1:]) if high <= low * 1.1), None)


def quick_sale_price(rows):
    agreed = agreed_price(rows)
    return median(sorted(row["divine"] for row in rows)[:CHEAPEST]) if agreed is None else agreed


def take_sample(client, league, query, rates, scope):
    result = client.search(league, query)
    search_ids = result.get("result", [])
    observed_at = result.get("searchedAt")
    if observed_at is None:
        observed_at = client.clock()
    rows = {}
    fetched_count = 0
    fresh_count = 0
    if search_ids:
        found = client.fetch(search_ids[:FETCH_SAMPLE], result["id"])
        fetched_at = found.get("fetchedAt")
        if fetched_at is None:
            fetched_at = client.clock()
        for row in found.get("result", []):
            if row is None:
                continue
            fetched_count += 1
            fresh_count += -5 <= _listing_age(row["listing"], fetched_at) < MIN_LISTED_SECONDS
            item = row["item"]
            if scope.base and item.get("baseType") != scope.base:
                continue
            if scope.tier == 15 and not item.get("corrupted"):
                continue
            if sample := sample_row(row, rates, fetched_at):
                rows[sample["id"]] = sample
    older = [row for row in rows.values() if not row["fresh"]]
    reference = quick_sale_price(older) if len(older) >= MIN_SAMPLE else None
    kept = [row for row in rows.values()
            if reference is None or not row["fresh"] or row["divine"] >= reference]
    return {
        "rows": kept, "listings": {key: row["divine"] for key, row in rows.items()},
        "searchIds": search_ids, "observedAt": observed_at, "depth": result.get("total"),
        "fetchedCount": fetched_count, "freshCount": fresh_count, "freshDropped": len(rows) - len(kept),
    }


def turnover(previous, current):
    if not previous or not previous.get("listings"):
        return None
    elapsed = current["observedAt"] - previous["observedAt"]
    if elapsed <= 0:
        return None
    gone = previous["listings"].keys() - set(current["searchIds"])
    return len(gone) / len(previous["listings"]) * DAY_SECONDS / elapsed


def _lines(row: dict, all_mods: bool = False) -> list[str]:
    fields = MOD_FIELDS if all_mods else ("explicitMods", "fracturedMods", "desecratedMods")
    return [f"{key}: {value}" for key, value in row["properties"].items()] + [
        line for key in fields for mod in row["mods"].get(key, []) for line in mod.splitlines()
    ]


def _matches(term, lines) -> bool:
    feature, floor = term
    pattern = re.compile(feature.pattern(floor), re.I)
    return any(pattern.search(line) for line in lines)


def _matching_rows(probe, rows):
    return [row for row in rows if all(_matches(term, _lines(row)) for term in probe.terms)]


def _jackpot_hints(scope, observations):
    rows = {row["id"]: row for _, entry in observations for row in entry["rows"]}
    hints = {}
    for jackpot in items.jackpots(scope):
        patterns = [re.compile(pattern, re.I) for pattern in jackpot.patterns]
        matching = []
        for row in rows.values():
            lines = _lines(row, all_mods=True)
            if all(any(pattern.search(line) for line in lines) for pattern in patterns):
                matching.append(row)
        if matching:
            hints[jackpot.id] = quick_sale_price(matching)
    return hints


def _band_summary(probe, rows, features):
    floors = [(feature, floor) for feature in features for floor in feature.floors]
    return {"band": probe.band, "samples": len(rows),
            "features": [{"label": f.label, "floor": floor,
                          "samples": sum(_matches((f, floor), _lines(row, all_mods=True)) for row in rows)}
                         for f, floor in floors]}


def _band_comparison(bands):
    cheap = [band for band in bands if band["band"] in BANDS[:2] and band["samples"]]
    costly = [band for band in bands if band["band"] in BANDS[2:] and band["samples"]]
    if not cheap or not costly:
        return []
    comparisons = []
    for i, feature in enumerate(bands[0]["features"]):
        low = sum(band["features"][i]["samples"] for band in cheap)
        high = sum(band["features"][i]["samples"] for band in costly)
        low_total = sum(band["samples"] for band in cheap)
        high_total = sum(band["samples"] for band in costly)
        gap = high / high_total - low / low_total
        if gap > 0:
            comparisons.append({"label": feature["label"], "floor": feature["floor"],
                                "cheap": [low, low_total], "costly": [high, high_total],
                                "prevalenceGap": round(gap, 3)})
    return sorted(comparisons, key=lambda row: -row["prevalenceGap"])


def _stash(scope, probe, compact=True):
    from .search_shortener import Shortener, for_bulk
    shortener = for_bulk(scope) if compact else Shortener(())
    return search_goals._quote([*scope.blocks(), *(shortener.shorten(f.pattern(floor)) for f, floor in probe.terms)],
                               scope.exclusions())


def _merged(scope, probes, compact=True):
    """Factor common terms and combine alternatives that need one stash block."""
    term_sets = [set(probe.terms) for probe in probes]
    # OR drops any narrower branch already covered by another branch.
    def implies(narrow, broad):
        floors = dict(narrow)
        return all(feature in floors and floors[feature] >= floor for feature, floor in broad)
    unique = list(dict.fromkeys(frozenset(terms) for terms in term_sets))
    term_sets = [set(terms) for terms in unique
                 if not any(terms != other and implies(terms, other) for other in unique)]
    common = set.intersection(*term_sets)
    extra = [terms - common for terms in term_sets]
    # A weaker predicate already contains the other alternatives.
    if any(not terms for terms in extra):
        extra = []
    if any(len(terms) != 1 for terms in extra):
        return None
    from .search_shortener import Shortener, for_bulk
    shortener = for_bulk(scope) if compact else Shortener(())
    blocks = [shortener.shorten(f.pattern(floor)) for f, floor in sorted(common, key=lambda term: term[0].label)]
    if extra:
        alternatives = sorted(shortener.shorten(f.pattern(floor)) for terms in extra for f, floor in terms)
        blocks.append("|".join(alternatives))
    candidate = search_goals._quote([*scope.blocks(), *blocks], scope.exclusions())
    return candidate if not compact or len(candidate) <= vendor.SEARCH_LIMIT else None


def price_steps(rates=None) -> list[tuple[str, float]]:
    """Return the fixed listing steps in divine orbs, highest first."""
    steps = list(PRICE_STEPS_DIVINE)
    alch = (rates or {}).get("alch")
    if alch:
        steps.extend((f"{count} alch", count * alch) for count in PRICE_STEPS_ALCH
                     if count * alch < steps[-1][1])
    return steps


def price_step(price, steps) -> tuple[int, str]:
    """Return the highest step whose floor is met or missed by at most 10%."""
    for index, (name, floor) in enumerate(steps):
        if price >= floor * 0.9:
            return index, name
    return len(steps), f"Under {steps[-1][0]}"


def _with_steps(tiers, rates):
    """Label tiers saved before listing steps existed."""
    steps = price_steps(rates)
    labelled = []
    for tier in tiers:
        price = tier.get("clusterPriceDivine", tier.get("priceDivine"))
        if "step" not in tier and price is not None:
            tier = {**tier, "step": price_step(price, steps)[1]}
        labelled.append(tier)
    return labelled


def sell_ladder(scope, observations, date, bulk_ceiling=BULK_CEILING_DIVINE, price_bands=None, rates=None):
    """Price probed predicates and merge each listing step into one stash search where it fits."""
    priced = []
    manual = []
    for probe, observation in observations:
        if observation["skipped"] or probe.band:
            continue
        if probe.group == "floor":
            if scope.kind not in ("waystones", "tablets"):
                continue
            probe = Probe("Market floor", "floor")
        elif probe.group not in ("single", "pair"):
            manual.append(probe.name)
            continue
        rows = _matching_rows(probe, observation["rows"])
        regex = _stash(scope, probe)
        depth = observation["depth"]
        if (depth is None or depth < MIN_DEPTH or len(rows) < MIN_SAMPLE
                or len(regex) > vendor.SEARCH_LIMIT):
            manual.append(probe.name)
            continue
        price = quick_sale_price(rows)
        if price > bulk_ceiling:
            manual.append(probe.name)
            continue
        priced.append((price, regex, probe, rows, observation))

    steps = price_steps(rates)
    baseline_price = next((price for price, _, probe, *_ in priced if probe.group == "floor"), None)
    # The market-floor search already catches everything priced in its step or below.
    floor_step = price_step(baseline_price, steps)[0] if baseline_price is not None else None
    groups = []
    entered = set()
    for price, regex, probe, rows, observation in sorted(priced, key=lambda row: (-row[0], row[1])):
        if regex in entered:
            continue
        entered.add(regex)
        step = price_step(price, steps)
        if probe.terms and floor_step is not None and step[0] >= floor_step:
            continue
        asks = {row["id"]: row["divine"] for row in rows}
        for group in groups:
            if group["step"] != step or not probe.terms or any(not p.terms for p in group["probes"]):
                continue
            probes = [*group["probes"], probe]
            if combined := _merged(scope, probes):
                group.update(regex=combined, low=price, probes=probes, observation=observation)
                group["asks"].update(asks)
                break
        else:
            groups.append({"high": price, "low": price, "regex": regex, "probes": [probe],
                           "asks": asks, "observation": observation, "step": step})

    tiers = [{"name": "Price individually", "priceDivine": None, "samples": 0,
              "lossDivine": None, "date": date, "regex": None,
              "manualProbes": list(dict.fromkeys(manual))}]
    for group in sorted(groups, key=lambda entry: -entry["low"]):
        probes, asks = group["probes"], list(group["asks"].values())
        cluster_price, observation = group["low"], group["observation"]
        bands = price_bands(observation, cluster_price) if price_bands else []
        band = select_band(bands, observation["depth"], bulk_ceiling)
        price = band["priceDivine"] if band else cluster_price
        competition = band["depth"] if band else None
        daily = observation["turnoverPerDay"]
        estimate = competition / observation["depth"] / daily if competition is not None and daily else None
        labels = list(dict.fromkeys(f.label for p in probes for f, _ in p.terms
                                    if f.map_filter in ("map_packsize", "map_rare_monsters", "map_magic_monsters")))
        full = _merged(scope, probes, compact=False) if len(probes) > 1 else _stash(scope, probes[0], compact=False)
        saved = max(0, len(full or group["regex"]) - len(group["regex"]))
        tiers.append({"name": " / ".join(dict.fromkeys(probe.name for probe in probes)),
                      "length": len(group["regex"]), "savedCharacters": saved,
                      "notes": [f"Saved {saved} characters by shortening modifier predicates."],
                      "step": group["step"][1], "stepIndex": group["step"][0], "priceDivine": price, "samples": len(asks), "date": date, "regex": group["regex"],
                      "clusterPriceDivine": cluster_price, "priceBands": bands, "competitionDepth": competition,
                      "estimatedSellDays": estimate, "depth": observation["depth"], "turnoverPerDay": daily,
                      "freshCount": observation["freshCount"], "fetchedCount": observation["fetchedCount"],
                      "unverifiedCandidates": labels,
                      "lossDivine": round(sum(max(0, ask - price) for ask in asks) / len(asks), 4)})
    ordered = sorted(tiers[1:], key=lambda tier: (tier.pop("stepIndex"), -tier["priceDivine"]))
    return [tiers[0], *ordered]


def select_band(bands, depth, bulk_ceiling):
    available = [band for band in bands if band["priceDivine"] <= bulk_ceiling and band["depth"] is not None]
    thin = [band for band in available if band["depth"] <= depth * THIN_DEPTH_SHARE]
    if thin:
        return thin[-1]
    return bands[0] if bands and bands[0] in available else None


def count_price_bands(client, league, observation, price, exalted_rate, checkpoint):
    if not exalted_rate:
        return []
    query = observation["query"]
    counts = observation.setdefault("priceBands", {})
    bands = []
    for multiplier in PRICE_BAND_MULTIPLIERS:
        maximum = price * multiplier
        key = str(maximum)
        if key not in counts:
            filters = query["query"]["filters"]
            trade = filters["trade_filters"]["filters"]
            capped = {**filters, "trade_filters": {"filters": {
                **trade, "price": {"max": round(maximum / exalted_rate, 4)}
            }}}
            payload = {**query, "query": {**query["query"], "filters": capped}}
            counts[key] = client.search(league, payload).get("total")
            checkpoint()
        bands.append({"priceDivine": maximum, "depth": counts[key]})
    return bands


def _study_path(study_id):
    return directory() / "studies" / f"{study_id}.json"


def sell_tiers(kind: str | None = None, variant: str | None = None, *, league: str | None = None,
               history: bool = False) -> dict:
    selected = {s.id for s in items.select_scopes(kind, variant)} if kind else None
    # A resumed study keeps its original name, so the newest write decides
    # which study is current, not the name.
    studies = sorted((directory() / "studies").glob("*.json"),
                     key=lambda path: (path.stat().st_mtime, path.name), reverse=True)
    if league is None:
        try:
            league = economy.default_league(cache_only=True)
        except (OSError, RuntimeError, ValueError):
            pass  # Use the newest study with a known league.
    records = []
    latest = {}
    progress = None
    queued = read_json(directory() / "queued.json", None)
    queue_progress = None
    for path in studies:
        record = read_json(path, {})
        if league is None:
            league = record.get("league")
        if league is None or record.get("league") != league or (kind is not None and record.get("kind") != kind):
            continue
        if history:
            records.append(record)
        if progress is None:
            progress = {key: record[key] for key in ("id", "kind", "league", "status", "planned", "done", "error")}
            progress["queueId"] = record.get("queueId")
        if queued and queued.get("queueId") and record.get("queueId") == queued["queueId"] and queue_progress is None:
            queue_progress = {key: record[key] for key in ("id", "kind", "league", "status", "planned", "done", "error", "queueId")}
        if record.get("status") != "complete":
            continue
        for key, value in record["results"].items():
            if selected is None or key in selected:
                rates = record.get("rates", {})
                latest.setdefault(key, {**value, "league": record["league"], "date": record["finished"],
                                        "exaltedRate": rates.get("exalted"),
                                        "alchemyRate": rates.get("alch"),
                                        "tiers": _with_steps(value.get("tiers", []), rates),
                                        "priceSteps": [{"name": name, "priceDivine": floor}
                                                       for name, floor in price_steps(rates)]})
    if queued and queued.get("league") not in (None, league):
        queued = None
    if queued or progress and progress["status"] == "running":
        try:
            with file_lock(directory() / "study.lock", blocking=False):
                if progress and progress["status"] == "running":
                    progress.update(status="paused", error="Study interrupted. Run the same study to resume.")
        except BlockingIOError:
            if queued and (kind is None or queued["kind"] == kind):
                if queue_progress and queue_progress["status"] == "running":
                    progress = queue_progress
                elif (queued.get("queueId") or progress is None or progress["kind"] != queued["kind"]
                      or progress["id"] == queued.get("previous")):
                    progress = queued
    scopes = {scope.id: scope for scope in items.scopes()}
    results = []
    for row in targets():
        key = row["id"]
        if selected is not None and key not in selected:
            continue
        saved = latest.get(key)
        hints = saved.get("jackpotHints", {}) if saved else {}
        jackpots = [jackpot.json(scopes[key], hints) for jackpot in items.jackpots(scopes[key])]
        results.append({**row, "study": saved, "jackpots": jackpots})
    result = {"targets": results, "progress": progress, "league": league}
    if history:
        result["history"] = records
    return result


def validate_bulk_ceiling(value):
    if type(value) not in (int, float) or not isfinite(value) or value <= 0:
        raise ValueError("Bulk ceiling must be a positive finite number of divine orbs")


def study(kind, plans, *, league=None, ttl=TTL, client=None, announce=None,
          bulk_ceiling=BULK_CEILING_DIVINE) -> dict:
    validate_bulk_ceiling(bulk_ceiling)
    require_enabled()
    description = describe(plans)
    if announce:
        announce(description)
    if description["planned"] > BUDGET:
        raise ValueError(f"Study plans {description['planned']} searches, above the {BUDGET}-search budget")
    if not plans:
        return {"status": "complete", "done": 0, **description, "results": {}}
    try:
        with file_lock(directory() / "study.lock", blocking=False):
            return _run(kind, plans, description, league, client or TradeClient(ttl=ttl), bulk_ceiling)
    except BlockingIOError:
        raise TradeError("A bulk study is already running") from None


def start_background(kind, variant=None, *, league=None, budget=BUDGET, ttl_hours=24, plans=None,
                     bulk_ceiling=BULK_CEILING_DIVINE, queue_id=None, explicit=False):
    validate_bulk_ceiling(bulk_ceiling)
    require_enabled()
    explicit = explicit or queue_id is not None
    if plans is None:
        plans = plan(kind, variant, budget, explicit=explicit)
    counts = describe(plans)
    if not plans:
        return {**counts, "status": "complete", "done": 0}
    client = TradeClient(ttl=ttl_hours * 3600)
    queued = directory() / "queued.json"
    try:
        with file_lock(directory() / "study.lock", blocking=False) as lock:
            current = sell_tiers(kind, league=league)
            existing = current["progress"]
            pending = {**counts, "id": None, "kind": kind, "league": current["league"], "status": "queued", "done": 0,
                       "error": None, "previous": existing["id"] if existing else None, "queueId": queue_id}
            write_json(queued, pending)
            config = json.dumps({"kind": kind, "variant": variant, "league": league,
                                 "budget": budget, "ttl": client.ttl, "bulk_ceiling": bulk_ceiling,
                                 "queue_id": queue_id, "explicit": explicit})
            with (directory() / "background.log").open("a", encoding="utf-8") as output:
                process = _launch_worker(lock.fileno(), config, output)
            # Popen is retained until it can reap the isolated child.
            from threading import Thread

            Thread(target=process.wait, daemon=True).start()
            return pending
    except BlockingIOError:
        raise TradeError("A bulk study is already running") from None


def _launch_worker(descriptor: int, config: str, output):
    """Retry a rejected scope while the parent still owns the inherited study lock.

    Windows cannot pass the locked descriptor to a child (no pass_fds), so there the worker is a
    detached plain process that takes the study lock by its path; it waits for the parent to let
    go of it when the parent's start returns."""
    if os.name == "nt":  # pragma: no cover - exercised on the Windows CI runner
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        (directory() / "started").unlink(missing_ok=True)
        return subprocess.Popen(
            [sys.executable, "-m", "poe2agent.trade_study", "-1", config],
            stdin=subprocess.DEVNULL, stdout=output, stderr=output, creationflags=flags,
        )
    command = [sys.executable, "-m", "poe2agent.trade_study", str(descriptor), config]

    def launch(scope):
        return subprocess.Popen(
            [*scope, *command], stdin=subprocess.DEVNULL, stdout=output, stderr=output,
            start_new_session=True, pass_fds=(descriptor,),
        )

    started = directory() / "started"
    started.unlink(missing_ok=True)
    scope = _own_scope()
    if scope:
        try:
            process = launch(scope)
        except OSError:
            pass  # The scope launcher disappeared or could not execute.
        else:
            try:
                status = process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                return process
            # A worker marks entry before planning or network work. A quick
            # failure after entry must never be replayed as a rejected scope.
            if status == 0 or started.exists():
                return process
    return launch([])


def _own_scope() -> list[str]:
    """Run the worker in its own scope when a systemd user manager is available.

    Restarting a systemd service stops every process in its cgroup, which
    would end a study on each deploy. systemd-run --scope moves the worker
    into its own scope and then executes it, so the study lock it inherits
    stays open.
    """
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if not shutil.which("systemd-run") or not runtime or not (Path(runtime) / "bus").exists():
        return []
    return ["systemd-run", "--user", "--scope", "--quiet", "--collect",
            f"--unit=poe2-study-{uuid4().hex[:8]}"]


def _previous_samples(kind, league, scope, study_id):
    samples = {}
    for path in sorted((directory() / "studies").glob("*.json"), reverse=True):
        previous = read_json(path, {})
        if (previous.get("id") == study_id or previous.get("kind") != kind
                or previous.get("league") != league or previous.get("status") != "complete"):
            continue
        for entry in previous.get("observations", {}).get(scope.id, {}).values():
            if entry.get("query") is not None and "observedAt" in entry:
                samples.setdefault(json.dumps(entry["query"], sort_keys=True), entry)
    return samples


def _run(kind, plans, description, league, client, bulk_ceiling, queue_id=None):
    league = league or economy.default_league()
    signature = {scope.id: [probe.json() for probe in probes] for scope, (_, probes) in plans.items()}
    record = None
    for path in sorted((directory() / "studies").glob("*.json"), reverse=True):
        previous = read_json(path, {})
        if (previous.get("queueId") == queue_id and previous.get("kind") == kind
                and previous.get("signature") == signature
                and previous.get("indexedOption") == INDEXED_OPTION
                and previous.get("bulkCeilingDivine") == bulk_ceiling
                and "plannedBandSearches" in previous
                and previous.get("league") == league):
            if previous.get("status") in ("running", "paused"):
                record = previous
            break
    if record is None:
        study_id = time.strftime("%Y%m%dT%H%M%S", time.gmtime()) + "-" + uuid4().hex[:8]
        record = {"id": study_id, "kind": kind, "league": league, "signature": signature, **description,
                  "done": 0, "observations": {}, "results": {}, "finished": None, "queueId": queue_id}
    path = _study_path(record["id"])
    record.update(status="running", error=None, indexedOption=INDEXED_OPTION, bulkCeilingDivine=bulk_ceiling)
    write_json(path, record)
    try:
        needs_stats = any(not scope.tier for scope in plans)
        ids = stat_ids(client.stats()) if needs_stats else {}
        if "rates" not in record:
            record["rates"] = exchange_rates(league)
        rates = record["rates"]
        for scope, (features, probes) in plans.items():
            observations = record["observations"].setdefault(scope.id, {})
            previous = _previous_samples(kind, league, scope, record["id"])
            for i, probe in enumerate(probes):
                key = str(i)
                if key in observations:
                    continue
                query = query_for(scope, probe, ids, rates)
                entry = {"probe": probe.json(), "query": query, "rows": [], "skipped": query is None}
                if query is not None:
                    entry.update(take_sample(client, league, query, rates, scope))
                    entry["turnoverPerDay"] = turnover(previous.get(json.dumps(query, sort_keys=True)), entry)
                observations[key] = entry
                record["done"] += 1
                write_json(path, record)
        def checkpoint_band():
            record["done"] += 1
            write_json(path, record)

        def price_bands(entry, price):
            return count_price_bands(client, league, entry, price, rates.get("exalted"), checkpoint_band)

        stamp = economy.utc_stamp(time.time())
        for scope, (features, probes) in plans.items():
            observed = [(probe, record["observations"][scope.id][str(i)]) for i, probe in enumerate(probes)]
            bands = [_band_summary(probe, sorted(entry["rows"], key=lambda row: row["divine"])[:CHEAPEST], features)
                     for probe, entry in observed if probe.band]
            floor = next((entry for probe, entry in observed if probe.group == "floor" and entry["rows"]), None)
            floor_bands = price_bands(floor, quick_sale_price(floor["rows"])) if floor else []
            record["results"][scope.id] = {
                "tiers": sell_ladder(scope, observed, stamp, bulk_ceiling, price_bands, rates),
                "floorPriceBands": floor_bands,
                "jackpotHints": _jackpot_hints(scope, observed),
                "freshDropped": sum(entry.get("freshDropped", 0) for _, entry in observed),
                "bands": bands,
                "bandComparison": _band_comparison(bands),
                "skipped": sum(entry["skipped"] for entry in record["observations"][scope.id].values()),
            }
        record.update(status="complete", finished=stamp)
    except (OSError, ValueError, RuntimeError) as exc:
        record.update(status="paused", error=str(exc))
    write_json(path, record)
    return {key: value for key, value in record.items() if key not in ("observations", "signature", "rates")}


def _background_main(descriptor: int, configuration: dict) -> None:
    # A descriptor of -1 (Windows) means the lock was not inherited: take it by its path, waiting for
    # the parent that launched this worker to release it.
    held = file_lock(directory() / "study.lock") if descriptor < 0 else os.fdopen(descriptor, "a")
    with held:
        (directory() / "started").touch()
        try:
            kind = configuration["kind"]
            queue_id = configuration.get("queue_id")
            plans = plan(kind, configuration["variant"], configuration["budget"],
                         explicit=configuration.get("explicit", False))
            if plans:
                _run(kind, plans, describe(plans), configuration["league"],
                     TradeClient(ttl=configuration["ttl"]), configuration["bulk_ceiling"], queue_id)
        finally:
            (directory() / "queued.json").unlink(missing_ok=True)


if __name__ == "__main__":
    _background_main(int(sys.argv[1]), json.loads(sys.argv[2]))
