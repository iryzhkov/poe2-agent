"""Reference builds and patch comparisons across data versions.

Reference builds are saved builds measured under each data version. Re-measuring them after an
update shows whether a new PoB changed the numbers, before any analysis is trusted.

A diff runs two PoB versions side by side. For a build it compares the numbers as the build
loads (same tree version) and after converting the tree to the newer version's latest tree,
listing allocated nodes that did not survive. For the game data it lists uniques, gems,
notables, keystones, modifiers and bases that were added, removed or changed.
"""

from __future__ import annotations

import json
import re
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import paths, versions
from .bridge import BridgeError, PobBridge
from .gamedata import GameData, clean_text

METRIC_KEYS = [
    "CombinedDPS", "TotalDPS", "FullDPS", "AverageHit", "Speed", "CritChance", "TotalDotDPS",
    "TotalEHP", "Life", "EnergyShield", "Mana", "Spirit", "Armour", "Evasion",
    "FireResist", "ColdResist", "LightningResist", "ChaosResist",
    "ManaCost", "ManaPerSecondCost", "ManaRegenRecovery",
]
_NAME = re.compile(r"^[\w.-]{1,64}$")


def _bridge_for(entry: dict[str, Any]) -> PobBridge:
    return PobBridge(pob_dir=Path(entry["pob"]))


def _metrics(output: dict[str, Any]) -> dict[str, float]:
    return {key: output[key] for key in METRIC_KEYS if isinstance(output.get(key), (int, float))}


def _skills_by_name(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Per-skill DPS keyed by skill name; socket group numbers differ between PoB versions."""
    skills: dict[str, Any] = {}
    for row in rows:
        key, count = row["name"], 2
        while key in skills:
            key, count = f"{row['name']} ({count})", count + 1
        skills[key] = (row.get("offence") or {}).get("CombinedDPS")
    return skills


def measure(bridge: PobBridge, xml: str, convert: bool = False) -> dict[str, Any]:
    """Load a build in one PoB and record the numbers worth comparing."""
    summary = bridge.call("load_xml", xml=xml, name="Reference build")
    result: dict[str, Any] = {
        "mainSkill": (summary.get("mainSkill") or {}).get("name"),
        "metrics": _metrics(bridge.call("output")["player"]),
        "skills": _skills_by_name(bridge.call("all_skills")["skills"]),
        "unsupportedLines": {
            item["slot"]: item["unsupportedLines"] for item in bridge.call("items")["items"] if item.get("unsupportedLines")
        },
        "uniques": sorted(
            {item["title"] or item["name"] for item in bridge.call("items")["items"] if item.get("rarity") == "UNIQUE"}
        ),
        "notables": sorted(node["name"] for node in bridge.call("tree_allocated", notablesOnly=True)["nodes"] if node.get("name")),
    }
    if convert:
        try:
            conversion = bridge.call("tree_convert")
        except BridgeError as exc:
            if "cannot convert the passive tree" not in str(exc):
                raise
            result["treeConversionWarning"] = str(exc)
        else:
            if conversion["converted"]:
                result["latestTree"] = {"conversion": conversion, "metrics": _metrics(bridge.call("output")["player"])}
    return result


def metric_changes(before: dict[str, float], after: dict[str, float], threshold_pct: float = 0.5) -> dict[str, Any]:
    changes = {}
    for key in sorted(set(before) | set(after)):
        old, new = before.get(key), after.get(key)
        if old is None or new is None:
            changes[key] = {"before": old, "after": new}
            continue
        if old == new:
            continue
        percent = (new - old) / abs(old) * 100 if old else None
        if percent is None or abs(percent) >= threshold_pct:
            changes[key] = {"before": old, "after": new, "percent": round(percent, 2) if percent is not None else None}
    return changes


def compare_measurements(before: dict[str, Any], after: dict[str, Any], threshold_pct: float = 0.5) -> dict[str, Any]:
    result: dict[str, Any] = {"metrics": metric_changes(before["metrics"], after["metrics"], threshold_pct)}
    previous_skills = {k: v for k, v in before.get("skills", {}).items() if v is not None}
    current_skills = {k: v for k, v in after.get("skills", {}).items() if v is not None}
    for key in list(previous_skills):
        # Older snapshots included PoB's socket group and active skill indices.
        name = re.sub(r"^\d+\.\d+\s+", "", key)
        if name != key and name in current_skills and name not in previous_skills:
            previous_skills[name] = previous_skills.pop(key)
    skills = metric_changes(previous_skills, current_skills, threshold_pct)
    if skills:
        result["skills"] = skills
    if before.get("mainSkill") != after.get("mainSkill"):
        result["mainSkill"] = {"before": before.get("mainSkill"), "after": after.get("mainSkill")}
    unsupported = {
        slot: {
            "nowUnderstood": sorted(set(before.get("unsupportedLines", {}).get(slot, [])) - set(lines)),
            "noLongerUnderstood": sorted(set(lines) - set(before.get("unsupportedLines", {}).get(slot, []))),
        }
        for slot in set(before.get("unsupportedLines", {})) | set(after.get("unsupportedLines", {}))
        for lines in [after.get("unsupportedLines", {}).get(slot, [])]
    }
    unsupported = {slot: change for slot, change in unsupported.items() if change["nowUnderstood"] or change["noLongerUnderstood"]}
    if unsupported:
        result["itemLines"] = unsupported
    if after.get("latestTree"):
        conversion = after["latestTree"]["conversion"]
        result["latestTree"] = {
            "from": conversion["from"],
            "to": conversion["to"],
            "pointsBefore": conversion["pointsBefore"],
            "pointsAfter": conversion["pointsAfter"],
            "lostNodes": [node["name"] for node in conversion["lost"]],
            "metrics": metric_changes(before["metrics"], after["latestTree"]["metrics"], threshold_pct),
        }
    if after.get("treeConversionWarning"):
        result["treeConversionWarning"] = after["treeConversionWarning"]
    return result


# Reference builds -----------------------------------------------------------------


def _ref_files(name: str) -> tuple[Path, Path]:
    if not _NAME.match(name):
        raise ValueError("Reference names use letters, digits, '.', '-' and '_' only.")
    return paths.refs_dir() / f"{name}.xml", paths.refs_dir() / f"{name}.json"


def _read_record(record_file: Path, name: str) -> dict[str, Any]:
    try:
        return json.loads(record_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"name": name, "measurements": {}}


def _write_record(record_file: Path, record: dict[str, Any]) -> None:
    temporary = record_file.with_suffix(".tmp")
    temporary.write_text(json.dumps(record, indent=2), encoding="utf-8")
    temporary.replace(record_file)


def add_ref(name: str, xml: str, source: str | None = None, threshold_pct: float = 0.5) -> dict[str, Any]:
    """Save a build as a reference and measure it under the active version."""
    xml_file, record_file = _ref_files(name)
    paths.refs_dir().mkdir(parents=True, exist_ok=True)
    xml_file.write_text(xml, encoding="utf-8")
    record = _read_record(record_file, name)
    record.update(name=name, source=source, added=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    _write_record(record_file, record)
    return check_refs(names=[name], threshold_pct=threshold_pct)["refs"][0]


def list_refs() -> list[dict[str, Any]]:
    refs = []
    for record_file in sorted(paths.refs_dir().glob("*.json")):
        record = json.loads(record_file.read_text(encoding="utf-8"))
        refs.append(
            {
                "name": record["name"],
                "source": record.get("source"),
                "mainSkill": next(iter(record["measurements"].values()), {}).get("mainSkill"),
                "measuredUnder": sorted(record["measurements"]),
            }
        )
    return refs


def remove_ref(name: str) -> dict[str, Any]:
    removed = []
    for path in _ref_files(name):
        if path.exists():
            path.unlink()
            removed.append(str(path))
    if not removed:
        raise KeyError(f"No reference build named {name!r}.")
    return {"removed": removed}


def check_refs(
    version: str | None = None,
    against: str | None = None,
    threshold_pct: float = 0.5,
    names: list[str] | None = None,
) -> dict[str, Any]:
    """Measure reference builds under a version and compare with an earlier version's numbers."""
    entry = versions.get(version)
    wanted = names or [ref["name"] for ref in list_refs()]
    if not wanted:
        return {"version": entry["id"], "refs": [], "note": "No reference builds. Add one with `poe2 refs add NAME`."}
    reports = []
    with _bridge_for(entry) as bridge:
        for name in wanted:
            xml_file, record_file = _ref_files(name)
            if not xml_file.is_file():
                raise KeyError(f"No reference build named {name!r}.")
            record = _read_record(record_file, name)
            measurement = measure(bridge, xml_file.read_text(encoding="utf-8"), convert=True)
            measurement["measuredAt"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            previous = {k: v for k, v in record["measurements"].items() if k != entry["id"]}
            baseline_id = against or (max(previous, key=lambda k: previous[k].get("measuredAt", "")) if previous else None)
            if against and against not in record["measurements"]:
                raise KeyError(f"Reference {name!r} has no measurement under {against!r}.")
            earlier_same = record["measurements"].get(entry["id"])
            record["measurements"][entry["id"]] = measurement
            _write_record(record_file, record)
            report: dict[str, Any] = {"name": name, "version": entry["id"], "metrics": measurement["metrics"]}
            if baseline_id:
                report["against"] = baseline_id
                report["changes"] = compare_measurements(record["measurements"][baseline_id], measurement, threshold_pct)
                report["status"] = "changed" if any(report["changes"].get(k) for k in ("metrics", "skills", "itemLines", "mainSkill")) else "unchanged"
            else:
                report["status"] = "baseline"
            if earlier_same:
                repeat = metric_changes(earlier_same["metrics"], measurement["metrics"], 0.01)
                report["repeatable"] = not repeat
                if repeat:
                    report["sameVersionDrift"] = repeat
            reports.append(report)
    return {"version": entry["id"], "thresholdPct": threshold_pct, "refs": reports}


# Data diff --------------------------------------------------------------------------


def _limited(items: list[Any], limit: int) -> dict[str, Any]:
    return {"count": len(items), "items": items[:limit]} if len(items) > limit else {"count": len(items), "items": items}


def _cap(value: Any, limit: int) -> Any:
    """Cap every {count, items} list inside a nested result at `limit` items."""
    if isinstance(value, dict):
        if set(value) == {"count", "items"} and isinstance(value["items"], list):
            return {"count": value["count"], "items": value["items"][:limit]}
        return {key: _cap(inner, limit) for key, inner in value.items()}
    return value


def _flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    if isinstance(value, dict):
        flat: dict[str, Any] = {}
        for key, inner in value.items():
            flat.update(_flatten(inner, f"{prefix}.{key}" if prefix else str(key)))
        return flat
    if isinstance(value, list):
        flat = {}
        for index, inner in enumerate(value, start=1):
            flat.update(_flatten(inner, f"{prefix}[{index}]"))
        return flat
    return {prefix: value}


def _field_changes(before: Any, after: Any) -> dict[str, Any]:
    old, new = _flatten(before), _flatten(after)
    return {key: {"before": old.get(key), "after": new.get(key)} for key in sorted(set(old) | set(new)) if old.get(key) != new.get(key)}


def _line_changes(before: list[str], after: list[str]) -> dict[str, Any]:
    return {"removedLines": [l for l in before if l not in after], "addedLines": [l for l in after if l not in before]}


def _unique_keys(uniques: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Uniques by name; names shared by several bases (Grand Spectrum) get the base added."""
    counts: dict[str, int] = {}
    for unique in uniques:
        counts[unique["name"]] = counts.get(unique["name"], 0) + 1
    return {(u["name"] if counts[u["name"]] == 1 else f"{u['name']} ({u['base']})"): u for u in uniques}


def diff_catalogs(old: dict[str, Any], new: dict[str, Any], limit: int = 40) -> dict[str, Any]:
    result: dict[str, Any] = {"treeVersion": {"before": old["treeVersion"], "after": new["treeVersion"]}}

    old_uniques, new_uniques = _unique_keys(old["uniques"]), _unique_keys(new["uniques"])
    changed_uniques = []
    for name in sorted(set(old_uniques) & set(new_uniques)):
        a, b = old_uniques[name], new_uniques[name]
        lines = _line_changes(a["implicits"] + a["explicits"], b["implicits"] + b["explicits"])
        if lines["removedLines"] or lines["addedLines"] or a["base"] != b["base"] or a["levelRequirement"] != b["levelRequirement"]:
            change = {"name": name, **lines}
            if a["base"] != b["base"]:
                change["base"] = {"before": a["base"], "after": b["base"]}
            if a["levelRequirement"] != b["levelRequirement"]:
                change["levelRequirement"] = {"before": a["levelRequirement"], "after": b["levelRequirement"]}
            changed_uniques.append(change)
    result["uniques"] = {
        "added": _limited(sorted(set(new_uniques) - set(old_uniques)), limit),
        "removed": _limited(sorted(set(old_uniques) - set(new_uniques)), limit),
        "changed": _limited(changed_uniques, limit),
    }

    old_gems, new_gems = old.get("gems", {}), new.get("gems", {})
    changed_gems = []
    for gem_id in sorted(set(old_gems) & set(new_gems)):
        fields = _field_changes(old_gems[gem_id], new_gems[gem_id])
        if fields:
            changed_gems.append({"id": gem_id, "name": new_gems[gem_id].get("name", gem_id), "changes": fields})

    def gem_label(catalog, gem_id):
        gem = catalog[gem_id]
        return {"id": gem_id, "name": gem["name"], "support": gem.get("support", False)} if "name" in gem else gem_id

    result["gems"] = {
        "added": _limited([gem_label(new_gems, key) for key in sorted(set(new_gems) - set(old_gems))], limit),
        "removed": _limited([gem_label(old_gems, key) for key in sorted(set(old_gems) - set(new_gems))], limit),
        "changed": _limited(changed_gems, limit),
    }

    changed_nodes = []
    for name in sorted(set(old["nodes"]) & set(new["nodes"])):
        lines = _line_changes(old["nodes"][name]["stats"], new["nodes"][name]["stats"])
        if lines["removedLines"] or lines["addedLines"]:
            changed_nodes.append({"name": name, **lines})
    result["notablesAndKeystones"] = {
        "added": _limited(sorted(set(new["nodes"]) - set(old["nodes"])), limit),
        "removed": _limited(sorted(set(old["nodes"]) - set(new["nodes"])), limit),
        "changed": _limited(changed_nodes, limit),
    }
    return result


def diff_game_data(old: GameData, new: GameData, limit: int = 40) -> dict[str, Any]:
    def item_mods(data: GameData) -> dict[str, dict[str, Any]]:
        return {
            mod_id: mod
            for mod_id, mod in data.mods.items()
            if mod.get("domain") == "item" and mod.get("generation_type") in ("prefix", "suffix")
        }

    old_mods, new_mods = item_mods(old), item_mods(new)
    changed = []
    for mod_id in sorted(set(old_mods) & set(new_mods)):
        a, b = old_mods[mod_id], new_mods[mod_id]
        fields = {}
        if clean_text(a.get("text")) != clean_text(b.get("text")):
            fields["text"] = {"before": clean_text(a.get("text")), "after": clean_text(b.get("text"))}
        if a.get("required_level") != b.get("required_level"):
            fields["level"] = {"before": a.get("required_level"), "after": b.get("required_level")}
        spawn_a = sorted(w["tag"] for w in a.get("spawn_weights", []) if w["weight"] > 0)
        spawn_b = sorted(w["tag"] for w in b.get("spawn_weights", []) if w["weight"] > 0)
        if spawn_a != spawn_b:
            fields["spawnsOn"] = {"before": spawn_a, "after": spawn_b}
        if fields:
            changed.append({"id": mod_id, **fields})

    def describe(mods: dict[str, dict[str, Any]], ids: set[str]) -> list[str]:
        return [f"{mod_id}: {clean_text(mods[mod_id].get('text'))}" for mod_id in sorted(ids)]

    def base_names(data: GameData) -> set[str]:
        return {base["name"] for base_id, base in data.bases.items() if data._is_real_base(base_id, base)}

    old_bases, new_bases = base_names(old), base_names(new)
    return {
        "modifiers": {
            "added": _limited(describe(new_mods, set(new_mods) - set(old_mods)), limit),
            "removed": _limited(describe(old_mods, set(old_mods) - set(new_mods)), limit),
            "changed": _limited(changed, limit),
        },
        "bases": {
            "added": _limited(sorted(new_bases - old_bases), limit),
            "removed": _limited(sorted(old_bases - new_bases), limit),
        },
    }


def diff(
    from_version: str = "previous",
    to_version: str | None = None,
    xml: str | None = None,
    include_data: bool = True,
    threshold_pct: float = 0.5,
    limit: int = 40,
) -> dict[str, Any]:
    """What changed between two data versions, for a build and for the game data."""
    old_entry, new_entry = versions.get(from_version), versions.get(to_version)
    if old_entry["id"] == new_entry["id"]:
        raise ValueError("Both sides are the same version; name two different versions.")
    result: dict[str, Any] = {
        "from": {k: old_entry.get(k) for k in ("id", "pobVersion", "pobCommitDate", "treeVersion", "gameVersion")},
        "to": {k: new_entry.get(k) for k in ("id", "pobVersion", "pobCommitDate", "treeVersion", "gameVersion")},
    }
    # The game data comparison reads RePoE only, so it is made before Path of Building starts. On a
    # patch day the new PoB can fail to start (it was then activated with --force); the bases and
    # modifiers that changed are still reported, with the PoB error instead of the PoB sections.
    game_data = diff_game_data(GameData(Path(old_entry["repoe"])), GameData(Path(new_entry["repoe"])), limit) if include_data else None
    try:
        _diff_with_pob(result, old_entry, new_entry, xml, game_data, threshold_pct, limit)
    except BridgeError as error:
        if game_data is None:
            raise
        result["data"] = _cap(game_data, limit)
        result["pobError"] = (f"{str(error).rstrip('.')}. Uniques, gems, passives and the build were not compared; "
                              "the bases and modifiers below come from the game data alone.")
    result["note"] = (
        "Lists are capped at `limit` entries; counts are complete. Build numbers are PoB's on each side; "
        "latestTree shows the build after PoB's own tree conversion, as the tree selector does it."
    )
    return result


def _diff_with_pob(result: dict[str, Any], old_entry: dict[str, Any], new_entry: dict[str, Any], xml: str | None,
                   game_data: dict[str, Any] | None, threshold_pct: float, limit: int) -> None:
    """The parts of diff() that need Path of Building on both sides, written into result."""
    with ExitStack() as stack:
        old_bridge = stack.enter_context(_bridge_for(old_entry))
        new_bridge = stack.enter_context(_bridge_for(new_entry))
        catalogs = None
        if game_data is not None:
            # Full lists first, so the build section can pick out its own items; capped for display.
            catalogs = diff_catalogs(old_bridge.call("data_catalog"), new_bridge.call("data_catalog"), limit=10**9)
            result["data"] = _cap({**catalogs, **game_data}, limit)
        if xml:
            before = measure(old_bridge, xml)
            after = measure(new_bridge, xml, convert=True)
            build = compare_measurements(before, after, threshold_pct)
            build["before"] = before["metrics"]
            if catalogs:
                uniques, nodes = catalogs["uniques"], catalogs["notablesAndKeystones"]
                build["yourItems"] = {
                    "changedUniques": [u for u in uniques["changed"]["items"] if u["name"].split(" (")[0] in before["uniques"]],
                    "removedUniques": sorted(n for n in uniques["removed"]["items"] if n.split(" (")[0] in before["uniques"]),
                }
                # Allocated notables are named without their ascendancy prefix, so match on the
                # node name after any "Ascendancy: " prefix.
                def short(name: str) -> str:
                    return name.split(": ", 1)[-1]

                build["yourTree"] = {
                    "changedNotables": [n for n in nodes["changed"]["items"] if short(n["name"]) in before["notables"]],
                    "removedNotables": sorted(n for n in nodes["removed"]["items"] if short(n) in before["notables"]),
                }
            result["build"] = build
