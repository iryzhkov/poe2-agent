"""How long a build can keep casting its main skill: resource spend against recovery.

Path of Building reports the main skill's cost per cast and per second at its full cast rate, and
the build's regeneration, leech and recoup. It does not say whether the skill can be cast nonstop.
This module turns those numbers into a verdict per resource, and compares scenarios in which
Arcane Surge and the other buffs and conditions set on the Configuration tab are flipped, because
sustain often depends on exactly those assumptions.
"""

from __future__ import annotations

from typing import Any

# Per resource: cost per cast, cost per second, pool, and the recovery sources that count.
RESOURCES: dict[str, dict[str, Any]] = {
    "Mana": {
        "cost": "ManaCost",
        "spend": "ManaPerSecondCost",
        "pool": ("ManaCostPayablePool", "ManaUnreserved", "Mana"),
        "recovery": {
            "regeneration (net of degens)": ("NetManaRegen", "ManaRegenRecovery"),
            "leech and gain on hit": "ManaLeechGainRate",
            "recoup": "ManaRecoupRecoveryAvg",
        },
    },
    "Life": {
        "cost": "LifeCost",
        "spend": "LifePerSecondCost",
        "pool": ("LifeUnreserved", "Life"),
        "recovery": {
            "regeneration (net of degens)": ("NetLifeRegen", "LifeRegenRecovery"),
            "leech and gain on hit": "LifeLeechGainRate",
            "recoup": "LifeRecoupRecoveryAvg",
        },
    },
    "ES": {
        "cost": "ESCost",
        "spend": "ESPerSecondCost",
        "pool": ("EnergyShield",),
        "recovery": {
            "regeneration (net of degens)": ("NetEnergyShieldRegen", "EnergyShieldRegenRecovery"),
            "leech and gain on hit": "EnergyShieldLeechGainRate",
        },
    },
}

ASSUMPTIONS = [
    "Spend is the main skill cast nonstop at PoB's cast rate. Other skills, auras and triggered skills are not included.",
    "Leech and gain on hit count at their full rate, which needs the skill to be hitting.",
    "Flasks, Energy Shield recharge and other burst recovery are not counted.",
    "For skills that build up and release (Ember Fusillade), the real casting share is lower; skill_mechanics gives "
    "the cost averaged over the volley cycle.",
    "Arcane Surge and Sigil of Power stages are timed from the main skill's mana spend only, standing in the Sigil "
    "for its whole duration. 'longFight' uses the spend rate recovery can support once the pool is empty.",
]


def _number(values: dict[str, Any], key: str) -> float:
    value = values.get(key)
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _first(values: dict[str, Any], keys: str | tuple[str, ...]) -> float:
    """The first of several output keys that PoB produced; net regen is only present in some builds."""
    for key in (keys,) if isinstance(keys, str) else keys:
        if values.get(key) is not None:
            return _number(values, key)
    return 0.0


def resource_report(values: dict[str, Any], resource: str) -> dict[str, Any] | None:
    spec = RESOURCES[resource]
    cost = _number(values, spec["cost"])
    spend = _number(values, spec["spend"])
    if cost <= 0 and spend <= 0:
        return None
    pool = 0.0
    for key in spec["pool"]:
        pool = _number(values, key)
        if pool > 0:
            break
    sources = {label: round(_first(values, key), 2) for label, key in spec["recovery"].items()}
    recovery = sum(sources.values())
    net = recovery - spend
    speed = _number(values, "Speed")
    report: dict[str, Any] = {
        "costPerCast": round(cost, 2),
        "spendPerSecond": round(spend, 2),
        "recoveryPerSecond": round(recovery, 2),
        "recoverySources": sources,
        "netPerSecond": round(net, 2),
        "pool": round(pool, 1),
        "sustainable": net >= 0,
    }
    if resource == "Mana" and values.get("EnergyShieldProtectsMana"):
        report["note"] = "Energy Shield protects Mana, so the pool includes Energy Shield."
    if cost > 0 and pool < cost:
        report["cannotAffordOneCast"] = True
    if net < 0:
        seconds = pool / -net if pool > 0 else 0.0
        report["secondsOfNonstopCasting"] = round(seconds, 2)
        if speed > 0:
            report["castsBeforeEmpty"] = int(seconds * speed + (pool >= cost > 0))
        # Once empty, you can only cast as fast as recovery refills one cast's cost.
        report["sustainableUptime"] = round(max(0.0, recovery) / spend, 3) if spend else None
        if cost > 0:
            report["sustainableCastsPerSecond"] = round(max(0.0, recovery) / cost, 3)
    return report


def _margins(values: dict[str, Any]) -> dict[str, float]:
    margins = {}
    for resource in RESOURCES:
        report = resource_report(values, resource)
        if report:
            margins[resource] = report["netPerSecond"]
    return margins


def verdict(resources: dict[str, dict[str, Any]], warnings: dict[str, Any]) -> str:
    if warnings:
        return "PoB warns that the build cannot pay for a skill: " + ", ".join(sorted(warnings)) + "."
    if not resources:
        return "The main skill has no resource cost."
    short = [name for name, report in resources.items() if not report["sustainable"]]
    if not short:
        return "Sustainable: recovery covers casting the main skill nonstop."
    parts = []
    for name in short:
        report = resources[name]
        parts.append(
            f"{name} runs out after {report.get('secondsOfNonstopCasting')}s of nonstop casting "
            f"(about {report.get('castsBeforeEmpty')} casts); after that only "
            f"{round((report.get('sustainableUptime') or 0) * 100)}% casting uptime is sustainable"
        )
    return "Not sustainable: " + "; ".join(parts) + "."


def _spend_rates(mana: dict[str, Any] | None) -> dict[str, float]:
    """Mana spent per second from a full pool, and in a long fight once the pool is empty."""
    if not mana:
        return {}
    spend = mana["spendPerSecond"]
    long_fight = spend if mana["sustainable"] else min(spend, max(0.0, mana["recoveryPerSecond"]))
    return {"fromFullPool": spend, "longFight": long_fight}


def arcane_surge(raw: dict[str, Any], mana: dict[str, Any] | None, scenarios: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Uptime of the Arcane Surge support's buff from the rate at which the main skill spends mana."""
    support = raw.get("arcaneSurgeSupport")
    configured = bool(raw.get("arcaneSurgeConfigured"))
    if not support:
        if configured:
            return {
                "note": "Arcane Surge is switched on in the configuration, but the main skill has no Arcane Surge "
                "support. Check that something else grants it, or the numbers are optimistic.",
            }
        return None
    base = raw.get("base") or {}
    max_mana = _number(base, "Mana")
    threshold = max_mana * float(support.get("thresholdPctOfMaxMana") or 100) / 100
    duration = float(support.get("duration") or 10)
    result: dict[str, Any] = {
        "buffDuration": round(duration, 2),
        "manaToTrigger": round(threshold, 1),
        "configuredAsActive": configured,
    }
    rates = _spend_rates(mana)
    if not rates or threshold <= 0:
        result["note"] = "The main skill spends no mana, so the support never grants Arcane Surge."
        return result
    uptimes = {}
    for label, spend in rates.items():
        if spend <= 0:
            uptimes[label] = {"secondsToTrigger": None, "uptime": 0.0}
            continue
        trigger = threshold / spend
        uptimes[label] = {
            "secondsToTrigger": round(trigger, 2),
            # If spending during the buff keeps counting, the buff refreshes before it ends.
            "uptimeIfTrackingContinues": round(min(1.0, duration / trigger), 3),
            # If tracking restarts only after the buff ends, each cycle is trigger time plus duration.
            "uptimeIfTrackingResets": round(duration / (duration + trigger), 3),
        }
    result["uptime"] = uptimes
    flip = next((s for s in scenarios if s.get("configVar") == "buffArcaneSurge"), None)
    if flip is not None:
        on_dps_change = -flip["dpsChangePct"] if configured else flip["dpsChangePct"]
        result["dpsGainWhileActivePct"] = round(on_dps_change, 2)
        low = uptimes.get("longFight", {}).get("uptimeIfTrackingResets")
        if low is not None:
            result["longFightDpsGainPct"] = round(on_dps_change * low, 2)
    return result


def sigil_of_power(raw: dict[str, Any], mana: dict[str, Any] | None) -> dict[str, Any] | None:
    """Sigil of Power stages from mana spent while standing in it, and the time-averaged damage."""
    sigil = raw.get("sigilOfPower")
    if not sigil:
        return None
    base = raw.get("base") or {}
    max_mana = _number(base, "Mana")
    per_stage = max_mana * float(sigil.get("manaPctPerStage") or 50) / 100
    duration = float(sigil.get("duration") or 0)
    cooldown = float(sigil.get("cooldown") or 0)
    max_stages = int(sigil.get("maxStages") or 4)
    dps_by_stage = {int(row["stage"]): _number(row, "CombinedDPS") for row in sigil.get("dpsByStage") or []}
    configured = sigil.get("configuredStages")
    result: dict[str, Any] = {
        "maxStages": max_stages,
        "manaPerStage": round(per_stage, 1),
        "duration": round(duration, 2),
        "cooldown": cooldown,
        "configuredStages": configured if configured is not None else "unset (PoB uses 1)",
        "dpsByStage": {stage: round(dps, 1) for stage, dps in sorted(dps_by_stage.items())},
    }
    rates = _spend_rates(mana)
    if not rates or per_stage <= 0 or duration <= 0:
        result["note"] = "No mana spend or no duration, so stages cannot be timed."
        return result
    for label, spend in rates.items():
        if spend <= 0:
            continue
        stage_seconds = per_stage / spend
        weighted, elapsed = 0.0, 0.0
        for stage in range(max_stages + 1):
            length = stage_seconds if stage < max_stages else float("inf")
            span = max(0.0, min(length, duration - elapsed))
            weighted += span * dps_by_stage.get(stage, 0.0)
            elapsed += span
            if elapsed >= duration:
                break
        average_dps = weighted / duration
        # When the cooldown is longer than the duration, the gap runs without the Sigil.
        cycle = max(duration, cooldown)
        without = dps_by_stage.get(0, 0.0)
        cycle_dps = (average_dps * duration + without * (cycle - duration)) / cycle if cycle else average_dps
        result[label] = {
            "secondsPerStage": round(stage_seconds, 2),
            "secondsToMaxStages": round(stage_seconds * max_stages, 2),
            "averageDpsWhileInSigil": round(average_dps, 1),
            "averageDpsOverCooldownCycle": round(cycle_dps, 1),
        }
    return result


def analyze(raw: dict[str, Any]) -> dict[str, Any]:
    base = raw.get("base") or {}
    skill = raw.get("skill") or {}
    if warning := skill.get("triggerWarning"):
        return {
            "skill": skill.get("name"),
            "triggered": True,
            "costWarnings": base.get("costWarnings") or {},
            "verdict": warning,
        }
    resources = {}
    for resource in RESOURCES:
        report = resource_report(base, resource)
        if report:
            resources[resource] = report
    base_margins = _margins(base)
    base_dps = _number(base, "CombinedDPS")

    scenarios = []
    for scenario in raw.get("scenarios") or []:
        values = scenario.get("values") or {}
        margins = _margins(values)
        changes = {}
        for resource in set(base_margins) | set(margins):
            before = base_margins.get(resource, 0.0)
            after = margins.get(resource, 0.0)
            if abs(after - before) > max(0.5, abs(before) * 0.005):
                changes[resource] = {"netPerSecondBefore": round(before, 2), "netPerSecondAfter": round(after, 2)}
        dps = _number(values, "CombinedDPS")
        dps_change = (dps - base_dps) / base_dps * 100 if base_dps else 0.0
        new_warnings = sorted(set(values.get("costWarnings") or {}) - set(base.get("costWarnings") or {}))
        if changes or new_warnings or scenario.get("var") == "buffArcaneSurge":
            scenarios.append(
                {
                    "scenario": scenario.get("label"),
                    "configVar": scenario.get("var"),
                    "resourceChanges": changes,
                    "newCostWarnings": new_warnings,
                    "dpsChangePct": round(dps_change, 2),
                    "sustainable": all(m >= 0 for m in margins.values()),
                }
            )

    warnings = base.get("costWarnings") or {}
    mana_mechanics = {}
    surge = arcane_surge(raw, resources.get("Mana"), scenarios)
    if surge:
        mana_mechanics["arcaneSurge"] = surge
    sigil = sigil_of_power(raw, resources.get("Mana"))
    if sigil:
        mana_mechanics["sigilOfPower"] = sigil
    return {
        "manaMechanics": mana_mechanics,
        "skill": skill.get("name"),
        "triggered": bool(skill.get("triggered")),
        "castsPerSecond": round(skill.get("triggerRate") or _number(base, "Speed"), 3),
        "arcaneSurgeAssumed": bool(raw.get("arcaneSurgeConfigured")),
        "resources": resources,
        "costWarnings": warnings,
        "verdict": verdict(resources, warnings),
        "configSensitivity": scenarios,
        "assumptions": ASSUMPTIONS,
    }
