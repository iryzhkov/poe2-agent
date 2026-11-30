"""Compile stash rules (stash_rules.py) into in-game stash searches.

A search is quoted blocks: blocks are ANDed, | inside a block is OR, a block matches when any one
item line matches it, a block starting with ! must match no line, matching ignores case, and the
whole search (quotes and spaces included) is at most 250 characters (vendor.SEARCH_LIMIT).

A rule becomes one or more cards. Each card is one search with a title, a plain-words list of what
it accepts and skips, and the rule's open questions. The compiler, in order:

1. writes exact line patterns from the RePoE tiers (a rolled value may show its range,
   27(21-28)%, so every number is followed by search_goals.ROLL_RANGE);
2. shortens each line only where the class's modifier corpus proves the shorter pattern matches
   the same lines (search_shortener), and factors shared wording (bulk_items._combine_keep);
3. drops the Item Class block when the base names identify the class on their own;
4. splits, never drops: when a card is too long, the alternatives of its largest group are
   bin-packed into several cards with the same scope and exclusions ("Search 1 of 3"). Exclusions
   are never split or loosened; a rule whose scope and exclusions alone exceed the limit, or with
   one alternative that cannot fit, raises CompileError naming it.
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field
from decimal import Decimal
from functools import lru_cache
from os.path import commonprefix
from typing import Any

from . import bulk_items, search_goals as goals, search_shortener, stash_rules, vendor
from .stash_rules import Group, Line, Rule, Scope

LIMIT = vendor.SEARCH_LIMIT
STAGE_DEPTH = {"early": 2, "late": 1}


class CompileError(ValueError):
    """A rule cannot become a stash search within the limit; the message names the reason."""


@dataclass
class Card:
    id: str
    rule: str
    intent: str
    title: str
    explanation: str
    regex: str
    accepts: list[str] = field(default_factory=list)
    skips: list[str] = field(default_factory=list)
    part: int = 1
    parts: int = 1
    priority: int = 50
    stage: str = "early"
    item_class: str = ""
    unverified: list[dict] = field(default_factory=list)
    details: list[str] = field(default_factory=list)  # developer notes, shown only on request

    def json(self) -> dict[str, Any]:
        return {
            "id": self.id, "rule": self.rule, "intent": self.intent, "title": self.title,
            "explanation": self.explanation, "accepts": self.accepts, "skips": self.skips,
            "regex": self.regex, "length": len(self.regex), "limit": LIMIT, "part": self.part,
            "parts": self.parts, "partLabel": f"Search {self.part} of {self.parts}" if self.parts > 1 else "",
            "priority": self.priority, "stage": self.stage, "itemClass": self.item_class,
            "unverified": self.unverified, "details": self.details,
        }


# ---------------------------------------------------------------------------------------------
# Line patterns


def _decimal(line: Line) -> bool:
    return any(n.as_tuple().exponent < 0 for tier in line.tiers for pair in tier.ranges for n in pair)


def line_pattern(line: Line) -> str:
    """The exact pattern for a line at or above its minimum roll. Only the first number carries the
    threshold; later numbers (the upper end of an "Adds # to #" line) accept any value."""
    words = line.words
    if line.minimum is None or len(words) == 1:
        return "^" + goals._literal(words[0]) + "$"
    if len(words) == 2 and line.minimum == int(line.minimum) and not _decimal(line):
        # The bulk feature pattern also accepts the singular wording of a 1 ("an additional").
        return bulk_items.Feature("", "#".join(words), (int(line.minimum),)).pattern(int(line.minimum))
    numbers = [goals._minimum(line.minimum, _decimal(line)) + goals.ROLL_RANGE]
    numbers += [goals.ANY_ROLL + goals.ROLL_RANGE] * (len(words) - 2)
    return "^" + "".join(goals._literal(word) + number for word, number in zip(words, [*numbers, ""])) + "$"


@lru_cache(maxsize=32)
def _class_shortener(data, item_class: str) -> search_shortener.Shortener:
    """The class's proof corpus plus the Breach Genesis Tree lines, which Wombgift items can roll."""
    class_id = stash_rules.class_id(data, item_class)
    base = search_shortener.for_scope(data, (class_id,))
    genesis = stash_rules.genesis_tags()
    extra = []
    for mod in data.mods.values():
        if any(weight["tag"] in genesis and weight["weight"] > 0 for weight in mod.get("spawn_weights", ())):
            extra.extend(words for words, _ in goals._translations(mod))
    return search_shortener.Shortener([*base.templates, *extra])


def _shortener(data, item_class: str) -> search_shortener.Shortener:
    try:
        return _class_shortener(data, item_class)
    except (OSError, ValueError):
        # Without the game corpus no shortening is justified.
        return search_shortener.Shortener(())


# Rendered values for the proof corpus. A shortened pattern keeps the exact number pattern, so only
# its words can differ: one value the threshold accepts and one it rejects, with and without the
# roll range the game may show after a value, are enough to compare the words.
PROOF_VALUES = ("1000", "3", "1000(10-20)", "3(1-5)")


@lru_cache(maxsize=32)
def _corpus(data, item_class: str) -> tuple[str, ...]:
    """Every line an item of the class can show, rendered from RePoE templates (casefolded)."""
    lines = set()
    for words in _shortener(data, item_class).templates:
        if len(words) == 1:
            lines.add(words[0])
            continue
        for value in PROOF_VALUES:
            lines.add(value.join(words))
    return tuple(sorted(lines))


@lru_cache(maxsize=4096)
def _proven(data, item_class: str, candidate: str, exact: str, piece: str) -> bool:
    """Whether candidate matches exactly the corpus lines that exact matches. piece is a literal
    every match of candidate contains, so other lines need no check."""
    shorter, full = re.compile(candidate, re.I), re.compile(exact, re.I)
    piece = piece.casefold()
    return all(bool(shorter.search(line)) == bool(full.search(line))
               for line in _corpus(data, item_class) if piece in line)


def _tokens(text: str) -> list[str]:
    return re.findall(r"\S+|\s+", text)


def _merged(data, item_class: str, before: str, number: str, tails: list[str], exact: str) -> list[str]:
    """Shorter proven patterns for lines that share their words before the number and their
    threshold: the differing middle as an alternation or as one word, then the shortest end and
    the anchors the corpus allows. A single line only loses the end of its words."""
    if len(tails) == 1:
        head, end, forms = "", tails[0], [""]
    else:
        split = [_tokens(tail) for tail in tails]
        common = len(commonprefix(split))
        ends = len(commonprefix([tokens[common:][::-1] for tokens in split]))
        head = "".join(split[0][:common])
        end = "".join(split[0][len(split[0]) - ends:]) if ends else ""
        middles = ["".join(tokens[common:len(tokens) - ends]) for tokens in split]
        forms = ["(" + "|".join(goals._literal(m) for m in middles) + ")"]
        if all(re.fullmatch(r"\w+", m) for m in middles):
            forms.append(r"\w+")
    found = []
    for middle in forms:
        for start in ("^", ""):
            stem = start + goals._literal(before) + number + goals._literal(head) + middle

            def build(size: int) -> str:
                return stem + goals._literal(end[:size]) + ("$" if size == len(end) else "")

            def proven(size: int) -> bool:
                tail = end[:size]
                # A literal every match contains: the words right after the number, the kept end
                # or the words before the number.
                piece = max((head + tail if not middle else head, tail, before), key=len)
                return _proven(data, item_class, build(size), exact, piece)

            if not proven(len(end)):
                continue
            # A shorter end matches more lines, so the shortest proven end is found by bisection.
            low, high = 0, len(end)
            while low < high:
                size = (low + high) // 2
                if proven(size):
                    high = size
                else:
                    low = size + 1
            found.append(build(low))
    return found


def _checked(data, item_class: str, candidate: str, exact: str) -> str:
    """candidate when the rendered corpus proves it equal to exact, else exact. The symbolic
    proofs in search_shortener let the roll range (\\S*) swallow a % sign, so "+N to all" could
    also match "+N% to all Elemental Resistances"; every shortened pattern is checked here."""
    if candidate == exact:
        return exact
    try:
        return candidate if _proven(data, item_class, candidate, exact, "") else exact
    except (OSError, ValueError, re.error):
        return exact


def _alternatives(data, item_class: str, group: Group, shortener, merge: bool = True) -> list[str]:
    """The group's alternatives, shortest proven form first: lines with the same wording before
    the number and the same threshold are merged where the corpus proves it safe (merge=False
    keeps one alternative per line, which splits into smaller pieces)."""
    def short(line: Line) -> str:
        exact = line_pattern(line)
        return _checked(data, item_class, shortener.compact_keep(exact), exact)

    buckets: dict[tuple, list[Line]] = {}
    singles: list[Line] = []
    for line in group.lines:
        if line.minimum is None or len(line.words) != 2 or (line.minimum <= 1 and "additional" in line.words[1]):
            singles.append(line)
            continue
        number = goals._minimum(line.minimum, _decimal(line)) + goals.ROLL_RANGE
        buckets.setdefault((line.words[0].casefold(), number), []).append(line)
    patterns = []
    for (_, number), lines_ in buckets.items():
        if not merge and len(lines_) > 1:
            patterns += [short(line) for line in lines_]
            continue
        exact = "|".join(line_pattern(line) for line in lines_)
        candidates = [_block([short(line) for line in lines_])]
        try:
            candidates += _merged(data, item_class, lines_[0].words[0], number, [line.words[1] for line in lines_], exact)
        except (OSError, ValueError, re.error):
            pass
        patterns.append(min(candidates, key=len))
    patterns += [short(line) for line in singles]
    patterns += [_checked(data, item_class, shortener.shorten(pattern), pattern) for pattern in group.patterns]
    return list(dict.fromkeys(patterns))


def _block(alternatives: list[str]) -> str:
    return bulk_items._combine_keep(alternatives)


# ---------------------------------------------------------------------------------------------
# Scope


def _names_pattern(names: tuple[str, ...], *, contained: bool = False) -> str:
    """Base names as one pattern, with a shared trailing word factored out: (Breach|Mnemonic) Ring.
    contained: names that contain another listed name are left out, since a search for the shorter
    name finds them too (an exclusion of Breach Ring also skips Refined Breach Ring)."""
    if contained:
        names = tuple(name for name in names
                      if not any(other != name and other.casefold() in name.casefold() for other in names))
    if len(names) == 1:
        return goals._literal(names[0])
    suffix = commonprefix([name[::-1] for name in names])[::-1]
    suffix = suffix[suffix.find(" "):] if " " in suffix else ""
    heads = [name[:len(name) - len(suffix)] if suffix else name for name in names]
    return "(" + "|".join(goals._literal(head) for head in heads) + ")" + goals._literal(suffix)


def _base_block(names: tuple[str, ...]) -> str:
    # A magic item's name holds its affixes around the base: "Ample Breach Ring of the Fox".
    start = r"\b" if all(name[0].isalnum() for name in names) else "(^| )"
    return f"{start}{_names_pattern(names)}($| of )"


def _clashes(data, scope: Scope, block: str) -> tuple[str, ...]:
    """Other bases of the class whose names the base block also matches (Breach Ring is inside
    Refined Breach Ring)."""
    pattern = re.compile(block, re.I)
    chosen = {name.casefold() for name in scope.bases}
    try:
        names = goals.SearchGoals(data).bases(scope.item_class)
    except (OSError, ValueError):
        return ()
    return tuple(name for name in names if name.casefold() not in chosen and pattern.search(name))


def _implies_class(data, scope: Scope, block: str) -> bool:
    """Whether the base block can only match an item of the scope's class: no base of another
    class and no modifier or header line of any class contains it."""
    try:
        class_id = stash_rules.class_id(data, scope.item_class)
        pattern = re.compile(block, re.I)
        own = {base.get("name", "").casefold() for base in data.bases.values() if base.get("item_class") == class_id}
        if any(pattern.search(base.get("name", "")) for base in data.bases.values()
               if base.get("item_class") != class_id):
            return False
        return all(not pattern.search("\0".join(words)) or (len(words) == 1 and words[0] in own)
                   for words in search_shortener.for_scope(data).templates)
    except (OSError, ValueError):
        return False


def scope_blocks(data, scope: Scope) -> tuple[list[str], list[str], list[str]]:
    """(include blocks, exclusions, what the scope skips in plain words)."""
    include, exclude, skips = [], [], []
    class_block = f"^Item Class: {goals._literal(scope.item_class)}$"
    if scope.bases:
        block = _base_block(scope.bases)
        include.append(block)
        clashes = _clashes(data, scope, block)
        if clashes:
            exclude.append(_names_pattern(clashes))
            skips.append(", ".join(clashes))
        if not _implies_class(data, scope, block):
            include.insert(0, class_block)
    else:
        include.append(class_block)
    rarities = set(scope.rarity)
    if rarities and rarities != {"Normal", "Magic", "Rare", "Unique"}:
        if rarities != {"Normal", "Magic", "Rare"}:
            include.append(f"^Rarity: {goals._or(sorted(rarities, key=('Normal', 'Magic', 'Rare', 'Unique').index))}$")
        elif scope.skip_uniques:
            exclude.append("^Rarity: Unique$")
            skips.append("uniques")
    elif scope.skip_uniques:
        exclude.append("^Rarity: Unique$")
        skips.append("uniques")
    if scope.min_item_level:
        include.append(f"^Item Level: {goals._minimum(Decimal(scope.min_item_level))}$")
    if scope.corrupted is True:
        include.append("^Corrupted$")
    elif scope.corrupted is False:
        exclude.append("^Corrupted$")
        skips.append("corrupted items")
    if scope.skip_unidentified:
        exclude.append("^Unidentified$")
        skips.append("unidentified items")
    if scope.exclude_bases:
        exclude.append(_names_pattern(scope.exclude_bases, contained=True))
        skips.append(", ".join(scope.exclude_bases) + " (checked first)")
    return include, exclude, skips


# ---------------------------------------------------------------------------------------------
# Explanations


def _ranks(line: Line) -> str:
    ranks = line.ranks
    return f"T{ranks[0]}" if len(ranks) == 1 else f"T{ranks[0]}-T{ranks[-1]}"


def describe(line: Line) -> str:
    """A line in plain words: +41% to Fire Resistance or more (T1 of Tzteosh)."""
    if line.minimum is None or len(line.words) == 1:
        text = line.words[0]
    else:
        value = format(line.minimum.normalize(), "f")
        text = goals._render_roll(line.words, [value] + ["#"] * (len(line.words) - 2)) + " or more"
    names = ", ".join(line.names)
    genesis = ", Breach only" if line.tiers and all(tier.genesis for tier in line.tiers) else ""
    return f"{text} ({_ranks(line)}{' ' + names if names else ''}{genesis})"


def _accepts(rule: Rule) -> list[str]:
    accepts = []
    if rule.scope.bases:
        accepts.append("Bases: " + ", ".join(rule.scope.bases))
    if rule.scope.rarity and set(rule.scope.rarity) != {"Normal", "Magic", "Rare"}:
        accepts.append("Rarity: " + " or ".join(rule.scope.rarity).lower())
    if rule.scope.min_item_level:
        accepts.append(f"Item level {rule.scope.min_item_level} or higher")
    for group in rule.groups:
        items = [describe(line) for line in group.lines] + [_plain(pattern) for pattern in group.patterns]
        # One entry per line, so a reader can scan them; with several groups each says its group.
        accepts.extend(f"{group.label}: {item}" if len(rule.groups) > 1 else item for item in items)
    return accepts


def _plain(pattern: str) -> str:
    text = pattern.replace(".*", " ").replace("\\", "").rstrip("$").lstrip("^")
    return " ".join(text.split())


def _unverified(rule: Rule) -> list[dict]:
    questions = stash_rules.unverified()
    return [{"id": key, "text": questions[key]} for key in rule.unverified if key in questions]


# ---------------------------------------------------------------------------------------------
# Rules to cards


def _search(include: list[str], exclude: list[str]) -> str:
    return goals._quote(include, ["|".join(exclude)] if exclude else None)


def _pack(alternatives: list[str], room: int) -> list[list[str]]:
    """First-fit decreasing: alternatives into chunks whose combined block fits in room."""
    chunks: list[list[str]] = []
    for alternative in sorted(alternatives, key=len, reverse=True):
        for chunk in chunks:
            if len(_block(chunk + [alternative])) <= room:
                chunk.append(alternative)
                break
        else:
            if len(alternative) > room:
                raise CompileError(f"One alternative is too long for a search even on its own: {alternative}")
            chunks.append([alternative])
    # Keep the rule's order within and across chunks, so the first search holds the first families.
    order = {alternative: index for index, alternative in enumerate(alternatives)}
    for chunk in chunks:
        chunk.sort(key=order.__getitem__)
    return sorted(chunks, key=lambda chunk: order[chunk[0]])


def _layout(groups: list[list[str]], labels: list[str], include: list[str], exclude: list[str], limit: int,
            title: str) -> list[list[list[str]]]:
    """Each group's alternatives as one or more chunks, so every combination of one chunk per group
    fits the limit. The two longest groups are split; with two, the room is shared between them so
    that the number of searches (the product of their chunk counts) is smallest."""
    if len(_search(include + [_block(group) for group in groups], exclude)) <= limit:
        return [[group] for group in groups]
    order = sorted(range(len(groups)), key=lambda index: len(_block(groups[index])), reverse=True)
    split, fixed = order[:2], order[2:]
    room = limit - len(_search(include + [_block(groups[i]) for i in fixed] + [""] * len(split), exclude))
    chunks: list[list[list[str]]] = [[group] for group in groups]
    if len(split) == 1:
        if room <= 0:
            raise CompileError(f"{title}: the other conditions leave no room for {labels[split[0]]}")
        chunks[split[0]] = _pack(groups[split[0]], room)
        return chunks
    first, second = split
    best = None
    for share in range(max(map(len, groups[first])), room - max(map(len, groups[second])) + 1):
        try:
            one, two = _pack(groups[first], share), _pack(groups[second], room - share)
        except CompileError:
            continue
        score = (len(one) * len(two), len(one) + len(two))
        if best is None or score < best[0]:
            best = (score, one, two)
    if best is None:
        raise CompileError(f"{title}: {labels[first]} and {labels[second]} do not fit in one search together")
    chunks[first], chunks[second] = best[1], best[2]
    return chunks


def compile_rule(data, rule: Rule, *, limit: int | None = None) -> list[Card]:
    """The rule as one or more cards of at most limit characters each."""
    limit = limit or LIMIT
    shortener = _shortener(data, rule.scope.item_class)
    include, exclude, skips = scope_blocks(data, rule.scope)
    if rule.exclude:
        exclude += _alternatives(data, rule.scope.item_class, rule.exclude, shortener)
        skips.append(f"{rule.exclude.label.removeprefix('Not ')}: " + "; ".join(describe(l) for l in rule.exclude.lines))
    if len(_search(include, exclude)) > limit:
        if rule.exclude:
            raise CompileError(f"The mods to skip need {len(_search(include, exclude))} characters, more than one "
                               f"search holds ({limit}). Use the keep searches first; what they leave unhighlighted "
                               "is the trash.")
        raise CompileError(f"{rule.title}: the item scope and exclusions alone are {len(_search(include, exclude))} "
                           f"characters, over the {limit}-character limit")
    labelled = [group for group in rule.groups if group]
    try:
        groups = [_alternatives(data, rule.scope.item_class, group, shortener) for group in labelled]
        chunks = _layout(groups, [group.label for group in labelled], include, exclude, limit, rule.title)
    except CompileError:
        # Merged lines are shorter in total but larger pieces; one line each can still fit.
        groups = [_alternatives(data, rule.scope.item_class, group, shortener, merge=False) for group in labelled]
        chunks = _layout(groups, [group.label for group in labelled], include, exclude, limit, rule.title)
    # The first chunks hold the first (most wanted) families, so the searches that combine early
    # chunks come first.
    indexed = sorted(itertools.product(*[range(len(group)) for group in chunks]), key=lambda combo: (sum(combo), combo))
    combos = [tuple(chunks[g][i] for g, i in enumerate(combo)) for combo in indexed] or [()]
    cards = []
    accepts, unverified = _accepts(rule), _unverified(rule)
    for part, combo in enumerate(combos, 1):
        regex = _search(include + [_block(chunk) for chunk in combo], exclude)
        assert len(regex) <= limit, regex
        card_id = rule.id if len(combos) == 1 else f"{rule.id}-{part}"
        cards.append(Card(card_id, rule.id, rule.intent, rule.title, rule.explanation, regex, accepts, skips,
                          part, len(combos), rule.priority, rule.stage, rule.scope.item_class, unverified))
    return cards


def _bulk_cards(data, rule: Rule, penalties: list[str] | None = None) -> list[Card]:
    """Waystone and tablet keep searches, compiled by the bulk keep search."""
    if rule.bulk == "run-waystones":
        result = bulk_items.run_waystones(penalties)
    else:
        scope = next((s for s in bulk_items.scopes() if s.id == rule.bulk), None)
        if scope is None:
            raise CompileError(f"Unknown bulk search {rule.bulk}")
        result = bulk_items.keep(scope, data, STAGE_DEPTH[rule.stage], penalties)
    if not result["regex"]:
        raise CompileError(f"{rule.title}: no search fits")
    # Only notes that say what the search does reach the card; the rest is detail.
    notes = [note for note in result["notes"] if not note.startswith(("Saved ", "Unverified clipboard"))]
    details = [note for note in result["notes"] if note not in notes]
    return [Card(rule.id, rule.id, rule.intent, rule.title, rule.explanation, result["regex"], notes, [],
                 1, 1, rule.priority, rule.stage, rule.scope.item_class, _unverified(rule), details)]


def compile_rules(data, rules: list[Rule], *, penalties: list[str] | None = None) -> tuple[list[Card], list[dict]]:
    """Cards for every rule, highest priority first, and the rules that could not compile."""
    cards, unavailable = [], []
    for rule in sorted(rules, key=lambda rule: rule.priority):
        try:
            cards += _bulk_cards(data, rule, penalties) if rule.bulk else compile_rule(data, rule)
        except (CompileError, ValueError) as exc:
            unavailable.append({"rule": rule.id, "title": rule.title, "reason": str(exc)})
    return cards, unavailable


def plan(data, item_class: str, intent: str, stage: str | None = None, *, build: str | dict | None = None,
         element: str | None = None, variant: str | None = None, penalties: list[str] | None = None,
         spell_minimum: int = 0) -> dict[str, Any]:
    """The ordered search cards for one item class and intent. build is a template name or dict
    (default: the stash.archetype setting); stage defaults to stash.league_stage."""
    stage = stash_rules.stage_name(stage)
    template = build if isinstance(build, dict) else stash_rules.archetype(build)
    rules = stash_rules.intent_rules(data, item_class, intent, stage, build=template, element=element,
                                     variant_name=variant, spell_minimum=spell_minimum)
    cards, unavailable = compile_rules(data, rules, penalties=penalties)
    return {"itemClass": item_class, "intent": intent, "stage": stage, "variant": variant, "element": element,
            "build": template["id"] if template else None, "cards": [card.json() for card in cards],
            "unavailable": unavailable}


CLASS_NAMES = {
    "ring": "Rings", "amulet": "Amulets", "belt": "Belts", "wand": "Wands", "staff": "Staves",
    "staves": "Staves", "focus": "Foci", "foci": "Foci", "jewel": "Jewels", "tablet": "Tablet",
    "waystone": "Waystones",
}
CLASS_LABELS = {"Tablet": "Tablets"}
INTENT_LABELS = {"craft": "Find crafting bases", "keep": "Keep for my build", "sell": "Sell",
                 "trash": "Trash"}
ELEMENTS = ("lightning", "fire", "cold", "chaos", "physical")


def item_class(name: str) -> str:
    """A stash item class from a friendly name: ring, Rings, staff, tablets."""
    key = name.strip().casefold()
    for known in (*stash_rules.CLASSES, "Waystones"):
        if key in (known.casefold(), CLASS_LABELS.get(known, known).casefold()):
            return known
    found = CLASS_NAMES.get(key) or CLASS_NAMES.get(key.removesuffix("s"))
    if found is None:
        raise ValueError(f"Unknown item class {name}. Choose one of "
                         + ", ".join(CLASS_LABELS.get(c, c) for c in (*stash_rules.CLASSES, "Waystones")))
    return found


def intents(item_class_name: str, build: dict | None) -> list[str]:
    if item_class_name == "Waystones":
        return ["keep", "sell"]
    if item_class_name == "Tablet":
        return ["craft", "keep", "sell", "trash"]
    return [intent for intent in ("craft", "keep", "sell", "trash") if intent != "keep" or build]


def flows(data, stage: str | None = None) -> dict[str, Any]:
    """What the stash tab offers: the stage, the build template, and per class its variants and
    intents. Keep for my build is offered only with a build template (stash.archetype)."""
    stage = stash_rules.stage_name(stage)
    build = stash_rules.archetype()
    rules = stash_rules.rules_data()
    classes = []
    for name in ("Rings", "Amulets", "Belts", "Wands", "Staves", "Foci", "Jewels", "Tablet", "Waystones"):
        classes.append({
            "id": name, "label": CLASS_LABELS.get(name, name), "intents": intents(name, build),
            "variants": stash_rules.variants(data, name),
            "variantRequired": name == "Tablet",
            "elements": list(ELEMENTS) if name in stash_rules.CASTER_WEAPONS else [],
            "bands": name in ("Rings", "Amulets", "Jewels", "Tablet", "Waystones"),
        })
    return {
        "stage": stage, "stages": [{"id": key, "label": rules["stages"][key]["label"]} for key in stash_rules.STAGES],
        "build": {"id": build["id"], "label": build["label"], "element": build.get("spell_element")} if build else None,
        "builds": [{"id": key, "label": value["label"]} for key, value in rules["archetypes"].items()],
        "intents": [{"id": key, "label": label} for key, label in INTENT_LABELS.items()],
        "classes": classes, "unverified": stash_rules.unverified(),
    }


def check_first(data, stage: str | None = None, *, spell_minimum: int = 0) -> dict[str, Any]:
    """The valuable-as-is cards, checked before any other search."""
    stage = stash_rules.stage_name(stage)
    cards, unavailable = compile_rules(data, stash_rules.valuable_rules(data, stage, spell_minimum=spell_minimum))
    return {"stage": stage, "cards": [card.json() for card in cards], "unavailable": unavailable}
