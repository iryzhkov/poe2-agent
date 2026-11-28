"""Zone content for the companion: objectives, side bosses and rough layouts per campaign zone.

Content lives in YAML files, one per act, under companion/content/. Zones are keyed by the zone id
the game log reports (G1_4 and so on), so the live zone maps straight to its entry. The notes are
written for this project from public guides, which each zone lists as sources.

Loading is strict: a key written twice in one mapping, or a zone id or alias claimed by two zones,
is an error rather than a silent overwrite. problems() checks the rest of the schema (required
keys, allowed values and references between zones) and is run by the tests.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

CONTENT_DIR = Path(__file__).parent / "content"

COMPASS = {"N", "NE", "E", "SE", "S", "SW", "W", "NW", "C"}
ROUTE = {"required", "optional", "skip"}
VERDICT = {"must", "recommended", "skip"}
KIND = {"zone-exit", "exit", "waypoint", "checkpoint", "boss", "sideboss", "quest", "loot", "deadend", "skip"}
SHAPE = {"open", "corridor", "branching", "ring", "maze", "linear", "arena", "multilevel"}
CONFIDENCE = {"high", "medium", "low"}
# How a side boss is known to be done: "speech" means its lines in the log show the encounter (the
# player still confirms the kill); "manual" is for altars and quests the log cannot see at all.
DETECT = {"speech", "manual"}
ACT_KEYS = ("act", "title", "town", "route", "sideBosses", "zones", "patch", "contentRevision")
SIDE_BOSS_KEYS = ("id", "name", "zone", "reward", "verdict")
# The uncut gems a side objective gives, tracked on the page whatever its verdict: each one is
# {type: skill | support | spirit, level: optional gem level or tier, from: optional NPC who hands it over}.
GEM_TYPES = {"skill", "support", "spirit"}
# A side objective with a permanent reward says so in a few words under upgrade ("+2 passives",
# "+10% cold res"), which is what the page lists. passives is the number of passive skill points it
# gives: the game grants that many shared tree points and as many weapon set points (PoB's
# QuestRewards counts each reward in both pools). ascendancy is the number of ascendancy points a
# trial gives.
UPGRADE_LENGTH = 24
_SKILL_POINTS = re.compile(r"\+?(\d+)\s+(?:weapon set\s+)?(?:passive\s+)?skill points?\b", re.IGNORECASE)
_BOOK = re.compile(r"\bbook of speciali[sz]ation\b", re.IGNORECASE)


# A zone that guides call a good place to gain levels: {rating: good, reason, sources}. Only zones at
# least two guides name get one.
LEVELLING = {"good"}
# What an upgrade gives, for the page's icon: read from its upgrade words.
UPGRADE_KINDS = (
    ("ascendancy", "ascendancy"),
    ("passives", "passives"),
    ("spirit", "spirit"),
    ("fire res", "fire"),
    ("cold res", "cold"),
    ("lightning res", "lightning"),
    ("flask", "flask"),
    ("charm", "charm"),
    ("life", "life"),
    ("mana", "mana"),
    ("defences", "defences"),
)


def upgrade_kind(boss: dict[str, Any]) -> str | None:
    """The kind of a permanent upgrade (passives, spirit, fire, life and so on), or boon for a choice
    of buffs and attributes; None for a side objective without an upgrade."""
    words = str(boss.get("upgrade") or "").lower()
    if not words:
        return None
    if " or " in words or "pick" in words:
        return "boon"  # a choice ("stun, ailment or mana", "+15% res or attributes")
    return next((kind for key, kind in UPGRADE_KINDS if key in words), "boon")


def quest_points(boss: dict[str, Any]) -> tuple[int, int]:
    """The passive points a side objective gives: (shared tree points, weapon set points).

    The content's passives field wins. Without it the reward text is read: a reward of weapon set
    points, or a Book of Specialisation, gives as many shared points as weapon set points (the game
    grants both), and other skill points are shared tree points only."""
    if isinstance(boss.get("passives"), int):
        return boss["passives"], boss["passives"]
    reward = str(boss.get("reward") or "")
    found = _SKILL_POINTS.search(reward)
    if found and "weapon set" in reward.lower():
        return int(found.group(1)), int(found.group(1))
    if _BOOK.search(reward):
        points = int(found.group(1)) if found else 2
        return points, points
    return (int(found.group(1)), 0) if found else (0, 0)


class ContentError(ValueError):
    """The content files are inconsistent in a way that would silently lose data."""


class _StrictLoader(yaml.SafeLoader):
    pass


def _strict_mapping(loader: _StrictLoader, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
    loader.flatten_mapping(node)
    seen: set[Any] = set()
    for key_node, _value in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise ContentError(f"duplicate key {key!r} on line {key_node.start_mark.line + 1}")
        seen.add(key)
    return loader.construct_mapping(node, deep=deep)


_StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _strict_mapping)


def load_yaml(text: str) -> Any:
    """YAML that refuses a key written twice in the same mapping."""
    return yaml.load(text, Loader=_StrictLoader)  # noqa: S506 - a SafeLoader subclass


class Content:
    def __init__(self, directory: Path | None = None) -> None:
        self.dir = directory or CONTENT_DIR
        self.acts: list[dict[str, Any]] = []
        self.zones: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        self.side_bosses: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        self.area_levels: dict[str, int] = {}
        self.reload()

    def reload(self) -> None:
        acts: list[dict[str, Any]] = []
        zones: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        owner: dict[str, str] = {}
        for path in sorted(self.dir.glob("act*.yaml")):
            try:
                act = load_yaml(path.read_text(encoding="utf-8")) or {}
            except ContentError as exc:
                raise ContentError(f"{path.name}: {exc}") from exc
            act["_file"] = path.name
            acts.append(act)
            for zone_id, zone in (act.get("zones") or {}).items():
                zone = {"id": zone_id, **(zone or {})}
                for key in dict.fromkeys([zone_id, *(zone.get("aliases") or [])]):
                    if key in owner:
                        raise ContentError(f"{path.name}: zone id or alias {key!r} is already used by {owner[key]}")
                    owner[key] = f"{zone_id} in {path.name}"
                    zones[key] = (act, zone)
        # Routes and side boss zones may name a zone by an alias; store them by the zone's own id
        # (each zone once in a route) so every consumer compares like with like.
        for act in acts:
            canonical = lambda area: zones[area][1]["id"] if area in zones else area  # noqa: E731
            if act.get("route"):
                act["route"] = list(dict.fromkeys(canonical(area) for area in act["route"]))
            for boss in act.get("sideBosses") or []:
                if boss.get("zone"):
                    boss["zone"] = canonical(boss["zone"])
        side_bosses: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        for act in acts:
            for boss in act.get("sideBosses") or []:
                if boss.get("name") in side_bosses:
                    raise ContentError(f"{act['_file']}: side boss {boss['name']!r} is listed twice")
                side_bosses[boss.get("name")] = (act, boss)
        self.acts, self.zones, self.side_bosses = acts, zones, side_bosses
        # Each campaign zone's fixed area level (area-levels.yaml, from PoB's world area data).
        levels_path = self.dir / "area-levels.yaml"
        levels = (load_yaml(levels_path.read_text(encoding="utf-8")) or {}).get("levels") if levels_path.exists() else None
        self.area_levels = {str(key): int(value) for key, value in (levels or {}).items()}

    def area_level(self, area: str | None) -> int | None:
        """The zone's area level, by its id or an alias; None for towns and unknown areas."""
        if not area:
            return None
        return self.area_levels.get(self.canonical(area))

    def full_route(self, done: set[str] | None = None, current: str | None = None) -> list[tuple[dict[str, Any], str]]:
        """Every act's route in order, as (act, zone id) pairs: the campaign from start to end. An act
        with an any-order group is laid out as it would sensibly be played (act_route)."""
        ordered = sorted(self.acts, key=lambda act: (act.get("act") if isinstance(act.get("act"), int) else 99, act.get("_file", "")))
        return [(act, zone_id) for act in ordered for zone_id in self.act_route(act, done, current)]

    def legs(self, act: dict[str, Any] | None) -> list[list[str]]:
        """The legs of an act's any-order group: each a short run of zones played in order (an island
        and the zone behind it), the legs themselves in any order. Empty for a linear act."""
        group = (act or {}).get("anyOrder") or {}
        return [[self.canonical(zone_id) for zone_id in leg] for leg in group.get("legs") or []]

    def act_route(self, act: dict[str, Any] | None, done: set[str] | None = None, current: str | None = None) -> list[str]:
        """The act's route in the order it would sensibly be played. A linear act is its route. In an
        act with an any-order group (anyOrder: legs played in any order from a hub town) the group's
        legs come in this order: the legs already done, the leg being played (current), then the
        legs still to do by area level, lowest first, so the look-ahead takes the island one would
        sensibly do next. done holds zone ids the run has played."""
        route = list(dict.fromkeys((act or {}).get("route") or []))
        legs = self.legs(act)
        if not legs:
            return route
        done = done or set()
        in_group = [zone_id for leg in legs for zone_id in leg]
        first = min((route.index(zone_id) for zone_id in in_group if zone_id in route), default=len(route))
        here = self.canonical(current) if current else None
        finished = [leg for leg in legs if all(zone_id in done for zone_id in leg) and here not in leg]
        playing = [leg for leg in legs if here in leg]
        rest = [leg for leg in legs if leg not in finished and leg not in playing]
        rest.sort(key=lambda leg: (self.area_level(leg[0]) or 0, route.index(leg[0]) if leg[0] in route else 0))
        grouped = [zone_id for leg in finished + playing + rest for zone_id in leg]
        outside = [zone_id for zone_id in route if zone_id not in in_group]
        return outside[:first] + grouped + outside[first:]

    def remaining_legs(self, act: dict[str, Any] | None, done: set[str], current: str | None = None) -> list[list[str]]:
        """The any-order legs not yet played through, lowest area level first (the leg being played
        first of all)."""
        route = self.act_route(act, done, current)
        legs = [leg for leg in self.legs(act) if not all(zone_id in done for zone_id in leg) or (current and self.canonical(current) in leg)]
        return sorted(legs, key=lambda leg: route.index(leg[0]) if leg[0] in route else 0)

    @property
    def revision(self) -> str:
        """The game patch and content revision the notes were written for, as stored with each run."""
        stamps = sorted({f"{act.get('patch', '?')} r{act.get('contentRevision', '?')}" for act in self.acts})
        return ", ".join(stamps) or "none"

    def zone(self, area: str | None) -> dict[str, Any] | None:
        found = self.zones.get(area or "")
        return found[1] if found else None

    def canonical(self, area: str) -> str:
        """The zone id the content uses for an area (some zones appear in the log under an alias)."""
        zone = self.zone(area)
        return zone["id"] if zone else area

    def act(self, area: str | None) -> dict[str, Any] | None:
        found = self.zones.get(area or "")
        if found:
            return found[0]
        for act in self.acts:
            if act.get("town") == area or area in (act.get("towns") or {}):
                return act
        return None

    def zone_name(self, area: str) -> str:
        """The zone's name as the game shows it; a town by its act's townName; else the id."""
        zone = self.zone(area)
        if zone:
            return zone.get("name", area)
        for act in self.acts:
            if act.get("town") == area and act.get("townName"):
                return act["townName"]
            if (act.get("towns") or {}).get(area):
                return act["towns"][area]
        return area

    def short_name(self, area: str) -> str:
        """A zone name short enough for a split segment: the zone's own short name if it has one,
        else the name without a leading "The" and without an "of the ..." tail
        (Mausoleum of the Praetor becomes Mausoleum). "of" without "the" stays, so Temple of
        Chaos and Temple of Kopec keep different names."""
        zone = self.zone(area) or {}
        if zone.get("short"):
            return str(zone["short"])
        name = self.zone_name(area)
        if name.startswith("The "):
            name = name[4:]
        return name.split(" of the ", 1)[0]

    def side_boss(self, name: str) -> dict[str, Any] | None:
        found = self.side_bosses.get(name)
        return found[1] if found else None

    def known_speakers(self) -> set[str]:
        """Names whose lines in the log are kept: side bosses the log can see, and zone bosses."""
        names: set[str] = set()
        for act in self.acts:
            for boss in act.get("sideBosses") or []:
                if boss.get("name") and boss.get("detect", "speech") == "speech":
                    names.add(boss["name"])
            for zone in (act.get("zones") or {}).values():
                names.update((zone or {}).get("bosses") or [])
        return names

    def next_zones(self, area: str, count: int = 2, done: set[str] | None = None) -> list[dict[str, Any]]:
        """The zones after this one on the act's route, in the order they would sensibly be played
        (act_route). In an act's hub town: the first zone of each any-order leg still to do, lowest
        area level first, then the next zone after the group; anyOrder marks the group's."""
        act = self.act(area)
        if not act:
            return []
        done = done or set()
        zone = self.zone(area)
        key = zone["id"] if zone else area
        if act.get("hub") and area == act["hub"]:
            legs = self.remaining_legs(act, done)
            starts = [next(zone_id for zone_id in leg if zone_id not in done) for leg in legs]
            after = next((zone_id for zone_id in self.act_route(act, done) if zone_id not in done and all(zone_id not in leg for leg in self.legs(act))), None)
            picks = [(zone_id, True) for zone_id in starts] + ([(after, False)] if after else [])
            return [
                {"id": zone_id, "name": self.zone_name(zone_id), "objective": (self.zone(zone_id) or {}).get("objective"), "levelling": (self.zone(zone_id) or {}).get("levelling"), "areaLevel": self.area_level(zone_id), "anyOrder": grouped}
                for zone_id, grouped in picks[: max(count, len(starts) + 1)]
            ]
        route = self.act_route(act, done, area)
        if key not in route:
            return []
        out = []
        for following in route[route.index(key) + 1 :]:
            if following == key or any(item["id"] == following for item in out):
                continue
            if act.get("anyOrder") and following in done:
                continue  # an island already played is not next, wherever the list started
            entry = self.zone(following) or {"id": following, "name": following}
            out.append({"id": following, "name": entry.get("name", following), "objective": entry.get("objective"), "levelling": entry.get("levelling"), "areaLevel": self.area_level(following)})
            if len(out) == count:
                break
        return out

    def problems(self) -> list[str]:
        """Everything in the content that breaks the schema, as readable lines (empty when valid)."""
        out: list[str] = []
        towns = {act.get("town") for act in self.acts} | {town for act in self.acts for town in act.get("towns") or {}}
        boss_ids = {boss.get("id") for act in self.acts for boss in act.get("sideBosses") or []}

        def check(where: str, value: Any, allowed: set[str], optional: bool = True) -> None:
            if value is None and optional:
                return
            if value not in allowed:
                out.append(f"{where}: {value!r} is not one of {sorted(allowed)}")

        def known_zone(zone_id: Any) -> bool:
            return bool(self.zone(zone_id)) or zone_id in towns

        for act in self.acts:
            name = act.get("_file", "?")
            out += [f"{name}: missing {key}" for key in ACT_KEYS if key not in act]
            for zone_id in act.get("route") or []:
                if not self.zone(zone_id):
                    out.append(f"{name}: route zone {zone_id} has no entry")
            ids = [boss.get("id") for boss in act.get("sideBosses") or []]
            for boss in act.get("sideBosses") or []:
                where = f"{name}: side boss {boss.get('id') or boss.get('name')}"
                out += [f"{where}: missing {key}" for key in SIDE_BOSS_KEYS if not boss.get(key)]
                check(f"{where} verdict", boss.get("verdict"), VERDICT, optional=False)
                check(f"{where} confidence", boss.get("confidence"), CONFIDENCE)
                check(f"{where} detect", boss.get("detect"), DETECT)
                if boss.get("zone") and not known_zone(boss["zone"]):
                    out.append(f"{where}: unknown zone {boss['zone']}")
                if ids.count(boss.get("id")) > 1:
                    out.append(f"{where}: id used twice")
                upgrade = boss.get("upgrade")
                if upgrade is not None and (not isinstance(upgrade, str) or not upgrade or len(upgrade) > UPGRADE_LENGTH):
                    out.append(f"{where}: upgrade must be a few words, at most {UPGRADE_LENGTH} characters")
                for key in ("passives", "ascendancy"):
                    value = boss.get(key)
                    if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value <= 0):
                        out.append(f"{where}: {key} must be a positive whole number")
                    elif value is not None and not upgrade:
                        out.append(f"{where}: {key} needs an upgrade line saying it")
                gems = boss.get("gems")
                if gems is not None and not isinstance(gems, list):
                    out.append(f"{where}: gems must be a list")
                for index, gem in enumerate(gems if isinstance(gems, list) else []):
                    if not isinstance(gem, dict):
                        out.append(f"{where} gem {index}: must be a mapping")
                        continue
                    check(f"{where} gem {index} type", gem.get("type"), GEM_TYPES, optional=False)
                    if gem.get("level") is not None and not isinstance(gem["level"], int):
                        out.append(f"{where} gem {index}: level must be a whole number")
            for zone_id, zone in (act.get("zones") or {}).items():
                where = f"{name}: {zone_id}"
                zone = zone or {}
                if not zone.get("name"):
                    out.append(f"{where}: missing name")
                check(f"{where} route", zone.get("route"), ROUTE)
                if zone.get("sideBoss") and zone["sideBoss"] not in boss_ids:
                    out.append(f"{where}: sideBoss {zone['sideBoss']} is not a listed side boss")
                for index, step in enumerate(zone.get("steps") or []):
                    if isinstance(step, str):
                        continue
                    if not isinstance(step, dict) or not step.get("text"):
                        out.append(f"{where} step {index}: needs text")
                        continue
                    check(f"{where} step {index} kind", step.get("kind"), KIND)
                    check(f"{where} step {index} at", step.get("at"), COMPASS)
                    check(f"{where} step {index} atConfidence", step.get("atConfidence"), CONFIDENCE)
                    if step.get("zone") is not None and not known_zone(step["zone"]):
                        out.append(f"{where} step {index}: leads to unknown zone {step['zone']}")
                    gate = step.get("opensAfter")
                    if gate is not None:
                        count = len(zone.get("steps") or [])
                        if not isinstance(gate, dict) or not gate.get("text") or not step.get("zone"):
                            out.append(f"{where} step {index}: opensAfter needs text, on a step that leads into a zone")
                        elif gate.get("step") is not None and not (isinstance(gate["step"], int) and 0 <= gate["step"] < count and gate["step"] != index):
                            out.append(f"{where} step {index}: opensAfter step must be another step of this zone")
                levelling = zone.get("levelling")
                if levelling is not None:
                    if not isinstance(levelling, dict):
                        out.append(f"{where} levelling: must be a mapping")
                    else:
                        check(f"{where} levelling rating", levelling.get("rating"), LEVELLING, optional=False)
                        if not levelling.get("reason"):
                            out.append(f"{where} levelling: needs a reason")
                        if len(levelling.get("sources") or []) < 2:
                            out.append(f"{where} levelling: needs at least two sources")
                layout = zone.get("layout")
                if layout:
                    check(f"{where} layout shape", layout.get("shape"), SHAPE)
                    check(f"{where} layout confidence", layout.get("confidence"), CONFIDENCE)
                    check(f"{where} layout entrance", layout.get("entrance"), COMPASS)
                    exit_ = layout.get("exit") or {}
                    check(f"{where} exit direction", exit_.get("direction"), COMPASS)
                    check(f"{where} exit confidence", exit_.get("confidence"), CONFIDENCE)
                    for poi in layout.get("pois") or []:
                        check(f"{where} poi {poi.get('label')} at", poi.get("at"), COMPASS)
                        check(f"{where} poi {poi.get('label')} kind", poi.get("kind"), KIND)
        for act in self.acts:
            group = act.get("anyOrder")
            if group is None:
                continue
            route = [self.canonical(zone_id) for zone_id in act.get("route") or []]
            legs = self.legs(act)
            flat = [zone_id for leg in legs for zone_id in leg]
            if not legs or not group.get("name"):
                out.append(f"{act.get('_file')} anyOrder: needs a name and legs")
            elif any(zone_id not in route for zone_id in flat) or len(set(flat)) != len(flat):
                out.append(f"{act.get('_file')} anyOrder: every leg's zones must be on the route, each once")
            elif max(route.index(zone_id) for zone_id in flat) - min(route.index(zone_id) for zone_id in flat) != len(flat) - 1:
                out.append(f"{act.get('_file')} anyOrder: the group's zones must be next to each other on the route")
            if act.get("hub") and act["hub"] not in towns:
                out.append(f"{act.get('_file')} hub: {act['hub']!r} is not one of the act's towns")
        if self.area_levels:
            for act in self.acts:
                for zone_id in act.get("zones") or {}:
                    if zone_id not in self.area_levels:
                        out.append(f"{act.get('_file')} zone {zone_id}: no area level in area-levels.yaml")
        return out
