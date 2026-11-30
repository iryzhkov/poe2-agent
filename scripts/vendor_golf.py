"""Find the shortest proven pattern for every campaign vendor target (data/vendor_targets.yaml).

The proof is the one tests/test_vendor_targets.py runs: on every line an equipment item can show
(search_plan._corpus for every class, plus every base name), the pattern must match exactly the lines
its full wording (exact) matches, at every level band of the shipped profile and with every minimum
at 1. For a target without a number placeholder the script tries every substring of those lines,
with ^ or $ where it starts or ends the line, and ORs of up to three; for a target with one it keeps
the number and the text before it and golfs the words after it into a piece, an optional .* and a
second piece. Pieces follow mapping_golf.readable: at least four characters, two on each side of
a space, never a space at either end (the game drops spaces at the ends of a quoted search, and a
shorter piece could be inside a rare item's random name).

Run it from the repository root against an installed RePoE export, and copy the suggestions it
prints into the catalogue:

    python scripts/vendor_golf.py [REPOE_DIR]
"""

from __future__ import annotations

import itertools
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import mapping_golf  # noqa: E402
from poe2agent import paths, search_plan, vendor, vendor_targets  # noqa: E402
from poe2agent import search_goals as goals  # noqa: E402
from poe2agent.gamedata import GameData  # noqa: E402

NUMBER = r"\d+(\(\d+-\d+\))?"
PLACEHOLDER = re.compile(r"\{(\w+)\}")


def corpus(data) -> list[str]:
    lines = set()
    for name in goals.SearchGoals(data).classes.values():
        lines.update(search_plan._corpus(data, name))
    lines.update(base["name"].casefold() for base in data.bases.values() if base.get("name"))
    return sorted(lines)


def value_sets() -> list[dict[str, str]]:
    bands = vendor.shipped_profiles()[vendor.DEFAULT_PROFILE]["bands"]
    ones = {name: vendor._at_least(1) for name in vendor_targets.PLACEHOLDERS}
    return [vendor_targets.values(band) for band in bands] + [ones]


def equivalent(pattern: str, target, lines: list[str]) -> bool:
    for values in value_sets():
        try:
            short = re.compile(pattern.format_map(values), re.IGNORECASE)
        except (re.error, KeyError, ValueError, IndexError):
            return False
        full = re.compile(target.exact.replace("#", NUMBER).format_map(values), re.IGNORECASE)
        if any(bool(short.search(line)) != bool(full.search(line)) for line in lines):
            return False
    return bool(re.search(pattern.format_map(value_sets()[-1]), target.example, re.IGNORECASE)) and not re.search(
        pattern.format_map(value_sets()[-1]), target.near_miss, re.IGNORECASE)


def plain(target, lines: list[str]) -> list[str]:
    full = re.compile(target.exact.replace("#", NUMBER), re.IGNORECASE)
    wanted = [line for line in lines if full.search(line)]
    text = "\n" + "\n".join(line for line in lines if not full.search(line)) + "\n"
    best: dict[frozenset, str] = {}
    seen = set()
    for line in wanted:
        for start in range(len(line)):
            for end in range(start + 2, min(len(line), start + 24) + 1):
                piece = line[start:end]
                if not mapping_golf.readable(piece) or re.search(r"[\d()]", piece):
                    continue
                for head, tail in (("", ""), ("^" if start == 0 else None, ""), ("", "$" if end == len(line) else None)):
                    if head is None or tail is None or (head, piece, tail) in seen:
                        continue
                    seen.add((head, piece, tail))
                    if (("\n" if head else "") + piece + ("\n" if tail else "")) in text:
                        continue
                    covered = frozenset(other for other in wanted
                                        if (other.startswith(piece) if head else other.endswith(piece) if tail
                                            else piece in other))
                    pattern = head + goals._literal(piece) + tail
                    if covered not in best or len(pattern) < len(best[covered]):
                        best[covered] = pattern
    everything = frozenset(wanted)
    options = sorted(best.items(), key=lambda item: len(item[1]))[:60]
    found = []
    for size in (1, 2, 3):
        for combo in itertools.combinations(options, size):
            if frozenset().union(*(covered for covered, _ in combo)) == everything:
                found.append("|".join(pattern for _, pattern in combo))
    return sorted(set(found), key=len)


def numbered(target) -> list[str]:
    """Keep the text up to the placeholder; golf the words after it."""
    match = PLACEHOLDER.search(target.pattern)
    if match is None:
        return []
    head = target.pattern[:match.end()]
    words = target.exact[target.exact.index("}") + 1:].removesuffix("$")
    found = set()
    for left in range(1, len(words) + 1):
        first = words[:left]
        if first[-1] == " " and left < len(words):
            continue
        for right in range(0, len(words) - left + 1):
            last = words[len(words) - right:] if right else ""
            for gap in (("",) if not right else (".*", ".+")):
                for end in ("", "$") if right or left == len(words) else ("",):
                    found.add(head + first + gap + last + end)
    return sorted(found, key=len)


def main() -> int:
    directory = Path(sys.argv[1]).expanduser() if len(sys.argv) > 1 else paths.repoe_dir()
    data = GameData(directory)
    lines = corpus(data)
    for key, target in vendor_targets.targets().items():
        candidates = numbered(target) if PLACEHOLDER.search(target.pattern) else plain(target, lines)
        best = next((pattern for pattern in candidates if len(pattern) < len(target.pattern)
                     and equivalent(pattern, target, lines)), None)
        print(f"{key:20} {len(target.pattern):3} {target.pattern!r:42} -> {best and len(best)} {best!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
