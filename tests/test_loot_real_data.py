"""Public poe.ninja exchange snapshot regression, Runes of Aldur."""

import json
import os
from pathlib import Path

from poe2agent import economy, loot_policy
from poe2agent.filter_store import Milestones, PlanCompiler, FilterStore, GameItems, new_plan
from poe2agent.loot_policy_samples import generated_samples
from poe2agent.companion.filter_preview import _sample
from poe2agent.loot_policy_search import compare_policy
from poe2agent.filters import Filter, FilterItem, evaluate, validate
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
    return {"league": "Runes of Aldur", "fetched": "2026-11-30T00:00:00Z", "items": items}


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
        assert decision["tier"] == "hidden"
    print(f"Live fraction: {fraction:.1%}")


def real_game(stash_repoe, tmp_path):
    game_dir = tmp_path / "game"
    game_dir.mkdir()
    for path in stash_repoe.glob("*.json"):
        (game_dir / path.name).write_bytes(path.read_bytes())
    extra = json.loads((Path(__file__).parent / "fixtures/exchange_bases.json").read_text())
    for name, entries in extra.items():
        path = game_dir / name
        path.write_text(json.dumps({**json.loads(path.read_text()), **entries}))
    game = GameItems(game_dir)
    return game


def test_default_profile_probe(stash_repoe, tmp_path, ladder):
    game = real_game(stash_repoe, tmp_path)
    store = FilterStore(tmp_path, game)
    compiler = PlanCompiler(store, ladder, price_source=lambda _: snapshot(),
                            shared_policy=loot_policy.default_shared_policy(),
                            history_source=lambda *args, **kwargs: {}, unique_source=lambda: [],
                            stash_price_source=lambda *args: {})
    plan = new_plan("Real data probe", "storm-caster")
    built = compiler.build(plan)
    # The game refuses a filter whose Class line names a class that does not exist. The fixture
    # game data is partial, so the check uses every item class name from a full RePoE export.
    class_names = set(json.loads((Path(__file__).parent / "fixtures/item_class_names.json").read_text()))
    unknown_classes = [problem for problem in validate(built[0], None, class_names)
                       if problem["message"].startswith("Class ")]
    assert not unknown_classes, unknown_classes
    for name in ("Guatelitzi\'s Thesis", "Omen of Chance"):
        base = game.base(name)
        assert base is not None, name
        assert evaluate(built[0], FilterItem(base["itemClass"], name, area_level=80))["style"]["SetFontSize"] == "45"
    samples = [_sample(item) for item in generated_samples(built[0], game)]
    assert len(samples) > 100
    sampled = {sample.item.label for sample in samples}
    omitted = [block.comment for block in built[0].blocks if (block.comment or "").startswith("poe2-agent rule: policy-")
               and block.comment not in sampled]
    assert not omitted, omitted
    rows = compare_policy(plan, compiler, samples, built=built)
    unmatched = sum(row["filter"]["block"] is None and row["areaLevel"] >= 65 for row in rows)
    no_opinion = sum(bool(row["noOpinion"]) for row in rows)
    assert unmatched == 0
    disagreements = [(sample.item.label, sample.item.base_type, row["areaLevel"], row["disagreements"], row["searchMatches"])
                     for sample, row in zip(samples, rows) if row["disagreements"]]
    assert not disagreements, disagreements
    markets = []
    for name in ("Breachstone", "Expedition Logbook"):
        base = game.base(name)
        assert base is not None, name
        markets.append(_sample(FilterItem(base["itemClass"], name, area_level=30)))
    market_rows = compare_policy(plan, compiler, markets, built=built)
    assert not any(row["disagreements"] for row in market_rows), market_rows
    assert no_opinion / len(rows) <= 0.25
    report = compiler.compile_built(plan, built)
    if base := os.environ.get("LOOT_PROBE_BASE"):
        (tmp_path / "NeverSink.filter").write_bytes(Path(base).read_bytes())
        plan["base"] = "NeverSink"
        with_base = compiler.build(plan)[0]
        print(json.dumps({"withNeverSinkBlocks": len(with_base.blocks), "withNeverSinkBytes": len(with_base.render().encode())}))
    print(json.dumps({"samples": len(rows), "mappingUnmatched": unmatched,
                      "noOpinion": no_opinion, "generatedDisagreements": len(disagreements),
                      "marketDisagreements": sum(bool(row["disagreements"]) for row in market_rows),
                      "warnings": len(report["warnings"]),
                      "blocks": len(built[0].blocks), "bytes": len(built[0].render().encode())}))


def test_currency_floor_sides(store, ladder):
    # Just above the floor, a drop takes the NeverSink level of the ladder step under the floor.
    for area, floor, above in ((70, 0.05, "on_the_way"), (75, 1, "notable"), (80, 3, "detour")):
        data = snapshot()
        names = ("Orb of Transmutation", "Orb of Augmentation")
        for name, value in zip(names, (floor * 0.99, floor * 1.01)):
            data["items"][name] = {"name": name, "category": "Currency", "exalted": value,
                                   "divine": value / 100, "volume": value}
        plan = new_plan("Floor probe", "storm-caster")
        compiler = PlanCompiler(store, ladder, lambda _: data, loot_policy.default_shared_policy(),
                                history_source=lambda *args: {})
        built = compiler.build(plan)
        rows = compare_policy(plan, compiler, [_sample(FilterItem("Stackable Currency", name, area_level=area))
                                               for name in names], built=built)
        assert [row["tier"] for row in rows] == ["hidden", above]
        assert not any(row["disagreements"] for row in rows)


def test_missing_prices_retain_shown_tiers(stash_repoe, tmp_path, ladder, monkeypatch):
    from types import SimpleNamespace
    from poe2agent.companion.filter_manager import FilterManager
    from poe2agent.companion.price_refresh import PreviewTokens, refresh_profile

    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path))
    game = real_game(stash_repoe, tmp_path)
    desk = FilterManager(SimpleNamespace(ladder=lambda: ladder))
    desk.store = FilterStore(tmp_path, game)
    plan = desk.plans.save(new_plan("Missing prices", "storm-caster"))
    shared = desk.plans.shared_policy()
    data = snapshot()
    options = {"price_source": lambda _: data, "history_source": lambda *args, **kwargs: {},
               "unique_source": lambda: [], "stash_price_source": lambda *args: {}}
    PlanCompiler(desk.store, ladder, shared_policy=shared, **options).compile(plan)
    def font(name):
        base = game.base(name)
        result = evaluate(desk.store.load(plan["name"]), FilterItem(base["itemClass"], name, area_level=80))
        assert result["block"] is not None and result["shown"], (name, result)
        return result["style"]["SetFontSize"]
    # A Chaos Orb at about 77 Exalted Orbs is in NeverSink's A tier, shown as wanted.
    assert font("Omen of Chance") == "45"
    assert font("Chaos Orb") == "44"
    del data["items"]["Omen of Chance"]
    del data["items"]["Chaos Orb"]
    refresh_profile(desk, plan, shared, PreviewTokens(), compiler_options=options)
    assert font("Omen of Chance") == "45"
    assert font("Chaos Orb") == "44"
    # Without a previous membership, omitted and zero-volume non-currency stackables stay quiet.
    # Socketables such as Soul Cores are always shown in maps, at least on the way.
    expected = {"Guatelitzi's Thesis": "34", "Omen of Chance": "26"}
    for name in expected:
        data["items"].pop(name, None)
    built = PlanCompiler(desk.store, ladder, shared_policy=shared, **options).build(plan)[0]
    for name, size in expected.items():
        base = game.base(name)
        result = evaluate(built, FilterItem(base["itemClass"], name, area_level=80))
        assert result["block"] is not None and result["style"]["SetFontSize"] == size


    for name in ("Guatelitzi\'s Thesis", "Omen of Chance"):
        data["items"][name] = {"name": name, "category": "Ritual" if name.startswith("Omen") else "SoulCores",
                               "divine": 0.00001, "exalted": 0.001, "volume": 0}
    thin = PlanCompiler(desk.store, ladder, shared_policy=shared, **options).build(plan)[0]
    for name, size in expected.items():
        base = game.base(name)
        result = evaluate(thin, FilterItem(base["itemClass"], name, area_level=80))
        assert result["block"] is not None and result["style"]["SetFontSize"] == size


def test_labels_hide_generated_suffixes(stash_repoe, tmp_path, ladder):
    import re
    game = real_game(stash_repoe, tmp_path)
    store = FilterStore(tmp_path, game)
    (tmp_path / "Base.filter").write_text("Show\n")
    for base in (None, "Base"):
        plan = new_plan("Labels", "storm-caster", base=base)
        compiler = PlanCompiler(store, ladder, lambda _: snapshot(), loot_policy.default_shared_policy(),
                                history_source=lambda *args: {})
        for entry in compiler.ranges(plan):
            if entry["rule"].get("generated"):
                label = loot_policy.display_label(entry["rule"]["name"])
                assert not re.search(r"[0-9_-]", label), label


def test_thin_shard_quotes_are_capped_by_their_orb(tmp_path, ladder):
    repoe = tmp_path / "repoe"
    repoe.mkdir()
    currency = "Metadata/Items/Currency/"
    bases = {
        f"{currency}Regal": {"name": "Regal Orb", "properties": {"stack_size": 20}},
        f"{currency}RegalShard": {"name": "Regal Shard", "properties": {
            "stack_size": 10, "full_stack_turns_into": f"{currency}Regal"}},
        f"{currency}Omen": {"name": "Omen of Chance", "properties": {"stack_size": 10}},
        f"{currency}Wombgift": {"name": "Revelatory Wombgift", "properties": {"stack_size": 1}},
        f"{currency}BreachSplinter": {"name": "Breach Splinter", "properties": {
            "stack_size": 300, "full_stack_turns_into": f"{currency}Wombgift"}},
    }
    for base in bases.values():
        base.update(item_class="StackableCurrency", drop_level=1, release_state="released")
    (repoe / "base_items.json").write_text(json.dumps(bases))
    (repoe / "item_classes.json").write_text(json.dumps({"StackableCurrency": {"name": "Stackable Currency"}}))
    game = GameItems(repoe)
    assert game.shard_orbs == {"Regal Shard": ("Regal Orb", 10)}, "splinters and plain stacks are not shards"
    compiler = PlanCompiler(FilterStore(tmp_path / "filters", game), ladder, history_source=lambda *args: {})
    rate = 396.4
    items = {name: {"name": name, "category": "Currency", "divine": divine, "exalted": divine * rate, "volume": volume}
             for name, divine, volume in (("Regal Orb", 0.006213, 6.33), ("Regal Shard", 0.25, 0.1667),
                                          ("Omen of Chance", 26.63, 190.8))}
    readings = compiler._policy_prices({"league": "Forbidden Rites", "items": items}, Filter(), loot_policy.PRICE_CONFIDENCE)
    shard = readings["Regal Shard"]
    assert shard["source"] == "capped" and shard["quotedSource"] == "thin" and shard["cappedBy"] == "Regal Orb"
    assert abs(shard["exalted"] - 0.006213 * rate / 10) < 1e-9
    assert abs(shard["divine"] - 0.0006213) < 1e-12
    # Each unit is capped by the orb's own value in that unit, whatever exchange rate the shard's quote used.
    history = {"Regal Shard": {"divine": 1.0, "exalted": 1000.0, "volume": 10}}
    items["Regal Orb"].update(divine=0.1, exalted=20.0)
    stale = PlanCompiler(FilterStore(tmp_path / "filters", game), ladder, history_source=lambda *args: history)
    del items["Regal Shard"]
    shard = stale._policy_prices({"league": "Forbidden Rites", "items": items}, Filter(), loot_policy.PRICE_CONFIDENCE)["Regal Shard"]
    assert shard["quotedSource"] == "last-good" and shard["exalted"] == 2.0 and shard["divine"] == 0.01
    # An orb unit rounded to zero still caps that unit, and a unit the orb lacks is scaled down.
    items["Regal Orb"].update(exalted=0.0)
    shard = stale._policy_prices({"league": "Forbidden Rites", "items": items, "rates": {"chaos per divine": 13}},
                                 Filter(), loot_policy.PRICE_CONFIDENCE)["Regal Shard"]
    assert shard["exalted"] == 0.0 and shard["chaos"] == 0.0 and shard["divine"] == 0.01
    items["Regal Orb"].update(exalted=20.0)
    items["Regal Shard"] = {"name": "Regal Shard", "category": "Currency", "divine": 0.25, "exalted": 0.25 * rate, "volume": 0.1667}
    # A cap built from two live quotes stays live, so live-only floors still apply to it.
    items["Regal Shard"].update(volume=1000)
    readings = compiler._policy_prices({"league": "Forbidden Rites", "items": items}, Filter(), loot_policy.PRICE_CONFIDENCE)
    assert readings["Regal Shard"]["source"] == "live" and readings["Regal Shard"]["cappedBy"] == "Regal Orb"
    assert loot_policy.price_matches({"max": 5, "unit": "exalted", "live_only": True}, readings["Regal Shard"], "Regal Shard")
    items["Regal Shard"].update(volume=0.1667)
    # A thin quote for an item that is not a shard still promotes it.
    items["Omen of Chance"]["volume"] = 1
    readings = compiler._policy_prices({"league": "Forbidden Rites", "items": items}, Filter(), loot_policy.PRICE_CONFIDENCE)
    assert readings["Omen of Chance"]["source"] == "thin" and "cappedBy" not in readings["Omen of Chance"]
    assert readings["Omen of Chance"]["exalted"] == 26.63 * rate


def test_hand_written_price_rules_cap_shards(tmp_path, ladder):
    repoe = tmp_path / "repoe"
    repoe.mkdir()
    currency = "Metadata/Items/Currency/"
    bases = {
        f"{currency}Regal": {"name": "Regal Orb", "properties": {"stack_size": 20}},
        f"{currency}RegalShard": {"name": "Regal Shard", "properties": {
            "stack_size": 10, "full_stack_turns_into": f"{currency}Regal"}},
        f"{currency}Omen": {"name": "Omen of Chance", "properties": {"stack_size": 10}},
    }
    for base in bases.values():
        base.update(item_class="StackableCurrency", drop_level=1, release_state="released")
    (repoe / "base_items.json").write_text(json.dumps(bases))
    (repoe / "item_classes.json").write_text(json.dumps({"StackableCurrency": {"name": "Stackable Currency"}}))
    game = GameItems(repoe)
    folder = tmp_path / "filters"
    folder.mkdir()
    rate = 396.4
    items = {name: {"name": name, "category": "Currency", "divine": divine, "exalted": divine * rate, "volume": volume}
             for name, divine, volume in (("Regal Orb", 0.006213, 6.33), ("Regal Shard", 0.25, 0.1667),
                                          ("Omen of Chance", 26.63, 190.8))}
    data = {"league": "Forbidden Rites", "fetched": "2026-11-30T23:05:15Z", "items": items}
    plan = new_plan("Custom tiers", "empty")
    plan["rules"] = [{"name": "value-currency-b", "action": "show",
                      "match": {"Class": {"op": "==", "values": ["Stackable Currency"]}},
                      "price": {"min": 20, "unit": "exalted"}}]
    compiler = PlanCompiler(FilterStore(folder, game), ladder, lambda _: data,
                            history_source=lambda *args, **kwargs: {}, unique_source=lambda: [],
                            stash_price_source=lambda *args: {})
    built = compiler.build(plan)[0]
    priced = [block for block in built.blocks if block.comment == "poe2-agent rule: value-currency-b"]
    assert len(priced) == 1
    assert priced[0].get("BaseType").values == ["Omen of Chance"]
    assert data["items"]["Regal Shard"]["exalted"] == 0.25 * rate, "the price source's snapshot is not modified"


def test_scheduled_refresh_demotes_a_capped_shard():
    from poe2agent.companion.price_refresh import Hysteresis

    rule = {"name": "value-currency-a", "tier": "top", "price": {"min": 100, "unit": "exalted"}}
    refresh = Hysteresis({"value-currency-a": {"Regal Shard": ["top", None]}}, 0.1)
    reading = {"name": "Regal Shard", "exalted": 0.25, "divine": 0.0006, "source": "capped"}
    assert not refresh.matches(rule, "Regal Shard", reading, True)
    # A thin reading keeps its previous membership, which is why capped shards need their own source.
    assert refresh.matches(rule, "Regal Shard", {**reading, "source": "thin"}, True)


def test_exchange_count():
    assert economy.traded_count({"divine": 0.0003651, "volume": 0.02434}) > 60
    assert economy.traded_count({"divine": 80, "volume": 13.33}) < 1
    assert economy.traded_count({"divine": 0, "volume": 1}) == 0
