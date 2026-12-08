"""Plan a rare item: which wanted modifiers are hardest, where special ones come from, and which blocker helps.

The odds come from the same weighted pool as craft_odds. A blocker is a modifier put on the item on purpose,
by an essence or a desecration, so that the currency used next cannot roll what it blocks: it fills a side,
so additions go to the other side, or it takes a modifier group, so that group's tiers stop rolling.
"""
from __future__ import annotations

import math
import re
from collections import defaultdict
from functools import lru_cache
from itertools import combinations
from pathlib import Path
from typing import Any

from . import crafting, crafting_copy
from .craft_sim import essence_mods, essence_table, replaces
from .crafting_tools import _TIER, CraftItem, _contains, _core, _fmt, _method, _round, _words, rules

DEFAULT_METHODS = ("chaos+whittling", "greater-chaos+whittling")
SIDES = ("prefix", "suffix")
# Blockers checked with the exact odds, after a quick ranking of every placement.
EXACT_CANDIDATES = 6
# Seeded trials per compared item when the exact chain is too large, and the transitions shared by them.
PLAN_TRIALS = 4000
PLAN_TRANSITIONS = 12_000_000
_RUNE_NAME = re.compile(r'^\t\["(.+)"\] = \{$')
_RUNE_SLOT = re.compile(r'^\t\t\["(.+)"\] = \{$')
_RUNE_LINE = re.compile(r'^\t\t\t\t"(.+)",$')
_UNLOCK = re.compile(r"Can roll (\w+) modifiers")
WHITTLE_NOTE = ("An unrevealed desecrated modifier counts as level 1 (PoE2 wiki, Omen of Whittling), so Whittling "
                "removes it first: reveal a desecrated blocker before whittling.")


@lru_cache(maxsize=2)
def rune_table(pob_dir: Path) -> dict[str, dict[str, list[str]]]:
    """Rune and soul core names to the lines they give per slot, from Path of Building's ModRunes.lua."""
    try:
        text = (Path(pob_dir) / "src" / "Data" / "ModRunes.lua").read_text(encoding="utf-8")
    except OSError:
        return {}
    table: dict[str, dict[str, list[str]]] = {}
    name = slot = None
    for line in text.splitlines():
        if found := _RUNE_NAME.match(line):
            name, slot = found[1], None
        elif name and (found := _RUNE_SLOT.match(line)):
            slot = found[1]
            table.setdefault(name, {})[slot] = []
        elif name and slot and (found := _RUNE_LINE.match(line)):
            table[name][slot].append(found[1])
    return table


def _slot_fits(item: CraftItem, slot: str) -> bool:
    item_class = item.base["item_class"].casefold()
    return slot.replace(" ", "_") in item.tags or slot == item_class or slot + "s" == item_class


def unlocks(item: CraftItem, runes: dict) -> dict[str, str]:
    """Runes for this slot that let the base roll another modifier pool, as rune name to spawn tag."""
    found = {}
    for name, slots in runes.items():
        for slot, lines in slots.items():
            for line in lines:
                if _slot_fits(item, slot) and (match := _UNLOCK.fullmatch(line)):
                    found[name] = match[1].casefold()
    return found


def _split(selector: str) -> tuple[str, int | None]:
    """The modifier words of a selector and its tier, if it names one."""
    tier = _TIER.fullmatch(selector.strip())
    if not tier:
        return selector.strip(), None
    return (tier[2] or tier[3]).strip(), int(tier[1] or tier[4])


def _matching(item: CraftItem, query: str, rank: int | None, affixes) -> list:
    """Affixes whose line has the query's words, best rank first within their family, up to the rank."""
    needle = _words(query)
    found = [a for a in affixes if _contains(needle, item.line(a)) or any(_words(g) == needle for g in a.family[1])]
    families = defaultdict(list)
    for affix in found:
        families[affix.family].append(affix)
    kept = []
    for family in families.values():
        family.sort(key=lambda a: -a.level)
        kept.extend(a for number, a in enumerate(family, 1) if rank is None or number <= rank)
    return kept


def _rank_of(item: CraftItem, affix) -> int | None:
    """The natural tier with the same line, so an essence's modifier can be compared with the tiers."""
    if affix in item.ranks:
        return item.ranks[affix]
    line = item.line(affix)
    return next((rank for other, rank in item.ranks.items() if item.line(other) == line), None)


def _desecrated(item: CraftItem) -> list:
    return [item.make_affix(key, mod) for key, mod in item.game.mods.items()
            if mod.get("domain") == "desecrated" and mod.get("generation_type") in SIDES
            and item.game.spawn_weight(mod, item.tags) > 0]


def _bone(item: CraftItem) -> str:
    return next((name for name, classes in rules()["bones"]["classes"].items() if item.base["item_class"] in classes),
                "Bone")


def _lord_omen(item: CraftItem, affix) -> str | None:
    """The omen that makes a desecration show this lord's modifiers. Only Jawbones and Collarbones take one."""
    if _bone(item) not in ("Jawbone", "Collarbone"):
        return None
    tags = set(item.game.mods[affix.id].get("implicit_tags", ()))
    return next((effect["name"] for effect in rules()["omens"].values() if effect.get("lord") in tags), None)


def _share(item: CraftItem, tiers, side: str, method: crafting.Method) -> float | None:
    """The chance that one roll on this side, on an empty item, is one of these tiers."""
    if any(a.weight is None for a in tiers):
        return None
    eligible = [a for a in item.pool.eligible((), method) if a.side == side]
    total = sum(a.weight or 0 for a in eligible)
    hit = sum(a.weight or 0 for a in eligible if a in tiers)
    return hit / total if total and hit else (0.0 if total else None)


def _select(item: CraftItem, selector: str, pool) -> list:
    """The tiers a selector names, also when its words are in another order ("projectile level") or when it
    names the plain modifier among longer variants ("spell level" is not the Cold Spell one)."""
    try:
        tiers = item.select(selector, pool)
    except ValueError as exc:
        ambiguous, tiers = exc, []
    else:
        ambiguous = None
    if tiers:
        return tiers
    query, rank = _split(selector)
    words = set(_core(query))
    loose = [a for a in pool if words and words <= set(_core(item.line(a)))]
    extra = {a.family: len(set(_core(item.line(a))) - words) for a in loose}
    fewest = [family for family, count in extra.items() if count == min(extra.values(), default=0)]
    if len(fewest) != 1:
        if ambiguous:
            raise ambiguous
        return []
    loose = sorted((a for a in loose if a.family == fewest[0]), key=lambda a: -a.level)
    return loose[:rank] if rank else loose


def _alloys(item: CraftItem, query: str) -> list[dict]:
    """Verisium alloy modifiers with the query's words. The game data does not say which alloy or item class
    gives each one, so they are offered by text and item level only."""
    words = set(_core(query)) - {"and", "of", "the", "with"}
    found = []
    for key, mod in item.game.mods.items():
        if not key.startswith("Alloy") or mod.get("required_level", 0) > item.level:
            continue
        affix = item.make_affix(key, mod)
        if words and words <= set(_core(item.line(affix))):
            found.append({"modifier": item.line(affix), "side": affix.side, "level": affix.level, "affix": affix})
    return found


def _missing(item: CraftItem, selector: str) -> bool:
    try:
        return not _select(item, selector, item.natural)
    except ValueError:
        return True


def _unlocked(item: CraftItem, selector: str, method: crafting.Method, unlocked: dict) -> list[dict]:
    """The wanted modifier in a pool a rune opens, with its tier levels and the chance per roll there."""
    found = []
    own = {a.id for a in item.natural}
    for rune, (tag, other) in unlocked.items():
        try:
            tiers = _select(other, selector, [a for a in other.natural if a.id not in own])
        except ValueError:
            continue
        if not tiers:
            continue
        legal = frozenset(a for a in tiers if a.level <= item.level)
        found.append({"rune": rune, "pool": tag, "side": tiers[0].side, "modifier": other.line(min(tiers, key=lambda a: a.level)),
                      "minItemLevel": min(a.level for a in tiers),
                      "chance": _share(other, legal, tiers[0].side, method) if legal else None,
                      "rollable": bool(legal)})
    return found


def analyse(item: CraftItem, selector: str, method: crafting.Method, essences: dict, desecrated: list,
            runes: dict, unlocked: dict | None = None) -> dict[str, Any]:
    """Where one wanted modifier can come from on this base, and how rare its natural roll is."""
    query, rank = _split(selector)
    row: dict[str, Any] = {"want": selector}
    try:
        tiers = _select(item, selector, item.natural)
    except ValueError as exc:
        row["problem"] = str(exc)
        tiers = []
    if not tiers and unlocked:
        row["runeUnlocks"] = _unlocked(item, selector, method, unlocked)
        if row["runeUnlocks"]:
            row.pop("problem", None)
    # An ambiguous name already matches natural modifiers; an alloy would be a guess.
    row["alloys"] = [] if tiers or "problem" in row else _alloys(item, query)
    legal = frozenset(a for a in tiers if a.level <= item.level)
    row["tiers"] = legal
    if tiers:
        row["side"] = tiers[0].side
        row["ranks"] = sorted(item.ranks[a] for a in legal)
        if not legal:
            row["needsItemLevel"] = min(a.level for a in tiers)
        else:
            row["chance"] = _share(item, legal, row["side"], method)
    acceptable = {item.line(a) for a in legal}
    families = {a.family for a in tiers}

    family_lines = {item.line(a) for a in item.natural if a.family in families}

    def same(affix) -> bool:
        # The natural modifier's own family or one of its lines (an essence's own copy of a tier), or, when
        # the base has none, the same words.
        if families:
            return affix.family in families or item.line(affix) in family_lines
        return set(_core(query)) <= set(_core(item.line(affix)))

    row["essences"] = [
        {"essence": name, "modifier": item.line(affix), "side": affix.side, "tier": _rank_of(item, affix),
         "enough": not tiers or item.line(affix) in acceptable, "level": affix.level, "affix": affix}
        for name, affix in essences.items()
        if affix.level <= item.level and (families or _matching(item, query, None, [affix])) and same(affix)]
    row["desecrated"] = [
        {"modifier": item.line(affix), "side": affix.side, "level": affix.level, "omen": _lord_omen(item, affix),
         "affix": affix}
        for affix in _matching(item, query, rank, desecrated) if affix.level <= item.level and same(affix)]
    needle = _words(query)
    row["runes"] = sorted({name for name, slots in runes.items() for slot, lines in slots.items()
                           if _slot_fits(item, slot) and any(_contains(needle, line) for line in lines)})
    if "problem" in row:
        # An ambiguous name; guessing a source for it would name the wrong modifier.
        row["kind"] = "unclear"
        row["essences"], row["desecrated"], row["runes"] = [], [], []
    elif legal:
        row["kind"] = "natural"
        row["minItemLevel"] = min(a.level for a in legal)
    elif row["essences"] and any(e["enough"] for e in row["essences"]):
        row["kind"] = "essence only"
        row["minItemLevel"] = min(e["level"] for e in row["essences"] if e["enough"])
    elif row["desecrated"]:
        row["kind"] = "desecration only"
        row["minItemLevel"] = min(d["level"] for d in row["desecrated"])
    elif row["alloys"]:
        row["kind"] = "alloy only"
        row["side"] = row["alloys"][0]["side"]
        row["minItemLevel"] = min(a["level"] for a in row["alloys"])
    elif any(u["rollable"] for u in row.get("runeUnlocks", ())):
        best = next(u for u in row["runeUnlocks"] if u["rollable"])
        row["kind"] = "rune unlock"
        row["side"], row["chance"], row["minItemLevel"] = best["side"], best["chance"], best["minItemLevel"]
    elif row.get("runeUnlocks"):
        row["kind"] = "higher item level"
        row["side"] = row["runeUnlocks"][0]["side"]
        row["needsItemLevel"] = min(u["minItemLevel"] for u in row["runeUnlocks"])
    elif "needsItemLevel" in row:
        # The base rolls it; a rune adds a separate line and never a tier.
        row["kind"] = "higher item level"
    elif row["runes"]:
        row["kind"] = "rune only"
    else:
        row["kind"] = "not on this base"
    if row["kind"] == "natural":
        row["desecrationOffer"] = _offer(item, legal, row["side"])
    return row


def _offer(item: CraftItem, tiers, side: str) -> dict | None:
    """How often a desecration offers one of these natural tiers. A reveal shows three modifiers: one Abyssal
    one and two from the side's ordinary pool, which an Ancient bone limits to level 40 and up. This counts
    those two draws on an otherwise empty side, so it is an estimate."""
    if any(a.weight is None for a in tiers):
        return None
    minimum = rules()["bones"]["tiers"]["ancient"].get("minimum", 0)
    eligible = [a for a in item.tiers if a.side == side and a.level >= minimum and a.weight]
    total = sum(a.weight for a in eligible)
    hit = sum(a.weight for a in eligible if a in tiers)
    if not total or not hit:
        return None
    per_bone = 1 - (1 - hit / total) ** 2
    return {"bone": f"Ancient {_bone(item)}", "omen": rules()["omens"][f"{side}-necromancy"]["name"],
            "perBone": per_bone, "withEchoes": 1 - (1 - per_bone) ** 2}


def _offer_text(offer: dict) -> str:
    return (f"desecration offers it about 1 in {_fmt(1 / offer['perBone'])} per {offer['bone']} with {offer['omen']} "
            f"(1 in {_fmt(1 / offer['withEchoes'])} with Omen of Abyssal Echoes)")


def _odds_text(chance: float | None) -> str:
    if chance is None:
        return "no Craft of Exile weight"
    if not chance:
        return "cannot roll with this currency"
    return f"1 in {_fmt(1 / chance)} rolls on its side ({_fmt(chance * 100)}%)"


def _summary(item: CraftItem, row: dict) -> str:
    parts = [f"{row['want']}"]
    if row.get("side"):
        parts.append(f"({row['side']})")
    kind = row["kind"]
    if row.get("minItemLevel"):
        parts.append(f"[item level {row['minItemLevel']}+]")
    if kind == "natural":
        parts.append("- " + _odds_text(row.get("chance")))
    elif kind == "rune unlock":
        rune = next(u for u in row["runeUnlocks"] if u["rollable"])
        parts.append(f"- socket {rune['rune']} first (the base can then roll {rune['pool']} modifiers), then "
                     + _odds_text(row.get("chance")))
    elif kind == "higher item level":
        parts.append(f"- needs item level {row['needsItemLevel']}")
    elif kind == "unclear":
        parts.append(f"- {row['problem']}")
    elif kind == "alloy only":
        parts.append("- Verisium alloy: " + "; ".join(f"{a['side']} {a['modifier']}" for a in row["alloys"][:2]))
    else:
        parts.append(f"- {kind}")
    extra = []
    for essence in row["essences"]:
        tier = f"T{essence['tier']}" if essence["tier"] else essence["modifier"]
        extra.append(f"{essence['essence']} gives {tier}" + ("" if essence["enough"] else " (lower than wanted)"))
    if row.get("desecrationOffer"):
        extra.append(_offer_text(row["desecrationOffer"]))
    for found in row["desecrated"][:3]:
        how = f"{_bone(item)} with {found['omen']}" if found["omen"] else _bone(item)
        extra.append(f"desecration ({how}): {found['modifier']}")
    if row["runes"]:
        extra.append("socket " + ", ".join(row["runes"][:3]))
    if extra:
        parts.append("; " + "; ".join(extra))
    return " ".join(parts)


def _source(row: dict):
    """The modifier that would fill this want, for slot and group checks."""
    if row["kind"] == "natural":
        return min(row["tiers"], key=lambda a: a.level)
    if row["kind"] == "essence only":
        return next(e["affix"] for e in row["essences"] if e["enough"])
    if row["kind"] == "desecration only":
        return row["desecrated"][0]["affix"]
    if row["kind"] == "alloy only":
        return row["alloys"][0]["affix"]
    return None


def _conflicts(item: CraftItem, rows: list[dict]) -> list[str]:
    """Wants that cannot all be on one item: too many for a side, two essences, or one modifier group."""
    found = [(row, _source(row)) for row in rows]
    found = [(row, affix) for row, affix in found if affix is not None]
    problems = []
    limit = item.limit("rare")
    for side in SIDES:
        wanted = [row["want"] for row, affix in found if affix.side == side]
        if len(wanted) > limit:
            problems.append(f"Cannot fit: {len(wanted)} {side}es wanted ({', '.join(wanted)}) but a rare holds {limit}.")
    essence = [row["want"] for row in rows if row["kind"] == "essence only"]
    if len(essence) > 1:
        problems.append(f"Cannot fit: an item holds one essence modifier, but {' and '.join(essence)} each need one.")
    for (one, first), (two, second) in combinations(found, 2):
        if first.groups & second.groups:
            problems.append(f"Cannot fit: {one['want']} and {two['want']} share a modifier group, so only one can "
                            "be on the item.")
    return problems


def _order(item: CraftItem, rows: list[dict], method_code: str, table: dict) -> list[str]:
    """A suggested order: special modifiers first or last as they need, the rarest natural one bought."""
    steps = _conflicts(item, rows)
    natural = sorted((r for r in rows if r["kind"] == "natural" and r.get("chance")
                      and not r["tiers"] & set(item.state)), key=lambda r: r["chance"])
    essence = [r for r in rows if r["kind"] == "essence only" or (
        r["kind"] == "natural" and any(e["enough"] for e in r["essences"]))]
    desecrated = [r for r in rows if r["kind"] == "desecration only"]
    if natural:
        hardest = natural[0]
        steps.append(f"Hardest natural roll: {hardest['want']}, {_odds_text(hardest['chance'])}. Start from a base "
                     "that has it, or fracture it once it is on (a Fracturing Orb picks one of 4 or more "
                     "modifiers at random, never a desecrated one, which also does not count towards the 4)."
                     + (f" Or desecrate it last: {_offer_text(hardest['desecrationOffer'])}; it then takes the "
                        "item's one desecrated modifier, so no desecrated placeholder."
                        if hardest.get("desecrationOffer") else ""))
    for r in essence:
        best = next(e for e in r["essences"] if e["enough"])
        when = ("on a rare it replaces a random modifier of that side" if replaces(best["essence"], table)
                else "it turns a magic item with one modifier rare, so start with it")
        steps.append(f"{r['want']}: {best['essence']} gives it for certain ({when}). It then also holds "
                     f"its {best['side']} slot while the rest is rolled.")
    if len(desecrated) > 1:
        steps.append("Only one desecrated modifier fits on an item, but "
                     + " and ".join(r["want"] for r in desecrated) + " all need desecration.")
    for r in desecrated:
        found = r["desecrated"][0]
        how = f"a {_bone(item)} with {found['omen']}" if found["omen"] else f"a {_bone(item)}"
        steps.append(f"{r['want']}: only desecration gives it; use {how} last, when its {found['side']} slot is the "
                     "only one open.")
    for r in rows:
        if r["kind"] == "alloy only":
            steps.append(f"{r['want']}: only a Verisium alloy gives it ({r['alloys'][0]['modifier']}). On a rare it "
                         f"removes a random modifier and adds its own, like a Perfect essence, so add it late with "
                         f"the {'Sinistral' if r['side'] == 'prefix' else 'Dextral'} Crystallisation omen to keep "
                         f"the other side safe. The data does not say which item classes take it; check the alloy.")
        if r["kind"] == "rune unlock":
            rune = next(u for u in r["runeUnlocks"] if u["rollable"])
            steps.append(f"{r['want']}: socket {rune['rune']} before rolling; while it is socketed the base also "
                         f"rolls {rune['pool']} {rune['side']}es, so they dilute the other {rune['side']}es.")
        if r["kind"] == "rune only":
            steps.append(f"{r['want']}: not a modifier on this base. Socket {', '.join(r['runes'][:3])}.")
        elif r["kind"] in ("not on this base", "higher item level"):
            steps.append(f"{r['want']}: cannot be crafted here"
                         + (f"; it needs item level {r['needsItemLevel']}." if r.get("needsItemLevel") else "."))
    rest = [r["want"] for r in natural[1:] if r not in essence]
    if rest:
        steps.append(f"Roll the rest ({', '.join(rest)}) with {method_code}, easiest last.")
    return steps


# Blockers -------------------------------------------------------------------------------------------

def _open(item: CraftItem, state, limit: int) -> dict[str, int]:
    return {side: limit - sum(a.side == side for a in state) for side in SIDES}


def _first_roll(item: CraftItem, state, method: crafting.Method, targets) -> float:
    """Quick ranking: the share of wanted weight among what the method can add after one removal."""
    best = 0.0
    for vacancy, _, chance in item.pool.vacancies(state, method):
        eligible = item.pool.eligible(vacancy, method)
        total = sum(a.weight or 0 for a in eligible)
        if total:
            best += chance * sum(a.weight or 0 for a in eligible if a in targets) / total
    return best


def _whittled_first(item: CraftItem, state, blockers, method: crafting.Method, wanted) -> bool:
    """Whether Whittling would take a blocker before the modifiers it should replace."""
    if not method.lowest:
        return False
    others = [a.level for a in state if a not in item.pool.fractured and a not in wanted and a not in blockers]
    return any(not others or b.level <= min(others) for b in blockers)


def _why_not(item: CraftItem, state, method: crafting.Method, goal: crafting.Goal, keep, wanted: int) -> list[str]:
    """Plain reasons the currency cannot finish this item as it is."""
    reasons = []
    if method.additions == 1 and len(state) < wanted:
        reasons.append(f"The item has {len(state)} modifiers and {wanted} are wanted. Chaos keeps the count, "
                       "so add modifiers first (an Exalted Orb, an essence or a desecration).")
    if method.lowest:
        lowest = [a for _, a in item.pool.removals(state, method)]
        lost = [a for a in lowest if a in keep]
        if lost:
            names = ", ".join(f"{item.line(a)} (level {a.level})" for a in lost)
            reasons.append(f"Whittling removes the lowest-level modifier first, and that is {names}, which you "
                           "want to keep. Fracture it, or use plain Chaos or an erasure omen instead.")
    for choices in goal.choices:
        if choices.isdisjoint(state):
            taken = [a for a in state if a in keep and any(a.groups & t.groups for t in choices)]
            if taken:
                reasons.append(f"{item.line(taken[0])} takes the group a wanted tier needs.")
    return reasons


def _describe_blocker(item: CraftItem, affix, sources: dict) -> str:
    how = sources.get(affix)
    return f"{affix.side} {item.line(affix)} ({how})" if how else f"{affix.side} {item.line(affix)}"


def _result(odds: dict) -> dict[str, Any]:
    policy = odds.get("stopOnLoss") or odds.get("continue") or {}
    success, mean = policy.get("success"), policy.get("mean")
    per = mean / success if success and mean is not None else None
    return {"success": success, "uses": mean, "usesPerSuccess": per, "next": odds.get("next"),
            "calculation": policy.get("calculation"), "success95": policy.get("success95"),
            "unavailable": odds.get("unavailable")}


def _line(label: str, result: dict, baseline: dict | None) -> str:
    if result.get("unavailable"):
        return f"{label}: {result['unavailable']}"
    parts = []
    if result["success"] is not None:
        low, high = result.get("success95") or (None, None)
        spread = f" ({_fmt(low * 100)}-{_fmt(high * 100)}%)" if low is not None and result["success"] < 1 else ""
        parts.append(f"{_fmt(result['success'] * 100)}%{spread} reach the goal")
    if result["usesPerSuccess"] is not None:
        parts.append(f"about {_fmt(result['usesPerSuccess'])} uses per success")
        if baseline and baseline.get("usesPerSuccess"):
            ratio = baseline["usesPerSuccess"] / result["usesPerSuccess"]
            parts.append(f"{_fmt(ratio)}x as good as no blocker")
    if result.get("keptAtRisk"):
        parts.append(f"the essence removes a kept modifier {_fmt(result['keptAtRisk'] * 100)}% of the time")
    if result.get("next"):
        parts.append(f"{_fmt(result['next'] * 100)}% on the next use")
    return f"{label}: " + (", ".join(parts) if parts else "no estimate")


def blockers(item: CraftItem, method_code: str, rows: list[dict], essences: dict, desecrated: list,
             calculation: dict, table: dict) -> dict[str, Any]:
    """Compare the item as it is with the item plus a blocker or two, for one removal currency."""
    method, _, unavailable = _method(item, method_code)
    if unavailable:
        return {"method": method_code, "unavailable": unavailable}
    if not method.removes:
        return {"method": method_code, "unavailable": "Blockers matter for currency that removes and adds again."}
    state = item.state
    natural = [r for r in rows if r["kind"] == "natural" and r["tiers"]]
    missing = [r for r in natural if not (r["tiers"] & set(state))]
    if not missing:
        return {"method": method_code, "answer": "Every natural wanted modifier is already on the item."}
    goal = crafting.Goal(tuple(frozenset(r["tiers"]) for r in natural))
    wanted = frozenset().union(*(r["tiers"] for r in natural))
    targets = frozenset().union(*(r["tiers"] for r in missing))
    keep = frozenset(a for a in state if a in wanted or a in item.pool.fractured)
    need = defaultdict(int)
    for r in missing:
        need[r["side"]] += 1

    # Fixed modifiers a rare item can take on purpose. A desecration adds one to an open slot of the side
    # its necromancy omen names, and is revealed before whittling. A Perfect essence replaces a random
    # removable modifier of the side its crystallisation omen names. Other essences only turn a magic
    # item rare, so they are no blockers here.
    sources: dict = {}
    for name, affix in essences.items():
        if affix.level <= item.level and replaces(name, table):
            sides = rules()["omens"][f"{affix.side}-crystallisation"]["name"]
            sources.setdefault(affix, f"{name} with {sides}")
    for affix in desecrated:
        if affix.level <= item.level:
            omens = [rules()["omens"][f"{affix.side}-necromancy"]["name"], _lord_omen(item, affix)]
            sources.setdefault(affix, f"{_bone(item)} with " + " and ".join(o for o in omens if o) + ", revealed")
    # A desecration also offers ordinary modifiers, and any revealed one is a placeholder. The highest-level one
    # per side that blocks nothing wanted stands for them: Whittling removes it last.
    wanted_groups = 0
    for r in rows:
        for a in r["tiers"]:
            wanted_groups |= a.groups
    necro_minimum = rules()["bones"]["tiers"]["ancient"].get("minimum", 0)
    for side in SIDES:
        free = [a for a in item.tiers if a.side == side and a.level >= necro_minimum
                and not a.groups & wanted_groups and a not in state]
        if free:
            top = max(free, key=lambda a: (a.level, a.id))
            omen = rules()["omens"][f"{side}-necromancy"]["name"]
            sources.setdefault(top, f"{_bone(item)} with {omen}, keeping an ordinary revealed modifier "
                                    f"(the higher its level the later Whittling removes it)")
    swaps = {affix for affix, how in sources.items() if "Crystallisation" in how}
    special = {e["affix"] for r in rows for e in (*r["essences"], *r["desecrated"])
               if r["kind"] != "natural" and e.get("enough", True)}

    def place(extra):
        """The item after the blockers go on, and the chance the essence's removal spares kept modifiers."""
        result, spared = list(state), 1.0
        for affix in extra:
            if affix in swaps:
                removable = [a for a in result if a.side == affix.side and a not in item.pool.fractured]
                junk = [a for a in removable if a not in keep and a not in extra]
                if not junk:
                    return None, 0.0
                spared *= len(junk) / len(removable)
                result.remove(min(junk, key=lambda a: a.level))
            result.append(affix)
        return tuple(result), spared

    def placeable(extra) -> bool:
        if sum(a in swaps for a in extra) > 1 or sum(a not in swaps for a in extra) > 1:
            return False  # One desecrated and one essence modifier at most.
        candidate, spared = place(extra)
        if candidate is None or not item.valid_state(candidate):
            return False
        # Modifiers the currency may remove free their slot; kept ones and blockers do not.
        room = _open(item, [a for a in candidate if a in keep or a in extra], method.limit)
        if any(room[side] < count for side, count in need.items()):
            return False
        blocked = 0
        for a in extra:
            blocked |= a.groups
        return all(any(not t.groups & blocked for t in r["tiers"]) for r in missing)

    singles = [(a,) for a in sources if a not in state and placeable((a,))]
    scored = []
    for extra in singles:
        candidate, _ = place(extra)
        unsafe = _whittled_first(item, candidate, extra, method, wanted)
        scored.append((not any(a in special for a in extra), unsafe, -_first_roll(item, candidate, method, targets), extra))
    scored.sort(key=lambda row: row[:3])

    def effect(extra) -> tuple:
        """What a blocker changes for the currency: its side, its level and the pool weight it blocks."""
        blocked = 0
        for a in extra:
            blocked |= a.groups
        return (tuple(sorted((a.side, a.level) for a in extra)), any(a in special for a in extra),
                frozenset(a for a in item.pool.tiers if a.groups & blocked), any(a in swaps for a in extra))

    alike: dict[tuple, list] = {}
    for row in scored:
        if not row[1]:
            alike.setdefault(effect(row[3]), []).append(row[3])
    top = [group[0] for group in alike.values()][:EXACT_CANDIDATES]
    others = {group[0]: len(group) - 1 for group in alike.values()}
    pairs = [one + other for one, other in combinations(top[:4], 2) if placeable(one + other)
             and not _whittled_first(item, place(one + other)[0], one + other, method, wanted)]
    choices = (*top, *pairs[:2])
    # Blockers change a whittle's chance by a few percent, which 128 trials cannot tell apart.
    budget = dict(calculation, trials=PLAN_TRIALS, minimum_hits=PLAN_TRIALS,
                  transition_budget=PLAN_TRANSITIONS // (len(choices) + 1))

    baseline = _result(crafting.odds(item.pool, state, method, goal, keep, budget))
    why = _why_not(item, state, method, goal, keep, len(natural))
    options = []
    for extra in choices:
        candidate, spared = place(extra)
        result = _result(crafting.odds(item.pool, candidate, method, goal, keep | frozenset(extra), budget))
        if spared < 1 and (success := result["success"]) is not None:
            # A Perfect essence that removes a kept modifier ends the attempt before any roll.
            success *= spared
            result.update(success=success, success95=None, keptAtRisk=1 - spared,
                          usesPerSuccess=result["uses"] / success if success and result["uses"] else None)
        label = " + ".join(_describe_blocker(item, a, sources) for a in extra)
        if others.get(extra):
            label += f" (or any of {others[extra]} more that block the same, at the same level)"
        options.append((result, label, extra))
    options.sort(key=lambda row: (row[0]["usesPerSuccess"] is None, row[0]["usesPerSuccess"] or math.inf))
    unsafe = [_describe_blocker(item, row[3][0], sources) for row in scored if row[1]][:3]
    result: dict[str, Any] = {
        "method": method_code,
        "baseline": _line("As it is", baseline, None),
        "options": [_line(label, outcome, baseline) for outcome, label, _ in options],
    }
    if options and baseline.get("usesPerSuccess") and options[0][0]["usesPerSuccess"] and \
            options[0][0]["usesPerSuccess"] < baseline["usesPerSuccess"]:
        result["answer"] = f"Best blocker for {method_code}: {options[0][1]}."
    elif options:
        result["answer"] = f"No blocker beats the item as it is for {method_code}."
    else:
        result["answer"] = "No essence or desecrated modifier can go on as a blocker without taking a wanted slot or group."
    if why:
        result["why"] = why
    if unsafe:
        result["whittledFirst"] = unsafe
    result["rows"] = [(outcome, label) for outcome, label, _ in options]
    result["baselineRow"] = baseline
    return result


def craft_plan(game, pob_dir: Path, item: Any, want: list[str], methods: list[str] | None = None,
               item_level: int | None = None, fractured: list[str] | None = None,
               detail: str = "compact") -> dict[str, Any]:
    """Rank wanted modifiers by rarity, name their special sources, suggest an order and the best blocker."""
    if not want:
        raise ValueError("List the wanted modifiers in want, such as [\"cold res T1\", \"maximum mana T2\"].")
    if detail not in ("compact", "full"):
        raise ValueError("Choose compact or full detail.")
    if isinstance(item, str) and "\n" not in item:
        item = {"base": item, "rarity": "rare", "item_level": item_level or 82}
    elif isinstance(item, dict):
        item = {"rarity": "rare", **item}
        if item_level is not None:
            item["item_level"] = item_level
        item.setdefault("item_level", 82)
    socketed = item.pop("runes", []) if isinstance(item, dict) else []
    if isinstance(socketed, str):
        socketed = [socketed]
    runes = rune_table(Path(pob_dir))
    try:
        probe = CraftItem(game, item, fractured=fractured or ())
        opened = unlocks(probe, runes)
        unknown = [name for name in socketed if name not in opened]
        if unknown:
            raise ValueError(f"{', '.join(unknown)} opens no modifier pool on {probe.base['name']}. "
                             f"Runes that do: {', '.join(sorted(opened)) or 'none'}.")
        extra = {opened[name] for name in socketed}
        current = CraftItem(game, item, fractured=fractured or (), extra_tags=extra) if extra else probe
    except crafting_copy.AmbiguousCopy as exc:
        return {"answer": str(exc), "modifiers": exc.recognised, "alternatives": exc.alternatives}
    if current.rarity != "rare":
        raise ValueError("Plan from a rare item, or give only the base name.")
    codes = list(dict.fromkeys(methods or DEFAULT_METHODS))
    first, _, unavailable = _method(current, codes[0])
    if unavailable:
        raise ValueError(f"{codes[0]}: {unavailable}")
    table = essence_table(Path(pob_dir))
    essences = essence_mods(current, table)
    desecrated = _desecrated(current)
    # Pools a rune would open, built only when a want is missing from the item's own pool.
    unlocked = {}
    if any(_missing(current, selector) for selector in want):
        unlocked = {name: (tag, CraftItem(game, item, fractured=fractured or (), extra_tags=current.tags | {tag}))
                    for name, tag in opened.items() if tag not in current.tags}
    rows = [analyse(current, selector, first, essences, desecrated, runes, unlocked) for selector in want]
    if not methods:
        # Erasure keeps the other side's modifiers, which is where a blocker on that side pays.
        open_sides = {r["side"] for r in rows if r["kind"] == "natural" and not (r["tiers"] & set(current.state))}
        if len(open_sides) == 1:
            codes.append(f"greater-chaos+{open_sides.pop()}-erasure")
    # Modifiers that cannot be rolled come first: they decide the plan before any odds do.
    ranked = sorted(rows, key=lambda r: (r["kind"] == "natural", r.get("chance") if r.get("chance") is not None else 1))
    calculation = dict(rules()["calculation"])
    calculation["max_transitions"] //= max(1, len(codes))
    plans = []
    unweighted = [r["want"] for r in rows if r["kind"] in ("natural", "rune unlock") and r.get("chance") is None
                  and not (r["tiers"] & set(current.state))]
    if current.state and not unweighted:
        plans = [blockers(current, code, rows, essences, desecrated, calculation, table) for code in codes]
    blocker_text = (f"Craft of Exile has no weight for {', '.join(unweighted)}, so blockers cannot be scored."
                    if unweighted else "Give the item as it is now (base with mods) to compare blockers for the next "
                    "rolls.")
    needed = [r for r in rows if r.get("minItemLevel") or r.get("needsItemLevel")]
    floor = max(needed, key=lambda r: r.get("minItemLevel") or r["needsItemLevel"]) if needed else None
    result: dict[str, Any] = {
        "base": current.base["name"], "itemLevel": current.level, "methods": codes,
        "minItemLevel": floor.get("minItemLevel") or floor["needsItemLevel"] if floor else None,
        "hardestFirst": [_summary(current, r) for r in ranked],
        "order": _order(current, rows, codes[0], table),
        "blockers": [{k: v for k, v in plan.items() if k not in ("rows", "baselineRow")} for plan in plans]
        if plans else blocker_text,
        "modifiers": [current.describe(a) | {"fractured": a in current.fractured} for a in current.state],
        "notes": [*current.notes, WHITTLE_NOTE,
                  "Chances use Craft of Exile weight estimates. A blocker counts only if an essence or a desecration "
                  "can put it on; an item holds one desecrated and one essence modifier."],
    }
    # What is already on the item is no longer the hard part.
    hardest = next((r for r in ranked if not r["tiers"] & set(current.state)), ranked[0])
    lead = (f"Hardest: {hardest['want']}, {_odds_text(hardest.get('chance'))}." if hardest["kind"] == "natural"
            else f"{hardest['want']}: {hardest.get('problem') or hardest['kind']}"
            + ("" if hardest.get("problem") else "."))
    level_text = _conflicts(current, rows)
    if floor:
        level_text.append(f"Minimum item level {result['minItemLevel']} (set by {floor['want']}).")
    result["answer"] = " ".join([lead] + level_text + [plan["answer"] for plan in plans if plan.get("answer")])
    if detail == "full":
        result["wants"] = [{k: v for k, v in r.items() if k != "tiers"} | {
            "essences": [{k: v for k, v in e.items() if k != "affix"} for e in r["essences"]],
            "desecrated": [{k: v for k, v in d.items() if k != "affix"} for d in r["desecrated"]]} for r in rows]
        result["blockerOdds"] = [{"method": plan["method"], "baseline": plan.get("baselineRow"),
                                  "options": [{"blocker": label, **outcome} for outcome, label in plan.get("rows", [])]}
                                 for plan in plans]
    else:
        result.pop("modifiers") if not current.state else None
    return _round(result)
