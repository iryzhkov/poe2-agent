"""Compile English PoE2 item searches from RePoE's rendered modifier tiers."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from decimal import Decimal
from functools import cache, lru_cache
from importlib.resources import files
from os.path import commonprefix
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from typing import Any
from uuid import uuid4

import yaml

from . import paths, vendor, search_shortener
from .gamedata import GameData, clean_text, game_data_revision

GENERIC_GOAL = "generic-loot"
# The goal copied on hideout entry while mapping until another is selected (mapping_mods.GOAL).
DEFAULT_GOAL = "mapping-keep"
DEFAULT_DEPTH = 2
DEFAULT_LEVEL = 82
CUSTOM_GOAL_LIMIT = 50
DOMAINS = {"item", "misc", "flask", "tablet"}
NUMBER = r"\d+(?:\.\d+)?"
ROLL = re.compile(rf"\(({NUMBER})-({NUMBER})\)|({NUMBER})")
ANY_ROLL = r"\d+(\.\d+)?"
ROLL_RANGE = search_shortener.ROLL_RANGE
LOCK = RLock()

# Use exact stat sets so a selector for a pure roll never borrows a hybrid's tier.
ALIASES: dict[str, str | tuple[str, ...]] = {
    "flat-mana": "base_maximum_mana",
    "mana-on-kill": "base_mana_gained_on_enemy_death",
    "local-es": "local_energy_shield",
    "local-es-percent": "local_energy_shield_+%",
    "global-es-percent": "maximum_energy_shield_+%",
    "movement-speed": "base_movement_velocity_+%",
    "spell-levels": "spell_skill_gem_level_+",
    "lightning-levels": "lightning_spell_skill_gem_level_+",
    "fire-levels": "fire_spell_skill_gem_level_+",
    "spell-damage": "spell_damage_+%",
    "cast-speed": "base_cast_speed_+%",
    "intelligence": "additional_intelligence",
    "spirit": "base_spirit_from_equipment",
    "mana-regeneration": "mana_regeneration_rate_+%",
    "fire-resistance": "base_fire_damage_resistance_%",
    "cold-resistance": "base_cold_damage_resistance_%",
    "lightning-resistance": "base_lightning_damage_resistance_%",
    "chaos-resistance": "base_chaos_damage_resistance_%",
    "charm-slots": "local_additional_charm_slots",
}


@cache
def presets() -> dict:
    return yaml.safe_load(
        files("poe2agent").joinpath("data", "search_goals.yaml").read_text(encoding="utf-8")
    )


ARMOUR_SLOTS = ("Body Armour", "Helmet", "Boots", "Gloves", "Shield", "Buckler", "Focus")
DEFENCE_BASES = {
    "str_armour": ("Armour", "local_physical_damage_reduction_rating_+%"),
    "dex_armour": ("Evasion", "local_evasion_rating_+%"),
    "int_armour": ("Energy Shield", "local-es-percent"),
    "str_dex_armour": ("Armour + Evasion", "local_armour_and_evasion_+%"),
    "str_int_armour": ("Armour + Energy Shield", "local_armour_and_energy_shield_+%"),
    "dex_int_armour": ("Evasion + Energy Shield", "local_evasion_and_energy_shield_+%"),
}
# Exact stat sets for the flat and hybrid prefixes on each defence base.
DEFENCE_FLATS = {
    "str_armour": ("local_base_physical_damage_reduction_rating",),
    "dex_armour": ("local_base_evasion_rating",),
    "int_armour": ("local_energy_shield",),
    "str_dex_armour": ("local_base_physical_damage_reduction_rating", "local_base_evasion_rating"),
    "str_int_armour": ("local_base_physical_damage_reduction_rating", "local_energy_shield"),
    "dex_int_armour": ("local_base_evasion_rating", "local_energy_shield"),
}
for _base, _flat in DEFENCE_FLATS.items():
    ALIASES[f"{_base}-flat"] = _flat
    _relative = DEFENCE_BASES[_base][1]
    if _relative == "local-es-percent":
        _relative = "local_energy_shield_+%"
    for _resource in ("life", "mana"):
        ALIASES[f"{_base}-{_resource}"] = (_relative, f"base_maximum_{_resource}")


def _stat_set(selector: str) -> frozenset:
    stats = ALIASES.get(selector, selector)
    return frozenset((stats,) if isinstance(stats, str) else stats)


ELEMENTAL_RESISTANCES = ["fire-resistance", "cold-resistance", "lightning-resistance"]
LIFE = "base_maximum_life"
MANA = [["flat-mana", "mana-regeneration", "mana-on-kill"]]
INTELLIGENCE = [["intelligence", "additional_all_attributes"]]
CASTER_GOALS = {
    "Spell damage": ["spell-damage"],
    # Any one of: + to level of all, lightning or fire spell skills.
    "Spell levels": [["spell-levels", "lightning-levels", "fire-levels"]],
    "Cast speed": ["cast-speed"],
}
GUIDED_GOALS = {
    **{slot: {"Life + resistances": [LIFE, ELEMENTAL_RESISTANCES]} for slot in ARMOUR_SLOTS},
    "Ring": {"Life + resistances": [LIFE, ELEMENTAL_RESISTANCES], "Mana": MANA, "Intelligence": INTELLIGENCE},
    "Amulet": {"Spirit + spell levels": ["spirit", "spell-levels"], "Spirit": ["spirit"],
               "Spell levels": ["spell-levels"], "Mana": MANA, "Intelligence": INTELLIGENCE,
               "Life + resistances": [LIFE, ELEMENTAL_RESISTANCES]},
    "Belt": {"Life + resistances": [LIFE, ELEMENTAL_RESISTANCES], "Charm slots": ["charm-slots"]},
    "Wand": CASTER_GOALS,
    "Staff": CASTER_GOALS,
}
GUIDED_GOALS["Gloves"]["Intelligence"] = INTELLIGENCE
GUIDED_GOALS["Boots"]["Movement speed"] = ["movement-speed"]
GUIDED_GOALS["Body Armour"]["Spirit"] = ["spirit"]
GUIDED_GOALS["Focus"].update(CASTER_GOALS)
COMBINED_SLOTS = {
    "All armour pieces": ("Body Armour", "Helmet", "Boots", "Gloves"),
    "Ring + Amulet": ("Ring", "Amulet"),
}
GUIDED_DEPTHS = {"top": 1, "good": 2, "any": None}


def _literal(text: str) -> str:
    return re.sub(r"([\\.^$|?*+()[\]{}])", r"\\\1", text).replace('"', r"\x22")


def _or(patterns) -> str:
    alternatives = list(dict.fromkeys(patterns))
    return "(" + "|".join(alternatives) + ")" if len(alternatives) > 1 else alternatives[0]


def _minimum(minimum: Decimal, decimal: bool = False) -> str:
    """Match unpadded rolls at or above a cutoff, including summed rolls."""
    whole = int(minimum)
    digits = str(whole)
    if minimum == whole:
        prefix = digits.rstrip("0")
        if prefix == "1":
            return r"[1-9]\d" + ("*" if whole == 1 else f"{{{len(digits) - 1},}}") + (r"(\.\d+)?" if decimal else "")
        parts = []
        for index in range(len(prefix) - 1, -1, -1):
            start = int(prefix[index]) + (index != len(prefix) - 1)
            if start <= 9:
                parts.append(prefix[:index] + vendor._digit_range(start, 9) + r"\d" * (len(digits) - index - 1))
        parts.append(r"\d" + ("{2,}" if len(digits) == 1 else f"{{{len(digits) + 1},}}"))
        pattern = _or(parts) if whole else r"\d+"
        return pattern + (r"(\.\d+)?" if decimal else "")

    fraction = format(minimum - whole, "f").split(".")[1].rstrip("0")
    parts = [fraction + r"\d*"]
    for index, digit in enumerate(fraction):
        if digit != "9":
            parts.append(fraction[:index] + vendor._digit_range(int(digit) + 1, 9) + r"\d*")
    return _or([str(whole) + r"\." + _or(parts), _minimum(Decimal(whole + 1), decimal=True)])


def _translations(mod: dict) -> tuple:
    lines = []
    for line in clean_text(mod.get("text")).splitlines():
        if not line.strip():
            continue
        words, numbers = [], []
        end = 0
        for match in ROLL.finditer(line):
            words.append(line[end:match.start()])
            low, high = (match[1], match[2]) if match[1] else (match[3], match[3])
            numbers.append((min(Decimal(low), Decimal(high)), max(Decimal(low), Decimal(high))))
            end = match.end()
        lines.append((tuple([*words, line[end:]]), tuple(numbers)))
    return tuple(lines)


def _family(mod_id: str, mod: dict, translated: tuple) -> tuple:
    return (
        mod["generation_type"],
        tuple(mod.get("groups") or [mod_id]),
        tuple(stat["id"] for stat in mod.get("stats", [])),
        tuple(words for words, _ in translated),
    )


def _threshold(ranges) -> str:
    values = [value for pair in ranges for value in pair]
    return _minimum(min(values), any(value.as_tuple().exponent < 0 for value in values)) + ROLL_RANGE


def _line_patterns(rows: list[tuple], exclusion: bool = False) -> list[str]:
    """Match ordinary tooltip lines. Additional displayed lines also have to match."""
    output = []
    for lines in zip(*rows):
        words = lines[0][0]
        numbers = [
            (ANY_ROLL if any(n.as_tuple().exponent < 0 for pair in ranges for n in pair) else r"\d+") + ROLL_RANGE
            if exclusion else _threshold(ranges)
            for ranges in zip(*(nums for _, nums in lines))
        ]
        output.append("^" + "".join(_literal(word) + number for word, number in
                                     zip(words, [*numbers, ""])) + "$")
    return output


def _render_roll(words: tuple, values: list) -> str:
    return "".join(word + str(value) for word, value in zip(words, values)) + words[-1]


def _roll_label(lines: tuple) -> str:
    return " / ".join("#".join(words) for words in lines)


def _integer(value: Any, low: int, high: int, label: str) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{label} must be a whole number from {low} to {high}")
    return value


def _selectors(value: Any) -> list:
    if not isinstance(value, list) or len(value) > 30:
        raise ValueError("Choose up to 30 modifiers")
    for entry in value:
        choices = entry if isinstance(entry, list) else [entry]
        if not 1 <= len(choices) <= 8 or any(not isinstance(s, str) or not 1 <= len(s) <= 180 for s in choices):
            raise ValueError("Invalid modifier selector")
    return value


class SearchGoals:
    def __init__(self, data: GameData | None = None, directory: Path | None = None):
        self.data = data or GameData()
        self.path = (directory or paths.home()) / "item-searches.json"

    @property
    def settings(self) -> dict:
        try:
            settings = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return {}
        if not isinstance(settings, dict):
            return {}
        custom = settings.get("goals")
        goals = {}
        if isinstance(custom, dict):
            for key, goal in custom.items():
                if isinstance(goal, dict) and isinstance(goal.get("name"), str):
                    try:
                        spec = ({"item_class": goal["guided"].get("item_class"), "guided": self._guided_spec(goal["guided"])}
                                if isinstance(goal.get("guided"), dict) else self._spec(goal))
                        goals[key] = {**spec, "name": goal["name"]}
                    except ValueError:
                        continue
        selected = settings.get("selected")
        depth = settings.get("depth")
        return {
            "goals": goals,
            "selected": selected if isinstance(selected, str) and
                (selected == GENERIC_GOAL or selected in self.goals({"goals": goals})) else DEFAULT_GOAL,
            "depth": depth if type(depth) is int and depth in (1, 2) else DEFAULT_DEPTH,
        }

    def _save(self, settings: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            try:
                json.dump(settings, handle, ensure_ascii=False, indent=2)
                handle.close()
                temporary.replace(self.path)
            finally:
                temporary.unlink(missing_ok=True)

    def set_depth(self, depth: int) -> None:
        with LOCK:
            self._save({**self.settings, "depth": _integer(depth, 1, 2, "Global tier depth")})

    def select(self, goal: str) -> None:
        with LOCK:
            settings = self.settings
            if goal != GENERIC_GOAL and goal not in self.goals(settings):
                raise ValueError(f"Unknown search goal: {goal}")
            self._save({**settings, "selected": goal})

    @staticmethod
    def goals(settings: dict) -> dict:
        from .bulk_items import scopes
        from .mapping_mods import GOAL, NAME

        bulk = {GOAL: {"name": NAME, "item_class": "Tablet", "mapping": True},
                "run-waystones": {"name": "Run · good and safe waystones", "item_class": "Waystones",
                                   "run": True}}
        for scope in scopes():
            profiles = ("any",)
            if scope.kind in ("rings", "amulets"):
                profiles = ("any", "caster", "defence", "resistance")
            elif scope.kind == "tablets":
                profiles = ("any", "shared")
            for profile in profiles:
                key = f"keep-{scope.id}" + ("" if profile == "any" else f"-{profile}")
                title = f"Keep · {scope.label}" + ("" if profile == "any" else f" · {profile}")
                bulk[key] = {"name": title, "item_class": scope.item_class, "scope": scope, "profile": profile}
        return {**presets()["goals"], **bulk, **settings.get("goals", {})}

    def listing(self) -> dict:
        settings = self.settings
        return {
            "depth": settings.get("depth", DEFAULT_DEPTH),
            "selected": settings.get("selected", DEFAULT_GOAL),
            "goals": [{"id": GENERIC_GOAL, "name": "Generic loot"}] + [
                {"id": key, "name": spec["name"], "item_class": spec["item_class"],
                 "depth": spec.get("depth"), "custom": key in settings.get("goals", {}),
                 "kind": spec["scope"].kind if "scope" in spec else "mapping" if spec.get("mapping") else None,
                 **({"guided": spec["guided"]} if "guided" in spec else {})}
                for key, spec in self.goals(settings).items()
            ],
        }

    def _spec(self, spec: dict) -> dict:
        item_class, base = spec.get("item_class"), spec.get("base")
        if not isinstance(item_class, str) or not item_class or len(item_class) > 80:
            raise ValueError("Choose an item class")
        if base is not None and (not isinstance(base, str) or len(base) > 120):
            raise ValueError("Invalid base type")
        depth = spec.get("depth")
        scope = spec.get("guided_scope")
        if scope is not None:
            if not isinstance(scope, dict) or (scope.get("defence") is not None
                                               and not isinstance(scope["defence"], str)):
                raise ValueError("Invalid guided scope")
            scope = {"defence": scope.get("defence")}
        selector_depths = spec.get("selector_depths", {})
        if not isinstance(selector_depths, dict) or len(selector_depths) > 30:
            raise ValueError("Choose modifier depths")
        extras = {}
        if scope is not None:
            extras["guided_scope"] = scope
        if selector_depths:
            extras["selector_depths"] = {
                key: _integer(value, 1, 30, "Modifier depth") if value is not None else None
                for key, value in selector_depths.items()
            }
        if spec.get("any_depth") is True:
            extras["any_depth"] = True
        return {
            **extras,
            "item_class": item_class,
            "base": base or None,
            "stats": _selectors(spec.get("stats", [])),
            "exclude": _selectors(spec.get("exclude", [])),
            "item_level": _integer(spec.get("item_level", DEFAULT_LEVEL), 1, 100, "Item level"),
            "depth": _integer(depth, 1, 3, "Tier depth") if depth is not None else None,
        }

    def save_goal(self, name: str, spec: dict, *, guided: bool = False, key: str | None = None) -> dict:
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 60:
            raise ValueError("Enter a name from 1 to 60 characters")
        if guided:
            choices = self._guided_spec(spec)
            preview = self.compile_guided(choices)
            spec = {"item_class": choices["item_class"], "guided": choices}
        else:
            spec = self._spec(spec)
            preview = self.compile(spec=spec)
        if not preview["regex"]:
            raise ValueError(next(iter(preview["notes"]), "Choose modifiers that fit the character budget."))
        with LOCK:
            settings = self.settings
            custom = settings.get("goals", {})
            if key is not None and (not guided or not custom.get(key, {}).get("guided")):
                raise ValueError("Choose a saved guided search to update")
            if key is None and len(custom) >= CUSTOM_GOAL_LIMIT:
                raise ValueError(f"Save up to {CUSTOM_GOAL_LIMIT} custom goals. Delete one to make room.")
            if any(id_ != key and goal["name"].casefold() == name.strip().casefold()
                   for id_, goal in self.goals(settings).items()):
                raise ValueError("A goal with this name already exists")
            if name.strip().casefold() == "generic loot":
                raise ValueError("A goal with this name already exists")
            key = key or uuid4().hex
            self._save({**settings, "goals": {**custom, key: {**spec, "name": name.strip()}}, "selected": key})
        return self.listing()

    def delete_goal(self, key: str) -> dict:
        with LOCK:
            settings = self.settings
            goals = settings.get("goals", {})
            if key not in goals:
                raise ValueError("Only saved custom goals can be deleted")
            del goals[key]
            if settings["selected"] == key:
                settings["selected"] = DEFAULT_GOAL
            self._save(settings)
        return self.listing()

    @property
    def classes(self) -> dict[str, str]:
        return _classes(self.data)

    def bases(self, item_class: str) -> list[str]:
        item_class = self.class_id(item_class)
        return sorted({base["name"] for base in _bases(self.data, item_class)})

    def class_id(self, name: str) -> str:
        names = {label.casefold(): key for key, label in self.classes.items()}
        names.update({key.casefold(): key for key in self.classes})
        try:
            return names[name.casefold()]
        except KeyError:
            raise ValueError(f"Unknown item class: {name}") from None

    def available(self, item_class: str, base: str | None, item_level: int) -> list[dict]:
        item_level = _integer(item_level, 1, 100, "Item level")
        pool = _pool(self.data, (self.class_id(item_class),), base)
        return sorted(
            ({"id": tiers[0][0], "kind": key[0], "label": " / ".join(
                "#".join(words) for words in key[3]
            ), "group": key[1][0]}
             for key, tiers in pool.items() if any(tier[1] <= item_level for tier in tiers)),
            key=lambda row: (row["kind"], row["label"].casefold(), row["id"]),
        )

    def _resolve(self, pool: dict, selector: str, item_level: int) -> tuple | None:
        target = frozenset(stat.casefold() for stat in _stat_set(selector))
        exact = self.data.mods.get(selector)
        key = _family(selector, exact, _translations(exact)) if exact else None
        matching = [candidate for candidate, tiers in pool.items()
                    if any(tier[1] <= item_level for tier in tiers)
                    and (candidate == key or (not exact and (
                        any(target == frozenset((g.casefold(),)) for g in candidate[1]) or
                        target == frozenset(s.casefold() for s in candidate[2])
                    )))]
        if len(matching) > 1:
            raise ValueError(f"{selector} matches several modifier families. Choose a specific modifier.")
        return matching[0] if matching else None

    def guided_classes(self) -> list[dict]:
        return [
            {"id": slot, "name": slot, "bases": self.guided_bases(slot)}
            for slot in (*GUIDED_GOALS, *COMBINED_SLOTS)
            if slot in self.classes or len(self._guided_slots(slot)) > 1
        ]

    def _guided_slots(self, slot: str, defence: str | None = None) -> tuple:
        return tuple(name for name in COMBINED_SLOTS.get(slot, (slot,))
                     if name in self.classes and (not defence or any(
                         defence in base["tags"] for base in _bases(self.data, name))))

    def guided_bases(self, slot: str) -> list[dict]:
        if slot not in (*ARMOUR_SLOTS, "All armour pieces"):
            return []
        tags = {tag for name in self._guided_slots(slot) for base in _bases(self.data, name)
                for tag in base["tags"]}
        return [{"id": tag, "name": label} for tag, (label, _) in DEFENCE_BASES.items() if tag in tags]

    def _guided_context(self, slot: str, defence: str | None) -> tuple:
        if slot not in (*GUIDED_GOALS, *COMBINED_SLOTS) or not self._guided_slots(slot):
            raise ValueError("Choose a guided item class")
        bases = self.guided_bases(slot)
        if (bases or defence is not None) and not any(base["id"] == defence for base in bases):
            raise ValueError("Choose a defence base for this item class")
        slots = self._guided_slots(slot, defence)
        pools = [_pool(self.data, (name,), None, defence) for name in slots]
        shared = set(pools[0]).intersection(*pools[1:])
        return slots, {key: rows for key, rows in _pool(self.data, slots, None, defence).items()
                       if key in shared and all(_tiers(pool[key], DEFAULT_LEVEL, 1) for pool in pools)}

    def _guided_groups(self, slot: str, defence: str | None, pool: dict) -> dict:
        candidates = GUIDED_GOALS.get(slot, {"Life + resistances": [LIFE, ELEMENTAL_RESISTANCES]})
        if defence:
            requirements: list = [f"{defence}-flat", DEFENCE_BASES[defence][1]]
            hybrids = [f"{defence}-life", f"{defence}-mana"]
            has_hybrid = any(frozenset(family[2]) in [_stat_set(stat) for stat in hybrids] for family in pool)
            # Mid tier: any two of flat, relative and mixed. Both the relative
            # and the mixed affix show a percentage line, so every pair has
            # one: percentage (relative or mixed) AND (flat or mixed Life/Mana).
            flat, relative = requirements
            middle: list | None = [[flat, relative]]
            if slot == "Boots":
                requirements.insert(0, "movement-speed")
                middle = ["movement-speed", [flat, relative]]
            elif has_hybrid:
                requirements.append(hybrids)
                middle = [[relative, *hybrids], [flat, *hybrids]]
            if len(_stat_set(flat)) > 1:
                # A two-line flat affix cannot share an OR term with other affixes.
                middle = None
            candidates = {"Top defence": requirements, **({"Mid defence": middle} if middle else {}),
                          **candidates}

        result = {}
        for name, requirements in candidates.items():
            groups = []
            for entry in requirements:
                stats = [_stat_set(stat) for stat in (entry if isinstance(entry, list) else [entry])]
                group = [tiers[0][0] for family, tiers in pool.items()
                         if frozenset(family[2]) in stats]
                if group:
                    groups.append(group[0] if len(group) == 1 else group[:8])
            if len(groups) == len(requirements):
                result[name] = groups
        return result

    def guided_options(self, slot: str, defence: str | None) -> dict:
        slots, pool = self._guided_context(slot, defence)
        groups = self._guided_groups(slot, defence, pool)
        curated = {ALIASES.get(stat, stat) for stat in (
            LIFE, "flat-mana", "mana-regeneration", "mana-on-kill", "chaos-resistance", *ELEMENTAL_RESISTANCES, "movement-speed",
            "spell-levels", "spell-damage", "cast-speed", "spirit", "intelligence", "additional_all_attributes", "charm-slots",
        )}
        if defence:
            stat = DEFENCE_BASES[defence][1]
            curated.add(ALIASES.get(stat, stat))
        defence_sets = ([_stat_set(f"{defence}-{kind}") for kind in ("flat", "life", "mana")]
                        if defence else [])
        mods = [{"id": tiers[0][0], "label": _roll_label(key[3]),
                 "kind": key[0], "group": key[1][0],
                 "curated": (len(key[2]) == 1 and key[2][0] in curated) or frozenset(key[2]) in defence_sets}
                for key, tiers in pool.items()]
        from .affix_weights import guided_weights
        guided_weights(self.data, tuple(slots), defence, mods, DEFAULT_LEVEL)
        return {"goals": list(groups), "groups": groups, "slots": list(slots),
                "mods": sorted(mods, key=lambda mod: mod["label"].casefold())}

    def _guided_spec(self, guided: dict) -> dict:
        slot, defence = guided.get("item_class"), guided.get("defence")
        goals, strictness = guided.get("goals", []), guided.get("strictness", "good")
        if not isinstance(slot, str) or (defence is not None and not isinstance(defence, str)):
            raise ValueError("Choose an item class and defence base")
        if not isinstance(strictness, str) or strictness not in GUIDED_DEPTHS:
            raise ValueError("Choose a tier strictness")
        if not isinstance(goals, list) or len(goals) > 30 or any(not isinstance(name, str) for name in goals):
            raise ValueError("Choose available goals")
        depths = guided.get("depths", {})
        if not isinstance(depths, dict) or len(depths) > 30:
            raise ValueError("Choose modifier depths")
        depths = {key: _integer(value, 1, 30, "Modifier depth") if value is not None else None
                  for key, value in depths.items()}
        added, removed = (_selectors(guided.get(key, [])) for key in ("added", "removed"))
        if any(not isinstance(stat, str) for stat in [*added, *removed]):
            raise ValueError("Choose individual modifiers to add or remove")
        return {"item_class": slot, "defence": defence, "goals": list(dict.fromkeys(goals)),
                "strictness": strictness, "depths": depths, "added": added, "removed": removed}

    def compile_guided(self, guided: dict, *, examples: bool = True) -> dict:
        guided = self._guided_spec(guided)
        slot, defence = guided["item_class"], guided["defence"]
        slots, pool = self._guided_context(slot, defence)
        available = self._guided_groups(slot, defence, pool)
        names = guided["goals"]
        if any(name not in available for name in names):
            raise ValueError("Choose available goals")
        entries = {}
        for name in names:
            for entry in available[name]:
                choices = entry if isinstance(entry, list) else [entry]
                entries[" / ".join(choices)] = [stat for stat in choices if stat not in guided["removed"]]
        selected = {stat for choices in entries.values() for stat in choices}
        valid = {tiers[0][0] for tiers in pool.values()}
        for stat in guided["added"]:
            if stat not in valid:
                raise ValueError("Choose a modifier from this slot")
            if stat not in selected:
                entries[stat] = [stat]
        entries = {key: choices for key, choices in entries.items() if choices}
        depth = GUIDED_DEPTHS[guided["strictness"]]
        spec = {"item_class": slot, "stats": [choices for choices in entries.values()]}
        result = self._compile_spec(None, spec, depth, defence=defence, guided_slots=slots,
                                    selector_depths=[guided["depths"].get(key, depth) for key in entries],
                                    keep_all=True)
        base_name = DEFENCE_BASES[defence][0] if defence else None
        result.update(name=" · ".join(part for part in (slot, base_name, ", ".join(names)) if part),
                      strictness=guided["strictness"], baseName=base_name)
        for row, key in zip(result["requirements"], entries):
            row["key"] = key
        result["advancedSpec"] = {
            **spec, "guided_scope": {"defence": defence},
            "selector_depths": {" / ".join(choices): guided["depths"].get(key, depth)
                                for key, choices in entries.items()},
            "depth": depth, "any_depth": depth is None,
        }
        if examples and result["regex"]:
            result["examples"] = self._guided_examples(result["requirements"], slots, defence)
        return result

    def _guided_examples(self, requirements: list, slots: tuple, defence: str | None) -> list:
        slot = slots[0]
        wanted = set(DEFENCE_BASES[defence][0].split(" + ")) if defence else set()
        properties = {"Armour": "armour", "Evasion": "evasion", "Energy Shield": "energy_shield"}

        def fits(base):
            if not defence:
                return True
            if defence not in base["tags"]:
                return False
            # RePoE properties describe the actual base; tags alone may be broader.
            if "properties" in base:
                actual = {name for name, key in properties.items() if base["properties"].get(key)}
                return actual == wanted
            return True

        base = next((base for base in _bases(self.data, slot) if fits(base)), None)
        if base is None:
            return []
        scope = [f"Item Class: {self.classes[slot]}"]
        if defence:
            scope.extend(f"{'Evasion Rating' if name == 'Evasion' else name}: 150"
                         for name in DEFENCE_BASES[defence][0].split(" + "))
        pool = _pool(self.data, (slot,), None, defence)
        lines, alternatives = [], {}
        for row in requirements:
            stat = row["choices"][0]
            key = self._resolve(pool, stat, DEFAULT_LEVEL)
            _, _, rolls = _tiers(pool[key], DEFAULT_LEVEL, row["depth"])[0]
            all_tiers = _tiers(pool[key], DEFAULT_LEVEL, None)
            for index, (words, numbers) in enumerate(rolls):
                alternatives[len(lines)] = list(dict.fromkeys(
                    _render_roll(words, [low for low, _ in tier[2][index][1]]) for tier in all_tiers
                ))
                lines.append(_render_roll(words, [high for _, high in numbers]))
        return [{"name": base["name"], "scope": scope, "mods": lines, "alternatives": alternatives}]

    def learn_item(self, text: str | None = None) -> dict:
        from . import bulk_items, trade_client

        text = vendor.read_game_clipboard() if text is None else text
        report = bulk_items.clipboard_fragments(text)
        matched = [label for label, present in report["labels"].items() if present]
        if matched and report["itemClass"] == "Waystones":
            path = self.path.with_name("waystone-labels.json")
            with trade_client.file_lock(path.with_suffix(".lock")):
                trade_client.write_json(path, sorted(set(trade_client.read_json(path, [])) | set(matched)))
        if report["itemClass"] in ("Tablet", "Tablets"):
            report["tabletMods"] = {
                feature.label: any(re.search(feature.pattern(feature.floors[0]), line, re.I)
                                   for line in text.splitlines())
                for scope in bulk_items.scopes() if scope.kind == "tablets" and scope.base in text
                for feature in bulk_items.features(scope, self.data)
            }
        return report

    def compile(self, goal: str | None = None, spec: dict | None = None, *,
                penalties: list[str] | None = None) -> dict:
        if goal is not None and spec is not None:
            raise ValueError("Use either a saved goal or a custom specification")
        settings = self.settings
        global_depth = settings.get("depth", DEFAULT_DEPTH)
        if spec is None:
            goal = goal or settings.get("selected", DEFAULT_GOAL)
            if goal == GENERIC_GOAL:
                return {**self._generic(global_depth), "name": "Generic loot"}
            spec = self.goals(settings).get(goal)
            if spec is None:
                raise ValueError(f"Unknown search goal: {goal}")
        if goal is not None and "regex" in spec:
            # A hand-written search for wording the game data export does not have yet.
            regex = spec["regex"]
            return {"goal": goal, "name": spec["name"], "regex": regex, "length": len(regex),
                    "limit": vendor.SEARCH_LIMIT, "depth": None, "item_level": None,
                    "notes": list(spec.get("notes", [])), "includes": [], "excludes": []}
        if goal is not None and spec.get("mapping"):
            from . import mapping_mods

            return {**mapping_mods.goal_result(self.data), "goal": goal, "name": spec["name"]}
        if goal is not None and "guided" in spec:
            return {**self.compile_guided(spec["guided"]), "goal": goal, "name": spec["name"]}
        if ("scope" in spec or spec.get("run")) and goal is not None:
            from . import bulk_items, trade_client

            if penalties is not None and (not isinstance(penalties, list)
                    or any(not isinstance(key, str) for key in penalties)):
                raise ValueError("Waystone penalties must be a list of names")
            if spec.get("run"):
                return {**bulk_items.run_waystones(penalties), "goal": goal, "name": spec["name"]}
            confirmed = set(trade_client.read_json(self.path.with_name("waystone-labels.json"), []))
            result = bulk_items.keep(spec["scope"], self.data, global_depth, penalties, confirmed, spec["profile"])
            return {**result, "goal": goal, "name": spec["name"]}
        name = spec.get("name", "Custom goal") if goal is not None else "Custom goal"
        depth = None if spec.get("any_depth") else spec.get("depth") or global_depth
        defence, slots = None, ()
        spec = self._spec(spec)
        if spec.get("guided_scope") is not None:
            defence = spec["guided_scope"]["defence"]
            slots, _ = self._guided_context(spec["item_class"], defence)
        depths = spec.get("selector_depths", {})
        selector_depths = [depths.get(" / ".join(entry) if isinstance(entry, list) else entry, depth)
                           for entry in spec["stats"]]
        return {**self._compile_spec(goal, spec, depth, defence=defence, guided_slots=slots,
                                     selector_depths=selector_depths), "name": name}

    def _compile_spec(self, goal, spec: dict, depth: int | None, *, defence: str | None = None,
                      guided_slots: tuple = (), selector_depths: list | None = None,
                      keep_all: bool = False) -> dict:
        spec = self._spec(spec)
        slots = guided_slots or (self.class_id(spec["item_class"]),)
        item_class = slots[0]
        base, item_level = spec["base"], spec["item_level"]
        pools = [_pool(self.data, (slot,), base, defence) for slot in slots]
        pool = _pool(self.data, slots, base, defence)
        shortener = search_shortener.for_scope(self.data, tuple(slots))
        saved = 0
        def shorten(pattern):
            nonlocal saved
            short = shortener.shorten(pattern)
            saved += len(pattern) - len(short)
            return short
        class_pattern = _or(_literal(self.classes[slot]) for slot in slots)
        scope = [f"^Item Class: {class_pattern}$"]
        base_exclusions = []
        if defence:
            wanted = DEFENCE_BASES[defence][0].split(" + ")
            for property_name in ("Armour", "Evasion Rating", "Energy Shield"):
                short_name = "Evasion" if property_name == "Evasion Rating" else property_name
                (scope if short_name in wanted else base_exclusions).append(f"^{property_name}:")
        notes, requirements, exclusions, rows_info = [], [], [], []
        if base and base.casefold() == item_class.casefold():
            # A bare "Ring" suffix also appears on almost every named ring.
            scope.append(f"^{_literal(base)}$")
            notes.append(f"{base} matches as an exact base line. Magic names may hide the standalone base.")
        elif base:
            # A magic item's name includes its affixes, e.g. "Ample Stone Charm".
            scope.append(_base_pattern(base))
            clashes = [name for name in self.bases(item_class)
                       if name.casefold() != base.casefold()
                       and re.search(_base_pattern(base), name, re.IGNORECASE)]
            if clashes:
                suffix = commonprefix([name[::-1] for name in clashes])[::-1]
                pattern = _or(_literal(name.removesuffix(suffix)) for name in clashes) + _literal(suffix)
                base_exclusions.append(r"\b" + pattern + "($| of )")

        # A pure percentage requirement can also cover the hybrid's percentage
        # line. Keep the hybrid's Life/Mana line and its own tier metadata.
        pure_floors = {}
        # In an OR group the hybrid's percentage line is dropped outright:
        # the stash merges it into the pure percentage line anyway.
        relative_key = self._resolve(pool, DEFENCE_BASES[defence][1], item_level) if defence else None
        relative_words = set(relative_key[3]) if relative_key else set()
        for index, entry in enumerate(spec["stats"]):
            choices = entry if isinstance(entry, list) else [entry]
            if len(choices) != 1:
                continue
            key = self._resolve(pool, choices[0], item_level)
            if key is None or len(key[2]) != 1 or len(key[3]) != 1:
                continue
            selected_depth = selector_depths[index] if selector_depths is not None else depth
            tiers = [tier for local in pools for tier in _tiers(local.get(key, ()), item_level, selected_depth)]
            if tiers and all(len(tier[2][0][1]) == 1 for tier in tiers):
                pure_floors[key[3][0]] = min(tier[2][0][1][0][0] for tier in tiers)

        for excluding, selectors in ((False, spec["stats"]), (True, spec["exclude"])):
            for index, entry in enumerate(selectors):
                selector_depth = None if excluding else (selector_depths[index] if selector_depths is not None else depth)
                choices = entry if isinstance(entry, list) else [entry]
                patterns, details, combined = [], [], []
                for selector in choices:
                    key = self._resolve(pool, selector, item_level)
                    if key is None:
                        message = f"{selector} cannot roll on this item at item level {item_level}."
                        if excluding:
                            raise ValueError(f"Cannot exclude {selector}. {message}")
                        notes.append(message)
                        continue
                    tiers = list(dict.fromkeys(tier for local in pools
                                               for tier in _tiers(local.get(key, ()), item_level, selector_depth)))
                    rows = [row for _, _, row in tiers]
                    lines = _line_patterns(rows, exclusion=excluding)
                    if excluding and len(lines) > 1:
                        others = {words for family in pool if family != key for words in family[3]}
                        # A unique line identifies the whole mod. An OR of its lines
                        # could also reject a completely different, wanted mod.
                        lines = [line for line, words in zip(lines, key[3]) if words not in others][:1]
                    if not excluding and len(key[2]) > 1:
                        original_lines = lines
                        with_relative = len(choices) > 1 and relative_key is not None and any(
                            self._resolve(pool, choice, item_level) == relative_key for choice in choices)
                        if with_relative:
                            # Mixed affix beside the relative affix in an OR term: its
                            # percentage line is the one that counts there.
                            lines = [line for offset, line in enumerate(lines)
                                     if key[3][offset] in relative_words]
                            note = ("The percentage requirement also accepts the mixed affix's lower "
                                    "percentage range, so a weaker pure percentage roll can pass.")
                            if lines and note not in notes:
                                notes.append(note)
                        else:
                            # Elsewhere in an OR term, the stash merges the mixed affix's
                            # percentage into the pure percentage line, so use Life/Mana.
                            lines = [line for offset, line in enumerate(lines)
                                     if not ((len(choices) > 1 and key[3][offset] in relative_words)
                                             or (key[3][offset] in pure_floors
                                                 and all(len(row[offset][1]) == 1 for row in rows)
                                                 and pure_floors[key[3][offset]] >=
                                                 min(row[offset][1][0][0] for row in rows)))]
                        if not with_relative and len(lines) < len(original_lines):
                            note = "The mixed affix requirement is also met by an equal or higher pure Life/Mana roll."
                            if note not in notes:
                                notes.append(note)
                    if not lines:
                        if excluding:
                            raise ValueError(f"Cannot exclude {selector}. Its lines also occur on other modifiers.")
                        notes.append(f"{selector} spans several lines and cannot be used in this block.")
                        continue
                    patterns.append(lines)
                    # Keep only rendered lines retained above when factoring ORs.
                    retained = [offset for offset, line in enumerate(_line_patterns(rows, exclusion=excluding))
                                if line in lines]
                    combined.extend(tuple(row[offset] for offset in retained) for row in rows)
                    detail = {"stat": selector, "tiers": _tier_details(tiers)}
                    if keep_all:
                        detail["label"] = _roll_label(key[3])
                        detail["maxDepth"] = max(len(_tiers(local.get(key, ()), item_level, None))
                                                 for local in pools)
                    details.append(detail)
                if patterns:
                    if len(patterns) == 1:
                        blocks = patterns[0]
                    elif not excluding and all(len(row) == 1 and len(row[0][1]) == 1 for row in combined):
                        blocks = ["|".join(_generic_lines(combined, shortener=shortener))]
                        saved += len("|".join(_generic_lines(combined))) - len(blocks[0])
                    elif not excluding and any(len(lines) > 1 for lines in patterns):
                        # OR of conjunctions is representable as stash terms only
                        # when all alternatives share every line but the last.
                        prefixes = [lines[:-1] for lines in patterns]
                        if any(prefix != prefixes[0] for prefix in prefixes[1:]):
                            notes.append("Alternative modifiers need different multi-line conditions.")
                            continue
                        blocks = [*prefixes[0], "|".join(lines[-1] for lines in patterns)]
                    else:
                        blocks = ["|".join(lines[0] for lines in patterns)]
                    blocks = [shorten(block) for block in blocks]
                    destination = exclusions if excluding else requirements
                    destination.append((" / ".join(choices), blocks, details))
                    if keep_all:
                        rows_info.append({"choices": choices, "mods": details, "depth": selector_depth,
                                          "maxDepth": max(detail["maxDepth"] for detail in details)})

        # Never loosen a crafting exclusion to make room for a required roll.
        def string(include):
            excluded = [*base_exclusions, *(block for _, blocks, _ in exclusions for block in blocks)]
            return _quote([*scope, *(block for _, blocks, _ in include for block in blocks)], excluded)

        regex = string(requirements)
        notes.append(f"Saved {saved} characters by shortening modifier predicates.")
        if keep_all:
            length = len(regex) if requirements else 0
            complete = len(rows_info) == len(spec["stats"]) and all(
                len(row["mods"]) == len(row["choices"]) for row in rows_info)
            if length > vendor.SEARCH_LIMIT or not requirements or not complete:
                regex = ""
            return {**_result(goal, regex, depth, item_level, notes, requirements, exclusions),
                    "length": length, "savedCharacters": saved, "requirements": rows_info}
        if len(regex) > vendor.SEARCH_LIMIT:
            notes.append(f"Full search is {len(regex)} characters. Limit is {vendor.SEARCH_LIMIT}.")
            while requirements and len(regex) > vendor.SEARCH_LIMIT:
                dropped, _, _ = requirements.pop()
                notes.append(f"Left out {dropped} to fit.")
                regex = string(requirements)
        if len(regex) > vendor.SEARCH_LIMIT and exclusions:
            raise ValueError("The exclusions and item scope exceed the search limit.")
        if len(regex) > vendor.SEARCH_LIMIT or not (requirements or exclusions):
            notes.append("No search fits. Choose fewer modifiers or a shorter base name.")
            regex = ""
        return {**_result(goal, regex, depth, item_level, notes, requirements, exclusions),
                "savedCharacters": saved}

    def _generic(self, depth: int) -> dict:
        compiled, notes = [], []
        for rule in presets()["generic"]:
            classes = tuple(self.class_id(name) for name in rule["classes"])
            pool = _pool(self.data, classes, None)
            patterns, details = [], []
            for selector in rule["stats"]:
                key = self._resolve(pool, selector, DEFAULT_LEVEL)
                if key is None:
                    notes.append(f"{selector} is missing from the mapping data.")
                    continue
                # Take the top tiers of each equipment class. A single OR block
                # cannot pair a separate item-class line with each affix line.
                tiers = sorted({tier for name in classes for tier in
                                _tiers(_pool(self.data, (name,), None).get(key, ()), DEFAULT_LEVEL, depth)},
                               key=lambda tier: (-tier[1], tier[0]))
                rows = [row for _, _, row in tiers]
                patterns.extend(rows)
                details.append({"stat": selector, "tiers": _tier_details(tiers)})
            if patterns:
                compiled.append((rule["name"], patterns, details))
        shortener = search_shortener.for_scope(self.data)
        def string(rules, compact=True):
            return _quote(["|".join(_generic_lines([row for _, rows, _ in rules for row in rows],
                          shortener=shortener if compact else None))]) if rules else ""

        regex = string(compiled)
        saved = max(0, len(string(compiled, False)) - len(regex))
        notes.append(f"Saved {saved} characters by shortening modifier predicates.")
        while compiled and len(regex) > vendor.SEARCH_LIMIT:
            dropped, _, _ = compiled.pop()
            notes.append(f"Left out {dropped} to fit {vendor.SEARCH_LIMIT} characters.")
            regex = string(compiled)
        if not compiled:
            notes.append("No generic search fits the available modifier data.")
        return {**_result(GENERIC_GOAL, regex, depth, DEFAULT_LEVEL, notes, compiled, []),
                "savedCharacters": saved}


def _generic_lines(rows: list[tuple], shortener=None) -> list[str]:
    """Combine one-number lines that share the same cutoff and wording prefix."""
    by_words, by_numbers = defaultdict(list), defaultdict(list)
    for row in rows:
        (words, numbers), = row
        by_words[words].append(numbers[0])
    if shortener is not None:
        groups = defaultdict(list)
        for (before, after), ranges in by_words.items():
            numbers = _threshold(ranges)
            short = shortener.shorten("^" + _literal(before) + numbers + _literal(after) + "$")
            index = short.find(numbers) + len(numbers)
            groups[short[:index]].append(short[index:])
        shortened = []
        for head, tails in groups.items():
            prefix = commonprefix(tails)
            if prefix.endswith("\\"):
                prefix = prefix[:-1]
            shortened.append(head + prefix + _or([tail[len(prefix):] for tail in tails]))
        full = _generic_lines(rows)
        return shortened if len("|".join(shortened)) < len("|".join(full)) else full
    for (before, after), ranges in by_words.items():
        by_numbers[(before, _threshold(ranges))].append(after)
    # Some alternatives share a suffix even when their thresholds differ.
    shared = commonprefix([after[::-1] for _, after in by_words])[::-1]
    patterns = []
    for (before, numbers), tails in by_numbers.items():
        cores = [tail.removesuffix(shared) for tail in tails]
        prefix = commonprefix(cores)
        cores = [core[len(prefix):] for core in cores]
        suffix = commonprefix([core[::-1] for core in cores])[::-1]
        choices = [_literal(core.removesuffix(suffix)) for core in cores]
        patterns.append(_literal(before) + numbers + _literal(prefix) + _or(choices) + _literal(suffix))
    if shared:
        return ["^" + _or(patterns) + _literal(shared) + "$"]
    return ["^" + pattern + "$" for pattern in patterns]


def _base_pattern(name: str) -> str:
    start = r"\b" if name[0].isalnum() else "(^| )"
    return f"{start}{_literal(name)}($| of )"


def _quote(include: list[str], exclude: list[str] | None = None) -> str:
    blocks = [*include, "!" + "|".join(exclude)] if exclude else include
    return " ".join(f'"{block}"' for block in blocks)


def _tier_details(tiers: list[tuple]) -> list[dict]:
    return [{"id": mod_id, "level": level, "rolls": [
        [str(lo), str(hi)] for _, numbers in row for lo, hi in numbers
    ]} for mod_id, level, row in tiers]


def _result(goal, regex, depth, level, notes, required, excluded) -> dict:
    return {
        "goal": goal, "regex": regex, "length": len(regex), "limit": vendor.SEARCH_LIMIT,
        "depth": depth, "item_level": level, "notes": notes,
        "includes": [detail for _, _, details in required for detail in details],
        "excludes": [detail["stat"] for _, _, details in excluded for detail in details],
    }


def _tiers(tiers, item_level: int, depth: int | None) -> list:
    # Variant bases can repeat a rendered tier. Count that roll only once.
    unique = {}
    for entry in tiers:
        if entry[1] <= item_level:
            unique.setdefault(entry[2], entry)
    return list(unique.values())[:depth]


@lru_cache(maxsize=4)
def _classes(data: GameData) -> dict[str, str]:
    keys = ({base["item_class"] for base in _bases(data)} & data.item_classes.keys()) - {"HiddenItem"}
    return {key: data.item_classes.get(key, {}).get("name") or key for key in sorted(keys)}


@lru_cache(maxsize=64)
def _bases(data: GameData, item_class: str | None = None) -> tuple:
    return tuple(base for base_id, base in data.bases.items()
                 if base.get("domain") in DOMAINS and base.get("name")
                 and not base["name"].startswith("[DNT]")
                 and base.get("release_state", "released") == "released"
                 and "Abstract" not in base_id
                 and (item_class is None or base.get("item_class") == item_class))


@lru_cache(maxsize=32)
def _pool(data: GameData, classes: tuple[str, ...], base_name: str | None,
          defence: str | None = None, extra_tags: frozenset = frozenset()) -> dict:
    """Modifier families that can roll on the classes' bases. extra_tags are added to every base's
    tags, as the Breach Genesis Tree tags are on Wombgift items."""
    bases = [base for name in classes for base in _bases(data, name)
             if (defence is None or defence in base["tags"]) and (base["name"].casefold() == base_name.casefold() if base_name else
                 not any(tag.endswith("_radius_jewel") for tag in base["tags"]))]
    if not bases:
        raise ValueError(f"No matching base: {base_name or ', '.join(classes)}")
    tags_by_domain = defaultdict(set)
    for base in bases:
        tags_by_domain[base["domain"]].add(frozenset(base["tags"]) | extra_tags)
    families = defaultdict(list)
    for mod_id, mod in data.mods.items():
        if mod.get("generation_type") not in ("prefix", "suffix") or mod.get("is_essence_only"):
            continue
        if not any(data.spawn_weight(mod, tags) > 0 for tags in tags_by_domain[mod["domain"]]):
            continue
        translated = _translations(mod)
        if translated:
            key = _family(mod_id, mod, translated)
            families[key].append((mod_id, mod.get("required_level", 0), translated))
    for tiers in families.values():
        tiers.sort(key=lambda tier: (
            -tier[1],
            tuple(-max(pair) for _, rolls in tier[2] for pair in rolls),
            tier[0],
        ))
    return dict(families)


@lru_cache(maxsize=2)
def _game_data(directory: Path, version: tuple) -> GameData:
    return GameData(directory)


def game_data(directory: Path | None = None) -> GameData:
    directory = directory or paths.repoe_dir()
    # A long-running companion picks up an in-place RePoE refresh as well as a
    # version switch, while repeated previews reuse its parsed modifier pools.
    return _game_data(directory, game_data_revision(directory))
