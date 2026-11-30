"""Write the trimmed RePoE excerpt that the mapping keep search tests run against.

The tests cannot rely on a full RePoE export (CI has none), so they read
tests/fixtures/mapping_repoe.json.gz: the tablet and waystone bases, every tablet modifier (the
unique-only and the Precursor variants included) and every waystone prefix and suffix. The searches
have no item class term, so the proof also needs every other line a stash item can show: the
modifiers of mapping_mods.STASH_DOMAINS, every base name with its description and directions, and
every item class. Only the fields the compiler reads are kept.

Run it from the repository root after a game data update:

    python scripts/mapping_fixture.py [REPOE_DIR]

REPOE_DIR defaults to the data folder's repoe directory (~/.local/share/poe2-agent/repoe on Linux).
"""

from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path

CLASSES = {"TowerAugmentation", "Map"}
MOD_FIELDS = ("domain", "generation_type", "groups", "name", "required_level", "spawn_weights", "stats", "text")
BASE_FIELDS = ("domain", "item_class", "name", "release_state", "tags", "implicits", "drop_level")
# Fields of the other stash items' modifiers and bases: the text the proof renders, and names.
OTHER_MOD_FIELDS = ("domain", "generation_type", "name", "text")
OTHER_BASE_FIELDS = ("item_class", "name")
# Must match mapping_mods.STASH_DOMAINS (the test checks it).
STASH_DOMAINS = ("crafted", "desecrated", "expedition_relic", "flask", "item", "misc", "sanctum_relic")
OUTPUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "mapping_repoe.json.gz"


def excerpt(directory: Path) -> dict:
    """The tablet and waystone bases, every tablet modifier and every waystone prefix and suffix."""
    def load(name):
        return json.loads((directory / name).read_text(encoding="utf-8"))

    mods, bases, classes = load("mods.json"), load("base_items.json"), load("item_classes.json")
    kept_bases = {key: {field: base[field] for field in BASE_FIELDS if field in base}
                  for key, base in bases.items() if base.get("item_class") in CLASSES}
    map_tags = {tag for base in kept_bases.values() if base.get("item_class") == "Map"
                for tag in base.get("tags", ())} - {"default"}

    def wanted(mod):
        if mod.get("domain") == "tablet":
            return True
        return (mod.get("domain") == "area" and mod.get("generation_type") in ("prefix", "suffix")
                and any(weight["tag"] in map_tags and weight["weight"] > 0 for weight in mod.get("spawn_weights", ())))

    kept_mods = {key: {field: mod[field] for field in MOD_FIELDS if field in mod}
                 for key, mod in sorted(mods.items()) if wanted(mod)}
    for key, mod in sorted(mods.items()):
        if key not in kept_mods and mod.get("domain") in STASH_DOMAINS:
            kept_mods[key] = {field: mod[field] for field in OTHER_MOD_FIELDS if field in mod}
    for key, base in bases.items():
        if key in kept_bases or not base.get("name"):
            continue
        kept_bases[key] = {field: base[field] for field in OTHER_BASE_FIELDS if field in base}
        text = {field: (base.get("properties") or {}).get(field) for field in ("description", "directions")}
        if any(text.values()):
            kept_bases[key]["properties"] = {field: value for field, value in text.items() if value}
    names = {key: {"name": value.get("name", key)} for key, value in classes.items()}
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
