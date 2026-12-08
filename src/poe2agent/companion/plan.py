"""What the exported build plan says to do at the character's level, for the page and for agents.

`poe2 build export` leaves the staged plan at paths.last_build_plan_file(). due_now() reads it for
one character: which planned passives are still missing, which it refunds or moves to another weapon
set, which gems and uniques the plan has added lately, the ascendancy points it expects, what it
drops, and the next level at which it changes.

Passives are as exact as the game log: the log names every node it allocates or refunds, with the
ids the plan uses, so a node counts as taken when the log's last word on it is "allocated". Gems,
uniques and the timing of ascendancy points are the plan's level estimates; the log does not show a
gem being cut or an item being equipped, so those are listed by level and never ticked off.

A missing or unreadable plan file is not an error: there is simply nothing to show.
"""

from __future__ import annotations

import json
import math
import re
from collections import deque
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

from .. import passive_tree, paths
from ..versions import _latest_tree_version

Row = dict[str, Any]

SCHEMA_VERSION = 1
MAX_LEVEL = 100
# A gem or unique the plan added within this many levels (the current one included) is still new.
RECENT_LEVELS = 4
NEXT_PASSIVES = 4
REFUND_LIMIT = 8
BASIS = (
    "Passives are matched to the plan by the node ids in the game log. Gems, uniques and ascendancy "
    "points are listed by the plan's level estimates; the log cannot confirm them."
)
_BASE_CLASSES = frozenset({"Warrior", "Sorceress", "Witch", "Monk", "Ranger", "Mercenary", "Huntress", "Druid", "Shadow", "Duelist"})
_ASCENDANCY_CLASS = re.compile(r"^([A-Za-z]+?)\d+$")
# The base class of each ascendancy, from PoB's 0.5 passive tree (TreeData/0_5); Shadow's and Duelist's
# come with the game's 1.0. The game log names
# the character's ascendancy once it has one ("Stormweaver"), so runs store that in their class.
_ASCENDANCY_OF = {
    "Ranger": ("Deadeye", "Pathfinder"),
    "Huntress": ("Amazon", "Spirit Walker", "Ritualist"),
    "Warrior": ("Titan", "Warbringer", "Smith of Kitava"),
    "Mercenary": ("Tactician", "Witchhunter", "Gemling Legionnaire"),
    "Druid": ("Oracle", "Shaman"),
    "Witch": ("Infernalist", "Blood Mage", "Lich", "Abyssal Lich"),
    "Sorceress": ("Stormweaver", "Chronomancer", "Disciple of Varashta"),
    "Monk": ("Martial Artist", "Invoker", "Acolyte of Chayula"),
    "Shadow": ("Assassin", "Infiltrator"),
    # The 1.0 patch notes write "Master at Arms"; keep both until the game log shows which one it uses.
    "Duelist": ("Knight", "Master-at-Arms", "Master at Arms"),
}
_BASE_OF = {ascendancy: base for base, names in _ASCENDANCY_OF.items() for ascendancy in names}


def base_class(name: str | None) -> str | None:
    """The base class for a class or ascendancy name ("Stormweaver" is a Sorceress); None when unknown."""
    if not name:
        return None
    return name if name in _BASE_CLASSES else _BASE_OF.get(name)
# Plans exported before rows carried "notable" still name most notables in the node id.
_NOTABLE_ID = re.compile(r"notable|keystone", re.IGNORECASE)
_SLOT_NAMES = {"Helm": "Helmet", "BodyArmour": "Body armour", "Offhand": "Off hand"}

_cache: tuple[tuple[str, int, int], Row | None] | None = None


def _rows(value: Any, name: str = "name", need: tuple[str, ...] = ()) -> list[Row]:
    """The rows of one plan list that have a name and a level interval; anything else is left out."""
    out = []
    for row in value if isinstance(value, list) else []:
        interval = row.get("level_interval") if isinstance(row, dict) else None
        if not (isinstance(interval, list) and len(interval) == 2 and all(type(level) is int for level in interval)):
            continue
        if all(isinstance(row.get(key), str) and row[key] for key in (name, *need)):
            out.append(row)
    return out


def _check_rows(value: Any) -> list[Row]:
    """Validate the optional fields consumed by the companion before sending them to the page."""
    rows = {}
    for row in value if isinstance(value, list) else []:
        if not isinstance(row, dict):
            continue
        level = row.get("level")
        if type(level) is not int or not 1 <= level <= MAX_LEVEL or row.get("verdict") not in ("ok", "warn", "danger"):
            continue
        if any(row.get(key) is not None and not isinstance(row[key], str) for key in ("gearNeeds", "danger")):
            continue
        if row.get("gearMode") not in (None, "baseline", "items", "none"):
            continue
        reasons = row.get("reasons", [])
        if not isinstance(reasons, list) or any(not isinstance(reason, str) for reason in reasons):
            continue
        numbers = (row.get("shortfall"), row.get("dpsChangePct"))
        if any(n is not None and type(n) is not int and (type(n) is not float or not math.isfinite(n))
               for n in numbers):
            continue
        shortfall = row.get("shortfall") or 0
        if shortfall < 0 or (shortfall > 0 and row.get("resist") not in ("fire", "cold", "lightning", "chaos")):
            continue
        if not isinstance(row.get("showGearInField", True), bool):
            continue
        resists = row.get("resists")
        if resists is not None and not (
            isinstance(resists, dict)
            and set(resists) <= {"fire", "cold", "lightning", "chaos"}
            and all(type(n) in (int, float) and math.isfinite(n) and n >= 0 for n in resists.values())
        ):
            row = {key: value for key, value in row.items() if key != "resists"}  # the rest still holds
        rows.setdefault(level, row)
    return [row for _, row in sorted(rows.items())]


def load(path: Path | None = None) -> Row | None:
    """The last exported plan, or None when there is none or it cannot be read. The file is parsed
    again only when it changes: the page asks for the state every second or so."""
    global _cache
    path = path or paths.last_build_plan_file()
    try:
        stat = path.stat()
        key = (str(path), stat.st_mtime_ns, stat.st_size)
        if _cache is not None and _cache[0] == key:
            return _cache[1]
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    plan = None
    if isinstance(data, dict) and data.get("schema_version") == SCHEMA_VERSION and isinstance(data.get("sequence"), list):
        ascendancy = data.get("ascendancy")
        plan = {
            "name": str(data.get("name") or "Build plan"),
            "ascendancy": ascendancy if isinstance(ascendancy, str) else None,
            "passives": _rows(data["sequence"], need=("id",)),
            "skills": _rows(data.get("skills")),
            "supports": _rows(data.get("supports")),
            "uniques": _rows(data.get("uniques"), name="unique_name"),
        }
        granted = [
            row for row in _rows(data.get("granted_skills"))
            if all(isinstance(row.get(key), list) and all(isinstance(value, str) for value in row[key])
                   for key in ("sources", "supports"))
        ]
        if granted:
            plan["granted_skills"] = granted
        if checks := _check_rows(data.get("checks")):
            plan["checks"] = checks
    _cache = (key, plan)
    return plan


def _start(row: Row) -> int:
    return row["level_interval"][0]


def _end(row: Row) -> int:
    return row["level_interval"][1]


def _active(row: Row, level: int) -> bool:
    return _start(row) <= level <= _end(row)


def _notable(row: Row) -> bool:
    return bool(row.get("notable") or _NOTABLE_ID.search(row["id"]))


def _node(row: Row) -> Row:
    out = {"name": row["name"], "level": _start(row), "notable": _notable(row)}
    if row.get("weapon_set"):
        out["weaponSet"] = row["weapon_set"]
    return out


def _weapon_set(row: Row) -> int:
    """1 or 2 for a node taken in one weapon set only, 0 for a node that counts in both."""
    return row.get("weapon_set") or 0


def node_sets(plan: Row | None, level: int) -> tuple[dict[str, int], set[str]]:
    """Which node ids the plan takes in one weapon set only ({id: 1 or 2}), and its ascendancy node
    ids. A node the plan has in several rows is judged by the rows in force at `level`, then by all of
    them; a node it also takes in the shared tree is a shared node."""
    if not plan:
        return {}, set()
    rows: dict[str, list[Row]] = {}
    for row in plan["passives"]:
        rows.setdefault(row["id"], []).append(row)
    sets = {}
    for node, found in rows.items():
        current = [row for row in found if _active(row, level)] or found
        chosen = {_weapon_set(row) for row in current if not row.get("ascendancy")}
        if chosen and 0 not in chosen:
            sets[node] = min(chosen)
    return sets, {row["id"] for row in plan["passives"] if row.get("ascendancy")}


def _moves(rows: list[Row], when: Callable[[int], bool]) -> list[tuple[Row, Row]]:
    """Nodes the plan keeps but moves to another weapon set, as (before, after) rows: the row that
    takes over starts at a level `when` accepts, right after a row of the same node in another set."""
    out = []
    for row in rows:
        if not when(_start(row)):
            continue
        before = [old for old in rows if old["id"] == row["id"] and _end(old) + 1 == _start(row) and _weapon_set(old) != _weapon_set(row)]
        if before:
            out.append((before[0], row))
    return out


@lru_cache(maxsize=2)
def _load_tree(pob_dir: Path) -> passive_tree.PassiveTree | None:
    try:
        version = _latest_tree_version((pob_dir / "src" / "GameVersions.lua").read_text(encoding="utf-8"))
        return passive_tree.load(pob_dir, version) if version else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _tree() -> passive_tree.PassiveTree | None:
    """The installed Path of Building's passive tree, for its node links; None without one."""
    return _load_tree(paths.pob_dir())


def _take_order(plan: Row, missing: list[Row], allocated: set[str]) -> list[Row]:
    """The missing nodes in an order the player can take them: each one next to a node the log saw
    allocated (or the class start) or to one listed before it. Like the build plan's own inference,
    it follows the shortest path to the nearest notable or keystone first, so travel nodes lead to a
    notable instead of crowding it out, then the shortest path to anything else. Nodes the tree does
    not connect to what is taken, or does not know, keep the plan's order at the end. Without an
    installed tree the plan's order is used as it is."""
    tree = _tree() if missing else None
    if tree is None:
        return missing
    by_node: dict[int, Row] = {}
    for row in missing:
        node = tree.id_for(row["id"])
        if node is None and type(row.get("pob_id")) is int:
            node = tree.id_for(row["pob_id"])
        if node is not None and node not in by_node:
            by_node[node] = row
    taken = {node for node in (tree.id_for(ref) for ref in allocated) if node is not None}
    wanted_class = plan_class(plan)
    taken |= {start for start, classes in tree.starts.items() if wanted_class in classes}
    position = {id(row): index for index, row in enumerate(missing)}
    order: list[Row] = []
    remaining = set(by_node)
    while remaining:
        # Breadth-first from everything taken so far, through nodes still to take.
        paths_to: dict[int, tuple[int, ...]] = {}
        queue: deque[tuple[int, tuple[int, ...]]] = deque((node, ()) for node in sorted(taken))
        seen = set(taken)
        while queue:
            node, path = queue.popleft()
            for other in sorted(tree.links.get(node, ())):
                if other in remaining and other not in seen:
                    seen.add(other)
                    paths_to[other] = (*path, other)
                    queue.append((other, paths_to[other]))
        if not paths_to:
            break
        path = min(paths_to.values(), key=lambda path: (
            not _notable(by_node[path[-1]]), len(path), position[id(by_node[path[-1]])]))
        for node in path:
            order.append(by_node[node])
            remaining.discard(node)
            taken.add(node)
    placed = {id(row) for row in order}
    return order + [row for row in missing if id(row) not in placed]


def _passives(plan: Row, level: int, since: int, allocated: set[str], unspent: int | None) -> Row:
    main = [row for row in plan["passives"] if not row.get("ascendancy")]
    wanted = [row for row in main if _active(row, level)]
    wanted_ids = {row["id"] for row in wanted}
    missing = _take_order(plan, [row for row in wanted if row["id"] not in allocated], allocated)
    # Taken, and the plan had it only up to an earlier level: the plan has moved on from this node.
    # Several nodes share a name, so each is listed by itself with the level the plan took it at.
    dropped: dict[str, Row] = {}
    for row in main:
        if _end(row) < level and row["id"] in allocated and row["id"] not in wanted_ids:
            if row["id"] not in dropped or _end(row) > _end(dropped[row["id"]]):
                dropped[row["id"]] = row
    # Taken, kept, and lately moved to another weapon set: one action, never a refund plus a node to
    # take. The log does not say which set a node is in, so a move is listed for a few levels, as a
    # new gem is.
    moved = [
        {"name": new["name"], "notable": _node(new)["notable"], "from": _weapon_set(old), "to": _weapon_set(new), "level": _start(new)}
        for old, new in _moves(main, lambda start: since <= start <= level)
        if _active(new, level) and new["id"] in allocated
    ]
    return {
        "planned": len(wanted_ids),
        "taken": len(wanted_ids & allocated),
        "due": len(wanted_ids - allocated),
        # Allocated nodes the plan never takes, at any level.
        "offPlan": len(allocated - {row["id"] for row in plan["passives"]}),
        "unspent": unspent,
        "next": [_node(row) for row in missing[:NEXT_PASSIVES]],
        "refund": [_node(row) for row in list(dropped.values())[:REFUND_LIMIT]],
        "refundDue": len(dropped),
        "move": moved,
    }


def _ascendancy(plan: Row, level: int, allocated: set[str]) -> Row | None:
    missing = [row for row in plan["passives"] if row.get("ascendancy") and _active(row, level) and row["id"] not in allocated]
    return {"due": len(missing), "next": [_node(row) for row in missing[:NEXT_PASSIVES]]} if missing else None


def _gem_groups(skills: list[Row], supports: list[Row]) -> list[Row]:
    """Gems as the player handles them: one entry per active skill, with the supports that go in it.
    `cut` says the skill gem itself is part of the entry; without it only the supports are."""
    groups: dict[str, Row] = {}
    for skill in skills:
        group = groups.setdefault(skill["name"], {"skill": skill["name"], "cut": True, "level": _start(skill), "supports": []})
        if skill.get("main"):
            group["main"] = True
    for support in supports:
        owner = str(support.get("skill") or "")
        group = groups.setdefault(owner, {"skill": owner, "cut": False, "level": _start(support), "supports": []})
        if support["name"] not in group["supports"]:
            group["supports"].append(support["name"])
        group["level"] = min(group["level"], _start(support))
    # The newest first, and the main skill before the others of its level.
    return sorted(groups.values(), key=lambda group: (-group["level"], not group.get("main")))


def _gem_key(row: Row) -> tuple:
    return (row.get("skill_id") or row.get("skill"), row.get("id") or row["name"])


def _left(rows: list[Row], level: int, when: Callable[[int], bool]) -> list[Row]:
    """Rows the plan stopped using at a level `when` accepts and has not taken up again by `level`."""
    kept = {_gem_key(row) for row in rows if _active(row, level)}
    return [row for row in rows if when(_end(row) + 1) and _end(row) < level and _gem_key(row) not in kept]


def _slot(row: Row) -> str:
    name = str(row.get("inventory_id") or "").rstrip("0123456789")
    if name == "Flask" and (row.get("slot_x") or 0) >= 2:
        return "Charm"
    return _SLOT_NAMES.get(name, name)


def _unique(row: Row) -> Row:
    return {"name": row["unique_name"], "slot": _slot(row), "level": _start(row)}


def _next_change(plan: Row, level: int) -> Row | None:
    """The next level at which the plan adds or drops a gem or a unique, expects ascendancy points
    or refunds passives. Ordinary passives are left out: there is one at nearly every level."""
    gear = [*plan["skills"], *plan["supports"], *plan["uniques"]]
    marks = {_start(row) for row in gear} | {_end(row) + 1 for row in gear}
    marks |= {_start(row) for row in plan["passives"] if row.get("ascendancy")}
    marks |= {_end(row) + 1 for row in plan["passives"]}
    upcoming = min((mark for mark in marks if level < mark <= MAX_LEVEL), default=None)
    if upcoming is None:
        return None

    def starting(rows: list[Row]) -> list[Row]:
        return [row for row in rows if _start(row) == upcoming]

    def leaving(rows: list[Row]) -> list[Row]:
        return _left(rows, upcoming, lambda mark: mark == upcoming)

    return {
        "level": upcoming,
        "gems": _gem_groups(starting(plan["skills"]), starting(plan["supports"])),
        "drop": _gem_groups(leaving(plan["skills"]), leaving(plan["supports"])),
        "uniques": [_unique(row) for row in starting(plan["uniques"])],
        "ascendancy": sum(1 for row in starting(plan["passives"]) if row.get("ascendancy")),
        "refund": len({row["id"] for row in plan["passives"] if _end(row) + 1 == upcoming}
                      - {row["id"] for row in plan["passives"] if _active(row, upcoming)}),
        "move": len(_moves(plan["passives"], lambda start: start == upcoming)),
    }


def due_now(plan: Row, level: int, allocated: set[str], unspent: int | None = None) -> Row:
    """What the plan says at `level` for a character whose log shows the `allocated` node ids."""
    since = max(level - RECENT_LEVELS + 1, 1)

    def fresh(rows: list[Row]) -> list[Row]:
        return [row for row in rows if since <= _start(row) <= level <= _end(row)]

    def gone(rows: list[Row]) -> list[Row]:
        return _left(rows, level, lambda mark: since <= mark <= level)

    checks = plan.get("checks", [])
    current_check = next((row for row in reversed(checks) if row["level"] <= level), None)
    if current_check and (requirement := re.fullmatch(r"(.+) requires character level (\d+)\.?", current_check.get("danger") or "")):
        skill, minimum = requirement.groups()
        scheduled = [row for row in (*plan["skills"], *plan.get("granted_skills", ())) if row["name"] == skill]
        if level >= int(minimum) or (scheduled and not any(_active(row, level) for row in scheduled)):
            # The old verdict was calculated with a disabled skill. Wait for the next check
            # once the skill is usable or the plan has stopped using it.
            current_check = None
    next_check = next((row for row in checks if row["level"] > level), None)
    gear_check = next((row for row in (current_check, next_check) if row and level <= row["level"] <= level + 1
                       and row.get("gearNeeds") and row.get("showGearInField", True)), None)
    return {
        "name": plan["name"],
        "level": level,
        **({"check": current_check} if current_check else {}),
        **({"nextCheck": next_check} if next_check else {}),
        **({"gearCheck": gear_check} if gear_check else {}),
        "passives": _passives(plan, level, since, allocated, unspent),
        "ascendancy": _ascendancy(plan, level, allocated),
        "gems": {
            "since": since,
            "new": _gem_groups(fresh(plan["skills"]), fresh(plan["supports"])),
            "drop": _gem_groups(gone(plan["skills"]), gone(plan["supports"])),
        },
        "uniques": [_unique(row) for row in fresh(plan["uniques"])],
        "next": _next_change(plan, level),
        **({"grantedSkills": [row for row in plan["granted_skills"] if _active(row, level)]}
           if plan.get("granted_skills") else {}),
        "basis": BASIS,
    }


def ascendancy_levels(plan: Row | None) -> list[int]:
    """The levels at which the plan expects each trial's ascendancy points: the level of every second
    ascendancy node in the order the plan takes them (two points per trial)."""
    if not plan:
        return []
    starts = sorted(_start(row) for row in plan["passives"] if row.get("ascendancy"))
    return [starts[min(index + 1, len(starts) - 1)] for index in range(0, len(starts), 2)]


def plan_class(plan: Row) -> str | None:
    """The base class a plan is for, read from its ascendancy id ("Sorceress1"), when it has one."""
    found = _ASCENDANCY_CLASS.match(plan.get("ascendancy") or "")
    return found.group(1) if found and found.group(1) in _BASE_CLASSES else None


def for_run(tracker: Any, run: Any, identity: Row, points: Row) -> Row | None:
    """The plan against the active run's character, or None without a plan. While the character is
    uncertain the stored level and passives may be an earlier character's, so nothing is said. A
    plan for another base class says only that."""
    plan = load()
    if plan is None or identity.get("status") == "uncertain":
        return None
    wanted, played = plan_class(plan), base_class(run["class"])
    if wanted and played and played != wanted:
        return {"name": plan["name"], "mismatch": {"plan": wanted, "character": played}}
    return due_now(plan, run["level"] or 1, tracker.passives_allocated(run["id"]), points.get("unspent"))
