"""Refresh the generated price rules in existing policy filters."""

import hashlib
import json
import logging
import time
from collections import defaultdict
from contextlib import suppress
from threading import Lock

from .. import economy, economy_snapshots, loot_policy
from ..filter_store import PlanCompiler, _check_name
from ..filters import Filter, FilterError, write_check
from .filter_manager import FilterManager, _file_hash, _recover_files, _replace
from .logwatch import is_town
from .stage import stale_input
from .filter_preview import checked_output

logger = logging.getLogger(__name__)
RULE_PREFIX = "poe2-agent rule: "
PREVIEW_LIFETIME = 900
PROMPT_META_KEY = "price_reload_prompt"


class PreviewTokens:
    def __init__(self):
        self.lock = Lock()
        self.tokens = {}

    def hold(self, token, profile):
        with self.lock:
            self.tokens[token] = (profile.casefold() if profile is not None else None,
                                  time.monotonic() + PREVIEW_LIFETIME)

    def release(self, token):
        with self.lock:
            self.tokens.pop(token, None)

    def editing(self, profile):
        """Check for a shared or profile preview while holding the lock."""
        now = time.monotonic()
        self.tokens = {token: entry for token, entry in self.tokens.items() if entry[1] > now}
        return any(name is None or name == profile.casefold() for name, _ in self.tokens.values())


def state_path(plans, name):
    return plans.dir / ".price-refresh" / (_check_name(name) + ".json")


def read_state(plans, name):
    try:
        state = json.loads(state_path(plans, name).read_text(encoding="utf-8"))
        return state if isinstance(state, dict) else {}
    except (OSError, UnicodeError, ValueError):
        return {}


def write_state(plans, name, state):
    _replace(state_path(plans, name), json.dumps(state, ensure_ascii=False).encode())


def _name(block):
    if block.comment and block.comment.startswith(RULE_PREFIX):
        return block.comment.removeprefix(RULE_PREFIX)
    return None


def memberships(blocks, rules):
    """Last applied tier and match conditions for each priced rule's items."""
    groups = defaultdict(dict)
    for block in blocks:
        name = _name(block)
        if name not in rules or not (bases := block.get("BaseType")):
            continue
        level = block.get("ItemLevel")
        for item in bases.values:
            groups[name][item] = [rules[name].get("tier", "custom"), level.values if level else None]
    return dict(groups)


def _passes(value, boundary, previous, margin, *, minimum):
    if value is None:
        return False
    if minimum:
        if previous:
            return value >= boundary * (1 - margin)
        return value > boundary * (1 + margin)
    if previous:
        return value <= boundary * (1 + margin)
    return value < boundary * (1 - margin)


class Hysteresis:
    def __init__(self, previous, margin, snapshot=None):
        self.set_previous(previous)
        self.margin = margin
        self.snapshot = snapshot or {}
        self.details = {}
        self.chance_levels = {}

    def set_previous(self, previous):
        self.previous = previous
        self.previously_shown = {item for group in previous.values() for item, (tier, _) in group.items()
                                 if tier != "hidden"}

    def fresh(self, league, category, status):
        if status != "stale":
            return True
        return league == self.snapshot.get("league") and (
            category in self.snapshot.get("changed", ()) or category in self.snapshot.get("unchanged", ())
        )

    def __call__(self, rule, readings):
        name, worth = rule["name"], rule["price"]
        before = self.previous.get(name, {})
        candidates = []
        for item in sorted(set(readings) | before.keys()):
            reading = readings.get(item, {"name": item, "source": "missing"})
            seen = item in before
            if self.matches(rule, item, reading, seen):
                candidates.append(reading)
                unit = self.unit(worth)
                self.details[name, item] = {"price": reading.get(unit), "unit": unit, "source": reading.get("source")}
                if "chance" in worth and seen:
                    level = before[item][1]
                    if level:
                        self.chance_levels[item] = int(level[0])
            elif seen:
                unit = self.unit(worth)
                self.details[name, item] = {"price": reading.get(unit), "unit": unit, "source": reading.get("source")}
        return candidates

    @staticmethod
    def unit(worth):
        if worth.get("unique_tier") == "detour":
            return worth["floor"]["unit"]
        if "unique_tier" in worth or "chance" in worth:
            return "divine"
        return worth.get("unit", "exalted")

    def matches(self, rule, item, reading, previous):
        worth = rule["price"]
        source = reading.get("source")
        protected = worth.get("live_only") or rule["tier"] == "hidden"
        if source != "live":
            if protected:
                return False
            if previous:
                return True
        if "unique_tier" in worth:
            if worth["unique_tier"] == "top":
                return self.above(reading, "divine", 1, previous)
            top = rule["name"].split("unique-detour-", 1)[-1].rsplit("-", 1)[0]
            was_top = item in self.previous.get("policy-unique-top-" + top, {})
            floor = worth["floor"]
            return (not self.above(reading, "divine", 1, was_top)
                    and self.above(reading, floor["unit"], floor["value"], previous or was_top))
        if "fixed" in worth and item in self.previously_shown:
            return False
        if "chance" in worth or "fixed" in worth:
            return loot_policy.price_matches(worth, reading, item)
        value = reading.get(self.unit(worth))
        limits = {key: val for key, val in worth.items() if key not in {"min", "max"}}
        return (loot_policy.price_matches(limits, reading, item)
                and ("min" not in worth or worth["min"] == 0
                     or _passes(value, worth["min"], previous, self.margin, minimum=True))
                and ("max" not in worth or _passes(value, worth["max"], previous, self.margin, minimum=False)))

    def above(self, reading, unit, boundary, previous):
        return _passes(reading.get(unit), boundary, previous, self.margin, minimum=True)


class MergeError(FilterError):
    pass


def _merge(old, built, rules, after, order):
    """Replace only generated price blocks, using unchanged generated rules as anchors."""
    price_names = set(rules)
    static_names = {_name(block) for block in built.blocks} - price_names
    names = static_names | price_names
    indices = [index for index, block in enumerate(old.blocks) if _name(block) in names]
    if not indices:
        raise MergeError("No generated policy section in the compiled filter.")
    start, end = indices[0], indices[-1] + 1
    previous = old.blocks[start:end]
    custom = []
    next_rank = len(order)
    for block in reversed(previous):
        if _name(block) in names:
            next_rank = order[_name(block)]
        else:
            custom.append((next_rank, block))
    anchors = [block for block in previous if _name(block) in static_names]
    if [_name(block) for block in anchors] != [_name(block) for block in built.blocks if _name(block) in static_names]:
        raise MergeError("Generated policy rules changed since the last compile.")
    prefix = previous[0].leading[:-1]
    groups = defaultdict(list)
    for block in previous:
        if _name(block) in price_names:
            groups[_name(block)].append(block)
    merged = []
    kept = set()
    for block in built.blocks:
        name = _name(block)
        if name in static_names:
            merged.append(anchors.pop(0))
            continue
        # Identical groups retain their original spelling, order and formatting.
        if name in kept:
            continue
        existing = groups.get(name, [])
        if memberships(existing, rules).get(name) == after.get(name):
            merged.extend(existing)
            kept.add(name)
        else:
            block.leading = block.leading[-2:] if len(block.leading) == 2 else ["", block.leading[-1]]
            merged.append(block)
    with_custom = []
    for block in merged:
        while custom and custom[-1][0] <= order[_name(block)]:
            _, handwritten = custom.pop()
            with_custom.append(handwritten)
        with_custom.append(block)
    with_custom.extend(block for _, block in reversed(custom))
    if with_custom and with_custom[0] is not previous[0]:
        if previous[0].leading:
            previous[0].leading = ["", previous[0].leading[-1]]
        first = with_custom[0]
        first.leading = prefix + (first.leading[-1:] if _name(first) in names else first.leading)
    old.blocks[start:end] = with_custom
    return old.render()


def _changes(before, after, details):
    changed = {}
    for name in sorted(before.keys() | after.keys()):
        old, new = before.get(name, {}), after.get(name, {})
        for item in sorted(old.keys() | new.keys()):
            if old.get(item) != new.get(item):
                row = changed.setdefault(item, {"item": item, "old": set(), "new": set(),
                                                **details.get((name, item), {})})
                if item in old:
                    row["old"].add(old[item][0])
                if item in new:
                    row["new"].add(new[item][0])
    for side, memberships_by_rule in (("old", before), ("new", after)):
        missing = {item for item, row in changed.items() if not row[side]}
        for group in memberships_by_rule.values():
            for item in missing & group.keys():
                changed[item][side].add(group[item][0])
    return [{**row, "old": sorted(row["old"]), "new": sorted(row["new"])} for row in changed.values()]


def refresh_profile(desk, plan, shared, previews, *, snapshot=None, compiler_options=None, live=False):
    profile = plan["name"]
    with previews.lock:
        if previews.editing(profile):
            return {"skip": "Preview open"}
    output = plan.get("output") or profile
    path = checked_output(desk.store, plan)
    try:
        original = path.read_bytes()
    except FileNotFoundError:
        return {"skip": "Filter has not been compiled"}
    version = hashlib.sha256(original).hexdigest()
    original_text = original.decode("utf-8")
    header = f"# Generated by poe2-agent from the filter plan '{profile}' on "
    if not any(line.startswith(header) for line in original_text.splitlines()[:10]):
        raise FilterError("The compiled filter does not belong to this profile.")
    old = Filter.parse(original_text)
    state = read_state(desk.plans, profile)
    settings = shared.get("price_refresh", loot_policy.default_shared_policy()["price_refresh"])
    matcher = Hysteresis({}, settings["margin_percent"] / 100, snapshot)
    compiler = PlanCompiler(desk.store, desk.stage.ladder(), shared_policy=shared,
                            refresh_match=matcher, **(compiler_options or {}))
    ranges = compiler.ranges(plan, shared=shared)
    rules = {entry["rule"]["name"]: entry["rule"] for entry in ranges
             if entry["rule"].get("price")}
    if not rules:
        return {"skip": "No priced rules"}
    if state.get("filterHash") == version and isinstance(state.get("tiers"), dict):
        before = state["tiers"]
    else:
        before = memberships(old.blocks, rules)
    matcher.set_previous({name: group for name, group in before.items() if rules.get(name, {}).get("generated")})
    built, _, _ = compiler.build(plan, write=live)
    built.blocks = built.blocks[:compiler.policy_block_count]
    after = memberships(built.blocks, rules)
    order = {entry["rule"]["name"]: index for index, entry in enumerate(ranges)}
    restarted = False
    try:
        if stale_input(desk.plans, profile, path.stat().st_mtime, path):
            raise MergeError("Filter inputs changed.")
        text = _merge(old, built, rules, after, order)
    except MergeError:
        with previews.lock:
            if previews.editing(profile):
                return {"skip": "Preview open"}
        compiler.refresh_match = None
        built, _, _ = compiler.build(plan, write=live)
        after = memberships(built.blocks[:compiler.policy_block_count], rules)
        text = built.render()
        restarted = True
    changes = _changes(before, after, matcher.details)
    fetched = min((note["pricesFetched"] for note in compiler.price_notes if note.get("pricesFetched")), default=None)
    payload = {"time": economy.utc_stamp(time.time()), "count": len(changes), "changes": changes[:12],
               "pricesFetched": fetched, "marginRestarted": restarted}
    if not changes and not restarted:
        return payload
    if "\r\n" in original_text:
        text = text.replace("\n", "\r\n")
    base = desk.store.load(plan["base"]) if plan.get("base") else Filter()
    problems = write_check(base, text, desk.store.problems(Filter.parse(text)))
    if problems:
        raise FilterError(f"Refreshed filter is invalid: {problems[0]}")
    with previews.lock:
        if (previews.editing(profile) or _file_hash(path) != version
                or desk.plans.get(profile) != plan or desk.plans.shared_policy() != shared):
            return {"skip": "Filter, plan or preview changed during refresh"}
        history = desk.history(profile)
        paths = [path, state_path(desk.plans, profile), desk.history_path(profile)]
        with _recover_files(paths, [desk.store._backup_dir(output)]):
            if desk.store.write(output, text, "price refresh", expected_hash=version) is None:
                return {"skip": "Filter changed during refresh"}
            version = _file_hash(path)
            rewrite = {**payload, "compiledAt": path.stat().st_mtime, "repeatItems": settings["repeat_prompt_items"]}
            desk.record(profile, plan["policy"], history, reason="price refresh")
            write_state(desk.plans, profile, {**payload, "filterHash": version,
                                             "tiers": after, "lastRewrite": rewrite})
        with suppress(OSError):
            desk.store.prune_backups(output)
    return {**payload, "compiled": True}


class ReloadPrompt:
    def __init__(self, tracker=None):
        self.tracker = tracker
        self.session = object()
        self.current = None
        self.seen = set()

    def message(self, rewrite, warning, area, session):
        if self.session != session:
            self.session, self.current = session, None
            self.seen.clear()
            if self.tracker and (stored := self.tracker._meta(PROMPT_META_KEY)):
                with suppress(ValueError, TypeError, KeyError):
                    saved = json.loads(stored)
                    if saved["session"] == session:
                        self.current = tuple(saved["current"])
                        self.seen = {tuple(key) for key in saved["seen"]}
        if not is_town(area or "") or not rewrite or not warning:
            return None
        if warning.get("kind") != "reload" or warning.get("compiled") != rewrite.get("compiledAt"):
            return None
        key = (warning["plan"], rewrite["compiledAt"])
        if key != self.current:
            if key in self.seen or (self.seen and rewrite["count"] <= rewrite["repeatItems"]):
                return None
            self.seen.add(key)
            self.current = key
            if self.tracker:
                self.tracker.set_meta(PROMPT_META_KEY, json.dumps({
                    "session": session, "current": self.current, "seen": list(self.seen),
                }))
                self.tracker.commit()
        return {"id": f"{session}:{key[0]}:{key[1]}", "count": rewrite["count"]}


def refresh(stage, previews, snapshot, *, profile=None, live=False):
    desk = FilterManager(stage)
    stash_by_league = {}

    def stash_prices(league, rates):
        if not league:
            return {}
        if league not in stash_by_league:
            observed = economy.stash_unique_prices(league, rates)
            fresh_after = time.time() - economy.CACHE_SECONDS
            fresh = {name: row for name, row in observed.items() if (row.get("fetched_at") or 0) >= fresh_after}
            stash_by_league[league] = fresh
            economy_snapshots.record_stash_prices(league, fresh, rates.get("exalted per divine"))
        return stash_by_league[league]

    results = {}
    plans = desk.plans.all() if profile is None else [desk.plans.get(profile)]
    for plan in plans:
        if not isinstance(plan, dict) or "policy" not in plan:
            continue
        name = plan.get("name")
        try:
            status = {"lastRun": economy.utc_stamp(time.time()), "lastError": None, "lastSkip": None}
            path = desk.store._local(plan.get("output") or name)
            before = _file_hash(path)
            try:
                result = refresh_profile(desk, plan, desk.plans.shared_policy(), previews, snapshot=snapshot,
                                         compiler_options={"stash_price_source": stash_prices}, live=live)
            except Exception as exc:
                logger.exception("Could not refresh prices for profile %s", name)
                status["lastError"] = str(exc) or type(exc).__name__
                result = None
            if result:
                status["lastSkip"] = result.get("skip")
                if result.get("pricesFetched"):
                    status["pricesFetched"] = result["pricesFetched"]
            results[name] = {**(result or {}), **status}
            with previews.lock:
                if desk.plans.get(name) != plan:
                    continue
                state = read_state(desk.plans, name)
                current = _file_hash(path)
                if current != before and current != state.get("filterHash"):
                    status.update(lastSkip="Filter changed during refresh", lastError=None)
                    status.pop("pricesFetched", None)
                if state.get("filterHash") != current:
                    state = {}
                write_state(desk.plans, name, {**state, **status, "filterHash": current})
        except Exception:
            logger.exception("Could not save price refresh status for profile %s", name)
    return results
