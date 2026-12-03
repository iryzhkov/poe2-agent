"""The companion on display glasses: the live state cut down to a few cards of short lines.

The glasses show one 600 by 600 pixel card at a time with no scrolling, over the player's view of the
game, so the first card is the one thing to do now and the others are one flick away. The cards are
built here from the state the tablet page gets (Companion.state()); the page (web/glasses.js) only
draws them.

The view is read-only and holds no character names, file paths or searches.
"""

from __future__ import annotations

import re
from typing import Any

LINES = 4  # what fits under a two-line title
EVEN_SECONDS = 10  # within this much of the best run is level with it
MET_SECONDS = 30  # how long the time to a boss is said after reaching it
COMPASS = {"N": "north", "NE": "north east", "E": "east", "SE": "south east", "S": "south", "SW": "south west", "W": "west", "NW": "north west", "C": "in the middle"}


def view(state: dict[str, Any]) -> dict[str, Any]:
    """What the glasses show: cards (the first is shown on entering a place), place (changes when the
    page should go back to the first card), alert (one line over every card, spoken when its key
    changes) and say (the words to speak on entering the place)."""
    trial = state.get("trial") or {}
    maps = state.get("maps") or {}
    if trial:
        cards = _trial_cards(trial)
        spot = [(trial.get("floor") or {}).get("index"), (trial.get("room") or {}).get("seq"), (trial.get("round") or {}).get("n"), trial.get("next"), trial.get("result")]
        place = "|".join(str(part) for part in ("trial", trial.get("phase"), trial.get("id"), *spot))
        if trial.get("phase") != "live":
            cards += _run_cards(state) + _campaign_cards(state) if not maps else _session_cards(maps)
    elif maps:
        cards = _map_cards(maps, _live(state)) + _session_cards(maps)
        place = f"maps|{state.get('area')}|{maps.get('entered')}"
    else:
        cards = _town_cards(state) if state.get("mode") == "items" else _zone_cards(state)
        cards += _campaign_cards(state)
        place = f"zone|{state.get('area')}"
    if (state.get("game") or {}).get("offline"):
        cards.insert(0, _card("off", "Companion", "The game is not running", ["The next cards are from the last session"]))
        place = "off"
    say = None if place == "off" else _join(cards[0]["title"], COMPASS.get(cards[0]["at"] or "")).replace(" · ", ", ")
    return {"place": place, "alert": _alert(state), "cards": cards, "say": say}


def _live(state: dict[str, Any]) -> bool:
    """The clocks count on. AFK time counts in them too, as on the tablet page."""
    return not (state.get("game") or {}).get("offline")


def _card(
    key: str, label: str, title: str, lines: list[Any] | None = None, *, tone: str = "calm", at: str | None = None, stats: list[Any] | None = None
) -> dict[str, Any]:
    """One card. tone is todo (amber), bad (red), good (green) or calm; at is the compass point to
    go to; stats are the figures above the title (_timer, _figure)."""
    shown = [line if isinstance(line, dict) else _line(line) for line in lines or [] if line]
    return {
        "id": key, "label": label, "title": title, "tone": tone, "at": at if at in COMPASS else None,
        "stats": [stat for stat in stats or [] if stat], "lines": shown[:LINES],
    }


def _timer(label: str, seconds: float | None, running: bool, target: float | None = None, word: str = "best") -> dict[str, Any] | None:
    """A time that counts on in the page while running, against a target: red once over it, green when
    it stopped under it."""
    if seconds is None and target is None:
        return None
    return {"label": label, "seconds": seconds, "running": running, "target": target, "word": word if target is not None else None, "text": None, "tone": None}


def _figure(label: str, text: str, word: str | None = None, tone: str | None = None) -> dict[str, Any]:
    return {"label": label, "seconds": None, "running": False, "target": None, "word": word, "text": text, "tone": tone}


def _line(text: str, tone: str | None = None, at: str | None = None) -> dict[str, Any]:
    return {"text": text, "tone": tone, "at": at if at in COMPASS else None}


def _join(*parts: Any) -> str:
    return " · ".join(str(part) for part in parts if part)


def _clock(seconds: float) -> str:
    minutes, rest = divmod(int(abs(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{rest:02}" if hours else f"{minutes}:{rest:02}"


def _count(number: int, word: str) -> str:
    return f"{number} {word}{'' if number == 1 else 's'}"


def _short(name: str) -> str:
    return re.split(r",| \(", name)[0].strip()


# ---------- the campaign ----------


def open_steps(state: dict[str, Any]) -> list[dict[str, Any]]:
    """The zone's steps still to do, the current one first. Left out: advice to skip something, and the
    steps that wait on a locked exit (the step through it and the step that opens it), which the
    route does later. The tablet page marks the same steps (laterSteps in app.js)."""
    steps = [step for step in state.get("steps") or [] if isinstance(step, dict)]
    locked = {item.get("zone") for item in (state.get("exits") or {}).get("items") or [] if item.get("locked") and not item.get("found")}
    later: set[Any] = set()
    for step in steps:
        gate = step.get("opensAfter")
        if gate and step.get("status") != "done" and step.get("zone") in locked:
            later.add(step.get("index"))
            if isinstance(gate, dict) and gate.get("step") is not None:
                later.add(gate["step"])
    left = [step for step in steps if step.get("status") != "done" and step.get("kind") != "skip" and step.get("index") not in later]
    # The server's current step can come after one passed by without a sign in the log.
    return sorted(left, key=lambda step: step.get("status") != "current")


def _step_line(step: dict[str, Any]) -> dict[str, Any]:
    reward = step.get("reward")
    return _line(_join(step.get("text"), reward), "todo" if reward else None, step.get("at"))


def _level_words(level: dict[str, Any], title: str | None = None) -> str:
    """The levelling advice, without what the title already says. "Clear packs on the way" says more
    than "Push on"."""
    detail = level.get("detail") or ""
    if level["kind"] == "push":
        return detail[:1].upper() + detail[1:]
    return _join(None if level["words"] == title else level["words"], detail)


def _level(state: dict[str, Any]) -> int | None:
    """The character's level, while the log is sure which character it is."""
    run = state.get("run") or {}
    return None if (run.get("identity") or {}).get("status") == "uncertain" else run.get("level")


def _level_figure(state: dict[str, Any]) -> dict[str, Any] | None:
    level, zone = _level(state), state.get("areaLevel") if state.get("mode") != "items" else None
    if not level:
        return _figure("Zone level", str(zone)) if zone else None
    under = (zone or 0) - level
    visiting = (state.get("verdict") or {}).get("visiting")
    tone = None if not zone or visiting or under <= 0 else "bad" if under > 2 else "todo"
    return _figure("Level", str(level), f"zone {zone}" if zone else None, tone)


def _here(state: dict[str, Any]) -> dict[str, Any]:
    """The current zone's split."""
    zones = ((state.get("run") or {}).get("splits") or {}).get("zones") or []
    return next((zone for zone in zones if zone.get("status") == "current"), {})


def _zone_timer(state: dict[str, Any]) -> dict[str, Any] | None:
    """The time in this zone, every visit of the run together as the best time counts them."""
    here = _here(state)
    seconds = here.get("seconds")
    return _timer("Zone", seconds if seconds is not None else state.get("zoneSeconds"), _live(state), here.get("best") or here.get("record"))


def _boss_name(name: str) -> str:
    return _short(name).split(" of ")[0]


def _boss_timer(state: dict[str, Any]) -> dict[str, Any] | None:
    """The time it took to get to this zone's boss: the one just reached, else the next one with a time
    from an earlier run, else the last one reached."""
    bosses = (state.get("run") or {}).get("bosses") or []
    met = sorted((boss for boss in bosses if boss.get("seconds") is not None), key=lambda boss: boss["at"])
    ahead = [boss for boss in bosses if boss.get("seconds") is None]
    boss = met[-1] if met and (not ahead or _just_met(state)) else ahead[0] if ahead else None
    return _timer(_boss_name(boss["name"]), boss.get("seconds"), False, boss.get("best")) if boss else None


def _just_met(state: dict[str, Any]) -> dict[str, Any] | None:
    """The boss reached in the last MET_SECONDS."""
    bosses = [boss for boss in (state.get("run") or {}).get("bosses") or [] if boss.get("at")]
    last = max(bosses, key=lambda boss: boss["at"], default=None)
    return last if last and 0 <= (state.get("now") or 0) - last["at"] <= MET_SECONDS else None


def _against(seconds: float, best: float | None) -> str | None:
    if best is None:
        return None
    delta = round(seconds - best)
    return f"{_clock(delta)} {'slower' if delta > 0 else 'faster'}" if delta else "equal to your best"


def _zone_cards(state: dict[str, Any]) -> list[dict[str, Any]]:
    verdict = state.get("verdict") or {}
    level = verdict.get("level") if verdict.get("band") else None
    label = state.get("zoneName") or "Waiting for the game"
    steps = open_steps(state)
    lines: list[Any] = []
    # An upgrade, a drop or a round trip leads; otherwise the step to do now does, because "Push on"
    # alone does not say where.
    if verdict.get("kind") in ("drop", "chain", "collect", "farm-here", "visit", "unknown", "campaign") or not steps:
        title, tone, at = verdict.get("headline") or state.get("objective") or "Push on", verdict.get("tone") or "calm", None
        upgrade, several = verdict.get("upgrade"), verdict.get("several")
        if verdict.get("kind") == "collect" and several:
            title = f"{_count(several['left'], 'upgrade')} left here"
            if not steps:
                lines += [_line(_join(_short(item["name"]), item.get("upgrade")), "todo") for item in several["items"] if item["status"] == "todo"]
        elif verdict.get("kind") == "collect" and upgrade:
            name = _short(upgrade["name"])
            if not any(name in step["text"] for step in steps[:2]):
                lines.append(_line(name, "todo"))
        lines += [_step_line(step) for step in steps[:2]]
    else:
        title, tone, at = steps[0]["text"], "todo" if steps[0].get("reward") else "calm", steps[0].get("at")
        lines.append(_line(steps[0]["reward"], "todo") if steps[0].get("reward") else None)
        lines += [_step_line(step) for step in steps[1:3]]
    visiting = verdict.get("visiting") or {}
    if visiting.get("next"):
        lines.insert(0, f"Next on the route: {visiting['next']['zoneName']}")
    if level:
        # The level figure above says how far under it is; this line says what to do about it.
        under = (level.get("gap") or 0) > 0
        if words := _level_words(level, title):
            lines.insert(0, _line(words, "bad" if under else "todo"))
    if not steps and state.get("nextZones"):
        lines.append(f"Next: {state['nextZones'][0]['name']}")
    cards = [_card("now", label, title, lines, tone=tone, at=at, stats=[_zone_timer(state), _level_figure(state), _boss_timer(state)])]
    cards += _run_cards(state)

    prep = state.get("bossPrep")
    if prep and prep.get("state") != "neutral":
        tone = {"gap": "bad", "ready": "good"}.get(prep["state"], "todo")
        cards.append(_card("boss", "Act boss", prep["headline"], [*(_line(gap, "bad") for gap in prep.get("gaps") or []), prep.get("note")], tone=tone))
    if card := _ways_card(state):
        cards.append(card)
    return cards


def _ways_card(state: dict[str, Any]) -> dict[str, Any] | None:
    """Where things are in this zone: the way on, then the places the notes know."""
    layout = state.get("layout") or {}
    way = layout.get("exit") or {}
    places = [poi for poi in layout.get("pois") or [] if poi.get("at") and poi.get("label")]
    if not way.get("direction") and not way.get("rule") and not places:
        return None
    title = "Way on" if way.get("direction") or way.get("rule") else "Places here"
    lines: list[Any] = [_line(poi["label"], None, poi["at"]) for poi in places]
    # The rule for finding the way on, where no compass point is sure; else the first tip.
    tips = state.get("tips") or []
    if way.get("rule") and not way.get("direction"):
        lines, tips = [_line(way["rule"][0].upper() + way["rule"][1:], "todo"), *lines], []
    return _card("ways", _join("Layout", layout.get("entrance") in COMPASS and f"you start {COMPASS[layout['entrance']]}"), title, [*lines[: LINES - len(tips[:1])], *tips[:1]], at=way.get("direction"))


def _town_cards(state: dict[str, Any]) -> list[dict[str, Any]]:
    verdict = state.get("verdict") or {}
    following = (state.get("nextZones") or [None])[0]
    rewards = state.get("rewardsToCollect") or []
    # A round trip's errand in this town is in the same list, as words of its own; the headline has the first.
    errands = [item for item in rewards if item.get("chain")]
    if verdict.get("kind") == "chain":
        errands = errands[1:]
    lines: list[Any] = [_line(item["reward"], "todo") for item in errands[:2]]
    lines += [_line(f"Collect {item['reward'] or 'the reward'} · {_short(item['name'])}", "todo") for item in rewards if not item.get("chain")][:2]
    points = ((state.get("run") or {}).get("passivePoints") or {}).get("unspent") or 0
    if points > 0:
        lines.append(_line(f"{_count(points, 'passive point')} to spend", "todo"))
    if verdict.get("kind") in ("chain", "drop", "campaign"):
        title, tone = verdict["headline"], verdict.get("tone") or "calm"
        lines.append(following and f"Next: {following['name']}")
    elif following:
        title, tone = f"Next: {following['name']}", "calm"
        lines.append(following.get("objective"))
    else:
        title, tone = state.get("objective") or "In town", "calm"
    stats = [_timer("Town", state.get("zoneSeconds"), _live(state)), _level_figure(state)]
    cards = [_card("now", _join(state.get("zoneName") or "Town", state.get("act")), title, lines, tone=tone, stats=stats)]
    cards += _run_cards(state)
    back = state.get("goBack") or []
    if back:
        cards.append(_card("back", "Worth going back for", back[0]["upgrade"], [
            _join(_short(back[0]["name"]), back[0]["zoneName"]),
            back[0].get("minutes") and f"About {back[0]['minutes']} min via {back[0].get('waypointName') or back[0]['zoneName']}",
            *(_join(item["upgrade"], item["zoneName"]) for item in back[1:3]),
        ], tone="todo"))
    return cards


def _campaign_cards(state: dict[str, Any]) -> list[dict[str, Any]]:
    """The act's permanent upgrades and the build plan, behind the cards about the zone and the run."""
    cards = []
    upgrades = state.get("upgrades") or {}
    left = [item for item in upgrades.get("items") or [] if item.get("status") in ("open", "here")]
    if left:
        left.sort(key=lambda item: not item.get("here"))
        cards.append(_card("upgrades", _join(upgrades.get("act"), "upgrades"), f"{len(left)} left", [
            _line(_join(item["upgrade"], "here" if item.get("here") else item.get("zoneName")), "todo" if item.get("here") else None) for item in left
        ]))
    if card := _plan_card(state.get("buildPlan")):
        cards.append(card)
    return cards


def _plan_card(plan: dict[str, Any] | None) -> dict[str, Any] | None:
    gems = ((plan or {}).get("gems") or {}).get("new") or []
    passives = (plan or {}).get("passives") or {}
    following = passives.get("next") or []
    if plan is None or not (gems or following):
        return None
    lines: list[Any] = [_line(_join(gem.get("skill"), *(gem.get("supports") or [])[:2]), "todo") for gem in gems[:2]]
    if following:
        names = list(dict.fromkeys(node["name"] for node in following))
        lines.append(f"Passives: {', '.join(names[:3])}")
    ahead = plan.get("next") or {}
    if ahead.get("level") and ahead.get("gems"):
        lines.append(f"Level {ahead['level']}: {', '.join(gem['skill'] for gem in ahead['gems'][:2] if gem.get('skill'))}")
    return _card("plan", "Build plan", _count(len(gems), "new gem") if gems else "Next passives", lines, tone="todo" if gems else "calm")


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


def _run_cards(state: dict[str, Any]) -> list[dict[str, Any]]:
    """The run's timing and the character's level."""
    run = state.get("run")
    if not run:
        return []
    delta = live_delta(state)
    if delta is None:
        title, tone = "No best run to compare", "calm"
    elif abs(delta) <= EVEN_SECONDS:
        title, tone = "Level with your best run", "calm"
    else:
        title, tone = f"{_clock(delta)} {'behind' if delta > 0 else 'ahead'}", "bad" if delta > 0 else "good"
    lines: list[Any] = []
    for boss in run.get("bosses") or []:
        name, best = _boss_name(boss["name"]), boss.get("best")
        if boss.get("seconds") is not None:
            slower = best is not None and round(boss["seconds"] - best) > 0
            lines.append(_line(_join(f"{name} at {_clock(boss['seconds'])}", _against(boss["seconds"], best)), None if best is None else "bad" if slower else "good"))
        else:
            lines.append(f"{name}: best {_clock(best)} to get there")
    lines = lines[:2]
    zones = (run.get("splits") or {}).get("zones") or []
    done = [zone for zone in zones if zone.get("status") == "done" and zone.get("atEntry") is not None and zone.get("seconds")]
    if done:
        last = max(done, key=lambda zone: zone["atEntry"])
        lines.append(_join(f"{last.get('shortName') or last['name']} took {_clock(last['seconds'])}", _against(last["seconds"], last.get("best") or last.get("record"))))
    eta = ((run.get("projection") or {}).get("act") or {}).get("eta")
    if eta and run.get("best"):
        lines.append(f"Act finish at about {_clock(eta)}")
    stats = [_timer("Act", run.get("actSeconds"), _live(state), run.get("best")), _timer("Run", run.get("seconds"), _live(state))]
    cards = [_card("time", _join("Timing", state.get("act")), title, lines, tone=tone, stats=stats)]

    level, zone = _level(state), state.get("areaLevel") if state.get("mode") != "items" else None
    if level:
        under = (zone or 0) - level
        advice = (state.get("verdict") or {}).get("level")
        following = (state.get("nextZones") or [None])[0]
        points = (run.get("passivePoints") or {}).get("unspent") or 0
        deaths = run.get("deaths")
        against = None
        if zone:
            against = f"{_count(under, 'level')} under this zone" if under > 0 else f"{_count(-under, 'level')} over this zone" if under < 0 else "Same level as this zone"
        cards.append(_card("level", "Level", f"You {level}" + (f" · zone {zone}" if zone else ""), [
            against and _line(_join(against, advice and _level_words(advice)), "bad" if under > 2 else "todo" if under > 0 else None),
            following and _join(f"Next: {following['name']}", following.get("areaLevel") and f"level {following['areaLevel']}"),
            _line(f"{_count(points, 'passive point')} to spend", "todo") if points > 0 else None,
            f"{_count(deaths, 'death')} this run" if deaths else None,
        ], tone="bad" if under > 2 else "calm"))
    return cards


# ---------- mapping ----------


def _map_cards(maps: dict[str, Any], live: bool) -> list[dict[str, Any]]:
    card = maps.get("map")
    if not card:
        last = maps.get("lastMap")
        if not last:
            return [_card("now", "Mapping", maps.get("place") or "Hideout")]
        tone = {"good": "good", "bad": "bad"}.get(last.get("pace") or "", "calm")
        return [_card("now", "Last map", _join(last["name"], last.get("tierWords")), [
            _line(_join(_clock(last["seconds"]), last.get("average") and f"average {_clock(last['average'])}"), tone),
            _count(last["deaths"], "death") if last.get("deaths") else None,
        ])]
    notes = card.get("notes") or {}
    level = (maps.get("character") or {}).get("level")
    return [_card("now", _join("Map", card.get("tierWords")), card["name"], [
        _line(card["fight"], "todo") if card.get("fight") else None,
        _line(f"Boss: {', '.join(card['bosses'])}") if card.get("bosses") else None,
        notes.get("note") or notes.get("line"),
    ], stats=[_timer("Map", card["seconds"], live, card.get("average"), "average"), _figure("Level", str(level)) if level else None])]


def _session_cards(maps: dict[str, Any]) -> list[dict[str, Any]]:
    session = maps.get("session") or {}
    if not session.get("maps"):
        return []
    xp = maps.get("xp") or {}
    return [_card("session", "This session", _count(session["maps"], "map"), [
        session.get("perHour") and f"{session['perHour']} an hour",
        session.get("averageSeconds") and f"Average {_clock(session['averageSeconds'])}",
        xp.get("rateWords") and _join(f"XP {xp['rateWords']}", xp.get("level") and f"level {xp['level']}"),
        _count(session["deaths"], "death") if session.get("deaths") else None,
    ])]


# ---------- trials ----------


def _trial_cards(trial: dict[str, Any]) -> list[dict[str, Any]]:
    title = trial.get("title") or "Trial"
    phase = trial.get("phase")
    if phase == "plan":
        floors = trial.get("floors") or []
        lead = next((floor for floor in floors if floor.get("lead")), floors[0] if floors else None)
        rooms = sorted((room for room in (lead or {}).get("rooms") or [] if room.get("median")), key=lambda room: room["median"])
        return [_card("now", title, "Fastest rooms for you" if rooms else "Ready to start", [f"{room['label']} {_clock(room['median'])}" for room in rooms])]
    if phase != "live":
        best = (trial.get("delta") or {}).get("overall")
        return [_card("now", title, trial.get("outcomeWords") or trial.get("resultWords") or "Finished", [
            trial.get("seconds") is not None and f"Time {_clock(trial['seconds'])}",
            _line("New best", "good") if trial.get("pb") else best and f"{_clock(best)} {'slower' if best > 0 else 'faster'} than your best",
        ])]
    pace = trial.get("pace") or {}
    ahead = None
    if pace.get("seconds") is not None:
        words = f"{_clock(pace['seconds'])} {'behind' if pace['seconds'] > 0 else 'ahead of'} your usual pace"
        ahead = _line("On your usual pace" if pace.get("tone") == "even" else words, {"good": "good", "bad": "bad"}.get(pace.get("tone") or ""))
    if trial.get("result"):  # the Trial of Chaos is over, the player still inside
        return [_card("now", title, trial.get("resultWords") or "Finished", [f"Time {_clock(trial['seconds'])}", ahead])]
    here = trial.get("round") or trial.get("room") or {}
    if not here and trial.get("next"):
        here = {"label": f"Round {trial['next']} next"}
    if trial.get("round"):
        where = f"Round {here['n']}" + (f" of {trial['roundsTotal']}" if trial.get("roundsTotal") else "")
    else:
        where = trial.get("floor") and f"Floor {trial['floor']['number']}"
    objective = here.get("objective") or {}
    lines = [
        _line(f"{objective['remaining']} of {objective['start']} left", "todo") if objective.get("remaining") is not None and objective.get("start") else None,
        ahead,
    ]
    stats = [
        _timer("Round" if trial.get("round") else "Room", here.get("seconds"), bool(here.get("running")), here.get("median"), "usual"),
        _timer("Trial", trial.get("seconds"), bool(trial.get("running")), (trial.get("target") or {}).get("seconds")),
    ]
    cards = [_card("now", _join(title.replace("Trial of the ", "").replace("Trial of ", ""), where), here.get("label") or title, lines, stats=stats)]
    dangers = [modifier["warning"] for modifier in trial.get("modifiers") or [] if modifier.get("warning")]
    if dangers:
        cards.append(_card("dangers", "Watch for", dangers[0], dangers[1:], tone="bad"))
    return cards


# ---------- alerts ----------


def _alert(state: dict[str, Any]) -> dict[str, str] | None:
    left = state.get("leftBehind")
    if left and (left.get("upgrades") or left.get("exits")):
        what = left["upgrades"][0]["upgrade"] if left.get("upgrades") else "an exit not found"
        return {"key": f"left|{left.get('at')}", "text": f"Left behind: {what} in {left['zoneName']}", "tone": "bad"}
    if boss := _just_met(state):
        words = _join(f"{_boss_name(boss['name'])} at {_clock(boss['seconds'])}", _against(boss["seconds"], boss.get("best")))
        slower = boss.get("best") is not None and round(boss["seconds"] - boss["best"]) > 0
        return {"key": f"boss|{boss['at']}", "text": words, "tone": "bad" if slower else "good"}
    # The filter is changed in the game's options, so it is said where the player can stop.
    if state.get("mode") != "items" or (state.get("trial") or {}).get("phase") == "live":
        return None
    warning = state.get("filterWarning") or {}
    if state.get("filterReminder"):
        # Never its name: the player chose it, and it may be the character's.
        return {"key": "filter|select", "text": "Select this character's item filter", "tone": "todo"}
    if warning.get("kind") == "reload" or warning.get("reload"):
        return {"key": "filter|reload", "text": "Reload your item filter", "tone": "todo"}
    if warning:
        return {"key": f"filter|{warning.get('kind')}", "text": "Check your item filter", "tone": "todo"}
    return None

