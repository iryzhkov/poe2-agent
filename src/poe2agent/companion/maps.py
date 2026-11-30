"""Mapping mode: the endgame after the campaign, read from the same game log.

Outside a run the tracker keeps every zone visit, death and AFK interval under run 0 (the endgame's
own history) and every level-up in the levels table. From those this module builds what the page
shows while mapping:

- map instances: the visits to one map (its area and seed) until another map is entered, with the
  time spent inside (hideout trips between portals are not map time) and the deaths there;
- the map card: the map's name and tier, its live time against the player's own average for that
  map, how many times it was run before ("3rd time · avg 4:10 · best 3:02"), deaths, the notes
  content/maps.yaml sources, and for pinnacle and unique maps their bosses (from the game data);
  where content/map-layouts.yaml has one, the map's layout as our own traced outline, credited to
  the screenshot it was redrawn from;
- the session: maps since the last long pause, maps per hour, average and slowest map, deaths per
  map and hideout time between maps;
- experience per hour from the level-ups: each level's experience (the game's table) over the
  active time it took, AFK and unknown gaps left out.

The log has no map modifiers and no loot, so nothing here pretends to know them.
"""

from __future__ import annotations

import logging
import re
import statistics
from functools import lru_cache
from hashlib import sha256
from os import fstat
from pathlib import Path
from typing import Any

from .content import CONTENT_DIR, Content, ContentError, load_yaml
from .logwatch import is_campaign, is_town

MAP_TIER_OFFSET = 64  # a waystone of tier N opens a map of area level 64 + N
SESSION_BREAK_SECONDS = 1800  # a pause this long between endgame visits starts a new session
XP_WINDOW_SECONDS = 2 * 3600  # level-ups this recent make the rolling experience rate
PACE_EVEN_SECONDS = 10  # within this much of the map's average the timer reads level with it
MIN_SESSION_SECONDS = 600  # maps per hour is said once the session has this much play
HISTORY_DAYS = 90  # maps this recent make the per-map averages

# Total experience to reach each character level 1-100, from https://poe2db.tw/us/Experience
# ("Experience Levels /100", read 2026-11-28). The experience for level N is the difference to N + 1.
XP_TOTAL = (
    0, 525, 1760, 3781, 7184, 12186, 19324, 29377, 43181, 61693, 85990, 117506, 157384, 207736, 269997, 346462,
    439268, 551295, 685171, 843709, 1030734, 1249629, 1504995, 1800847, 2142652, 2535122, 2984677, 3496798,
    4080655, 4742836, 5490247, 6334393, 7283446, 8348398, 9541110, 10874351, 12361842, 14018289, 15859432,
    17905634, 20171471, 22679999, 25456123, 28517857, 31897771, 35621447, 39721017, 44225461, 49176560,
    54607467, 60565335, 67094245, 74247659, 82075627, 90631041, 99984974, 110197515, 121340161, 133497202,
    146749362, 161191120, 176922628, 194049893, 212684946, 232956711, 255001620, 278952403, 304972236,
    333233648, 363906163, 397194041, 433312945, 472476370, 514937180, 560961898, 610815862, 664824416,
    723298169, 786612664, 855129128, 929261318, 1009443795, 1096169525, 1189918242, 1291270350, 1400795257,
    1519130326, 1646943474, 1784977296, 1934009687, 2094900291, 2268549086, 2455921256, 2658074992,
    2876116901, 3111280300, 3364828162, 3638186694, 3932818530, 4250334444,
)
XP_SOURCE = "https://poe2db.tw/us/Experience"
# The death penalty in maps could not be checked against a readable source, so the rate is what the
# level-ups show (any experience lost to deaths is already in the time a level took) and says so.
XP_DEATH_NOTE = "experience lost on death is not in the log: the rate is net of it"


def xp_for_level(level: int | None) -> int | None:
    """The experience a character needs from reaching level to reaching level + 1."""
    if not level or not 1 <= level < len(XP_TOTAL):
        return None
    return XP_TOTAL[level] - XP_TOTAL[level - 1]


# Areas


def area_kind(area: str | None) -> str:
    """map, hideout, hub (the Abyss hub and the like), sanctum, town, campaign or other."""
    if not area:
        return "other"
    lowered = area.casefold()
    if "hideout" in lowered:
        return "hideout"
    if area.startswith("Map"):
        return "map"
    if "sanctum" in lowered:
        return "sanctum"
    if lowered.endswith("_hub") or lowered.startswith("abyss_hub"):
        return "hub"
    if is_town(area):
        return "town"
    if is_campaign(area):
        return "campaign"
    return "other"


def special(area: str | None) -> str | None:
    """pinnacle for a pinnacle boss map (MapUberBoss_*), unique for a unique map, else None."""
    if not area:
        return None
    if area.startswith(("MapUberBoss", "MapMothersoul")):
        return "pinnacle"
    if area.startswith("MapUnique"):
        return "unique"
    return None


@lru_cache(maxsize=4)
def _world_areas(path: str) -> dict[str, dict[str, Any]]:
    text = Path(path).read_text(encoding="utf-8")
    out: dict[str, dict[str, Any]] = {}
    for block in re.split(r'\nworldAreas\["', text)[1:]:
        key = block.split('"', 1)[0]
        fields = dict(re.findall(r"\n\t(\w+) = ([^\n]+?),?(?=\n)", block))
        bosses = re.search(r"bossVarieties = \{([^}]*)\}", block)
        names = [name.strip().strip(',"') for name in (bosses.group(1).splitlines() if bosses else []) if name.strip().strip(',"')]
        out[key] = {"name": (fields.get("baseName") or fields.get("name") or "").strip('"'), "bosses": names}
    return out


def world_areas() -> dict[str, dict[str, Any]]:
    """PoB's world areas (the game's own data): each area's base name and its boss names. Empty when
    no PoB is installed."""
    try:
        from .. import paths

        path = paths.pob_dir() / "src" / "Data" / "WorldAreas.lua"
        return _world_areas(str(path)) if path.exists() else {}
    except Exception:  # noqa: BLE001 - a missing data version must never break the page
        return {}


def map_name(area: str) -> str:
    """A map's name: the game's base name ("Augury"), else one made from its id
    ("MapRazedFields" is "Razed Fields")."""
    found = world_areas().get(area, {}).get("name")
    if found:
        return found
    noted = notes_at(CONTENT_DIR / "maps.yaml")["maps"].get(area, {}).get("name")
    if noted:
        return str(noted)
    bare = re.sub(r"^Map(UberBoss_|Unique)?", "", area).replace("_", " ")
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", bare).strip() or area


def tier(area_level: int | None) -> int | None:
    return area_level - MAP_TIER_OFFSET if area_level and area_level > MAP_TIER_OFFSET else None


# Notes: content/maps.yaml, only from sourced community material.

NOTE_KEYS = {"name", "layout", "boss", "juice", "note", "confidence", "sources", "bosses", "fight", "conflict", "fixedLayout", "layout_sketch"}
SKETCH_KEYS = {"shape", "entrance", "boss", "note"}
SHAPES = {"linear", "ring", "arena", "branching", "islands", "open", "maze"}


def patch_labelled(text: str | None) -> str | None:
    """A note's bare patch number in brackets ("Abyss tier B (0.4)") labelled as the patch it is
    from ("Abyss tier B (patch 0.4)"), so it does not read as a figure."""
    if not text:
        return text
    return re.sub(r"\((\d+\.\d+(?:\.\d+)?)\)", r"(patch \1)", text)


def load_notes(content: Content | None = None, path: Path | None = None) -> dict[str, Any]:
    """The map notes file: {patch, maps: {area id: notes}, unsourced: [area ids]}. Every entry must
    cite sources; a sketch only for a map whose notes say its layout is fixed. Empty without the file."""
    path = path or ((content.dir if content is not None else CONTENT_DIR) / "maps.yaml")
    if not path.exists():
        return {"patch": None, "maps": {}, "unsourced": []}
    data = load_yaml(path.read_text(encoding="utf-8")) or {}
    problems = notes_problems(data)
    if problems:
        raise ContentError(f"{path.name}: " + "; ".join(problems))
    return {"patch": data.get("patch"), "maps": data.get("maps") or {}, "unsourced": data.get("unsourced") or []}


def notes_problems(data: dict[str, Any]) -> list[str]:
    out = []
    for area, entry in (data.get("maps") or {}).items():
        if not isinstance(entry, dict):
            out.append(f"{area}: must be a mapping")
            continue
        if set(entry) - NOTE_KEYS:
            out.append(f"{area}: unknown keys {sorted(set(entry) - NOTE_KEYS)}")
        sources = entry.get("sources")
        if not isinstance(sources, list) or not sources or not all(isinstance(url, str) and url.startswith("http") for url in sources):
            out.append(f"{area}: needs the sources it comes from")
        sketch = entry.get("layout_sketch")
        if sketch is not None:
            if not (entry.get("fixedLayout") or special(area)):
                out.append(f"{area}: a layout sketch is only for a unique, pinnacle or fixed-layout map")
            if not isinstance(sketch, dict) or set(sketch) - SKETCH_KEYS or sketch.get("shape") not in SHAPES or not all(isinstance(value, str) for value in sketch.values()):
                out.append(f"{area}: layout_sketch takes a shape ({', '.join(sorted(SHAPES))}), entrance, boss and note")
    return out


_NOTES_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def notes(content: Content) -> dict[str, Any]:
    """load_notes, read again only when the file changes."""
    return notes_at(content.dir / "maps.yaml")


def notes_at(path: Path) -> dict[str, Any]:
    stamp = path.stat().st_mtime if path.exists() else 0.0
    cached = _NOTES_CACHE.get(str(path))
    if cached is None or cached[0] != stamp:
        try:
            cached = (stamp, load_notes(path=path))
        except ContentError:
            cached = (stamp, {"patch": None, "maps": {}, "unsourced": []})  # bad notes never break the page
        _NOTES_CACHE[str(path)] = cached
    return cached[1]


def sketch_layout(area: str, entry: dict[str, Any] | None) -> dict[str, Any] | None:
    """The documented layout of a unique, pinnacle or fixed-layout map as a schematic (shape, where
    one starts and where the boss is, the source's words), for a small drawing that claims no more
    than the notes say. None for every random-layout map and for any map without a documented layout."""
    sketch = (entry or {}).get("layout_sketch")
    if not isinstance(sketch, dict) or not (special(area) or (entry or {}).get("fixedLayout")):
        return None
    return {key: sketch.get(key) for key in ("shape", "entrance", "boss", "note")} | {"confidence": (entry or {}).get("confidence")}


# Traced layouts: content/map-layouts.yaml, our own simplified vector redraws of community minimap
# screenshots (scripts/trace_layouts.py), only for maps whose layout is fixed. Each entry credits the
# pages its screenshots come from, says why the layout counts as fixed and which patch the
# screenshots showed; the screenshots themselves are not shipped.

LAYOUT_KEYS = {"name", "viewBox", "path", "references", "images", "fixed", "source", "captured", "patch"}
LAYOUT_NEEDS = ("viewBox", "path", "fixed", "source", "captured", "patch")
LAYOUT_PATH_MAX = 4000  # bytes of path data: a silhouette, not a pixel copy
_VIEWBOX = re.compile(r"0 0 [1-9]\d{0,3} [1-9]\d{0,3}")
_PATH = re.compile(r"(M\d+(?:\.\d+)?(?: \d+(?:\.\d+)?)+Z)+")


def layouts_problems(data: dict[str, Any]) -> list[str]:
    out = []
    layouts = data.get("layouts")
    if not isinstance(layouts, dict):
        return ["layouts: must be a mapping of area ids"]
    for area, entry in layouts.items():
        if not isinstance(entry, dict):
            out.append(f"{area}: must be a mapping")
            continue
        if not str(area).startswith("Map"):
            out.append(f"{area}: not a map area id")
        if set(entry) - LAYOUT_KEYS:
            out.append(f"{area}: unknown keys {sorted(set(entry) - LAYOUT_KEYS)}")
        missing = [key for key in LAYOUT_NEEDS if not isinstance(entry.get(key), str) or not entry.get(key)]
        if missing:
            out.append(f"{area}: needs {', '.join(missing)}")
            continue
        references = entry.get("references")
        if not isinstance(references, list) or not references or not all(isinstance(url, str) and url.startswith("https://") for url in references):
            out.append(f"{area}: needs the reference pages it was redrawn from (https URLs)")
        if not _VIEWBOX.fullmatch(entry["viewBox"]):
            out.append(f"{area}: viewBox must be '0 0 width height'")
        if len(entry["path"]) > LAYOUT_PATH_MAX or not _PATH.fullmatch(entry["path"]):
            out.append(f"{area}: path must be closed M...Z outlines of at most {LAYOUT_PATH_MAX} bytes")
        images = entry.get("images", [])
        if not isinstance(images, list) or not all(isinstance(url, str) and url.startswith("https://") for url in images):
            out.append(f"{area}: images must be the https URLs of the reference screenshots")
    return out


def load_layouts(path: Path) -> dict[str, dict[str, Any]]:
    """The traced layouts file: {area id: entry}. Every entry must credit its reference. Empty
    without the file."""
    if not path.exists():
        return {}
    data = load_yaml(path.read_text(encoding="utf-8")) or {}
    problems = layouts_problems(data)
    if problems:
        raise ContentError(f"{path.name}: " + "; ".join(problems))
    return data["layouts"]


_LAYOUTS_CACHE: dict[str, tuple[float, dict[str, dict[str, Any]]]] = {}


def layouts_at(path: Path) -> dict[str, dict[str, Any]]:
    """load_layouts, read again only when the file changes; a bad file never breaks the page."""
    stamp = path.stat().st_mtime if path.exists() else 0.0
    cached = _LAYOUTS_CACHE.get(str(path))
    if cached is None or cached[0] != stamp:
        try:
            cached = (stamp, load_layouts(path))
        except ContentError:
            cached = (stamp, {})
        _LAYOUTS_CACHE[str(path)] = cached
    return cached[1]


def traced_layout(content: Content, area: str) -> dict[str, Any] | None:
    """The map's traced layout for the card: the outline, a caption saying which patch and source it
    shows, the reference page it was traced from and why the layout counts as fixed. None for a map
    nobody has traced."""
    entry = layouts_at(content.dir / "map-layouts.yaml").get(area)
    if not entry:
        return None
    return {
        "viewBox": entry["viewBox"],
        "path": entry["path"],
        "caption": f"Layout as of {entry['patch']} · {entry['source']}",
        "reference": entry["references"][0],
        "fixed": entry["fixed"],
        "patch": entry["patch"],
    }


# Instances and sessions


def _seconds(visit: Any, end: float) -> float:
    return max((visit["left"] if visit["left"] is not None else end) - visit["entered"], 0.0)


def split_sessions(visits: list[Any], brk: float = SESSION_BREAK_SECONDS) -> list[list[Any]]:
    """Endgame visits cut where a pause of brk seconds or more lies between one visit's end and the
    next one's start (an unknown gap, or the game closed)."""
    out: list[list[Any]] = []
    last_end: float | None = None
    for visit in visits:
        if not out or (last_end is not None and visit["entered"] - last_end >= brk):
            out.append([])
        out[-1].append(visit)
        last_end = visit["left"] if visit["left"] is not None else visit["entered"]
    return out


def instances(visits: list[Any], deaths: list[Any], end: float) -> list[dict[str, Any]]:
    """Map instances from endgame visits in time order: one per map (area and seed) until another map
    is entered. seconds is the time inside the map; hideoutBefore the time out of maps since the
    previous instance (hideout, towns, hubs); deaths those that happened inside it."""
    out: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    between = 0.0
    for visit in visits:
        if area_kind(visit["area"]) != "map":
            between += _seconds(visit, end)
            continue
        key = (visit["area"], visit["seed"] or "")
        if current is None or current["key"] != key:
            current = {
                "key": key, "area": visit["area"], "areaLevel": visit["area_level"], "entered": visit["entered"],
                "seconds": 0.0, "entries": 0, "deaths": 0, "open": False, "hideoutBefore": between if out else None,
                "visits": [],
            }
            out.append(current)
        elif between:
            current["outside"] = current.get("outside", 0.0) + between  # a portal back to the hideout and in again
        between = 0.0
        current["seconds"] += _seconds(visit, end)
        current["entries"] += 0 if visit["reason"] == "resume" else 1
        current["open"] = visit["left"] is None
        current["visits"].append((visit["entered"], visit["left"] if visit["left"] is not None else end))
    for death in deaths:
        for instance in out:
            if any(start <= death["time"] <= stop for start, stop in instance["visits"]):
                instance["deaths"] += 1
                break
    for instance in out:
        del instance["visits"]
    return out


def ordinal(number: int) -> str:
    suffix = "th" if 10 <= number % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    return f"{number}{suffix}"


def _clock(seconds: float | None) -> str:
    if seconds is None:
        return "–"
    seconds = round(seconds)
    return f"{seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d}" if seconds >= 3600 else f"{seconds // 60}:{seconds % 60:02d}"


def pace(seconds: float, average: float | None) -> str | None:
    """The racing colour of a map's time against the player's own average for it."""
    if average is None:
        return None
    if abs(seconds - average) <= PACE_EVEN_SECONDS:
        return "even"
    return "good" if seconds < average else "bad"


def history(done: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Per map (area id), the finished instances' count, average and best time."""
    by_area: dict[str, list[float]] = {}
    for instance in done:
        by_area.setdefault(instance["area"], []).append(instance["seconds"])
    return {area: {"count": len(times), "average": statistics.fmean(times), "best": min(times)} for area, times in by_area.items()}


def map_card(content: Content, instance: dict[str, Any], past: dict[str, Any] | None) -> dict[str, Any]:
    """The card for the map being played: name, tier, time against the player's own average for this
    map, how often it was run before, deaths here, sourced notes, and for pinnacle and unique maps the
    bosses (game data) and a sketch only when the notes document a fixed layout."""
    area = instance["area"]
    level = instance["areaLevel"]
    number = tier(level)
    count = (past or {}).get("count", 0)
    average, best = (past or {}).get("average"), (past or {}).get("best")
    entry = notes(content)["maps"].get(area)
    kind = special(area)
    bosses = list((entry or {}).get("bosses") or world_areas().get(area, {}).get("bosses") or []) if kind else []
    record = f"{ordinal(count + 1)} time"
    if count:
        record += f" · avg {_clock(average)} · best {_clock(best)}"
    lines = [part for part in ((entry or {}).get("layout"), (entry or {}).get("boss")) if part]
    return {
        "area": area,
        "name": map_name(area),
        "areaLevel": level,
        "tier": number,
        "tierWords": f"T{number}" if number else (f"area {level}" if level else ""),
        "seconds": instance["seconds"],
        "entered": instance["entered"],
        "average": round(average) if average is not None else None,
        "best": round(best) if best is not None else None,
        "count": count,
        "ordinal": count + 1,
        "record": record,
        "pace": pace(instance["seconds"], average),
        "deaths": instance["deaths"],
        "special": kind,
        "bosses": bosses,
        "notes": {
            "line": " · ".join(lines) if lines else None,
            "note": (entry or {}).get("note"),
            "juice": patch_labelled((entry or {}).get("juice")),
            "confidence": (entry or {}).get("confidence"),
            "sources": (entry or {}).get("sources") or [],
        } if entry else None,
        "layout": sketch_layout(area, entry),
        "trace": traced_layout(content, area),
        "fight": (entry or {}).get("fight") if kind else None,
    }


def session_stats(content: Content, session: list[dict[str, Any]], played: float, deaths: int, live: bool) -> dict[str, Any]:
    """The session panel: maps run, maps per hour, average and slowest map, deaths per map and the
    hideout time between maps. live: the last instance is still being played (left out of the times)."""
    timed = session[:-1] if live and session else session
    times = [instance["seconds"] for instance in timed]
    slowest = max(timed, key=lambda instance: instance["seconds"]) if timed else None
    gaps = [instance["hideoutBefore"] for instance in session[1:] if instance.get("hideoutBefore") is not None]
    return {
        "maps": len(session),
        "playedSeconds": round(played),
        "perHour": round(len(session) / played * 3600, 1) if played >= MIN_SESSION_SECONDS and session else None,
        "averageSeconds": round(statistics.fmean(times)) if times else None,
        "slowest": {"name": map_name(slowest["area"]), "seconds": round(slowest["seconds"])} if slowest else None,
        "deaths": deaths,
        "deathsPerMap": round(deaths / len(session), 2) if session else None,
        "hideoutSeconds": round(statistics.fmean(gaps)) if gaps else None,
    }


def _overlap(start: float, stop: float, spans: list[tuple[float, float]]) -> float:
    return sum(max(0.0, min(stop, high) - max(start, low)) for low, high in spans)


def xp_rate(levels: list[Any], character: str | None, away: list[tuple[float, float]], now: float, since: float | None = None) -> dict[str, Any] | None:
    """Experience per hour from the character's level-ups: each level's experience (XP_TOTAL) over the
    active time between its level-ups (away: AFK intervals and unknown gaps, left out). The rate is
    over the level-ups of the last XP_WINDOW_SECONDS (and since the session began, when given),
    else the last three. Next level: the level's experience at this rate, less the active time
    since the last level-up. None before two level-ups of the character."""
    mine = [row for row in levels if character is None or row["character"] == character]
    pairs = [(a, b) for a, b in zip(mine, mine[1:]) if b["level"] == a["level"] + 1 and b["time"] > a["time"]]
    spans = []
    for a, b in pairs:
        active = (b["time"] - a["time"]) - _overlap(a["time"], b["time"], away)
        gained = xp_for_level(a["level"])
        if active > 0 and gained:
            spans.append({"end": b["time"], "xp": gained, "seconds": active})
    if not mine:
        return None
    recent = [span for span in spans if span["end"] >= now - XP_WINDOW_SECONDS and (since is None or span["end"] >= since)]
    used = recent or spans[-3:]
    level = mine[-1]["level"]
    need = xp_for_level(level)
    if not used:
        return {"level": level, "rate": None, "needed": need, "minutes": None, "levels": 0, "source": XP_SOURCE, "note": XP_DEATH_NOTE}
    rate = sum(span["xp"] for span in used) / sum(span["seconds"] for span in used) * 3600
    elapsed = max(now - mine[-1]["time"] - _overlap(mine[-1]["time"], now, away), 0.0)
    minutes = max((need / rate * 3600 - elapsed) / 60, 0.0) if need and rate else None
    return {
        "level": level,
        "rate": round(rate),
        "rateWords": rate_words(rate),
        "needed": need,
        "minutes": round(minutes, 1) if minutes is not None else None,
        "levels": len(used),
        "window": "recent" if recent else "last levels",
        "source": XP_SOURCE,
        "note": XP_DEATH_NOTE,
    }


def rate_words(rate: float) -> str:
    if rate >= 1e9:
        return f"{rate / 1e9:.2f}B/h"
    if rate >= 1e6:
        return f"{rate / 1e6:.1f}M/h"
    if rate >= 1e3:
        return f"{rate / 1e3:.0f}k/h"
    return f"{rate:.0f}/h"


def mapping_state(tracker: Any, content: Content, now: float) -> dict[str, Any]:
    """Everything the page shows while mapping (see the module notes)."""
    clock = tracker.cutoff(now)
    since = clock - HISTORY_DAYS * 86400
    visits = tracker.db.execute("select * from visits where run_id = 0 and entered >= ? order by entered, id", (since,)).fetchall()
    deaths = tracker.db.execute("select time, area from deaths where run_id = 0 and time >= ?", (since,)).fetchall()
    area = tracker.area or ""
    kind = area_kind(area)
    sessions = split_sessions(list(visits))
    session_visits = sessions[-1] if sessions else []
    session_start = session_visits[0]["entered"] if session_visits else None
    everything = instances(list(visits), deaths, clock)
    in_session = [instance for instance in everything if session_start is not None and instance["entered"] >= session_start]
    latest = everything[-1] if everything else None
    in_map = kind == "map" and latest is not None and latest["area"] == area and latest["open"]
    # The latest instance may still be returned to through its portals: it counts in no average yet.
    finished = everything[:-1] if everything else []
    past = history(finished)
    played = sum(_seconds(visit, clock) for visit in session_visits)
    session_deaths = sum(1 for death in deaths if session_start is not None and death["time"] >= session_start)
    session = session_stats(content, in_session, played, session_deaths, live=in_map)
    last = None
    if latest is not None and not in_map and latest in in_session:
        stats = past.get(latest["area"])
        last = {
            "area": latest["area"], "name": map_name(latest["area"]), "tierWords": f"T{tier(latest['areaLevel'])}" if tier(latest["areaLevel"]) else "",
            "seconds": round(latest["seconds"]), "average": round(stats["average"]) if stats else None,
            "pace": pace(latest["seconds"], stats["average"]) if stats else None, "deaths": latest["deaths"],
        }
    away = [(row["started"], row["ended"] if row["ended"] is not None else clock) for row in tracker.db.execute(
        "select started, ended from afk where started >= ?", (since,))]
    away += [(row["started"], row["ended"]) for row in tracker.db.execute("select started, ended from gaps where started >= ?", (since,))]
    levels = tracker.db.execute("select time, character, level from levels where time >= ? order by time", (since,)).fetchall()
    character = tracker._meta("char")
    return {
        "kind": kind,
        "place": map_name(area) if area else None,
        "character": {"name": character, "class": tracker._meta("char_class"), "level": int(tracker._meta("char_level") or 0) or None},
        "map": map_card(content, latest, past.get(latest["area"])) if in_map and latest is not None else None,
        "session": session,
        "sessionStart": session_start,
        "lastMap": last,
        "xp": xp_rate(list(levels), character, away, clock, session_start),
        "entered": tracker.entered,
    }


@lru_cache(maxsize=1)
def _keep_cards(path: Path, mtime_ns: int, digest: bytes) -> tuple[tuple[str, str, int], ...]:
    """Cache the card summaries for the current shared settings file."""
    from .. import mapping_mods, search_goals
    from ..filter_store import PlanStore

    store = PlanStore(path.parent)
    compiled = mapping_mods.compile_cards(search_goals.game_data(), shared=store.shared_policy())
    return tuple((card["id"], card["short"], card["length"]) for card in compiled["cards"])


def keep_switch(selected_goal: str | None) -> dict[str, Any] | None:
    """The hideout's keep search switch: one tap target per mapping keep search, numbered as the
    Stash tab numbers them, and whether the first is the search copied by itself on hideout entry
    (the selected search goal is the mapping keep search). The page sends only a card's ID to
    /api/stash/copy, which compiles the search again, so no search text is in the state. None when
    the catalogue does not compile, or fits in one search (then the hideout entry copy is enough and
    the Stash tab copies it again)."""
    from .. import mapping_mods
    from ..filter_store import PlanStore
    from ..filters import FilterError

    store = PlanStore()
    path = store.dir / store.SHARED_FILE
    try:
        try:
            with path.open("rb") as settings:
                stamp = fstat(settings.fileno()).st_mtime_ns
                digest = sha256(settings.read()).digest()
        except FileNotFoundError:
            stamp, digest = 0, b""
        cards = _keep_cards(path, stamp, digest)
    except mapping_mods.CompileError as exc:
        logging.getLogger(__name__).warning("Mapping keep search could not compile: %s", exc)
        return None
    except FilterError as exc:
        logging.getLogger(__name__).warning("Mapping keep search could not load shared settings: %s", exc)
        return None
    except OSError as exc:
        logging.getLogger(__name__).warning("Mapping keep search could not read shared settings: %s", exc)
        return None
    if len(cards) < 2:
        return None
    return {
        "cards": [{"id": card_id, "number": index + 1, "label": short, "length": length}
                  for index, (card_id, short, length) in enumerate(cards)],
        "auto": selected_goal == mapping_mods.GOAL,
    }
