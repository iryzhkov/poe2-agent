"""Optional complete RePoE tier checks and a reproducible shortening receipt."""
import json
import os
from pathlib import Path
import re

import pytest

from poe2agent import search_goals as goals, bulk_items, trade_study
from poe2agent.gamedata import GameData
from poe2agent.search_shortener import Shortener, for_scope


def selected(regex, lines):
    return all(not any(re.search(term[1:], line, re.I) for line in lines)
               if term.startswith("!") else any(re.search(term, line, re.I) for line in lines)
               for term in re.findall(r'"([^"]*)"', regex))


def test_real_tiers_equivalent_and_receipt(monkeypatch, scratch_home):
    corpus = os.environ.get("POE2AGENT_VALIDATION_CORPUS")
    if not corpus:
        pytest.skip("POE2AGENT_VALIDATION_CORPUS not supplied")
    archive = Path(corpus)
    if not archive.exists():
        pytest.skip("local RePoE validation corpus not supplied")
    import tarfile
    root = scratch_home / "shortener-repoe"
    root.mkdir()
    with tarfile.open(archive) as bundle:
        bundle.extractall(root, filter="data")
    monkeypatch.setenv("POE2AGENT_REPOE", str(root))
    data = GameData(root)
    store = goals.SearchGoals(data)
    specs = [
        ("ES helmet Top", "Helmet", "int_armour", "Top defence"),
        ("ES body armour Top", "Body Armour", "int_armour", "Top defence"),
        ("ES boots Top", "Boots", "int_armour", "Top defence"),
        ("amulet Spirit + spell levels", "Amulet", None, "Spirit + spell levels"),
    ]
    receipt = []
    generated_lines = []
    for mod in data.mods.values():
        for words, ranges in goals._translations(mod):
            generated_lines.extend([words[0]] if not ranges else [
                goals._render_roll(words, list(values)) for values in
                zip(*[(lo, hi, max(0, lo - 1), hi + 1) for lo, hi in ranges])])
    for name, slot, defence, goal in specs:
        spec = {"item_class": slot, "defence": defence, "goals": [goal], "strictness": "top"}
        short = store.compile_guided(spec)
        with monkeypatch.context() as patch:
            patch.setattr(goals.vendor, "SEARCH_LIMIT", 10000)
            patch.setattr(Shortener, "shorten", lambda self, pattern: pattern)
            long = store.compile_guided(spec)
        assert short["regex"] and short["length"] <= 250, short
        assert len(short["requirements"]) == len(long["requirements"])
        example = short["examples"][0]
        good = [*example["scope"], *example["mods"]]
        # Every real tier, endpoints and neighbours, inserted at every requested
        # line position, plus standalone mod/header distractors.
        pattern_cache = {}
        def check(lines):
            key = tuple(lines)
            if key in pattern_cache:
                return
            pattern_cache[key] = True
            assert selected(short["regex"], lines) == selected(long["regex"], lines), lines
        check(good)
        scoped_bases = [b for b in data.bases.values() if b.get("item_class") == slot]
        for mod in data.mods.values():
            if mod.get("generation_type") in ("prefix", "suffix") and not any(
                    b.get("domain") == mod.get("domain") and data.spawn_weight(mod, b.get("tags", ())) > 0
                    for b in scoped_bases):
                continue
            for words, ranges in goals._translations(mod):
                if not ranges:
                    variants = [words[0]]
                else:
                    variants = [goals._render_roll(words, list(values)) for values in
                                zip(*[(lo, hi, max(0, lo - 1), hi + 1) for lo, hi in ranges])]
                for line in variants:
                    check([*example["scope"], line])
                    for i in range(len(example["mods"])):
                        changed = example["mods"][:]
                        changed[i] = line
                        check([*example["scope"], *changed])
        receipt.append({"name": name, "before": long["regex"], "beforeLength": long["length"],
                        "after": short["regex"], "length": short["length"],
                        "savedCharacters": short["savedCharacters"], "notes": short["notes"],
                        "generatedItems": len(pattern_cache)})
    short = store._generic(1)
    with monkeypatch.context() as patch:
        patch.setattr(goals.vendor, "SEARCH_LIMIT", 10000)
        patch.setattr(Shortener, "shorten", lambda self, pattern: pattern)
        long = store._generic(1)
    with monkeypatch.context() as patch:
        patch.setattr(goals.vendor, "SEARCH_LIMIT", 10000)
        complete_short = store._generic(1)
    for line in generated_lines:
        assert selected(complete_short["regex"], [line]) == selected(long["regex"], [line]), line
    receipt.append({"name": "generic loot", "before": long["regex"], "beforeLength": long["length"],
                    "after": short["regex"], "length": short["length"],
                    "savedCharacters": short["savedCharacters"], "notes": short["notes"]})
    scope = bulk_items.select_scopes("amulets")[0]
    features = bulk_items.features(scope, data)
    feature = next(f for f in features if "Spirit" in f.label)
    probe = trade_study.Probe("Spirit", "single", terms=((feature, feature.floors[-1]),))
    short = trade_study._stash(scope, probe)
    with monkeypatch.context() as patch:
        patch.setattr(Shortener, "shorten", lambda self, pattern: pattern)
        long = trade_study._stash(scope, probe)
    for line in generated_lines:
        headers = ["Item Class: Amulets", "Rarity: Rare"]
        assert selected(short, [*headers, line]) == selected(long, [*headers, line]), line
    receipt.append({"name": "sell ladder Spirit single", "before": long, "beforeLength": len(long),
                    "after": short, "length": len(short), "savedCharacters": len(long) - len(short)})
    (scratch_home / "shortener-receipt.json").write_text(json.dumps(receipt, indent=2))
