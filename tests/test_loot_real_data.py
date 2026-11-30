"""Public poe.ninja exchange snapshot regression, Runes of Aldur."""

import json
from pathlib import Path

from poe2agent import economy, loot_policy
from poe2agent.filter_store import Milestones, PlanCompiler
from poe2agent.filters import Filter, FilterItem
from test_filters import game, ladder, store  # noqa: F401


def snapshot():
    data = json.loads((Path(__file__).parent / "fixtures/exchange_runes_of_aldur.json").read_text())
    items = {}
    for category, response in data.items():
        assert response["core"]["primary"] == "divine"
        names = {row["id"]: row["name"] for row in response["items"]}
        rate = response["core"]["rates"]["exalted"]
        for line in response["lines"]:
            name = names[line["id"]]
            items[name] = {"name": name, "category": category, "divine": line["primaryValue"],
                           "exalted": line["primaryValue"] * rate, "volume": line["volumePrimaryValue"]}
    return {"league": "Runes of Aldur", "items": items}


def test_real_exchange_confidence(store, ladder):
    data = snapshot()
    compiler = PlanCompiler(store, ladder, history_source=lambda *args: {})
    readings = compiler._policy_prices(data, Filter(), loot_policy.PRICE_CONFIDENCE)
    fraction = sum(row["source"] == "live" for row in readings.values()) / len(data["items"])
    assert fraction >= 0.50, fraction
    assert readings["Orb of Augmentation"]["source"] == "live"
    assert readings["Guatelitzi's Thesis"]["source"] == "thin"
    assert readings["Omen of Chance"]["source"] == "thin"
    rules = loot_policy.decision_blocks(loot_policy.rules_for(
        loot_policy.effective_policy(loot_policy.storm_caster_policy(), loot_policy.default_shared_policy()),
        Milestones(ladder).level, catalogue=lambda: [], game=store.game))
    for name in ("Guatelitzi's Thesis", "Omen of Chance"):
        item = FilterItem("Stackable Currency", name, area_level=80)
        decision = loot_policy.policy_decision(rules, item, readings[name])
        assert decision["tier"] == "top", (name, decision)
    for area in (75, 80):
        item = FilterItem("Stackable Currency", "Orb of Augmentation", area_level=area)
        decision = loot_policy.policy_decision(rules, item, readings[item.base_type])
        assert decision["tier"] == "quiet"
    print(f"Live fraction: {fraction:.1%}")


def test_exchange_count():
    assert economy.traded_count({"divine": 0.0003651, "volume": 0.02434}) > 60
    assert economy.traded_count({"divine": 80, "volume": 13.33}) < 1
    assert economy.traded_count({"divine": 0, "volume": 1}) == 0
