"""Check an item copied in Path of Exile 2: which companion searches it lights up, what it does to
the saved build, and whether to equip, keep or sell it.

The companion reads the clipboard only when the player asks for a check. Search terms are
evaluated the way the game's stash search reads them: quoted terms are ANDed, each term must match
some line case-insensitively, and a term starting with ! must match no line.
"""

from __future__ import annotations

import re
import threading
from typing import Any, Callable

from .bridge import BridgeError, PobBridge
from .service import Session

TEXT_LIMIT = 20_000
POB_TIMEOUT = 45.0  # how long the page waits for PoB
# How long one bridge request may take before the bridge gives up and restarts. Longer than
# POB_TIMEOUT, so a slow first start finishes in the background and warms PoB for the next tap.
BRIDGE_TIMEOUT = 180.0
METRICS = ("CombinedDPS", "TotalEHP", "Life", "EnergyShield",
           "FireResist", "ColdResist", "LightningResist", "ChaosResist")
LABELS = {
    "CombinedDPS": "DPS", "TotalEHP": "EHP", "Life": "Life", "EnergyShield": "Energy shield",
    "FireResist": "Fire resistance", "ColdResist": "Cold resistance",
    "LightningResist": "Lightning resistance", "ChaosResist": "Chaos resistance",
}
# An upgrade gains at least this many percent of DPS or EHP and loses at most TOLERANCE of the other.
UPGRADE_PERCENT = 5.0
TOLERANCE_PERCENT = 3.0
KEEP_KINDS = ("keep", "goal", "sell")
NO_BUILD = "No saved build, so there is no build comparison. Load one with poe2 load to compare items."
_NUMBER = r"\d+(?:\.\d+)?"
# A rolled value followed by its tier range, as in 27(21-28)%.
_RANGE = re.compile(rf"({_NUMBER})\((-?{_NUMBER})-(-?{_NUMBER})\)")
_SUFFIX = re.compile(r"\s+\((implicit|rune|enchant|crafted|desecrated|fractured)\)$", re.I)
_PROPERTY = re.compile(r"^[A-Z][A-Za-z' ]{1,40}: ")
_FLAGS = {"Corrupted", "Unidentified", "Mirrored", "Unmodifiable"}


def is_item(text: str) -> bool:
    return any(line.startswith("Item Class: ") for line in text.splitlines())


def item_lines(text: str) -> list[str]:
    """The lines the stash search reads: no separators and no advanced-copy modifier headers."""
    lines = []
    for raw in text.splitlines():
        line = raw.strip()
        if line and not line.startswith("--------") and not line.startswith("{"):
            lines.append(line)
    return lines


def search_terms(regex: str) -> list[str]:
    terms = re.findall(r'"([^"]+)"', regex)
    if not terms and regex.strip():
        terms = regex.split()
    return terms


def search_matches(regex: str, lines: list[str]) -> bool:
    """Whether a quoted stash search highlights an item with these lines.

    Each line is tried as copied and with roll ranges removed, so a term written for 27% also
    finds 27(21-28)%. Raises ValueError when a term is not a valid pattern.
    """
    candidates = list(dict.fromkeys([*lines, *(_RANGE.sub(r"\1", line) for line in lines)]))
    terms = search_terms(regex)
    if not terms:
        return False
    for term in terms:
        negate = term.startswith("!")
        try:
            pattern = re.compile(term.removeprefix("!"), re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"Search term {term!r} is not a valid pattern: {exc}") from None
        present = any(pattern.search(line) for line in candidates)
        if present == negate:
            return False
    return True


def parse_text(text: str, *, modifier_headers: bool = False) -> dict[str, Any]:
    """Read clipboard fields, optionally retaining advanced-copy modifier headers."""
    sections: list[list[str]] = [[]]
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("--------"):
            sections.append([])
        elif line and (modifier_headers or not line.startswith("{")):
            sections[-1].append(line)
    head = sections[0]
    value = {}
    for section in sections:
        for line in section:
            key, sep, rest = line.partition(": ")
            if sep and key in ("Item Class", "Rarity", "Item Level"):
                value.setdefault(key, rest)
    names = [line for line in head if ": " not in line]
    level = value.get("Item Level", "")
    mods = []
    after_level = False
    for section in sections[1:]:
        if any(line.startswith("Item Level: ") for line in section):
            after_level = True
            continue
        if not after_level:
            continue
        header = None
        for line in section:
            if line.startswith("{"):
                header = line
                continue
            if line in _FLAGS or line.startswith("Note: "):
                continue
            if (not modifier_headers or header is None) and _PROPERTY.match(line):
                continue
            suffix = _SUFFIX.search(line)
            row = {"line": _SUFFIX.sub("", line), "kind": suffix.group(1).lower() if suffix else "explicit"}
            if header:
                row["header"] = header
            mods.append(row)
    result = {
        "itemClass": value.get("Item Class"),
        "rarity": value.get("Rarity"),
        "name": names[0] if len(names) > 1 else None,
        "base": names[-1] if names else None,
        "itemLevel": int(level) if level.isdigit() else None,
        "mods": mods,
        "corrupted": any(line == "Corrupted" for section in sections for line in section),
    }
    if modifier_headers:
        result["flags"] = [line for section in sections for line in section if line in _FLAGS]
        result["unrevealed"] = any("unrevealed" in line.casefold()
                                   for section in sections[1:] for line in section)
    return result


def collect_searches(store_factory: Callable[[], Any], vendor_search: Any = None) -> list[dict[str, Any]]:
    """The companion's searches as {kind, name, regex} rows: the selected stash keep search, the saved
    (guided and custom) goals, the saved sell tiers and jackpots, and the current vendor search. A
    search that cannot be compiled is listed with its error instead of a regex."""
    from . import trade_study

    rows: list[dict[str, Any]] = []
    try:
        store = store_factory()
        settings = store.settings
        selected = store.compile()
        rows.append({"kind": "keep", "name": f"Stash keep search · {selected['name']}", "regex": selected["regex"]})
        for key, goal in (settings.get("goals") or {}).items():
            if key == settings.get("selected"):
                continue
            try:
                rows.append({"kind": "goal", "name": goal["name"], "regex": store.compile(key)["regex"]})
            except (OSError, ValueError, KeyError) as exc:
                rows.append({"kind": "goal", "name": goal.get("name", key), "error": str(exc)})
    except Exception as exc:  # noqa: BLE001 - missing game data must not stop the rest of the check
        rows.append({"kind": "keep", "name": "Stash keep search", "error": str(exc)})
    try:
        for target in trade_study.sell_tiers()["targets"]:
            study = target.get("study") or {}
            for tier in study.get("tiers") or []:
                if tier.get("regex"):
                    rows.append({"kind": "sell", "name": f"{target['name']} · {tier['name']}", "regex": tier["regex"]})
            for jackpot in target.get("jackpots") or []:
                if jackpot.get("regex"):
                    rows.append({"kind": "sell", "name": f"{target['name']} · {jackpot['name']}", "regex": jackpot["regex"]})
    except Exception as exc:  # noqa: BLE001 - a broken study file must not stop the rest of the check
        rows.append({"kind": "sell", "name": "Sell tiers", "error": str(exc)})
    if vendor_search is not None:
        # Vendor targets can need several searches (vendor_targets.TargetSearch.cards); each is checked.
        regexes = [card.regex for card in getattr(vendor_search, "cards", ())] or [vendor_search.regex]
        for index, regex in enumerate(regex for regex in regexes if regex):
            part = f" · search {index + 1} of {len(regexes)}" if len(regexes) > 1 else ""
            rows.append({"kind": "vendor", "name": f"Vendor search · levels {vendor_search.band}{part}", "regex": regex})
    return rows


def evaluate(searches: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    lines = item_lines(text)
    results = []
    for row in searches:
        result = {"kind": row["kind"], "name": row["name"], "matched": False}
        if row.get("error"):
            result["error"] = row["error"]
        elif row.get("regex"):
            try:
                result["matched"] = search_matches(row["regex"], lines)
            except ValueError as exc:
                result["error"] = str(exc)
        results.append(result)
    return results


def _percent(row: dict[str, Any]) -> float:
    before, after = float(row.get("before") or 0), float(row.get("after") or 0)
    if before:
        return (after - before) / abs(before) * 100
    return 100.0 if after > before else -100.0 if after < before else 0.0


def build_changes(whatif: dict[str, Any]) -> dict[str, Any]:
    summary = whatif.get("summary") or {}
    changes = []
    for key in METRICS:
        row = summary.get(key)
        if not isinstance(row, dict):
            continue
        before, after = float(row.get("before") or 0), float(row.get("after") or 0)
        changes.append({"key": key, "label": LABELS[key], "before": before, "after": after,
                        "delta": after - before, "percent": round(_percent(row), 1)})
    return {"slot": whatif.get("slot"), "changes": changes}


def upgrade_reason(build: dict[str, Any] | None) -> str | None:
    """A short reason when the build change is a meaningful upgrade, otherwise None."""
    if not build:
        return None
    change = {row["key"]: row["percent"] for row in build["changes"]}
    dps, ehp = change.get("CombinedDPS", 0.0), change.get("TotalEHP", 0.0)
    slot = f" in {build['slot']}" if build.get("slot") else ""
    if dps >= UPGRADE_PERCENT and ehp >= -TOLERANCE_PERCENT:
        return f"DPS {dps:+.0f}%, EHP {ehp:+.0f}%{slot}"
    if ehp >= UPGRADE_PERCENT and dps >= -TOLERANCE_PERCENT:
        return f"EHP {ehp:+.0f}%, DPS {dps:+.0f}%{slot}"
    return None


def verdict(build: dict[str, Any] | None, searches: list[dict[str, Any]]) -> dict[str, str]:
    """Equip a meaningful upgrade, keep what a keep search or sell tier matches, sell the rest."""
    if reason := upgrade_reason(build):
        return {"action": "equip", "label": "Equip", "reason": reason}
    kept = [row["name"] for row in searches if row["matched"] and row["kind"] in KEEP_KINDS]
    if kept:
        more = f" and {len(kept) - 1} more" if len(kept) > 1 else ""
        return {"action": "keep", "label": "Keep", "reason": f"Matches {kept[0]}{more}"}
    reason = "No keep search or sell tier matches"
    if build:
        reason += "; not an upgrade for the build"
    if any(row["matched"] and row["kind"] == "vendor" for row in searches) and not build:
        reason += "; it matches the vendor search, so compare it with what you wear"
    return {"action": "sell", "label": "Sell", "reason": reason}


def _first_line(error: Exception) -> str:
    return (str(error).strip().splitlines() or [type(error).__name__])[0][:200]


class PobCheck:
    """One Path of Building session for the companion, started on the first check and reused.

    The session never saves: the saved build is only read, and it is reloaded when the file changes,
    for example after an agent equips an item through the MCP server. Calls block, so run them on a
    worker thread.
    """

    def __init__(self, timeout: float = POB_TIMEOUT, session_factory: Callable[[], Session] | None = None) -> None:
        self.timeout = timeout
        self._factory = session_factory or (
            lambda: Session(PobBridge(request_timeout=BRIDGE_TIMEOUT), persist=False))
        self._session: Session | None = None
        self._build_mtime: int | None = None
        self._lock = threading.Lock()

    def run(self, text: str) -> dict[str, Any]:
        """{item, whatif, notes}: PoB's reading of the item and the build comparison, when possible."""
        if not self._lock.acquire(timeout=self.timeout):
            raise TimeoutError("Path of Building is still busy with the previous check")
        try:
            return self._run(text)
        finally:
            self._lock.release()

    def _run(self, text: str) -> dict[str, Any]:
        if self._session is None:
            self._session = self._factory()
        session = self._session
        try:
            item = session.call("parse_item", text=text)
        except BridgeError as exc:
            return {"item": None, "whatif": None,
                    "notes": [f"Path of Building could not read the item: {_first_line(exc)}"]}
        try:
            mtime = session.state_file.stat().st_mtime_ns
        except OSError:
            return {"item": item, "whatif": None, "notes": [NO_BUILD]}
        if mtime != self._build_mtime:
            session.loaded = False  # the saved build changed since it was loaded here
            self._build_mtime = mtime
        try:
            whatif = session.call("item_whatif", text=text, metrics=list(METRICS))
        except BridgeError as exc:
            return {"item": item, "whatif": None, "notes": [f"No build comparison: {_first_line(exc)}"]}
        return {"item": item, "whatif": whatif, "notes": []}

    def close(self) -> None:
        if self._session is not None:
            self._session.close()


def describe_item(text: str, pob_item: dict[str, Any] | None) -> dict[str, Any]:
    """The parsed item for the page: the clipboard's own fields, with PoB's mod lines when it read them."""
    item = parse_text(text)
    item["unsupported"] = None
    item["parsedBy"] = "text"
    if pob_item:
        item["parsedBy"] = "pob"
        item["rarity"] = item["rarity"] or (pob_item.get("rarity") or "").title() or None
        item["name"] = item["name"] or pob_item.get("title")
        item["base"] = item["base"] or pob_item.get("base")
        lines = pob_item.get("modLines")
        if isinstance(lines, list):
            copied = item["mods"]
            # PoB writes a ranged roll as "+(1-2)" without the value, so show the copied line
            # when both readings list the same mods.
            same = len(copied) == len(lines)
            item["mods"] = [{"line": copied[index]["line"] if same else row.get("line", ""),
                             "kind": row.get("kind", "explicit"),
                             "understood": bool(row.get("understood"))} for index, row in enumerate(lines)]
        item["unsupported"] = list(pob_item.get("unsupportedLines") or [])
    return item


def report(text: str, searches: list[dict[str, Any]], pob: dict[str, Any] | None,
           notes: list[str] | None = None) -> dict[str, Any]:
    """The whole check: parsed item, matched searches, build change, verdict and notes."""
    notes = list(notes or [])
    pob = pob or {}
    notes.extend(pob.get("notes") or [])
    build = build_changes(pob["whatif"]) if pob.get("whatif") else None
    matched = evaluate(searches, text)
    return {
        "checked": True,
        "item": describe_item(text, pob.get("item")),
        "searches": matched,
        "build": build,
        "verdict": verdict(build, matched),
        "notes": notes,
    }
