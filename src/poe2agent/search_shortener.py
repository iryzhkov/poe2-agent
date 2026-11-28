"""Conservative English tooltip predicate shortening.

Proof is over line templates, with every numeric field allowed any unpadded
nonnegative decimal, including summed or quality-scaled rolls. A candidate keeps
the original numeric expression intact. Literal context and redundant anchors
can be removed; keep searches also prove historical wildcard abbreviations over
symbolic numeric fields. Every possible occurrence must identify the original
line template. Unsupported expressions stay unchanged.
"""

from __future__ import annotations

import re
from functools import lru_cache

# The in-game search reads a rolled value with its tier range, as in
# "32(30-40)% increased ...", so every number may be followed by a bracket.
# \S* cannot skip past a space, so a literal after it still starts with the
# word that follows the roll, which keeps the proofs below valid.
ROLL_RANGE = r"\S*"


def literal(text):
    return re.sub(r"([\\.^$|?*+()[\]{}])", r"\\\1", text).replace('"', r"\x22")


class Shortener:
    def __init__(self, templates):
        # Each template is the tuple of literal pieces between numeric fields.
        self.templates = tuple(dict.fromkeys(tuple(w.casefold() for w in words)
                                            for words in templates))
        self._cache = {}

    def shorten(self, pattern):
        if pattern not in self._cache:
            self._cache[pattern] = self._shorten(pattern)
        return self._cache[pattern]

    def _shorten(self, pattern):
        # Factored ORs, multiline conditions and property expressions are left
        # intact. Callers shorten individual mod lines before combining them.
        if not (pattern.startswith("^") and pattern.endswith("$")):
            return pattern
        for words in self.templates:
            if len(words) != 2:
                continue
            before, after = words
            head, tail = "^" + literal(before), literal(after) + "$"
            folded = pattern.casefold()
            if not folded.startswith(head) or not folded.endswith(tail):
                continue
            number = pattern[len(head):len(pattern) - len(tail)]
            core = number.removesuffix(ROLL_RANGE)
            # Only numeric regex syntax is allowed here, never a word wildcard.
            if not core or re.search(r"[^0-9d\\[\](){},.?+*|\-]", core):
                continue
            if "." in core.replace(r"\.", ""):
                continue
            return self._numeric(pattern, before, number, after, words)
        return pattern

    def compact_keep(self, pattern):
        key = ("keep", pattern)
        if key not in self._cache:
            self._cache[key] = self._compact_keep(pattern)
        return self._cache[key]

    def _compact_keep(self, pattern):
        """Prove the historical keep abbreviations over symbolic numeric fields.

        The complete numeric predicate stays intact. Prefix anchors can be
        removed only after checking every numeric position in every template. In the
        tail, NUL represents an arbitrary decimal field: generated literals
        contain no digits, so only .* can consume that field.
        """
        if pattern.startswith("(") and pattern.endswith(")"):
            depth, escaped, cuts = 0, False, [0]
            body = pattern[1:-1]
            for i, char in enumerate(body):
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == "(":
                    depth += 1
                elif char == ")":
                    depth -= 1
                    if depth < 0:
                        break  # the outer parentheses do not enclose the whole pattern
                elif char == "|" and depth == 0:
                    cuts.append(i + 1)
            else:
                if len(cuts) > 1:
                    parts = [body[start:end - 1] for start, end in zip(cuts, cuts[1:])]
                    parts.append(body[cuts[-1]:])
                    # Keep the group so callers that factor on "% " never see a top-level |.
                    return "(" + "|".join(self.compact_keep(part) for part in parts) + ")"
        for words in self.templates:
            if len(words) != 2:
                continue
            before, after = words
            head, tail = "^" + literal(before), literal(after) + "$"
            if not pattern.casefold().startswith(head) or not pattern.casefold().endswith(tail):
                continue
            number = pattern[len(head):-len(tail)]
            core = number.removesuffix(ROLL_RANGE)
            if not core or re.search(r"[^0-9d\\[\](){},?+*|\-]", core):
                continue
            compact = after
            for full, short in (
                ("increased maximum ", "inc.* "), ("increased ", "inc.* "),
                (" to maximum ", " to max.* "), (" to level of all ", " to level.* "),
                (" additional ", " add.* "),
                ("mana regeneration rate", "mana regen.*"),
                ("critical damage bonus", "critical damage b.*"),
            ):
                compact = compact.replace(full, short)
            # Escape literal pieces while retaining only our inserted wildcard.
            suffix = ".*".join(literal(piece) for piece in compact.split(".*")) + "$"
            candidates = [pattern, self.shorten(pattern)]
            # Tablet phrases can discard a leading "Map", while keeping a
            # literal delimiter before the roll. Prove every numeric position.
            prefixes = [before]
            for full, short in (("map contains ", "contains "), ("map has ", "has "),
                                ("monsters have ", "have "),
                                ("ritual altars in map allow rerolling ", "rerolling ")):
                if before.startswith(full):
                    prefixes.append(before.replace(full, short, 1))
            tails = [suffix]
            for full, short in (("quantity of ", ""), (" found in map", ".* map"),
                                ("inc.* stack size of ", "inc.* ")):
                tails += [tail.replace(full, short) for tail in tails if full in tail]
            for prefix in prefixes:
                for start in (True, False) if prefix else (True,):
                    for tail in tails:
                        candidate = ("^" if start else "") + literal(prefix) + number + tail
                        if len(candidate) >= min(map(len, candidates)):
                            continue
                        safe = True
                        for other in self.templates:
                            for i in range(len(other) - 1):
                                leading = "\0".join(other[:i + 1])
                                trailing = "\0".join(other[i + 1:])
                                prefix_match = (re.fullmatch(literal(prefix), leading) if start
                                                else re.search(literal(prefix) + "$", leading))
                                if prefix_match and re.fullmatch(tail, trailing, re.I) and (other != words or i):
                                    safe = False
                                    break
                            if not safe:
                                break
                        if safe:
                            candidates.append(candidate)
            # Prefer a shared phrase head for OR factoring. Enumerate literal
            # suffix fragments after it, retaining the numeric predicate.
            if after.startswith("% increased "):
                endings = [after[len("% increased "):]]
                if endings[0].startswith("maximum "):
                    endings.append(endings[0][len("maximum "):])
                grouped = []
                for ending in endings:
                    for size in range(1, len(ending) + 1):
                        tail = r"% inc.* " + literal(ending[:size])
                        for end in (False, True) if size == len(ending) else (False,):
                            suffix = tail + ("$" if end else "")
                            candidate = head + number + suffix
                            safe = True
                            for other in self.templates:
                                for i in range(len(other) - 1):
                                    if i or other[0] != before:
                                        continue
                                    following = "\0".join(other[i + 1:])
                                    if re.match(suffix, following, re.I) and other != words:
                                        safe = False
                                        break
                                if not safe:
                                    break
                            if safe:
                                grouped.append(candidate)
                if grouped:
                    candidates.extend(grouped)
                # Start from exact words, then introduce one proven wildcard
                # at a time. This preserves adjacency where it distinguishes
                # "Critical Damage" from "Critical Spell Damage".
                tokens = re.findall(r"\w+|\W+", after[2:])
                others = ["\0".join(other[1:]) for other in self.templates
                          if len(other) > 1 and other[0] == before and other != words]
                def render(parts):
                    return "% " + "".join(".*" if p == ".*" else literal(p) for p in parts) + "$"
                def proven(parts):
                    tail = render(parts)
                    return not any(re.match(tail, text, re.I) for text in others)
                while True:
                    trials = []
                    for left in range(len(tokens)):
                        for right in range(left + 1, len(tokens) + 1):
                            trial = tokens[:left] + [".*"] + tokens[right:]
                            if len(render(trial)) < len(render(tokens)):
                                trials.append(trial)
                    replacement = next((trial for trial in sorted(trials, key=lambda t: len(render(t)))
                                        if proven(trial)), None)
                    if replacement is None:
                        break
                    tokens = replacement
                for index, token in reversed(list(enumerate(tokens[:]))):
                    if token == ".*":
                        continue
                    for length in range(1, len(token)):
                        trials = [tokens[:index] + [token[:length], ".*"] + tokens[index + 1:],
                                  tokens[:index] + [".*", token[-length:]] + tokens[index + 1:]]
                        trial = next((t for t in trials if len(render(t)) < len(render(tokens)) and proven(t)), None)
                        if trial is not None:
                            tokens = trial
                            break
                candidates.append(head + number + render(tokens))
            return min(candidates, key=len)
        return self.shorten(pattern)

    def _numeric(self, original, before, number, after, target):
        candidates = []
        for left in range(len(before) + 1):
            prefix = before[left:]
            if prefix and (prefix[-1].isdigit() or prefix[-1] == "."):
                continue
            # A preceding non-digit literal or ^ must pin the numeric boundary.
            for right in range(1, len(after) + 1):
                suffix = after[:right]
                if suffix[0].isdigit() or suffix[0] == ".":
                    continue
                for start in (False, True) if left == 0 else (False,):
                    if not prefix and not start:
                        continue
                    for end in (False, True) if right == len(after) else (False,):
                        candidate = ("^" if start else "") + literal(prefix) + number + literal(suffix) + ("$" if end else "")
                        if len(candidate) < len(original):
                            candidates.append((candidate, prefix, suffix, start, end))
        for candidate, prefix, suffix, start, end in sorted(candidates, key=lambda c: (len(c[0]), c[0])):
            safe = True
            for words in self.templates:
                for i in range(len(words) - 1):
                    preceding, following = words[i], words[i + 1]
                    if not preceding.endswith(prefix) or not following.startswith(suffix):
                        continue
                    if start and (i != 0 or preceding != prefix):
                        continue
                    if end and (i != len(words) - 2 or following != suffix):
                        continue
                    if words != target:
                        safe = False
                        break
                if not safe:
                    break
            if safe:
                return candidate
        return original


@lru_cache(maxsize=32)
def for_scope(data, classes=()):
    # Import lazily: search_goals itself uses this module.
    from .search_goals import _translations
    templates = []
    bases = [b for b in data.bases.values() if not classes or b.get("item_class") in classes]
    # Positive-weight ordinary affixes follow base tags. Include item-domain
    # zero-weight and essence-only affixes conservatively across all bases:
    # special crafting can attach them without ordinary spawn weights. Abyss
    # affixes use the desecrated domain but still match the base spawn tags.
    # Other generations are global; rune/enchant attachment need not use weights.
    for mod in data.mods.values():
        if classes and mod.get("generation_type") in ("prefix", "suffix"):
            special = mod.get("domain") == "item" and (
                mod.get("is_essence_only") or not any(w.get("weight", 0) > 0
                                                    for w in mod.get("spawn_weights", ())))
            if not special and not any(
                    (b.get("domain") == mod.get("domain") or mod.get("domain") == "desecrated")
                    and data.spawn_weight(mod, b.get("tags", ())) > 0 for b in bases):
                continue
        templates.extend(words for words, _ in _translations(mod))
    headers = [
        "Item Class: " + c.get("name", key) for key, c in data.item_classes.items()
    ]
    headers += [b.get("name", "") for b in bases]
    headers += [
        "Rarity: " + rarity for rarity in ("Normal", "Magic", "Rare", "Unique")
    ]
    headers += [
        "Energy Shield: 1", "Armour: 1", "Evasion Rating: 1",
        "Requirements:", "Level: 1", "Str: 1", "Dex: 1", "Int: 1",
        "Requires Level 1, 1 Str, 1 Dex, 1 Int", "Item Level: 1",
        "Quality: +1%", "Sockets: S S", "Corrupted", "Unidentified",
        "Spirit: 1", "Attacks per Second: 1", "Critical Hit Chance: 1%",
        "Physical Damage: 1-1", "Elemental Damage: 1-1",
        "Waystone Drop Chance: +1%", "Waystone Tier: 1",
    ]
    for text in headers:
        templates.extend(words for words, _ in _translations({"text": text}))
    return Shortener(templates)


def for_bulk(scope, data=None):
    from .search_goals import game_data
    if data is None:
        try:
            data = game_data()
        except OSError:
            # Without the game corpus no shortening is justified.
            return Shortener(())
    try:
        classes = tuple(key for key, value in data.item_classes.items()
                        if value.get("name", key) == scope.item_class)
        return for_scope(data, classes)
    except OSError:
        return Shortener(())
