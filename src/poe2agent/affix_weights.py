"""Optional Craft of Exile estimated affix weights. Never execute the downloaded JS."""
from __future__ import annotations

import json
import math
import re
import urllib.request
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import paths

URL = "https://www.craftofexile.com/json/poe2/main/poec_data.json"
MAX_BYTES = 32 * 1024 * 1024
DEFENCES = {"STR": "str", "DEX": "dex", "INT": "int"}


def cache_path() -> Path:
    return paths.home() / "affix-weights" / "coe.json"


def parse_data(text: str) -> dict:
    text = text.strip()
    if text.startswith("poecd"):
        match = re.match(r"poecd\s*=\s*", text)
        if not match:
            raise ValueError("Invalid Craft of Exile assignment")
        text = text[match.end():].rstrip().removesuffix(";")
    data = json.loads(text)
    if not isinstance(data, dict) or not all(
        isinstance(data.get(key), dict) for key in ("bases", "modifiers", "tiers")
    ):
        raise ValueError("Invalid Craft of Exile data")
    for key in ("bases", "modifiers"):
        if not isinstance(data[key].get("seq"), list):
            raise ValueError(f"Invalid Craft of Exile {key}")
    # Check the nested schema too, so a damaged optional cache cannot break queries.
    try:
        for row in data["bases"]["seq"]:
            str(row["id_base"])
            if not isinstance(row["name_base"], str):
                raise ValueError("Invalid base name")
        for row in data["modifiers"]["seq"]:
            str(row["id_modifier"])
            if (not isinstance(row.get("affix"), str)
                    or not isinstance(row.get("name_modifier", ""), str)):
                raise ValueError("Invalid modifier label or affix")
            groups = _decoded(row.get("modgroups") or "[]")
            if not isinstance(groups, list) or not all(isinstance(g, str) for g in groups):
                raise ValueError("Invalid modgroups")
        for by_base in data["tiers"].values():
            for tiers in by_base.values():
                for tier in tiers:
                    if int(tier["ilvl"]) < 0 or int(tier["weighting"]) < 0:
                        raise ValueError("Negative tier level or weight")
                    for pair in (_decoded(tier["nvalues"]) or []):
                        values = pair if isinstance(pair, list) else [pair, pair]
                        if len(values) != 2 or not all(math.isfinite(float(v)) for v in values):
                            raise ValueError("Invalid tier ranges")
    except (KeyError, TypeError, AttributeError, OverflowError) as exc:
        raise ValueError("Invalid Craft of Exile records") from exc
    return data


def update() -> dict:
    request = urllib.request.Request(URL, headers={"User-Agent": "poe2-agent/0.1"})
    with urllib.request.urlopen(request, timeout=120) as response:
        raw = response.read(MAX_BYTES + 1)
        modified = response.headers.get("Last-Modified")
    if len(raw) > MAX_BYTES:
        raise ValueError("Craft of Exile response is too large")
    data = parse_data(raw.decode("utf-8"))
    stamp = {"fetched": datetime.now(timezone.utc).isoformat(timespec="seconds"),
             "lastModified": modified, "url": URL}
    target = cache_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=target.parent, delete=False, encoding="utf-8") as stream:
        temporary = Path(stream.name)
        try:
            json.dump({"metadata": stamp, "data": data}, stream)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return stamp


def _decoded(value):
    return json.loads(value) if isinstance(value, str) else value


def base_key(name: str) -> tuple[str, str | None]:
    if name == "Shield (DEX)":
        return "Buckler", "dex_armour"
    match = re.fullmatch(r"(.+?) \((STR|DEX|INT|STR/DEX|STR/INT|DEX/INT)\)", name)
    if match:
        defence = "_".join(DEFENCES[token] for token in match[2].split("/")) + "_armour"
        return match[1], defence
    return name, None


def item_key(base: dict) -> tuple[str, str | None]:
    tags = base.get("tags", [])
    if base["item_class"] == "Jewel":
        return base["name"], None
    if base["item_class"] in ("Wand", "Staff"):
        for element, label in (("fire", "Fire"), ("cold", "Ice"), ("lightning", "Lightning"),
                               ("chaos", "Chaos"), ("physical", "Physical")):
            if element + "_implicit_skill" in tags:
                return label + " " + base["item_class"], None
    defence = next((tag for tag in tags if tag in {
        "str_armour", "dex_armour", "int_armour", "str_dex_armour",
        "str_int_armour", "dex_int_armour", "str_dex_int_armour"}), None)
    # Focus has one defence pool and no parenthesized CoE base.
    return base["item_class"], defence if base["item_class"] != "Focus" else None


def _ranges(mod: dict) -> tuple:
    return tuple(sorted((float(s["min"]), float(s["max"])) for s in mod.get("stats", [])))


def _text_key(text: str) -> str:
    from .gamedata import clean_text
    text = clean_text(text).replace("\n", ", ")
    text = re.sub(r"\(-?\d+(?:\.\d+)?--?\d+(?:\.\d+)?\)|-?\d+(?:\.\d+)?", "#", text)
    return " ".join(text.lower().replace("+#", "#").split())


def rarity(share: float) -> str:
    """Family share thresholds in percent: common >=5, uncommon >=1, rare <1."""
    return "common" if share >= 5 else "uncommon" if share >= 1 else "rare"


class AffixWeights:
    def __init__(self, data: dict, metadata: dict):
        self.data = data
        self.metadata = metadata
        self.bases = {base_key(row["name_base"]): str(row["id_base"]) for row in data["bases"]["seq"]}
        self.modifiers = {str(row["id_modifier"]): row for row in data["modifiers"]["seq"]}

    @property
    def source(self) -> str:
        modified = self.metadata.get("lastModified")
        try:
            date = parsedate_to_datetime(str(modified or "")).date().isoformat()
        except (TypeError, ValueError):
            date = str(self.metadata.get("fetched", "unknown date"))[:10]
        return f"Craft of Exile estimates ({date})"

    def mapped(self, game, base: dict, item_level: int = 100) -> dict | None:
        base_id = self.bases.get((base.get("name"), None)) or self.bases.get(item_key(base))
        if base_id is None:
            return None
        candidates, templates = {}, {}
        tags = set(base.get("tags", []))
        for mod_id, mod in game.mods.items():
            if (mod.get("domain") != base.get("domain", "item") or mod.get("is_essence_only")
                    or game.spawn_weight(mod, tags) <= 0):
                continue
            key = (mod.get("generation_type"), tuple(sorted(mod.get("groups", []))),
                   mod.get("required_level", 0), _ranges(mod))
            candidates.setdefault(key, []).append(mod_id)
            template = (key[0], key[2], _text_key(mod.get("text") or ""))
            templates.setdefault(template, []).append(mod_id)
        weights, totals = {}, {"prefix": 0, "suffix": 0}
        matched = unmatched = 0
        unmatched_rows = []
        for coe_id, by_base in self.data["tiers"].items():
            modifier = self.modifiers.get(coe_id, {})
            kind = modifier.get("affix")
            # Other mod groups are essence, corruption, special crafting, etc.
            if kind not in totals or str(modifier.get("id_mgroup", "1")) != "1":
                continue
            groups = tuple(sorted(_decoded(modifier.get("modgroups") or "[]")))
            label = _text_key(modifier.get("name_modifier", ""))
            for tier in by_base.get(base_id, []):
                level, weight = int(tier["ilvl"]), int(tier["weighting"])
                if weight < 0:
                    raise ValueError("Negative affix weight")
                ranges = tuple(sorted(tuple(map(float, pair)) if isinstance(pair, list)
                                      else (float(pair), float(pair))
                                      for pair in (_decoded(tier["nvalues"]) or [])))
                by_text = templates.get((kind, level, label), [])
                if by_text:
                    ids = by_text if len(by_text) == 1 else [
                        mod_id for mod_id in by_text if _ranges(game.mods[mod_id]) == ranges
                    ]
                else:
                    ids = candidates.get((kind, groups, level, ranges), [])
                if len(ids) == 1:
                    matched += 1
                    if level <= item_level:
                        weights[ids[0]] = weights.get(ids[0], 0) + weight
                else:
                    unmatched += 1
                    if level <= item_level:
                        unmatched_rows.append({"side": kind, "groups": groups, "level": level,
                                               "weight": weight, "label": modifier.get("name_modifier", "")})
                if level <= item_level:
                    totals[kind] += weight
        return {"weights": weights, "totals": totals, "matched": matched, "unmatched": unmatched,
                "unmatchedRows": unmatched_rows}

    def annotate(self, game, base: dict, families: list[dict], item_level: int) -> bool:
        mapped = self.mapped(game, base, item_level)
        if mapped is None:
            return False
        for family in families:
            for tier in family["tiers"]:
                if tier["id"] in mapped["weights"]:
                    tier["weight"] = mapped["weights"][tier["id"]]
            # Partial matches must not be presented as a complete family weight.
            if all("weight" in tier for tier in family["tiers"]):
                weight = sum(tier["weight"] for tier in family["tiers"])
                total = mapped["totals"][family["kind"]]
                family.update(weight=weight, share=round(100 * weight / total, 4) if total else 0,
                              weightSource=self.source)
        return True


@lru_cache(maxsize=4)
def _load(path: Path, mtime: int, size: int) -> AffixWeights | None:
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
        data = parse_data(json.dumps(cached["data"]))
        if not isinstance(cached["metadata"], dict):
            return None
        return AffixWeights(data, cached["metadata"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def load() -> AffixWeights | None:
    target = cache_path()
    try:
        stat = target.stat()
    except OSError:
        return None
    return _load(target, stat.st_mtime_ns, stat.st_size)


def status(game=None) -> dict:
    weights = load()
    if weights is None:
        return {"available": False, "path": str(cache_path()),
                "note": "Optional weights missing or invalid. Run poe2 data affix-weights update."}
    result = {"available": True, "path": str(cache_path()), "source": weights.source, **weights.metadata}
    if game is not None:
        coverage = {}
        for base in game.bases.values():
            key = item_key(base)
            label = key[0] + (f" ({key[1]})" if key[1] else "")
            if (label in coverage or not base.get("name") or base.get("domain") != "item"
                    or base.get("release_state", "released") != "released"):
                continue
            mapped = weights.mapped(game, base)
            if mapped:
                coverage[label] = {key: mapped[key] for key in ("matched", "unmatched")}
        result["coverage"] = coverage
        present = {item_key(base) for base in game.bases.values() if base.get("domain") == "item"}
        result["unmappedBases"] = [row["name_base"] for row in weights.data["bases"]["seq"]
                                   if base_key(row["name_base"]) not in present]
    return result


def guided_weights(game, slots: tuple, defence: str | None, mods: list[dict], item_level: int) -> None:
    weights = load()
    if weights is None:
        return
    bases = {}
    for base_id, base in game.bases.items():
        if (game._is_real_base(base_id, base) and base.get("item_class") in slots and base.get("domain") == "item"
                and (defence is None or defence in base.get("tags", []))):
            bases.setdefault(item_key(base), base)
    # A badge is only meaningful for a single base pool.
    if len(bases) != 1:
        return
    base = next(iter(bases.values()))
    families = game.mods_for_base(base["name"], item_level)["families"]
    by_id = {tier["id"]: family for family in families for tier in family["tiers"] if "share" in family}
    def family_key(mod_id):
        source = game.mods[mod_id]
        return (source.get("generation_type"), tuple(sorted(source.get("groups", []))),
                tuple(sorted(stat["id"] for stat in source.get("stats", []))))
    by_family = {family_key(mod_id): family for mod_id, family in by_id.items()}
    for mod in mods:
        family = by_id.get(mod["id"]) or by_family.get(family_key(mod["id"]))
        if family:
            mod.update(weight=family["weight"], share=family["share"],
                       rarity=rarity(family["share"]), weightSource=weights.source)
