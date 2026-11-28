"""Build versioned campaign guides using the active Path of Building gem data.

Guides are JSON files the user supplies; none ship with the package. They are read from the guides
folder (paths.guides_dir: <data folder>/guides unless paths.guides_dir is set in the settings or
POE2AGENT_GUIDES_DIR in the environment), one guide per file, named <id>.json. docs/reference.md
describes the format.
"""

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from . import paths

TIER_LEVEL = {1: 1, 2: 16, 3: 33, 4: 45, 5: 55}
FAMILY_ALIAS = {"Unleash": "Seal", "Fire Mastery": "Mastery", "Lightning Mastery": "Mastery", "Cold Mastery": "Mastery"}


def load_supports(gems_lua: Path) -> dict[str, list[tuple[int, str]]]:
    """family -> [(tier, gem name)] for regular (tiered, non-lineage) support gems."""
    text = gems_lua.read_text(encoding="utf-8")
    out: dict[str, list[tuple[int, str]]] = {}
    for block in re.finditer(r'\["(Metadata/Items/Gems/[^"]+)"\] = \{(.*?)\n\t\},', text, re.S):
        body = block.group(2)
        field = lambda key: (re.search(rf'\n\t\t{key} = "?([^",\n]+)"?', body) or [None, None])[1]  # noqa: E731
        if field("gemType") != "Support" or not field("name"):
            continue
        tier = int(field("Tier") or 0)
        if tier == 0:
            continue  # lineage gems are endgame drops
        name = str(field("name"))
        out.setdefault(str(field("gemFamily") or name), []).append((tier, name))
    return out


def options(supports, family: str, level: int) -> list[str]:
    """Every gem of a family the level allows, lowest tier first; a name that is not a family is a gem."""
    if family in FAMILY_ALIAS:
        found = [(tier, name) for tier, name in supports.get(FAMILY_ALIAS[family], []) if name == family]
    elif family in supports:
        found = supports[family]
        preferred = {"Increased Area of Effect": "Magnified Area", "Projectile Speed": "Projectile Acceleration"}.get(family)
        if preferred:
            found = [(tier, name) for tier, name in found if name.startswith(preferred)]
    else:
        found = [(tier, name) for group in supports.values() for tier, name in group if name == family or name.startswith(family + " ")]
    return [name for tier, name in sorted(found) if TIER_LEVEL.get(tier, 999) <= level]

def _no_guides_message(folder: Path) -> str:
    return (f"No guides found in {folder}. Put guide JSON files there (one per guide, named <id>.json; "
            "the format is in docs/reference.md under 'Campaign guides'), or point paths.guides_dir in "
            "the settings file at the folder that holds them.")


def list_guides(folder: Path | None = None) -> list[dict]:
    folder = folder or paths.guides_dir()
    out = []
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            name = json.loads(path.read_text(encoding="utf-8"))["name"]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"Guide {path} is not a valid guide file: {exc}") from exc
        out.append({"id": path.stem, "name": name})
    return out


def catalogue(folder: Path | None = None) -> dict:
    """What `poe2 guide list` prints: the guides folder, its guides and a hint when it has none."""
    folder = folder or paths.guides_dir()
    guides = list_guides(folder)
    result: dict = {"folder": str(folder), "guides": guides}
    if not guides:
        result["message"] = _no_guides_message(folder)
    return result


def load_guide(name: str, folder: Path | None = None) -> dict:
    folder = folder or paths.guides_dir()
    known = {entry["id"] for entry in list_guides(folder)}
    if not known:
        raise ValueError(_no_guides_message(folder))
    if name not in known:
        raise ValueError(f"Unknown guide {name!r} in {folder}; known guides: {', '.join(sorted(known))}.")
    return json.loads((folder / f"{name}.json").read_text(encoding="utf-8"))


def tree_attributes(guide: dict, stage: dict) -> dict:
    """Use the tree identity pinned by the guide, including class-local ascendancy IDs."""
    metadata = guide.get("tree_metadata", {})
    class_name = guide["build"].get("className")
    if not class_name or metadata.get("className") != class_name:
        raise ValueError(f"Unknown guide class {class_name!r}: supply matching tree_metadata")
    required = ("treeVersion", "classId", "classInternalId", "startNode")
    if any(not metadata.get(key) for key in required):
        raise ValueError(f"Incomplete tree_metadata for guide class {class_name!r}")
    ascendancy = stage.get("ascendancy")
    resolved = None
    if ascendancy:
        resolved = next(((internal, entry) for internal, entry in metadata.get("ascendancies", {}).items()
                         if ascendancy in (internal, entry["name"])), None)
        if resolved is None:
            raise ValueError(f"Unknown ascendancy {ascendancy!r} for guide class {class_name!r}")
    nodes = list(map(str, stage["tree"]))
    start = str(metadata["startNode"])
    if start not in nodes:
        nodes.insert(0, start)
    attrs = dict(title=stage["title"], treeVersion=str(metadata["treeVersion"]),
                 classId=str(metadata["classId"]), classInternalId=str(metadata["classInternalId"]),
                 ascendClassId=str(resolved[1]["id"]) if resolved else "0",
                 secondaryAscendClassId="nil", masteryEffects="", nodes=",".join(nodes))
    if resolved:
        attrs["ascendancyInternalId"] = resolved[0]
    return attrs


def render(guide: dict, gems_lua: Path) -> str:
    text = gems_lua.read_text(encoding="utf-8")
    entries = {}
    for block in re.finditer(r'\["(Metadata/Items/Gems/[^"]+)"\] = \{(.*?)\n\t\},', text, re.S):
        body = block.group(2)
        fields = {key: match[1] if (match := re.search(rf'\n\t\t{key} = "([^"]+)"', body)) else None
                  for key in ("name", "gameId", "variantId", "grantedEffectId", "gemType")}
        if fields["name"]:
            entries.setdefault((fields["name"], fields["gemType"] == "Support"), fields)
    supports = load_supports(gems_lua)
    root = ET.Element("PathOfBuilding2")
    ET.SubElement(root, "Build", guide["build"])
    skills = ET.SubElement(root, "Skills", defaultGemLevel="normalMaximum", defaultGemQuality="0")
    tree = ET.SubElement(root, "Tree")
    for stage in guide["stages"]:
        if "tree" in stage:
            attrs = tree_attributes(guide, stage)
            spec = ET.SubElement(tree, "Spec", attrs)
            for mode, nodes in stage.get("weapon_sets", {}).items():
                ET.SubElement(spec, f"WeaponSet{mode}", nodes=",".join(nodes))
        if "gems" not in stage:
            continue
        skill_set = ET.SubElement(skills, "SkillSet", id=str(len(skills) + 1), title=stage["title"])
        for index, group in enumerate(stage["gems"]):
            attrs = group.get("attributes") or dict(enabled="true", label="", set1="true", set2="true",
                                                    **({"mainActiveSkill": "1"} if index == 0 else {}))
            skill = ET.SubElement(skill_set, "Skill", attrs)
            if group.get("gem_attributes"):
                for attrs in group["gem_attributes"]:
                    ET.SubElement(skill, "Gem", attrs)
                continue
            chosen = list(group.get("supports", []))
            if group.get("expand", True):
                for family in guide["support_plan"].get(group["skill"], []):
                    for name in options(supports, family, stage["level"]):
                        if name not in chosen:
                            chosen.append(name)
            for support, name in [(False, group["skill"])] + [(True, name) for name in chosen]:
                fields = entries.get((name, support))
                if not fields:
                    raise ValueError(f"No PoB gem for {name!r} (support={support})")
                ET.SubElement(skill, "Gem", dict(
                    enabled="true", enableGlobal1="true", enableGlobal2="true", count="1", quality="0",
                    level="1" if support else "20", nameSpec=name, gemId=fields["gameId"],
                    skillId=fields["grantedEffectId"], variantId=fields["variantId"]))
    skills.set("activeSkillSet", str(len(skills)))
    tree.set("activeSpec", str(len(tree)))
    ET.SubElement(ET.SubElement(root, "Items", activeItemSet="1"), "ItemSet", id="1")
    ET.SubElement(root, "Notes").text = guide.get("notes", "")
    ET.SubElement(root, "Config")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def build(name: str, out: Path | None = None) -> Path:
    folder = paths.guides_dir()
    guide = load_guide(name, folder)
    xml = render(guide, paths.pob_dir() / "src" / "Data" / "Gems.lua")
    destination = out or folder / f"{name}.xml"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(xml, encoding="utf-8")
    return destination
