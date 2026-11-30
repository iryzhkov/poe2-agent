"""The mapping keep search: one stash search for the tablets and waystones worth keeping.

data/mapping_mods.yaml lists the tablet modifiers that matter per tablet type and the waystone
property floors. This module compiles them into stash searches (one quoted block of alternatives, so
any wanted line highlights the item) and proves every fragment against the lines a tablet or a
waystone can show, rendered from RePoE:

- a tablet fragment matches a line of each modifier it names and no line of any other modifier;
- a waystone property pattern matches no modifier line at all;
- each entry finds its match example and skips its miss example.

The keep card is the search the companion copies on hideout entry while mapping. Groups marked
card: more go into a second search; a card that does not fit 250 characters is an error, never cut.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from functools import cache, lru_cache
from importlib.resources import files
from typing import Any

import yaml

from . import search_goals as goals, vendor

GOAL = "mapping-keep"
NAME = "Mapping · keep tablets and waystones"
# Card key: ID, title, explanation and an optional scope block ANDed with the alternatives (the
# keep card covers two item classes, so it has none).
CARDS = {
    "keep": ("mapping-keep", "Keep · tablets and waystones",
             "Highlights tablets with a wanted reward modifier and "
             "waystones with a top property, including most corrupted waystones with 8 modifiers.", None),
    "more": ("mapping-more", "Keep · more tablet types",
             "The Delirium, Expedition, Abyss, Overseer and Temple rewards that do not fit into the first "
             "search, and Rare Monsters on any tablet.", "^Item Class: Tablet$"),
}
# Values for rendering RePoE templates into proof lines: a small and a large roll, with and without
# the roll range the game may show after a value.
PROOF_VALUES = ("1", "37", "37(30-40)", "120")


class CompileError(ValueError):
    """The catalogue does not compile or a fragment fails its proof; the message names it."""


@cache
def catalogue() -> dict:
    return yaml.safe_load(files("poe2agent").joinpath("data", "mapping_mods.yaml").read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Entry:
    id: str
    group: str
    group_label: str
    card: str
    label: str
    pattern: str
    mods: tuple[str, ...]
    match: str
    miss: str
    minimum: int | None = None
    eight_mods: bool = False

    @property
    def waystone(self) -> bool:
        return self.minimum is not None

    def describe(self) -> str:
        if self.waystone:
            text = f"Waystone {self.label} {self.minimum}%+"
            return text + " (catches most 8-modifier corrupted waystones)" if self.eight_mods else text
        return f"{self.group_label}: {self.label}"


def total_pattern(fragment: str, minimum: int) -> str:
    """A waystone property line at or above minimum, as "Item Rarity: +58%"."""
    return goals._literal(fragment) + r": *\+?" + goals._minimum(Decimal(minimum)) + "%"


def entries(cat: dict | None = None) -> list[Entry]:
    cat = cat or catalogue()
    found = []
    for group in cat["groups"]:
        for row in group["mods"]:
            found.append(Entry(row["id"], group["id"], group["label"], group["card"], row["label"],
                               goals._literal(row["fragment"]), tuple(row["mods"]), row["match"], row["miss"]))
    waystones = cat["waystones"]
    for row in waystones["totals"]:
        found.append(Entry(row["id"], "waystones", waystones["label"], waystones["card"], row["label"],
                           total_pattern(row["fragment"], row["minimum"]), (), row["match"], row["miss"],
                           row["minimum"], bool(row.get("eight_mods"))))
    ids = [entry.id for entry in found]
    if len(ids) != len(set(ids)):
        raise CompileError("Mapping catalogue entry IDs must be unique")
    if unknown := {entry.card for entry in found} - CARDS.keys():
        raise CompileError(f"Unknown mapping card: {', '.join(sorted(unknown))}")
    return found


def _map_tags(data) -> set[str]:
    return {tag for base in data.bases.values() if base.get("item_class") == "Map"
            for tag in base.get("tags", ())} - {"default"}


@lru_cache(maxsize=4)
def corpus(data) -> tuple[tuple[str, str], ...]:
    """Every (line, modifier ID) a tablet or a waystone can show: all tablet modifiers, unique and
    Precursor variants included, and every waystone prefix and suffix with its hidden reward lines."""
    map_tags = _map_tags(data)
    lines = set()
    for mod_id, mod in data.mods.items():
        tablet = mod.get("domain") == "tablet"
        waystone = (mod.get("domain") == "area" and mod.get("generation_type") in ("prefix", "suffix")
                    and any(w["tag"] in map_tags and w["weight"] > 0 for w in mod.get("spawn_weights", ())))
        if not (tablet or waystone):
            continue
        for words, _ in goals._translations(mod):
            if len(words) == 1:
                lines.add((words[0], mod_id))
            else:
                lines.update((value.join(words), mod_id) for value in PROOF_VALUES)
    return tuple(sorted(lines))


def prove(data, found: list[Entry] | None = None) -> list[dict[str, Any]]:
    """The proof of every entry against the rendered corpus. Raises CompileError on the first entry
    that matches a line of another modifier, misses one of its own, or fails its examples."""
    lines = corpus(data)
    if not lines:
        raise CompileError("No tablet or waystone modifiers in the game data")
    known = {mod_id for _, mod_id in lines}
    proofs = []
    for entry in found or entries():
        pattern = re.compile(entry.pattern, re.IGNORECASE)
        if not pattern.search(entry.match):
            raise CompileError(f"{entry.id}: does not match its example {entry.match!r}")
        if pattern.search(entry.miss):
            raise CompileError(f"{entry.id}: matches its counter-example {entry.miss!r}")
        hits = {mod_id for line, mod_id in lines if pattern.search(line)}
        if stray := hits - set(entry.mods):
            raise CompileError(f"{entry.id}: {entry.pattern!r} also matches {', '.join(sorted(stray))}")
        missing = [mod_id for mod_id in entry.mods if mod_id in known and mod_id not in hits]
        absent = [mod_id for mod_id in entry.mods if mod_id not in known]
        if missing:
            raise CompileError(f"{entry.id}: {entry.pattern!r} misses {', '.join(missing)}")
        if absent and len(absent) == len(entry.mods):
            raise CompileError(f"{entry.id}: {', '.join(absent)} not in the game data")
        proofs.append({"id": entry.id, "pattern": entry.pattern, "mods": sorted(hits), "absent": absent})
    return proofs


def _regex(patterns: list[str], scope: str | None = None) -> str:
    return goals._quote([*([scope] if scope else []), "|".join(patterns)])


def compile_cards(data=None) -> dict[str, Any]:
    """The mapping keep cards, proven against data when it is given (the companion passes the active
    RePoE export; without game data the fragments are used as written and the proofs are skipped)."""
    found = entries()
    notes = []
    try:
        lines = corpus(data) if data is not None else ()
    except OSError:
        lines = ()
    if lines:
        prove(data, found)
    else:
        notes.append("No tablet or waystone game data: the fragments are not proven against a RePoE export.")
    cards = []
    for key, (card_id, title, explanation, scope) in CARDS.items():
        rows = [entry for entry in found if entry.card == key]
        if not rows:
            continue
        regex = _regex([entry.pattern for entry in rows], scope)
        if len(regex) > vendor.SEARCH_LIMIT:
            raise CompileError(f"{title} is {len(regex)} characters, over the {vendor.SEARCH_LIMIT} limit")
        cards.append({
            "id": card_id, "rule": card_id, "intent": "keep", "title": title, "explanation": explanation,
            "accepts": [entry.describe() for entry in rows],
            "skips": ["unidentified tablets and waystones (no modifier lines to read)"],
            "regex": regex, "length": len(regex), "limit": vendor.SEARCH_LIMIT,
            "part": len(cards) + 1, "parts": 0, "partLabel": "", "priority": 1, "stage": "",
            "itemClass": "Tablet", "details": [],
            "unverified": catalogue().get("unverified", []) if key == "keep" else [],
        })
    for card in cards:
        card["parts"] = len(cards)
        card["partLabel"] = f"Search {card['part']} of {len(cards)}" if len(cards) > 1 else ""
    return {"goal": GOAL, "name": NAME, "cards": cards, "notes": notes, "eightMods": catalogue()["eight_mods"]}


def goal_result(data=None) -> dict[str, Any]:
    """The keep card as a saved-goal result (search_goals.SearchGoals.compile), with the rest of the
    cards named in the notes."""
    compiled = compile_cards(data)
    keep, *more = compiled["cards"]
    notes = [*compiled["notes"], keep["explanation"]]
    notes += [f"Also in the Stash tab: {card['title']} ({card['length']} characters)." for card in more]
    notes.append("A stash search cannot count modifiers: Waystone Drop Chance "
                 f"{compiled['eightMods']['minimum']}%+ stands in for 8-modifier corrupted waystones.")
    return {"goal": GOAL, "name": NAME, "regex": keep["regex"], "length": keep["length"],
            "limit": vendor.SEARCH_LIMIT, "depth": None, "item_level": None, "notes": notes,
            "includes": [], "excludes": [], "accepts": keep["accepts"], "cards": compiled["cards"]}
