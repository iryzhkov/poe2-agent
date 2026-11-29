"""Write the trimmed RePoE excerpt that the vendor target tests prove the catalogue against.

The campaign vendor search (data/vendor_targets.yaml) looks at every item a vendor sells, so its
proof needs every equipment class a campaign vendor stocks, not only the stash classes of
tests/fixtures/stash_repoe.json.gz. This writes tests/fixtures/vendor_repoe.json.gz: those classes
and the charms, with their implicits and every prefix and suffix that can roll on them. Uniques,
corrupted implicits and the Breach Genesis Tree are left out, because a vendor never sells them.

Run it from the repository root after a game data update:

    python scripts/vendor_fixture.py [REPOE_DIR]

REPOE_DIR defaults to the data folder's repoe directory (~/.local/share/poe2-agent/repoe on Linux).
"""

from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from stash_fixture import excerpt  # noqa: E402

# RePoE item class ids. UtilityFlask holds the charms (Stone Charm, Thawing Charm and others).
CLASSES = {
    "Amulet", "Ring", "Belt", "Wand", "Staff", "Focus", "Sceptre", "Boots", "Gloves", "Helmet",
    "Body Armour", "Shield", "Buckler", "Quiver", "Bow", "Crossbow", "Spear", "One Hand Mace",
    "Two Hand Mace", "Warstaff", "Talisman", "Flail", "One Hand Sword", "Two Hand Sword",
    "One Hand Axe", "Two Hand Axe", "Claw", "Dagger", "UtilityFlask",
}
OUTPUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "vendor_repoe.json.gz"


def main() -> int:
    if len(sys.argv) > 1:
        directory = Path(sys.argv[1]).expanduser()
    else:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
        from poe2agent import paths

        directory = paths.repoe_dir()
    data = excerpt(directory, CLASSES, genesis=set(), corrupted_spell_levels=False)
    text = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    # A fixed modification time keeps the archive identical between runs on the same data.
    OUTPUT.write_bytes(gzip.compress(text.encode("utf-8"), compresslevel=9, mtime=0))
    print(f"{OUTPUT}: {len(data['mods.json'])} mods, {len(data['base_items.json'])} bases")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
