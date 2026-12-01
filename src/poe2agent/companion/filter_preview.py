"""Dry compilation and sample comparisons for the Desk filter manager."""

from dataclasses import replace
from difflib import unified_diff

from .. import loot_policy
from ..filter_store import PlanCompiler, base_fields
from ..filters import Filter, FilterError, FilterItem, block_matches, condition_holds
from ..loot_policy_samples import generated_samples
from ..library import MAX_WAYSTONE_TIER, WAYSTONE_TIER_OFFSET
from ..loot_policy_search import PolicySample, compare_policy


def _sample(item):
    rarity = "Currency" if item.item_class == "Stackable Currency" else item.rarity
    lines = [f"Item Class: {item.item_class}", f"Rarity: {rarity}", item.base_type,
             f"Item Level: {item.item_level}"]
    for name, value in (
        ("Quality", f"+{item.quality}%" if item.quality else None),
        ("Stack Size", f"{item.stack_size}/20" if item.stack_size > 1 else None),
        ("Waystone Tier", item.waystone_tier),
        ("Level", item.gem_level),
    ):
        if value:
            lines.append(f"{name}: {value}")
    if item.unidentified_tier:
        lines.append(f"Unidentified (Tier {item.unidentified_tier})")
    if not item.identified and rarity in ("Magic", "Rare"):
        lines.append("Unidentified")
    if item.identified and item.explicit_mods:
        lines.extend(["--------", *item.explicit_mods])
        lines.extend(f'{{ Prefix Modifier "{name}" (Tier: 1) }}' for name in item.explicit_mods)
    return PolicySample(item, lines)


def _sample_bands(before, after, old_shared, new_shared, game, ladder=None, *, quick_mapping=False):
    effective = [loot_policy.effective_policy(p.get("policy", {"overrides": {"mapping": {}}}), s)
                 for p, s in ((before, old_shared), (after, new_shared))]
    boundaries = {1, MAX_WAYSTONE_TIER + 1}
    if not quick_mapping:
        boundaries.update((5, 11, 15, 16))
    for rules in (new_shared,) if quick_mapping else effective:
        for band in rules.get("mapping", {}).get("bands", []):
            boundaries.update((band["from"], band.get("to", MAX_WAYSTONE_TIER + 1)))
    limits = sorted(n for n in boundaries if n <= MAX_WAYSTONE_TIER + 1)
    bands = [] if quick_mapping else [("Campaign", (5, 15, 50))]
    if ladder is not None:
        interludes = {area.act for area in ladder.campaign if area.key.startswith("P")}
        bands = [("Interludes" if not act["act"] or act["act"] in interludes else f"Act {act['act']}",
                  (max(1, act["areaLevels"][1]),))
                 for act in sorted(ladder.acts(), key=lambda row: row["areaLevels"][0])
                 if 0 < act["areaLevels"][1] <= WAYSTONE_TIER_OFFSET] or bands
    if ladder is None:
        for start, end in zip(limits, limits[1:]):
            label = str(start) if start == end - 1 else f"{start}–{end - 1}"
            bands.append((f"Waystone Tier {label}", (WAYSTONE_TIER_OFFSET + start,)))
    wanted = [entry for rules in effective for entry in rules["wanted"]]
    classes = list(dict.fromkeys([
        *(cls for rules in effective for key in ("weapons", "offhand")
          for cls in rules.get("campaign", {}).get(key, [])),
        "Boots", "Body Armours", "Rings",
    ]))
    for label, areas in bands:
        samples = []
        for area in areas:
            probes = [
                FilterItem("Stackable Currency", "Gold", stack_size=size, label=f"Gold ({size})")
                for size in (50, 500)
            ]
            probes.extend(FilterItem("Stackable Currency", name, label=name) for name in (
                "Orb of Transmutation", "Orb of Augmentation", "Exalted Orb", "Divine Orb",
            ))
            probes.extend((
                FilterItem("Uncut Skill Gems", "Uncut Skill Gem", gem_level=19, label="Level 19 Uncut Skill Gem"),
                FilterItem("Rings", "Iron Ring", rarity="Unique"),
            ))
            if area > WAYSTONE_TIER_OFFSET:
                tier = area - WAYSTONE_TIER_OFFSET
                probes.extend(FilterItem("Waystones", f"Waystone (Tier {n})", waystone_tier=n,
                                         label=f"Waystone (Tier {n})") for n in sorted({1, max(1, tier - 1), tier}))
                for wording in ("Tablet", "Fragment", "Relic", "Flask", "Jewel"):
                    candidates = [b for b in game.bases if wording in b["itemClass"] and b["dropLevel"] <= area]
                    if candidates:
                        base = max(candidates, key=lambda b: b["dropLevel"])
                        probes.append(FilterItem(base["itemClass"], base["name"], rarity="Rare"))
            for cls in classes:
                if base := game.best_base(cls, area):
                    probes.extend(FilterItem(cls, base["name"], **base_fields(base), **attrs)
                                  for attrs in (
                                      {"rarity": "Rare"}, {"rarity": "Magic", "label": f"Magic {base['name']}"},
                                      {"quality": 15, "label": f"Quality {base['name']}"},
                                      {"rarity": "Rare", "unidentified_tier": 5, "label": f"Tier 5 {base['name']}"},
                                  ))
            for entry in wanted:
                base = (game.base(entry["base"]) if "base" in entry else
                        game.best_base(entry["class"], area) if "class" in entry else
                        game.base(entry["currency"]) if "currency" in entry else None)
                if base and base["dropLevel"] <= area:
                    probes.append(FilterItem(base["itemClass"], base["name"], **base_fields(base),
                                             rarity=entry.get("rarity", "Normal")))
            unique = {item.name: item for item in probes}
            samples.extend(_sample(replace(item, area_level=area, item_level=area)) for item in unique.values())
        yield label, samples


def _mapping_probes(compiled, previous, game, area):
    tier = area - WAYSTONE_TIER_OFFSET
    probes = [FilterItem("Waystones", f"Waystone (Tier {tier})", rarity=rarity, waystone_tier=tier)
              for rarity in ("Normal", "Magic")]
    for key, rarities in (("Tablet", ("Normal", "Magic")), ("Relic", ("Rare",))):
        base = next((base for base in game.bases if key in base["itemClass"] and base["dropLevel"] <= area), None)
        if base:
            probes.extend(FilterItem(base["itemClass"], base["name"], rarity=rarity) for rarity in rarities)
    checks = (
        ("mapping-spell-wands", "Wand with spell levels"),
        ("jewellery-mod-", "Breach ring with wanted modifiers"),
        ("crafting-exceptional-", "Item level 82 exceptional base"),
        ("reroll-existing-", "Movement speed boots"),
    )
    blocks = [*compiled.blocks, *previous.blocks]
    sample_area = FilterItem("Waystones", "Waystone", area_level=area)
    for name, label in checks:
        for block in blocks:
            if not (block.comment or "").startswith("poe2-agent rule: policy-" + name):
                continue
            if name == "jewellery-mod-" and not set(loot_policy.BREACH_RINGS).intersection(
                    (block.get("BaseType").values if block.get("BaseType") else [])):
                continue
            if any(condition_holds(line, sample_area) is not True for line in block.conditions if line.keyword == "AreaLevel"):
                continue
            sample = next(generated_samples(Filter(blocks=[block]), game), None)
            if sample:
                affixes = block.get("HasExplicitMod")
                if affixes and affixes.values[0].isdigit():
                    sample.explicit_mods = sample.explicit_mods[:int(affixes.values[0])]
                probes.append(replace(sample, area_level=area, label=label))
                break
    return [_sample(replace(probe, area_level=area, item_level=max(probe.item_level, area))) for probe in probes]


def _unmatched_mapping_classes(compiled, game, areas):
    """Check one eligible base per item class and rarity at each band start."""
    unmatched = 0
    conditions = [(block, block.get("Class"), [line for line in block.conditions if line.keyword == "AreaLevel"])
                  for block in compiled.blocks]
    for area in areas:
        classes = {}
        for base in game.bases:
            if base["dropLevel"] <= area:
                classes.setdefault(base["itemClass"], base)
        for item_class, base in classes.items():
            item = FilterItem(item_class, base["name"], area_level=area, item_level=area, **base_fields(base))
            candidates = [block for block, cls, bounds in conditions
                          if (cls is None or condition_holds(cls, item))
                          and all(condition_holds(line, item) for line in bounds)]
            for rarity in ("Normal", "Magic", "Rare"):
                item.rarity = rarity
                if not any(block_matches(block, item)[0] for block in candidates):
                    unmatched += 1
    return unmatched


def _outcome(row):
    result = row["filter"]
    reason = ("Custom rule" if row["customOverride"] else "Base filter" if row["decidedByBase"] else
              loot_policy.display_label(result.get("comment") or ""))
    reason = reason or ("Wanted item" if (row["filterTier"] or row["tier"]) == "wanted" else
                        (row["verdict"] or "").capitalize())
    return {
        "visibility": result["visibility"], "tier": row["filterTier"], "style": result["style"], "reason": reason,
        "verdict": row["verdict"], "searchMatches": row["searchMatches"], "noOpinion": row["noOpinion"],
        "disagreements": [{"filter": "Filter disagrees with policy", "search": "Search disagrees with policy",
                            "mapping-keep": "Mapping keep search matches a hidden item"}.get(code, code)
                          for code in row["disagreements"]], "decidedByBase": row["decidedByBase"],
        "customOverride": row["customOverride"], "unmatched": result["block"] is None,
        **{key: row[key] for key in ("mappingKeep", "mappingKeepNoOpinion") if key in row},
    }


def _coverage(rows):
    return {key: sum(row[key] for row in rows) for key in ("decidedByBase", "customOverride", "unmatched")}


def compile_change(store, ladder, before, after, old_shared, new_shared, *, per_act=False, quick_mapping=False):
    """Check both policies against the same drops and return the proposed filter text."""
    old = PlanCompiler(store, ladder, shared_policy=old_shared)
    new = PlanCompiler(store, ladder, shared_policy=new_shared, track_prices=True)
    bases = {}
    first, second = old.build(before, bases=bases), new.build(after, bases=bases)
    new_text = second[0].render()
    full_coverage = not (per_act or quick_mapping)
    report = new.compile_built(after, second, mapping_coverage=full_coverage, text=new_text)
    bands = list(_sample_bands(before, after, old_shared, new_shared, store.game,
                               ladder if per_act else None, quick_mapping=quick_mapping))
    if quick_mapping:
        areas = set()
        for label, group in bands:
            if not label.startswith("Waystone Tier") or not group:
                continue
            area = group[0].item.area_level
            areas.add(area)
            group.extend(_mapping_probes(second[0], first[0], store.game, area))
        unmatched = _unmatched_mapping_classes(second[0], store.game, sorted(areas))
        if unmatched:
            report["warnings"].append(f"{unmatched} representative mapping drops are unmatched at band starts. Target: 0.")
    if full_coverage:
        # The regression probe checks every block. Keep the interactive preview to distinct shapes.
        representative = {}
        for item in generated_samples(second[0], store.game):
            key = (item.item_class, item.rarity, item.area_level, item.quality, item.sockets,
                   item.identified, item.unidentified_tier, len(item.explicit_mods))
            representative.setdefault(key, _sample(item))
        bands.append(("Generated rule coverage", list(representative.values())))
    samples = [sample for _, group in bands for sample in group]
    baseline = {"policy": {}, **before}
    old_rows = list(map(_outcome, compare_policy(baseline, old, samples, built=first, check_searches=full_coverage)))
    new_rows = list(map(_outcome, compare_policy(after, new, samples, built=second, check_searches=full_coverage)))
    missing = sum(row["unmatched"] for row in new_rows)
    no_opinion = sum(bool(row["noOpinion"]) for row in new_rows)
    if missing:
        report["warnings"].append(f"{missing} preview drops are unmatched. Target: 0.")
    if full_coverage and no_opinion > len(samples) * 0.25:
        report["warnings"].append(f"Searches have no opinion on {no_opinion} of {len(samples)} drops. Target: at most 25%.")
    offset = 0
    preview_bands = []
    for label, group in bands:
        rows = []
        for sample, left, right in zip(group, old_rows[offset:], new_rows[offset:]):
            rows.append({"item": sample.item.name, "areaLevel": sample.item.area_level,
                         "before": left, "after": right, "changed": left != right})
        preview_bands.append({"label": label, "rows": rows})
        offset += len(group)
    old_text = first[0].render()
    raw = "".join(unified_diff(old_text.splitlines(True), new_text.splitlines(True),
                               fromfile="Before", tofile="After"))
    return {
        "plan": after["name"], "output": report["output"], "bands": preview_bands, "rawDiff": raw,
        "consistency": {"samples": len(samples), "beforeDisagreements": sum(bool(r["disagreements"]) for r in old_rows),
                        "afterDisagreements": sum(bool(r["disagreements"]) for r in new_rows),
                        "withoutSearchOpinion": sum(bool(r["noOpinion"]) for r in new_rows)},
        "coverage": {"base": report.get("base"), "before": _coverage(old_rows), "after": _coverage(new_rows)},
        "warnings": report["warnings"], "priceCache": report.get("priceCache", {}),
        "priceSources": report.get("priceSources", {}), "wantedMods": report.get("wantedMods", []),
        "wantedEntries": report.get("wantedEntries", []),
    }, new_text, report["blocks"], new.price_check


def checked_output(store, plan):
    """Resolve only the saved plan's output, under the configured filter directory."""
    path = store._local(plan.get("output") or plan["name"])
    if path.is_symlink():
        raise FilterError("The filter output is a symbolic link.")
    return path
