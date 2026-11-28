import pytest

from poe2agent.mechanics import analyze_main_skill, fusillade
from poe2agent.mechanics.fusillade import FusilladeInputs, analyze


def skill_stats(**output):
    base_output = {"AverageDamage": 100.0, "Speed": 2.5, "Duration": 1.3, "ProjectileCount": 1}
    base_output.update(output)
    return {
        "name": "Ember Fusillade",
        "quality": 20,
        "qualityStats": [[fusillade.BONUS_STAT, 0.1, [1, 2]]],
        "statSets": [
            {
                "stats": {fusillade.MAX_STAT: 10},
                "constantStats": {fusillade.BONUS_STAT: 5, fusillade.DELAY_STAT: 100},
            }
        ],
        "output": base_output,
    }


def test_volley_damage_scales_per_previous_ember():
    inputs = FusilladeInputs(average_hit=100, cast_time=0.4, duration=1.3, max_embers=4, bonus_per_ember_pct=5)
    result = analyze(inputs)
    # 100 * (1 + 1.05 + 1.10 + 1.15)
    assert result["fullVolley"]["damage"] == pytest.approx(430.0)
    assert result["fullVolley"]["perEmberMultipliers"] == [1.0, 1.05, 1.1, 1.15]


def test_timing_from_zero():
    inputs = FusilladeInputs(average_hit=100, cast_time=0.4, duration=1.3, max_embers=10, bonus_per_ember_pct=5)
    volley = analyze(inputs)["fullVolley"]
    assert volley["castsNeeded"] == 10
    assert volley["secondsFromZeroToRelease"] == pytest.approx(10 * 0.4 + 1.3)
    assert volley["secondsUntilLastEmberLaunches"] == pytest.approx(10 * 0.4 + 1.3 + 9 * 0.1)


def test_slow_casts_cannot_build_a_volley():
    inputs = FusilladeInputs(average_hit=100, cast_time=2.0, duration=1.3, max_embers=10, bonus_per_ember_pct=5)
    result = analyze(inputs)
    assert result["fullVolley"]["embers"] == 1
    assert any("never grow" in note for note in result["assumptions"])


def test_inputs_read_from_pob_skill_stats():
    inputs, _ = fusillade.inputs_from_skill(skill_stats(ProjectileCount=3), {})
    assert inputs.max_embers == 12  # two extra projectiles become two extra Embers
    assert inputs.bonus_per_ember_pct == pytest.approx(7.0)  # 5 base + 20 quality * 0.1
    assert inputs.cast_time == pytest.approx(0.4)
    assert inputs.delay_between_embers == pytest.approx(0.1)


def test_overrides_win():
    result = analyze_main_skill(skill_stats(), {"max_embers": 3, "duration": None})
    assert result["fullVolley"]["embers"] == 3


def test_wildshards_small_case_by_hand():
    # Cap 3, 50% chance: proc on cast 1 (p=.5) fills in 1 cast; else proc on cast 2 (p=.25) fills in 2;
    # else 3 casts (p=.25). Expected 1*.5 + 2*.25 + 3*.25 = 1.75.
    inputs = FusilladeInputs(
        average_hit=100, cast_time=0.4, duration=1.3, max_embers=3, bonus_per_ember_pct=5, shard_chance_pct=50
    )
    shards = analyze(inputs)["wildshards"]
    assert shards["castsToFullVolley"]["expected"] == pytest.approx(1.75)
    assert shards["castsToFullVolley"]["fewest"] == 1
    assert shards["castsToFullVolley"]["withoutProcs"] == 3
    assert shards["secondsFromZeroToRelease"]["expected"] == pytest.approx(1.75 * 0.4 + 1.3)


def simulate_casts(inputs, trials=200_000, seed=7):
    import random

    rng = random.Random(seed)
    total = 0
    for _ in range(trials):
        embers = stacks = casts = 0
        while embers < inputs.max_embers:
            casts += 1
            if inputs.shard_stacking:
                stacks += inputs.shard_stacks_per_cast
                chance = min(1.0, inputs.shard_chance_pct * stacks / 100)
            else:
                chance = inputs.shard_chance_pct / 100
            if rng.random() < chance:
                embers += 1 + inputs.shard_extra_embers
                stacks = 0
            else:
                embers += 1
        total += casts
    return total / trials


@pytest.mark.parametrize("chance,stacking", [(20, False), (25, False), (20, True)])
def test_wildshards_expectation_matches_simulation(chance, stacking):
    inputs = FusilladeInputs(
        average_hit=100,
        cast_time=0.4,
        duration=1.3,
        max_embers=10,
        bonus_per_ember_pct=5,
        shard_chance_pct=chance,
        shard_stacking=stacking,
    )
    shards = analyze(inputs)["wildshards"]
    assert shards["castsToFullVolley"]["expected"] == pytest.approx(simulate_casts(inputs), abs=0.02)
    assert sum(row["probability"] for row in shards["castsDistribution"]) == pytest.approx(1.0, abs=1e-3)


def test_wildshards_detected_from_supports():
    skill = skill_stats()
    skill["supports"] = [{"name": "Wildshards II", "constantStats": {fusillade.SHARD_STAT: 25}}]
    inputs, _ = fusillade.inputs_from_skill(skill, {})
    assert inputs.shard_chance_pct == 25 and not inputs.shard_stacking

    skill["supports"] = [
        {
            "name": "Sione's Temper",
            "constantStats": {fusillade.SHARD_STACK_STAT: 20, fusillade.SHARD_GAIN_STAT: 1},
        }
    ]
    inputs, _ = fusillade.inputs_from_skill(skill, {"shard_extra_embers": 4})
    assert inputs.shard_stacking and inputs.shard_chance_pct == 20
    assert inputs.shard_extra_embers == 4


def test_no_wildshards_section_without_support():
    assert "wildshards" not in analyze_main_skill(skill_stats(), {})


def test_other_skills_get_no_model():
    result = analyze_main_skill({"name": "Fireball", "statSets": [{"stats": {}}]})
    assert result["model"] is None
