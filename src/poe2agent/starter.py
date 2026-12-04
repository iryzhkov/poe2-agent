"""Check whether a build direction works as a league starter on cheap gear.

A direction names an ascendancy and a main skill, and may fix the weapon, passives, supports and
helper skills. Each stage starts from nothing: a campaign gear baseline, the two single-modifier
items that help most, supports, helper skills, ascendancy points and the passive tree. Every
direction gets the same rules, so saved results can be compared.
"""

from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from . import build_plan, paths, plan_check
from ._lock import file_lock
from .bridge import PobBridge
from .gamedata import GameData
from .library import ItemLibrary
from .service import Session, _atomic_write

Row = dict[str, Any]

DEFAULT_LEVELS = (28, 50, 68)
WEAPON_CLASSES = ("Wand", "Sceptre", "Staff", "Bow", "Crossbow", "Warstaff", "Spear", "One Hand Mace",
                  "Two Hand Mace", "Talisman")
ONE_HANDED_CASTER = ("Wand", "Sceptre")
SLOT_CLASSES = {"Helmet": "Helmet", "Gloves": "Gloves", "Amulet": "Amulet", "Ring 1": "Ring"}
# Support sockets a campaign character can expect, by character level.
SUPPORT_SOCKETS = ((60, 4), (30, 3), (1, 2))
EASY_ITEMS = 2
MAX_HELPERS = 2
MAX_MINIONS = 6
MAX_ENGINES = 3
ROLL = 0.5
# One second of damage in lives of a normal monster of the same area level, from which a direction
# counts as fine or strong. Set from what common starters reach under these rules, so a grade
# compares directions with each other and is not a promise about the game.
DAMAGE_GRADES = ((60, 1.5, 4.0), (1, 0.5, 1.5))
ATTRIBUTES = ("Str", "Dex", "Int")
# Which ascendancy tries a gem in the scan. Any ascendancy can use any gem.
SCAN_ASCENDANCY = {"Str": "Titan", "Dex": "Deadeye", "Int": "Stormweaver"}
SCAN_LEVEL = 68
LONG_WAIT = 5

ASSUMPTIONS = [
    "Every direction gets the same gear baseline: estimated flat Life, Energy Shield and Evasion, and capped elemental resistances.",
    f"On top of that it wears the {EASY_ITEMS} items that help most, each with one useful modifier at an average roll "
    "that can drop by that level. No uniques, lineage supports, quality or jewels.",
    "Support sockets: 2 below level 30, 3 below 60, then 4. Ascendancy points: 2 each at levels 22, 38, 60 and 75.",
    "The passive tree is a greedy fill by damage and effective health per point. A hand-made tree is usually better. "
    "Name your own passives, or lower defence_weight to 0.3 for a tree with more damage and less survival.",
    "Damage is against one target with every hit landing. Cooldown skills assume use on cooldown, buffs and helpers assume "
    "constant uptime. It does not judge area clear, movement or how the skill feels.",
    "This is for league starters. It cannot judge endgame builds that depend on crafted gear, uniques, jewels or "
    "triggers and breakpoints working together, so a weak result here says nothing about those.",
]


def _number(value: Any) -> float:
    return float(value) if isinstance(value, (int, float)) else 0.0


def grade(level: int, ratio: float) -> str:
    fine, strong = next((fine, strong) for floor, fine, strong in DAMAGE_GRADES if level >= floor)
    return "strong" if ratio >= strong else "fine" if ratio >= fine else "weak"


def _is_gem(info: Row) -> bool:
    """PoB also lists skills that only uniques and weapon bases grant. Those have no gem tier."""
    return bool(_number((info.get("gem") or {}).get("tier")))


def _attributes(needs: Row) -> str:
    return " and ".join(f"{value:g} {name}" for name, value in needs.items())


def _family(name: str) -> str:
    return re.sub(r" (?:I|II|III|IV|V)$", "", name)


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _folder():
    return paths.home() / "starters"


def _class_of(session: Session, ascendancy: str) -> tuple[str, Row]:
    found = session.call("ascendancies", name=ascendancy)
    return found["class"], found


class _Stage:
    """One direction at one character level, assembled on its own engine."""

    def __init__(self, session: Session, library: ItemLibrary, direction: Row, level: int):
        self.session, self.library, self.direction, self.level = session, library, direction, level
        self.weapon_base: str | None = None
        self.weapon_class: str | None = None
        self.part: str | None = None
        self.item_skill = False
        self.steps: list[Row] = []
        self.notes: list[str] = []
        self.weights = {"CombinedDPS": 1.0, "TotalEHP": direction["defence_weight"]}

    def call(self, command: str, **params: Any) -> Any:
        return self.session.call(command, **params)

    def measure(self) -> tuple[float, float]:
        summary = self.call("summary")
        return _number(summary["offence"].get("CombinedDPS")), _number(summary["defence"].get("TotalEHP"))

    def step(self, name: str) -> None:
        dps, ehp = self.measure()
        self.steps.append({"after": name, "dps": round(dps, 1), "ehp": round(ehp)})

    # Setup ---------------------------------------------------------------------------------------

    def setup(self) -> None:
        ascended = self.level >= build_plan.TRIAL_LEVELS[0]
        self.call("new_build", className=self.direction["class"],
                  ascendancy=self.direction["ascendancy"] if ascended else None, level=self.level)
        presets, boundaries = plan_check._presets(self.session)
        self.preset = plan_check.preset_for_level(self.level, boundaries)
        self.gear = plan_check._campaign_gear(self.level)
        support, lineage = plan_check._support_requirements()
        xml = self.call("export_xml")["xml"]
        self.call("plan_stage", xml=xml, config=presets[self.preset], supportDropLevels=support,
                  lineageDropLevels=lineage, name="League starter check", gear=self.gear)
        rewards = build_plan.rewards_for(self.session.bridge.pob_dir, self.call("build_plan_input"))
        self.points = build_plan.passive_budget(self.level, rewards)[0]
        self.ascendancy_points = 2 * sum(self.level >= trial for trial in build_plan.TRIAL_LEVELS)
        self.item_level = presets[self.preset]["enemyLevel"]

    def allocate(self, names: list[str], what: str) -> list[Row]:
        """Take the named passives while the points last, in order. Returns them like the tree search does."""
        picks = []
        for name in names:
            before = {node["id"]: node["name"] for node in self.call("tree_allocated")["nodes"]}
            if name in before.values():
                continue
            xml = self.call("export_xml")["xml"]
            character = self.call("tree_alloc", add=[name])["character"]
            if (character["passivePointsUsed"] > self.points
                    or character["ascendancyPointsUsed"] > self.ascendancy_points):
                self.call("load_xml", xml=xml)
                self.notes.append(f"Not enough points for the {what} {name} at level {self.level}.")
                continue
            added = [node for node in self.call("tree_allocated")["nodes"] if node["id"] not in before]
            target = next((node for node in added if node["name"].lower() == name.lower()), None)
            picks.append({"name": name, "cost": len(added), "stats": (target or {}).get("stats", []),
                          "notables": [node["name"] for node in added if node["type"] in ("Notable", "Keystone")]})
        return picks

    def choose_skill(self) -> str | None:
        """Make the direction's skill the main one. Returns why it cannot be used yet."""
        wanted, minion_skill = self.direction["skill"], self.direction.get("minion_skill")
        lines = {f"grants skill: {name}".lower() for name in (wanted, minion_skill) if name}
        granting = [node["name"] for node in self.direction["_ascendancy"]["nodes"]
                    if any(line.lower() in lines for line in node.get("stats", []))]
        if granting and self.ascendancy_points < len(granting):
            return (f"{minion_skill or wanted} comes from the ascendancy, so it needs {len(granting)} ascendancy points. "
                    f"Level with another skill until then.")
        self.allocate(granting + self.direction["ascendancy_passives"], "ascendancy passive")
        group = self._group(wanted)
        if group is None:
            added = self.call("add_socket_group", text=wanted, makeMain=True)
            self.item_skill = not _is_gem(self.call("gem_info", name=wanted))
            needs = [row for row in added.get("gemRequirements") or [] if row.get("requiresLevel", 0) > self.level]
            if needs:
                return f"{wanted} needs character level {needs[0]['requiresLevel']}."
            group = self._group(wanted)
        if group is None:
            return f"PoB does not list {wanted} as a usable skill in this setup."
        self.group, self.active = group
        main = self.call("set_main_skill", group=self.group, activeSkill=self.active, minionSkill=minion_skill)["mainSkill"]
        self.direction["skill"] = main["name"] if minion_skill else wanted
        if minion_skill:
            self.direction["minion_skill"] = main["minionSkill"]["name"]
        return None

    def _group(self, name: str) -> tuple[int, int] | None:
        groups = self.call("skills")["groups"]
        # A minion gem's skill can have another name than the gem.
        for group in groups:
            if group["activeSkills"] and any((gem["name"] or "").lower() == name.lower() for gem in group["gems"][:1]):
                return group["index"], 1
        for group in groups:
            for skill in group["activeSkills"]:
                if skill["name"].lower() == name.lower():
                    return group["index"], skill["index"]
        return None

    def choose_part(self) -> None:
        """Measure the strongest part of a skill that has several, such as an explosion."""
        minion_skill = self.direction.get("minion_skill")
        rows = [row for row in self.call("all_skills")["skills"]
                if row["group"] == self.group and row["activeSkill"] == self.active and row.get("statSet")
                and (not minion_skill or (row.get("minionSkill") or "").lower() == minion_skill.lower())]
        rows.sort(key=lambda row: -_number((row.get("offence") or {}).get("CombinedDPS")))
        if len(rows) > 1:
            self.call("set_main_skill", group=self.group, activeSkill=self.active,
                      minionSkill=rows[0].get("minionSkill"), part=str(rows[0]["statSet"]["index"]))
            self.part = rows[0]["statSet"]["label"]

    # Gear ----------------------------------------------------------------------------------------

    def _base(self, item_class: str) -> str | None:
        # Runeforged bases are special crafts, not something a campaign character picks up.
        bases = [row for row in self.library.bases_for_class(item_class, self.level) if not row["name"].startswith("Runeforged")]
        return bases[-1]["name"] if bases else None

    def _best_modifiers(self, slot: str, base: str, limit: int = 3) -> list[Row]:
        rows = self.library.rank_affixes(slot, base, self.item_level, self.level, ["CombinedDPS", "TotalEHP"],
                                         {"CombinedDPS": 1.0}, ROLL, limit)["results"]
        return [{"slot": slot, "base": base, "lines": row["lines"], "gainPercent": round(row["score"], 1),
                 "itemLevel": row["modLevel"], "kind": row["kind"],
                 "firstDrops": self.library.ladder.where(row["modLevel"])["label"]}
                for row in rows if row["score"] > 0.5]

    def _equip(self, slot: str, base: str, lines: list[str]) -> None:
        self.call("equip_item", slot=slot, text=self.library._rare_text(base, lines, ROLL))

    def choose_weapon(self) -> None:
        """Wear a plain weapon of the type whose best modifier gives the most damage."""
        if (self.call("summary")["mainSkill"] or {}).get("needsEmptyMainHand"):
            self.notes.append("This skill only works with an empty main hand.")
            return
        wanted = self.direction.get("weapon")
        options = []
        if wanted:
            try:
                self.library.gamedata.item_class_name(wanted)
                options = [(wanted, self._base(wanted))]
            except (KeyError, ValueError):
                options = [(self.library.gamedata.base_by_name(wanted)[1]["item_class"], wanted)]
        else:
            options = [(name, self._base(name)) for name in WEAPON_CLASSES]
        clean = self.call("export_xml")["xml"]
        best: tuple[float, str, str] | None = None
        errors = []
        for item_class, base in options:
            if not base:
                continue
            try:
                self._equip("Weapon 1", base, [])
                if self._group(self.direction["skill"]) is None:
                    continue
                dps = self.measure()[0]
                if dps > 0:
                    rows = self._best_modifiers("Weapon 1", base, 1)
                    dps *= 1 + (rows[0]["gainPercent"] if rows else 0) / 100
                if dps > 0 and (best is None or dps > best[0] * 1.001):
                    best = (dps, item_class, base)
            except (RuntimeError, ValueError, KeyError) as error:
                errors.append(f"{base}: {error}")
            finally:
                self.call("load_xml", xml=clean)
        if best is None:
            self.notes.append("No weapon type gave this skill any damage." + (f" {errors[0]}" if errors else ""))
            return
        _, self.weapon_class, self.weapon_base = best
        self._equip("Weapon 1", self.weapon_base, [])

    def slots(self) -> dict[str, str]:
        found = {}
        if self.weapon_base:
            found["Weapon 1"] = self.weapon_base
        if self.weapon_class in ONE_HANDED_CASTER and (focus := self._base("Focus")):
            found["Weapon 2"] = focus
        for slot, item_class in SLOT_CLASSES.items():
            if base := self._base(item_class):
                found[slot] = base
        return found

    def replace_easy_items(self, worn: list[Row]) -> list[Row]:
        """Choose the items again once the tree is there, and keep them if they are better."""
        before, xml = self.measure()[0], self.call("export_xml")["xml"]
        for item in worn:
            self._equip(item["slot"], item["base"], [])
        chosen = self.easy_items()
        if self.measure()[0] > before * 1.001 and self._affordable():
            return chosen
        self.call("load_xml", xml=xml)
        return worn

    def easy_items(self) -> list[Row]:
        chosen: list[Row] = []
        for _ in range(EASY_ITEMS):
            taken = {row["slot"] for row in chosen}
            rows = [row for slot, base in self.slots().items() if slot not in taken
                    for row in self._best_modifiers(slot, base, 1)]
            if not rows:
                break
            best = max(rows, key=lambda row: (row["gainPercent"], row["slot"]))
            self._equip(best["slot"], best["base"], best["lines"])
            chosen.append(best)
        return chosen

    # Gems ----------------------------------------------------------------------------------------

    def _affordable(self) -> bool:
        summary = self.call("summary")
        defence, offence = summary["defence"], summary["offence"]
        return (_number(defence.get("SpiritUnreserved")) >= 0
                and _number(offence.get("ManaCost")) <= max(_number(defence.get("ManaUnreserved")), 1))

    def supports(self) -> list[Row]:
        sockets = next(count for level, count in SUPPORT_SOCKETS if self.level >= level)
        chosen: list[Row] = []

        def add(name: str) -> bool:
            xml = self.call("export_xml")["xml"]
            before = self.measure()[0]
            self.call("gem_apply", group=self.group, add=[name])
            after = self.measure()[0]
            if not self._affordable():
                self.call("load_xml", xml=xml)
                return False
            chosen.append({"name": name, "gainPercent": round((after / before - 1) * 100, 1) if before else None})
            return True

        for name in self.direction["supports"][:sockets]:
            if not add(name):
                self.notes.append(f"{name} costs more Mana or Spirit than the build has at level {self.level}.")
        rejected: set[str] = set()
        while len(chosen) < sockets:
            families = {_family(row["name"]) for row in chosen} | rejected
            rows = build_plan.support_options(self.session, level=self.level, limit=100)["results"]
            best = next((row for row in rows if not row.get("lineage") and not row.get("levelUnknown")
                         and _family(row["name"]) not in families
                         and _number((row.get("gain") or {}).get("percent")) > 1), None)
            if best is None:
                break
            if not add(best["name"]):
                rejected.add(_family(best["name"]))
        return chosen

    def gems(self) -> tuple[list[Row], list[Row]]:
        """Supports and helper skills. Minion skills also try one of each minion the Spirit allows,
        because supports such as Muster only pay off once the other minions are there."""
        clean = self.call("export_xml")["xml"]
        supports = self.supports()
        self.step("supports")
        helpers = self.helpers()
        plain = self.measure()[0]
        if "Minion" not in (self.call("summary")["mainSkill"] or {}).get("skillTypes", []):
            return supports, helpers
        first, steps, notes = self.call("export_xml")["xml"], self.steps, self.notes
        self.call("load_xml", xml=clean)
        self.steps, self.notes = steps[:-1], list(notes)
        minions = self._one_of_each()
        varied_supports = self.supports()
        self.step("supports and one of each minion")
        varied = self._useful(minions) + self.helpers()
        if self.measure()[0] > plain * 1.02:
            return varied_supports, varied
        self.call("load_xml", xml=first)
        self.steps, self.notes = steps, notes
        return supports, helpers

    def _one_of_each(self) -> list[str]:
        rows = [row for row in self.call("helper_scan", minions=True)["results"] if _number(row.get("spiritUnreserved")) >= 0]
        added = []
        named = {name.lower() for name in self.direction["helpers"]}
        rows.sort(key=lambda row: (row["name"].lower() not in named, -_number(row["spiritUnreserved"]), row["name"]))
        for row in rows[:MAX_MINIONS]:
            group = len(self.call("skills")["groups"]) + 1
            self.call("add_socket_group", text=row["name"])
            if self._affordable():
                added.append(row["name"])
            else:
                self.call("remove_socket_group", group=group)
                break
        return added

    def _useful(self, minions: list[str]) -> list[Row]:
        """Keep the extra minions that raise the main skill's damage and remove the rest."""
        kept = []
        for name in minions:
            found = self._group(name)
            if found is None:
                continue
            xml = self.call("export_xml")["xml"]
            before = self.measure()[0]
            self.call("remove_socket_group", group=found[0])
            after = self.measure()[0]
            if after and before > after * 1.01:
                self.call("load_xml", xml=xml)
                kept.append({"name": name, "gainPercent": round((before / after - 1) * 100, 1), "what": "Counts as another kind of minion."})
            else:
                self.group = (self._group(self.direction["skill"]) or (self.group, 1))[0]
        return kept

    def helpers(self) -> list[Row]:
        """Other skills that raise the main skill's damage, such as offerings, curses and auras."""
        chosen: list[Row] = []

        def add(row: Row) -> None:
            self.call("add_socket_group", text=row["name"])
            chosen.append({"name": row["name"], "gainPercent": round(row["percent"] or 0, 1), "what": row.get("description")})

        # One of each minion may already have added some of them.
        named = [name for name in dict.fromkeys(self.direction["helpers"]) if self._group(name) is None]
        for name in named:
            add(self.call("helper_scan", names=[name])["results"][0])
        names = None
        while len(chosen) < max(MAX_HELPERS, len(named)):
            rows = [row for row in self.call("helper_scan", names=names)["results"]
                    if _number(row["percent"]) > 3 and _number(row.get("spiritUnreserved")) >= 0]
            if not rows:
                break
            add(rows[0])
            names = [row["name"] for row in rows[1:10]]
            if not names:
                break
        return chosen

    # Result --------------------------------------------------------------------------------------

    def other_skills(self) -> list[Row]:
        rows = []
        for row in self.call("all_skills")["skills"]:
            dps = _number((row.get("offence") or {}).get("CombinedDPS"))
            if dps > 0 and not row.get("requiresPassive"):
                stat_set = row.get("statSet") or {}
                rows.append({"skill": row.get("minionSkill") or row["name"],
                             "minion": row["name"] if row.get("minionSkill") else None, "part": stat_set.get("label"),
                             "dps": round(dps, 1), "cooldown": row.get("cooldown"), "uses": row.get("storedUses")})
        return sorted(rows, key=lambda row: -row["dps"])

    def fill_tree(self, points: int, seconds: float) -> Row:
        """Spend the passive points, with travel attributes going to whatever the gems still need."""
        needs = self.call("stage_report")["attributeNeeds"] or {}
        order = sorted((attr for attr in ATTRIBUTES if _number(needs.get(attr)) > 0), key=lambda attr: -needs[attr]) or [None]
        picks: list[Row] = []
        left, timed_out = points, False
        for index, attribute in enumerate(order):
            share = left if index == len(order) - 1 else left // (len(order) - index)
            filled = self.call("tree_fill", points=share, weights=self.weights, attribute=attribute, maxSeconds=seconds / len(order))
            picks += filled["picks"]
            left -= share - filled["unspent"]
            timed_out = timed_out or filled["timedOut"]
        if timed_out:
            self.notes.append(f"The tree search ran out of time with {left} points unspent.")
        return {"picks": picks, "unspent": left}

    def run(self, seconds: float) -> Row:
        self.setup()
        if blocked := self.choose_skill():
            return {"level": self.level, "usable": False, "why": blocked}
        self.step("main skill alone")
        self.choose_weapon()
        self.choose_part()
        self.step("plain weapon")
        if self.measure()[0] <= 0:
            return {"level": self.level, "usable": False, "why": "PoB calculates no damage for this skill."}
        items = self.easy_items()
        self.step("easy items")
        supports, helpers = self.gems()
        self.step("helper skills")
        spent = self.call("summary")["character"]
        ascendancy = self.call("tree_fill", points=self.ascendancy_points - spent["ascendancyPointsUsed"], ascendancy=True,
                               weights=self.weights, maxSeconds=seconds)
        self.step("ascendancy")
        named = self.allocate(self.direction["passives"], "passive")
        spent = self.call("summary")["character"]
        tree = self.fill_tree(self.points - spent["passivePointsUsed"], seconds)
        order = named + tree["picks"]
        if ascendancy["unspent"]:
            self.notes.append(f"{ascendancy['unspent']} ascendancy points add nothing PoB can measure here, so they are free to choose.")
        self.step("passive tree")
        items = self.replace_easy_items(items)
        self.step("items chosen again for this tree")

        raw = self.call("stage_report")
        stage = plan_check._stage_result(raw, self.level, self.preset, self.gear, [])
        dps = _number(stage["dps"]) or _number(stage["combined_dps"])
        life = raw["monsterLife"]
        hit = _number(raw["summary"]["offence"].get("AverageHit"))
        upgrades = sorted((row for slot, base in self.slots().items() if slot not in {item["slot"] for item in items}
                           for row in self._best_modifiers(slot, base, 1)), key=lambda row: -row["gainPercent"])
        without = None
        if items:
            xml = self.call("export_xml")["xml"]
            for item in items:
                self._equip(item["slot"], item["base"], [])
            without = self.measure()[0]
            self.call("load_xml", xml=xml)
        mana = stage["volley_mana_sustain"] or stage["mana_sustain"] or {}
        others = self.other_skills()
        commands: dict[str, float] = {}
        for row in others:
            if row["cooldown"] and row["minion"] == self.direction["skill"]:
                commands[row["skill"]] = max(commands.get(row["skill"], 0), row["dps"])
        combined = round(sum(commands.values()), 1) if len(commands) > 1 and self.direction.get("minion_skill") in commands else None
        ratio = max(dps, combined or 0) / life if life else 0
        skill = raw["summary"]["mainSkill"] or {}
        doubts = []
        if short := stage["gear_needs"]["main_skill_attributes"]:
            doubts.append(f"The main skill only works once gear gives {_attributes(short)}.")
        if self.item_skill:
            doubts.append("No gem gives this skill. It needs the unique or weapon base that grants it, at the level that item gives.")
        if skill.get("minionSkillWarning"):
            doubts.append(skill["minionSkillWarning"])
        if skill.get("triggerWarning"):
            doubts.append("PoB does not know how often this skill triggers, so its damage per second is a guess.")
        if skill.get("damageIsPerUse"):
            doubts.append("PoB gives the damage of one use here, not damage per second.")
        speed = _number(raw["summary"]["offence"].get("Speed"))
        if (skill.get("minionSkill") or {}).get("cooldown") and 0 < speed < 1 / LONG_WAIT:
            doubts.append(f"One use every {1 / speed:.0f} seconds, so the damage comes in bursts with gaps.")
        if "Flask" in (skill.get("description") or ""):
            doubts.append("Every use spends flask charges, which PoB does not limit.")
        notables = [name for pick in order for name in pick["notables"]]
        defence = raw["summary"]["defence"]
        return {
            "level": self.level, "usable": True, "enemy": self.preset, "part": self.part,
            "dps": round(dps, 1), "ehp": round(_number(stage["ehp"])),
            "monsterLife": life, "monsterLivesPerSecond": round(ratio, 1),
            "normalMonsterDiesIn": f"{max(1, -(-life // hit)):g} hits" if hit else None,
            "damageGrade": grade(self.level, ratio),
            "dpsUsingAllCommands": combined, "doubts": doubts, "skillDescription": skill.get("description"),
            "survival": "danger" if any("Mana" not in reason for reason in stage["danger_reasons"]) else "ok",
            "mana": "free" if not mana else "sustained" if mana["sustainable"] else
                    f"empty after {mana['secondsOfNonstopCasting']:g}s of nonstop use",
            "spirit": {"total": _number(defence.get("Spirit")), "unreserved": _number(defence.get("SpiritUnreserved"))},
            "problems": stage["reasons"] + self.notes,
            "missingAttributes": stage["gear_needs"]["attributes"] or None,
            "steps": self.steps, "weapon": self.weapon_base, "easyItems": items,
            "dpsWithoutEasyItems": round(without, 1) if without is not None else None,
            "nextUpgrades": upgrades[:4], "supports": supports, "helpers": helpers,
            "otherSkills": others[:6],
            "ascendancyPassives": [node["name"] for node in self.call("tree_allocated")["nodes"]
                                   if node.get("ascendancy") and node["type"] == "Notable"],
            "notables": notables, "passiveOrder": [{key: pick[key] for key in ("name", "cost", "stats")} for pick in order],
            "unspentPoints": tree["unspent"],
            "notCalculated": sorted({line for pick in [*ascendancy["picks"], *tree["picks"]] for line in pick.get("notCalculated") or []}),
            "xml": self.call("export_xml")["xml"],
        }


def verdict(stages: list[Row]) -> Row:
    usable = [stage for stage in stages if stage["usable"]]
    if not usable:
        return {"viable": "no", "why": [stages[0]["why"]] if stages else []}
    why = []
    weak = [stage["level"] for stage in usable if stage["damageGrade"] == "weak"]
    danger = [stage["level"] for stage in usable if stage["survival"] == "danger"]
    late = [stage for stage in stages if not stage["usable"]]
    if late:
        why.append(f"Not usable at level {', '.join(str(stage['level']) for stage in late)}: {late[0]['why']}")
    if weak:
        why.append(f"Low damage at level {', '.join(map(str, weak))}.")
    if danger:
        reasons = next(stage["problems"] for stage in usable if stage["survival"] == "danger")
        why.append(f"Survival problems at level {', '.join(map(str, danger))}: {reasons[0] if reasons else ''}")
    thirsty = [stage for stage in usable if "empty" in stage["mana"]]
    if thirsty:
        why.append(f"Needs Mana from gear or flasks: {thirsty[-1]['mana']} at level {thirsty[-1]['level']}.")
    last = usable[-1]
    why += last["doubts"]
    if last["missingAttributes"]:
        why.append(f"Its gems need {_attributes(last['missingAttributes'])} more from gear at level {last['level']}.")
    if last["dpsWithoutEasyItems"] and last["dps"]:
        share = 100 * (1 - last["dpsWithoutEasyItems"] / last["dps"])
        lines = ", ".join(f"{item['slot']}: {' / '.join(item['lines'])}" for item in last["easyItems"])
        why.append(f"{share:.0f}% of its level {last['level']} damage comes from two single-modifier items ({lines}).")
    if last["damageGrade"] == "weak":
        answer = "no"
    elif weak or danger or late or thirsty or last["doubts"]:
        answer = "with caveats"
    else:
        answer = "yes"
    return {"viable": answer, "why": why}


def check(pob_dir, game: GameData, *, ascendancy: str, skill: str, name: str | None = None, minion_skill: str | None = None,
          weapon: str | None = None, ascendancy_passives: list[str] | None = None, passives: list[str] | None = None,
          supports: list[str] | None = None, helpers: list[str] | None = None, levels: list[int] | None = None,
          defence_weight: float = 1.0, seconds: float = 40, notes: str | None = None, save: bool = True,
          source: str = "direction") -> Row:
    selected = sorted(set(levels or DEFAULT_LEVELS))
    if any(type(level) is not int or not 2 <= level <= 100 for level in selected):
        raise ValueError("Levels must be integers from 2 through 100.")
    if len(selected) > 4:
        raise ValueError("Check at most four levels at once.")
    direction: Row = {
        "ascendancy": ascendancy, "skill": skill, "minion_skill": minion_skill, "weapon": weapon,
        "ascendancy_passives": ascendancy_passives or [], "passives": passives or [], "supports": supports or [],
        "helpers": helpers or [], "defence_weight": defence_weight,
    }
    label = name or f"{ascendancy} {minion_skill or skill}"
    started = time.monotonic()

    def run(level: int) -> Row:
        with PobBridge(pob_dir=pob_dir) as bridge:
            session = Session(bridge=bridge, persist=False)
            mine = dict(direction)
            mine["class"], mine["_ascendancy"] = _class_of(session, ascendancy)
            mine["ascendancy"] = mine["_ascendancy"]["name"]
            return _Stage(session, ItemLibrary(session, game), mine, level).run(seconds)

    # One engine per level. They share nothing, so the levels can run side by side.
    with ThreadPoolExecutor(max_workers=MAX_ENGINES) as pool:
        stages = list(pool.map(run, selected))
    xml = {stage["level"]: stage.pop("xml") for stage in stages if "xml" in stage}
    result = {
        "name": label, "direction": {key: value for key, value in direction.items() if value and not key.startswith("_")},
        "source": source, "verdict": verdict(stages), "stages": stages, "notes": notes, "checked": time.strftime("%Y-%m-%d"),
        "engine": str(pob_dir.name if hasattr(pob_dir, "name") else pob_dir), "seconds": round(time.monotonic() - started, 1),
        "assumptions": ASSUMPTIONS,
    }
    if save:
        folder = _folder()
        result["builds"] = {str(level): str(folder / f"{slug(label)}-{level}.xml") for level in xml}
        # The report and its builds belong together, also when two checks use the same name.
        with file_lock(folder / ".lock"):
            for level, text in xml.items():
                _atomic_write(folder / f"{slug(label)}-{level}.xml", text.encode())
            _atomic_write(folder / f"{slug(label)}.json", json.dumps(result, indent=1).encode())
    return result


def brief(result: Row) -> Row:
    """The result without the passive-by-passive order, which the saved file keeps."""
    return {**result, "stages": [{key: value for key, value in stage.items() if key not in {"passiveOrder", "notCalculated"}}
                                 for stage in result["stages"]]}


def saved(name: str) -> Row:
    try:
        return json.loads((_folder() / f"{slug(name)}.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"No saved starter result is named {name!r}. List them with compare.") from None


def scan_list(pob_dir) -> list[Row]:
    """Every skill an ascendancy grants, then every active gem, as directions to try."""
    found: list[Row] = []
    with PobBridge(pob_dir=pob_dir) as bridge:
        for group in bridge.call("ascendancies")["classes"]:
            for ascendancy in group["ascendancies"]:
                nodes = bridge.call("ascendancies", name=ascendancy)["nodes"]
                granted = [line.removeprefix("Grants Skill: ") for node in nodes for line in node.get("stats", [])
                           if line.startswith("Grants Skill: ")]
                for skill in granted:
                    # A skill that commands a granted minion is measured through that minion.
                    owner = next((other for other in granted if other != skill and ", " in other
                                  and skill.startswith(other.split(", ")[0] + "'s ")), None)
                    found.append({"ascendancy": ascendancy, "skill": owner or skill, "minion_skill": skill if owner else None})
        for gem in bridge.call("gem_search", query="", support=False, limit=5000)["results"]:
            if "{0}" in gem["name"]:
                continue
            info = bridge.call("gem_info", name=gem["name"])
            if not _is_gem(info):
                continue
            needs = {attr: _number((info.get("gem") or {}).get(f"req{attr}")) for attr in ATTRIBUTES}
            best = max(ATTRIBUTES, key=lambda attr: needs[attr])
            if needs[best]:
                found.append({"ascendancy": SCAN_ASCENDANCY[best], "skill": gem["name"], "minion_skill": None})
    return found


def scan(pob_dir, game: GameData, *, level: int = SCAN_LEVEL, only: str | None = None, seconds: float = 40,
         progress=None) -> Row:
    """Check every skill at one level and save the results for compare. Takes about half an hour."""
    directions = [row for row in scan_list(pob_dir)
                  if not only or only.lower() in f"{row['ascendancy']} {row['skill']} {row['minion_skill']}".lower()]
    done, failed = 0, []

    def one(row: Row) -> None:
        nonlocal done
        label = f"Scan: {row['ascendancy']} {row['minion_skill'] or row['skill']}"
        try:
            result = check(pob_dir, game, name=label, levels=[level], seconds=seconds, source="scan", **row)
            text = result["verdict"]["viable"]
        except (RuntimeError, ValueError, KeyError) as error:
            failed.append({"name": label, "error": str(error)})
            text = "failed"
        done += 1
        if progress:
            progress(f"{done}/{len(directions)} {label.removeprefix('Scan: ')}: {text}")

    with ThreadPoolExecutor(max_workers=MAX_ENGINES) as pool:
        list(pool.map(one, directions))
    return {"checked": done, "failed": failed}


def _about(saved: Row) -> str:
    """What a query looks through: the direction and what was chosen for it, not every number and option."""
    chosen = [[stage.get(key) for key in ("skillDescription", "weapon", "ascendancyPassives", "notables")]
              + [[row.get("name"), row.get("lines")] for key in ("supports", "helpers", "easyItems", "passiveOrder") for row in stage.get(key) or []]
              for stage in saved["stages"]]
    return json.dumps([saved["name"], saved["direction"], saved.get("notes"), chosen], ensure_ascii=False).lower()


def compare(limit: int = 20, query: str | None = None, source: str | None = None) -> Row:
    """Saved directions next to each other, the viable ones with the most damage first. saved() has the rest."""
    rows = []
    for path in sorted(_folder().glob("*.json")):
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            if source and saved.get("source") != source or query and query.lower() not in _about(saved):
                continue
            stages = [{key: stage[key] for key in
                       ("level", "usable", "dps", "dpsUsingAllCommands", "monsterLivesPerSecond", "damageGrade", "ehp",
                        "survival", "mana", "dpsWithoutEasyItems") if stage.get(key) is not None}
                      for stage in saved["stages"]]
            rows.append({"name": saved["name"], "source": saved.get("source"), "direction": saved["direction"],
                         "verdict": saved["verdict"], "stages": stages,
                         **({"notes": saved["notes"]} if saved.get("notes") else {}), "checked": saved["checked"]})
        except (OSError, ValueError, KeyError) as error:
            if query or source:
                continue
            rows.append({"name": path.stem, "error": f"Cannot read this result: {error}"})
    order = {"yes": 0, "with caveats": 1, "no": 2}

    def key(row: Row) -> tuple:
        if "error" in row:
            return (3, 0)
        usable = [stage for stage in row["stages"] if stage["usable"]]
        return (order[row["verdict"]["viable"]], -(usable[-1]["monsterLivesPerSecond"] if usable else 0))

    ranked = sorted(rows, key=key)
    return {"total": len(ranked), "starters": ranked[:limit], "assumptions": ASSUMPTIONS,
            "note": None if any(row.get("source") == "scan" for row in rows) or query or source == "direction" else
            "No scan of all skills is saved. 'poe2 starter scan' makes one in about half an hour."}
