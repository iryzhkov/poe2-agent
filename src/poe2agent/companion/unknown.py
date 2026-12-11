"""Content the zone notes do not know yet: campaign zones and reward lines seen in Client.txt.

After a patch the game can add zones (a new act, an interlude, a renamed area id) and reward lines
that logwatch.reward_kind cannot classify (stored with kind 'other'). unknown_content() lists both
from the companion database, and as_yaml_stub() prints them in a form that can be pasted into a
content YAML file and filled in. content_version_hint() compares the patch the notes were written
for with the newest game data installed locally, for `poe2 doctor` and the Settings page.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from .content import Content
from .areas import INTERLUDES, place
from .tracker import Tracker

UNRECOGNISED_KIND = "other"
# Characters that make a plain YAML scalar mean something else; such names are written quoted.
_YAML_SPECIAL = re.compile(r"[:#{}\[\],&*!|>'\"%@`]|^[-?\s]|\s$")


def act_guess(area: str) -> int | str | None:
    """The act an area id belongs to, from its prefix: G5_1 is act 5, P2_3 an interlude."""
    act = place(area).act
    return "interlude" if act == INTERLUDES else int(act[4:]) if act else None


def _content_like(area: str) -> bool:
    """Whether the zone notes could describe the area: a campaign zone, an act's town, a league's area,
    or an id of a kind not seen before."""
    kind, act = place(area)
    return kind in ("campaign", "hub", "other") or (kind == "town" and act is not None)


def unknown_content(tracker: Tracker, content: Content, since: float | None = None) -> dict[str, list[dict[str, Any]]]:
    """Zones visited that the zone notes do not describe (_content_like), and reward lines the log reader
    did not recognise, oldest first. since (epoch seconds) keeps only what was seen from then on."""
    where, params = (" where entered >= ?", (since,)) if since is not None else ("", ())
    zones = []
    rows = tracker.db.execute(
        "select area, max(area_level) as level, min(entered) as first, count(*) as visits from visits"
        + where + " group by area order by first",
        params,
    ).fetchall()
    for row in rows:
        area = row["area"]
        # content.act() also answers for an unknown zone of a known act (by its G<n>_ prefix), so a
        # town is recognised by the acts' own town lists instead.
        known_town = any(act.get("town") == area or area in (act.get("towns") or {}) for act in content.acts)
        if not _content_like(area) or content.zone(area) is not None or known_town:
            continue
        zones.append({
            "area": area,
            "name": tracker.area_name(area),
            "areaLevel": row["level"],
            "firstSeen": row["first"],
            "visits": row["visits"],
            "act": act_guess(area),
        })
    where, params = (" and time >= ?", (UNRECOGNISED_KIND, since)) if since is not None else ("", (UNRECOGNISED_KIND,))
    rewards = [
        {"text": row["text"], "kind": row["kind"], "area": row["area"], "firstSeen": row["first"], "count": row["count"]}
        for row in tracker.db.execute(
            "select text, kind, min(time) as first, count(*) as count,"
            " (select r2.area from rewards r2 where r2.text = rewards.text and r2.kind = rewards.kind order by r2.time limit 1) as area"
            " from rewards where kind = ?" + where + " group by text, kind order by first",
            params,
        ).fetchall()
    ]
    return {"zones": zones, "rewards": rewards}


def _day(epoch: float | None) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(epoch)) if epoch else "unknown date"


def _scalar(text: str) -> str:
    """A YAML scalar for text: plain when that reads back the same, else double-quoted."""
    return json.dumps(text, ensure_ascii=False) if not text or _YAML_SPECIAL.search(text) else text


def as_yaml_stub(found: dict[str, list[dict[str, Any]]]) -> str:
    """unknown_content()'s result as text to paste into a content YAML file: a zones mapping with a
    TODO where the name is not known, and the unrecognised reward lines as comments."""
    zones, rewards = found.get("zones") or [], found.get("rewards") or []
    if not zones and not rewards:
        return "# Nothing unknown: every campaign zone and reward line seen is in the zone notes.\n"
    lines = ["# Seen in Client.txt but not in the zone notes (poe2 content unknown)."]
    if zones:
        lines += ["# Paste the zones under `zones:` in the act's YAML file and fill in the TODOs.", "zones:"]
        for zone in zones:
            act = zone.get("act")
            facts = [f"act {act}" if isinstance(act, int) else str(act) if act else "act unknown"]
            if zone.get("areaLevel"):
                facts.append(f"area level {zone['areaLevel']}")
            facts.append(f"first seen {_day(zone.get('firstSeen'))}")
            facts.append(f"{zone.get('visits', 0)} visit{'s' if zone.get('visits') != 1 else ''}")
            name = _scalar(zone["name"]) if zone.get("name") else "TODO"
            source = _scalar(f"Client.txt seen {_day(zone.get('firstSeen'))}")
            lines.append(f"  {zone['area']}: {{name: {name}, sources: [{source}]}}  # {', '.join(facts)}")
    if rewards:
        lines.append("# Reward lines the log reader did not recognise (stored with kind 'other'):")
        for reward in rewards:
            where = reward.get("area") or "unknown area"
            count = reward.get("count") or 1
            lines.append(f"# - {json.dumps(reward['text'], ensure_ascii=False)}  ({where}, first seen {_day(reward.get('firstSeen'))}, {count}x)")
    return "\n".join(lines) + "\n"


def patch_tuple(version: str | None) -> tuple[int, ...] | None:
    """A game patch as numbers. The game data's client version (4.6.0.3) is read as the patch it
    ships (0.6.0): the client's major version 4 stands for Path of Exile 2's 0.x."""
    numbers = [int(part) for part in re.findall(r"\d+", version or "")]
    if not numbers:
        return None
    if numbers[0] == 4 and len(numbers) >= 2:
        return (0, *numbers[1:3])
    return tuple(numbers[:3])


def local_data_versions() -> list[str]:
    """The game data versions installed locally: the data in use and every registered version."""
    from .. import gamedata, versions

    found = []
    try:
        found.append(gamedata.local_game_version())
        found += [entry.get("gameVersion") for entry in versions.load_registry().get("versions", {}).values()]
    except (OSError, ValueError, AttributeError):
        pass
    return [version for version in dict.fromkeys(found) if version and patch_tuple(version)]


def content_version_hint(content: Content, data_versions: list[str] | None = None) -> dict[str, Any] | None:
    """The patch the zone notes were written for against the newest game data installed locally.

    {"notesPatch": "0.5.5", "dataVersion": "4.6.0.3" or None, "dataPatch": "0.6.0" or None,
    "newer": bool, "message": str}. newer is true when the game data is for a later league
    (major.minor) than the notes, which is when zones and rewards may have changed. The notes count as
    written for their oldest act's patch: acts added for a later patch (Acts V and VI for 1.0) do not
    make the older acts' notes current. None when no act of the notes names its patch."""
    patches = [str(act["patch"]) for act in content.acts if act.get("patch") and patch_tuple(str(act["patch"]))]
    if not patches:
        return None
    notes = min(patches, key=lambda patch: patch_tuple(patch) or ())
    candidates = local_data_versions() if data_versions is None else [v for v in data_versions if patch_tuple(v)]
    data = max(candidates, key=lambda version: patch_tuple(version) or (), default=None)
    data_patch = ".".join(str(part) for part in patch_tuple(data) or ()) or None
    notes_tuple = patch_tuple(notes) or ()
    newer = bool(data) and (patch_tuple(data) or ())[:2] > notes_tuple[:2]
    if data is None:
        message = f"zone notes are for {notes}; no game data installed to compare with"
    else:
        message = f"zone notes are for {notes}; game data is {data_patch} ({data})"
    return {"notesPatch": notes, "dataVersion": data, "dataPatch": data_patch, "newer": newer, "message": message}
