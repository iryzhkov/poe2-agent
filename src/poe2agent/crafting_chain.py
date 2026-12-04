"""Absorbing chains for same-item currency loops."""

from collections import defaultdict, deque
from functools import lru_cache
import math


HIT, STOP, STOP_NEXT = "hit", "stop", "stop next"
SIDES = ("prefix", "suffix")


def solve(start, transitions, config, label):
    """Solve absorption probability and lifetime, then propagate the use-count distribution."""
    graph = {}
    pending = deque(start)
    cap = config.get("chain_states", 256)
    while pending:
        state = pending.popleft()
        if state in graph or state in (HIT, STOP):
            continue
        if len(graph) >= cap:
            return None
        row = transitions(state)
        graph[state] = row if row else {STOP: 1.0}
        pending.extend(graph[state])

    reverse = defaultdict(set)
    for state, row in graph.items():
        for dest in row:
            reverse[dest].add(state)
    live = {HIT, STOP}
    pending.extend(live)
    while pending:
        for state in reverse[pending.popleft()] - live:
            live.add(state)
            pending.append(state)

    nodes = [state for state in graph if state in live]
    index = {state: i for i, state in enumerate(nodes)}
    n = len(nodes)
    # Solve two right-hand sides together: success probability and mean time to exit.
    matrix = [{} for _ in nodes]
    for state, i in index.items():
        row = matrix[i] = {index[dest]: -p for dest, p in graph[state].items() if dest in index}
        row[i] = row.get(i, 0) + 1.0
        row[n] = graph[state].get(HIT, 0)
        row[n + 1] = 1.0
    for col in range(n):
        pivot = max(range(col, n), key=lambda row: abs(matrix[row].get(col, 0)))
        matrix[col], matrix[pivot] = matrix[pivot], matrix[col]
        diagonal = matrix[col].get(col, 0)
        if abs(diagonal) < 1e-14:
            return None
        terms = [(j, value / diagonal) for j, value in matrix[col].items() if j > col and value]
        for row in matrix[col + 1:]:
            factor = row.pop(col, 0)
            if factor:
                for j, value in terms:
                    row[j] = row.get(j, 0) - factor * value
    solution = [(0.0, 0.0)] * n
    for i in range(n - 1, -1, -1):
        row = matrix[i]
        a, b = row[n], row[n + 1]
        for j, value in row.items():
            if i < j < n:
                a -= value * solution[j][0]
                b -= value * solution[j][1]
        solution[i] = a / row[i], b / row[i]

    success = min(1.0, max(0.0, start.get(HIT, 0.0) +
                           sum(p * solution[index[s]][0] for s, p in start.items() if s in index)))
    if math.isclose(success, 1.0, rel_tol=0, abs_tol=1e-10):
        success = 1.0
    mean = sum(p * solution[index[s]][1] for s, p in start.items() if s in index)
    dead = set(graph) - live
    if dead:
        # For the original infinite loop a reachable closed failure class has
        # infinite mean, even though time to enter that class is finite.
        mean = None
    quantiles = dict.fromkeys(map(str, config["quantiles"]))
    target = [q for q in config["quantiles"] if q <= success + 1e-12]
    active = {s: p for s, p in start.items() if s in index}
    cdf = start.get(HIT, 0.0)
    # At a stable geometric tail, eventual successful mass decays at a
    # constant rate. Assess stability before using it to extend the CDF.
    history = deque(maxlen=32)
    tail_used = False
    live_edges = {s: [(d, p) for d, p in graph[s].items() if d in index] for s in nodes}
    for step in range(config.get("chain_propagation", 1600) + 1):
        for q in target[:]:
            if cdf >= q - 1e-12:
                quantiles[str(q)] = step
                target.remove(q)
        if not target or not active:
            break
        remainder = sum(p * solution[index[s]][0] for s, p in active.items())
        history.append(remainder)
        if len(history) == history.maxlen and remainder > 1e-9 and history[0] > remainder:
            mid = len(history) // 2
            early = math.log(history[mid] / history[0]) / mid
            late = math.log(remainder / history[mid]) / (len(history) - mid - 1)
            if late < 0 and abs(early - late) <= abs(late) * 1e-6:
                for q in target:
                    if q < success:
                        quantiles[str(q)] = step + max(1, math.ceil(math.log((success - q) / remainder) / late))
                tail_used = True
                break
        nxt = defaultdict(float)
        for s, mass in active.items():
            cdf += mass * graph[s].get(HIT, 0.0)
            for dest, p in live_edges[s]:
                nxt[dest] += mass * p
        active = nxt

    result = {"calculation": label, "success": success, "mean": mean, "quantiles": quantiles,
              "states": n, "geometricTail": tail_used}
    if dead:
        result["note"] = "Some outcomes leave a state from which the goal cannot be reached."
    if target and any(quantiles[str(q)] is None for q in target):
        result["quantileNote"] = "The remaining percentile did not converge within the propagation budget."
    return result


def whittle(pool, state, method, goal, keep, config):
    """Exact stop-on-loss model, keeping one vacancy rather than both before and after states."""
    if not keep or len(set(state) - keep - pool.fractured) > 2:
        return None

    def removable(state):
        row = defaultdict(float)
        for vacancy, removed, fraction in pool.vacancies(state, method):
            key = STOP_NEXT if removed in keep else tuple(sorted(vacancy, key=lambda a: a.id))
            row[key] += fraction
        return row

    def draw(vacancy):
        if vacancy == STOP_NEXT:
            return {STOP: 1.0}
        row = defaultdict(float)
        for result, chance in pool.additions(vacancy, method, 1):
            if goal.reached(result):
                row[HIT] += chance
            else:
                after = removable(result)
                for key, p in after.items():
                    row[key] += chance * p
        return row

    return solve(removable(state), draw, config, "exact whittling chain")


def _available_weight(weights, count):
    """Expected remaining weight when sets of occupied groups have product weights."""
    if not count:
        return sum(weights)
    if count >= len(weights):
        return 0.0
    terms = [1.0] + [0.0] * (count + 1)
    for weight in weights:
        for k in range(count + 1, 0, -1):
            terms[k] += weight * terms[k - 1]
    return (count + 1) * terms[-1] / terms[-2] if terms[-2] else 0.0


def replacement(pool, state, method, goal, keep, first, config):
    all_affixes = (*pool.tiers, *state)
    pinned = keep | pool.fractured
    fixed = tuple(a for a in state if a in pinned)
    fixed_mask = _mask(a.groups for a in fixed)
    wanted = {a for choices in goal.choices for a in choices}
    wanted_mask = _mask(a.groups for a in wanted)
    varying = frozenset().union(*(a.tags for a in all_affixes)) - pool.tags
    sensitive = {a.groups for a in all_affixes
                 if a.tags & varying or any(tag in varying for tag, _ in a.spawn)}
    signatures = {side: {a.groups for a in all_affixes if a.side == side} for side in SIDES}
    special = (sensitive | (signatures["prefix"] & signatures["suffix"]) |
               {a.groups for a in all_affixes if a.groups.bit_count() != 1 or a.groups & wanted_mask})
    overlaps = _mask(special - {0})
    special.update(a.groups for a in all_affixes if a.groups & overlaps)
    # Tiny pools can preserve exact group occupancy with very little extra work.
    if len(set.union(*signatures.values())) <= config.get("chain_exact_groups", 8):
        special.update(set.union(*signatures.values()))
    targets = {a: _mask(1 << i for i, choices in enumerate(goal.choices) if a in choices) for a in wanted}
    goal_mask = (1 << len(goal.choices)) - 1
    kept_sides = tuple(sum(a.side == side for a in fixed) for side in SIDES)
    kept_tags = pool.tags | frozenset().union(*(a.tags for a in fixed))
    fixed_targets = _mask(targets.get(a, 0) for a in fixed)

    def code(a):
        return (SIDES.index(a.side), a.groups, targets.get(a, 0), tuple(sorted(a.tags - kept_tags)))

    def encode(affixes):
        detail, junk = [], [0, 0]
        for a in affixes:
            if a in pinned:
                continue
            if a.groups in special:
                detail.append(code(a))
            else:
                junk[SIDES.index(a.side)] += 1
        return tuple(sorted(detail)), *junk

    @lru_cache(maxsize=None)
    def weights(tags, side, occupied, junk):
        exact, anonymous = defaultdict(float), defaultdict(float)
        for a in pool._spawn(tags, method.minimum):
            if a.side != SIDES[side] or not a.weight or a.groups & occupied:
                continue
            table, key = (exact, code(a)) if a.groups in special else (anonymous, a.groups)
            table[key] += a.weight
        return tuple(exact.items()), _available_weight(anonymous.values(), junk)

    lost = sum(a in keep and a not in pool.fractured and method.remove_side in ("", a.side) for a in fixed)

    def destination(state):
        detail, p, s = state
        mask = fixed_targets | _mask(a[2] for a in detail)
        if (bool(mask) if goal.any_one else mask == goal_mask):
            return HIT
        if lost or (p and method.remove_side in ("", "prefix")) or (s and method.remove_side in ("", "suffix")):
            return state
        return state if any(method.remove_side in ("", SIDES[a[0]]) for a in detail) else STOP

    @lru_cache(maxsize=None)
    def additions(detail, p, s):
        junk = (p, s)
        occupied = fixed_mask | _mask(a[1] for a in detail)
        tags = kept_tags | frozenset(tag for a in detail for tag in a[3])
        opts = []
        for i, side in enumerate(SIDES):
            if (method.add_side not in ("", side)
                    or junk[i] + kept_sides[i] + sum(a[0] == i for a in detail) >= method.limit):
                continue
            rows, anonymous = weights(tags, i, occupied, junk[i])
            opts.extend(((tuple(sorted((*detail, key))), p, s), w) for key, w in rows)
            if anonymous:
                opts.append(((detail, p + (i == 0), s + (i == 1)), anonymous))
        total = sum(w for _, w in opts)
        return tuple((destination(y), w / total) for y, w in opts)

    def transitions(y):
        if y == STOP_NEXT:
            return {STOP: 1.0}
        detail, p, s = y
        rem = [(detail[:i] + detail[i + 1:], p, s, 1) for i, a in enumerate(detail)
               if method.remove_side in ("", SIDES[a[0]])]
        if p and method.remove_side in ("", "prefix"):
            rem.append((detail, p - 1, s, p))
        if s and method.remove_side in ("", "suffix"):
            rem.append((detail, p, s - 1, s))
        n = sum(row[-1] for row in rem) + lost
        if not n:
            return {}
        out = defaultdict(float)
        if lost:
            out[STOP] = lost / n
        for detail, p, s, count in rem:
            options = additions(detail, p, s)
            for dest, prob in options or ((STOP, 1.0),):
                out[dest] += count * prob / n
        return out

    initial = defaultdict(float)
    for result, removed, chance in first:
        dest = STOP if removed in keep else HIT if goal.reached(result) else destination(encode(result))
        initial[dest] += chance

    start = object()

    def walk(y):
        return initial if y is start else transitions(y)

    folded = any(a.groups not in special and a.weight for a in pool.tiers)
    label = "group-count Markov estimate" if folded else "exact affix-group Markov chain"
    return solve({start: 1.0}, walk, config, label)


def _mask(bits):
    mask = 0
    for bit in bits:
        mask |= bit
    return mask
