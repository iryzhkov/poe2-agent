"""Generated rules on the stash RePoE fixture with real exchange item bases, Runes of Aldur."""

import json
import os
from pathlib import Path

from poe2agent import economy, loot_policy
from poe2agent.filter_store import PlanCompiler, FilterStore, GameItems, new_plan
from poe2agent.loot_policy_samples import generated_samples
from poe2agent.companion.filter_preview import _sample
from poe2agent.loot_policy_search import compare_policy
from poe2agent.filters import FilterItem, validate
from test_filters import game, ladder, store  # noqa: F401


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


def test_default_profile_probe(stash_repoe, tmp_path, ladder):  # noqa: F811
    game = real_game(stash_repoe, tmp_path)
    store = FilterStore(tmp_path, game)  # noqa: F811
    compiler = PlanCompiler(store, ladder, shared_policy=loot_policy.default_shared_policy(), unique_source=lambda: [])
    plan = new_plan("Real data probe", "storm-caster")
    built = compiler.build(plan)
    # The game refuses a filter whose Class line names a class that does not exist. The fixture
    # game data is partial, so the check uses every item class name from a full RePoE export.
    class_names = set(json.loads((Path(__file__).parent / "fixtures/item_class_names.json").read_text()))
    unknown_classes = [problem for problem in validate(built[0], None, class_names)
                       if problem["message"].startswith("Class ")]
    assert not unknown_classes, unknown_classes
    samples = [_sample(item) for item in generated_samples(built[0], game)]
    assert len(samples) > 100
    sampled = {sample.item.label for sample in samples}
    omitted = [block.comment for block in built[0].blocks if (block.comment or "").startswith("poe2-agent rule: policy-")
               and block.comment not in sampled]
    assert not omitted, omitted
    rows = compare_policy(plan, compiler, samples, built=built)
    no_opinion = sum(bool(row["noOpinion"]) for row in rows)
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
    report = compiler.compile_built(plan, built, mapping_coverage=False)
    if base := os.environ.get("LOOT_PROBE_BASE"):
        (tmp_path / "NeverSink.filter").write_bytes(Path(base).read_bytes())
        plan["base"] = "NeverSink"
        with_base = compiler.build(plan)[0]
        print(json.dumps({"withNeverSinkBlocks": len(with_base.blocks), "withNeverSinkBytes": len(with_base.render().encode())}))
    print(json.dumps({"samples": len(rows), "noOpinion": no_opinion, "generatedDisagreements": len(disagreements),
                      "marketDisagreements": sum(bool(row["disagreements"]) for row in market_rows),
                      "warnings": len(report["warnings"]),
                      "blocks": len(built[0].blocks), "bytes": len(built[0].render().encode())}))


def test_labels_hide_generated_suffixes(stash_repoe, tmp_path, ladder):  # noqa: F811
    import re
    game = real_game(stash_repoe, tmp_path)
    store = FilterStore(tmp_path, game)  # noqa: F811
    (tmp_path / "Base.filter").write_text("Show\n")
    for base in (None, "Base"):
        plan = new_plan("Labels", "storm-caster", base=base)
        compiler = PlanCompiler(store, ladder, shared_policy=loot_policy.default_shared_policy())
        for entry in compiler.ranges(plan):
            if entry["rule"].get("generated"):
                label = loot_policy.display_label(entry["rule"]["name"])
                assert not re.search(r"[0-9_-]", label), label


def test_exchange_count():
    assert economy.traded_count({"divine": 0.0003651, "volume": 0.02434}) > 60
    assert economy.traded_count({"divine": 80, "volume": 13.33}) < 1
    assert economy.traded_count({"divine": 0, "volume": 1}) == 0
