"""Calculate the build plan's stages in an isolated PoB process."""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from collections import OrderedDict
from contextlib import ExitStack
from copy import deepcopy
from hashlib import sha256

from . import build_plan, mechanics, sustain
from .bridge import BridgeError, PobBridge
from .build_plan import BuildPlan, Row
from .companion.content import Content
from .gamedata import GameData
from .library import WAYSTONE_TIER_OFFSET, AreaLadder
from .service import Session

DAMAGE_TYPES = ("Physical", "Fire", "Cold", "Lightning", "Chaos")
RESIST_TYPES = DAMAGE_TYPES[1:]
ELEMENTS = RESIST_TYPES[:3]
# Flat contributions from an ordinary campaign equipment set. These are modeled
# inputs, not item-drop or character data. Interpolate between checkpoints.
_GEARED_POOLS = (
    (1, 0, 0, 20),
    (15, 75, 60, 160),
    (30, 150, 150, 320),
    (45, 245, 260, 500),
    (65, 360, 450, 800),
)
_GEAR_STATS = ("life", "energy_shield", "evasion")
PENALTY_SOURCE = "PoB PoE2 src/Modules/ConfigOptions.lua (resistancePenalty) and CalcSetup.lua."
HIT_SOURCE = "PoB's generic enemy damage placeholders at the preset area level. Estimates per damage type."
ASSUMPTIONS = [
    "Character level stands in for campaign progress. Campaign presets use the last area level of each chapter.",
    "Base gem levels follow PoB's requirements up to the natural maximum. Support drop tiers use area level as a proxy.",
    "Auto gear uses the selected set if it has at least two equipped armour, jewellery or weapon slots.",
    "With zero or one equipped item, PoB Custom Modifiers add estimated flat Life, Energy Shield and Evasion, "
    "interpolated up to level 65, and enough elemental resistance to reach each cap after the penalty.",
    "Attribute gaps are listed as gear needs. Damage and Mana estimates assume the attributes can be supplied.",
    "Quest bonuses before their area level are disabled. Item requirements are not checked.",
    "Tree titles containing 'full planned tree' or '[defer-ci-eb]' defer Chaos Inoculation and Eldritch Battery "
    "when a later playable tree contains them at level 65 or higher.",
    "If PoB selects a skill outside the plan, the check uses the plan's main gem when one is marked for that level.",
    "Ember Fusillade DPS uses repeated full volleys and assumes every Ember hits. Other skills use CombinedDPS.",
    "Mana reports nonstop casting and, where available, the volley cycle. The verdict uses the volley cycle "
    "for Ember Fusillade. Running out in under eight seconds at the modeled pace is danger.",
    "DPS and EHP changes include differences in the enemy preset at chapter boundaries.",
]
# Raw stage results are independent of the levels requested alongside them.
_cache: OrderedDict[tuple, Row] = OrderedDict()
_CACHE_LIMIT = 128


def _presets(session: Session) -> tuple[dict[str, Row], list[tuple[int, str]]]:
    options = session.call("config_list", query="resistancePenalty")["options"]
    choices = {choice["label"].split(" (", 1)[0]: choice["value"]
               for option in options if option["var"] == "resistancePenalty" for choice in option["choices"]}
    ladder = AreaLadder.from_pob(session.bridge.pob_dir)
    area_levels = {area.key: area.level for area in ladder.campaign}
    chapters = {act["act"]: act["areaLevels"][1] for act in ladder.acts() if act["act"] <= 4}
    content = Content()
    for act in content.acts:
        if not isinstance(act["act"], int) or act["act"] > 6:
            continue  # the 0.5 interludes' notes (numbered 7): their brackets are set below
        levels = [zone.get("areaLevel") or area_levels.get(key) for key, (owner, zone) in content.zones.items()
                  if owner is act and key != act["town"]]
        companion_max = max(filter(None, levels), default=None)
        if companion_max is not None:
            chapters[act["act"]] = companion_max
    # In 0.5 all three interludes scale with progress. WorldAreas lists only
    # unscaled levels. The resistance brackets end at area levels 59 and 64.
    chapters.update({5: 59, 6: 64})
    presets = {}
    boundaries = []
    for act, area_level in sorted(chapters.items()):
        label = f"Act {act}"
        name = f"act{act}-boss" if act <= 4 else ("interlude-early-boss" if act == 5 else "interlude-late-boss")
        if label not in choices:
            raise BridgeError(f"PoB has no resistance penalty setting for {label}.")
        presets[name] = {"enemyLevel": area_level, "enemyIsBoss": "Boss", "resistancePenalty": choices[label]}
        boundaries.append((area_level, name))
    if "Endgame" not in choices:
        raise BridgeError("PoB has no Endgame resistance penalty setting.")
    for tier in (1, 5):
        presets[f"maps-t{tier}"] = {"enemyLevel": WAYSTONE_TIER_OFFSET + tier, "enemyIsBoss": "None",
                                   "resistancePenalty": choices["Endgame"]}
    return presets, sorted(boundaries)


def preset_for_level(level: int, boundaries: list[tuple[int, str]]) -> str:
    return next((name for last, name in boundaries if level <= last), "maps-t1")


def _default_levels(plan: BuildPlan) -> list[int]:
    if authored := {level for variants in plan.variant_levels.values() for level, _ in variants}:
        return sorted(authored)
    milestones = {1, *range(10, build_plan.MAX_LEVEL + 1, 10)}
    for row in [*plan.skills, *plan.supports, *plan.uniques]:
        start, end = row["level_interval"]
        milestones.update(level for level in (start, end + 1) if level <= build_plan.MAX_LEVEL)
    return sorted(milestones)


def _campaign_gear(level: int) -> dict[str, int]:
    for lower, upper in zip(_GEARED_POOLS, _GEARED_POOLS[1:]):
        if level <= upper[0]:
            fraction = (level - lower[0]) / (upper[0] - lower[0])
            values = (round(low + (high - low) * fraction) for low, high in zip(lower[1:], upper[1:], strict=True))
            return dict(zip(_GEAR_STATS, values, strict=True))
    return dict(zip(_GEAR_STATS, _GEARED_POOLS[-1][1:], strict=True))


def _stage_xml(source: ET.Element, plan: BuildPlan, level: int) -> tuple[str, list[str]]:
    root = deepcopy(source)
    build = root.find("Build")
    if build is None:
        raise ValueError("The PoB build has no Build section.")
    build.set("level", str(level))
    for kind, (section, _, attr) in build_plan._VARIANT_SECTIONS.items():
        variants = plan.variant_levels.get(kind)
        if variants:
            element = root.find(section)
            assert element is not None
            active = next((entry_id for start, entry_id in reversed(variants) if start <= level), variants[0][1])
            element.set(attr, active)

    deferred: dict[int, str] = {}
    trees = root.find("Tree")
    if trees is not None:
        active_spec = trees.get("activeSpec", "1")
        spec = trees.findall("Spec")[int(active_spec) - 1]
        deferred = plan.deferred_keystones.get(active_spec, {})
        if deferred or not plan.variant_levels.get("tree"):
            nodes = spec.get("nodes", "").split(",")
            if deferred:
                selected = set(nodes) - {str(node) for node in deferred}
            else:
                selected = {str(row["pob_id"]) for row in plan.passives
                            if row["level_interval"][0] <= level <= row["level_interval"][1]}
                selected.update(str(node) for node in plan.tree_roots)
            spec.set("nodes", ",".join(node for node in nodes if node in selected))
            for weapon_set in ("WeaponSet1", "WeaponSet2"):
                mode = spec.find(weapon_set)
                if mode is not None:
                    mode.set("nodes", ",".join(node for node in mode.get("nodes", "").split(",") if node in selected))
    return build_plan._selected_variant_xml(root), sorted(deferred.values())


def _support_requirements() -> tuple[dict[str, int | None], dict[str, int]]:
    try:
        bases = {key.casefold(): row for key, row in GameData().bases.items()}
    except FileNotFoundError:
        bases = {}
    tiers = {str(tier): build_plan._support_drop_level(tier, bases) for tier in build_plan._SUPPORT_DROP_LEVELS}
    lineage = {key: row["drop_level"] for key, row in bases.items()
               if "supportgem" in key and row.get("drop_level")}
    return tiers, lineage


def _number(value: object) -> float | None:
    if isinstance(value, (int, float)) and math.isfinite(value):
        return value
    return None


def _stage_result(raw: Row, level: int, preset: str, gear: dict[str, int] | None,
                  deferred: list[str]) -> Row:
    summary = raw["summary"]
    defence, extras = summary["defence"], raw["extras"]
    life, es, mana = (defence.get(key, 0) for key in ("Life", "EnergyShield", "Mana"))
    immunity = bool(extras.get("ChaosInoculation"))
    resist = {kind: {"value": defence.get(kind + "Resist"), "shortfall": extras.get("Missing" + kind + "Resist")}
              for kind in RESIST_TYPES}
    if immunity:
        resist["Chaos"].update(immune=True, shortfall=0)
    max_hit = {kind: defence.get(kind + "MaximumHitTaken") for kind in DAMAGE_TYPES}
    if immunity:
        max_hit["Chaos"] = "immune"
    expected = raw["estimatedHit"]
    spirit = {"available": defence.get("Spirit", 0), "reserved": extras.get("SpiritReserved", 0)}
    main = summary.get("mainSkill") or {}
    trigger_warning = main.get("triggerWarning")
    mana_sustain = None if trigger_warning else sustain.resource_report(raw["mana"], "Mana")
    combined_dps = _number(summary["offence"].get("CombinedDPS"))
    dps = combined_dps
    model = None
    volley_sustain = None
    if raw.get("mechanics") and not trigger_warning:
        calculated = mechanics.analyze_main_skill(raw["mechanics"])
        if model := calculated["model"]:
            dps = calculated["sustainedDps"]["fullVolleys"]
            if cost := calculated.get("manaCost"):
                volley_sustain = sustain.resource_report(
                    {**raw["mana"], "ManaPerSecondCost": cost["perSecondOverFullVolleyCycle"], "Speed": 0}, "Mana")

    warnings = [trigger_warning] if trigger_warning else []
    dangers = []
    if trigger_warning:
        dps = None
    if blocked := raw.get("mainSkillBlocked"):
        main = {"name": raw["plannedSkill"]}
        dangers.append(f"{main['name']} {blocked}.")
        dps = combined_dps = None
        mana_sustain = None
    min_es = max(300, 12 * level)
    if immunity and es < min_es:
        target = dangers if es <= 0 else warnings
        target.append(f"Chaos Inoculation with {es:g} ES. Suggested minimum {min_es} at this level.")
    low_hits = [kind.lower() for kind, hit in max_hit.items()
                if _number(hit) is not None and hit < expected.get(kind, 0)]
    if low_hits:
        dangers.append(f"Estimated enemy hit exceeds {', '.join(low_hits)} max hit.")
    if raw["eldritchBattery"] and es <= 0:
        warnings.append("Eldritch Battery leaves no Energy Shield.")
    mom = max(extras.get("sharedMindOverMatter", 0) + extras.get(kind + "MindOverMatter", 0)
              for kind in DAMAGE_TYPES)
    if mom and extras.get("ManaUnreserved", mana) < max(2 * level, life * mom / 100):
        warnings.append("Low unreserved Mana for damage taken from Mana before Life.")
    if spirit["reserved"] > spirit["available"]:
        dangers.append(f"Spirit over budget by {spirit['reserved'] - spirit['available']:g}.")
    casting = volley_sustain or mana_sustain
    if casting and casting.get("cannotAffordOneCast"):
        dangers.append("Insufficient Mana for one cast.")
    elif casting and not casting["sustainable"]:
        seconds = casting["secondsOfNonstopCasting"]
        target = dangers if seconds < 8 else warnings
        pace = "full volleys" if volley_sustain else "nonstop casting"
        target.append(f"Mana runs out after {seconds:g}s of {pace}.")
    baseline = raw["baselineApplied"]
    needs = {
        "attributes": raw["attributeNeeds"] or {},
        "main_skill_attributes": raw["mainAttributeNeeds"] or {},
        "elemental_resistances": {kind: short for kind, short in raw["resistancesNeeded"].items() if short > 0},
    }
    verdict = "danger" if dangers else "warn" if warnings else "ok"
    return {
        "level": level, "preset": preset, "main_skill": main and main["name"],
        "gem_level": main["level"] if main and not blocked else None,
        "main_skill_usable": bool(main and not blocked and not needs["main_skill_attributes"]),
        "combined_dps": combined_dps, "dps": dps, "dps_model": model, "ehp": defence.get("TotalEHP"),
        "life": life, "energy_shield": es, "mana": mana, "evasion": defence.get("Evasion", 0),
        "gear": {"mode": "baseline" if baseline else "items" if raw["equippedItems"] else "none",
                 "equipped_items": raw["equippedItems"], "flat_stats": gear if baseline else None,
                 "elemental_resistances_assumed": baseline},
        "gear_needs": needs, "deferred_keystones": deferred,
        "resistances": resist, "max_hit": max_hit, "estimated_hit": expected,
        "mana_sustain": mana_sustain, "volley_mana_sustain": volley_sustain, "spirit": spirit,
        "verdict": verdict, "reasons": dangers + warnings, "danger_reasons": dangers,
    }


def _comparison(stage: Row, previous: Row | None) -> Row:
    result = {**stage, "reasons": list(stage["reasons"])}
    if previous is None:
        return result
    for metric, label in (("dps", "DPS"), ("ehp", "EHP")):
        before, after = (_number(row[metric]) for row in (previous, stage))
        if before and after is not None:
            change = result[f"{metric}_change_pct"] = round(100 * (after - before) / before, 1)
            if change < 0:
                result["reasons"].append(f"{label} dropped {abs(change):g}% from stage {previous['level']}.")
                if result["verdict"] == "ok":
                    result["verdict"] = "warn"
    return result


def check(session: Session, levels: list[int] | None = None, preset: str | None = None, *,
          gear: str = "auto", xml: str | None = None, plan: BuildPlan | None = None) -> Row:
    if gear not in ("auto", "none"):
        raise ValueError("Gear mode must be 'auto' or 'none'.")
    if levels is not None and any(type(level) is not int or not 1 <= level <= build_plan.MAX_LEVEL for level in levels):
        raise ValueError("Stage levels must be integers from 1 through 100.")
    presets, boundaries = _presets(session)
    if preset is not None and preset not in presets:
        raise ValueError(f"Unknown preset {preset!r}. Choose from {', '.join(presets)}.")
    xml = xml if xml is not None else session.build_xml()
    plan = plan if plan is not None else build_plan.from_session(session, xml=xml)
    defaults = _default_levels(plan)
    selected = defaults if levels is None else sorted(set(levels))
    sequence = sorted(set(defaults) | set(selected))
    source = ET.fromstring(xml)
    support, lineage = _support_requirements()
    pob_dir = session.bridge.pob_dir
    config_file = pob_dir / "src" / "Modules" / "ConfigOptions.lua"
    installation = (pob_dir, config_file.stat().st_mtime_ns)
    requirements = (tuple(support.items()), tuple(sorted(lineage.items())))

    with ExitStack() as stack:
        bridge = None

        def evaluate(level: int) -> Row:
            nonlocal bridge
            name = preset or preset_for_level(level, boundaries)
            config = presets[name]
            staged_xml, deferred = _stage_xml(source, plan, level)
            baseline = _campaign_gear(level) if gear == "auto" else None
            active_skills = [row for row in plan.skills if row["level_interval"][0] <= level <= row["level_interval"][1]]
            main_id = next((row["id"].casefold() for row in active_skills if row.get("main")), None)
            skill_ids = tuple(row["id"].casefold() for row in active_skills) if main_id else ()
            key = (installation, requirements, sha256(staged_xml.encode()).digest(), name, tuple(config.items()),
                   main_id, skill_ids, gear, tuple(deferred))
            if key in _cache:
                _cache.move_to_end(key)
                return _cache[key]
            if bridge is None:
                bridge = stack.enter_context(PobBridge(pob_dir=pob_dir))
            raw = bridge.call("plan_stage", xml=staged_xml, config=config, supportDropLevels=support,
                              lineageDropLevels=lineage, mainGemId=main_id, plannedGemIds=skill_ids,
                              name="Build plan check", gear=baseline)
            stage = _stage_result(raw, level, name, baseline, deferred)
            _cache[key] = stage
            if len(_cache) > _CACHE_LIMIT:
                _cache.popitem(last=False)
            return stage

        preceding = dict(zip(sequence[1:], sequence))
        stages = [_comparison(evaluate(level), evaluate(preceding[level]) if level in preceding else None)
                  for level in selected]

    return {"name": plan.name, "stages": stages, "presets": presets, "resistance_penalty_source": PENALTY_SOURCE,
            "estimated_hit_source": HIT_SOURCE, "assumptions": ASSUMPTIONS,
            "campaign_gear_table": [{"level": row[0], **dict(zip(_GEAR_STATS, row[1:], strict=True))}
                                    for row in _GEARED_POOLS]}


def _gear_note(stage: Row) -> str:
    needs = stage["gear_needs"]
    attrs = ", ".join(f"+{extra} {attr}" for attr, extra in sorted(needs["attributes"].items()))
    parts = [f"{attrs} by {stage['level']}"] if attrs else []
    if needs["elemental_resistances"] and not stage["gear"]["elemental_resistances_assumed"]:
        parts.append("elemental resists to cap")
    return " · ".join(parts)


def export(session: Session, name: str | None = None, *, write: bool = True, gear: str = "auto") -> Row:
    xml = session.build_xml()
    plan = build_plan.from_session(session, xml=xml)
    compact = []
    if write:
        for stage in check(session, gear=gear, xml=xml, plan=plan)["stages"]:
            weakest = max(ELEMENTS, key=lambda kind: stage["resistances"][kind]["shortfall"] or 0)
            compact.append({
                "level": stage["level"], "verdict": stage["verdict"],
                "resist": weakest.lower(), "shortfall": stage["resistances"][weakest]["shortfall"],
                # Every element's shortfall, for checks that care about one (the companion's boss prep).
                "resists": {kind.lower(): stage["resistances"][kind]["shortfall"] or 0 for kind in ELEMENTS},
                "dpsChangePct": stage.get("dps_change_pct"), "reasons": stage["reasons"],
                "gearMode": stage["gear"]["mode"], "gearNeeds": _gear_note(stage),
                "danger": next(iter(stage["danger_reasons"]), None),
            })
    return build_plan.export(plan, name, write=write, checks=compact)
