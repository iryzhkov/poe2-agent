"""The companion on display glasses: the live state cut down to what the corner of an eye takes in.

The glasses show one 600 by 600 pixel screen beside the player's view of the game. There is nothing to
browse, because the Neural Band would read the hand that holds the controller: one screen, always laid
out the same way, says the direction to go, the time, the level, the time to the boss and one short
instruction. A note under it is there only when something needs attention or has just happened. The
screen is built here from the state the tablet page gets (Companion.state()); the page
(web/glasses.js) only draws it.

The view is read-only and holds no character names, file paths or searches.
"""

from __future__ import annotations

from typing import Any

from .trials import CHAOS_LOBBIES, SEKHEMA_LOBBIES

EVEN_SECONDS = 10  # within this much of the best run is level with it
MET_SECONDS = 30  # how long the time to a boss is said after reaching it, and that it is beaten
RESULT_SECONDS = 30  # how long a trial's result stands once the player is out of it and its lobby
NOTE_LENGTH = 60  # what fits the note's two lines; a longer one is left out, never cut
COMPASS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW", "C")


def view(state: dict[str, Any]) -> dict[str, Any]:
    """What the glasses show: at (the compass point to go to), clock (the large time), facts (up to two
    smaller figures), do (the instruction) and note (one line, or None)."""
    game = state.get("game") or {}
    if game.get("offline"):
        return _screen("The game is not running")
    out = _view(state)
    if game.get("ticking") is False:
        for time in (out["clock"], *out["facts"]):
            if time:
                time["running"] = False
    return out


def _view(state: dict[str, Any]) -> dict[str, Any]:
    trial = state.get("trial") or {}
    maps = state.get("maps") or {}
    if trial.get("phase") == "live":
        return _trial(trial)
    if trial.get("phase") == "plan" or (trial and _result_stands(state, trial)):
        return _trial_outside(trial)
    if maps:
        return _map(maps, _filter_note(state))
    return _town(state) if state.get("mode") == "items" else _zone(state)


def _screen(
    do: str, *, at: str | None = None, clock: dict[str, Any] | None = None, facts: list[Any] | None = None, note: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {"at": at if at in COMPASS else None, "clock": clock, "facts": [fact for fact in facts or [] if fact], "do": do.removeprefix("Before you leave: "), "note": note}


def _clock(seconds: float | None, word: str, target: float | None = None, *, running: bool = False, text: str | None = None, warn: bool = False) -> dict[str, Any] | None:
    """The large time. The page lets it count on while running and makes it amber once over its
    target; word says what the target is, or without one what the time is."""
    if seconds is None:
        return None
    return {"seconds": seconds, "running": running, "target": target, "word": word, "text": text, "tone": "warn" if warn else None}


def _fact(label: str, *, text: str | None = None, seconds: float | None = None, running: bool = False, tone: str | None = None) -> dict[str, Any]:
    """A smaller figure. tone is warn (amber), dim (grey: a time to beat, not one made) or None."""
    return {"label": label, "text": text, "seconds": seconds, "running": running, "target": None, "tone": tone}


def _note(text: str, warn: bool = True) -> dict[str, Any]:
    return {"text": text, "warn": warn}


def _time(seconds: float) -> str:
    minutes, rest = divmod(int(abs(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{rest:02}" if hours else f"{minutes}:{rest:02}"


def _count(number: int, word: str) -> str:
    return f"{number} {word}{'' if number == 1 else 's'}"


# ---------- the campaign ----------


def _level(state: dict[str, Any]) -> dict[str, Any] | None:
    """The character's level against the zone's, while the log is sure which character it is."""
    run = state.get("run") or {}
    level = None if (run.get("identity") or {}).get("status") == "uncertain" else run.get("level")
    zone = state.get("areaLevel") if state.get("mode") != "items" else None
    if not level:
        return _fact("Zone", text=str(zone)) if zone else None
    under = zone and run.get("levelState") == "under" and not (state.get("verdict") or {}).get("visiting")
    return _fact("Lv", text=f"{level}/{zone}" if zone else str(level), tone="warn" if under else None)


def _boss(state: dict[str, Any]) -> dict[str, Any] | None:
    """The time it took to get to this zone's boss: the one just reached, else the best time to the next
    one, else the last one reached."""
    bosses = (state.get("run") or {}).get("bosses") or []
    met = sorted((boss for boss in bosses if boss.get("seconds") is not None), key=lambda boss: boss["at"])
    ahead = [boss for boss in bosses if boss.get("seconds") is None and not boss.get("defeated")]
    if met and (not ahead or _just_met(state)):
        return _fact("Boss", seconds=met[-1]["seconds"], tone="warn" if _slower(met[-1]) else None)
    return _fact("Boss", seconds=ahead[0]["best"], tone="dim") if ahead and ahead[0].get("best") is not None else None


def _just_met(state: dict[str, Any]) -> dict[str, Any] | None:
    """The boss reached in the last MET_SECONDS."""
    bosses = [boss for boss in (state.get("run") or {}).get("bosses") or [] if boss.get("at")]
    last = max(bosses, key=lambda boss: boss["at"], default=None)
    return last if last and 0 <= (state.get("now") or 0) - last["at"] <= MET_SECONDS else None


def _slower(boss: dict[str, Any]) -> bool:
    return boss.get("best") is not None and int(boss["seconds"]) > int(boss["best"])  # the whole seconds shown


def _zone(state: dict[str, Any]) -> dict[str, Any]:
    verdict = state.get("verdict") or {}
    kind = verdict.get("kind")
    goal = state.get("goal")
    # The goal says where to go. Experience to farm for comes before it, and stays in place.
    if goal and kind not in ("farm-here", "campaign"):
        do, at = goal["text"], goal["at"]
    else:
        # A new zone has only its id until the loading screen names it.
        name = state.get("zoneName") if state.get("zoneName") != state.get("area") else None
        do, at = (None if kind in ("push", "unknown") else verdict.get("headline")) or name or "Push on", None
    run = state.get("run") or {}
    # Every visit of the run together, as the best time counts them.
    splits = (run.get("splits") or {}).get("zones") or []
    here = run.get("zone") or next((zone for zone in splits if zone.get("status") == "current"), {})
    seconds = here.get("seconds") if here.get("seconds") is not None else state.get("zoneSeconds")
    best = here.get("best") or here.get("record")
    clock = _clock(seconds, "best" if best else "in this zone", best, running=True)
    return _screen(do, at=at, clock=clock, facts=[_level(state), _boss(state)], note=_zone_note(state, do))


def _zone_note(state: dict[str, Any], do: str) -> dict[str, Any] | None:
    # First, because they are there for half a minute only; what was left behind is there for two.
    if any(0 <= (state.get("now") or 0) - (boss.get("defeated") or 0) <= MET_SECONDS for boss in (state.get("run") or {}).get("bosses") or []):
        return _note("Boss defeated", False)
    if boss := _just_met(state):
        if boss.get("best") is None:
            return _note("Boss reached", False)
        delta = int(boss["seconds"]) - int(boss["best"])
        return _note(f"Boss {_time(delta)} {'slower' if delta > 0 else 'faster'}" if delta else "Boss: equal to your best", delta > 0)
    prep = state.get("bossPrep") or {}
    gap = _note(prep["headline"]) if prep.get("state") == "gap" else None
    if gap and prep.get("where") == "boss":  # the fight is in this zone
        return gap
    if note := _left_note(state) or gap:
        return note
    beside = (state.get("goal") or {}).get("note")
    if beside and len(beside) <= NOTE_LENGTH:
        return _note(beside, False)
    verdict = state.get("verdict") or {}
    if verdict.get("kind") == "collect":
        several = verdict.get("several")
        text = f"{_count(several['left'], 'upgrade')} here" if several else f"Here: {verdict['headline']}"
        if verdict["headline"] != do:
            return _note(text)
    if verdict.get("kind") == "farm-at":
        return _note(verdict["headline"].removeprefix("Push on · ").replace("farm", "Farm", 1))
    return None


def _left_note(state: dict[str, Any], errand: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """What the zone just left still had to do. While town has an errand of the route (errand), not an
    exit left there, and not the reward the errand is about to bring."""
    left = state.get("leftBehind") or {}
    bringing = (errand.get("detect") or {}).get("upgrade") if errand else None
    upgrades = [item for item in left.get("upgrades") or [] if not bringing or item.get("name") != bringing]
    if upgrades:
        return _note(f"Left behind: {upgrades[0]['upgrade']} in {left['zoneName']}")
    if left.get("links"):
        return _note(f"Not done: {left['links'][0]['do']}")
    return _note(f"Left behind: an exit in {left['zoneName']}") if left.get("exits") and not errand else None


def _town(state: dict[str, Any]) -> dict[str, Any]:
    verdict = state.get("verdict") or {}
    run = state.get("run") or {}
    following = (state.get("nextZones") or [None])[0]
    rewards = [item for item in state.get("rewardsToCollect") or [] if item.get("reward")]
    errand = verdict.get("chain") or next((item for item in rewards if item.get("chain")), None)
    if verdict.get("kind") in ("chain", "campaign"):
        do = verdict["headline"]
    elif rewards:
        do = rewards[0]["reward"] if rewards[0].get("chain") else f"Collect {rewards[0]['reward']}"
    else:
        do = f"Next: {following['name']}" if following else state.get("objective") or "In town"
    delta = live_delta(state)
    if delta is not None:
        sign = "+" if delta >= 1 else "−" if delta <= -1 else ""
        clock = _clock(0, "against your best", text=sign + _time(delta), warn=delta > EVEN_SECONDS)
    else:
        clock = _clock(run.get("actSeconds"), "this act", running=True)
    points = (run.get("passivePoints") or {}).get("unspent") or 0
    gems = len((((state.get("buildPlan") or {}).get("gems")) or {}).get("new") or [])
    note = _left_note(state, errand) or _filter_note(state)
    if not note and points > 0:
        note = _note(f"{_count(points, 'passive point')} to spend")
    if not note and gems:
        note = _note(f"{_count(gems, 'new gem')} in your plan")
    return _screen(do, clock=clock, facts=[_level(state)], note=note)


def live_delta(state: dict[str, Any]) -> float | None:
    """Seconds behind (or, below zero, ahead of) the best run now: the difference on entering the last
    zone both runs reached, plus what that zone has cost since. The tablet page works it out the same
    way (liveDelta in app.js)."""
    run = state.get("run") or {}
    zones = [zone for zone in (run.get("splits") or {}).get("zones") or [] if zone.get("atEntry") is not None and zone.get("bestAtEntry") is not None]
    if not zones:
        return (run.get("versusBest") or {}).get("entryDelta")
    last = max(zones, key=lambda zone: zone["atEntry"])
    delta = last["atEntry"] - last["bestAtEntry"]
    if last.get("best") is not None:
        over = (last.get("seconds") or 0) - last["best"]
        delta += max(0, over) if last.get("status") == "current" else over
    return delta


def _filter_note(state: dict[str, Any]) -> dict[str, Any] | None:
    """The filter is changed in the game's options, so it is said where the player can stop."""
    if state.get("mode") != "items":
        return None
    warning = state.get("filterWarning") or {}
    if state.get("filterReminder"):
        return _note("Select your item filter")  # never its name: it may be the character's
    if warning.get("kind") == "reload" or warning.get("reload"):
        return _note("Reload your item filter")
    return _note("Check your item filter") if warning else None


# ---------- mapping and trials ----------


def _map(maps: dict[str, Any], note: dict[str, Any] | None) -> dict[str, Any]:
    level = (maps.get("character") or {}).get("level")
    facts = [_fact("Lv", text=str(level)) if level else None]
    card, last = maps.get("map"), maps.get("lastMap")
    if card:
        notes = card.get("notes") or {}
        do = card.get("fight") or (card.get("bosses") and f"Boss: {card['bosses'][0]}") or notes.get("note") or card["name"]
        average = card.get("average")
        return _screen(do, clock=_clock(card["seconds"], "average" if average else "in this map", average, running=True), facts=facts, note=note)
    if last:
        average = last.get("average")
        return _screen(f"Last map: {last['name']}", clock=_clock(last["seconds"], "average" if average else "last map", average), facts=facts, note=note)
    return _screen(maps.get("place") or "Hideout", facts=facts, note=note)


def _trial(trial: dict[str, Any]) -> dict[str, Any]:
    pace = trial.get("pace") or {}
    whole = _fact("Trial", seconds=trial["seconds"], running=bool(trial.get("running")), tone="warn" if pace.get("tone") == "bad" else None) if trial.get("seconds") is not None else None
    if trial.get("result"):  # the Trial of Chaos is over, the player still inside
        return _screen(trial.get("resultWords") or "Finished", clock=_clock(trial.get("seconds"), "in this trial"))
    here = trial.get("round") or trial.get("room") or {}
    objective = here.get("objective") or {}
    if objective.get("remaining") is not None and objective.get("start"):
        where = _fact("Left", text=str(objective["remaining"]))
    elif trial.get("round"):
        where = _fact("Round", text=f"{here['n']}/{trial['roundsTotal']}" if trial.get("roundsTotal") else str(here["n"]))
    else:
        where = _fact("Floor", text=str(trial["floor"]["number"])) if trial.get("floor") else None
    usual = here.get("median")
    do = here.get("label") or (trial.get("next") and f"Round {trial['next']} next") or trial.get("title") or "Trial"
    danger = next((modifier["warning"] for modifier in trial.get("modifiers") or [] if modifier.get("warning")), None)  # the newest is first
    clock = _clock(here.get("seconds"), "usual" if usual else "in this round" if trial.get("round") else "in this room", usual, running=bool(here.get("running")))
    return _screen(do, clock=clock, facts=[where, whole], note=_note(danger) if danger else None)


def _result_stands(state: dict[str, Any], trial: dict[str, Any]) -> bool:
    """Whether a finished trial's result is still worth the screen. Town has its own things to say."""
    if state.get("mode") == "items":
        return False
    return state.get("area") in SEKHEMA_LOBBIES | CHAOS_LOBBIES or (state.get("now") or 0) - trial["ended"] <= RESULT_SECONDS


def _trial_outside(trial: dict[str, Any]) -> dict[str, Any]:
    """Before a trial, or after one."""
    if trial.get("phase") == "plan":
        return _screen(f"{trial.get('title') or 'Trial'}: ready")
    delta = (trial.get("delta") or {}).get("overall")
    note = None
    if trial.get("pb"):
        note = _note("New best", False)
    elif delta:
        note = _note(f"{_time(delta)} {'slower' if delta > 0 else 'faster'} than your best", False)
    return _screen(trial.get("outcomeWords") or trial.get("resultWords") or "Finished", clock=_clock(trial.get("seconds"), "in this trial"), note=note)
