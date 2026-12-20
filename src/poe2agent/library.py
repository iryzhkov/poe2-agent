"""Item library: what items can exist, when they become available, and what they are worth to a build.

Three sources are combined:

* Uniques come from Path of Building's unique database, parsed with PoB's own item parser and
  reduced to the current variant, so their lines and level requirements match what PoB calculates.
* Bases, modifier families and tiers come from the RePoE export of the game files.
* Availability comes from PoB's world area data: the area level of each campaign zone, and the
  endgame mapping from waystone tier to area level.

Item level equals the level of the area an item drops in, so a modifier tier with level N first
drops in the first area of level N. A character can wear an item once it meets the item's level
requirement, which is the higher of the base's requirement and a share of the highest modifier
level (MOD_LEVEL_REQUIREMENT_FACTOR, the rule from the first game; not confirmed for PoE2).

Build values come from PoB what-if calculations against the loaded build. They are marginal
values for that build as it stands: a levelling stage is valued with the final tree and gems
unless a levelling build is loaded.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from difflib import get_close_matches
from functools import cached_property
from pathlib import Path
from typing import Any

from . import paths
from .gamedata import GameData, clean_text

MOD_LEVEL_REQUIREMENT_FACTOR = 0.8
WAYSTONE_TIER_OFFSET = 64  # waystone tier N maps to area level 64 + N
MAX_WAYSTONE_TIER = 16  # higher area levels come from modifiers that raise a map's level
DEFAULT_METRICS = ["CombinedDPS", "TotalEHP", "Life", "EnergyShield"]
DEFAULT_STAGES = [12, 24, 36, 48, 60, 70, 80]
MAX_PREFIXES = 3
MAX_SUFFIXES = 3

_RANGE = re.compile(r"\((-?\d+(?:\.\d+)?)-(-?\d+(?:\.\d+)?)\)")
_MARKUP = re.compile(r"\b\w+\{([^}]*)\}")

ASSUMPTIONS = [
    "Item level equals the area level the item dropped in.",
    f"Waystone tier N is area level {WAYSTONE_TIER_OFFSET} + N.",
    f"An item's level requirement is the higher of its base's requirement and {MOD_LEVEL_REQUIREMENT_FACTOR:g} "
    "times its highest modifier level (rule from the first game, not confirmed for PoE2).",
    "Stage values use the loaded character, tree and gems with the plan-check enemy preset for the stage.",
    "Modifier roll weights are not in PoE2's game files, so 'can roll' never means 'likely to roll'.",
    "Lines listed as unsupported are not calculated by PoB and add nothing to the values.",
]


def roll_text(text: str, roll: float = 1.0) -> str:
    """Resolve '(lo-hi)' ranges at a roll between 0 (worst) and 1 (best)."""
    roll = min(max(roll, 0.0), 1.0)

    def resolve(match: re.Match[str]) -> str:
        low_text, high_text = match.group(1), match.group(2)
        low, high = float(low_text), float(high_text)
        value = low + (high - low) * roll
        if "." in low_text or "." in high_text:
            return f"{value:.1f}".rstrip("0").rstrip(".")
        return str(int(math.floor(value + 0.5)) if value >= 0 else -int(math.floor(-value + 0.5)))

    return _RANGE.sub(resolve, text)


def clean_source(source: str | None) -> str | None:
    return _MARKUP.sub(r"\1", source) if source else None


def level_requirement(base_level: int, mod_levels: list[int]) -> int:
    from_mods = max((math.floor(level * MOD_LEVEL_REQUIREMENT_FACTOR) for level in mod_levels), default=0)
    return max(base_level or 0, from_mods)


@dataclass
class Area:
    key: str
    name: str
    act: int
    level: int


class AreaLadder:
    """Maps an area level to where it is first reached: a campaign zone or a waystone tier."""

    def __init__(self, campaign: list[Area]) -> None:
        self.campaign = sorted(campaign, key=lambda area: (area.level, area.act))

    @classmethod
    def from_pob(cls, pob_dir: Path | None = None) -> "AreaLadder":
        path = (pob_dir or paths.pob_dir()) / "src" / "Data" / "WorldAreas.lua"
        text = path.read_text(encoding="utf-8")
        areas = []
        for block in re.split(r'\nworldAreas\["', text)[1:]:
            key = block.split('"', 1)[0]
            fields = dict(re.findall(r"\n\t(\w+) = ([^\n]+?),?(?=\n)", block))
            name = fields.get("name", "").strip('"')
            try:
                act, level = int(fields.get("act", "0")), int(fields.get("level", "0"))
            except ValueError:
                continue
            # Campaign zones have keys like G1_4 (acts) or P2_3 (interludes); towns are skipped
            # because nothing drops there, and so is each act's world map (G2_WorldMap since 1.0),
            # which is listed at level 1 and would make every act start at area level 1.
            if (not re.match(r"^[GP]\d+_", key) or "town" in key.lower() or key.lower().endswith("_worldmap")
                    or level <= 0):
                continue
            if fields.get("isMap") == "true" or fields.get("isHideout") == "true":
                continue
            areas.append(Area(key, name, act, level))
        return cls(areas)

    @property
    def campaign_max(self) -> int:
        return max((area.level for area in self.campaign), default=0)

    def where(self, area_level: int) -> dict[str, Any]:
        """The first place an area of at least this level is found."""
        area_level = max(int(area_level or 1), 1)
        for area in self.campaign:
            if area.level >= area_level:
                return {"areaLevel": area.level, "act": area.act, "zone": area.name, "label": f"{area.name}, area level {area.level}"}
        tier = max(area_level - WAYSTONE_TIER_OFFSET, 1)
        if tier > MAX_WAYSTONE_TIER:
            return {
                "areaLevel": area_level,
                "waystoneTier": MAX_WAYSTONE_TIER,
                "label": f"tier {MAX_WAYSTONE_TIER} waystone with area level raised to {area_level}",
            }
        return {"areaLevel": area_level, "waystoneTier": tier, "label": f"waystone tier {tier}+ (area level {area_level})"}

    def acts(self) -> list[dict[str, Any]]:
        acts: dict[int, list[int]] = {}
        for area in self.campaign:
            acts.setdefault(area.act, []).append(area.level)
        return [{"act": act, "areaLevels": [min(levels), max(levels)]} for act, levels in sorted(acts.items())]


def _score(summary: dict[str, Any], weights: dict[str, float]) -> float:
    total = 0.0
    for metric, weight in weights.items():
        entry = summary.get(metric) or {}
        percent = entry.get("percent")
        if percent is None:
            percent = 0.0 if not entry.get("delta") else math.copysign(100.0, entry["delta"])
        total += weight * percent
    return total


def _slot_family(slot: str) -> str:
    return re.sub(r" \d+(?: Swap)?$", "", slot)


class ItemLibrary:
    def __init__(self, session: Any, gamedata: GameData | None = None, ladder: AreaLadder | None = None) -> None:
        self.session = session
        self.gamedata = gamedata or GameData()
        self._ladder = ladder

    @property
    def ladder(self) -> AreaLadder:
        if self._ladder is None:
            self._ladder = AreaLadder.from_pob()
        return self._ladder

    # Uniques -----------------------------------------------------------------

    @cached_property
    def _uniques(self) -> list[dict[str, Any]]:
        return self.session.call("unique_library")["uniques"]

    def _base_drop_level(self, base_name: str) -> int | None:
        try:
            return self.gamedata.base_by_name(base_name)[1].get("drop_level")
        except KeyError:
            return None

    def _describe_unique(self, unique: dict[str, Any], roll: float | None = None) -> dict[str, Any]:
        level = unique.get("levelRequirement") or 0
        drop_level = self._base_drop_level(unique["base"])
        source = clean_source(unique.get("source"))
        entry = {
            "name": unique["name"],
            "base": unique["base"],
            "slot": unique.get("slot"),
            "type": unique.get("type"),
            "levelRequirement": level,
            "availability": {
                "wearableAtLevel": level,
                "baseDropsFrom": self.ladder.where(drop_level) if drop_level else None,
                "restrictedSource": source,
                "note": "Drops only from the named source." if source else "Can drop anywhere its base can drop.",
            },
            "variant": unique.get("variant"),
            "implicits": unique.get("implicits", []),
            "explicits": unique.get("explicits", []),
            "unsupportedLines": unique.get("unsupported", []),
        }
        if roll is not None:
            entry["text"] = self.unique_text(unique, roll)
        return entry

    @staticmethod
    def unique_text(unique: dict[str, Any], roll: float = 1.0) -> str:
        lines = ["Rarity: UNIQUE", unique["name"], unique["base"]]
        implicits = [roll_text(line, roll) for line in unique.get("implicits", [])]
        lines.append(f"Implicits: {len(implicits)}")
        lines.extend(implicits)
        lines.extend(roll_text(line, roll) for line in unique.get("explicits", []))
        return "\n".join(lines)

    def uniques(
        self,
        query: str | None = None,
        slot: str | None = None,
        max_level: int | None = None,
        limit: int = 25,
    ) -> dict[str, Any]:
        """Search uniques by name, base or modifier text, optionally by slot and wearable level."""
        needle = (query or "").lower()
        family = _slot_family(slot).casefold() if slot else None
        found = []
        for unique in self._uniques:
            if family and _slot_family(unique.get("slot") or "").casefold() != family and (unique.get("type") or "").lower() != family.lower():
                continue
            if max_level is not None and (unique.get("levelRequirement") or 0) > max_level:
                continue
            if needle:
                haystack = " ".join([unique["name"], unique["base"], *unique.get("implicits", []), *unique.get("explicits", [])]).lower()
                if needle not in haystack:
                    continue
            found.append(unique)
        found.sort(key=lambda u: (u.get("levelRequirement") or 0, u["name"]))
        return {"total": len(found), "results": [self._describe_unique(u) for u in found[:limit]]}

    def unique(self, name: str, roll: float = 1.0) -> dict[str, Any]:
        wanted = name.lower()
        for unique in self._uniques:
            if unique["name"].lower() == wanted:
                return self._describe_unique(unique, roll)
        names = {u["name"].lower(): u["name"] for u in self._uniques}
        close = [names[key] for key in get_close_matches(wanted, names, n=8)]
        hint = f" Did you mean: {', '.join(close)}?" if close else " Use library_uniques to find valid names."
        raise KeyError(f"No unique named {name!r}.{hint}")

    # Bases and affixes ---------------------------------------------------------

    def affix_tiers(
        self,
        base: str,
        item_level: int = 100,
        query: str | None = None,
        kinds: tuple[str, ...] = ("prefix", "suffix"),
        include_essence_only: bool = False,
    ) -> dict[str, Any]:
        """Modifier families on a base with every tier's item level, first drop area and wear level."""
        result = self.gamedata.mods_for_base(base, item_level, kinds, query, include_essence_only)
        base_level = self._base_level(base, result["base"])
        for family in result["families"]:
            for tier in family["tiers"]:
                tier["itemLevel"] = tier["level"]
                tier["firstDrops"] = self.ladder.where(tier["level"])["label"]
                tier["wearableAtLevel"] = level_requirement(base_level, [tier["level"]])
        result["baseAvailability"] = {
            "dropsFrom": self.ladder.where(result["base"].get("dropLevel") or 1),
            "wearableAtLevel": base_level,
        }
        result["assumptions"] = ASSUMPTIONS[:3]
        return result

    def bases_for_class(self, item_class: str, max_level: int | None = None) -> list[dict[str, Any]]:
        """Every base of an item class in drop-level order with where it starts dropping."""
        item_class = self.gamedata.item_class_name(item_class)
        bases = []
        for base_id, base in self.gamedata.bases.items():
            if not self.gamedata._is_real_base(base_id, base):
                continue
            if (base.get("item_class") or "").lower() != item_class.lower():
                continue
            summary = self.gamedata._base_summary(base_id, base)
            if max_level is not None and (summary["requirements"].get("level") or 0) > max_level:
                continue
            summary["dropsFrom"] = self.ladder.where(summary.get("dropLevel") or 1)["label"]
            bases.append(summary)
        bases.sort(key=lambda b: (b.get("dropLevel") or 0, b["name"]))
        return bases

    def availability(self) -> dict[str, Any]:
        """The area level ladder used for every availability answer."""
        from .companion.content import Content

        notes = Content()
        warnings = []
        for area in self.ladder.campaign:
            zone = notes.zone(area.key)
            documented = zone.get("areaLevel") if zone else None
            if documented and documented != area.level and area.act >= 5:
                warnings.append(f"{area.name} is area level {area.level} in PoB and {documented} in the companion notes.")
        return {
            "acts": self.ladder.acts(),
            "campaignMaxAreaLevel": self.ladder.campaign_max,
            "warnings": warnings,
            "waystones": f"tier N is area level {WAYSTONE_TIER_OFFSET} + N",
            "assumptions": ASSUMPTIONS[:3],
        }

    # Build-aware ranking ---------------------------------------------------------

    def _resolve_slot(self, slot: str) -> str:
        return self.session.call("item_slot", slot=slot)["slot"]

    @cached_property
    def _enemy_presets(self) -> tuple[dict[str, dict[str, Any]], list[tuple[int, str]]]:
        from .plan_check import _presets

        return _presets(self.session)

    def _enemy_context(self, enemy: dict[str, Any], level: int) -> dict[str, Any]:
        from .plan_check import preset_for_level

        if enemy.get("boss") == "Pinnacle" and level <= WAYSTONE_TIER_OFFSET:
            _, boundaries = self._enemy_presets
            preset = preset_for_level(level, boundaries)
            if preset != "maps-t1":
                return {**enemy, "warning": f"Pinnacle boss at character level {level}. Use {preset} for a campaign comparison."}
        return enemy

    def build_summary(self) -> dict[str, Any]:
        summary = self.session.call("summary")
        summary["enemy"] = self._enemy_context(summary["enemy"], summary["character"]["level"])
        return summary

    def _ranking_enemy(self, batch: dict[str, Any]) -> dict[str, Any]:
        return self._enemy_context(batch["enemy"], batch["characterLevel"])

    def _equipped(self, slot: str) -> dict[str, Any] | None:
        for item in self.session.call("items")["items"]:
            if item["slot"] == slot:
                return item
        return None

    def rank_uniques(
        self,
        slot: str,
        max_level: int | None = None,
        metrics: list[str] | None = None,
        weights: dict[str, float] | None = None,
        roll: float = 1.0,
        limit: int = 15,
        carry_over: bool = True,
    ) -> dict[str, Any]:
        """Every unique that fits a slot, valued against the item equipped there now."""
        metrics = metrics or DEFAULT_METRICS
        weights = weights or {metrics[0]: 1.0}
        metrics = list(dict.fromkeys([*metrics, *weights]))
        slot = self._resolve_slot(slot)
        family = _slot_family(slot)
        candidates = [
            unique
            for unique in self._uniques
            if (max_level is None or (unique.get("levelRequirement") or 0) <= max_level)
            and (
                _slot_family(unique.get("slot") or "") == family
                or (family == "Weapon" and (unique.get("slot") or "").startswith("Weapon"))
            )
        ]
        texts = [self.unique_text(unique, roll) for unique in candidates]
        batch = self.session.call(
            "items_whatif_batch", slot=slot, items=texts, metrics=metrics, carryOver=carry_over, characterLevel=max_level
        )
        ranked, lost = [], []
        for unique, result in zip(candidates, batch["results"]):
            if result.get("error") or not result.get("validForSlot"):
                continue
            if result.get("mainSkillLost"):
                lost.append({"name": unique["name"], "mainSkillLost": result["mainSkillLost"]})
                continue
            entry = self._describe_unique(unique)
            entry.update(
                carryOver=result.get("carryOver"),
                levelRequirement=result["levelRequirement"],
                skillsLost=result.get("skillsLost"),
                displaced=result.get("displaced"),
                score=round(_score(result["summary"], weights), 3),
                summary=result["summary"],
                sideEffects=result.get("sideEffects"),
                resourceMargins=result.get("resourceMargins"),
                newCostWarnings=result.get("costWarnings") or None,
            )
            entry["availability"]["wearableAtLevel"] = entry["levelRequirement"]
            ranked.append(entry)
        ranked.sort(key=lambda entry: entry["score"], reverse=True)
        return {
            "slot": slot,
            "equipped": (batch.get("equipped") or {}).get("title") or (batch.get("equipped") or {}).get("name"),
            "maxLevel": max_level,
            "roll": roll,
            "weights": weights,
            "evaluated": len(candidates),
            "enemy": self._ranking_enemy(batch),
            "triggerWarning": batch.get("triggerWarning"),
            "carryOver": carry_over,
            "unrankedSkillLost": lost or None,
            "results": ranked[:limit],
            "note": "Deltas are against the item equipped in the slot now. Check unsupportedLines: PoB gives them no value.",
        }

    def _base_level(self, base: str, data: dict[str, Any]) -> int:
        level = (data.get("requirements") or {}).get("level") or 0
        if not level and (data.get("item_class") or data.get("itemClass")) in {"Ring", "Amulet", "Belt"}:
            return self.session.call("parse_item", text=f"Rarity: NORMAL\n{base}")["levelRequirement"]
        return level

    def _candidate_families(self, base: str, item_level: int, char_level: int | None, roll: float) -> list[dict[str, Any]]:
        # Tiers are numbered over the whole pool (item level 100), so T1 always means the best tier
        # in the game, and then limited to what this item level and character level allow.
        data = self.gamedata.mods_for_base(base, 100)
        base_level = self._base_level(base, data["base"])
        families = []
        for family in data["families"]:
            usable = [
                tier
                for tier in family["tiers"]
                if tier["level"] <= item_level
                and (char_level is None or level_requirement(base_level, [tier["level"]]) <= char_level)
            ]
            if not usable:
                continue
            tier = usable[0]
            families.append(
                {
                    "kind": family["kind"],
                    "group": family["group"],
                    "familyId": tier["id"],
                    "tier": tier["tier"],
                    "tierCount": len(family["tiers"]),
                    "modLevel": tier["level"],
                    "name": tier["name"],
                    "lines": [roll_text(line, roll) for line in tier["text"].split("\n") if line.strip()],
                }
            )
        return families

    def _rare_text(self, base: str, lines: list[str], roll: float) -> str:
        _, base_data = self.gamedata.base_by_name(base)
        implicits = [
            roll_text(clean_text(self.gamedata.mods.get(mod_id, {}).get("text")), roll)
            for mod_id in base_data.get("implicits", [])
            if self.gamedata.mods.get(mod_id, {}).get("text")
        ]
        implicit_lines = [line for text in implicits for line in text.split("\n") if line.strip()]
        return "\n".join(["Rarity: RARE", "Theorycraft Item", base, f"Implicits: {len(implicit_lines)}", *implicit_lines, *lines])

    def rank_affixes(
        self,
        slot: str,
        base: str | None = None,
        item_level: int = 82,
        char_level: int | None = None,
        metrics: list[str] | None = None,
        weights: dict[str, float] | None = None,
        roll: float = 1.0,
        limit: int = 20,
        carry_over: bool = True,
    ) -> dict[str, Any]:
        """Value each modifier family's best available tier on its own, on an otherwise blank base."""
        metrics = metrics or DEFAULT_METRICS
        weights = weights or {metrics[0]: 1.0, "TotalEHP": 1.0}
        metrics = list(dict.fromkeys([*metrics, *weights]))
        slot = self._resolve_slot(slot)
        base = base or self._equipped_base(slot)
        families = self._candidate_families(base, item_level, char_level, roll)
        reference = self._rare_text(base, [], roll)
        texts = [self._rare_text(base, family["lines"], roll) for family in families]
        batch = self.session.call(
            "items_whatif_batch", slot=slot, items=texts, metrics=metrics, reference=reference,
            carryOver=carry_over, characterLevel=char_level
        )
        ranked = []
        lost = None
        for family, result in zip(families, batch["results"]):
            if result.get("error"):
                continue
            if result.get("mainSkillLost"):
                lost = result["mainSkillLost"]
                continue
            ranked.append(
                {
                    **family,
                    "score": round(_score(result["summary"], weights), 3),
                    "summary": {k: {"delta": v.get("delta"), "percent": v.get("percent")} for k, v in result["summary"].items()},
                    "unsupportedLines": result.get("unsupportedLines") or None,
                    "sideEffects": result.get("sideEffects") or None,
                }
            )
        ranked.sort(key=lambda entry: entry["score"], reverse=True)
        return {
            "slot": slot,
            "base": base,
            "itemLevel": item_level,
            "characterLevel": char_level,
            "roll": roll,
            "weights": weights,
            "results": ranked[:limit],
            "zeroValue": [f"{f['kind']} {f['group']}" for f in ranked if f["score"] == 0][:40],
            "carryOver": carry_over,
            "enemy": self._ranking_enemy(batch),
            "triggerWarning": batch.get("triggerWarning"),
            "warning": f"The reference item removes {lost}. Select another main skill to rank modifiers." if lost else None,
            "note": "Each value is one modifier alone on a blank base in this slot, compared with the blank base. "
            "Resistances and attributes only show value when the build would fall short without them.",
        }

    def _equipped_base(self, slot: str) -> str:
        equipped = self._equipped(slot)
        if not equipped or not equipped.get("base"):
            raise KeyError(f"Nothing is equipped in {slot}; name a base.")
        return equipped["base"]

    def ideal_rare(
        self,
        slot: str,
        base: str | None = None,
        item_level: int = 82,
        char_level: int | None = None,
        metrics: list[str] | None = None,
        weights: dict[str, float] | None = None,
        roll: float = 1.0,
        shortlist: int = 14,
        required: list[str] | None = None,
        carry_over: bool = True,
    ) -> dict[str, Any]:
        """Greedily build the best rare for the slot: three prefixes and three suffixes at most.

        Each round adds the modifier family that raises the weighted score most, given the
        modifiers already chosen, so interactions such as resistance caps are respected.
        required lists modifier groups (or text fragments) that must be on the item, for example
        a resistance the build needs.
        """
        slot = self._resolve_slot(slot)
        metrics = metrics or DEFAULT_METRICS
        weights = weights or {metrics[0]: 1.0, "TotalEHP": 1.0}
        metrics = list(dict.fromkeys([*metrics, *weights]))
        base = base or self._equipped_base(slot)
        _, base_data = self.gamedata.base_by_name(base)
        if base_data.get("domain") == "flask":
            raise ValueError(f"{base} cannot be rare. Use rank_affixes_for_slot to compare its modifiers.")
        base_level = self._base_level(base, base_data)
        if char_level is not None and base_level > char_level:
            raise ValueError(f"{base} requires level {base_level}.")
        max_prefixes, max_suffixes = (2, 2) if base_data.get("item_class") == "Jewel" else (MAX_PREFIXES, MAX_SUFFIXES)
        families = self._candidate_families(base, item_level, char_level, roll)
        singles = self.rank_affixes(
            slot, base, item_level, char_level, metrics, weights, roll, limit=len(families), carry_over=carry_over
        )
        by_family = {family["familyId"]: family for family in families}
        chosen: list[dict[str, Any]] = []
        for want in required or []:
            needle = want.lower()
            match = next(
                (f for f in families if needle == f["group"].lower() or any(needle in line.lower() for line in f["lines"])),
                None,
            )
            if match is None:
                raise KeyError(f"No modifier matching {want!r} can roll on {base} at item level {item_level}.")
            if match not in chosen:
                if any(f["group"] == match["group"] for f in chosen):
                    raise ValueError(f"Required modifier {want!r} conflicts with another modifier in {match['group']}.")
                chosen.append(match)
        if any(sum(f["kind"] == kind for f in chosen) > maximum
               for kind, maximum in (("prefix", max_prefixes), ("suffix", max_suffixes))):
            raise ValueError("Too many required prefixes or suffixes.")
        required_ids = {f["familyId"] for f in chosen}
        pool = [by_family[entry["familyId"]] for entry in singles["results"][:shortlist]]
        swap_pool = {kind: [by_family[entry["familyId"]] for entry in singles["results"]
                            if entry["kind"] == kind][:shortlist] for kind in ("prefix", "suffix")}
        reference = self._rare_text(base, [], roll)
        current_score = 0.0
        rounds = []
        while True:
            prefixes = sum(1 for f in chosen if f["kind"] == "prefix")
            suffixes = sum(1 for f in chosen if f["kind"] == "suffix")
            chosen_groups = {f["group"] for f in chosen}
            options = [
                f
                for f in pool
                if f["group"] not in chosen_groups
                and ((f["kind"] == "prefix" and prefixes < max_prefixes) or (f["kind"] == "suffix" and suffixes < max_suffixes))
            ]
            if not options:
                break
            base_lines = [line for f in chosen for line in f["lines"]]
            if chosen and not rounds:
                result = self.session.call(
                    "items_whatif_batch", slot=slot, items=[self._rare_text(base, base_lines, roll)],
                    metrics=metrics, reference=reference, carryOver=carry_over, characterLevel=char_level,
                )["results"][0]
                current_score = _score(result.get("summary") or {}, weights)
            texts = [self._rare_text(base, base_lines + f["lines"], roll) for f in options]
            batch = self.session.call(
                "items_whatif_batch", slot=slot, items=texts, metrics=metrics, reference=reference,
                carryOver=carry_over, characterLevel=char_level,
            )
            scored = [
                (_score(result["summary"], weights), option)
                for option, result in zip(options, batch["results"])
                if result.get("summary") is not None
            ]
            if not scored:
                break
            best_score, best = max(scored, key=lambda pair: pair[0])
            if best_score - current_score <= 1e-6:
                break
            rounds.append({"added": f"{best['kind']} {best['group']}", "lines": best["lines"], "gain": round(best_score - current_score, 3)})
            chosen.append(best)
            current_score = best_score
        for index, replaced in enumerate(chosen):
            if replaced["familyId"] in required_ids:
                continue
            rest = chosen[:index] + chosen[index + 1:]
            groups = {f["group"] for f in rest}
            options = [f for f in swap_pool[replaced["kind"]] if f != replaced and f["group"] not in groups]
            if not options:
                continue
            lines = [line for f in rest for line in f["lines"]]
            batch = self.session.call(
                "items_whatif_batch", slot=slot, reference=reference, metrics=metrics,
                items=[self._rare_text(base, lines + f["lines"], roll) for f in options],
                carryOver=carry_over, characterLevel=char_level,
            )
            best_score, best = max(
                ((_score(row["summary"], weights), option) for option, row in zip(options, batch["results"])
                 if row.get("summary") is not None),
                key=lambda pair: pair[0], default=(current_score, replaced),
            )
            if best_score > current_score + 1e-6:
                chosen[index] = best
                rounds.append({"replaced": replaced["lines"], "lines": best["lines"],
                               "gain": round(best_score - current_score, 3)})
                current_score = best_score
        lines = [line for f in chosen for line in f["lines"]]
        text = self._rare_text(base, lines, roll)
        versus_equipped = self.session.call(
            "items_whatif_batch", slot=slot, items=[text], metrics=metrics,
            carryOver=carry_over, characterLevel=char_level, returnText=True
        )
        result = versus_equipped["results"][0]
        if result.get("error"):
            raise ValueError(result["error"])
        lost = result.get("mainSkillLost")
        mod_levels = [f["modLevel"] for f in chosen]
        open_prefixes = max_prefixes - sum(1 for f in chosen if f["kind"] == "prefix")
        open_suffixes = max_suffixes - sum(1 for f in chosen if f["kind"] == "suffix")
        return {
            "slot": slot,
            "base": base,
            "itemLevel": item_level,
            "characterLevel": char_level,
            "roll": roll,
            "weights": weights,
            "modifiers": [
                {"kind": f["kind"], "group": f["group"], "tier": f"T{f['tier']} of {f['tierCount']}", "modLevel": f["modLevel"], "lines": f["lines"]}
                for f in chosen
            ],
            "openAffixes": {"prefix": open_prefixes, "suffix": open_suffixes},
            "levelRequirement": max(result["levelRequirement"], level_requirement(base_level, mod_levels)),
            "pobLevelRequirement": result["levelRequirement"],
            "needsItemLevel": max(mod_levels, default=1),
            "firstDrops": self.ladder.where(max(mod_levels, default=1))["label"],
            "text": result.get("raw") or text,
            "enemy": self._ranking_enemy(versus_equipped),
            "triggerWarning": versus_equipped.get("triggerWarning"),
            "carryOver": result.get("carryOver"),
            "displaced": result.get("displaced"),
            "skillsLost": result.get("skillsLost"),
            "warning": f"Replacing this item removes {lost}. Select another main skill to rank modifiers." if lost else None,
            "versusEquipped": {
                "equipped": (versus_equipped.get("equipped") or {}).get("title"),
                "summary": result.get("summary"),
                "sideEffects": result.get("sideEffects"),
                "resourceMargins": result.get("resourceMargins"),
                "costWarnings": result.get("costWarnings") or None,
            },
            "rounds": rounds,
            "note": "Open affixes add nothing the build values; use them for resistances, attributes or other needs.",
        }

    def _base_for_level(self, base: str, char_level: int) -> str | None:
        """The highest-level base of the same class and defence type wearable at a level."""
        _, current = self.gamedata.base_by_name(base)
        base = current["name"]

        def defences(properties: dict[str, Any]) -> set[str]:
            return {key for key in ("armour", "evasion", "energy_shield", "ward") if properties.get(key)}

        kind = defences(current.get("properties") or {})
        runeforged = base.startswith("Runeforged")
        options = [
            b
            for b in self.bases_for_class(current.get("item_class") or "", max_level=char_level)
            if defences(b["properties"]) == kind and (b.get("dropLevel") or 0) <= char_level
            # Runeforged bases are made from other bases rather than found, so they are only
            # suggested when the final item is one.
            and b["name"].startswith("Runeforged") == runeforged
        ]
        options.sort(key=lambda b: b["name"] == base)
        return next((b["name"] for b in reversed(options) if self._base_level(b["name"], b) <= char_level), None)

    def progression(
        self,
        slot: str,
        base: str | None = None,
        stages: list[int] | None = None,
        metrics: list[str] | None = None,
        weights: dict[str, float] | None = None,
        roll: float = 0.5,
        uniques_per_stage: int = 3,
        carry_over: bool = True,
    ) -> dict[str, Any]:
        """The best wearable rare and uniques for a slot at each stage."""
        from .bridge import PobBridge
        from .plan_check import preset_for_level
        from .service import Session

        metrics = metrics or DEFAULT_METRICS
        slot = self._resolve_slot(slot)
        weights = weights or {metrics[0]: 1.0, "TotalEHP": 1.0}
        base = base or self._equipped_base(slot)
        _, base_data = self.gamedata.base_by_name(base)
        can_be_rare = base_data.get("domain") != "flask"
        presets, boundaries = self._enemy_presets
        report = []
        with PobBridge(pob_dir=self.session.bridge.pob_dir) as bridge:
            staged = Session(bridge=bridge, persist=False)
            staged.call("load_xml", xml=self.session.build_xml(), name="Item progression")
            library = ItemLibrary(staged, self.gamedata, self.ladder)
            for level in stages or DEFAULT_STAGES:
                preset = preset_for_level(level, boundaries)
                enemy = staged.call("item_stage_enemy", config=presets[preset])
                stage_base = self._base_for_level(base, level)
                rare = None
                warning = None
                if not can_be_rare:
                    warning = f"{base} cannot be rare."
                elif not stage_base:
                    warning = f"No released base of the same class and defence as {base} at level {level}."
                else:
                    candidate = library.ideal_rare(
                        slot, stage_base, item_level=level, char_level=level, metrics=metrics,
                        weights=weights, roll=roll, carry_over=carry_over,
                    )
                    rare = {
                        "base": stage_base,
                        "modifiers": [f"{m['tier']} {' / '.join(m['lines'])}" for m in candidate["modifiers"]],
                        "levelRequirement": candidate["levelRequirement"],
                        "carryOver": candidate["carryOver"],
                        "displaced": candidate["displaced"],
                        "skillsLost": candidate["skillsLost"],
                        "warning": candidate["warning"],
                        "versusEquipped": {
                            k: round(v["percent"], 2) if v.get("percent") is not None else v.get("delta")
                            for k, v in (candidate["versusEquipped"]["summary"] or {}).items()
                        },
                    }
                uniques = library.rank_uniques(
                    slot, max_level=level, metrics=metrics, weights=weights, roll=roll,
                    limit=uniques_per_stage, carry_over=carry_over,
                )
                report.append(
                    {
                        "characterLevel": level,
                        "where": self.ladder.where(level)["label"],
                        "enemy": {**enemy, "preset": preset},
                        "triggerWarning": uniques.get("triggerWarning"),
                        "rare": rare,
                        "warning": warning,
                        "unrankedSkillLost": uniques["unrankedSkillLost"],
                        "topUniques": [
                            {
                                "name": u["name"],
                                "levelRequirement": u["levelRequirement"],
                                "score": u["score"],
                                "carryOver": u["carryOver"],
                                "displaced": u["displaced"],
                                "skillsLost": u["skillsLost"],
                                "restrictedSource": u["availability"]["restrictedSource"],
                                "unsupportedLines": u["unsupportedLines"] or None,
                            }
                            for u in uniques["results"]
                        ],
                    }
                )
        return {
            "slot": slot,
            "finalBase": base,
            "roll": roll,
            "carryOver": carry_over,
            "stages": report,
            "assumptions": ASSUMPTIONS,
        }
