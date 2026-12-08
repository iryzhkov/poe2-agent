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

from . import build_plan, combos, paths, plan_check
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
# How many of the quickest skills that put one debuff on enemies combo=['auto'] tries.
DEBUFF_MAKERS = 4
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
CLASS_ATTRIBUTES = {"Warrior": "Str", "Mercenary": "Str Dex", "Ranger": "Dex", "Huntress": "Dex", "Monk": "Dex Int",
                    "Sorceress": "Int", "Witch": "Int", "Druid": "Str Int",
                    "Duelist": "Str Dex", "Shadow": "Dex Int"}
LONG_WAIT = 5
# Missing attributes per character level that a modifier or two on jewellery cover.
EASY_ATTRIBUTES = 0.5
# The ones that never hit the target itself, so they are for clearing.
OTHER_ENEMIES = {("Lightning Arrow", "Beam"), ("Lightning Spear", "Lightning Bolts"), ("Sunder", "Shockwave")}
# Mana that lasts this many seconds of nonstop use is fine with a flask.
MANA_SECONDS = 5
# Parts of a skill that need something else first, or that only reach enemies beside the target, from the gem texts.
CONDITIONAL_PART = re.compile(r"^(Vs|Empowered|Enraged)\b|-(Infused|Charged)$")
CONDITIONAL_PARTS = {
    "Ball Lightning": {"Ignited Ground"}, "Blood Hunt": {"Explosion"}, "Boneshatter": {"Shockwave"}, "Cross Slash": {"Shockwave"},
    "Disengage": {"Shockwave"}, "Earthshatter": {"Explosion"}, "Ember Fusillade": {"Beam"}, "Falling Thunder": {"Projectile"},
    "Fangs of Frost": {"Explosion"}, "Fireball": {"Firebolts"}, "Firestorm": {"Ice Bolts", "Lightning Bolts"},
    "Flame Wall": {"Projectile Damage"}, "Forge Hammer": {"Fissures"}, "Frost Darts": {"Explosion", "Ice Chunk"}, "Frostbolt": {"Explosion"},
    "Gas Arrow": {"Explosion"}, "Gas Grenade": {"Explosion"}, "Gathering Storm": {"Tempest Shockwave"}, "Glacial Lance": {"Explosion"},
    "Incinerate": {"Ignited Ground"}, "Lightning Arrow": {"Beam"}, "Lightning Spear": {"Lightning Bolts"}, "Magnetic Salvo": {"Explosion"},
    "Oil Barrage": {"Oil Ground"}, "Oil Grenade": {"Oil Ground"}, "Primal Strikes": {"Spirits"}, "Rapid Assault": {"Explosion"},
    "Shockchain Arrow": {"Shockwave"}, "Siphoning Strike": {"Shockwave"}, "Snipe": {"Icy Blast"}, "Storm Lance": {"Detonation"},
    "Stormblast Bolts": {"Explosion"},
    "Sunder": {"Shockwave"}, "Wind Serpent's Fury": {"Serpent"}, "Wing Blast": {"Shockwave"},
}
# Game texts of skills that cannot be used nonstop as calculated, and what that means for a starter.
NOT_NONSTOP = [(re.compile(pattern), doubt) for pattern, doubt in (
    (r"all nearby areas of Chilled Ground", "It only hits enemies on Chilled Ground, so another skill has to make that first."),
    (r"maximum Glory", "Every use needs full Glory, which builds slowly from fighting. The damage is calculated as if it were used nonstop."),
    (r"maximum Combo", "Every use needs Combo from hits with other skills. The damage is calculated as if it were used nonstop."),
    (r"\ba Corpse\b", "Every use needs a Corpse, so it does little against a lone boss."),
    (r"accumulated fuel", "It burns fuel from Mana spent on other skills, so it is not used nonstop as calculated."),
    (r"At maximum stages", "The explosion needs a full charge-up, but PoB counts only the first stage of it, so the real damage is several times lower."),
    (r"gains Seals over time", "Most of its damage needs Seals, which build up while it is not used."),
    (r"reaching maximum heat", "It overheats and then pauses for a short time, which PoB does not count."),
    (r"when enemies (step on|touch) them", "Enemies have to walk into it, so a boss that stands still takes less than calculated."),
    (r"^Detonate a Curse", "It needs a Curse on the enemy that has run for half its duration, every time."),
    (r"under the Cull threshold", "It only hurts enemies that are nearly dead, or others beside them."),
    (r"^Consume the elemental energy from", "Every use needs an enemy that is Frozen, Shocked or Ignited, and ends that."),
    (r"Cannot create Jagged Ground on top", "The Aftershock comes once per patch of Jagged Ground, and patches cannot overlap, "
     "so a lone enemy takes it far less often than calculated."),
    (r"spit Oil at enemies", "PoB counts the Oil itself as full weapon hits, which the game text does not say."),
    (r"^Plant a seed of Fire", "The seed explodes only after other damage, so it needs a second skill."),
)]
# The conditions above that a combo takes care of.
SET_UP_BY_COMBO = ("all nearby areas of Chilled Ground", "^Detonate a Curse", "^Consume the elemental energy from", "^Plant a seed of Fire")
AUTO = "auto"
# Conditions of a setup skill that the damage of the main skill meets.
NEEDS_ONLY_DAMAGE = re.compile(r"^Plant a seed of Fire")
# Close range for projectiles is not how a starter wants to fight.
AVOID_STATS = ["^projectiles .* within [%d%.]+ ?m"]

ASSUMPTIONS = [
    "Every direction gets the same gear baseline: estimated flat Life, Energy Shield and Evasion, and capped elemental resistances.",
    f"On top of that it wears the {EASY_ITEMS} items that help most, each with one useful modifier at an average roll "
    "that can drop by that level. No uniques, lineage supports, quality or jewels.",
    "Support sockets: 2 below level 30, 3 below 60, then 4. Ascendancy points: 2 each at levels 22, 38, 60 and 75.",
    "When the ascendancy is chosen for you, it is by damage times effective health with what PoB can measure. Leech, triggers, "
    "speed and area are not in it, so read the passives of the runners-up too.",
    "worksWith lists skills whose game text names the main skill or spreads it. PoB gives the pair no value.",
    "With combo, the damage is one use of every named skill before each main skill, without supports on the setup skills. "
    "The round lasts until the setup can be ready again, such as an Orb that has to expire first. The damage in it is per round. "
    "PoB does not check that the setup really happens, such as a boss being Frozen in time.",
    "The passive tree is a greedy fill by damage and effective health per point, without keystones. A hand-made tree is usually better. "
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


def always_happens(skill: str, part: str) -> bool:
    return not CONDITIONAL_PART.search(part) and part not in CONDITIONAL_PARTS.get(skill, ())


def not_nonstop(description: str | None, part: str | None, combo: bool = False) -> list[str]:
    """Why the skill cannot be used the way its damage is calculated, from its game text."""
    doubts = [doubt for pattern, doubt in NOT_NONSTOP if pattern.search(description or "")
              and not (combo and pattern.pattern in SET_UP_BY_COMBO)]
    if part and part.startswith("Perfect"):
        doubts.append("The damage assumes that every release has Perfect Timing.")
    return doubts


def _rounded(row: Row) -> Row:
    return {**row, "seconds": round(row["seconds"], 2), "damage": round(row["damage"])}


def _lasting(offence: Row) -> float:
    """The part of the damage per second that goes on after a use. Poison is out, because PoB stacks it from nonstop use."""
    return min(_number(offence.get("CombinedDPS")), max(0.0, _number(offence.get("TotalDotDPS")) - _number(offence.get("PoisonDPS"))))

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
        # For a combo: the rounds to measure with their links to the main skill, and the share of the damage that needs no setup.
        self.plans: list[Row] = []
        self.auto = False
        self.known: dict[str, combos.Skill] = {}
        self.plain_share = 1.0
        self.better_part: Row | None = None
        self.item_skill = False
        self.steps: list[Row] = []
        self.notes: list[str] = []
        self.weights = {"CombinedDPS": 1.0, "TotalEHP": direction["defence_weight"]}

    def call(self, command: str, **params: Any) -> Any:
        return self.session.call(command, **params)

    def measure(self) -> tuple[float, float]:
        summary = self.call("summary")
        offence = summary["offence"]
        dps = _number(offence.get("CombinedDPS"))
        if (summary["mainSkill"] or {}).get("damageIsPerUse"):
            dps *= _number(offence.get("Speed"))
        return dps, _number(summary["defence"].get("TotalEHP"))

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
        lines = {f"grants skill: {name}".lower() for name in (wanted, minion_skill, *self.direction["combo"]) if name}
        granting = [node["name"] for node in self.direction["_ascendancy"]["nodes"]
                    if any(line.lower() in lines for line in node.get("stats", []))]
        if granting and self.ascendancy_points < len(granting):
            what = "The combo" if self.direction["combo"] else minion_skill or wanted
            return (f"{what} comes from the ascendancy, so it needs {len(granting)} ascendancy points. "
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
        """Measure the strongest part of a skill that has several, such as an explosion, if it always happens."""
        minion_skill = self.direction.get("minion_skill")
        rows = [row for row in self.call("all_skills")["skills"]
                if row["group"] == self.group and row["activeSkill"] == self.active and row.get("statSet")
                and (not minion_skill or (row.get("minionSkill") or "").lower() == minion_skill.lower())]
        rows.sort(key=lambda row: -_number((row.get("offence") or {}).get("CombinedDPS")))
        if len(rows) > 1:
            states = [link["state"] for plan in self.plans for link in plan["links"]]

            def happens(row: Row) -> bool:
                name, part = row["name"], row["statSet"]["label"]
                if not self.direction["combo"]:
                    return always_happens(name, part)
                return (name, part) not in OTHER_ENEMIES and (
                    always_happens(name, part) and combos.part_fits(name, part, "") or any(combos.part_fits(name, part, state) for state in states))

            chosen, best = next(filter(happens, rows), rows[0]), rows[0]
            self.call("set_main_skill", group=self.group, activeSkill=self.active,
                      minionSkill=chosen.get("minionSkill"), part=str(chosen["statSet"]["index"]))
            self.part = chosen["statSet"]["label"]
            plain = _number((chosen.get("offence") or {}).get("CombinedDPS"))
            if self.direction["combo"] and plain:
                unaided = max((_number((row.get("offence") or {}).get("CombinedDPS")) for row in rows
                               if always_happens(row["name"], row["statSet"]["label"])), default=0.0)
                self.plain_share = min(1.0, unaided / plain)
                self.plans = [{**plan, "links": [link for link in plan["links"] if combos.part_fits(chosen["name"], self.part, link["state"])]}
                              for plan in self.plans]
                if self.auto:
                    self.plans = [plan for plan in self.plans if plan["links"] or plan.get("debuffOnly")]
            if best is not chosen and plain and (best["name"], best["statSet"]["label"]) not in OTHER_ENEMIES:
                self.better_part = {"part": best["statSet"]["label"],
                                    "timesTheDamage": round(_number(best["offence"].get("CombinedDPS")) / plain, 1)}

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
        # A named combo first tries the weapons that its setup skills can use, such as a Talisman for Pounce.
        needed = [one.weapons for plan in ([] if wanted or self.auto else self.plans[:1]) for name in plan["setups"]
                  if (one := self.known.get(name)) and one.weapons]
        allowed = frozenset.intersection(*needed) if needed else frozenset()
        fitting = [row for row in options if row[0] in allowed or row[0] == "Warstaff" and "Staff" in allowed]
        clean = self.call("export_xml")["xml"]
        best: tuple[float, str, str] | None = None
        errors = []
        for item_class, base in [*fitting, *options]:
            if not base or fitting and best is not None and (item_class, base) not in fitting:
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

    def _by_level(self, names: list[str]) -> list[str]:
        """The named supports, with a lower rank where this level cannot have the named one yet."""
        if not names:
            return []
        levels, _ = plan_check._support_requirements()
        rows = self.call("support_options")["supports"]
        found = []
        for name in names:
            row = next((row for row in rows if row["name"].lower() == name.lower()), None)
            needs = None if row is None or row["lineage"] else levels.get(str(row.get("tier")))
            if needs is None or needs <= self.level:
                found.append(name)
                continue
            lower = [other for other in rows if not other["lineage"] and _family(other["name"]) == _family(row["name"])
                     and (levels.get(str(other.get("tier"))) or 101) <= self.level]
            if lower:
                found.append(max(lower, key=lambda other: other["tier"])["name"])
            else:
                self.notes.append(f"{name} drops from level {needs}.")
        return found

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

        for name in self._by_level(self.direction["supports"])[:sockets]:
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
            # Conditional supports only let the skill be used after something else, at a damage PoB counts as constant.
            tags = (self.call("gem_info", name=best["name"]).get("gem") or {}).get("tags") or ""
            if "Conditional" in tags or not add(best["name"]):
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
        types = (self.call("summary")["mainSkill"] or {}).get("skillTypes", [])

        def works(row: Row) -> bool:
            name, present = row["name"], [gem["name"] or "" for group in self.call("skills")["groups"] for gem in group["gems"]]
            if name.endswith("Mark") and any(other.endswith("Mark") for other in present):
                return False
            # These two only pay off when the skill freezes or electrocutes. Lightning damage alone does not electrocute.
            if name == "Voltaic Mark" or name == "Freezing Mark" and ("Cold" not in types or "Elemental Focus" in present):
                return False
            return "Skewer a Skeleton" not in (row.get("description") or "") or any(other.startswith("Skeletal ") for other in present)

        names = None
        while len(chosen) < max(MAX_HELPERS, len(named)):
            rows = [row for row in self.call("helper_scan", names=names)["results"]
                    if _number(row["percent"]) > 3 and _number(row.get("spiritUnreserved")) >= 0 and works(row)]
            if not rows:
                break
            add(rows[0])
            names = [row["name"] for row in rows[1:10]]
            if not names:
                break
        return chosen

    # Result --------------------------------------------------------------------------------------

    def partners(self) -> list[Row]:
        """Gems whose text names the main skill, or that its text names. PoB gives such a pair no value."""
        gems = {row["name"]: row.get("description") or "" for row in self.call("gem_search", query="", support=False, limit=5000)["results"]}
        skill = next((name for name in gems if name.lower() == self.direction["skill"].lower()), self.direction["skill"])
        mine = gems.get(skill, "")
        types = (self.call("summary")["mainSkill"] or {}).get("skillTypes", [])
        spreads = {"Chaos", "DamageOverTime"} <= set(types)
        found = []
        for name, text in gems.items():
            # Short names are also ordinary words, such as Grenade or Snap.
            if name != skill and " " in name and "{0}" not in name and (
                    " " in skill and skill in text or name in mine) or (
                    name != skill and spreads and "spreads itself" in text and "Chaos damage over time" in text):
                if _is_gem(self.call("gem_info", name=name)):
                    found.append({"name": name, "what": text})
        return found[:4]

    def plan_combo(self) -> str | None:
        """Which rounds set up the main skill. Returns why a named skill cannot be used yet."""
        wanted = self.direction["combo"]
        if not wanted:
            return None
        everyone = combos.skills(self.session.bridge.pob_dir)
        self.known = {one.name: one for one in everyone}
        by_name = {name.lower(): name for name in self.known}
        payoff = self.direction.get("minion_skill") or self.direction["skill"]
        self.payoff = by_name.get(payoff.lower(), payoff)
        self.dependent = frozenset(one.name for one in everyone if not_nonstop(one.text, None) and not NEEDS_ONLY_DAMAGE.search(one.text))
        links = combos.setups(everyone, self.payoff)
        self.auto = [name.lower() for name in wanted] == [AUTO]
        if self.auto:
            usable: dict[str, bool] = {}
            for partner in dict.fromkeys(combos.partner(row) for row in links):
                mine = [row for row in links if combos.partner(row) is partner and not row["unreliable"]]
                if not mine or not self._usable(partner, usable):
                    continue
                if (plan := self._plan([partner.name], mine))["links"]:
                    self.plans.append(plan)
                    continue
                # It needs something itself, so a third skill may close the round, such as Snap for Ice Nova and Navira's Fracturing.
                for helper in combos.helpers(everyone, partner, mine):
                    if (helper.name != self.payoff and helper.fits(self.known[self.payoff])
                            and (plan := self._plan([helper.name, partner.name], mine))["links"] and self._usable(helper, usable)):
                        self.plans.append(plan)
            # A debuff such as Shock helps every hit, also where no text says so. A support gem can bring one to a skill that
            # the main skill cannot take, such as Mark for Death on Pounce. The quickest few makers of each debuff are tried.
            main = self.known.get(self.payoff)
            gems = combos.support_gems(self.session.bridge.pob_dir)
            for state in (row for row in combos.states() if row.get("debuff")):
                if not main or combos.uses(state, main) or self._own(state):
                    continue
                makers = [one for one in everyone if combos.makes(state, one)]
                makers += [combos.with_support(one, gem) for gem in gems if combos.makes(state, gem) and not combos.supports(gem, main)
                           for one in everyone if combos.supports(gem, one) and not combos.makes(state, one)]
                tried = 0
                for one in sorted(makers, key=lambda one: one.cast):
                    if tried >= DEBUFF_MAKERS:
                        break
                    if (one.gem != main.name and one.gem not in self.dependent and one.fits(main) and not (one.support and one.granted_by)
                            and not combos.unreliable(one, state["name"]) and self._usable(one, usable)):
                        self.known[one.name] = one
                        self.plans.append({**self._plan([one.name], []), "debuffOnly": True})
                        tried += 1
            return None
        gems = {one.name.lower(): one for one in combos.support_gems(self.session.bridge.pob_dir)}
        for name in wanted:
            if " + " in name and (base := by_name.get(combos.gem_of(name).lower())):
                support = gems.get(name.split(" + ", 1)[1].strip().lower())
                if support is None:
                    raise ValueError(f"{name.split(' + ', 1)[1]} is no support gem that puts a debuff on enemies. Known: "
                                     + ", ".join(sorted(one.name for one in gems.values())) + ".")
                if not combos.supports(support, self.known[base]):
                    raise ValueError(f"{support.name} cannot go on {base}.")
                one = combos.with_support(self.known[base], support)
                self.known[one.name] = one
                by_name[name.lower()] = one.name
                if base in self.dependent:
                    self.dependent |= {one.name}
        if unknown := [name for name in wanted if name.lower() not in by_name]:
            raise ValueError(f"Unknown skill in combo: {', '.join(unknown)}. Find names with skill_combos.")
        setups = [by_name[name.lower()] for name in wanted]
        if len({*setups, self.payoff}) <= len(setups):
            raise ValueError("Name every skill of a combo once, without the main skill.")
        for name in setups:
            granted_by = self.known[name].granted_by
            if granted_by and self.known[name].support:
                raise ValueError(f"{combos.gem_of(name)} comes from the ascendancy and takes no support gem.")
            if granted_by not in (None, self.direction["ascendancy"]):
                raise ValueError(f"{name} comes from {granted_by} and not from {self.direction['ascendancy']}.")
            if granted_by is None and (why := self._too_early(name)):
                return why
        self.plans = [self._plan(setups, links)]
        return None

    def _own(self, state: Row) -> bool:
        """Whether the main skill, or the skill that summons its minion, puts the debuff on enemies itself, as Kelari does Critical Weakness."""
        return any(one and combos.makes(state, one) for one in (self.known.get(self.payoff), self.known.get(self.direction["skill"])))

    def _debuff_gain(self, states: list[Row]) -> float:
        """How many times the damage of the main skill on an enemy with these debuffs, by PoB."""
        values = {key: value for state in states for key, value in combos.settings(state).items()}
        key = tuple(sorted(values))
        if not key:
            return 1.0
        if key not in self.debuff_gains:
            before = self.measure()[0]
            self.call("config_set", values=values)
            try:
                after = self.measure()[0]
            finally:
                self.call("config_set", values={name: 0 if isinstance(value, (int, float)) and not isinstance(value, bool) else False
                                                 for name, value in values.items()})
            self.debuff_gains[key] = max(1.0, after / before) if before else 1.0
        return self.debuff_gains[key]

    def _usable(self, one: combos.Skill, known: dict[str, bool]) -> bool:
        if one.name not in known:
            known[one.name] = (one.granted_by == self.direction["ascendancy"] and bool(self._granted(one.name)) if one.granted_by
                               else self._too_early(one.name) is None)
        return known[one.name]

    def _plan(self, setups: list[str], links: list[Row]) -> Row:
        """A round of these skills in this order, and the links to the main skill that work in it."""
        main = self.known.get(self.payoff) or combos.Skill(self.payoff, "")
        order = combos.Round([*(self.known[name] for name in setups), main], self.dependent)
        return {"setups": setups, "round": order,
                "links": [link for row in links if combos.partner(row).name in setups for link in order.working(row)]}

    def _too_early(self, name: str) -> str | None:
        group = len(self.call("skills")["groups"]) + 1
        # A skill with a support gem, such as Pounce + Mark for Death, is one gem on each line.
        added = self.call("add_socket_group", text="\n".join(name.split(" + ")))
        self.call("remove_socket_group", group=group)
        needs = max((row.get("requiresLevel", 0) for row in added.get("gemRequirements") or []), default=0)
        return f"{name} needs character level {needs}." if needs > self.level else None

    def _granted(self, name: str) -> list[Row]:
        return [row for row in self.call("all_skills")["skills"] if name in (row["name"], row.get("minionSkill"))]

    def _timing(self, name: str, offence: Row) -> tuple[float, float]:
        """Seconds one use keeps the player busy, and seconds from one use to the next with the cooldown."""
        cast, rate = _number(self.call("gem_info", name=combos.gem_of(name)).get("castTime")) or 1.0, _number(offence.get("Speed"))
        every = 1 / rate if rate else cast
        return (min(every, cast) if _number(offence.get("Cooldown")) else every), every

    def _setup(self, name: str, states: list[str]) -> Row | None:
        """A setup skill alone, without supports, in a round that gives it these states. None when PoB cannot use it here."""
        one = self.known[name]
        if name not in self.measured:
            if one.granted_by:
                rows = self._granted(name)
            else:
                group = len(self.call("skills")["groups"]) + 1
                self.call("add_socket_group", text="\n".join(name.split(" + ")))
                try:
                    # The first one is the skill of the gem, and others are what it triggers.
                    rows = [row for row in self.call("all_skills")["skills"] if row["group"] == group and row["activeSkill"] == 1]
                finally:
                    self.call("remove_socket_group", group=group)
            # PoB gives no speed to a skill that the held weapon cannot use.
            self.measured[name] = [row for row in rows if "Speed" in (row.get("offence") or {})]

        def label(row: Row) -> str:
            return (row.get("statSet") or {}).get("label") or ""

        rows = [row for row in self.measured[name] if always_happens(row["name"], label(row))]
        if not rows:
            return None
        # Snap on a Shocked enemy is the Lightning blast.
        rows = [row for row in rows if any(combos.part_fits(name, label(row), state) for state in states or [""])] or rows
        best = max(rows, key=lambda row: _number(row["offence"].get("CombinedDPS")))
        seconds, every = self._timing(name, best["offence"])
        minion = bool(best.get("minionSkill"))
        dps = _number(best["offence"].get("CombinedDPS"))
        # A minion goes on by itself, unless each use of its skill needs something first.
        alone = minion and name not in self.dependent
        lasting = dps if alone else _lasting(best["offence"])
        return {"skill": name, "seconds": 0.0 if minion else seconds, "every": every, "hits": dps - lasting, "lasting": lasting,
                "lastsFor": float("inf") if alone else combos.duration(one)}
    def rotation(self, dps: float) -> Row | None:
        """One round: every setup skill once, then the main skill set up. It repeats as soon as the setup can be ready again."""
        self.measured: dict[str, list[Row]] = {}
        self.debuff_gains: dict[tuple[str, ...], float] = {}
        summary = self.call("summary")
        main, offence = summary["mainSkill"] or {}, summary["offence"]
        # The calculated part may have what the setup adds already. Otherwise a line of the skill can say it.
        plain_part = not self.part or always_happens(self.payoff, self.part)
        mine = self.known.get(self.payoff)
        spell, minion = "Spell" in main.get("skillTypes", []), bool(main.get("minionSkill"))
        busy, every = self._timing(self.payoff, offence)
        busy = 0.0 if minion else busy
        # The share of the damage that goes on while the player does something else.
        total = _number(offence.get("CombinedDPS"))
        lasting = 1.0 if minion and self.payoff not in self.dependent else _lasting(offence) / total if total else 0.0
        # While the setup is not ready the main skill goes on without it, unless it cannot.
        unaided = 0.0 if not_nonstop(main.get("description"), None) else dps * self.plain_share

        def times(row: Row) -> float:
            return mine.bonus(row["state"]) if mine and plain_part and row["payoff"] is row["then"] else 1.0

        def left(order: combos.Round, used: list[Row]) -> list[Row]:
            """What the round leaves on the enemy that the main skill does not use up, and that PoB counts for it."""
            return [state for state in combos.states() if state.get("debuff") and state["name"] not in {row["state"] for row in used}
                    and order.has(order.order[-1], state["name"]) and not self._own(state) and self._debuff_gain([state]) > 1.005]

        def measure(plan: Row) -> Row | None:
            """The plan with its damage. None when one of its skills cannot be used here."""
            order, used, setups = plan["round"], [], []
            # A debuff that does nothing for the main skill is no reason to measure the rest.
            if plan.get("debuffOnly") and not left(order, []):
                return None
            for name in plan["setups"]:
                one = self.known[name]
                best = max((row for row in plan["links"] if combos.partner(row) is one), key=times, default=None)
                used += [best] if best else []
                row = self._setup(name, [best["source"]] if best and best["source"] else order.given(one))
                if row is None and (self.auto or not one.granted_by):
                    if self.auto:
                        return None
                    raise ValueError(f"{name} cannot be used with this weapon, so it cannot set up {self.payoff}.")
                if row is None:
                    seconds = self._timing(name, {})[0]
                    row = {"skill": name, "seconds": seconds, "every": seconds, "hits": 0.0, "lasting": 0.0, "lastsFor": 0.0, "unknown": True}
                setups.append(row if order.works(one) else {**row, "hits": 0.0, "lasting": 0.0})
            debuffs = left(order, used)
            more = self._debuff_gain(debuffs)
            main_one = order.order[-1]
            # A debuff is no setup for a main skill that cannot be used at all without one.
            if plan.get("debuffOnly") and (not debuffs or self.payoff in self.dependent and not any(
                    order.has(main_one, state) for state in combos.needs(main_one))):
                return None
            gain = max(map(times, used), default=1.0)
            set_up = (dps * gain if used else dps * self.plain_share) * more
            casting = busy + sum(row["seconds"] for row in setups)
            seconds = max([casting, every, order.wait(busy if spell else None), *(row["every"] for row in setups)])
            rows = [{"skill": row["skill"], "seconds": row["seconds"],
                     "damage": row["hits"] * row["every"] + row["lasting"] * min(seconds, row["lastsFor"])} for row in setups]
            rows.append({"skill": self.payoff, "seconds": busy, "damage": set_up * ((1 - lasting) * every + lasting * seconds)})
            # A main skill with a cooldown has no uses left for the wait.
            spare = 0.0 if minion or lasting > 0.9 or _number(offence.get("Cooldown")) else seconds - casting
            between = {"seconds": spare, "damage": unaided * more * (1 - lasting) * spare}
            damage = sum(row["damage"] for row in rows) + between["damage"]
            needy = [states for one in order.order[:-1] if one.name in self.dependent and (states := order.given(one))]
            return {"skills": [_rounded(row) for row in rows], **({"mainSkillWithoutSetup": _rounded(between)} if spare > 0.01 else {}),
                    "roundSeconds": round(seconds, 2), "dps": round(damage / seconds, 1), "mainSkillNonstop": round(set_up, 1),
                    "through": list(dict.fromkeys([*(row["state"] for row in used), *(state["name"] for state in debuffs)])),
                    **({"debuffTimesTheDamage": round(more, 2)} if debuffs else {}),
                    "buildsUp": any(row["builds_up"] or row["unreliable"] for row in used) or bool(debuffs) or any(
                        all(combos.state_named(state).get("builds_up") for state in states) for states in needy),
                    "notes": [*dict.fromkeys(row[key] for row in used for key in ("note", "unreliable") if row[key]),
                              *(state["debuff_note"] for state in debuffs if state.get("debuff_note")),
                              *(f"PoB has no damage for {row['skill']} here, so only its time is counted." for row in setups if "unknown" in row)],
                    "_gain": gain, "_round": order}

        found = sorted((row for plan in self.plans if (row := measure(plan))), key=lambda row: -row["dps"])
        if not found:
            self.notes.append(f"No skill was found that sets up {self.payoff} with this weapon at this level.")
            return None
        result = found[0]
        others = [{"skills": [one["skill"] for one in row["skills"][:-1]], "dps": row["dps"]} for row in found[1:6]]
        notes, gain, order = (result.pop(key) for key in ("notes", "_gain", "_round"))
        for one in order.order[:-1]:
            if not order.works(one):
                needs = [state for state in combos.needs(one) if "Infusion" not in state]
                notes.append(f"{one.name} cannot be used in this round, so it counts no damage. "
                             + (f"It needs {' or '.join(needs)}, which no other skill here gives." if needs else not_nonstop(one.text, None)[0]))
            notes += order.lacking(one)
        if not result["through"]:
            notes.append(f"By the game texts these skills do not set up {self.payoff} in this order, so it counts as not set up.")
        elif gain == 1 and plain_part and "debuffTimesTheDamage" not in result:
            notes.append(f"PoB has no number for what the setup adds to {self.payoff}, so this counts its plain damage.")
        return {**result, **({"otherSetups": others} if others else {}), **({"notes": notes} if notes else {})}
    def other_skills(self) -> list[Row]:
        rows = []
        main = self.call("summary")["mainSkill"] or {}
        for row in self.call("all_skills")["skills"]:
            offence = row.get("offence") or {}
            dps = _number(offence.get("CombinedDPS"))
            if main.get("damageIsPerUse") and row["name"] == main["name"]:
                dps *= _number(offence.get("Speed"))
            if dps > 0 and not row.get("requiresPassive"):
                stat_set = row.get("statSet") or {}
                rows.append({"skill": row.get("minionSkill") or row["name"],
                             "minion": row["name"] if row.get("minionSkill") else None, "part": stat_set.get("label"),
                             "dps": round(dps, 1), "cooldown": row.get("cooldown"), "uses": row.get("storedUses")})
        return sorted(rows, key=lambda row: -row["dps"])

    def _named_first(self, name: str) -> int:
        named = [other.lower() for other in self.direction["ascendancy_passives"]]
        return named.index(name.lower()) if name.lower() in named else len(named)

    def fill_tree(self, points: int, seconds: float) -> Row:
        """Spend the passive points, with travel attributes going to whatever the gems still need."""
        needs = self.call("stage_report")["attributeNeeds"] or {}
        order = sorted((attr for attr in ATTRIBUTES if _number(needs.get(attr)) > 0), key=lambda attr: -needs[attr]) or [None]
        picks: list[Row] = []
        left, timed_out = points, False
        for index, attribute in enumerate(order):
            share = left if index == len(order) - 1 else left // (len(order) - index)
            filled = self.call("tree_fill", points=share, weights=self.weights, attribute=attribute,
                               maxSeconds=seconds / len(order), avoid=self.direction["avoid"], avoidStats=AVOID_STATS)
            picks += filled["picks"]
            left -= share - filled["unspent"]
            timed_out = timed_out or filled["timedOut"]
        if timed_out:
            self.notes.append(f"The tree search ran out of time with {left} points unspent.")
        return {"picks": picks, "unspent": left}

    def run(self, seconds: float) -> Row:
        self.setup()
        if blocked := self.choose_skill() or self.plan_combo():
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
                               weights=self.weights, maxSeconds=seconds, avoid=self.direction["avoid"], keystones=True)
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
        skill = raw["summary"]["mainSkill"] or {}
        dps = self.measure()[0] if skill.get("damageIsPerUse") else _number(stage["dps"]) or _number(stage["combined_dps"])
        rotation = self.rotation(dps) if self.direction["combo"] else None
        share = rotation["dps"] / dps if rotation and dps else self.plain_share
        dps *= share
        # Bonuses for using skills again, which PoB does not count.
        uses_per_second = _number(raw["summary"]["offence"].get("Speed"))
        main_name = self.direction.get("minion_skill") or self.direction["skill"]
        streak, steps = combos.in_a_row(main_name, uses_per_second)
        if streak > 1:
            dps *= streak
            self.notes.append(f"{main_name} gains for every use in a row and reaches its most after {steps} uses, about "
                              f"{(steps - 1) / uses_per_second:.0f} seconds. This counts {streak:.2f} times the damage, its average over a "
                              f"minute of using it in a row. Another command of the same minion in between starts it over.")
        recently = 1.0
        if per := combos.per_skill_recently(self.direction["skill"]):
            # A command is a skill the player uses. The setup skills of a round count too.
            uses = (max(1.0, 4 * uses_per_second) if self.direction.get("minion_skill") else 0.0) + (
                4 * (len(rotation["skills"]) - 1) / rotation["roundSeconds"] if rotation and rotation["roundSeconds"] else 0.0)
            recently = 1 + per / 100 * uses
            dps *= recently
            if uses:
                self.notes.append(f"{self.direction['skill']} deals {per:g}% more damage for each damaging skill used in the last 4 seconds. "
                                  f"This counts {uses:.1f} uses from this build, so {recently:.2f} times the damage. Any other damaging "
                                  "skill used in between adds more.")
        life = raw["monsterLife"]
        hit = _number(raw["summary"]["offence"].get("AverageHit"))
        upgrades = sorted((row for slot, base in self.slots().items() if slot not in {item["slot"] for item in items}
                           for row in self._best_modifiers(slot, base, 1)), key=lambda row: -row["gainPercent"])
        without = None
        if items:
            xml = self.call("export_xml")["xml"]
            for item in items:
                self._equip(item["slot"], item["base"], [])
            without = self.measure()[0] * share * streak * recently
            self.call("load_xml", xml=xml)
        mana = stage["volley_mana_sustain"] or stage["mana_sustain"] or {}
        others = self.other_skills()
        commands: dict[str, float] = {}
        for row in others:
            if row["cooldown"] and row["minion"] == self.direction["skill"]:
                commands[row["skill"]] = max(commands.get(row["skill"], 0), row["dps"])
        combined = round(sum(commands.values()), 1) if len(commands) > 1 and self.direction.get("minion_skill") in commands else None
        # A debuff from the setup helps every command of the minion, not only the one the round measures.
        if combined and rotation and rotation.get("debuffTimesTheDamage"):
            combined = round(combined * rotation["debuffTimesTheDamage"], 1)
        if combined:
            combined = round(combined * recently, 1)
        ratio = max(dps, combined or 0) / life if life else 0
        doubts = []
        # One modifier or two on rings and amulet cover a small gap.
        if (short := stage["gear_needs"]["main_skill_attributes"]) and sum(short.values()) > self.level * EASY_ATTRIBUTES:
            doubts.append(f"The main skill only works once gear gives {_attributes(short)}.")
        if self.item_skill:
            doubts.append("No gem gives this skill. It needs the unique or weapon base that grants it, at the level that item gives.")
        if skill.get("minionSkillWarning"):
            doubts.append(skill["minionSkillWarning"])
        if skill.get("triggerWarning"):
            doubts.append("PoB does not know how often this skill triggers, so its damage per second is a guess.")
        if skill.get("damageIsPerUse"):
            self.notes.append("The damage comes some time after each use. It is counted once per use.")
        speed = _number(raw["summary"]["offence"].get("Speed"))
        if (skill.get("minionSkill") or {}).get("cooldown") and 0 < speed < 1 / LONG_WAIT:
            doubts.append(f"One use every {1 / speed:.0f} seconds, so the damage comes in bursts with gaps.")
        if "Flask" in (skill.get("description") or ""):
            doubts.append("Every use spends flask charges, which PoB does not limit.")
        doubts += not_nonstop(skill.get("description"), self.part, bool(rotation and rotation["through"]))
        notables = [name for pick in order for name in pick["notables"]]
        defence = raw["summary"]["defence"]
        return {
            "level": self.level, "usable": True, "enemy": self.preset, "part": self.part,
            **({"strongerPartWithSetup": self.better_part} if self.better_part else {}), **({"rotation": rotation} if rotation else {}),
            "dps": round(dps, 1), "ehp": round(_number(stage["ehp"])),
            "monsterLife": life, "monsterLivesPerSecond": round(ratio, 1),
            "normalMonsterDiesIn": f"{max(1, -(-life // hit)):g} hits" if hit else None,
            "damageGrade": grade(self.level, ratio),
            "dpsUsingAllCommands": combined, **({"repeatTimesTheDamage": round(streak * recently, 2)} if streak * recently > 1 else {}),
            "doubts": doubts, "skillDescription": skill.get("description"),
            "survival": "danger" if any("Mana" not in reason for reason in stage["danger_reasons"]) else "ok",
            "mana": "free" if not mana else "sustained" if mana["sustainable"] else
                    f"empty after {mana['secondsOfNonstopCasting']:g}s of nonstop use",
            "spirit": {"total": _number(defence.get("Spirit")), "unreserved": _number(defence.get("SpiritUnreserved"))},
            "problems": stage["reasons"] + self.notes,
            "missingAttributes": stage["gear_needs"]["attributes"] or None,
            "steps": self.steps, "weapon": self.weapon_base, "easyItems": items,
            "dpsWithoutEasyItems": round(without, 1) if without is not None else None,
            "nextUpgrades": upgrades[:4], "supports": supports, "helpers": helpers,
            "otherSkills": others[:6], "worksWith": self.partners(),
            "ascendancyPassives": sorted((node["name"] for node in self.call("tree_allocated")["nodes"]
                                          if node.get("ascendancy") and node["type"] == "Notable"), key=self._named_first),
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
    if rotation := last.get("rotation"):
        names = [row["skill"] for row in rotation["skills"]]
        why.append(f"Counts one use of {' and '.join(names[:-1])} for every {names[-1]}{' that is set up' if rotation['through'] else ''}, "
                   f"in rounds of {rotation['roundSeconds']:g} seconds.")
        if without := rotation.get("mainSkillWithoutSetup"):
            why.append(f"The setup takes longer than casting it, so for {without['seconds']:g} seconds of each round "
                       f"{names[-1]} {'is used without it' if without['damage'] else 'has to wait'}.")
        why += rotation.get("notes", [])
    why += last["doubts"]
    if stronger := last.get("strongerPartWithSetup"):
        why.append(f"Counts only what always hits the target. {stronger['part']} deals {stronger['timesTheDamage']:g} times that when it happens.")
    if last["missingAttributes"]:
        why.append(f"Its gems need {_attributes(last['missingAttributes'])} more from gear at level {last['level']}.")
    if last["dpsWithoutEasyItems"] and last["dps"]:
        share = 100 * (1 - last["dpsWithoutEasyItems"] / last["dps"])
        lines = ", ".join(f"{item['slot']}: {' / '.join(item['lines'])}" for item in last["easyItems"])
        why.append(f"{share:.0f}% of its level {last['level']} damage comes from two single-modifier items ({lines}).")
    dry = [stage for stage in thirsty if (found := re.search(r"after ([\d.]+)", stage["mana"])) is None or float(found[1]) < MANA_SECONDS]
    enough = stronger and grade(last["level"], stronger["timesTheDamage"] * last["monsterLivesPerSecond"]) != "weak"
    if last["damageGrade"] == "weak" and not enough:
        answer = "no"
    elif weak or danger or late or dry or last["doubts"] or (rotation and rotation["buildsUp"]):
        answer = "with caveats"
    else:
        answer = "yes"
    return {"viable": answer, "why": why}


def ascendancies_for(pob_dir, skill: str) -> list[Row]:
    """The ascendancies that start in a part of the tree that fits the skill's attributes."""
    with PobBridge(pob_dir=pob_dir) as bridge:
        info = bridge.call("gem_info", name=skill)
        if not _is_gem(info):
            raise ValueError(f"{skill} is not a gem everyone can use. Name the ascendancy that grants it.")
        needs = {attr: _number(info["gem"].get(f"req{attr}")) for attr in ATTRIBUTES}
        wanted = {attr for attr in ATTRIBUTES if needs[attr] and needs[attr] >= max(needs.values()) / 2} or set(ATTRIBUTES)
        return [{"class": group["name"], "ascendancy": ascendancy} for group in bridge.call("ascendancies")["classes"]
                if wanted & set(CLASS_ATTRIBUTES.get(group["name"], " ".join(ATTRIBUTES)).split()) for ascendancy in group["ascendancies"]]


def compare_ascendancies(pob_dir, game: GameData, skill: str, *, level: int = SCAN_LEVEL, seconds: float = 8, **direction: Any) -> list[Row]:
    """Try a gem with every ascendancy that fits it, the best mix of damage and survival first."""
    def one(row: Row) -> Row:
        stage = check(pob_dir, game, ascendancy=row["ascendancy"], skill=skill, levels=[level], seconds=seconds, save=False, **direction)["stages"][0]
        if not stage["usable"]:
            return {**row, "usable": False, "why": stage["why"], "score": 0.0}
        return {**row, **{key: stage[key] for key in ("dps", "ehp", "mana", "ascendancyPassives")}, "score": stage["dps"] * stage["ehp"]}

    with ThreadPoolExecutor(max_workers=MAX_ENGINES) as pool:
        rows = sorted(pool.map(one, ascendancies_for(pob_dir, skill)), key=lambda row: (-row["score"], row["ascendancy"]))
    best = rows[0]["score"] or 1
    return [{**row, "score": round(row["score"] / best, 2)} for row in rows]


def check(pob_dir, game: GameData, *, ascendancy: str | None, skill: str, name: str | None = None, minion_skill: str | None = None,
          weapon: str | None = None, ascendancy_passives: list[str] | None = None, passives: list[str] | None = None,
          supports: list[str] | None = None, helpers: list[str] | None = None, levels: list[int] | None = None,
          defence_weight: float = 1.0, seconds: float = 40, notes: str | None = None, save: bool = True,
          source: str = "direction", avoid: list[str] | None = None, combo: list[str] | None = None) -> Row:
    selected = sorted(set(levels or DEFAULT_LEVELS))
    if any(type(level) is not int or not 2 <= level <= 100 for level in selected):
        raise ValueError("Levels must be integers from 2 through 100.")
    if len(selected) > 4:
        raise ValueError("Check at most four levels at once.")
    if both := {name.lower() for name in avoid or []} & {name.lower() for name in [*(passives or []), *(ascendancy_passives or [])]}:
        raise ValueError(f"{', '.join(sorted(both))} cannot be both wanted and avoided.")
    options = None
    if not ascendancy:
        if ascendancy_passives:
            raise ValueError("Name the ascendancy together with its passives.")
        options = compare_ascendancies(pob_dir, game, skill, level=selected[-1], minion_skill=minion_skill, weapon=weapon, passives=passives,
                                       supports=supports, helpers=helpers, defence_weight=defence_weight, avoid=avoid, combo=combo)
        ascendancy = options[0]["ascendancy"]
    direction: Row = {
        "ascendancy": ascendancy, "skill": skill, "minion_skill": minion_skill, "weapon": weapon,
        "ascendancy_passives": ascendancy_passives or [], "passives": passives or [], "supports": supports or [],
        "helpers": helpers or [], "defence_weight": defence_weight, "avoid": avoid or [], "combo": combo or [],
    }
    with_combo = " combo" if combo and combo[0].lower() == AUTO else " with " + " and ".join(combo) if combo else ""
    label = name or f"{ascendancy} {minion_skill or skill}{with_combo}"
    started = time.monotonic()

    def run(level: int) -> Row:
        with PobBridge(pob_dir=pob_dir) as bridge:
            session = Session(bridge=bridge, persist=False)
            mine = dict(direction)
            mine["class"], mine["_ascendancy"] = _class_of(session, ascendancy)
            mine["ascendancy"] = mine["_ascendancy"]["name"]
            return {**_Stage(session, ItemLibrary(session, game), mine, level).run(seconds), "class": mine["class"]}

    # One engine per level. They share nothing, so the levels can run side by side.
    with ThreadPoolExecutor(max_workers=MAX_ENGINES) as pool:
        stages = list(pool.map(run, selected))
    xml = {stage["level"]: stage.pop("xml") for stage in stages if "xml" in stage}
    class_name = [stage.pop("class") for stage in stages][0]
    usable = [stage for stage in stages if stage["usable"]]
    for before, after in zip(usable, usable[1:]):
        # Every level has its own best tree, so some passives are only good for a while.
        after["refundedSinceLastLevel"] = [notable for notable in before["notables"] if notable not in after["notables"]]
    result = {
        "name": label, "class": class_name, **({"ascendancyOptions": options} if options else {}), "direction": {key: value for key, value in direction.items() if value and not key.startswith("_")},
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
    """The result without the passive-by-passive order, which the saved file keeps, and texts only once."""
    hidden = {"passiveOrder", "notCalculated"}
    last = len(result["stages"]) - 1
    stages = []
    for index, stage in enumerate(result["stages"]):
        row = {key: value for key, value in stage.items()
               if key not in hidden and (index == last or key not in {"skillDescription", "worksWith", "otherSkills"})}
        if index < last and "helpers" in row:
            row["helpers"] = [{key: value for key, value in helper.items() if key != "what"} for helper in row["helpers"]]
        stages.append(row)
    return {**result, "stages": stages}


def saved(name: str) -> Row:
    try:
        return json.loads((_folder() / f"{slug(name)}.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"No saved starter result is named {name!r}. List them with compare.") from None


def scan_list(pob_dir) -> list[Row]:
    """Every skill an ascendancy grants, every active gem, and those that gain from a setup skill once more with one."""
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
    known = combos.skills(pob_dir)
    names = {one.name: one for one in known}
    for row in list(found):
        mine = names.get(row["minion_skill"] or row["skill"])
        # A minion that the player commands gains from any debuff that a setup skill leaves, such as Broken Armour.
        if row["minion_skill"] or mine and combos.setups(known, mine.name) and (mine.bonus() > 1 or not_nonstop(mine.text, None) != not_nonstop(mine.text, None, True) or any(
                not always_happens(mine.name, part) and (mine.name, part) not in OTHER_ENEMIES for part in mine.parts)):
            found.append({**row, "combo": [AUTO]})
    return found


def scan(pob_dir, game: GameData, *, level: int = SCAN_LEVEL, only: str | None = None, seconds: float = 40,
         progress=None) -> Row:
    """Check every skill at one level and save the results for compare. Takes about half an hour."""
    directions = [row for row in scan_list(pob_dir)
                  if not only or only.lower() in f"{row['ascendancy']} {row['skill']} {row['minion_skill']}".lower()]
    done, failed = 0, []

    def one(row: Row) -> None:
        nonlocal done
        label = f"Scan: {row['ascendancy']} {row['minion_skill'] or row['skill']}{' combo' if row.get('combo') else ''}"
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
    return json.dumps([saved["name"], saved.get("class"), saved["direction"], saved.get("notes"), chosen], ensure_ascii=False).lower()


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
            rows.append({"name": saved["name"], "class": saved.get("class"), "source": saved.get("source"), "direction": saved["direction"],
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
