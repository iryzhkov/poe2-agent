"""Which skills work as a chain: one leaves something behind that the next one uses.

The links come from the game texts, read against data/combos.yaml. starter.py measures what a chain is worth."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from .bridge import PobBridge

Row = dict[str, Any]
MAX_SKILLS = 4
LONG_NAME = 9
# How long an Ignite lasts when the skill does not say more.
AILMENT_SECONDS = 4.0
_BONUS = re.compile(r"(\d+)% more (?:Damage|Arrows)|to deal (\d+)% more Damage", re.IGNORECASE)
_WHEN = re.compile(r"Infused|Consum|was used up", re.IGNORECASE)
_ELEMENT_WORDS = {"Cold": r"\b(Cold|Ice|Icy)\b", "Lightning": r"\b(Lightning|Shocked)\b", "Fire": r"\b(Fire|Ignited)\b"}
# Parts that exist only with one certain element, such as Cold-Infused, or the three blasts of Snap.
_ELEMENT_PART = re.compile(r"^(Cold|Lightning|Fire)(-Infused)?$")


@dataclass(frozen=True)
class Skill:
    name: str
    text: str
    lines: tuple[str, ...] = ()
    types: frozenset = frozenset()
    weapons: frozenset = frozenset()
    granted_by: str | None = None
    parts: tuple[str, ...] = ()
    cast: float = 1.0
    # A support gem: the skill types it needs, in the order of the game data, where AND and OR join the two before.
    requires_types: tuple[str, ...] = ()
    # A skill with a support gem in it, such as Pounce + Mark for Death.
    support: str | None = None

    @property
    def gem(self) -> str:
        """The name of the skill gem without its support."""
        return gem_of(self.name)

    def bonus(self, state: str = "") -> float:
        """How many times the damage it deals once it has the state (or any) that it uses, when a line of the skill says so."""
        about = next((row.get("bonus_line") for row in states() if row["name"] == state), None) or state.split(" ")[0]
        found = [int(match[1] or match[2]) for line in self.lines if _WHEN.search(line) and " per " not in line and about in line
                 for match in _BONUS.finditer(line)]
        # The lower one when ordinary and unique enemies differ.
        return 1 + min(found) / 100 if found else 1.0

    def fits(self, other: Skill) -> bool:
        """Whether one weapon allows both. Spells go with everything."""
        return not self.weapons or not other.weapons or bool(self.weapons & other.weapons)


def gem_of(name: str) -> str:
    return name.split(" + ")[0]


def settings(state: Row) -> dict[str, Any]:
    """The PoB settings for an enemy that has this debuff, and their values."""
    debuff = state.get("debuff") or {}
    if isinstance(debuff, str):
        return {debuff: True}
    return dict.fromkeys(debuff, True) if isinstance(debuff, list) else dict(debuff)


def _supported(needed: tuple[str, ...], types: frozenset) -> bool:
    """Whether skill types meet what a support gem needs. Without AND or OR any one of them is enough."""
    stack: list[bool] = []
    for word in needed:
        if word in ("AND", "OR") and len(stack) >= 2:
            right, left = stack.pop(), stack.pop()
            stack.append(left and right if word == "AND" else left or right)
        elif word not in ("AND", "OR", "NOT"):
            stack.append(word in types)
    return any(stack)


def supports(support: Skill, skill: Skill) -> bool:
    """Whether the support gem can go on the skill. A skill that triggers a Mark, such as Pounce, takes Mark supports."""
    triggered = {word for word in support.requires_types if word not in ("AND", "OR", "NOT")
                 and re.search(rf"\b{word}\b[^.]*\bTriggered\b|\bTriggers?\b[^.]*\b{word}\b", skill.text)}
    return _supported(support.requires_types, skill.types | triggered)


def with_support(skill: Skill, support: Skill) -> Skill:
    """The skill with the support gem in it, which does what the text of both says."""
    return Skill(f"{skill.name} + {support.name}", f"{skill.text} {support.text}", skill.lines + support.lines, skill.types,
                 skill.weapons, skill.granted_by, skill.parts, skill.cast, support=support.name)


@lru_cache(maxsize=1)
def states() -> list[Row]:
    return yaml.safe_load(Path(__file__).with_name("data").joinpath("combos.yaml").read_text(encoding="utf-8"))["states"]


@lru_cache(maxsize=1)
def repeat_bonuses() -> list[Row]:
    return yaml.safe_load(Path(__file__).with_name("data").joinpath("combos.yaml").read_text(encoding="utf-8"))["repeat_bonus"]


def in_a_row(skill: str, uses_per_second: float, seconds: float = 60.0) -> tuple[float, int]:
    """How many times the damage a skill deals on average over a fight when it gains for every use in a row, and the uses
    it takes to reach the most. 1.0 for a skill without such a bonus."""
    row = next((row for row in repeat_bonuses() if (row.get("skill") or "").lower() == skill.lower() and row.get("in_a_row")), None)
    if not row or uses_per_second <= 0:
        return 1.0, 0
    uses = max(1, int(seconds * uses_per_second))
    steps = -(-row["most"] // row["in_a_row"])
    times = [1 + min(row["most"], row["in_a_row"] * done) / 100 for done in range(uses)]
    return sum(times) / uses, steps + 1


def per_skill_recently(minion: str | None) -> float:
    """Percent more damage a minion deals for each damaging skill used in the last 4 seconds."""
    return next((row["per_skill_recently"] for row in repeat_bonuses()
                 if minion and (row.get("minion") or "").lower() == minion.lower() and row.get("per_skill_recently")), 0.0)


def state_named(name: str) -> Row:
    """The general state with this name. A link that only a text names has none."""
    return next((row for row in states() if row["name"] == name), {})


def part_fits(skill: str, part: str | None, state: str) -> bool:
    """Whether this state can bring about a part of a skill that needs a setup. A Cold-Infused part needs a Cold Infusion."""
    element = state_named(state).get("element")
    if part and (only := _ELEMENT_PART.search(part)):
        return only[1] == element
    if part and (charged := re.search(r"^(\w+)-Charged$", part)):
        # Rend calls it Lightning-Charged and uses any Power Charge.
        return state.endswith(" Charge") and (state == f"{charged[1]} Charge" or not state_named(f"{charged[1]} Charge"))
    if part == "Oil Ground":
        return state in ("Something to detonate", "Ignited enemy")
    about = [name for name, words in _ELEMENT_WORDS.items() if part and part != skill and re.search(words, part)]
    return not about or not element or element in about


def unreliable(skill: Skill, state: str) -> str | None:
    """Why the skill cannot give the state whenever another one needs it."""
    if state.endswith(" Charge") and re.search(r"\bkill|\bCull|devour", skill.text):
        return f"{skill.name} gives a {state} only for a kill, so not against a lone boss."
    if state.endswith(" Charge") and re.search(r"chance to grant you a (Power|Frenzy) Charge", skill.text):
        return f"{skill.name} gives a {state} only by chance, so not every round."
    if "Persistent" in skill.types and "CreatesMinion" not in skill.types and state_named(state):
        return f"{skill.name} works in the background and gives {state} now and then, not once per round."
    return None


def takes(state: str, skill: Skill) -> bool:
    """Whether the skill uses the state up, so that nothing is left for the next one."""
    row = state_named(state)
    return bool(row.get("used_up")) and uses(row, skill) and "consum" in skill.text.lower()


def duration(skill: Skill, unknown: float = AILMENT_SECONDS) -> float:
    """Seconds that what the skill leaves behind lasts."""
    found = re.search(r"(?:Detonation Time|\w+ duration) is ([\d.]+) seconds", " | ".join(skill.lines))
    return float(found[1]) if found else unknown


def delay(skill: Skill, cast_every: float | None) -> float:
    """Seconds until a skill that leaves something behind when it ends has ended. cast_every is for Spells cast near it."""
    text = " | ".join(skill.lines)
    seconds = duration(skill, 0.0)
    bolts, every = re.search(r"expires after firing (\d+) bolts", text), re.search(r"a bolt every ([\d.]+) seconds", text)
    if bolts and every:
        rate = 1 / float(every[1]) + (1 / cast_every if cast_every and "when you cast a Spell" in text else 0.0)
        seconds = min(seconds, int(bolts[1]) / rate)
    return seconds


def _found(pattern: str | None, text: str) -> bool:
    return bool(pattern and re.search(pattern, text, re.IGNORECASE))


def uses(state: Row, skill: Skill) -> bool:
    return _found(state.get("used_by"), skill.text) or bool(skill.types & set(state.get("used_by_types", [])))


def makes(state: Row, skill: Skill) -> bool:
    text = skill.text
    if _found(state.get("not_made_by"), text):
        return False
    if state.get("payoff") != "first":
        # "Consumes Shock" in one sentence does not mean that the skill Shocks.
        text = " ".join(part for part in re.split(r"(?<=\.)\s+", text) if not _found(state.get("used_by"), part))
    every = set(state.get("made_by_all_types", []))
    return (_found(state.get("made_by"), text) or _found(state.get("made_by_lines"), " | ".join(skill.lines))
            or bool(skill.types & set(state.get("made_by_types", []))) or skill.name in state.get("also_made_by", [])
            or bool(every) and every <= skill.types)


@lru_cache(maxsize=2)
def skills(pob_dir: Path) -> tuple[Skill, ...]:
    """Every gem a player can socket, and every skill an ascendancy grants."""
    found: dict[str, Skill] = {}

    def add(name: str, info: Row, granted_by: str | None = None) -> None:
        lines = tuple(dict.fromkeys(line.replace("\n", " ") for part in info["statSets"] for line in part["lines"]))
        found.setdefault(name, Skill(name, info.get("description") or "", lines, frozenset(info.get("skillTypes", [])),
                                     frozenset(info.get("weapons") or []), granted_by,
                                     tuple(part["label"] for part in info["statSets"] if part.get("label")),
                                     float(info.get("castTime") or 1.0)))

    with PobBridge(pob_dir=pob_dir) as bridge:
        for group in bridge.call("ascendancies")["classes"]:
            for ascendancy in group["ascendancies"]:
                for node in bridge.call("ascendancies", name=ascendancy)["nodes"]:
                    for line in node.get("stats", []):
                        if line.startswith("Grants Skill: "):
                            name = line.removeprefix("Grants Skill: ")
                            try:
                                add(name, bridge.call("gem_info", name=name), ascendancy)
                            except RuntimeError:
                                continue  # PoB does not know it yet.
        for gem in bridge.call("gem_search", query="", support=False, limit=5000)["results"]:
            if "{0}" not in gem["name"]:
                info = bridge.call("gem_info", name=gem["name"])
                always = any(gem["name"] in state.get("also_made_by", []) for state in states())
                if always or any(info.get("gem", {}).get(need) for need in ("reqStr", "reqDex", "reqInt")):
                    add(gem["name"], info)
    return tuple(found.values())


@lru_cache(maxsize=2)
def support_gems(pob_dir: Path) -> tuple[Skill, ...]:
    """The support gems that let a skill put a debuff on enemies, such as Mark for Death."""
    found = []
    with PobBridge(pob_dir=pob_dir) as bridge:
        for gem in bridge.call("gem_search", query="", support=True, limit=5000)["results"]:
            if "{0}" in gem["name"]:
                continue
            info = bridge.call("gem_info", name=gem["name"])
            lines = tuple(dict.fromkeys(line.replace("\n", " ") for part in info["statSets"] for line in part["lines"]))
            one = Skill(gem["name"], info.get("description") or "", lines, requires_types=tuple(info.get("requireSkillTypes") or ()))
            if any(makes(state, one) for state in states() if state.get("debuff")):
                found.append(one)
    return tuple(found)


def links(known: tuple[Skill, ...]) -> list[Row]:
    """Every pair where the second skill uses what the first one leaves, or where a text names the other skill."""
    rows = []
    for state in states():
        users = [skill for skill in known if uses(state, skill)]
        for first in known:
            if makes(state, first):
                rows += [{"first": first, "then": then, "state": state["name"], "note": state.get("note"), "builds_up": state.get("builds_up", False),
                          "elements": state.get("element_from"), "unreliable": unreliable(first, state["name"]),
                          "payoff": first if state.get("payoff") == "first" else then}
                         for then in users if then is not first and first.fits(then) and _together(first, then)]
    paired = {frozenset((row["first"].name, row["then"].name)) for row in rows}
    for then in known:
        for first in known:
            # Short names are also ordinary words, such as Snap.
            named = (" " in first.name or len(first.name) >= LONG_NAME) and re.search(rf"\b{re.escape(first.name)}s?\b", then.text)
            if named and first is not then and first.fits(then) and _together(first, then) and frozenset((first.name, then.name)) not in paired:
                # "Flameblast can target a Solar Orb" stands in the text of the Solar Orb.
                after = re.search(rf"(^|\. ){re.escape(first.name)} can ", then.text)
                before, last = (then, first) if after else (first, then)
                rows.append({"first": before, "then": last, "state": before.name, "note": None, "builds_up": False,
                             "elements": None, "unreliable": None, "payoff": last})
    return rows


def _together(one: Skill, other: Skill) -> bool:
    return not one.granted_by or not other.granted_by or one.granted_by == other.granted_by


def setups(known: tuple[Skill, ...], name: str) -> list[Row]:
    """The links in which this skill deals the damage."""
    return [row for row in links(known) if row["payoff"].name.lower() == name.lower()]


def partner(row: Row) -> Skill:
    return row["then"] if row["payoff"] is row["first"] else row["first"]


def needs(skill: Skill) -> list[str]:
    """The states this skill uses itself."""
    return [state["name"] for state in states() if uses(state, skill) and state.get("payoff") != "first"]


def requires(state: Row, skill: Skill) -> list[str]:
    """The states of which the skill needs one before it makes this one. Ice Nova needs a Cold Infusion to leave Chilled Ground."""
    if (state.get("payoff") == "first" or _found(state.get("made_by_lines"), " | ".join(skill.lines))
            or skill.types & set(state.get("made_by_types", [])) or skill.name in state.get("also_made_by", [])):
        return []
    needed: list[str] = []
    for sentence in re.split(r"(?<=\.)\s+", skill.text):
        if _found(state.get("made_by"), sentence) and not _found(state.get("used_by"), sentence):
            found = [other["name"] for other in states() if other is not state and "element_from" not in other
                     and other.get("payoff") != "first" and _found(other.get("used_by"), sentence)]
            if not found:
                return []
            needed += found
    return needed


def _turns(skill: Skill) -> Row:
    """Which ailment a skill such as Snap turns into which Infusion."""
    return next((state["element_from"] for state in states() if "element_from" in state and makes(state, skill)), {})


def helpers(known: tuple[Skill, ...], partner_: Skill, rows: list[Row]) -> list[Skill]:
    """The skills that could give a partner what it needs itself before these links work."""
    needed = {state for row in rows for state in requires(state_named(row["state"]), partner_)} | {
        state for state in needs(partner_) if "Infusion" not in state}
    return [one for one in known if one is not partner_ and one.fits(partner_) and _together(one, partner_)
            and any(makes(state_named(state), one) and not unreliable(one, state) or state in _turns(one).values() for state in needed)]


class Round:
    """Skills used one after the other, over and over, the one that deals the damage last.

    What one leaves lasts until a skill uses it up, also into the next round. dependent names the skills that do
    nothing at all without a state they use."""

    def __init__(self, order: list[Skill], dependent: frozenset[str] = frozenset()):
        self.order, self.dependent = order, dependent

    def _before(self, skill: Skill) -> list[Skill]:
        """The others, the latest one first."""
        place = self.order.index(skill)
        return [*reversed(self.order[:place]), *reversed(self.order[place + 1:])]

    def has(self, skill: Skill, state: str, seen: frozenset = frozenset()) -> bool:
        """Whether the state is there when the skill is used."""
        if (skill.name, state) in seen:
            return True  # The round feeds itself.
        seen |= {(skill.name, state)}
        for other in self._before(skill):
            if self.gives(other, state, seen):
                return True
            if takes(state, other):
                return False
        return False

    def gives(self, skill: Skill, state: str, seen: frozenset = frozenset()) -> bool:
        row = state_named(state)
        if not self.works(skill, seen):
            return False
        if makes(row, skill) and (not (needed := requires(row, skill)) or any(self.has(skill, one, seen) for one in needed)):
            return True
        return any(infusion == state and self.has(skill, ailment, seen) for ailment, infusion in _turns(skill).items())

    def works(self, skill: Skill, seen: frozenset = frozenset()) -> bool:
        return (skill.name not in self.dependent or skill is self.order[-1]
                or any(self.has(skill, state, seen) for state in needs(skill) if "Infusion" not in state))

    def given(self, skill: Skill) -> list[str]:
        """The states that are there for the skill, apart from Infusions."""
        return [state for state in needs(skill) if "Infusion" not in state and self.has(skill, state)]

    def working(self, row: Row) -> list[Row]:
        """The link with the state it really leaves for the main skill, or nothing. source is the ailment that an Infusion comes from."""
        one, state = partner(row), row["state"]
        # What an earlier skill leaves is gone when one in between uses it up.
        between = self.order[self.order.index(one) + 1:-1]
        if row["elements"]:
            return [{**row, "state": infusion, "source": ailment, "builds_up": state_named(ailment).get("builds_up", False)}
                    for ailment, infusion in row["elements"].items()
                    if uses(state_named(infusion), row["then"]) and self.works(one) and self.has(one, ailment)
                    and not any(takes(infusion, other) for other in between)]
        if not state_named(state) or row["payoff"] is row["first"]:
            fine = self.works(one)
        else:
            fine = self.gives(one, state) and not any(takes(state, other) for other in between)
        return [{**row, "source": None}] if fine else []

    def lacking(self, skill: Skill) -> list[str]:
        """What the skill would leave for another one here if it had what it needs itself."""
        if not self.works(skill):
            return []
        return [f"{skill.name} gives {row['name']} only when it has {' or '.join(needed)}, which no other skill here leaves for it."
                for row in states() if "element_from" not in row and makes(row, skill) and not self.gives(skill, row["name"])
                and (needed := requires(row, skill)) and any(uses(row, other) for other in self.order if other is not skill)]

    def wait(self, cast_every: float | None) -> float:
        """Seconds that the slowest setup needs to leave what another skill here uses."""
        return max((delay(one, cast_every) for one in self.order[:-1] for state in states()
                    if _found(state.get("delayed"), one.text) and makes(state, one)
                    and any(uses(state, other) for other in self.order if other is not one)), default=0.0)


def _why(text: str, state: str, other: str) -> str:
    """The sentence of the game text that is about the state."""
    words = [word for word in re.findall(r"[A-Z][a-z]+", state) if word not in ("Enemy",)] or [state]
    parts = re.split(r"(?<=\.)\s+", text)
    return next((part for part in parts if other in part), None) or max(parts, key=lambda part: sum(word in part for word in words))


def follows(before: Row, after: Row) -> bool:
    """Whether the second link can come after the first. An Infusion has the element of the ailment that gave it."""
    elements = next((state["element_from"] for state in states() if state["name"] == after["state"] and "element_from" in state), None)
    if not elements:
        return True
    element = elements.get(before["state"])
    return any(uses(state, after["then"]) for state in states() if state["name"] == element)


def _merged(chains: list[Row]) -> list[Row]:
    """Chains that differ in the first or the last skill only, as one line with a choice there."""
    for place, rest in ((0, slice(1, None)), (-1, slice(None, -1))):
        groups: dict[tuple, Row] = {}
        for row in chains:
            names = row["skills"]
            key = (str(names[rest]), tuple(row["through"]), row.get("startsOverThrough"), place == -1 and isinstance(names[0], list))
            if key in groups:
                known = groups[key]["skills"]
                known[place] = [*(known[place] if isinstance(known[place], list) else [known[place]]), names[place]]
            else:
                groups[key] = {**row, "skills": list(names)}
        chains = list(groups.values())
    return chains


def find(pob_dir: Path, skill: str | None = None, *, state: str | None = None, ascendancy: str | None = None, weapon: str | None = None,
         length: int = 3, limit: int = 20) -> Row:
    """Chains of up to length skills with the skill in them, or what can be chained at all."""
    if not 2 <= length <= MAX_SKILLS:
        raise ValueError(f"length is 2 to {MAX_SKILLS} skills.")
    known = skills(Path(pob_dir))
    if ascendancy:
        names = {one.granted_by for one in known if one.granted_by}
        match = next((name for name in names if name.lower() == ascendancy.lower()), None)
        known = tuple(one for one in known if not one.granted_by or one.granted_by == match)
    if weapon:
        wanted = {word.lower() for word in (weapon, {"quarterstaff": "staff", "warstaff": "staff"}.get(weapon.lower(), weapon))}
        if not any(wanted & {name.lower() for name in one.weapons} for one in known):
            raise ValueError(f"No skill needs the weapon {weapon!r}. Known: {', '.join(sorted({name for one in known for name in one.weapons}))}.")
        known = tuple(one for one in known if not one.weapons or wanted & {name.lower() for name in one.weapons})
    rows = links(known)
    if state:
        rows = [row for row in rows if state.lower() in row["state"].lower()]
    if not skill:
        groups: dict[str, Row] = {}
        for row in rows:
            group = groups.setdefault(row["state"], {"state": row["state"], "first": [], "then": [], **({"note": row["note"]} if row["note"] else {})})
            for side in ("first", "then"):
                if row[side].name not in group[side]:
                    group[side].append(row[side].name)
        # Pairs that a text names say less on their own than the general ones.
        general = [name for one in states() if (name := one["name"]) in groups]
        pairs = [f"{first} > {then}" for name, group in groups.items() if name not in general for first in group["first"] for then in group["then"]]
        return {"states": [groups[name] for name in general], "namedPairs": pairs,
                "next": "Name one skill for its chains. starter_check with combo measures them."}
    mine = next((one for one in known if one.name.lower() == skill.lower()), None)
    if mine is None:
        raise ValueError(f"No skill named {skill!r} here. Check the name, the weapon and the ascendancy.")
    into: dict[str, list[Row]] = {}
    out: dict[str, list[Row]] = {}
    for row in rows:
        into.setdefault(row["then"].name, []).append(row)
        out.setdefault(row["first"].name, []).append(row)

    def chain(path: list[Row]) -> Row:
        order = [path[0]["first"], *(row["then"] for row in path)]
        back = next((row for row in out.get(order[-1].name, []) if row["then"] is order[0] and follows(path[-1], row) and follows(row, path[0])
                     and row["state"] not in {one["state"] for one in path}), None)
        return {"skills": [one.name for one in order], "through": [row["state"] for row in path],
                **({"startsOverThrough": back["state"]} if back else {})}

    def usable(path: list[Row], row: Row) -> bool:
        every = [path[0]["first"], *(one["then"] for one in path)]
        before = row["then"] is every[0]
        new = row["first"] if before else row["then"]
        if not (follows(row, path[0]) if before else follows(path[-1], row)):
            return False
        # A state is used up by the first skill that takes it, so it cannot carry two steps.
        return (new not in every and all(new.fits(one) and _together(new, one) for one in every)
                and row["state"] not in {one["state"] for one in path})

    pairs = [[row] for row in [*into.get(mine.name, []), *out.get(mine.name, [])]]
    longer, grown = [], pairs
    for _ in range(length - 2):
        grown = [path for old in grown for path in (
            *([row, *old] for row in into.get(old[0]["first"].name, []) if usable(old, row)),
            *([*old, row] for row in out.get(old[-1]["then"].name, []) if usable(old, row)))]
        longer += grown
    unique: dict[Any, list[Row]] = {}
    for path in longer:
        row = chain(path)
        # A chain that starts over is the same from every skill in it.
        unique.setdefault(frozenset(row["skills"]) if "startsOverThrough" in row else tuple(row["skills"]), path)
    # A chain that starts over by itself is the best rotation.
    ranked = _merged(sorted((chain(path) for path in unique.values()), key=lambda row: ("startsOverThrough" not in row, len(row["skills"]))))

    def side(rows: list[Row], other: str) -> list[Row]:
        groups: dict[str, Row] = {}
        for row in rows:
            group = groups.setdefault(row["state"], {
                "through": row["state"], "skills": [], "why": _why(row["then"].text, row["state"], row["first"].name),
                **({"damageFrom": row["payoff"].name} if row["payoff"] is row["first"] and other == "first" else {}),
                **({"note": row["note"]} if row["note"] else {})})
            if other == "then" and len(group["skills"]) == 1:
                group.pop("why", None)  # Every following skill has its own text.
            group["skills"].append(row[other].name + (f" ({row[other].granted_by})" if row[other].granted_by else ""))
        return list(groups.values())

    return {"skill": mine.name, "text": mine.text, "weapons": sorted(mine.weapons) or "any",
            **({"damageTimesWhenSetUp": round(mine.bonus(), 2)} if mine.bonus() > 1 else {}),
            "before": side(into.get(mine.name, []), "first"), "after": side(out.get(mine.name, []), "then"),
            "chains": ranked[:limit], "chainsFound": len(ranked),
            "next": f"starter_check(skill=..., combo=[...]) measures a rotation. combo=['auto'] tries every partner of {mine.name}."}
