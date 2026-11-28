"""Optional coverage and symbolic-compaction checks against real RePoE."""
import os
import json
import re
import tarfile
from pathlib import Path

import pytest

from poe2agent import bulk_items, search_goals
from poe2agent.gamedata import GameData
from poe2agent.search_shortener import for_bulk


def test_real_keep_coverage(scratch_home):
    archive = os.environ.get("POE2AGENT_VALIDATION_CORPUS")
    if not archive:
        pytest.skip("POE2AGENT_VALIDATION_CORPUS not supplied")
    root = scratch_home / "keep-repoe"
    root.mkdir()
    with tarfile.open(archive) as bundle:
        bundle.extractall(root, filter="data")
    data = GameData(root)
    minimums = {"emerald": 4, "sapphire": 6, "diamond": 6,
                "time-lost-emerald": 4, "time-lost-sapphire": 5, "time-lost-diamond": 5,
                "irradiated": 4, "overseer": 3}
    # Deduplicate rendered tiers once; many affixes share the same text.
    generated = {}
    for mod in data.mods.values():
        for words, ranges in search_goals._translations(mod):
            key = tuple(w.casefold() for w in words)
            lines = generated.setdefault(key, set())
            if not ranges:
                lines.add(words[0])
            for values in zip(*[(lo, hi, max(0, lo - 1), hi + 1, 1000) for lo, hi in ranges]):
                lines.add(search_goals._render_roll(words, list(values)))
    coverage = []
    failures = []
    for scope in bulk_items.scopes():
        if scope.kind not in ("jewels", "tablets"):
            continue
        features = bulk_items.features(scope, data)
        shortener = for_bulk(scope, data)
        for depth in (1, 3):
            result = bulk_items.keep(scope, data, depth)
            note = next((n for n in result["notes"] if n.startswith("Included")), "")
            count = int(note.split()[1]) if note else len(features)
            coverage.append([scope.id, depth, count, len(features), result["length"]])
            (scratch_home / "keep-coverage.json").write_text(json.dumps(coverage, indent=2))
            print(scope.id, depth, count, "/", len(features), result["length"], flush=True)
            if count < minimums.get(scope.variant, 0):
                failures.append((scope.id, depth, result["regex"]))
            for feature in features:
                floor = feature.floors[max(0, len(feature.floors) - depth)]
                long = feature.pattern(floor)
                short = bulk_items._compact_mod(feature, floor, scope.kind, shortener)
                before, after = re.compile(long, re.I), re.compile(short, re.I)
                for words in shortener.templates:
                    for line in generated.get(words, ()):
                        assert bool(before.search(line)) == bool(after.search(line)), (long, short, line)
    assert not failures, failures
