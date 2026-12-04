"""Reconstruct affixes from plain item text whose identical stat lines may have been added together."""
from collections import defaultdict
from decimal import Decimal


class AmbiguousCopy(ValueError):
    def __init__(self, alternatives, recognised):
        super().__init__("Copied modifiers are ambiguous. Hold Alt while copying to include names and ranges.")
        self.alternatives = alternatives
        self.recognised = recognised


def shape(words):
    return tuple(word.casefold() for word in words)


def explain(rows, copied, numbers, affixes, translations, valid):
    targets = {shape(line[0][0]): tuple(lo for lo, _ in line[0][1]) for line in copied}
    requirements = {shape(line[0][0]): (row["kind"], tuple(tuple(sorted((Decimal(m[2]), Decimal(m[3]))))
                                                          for m in matches))
                    for row, line, matches in zip(rows, copied, numbers)}
    candidates = defaultdict(list)
    for affix in affixes:
        parts = {}
        fractured = False
        for words, rolls in translations[affix.id]:
            key = shape(words)
            if key not in targets or key in parts or len(rolls) != len(targets[key]):
                break
            kind, exact = requirements[key]
            if exact and len(exact) == len(rolls) and exact != rolls:
                break
            if any(lo > value for (lo, _), value in zip(rolls, targets[key])):
                break
            fractured |= kind == "fractured"
            parts[key] = rolls
        else:
            for key in parts:
                candidates[key].append((affix, parts, fractured))

    visited, found = set(), []

    def visit(state, sums, marked):
        key = frozenset(state)
        if key in visited:
            return
        visited.add(key)
        if len(found) >= 8 or len(visited) >= 20000:
            return
        missing = [line for line, values in targets.items()
                   if line not in sums or any(hi < value for (_, hi), value in zip(sums[line], values))]
        if not missing:
            found.append((state, marked))
            # An additional contributing modifier can also explain an already
            # covered line, so keep looking until the affix slots are filled.
            options = {affix: (parts, fractured) for line in targets for affix, parts, fractured in candidates[line]}
        else:
            line = min(missing, key=lambda line: len(candidates[line]))
            options = {affix: (parts, fractured) for affix, parts, fractured in candidates[line]}
        for affix, (parts, fractured) in options.items():
            if affix in key or not valid((*state, affix)):
                continue
            result = sums.copy()
            for line, rolls in parts.items():
                if line in sums:
                    kind, exact = requirements[line]
                    if exact or kind == "fractured" or not rolls:
                        break
                    rolls = tuple((a + c, b + d) for (a, b), (c, d) in zip(rolls, sums[line]))
                if any(lo > value for (lo, _), value in zip(rolls, targets[line])):
                    break
                result[line] = rolls
            else:
                visit((*state, affix), result, marked | ({affix} if fractured else set()))

    visit((), {}, set())
    return found, len(found) < 8 and len(visited) < 20000
