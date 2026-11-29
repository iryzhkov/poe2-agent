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
        2: ("Two ancient guardians await you ahead.", "That was an impressive display!")}
# Two floors of an endgame run: (room type, seconds at the character's settled pace).
PLAN = {
    1: [("escape", 38), ("ritual", 92), ("unknown", 96), ("escape", 34), ("chalice", 84), ("merchant", 40), ("hourglass", 68), ("boss", 104)],
    2: [("ritual", 86), ("escape", 36), ("room", 52), ("chalice", 90), ("hourglass", 64), ("boss", 132)],
}


def sekhema(log: Log, start: float, hero: str, named: str, pace: float, rng: random.Random, floors: int = 2,
            plan: dict[int, list[tuple[str, int]]] | None = None, level: int = 82, lobby: str = "G2_13") -> dict[str, Any]:
    """One Sekhema run's lines from start; returns the moments a fixture may stop at."""
    plan = plan or PLAN
    marks: dict[str, Any] = {"rooms": []}
    log.at(start - 60, f": {hero} ({named}) is now level {level}")
    log.zone(start - 40, lobby, 65 if level >= 65 else 22, 1)
    log.balbala(start - 10, "Another barya, another chance.")
    t = start
    for number in range(1, floors + 1):
        log.zone(t, f"Sanctum_{number}_Foyer_{number}", level - 2 if level >= 65 else 28, 100 + number)
        marks[f"floor{number}"] = t
        for kind, seconds in plan[number]:
            took = max(12, round(seconds * pace * rng.uniform(0.92, 1.08)))
            begin = t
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
                   "circles": "Offer up their lives...", "chimera": "The Vaal engineered some of the fiercest creatures to ever exist!"}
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


def state_at(lines: list[str], now: float, home: Path, name: str, afk: bool = False) -> dict[str, Any]:
    from poe2agent.companion.content import Content
    from poe2agent.companion.server import Companion
    from poe2agent.companion.views import snapshot

    folder = home / name
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "Client.txt"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    companion = Companion(db_path=folder / "companion.db", log=path, content=Content())
    companion.catch_up()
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
    history = Log()
    t = base
    for pace in (0.9, 0.88):
        sekhema(history, t, "ExampleMonk", "Invoker", pace, rng)
        t += 3600
    for pace in (1.45, 1.36, 1.3, 1.18, 1.12, 1.06, 1.03, 1.02):
        sekhema(history, t, hero, named, pace, rng)
        t += 3600
    current = Log()
    marks = sekhema(current, t, hero, named, 1.0, random.Random(11))
    lines = [line for _when, line in history.lines]

    def live(name: str, moment: float, note: str, afk: bool = False) -> None:
        state = state_at(lines + current.until(moment), moment, home, name, afk)
        write(args.out, name, state, note)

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
    summary_at = marks["end"] + 20
    live("trial-summary", summary_at, "After a two-floor run: the summary with ten earlier trials and their charts.")

    # A first campaign trial with no history at all.
    first = Log()
    first.zone(base - 7200, "G1_1", 1, 1)
    one = sekhema(first, base, hero, "Sorceress", 1.1, random.Random(3), floors=1, level=26,
                  plan={1: [("escape", 40), ("ritual", 100), ("escape", 36), ("unknown", 120), ("escape", 34), ("boss", 100)]})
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
    return 0


def write(out: Path, name: str, state: dict[str, Any], note: str) -> None:
    assert state.get("trial"), f"{name}: no trial in the state"
    out.mkdir(parents=True, exist_ok=True)
    doc = {"example": True, "note": f"Synthetic example data: a made-up character and trial. {note}", "state": state}
    (out / f"{name}.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {name}")


if __name__ == "__main__":
    raise SystemExit(main())
