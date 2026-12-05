"""Read what a player says about an item: "energy shield boots", "good life", "two resistances", "+3 minion skills".

The result is always one of the exact wants craft_sim understands, so nothing is priced that was not
said back to the player.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from math import ceil
from typing import Any

from . import craft_sim
from .craft_sim import Want
from .crafting_tools import CraftItem

Row = dict[str, Any]

# The share of a modifier's tiers, from the best one down, that each word accepts.
QUALITIES = {"top": 0.0, "good": 1 / 3, "decent": 2 / 3, "any": 1.0}
_QUALITY_WORDS = {"best": "top", "perfect": "top", "high": "good", "great": "good", "nice": "good", "ok": "decent", "okay": "decent",
                  "medium": "decent", "mid": "decent", "some": "decent", "low": "any"}
_COUNTS = {"one": 1, "two": 2, "three": 3, "four": 4, "both": 2, "a": 1}
_PHRASES = (
    (r"\bes\b", "energy shield"), (r"\b(?:res|resists?|resistances)\b", "resistance"), (r"\bphys\b", "physical"),
    (r"\bms\b|\bmove(?:ment)? ?speed\b", "movement speed"), (r"\bdmg\b", "damage"), (r"\bcrit\b", "critical"), (r"\bregen\b", "regeneration"),
    (r"\bele\b", "elemental"), (r"\bmagic find\b|\bmf\b", "rarity of items"), (r"\blvls?\b", "level"),
    (r"\bflat ((?:\w+ )?)(physical|fire|cold|lightning|chaos)(?: damage)?\b", r"adds \1\2 damage"), (r"\bflat\b", ""),
    (r"\bpercent\b", "%"), (r"\bor (?:more|better|higher)\b|\bat least\b|\bmin(?:imum)?\b", ""),
)
_STOP = {"to", "of", "the", "and", "with", "on", "your", "in", "all", "mod", "mods", "modifier", "modifiers", "tier", "roll", "rolls", "max"}
_ELEMENTS = ("fire resistance", "cold resistance", "lightning resistance")
_NUMBER = re.compile(r"(?:>=|over|\+)?\s*(\d+(?:\.\d+)?)\s*(?:%|\+)*")
_TIER = re.compile(r"\bt(?:ier\s*)?(\d+)\b")
_DEFENCES = {"energy shield": "int", "evasion": "dex", "armour": "str", "armor": "str"}
_CLASSES = {"quarterstaff": "Warstaff", "quarterstave": "Warstaff", "stave": "Staff", "chest": "Body Armour", "body": "Body Armour",
            "robe": "Body Armour", "helm": "Helmet", "boot": "Boots", "glove": "Gloves", "foci": "Focus", "neck": "Amulet",
            "two handed mace": "Two Hand Mace", "two hand mace": "Two Hand Mace", "mace": "One Hand Mace"}


# The base -------------------------------------------------------------------------------------------

def read_base(game, text: str, level: int, classes, wants: str = "") -> tuple[str, str | None]:
    """The base with this name, or a common late one for words such as "evasion boots". Also says when it chose."""
    try:
        return game.base_by_name(text)[1]["name"], None
    except (KeyError, ValueError):
        pass
    said = " ".join(re.findall(r"[a-z]+", re.sub(r"\bes\b", "energy shield", text.lower())))
    names = {**{name.lower(): name for name in classes}, **_CLASSES}
    # An energy shield is not a shield.
    kind = said.replace("energy shield", " ")
    found = max((word for word in names if re.search(rf"\b{word}(?:s|es)?\b", kind)), key=len, default=None)
    if found is None:
        raise ValueError(f"No base or kind of item is called {text!r}. Use a base name or one of {', '.join(sorted(classes))}.")
    item_class = names[found]
    rest = ("energy shield " if "energy shield" in said else "") + re.sub(rf"\b{found}(?:s|es)?\b", "", kind).replace("body", "")
    bases = [base for key, base in game.bases.items() if game._is_real_base(key, base) and base["item_class"] == item_class
             and "runeforged" not in base["tags"] and (base.get("requirements") or {}).get("level", 0) <= level]
    chosen = []
    for words in (rest, re.sub(r"\bes\b", "energy shield", wants.lower())):
        kinds = {tag for word, tag in _DEFENCES.items() if word in words}
        tag = "_".join(kind for kind in ("str", "dex", "int") if kind in kinds) + "_armour"
        chosen = [base for base in bases if kinds and tag in base["tags"]]
        if chosen:
            break
    bases = chosen or bases
    if not bases:
        raise ValueError(f"No {item_class} base can be used at level {level}.")
    # Some bases exclude modifiers. The most common kind does not.
    kinds_of = Counter(frozenset(base["tags"]) for base in bases)
    usual = max(kinds_of, key=lambda tags: (kinds_of[tags], sorted(tags)))
    base = max((base for base in bases if frozenset(base["tags"]) == usual), key=lambda base: (base.get("drop_level") or 0, base["name"]))
    return base["name"], f"{base['name']} stands for {text!r}. Other bases of the same kind cost about the same."


# Modifiers -------------------------------------------------------------------------------------------

def _tokens(text: str) -> list[str]:
    words = re.findall(r"[a-z]+", text.lower())
    return [word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word for word in words]


def _families(item: CraftItem, special: tuple) -> dict[str, list]:
    """Modifiers by text. The same text from an essence or bone is the same wish."""
    found = defaultdict(list)
    for affix in dict.fromkeys((*item.natural, *special)):
        found[craft_sim.affix_template(item, affix)].append(affix)
    return found


def _matches(item: CraftItem, words: str, special: tuple) -> list[str]:
    """Modifier texts with all these words, the one that says least else first."""
    asked = [token for token in _tokens(words) if token not in _STOP]
    if not asked:
        return []
    ranked = []
    for text, affixes in _families(item, special).items():
        said = [token for token in _tokens(text) if token not in _STOP]
        if all(any(token.startswith(word) or len(token) > 3 and word.startswith(token) for token in said) for word in asked):
            extra = len(set(said)) - len(set(asked)) + 2 * text.count(" / ")
            ranked.append((extra, -sum(affix.weight or 0 for affix in affixes), text))
    return [text for *_, text in sorted(ranked)]


def _single(item: CraftItem, text: str, special: tuple, quality: str) -> tuple[Want, Row]:
    words = text.lower().strip()
    tier = _TIER.search(words)
    words = _TIER.sub(" ", words)
    for pattern, better in _PHRASES:
        words = re.sub(pattern, better, words)
    number = None
    percent = "%" in words
    if found := _NUMBER.search(words):
        number = float(found[1])
        words = words[:found.start()] + " " + words[found.end():]
    for word in re.findall(r"[a-z]+", words):
        if word in QUALITIES or word in _QUALITY_WORDS:
            quality = _QUALITY_WORDS.get(word, word)
            words = re.sub(rf"\b{word}\b", " ", words, count=1)
    texts = _matches(item, words, special)
    if not percent and "adds" not in words and _tokens(words) in (["physical"], ["physical", "damage"]):
        # On a weapon this is mostly the percentage, and "flat phys" is the other one.
        percent = True
    if percent:
        texts.sort(key=lambda found: "#%" not in found)
    if not texts:
        raise ValueError(f"No modifier on {item.base['name']} fits {text!r}. Look it up with craft_mods.")
    chosen = texts[0]
    family = _families(item, special)[chosen]
    legal = [affix for affix in family if affix.level <= item.level]
    if not legal:
        raise ValueError(f"{chosen!r} needs item level {min(affix.level for affix in family)}.")
    values = sorted({craft_sim.value(item, affix, 0) for affix in legal if affix in item.tiers}
                    or {craft_sim.value(item, affix, 0) for affix in legal}, reverse=True)
    if number is None:
        if tier and int(tier[1]) > len(values):
            raise ValueError(f"{chosen!r} has {len(values)} tiers, not {tier[1]}.")
        count = int(tier[1]) if tier else max(1, ceil(len(values) * QUALITIES[quality] - 1e-9))
        number = values[max(count, 1) - 1]
    want = craft_sim.wish(item, f">={number:g} {chosen}", special)
    return want, {"asked": text, "means": chosen, "atLeast": number, "best": max(craft_sim.value(item, affix, 1) for affix in legal),
                  **({"notMeant": texts[1:4]} if len(texts) > 1 else {})}


def read_wants(item: CraftItem, texts: list[str], special: tuple, quality: str = "good") -> tuple[list[Want], list[Row]]:
    """Every wanted modifier with what was understood."""
    read = read_each(item, texts, special, quality)
    return [want for wants, _ in read for want in wants], [row for _, rows in read for row in rows]


def read_each(item: CraftItem, texts: list[str], special: tuple, quality: str = "good",
              named: list[Want] | None = None) -> list[tuple[list[Want], list[Row]]]:
    """The wants and what was understood for each text. "2 of a, b, c" and "a or b" leave a choice."""
    if quality not in QUALITIES:
        raise ValueError(f"quality is one of {', '.join(QUALITIES)}.")
    found_wants: list[tuple[int, str, list[tuple[Want, Row]]]] = []
    for text in texts:
        count, options = 1, [text]
        said = text.lower().strip()
        if found := re.fullmatch(r"(?:any )?(\d|one|two|three|four) (?:of|from) (.+)", said):
            count, options = int(_COUNTS.get(found[1], found[1])), re.split(r"\s*(?:,|/|\bor\b|\band\b)\s*", found[2])
        elif found := re.fullmatch(r"(?:(\d|one|two|three|a|both) )?((?:any|top|best|good|high|great|nice|decent|ok|okay|some|low) )?"
                                   r"(?:elemental |ele )?(?:res|resists?|resistances?)( t\d+| \d+%?\+?)?", said):
            count = int(_COUNTS.get(found[1] or "one", found[1] or 1))
            # "Any resistance" leaves the element open and says nothing about the roll.
            words = "" if found[2] == "any " else found[2] or ""
            options = [f"{words}{element}{found[3] or ''}" for element in _ELEMENTS]
        elif re.search(r"\bor\b(?! (?:more|better|higher))", said):
            options = re.split(r"\s*(?:,|\bor\b(?! (?:more|better|higher)))\s*", said)
        options = [option for option in options if option.strip()]
        if count > len(options):
            raise ValueError(f"{text!r} asks for {count} of {len(options)} modifiers.")
        found_wants.append((count, text, [_single(item, option, special, quality) for option in options]))
    # A modifier wanted by name does not also count as one of a choice.
    singles = [*(named or []), *(group[0][0] for _, _, group in found_wants if len(group) == 1)]
    taken = {affix.groups for want in singles for affix in want.tiers}
    result = []
    for count, text, group in found_wants:
        if len(group) > 1:
            group = [(want, row) for want, row in group if not any(affix.groups in taken for affix in want.tiers)]
            if len(group) < count:
                raise ValueError(f"{text!r} has too few modifiers left besides the ones you named.")
            group = [(want, {**row, "asked": text, "need": f"{count} of {len(group)}"}) for want, row in group]
        result.append(([craft_sim.either([want for want, _ in group])] * count, [row for _, row in group]))
    return result
