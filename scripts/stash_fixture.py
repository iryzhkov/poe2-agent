"""Write the trimmed RePoE excerpt that the stash rule and search-plan tests run against.

The tests cannot rely on a full RePoE export (CI has none), so they read
tests/fixtures/stash_repoe.json.gz: the rings, amulets, belts, wands, staves, foci, jewels and
tablets with every prefix and suffix that can roll on them (Breach Genesis Tree mods included) and
the corrupted spell-level implicits. Only the fields the compilers read are kept.

Run it from the repository root after a game data update when a test pins new RePoE values:

    python scripts/stash_fixture.py [REPOE_DIR]

REPOE_DIR defaults to the data folder's repoe directory (~/.local/share/poe2-agent/repoe on Linux).
"""

from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path

CLASSES = {"Ring", "Amulet", "Belt", "Wand", "Staff", "Focus", "Jewel", "TowerAugmentation"}
GENESIS = {"genesis_tree_caster", "genesis_tree_minion"}
MOD_FIELDS = ("domain", "generation_type", "groups", "is_essence_only", "name", "required_level",
              "spawn_weights", "stats", "text", "type", "adds_tags")
BASE_FIELDS = ("domain", "item_class", "name", "release_state", "tags", "implicits", "drop_level")
OUTPUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "stash_repoe.json.gz"


def excerpt(directory: Path, kept_classes: set[str] = CLASSES, genesis: set[str] = GENESIS,
            corrupted_spell_levels: bool = True) -> dict:
    """The bases of kept_classes, their implicits and every prefix and suffix that can roll on them
    (or on the genesis tags), plus the corrupted spell-level implicits when asked."""
    def load(name):
        return json.loads((directory / name).read_text(encoding="utf-8"))

    mods, bases, classes = load("mods.json"), load("base_items.json"), load("item_classes.json")
    kept_bases = {key: {field: base[field] for field in BASE_FIELDS if field in base}
                  for key, base in bases.items() if base.get("item_class") in kept_classes}
    tags = {tag for base in kept_bases.values() for tag in base.get("tags", ())} - {"default"} | genesis
    implicits = {mod for base in kept_bases.values() for mod in base.get("implicits", ())}

    def wanted(key, mod):
        if key in implicits or (corrupted_spell_levels and key.startswith("Corruption") and "SpellGemsLevel" in key):
            return True
        return mod.get("generation_type") in ("prefix", "suffix") and any(
            weight["tag"] in tags and weight["weight"] > 0 for weight in mod.get("spawn_weights", ()))

    kept_mods = {key: {field: mod[field] for field in MOD_FIELDS if field in mod}
                 for key, mod in sorted(mods.items()) if wanted(key, mod)}
    names = {key: {"name": value.get("name", key)} for key, value in classes.items()
             if key in kept_classes or key == "HiddenItem"}
    return {"mods.json": kept_mods, "base_items.json": dict(sorted(kept_bases.items())),
            "item_classes.json": names}


def main() -> int:
    if len(sys.argv) > 1:
        directory = Path(sys.argv[1]).expanduser()
    else:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
        from poe2agent import paths

        directory = paths.repoe_dir()
    data = excerpt(directory)
    text = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    # A fixed modification time keeps the archive identical between runs on the same data.
    OUTPUT.write_bytes(gzip.compress(text.encode("utf-8"), compresslevel=9, mtime=0))
    print(f"{OUTPUT}: {len(data['mods.json'])} mods, {len(data['base_items.json'])} bases")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
