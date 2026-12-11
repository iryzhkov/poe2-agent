"""What kind of place an area id of the game log is, and which act it belongs to.

place() is the one function that decides this; everything else (the run tracker, the zone notes, the
page and the list of unknown content) asks it, so they never disagree about a zone a patch adds. It
reads the id only, never the area level: a campaign zone of a later patch can be as high as a map.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import NamedTuple

_CAMPAIGN = re.compile(r"^[GP]\d+_")
_ACT = re.compile(r"^G(\d+)_")
# The interludes known today; a later P4_ is simply its name.
_INTERLUDE = re.compile(r"^P[123]_")
_ROMAN = ("0", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X")

INTERLUDES = "Interludes"
# The Ziggurat Refuge, where the endgame starts: from 1.0 the campaign leads there after Act VI.
ENDGAME_TOWN = "G_Endgame_Town"
OTHER = "Other"  # the bucket for time outside every act: hideouts, trials, league areas


class Place(NamedTuple):
    kind: str  # campaign, town, hideout, map, expedition, sanctum (a trial's rooms), hub or other
    act: str | None  # "Act 3", "Interludes", or None outside the acts


@lru_cache(maxsize=1024)
def place(area: str | None) -> Place:
    area = area or ""
    lowered = area.casefold()
    number = _ACT.match(area)
    act = f"Act {number.group(1)}" if number else INTERLUDES if _INTERLUDE.match(area) else None
    if "hideout" in lowered:
        return Place("hideout", None)
    if area.startswith("Map"):
        return Place("map", None)
    if area.startswith("Expedition"):
        return Place("expedition", None)  # logbooks and their sub areas, opened from the endgame only
    if "town" in lowered:
        return Place("town", act)
    if "sanctum" in lowered or area.startswith("C_G"):
        return Place("sanctum", None)
    if _CAMPAIGN.match(area):
        return Place("campaign", act)
    if lowered.endswith("hub"):
        return Place("hub", None)  # a league's hub: The Well of Souls (Abyss_Hub), Vaal Ruins (IncursionHub)
    return Place("other", None)


def is_town(area: str | None) -> bool:
    """A town or a hideout: where nothing is fought."""
    return place(area).kind in ("town", "hideout")


def is_campaign(area: str | None) -> bool:
    return place(area).kind == "campaign"


def is_endgame(area: str | None) -> bool:
    """A map or an expedition: play that is no part of a campaign run."""
    return place(area).kind in ("map", "expedition")


def act_of(area: str | None) -> str:
    """The act an area's time counts to; OTHER outside the acts."""
    return place(area).act or OTHER


def act_number(act: str | None) -> float:
    """Where an act (act_of) comes in the campaign, to tell a later one from an earlier one; 0 for OTHER."""
    if act == INTERLUDES:
        return 4.5  # between Act IV and the acts that replace them
    return float(act[4:]) if act and act.startswith("Act ") else 0.0


def act_title(area: str | None) -> str | None:
    """The act as the game writes it ("Act V"), for an act without notes; None outside the acts."""
    act = place(area).act
    if act is None or act == INTERLUDES:
        return act
    number = int(act[4:])
    return f"Act {_ROMAN[number] if number < len(_ROMAN) else number}"
