"""The trimmed RePoE excerpt (tests/fixtures/stash_repoe.json.gz) as GameData, and the bulk-search
snapshot that pins today's keep, run and jackpot searches while their constants move to YAML.

Regenerate the snapshot only when a change to the searches is intended:

    uv run python tests/stash_data.py
"""

from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent / "fixtures"
EXCERPT = FIXTURES / "stash_repoe.json.gz"
GOLDEN = FIXTURES / "bulk_keep_golden.json"


def write_excerpt(directory: Path) -> Path:
    """Unpack the excerpt into directory as the RePoE files GameData reads."""
    directory.mkdir(parents=True, exist_ok=True)
    for name, content in json.loads(gzip.decompress(EXCERPT.read_bytes())).items():
        (directory / name).write_text(json.dumps(content), encoding="utf-8")
    return directory


def snapshot(data) -> dict:
    """Every bulk keep search at both depths and every profile, the run search with each penalty
    toggle, and the jackpots, as the companion shows them."""
    from poe2agent import bulk_items

    keep = {}
    for scope in bulk_items.scopes():
        profiles = ("any",)
        if scope.kind in ("rings", "amulets"):
            profiles = ("any", "caster", "defence", "resistance")
        elif scope.kind == "tablets":
            profiles = ("any", "shared")
        for profile in profiles:
            for depth in (1, 2):
                result = bulk_items.keep(scope, data, depth, profile=profile)
                keep[f"{scope.id}/{profile}/{depth}"] = [result["regex"], result["notes"]]
        if scope.tier:
            result = bulk_items.keep(scope, data, 1, ["exposure", "prism"], {"Item Rarity"})
            keep[f"{scope.id}/penalties"] = [result["regex"], result["notes"]]
    run = {",".join(choices): bulk_items.run_waystones(choices)["regex"]
           for choices in ([], ["fatigue"], ["fatigue", "hexwarding", "drought", "ignited-ground"])}
    jackpots = {f"{scope.id}/{jackpot.id}": jackpot.json(scope, {})["regex"]
                for scope in bulk_items.scopes() for jackpot in bulk_items.jackpots(scope)}
    features = {scope.id: [[f.label, f.template, list(f.floors)] for f in bulk_items.features(scope, data)]
                for scope in bulk_items.scopes()}
    return {"keep": keep, "run": run, "jackpots": jackpots, "features": features}


if __name__ == "__main__":
    import os
    import tempfile

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
    from poe2agent.gamedata import GameData

    with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent.parent) as folder:
        # Jackpot searches read the game data through POE2AGENT_REPOE.
        os.environ["POE2AGENT_REPOE"] = str(write_excerpt(Path(folder) / "repoe"))
        data = GameData(Path(os.environ["POE2AGENT_REPOE"]))
        GOLDEN.write_text(json.dumps(snapshot(data), indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(GOLDEN)
