"""Weighted crafting transitions and repeat policies. No game data, I/O or prices."""
from __future__ import annotations

import math
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from itertools import accumulate
from random import Random
from typing import Any

from . import crafting_chain


@dataclass(frozen=True, eq=False)
class Affix:
    id: str
    side: str
    level: int
    family: tuple
    groups: int
    weight: int | None
    spawn: tuple[tuple[str, int], ...] = ()
    tags: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Method:
    minimum: int
    limit: int
    additions: int = 1
    removes: bool = False
    lowest: bool = False
    remove_side: str = ""
    add_side: str = ""
    repeat: bool = False


@dataclass(frozen=True)
class Goal:
    choices: tuple[frozenset[Affix], ...]
    any_one: bool = False

    def reached(self, state: tuple[Affix, ...]) -> bool:
        if len(self.choices) == 1:
            return not self.choices[0].isdisjoint(state)
        hits = (not choices.isdisjoint(state) for choices in self.choices)
        return any(hits) if self.any_one else all(hits)


def fit(tiers, minimum):
    """Keep high enough tiers, or the best eligible level of the family."""
    families = defaultdict(list)
    for affix in tiers:
        families[affix.family].append(affix)
    eligible = []
    for family in families.values():
        floor = min(minimum, max(tier.level for tier in family))
        eligible.extend(affix for affix in family if affix.level >= floor)
    return tuple(eligible)


def weighted(affixes):
    rows = tuple(affix for affix in affixes if affix.weight)
    return rows, tuple(accumulate(affix.weight for affix in rows))


class Pool:
    def __init__(self, tiers, tags, fractured=()):
        self.tiers = tuple(tiers)
        self.tags = frozenset(tags)
        self.fractured = frozenset(fractured)
        self._spawn = lru_cache(maxsize=128)(self._spawn)
        self._table = lru_cache(maxsize=128)(self._table)
        self._draw_table = lru_cache(maxsize=512)(self._draw_table)

    def _spawn(self, tags, minimum):
        return fit((a for a in self.tiers if not a.spawn or
                    next((weight for tag, weight in a.spawn if tag in tags), 0) > 0), minimum)

    def _table(self, tags, minimum, sides):
        return weighted(a for a in self._spawn(tags, minimum) if a.side in sides)

    def _draw_table(self, tags, minimum, sides, blocked):
        rows, _ = self._table(tags, minimum, sides)
        return weighted(a for a in rows if not a.groups & blocked)

    def constraints(self, state, method):
        prefixes, blocked, tags = 0, 0, self.tags
        for affix in state:
            prefixes += affix.side == "prefix"
            blocked |= affix.groups
            if affix.tags:
                tags = tags | affix.tags
        sides = tuple(side for side, count in (("prefix", prefixes), ("suffix", len(state) - prefixes))
                      if count < method.limit and method.add_side in ("", side))
        return tags, method.minimum, sides, blocked

    def eligible(self, state, method):
        tags, minimum, sides, blocked = self.constraints(state, method)
        return tuple(a for a in self._spawn(tags, minimum)
                     if a.side in sides and not a.groups & blocked)

    def draw(self, state, method, rng):
        tags, minimum, sides, blocked = self.constraints(state, method)
        rows, cumulative = self._table(tags, minimum, sides)
        if not cumulative:
            return None
        # Most draws pass group checks. Rejection avoids building a table for
        # each visited item, with a bounded fallback when most weight is blocked.
        for _ in range(4):
            candidate = rows[bisect_right(cumulative, rng.randrange(cumulative[-1]))]
            if not candidate.groups & blocked:
                return candidate
        rows, cumulative = self._draw_table(tags, minimum, sides, blocked)
        return rows[bisect_right(cumulative, rng.randrange(cumulative[-1]))] if cumulative else None

    def removals(self, state, method):
        rows = tuple((index, a) for index, a in enumerate(state)
                     if a not in self.fractured and method.remove_side in ("", a.side))
        if method.lowest and rows:
            lowest = min(a.level for _, a in rows)
            rows = tuple((index, a) for index, a in rows if a.level == lowest)
        return rows

    def vacancies(self, state, method):
        if not method.removes:
            yield state, None, 1.0
            return
        rows = self.removals(state, method)
        for index, affix in rows:
            yield state[:index] + state[index+1:], affix, 1 / len(rows)

    def additions(self, state, method, count):
        if not count:
            yield state, 1.0
            return
        rows, cumulative = self._draw_table(*self.constraints(state, method))
        for affix in rows:
            for result, chance in self.additions((*state, affix), method, count - 1):
                yield result, chance * affix.weight / cumulative[-1]

    def step(self, state, method):
        """(result, removed, probability) for every complete use."""
        for vacancy, removed, chance in self.vacancies(state, method):
            for result, fraction in self.additions(vacancy, method, method.additions):
                yield result, removed, chance * fraction

    def sample(self, state, method, rng):
        removed = None
        if method.removes:
            rows = self.removals(state, method)
            if not rows:
                return None, None
            i, removed = rng.choice(rows)
            state = state[:i] + state[i+1:]
        for _ in range(method.additions):
            added = self.draw(state, method, rng)
            if added is None:
                return None, removed
            state = (*state, added)
        return state, removed


def _exact(success, reach, mean, quantiles):
    if math.isclose(success, 1.0, rel_tol=0, abs_tol=1e-12):
        success = 1.0
    return {"calculation": "exact on modeled weights", "success": success, "mean": mean,
            "quantiles": {str(q): reach(q) for q in quantiles}}


def renewal(pool, method, goal, keep, first, quantiles):
    """Exact when every surviving failure redraws from one fixed vacancy."""
    if not (method.removes and method.additions == 1):
        return None

    hit, again = 0.0, 0.0
    fixed = None
    for result, removed, chance in first:
        if removed in keep:
            continue
        if goal.reached(result):
            hit += chance
            continue
        choices = list(pool.vacancies(result, method))
        if not choices:
            return None
        for vacancy, lost, fraction in choices:
            if lost in keep:
                continue
            key = frozenset(vacancy)
            if fixed is None:
                fixed = vacancy
            elif key != frozenset(fixed):
                return None
            again += chance * fraction

    remaining = sum(chance for result, removed, chance in first
                    if removed not in keep and not goal.reached(result))
    if fixed is None:
        return _exact(hit, lambda q: 1 if q <= hit else None, 1 + remaining, quantiles)

    retries = tuple(pool.additions(fixed, method, 1))
    if not retries:
        return None
    p = sum(chance for result, chance in retries if goal.reached(result))
    # Failure outcomes after the first redraw can differ from the initial failures.
    # Check their removal choices and calculate surviving redraw mass directly.
    survive = 0.0
    for result, chance in retries:
        if goal.reached(result):
            continue
        choices = list(pool.vacancies(result, method))
        if not choices:
            return None
        for vacancy, lost, fraction in choices:
            if lost in keep:
                continue
            if frozenset(vacancy) != frozenset(fixed):
                return None
            survive += chance * fraction
    if math.isclose(survive, 1.0, rel_tol=0, abs_tol=1e-12):
        return _exact(hit, lambda q: 1 if q <= hit else None, None, quantiles)

    success = min(1.0, hit + again * p / (1 - survive))
    # A further use happens after every initial failure that did not lose a keep.
    future_failures = sum(chance for result, chance in retries if not goal.reached(result))
    mean = 1 + remaining + again * future_failures / (1 - survive)

    def reach(q):
        if q <= hit:
            return 1
        if q > success or not again or not p:
            return None
        if survive == 0:
            return 2
        remaining_fraction = (success - q) / (success - hit)
        return 1 + max(1, math.ceil(math.log(remaining_fraction) / math.log(survive))) if remaining_fraction > 0 else None

    return _exact(success, reach, mean, quantiles)


def _interval(hits, count, z):
    """Wilson interval, including when the observed count is zero or all trials."""
    p = hits / count
    den = 1 + z*z / count
    half = z * math.sqrt((p * (1-p) + z*z / (4*count)) / count)
    return [max(0, (p + z*z/(2*count) - half) / den), min(1, (p + z*z/(2*count) + half) / den)]


def simulate(pool, state, method, goal, keep, config, *, only_stop=False):
    rng = Random(config["seed"])
    trials, initial = config["trials"], config["horizon"]
    budget = config.get("transition_budget", trials * initial)
    pending = [(i, state, None) for i in range(trials)]
    turns = [0] * trials
    first_loss = [None] * trials
    hit, dead = set(), set()
    used, horizon = 0, 0
    while pending:
        increment = min(initial if not horizon else horizon, (budget - used) // len(pending))
        if not increment:
            break
        end = horizon + increment
        unfinished = []
        for i, current, loss in pending:
            for turn in range(horizon + 1, end + 1):
                current, removed = pool.sample(current, method, rng)
                used += 1
                if current is None:
                    dead.add(i)
                    break
                turns[i] = turn
                if loss is None and removed in keep:
                    loss = first_loss[i] = turn
                    if only_stop:
                        break
                if goal.reached(current):
                    hit.add(i)
                    break
            else:
                unfinished.append((i, current, loss))
        pending, horizon = unfinished, end
        relevant = sum(first_loss[i] is None for i in hit) if only_stop else len(hit)
        if relevant >= config.get("minimum_hits", trials):
            break

    def summary(stop):
        wins = [i in hit and (not stop or first_loss[i] is None) for i in range(trials)]
        spent = [first_loss[i] if stop and first_loss[i] is not None else turn for i, turn in enumerate(turns)]
        failures = sum(i in dead or (stop and first_loss[i] is not None) for i in range(trials))
        ordered = sorted(spent[i] for i, won in enumerate(wins) if won)
        count = len(ordered)
        resolved = count + failures
        unresolved = trials - resolved
        average = sum(spent) / trials
        mean = sum(spent) / resolved if count else None
        # Treat the observed outcome rates per use as the long-run rates. The
        # ratio standard error uses whole trials, including censored exposures.
        error = None
        if mean is not None and trials > 1:
            error = math.sqrt(trials * sum(
                (n - mean * (wins[i] or i in dead or (stop and first_loss[i] is not None)))**2
                for i, n in enumerate(spent)
            ) / (trials - 1)) / resolved
        return {"calculation": "seeded simulation", "trials": trials, "horizon": horizon, "hits": count,
                "success": count / resolved if resolved else None, "successByHorizon": count / trials,
                "success95": _interval(count, trials, config["confidence_z"]),
                "unfinished": unresolved / trials, "unusable": failures / trials if not stop else None,
                "mean": mean, "meanEstimateSE": error, "meanUsesThroughHorizon": average,
                "meanNote": ("Extrapolated from uses per resolved trial. The standard error covers sampling, "
                             "and the estimate assumes stable rates after the horizon.") if unresolved and error is not None else None,
                "quantiles": {str(q): ordered[math.ceil(q * trials)-1] if q * trials <= count else None
                              for q in config["quantiles"]}}

    return summary(False), summary(True), sum(loss is not None for loss in first_loss) / trials


def odds(pool, state, method, goal, keep, config) -> dict[str, Any]:
    quantiles = config["quantiles"]
    if goal.reached(state):
        zero = _exact(1, lambda q: 0, 0, quantiles)
        return {"next": None, "continue": zero, "stopOnLoss": zero, "everLoseKeep": 0.0}

    first = tuple(pool.step(state, method))
    if not first:
        return {"unavailable": "There is no removable modifier or eligible addition for this method."}
    if not math.isclose(sum(chance for _, _, chance in first), 1):
        return {"unavailable": "Some rolls leave too few eligible modifiers to complete this method."}
    hit = sum(chance for result, _, chance in first if goal.reached(result))
    loss = sum(chance for _, removed, chance in first if removed in keep)
    output: dict = {"next": min(1.0, hit), "loseKeepNext": min(1.0, loss)}
    if method.lowest and hit < 1:
        output["loseKeepOnNextWhittleGivenMiss"] = sum(
            chance * sum(fraction for _, removed, fraction in pool.vacancies(result, method)
                         if removed in keep and removed is not lost)
            for result, lost, chance in first if not goal.reached(result)
        ) / (1 - hit)

    if not method.repeat:
        safe = sum(chance for result, removed, chance in first if removed not in keep and goal.reached(result))
        output["continue"] = _exact(hit, lambda q: 1 if q <= hit else None, 1, quantiles)
        output["stopOnLoss"] = _exact(safe, lambda q: 1 if q <= safe else None, 1, quantiles)
        output["everLoseKeep"] = loss
        return output

    def repeat(keep):
        result = renewal(pool, method, goal, keep, first, quantiles)
        if result is not None:
            return result
        if method.lowest:
            return crafting_chain.whittle(pool, state, method, goal, keep, config)
        return crafting_chain.replacement(pool, state, method, goal, keep, first, config)

    continued = None if method.lowest else repeat(frozenset())
    stopped = repeat(keep) if keep or method.lowest else continued
    if stopped is None or (not method.lowest and continued is None):
        sampled, sampled_stop, lost = simulate(pool, state, method, goal, keep, config, only_stop=method.lowest)
        continued = continued or sampled
        stopped = stopped or sampled_stop
        if stopped.get("unfinished"):
            output["keepLossByHorizon"] = lost
            output["keepLossHorizon"] = stopped["horizon"]
            output["keepLoss95"] = _interval(round(lost * config["trials"]), config["trials"], config["confidence_z"])
    if not keep:
        output["everLoseKeep"] = 0.0
    elif not stopped.get("unfinished") and stopped.get("success") is not None:
        output["everLoseKeep"] = max(0.0, 1 - stopped["success"])
    if not method.lowest:
        output["continue"] = continued
    output["stopOnLoss"] = stopped
    return output
