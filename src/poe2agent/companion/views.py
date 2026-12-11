"""What the tablet page shows (the live state while playing and the report after a run), and the
same data for agents: snapshot() is the one builder used by the web server, the MCP tools and the
CLI, and compact_report() is the short form of a run report.

Comparisons always use one baseline run, chosen by choose_baseline(): another run whose visits in
the act are over, a full run before a partial practice run, then the fastest. The "sum of best"
figure is something else: the fastest time per zone over all runs added up, which no single run
has played.
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable

from .. import settings
from . import maps as maps_view
from . import plan as build_plan_view
from . import trials as trials_view
from .content import DEFAULT_ZONE_SECONDS, Content, option_for, pick_words, quest_points, upgrade_kind
from .areas import ENDGAME_TOWN, INTERLUDES, OTHER, act_number, act_of, act_title, is_campaign, is_endgame, is_town, place
from .tracker import UNDER_LEVEL_MARGIN, Tracker, boss_status

INFERENCE_LIMITS = (
    "Times come from the game log. A silence of 10 minutes or more is an unknown gap: not counted, and not known to be a break.",
    "Time with the game's AFK flag on is not counted. Time a controller was left alone is part of the times, shown as a breakdown.",
    "Loading screens happen inside zone visits, so loading time is already part of the zone times.",
    "A boss's lines in the log show it was met, not beaten; quest passive points from bosses the player has not confirmed count only as far as the allocations in the log need them.",
    "The log does not say which weapon set a passive went into: the build plan's weapon set nodes, and nodes allocated twice, count as weapon set points.",
    "Zone notes are written from public guides for patch 0.5.5 and are approximate; zones are generated from a seed.",
    "The comparison is one earlier run (the baseline), not the best time per zone; the sum of best is listed separately.",
)


def under_level_margin() -> int:
    """companion.under_level_margin in the settings (default UNDER_LEVEL_MARGIN)."""
    return settings.get("companion.under_level_margin")


def _level_state(char_level: int | None, area_level: int) -> str:
    if not char_level or not area_level:
        return "unknown"
    if char_level < area_level - under_level_margin():
        return "under"
    if char_level > area_level + 5:
        return "over"
    return "on"


LEVELLING_SOON = 3  # a levelling zone at most this many route zones ahead is worth pushing on to


def _xp_ceiling(area_level: int) -> int:
    """The highest character level that still gains full experience in an area of this level: PoE2
    starts its experience penalty past 3 + level / 16 levels over the area."""
    return area_level + 3 + area_level // 16


BRIEF_VISIT_SECONDS = 180  # in a hub act, a zone left sooner than this was a visit (a shop, a waypoint), not played
VISIT_AHEAD_LEVELS = 4  # a zone this many levels above the next sensible zone is ahead of the route


def played_zones(content: Content, visits: list[Any], until: float | None = None) -> set[str]:
    """The zones a run has played, from its visits that are over (and that began before until). In an
    act whose zones can be played in any order from a hub, a zone counts once the run spent
    BRIEF_VISIT_SECONDS there, or went on to a later zone of the same leg: a sail to a later island
    for its shop and straight back does not move the run along. In a linear act any entry counts."""
    seconds: dict[str, float] = {}
    entered: list[str] = []
    for visit in visits:
        if visit["left"] is None or (until is not None and visit["entered"] >= until):
            continue
        key = content.canonical(visit["area"])
        seconds[key] = seconds.get(key, 0.0) + visit["left"] - visit["entered"]
        entered.append(key)
    played = set()
    for key in entered:
        act = content.act(key) or {}
        if not act.get("anyOrder") or seconds[key] >= BRIEF_VISIT_SECONDS:
            played.add(key)
            continue
        for leg in content.legs(act):
            if key in leg and any(later in entered for later in leg[leg.index(key) + 1 :]):
                played.add(key)
    return played


def visiting_ahead(content: Content, area: str | None, done: set[str], stay: float | None) -> dict[str, Any] | None:
    """A brief visit ahead of the route in a hub act: the zone is VISIT_AHEAD_LEVELS or more above
    the lowest-level zone still to do in the act (the one to sensibly do next) and the run has been
    in it less than BRIEF_VISIT_SECONDS. The page stays calm for it (no under-level band, no
    takeover in red, no left-behind warning on leaving) and names the zone to go back to. None
    otherwise, and from BRIEF_VISIT_SECONDS on, when the stay is no longer brief."""
    act = content.act(area) if area else None
    if not act or not act.get("hub") or not content.zone(area) or stay is None or stay >= BRIEF_VISIT_SECONDS:
        return None
    key = content.canonical(area or "")
    level = content.area_level(key)
    remaining = [zone_id for zone_id in content.act_route(act, done) if zone_id not in done and zone_id != key]
    if not level or not remaining:
        return None
    target = min(remaining, key=lambda zone_id: (content.area_level(zone_id) or 0, remaining.index(zone_id)))
    expected = content.area_level(target) or 0
    if level < expected + VISIT_AHEAD_LEVELS:
        return None
    return {
        "zone": key,
        "zoneName": content.zone_name(key),
        "areaLevel": level,
        "next": {"zone": target, "zoneName": content.zone_name(target), "areaLevel": expected},
        "seconds": round(stay),
    }


def order_hint(content: Content, area: str | None, done: set[str]) -> str | None:
    """In a hub act with any-order islands still to do: which to do first when it matters, that is when
    the lowest-level island left is VISIT_AHEAD_LEVELS or more below the next zone after the group
    ("do Whakapanu Island (46) before Arastas (52)"). None otherwise."""
    act = content.act(area) if area else None
    if not act or not act.get("hub"):
        return None
    legs = content.remaining_legs(act, done)
    if not legs:
        return None
    flat = {zone_id for leg in content.legs(act) for zone_id in leg}
    after = next((zone_id for zone_id in content.act_route(act, done) if zone_id not in flat and zone_id not in done), None)
    first = next(zone_id for zone_id in legs[0] if zone_id not in done)
    low, high = content.area_level(first), content.area_level(after) if after else None
    if not low or not high or high - low < VISIT_AHEAD_LEVELS:
        return None
    return f"do {content.zone_name(first)} ({low}) before {content.zone_name(after or '')} ({high})"


def level_ahead(content: Content, area: str | None, char_level: int | None, done: set[str] | None = None) -> dict[str, Any] | None:
    """Levelling advice from the route ahead, or None when there is nothing worth saying.

    The route is every act's route in order (Content.full_route), each zone with its fixed area
    level (area-levels.yaml) and only the zones the act files tag with `levelling` count as good
    places to gain levels. Looking ahead runs from the next zone up to the next levelling zone,
    and never past the first zone of the next act. A zone counts as under level as elsewhere: more
    than UNDER_LEVEL_MARGIN levels above the character.

    - In a levelling zone, when a zone before the next levelling zone would put the character under
      level: "last", naming that zone and the level to farm to here (capped at the level this zone
      still gives full experience at).
    - Under level now, outside a levelling zone, with one 1 to LEVELLING_SOON zones ahead: "ahead".
    - Under level now with no levelling zone in the rest of the act: "none", naming the act's last
      zone (its boss).
    """
    if not area or not char_level:
        return None
    # In a hub act the islands still to do come lowest level first, so the gap ahead is the one to the
    # island one would sensibly do next; done islands are passed over.
    done = done or set()
    route = [(owner, zone_id) for owner, zone_id in content.full_route(done, area) if not (owner.get("anyOrder") and zone_id in done and zone_id != content.canonical(area))]
    ids = [zone_id for _act, zone_id in route]
    key = content.canonical(area)
    here_level = content.area_level(key)
    if key not in ids or not here_level:
        return None
    start = ids.index(key)
    act = route[start][0]
    ahead: list[tuple[dict[str, Any], str]] = []
    for owner, zone_id in route[start + 1 :]:
        ahead.append((owner, zone_id))
        if owner is not act:
            break  # the first zone of the next act ends the look-ahead

    def levelling(zone_id: str) -> bool:
        return bool((content.zone(zone_id) or {}).get("levelling"))

    def under(zone_id: str) -> bool:
        return _level_state(char_level, content.area_level(zone_id) or 0) == "under"

    soon = next((index for index, (_owner, zone_id) in enumerate(ahead) if levelling(zone_id)), None)
    stretch = ahead[:soon] if soon is not None else ahead
    if levelling(key):
        blocker = next((zone_id for _owner, zone_id in stretch if under(zone_id)), None)
        if blocker is None:
            return None
        needed = (content.area_level(blocker) or 0) - under_level_margin()
        farm_to = max(min(needed, _xp_ceiling(here_level)), char_level + 1)
        name = content.zone_name(blocker)
        return {
            "kind": "last",
            "zone": blocker,
            "zoneName": name,
            "areaLevel": content.area_level(blocker),
            "farmTo": farm_to,
            "title": f"Last good XP before {name}",
            "detail": f"farm to ~{farm_to}",
        }
    if _level_state(char_level, here_level) != "under":
        return None
    if soon is not None and soon < LEVELLING_SOON and ahead[soon][0] is act:
        zone_id = ahead[soon][1]
        distance = soon + 1
        name = content.zone_name(zone_id)
        return {
            "kind": "ahead",
            "zone": zone_id,
            "zoneName": name,
            "distance": distance,
            "title": f"Good XP in {distance} zone{'s' if distance != 1 else ''}: {name}",
            "detail": "push on and farm there",
        }
    in_act = [zone_id for owner, zone_id in ahead if owner is act]
    if in_act and not any(levelling(zone_id) for zone_id in in_act):
        boss = in_act[-1]
        name = content.zone_name(boss)
        return {
            "kind": "none",
            "zone": boss,
            "zoneName": name,
            "title": f"No good XP zone before {name}",
            "detail": "farm here",
        }
    return None


# Time: one way to measure visits, acts and runs, for the live clocks and the reports alike.


def visit_seconds(visit: Any, end: float) -> float:
    """A visit's observed play time; an open visit runs up to end (the cutoff)."""
    return max((visit["left"] if visit["left"] is not None else end) - visit["entered"], 0.0)


def act_totals(visits: list[Any], end: float, pieces: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    """Per act: field (zones), town (the act's town and hideouts while in it), total and AFK seconds.
    A visit belongs to the act of its zone, so a trip back to an earlier act counts there."""
    out: dict[str, dict[str, float]] = {}
    for visit in visits:
        entry = out.setdefault(act_of(visit["area"]), {"field": 0.0, "town": 0.0, "total": 0.0, "afk": 0.0})
        seconds = visit_seconds(visit, end)
        entry["town" if is_town(visit["area"]) else "field"] += seconds
        entry["total"] += seconds
    for piece in pieces:
        out.setdefault(act_of(piece["area"]), {"field": 0.0, "town": 0.0, "total": 0.0, "afk": 0.0})["afk"] += piece["seconds"]
    return out


def run_splits(
    tracker: Tracker, content: Content, run_id: int, until: float | None = None, closed_only: bool = False, visits: list[Any] | None = None
) -> dict[str, dict[str, float]]:
    """Per zone in one run: the seconds spent there and the played time before first entering it.
    An open visit is measured up to the cutoff, or left out with closed_only."""
    end = until or tracker.cutoff()
    out: dict[str, dict[str, float]] = {}
    played = 0.0
    for visit in visits if visits is not None else tracker.visits(run_id):
        if closed_only and visit["left"] is None:
            continue
        seconds = visit_seconds(visit, end)
        entry = out.setdefault(content.canonical(visit["area"]), {"seconds": 0.0, "atEntry": played})
        entry["seconds"] += seconds
        played += seconds
    return out


def act_seconds(
    tracker: Tracker, content: Content, run_id: int, act: str, visits: list[Any] | None = None, until: float | None = None
) -> float | None:
    """The played time a run spent in an act it finished (zones and towns of the act, measured the
    same way as the live act clock). None when the run did not finish the act or a visit is open.

    Finished is what the log proves: the run played on in a later act, or the act's boss was beaten. Leaving for a hideout or stopping proves nothing, and time
    outside the acts is never an act's. Without a later act only the time up to the boss's defeat
    counts, as with until (that moment, when the caller has it)."""
    if not act_number(act):
        return None
    all_visits = visits if visits is not None else tracker.visits(run_id)
    later = [v for v in all_visits if is_campaign(v["area"]) and act_number(act_of(v["area"])) > act_number(act)]
    if until is None and not later:
        boss = next((doc.get("actBoss") or {} for doc in content.acts if content.act_key(doc) == act), {})
        until = (tracker.bosses_seen(run_id).get(str(boss.get("name"))) or {}).get("confirmed") or None
        if until is None:
            return None
    if until is not None:
        upto = [v for v in all_visits if act_of(v["area"]) == act and v["entered"] < until]
        return sum(max(min(v["left"] if v["left"] is not None else until, until) - v["entered"], 0.0) for v in upto) if upto else None
    mine = [v for v in all_visits if act_of(v["area"]) == act]
    if not mine or any(v["left"] is None for v in mine):
        return None
    return sum(visit_seconds(v, v["left"]) for v in mine)


def _history(tracker: Tracker, key: tuple[Any, ...], compute: Callable[[], Any]) -> Any:
    """A summary of a run that is not active, kept until the tracker records a write that changes
    earlier runs (a run started, stopped, finished or split)."""
    cache: dict[Any, Any] = tracker.__dict__.setdefault("_history_cache", {})
    if cache.get("version") != tracker.history_version:
        cache.clear()
        cache["version"] = tracker.history_version
    if key not in cache:
        cache[key] = compute()
    return cache[key]


def choose_baseline(tracker: Tracker, content: Content, subject: int, act: str, explicit: int | None = None) -> dict[str, Any]:
    """The one run a run is compared with in an act, used by the live state and the reports.

    Never the subject run, and only visits that are over. explicit picks the run by hand. Otherwise
    it is the fastest other run that finished the act, preferring runs of the same base class (a
    Stormweaver is a Sorceress), then full runs (started on The Riverbank) over partial practice
    runs. Returns the run id (None when there is none), its act seconds, how it was chosen, match
    (same-class, or any-class when no run of the subject's class finished the act) and the
    baseline's base class."""
    subject_row = tracker.run(subject) if subject >= 0 else None
    mine = build_plan_view.base_class(subject_row["class"]) if subject_row is not None else None

    def described(run_id: int) -> dict[str, Any]:
        row = tracker.run(run_id)
        theirs = build_plan_view.base_class(row["class"]) if row is not None else None
        return {"match": "same-class" if mine and theirs == mine else "any-class", "class": theirs}

    if explicit is not None:
        if int(explicit) == subject:
            raise ValueError("a run cannot be its own baseline")
        row = tracker.run(int(explicit))
        if row is None:
            raise KeyError(f"No run {explicit}")
        return {"run": int(explicit), "seconds": act_seconds(tracker, content, int(explicit), act), "partial": bool(row["partial"]), "chosen": "explicit", **described(int(explicit))}
    active = tracker.active_run()
    active_id = active["id"] if active is not None else None

    def rank_of(row: Any, seconds: float) -> tuple[int, int, float, int]:
        other_class = build_plan_view.base_class(row["class"])
        return (int(not (mine and other_class == mine)), int(row["partial"] or 0), seconds, row["id"])

    def best_of_history() -> tuple[int, int, float, int] | None:
        # Runs other than the active one only change through writes that bump history_version,
        # so their best is computed once per act and subject, not on every live update.
        found: tuple[int, int, float, int] | None = None
        for other in tracker.db.execute("select id, partial, class from runs where id != ? and id != ?", (subject, active_id or -1)).fetchall():
            seconds = act_seconds(tracker, content, other["id"], act)
            if seconds is not None:
                rank = rank_of(other, seconds)
                found = rank if found is None or rank < found else found
        return found

    best: tuple[int, int, float, int] | None = _history(tracker, ("baseline", subject, act, active_id, mine), best_of_history)
    if active is not None and active_id != subject:
        seconds = act_seconds(tracker, content, active_id, act)
        if seconds is not None:
            rank = rank_of(active, seconds)
            best = rank if best is None or rank < best else best
    if best is None:
        return {"run": None, "seconds": None, "partial": None, "chosen": None, "match": None, "class": None}
    return {"run": best[3], "seconds": best[2], "partial": bool(best[1]), "chosen": "auto", **described(best[3])}


def baseline_splits(tracker: Tracker, content: Content, run_id: int | None) -> dict[str, dict[str, float]]:
    """The baseline run's splits, from visits that are over only."""
    if run_id is None:
        return {}
    active = tracker.active_run()
    if active is not None and active["id"] == run_id:
        return run_splits(tracker, content, run_id, closed_only=True)
    return _history(tracker, ("splits", run_id), lambda: run_splits(tracker, content, run_id, closed_only=True))


def best_split(tracker: Tracker, content: Content, act: str, exclude: int | None = None) -> float | None:
    """The baseline run's time for an act (see choose_baseline)."""
    return choose_baseline(tracker, content, exclude if exclude is not None else -1, act)["seconds"]


def sum_of_best(tracker: Tracker, content: Content, base: str | None = None, exclude: int | None = None) -> dict[str, float]:
    """Per zone, the fastest time any run spent there in visits that are over. Adding these up
    gives the sum of best: a target no single run has played, kept apart from the baseline.

    With base, only runs of that base class count when there are any, as for the baseline; exclude
    leaves one run out (the live run, whose own times are what is being compared)."""
    rows = [row for row in tracker.db.execute("select id, class, status from runs").fetchall() if row["id"] != exclude]
    same = [row for row in rows if base and build_plan_view.base_class(row["class"]) == base]
    best: dict[str, float] = {}
    for run in same or rows:
        visits = tracker.visits(run["id"])
        splits = run_splits(tracker, content, run["id"], closed_only=True, visits=visits)
        if run["status"] != "finished":
            # A run given up after a few seconds in a zone never got through it, so only the zones
            # before the furthest one it reached on the route count.
            def order(area: str) -> tuple[float, int] | None:
                spot = route_position(content, area)
                return (act_number(act_of(area)) or 0, spot["index"]) if spot else None

            furthest = max((spot for visit in visits if (spot := order(visit["area"]))), default=None)
            splits = {area: entry for area, entry in splits.items()
                      if (spot := order(area)) is None or (furthest is not None and spot < furthest)}
        for area, entry in splits.items():
            if entry["seconds"] > 0:
                best[area] = min(best.get(area, entry["seconds"]), entry["seconds"])
    return best


def zone_records(tracker: Tracker, content: Content, run: Any) -> dict[str, float]:
    """The fastest time per zone over the other runs (same base class preferred, as sum_of_best):
    beating it is a personal best for the zone. Kept until earlier runs change."""
    base = build_plan_view.base_class(run["class"])
    return _history(tracker, ("records", run["id"], base), lambda: sum_of_best(tracker, content, base, exclude=run["id"]))


def zone_boss_names(content: Content, zone_id: str) -> set[str]:
    """The bosses the notes place in a zone."""
    act = content.act(zone_id) or {}
    placed = [*(act.get("sideBosses") or []), *([act["actBoss"]] if isinstance(act.get("actBoss"), dict) else [])]
    names = {boss["name"] for boss in placed if boss.get("zone") and content.canonical(boss["zone"]) == zone_id}
    return names | set((content.zone(zone_id) or {}).get("bosses") or [])


def boss_arrivals(
    tracker: Tracker, content: Content, run_id: int, visits: list[Any] | None = None, seen: dict[str, dict[str, Any]] | None = None
) -> dict[str, dict[str, dict[str, Any]]]:
    """How long one run took to get to each boss: per zone and boss, the seconds played in that zone
    (every visit to it, as in run_splits) until the boss first spoke, and when that was (at). whole is
    false when the run was started by hand in that zone, so the time is not of the way from its entrance.

    Only bosses that speak have one. A boss heard outside its own zone (the same one in a map) does not count."""
    out: dict[str, dict[str, dict[str, float]]] = {}
    visits = visits if visits is not None else tracker.visits(run_id)
    for name, row in (seen if seen is not None else tracker.bosses_seen(run_id)).items():
        heard = row.get("heard")
        if heard is None:
            continue
        visit = next((v for v in reversed(visits) if v["entered"] <= heard and (v["left"] is None or heard <= v["left"])), None)
        if visit is None:
            continue
        zone_id = content.canonical(visit["area"])
        if name not in zone_boss_names(content, zone_id):
            continue
        before = [v for v in visits if v["entered"] < visit["entered"] and content.canonical(v["area"]) == zone_id]
        out.setdefault(zone_id, {})[name] = {
            "seconds": sum(visit_seconds(v, heard) for v in before) + heard - visit["entered"],
            "at": heard,
            "whole": (before or [visit])[0]["reason"] != "manual-start",
        }
    return out


def boss_records(tracker: Tracker, content: Content, run: Any) -> dict[str, dict[str, float]]:
    """Per zone and boss, the least time another run took to get there (the same base class preferred,
    as sum_of_best). Kept until earlier runs change."""
    base = build_plan_view.base_class(run["class"])

    def compute() -> dict[str, dict[str, float]]:
        rows = [row for row in tracker.db.execute("select id, class from runs").fetchall() if row["id"] != run["id"]]
        out: dict[str, dict[str, float]] = {}
        # Other classes first, so a time of the same class replaces theirs, boss by boss.
        for same in (False, True):
            fastest: dict[tuple[str, str], float] = {}
            for row in rows:
                if (bool(base) and build_plan_view.base_class(row["class"]) == base) != same:
                    continue
                for zone_id, bosses in boss_arrivals(tracker, content, row["id"]).items():
                    for name, arrival in bosses.items():
                        if not arrival["whole"]:
                            continue
                        fastest[zone_id, name] = min(fastest.get((zone_id, name), arrival["seconds"]), arrival["seconds"])
            for (zone_id, name), seconds in fastest.items():
                out.setdefault(zone_id, {})[name] = seconds
        return out

    return _history(tracker, ("bosses", run["id"], base), compute)


def zone_bosses(tracker: Tracker, content: Content, run: Any, area: str, visits: list[Any], seen: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """The current zone's bosses with a time, the one usually reached first leading: this run's time to
    get there (seconds, None until it has), when it did (at), the best of the other runs (best), and when
    the log showed it beaten (defeated). A boss beaten without a word before has no time to it."""
    zone_id = content.canonical(area)
    mine = boss_arrivals(tracker, content, run["id"], visits, seen).get(zone_id) or {}
    best = boss_records(tracker, content, run).get(zone_id) or {}
    beaten = {name: seen[name]["confirmed"] for name in zone_boss_names(content, zone_id) if name in content.defeat_names and (seen.get(name) or {}).get("confirmed")}
    out = [
        {"name": name, "seconds": (mine.get(name) or {}).get("seconds"), "at": (mine.get(name) or {}).get("at"), "best": best.get(name), "defeated": beaten.get(name)}
        for name in {**best, **mine, **beaten}
    ]
    return sorted(out, key=lambda boss: next((time_ for time_ in (boss["best"], boss["seconds"]) if time_ is not None), float("inf")))


def zone_split(content: Content, area: str | None, mine: dict[str, Any], best: dict[str, Any], records: dict[str, float]) -> dict[str, Any] | None:
    """One zone's time in this run against the baseline's and the record, on the act's route or not."""
    key = content.canonical(area) if area else ""
    if key not in mine:
        return None
    return {"name": content.short_name(key), "seconds": mine[key]["seconds"], "best": (best.get(key) or {}).get("seconds") or None, "record": records.get(key)}


# The live page


# Step kinds that count as done once a later step is done. Not a drop: walking out of the zone says
# nothing about whether the item dropped (the Chapel Key is not needed to leave the prison).
IMPLIED_KINDS = {None, "quest", "boss"}


def drop_done(content: Content, drop: dict[str, Any], seen: dict[str, Any], reached: set[str]) -> bool:
    """Whether the log shows a drop objective's item was found (content DROP_DONE_KEYS): the upgrade
    it is for collected or confirmed, the boss it opens heard or confirmed, or the zone it leads to
    entered. The pickup itself is never in the log."""
    when = drop.get("doneWhen") or {}
    if when.get("upgrade"):
        boss = content.side_boss(when["upgrade"]) or {}
        if boss_progress(boss, seen.get(when["upgrade"])) in ("confirmed", "collected"):
            return True
    if when.get("boss") and boss_done(content, when["boss"], seen):
        return True
    return bool(when.get("zone")) and content.canonical(when["zone"]) in reached


def route_steps(
    tracker: Tracker, content: Content, zone: dict[str, Any], run_id: int | None, visits: list[Any] | None = None, seen: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """The zone's ordered steps with progress.

    A step is text, or a mapping with text, at (a compass point on the layout sketch), kind, zone
    (the zone the step leads into), doneWhen (what in the log shows it done, content STEP_DONE_KEYS) and
    optionally id. Its id is the content's id or its position.
    A step with a zone is done automatically once this run has entered that zone after first
    entering this one (aliases count as the same zone). A waypoint step is done once the run has
    come into this zone straight from a town, which takes its waypoint (or a portal, which the log
    cannot tell apart). A step marked by hand, done or not done, keeps that state whatever the log says.

    Which open step is the current one is zone_goal's to say.
    """
    zone_id = zone.get("id")
    reached: dict[str, float] = {}
    entries: list[tuple[str, Any]] = []
    crossings: list[tuple[str, float]] = []  # the zones entered straight from this one
    from_town = False
    marks: dict[str, bool] = {}
    legacy = 0
    if run_id is not None and zone_id:
        visits = visits if visits is not None else tracker.visits(run_id)
        seen = seen if seen is not None else seen_with_rewards(tracker, content, run_id, visits)
        entries = [(content.canonical(v["area"]), v) for v in visits if v["reason"] != "resume"]
        first = next((v["entered"] for area, v in entries if area == zone_id), None)
        for area, visit in entries:
            if first is not None and visit["entered"] > first:
                reached.setdefault(area, visit["entered"])
        crossings = [(area, visit["entered"]) for (before, _visit), (area, visit) in zip(entries, entries[1:]) if before == zone_id]
        from_town = any(area == zone_id and is_town(before["area"]) for (_area, before), (area, _visit) in zip(entries, entries[1:]))
        marks = tracker.step_marks(run_id, zone_id)
        legacy = int(tracker._meta(f"steps:{run_id}:{zone_id}") or 0)  # "first N done", from before per-step marks
    seen = seen or {}
    steps = []
    # When the last of the steps before that the log can confirm was done; None while it is not. A way back
    # to town counts only after that one. It is the last alone, so no step that is done later can move it.
    after: float | None = 0.0
    for index, raw in enumerate(zone.get("steps") or []):
        step = {"text": raw} if isinstance(raw, str) else dict(raw)
        key = str(step.get("id", index))
        target = content.canonical(step["zone"]) if step.get("zone") else None
        when = step.get("doneWhen") or {}
        at = reached.get(target) if target and target != zone_id else None
        if when.get("boss") in content.defeat_names:
            at = boss_done(content, when["boss"], seen)
        elif when.get("upgrade"):
            names = when["upgrade"] if isinstance(when["upgrade"], list) else [when["upgrade"]]
            times = [(seen.get(name) or {}).get("collected") or (seen.get(name) or {}).get("confirmed") for name in names]
            at = max(times) if all(times) else None
        elif when.get("zone"):
            since = after
            for need in step.get("after") or []:
                if since is None:
                    break
                if need.get("boss"):
                    met = boss_done(content, need["boss"], seen)
                    since = max(since, met) if met is not None else None
                else:
                    since = next((v["entered"] for area, v in entries if area == content.canonical(need["zone"]) and v["entered"] > since), None)
            if since is not None:
                at = next((entered for area, entered in crossings if area == content.canonical(when["zone"]) and entered > since), None)
            if at is None and step.get("opens"):
                # Nobody gets there without the step, whatever lines the log is missing.
                at = reached.get(content.canonical(step["opens"]))
        auto = at is not None or (step.get("kind") == "waypoint" and from_town)
        if isinstance(step.get("drop"), dict) and run_id is not None:
            # A drop objective is done once the log shows what the item opened (drop_done).
            auto = auto or drop_done(content, step["drop"], seen, set(reached))
        mark = marks.get(key)
        done = mark if mark is not None else (auto or index < legacy)
        if step.get("kind") == "boss" or when or (target and step.get("kind") != "skip"):
            # A boss only heard was beaten if the run goes on from here as after a win.
            heard = boss_done(content, when["boss"], seen) if when.get("boss") and not done else None
            step["met"] = heard is not None
            after = (at if at is not None else 0.0) if done else heard
        steps.append({**step, "index": index, "id": key, "status": "done" if done else "todo", "auto": auto, "marked": mark})
    furthest = max((step["index"] for step in steps if step["status"] == "done"), default=-1)
    # A story step done means the story steps before it were done too: the zone's quest and boss
    # steps (and plain directions) happen in order. Side content (waypoints, side bosses, loot,
    # skip advice, side zones) and steps marked optional can be passed by, so they are not implied;
    # neither is a reward the log announces, or a step the player unticked by hand.
    for step in steps:
        if (
            step["index"] < furthest
            and step["status"] == "todo"
            and step["marked"] is None
            and step.get("kind") in IMPLIED_KINDS
            and not step.get("zone")
            and not step.get("optional")
            and not (step.get("doneWhen") or {}).get("upgrade")
        ):
            step["status"], step["implied"] = "done", True
    for step in steps:
        gate = (step.get("drop") or {}).get("doneWhen") or {}
        if step["status"] == "todo" and step["marked"] is None and isinstance(gate.get("step"), int):
            # Only a step really done (by the log or a tap) counts, not one implied by leaving.
            if any(other["index"] == gate["step"] and other["status"] == "done" and not other.get("implied") for other in steps):
                step["status"], step["auto"] = "done", True
    return steps


def boss_done(content: Content, name: str, seen: dict[str, Any]) -> float | None:
    """When a boss counts as beaten: the line that proves it where the notes have one, else when it first
    spoke, as boss_status does. None while the player says it is not."""
    row = seen.get(name) or {}
    if row.get("confirmed") == 0:
        return None
    return row.get("confirmed") or row.get("collected") or (None if name in content.defeat_names else row.get("first_seen"))


def zone_goal(
    content: Content, zone: dict[str, Any], steps: list[dict[str, Any]], exits: dict[str, Any] | None, following: dict[str, Any] | None = None, link: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    """The one instruction for this visit to a campaign zone: the next step the log can confirm, since the
    player never ticks one off and the page has to move on by itself. Those are a boss, a permanent reward,
    an item to kill for (until the zone's boss is met), and the way out to a named zone or
    town. The hints between them ("Follow a wall toward the far side") never lead; the step list has them.

    In route order, except: an item to take here for a permanent reward comes before the way out, though
    the log only ever confirms it when it is handed in; an item to kill for comes first, since it drops anywhere in the zone; what was
    passed by (a reward before a boss beaten since, a side cave before a way out taken since) comes last;
    a way out that another zone or a boss has still to open waits. With no such step the zone's objective
    leads, and with all of them done the next zone on the route (following).

    Returns text, at (its compass point), step (its index, None without one) and note: one thing to know
    beside it, or None. None for a zone the notes say nothing about."""
    if not zone.get("id"):
        return None
    locked = {item["zone"] for item in (exits or {}).get("items") or [] if item["locked"]}

    def fight(step: dict[str, Any]) -> bool:
        return step.get("kind") == "boss" or bool({"boss", "upgrade"} & set(step.get("doneWhen") or {}))

    def waits(step: dict[str, Any]) -> bool:
        gate = step.get("opensAfter") or {}
        return bool(gate.get("zone") or gate.get("boss")) and content.canonical(step["zone"]) in locked

    milestones = [step for step in steps if not step.get("optional") and (fight(step) or step.get("zone") or step.get("doneWhen") or step.get("drop"))]
    route = {content.canonical(zone_id) for zone_id in (content.act(zone["id"]) or {}).get("route") or []}
    fought = max((step["index"] for step in milestones if step["status"] == "done" and fight(step)), default=-1)
    left = max((step["index"] for step in milestones if step["status"] == "done" and step.get("zone")), default=-1)
    ahead, passed = [], []
    for step in milestones:
        if step["status"] == "done" or waits(step):
            continue
        if step.get("drop"):
            behind = fought >= 0 or any(other.get("met") for other in milestones)
        elif fight(step):
            behind = step["index"] < fought
        else:
            behind = bool(step.get("zone")) and step["index"] < left and content.canonical(step["zone"]) not in route
        (passed if behind else ahead).append(step)
    ahead.sort(key=lambda step: not step.get("drop"))
    queue = ahead or [step for step in passed if fight(step)]
    if link and link["when"] == "now" and link.get("pickup") and (not queue or queue[0].get("zone")):
        # An item to take here for a permanent reward (the lute in Una's hut). The log never says it was
        # taken, only that it was handed in, so it leads all the same, with the way on beside it: the way
        # on alone would lead past the reward.
        own = next((step for step in steps if step["text"] == link["do"]), {})
        then = f"Then: go to {content.zone_name(queue[0]['zone'])}" if queue else None
        return {"text": link["do"], "at": own.get("at"), "step": own.get("index"), "note": then}
    if not queue:
        if not milestones:
            return {"text": zone["objective"], "at": None, "step": None, "note": None} if zone.get("objective") else None
        town = (content.act(zone["id"]) or {}).get("townName")
        text = f"Go to {following['name']}" if following else f"Portal to {town}" if town else "Push on"
        return {"text": text, "at": None, "step": None, "note": None}
    step = queue[0]
    note = None
    when = step.get("doneWhen") or {}
    unsure = bool(step.get("drop")) or (fight(step) and not when.get("upgrade") and when.get("boss") not in content.defeat_names)
    if unsure and len(queue) > 1:
        # The log has no word for the end of this one, so what follows it stands beside it.
        note = f"Then: {queue[1]['text'][0].lower()}{queue[1]['text'][1:]}"
    elif drop := next((other["drop"] for other in passed if other.get("drop")), None):
        note = f"If it has not dropped: {drop['item']}"
    elif link and link["when"] == "now" and link["do"].lower() not in step["text"].lower() and not (link.get("detect") and link["detect"] == step.get("doneWhen")):
        note = link["do"]
    return {"text": step["text"], "at": step.get("at"), "step": step["index"], "note": note}


def open_drop(steps: list[dict[str, Any]], goal: dict[str, Any] | None) -> dict[str, Any] | None:
    """The item to kill for while it is the zone's goal, for the glance and the takeover: {item, from,
    neededFor, count, step (its id), words (the route's own: "Kill monsters until the Chapel Key
    drops")}. None otherwise."""
    step = next((step for step in steps if goal and step["index"] == goal["step"] and step.get("drop")), None)
    if step is None:
        return None
    drop = step["drop"]
    return {**{key: drop.get(key) for key in ("item", "from", "neededFor", "count")}, "step": step["id"], "words": step["text"]}


POI_SHORT = 40


def poi_short(poi: dict[str, Any]) -> str | None:
    """A point of interest's note in at most POI_SHORT characters for the sketch's corner legend:
    the content's own short form, else the note's first clause, else the note cut at a word."""
    if poi.get("short"):
        return str(poi["short"])[:POI_SHORT]
    note = str(poi.get("note") or "").strip()
    if not note:
        return None
    first = note.split(";", 1)[0].strip()
    if len(first) <= POI_SHORT:
        return first
    cut = first[: POI_SHORT - 1].rsplit(" ", 1)[0].rstrip(",")
    return cut + "…"


def with_poi_shorts(layout: dict[str, Any] | None) -> dict[str, Any] | None:
    if not layout or not layout.get("pois"):
        return layout
    return {**layout, "pois": [{**poi, "short": poi_short(poi)} for poi in layout["pois"]]}


def _area_name(tracker: Tracker, content: Content, area: str | None) -> str | None:
    """A readable name for any area: the content's (towns included), else the one the game's
    loading screen showed, else the id."""
    if not area:
        return area
    name = content.zone_name(area)
    return tracker.area_name(area) or area if name == area else name


def _boss_named(text: str, boss: dict[str, Any]) -> bool:
    """Whether a step's text is about a side boss: its full name, or the part before a comma or
    "(" ("Ervig, the Rotted Druid" is named as "Ervig")."""
    name = str(boss.get("name") or "")
    short = re.split(r",| \(", name)[0].strip()
    return bool(name) and (name in text or (len(short) >= 4 and re.search(rf"\b{re.escape(short)}\b", text) is not None))


def with_side_rewards(steps: list[dict[str, Any]], act_doc: dict[str, Any]) -> list[dict[str, Any]]:
    """The steps the page shows. A step about a side boss carries its reward ("+10% cold res"),
    so the bonus is visible where the work is. Side content worth nothing lasting is
    left out: advice to skip something, and steps about a side objective whose verdict is skip and
    that gives no uncut gem."""
    bosses = act_doc.get("sideBosses") or []
    out = []
    for step in steps:
        boss = next((boss for boss in bosses if _boss_named(str(step.get("text") or ""), boss)), None)
        worthless = boss is not None and step.get("kind") in ("sideboss", "loot", "quest", None) and boss.get("verdict") == "skip" and not boss.get("gems")
        if step.get("kind") == "skip" or worthless:
            continue
        if boss is not None and step.get("kind") in ("sideboss", "loot", "quest", None):
            # The upgrade's few words when it has them ("+2 passives"), else the reward text.
            step = {**step, "reward": boss.get("upgrade") or boss.get("reward"), "rewardVerdict": boss.get("verdict")}
        out.append(step)
    return out


def zone_exits(
    content: Content, zone: dict[str, Any], visits: list[Any], steps: list[dict[str, Any]] | None = None, seen: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    """The zone's ways out that the notes name (steps that lead into another zone), and which of them
    this run has found: a way out is found once the run has entered the zone it leads to. Optional
    ones (a side zone the notes say to skip, unless its boss gives an uncut gem) are listed but not
    counted. unsure marks a way out
    whose place the notes rate low. None when the notes name no way out.

    A way out that opens only later (the step's opensAfter: {text, step, boss, zone}) is locked until the
    run has entered it, the step at that index is done (steps: this zone's route_steps), the boss was
    heard or confirmed (seen), or the zone the key comes from was entered; a locked one is listed with
    what opens it and not counted."""
    zone_id = zone.get("id")
    entered = {content.canonical(visit["area"]) for visit in visits}
    done_steps = {step.get("index") for step in steps or [] if step.get("status") == "done"}
    items: dict[str, dict[str, Any]] = {}
    for raw in zone.get("steps") or []:
        if not isinstance(raw, dict) or not raw.get("zone"):
            continue
        target = content.canonical(raw["zone"])
        if target == zone_id or not content.zone(target) or target in items:
            continue  # a town is not an exit to discover
        # A side zone with an uncut gem from its boss is worth entering on a campaign run, so its way in is
        # counted like any other, unless the step itself is optional (Mud Burrow).
        gems = any(boss.get("gems") and content.canonical(boss.get("zone") or "") == target for boss in (content.act(target) or {}).get("sideBosses") or [])
        optional = bool(raw.get("optional")) or not gems and (raw.get("kind") == "skip" or (content.zone(target) or {}).get("route") == "skip")
        gate = raw.get("opensAfter") if isinstance(raw.get("opensAfter"), dict) else None
        opened = gate is None or target in entered or gate.get("step") in done_steps or (bool(gate.get("zone")) and content.canonical(gate["zone"]) in entered)
        if gate is not None and gate.get("boss") and not opened:
            opened = boss_done(content, gate["boss"], seen or {}) is not None
        items[target] = {
            "zone": target,
            "name": content.zone_name(target),
            "found": target in entered,
            "optional": optional,
            "unsure": raw.get("atConfidence") == "low",
            "locked": not opened,
            "opensAfter": gate.get("text") if gate else None,
        }
    if not items:
        return None
    needed = [item for item in items.values() if not item["optional"] and not item["locked"]]
    return {
        "found": sum(1 for item in needed if item["found"]),
        "total": len(needed),
        "locked": sum(1 for item in items.values() if item["locked"] and not item["optional"]),
        "items": sorted(items.values(), key=lambda item: (item["optional"], item["locked"])),
    }


def add_zone_names(steps: list[dict[str, Any]], content: Content) -> list[dict[str, Any]]:
    for step in steps:
        if step.get("zone"):
            step["zoneName"] = content.zone_name(step["zone"]) if content.zone(step["zone"]) else "town"
    return steps


def route_position(content: Content, area: str) -> dict[str, int] | None:
    """Where this zone sits on its act's route: zone 6 of 14."""
    act = content.act(area)
    zone = content.zone(area)
    if not act or not zone:
        return None
    route = list(dict.fromkeys(act.get("route") or []))
    if zone["id"] not in route:
        return None
    return {"index": route.index(zone["id"]) + 1, "count": len(route)}


def boss_progress(boss: dict[str, Any], row: dict[str, Any] | None) -> str:
    """open, encountered (its lines were in the log), confirmed or collected (both by the player).
    Side bosses the log cannot see (detect: manual) are never just encountered."""
    status = row["status"] if row else "open"
    if status == "confirmed" and boss.get("detect") == "manual" and not row.get("confirmed"):
        return "open"  # heard in the log only: an altar or quest needs the player's word
    return status


_ASCENDANCY_NODE = re.compile(r"^ascendancy", re.IGNORECASE)
JUST_LEFT_SECONDS = 120  # a reward this soon after entering a zone may belong to the zone just left
TOGETHER_SECONDS = 10  # lines announced this soon after a matched reward, in the same zone, come with it


def reward_matches(content: Content, rewards: list[dict[str, Any]], visits: list[Any]) -> dict[str, dict[str, Any]]:
    """Which permanent upgrade each announced reward is, by kind (content.upgrade_kind): {upgrade
    name: reward row with how it was matched}.

    In time order, each reward goes to an upgrade not matched yet: first one of its kind in the
    zone it came in, or in the zone just left when it came within JUST_LEFT_SECONDS of entering
    the next one (how: zone); then a choice of buffs (kind boon) there; then, in the act of that
    zone, the one of its kind whose zone the run entered last before the reward (how: act), such as
    a quest item handed in in town. Weapon set points come with the passive points and match nothing.

    A choice upgrade (content options) is matched by its options' words instead, in its zone or its
    act, and the row says which option was picked (choice, choiceLabel). A pick given up (a "has lost"
    line) leaves the choice open until the next pick; the upgrade stays collected. A line that matches
    nothing within TOGETHER_SECONDS of a matched reward in the same zone goes with it (with). A reward
    of kind other that matches nothing is listed under UNRECOGNISED ({rewards: [...]})."""
    upgrades = [(act, boss) for act in content.acts for boss in act.get("sideBosses") or [] if boss.get("upgrade")]
    out: dict[str, dict[str, Any]] = {}
    last: dict[str, Any] | None = None  # the reward matched last, for the lines that come with it

    def zone_of(boss: dict[str, Any]) -> str:
        return content.canonical(boss.get("zone") or "")

    for reward in rewards:
        if reward["kind"] == "weaponSet":
            continue
        when = reward["time"]
        before = [visit for visit in visits if visit["entered"] <= when]
        here = content.canonical(reward["area"] or (before[-1]["area"] if before else ""))
        recent = [here]
        if len(before) >= 2 and when - before[-1]["entered"] <= JUST_LEFT_SECONDS:
            recent.append(content.canonical(before[-2]["area"]))
        act_doc = content.act(here) or {}
        text = str(reward.get("text") or "")
        # A choice upgrade's options, in this zone or this act: (boss, option), this zone first.
        picks = [(boss, option) for act, boss in upgrades if (option := option_for(boss, text)) and (zone_of(boss) in recent or act is act_doc)]
        picks.sort(key=lambda pair: zone_of(pair[0]) not in recent)
        if reward.get("lost"):
            # A pick given up (swapped at the altar): the upgrade stays collected, its choice is open
            # until the next "has received" line says what replaced it.
            for boss, option in picks:
                row = out.get(boss["name"])
                if row is not None and row.get("choice") == option["id"]:
                    out[boss["name"]] = {**row, "choice": None, "changed": True}
                    break
            continue
        found, how, choice = None, "zone", None
        # The same pick again (Rakiata's three lines), a pick that replaces one given up, then a
        # choice upgrade not matched yet.
        for wanted in (
            lambda boss, option: (out.get(boss["name"]) or {}).get("choice") == option["id"],
            lambda boss, option: boss["name"] in out and (out.get(boss["name"]) or {}).get("choice") is None,
            lambda boss, option: boss["name"] not in out,
        ):
            pair = next(((boss, option) for boss, option in picks if wanted(boss, option)), None)
            if pair is not None:
                found, choice = pair[0], pair[1]
                how = "zone" if zone_of(found) in recent else "act"
                break
        if found is not None and choice is not None and found["name"] in out:
            previous = out[found["name"]]
            out[found["name"]] = {**previous, "choice": choice["id"], "choiceLabel": choice["label"]}
            last = out[found["name"]]
            continue
        # Otherwise by kind, among the upgrades that are not a choice (a choice is matched by its
        # options' words alone).
        free = [(act, boss) for act, boss in upgrades if boss["name"] not in out and not boss.get("options")]
        if found is None:
            for kinds in ((reward["kind"],), ("boon",)):
                found = next((boss for _act, boss in free if upgrade_kind(boss) in kinds and zone_of(boss) in recent), None)
                if found:
                    break
        if found is None:
            same = [boss for act, boss in free if act is act_doc and upgrade_kind(boss) == reward["kind"]]
            entered = {content.canonical(visit["area"]): visit["entered"] for visit in before}
            if same:
                found, how = max(same, key=lambda boss: entered.get(zone_of(boss), -1.0)), "act"
        if found is not None:
            out[found["name"]] = {**reward, "how": how, **({"choice": choice["id"], "choiceLabel": choice["label"]} if choice else {})}
            last = out[found["name"]]
        elif last is not None and when - last["time"] <= TOGETHER_SECONDS and reward.get("area") == last.get("area"):
            # A line announced with the reward just matched (the "+1 Charm Slot" of the Relic Altar)
            # belongs to it, not to some other upgrade.
            last.setdefault("with", []).append(text)
        elif reward["kind"] == "other":
            out.setdefault(UNRECOGNISED, {"rewards": []})["rewards"].append(reward)
    return out


# The key under which reward_matches lists the rewards it could not place and does not recognise.
UNRECOGNISED = ""


def seen_with_rewards(tracker: Tracker, content: Content, run_id: int, visits: list[Any] | None = None) -> dict[str, dict[str, Any]]:
    """The run's side boss rows (tracker.bosses_seen) with the upgrades the log announced as
    collected (detected: the reward's time). The player's word that one is not done wins."""
    seen = tracker.bosses_seen(run_id)
    matches = reward_matches(content, tracker.rewards(run_id), visits if visits is not None else tracker.visits(run_id))
    for name, reward in matches.items():
        if name == UNRECOGNISED:
            continue
        row = seen.get(name)
        choice = {"choice": reward.get("choice"), "choiceLabel": reward.get("choiceLabel") if reward.get("choice") else None}
        if row is not None and row.get("confirmed") == 0:
            continue
        base = dict(row) if row else {"run_id": run_id, "name": name, "area": reward["area"], "first_seen": None, "confirmed": None, "collected": None}
        seen[name] = {**base, "collected": base.get("collected") or reward["time"], "detected": reward["time"], "status": "collected", **choice}
    return seen


def unrecognised_rewards(tracker: Tracker, content: Content, run_id: int, visits: list[Any] | None = None) -> list[dict[str, Any]]:
    """Rewards the log announced for the run that the companion neither recognises nor could match to
    an upgrade (a reward a later patch added): {text, area, zoneName, time}, so nothing is dropped
    without a word."""
    matches = reward_matches(content, tracker.rewards(run_id), visits if visits is not None else tracker.visits(run_id))
    return [
        {"text": row["text"], "area": row["area"], "zoneName": content.zone_name(row["area"]) if row["area"] else None, "time": row["time"]}
        for row in (matches.get(UNRECOGNISED) or {}).get("rewards") or []
    ]


def passive_points(tracker: Tracker, content: Content, run: Any, seen: dict[str, Any]) -> dict[str, Any]:
    """Points earned (one per level after the first, plus quest rewards) against points allocated,
    for the shared tree, with the weapon set points as a separate pool under weaponSet.

    An estimate. Quest rewards count for side bosses the player confirmed (a quest reward of passive
    points gives as many shared points as weapon set points, see content.quest_points). The points of a boss only
    heard in the log, and of an open one in an act the run has left behind (an altar or a quest
    item the log cannot see, most often), are listed as unconfirmed. They are counted (as assumed)
    only as far as the log's allocations need them: a character cannot have spent points it does
    not have. Ascendancy nodes cost no passive points. The log does not say which
    weapon set a node went into, so a node the exported build plan takes in one weapon set only is
    counted in that set, a node allocated twice is counted in both sets (a shared node can be taken
    only once), and every other node is a shared one. Unspent is never negative: a shortfall the
    estimate cannot explain is reported as overspent instead.

    When the log announced quest points for the run ("You have received 2 Passive Skill Points.",
    and the same for weapon set points), those messages are the count instead (source "log"), and
    nothing is unconfirmed or assumed. The log still does not say which weapon set a node went
    into: shared nodes beyond the shared points are then counted in the weapon sets, as far as
    their points reach (inferredWeaponSet), since a character cannot spend points it does not have.
    """
    level = run["level"] or 1
    here = content.act(tracker.area) or {}
    announced = [row for row in tracker.rewards(run["id"]) if row["kind"] in ("passives", "weaponSet")]
    from_quests = unconfirmed = weapon_quests = weapon_unconfirmed = 0
    for act in content.acts if not announced else []:
        behind = isinstance(here.get("act"), int) and isinstance(act.get("act"), int) and act["act"] < here["act"]
        for boss in act.get("sideBosses") or []:
            progress = boss_progress(boss, seen.get(boss.get("name")))
            points, weapon = quest_points(boss)
            if progress in ("confirmed", "collected"):
                from_quests += points
                weapon_quests += weapon
            elif progress == "encountered" or behind:
                unconfirmed += points
                weapon_unconfirmed += weapon
    sets, ascendancy = build_plan_view.node_sets(build_plan_view.load(), level)
    shared, per_set = 0, [0, 0]
    for node, count in tracker.passive_counts(run["id"]).items():
        if node in ascendancy or _ASCENDANCY_NODE.match(node):
            continue
        if count >= 2:
            per_set[0] += 1
            per_set[1] += 1
        elif node in sets:
            per_set[sets[node] - 1] += 1
        else:
            shared += 1
    inferred = 0
    if announced:
        from_quests = sum(row["amount"] or 0 for row in announced if row["kind"] == "passives")
        weapon_quests = sum(row["amount"] or 0 for row in announced if row["kind"] == "weaponSet")
        overflow = max(shared - max(level - 1, 0) - from_quests, 0)
        while overflow and min(per_set) < weapon_quests:
            per_set[per_set.index(min(per_set))] += 1
            overflow, shared, inferred = overflow - 1, shared - 1, inferred + 1
    earned = max(level - 1, 0) + from_quests
    assumed = min(unconfirmed, max(shared - earned, 0))
    weapon_spent = max(per_set)
    weapon_assumed = min(weapon_unconfirmed, max(weapon_spent - weapon_quests, 0))
    return {
        "earned": earned,
        "spent": shared,
        "unspent": max(earned + assumed - shared, 0),
        "estimate": not announced,
        "source": "log" if announced else "estimate",
        "inferredWeaponSet": inferred,
        "unconfirmed": unconfirmed,
        "assumed": assumed,
        "overspent": max(shared - earned - assumed, 0),
        "weaponSet": {
            "earned": weapon_quests,
            "spent": weapon_spent,
            "perSet": per_set,
            "unspent": max(weapon_quests + weapon_assumed - weapon_spent, 0),
            "unconfirmed": weapon_unconfirmed,
            "assumed": weapon_assumed,
        },
    }


def versus_best(content: Content, mine: dict[str, dict[str, float]], best: dict[str, dict[str, float]], area: str) -> dict[str, Any]:
    """How this run compares with the baseline run: in this zone, and at the moment of entering it."""
    here = content.canonical(area) if area else ""
    own, other = mine.get(here), best.get(here)
    at_entry = own["atEntry"] if own else None
    best_entry = other["atEntry"] if other else None
    return {
        "zoneBest": other["seconds"] if other and other["seconds"] > 0 else None,
        "atEntry": at_entry,
        "bestAtEntry": best_entry,
        "entryDelta": None if at_entry is None or best_entry is None else at_entry - best_entry,
    }


def _afk_by_zone(content: Content, pieces: list[dict[str, Any]]) -> dict[str, float]:
    out: dict[str, float] = {}
    for piece in pieces:
        key = content.canonical(piece["area"])
        out[key] = out.get(key, 0.0) + piece["seconds"]
    return out


def act_splits(
    content: Content,
    area: str,
    mine: dict[str, dict[str, float]],
    baseline: int | None,
    best: dict[str, dict[str, float]],
    pieces: list[dict[str, Any]],
    records: dict[str, float] | None = None,
    played: set[str] | None = None,
) -> dict[str, Any] | None:
    """The current act's route as splits for the delta bar: per zone this run's time so far, the
    baseline run's time there, and both runs' played time on first entering it. The page adds the
    seconds since this state to the current zone and works out the live delta itself.

    In an act whose islands are played in any order the zones come in the order the run is playing
    them (Content.act_route), and with played (played_zones) a zone only visited briefly stays to do,
    so the projection still counts it; anyOrder marks the islands still to do, shown as a group."""
    act_doc = content.act(area) or {}
    here = content.canonical(area)
    route = list(dict.fromkeys(content.canonical(zone_id) for zone_id in content.act_route(act_doc, played, here)))
    if not route:
        return None
    afk = _afk_by_zone(content, pieces)
    grouped = {zone_id for leg in content.legs(act_doc) for zone_id in leg}
    zones = []
    for zone_id in route:
        own, other = mine.get(zone_id), best.get(zone_id) or {}
        done = bool(own) and (played is None or not act_doc.get("anyOrder") or zone_id in played)
        status = "current" if zone_id == here else "done" if done else "todo"
        zones.append(
            {
                "area": zone_id,
                "name": content.zone_name(zone_id),
                "shortName": content.short_name(zone_id),
                "status": status,
                "seconds": own["seconds"] if own else None,
                "afkSeconds": afk.get(zone_id, 0.0),
                "atEntry": own["atEntry"] if own and status != "todo" else None,
                "anyOrder": zone_id in grouped and status == "todo",
                "best": other.get("seconds") or None,
                "bestAtEntry": other.get("atEntry"),
                # The fastest time over the other runs (zone_records): beating it is a personal best.
                "record": (records or {}).get(zone_id),
            }
        )
    return {
        "act": act_doc.get("title") or act_of(area),
        "current": here if here in route else None,
        "baselineRun": baseline,
        "hasBest": any(zone["best"] is not None for zone in zones),
        "zones": zones,
    }


# The projected finish assumes the rest goes this much slower than the baseline run (1.2: 20% worse).
# The default of companion.projection_factor in the settings.
PROJECTION_FACTOR = 1.2


def project_act(zones: list[dict[str, Any]], elapsed: float, factor: float = PROJECTION_FACTOR) -> dict[str, Any]:
    """A projected act time from the act's splits (act_splits zones): the time played in the act so
    far plus what the baseline run took for the zones still ahead, times factor. The current zone
    counts with what is left of the baseline's time there. A zone the baseline has no time for uses
    the fastest time over the other runs (record) and is listed under fallback; a zone with neither
    is left out and listed under unknown. pace is the same projection at this run's own pace: its
    ratio to the baseline over the zones it finished (None before any)."""
    done_own = done_best = 0.0
    for zone in zones:
        if zone["status"] == "done" and zone.get("best") and zone.get("seconds"):
            done_own += zone["seconds"]
            done_best += zone["best"]
    ratio = done_own / done_best if done_best else None
    remaining = 0.0
    fallback: list[str] = []
    unknown: list[str] = []
    for zone in zones:
        if zone["status"] == "done":
            continue
        target = zone.get("best") or zone.get("record")
        if not zone.get("best"):
            (fallback if target else unknown).append(zone["area"])
        if not target:
            continue
        remaining += max(target - (zone.get("seconds") or 0), 0) if zone["status"] == "current" else target
    return {
        "eta": elapsed + remaining * factor,
        "pace": elapsed + remaining * ratio if ratio else None,
        "remaining": remaining,
        "ratio": ratio,
        "fallback": fallback,
        "unknown": unknown,
    }


def projection(
    tracker: Tracker, content: Content, run: Any, area: str, splits: dict[str, Any] | None, act_elapsed: float | None, run_elapsed: float, records: dict[str, float]
) -> dict[str, Any] | None:
    """Projected finish of the current act and of the run (see project_act): later acts count with
    their baseline run's act time times the factor, or the sum of the records over their route when
    no run finished them (partial says so; an act with neither is left out and counted in missing).
    baseline is the baseline's own total for comparison: the act's baseline time, and for the run
    the baselines of every act added up (None when an act has none)."""
    if not splits or act_elapsed is None:
        return None
    factor = settings.get("companion.projection_factor")
    here = content.act(area) or {}
    act = project_act(splits["zones"], act_elapsed, factor)
    act_key = act_of(area)
    act["baseline"] = choose_baseline(tracker, content, run["id"], act_key)["seconds"]
    later = later_pace = 0.0
    partial, missing = bool(act["fallback"] or act["unknown"]), 0
    baselines: list[float | None] = []
    fallback_acts: list[str] = []
    for doc in content.acts:
        zones = list((doc.get("zones") or {}).keys())
        key = act_of(zones[0]) if zones else None
        # Acts without a route (the interludes) are not on the way through the campaign.
        if key is None or not doc.get("route"):
            continue
        seconds = choose_baseline(tracker, content, run["id"], key)["seconds"]
        baselines.append(seconds)
        if not (isinstance(doc.get("act"), int) and isinstance(here.get("act"), int) and doc["act"] > here["act"]):
            continue
        if seconds is None:
            seconds = sum(records.get(zone_id, 0) for zone_id in dict.fromkeys(doc.get("route") or [])) or None
            partial = True
            if seconds is not None:
                fallback_acts.append(doc.get("title") or key)
        if seconds is None:
            missing += 1
            continue
        later += seconds
        later_pace += seconds * (act["ratio"] or 1)
    run_total = None if any(seconds is None for seconds in baselines) else sum(seconds for seconds in baselines if seconds)
    before = run_elapsed - act_elapsed
    return {
        "factor": factor,
        "act": act,
        "run": {
            "eta": before + act["eta"] + later * factor,
            "pace": before + act["pace"] + later_pace if act["pace"] is not None else None,
            "baseline": run_total,
            "partial": partial,
            "missing": missing,
            # Later acts no run finished, counted with the sum of their zone records instead.
            "fallbackActs": fallback_acts,
        },
    }


def hero_signal(state: dict[str, Any]) -> dict[str, Any]:
    """The one signal the zone view shows huge, for a glance from across the room. The priority is
    defined here and nowhere else: under the zone's level, then a permanent upgrade still to do in
    this zone, then exits still to find, then "push on". kind names the signal (under, upgrade,
    exits, push); big is the large figure or words, label the line under it, icon the page's icon
    for it and tone the colour (bad, todo, calm)."""
    run = state.get("run") or {}
    if run.get("levelState") == "under" and (run.get("levelGap") or 0) > 0:
        gap = run["levelGap"]
        return {"kind": "under", "big": f"−{gap}", "label": f"level{'s' if gap != 1 else ''} under · slow down", "icon": "under", "tone": "bad"}
    drop = state.get("drop")
    if drop:
        return {"kind": "drop", "big": drop["item"], "label": f"kill until it drops · for {drop.get('neededFor') or 'the quest'}", "icon": "drop", "tone": "todo"}
    link = state.get("chainLink")
    if link:
        return {"kind": "chain", "big": link["words"], "label": f"{link['quest']} {link['index']}/{link['total']}", "icon": "trip", "tone": "todo"}
    here = [item for item in ((state.get("upgrades") or {}).get("items") or []) if item.get("here") and item.get("status") != "done"]
    if here:
        first = here[0]
        more = f" · +{len(here) - 1} more" if len(here) > 1 else ""
        short = re.split(r",| \(", first["name"])[0].strip()  # "Fallen Dekhara (Tradition's Toll)" is "Fallen Dekhara"
        return {"kind": "upgrade", "big": first["upgrade"], "label": f"here · {short}{more}", "icon": first.get("kind") or "boon", "tone": "todo"}
    campaign = state.get("campaign") or {}
    if campaign.get("show"):
        return {"kind": "campaign", "big": "Known campaign done", "label": f"{campaign.get('acts')} · {campaign.get('later')}", "icon": "onlevel", "tone": "calm"}
    if state.get("noNotes"):
        return {"kind": "unknown", "big": state["zoneName"], "label": f"level {state['areaLevel']}" if state.get("areaLevel") else "", "icon": "onlevel", "tone": "calm"}
    exits = state.get("exits") or {}
    to_find = max((exits.get("total") or 0) - (exits.get("found") or 0), 0)
    if to_find:
        return {"kind": "exits", "big": str(to_find), "label": f"exit{'s' if to_find != 1 else ''} to find", "icon": "exit", "tone": "todo"}
    following = (state.get("nextZones") or [{}])[0].get("name") if state.get("nextZones") else None
    return {"kind": "push", "big": "Push on", "label": f"next: {following}" if following else "nothing else here", "icon": "onlevel", "tone": "calm"}


def _severity(gap: int | None) -> str:
    """How loudly to show being under the zone's level: none, mild (1 or 2 levels: the level chip
    only), warn (3 or 4: a dark band) or severe (5 or more: a filled band)."""
    if not gap or gap <= 0:
        return "none"
    return "mild" if gap <= 2 else "warn" if gap <= 4 else "severe"


def zone_verdict(content: Content, area: str | None, state: dict[str, Any]) -> dict[str, Any]:
    """What this zone holds and how the level stands, decided here and nowhere else, for the colours, the
    band, the tiles and the level chip. The instruction that leads is the goal (zone_goal, lead).

    kind is collect (a permanent upgrade here is still to do), farm-here (levelling advice says to
    gain levels here: the last good XP zone before a stretch that would leave the character under,
    no good XP zone left in the act, or under level in a zone good for levelling), farm-at (under
    level with a levelling zone a few zones ahead: push on to it) or push. headline says it in a few
    words, tone is the takeover's colour (todo, bad or calm).

    level is the levelling part, present while it has something to say: its own kind (farm-here,
    farm-at, or push when under level with no levelling advice), words and detail, the deficit
    (gap: zone level minus character level), its severity (_severity) and a gauge from the character
    level to the level to reach (target). band says whether the levelling band shows: from three
    levels under, or for farm-here advice. nextUpgrade is the next permanent upgrade still open
    ahead on the act's route, with how many zones away it is."""
    run = state.get("run") or {}
    certain = (run.get("identity") or {}).get("status") != "uncertain"
    gap = run.get("levelGap") if certain and run.get("level") else None
    char = run.get("level") if certain else None
    severity = _severity(gap)
    advice = state.get("levelAdvice")
    zone = content.zone(area) or {}
    level: dict[str, Any] | None = None
    area_level = state.get("areaLevel")
    margin = under_level_margin()
    at_level = area_level - margin if area_level else None
    if advice and advice["kind"] == "ahead":
        distance = advice["distance"]
        # "in 2 zones", never "2 zones ahead": on this page "ahead" means doing well (pace, level).
        level = {"kind": "farm-at", "words": f"Farm at {advice['zoneName']}", "detail": f"in {distance} zone{'s' if distance != 1 else ''}", "zoneName": advice["zoneName"], "distance": distance, "target": area_level}
    elif advice and advice["kind"] == "last":
        level = {"kind": "farm-here", "words": "Farm here", "detail": f"last good XP before {advice['zoneName']}", "farmTo": advice["farmTo"], "target": advice["farmTo"]}
    elif advice and advice["kind"] == "none":
        level = {"kind": "farm-here", "words": "Farm here", "detail": f"last XP before {advice['zoneName']}", "farmTo": at_level, "target": at_level}
    elif gap is not None and gap > margin and zone.get("levelling"):
        level = {"kind": "farm-here", "words": "Farm here", "detail": "good XP here", "farmTo": at_level, "target": at_level}
    elif severity in ("warn", "severe"):
        level = {"kind": "push", "words": "Push on", "detail": "clear packs on the way", "target": area_level}
    if level is not None:
        level.update(gap=gap, severity=severity, level=char)
    band = level is not None and (severity in ("warn", "severe") or level["kind"] == "farm-here")

    visiting = state.get("visitingAhead")
    if visiting:
        # A brief visit ahead of the route: nothing loud, and where to go back to.
        level, band, severity = None, False, "none"
    items = (state.get("upgrades") or {}).get("items") or []
    here = [item for item in items if item.get("here") and item["status"] != "done"]
    several = zone_upgrade_count([item for item in items if item.get("here")])
    route = [content.canonical(zone_id) for zone_id in (content.act(area) or {}).get("route") or []] if area else []
    key = content.canonical(area) if area else ""
    next_upgrade = None
    act_doc = content.act(area) if area else None
    if act_doc and act_doc.get("hub"):
        # Islands in any order: the open upgrade on the lowest-level island, with no distance.
        open_items = [item for item in items if item["status"] == "open" and item["zone"] in route and item["zone"] != key]
        if open_items:
            item = min(open_items, key=lambda it: (content.area_level(it["zone"]) or 0, route.index(it["zone"])))
            next_upgrade = {"upgrade": item["upgrade"], "kind": item.get("kind"), "zone": item["zone"], "zoneName": item["zoneName"], "distance": None}
    elif key in route:
        start = route.index(key)
        ahead = [(route.index(item["zone"], start + 1) - start, item) for item in items if item["status"] == "open" and item["zone"] in route[start + 1 :]]
        if ahead:
            distance, item = min(ahead, key=lambda pair: pair[0])
            next_upgrade = {"upgrade": item["upgrade"], "kind": item.get("kind"), "zone": item["zone"], "zoneName": item["zoneName"], "distance": distance}

    exits = state.get("exits") or {}
    to_find = max((exits.get("total") or 0) - (exits.get("found") or 0), 0)
    drop = state.get("drop")
    link = state.get("chainLink")
    campaign = state.get("campaign") or {}
    if drop and not visiting:
        # Kill until the item drops: said first, so the player keeps killing instead of running past.
        kind, headline, tone = "drop", drop["words"], "todo"
    elif link and not visiting:
        kind, headline, tone = "chain", link["words"], "todo"
    elif here:
        kind, headline, tone = "collect", several["words"] if several else here[0]["upgrade"], "todo"
    elif campaign.get("show"):
        kind, headline, tone = "campaign", "Known campaign done", "calm"
    elif state.get("noNotes"):
        kind, headline, tone = "unknown", state["zoneName"], "calm"
    elif visiting:
        kind, headline, tone = "visit", "Visiting ahead", "calm"
    elif level is not None and level["kind"] in ("farm-here", "farm-at") and band:
        # Farming in a later zone is not this zone's action: it leads with pushing on ("Push on · farm
        # at Keth"), so it never reads as "farm here now".
        words = f"Push on · {level['words'][0].lower()}{level['words'][1:]}" if level["kind"] == "farm-at" else level["words"]
        kind, headline, tone = level["kind"], words, "bad" if severity in ("warn", "severe") else "todo"
    elif to_find:
        kind, headline, tone = "push", f"No upgrade · {to_find} exit{'s' if to_find != 1 else ''}", "calm"
    else:
        kind, headline, tone = "push", "Push on", "calm"
    out = {
        "kind": kind,
        "headline": headline,
        "tone": tone,
        "upgrade": {"upgrade": here[0]["upgrade"], "kind": here[0].get("kind"), "name": here[0]["name"], "more": len(here) - 1} if here else None,
        "level": level,
        "band": band,
        "severity": severity,
        "nextUpgrade": next_upgrade,
        "visiting": visiting,
    }
    # A drop objective or a round-trip link here, when there is one.
    if drop:
        out["drop"] = drop
    if link:
        out["chain"] = link
    # A zone with more than one permanent upgrade (the Halls of the Dead: three totem tests and
    # Yama) says how many are left and each one's state, for the tile, the takeover and the strip.
    if several:
        out["several"] = several
    return out


def zone_upgrade_count(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    """A zone's permanent upgrades (permanent_upgrades items) counted, when it has more than one:
    total, left (still to do), words ("3 upgrades" while none is done, "2 of 3 left" after) and each
    one's name, upgrade, kind and status (todo, done or missed). None for a zone with one upgrade or
    none, which reads as before."""
    if len(items) < 2:
        return None
    marks = [
        {
            "name": item["name"],
            "upgrade": item.get("upgrade"),
            "kind": item.get("kind"),
            "status": item["status"] if item["status"] in ("done", "missed") else "todo",
        }
        for item in items
    ]
    total = len(marks)
    left = sum(1 for mark in marks if mark["status"] == "todo")
    words = f"{total} upgrades" if left == total else f"{left} of {total} left"
    return {"total": total, "left": left, "words": words, "items": marks}


def act_dots(content: Content, area: str, visits: list[Any], upgrades: dict[str, Any] | None) -> list[dict[str, Any]]:
    """One dot per zone of the current act's route, in order, for a row read without text: state
    is done (entered and left behind), current or ahead; mark is open when a permanent upgrade there
    is still to do and missed when one there was passed by (missed wins)."""
    act_doc = content.act(area) or {}
    route = list(dict.fromkeys(content.canonical(zone_id) for zone_id in act_doc.get("route") or []))
    here = content.canonical(area) if area else ""
    entered = {content.canonical(visit["area"]) for visit in visits}
    marks: dict[str, str] = {}
    for item in (upgrades or {}).get("items") or []:
        if item["status"] == "missed":
            marks[item["zone"]] = "missed"
        elif item["status"] in ("open", "here") and marks.get(item["zone"]) != "missed":
            marks[item["zone"]] = "open"
    ups = zone_upgrades((upgrades or {}).get("items") or [])
    return [
        {
            "zone": zone_id,
            "name": content.zone_name(zone_id),
            "state": "current" if zone_id == here else "done" if zone_id in entered else "ahead",
            "mark": marks.get(zone_id),
            "ups": ups.get(zone_id, []),
        }
        for zone_id in route
    ]


def zone_upgrades(items: list[dict[str, Any]], finished: bool = False) -> dict[str, list[dict[str, Any]]]:
    """Permanent upgrades (permanent_upgrades items) by zone, for marks on the act strip: kind (the
    reward's icon), the upgrade's words and status todo (still to do, here or ahead), done or
    missed. In an act the run has finished nothing is still to do: what is not done was missed."""
    out: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        status = item["status"]
        status = "done" if status == "done" else "missed" if status == "missed" or finished else "todo"
        out.setdefault(item["zone"], []).append({"kind": item.get("kind"), "upgrade": item.get("upgrade"), "status": status})
    return out


LEAVE_WARNING_SECONDS = 120  # how long after entering the next zone the "left something behind" warning stands
PACE_EVEN_SECONDS = 10  # within this much of the baseline the pace bar is yellow (level with it)


def left_behind(
    tracker: Tracker, content: Content, run_id: int, visits: list[Any], seen: dict[str, Any], ascendancy: int, now: float
) -> dict[str, Any] | None:
    """What the zone just left still had to do, for a warning right after leaving it (the log only
    reports a zone change once it has happened): its permanent upgrades not done, and its exits
    not found that are neither optional nor locked. None when there is nothing, when the zone left
    is a town or one the route says to skip, when the new zone is the same one, or once the run has
    been in the new zone for LEAVE_WARNING_SECONDS. at is when the new zone was entered."""
    entries = [visit for visit in visits if visit["reason"] != "resume"]
    if len(entries) < 2:
        return None
    current, previous = entries[-1], entries[-2]
    if now - current["entered"] > LEAVE_WARNING_SECONDS:
        return None
    # A brief visit ahead of the route (a later island's shop) leaves nothing behind.
    if visiting_ahead(content, previous["area"], played_zones(content, visits, until=previous["entered"]), current["entered"] - previous["entered"]):
        return None
    left = content.canonical(previous["area"])
    zone = content.zone(left)
    if content.canonical(current["area"]) == left:
        return None
    # A round-trip link due where the run just was (a town hand-in), still due after leaving.
    links = [
        {"quest": chain["quest"], "do": chain["links"][chain["due"]]["do"], "index": chain["due"] + 1, "total": chain["total"]}
        for chain in active_chains(tracker, content, run_id, previous["area"], visits, seen)
        if chain["links"][chain["due"]]["at"] == left
    ]
    if zone is None or is_town(previous["area"]) or zone.get("route") == "skip":
        if not links:
            return None
        return {"zone": left, "zoneName": content.zone_name(left), "at": current["entered"], "upgrades": [], "exits": [], "drops": [], "links": links}
    ups = permanent_upgrades(content, left, seen, visits, ascendancy) or {"items": []}
    upgrades = [{"name": item["name"], "upgrade": item["upgrade"]} for item in ups["items"] if item["zone"] == left and item["status"] != "done"]
    steps = route_steps(tracker, content, zone, run_id, visits, seen)
    exits = zone_exits(content, zone, visits, steps, seen) or {"items": []}
    missing = [item["name"] for item in exits["items"] if not item["found"] and not item["optional"] and not item["locked"]]
    # A drop objective left undone (unless the notes call it optional): the item is still needed.
    drops = [step["drop"]["item"] for step in steps if isinstance(step.get("drop"), dict) and step["status"] != "done" and not step.get("optional")]
    if not upgrades and not missing and not drops and not links:
        return None
    return {"zone": left, "zoneName": content.zone_name(left), "at": current["entered"], "upgrades": upgrades, "exits": missing, "drops": drops, "links": links}


def finished_act(visits: list[Any]) -> dict[str, Any] | None:
    """The act the run finished last: the act of the campaign zone before the first entry into a zone
    of an act the run had not been in (towns and hideouts are passed over), with the time of that
    entry (at). None before the run has left its first act."""
    seen_acts: list[str] = []
    last_act: str | None = None
    found = None
    for visit in visits:
        if not is_campaign(visit["area"]):
            continue
        act = act_of(visit["area"])
        if last_act is not None and act not in seen_acts:
            found = {"act": last_act, "next": act, "at": visit["entered"]}
        if act not in seen_acts:
            seen_acts.append(act)
        last_act = act
    return found


def campaign_end(content: Content, seen: dict[str, Any], visits: list[Any]) -> dict[str, Any] | None:
    """When the run finished the known campaign: the last act with a route in the notes
    (Content.final_act). Either the log heard that act's last boss beaten (its actBoss defeat lines:
    how "boss"), or the run went on from that act into a later one or into the endgame's town (how
    "next"). at is the
    moment; act is the act's key ("Act 4") and title its name. None before that. The campaign may go
    on past these notes (a later patch's acts): this is the end of what the notes know."""
    final = content.final_act()
    if not final:
        return None
    key = f"Act {final['act']}"
    title = final.get("title") or key
    boss = final.get("actBoss") or {}
    row = seen.get(boss.get("name")) if boss.get("name") else None
    if row and row.get("confirmed"):
        return {"act": key, "title": title, "at": row["confirmed"], "how": "boss", "boss": boss["name"]}
    reached = False
    for visit in visits:
        if act_of(visit["area"]) == key and not is_town(visit["area"]):
            reached = True
        elif reached and (visit["area"] == ENDGAME_TOWN or is_campaign(visit["area"]) and act_number(act_of(visit["area"])) > act_number(key)):
            return {"act": key, "title": title, "at": visit["entered"], "how": "next", "boss": boss.get("name")}
    return None


def campaign_summary(tracker: Tracker, content: Content, run_id: int, end: dict[str, Any], seen: dict[str, Any], visits: list[Any]) -> dict[str, Any]:
    """The "known campaign done" card: the final act's time against its baseline, the run's time to
    that moment against the baselines of every act, every permanent upgrade of the acts collected or
    missed, and the deaths. acts names the acts the notes cover ("Acts 1–4"); later acts have no
    notes yet, so the page never says the whole campaign is over."""
    at = end["at"]
    seconds = act_seconds(tracker, content, run_id, end["act"], visits, until=at)
    baseline = choose_baseline(tracker, content, run_id, end["act"])
    run_seconds = sum(max(min(v["left"] if v["left"] is not None else at, at) - v["entered"], 0.0) for v in visits if v["entered"] < at)
    done_acts = list(dict.fromkeys(act_of(v["area"]) for v in visits if v["entered"] < at and is_campaign(v["area"]) and act_of(v["area"]) != INTERLUDES))
    run_baselines = [choose_baseline(tracker, content, run_id, key)["seconds"] for key in done_acts]
    run_baseline = sum(s for s in run_baselines if s) if done_acts and all(s is not None for s in run_baselines) else None
    collected, missed = [], []
    numbers = []
    first: dict[str, float] = {}
    for visit in visits:
        first.setdefault(content.canonical(visit["area"]), visit["entered"])
    run = tracker.run(run_id)
    by_log = _trials_by_log(content, first, ascendancy_points(tracker, run)) if run is not None else set()
    for act in content.acts:
        if not (isinstance(act.get("act"), int) and act.get("route")):
            continue
        numbers.append(act["act"])
        for boss in act.get("sideBosses") or []:
            if boss.get("upgrade"):
                undone = (seen.get(boss["name"]) or {}).get("confirmed") == 0
                done = boss_progress(boss, seen.get(boss["name"])) in ("confirmed", "collected") or (boss["name"] in by_log and not undone)
                (collected if done else missed).append(boss["upgrade"])
    deaths = tracker.db.execute("select count(*) from deaths where run_id = ? and time <= ?", (run_id, at)).fetchone()[0]
    acts = f"Acts {min(numbers)}–{max(numbers)}" if len(numbers) > 1 else f"Act {numbers[0]}" if numbers else ""
    return {
        **end,
        "words": "Known campaign done",
        "acts": acts,
        "later": "Later acts: no notes yet",
        "seconds": round(seconds) if seconds is not None else None,
        "baseline": baseline["seconds"],
        "delta": round(seconds - baseline["seconds"]) if seconds is not None and baseline["seconds"] is not None else None,
        "runSeconds": round(run_seconds),
        "runBaseline": round(run_baseline) if run_baseline is not None else None,
        "runDelta": round(run_seconds - run_baseline) if run_baseline is not None else None,
        "collected": collected,
        "missed": missed,
        "deaths": deaths,
    }


def act_summary(tracker: Tracker, content: Content, run_id: int, finished: dict[str, Any], seen: dict[str, Any]) -> dict[str, Any]:
    """The end-of-act card: the act's time against its baseline run, its permanent upgrades done and
    missed, deaths in it, and the zone that lost the most time against the baseline."""
    act = finished["act"]
    visits = tracker.visits(run_id)
    seconds = act_seconds(tracker, content, run_id, act, visits)
    baseline = choose_baseline(tracker, content, run_id, act)
    doc = next((doc for doc in content.acts if any(act_of(zone_id) == act for zone_id in (doc.get("zones") or {}))), None) or {}
    collected, missed, missed_where = [], [], []
    for boss in doc.get("sideBosses") or []:
        if boss.get("upgrade"):
            done = boss_progress(boss, seen.get(boss["name"])) in ("confirmed", "collected")
            (collected if done else missed).append(boss["upgrade"])
            if not done:
                zone_id = content.canonical(boss.get("zone") or "")
                missed_where.append(
                    {"name": boss["name"], "upgrade": boss["upgrade"], "kind": upgrade_kind(boss), "zone": zone_id, "zoneName": content.zone_name(zone_id), "status": "missed"}
                )
    deaths = sum(1 for row in tracker.db.execute("select area from deaths where run_id = ?", (run_id,)) if row["area"] and act_of(row["area"]) == act)
    mine = run_splits(tracker, content, run_id, closed_only=True)
    best = baseline_splits(tracker, content, baseline["run"])
    losses = [(entry["seconds"] - best[area]["seconds"], area) for area, entry in mine.items() if act_of(area) == act and best.get(area, {}).get("seconds")]
    slowest = max(losses) if losses else None
    # The run so far at the end of the act, against the baselines of every act it has finished.
    run_seconds = sum(visit_seconds(v, min(v["left"] or finished["at"], finished["at"])) for v in visits if v["entered"] < finished["at"])
    done_acts = list(dict.fromkeys(act_of(v["area"]) for v in visits if v["entered"] < finished["at"] and is_campaign(v["area"])))
    run_baselines = [choose_baseline(tracker, content, run_id, key)["seconds"] for key in done_acts]
    run_baseline = sum(s for s in run_baselines if s) if done_acts and all(s is not None for s in run_baselines) else None
    # Where the act lost time and why (coaching), from the same evidence as the run report.
    evidence = run_evidence(tracker, content, run_id, tracker.cutoff(), visits)
    rows, towns = zone_rows(content, evidence, {act: best})
    run = tracker.run(run_id)
    return {
        **finished,
        "title": doc.get("title") or act,
        "coaching": coaching(content, rows, act, towns, baseline_towns(tracker, baseline["run"])),
        # The missed upgrades still worth a trip back, cheapest first (go_back).
        "goBack": go_back(content, missed_where, go_back_times(tracker, content, run, visits)) if run is not None else [],
        "seconds": seconds,
        "baseline": baseline["seconds"],
        "delta": seconds - baseline["seconds"] if seconds is not None and baseline["seconds"] is not None else None,
        "collected": collected,
        "missed": missed,
        # The missed upgrades with the zone each one was in, for the card's chips.
        "missedWhere": missed_where,
        "deaths": deaths,
        "slowest": {"zone": slowest[1], "zoneName": content.zone_name(slowest[1]), "lost": slowest[0]} if slowest and slowest[0] > 0 else None,
        "runSeconds": round(run_seconds),
        "runBaseline": round(run_baseline) if run_baseline is not None else None,
        "runDelta": round(run_seconds - run_baseline) if run_baseline is not None else None,
    }


# Going back for a missed upgrade: what it costs from town, by waypoint, in the player's own times.

GO_BACK_TRAVEL_SECONDS = 30  # the waypoint's loading screen in, and the portal back to town
GO_BACK_SHARE = 0.5  # of the upgrade zone's time: the way to the upgrade and a portal out, not the whole zone
GO_BACK_LIMIT = 3  # suggestions shown at once, cheapest first


def _zone_before(content: Content, zone_id: str) -> str | None:
    """The zone a zone is entered from: the one before it on its act's route, or, for a zone off the
    route (a side cave), the zone whose steps lead into it. None for the act's first zone."""
    act_doc = content.act(zone_id) or {}
    route = [content.canonical(z) for z in act_doc.get("route") or []]
    if zone_id in route:
        index = route.index(zone_id)
        return route[index - 1] if index > 0 else None
    for other, zone in (act_doc.get("zones") or {}).items():
        if other != zone_id and any(isinstance(step, dict) and step.get("zone") and content.canonical(step["zone"]) == zone_id for step in zone.get("steps") or []):
            return content.canonical(other)
    return None


def waypoint_path(content: Content, zone_id: str) -> tuple[str | None, list[str]]:
    """The nearest waypoint on the way to a zone and the zones walked through from it before the zone
    itself: (the zone, []) when the zone has a waypoint, (None, the zones from the act's start) when
    no zone before it has one (the walk starts in town)."""
    walk: list[str] = []
    current = zone_id
    for _ in range(12):  # an act's route is never this deep without a waypoint
        if (content.zone(current) or {}).get("waypoint"):
            return current, walk
        before = _zone_before(content, current)
        if before is None or before in walk or before == zone_id:
            break
        walk.insert(0, before)
        current = before
    return None, walk


def go_back_times(tracker: Tracker, content: Content, run: Any, visits: list[Any]) -> dict[str, float]:
    """Per zone, the player's own time to go by: the fastest of this run's time there and the other
    runs' best (zone_records, the sum of best), from visits that are over."""
    times = dict(zone_records(tracker, content, run))
    for zone_id, entry in run_splits(tracker, content, run["id"], closed_only=True, visits=visits).items():
        if entry["seconds"] > 0:
            times[zone_id] = min(times.get(zone_id, entry["seconds"]), entry["seconds"])
    return times


def go_back(content: Content, items: list[dict[str, Any]], times: dict[str, float], limit: int = GO_BACK_LIMIT) -> list[dict[str, Any]]:
    """Missed permanent upgrades (permanent_upgrades items with status missed) that can still be
    collected, with what a trip back costs: from town by the nearest waypoint (waypoint_path), through
    the zones between it and the upgrade's zone, then GO_BACK_SHARE of that zone and a portal back.
    Each zone counts at the player's own time (go_back_times), else content.DEFAULT_ZONE_SECONDS
    (source says which). Ascendancy trials (their own card) and upgrades the notes say cannot be
    collected later (collectLater: false) are left out. Cheapest first, at most limit."""
    out = []
    for item in items:
        boss = content.side_boss(item.get("name") or "") or {}
        zone_id = content.canonical(item.get("zone") or "")
        if item.get("status") != "missed" or not boss or boss.get("collectLater") is False or boss.get("trial") or boss.get("ascendancy"):
            continue
        if not content.zone(zone_id):
            continue
        waypoint, walk = waypoint_path(content, zone_id)
        known = [zone for zone in [*walk, zone_id] if zone in times]
        seconds = GO_BACK_TRAVEL_SECONDS + sum(times.get(zone, DEFAULT_ZONE_SECONDS) for zone in walk) + GO_BACK_SHARE * times.get(zone_id, DEFAULT_ZONE_SECONDS)
        minutes = max(1, round(seconds / 60))
        act_doc = content.act(zone_id) or {}
        if waypoint:
            name = content.zone_name(waypoint)
            via = f"the {name[4:]} waypoint" if name.startswith("The ") else f"the {name} waypoint"
        else:
            via = act_doc.get("townName") or "town"
        out.append(
            {
                "name": item["name"],
                "upgrade": item.get("upgrade") or boss.get("upgrade"),
                "kind": item.get("kind") or upgrade_kind(boss),
                "zone": zone_id,
                "zoneName": content.zone_name(zone_id),
                "act": act_doc.get("title"),
                "waypoint": waypoint,
                "waypointName": content.zone_name(waypoint) if waypoint else None,
                "through": [content.zone_name(zone) for zone in walk if zone != waypoint],
                "seconds": round(seconds),
                "minutes": minutes,
                "source": "your times" if len(known) == len(walk) + 1 else "default" if not known else "partly default",
                "words": f"Worth it? ≈{minutes} min via {via}",
            }
        )
    out.sort(key=lambda entry: entry["seconds"])
    return out[:limit]


# Before an act boss: the defence its notes say matters, against the build check.


def _resist_shortfall(check: dict[str, Any] | None, resist: str) -> float | None:
    """How far below the cap the build check has one resistance: its per-element figures when the
    plan has them, else its weakest element (when that is this one, or when it is capped, every
    element is). None when the check cannot say."""
    if not check:
        return None
    per = check.get("resists")
    if isinstance(per, dict) and resist in per:
        return per[resist] or 0
    if check.get("resist") == resist:
        return check.get("shortfall") or 0
    return 0 if not check.get("shortfall") else None


def boss_prep(content: Content, area: str | None, level: int | None, plan: dict[str, Any] | None, seen: dict[str, Any]) -> dict[str, Any] | None:
    """One line before an act boss, in the zone before its zone on the route and in its zone, until the
    log shows it beaten. Only what the act's notes source is said (actBoss prep: resist, level, note):
    a boss with no prep notes is neutral ("no prep notes"). Against the build check at the
    character's level (plan: the build plan's due_now; its check's resist shortfalls and danger, which
    covers EHP and mana) and the character's level: state gap when something falls short ("Geonor:
    cold −12% · get cold res"), ready when nothing does, unknown when a sourced resist cannot be
    checked without a build plan."""
    act_doc = content.act(area) if area else None
    boss = (act_doc or {}).get("actBoss")
    if not area or not isinstance(boss, dict) or is_town(area):
        return None
    here, boss_zone = content.canonical(area), content.canonical(boss["zone"])
    route = [content.canonical(z) for z in (act_doc or {}).get("route") or []]
    before = route[route.index(boss_zone) - 1] if boss_zone in route and route.index(boss_zone) > 0 else None
    if here not in (boss_zone, before):
        return None
    if (seen.get(boss["name"]) or {}).get("confirmed"):
        return None  # beaten
    name = re.split(r",| \(", boss["name"])[0].strip()
    base = {"boss": boss["name"], "short": name, "zone": boss_zone, "zoneName": content.zone_name(boss_zone), "where": "boss" if here == boss_zone else "before"}
    prep = boss.get("prep")
    if not isinstance(prep, dict):
        return {**base, "state": "neutral", "words": f"{name}: no prep notes", "headline": f"{name} {'here' if here == boss_zone else 'next'}", "detail": "no prep notes", "gaps": [], "note": None, "resists": []}
    check = (plan or {}).get("check") or None
    # todo: what to do before the fight, in words read from a metre away ("Get cold resistance").
    shown, actions, todo, fine, unknown = [], [], [], [], []
    for resist in prep.get("resist") or []:
        shortfall = _resist_shortfall(check, resist)
        if shortfall is None:
            unknown.append(f"{resist} res matters")
        elif shortfall > 0:
            shown.append(f"{resist} −{round(shortfall)}%")
            actions.append(f"get {resist} res")
            todo.append(f"Get {resist} resistance")
        else:
            fine.append(f"{resist} capped")
    target = prep.get("level")
    if target and level and level < target:
        # The boss's own target level, named as such, so it never reads as a second answer beside the
        # level band's zone level ("Push on 12 → 15 zone").
        shown.append(f"boss target level {target}, you're {level}")
        actions.append(f"level to {target}")
        todo.append(f"Reach level {target}")
    if check and check.get("verdict") == "danger" and check.get("danger"):
        shown.append(f"build check: {check['danger']}")
        todo.append("Fix the build check")
    # headline is the one line read from a distance, detail the figures behind it.
    if shown:
        state, words = "gap", f"{name}: {' · '.join(shown + actions[:1])}"
        headline, detail = f"{todo[0]} before {name}", "now: " + " · ".join(shown)
    elif unknown:
        state, words = "unknown", f"{name}: {' · '.join(unknown)} · no build check"
        headline, detail = f"{unknown[0][0].upper()}{unknown[0][1:]} for {name}", "no build check to compare"
    else:
        state, words = "ready", f"{name}: ready" + (f" · {', '.join(fine)}" if fine else "")
        headline, detail = f"Ready for {name}", ", ".join(fine)
    return {**base, "state": state, "words": words, "headline": headline, "detail": detail, "gaps": shown, "note": prep.get("note"), "resists": list(prep.get("resist") or [])}


def pace_bar(act_elapsed: float | None, baseline: float | None, delta: float | None, eta: float | None, best_possible: float | None) -> dict[str, Any] | None:
    """The pace bar under the page: how far into the baseline run's act time this act is (fill, 0 to
    1, full once past it) and its racing colour: pb when the projected act time beats the best
    possible act (the sum of the fastest time per zone), good when ahead of the baseline by more
    than PACE_EVEN_SECONDS, even within that, bad when behind. None without a baseline."""
    if not baseline or act_elapsed is None:
        return None
    if eta is not None and best_possible and eta < best_possible:
        colour = "pb"
    elif delta is None or abs(delta) <= PACE_EVEN_SECONDS:
        colour = "even"
    else:
        colour = "good" if delta < 0 else "bad"
    return {"fill": max(0.0, min(act_elapsed / baseline, 1.0)), "colour": colour, "baseline": baseline, "bestPossible": best_possible}


def rewards_to_collect(tracker: Tracker, content: Content, run: Any, seen: dict[str, Any], visits: list[Any]) -> list[dict[str, Any]]:
    """Side bosses met or confirmed since the last time in town and not marked collected, as a
    reminder to collect or check their rewards. status says how sure that is."""
    left_town = [v["left"] for v in visits if v["left"] is not None and is_town(v["area"])]
    since = max(left_town) if left_town else run["started"]
    out = []
    for act in content.acts:
        for boss in act.get("sideBosses") or []:
            row = seen.get(boss.get("name"))
            progress = boss_progress(boss, row)
            if progress not in ("encountered", "confirmed") or row is None:
                continue
            if max(row["first_seen"] or 0, row["confirmed"] or 0) < since:
                continue
            out.append(
                {
                    "name": boss["name"],
                    "reward": boss.get("reward"),
                    "zone": content.zone_name(boss.get("zone", "")),
                    "status": progress,
                    "confidence": boss.get("confidence"),
                }
            )
    return out


def filter_stage_for(filter_stage: Any, last_filter: dict[str, Any] | None, loaded: dict[str, Any] | None, area_level: int) -> dict[str, Any] | None:
    """The filter plan's stage for the loaded filter: the one loaded() resolved when the stage
    reader can tell, else the filter the log last named."""
    if not filter_stage:
        return None
    if loaded:
        return filter_stage(loaded["filter"], area_level, selected=True)
    return filter_stage(last_filter.get("filter") if last_filter else None, area_level)


def live_state(
    tracker: Tracker,
    content: Content,
    now: float | None = None,
    filter_stage: Callable[..., dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    now = now or time.time()
    find_loaded, warn = getattr(filter_stage, "loaded", None), getattr(filter_stage, "warning", None)
    loaded_filter = find_loaded(tracker.last_filter, tracker.game_start) if find_loaded else None
    running = tracker.is_running(now)
    # Past SILENCE_SECONDS without a log line, timers stop at the last line instead of counting the gap.
    clock = tracker.cutoff(now)
    area = tracker.area or ""
    run = tracker.playing_run()
    zone = content.zone(area) or {}
    layout = zone.get("layout")
    override = tracker.override(zone.get("id") or area, tracker.seed) if area else None
    if override and override.get("exit_at") and layout:
        layout = {**layout, "exit": {**(layout.get("exit") or {}), "direction": override["exit_at"], "rule": "marked by you", "confidence": "yours"}}
    act_doc = content.act(area) or {}
    act = act_title(area) or ("Town" if is_town(area) else None)
    visits = tracker.visits(run["id"]) if run is not None else []
    seen = seen_with_rewards(tracker, content, run["id"], visits) if run is not None else {}
    # A zone the notes do not have (one a later patch added, or a league's): the page shows what the log
    # says of it, its name, level and timers, and never a wrong verdict.
    no_notes = bool(area) and not zone and place(area).kind in ("campaign", "hub", "other")
    state: dict[str, Any] = {
        "now": now,
        "mode": "items" if is_town(area) else "field",
        "area": area,
        "zoneName": zone.get("name") or _area_name(tracker, content, area),
        "act": act_doc.get("title") or act,
        "areaLevel": tracker.area_level,
        "zoneSeconds": tracker.stay_seconds(now, visits),
        "objective": zone.get("objective"),
        "steps": with_side_rewards(
            add_zone_names(route_steps(tracker, content, zone, run["id"] if run is not None else None, visits, seen), content),
            act_doc,
        ),
        # The one instruction for this visit (zone_goal, lead); set below, once everything it depends on is known.
        "goal": None,
        "noNotes": no_notes,
        "routePosition": route_position(content, area),
        # The zone's ways out and which this run found, so nothing needs a trip back (zone_exits).
        "exits": zone_exits(content, zone, visits) if zone else None,
        # Guides call this zone a good place to gain levels: {rating, reason, sources}.
        "levelling": zone.get("levelling"),
        "tips": zone.get("tips") or [],
        "layout": with_poi_shorts(layout),
        "yourNote": override.get("note") if override else None,
        "yourNoteScope": (override or {}).get("scope", {}).get("note"),
        "sources": zone.get("sources") or [],
        "contentRevision": content.revision,
        # The patch the notes are for against the game data installed (unknown.content_version_hint),
        # worked out once per content load: the settings say it, the glance does not.
        "contentVersion": _version_hint(content),
        "game": {
            "lastLine": tracker.last_line,
            "running": running,
            # Whether the clocks run on from here; they wait while the log is quiet or the player is away.
            "ticking": tracker.ticking(now),
            # A long silence is not proof the game was closed: it may be idle. Either way it is not counted.
            "quietSeconds": max(now - tracker.last_line, 0) if tracker.last_line and not running else 0,
        },
        "filterStage": filter_stage_for(filter_stage, tracker.last_filter, loaded_filter, tracker.area_level),
        # The loaded filter is not one of the filter plans' outputs, or needs a reload after a compile.
        "filterWarning": warn(loaded_filter) if warn and loaded_filter else None,
        "rewardsToCollect": [],
        "nextZones": content.next_zones(area),
        "filter": tracker.last_filter,
        # A controller left alone counts in every timer; these fields say how much of each timer it is.
        "afk": tracker.afk,
        "afkSince": tracker.afk_since() if tracker.afk else None,
        "afkReason": ("flag" if tracker.afk_flag else "idle") if tracker.afk else None,
        "controller": tracker.controller,
        "zoneAfkSeconds": 0.0,
        "run": None,
        # What the exported build plan says at this character's level; None without a plan or a run.
        "buildPlan": None,
        "sideBosses": [],
        # Permanent rewards of this act and those still missing from earlier acts (permanent_upgrades).
        "upgrades": permanent_upgrades(content, area, {}, []),
        # What nothing later needs in this act (act_skips).
        "skips": act_skips(content, area),
        # The next ascendancy trial and whether the character is ready for it (next_trial).
        "nextTrial": None,
        "zoneComplete": False,
        "leftBehind": None,
        "lastAct": None,
        "levelAdvice": None,
        # A brief visit ahead of the route in a hub act (visiting_ahead) and the order to take the
        # islands in when it matters (order_hint).
        "visitingAhead": None,
        "orderHint": None,
        # Missed upgrades worth a trip back, with its cost (go_back): in town only, never in the field.
        "goBack": [],
        # Mapping mode after the campaign (companion.maps.mapping_state); None during a run. The
        # server adds "mapping", whether the tracker reads the play as mapping.
        "maps": None,
        # The act boss ahead and the defence its notes say matters, against the build check (boss_prep).
        "bossPrep": None,
        # The Trial of the Sekhemas or of Chaos being played, else the last one's summary until it is
        # closed (companion.trials.trial_state); None otherwise.
        "trial": trials_view.trial_state(trials_view.for_tracker(tracker), now),
    }
    if run is None:
        # No active run (stopped by hand, finished, or not started yet): the upgrades and the campaign
        # card are the last run's, so the page never paints what that run collected as missed. With
        # no run at all nothing is known about earlier acts, so none of them is listed as missed.
        last = tracker.last_run()
        if last is not None:
            last_visits = tracker.visits(last["id"])
            last_seen = seen_with_rewards(tracker, content, last["id"], last_visits)
            state["upgrades"] = permanent_upgrades(content, area, last_seen, last_visits, ascendancy_points(tracker, last))
            state["lastRun"] = {"id": last["id"], "character": last["character"], "class": last["class"], "status": last["status"], "ended": last["ended"]}
            end = campaign_end(content, last_seen, last_visits)
            state["campaign"] = {**campaign_summary(tracker, content, last["id"], end, last_seen, last_visits), "show": True} if end else None
        elif state["upgrades"] is not None:
            state["upgrades"]["earlier"] = []
            state["upgrades"]["earlierMissing"] = 0  # the count goes with the list it counts
        state["actDots"] = act_dots(content, area, [], state["upgrades"])
        set_goal(state, content, zone, set())
        state["hero"] = hero_signal(state)
        state["verdict"] = zone_verdict(content, area, state)
        lead(state)
        # After the campaign: maps, the session and experience per hour (companion.maps).
        if tracker.mapping() or place(area).kind in ("hub", "sanctum"):
            state["maps"] = maps_view.mapping_state(tracker, content, now)
            state["maps"]["summarySeconds"] = settings.get("companion.hideout_summary_seconds")
        return state
    pieces = tracker.afk_pieces(run["id"], clock, visits)
    if tracker.entered:
        state["zoneAfkSeconds"] = sum(piece["seconds"] for piece in pieces if piece["start"] >= tracker.entered)
    totals = act_totals(visits, clock, pieces)
    here_act = totals.get(act_of(area)) if area else None
    deaths = tracker.db.execute("select area from deaths where run_id = ?", (run["id"],)).fetchall()
    mine = run_splits(tracker, content, run["id"], clock, visits=visits)
    baseline = choose_baseline(tracker, content, run["id"], act_of(area)) if area else {"run": None, "seconds": None}
    best = baseline_splits(tracker, content, baseline["run"])
    identity = tracker.identity(run["id"])
    state["run"] = {
        "id": run["id"],
        "character": run["character"],
        "class": run["class"],
        "label": run["label"],
        "level": run["level"],
        "partial": bool(run["partial"]),
        "startArea": run["start_area"],
        "startAreaName": _area_name(tracker, content, run["start_area"]),
        "identity": identity,
        "seconds": sum(visit_seconds(v, clock) for v in visits),
        # The current act's zones and towns, measured like the report's act totals.
        "actSeconds": here_act["total"] if here_act else None,
        "actFieldSeconds": here_act["field"] if here_act else None,
        "actTownSeconds": here_act["town"] if here_act else None,
        "afkSeconds": sum(piece["seconds"] for piece in pieces),
        "actAfkSeconds": here_act["afk"] if here_act else None,
        "unknownGaps": len(tracker.unknown_gaps(run["id"])),
        "deaths": len(deaths),
        "deathsThisAct": sum(1 for row in deaths if row["area"] and act_of(row["area"]) == act_of(area)),
        # Unknown while the character itself is: an earlier character's level says nothing here.
        "levelState": None if identity["status"] == "uncertain" else _level_state(run["level"], tracker.area_level),
        # Zone level minus character level: 3 means three levels under the zone.
        "levelGap": None if identity["status"] == "uncertain" or not run["level"] or not tracker.area_level else tracker.area_level - run["level"],
        "best": baseline["seconds"],
        "baselineRun": baseline["run"],
        "passivePoints": passive_points(tracker, content, run, seen),
        "versusBest": versus_best(content, mine, best, area),
        "splits": act_splits(content, area, mine, baseline["run"], best, pieces, zone_records(tracker, content, run), played_zones(content, visits)),
        # This zone against the baseline (zone_split).
        "zone": zone_split(content, area, mine, best, zone_records(tracker, content, run)),
        # How long it took to get to this zone's bosses (zone_bosses).
        "bosses": zone_bosses(tracker, content, run, area, visits, seen) if area else [],
        # same-class when the baseline is a run of this character's base class, else any-class.
        "baselineMatch": baseline.get("match"),
        "baselineClass": baseline.get("class"),
        "uncutGems": gem_tally(content, seen, act_doc),
    }
    # Levelling advice from the route ahead (level_ahead); None while the character is uncertain.
    # Zones played (a brief hop to a later island does not count) and a brief visit ahead of the route.
    done = played_zones(content, visits)
    # Reminders go by the time since the entry, not by a clock that waits while the log is quiet.
    since = now if running else clock
    stay = since - tracker.entered if tracker.entered else None
    state["visitingAhead"] = visiting_ahead(content, area, done, stay)
    state["nextZones"] = content.next_zones(area, done=done) if area else []
    state["orderHint"] = order_hint(content, area, done)
    state["levelAdvice"] = None if identity["status"] == "uncertain" or state["visitingAhead"] else level_ahead(content, area, run["level"], done)
    state["buildPlan"] = build_plan_view.for_run(tracker, run, identity, state["run"]["passivePoints"])
    # Exits again, now that the run's steps and bosses can say which locked ones have opened.
    state["exits"] = zone_exits(content, zone, visits, state["steps"], seen) if zone else None
    # Projected act and run finish against the baseline run (projection; PROJECTION_FACTOR).
    state["run"]["projection"] = projection(
        tracker, content, run, area, state["run"]["splits"], state["run"]["actSeconds"], state["run"]["seconds"], zone_records(tracker, content, run)
    ) if area else None
    ascendancy = ascendancy_points(tracker, run)
    state["upgrades"] = permanent_upgrades(content, area, seen, visits, ascendancy)
    plan_state = state["buildPlan"] if state["buildPlan"] and not state["buildPlan"].get("mismatch") else None
    state["nextTrial"] = next_trial(content, area, seen, visits, ascendancy, run["level"], plan_state) if area else None
    known_level = run["level"] if identity["status"] != "uncertain" else None
    state["bossPrep"] = boss_prep(content, area, known_level, plan_state, seen) if area else None
    # What the zone just left still had to do (left_behind), and the act finished last (act_summary).
    state["leftBehind"] = left_behind(tracker, content, run["id"], visits, seen, ascendancy, since)
    finished = finished_act(visits)
    state["lastAct"] = act_summary(tracker, content, run["id"], finished, seen) if finished else None
    # The end of the acts the notes know (campaign_end): a calm card instead of a hunt for a next zone.
    end = campaign_end(content, seen, visits)
    if end is not None:
        campaign = campaign_summary(tracker, content, run["id"], end, seen, visits)
        boss_zone = content.canonical(((content.final_act() or {}).get("actBoss") or {}).get("zone") or "")
        # Where the act ends and where one rests after it; a zone played beyond it has its own things to say.
        after = clock >= end["at"] and (not area or content.canonical(area) == boss_zone or (is_town(area) and act_of(area) in (end["act"], OTHER)))
        state["campaign"] = {**campaign, "show": bool(after)}
    else:
        state["campaign"] = None
    # Round trips under way in this act, and the link to show here ("Before you leave: ...").
    chains = active_chains(tracker, content, run["id"], area, visits, seen) if area else []
    state["chains"] = chains
    state["chainLink"] = chain_link_here(content, chains, area) if area else None
    set_goal(state, content, zone, done)
    if is_town(area):
        here_key = content.canonical(area)
        state["rewardsToCollect"] = [
            *state["rewardsToCollect"],
            *(
                {"name": chain["quest"], "reward": chain["links"][chain["due"]]["do"], "zone": chain["links"][chain["due"]]["atName"], "status": "chain",
                 "chain": chain["id"], "link": chain["due"], "index": chain["due"] + 1, "total": chain["total"]}
                for chain in chains
                if chain["links"][chain["due"]]["at"] == here_key
            ),
        ]
    unknown = unrecognised_rewards(tracker, content, run["id"], visits)
    mine_unknown = [item for item in unknown if (content.act(item["area"] or "") or {}) is act_doc]
    if state["upgrades"] is not None and mine_unknown:
        state["upgrades"]["unrecognised"] = mine_unknown
    state["unrecognisedRewards"] = unknown
    if state["run"]["splits"] is None and area and not is_town(area) and is_campaign(area) and not act_doc:
        state["run"]["splits"] = provisional_splits(tracker, content, area, mine, best, visits)
    elif state["run"]["splits"] and state["noNotes"] and all(z["area"] != area for z in state["run"]["splits"]["zones"]):
        # A zone of a known act the notes lack: one segment at the end of the strip, after the route.
        own = mine.get(area)
        state["run"]["splits"]["zones"].append(
            {"area": area, "name": state["zoneName"], "shortName": state["zoneName"], "status": "current", "seconds": own["seconds"] if own else None,
             "afkSeconds": 0.0, "atEntry": own["atEntry"] if own else None, "anyOrder": False, "best": None, "bestAtEntry": None, "record": None, "unknown": True}
        )
    records = zone_records(tracker, content, run)
    route = list(dict.fromkeys(content.canonical(zone_id) for zone_id in act_doc.get("route") or []))
    best_possible = sum(records[zone_id] for zone_id in route) if route and all(zone_id in records for zone_id in route) else None
    projected = (state["run"]["projection"] or {}).get("act") or {}
    state["run"]["paceBar"] = pace_bar(
        state["run"]["actSeconds"], baseline["seconds"], state["run"]["versusBest"].get("entryDelta"), projected.get("eta"), best_possible
    )
    if is_town(area):
        state["rewardsToCollect"] = rewards_to_collect(tracker, content, run, seen, visits) + state["rewardsToCollect"]
        ups = state["upgrades"] or {}
        missed = [item for item in [*(ups.get("items") or []), *(item for group in ups.get("earlier") or [] for item in group["items"])] if item["status"] == "missed"]
        state["goBack"] = go_back(content, missed, go_back_times(tracker, content, run, visits)) if missed else []
    here = zone.get("id")
    for boss in act_doc.get("sideBosses") or []:
        progress = boss_progress(boss, seen.get(boss.get("name")))
        at_here = bool(here) and content.canonical(boss.get("zone") or "") == here
        status = "done" if progress in ("confirmed", "collected") else "encountered" if progress == "encountered" else "here" if at_here else "pending"
        state["sideBosses"].append(
            {
                "name": boss.get("name"),
                "zone": content.zone_name(boss.get("zone", "")),
                "here": at_here,
                "reward": boss.get("reward"),
                "upgrade": boss.get("upgrade"),
                "kind": upgrade_kind(boss),
                "verdict": boss.get("verdict"),
                "status": status,
                "progress": progress,
                "confidence": boss.get("confidence"),
                "manual": boss.get("detect") == "manual",
                "gems": boss.get("gems") or [],
            }
        )
    # Done with this zone: every step is done and no side boss here that must be done is still open
    # (only the player's confirmation counts; a boss heard in the log may not have been beaten).
    open_must = any(
        content.canonical(boss.get("zone") or "") == here and boss.get("verdict") == "must" and boss_progress(boss, seen.get(boss.get("name"))) not in ("confirmed", "collected")
        for boss in act_doc.get("sideBosses") or []
    )
    # Advice to skip something is not work to do, so it never holds a zone open.
    steps = [step for step in state["steps"] if step.get("kind") != "skip"]
    state["zoneComplete"] = bool(here) and bool(steps) and all(step["status"] == "done" for step in steps) and not open_must
    state["actDots"] = act_dots(content, area, visits, state["upgrades"])
    if state["noNotes"]:
        # A zone the notes do not have is added at the end of the strip, never inside the act's route.
        state["actDots"].append({"zone": area, "name": state["zoneName"], "state": "current", "mark": None, "ups": [], "unknown": True})
    state["hero"] = hero_signal(state)
    state["verdict"] = zone_verdict(content, area, state)
    lead(state)
    return state


def set_goal(state: dict[str, Any], content: Content, zone: dict[str, Any], done: set[str]) -> None:
    """The zone's goal (zone_goal), its step as the current one, and the item to kill for while it leads.
    done holds the zones the run has played, which are not where to go next."""
    ahead = content.next_zones(zone["id"], 99, done) if zone.get("id") else []
    following = next((item for item in ahead if item["id"] not in done), None)
    goal = zone_goal(content, zone, state["steps"], state["exits"], following, state.get("chainLink"))
    state["goal"] = goal
    for step in state["steps"]:
        if goal and step["index"] == goal["step"]:
            step["status"] = "current"
    state["drop"] = open_drop(state["steps"], goal)


def lead(state: dict[str, Any]) -> None:
    """Make the goal the one instruction every surface shows (the takeover on entering, the zone card, the
    glasses): advice to farm here, or the known campaign's end, comes before the route's step, which stays
    the current one in the list. A zone whose notes give no goal has its upgrade, else its name."""
    verdict, goal = state["verdict"], state["goal"]
    if verdict["kind"] in ("farm-here", "campaign"):
        state["goal"] = {"step": goal["step"] if goal else None, "text": verdict["headline"], "at": None, "note": None}
    elif goal is None and state["mode"] == "field" and state["area"]:
        # A new zone has only its id until the loading screen names it.
        name = state["zoneName"] if state["zoneName"] != state["area"] else "Push on"
        state["goal"] = {"step": None, "text": verdict["headline"] if verdict["kind"] == "collect" else name, "at": None, "note": None}


def chain_progress(content: Content, chain: dict[str, Any], visits: list[Any], seen: dict[str, Any], marks: dict[str, bool] | None = None) -> dict[str, Any]:
    """Where a round trip (an act's chains) stands. A link is done by a tap (marks, which also undo),
    by what the log shows (detect: the boss heard or confirmed, the upgrade collected, the zone
    entered), when a later link is done (they happen in order), or when the run went on from the
    link's place to the next link's place after the links before it. due is the index of the first
    link still to do (None when all are done); started says the first link is done."""
    marks = marks or {}
    links = chain["links"]
    entries = [visit for visit in visits if visit["reason"] != "resume"]
    places = [content.canonical(visit["area"]) for visit in entries]

    def detected(link: dict[str, Any]) -> bool:
        when = link.get("detect") or {}
        if when.get("upgrade") and boss_progress(content.side_boss(when["upgrade"]) or {}, seen.get(when["upgrade"])) in ("confirmed", "collected"):
            return True
        if when.get("boss") and boss_done(content, when["boss"], seen):
            return True
        return bool(when.get("zone")) and content.canonical(when["zone"]) in places

    done = [marks[str(index)] if marks.get(str(index)) is not None else detected(link) for index, link in enumerate(links)]
    latest = max((index for index, flag in enumerate(done) if flag), default=-1)
    for index in range(latest):
        if marks.get(str(index)) is None:
            done[index] = True
    position = 0
    for index, link in enumerate(links):
        at = content.canonical(link["at"])
        found = next((k for k in range(position, len(places)) if places[k] == at), None)
        if done[index]:
            position = found if found is not None else position
            continue
        if found is None or index + 1 >= len(links) or marks.get(str(index)) is not None:
            break
        following = content.canonical(links[index + 1]["at"])
        later = next((k for k in range(found + 1, len(places)) if places[k] == following and following != at), None)
        if later is None:
            break
        done[index], position = True, later
    due = next((index for index, flag in enumerate(done) if not flag), None)
    return {
        "id": chain["id"],
        "quest": chain["quest"],
        "optional": bool(chain.get("optional")),
        "total": len(links),
        "due": due,
        "started": bool(done[0]),
        "links": [{"at": content.canonical(link["at"]), "atName": content.zone_name(link["at"]), "do": link["do"], "detect": link.get("detect"), "pickup": bool(link.get("pickup")), "done": flag} for link, flag in zip(links, done)],
    }


def active_chains(tracker: Tracker, content: Content, run_id: int, area: str, visits: list[Any], seen: dict[str, Any]) -> list[dict[str, Any]]:
    """The round trips of the act being played that are under way or due: an optional one only once
    its first link is done, a finished one never."""
    act_doc = content.act(area) or {}
    out = []
    for chain in act_doc.get("chains") or []:
        progress = chain_progress(content, chain, visits, seen, tracker.step_marks(run_id, f"chain:{chain['id']}"))
        if progress["due"] is None or (progress["optional"] and not progress["started"]):
            continue
        out.append(progress)
    return out


def chain_link_here(content: Content, chains: list[dict[str, Any]], area: str) -> dict[str, Any] | None:
    """The round-trip link to show in this zone or town, as the zone's top objective: the due link
    when it happens here ("Before you leave: talk to Dannig" in town), else, right after a link done
    here, where to go next ("Then: return to Kingsmarch"). index is the link's number from 1."""
    here = content.canonical(area)
    for chain in chains:
        due = chain["due"]
        link = chain["links"][due]
        base = {"chain": chain["id"], "quest": chain["quest"], "link": due, "index": due + 1, "total": chain["total"], "do": link["do"], "detect": link["detect"], "pickup": link.get("pickup", False), "at": link["at"], "atName": link["atName"]}
        if link["at"] == here:
            return {**base, "when": "now", "words": f"Before you leave: {link['do']}" if is_town(area) else link["do"]}
        if due > 0 and chain["links"][due - 1]["at"] == here:
            words = f"Then: return to {link['atName']}" if is_town(link["at"]) else f"Then: {link['do']}"
            return {**base, "when": "then", "words": words}
    return None


def _version_hint(content: Content) -> dict[str, Any] | None:
    cache = content.__dict__.setdefault("_version_hint", {})
    if "hint" not in cache:
        from .unknown import content_version_hint

        try:
            cache["hint"] = content_version_hint(content)
        except Exception:  # noqa: BLE001 - a hint must never break the page
            cache["hint"] = None
    return cache["hint"]


def provisional_splits(
    tracker: Tracker, content: Content, area: str, mine: dict[str, dict[str, float]], best: dict[str, dict[str, float]], visits: list[Any]
) -> dict[str, Any]:
    """Splits for an act the notes do not have (a later patch's Act 5): its zones in the order the run
    entered them, with their area level and name from the log, each against the baseline run where
    that run went through the same zone."""
    act = act_of(area)
    order = list(dict.fromkeys(v["area"] for v in visits if act_of(v["area"]) == act and not is_town(v["area"])))
    if area not in order:
        order.append(area)
    levels = {v["area"]: v["area_level"] for v in visits}
    zones = []
    for zone_id in order:
        own, other = mine.get(zone_id), best.get(zone_id) or {}
        zones.append(
            {
                "area": zone_id,
                "name": _area_name(tracker, content, zone_id),
                "shortName": _area_name(tracker, content, zone_id),
                "status": "current" if zone_id == area else "done",
                "seconds": own["seconds"] if own else None,
                "afkSeconds": 0.0,
                "atEntry": own["atEntry"] if own else None,
                "anyOrder": False,
                "best": other.get("seconds") or None,
                "bestAtEntry": other.get("atEntry"),
                "record": None,
                "areaLevel": levels.get(zone_id),
                "unknown": True,
            }
        )
    return {"act": act_title(area) or _area_name(tracker, content, area), "current": area, "baselineRun": None, "hasBest": any(zone["best"] is not None for zone in zones), "zones": zones, "provisional": True}


def gem_tally(content: Content, seen: dict[str, dict[str, Any]], act_doc: dict[str, Any] | None) -> dict[str, int]:
    """Uncut gems from side objectives in the acts reached so far (up to and including the current
    one): how many the player has confirmed and how many there were to get."""
    collected = available = 0
    for act in content.acts:
        for boss in act.get("sideBosses") or []:
            count = len(boss.get("gems") or [])
            available += count
            if boss_progress(boss, seen.get(boss.get("name"))) in ("confirmed", "collected"):
                collected += count
        if act_doc and act.get("act") == act_doc.get("act"):
            break  # past the current act; outside the campaign every act counts
    return {"collected": collected, "available": available}


def ascendancy_points(tracker: Tracker, run: Any) -> int:
    """Ascendancy nodes the log shows allocated in this run (each trial gives two points)."""
    _sets, ascendancy = build_plan_view.node_sets(build_plan_view.load(), run["level"] or 1)
    return sum(1 for node in tracker.passive_counts(run["id"]) if node in ascendancy or _ASCENDANCY_NODE.match(node))


def _trials_by_log(content: Content, first: dict[str, float], ascendancy: int) -> set[str]:
    """The ascendancy trials the log's ascendancy points account for: the trials entered first take
    them (first: when the run first entered each zone)."""
    trials = [boss for act in content.acts for boss in act.get("sideBosses") or [] if isinstance(boss.get("ascendancy"), int)]
    trials.sort(key=lambda boss: first.get(content.canonical(boss.get("zone") or ""), float("inf")))
    done: set[str] = set()
    left = ascendancy
    for boss in trials:
        if boss["ascendancy"] <= left:
            done.add(boss["name"])
            left -= boss["ascendancy"]
    return done


def next_trial(
    content: Content, area: str, seen: dict[str, Any], visits: list[Any], ascendancy: int, level: int | None, plan: dict[str, Any] | None
) -> dict[str, Any] | None:
    """The next ascendancy trial not done yet (content order), for the zone view: where it is, its
    area level, the key item it needs and where that drops, the level the exported build plan takes
    those points at (planLevel) and the plan's check at the character's level. now: the player is in
    the trial or one step from it (its act's town, the zone with its entrance). ready: the character
    is at least the trial's level and the plan's level for it (when there is a plan) and the plan's
    check is not danger. None once every trial is done."""
    first: dict[str, float] = {}
    for visit in visits:
        first.setdefault(content.canonical(visit["area"]), visit["entered"])
    by_log = _trials_by_log(content, first, ascendancy)
    trials = [boss for act in content.acts for boss in act.get("sideBosses") or [] if isinstance(boss.get("trial"), dict)]
    done = 0
    for boss in trials:
        row = seen.get(boss["name"])
        undone = row is not None and row.get("confirmed") == 0
        if boss_progress(boss, row) in ("confirmed", "collected") or (boss["name"] in by_log and not undone):
            done += 1
            continue
        trial = boss["trial"]
        levels = build_plan_view.ascendancy_levels(build_plan_view.load()) if plan else []
        plan_level = levels[done] if done < len(levels) else None
        check = (plan or {}).get("check") or {}
        here = content.canonical(area) if area else ""
        ready = bool(level) and level >= trial["areaLevel"] and (plan_level is None or level >= plan_level) and check.get("verdict") != "danger"
        # The log cannot see the key item: only a confirmed kill of a side boss that gives it says the
        # player holds one; otherwise possession is unknown (None), never assumed.
        bosses = {b["name"]: b for act in content.acts for b in act.get("sideBosses") or []}
        held = any(boss_progress(bosses.get(name) or {}, seen.get(name)) in ("confirmed", "collected") for name in trial.get("keyBosses") or [])
        return {
            "name": boss["name"],
            "zone": content.canonical(boss["zone"]),
            "zoneName": content.zone_name(boss["zone"]),
            "areaLevel": trial["areaLevel"],
            "key": trial.get("key"),
            "keyFrom": trial.get("keyFrom"),
            "keyHeld": True if held else None,
            "keyHere": bool(here) and here in {content.canonical(zone_id) for zone_id in trial.get("keyZones") or []},
            "number": done + 1,
            "level": level,
            "planLevel": plan_level,
            "check": {"verdict": check.get("verdict"), "danger": check.get("danger")} if check else None,
            "ready": ready,
            "now": here in {content.canonical(zone_id) for zone_id in trial.get("near") or []},
        }
    return None


def act_skips(content: Content, area: str) -> list[dict[str, Any]]:
    """What can be left out in this act because nothing later needs it: the side objectives with verdict
    skip and the act's canSkip, each {what, zone, zoneName, lose, here}. here is also true in the zone
    the way into it starts from."""
    act_doc = content.act(area) or {}
    zone = content.zone(area) or {}
    near = {content.canonical(area), *(content.canonical(step["zone"]) for step in zone.get("steps") or [] if isinstance(step, dict) and step.get("zone") and (step.get("optional") or step.get("kind") == "skip"))}

    def lose(boss: dict[str, Any]) -> str:
        gems = [f"an uncut {gem['type']} gem" + (f" (level {gem['level']})" if gem.get("level") else "") for gem in boss.get("gems") or []]
        return str(boss.get("lose") or " and ".join(gems) or boss.get("reward") or "nothing lasting")

    items = [{"what": boss["name"], "zone": boss.get("zone"), "lose": lose(boss)} for boss in act_doc.get("sideBosses") or [] if boss.get("verdict") == "skip"]
    items += act_doc.get("canSkip") or []
    order = [content.canonical(zone_id) for zone_id in act_doc.get("route") or []]
    # A side zone stands where its way in is.
    way_in = {content.canonical(step["zone"]): zone_id for zone_id, notes in (act_doc.get("zones") or {}).items() for step in notes.get("steps") or [] if isinstance(step, dict) and step.get("zone")}

    def place(zone_id: str) -> int:
        at = zone_id if zone_id in order else way_in.get(zone_id)
        return order.index(at) if at in order else len(order)

    out = [{**item, "zone": content.canonical(item["zone"]), "zoneName": content.zone_name(item["zone"]), "here": content.canonical(item["zone"]) in near} for item in items if item.get("zone")]
    return sorted(out, key=lambda item: place(item["zone"]))


def permanent_upgrades(
    content: Content, area: str, seen: dict[str, Any], visits: list[Any], ascendancy: int = 0
) -> dict[str, Any] | None:
    """The side objectives with a permanent reward (content's upgrade field) for the current act, and
    the ones still not done in the acts before it, with where each one stands:

    done: the player confirmed it, or the log heard the boss (see boss_progress); an ascendancy
    trial also counts as done once the log shows its ascendancy points allocated. here: it is in the
    zone the player is in now. missed: its zone is behind the player, or its act is. open: still ahead.

    A zone on the act's route is behind once the run has entered a route zone that first comes after
    the zone's last place on the route; a zone off the route (a side cave, a trial) is behind once the
    run entered it and left. None outside the acts the content covers."""
    act_doc = content.act(area)
    if not act_doc:
        return None
    here = content.canonical(area)
    first: dict[str, float] = {}
    for visit in visits:
        first.setdefault(content.canonical(visit["area"]), visit["entered"])
    route = [content.canonical(zone_id) for zone_id in act_doc.get("route") or []]
    # In an act played from a hub, a brief hop to a later island does not move the run past the
    # islands before it, and an any-order island is never passed by while the act is being played.
    hub = bool(act_doc.get("anyOrder"))
    played = played_zones(content, visits) | {here} if hub else set(first)
    grouped = {zone_id for leg in content.legs(act_doc) for zone_id in leg}
    reached = max((route.index(zone_id) for zone_id in played if zone_id in route), default=-1)
    by_log = _trials_by_log(content, first, ascendancy)

    def entry(boss: dict[str, Any], behind: bool) -> dict[str, Any]:
        row = seen.get(boss["name"])
        progress = boss_progress(boss, row)
        zone_id = content.canonical(boss.get("zone") or "")
        at_here = bool(here) and zone_id == here
        # The player's word that it is not done (confirmed = 0) wins over the ascendancy points too.
        undone = row is not None and row.get("confirmed") == 0
        if progress in ("confirmed", "collected") or (boss["name"] in by_log and not undone):
            status = "done"
        elif at_here:
            status = "here"
        elif behind:
            status = "missed"
        elif hub and zone_id in grouped:
            status = "missed" if zone_id in played and zone_id != here and all(z in played for leg in content.legs(act_doc) if zone_id in leg for z in leg) else "open"
        elif zone_id in route:
            last = len(route) - 1 - route[::-1].index(zone_id)
            status = "missed" if reached > last else "open"
        elif not route:
            # An act without a route (the interludes): no order to be behind in, so nothing is missed yet.
            status = "open"
        else:
            status = "missed" if zone_id in first else "open"
        return {
            "name": boss["name"],
            "upgrade": boss["upgrade"],
            "kind": upgrade_kind(boss),
            "reward": boss.get("reward"),
            "zone": zone_id,
            "zoneName": content.zone_name(zone_id),
            "here": at_here,
            "status": status,
            "progress": progress,
            "manual": boss.get("detect") == "manual",
            # Done by the log alone (an announced reward, or ascendancy points), not by a tap.
            "auto": status == "done" and (bool(row and row.get("detected")) or progress not in ("confirmed", "collected")),
            "verdict": boss.get("verdict"),
            "confidence": boss.get("confidence"),
            # A choice upgrade: its options ({id, label, kind}), the one line saying them (pick), and
            # once the log has said which was picked, that option (choice: {id, label}).
            "options": [{key: option.get(key) for key in ("id", "label", "kind")} for option in boss.get("options") or []] or None,
            "pick": pick_words(boss),
            "choice": {"id": row["choice"], "label": row.get("choiceLabel")} if row and row.get("choice") else None,
        }

    items = [entry(boss, False) for boss in act_doc.get("sideBosses") or [] if boss.get("upgrade")]
    earlier = []
    number = act_doc.get("act")
    for act in content.acts:
        if not (isinstance(act.get("act"), int) and isinstance(number, int) and act["act"] < number):
            continue
        left_open = [entry(boss, True) for boss in act.get("sideBosses") or [] if boss.get("upgrade")]
        left_open = [item for item in left_open if item["status"] != "done"]
        if left_open:
            earlier.append({"act": act.get("title") or f"Act {act['act']}", "items": left_open})
    count = lambda *statuses: sum(1 for item in items if item["status"] in statuses)  # noqa: E731
    return {
        "act": act_doc.get("title"),
        "items": items,
        # done, open (here or still ahead) and missed count this act's items only, so they add up to
        # total: the page's "done of total this act" and its "open · missed" line are one set.
        "done": count("done"),
        "open": count("open", "here"),
        "missed": count("missed"),
        "total": len(items),
        "earlier": earlier,
        # What earlier acts left, a separate count the page labels as earlier acts.
        "earlierMissing": sum(len(group["items"]) for group in earlier),
        "ascendancy": ascendancy,
    }


def _compact_state(state: dict[str, Any]) -> dict[str, Any]:
    run = state.get("run")
    out = {
        key: state.get(key)
        for key in ("area", "zoneName", "act", "areaLevel", "mode", "zoneSeconds", "objective", "goal", "nextZones", "rewardsToCollect", "observation", "afk", "filterRefresh", "filterWarning", "buildPlan", "exits", "levelling", "levelAdvice", "nextTrial", "hero", "verdict", "goBack", "bossPrep", "trial")
    }
    out["steps"] = [{"id": step["id"], "text": step.get("text"), "status": step["status"]} for step in state.get("steps") or []]
    out["sideBosses"] = [{key: boss.get(key) for key in ("name", "zone", "progress", "verdict", "confidence", "gems")} for boss in state.get("sideBosses") or []]
    upgrades = state.get("upgrades")
    brief = lambda item: {key: item.get(key) for key in ("name", "upgrade", "zoneName", "status")}  # noqa: E731
    out["upgrades"] = (
        {
            "act": upgrades["act"],
            "items": [brief(item) for item in upgrades["items"]],
            "earlier": [{"act": group["act"], "items": [brief(item) for item in group["items"]]} for group in upgrades["earlier"]],
        }
        if upgrades
        else None
    )
    if run:
        keep = ("id", "character", "class", "level", "levelState", "levelGap", "projection", "partial", "identity", "seconds", "actSeconds", "afkSeconds", "deaths", "baselineRun", "best", "versusBest", "passivePoints", "unknownGaps", "uncutGems")
        out["run"] = {key: run.get(key) for key in keep}
    else:
        out["run"] = None
    return out


def snapshot(
    tracker: Tracker,
    content: Content,
    now: float | None = None,
    filter_stage: Callable[[str | None, int], dict[str, Any] | None] | None = None,
    detail: str = "full",
) -> dict[str, Any]:
    """The live state as the page, the MCP tools and the CLI all see it, with how fresh it is:
    observation.ageSeconds since the last log line, whether the game looks to be running and
    whether a companion server is following the log (without one, nothing new is being read)."""
    if detail not in ("compact", "full"):
        raise ValueError("detail must be 'compact' or 'full'")
    now = now or time.time()
    state = live_state(tracker, content, now=now, filter_stage=filter_stage)
    state["observation"] = tracker.observation(now)
    return _compact_state(state) if detail == "compact" else state


def resolve_run(tracker: Tracker, run: str | int | None) -> int:
    """A run id from a number, 'last' (the most recent run that is not active) or 'current'."""
    if run is None or str(run) in ("last", "current"):
        rows = tracker.runs()
        wanted = [row for row in rows if (row["status"] == "active") == (str(run) == "current")]
        if not wanted:
            raise KeyError(f"No {run or 'last'} run recorded yet")
        return int(wanted[0]["id"])
    return int(run)


# Reports


def split_order(act_doc: dict[str, Any], route: list[str], extra: list[str]) -> list[str]:
    """The act's route with the other zones a run went into placed where they sit on the way: each
    one goes after the last route zone listed before it in the act's content (Mud Burrow, listed
    after Clearfell, follows Clearfell). Zones the content does not list go last, in the order given."""
    listed = list((act_doc.get("zones") or {}).keys())
    after: dict[str | None, list[str]] = {}
    for zone_id in extra:
        anchor = None
        if zone_id in listed:
            earlier = [other for other in listed[: listed.index(zone_id)] if other in route]
            anchor = earlier[-1] if earlier else ""
        after.setdefault(anchor, []).append(zone_id)
    out = list(after.pop("", []))
    for zone_id in route:
        out.append(zone_id)
        out.extend(after.pop(zone_id, []))
    for rest in after.values():
        out.extend(rest)
    return out


def _report_split(
    content: Content,
    act: str,
    rows: list[dict[str, Any]],
    baseline: int | None,
    best: dict[str, dict[str, float]],
    records: dict[str, float] | None = None,
    ups: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """One act of a run as a split bar: the act's route in order, then any other zone the run went
    into, each against the act's baseline run, with the fastest time over the other runs (record:
    beating it is a personal best) and the zone's permanent upgrades (zone_upgrades)."""
    mine: dict[str, dict[str, Any]] = {}
    for row in rows:
        entry = mine.setdefault(content.canonical(row["area"]), {"seconds": 0, "afkSeconds": 0})
        entry["seconds"] += row["seconds"]
        entry["afkSeconds"] += row["afkSeconds"]
    # The act's content comes from any zone of the run the content knows, not only the first one.
    act_doc = next((found for found in (content.act(row["area"]) for row in rows) if found), None) or {}
    route = [zone_id for zone_id in dict.fromkeys(content.canonical(z) for z in act_doc.get("route") or []) if act_of(zone_id) == act]
    zones = []
    for zone_id in split_order(act_doc, route, [zone_id for zone_id in mine if zone_id not in route]):
        own, other = mine.get(zone_id), (best.get(zone_id) or {}).get("seconds")
        zones.append(
            {
                "area": zone_id,
                "name": content.zone_name(zone_id),
                "shortName": content.short_name(zone_id),
                "status": "done" if own else "todo",
                "seconds": own["seconds"] if own else None,
                "afkSeconds": own["afkSeconds"] if own else 0,
                "best": round(other) if other else None,
                "record": round((records or {})[zone_id]) if (records or {}).get(zone_id) else None,
                "ups": (ups or {}).get(zone_id, []),
            }
        )
    return {"act": act, "title": act_doc.get("title") or act, "baselineRun": baseline, "hasBest": any(zone["best"] is not None for zone in zones), "zones": zones}


def _act_pace(split: dict[str, Any], baseline_seconds: float | None, finished: bool) -> dict[str, Any]:
    """An act's timing for the report: its baseline time; delta, the act's time against that for a
    finished act, or for an act still being played the time gained or lost over its finished zones
    with a baseline time (the delta at this point); and bestPossible, the sum of the zone records
    over the act's route when every zone has one."""
    zones = split["zones"]
    if finished:
        delta = split["seconds"] - baseline_seconds if baseline_seconds is not None else None
    else:
        timed = [zone for zone in zones if zone["status"] == "done" and zone["best"] is not None and zone["seconds"] is not None]
        delta = sum(zone["seconds"] - zone["best"] for zone in timed) if timed else None
    records = [zone.get("record") for zone in zones]
    return {
        "finished": finished,
        "baseline": round(baseline_seconds) if baseline_seconds is not None else None,
        "delta": round(delta) if delta is not None else None,
        "bestPossible": round(sum(r for r in records if r)) if records and all(records) else None,
    }


def run_evidence(tracker: Tracker, content: Content, run_id: int, end: float, visits: list[Any]) -> dict[str, Any]:
    """What the log shows about where a run's time went, per area: its zone times (entries,
    resumes, levels), AFK pieces and deaths. The run report and the end-of-act card both read it."""
    pieces = tracker.afk_pieces(run_id, until=end, visits=visits)
    afk_by_area: dict[str, float] = {}
    for piece in pieces:
        afk_by_area[piece["area"]] = afk_by_area.get(piece["area"], 0.0) + piece["seconds"]
    death_rows = [dict(row) for row in tracker.db.execute("select time, area, char_level from deaths where run_id = ?", (run_id,))]
    deaths_by_area: dict[str, int] = {}
    for death in death_rows:
        death["zone"] = content.zone_name(death["area"] or "")
        deaths_by_area[death["area"]] = deaths_by_area.get(death["area"], 0) + 1
    return {
        "zones": tracker.zone_times(run_id, until=end),
        "pieces": pieces,
        "afkByArea": afk_by_area,
        "deaths": death_rows,
        "deathsByArea": deaths_by_area,
    }


def zone_rows(
    content: Content, evidence: dict[str, Any], best_by_act: dict[str, dict[str, dict[str, float]]]
) -> tuple[list[dict[str, Any]], dict[str, dict[str, float]]]:
    """One row per zone of a run (run_evidence) against its act's baseline splits, with the evidence
    of why time went there, and per act the time in its towns and the trips to them."""
    rows: list[dict[str, Any]] = []
    towns: dict[str, dict[str, float]] = {}
    for area, entry in sorted(evidence["zones"].items(), key=lambda item: item[1]["first"]):
        act = act_of(area)
        if is_town(area):
            town = towns.setdefault(act, {"seconds": 0.0, "trips": 0})
            town["seconds"] += entry["seconds"]
            town["trips"] += entry["entries"]
            continue
        other = (best_by_act.get(act) or {}).get(content.canonical(area))
        best = other["seconds"] if other and other["seconds"] > 0 else None
        rows.append(
            {
                "area": area,
                "zone": content.zone_name(area),
                "act": act,
                "seconds": round(entry["seconds"]),
                "afkSeconds": round(evidence["afkByArea"].get(area, 0)),
                "best": round(best) if best is not None else None,
                "lost": round(entry["seconds"] - best) if best is not None else 0,
                "entries": entry["entries"],
                "reentries": max(entry["entries"] - 1, 0),
                "resumes": entry["resumes"],
                "deaths": evidence["deathsByArea"].get(area, 0),
                "areaLevel": entry["areaLevel"],
                "charLevel": entry["charLevel"],
                "underLevelled": _level_state(entry["charLevel"], entry["areaLevel"]) == "under",
            }
        )
    return rows, towns


def baseline_towns(tracker: Tracker, run_id: int | None) -> dict[str, dict[str, float]]:
    """Per act, the time a run (the baseline) spent in the act's towns and its trips to them."""
    if run_id is None:
        return {}

    def compute() -> dict[str, dict[str, float]]:
        towns: dict[str, dict[str, float]] = {}
        for area, entry in tracker.zone_times(run_id).items():
            if is_town(area):
                town = towns.setdefault(act_of(area), {"seconds": 0.0, "trips": 0})
                town["seconds"] += entry["seconds"]
                town["trips"] += entry["entries"]
        return towns

    active = tracker.active_run()
    if active is not None and active["id"] == run_id:
        return compute()
    return _history(tracker, ("towns", run_id), compute)


def zone_differences(content: Content, rows: list[dict[str, Any]], act: str | None = None, limit: int = 8, minimum: float = 0) -> list[dict[str, Any]]:
    """The zones (zone_rows) that lost more than minimum seconds against the baseline, most first,
    with the log's evidence of why and the zone's route advice: the agent report's differences and
    the coaching on the end-of-act card come from this one place."""
    differences = []
    for row in sorted(rows, key=lambda row: -(row["lost"] or 0)):
        if (act is not None and row["act"] != act) or row["best"] is None or row["lost"] <= minimum:
            continue
        zone = content.zone(row["area"]) or {}
        evidence = {
            "reentries": row["reentries"],
            "deaths": row["deaths"],
            "underLevelled": row["underLevelled"],
            "afkSeconds": row["afkSeconds"],
            "resumesAfterUnknownGap": row["resumes"],
        }
        differences.append(
            {
                "area": row["area"],
                "zone": row["zone"],
                "act": row["act"],
                "seconds": row["seconds"],
                "baselineSeconds": row["best"],
                "lost": row["lost"],
                "evidence": {key: value for key, value in evidence.items() if value},
                "route": zone.get("route"),
                "objective": zone.get("objective"),
                "tip": (zone.get("tips") or [None])[0],
            }
        )
        if len(differences) == limit:
            break
    return differences


COACH_LIMIT = 3  # zones named per act on the end-of-act card and in the run report
COACH_MIN_LOSS = 15  # seconds lost against the baseline below which a zone is not worth a line
COACH_AFK_SECONDS = 30  # AFK in a zone below this is not named as a reason


def _mmss(seconds: float) -> str:
    seconds = round(seconds)
    return f"{seconds // 60}:{seconds % 60:02d}"


def coach_reasons(row: dict[str, Any]) -> list[str]:
    """The reasons the log can show for time lost in a zone (a zone_rows row), in a few words each."""
    reasons = []
    if row["reentries"]:
        reasons.append(f"{row['reentries']} re-entr{'y' if row['reentries'] == 1 else 'ies'}")
    if row["deaths"]:
        reasons.append(f"{row['deaths']} death{'s' if row['deaths'] != 1 else ''}")
    if row["underLevelled"]:
        reasons.append(f"under-levelled ({row['charLevel']} in a level {row['areaLevel']} zone)")
    if row["afkSeconds"] >= COACH_AFK_SECONDS:
        reasons.append(f"AFK {_mmss(row['afkSeconds'])}")
    return reasons


def coach_tip(zone: dict[str, Any], evidence: dict[str, Any]) -> str | None:
    """One concrete tip from the zone's notes that fits what the log shows: the way out for a zone
    entered again and again, a levelling tip for an under-levelled one, a fight tip after deaths;
    else the zone's first tip, its exit rule or its objective."""
    tips = [str(tip) for tip in zone.get("tips") or []]
    rule = ((zone.get("layout") or {}).get("exit") or {}).get("rule")
    rule = rule[:1].upper() + rule[1:] if rule else None

    def about(*words: str) -> str | None:
        return next((tip for tip in tips if any(word in tip.lower() for word in words)), None)

    if evidence.get("reentries") and rule:
        return rule
    found = None
    if evidence.get("underLevelled"):
        found = about("level", "xp")
    if found is None and evidence.get("deaths"):
        found = about("resist", "dodge", "flask", "tag", "avoid", "careful", "boss")
    return found or (tips[0] if tips else None) or rule or zone.get("objective")


def coaching(
    content: Content,
    rows: list[dict[str, Any]],
    act: str,
    towns: dict[str, dict[str, float]] | None = None,
    base_towns: dict[str, dict[str, float]] | None = None,
    limit: int = COACH_LIMIT,
) -> list[dict[str, Any]]:
    """Where an act lost time against its baseline run: the top zones (zone_differences, the same
    evidence as the agent report), each with the reasons the log shows (coach_reasons; empty when
    the log shows none) and one tip from the zone's notes, and the act's towns when the run spent
    COACH_MIN_LOSS seconds more there than the baseline did (long town trips)."""
    by_area = {row["area"]: row for row in rows}
    items = []
    for diff in zone_differences(content, rows, act, limit=limit, minimum=COACH_MIN_LOSS):
        items.append(
            {
                "area": diff["area"],
                "zoneName": diff["zone"],
                "seconds": diff["seconds"],
                "baseline": diff["baselineSeconds"],
                "lost": diff["lost"],
                "reasons": coach_reasons(by_area[diff["area"]]),
                "tip": coach_tip(content.zone(diff["area"]) or {}, diff["evidence"]),
                "town": False,
            }
        )
    mine, theirs = (towns or {}).get(act), (base_towns or {}).get(act)
    if mine and theirs and mine["seconds"] - theirs["seconds"] > COACH_MIN_LOSS:
        doc = next((doc for doc in content.acts if f"Act {doc.get('act')}" == act), None) or {}
        trips = int(mine["trips"])
        more = trips > theirs["trips"]
        items.append(
            {
                "area": doc.get("town"),
                "zoneName": doc.get("townName") or "Town",
                "seconds": round(mine["seconds"]),
                "baseline": round(theirs["seconds"]),
                "lost": round(mine["seconds"] - theirs["seconds"]),
                "reasons": [f"long town trips ({trips} vs {int(theirs['trips'])})" if more else "long town trips"],
                "tip": None,
                "town": True,
            }
        )
    items.sort(key=lambda item: -item["lost"])
    return items[:limit]


def run_report(tracker: Tracker, content: Content, run_id: int, baseline: int | None = None) -> dict[str, Any]:
    """Where the time went in one run, act by act and zone by zone, against one baseline run per
    act (choose_baseline; baseline picks the run by hand for every act)."""
    run = tracker.run(run_id)
    if run is None:
        raise KeyError(f"No run {run_id}")
    end = run["ended"] or tracker.cutoff()
    visits = tracker.visits(run_id)
    evidence = run_evidence(tracker, content, run_id, end, visits)
    zones, pieces, death_rows = evidence["zones"], evidence["pieces"], evidence["deaths"]
    totals = act_totals(visits, end, pieces)
    act_names = list(dict.fromkeys(act_of(area) for area in sorted(zones, key=lambda area: zones[area]["first"]) if not is_town(area)))
    baselines = {act: choose_baseline(tracker, content, run_id, act, baseline) for act in act_names}
    best_by_act = {act: baseline_splits(tracker, content, choice["run"]) for act, choice in baselines.items()}
    rows, towns = zone_rows(content, evidence, best_by_act)
    town_seconds = sum(town["seconds"] for town in towns.values())
    town_trips = sum(town["trips"] for town in towns.values())
    breakdown = {
        act: {key: round(value) for key, value in totals.get(act, {"field": 0, "town": 0, "total": 0, "afk": 0}).items()}
        for act in [*act_names, *(act for act in totals if act not in act_names)]
    }
    splits = []
    records = zone_records(tracker, content, run)
    seen = seen_with_rewards(tracker, content, run_id, visits)
    ascendancy = ascendancy_points(tracker, run)
    deaths_by_act: dict[str, int] = {}
    for death in death_rows:
        if death["area"]:
            deaths_by_act[act_of(death["area"])] = deaths_by_act.get(act_of(death["area"]), 0) + 1
    pace_delta: float | None = None
    # The known campaign's end (campaign_end): the final act counts as finished once its boss fell
    # (or the run went on to the interludes), even with no later act to enter.
    known_end = campaign_end(content, seen, visits)
    for act in act_names:
        finished = act_seconds(tracker, content, run_id, act, visits) is not None or bool(known_end and known_end["act"] == act)
        # The act's upgrades as they stood when the run last was in the act.
        last_zone = next((visit["area"] for visit in reversed(visits) if act_of(visit["area"]) == act and content.zone(visit["area"])), None)
        items = ((permanent_upgrades(content, last_zone, seen, visits, ascendancy) or {}).get("items") or []) if last_zone else []
        ups = zone_upgrades(items, finished=finished)
        split = _report_split(content, act, [row for row in rows if row["act"] == act], baselines[act]["run"], best_by_act[act], records, ups)
        split["skips"] = act_skips(content, last_zone) if last_zone else []
        if act_number(act) and not any(content.act_key(doc) == act for doc in content.acts):
            split["title"], split["provisional"] = f"{act} (no notes)", True
        if known_end and known_end["act"] == act:
            split["campaignEnd"] = True
        figures = breakdown[act]
        split.update(seconds=figures["total"], fieldSeconds=figures["field"], townSeconds=figures["town"], afkSeconds=figures["afk"])
        split.update(_act_pace(split, baselines[act]["seconds"], finished))
        marks = [mark for marks in ups.values() for mark in marks]
        split["upgrades"] = {
            status: [mark["upgrade"] for mark in marks if mark["status"] == status] for status in ("done", "missed", "todo")
        }
        split["deaths"] = deaths_by_act.get(act, 0)
        # The zones that lost the most time against the act's baseline, why, and one tip each.
        split["coaching"] = coaching(content, rows, act, towns, baseline_towns(tracker, baselines[act]["run"]))
        if split["delta"] is not None:
            pace_delta = (pace_delta or 0) + split["delta"]
        splits.append(split)
    afk_total = sum(piece["seconds"] for piece in pieces)
    loading = tracker.db.execute("select coalesce(sum(seconds), 0), count(*) from loads where run_id = ?", (run_id,)).fetchone()
    gaps = tracker.unknown_gaps(run_id)
    best_zones = sum_of_best(tracker, content, build_plan_view.base_class(run["class"]))
    return {
        "run": {
            **dict(run),
            "partial": bool(run["partial"]),
            "seconds": round(sum(visit_seconds(v, end) for v in visits)),
            "afkSeconds": round(afk_total),
            "identity": tracker.identity(run_id),
        },
        "baselineRun": baseline,
        "baselineRuns": {act: choice["run"] for act, choice in baselines.items()},
        # Per act: zones, towns, their total (what the live act clock shows) and the AFK share of it.
        "acts": {act: figures["total"] for act, figures in breakdown.items()},
        "actBreakdown": breakdown,
        # AFK time is part of the times above, not taken out of them: this is the breakdown.
        "actAfk": {act: figures["afk"] for act, figures in breakdown.items()},
        "afk": {
            "seconds": round(afk_total),
            "townSeconds": round(sum(piece["seconds"] for piece in pieces if is_town(piece["area"]))),
            "intervals": [
                {
                    "start": piece["start"],
                    "end": piece["end"],
                    "seconds": round(piece["seconds"]),
                    "area": piece["area"],
                    "zone": content.zone_name(piece["area"]),
                    "reason": piece["reason"],
                }
                for piece in pieces
            ],
        },
        "splits": splits,
        # The known campaign done (Acts 1-4 as far as the notes go), with its totals; None before.
        "campaign": campaign_summary(tracker, content, run_id, known_end, seen, visits) if known_end else None,
        # The run against its baselines so far: finished acts against their baseline act times, the
        # act being played by its finished zones (each act has its own baseline run, choose_baseline).
        "pace": {"delta": round(pace_delta) if pace_delta is not None else None},
        "zones": rows,
        "biggestLosses": sorted((row for row in rows if row["lost"] > 0), key=lambda row: -row["lost"])[:5],
        # Zones entered more than once. A resume visit after an unknown gap is not an entry.
        "reentries": [
            {key: row[key] for key in ("area", "zone", "entries", "reentries", "resumes", "seconds")} for row in rows if row["entries"] > 1
        ],
        "unknownGaps": {"seconds": round(sum(gap["seconds"] for gap in gaps)), "count": len(gaps), "counted": False},
        "town": {"seconds": round(town_seconds), "trips": town_trips},
        "deaths": death_rows,
        "loading": {
            "seconds": round(loading[0]),
            "screens": loading[1],
            "overlapsZoneTime": True,
            "note": "Loading screens happen inside zone visits: this time is already part of the zone times.",
        },
        "underLevelled": [row["zone"] for row in rows if row["underLevelled"]],
        # Not a run that happened: the fastest time per zone over all runs, added up, plus this run's town time.
        "sumOfBest": round(sum(best_zones.get(content.canonical(row["area"]), row["seconds"]) for row in rows) + town_seconds),
        "sumOfBestNote": "Fastest time per zone over all runs (this one included) plus this run's town time; no single run played it. Compare with baselineRuns for a real run.",
        "zoneSeconds": sum(row["seconds"] for row in rows),
        "contentRevision": run["content_rev"],
    }


def _act_key(act: str | int | None) -> str | None:
    if act is None:
        return None
    text = str(act).strip()
    return f"Act {text}" if text.isdigit() else text


def compact_report(report: dict[str, Any], content: Content, act: str | int | None = None, limit: int = 8) -> dict[str, Any]:
    """The report reduced to what an agent needs to coach: totals, per-act figures, the baseline,
    and the zones that lost the most time against it, with the evidence and the route advice."""
    wanted = _act_key(act)
    run = report["run"]
    rows = [row for row in report["zones"] if wanted is None or row["act"] == wanted]
    differences = zone_differences(content, rows, limit=limit)
    acts = [
        {"act": name, **figures, "baselineRun": report["baselineRuns"].get(name)}
        for name, figures in report["actBreakdown"].items()
        if wanted is None or name == wanted
    ]
    return {
        "run": {key: run.get(key) for key in ("id", "character", "class", "label", "level", "status", "partial", "start_area", "identity")},
        "totals": {
            "seconds": run["seconds"],
            "afkSeconds": run["afkSeconds"],
            "townSeconds": report["town"]["seconds"],
            "deaths": len(report["deaths"]),
            "loadingSeconds": report["loading"]["seconds"],
            "unknownGapSeconds": report["unknownGaps"]["seconds"],
        },
        "acts": acts,
        "baselineRun": report["baselineRun"],
        "baselineRuns": report["baselineRuns"],
        "differences": differences,
        "sumOfBest": report["sumOfBest"],
        "contentRevision": report["contentRevision"],
        "limits": list(INFERENCE_LIMITS),
    }
