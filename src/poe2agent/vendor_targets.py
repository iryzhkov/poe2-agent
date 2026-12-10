"""Campaign vendor search targets the player picks on the companion's Items tab.

The catalogue (data/vendor_targets.yaml) lists what a campaign player looks for at vendors: boots
with movement speed, wands with spell levels, an amulet with Spirit and so on. Each target is one
alternative of the vendor search, proven against the RePoE item text in tests/test_vendor_targets.py.

The player's picks are kept per character class in the data folder (vendor-targets.json), so a
Sorceress and a Mercenary keep their own lists. A class with no saved picks uses the vendor profile
unchanged (vendor.py), which is exactly the search shipped before targets existed; the profile's
targets list says which picks that search stands for. Saved picks are compiled with the profile's
level band: the band sets the numbers (movement speed, life and resistance minimums), the picks set
which alternatives appear. A pick whose mod cannot roll yet at the character's level waits outside
the search. When the picks are longer than one search, they are split, never cut, into several
searches in priority order; the first is the one copied on entering town.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

import yaml

from . import paths, vendor

PICKS_FILE = "vendor-targets.json"
PLACEHOLDERS = ("movement", "life", "res")
TARGET_FIELDS = ("id", "group", "label", "classes", "pattern", "exact", "example", "near_miss", "min_level", "priority")
ANY_CLASS = "any"
# Kinds of item class, for saying where a mod rolls in a few words.
KINDS = (
    ("jewellery", frozenset({"Amulets", "Rings", "Belts"})),
    ("armour", frozenset({"Body Armours", "Boots", "Gloves", "Helmets", "Shields", "Bucklers", "Foci"})),
    ("martial weapons", frozenset({"Bows", "Claws", "Crossbows", "Daggers", "Flails", "One Hand Axes", "One Hand Maces",
                                   "One Hand Swords", "Quarterstaves", "Spears", "Talismans", "Two Hand Axes",
                                   "Two Hand Maces", "Two Hand Swords"})),
    ("caster weapons", frozenset({"Wands", "Staves", "Sceptres"})),
)
WEAPON_FAMILIES = {"spell": KINDS[3][1], "attack": KINDS[2][1]}
LOCK = threading.Lock()


def weapon_families(weapons) -> frozenset[str]:
    return frozenset(family for family, classes in WEAPON_FAMILIES.items() if classes.intersection(weapons))


@dataclass(frozen=True)
class Target:
    id: str
    group: str
    label: str
    classes: tuple[str, ...]
    pattern: str
    exact: str
    example: str
    near_miss: str
    min_level: int
    priority: int

    def where(self) -> str:
        """The item classes in plain words, for the picker: a few by name, more by kind ("jewellery,
        most armour")."""
        if len(self.classes) <= 4:
            return ", ".join(self.classes).lower()
        words, rest = [], set(self.classes)
        for word, kind in KINDS:
            mine = rest & kind
            rest -= kind
            if mine == kind:
                words.append(word)
            elif len(mine) > 2:
                words.append(f"most {word}")
            elif mine:
                words.extend(sorted(name.lower() for name in mine))
        return ", ".join(words + sorted(name.lower() for name in rest))


@dataclass(frozen=True)
class Card:
    regex: str
    picks: tuple[str, ...]

    def json(self, labels: dict[str, str]) -> dict[str, Any]:
        return {"regex": self.regex, "length": len(self.regex), "limit": vendor.SEARCH_LIMIT,
                "picks": list(self.picks), "labels": [labels.get(pick, pick) for pick in self.picks]}


@dataclass(frozen=True)
class TargetSearch(vendor.VendorSearch):
    """A vendor search made of one or more cards. regex is the first card's search ("" with no picks
    ready), the one copied on entering town."""
    cards: tuple[Card, ...] = ()
    picks: tuple[str, ...] = ()  # every pick, ready or waiting
    waiting: tuple[str, ...] = ()  # picks whose mods cannot roll yet at this level
    # Picks the campaign search leaves out at this level: spell damage after Act 1.
    dropped: tuple[str, ...] = ()
    default: bool = True  # no saved picks: the profile's own search
    character_class: str | None = None
    campaign_families: frozenset[str] | None = None

    def json(self) -> dict[str, Any]:
        labels = {target.id: target.label for target in targets().values()}
        return {
            "regex": self.regex, "band": self.band, "default": self.default,
            "cards": [card.json(labels) for card in self.cards],
            "picks": len(self.picks), "waiting": [labels.get(pick, pick) for pick in self.waiting],
            "dropped": [labels.get(pick, pick) for pick in self.dropped],
            **({"campaignFamilies": sorted(self.campaign_families)} if self.campaign_families is not None else {}),
        }


# ---------------------------------------------------------------------------------------------
# Catalogue


@cache
def catalogue() -> dict:
    raw = yaml.safe_load(files("poe2agent").joinpath("data", "vendor_targets.yaml").read_text(encoding="utf-8"))
    problems = validate(raw)
    if problems:
        raise ValueError("data/vendor_targets.yaml: " + "; ".join(problems))
    return raw


def validate(raw: Any) -> list[str]:
    """Problems with a catalogue: missing fields, unknown groups or presets, placeholders without a
    threshold, and an alternative too long for a search on its own."""
    if not isinstance(raw, dict):
        return ["expected a mapping"]
    problems: list[str] = []
    groups = {group.get("id") for group in raw.get("groups") or [] if isinstance(group, dict)}
    thresholds = raw.get("thresholds") or {}
    seen: set[str] = set()
    for index, entry in enumerate(raw.get("targets") or []):
        where = f"targets[{index}]"
        if not isinstance(entry, dict) or set(entry) != set(TARGET_FIELDS):
            problems.append(f"{where}: expected exactly the fields {', '.join(TARGET_FIELDS)}")
            continue
        if entry["id"] in seen:
            problems.append(f"{where}: duplicate id {entry['id']}")
        seen.add(entry["id"])
        if entry["group"] not in groups:
            problems.append(f"{where}: unknown group {entry['group']}")
        if not isinstance(entry["classes"], list) or not entry["classes"]:
            problems.append(f"{where}: classes must be a list of item classes")
        for key in ("min_level", "priority"):
            if not isinstance(entry[key], int) or isinstance(entry[key], bool) or not 1 <= entry[key] <= 100:
                problems.append(f"{where}.{key}: expected a whole number from 1 to 100")
        for name in PLACEHOLDERS:
            if "{" + name + "}" in entry["pattern"] and name not in thresholds:
                problems.append(f"{where}: uses {{{name}}}, which thresholds does not set")
        try:
            values = {name: vendor._at_least(1) for name in PLACEHOLDERS}
            if len(entry["pattern"].format_map(values)) + 2 > vendor.SEARCH_LIMIT:
                problems.append(f"{where}: too long for a search on its own")
        except (KeyError, ValueError, IndexError) as exc:
            problems.append(f"{where}: bad pattern ({exc})")
    for name, picks in (raw.get("presets") or {}).items():
        unknown = [pick for pick in picks or [] if pick not in seen]
        if unknown:
            problems.append(f"presets.{name}: unknown targets {', '.join(unknown)}")
    return problems


@cache
def targets() -> dict[str, Target]:
    return {entry["id"]: Target(**{**entry, "classes": tuple(entry["classes"])}) for entry in catalogue()["targets"]}


def presets() -> dict[str, list[str]]:
    return {name: list(picks) for name, picks in catalogue()["presets"].items()}


def default_picks(profile: str | None = None) -> list[str]:
    """The targets the profile's own search stands for (its targets list), in catalogue order."""
    name, config, _band, _upper = vendor.band_for(1, profile)
    listed = set(config.get("targets") or ())
    return [key for key in targets() if key in listed]


def values(band: dict) -> dict[str, str]:
    """Placeholder values for a band: the band's own minimums, and the catalogue's thresholds for
    the band's first level where the band sets none."""
    found = {}
    for name, table in catalogue()["thresholds"].items():
        steps = [minimum for level, minimum in sorted(table.items()) if level <= band["level"]]
        found[name] = vendor._at_least(steps[-1] if steps else min(table.values()), vendor.MAXIMUMS.get(name, 999))
    return {**found, **vendor.band_values(band)}


# ---------------------------------------------------------------------------------------------
# Compiling picks


def split(alternatives: list[tuple[str, str]], room: int) -> list[list[tuple[str, str]]]:
    """(pick, pattern) pairs, already in priority order, into chunks whose | joined patterns fit in
    room: each goes into the first chunk with space, so the first chunk holds the top picks."""
    chunks: list[list[tuple[str, str]]] = []
    for pair in alternatives:
        if len(pair[1]) > room:
            raise ValueError(f"Vendor target {pair[0]} is too long for a search on its own")
        for chunk in chunks:
            if len("|".join(pattern for _, pattern in chunk + [pair])) <= room:
                chunk.append(pair)
                break
        else:
            chunks.append([pair])
    return chunks


def campaign_dropped(level: int) -> frozenset[str]:
    """The picks the campaign town search leaves out at a character level. After Act 1 only spell
    and minion levels stay of the caster picks, so increased Spell Damage goes, even when the
    player picked it."""
    return frozenset({"spell-damage"}) if level >= vendor.CAMPAIGN_SPELL_DAMAGE_BEFORE else frozenset()


def compile_picks(level: int, picks: list[str], profile: str | None = None,
                  character_class: str | None = None, *, spell_minimum: int = 0,
                  campaign: bool = False) -> TargetSearch:
    """The search for saved picks at a character level: one card per search, split in priority order.
    campaign leaves out the picks campaign_dropped names for the level."""
    name, config, band, upper = vendor.band_for(level, profile)
    known = targets()
    chosen = sorted((known[pick] for pick in dict.fromkeys(picks) if pick in known),
                    key=lambda target: (target.priority, list(known).index(target.id)))
    left_out = campaign_dropped(level) if campaign else frozenset()
    ready = [target for target in chosen if target.min_level <= level and target.id not in left_out]
    placeholders = values(band)
    gates = " ".join(f'"{gate.format_map(placeholders)}"' for gate in config.get("gates", ()))
    # Two quotes around the alternatives, and a space before the gates when there are any.
    room = vendor.SEARCH_LIMIT - 2 - (len(gates) + 1 if gates else 0)
    chunks = split([
        (target.id, vendor.spell_skill_pattern(spell_minimum, "" if target.id == "spell-all" else target.id[6:] + " ")
         if spell_minimum and target.id.startswith("spell-") else target.pattern.format_map(placeholders))
        for target in ready
    ], room)
    cards = tuple(
        Card(" ".join(filter(None, ['"' + "|".join(pattern for _, pattern in chunk) + '"', gates])),
             tuple(pick for pick, _ in chunk))
        for chunk in chunks
    )
    wanted = {target.id for target in chosen}
    return TargetSearch(cards[0].regex if cards else "", band["level"], upper, cards=cards,
                        picks=tuple(key for key in known if key in wanted),
                        waiting=tuple(key for key in known if key in wanted and known[key].min_level > level),
                        dropped=tuple(key for key in known if key in wanted and key in left_out),
                        default=False, character_class=character_class)


def search(level: int, character_class: str | None = None, profile: str | None = None,
           *, families: frozenset[str] | None = None, spell_minimum: int = 0) -> TargetSearch:
    """The vendor search for a character: the class's saved picks, or the profile's own search."""
    saved = load_picks(character_class)
    if families is not None:
        plain = vendor.campaign_search(level, families, profile, spell_minimum=spell_minimum)
        extras = compile_picks(level, saved or [], profile, character_class, spell_minimum=spell_minimum,
                               campaign=True)
        card = Card(plain.regex, ("Rings", "Amulets", "Movement speed", "Skill levels", *(
            f"{family.capitalize()} weapons" for family in sorted(families)
        )))
        return TargetSearch(plain.regex, plain.min_level, plain.max_level, cards=(card, *extras.cards),
                            picks=extras.picks, waiting=extras.waiting, dropped=extras.dropped, default=saved is None,
                            character_class=character_class, campaign_families=families)
    if saved is not None or spell_minimum:
        return compile_picks(level, saved if saved is not None else default_picks(profile), profile, character_class,
                             spell_minimum=spell_minimum)
    plain = vendor.vendor_search(level, profile)
    picks = default_picks(profile)
    known = targets()
    return TargetSearch(plain.regex, plain.min_level, plain.max_level,
                        cards=(Card(plain.regex, tuple(pick for pick in picks if known[pick].min_level <= level)),),
                        picks=tuple(picks), waiting=tuple(pick for pick in picks if known[pick].min_level > level),
                        default=True, character_class=character_class)


def view(level: int, character_class: str | None = None, profile: str | None = None,
         *, families: frozenset[str] | None = None, spell_minimum: int = 0) -> dict[str, Any]:
    """What the picker shows: the catalogue by group with each target's state, the presets and the
    compiled cards."""
    found = search(level, character_class, profile, families=families, spell_minimum=spell_minimum)
    picked = set(found.picks)
    groups = []
    for group in catalogue()["groups"]:
        rows = [{"id": target.id, "label": target.label, "where": target.where(), "minLevel": target.min_level,
                 "picked": target.id in picked, "ready": target.min_level <= level}
                for target in targets().values() if target.group == group["id"]]
        groups.append({"id": group["id"], "label": group["label"], "targets": rows})
    preset_list = [{"id": name, "label": name.capitalize(), "picks": picks} for name, picks in presets().items()]
    return {"characterClass": character_class, "level": level, "groups": groups, "presets": preset_list,
            "defaultPicks": default_picks(profile) if families is None else [], **found.json(), "picks": list(found.picks)}


# ---------------------------------------------------------------------------------------------
# Saved picks


def _path() -> Path:
    return paths.home() / PICKS_FILE


def _key(character_class: str | None) -> str:
    return character_class or ANY_CLASS


def _read() -> dict[str, list[str]]:
    try:
        raw = json.loads(_path().read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    classes = raw.get("classes") if isinstance(raw, dict) else None
    if not isinstance(classes, dict):
        return {}
    return {key: [pick for pick in value if isinstance(pick, str)] for key, value in classes.items()
            if isinstance(key, str) and isinstance(value, list)}


def _write(classes: dict[str, list[str]]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump({"version": 1, "classes": classes}, handle, ensure_ascii=False, indent=2)
            handle.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def load_picks(character_class: str | None) -> list[str] | None:
    """The class's saved picks (known targets only), or None when it uses the profile's search."""
    saved = _read().get(_key(character_class))
    if saved is None:
        return None
    known = targets()
    return [pick for pick in dict.fromkeys(saved) if pick in known]


def save_picks(character_class: str | None, picks: list[str] | None, profile: str | None = None) -> None:
    """Save a class's picks. None, or exactly the profile's default picks, goes back to the
    profile's own search. ValueError names an unknown target."""
    if picks is not None:
        if not isinstance(picks, list) or not all(isinstance(pick, str) for pick in picks):
            raise ValueError("picks must be a list of target ids")
        unknown = [pick for pick in picks if pick not in targets()]
        if unknown:
            raise ValueError(f"Unknown vendor target: {', '.join(unknown)}")
        if set(picks) == set(default_picks(profile)):
            picks = None
    with LOCK:
        classes = _read()
        if picks is None:
            if _key(character_class) not in classes:
                return
            classes.pop(_key(character_class))
        else:
            order = list(targets())
            classes[_key(character_class)] = sorted(dict.fromkeys(picks), key=order.index)
        _write(classes)
