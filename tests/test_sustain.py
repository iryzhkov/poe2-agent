import pytest

from poe2agent import sustain


def raw(**base):
    values = {"Speed": 2.0, "ManaCost": 50.0, "ManaPerSecondCost": 100.0, "Mana": 1000.0, "ManaUnreserved": 1000.0}
    values.update(base)
    return {"base": values, "skill": {"name": "Spark"}, "scenarios": []}


def test_unsustainable_mana_times_out():
    result = sustain.analyze(raw(ManaRegenRecovery=60.0))
    mana = result["resources"]["Mana"]
    assert mana["netPerSecond"] == pytest.approx(-40.0)
    assert mana["secondsOfNonstopCasting"] == pytest.approx(25.0)
    assert mana["sustainableUptime"] == pytest.approx(0.6)
    assert mana["sustainableCastsPerSecond"] == pytest.approx(1.2)
    assert result["verdict"].startswith("Not sustainable")


def test_net_regen_preferred_and_leech_counted():
    result = sustain.analyze(raw(NetManaRegen=70.0, ManaRegenRecovery=90.0, ManaLeechGainRate=40.0))
    mana = result["resources"]["Mana"]
    assert mana["recoveryPerSecond"] == pytest.approx(110.0)
    assert mana["sustainable"]
    assert result["verdict"].startswith("Sustainable")


def test_no_cost_skill():
    result = sustain.analyze(raw(ManaCost=0, ManaPerSecondCost=0))
    assert result["resources"] == {}
    assert "no resource cost" in result["verdict"]


def test_arcane_surge_uptime_from_spend():
    data = raw(ManaRegenRecovery=200.0)
    data["arcaneSurgeSupport"] = {"duration": 10.0, "thresholdPctOfMaxMana": 100}
    data["scenarios"] = [{"var": "buffArcaneSurge", "label": "with Arcane Surge", "values": {**data["base"], "CombinedDPS": 115.0}}]
    data["base"]["CombinedDPS"] = 100.0
    surge = sustain.analyze(data)["manaMechanics"]["arcaneSurge"]
    # 1000 mana at 100 per second: a trigger every 10 s, matching the 10 s duration.
    assert surge["uptime"]["fromFullPool"]["secondsToTrigger"] == pytest.approx(10.0)
    assert surge["uptime"]["fromFullPool"]["uptimeIfTrackingContinues"] == pytest.approx(1.0)
    assert surge["uptime"]["fromFullPool"]["uptimeIfTrackingResets"] == pytest.approx(0.5)
    assert surge["dpsGainWhileActivePct"] == pytest.approx(15.0)
    assert surge["longFightDpsGainPct"] == pytest.approx(7.5)


def test_arcane_surge_configured_without_a_source_is_flagged():
    data = raw(ManaRegenRecovery=200.0)
    data["arcaneSurgeConfigured"] = True
    surge = sustain.analyze(data)["manaMechanics"]["arcaneSurge"]
    assert "no Arcane Surge support" in surge["note"]


def test_sigil_of_power_time_weighted_damage():
    data = raw(ManaRegenRecovery=200.0)
    # 50% of 1000 mana per stage at 100 mana/s: a stage every 5 s; 4 stages; 20 s duration.
    data["sigilOfPower"] = {
        "duration": 20.0,
        "cooldown": 10.0,
        "maxStages": 4,
        "manaPctPerStage": 50,
        "configuredStages": 4,
        "dpsByStage": [{"stage": s, "CombinedDPS": 100.0 + 10 * s} for s in range(5)],
    }
    sigil = sustain.analyze(data)["manaMechanics"]["sigilOfPower"]
    full = sigil["fromFullPool"]
    assert full["secondsPerStage"] == pytest.approx(5.0)
    assert full["secondsToMaxStages"] == pytest.approx(20.0)
    # 5 s each at stages 0..3 over 20 s: mean of 100, 110, 120, 130.
    assert full["averageDpsWhileInSigil"] == pytest.approx(115.0)


def test_config_scenarios_report_sustain_changes():
    data = raw(ManaRegenRecovery=120.0, CombinedDPS=100.0)
    data["scenarios"] = [
        {"var": "buffClarity", "label": "without: Clarity", "values": {**data["base"], "ManaRegenRecovery": 60.0}},
        {"var": "conditionX", "label": "without: X", "values": dict(data["base"])},
    ]
    scenarios = sustain.analyze(data)["configSensitivity"]
    assert [s["configVar"] for s in scenarios] == ["buffClarity"]
    assert scenarios[0]["sustainable"] is False
