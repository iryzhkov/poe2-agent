"""Find the shortest proven pattern for every mapping keep entry (data/mapping_mods.yaml).

For a tablet entry it tries every substring of its own modifier lines, shortest first, and keeps the
first one mapping_mods.prove accepts: it must match a line of each modifier the entry names, no line
of any other tablet or waystone modifier and, on the unscoped keep card, no line of any other stash
item. For a waystone total it tries every piece of the property name followed by a wildcard over
": +", with the entry's floor. Substrings never start or end with a space, because the game drops
spaces at the ends of a quoted search.

Run it from the repository root against an installed RePoE export after a game data update, and copy
the suggestions it prints into the catalogue:

    python scripts/mapping_golf.py [REPOE_DIR]
"""

from __future__ import annotations

import itertools
import re
import sys
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from poe2agent import mapping_mods, paths, search_goals as goals  # noqa: E402
from poe2agent.gamedata import GameData  # noqa: E402

CONNECTORS = (".+", r"\D+")
# A rare item's name is two words from a list the RePoE export does not have, so a piece as short as
# "p g" could match one ("Deep Gloom"). Pieces have at least four characters and, across a space, at
# least two on each side.
MIN_PIECE = 4


def readable(piece: str) -> bool:
    if len(piece) < MIN_PIECE or piece[0] == " " or piece[-1] == " ":
        return False
    words = piece.split(" ")
    return len(words) == 1 or (len(words[0]) >= 2 and len(words[-1]) >= 2)


def proven(data, entry) -> bool:
    try:
        mapping_mods.prove(data, [entry])
    except mapping_mods.CompileError:
        return False
    return True


def tablet_pieces(data, entry) -> dict[frozenset, str]:
    """{modifiers covered: shortest clean piece}: substrings of the entry's own lines, with ^ or $ when
    they start or end the line, that are on no line of another modifier or stash item. The lines are
    joined into one text, one per row, so a substring test is one search of that text."""
    lines = mapping_mods.corpus(data)
    own: dict[str, set[str]] = {}
    for line, mod_id in lines:
        if mod_id in entry.mods:
            own.setdefault(line.casefold(), set()).add(mod_id)
    foreign = {line.casefold() for line, mod_id in lines if mod_id not in entry.mods}
    foreign |= {line.casefold() for line, source in mapping_mods.foreign(data) if source not in entry.also}
    text = "\n" + "\n".join(sorted(foreign)) + "\n"
    best: dict[frozenset, str] = {}
    seen = set()
    for line in own:
        for start in range(len(line)):
            for end in range(start + 2, min(len(line), start + 40) + 1):
                piece = line[start:end]
                if not readable(piece) or re.search(r"[\d()+%-]", piece):
                    continue
                for head, tail in (("", ""), ("^" if start == 0 else None, ""), ("", "$" if end == len(line) else None)):
                    if head is None or tail is None or (head, piece, tail) in seen:
                        continue
                    seen.add((head, piece, tail))
                    needle = ("\n" if head else "") + piece + ("\n" if tail else "")
                    if needle in text:
                        continue
                    covered = frozenset(mod for other, mods in own.items() for mod in mods
                                        if (other.startswith(piece) if head else other.endswith(piece) if tail
                                            else piece in other))
                    pattern = head + goals._literal(piece) + tail
                    if covered not in best or len(pattern) < len(best[covered]):
                        best[covered] = pattern
    # Pieces across one rolled number, written \S+ so a roll range after the value still matches.
    for mod_id in entry.mods:
        for words, _ in goals._translations(data.mods.get(mod_id, {})):
            words = [word.casefold() for word in words]
            for index in range(len(words) - 1):
                before, after = words[index], words[index + 1]
                for left in range(1, min(len(before), 16) + 1):
                    for right in range(1, min(len(after), 16) + 1):
                        head, tail = before[-left:], after[:right]
                        if head[0] == " " or tail[-1] == " " or len(head) + len(tail) < MIN_PIECE:
                            continue
                        pattern = goals._literal(head) + r"\S+" + goals._literal(tail)
                        rx = re.compile(pattern)
                        if rx.search(text):
                            continue
                        covered = frozenset(mod for other, mods in own.items() for mod in mods if rx.search(other))
                        if covered and (covered not in best or len(pattern) < len(best[covered])):
                            best[covered] = pattern
    return best


def tablet_patterns(data, entry) -> list[str]:
    """Patterns that cover every modifier of the entry, shortest first: one piece, or an OR of two
    or three pieces."""
    pieces = tablet_pieces(data, entry)
    wanted = frozenset(entry.mods) & frozenset(mod for covered in pieces for mod in covered)
    found = []
    options = sorted(pieces.items(), key=lambda item: len(item[1]))
    for size in (1, 2, 3, 4):
        for combo in itertools.combinations(options, size):
            if frozenset().union(*(covered for covered, _ in combo)) >= wanted:
                found.append("|".join(sorted(pattern for _, pattern in combo)))
        if found and size >= 2:
            break
    return sorted(set(found), key=lambda text: (len(text), text))


def total_candidates(entry):
    label = entry.label
    found = set()
    for start in range(len(label)):
        for end in range(start + 1, len(label) + 1):
            piece = label[start:end]
            if piece[0] == " " or piece[-1] == " ":
                continue
            found.update(goals._literal(piece) + connector for connector in CONNECTORS)
            if end == len(label):
                found.add(goals._literal(piece) + r": \+")
    return sorted(found, key=lambda text: (len(text), text))


def main() -> int:
    directory = Path(sys.argv[1]).expanduser() if len(sys.argv) > 1 else paths.repoe_dir()
    data = GameData(directory)
    for entry in mapping_mods.entries(enabled_only=False):
        if entry.waystone:
            best = next((prefix for prefix in total_candidates(entry)
                         if proven(data, replace(entry, prefix=prefix,
                                                 pattern=mapping_mods.total_pattern(prefix, entry.minimum or 0)))),
                        None)
            print(f"{entry.id:24} prefix {entry.prefix!r:14} -> {best!r}")
            continue
        best = next((pattern for pattern in tablet_patterns(data, entry)
                     if proven(data, replace(entry, pattern=pattern))), None)
        print(f"{entry.id:24} {entry.pattern!r:18} -> {best!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
