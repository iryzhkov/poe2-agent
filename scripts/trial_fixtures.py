"""Write the trials-mode example fixtures (web/fixtures/trial-*.json) from synthetic logs.

Each fixture is the real page state: a synthetic Client.txt is read by the real companion (in a
scratch home) and the state is taken at a chosen moment, so the fixtures always have the shape the
server sends. Every character is made up (ExampleSorceress, ExampleMonk); no line comes from a real
log. Run it from the repository root:

    uv run python scripts/trial_fixtures.py [--out DIR]

The default output is the fixtures folder.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import random
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "src" / "poe2agent" / "companion" / "web" / "fixtures"
START = dt.datetime(2026, 11, 20, 18, 0, 0)  # the first synthetic trial; fixtures end on 2026-11-24
NOW = dt.datetime(2026, 11, 24, 11, 0, 0)


def scratch_home() -> Path:
    """Point every data and settings path at a scratch folder before the package is imported."""
    home = Path(tempfile.mkdtemp(prefix="trial-fixtures-"))
    user = home / "user"
    user.mkdir()
    os.environ.update({
        "POE2AGENT_HOME": str(home), "HOME": str(user), "XDG_CONFIG_HOME": str(user / ".config"),
        "XDG_DATA_HOME": str(user / ".local" / "share"), "POE2AGENT_CONFIG": str(user / "config.toml"),
        "POE2AGENT_CLIENT_LOG": str(home / "Client.txt"), "POE2AGENT_ECONOMY_HOURLY_SNAPSHOTS": "0",
        "POE2AGENT_VENDOR_AUTO_COPY": "0", "POE2AGENT_FILTER_DIR": str(home / "game-filters"),
    })
    return home


class Log:
    """Synthetic log lines at absolute moments."""

    def __init__(self) -> None:
        self.lines: list[tuple[float, str]] = []

    def at(self, when: float, text: str, level: str = "INFO") -> None:
        stamp = dt.datetime.fromtimestamp(when).strftime("%Y/%m/%d %H:%M:%S")
        self.lines.append((when, f"{stamp} 123456 abcd1234 [{level} Client 1] {text}"))

    def zone(self, when: float, area: str, level: int, seed: int) -> None:
        self.at(when, f'Generating level {level} area "{area}" with seed {seed}', "DEBUG")

    def balbala(self, when: float, words: str) -> None:
        self.at(when, f"Balbala, the Advisor: {words}")

    def master(self, when: float, words: str) -> None:
        self.at(when, f"The Trialmaster: {words}")

    def until(self, moment: float) -> list[str]:
        return [line for when, line in self.lines if when <= moment]


COMPLETE = {"escape": "Impressive endurance.", "ritual": "Good riddance.", "chalice": "A great challenge, overcome.",
            "hourglass": "That was close.", "room": "Onward!"}
BOSS = {1: ("The foe ahead is formidable. Steel yourself.", "I knew you would succeed!"),
        2: ("Two ancient guardians await you ahead.", "That was an impressive display!"),
        3: ("Beware the scorpion's sting.", "This was the end of the Trial in my time... But I sense another being resides here."),
        4: ("This battle is our sacred duty.", "I understand now. Perhaps my purpose was to be here, to aid you in this, all along.")}
# Two floors of an endgame run: (room type, seconds at the character's settled pace).
PLAN = {
    1: [("escape", 38), ("ritual", 92), ("unknown", 96), ("escape", 34), ("chalice", 84), ("merchant", 40), ("hourglass", 68), ("boss", 104)],
    2: [("ritual", 86), ("escape", 36), ("room", 52), ("chalice", 90), ("hourglass", 64), ("boss", 132)],
}
# A whole endgame run of four floors, the later floors longer and harder (Depths ends with Ashar,
# the Abyss with Zarokh).
PLAN4 = {
    1: PLAN[1], 2: PLAN[2],
    3: [("chalice", 104), ("escape", 50), ("ritual", 118), ("room", 70), ("hourglass", 88), ("boss", 170)],
    4: [("escape", 58), ("ritual", 126), ("chalice", 116), ("hourglass", 96), ("room", 76), ("boss", 230)],
}
# The same rooms played badly: every room slower than the character's median, the second Escape room
# slowest of all (the behind-pace fixtures are cut from it).
SLOW_PLAN = {
    1: [("escape", 50), ("ritual", 132), ("unknown", 110), ("escape", 64), ("chalice", 104), ("merchant", 40), ("hourglass", 92), ("boss", 130)],
    2: [("ritual", 110), ("escape", 48), ("room", 66), ("chalice", 112), ("hourglass", 80), ("boss", 160)],
}


def sekhema(log: Log, start: float, hero: str, named: str, pace: float, rng: random.Random, floors: int = 2,
            plan: dict[int, list[tuple[str, int]]] | None = None, level: int = 82, lobby: str = "G2_13",
            die: tuple[int, int] | None = None) -> dict[str, Any]:
    """One Sekhema run's lines from start; returns the moments a fixture may stop at. die: (floor,
    room index) the hero dies halfway through, which ends the run."""
    plan = plan or PLAN
    marks: dict[str, Any] = {"rooms": []}
    log.at(start - 60, f": {hero} ({named}) is now level {level}")
    log.zone(start - 40, lobby, 65 if level >= 65 else 22, 1)
    log.balbala(start - 10, "Another barya, another chance.")
    t = start
    for number in range(1, floors + 1):
        # The game data has three Foyer variants per floor (Foyer_1 to Foyer_3).
        log.zone(t, f"Sanctum_{number}_Foyer_{min(number, 3)}", level - 2 if level >= 65 else 28, 100 + number)
        marks[f"floor{number}"] = t
        for index_, (kind, seconds) in enumerate(plan[number]):
            took = max(12, round(seconds * pace * rng.uniform(0.92, 1.08)))
            begin = t
            marks.setdefault("begins", []).append((number, kind, begin))
            # Inside the room, past half its time: what the view shows while the room runs.
            marks.setdefault(f"in-{kind}", begin + round(took * 0.6))
            if die == (number, index_):
                log.at(begin + took // 2, f": {hero} has been slain.")
                log.balbala(begin + took // 2 + 1, "Be not disheartened.")
                log.zone(begin + took // 2 + 8, lobby, 65 if level >= 65 else 22, 1)
                marks["end"] = begin + took // 2 + 8
                return marks
            if kind == "escape":
                count = 5
                first = begin + 4
                step = (took - 6) / count
                for index in range(count + 1):
                    log.at(first + index * step, f": {count - index} Death Crystals remaining")
                    if index == 2:
                        marks.setdefault("escapeMid", []).append(first + index * step + 2)
                log.balbala(begin + took, COMPLETE[kind])
            elif kind == "unknown":
                log.at(begin + 8, ": Collected a Bronze Key")
                marks.setdefault("betweenRooms", begin + 30)
                # Says nothing; the next room's countdown splits it off.
            elif kind == "merchant":
                log.balbala(begin + 6, "Rest awhile.")
                log.balbala(begin + took - 12, "Ancient power.")
                log.balbala(begin + took, "Use that well.")
                marks.setdefault("merchant", begin + took - 8)
            elif kind == "boss":
                intro, dead = BOSS[number]
                log.balbala(begin + 12, intro)
                log.balbala(begin + took, dead)
                marks.setdefault(f"boss{number}", begin + 40)
                marks[f"floorDone{number}"] = begin + took + 20
                if number == 1:
                    log.at(begin + took + 30, ": Requires a Bronze Key to open")
            else:
                if kind == "ritual":
                    log.balbala(begin + took // 2, "An oasis in the desert.")
                    if number == 2:  # two more keys on the second floor: several held at once
                        log.at(begin + 10, ": Collected a Silver Key")
                        log.at(begin + 20, ": Collected a Gold Key")
                log.balbala(begin + took, COMPLETE[kind])
            marks["rooms"].append((kind, begin + took))
            marks.setdefault(f"done-{kind}", begin + took + 3)
            t = begin + took
        if number < floors:
            t += 45
    log.zone(t + 60, lobby, 65 if level >= 65 else 22, 1)
    marks["end"] = t + 60
    return marks


ENCOUNTER_LINES = {"unnamed": "Challenger... Prove yourself worthy of Chaos.", "kill": "Slay them all.", "survive": "Don't die.",
                   "circles": "Offer up their lives...", "chimera": "The Vaal engineered some of the fiercest creatures to ever exist!",
                   "monument": "Seek out the Cores.", "idols": "Crush their effigies.", "escort": "Escort the Idol."}
MODIFIER_LINES = ["Your protection decays...", "An overwhelming assault.", "Lightning descends.", "Slay them amongst the flames."]
PEDESTAL = ["Oh wipe that smile off your face...", "This is just a warm up...", "This is just the beginning."]


def chaos(log: Log, start: float, hero: str, named: str, pace: float, rng: random.Random, die_in: int | None = None) -> dict[str, Any]:
    marks: dict[str, Any] = {}
    log.at(start - 60, f": {hero} ({named}) is now level 36")
    log.zone(start - 20, "G3_10_Airlock", 38, 1)
    log.master(start - 5, "Where will your choices bring you this time?")
    log.zone(start, "G3_10", 38, int(start) % 100000)
    log.master(start + 4, "I hope you have learned since your previous attempt.")
    t = start + 12
    for n, (encounter, seconds) in enumerate((("unnamed", 60), ("circles", 170), ("kill", 95), ("chimera", 100)), start=1):
        log.master(t, MODIFIER_LINES[n - 1])
        t += 8
        log.master(t, ENCOUNTER_LINES[encounter])
        marks[f"round{n}"] = t
        took = round(seconds * pace * rng.uniform(0.92, 1.08))
        if die_in == n:
            log.at(t + took // 2, f": {hero} has been slain.")
            log.master(t + took // 2, "Better luck next time...")
            marks["died"] = t + took // 2 + 2
            log.zone(t + took // 2 + 5, "G3_10_Airlock", 38, 1)
            marks["end"] = t + took // 2 + 5
            return marks
        t += took
        if n < 4:
            log.master(t, PEDESTAL[n - 1])
            t += 10
    log.master(t, "You lose some... You win some...")
    log.master(t + 60, "Your merits are not without reward; approach the Altar and receive Chaos' blessing.")
    log.zone(t + 90, "G3_10_Airlock", 38, 1)
    marks["end"] = t + 90
    return marks


# An endgame attempt of seven rounds, a modifier chosen before each: (encounter, seconds, modifier line).
LONG_ROUNDS = [
    ("unnamed", 60, "Your protection decays..."), ("kill", 95, "An overwhelming assault."), ("survive", 120, "Lightning descends."),
    ("monument", 110, "Slay them amongst the flames."), ("idols", 90, "Be careful where you stand."),
    ("escort", 130, "A drought for the thirsty."), ("circles", 150, "Their skin grows stiff and resilient."),
]
LONG_PEDESTAL = ["Oh wipe that smile off your face...", "This is just a warm up...", "This is just the beginning.", "Halfway? Impressive.",
                 "Almost there; keep it up Mortal.", "Could hardly call that a challenge..."]


def chaos_long(log: Log, start: float, hero: str, named: str, pace: float, rng: random.Random) -> dict[str, Any]:
    """An endgame Trial of Chaos attempt of seven rounds, won."""
    marks: dict[str, Any] = {}
    log.at(start - 60, f": {hero} ({named}) is now level 84")
    log.zone(start - 20, "G3_10_Airlock", 75, 1)
    log.zone(start, "G3_10", 75, int(start) % 100000)
    t = start + 12
    for n, (encounter, seconds, modifier) in enumerate(LONG_ROUNDS, start=1):
        log.master(t, modifier)
        t += 8
        log.master(t, ENCOUNTER_LINES[encounter])
        marks[f"round{n}"] = t
        t += round(seconds * pace * rng.uniform(0.92, 1.08))
        if n < len(LONG_ROUNDS):
            log.master(t, LONG_PEDESTAL[n - 1])
            t += 10
    log.master(t + 60, "Your merits are not without reward; approach the Altar and receive Chaos' blessing.")
    log.zone(t + 90, "G3_10_Airlock", 75, 1)
    marks["end"] = t + 90
    return marks


def state_at(lines: list[str], now: float, home: Path, name: str, afk: bool = False, dismissed: bool = False) -> dict[str, Any]:
    from poe2agent.companion.content import Content
    from poe2agent.companion.server import Companion
    from poe2agent.companion.views import snapshot

    folder = home / name
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "Client.txt"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    companion = Companion(db_path=folder / "companion.db", log=path, content=Content())
    companion.catch_up()
    if dismissed:  # every earlier trial's summary closed, as before a new run
        for row in companion.trials.recent(1000):
            companion.trials.dismiss(row["id"])
    if afk:
        companion.tracker.afk = companion.tracker.afk_flag = True
    state = snapshot(companion.tracker, companion.content, now=now)
    state["mapping"] = companion.tracker.mapping()
    # The heartbeat is the wall clock of the run that made the fixture: pin it to the fixture's moment.
    state["observation"] |= {"serverSeen": now, "serverRunning": True}
    companion.tracker.close()
    return json.loads(json.dumps(state))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=FIXTURES)
    args = parser.parse_args()
    home = scratch_home()
    sys.path.insert(0, str(ROOT / "src"))
    from poe2agent.companion import trials

    trials.league_version = lambda: ("Example League", "0.4")  # a made-up league and patch
    assert str(Path(os.environ["POE2AGENT_HOME"])) == str(home)
    rng = random.Random(7)
    base = START.timestamp()
    hero, named = "ExampleSorceress", "Stormweaver"

    # Endgame Sekhemas: another character's two fast runs, then the hero's runs getting faster and
    # settling; the last one is the one the fixtures are about.
    # The earlier runs never met an Hourglass room on the second floor, so this run's is compared
    # with the Hourglass rooms of all floors (the fallback, marked).
    earlier = {1: PLAN[1], 2: [room for room in PLAN[2] if room[0] != "hourglass"]}
    history = Log()
    t = base
    for pace in (0.9, 0.88):
        sekhema(history, t, "ExampleMonk", "Invoker", pace, rng, plan=earlier)
        t += 3600
    for pace in (1.45, 1.36, 1.3, 1.18, 1.12, 1.06, 1.03, 1.02):
        sekhema(history, t, hero, named, pace, rng, plan=earlier)
        t += 3600
    current = Log()
    marks = sekhema(current, t, hero, named, 1.0, random.Random(11))
    lines = [line for _when, line in history.lines]

    def live(name: str, moment: float, note: str, afk: bool = False) -> None:
        state = state_at(lines + current.until(moment), moment, home, name, afk)
        write(args.out, name, state, note)

    # In the lobby before the run, the earlier summaries closed: the route plan from the history.
    lobby = t - 30
    write(args.out, "trial-lobby", state_at(lines + current.until(lobby), lobby, home, "trial-lobby", dismissed=True),
          "In the Sekhema lobby before a run: each floor's room types ranked fastest first from earlier runs.")
    live("trial-escape", marks["escapeMid"][1], "In an Escape room: the Death Crystal countdown is on.")
    live("trial-afk", marks["escapeMid"][1], "The same room while away: the view dims to its clocks.", afk=True)
    live("trial-ritual-done", marks["done-ritual"], "A Ritual room just done: its time against the best for Ritual rooms.")
    live("trial-between", marks["betweenRooms"], "Between rooms: the next room's type is not known until Balbala calls it.")
    live("trial-chalice-done", marks["done-chalice"], "A Chalice room just done.")
    live("trial-merchant", marks["merchant"], "At Balbala's merchant.")
    live("trial-hourglass-done", marks["done-hourglass"], "An Hourglass room just done (its line is inferred, not yet seen in a log).")
    live("trial-room-done", marks["done-room"], "A room whose completion line names no type.")
    live("trial-boss", marks["boss1"], "Fighting the floor boss, Rattlecage.")
    live("trial-floor-done", marks["floorDone1"], "Floor 1 done: the reward room, with a key to spend.")
    # The rooms whose type the log names only when they are done: while they run the view shows a
    # room of unknown type (no line marks an Hourglass, Ritual, Chalice or Gauntlet room starting).
    live("trial-hourglass-live", marks["in-hourglass"], "Inside an Hourglass room: no line names it until it is done, so its type is not known yet.")
    live("trial-ritual-live", marks["in-ritual"], "Inside a Ritual room, after drinking at a fountain: its type shows when it is done.")
    live("trial-chalice-live", marks["in-chalice"], "Inside a Chalice room: its type shows when it is done.")
    live("trial-gauntlet-live", marks["in-room"], "Inside a room whose completion line names no type (the Gauntlet's, probably), three keys held.")
    summary_at = marks["end"] + 20
    live("trial-summary", summary_at, "After a two-floor run: the summary with ten earlier trials and their charts.")

    # The same history, then a bad run: behind its medians and its best, room by room.
    slow = Log()
    bad = sekhema(slow, t, hero, named, 1.0, random.Random(11), plan=SLOW_PLAN)
    second_escape = [begin for number, kind, begin in bad["begins"] if (number, kind) == (1, "escape")][1]

    def behind(name: str, moment: float, note: str) -> None:
        write(args.out, name, state_at(lines + slow.until(moment), moment, home, name), note)

    behind("trial-escape-over-best", second_escape + 35, "A slow run's second Escape room, past its best but inside its median: the clock turns white, \"over best\".")
    behind("trial-escape-over-median", second_escape + 52, "The same Escape room later, past its median: the room clock is red.")
    behind("trial-ritual-slow", bad["done-ritual"], "A Ritual room just done well behind its median.")
    chalice = [begin for number, kind, begin in bad["begins"] if (number, kind) == (1, "chalice")][0]
    behind("trial-behind", chalice + 95, "Inside a room of unknown type in a slow run: the run behind its median and its best, the ladder of types it may be mostly passed.")
    behind("trial-floor-behind", bad["floorDone1"], "Floor 1 done in a slow run: behind the best run at the floor's finish and behind the median floor.")

    # A character getting slower (a worse build, say): the summary's trends point the wrong way.
    worse = Log()
    w = base
    worse_rng = random.Random(23)  # its own, so the fixtures after it keep their numbers
    for pace in (0.98, 1.0, 1.0, 1.03, 1.08, 1.14, 1.2, 1.26):
        sekhema(worse, w, hero, named, pace, worse_rng, plan=earlier)
        w += 3600
    last = sekhema(worse, w, hero, named, 1.3, random.Random(19), plan=earlier)
    moment = last["end"] + 20
    write(args.out, "trial-summary-slower", state_at(worse.until(moment), moment, home, "trial-summary-slower"),
          "After a run in a stretch of runs getting slower: the trends say so in red.")

    # A run that dies on the second floor: its summary.
    failed = Log()
    lost = sekhema(failed, marks["end"] + 3600, hero, named, 1.0, random.Random(13), die=(2, 3))
    state = state_at(lines + [line for _when, line in current.lines] + failed.until(lost["end"] + 20), lost["end"] + 20, home, "trial-summary-failed")
    write(args.out, "trial-summary-failed", state, "A run that died on the second floor: no whole-run comparison, its rooms against their medians.")

    # A first campaign trial with no history at all.
    first = Log()
    first.zone(base - 7200, "G1_1", 1, 1)
    one = sekhema(first, base, hero, "Sorceress", 1.1, random.Random(3), floors=1, level=26,
                  plan={1: [("escape", 40), ("ritual", 100), ("escape", 36), ("unknown", 120), ("escape", 34), ("boss", 100)]})
    # An endgame character walking into the lobby with no run of its own (no campaign act change
    # before it, so no act card).
    fresh = Log()
    fresh.at(base - 60, ": ExampleWarrior (Titan) is now level 82")
    fresh.zone(base - 40, "G2_13", 65, 1)
    write(args.out, "trial-lobby-first", state_at(fresh.until(base - 30), base - 30, home, "trial-lobby-first"),
          "In the Sekhema lobby before the character's first run: no history to rank rooms by.")
    state = state_at(first.until(one["end"] + 20), one["end"] + 20, home, "trial-summary-first")
    write(args.out, "trial-summary-first", state, "The first trial of a character in a league: no history, so no bests, trends or charts yet.")

    # Chaos: earlier attempts, then a live one and its summary.
    chaos_log = Log()
    t = base
    for pace, die in ((1.3, 2), (1.2, None), (1.1, None), (1.05, None)):
        chaos(chaos_log, t, hero, named, pace, rng, die_in=die)
        t += 3600
    chaos_lines = [line for _when, line in chaos_log.lines]
    now_log = Log()
    attempt = chaos(now_log, t, hero, named, 0.97, random.Random(5))
    for name, moment, note in (
        ("trial-chaos-round", attempt["round3"] + 40, "Trial of Chaos, round 3 of 4, with the modifiers chosen so far."),
        ("trial-chaos-boss", attempt["round4"] + 30, "Trial of Chaos, the boss round."),
        ("trial-chaos-summary", attempt["end"] + 15, "After a won attempt: the summary with earlier attempts."),
    ):
        write(args.out, name, state_at(chaos_lines + now_log.until(moment), moment, home, name), note)
    died_log = Log()
    died = chaos(died_log, t, hero, named, 1.0, random.Random(9), die_in=2)
    write(args.out, "trial-chaos-death", state_at(chaos_lines + died_log.until(died["died"]), died["died"], home, "trial-chaos-death"),
          "Trial of Chaos: died in round 2, a moment before being sent back to the temple.")

    # An endgame attempt deep in its rounds, with seven modifiers active, after two earlier ones.
    long_log = Log()
    t = base
    for pace in (1.15, 1.05):
        chaos_long(long_log, t, hero, named, pace, rng)
        t += 3600
    deep = Log()
    seven = chaos_long(deep, t, hero, named, 1.0, random.Random(17))
    moment = seven["round7"] + 45
    write(args.out, "trial-chaos-many", state_at([line for _when, line in long_log.lines] + deep.until(moment), moment, home, "trial-chaos-many"),
          "Trial of Chaos in the endgame: round 7 with seven modifiers active.")

    # Whole endgame runs of four floors (Caverns, Ruins, Depths, Abyss): a character tuning its build
    # over eight runs, then the lobby before a ninth and that run's summary.
    four = Log()
    t = base
    four_rng = random.Random(31)  # its own, so the fixtures above keep their numbers
    for pace in (1.4, 1.3, 1.22, 1.15, 1.1, 1.06, 1.04, 1.03):
        sekhema(four, t, hero, named, pace, four_rng, floors=4, plan=PLAN4)
        t += 3 * 3600
    four_lines = [line for _when, line in four.lines]
    run4 = Log()
    deep4 = sekhema(run4, t, hero, named, 0.99, random.Random(37), floors=4, plan=PLAN4)
    write(args.out, "trial-lobby-4f", state_at(four_lines + run4.until(t - 30), t - 30, home, "trial-lobby-4f", dismissed=True),
          "In the Sekhema lobby before a four-floor endgame run: the first floor leads, the later floors compact beside it.")
    moment = deep4["end"] + 20
    write(args.out, "trial-summary-4f", state_at(four_lines + run4.until(moment), moment, home, "trial-summary-4f"),
          "After a four-floor endgame run: each floor collapses to its headline, the last floor played open.")
    return 0


def write(out: Path, name: str, state: dict[str, Any], note: str) -> None:
    assert state.get("trial"), f"{name}: no trial in the state"
    out.mkdir(parents=True, exist_ok=True)
    doc = {"example": True, "note": f"Synthetic example data: a made-up character and trial. {note}", "state": state}
    (out / f"{name}.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {name}")


if __name__ == "__main__":
    raise SystemExit(main())
