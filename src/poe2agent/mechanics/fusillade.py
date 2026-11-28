"""Ember Fusillade and other skills that accumulate projectiles and release them together.

Game rules, from the skill's stats and description:
- Each cast conjures one Ember, up to a maximum. Modifiers to the number of projectiles
  raise that maximum instead of adding projectiles.
- Embers hover for the skill duration. Recasting resets the duration for every active Ember,
  so the volley is released only once you stop casting for a full duration.
- On release, Embers launch one after another with a fixed delay between them.
- Each Ember deals more damage for every Ember fired before it in the same Fusillade
  ("ember_fusillade_damage_+%_final_per_ember_fired", 5% base, raised by gem quality).

Wildshards supports (Wildshards I and II, Sione's Temper) give each cast a chance to "fire 8
additional Projectiles in a circle". On Ember Fusillade a proc conjures the extra Embers at once,
so a volley fills in fewer casts. The game data gives the proc chance; it does not say how the
extra Embers interact with the cap, so the model assumes a proc adds `shard_extra_embers` Embers
(8 by default) on top of the cast's own Ember, capped at the maximum. Sione's Temper gains one
Wildshard per cast, its chance is per Wildshard, and all Wildshards are lost when it procs.

Path of Building treats each cast as an immediate hit, so its DPS is hit damage times
cast rate. This model replaces that with the build-and-release cycle.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any

MAX_STAT = "blazing_cluster_maximum_number_of_projectiles_allowed"
BONUS_STAT = "ember_fusillade_damage_+%_final_per_ember_fired"
DELAY_STAT = "blazing_cluster_delay_between_projectiles_ms"
SHARD_STAT = "spell_skill_%_chance_to_fire_8_additional_projectiles_in_nova"
SHARD_STACK_STAT = "spell_skill_%_chance_to_fire_8_additional_projectiles_in_nova_per_wildshard_stack"
SHARD_GAIN_STAT = "gain_X_wildshard_stacks_on_cast"

DESCRIPTION = (
    "Accumulate-and-release projectile skills (Ember Fusillade and its variants): volley damage with "
    "per-ember scaling, time to build a full volley from zero, and sustained DPS of the cast-then-wait cycle."
)


@dataclass
class FusilladeInputs:
    average_hit: float
    """Damage of one Ember before the per-ember bonus (PoB's AverageDamage for the skill)."""
    cast_time: float
    """Seconds per cast (1 / PoB's cast rate)."""
    duration: float
    """Seconds Embers hover after the last cast before the volley releases."""
    max_embers: int
    bonus_per_ember_pct: float
    """Percent more damage for each Ember fired earlier in the same volley."""
    delay_between_embers: float = 0.1
    embers_per_cast: int = 1
    shard_chance_pct: float = 0.0
    """Wildshards proc chance per cast, or per Wildshard stack when shard_stacking is set."""
    shard_extra_embers: int = 8
    """Extra Embers a proc conjures on top of the cast's own Embers (capped at max_embers)."""
    shard_stacking: bool = False
    """Sione's Temper: chance grows by shard_chance_pct per cast and resets when it procs."""
    shard_stacks_per_cast: int = 1
    mana_cost: float = 0.0
    """Mana per cast, for the cost of the volley cycle."""


def _stat_set(skill: dict[str, Any]) -> dict[str, Any] | None:
    for stat_set in skill.get("statSets") or []:
        if MAX_STAT in (stat_set.get("stats") or {}):
            return stat_set
    return None


def applies(skill: dict[str, Any]) -> bool:
    return _stat_set(skill) is not None


def inputs_from_skill(skill: dict[str, Any], overrides: dict[str, Any]) -> tuple[FusilladeInputs, list[str]]:
    stat_set = _stat_set(skill) or {}
    stats = stat_set.get("stats") or {}
    constants = stat_set.get("constantStats") or {}
    output = skill.get("output") or {}
    notes: list[str] = []

    base_max = int(stats.get(MAX_STAT) or 0)
    extra = max(0, int(round(float(output.get("ProjectileCount") or 1))) - 1)
    if extra:
        notes.append(f"{extra} additional projectile(s) from the build raise the Ember cap from {base_max} to {base_max + extra}.")

    bonus = float(constants.get(BONUS_STAT) or 0)
    quality = float(skill.get("quality") or 0)
    for entry in skill.get("qualityStats") or []:
        if isinstance(entry, list) and len(entry) >= 2 and entry[0] == BONUS_STAT:
            bonus += float(entry[1]) * quality

    speed = float(output.get("Speed") or 0)
    if speed <= 0:
        raise ValueError("PoB reports no cast rate for the main skill, so the volley cycle cannot be timed.")
    duration = float(output.get("Duration") or (skill.get("skillData") or {}).get("duration") or 0)
    average = float(output.get("AverageDamage") or output.get("AverageHit") or 0)

    inputs = FusilladeInputs(
        average_hit=average,
        cast_time=1.0 / speed,
        duration=duration,
        max_embers=base_max + extra,
        bonus_per_ember_pct=bonus,
        delay_between_embers=float(constants.get(DELAY_STAT) or 100) / 1000.0,
        mana_cost=float((skill.get("resource") or {}).get("ManaCost") or 0),
    )
    for support in skill.get("supports") or []:
        support_stats = support.get("constantStats") or {}
        if SHARD_STACK_STAT in support_stats:
            inputs.shard_chance_pct = float(support_stats[SHARD_STACK_STAT])
            inputs.shard_stacking = True
            inputs.shard_stacks_per_cast = int(support_stats.get(SHARD_GAIN_STAT) or 1)
            notes.append(
                f"{support.get('name')}: {inputs.shard_chance_pct:g}% chance per Wildshard to add Embers; "
                f"gains {inputs.shard_stacks_per_cast} Wildshard per cast and loses all of them on a proc."
            )
        elif SHARD_STAT in support_stats:
            inputs.shard_chance_pct = float(support_stats[SHARD_STAT])
            notes.append(f"{support.get('name')}: {inputs.shard_chance_pct:g}% chance per cast to add Embers.")
    for field_name in asdict(inputs):
        if field_name in overrides:
            current = getattr(inputs, field_name)
            value = overrides[field_name]
            if isinstance(current, bool):
                value = value if isinstance(value, bool) else str(value).lower() in ("1", "true", "yes")
            setattr(inputs, field_name, type(current)(value))
            notes.append(f"{field_name} overridden to {overrides[field_name]}.")
    return inputs, notes


def volley_damage(inputs: FusilladeInputs, embers: int) -> tuple[float, list[float]]:
    multipliers = [1 + inputs.bonus_per_ember_pct * k / 100 for k in range(embers)]
    return inputs.average_hit * sum(multipliers), multipliers


def shard_chance(inputs: FusilladeInputs, stacks: int) -> float:
    """Probability that a cast procs Wildshards, given the stacks held after gaining this cast's."""
    if inputs.shard_chance_pct <= 0:
        return 0.0
    pct = inputs.shard_chance_pct * stacks if inputs.shard_stacking else inputs.shard_chance_pct
    return min(1.0, max(0.0, pct / 100.0))


def fill_distribution(inputs: FusilladeInputs, target: int) -> dict[str, Any]:
    """Cast until at least `target` Embers hover, then stop.

    Returns the probability of needing each number of casts and of ending with each Ember count
    (a proc can overshoot the target, up to the cap). Exact dynamic programming over
    (Embers, Wildshard stacks); every cast adds at least one Ember, so it ends within `target` casts.
    """
    cap = inputs.max_embers
    target = max(1, min(target, cap))
    per_cast = max(1, inputs.embers_per_cast)
    states: dict[tuple[int, int], float] = {(0, 0): 1.0}
    casts_needed: dict[int, float] = {}
    final_embers: dict[int, float] = {}
    cast = 0
    while states:
        cast += 1
        following: dict[tuple[int, int], float] = {}
        for (embers, stacks), probability in states.items():
            held = stacks + inputs.shard_stacks_per_cast if inputs.shard_stacking else 0
            chance = shard_chance(inputs, held)
            outcomes = [(min(cap, embers + per_cast), held, 1.0 - chance)]
            if chance > 0:
                outcomes.append((min(cap, embers + per_cast + inputs.shard_extra_embers), 0, chance))
            for new_embers, new_stacks, weight in outcomes:
                if weight <= 0:
                    continue
                mass = probability * weight
                if new_embers >= target:
                    casts_needed[cast] = casts_needed.get(cast, 0.0) + mass
                    final_embers[new_embers] = final_embers.get(new_embers, 0.0) + mass
                else:
                    key = (new_embers, new_stacks)
                    following[key] = following.get(key, 0.0) + mass
        states = following
    return {"casts": casts_needed, "embers": final_embers}


def _percentile(distribution: dict[int, float], fraction: float) -> int:
    running = 0.0
    for value in sorted(distribution):
        running += distribution[value]
        if running >= fraction - 1e-12:
            return value
    return max(distribution)


def cycle_seconds(inputs: FusilladeInputs, embers: int) -> float:
    """From the first cast of a volley until it releases: the casts, then one full hover duration."""
    casts = math.ceil(embers / max(1, inputs.embers_per_cast))
    return casts * inputs.cast_time + inputs.duration


def analyze(inputs: FusilladeInputs, notes: list[str] | None = None) -> dict[str, Any]:
    notes = list(notes or [])
    chaining = inputs.cast_time < inputs.duration
    reachable = inputs.max_embers if chaining else min(inputs.max_embers, inputs.embers_per_cast)
    if not chaining:
        notes.append(
            "Each cast takes longer than the hover duration, so Embers release between casts and volleys never grow."
        )

    shards = inputs.shard_chance_pct > 0
    if not chaining and shards:
        # A proc still conjures several Embers in one cast, even when they release between casts.
        reachable = min(inputs.max_embers, inputs.embers_per_cast)

    table = []
    fills = {}
    expected_casts = 0.0
    for embers in range(1, reachable + 1):
        if shards:
            fill = fill_distribution(inputs, embers)
            fills[embers] = fill
            expected_casts = sum(k * p for k, p in fill["casts"].items())
            damage = sum(p * volley_damage(inputs, count)[0] for count, p in fill["embers"].items())
            # Renewal-reward: long-run DPS is expected damage per cycle over expected cycle length.
            seconds = expected_casts * inputs.cast_time + inputs.duration
        else:
            damage, _ = volley_damage(inputs, embers)
            seconds = cycle_seconds(inputs, embers)
        row = {
            "embers": embers,
            "volleyDamage": round(damage, 1),
            "cycleSeconds": round(seconds, 3),
            "sustainedDps": round(damage / seconds, 1),
        }
        if shards:
            row["expectedCasts"] = round(expected_casts, 3)
        table.append(row)
    best = max(table, key=lambda row: row["sustainedDps"])
    full = table[-1]
    damage, multipliers = volley_damage(inputs, reachable)
    naive = inputs.average_hit / inputs.cast_time
    release = cycle_seconds(inputs, reachable)
    plain_casts = math.ceil(reachable / max(1, inputs.embers_per_cast))

    wildshards = None
    if shards:
        fill = fills[reachable]
        expected_casts = sum(k * p for k, p in fill["casts"].items())
        expected_release = expected_casts * inputs.cast_time + inputs.duration
        cumulative, by_casts = 0.0, []
        for k in sorted(fill["casts"]):
            cumulative += fill["casts"][k]
            by_casts.append({"casts": k, "probability": round(fill["casts"][k], 4), "cumulative": round(cumulative, 4)})
        wildshards = {
            "chancePct": inputs.shard_chance_pct,
            "perStack": inputs.shard_stacking,
            "extraEmbersPerProc": inputs.shard_extra_embers,
            "castsToFullVolley": {
                "withoutProcs": plain_casts,
                "expected": round(expected_casts, 3),
                "median": _percentile(fill["casts"], 0.5),
                "p90": _percentile(fill["casts"], 0.9),
                "fewest": min(fill["casts"]),
            },
            "secondsFromZeroToRelease": {
                "withoutProcs": round(release, 3),
                "expected": round(expected_release, 3),
                "median": round(_percentile(fill["casts"], 0.5) * inputs.cast_time + inputs.duration, 3),
                "p90": round(_percentile(fill["casts"], 0.9) * inputs.cast_time + inputs.duration, 3),
            },
            "castsDistribution": by_casts,
        }
        release = expected_release

    result = {
        "model": "accumulate-and-release volley (Ember Fusillade)",
        "inputs": asdict(inputs),
        "fullVolley": {
            "embers": reachable,
            "castsNeeded": plain_casts,
            "damage": round(damage, 1),
            "perEmberMultipliers": [round(m, 3) for m in multipliers],
            "secondsFromZeroToRelease": round(release, 3),
            "secondsUntilLastEmberLaunches": round(release + (reachable - 1) * inputs.delay_between_embers, 3),
        },
        "sustainedDps": {
            "fullVolleys": full["sustainedDps"],
            "bestVolleySize": best["embers"],
            "bestVolleyDps": best["sustainedDps"],
        },
        "pobDps": round(naive, 1),
        "ratioToPob": round(full["sustainedDps"] / naive, 3) if naive else None,
        "byVolleySize": table,
        "assumptions": notes
        + [
            "Single target: every Ember in the volley hits the same enemy.",
            "The hover timer restarts when a cast completes, and nothing else is cast during the hover.",
            "Ember travel time is ignored; launches are staggered by the delay between Embers.",
            "Hit damage only. Ignite and other damage over time from Embers are not included.",
            "Lightning Infusion (beams that chain) is not modelled.",
        ],
    }
    if inputs.mana_cost > 0:
        casts_per_cycle = expected_casts if shards else plain_casts
        result["manaCost"] = {
            "perCast": round(inputs.mana_cost, 1),
            "perSecondWhileCasting": round(inputs.mana_cost / inputs.cast_time, 1),
            "perSecondOverFullVolleyCycle": round(inputs.mana_cost * casts_per_cycle / release, 1),
            "note": "PoB's ManaPerSecondCost assumes casting nonstop; the volley cycle includes the hover wait.",
        }
    if wildshards:
        result["wildshards"] = wildshards
        result["fullVolley"]["secondsFromZeroToReleaseIsExpected"] = True
        result["assumptions"] += [
            f"A Wildshards proc adds {inputs.shard_extra_embers} Embers on top of the cast's own, capped at the "
            "maximum. The game data gives only the proc chance; override shard_extra_embers if testing shows otherwise.",
            "Times with Wildshards are expectations over random procs; castsDistribution gives the spread.",
            "Player reports (forum, September 2025) say Fusillades with Wildshards Embers fire in a circle rather than "
            "at the target, which would lower single-target damage. Volley damage here assumes every Ember hits.",
        ]
    return result


def analyze_skill(skill: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    inputs, notes = inputs_from_skill(skill, overrides)
    result = analyze(inputs, notes)
    result["skill"] = skill.get("name")
    return result
