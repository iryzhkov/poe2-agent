"""Path of Exile 2 item filter files: parse, edit, render and evaluate them.

A filter is a list of blocks. Each block starts with Show, Hide or Minimal and holds condition
lines (what items it applies to) and action lines (how matching items look and sound). The game
checks blocks from the top; the first block whose conditions all hold decides how an item is
shown, unless that block has Continue, in which case its actions are remembered and checking
carries on. An item that matches no block is shown.

Parsing is lossless: text that is not edited is written back byte for byte, including comments
and spacing, so a forked NeverSink filter stays diffable against its source. Only edited blocks
are rendered again from their parsed form.

The evaluator implements the conditions that decide most outcomes (class, base type, rarity,
levels, stack size, sockets, quality, flags, explicit mods). Conditions it does not know are
reported as uncertain rather than guessed.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field
from typing import Any, Iterable

VISIBILITIES = ("Show", "Hide", "Minimal")
RARITIES = ("Normal", "Magic", "Rare", "Unique")
OPERATORS = ("==", "!=", "<=", ">=", "<", ">", "=")

NUMERIC_CONDITIONS = {
    "AreaLevel": "area_level",
    "ItemLevel": "item_level",
    "DropLevel": "drop_level",
    "Quality": "quality",
    "StackSize": "stack_size",
    "GemLevel": "gem_level",
    "Sockets": "sockets",
    "Width": "width",
    "Height": "height",
    "WaystoneTier": "waystone_tier",
    "UnidentifiedItemTier": "unidentified_tier",
    "BaseArmour": "base_armour",
    "BaseEvasion": "base_evasion",
    "BaseEnergyShield": "base_energy_shield",
}
STRING_CONDITIONS = {"Class": "item_class", "BaseType": "base_type"}
MOD_CONDITIONS = {"HasExplicitMod": "explicit_mods", "HasEnchantment": "enchantments"}
BOOL_CONDITIONS = {
    "Corrupted": "corrupted",
    "Mirrored": "mirrored",
    "Identified": "identified",
    "AnyEnchantment": "any_enchantment",
    "TwiceCorrupted": "twice_corrupted",
    "IsVaalUnique": "vaal_unique",
    "HasVaalUniqueMod": "vaal_unique_mod",
    "AlwaysShow": None,
}
CONDITIONS = {"Rarity", *NUMERIC_CONDITIONS, *STRING_CONDITIONS, *MOD_CONDITIONS, *BOOL_CONDITIONS}
ACTIONS = {
    "SetFontSize",
    "SetTextColor",
    "SetBorderColor",
    "SetBackgroundColor",
    "PlayAlertSound",
    "PlayAlertSoundPositional",
    "CustomAlertSound",
    "CustomAlertSoundOptional",
    "PlayEffect",
    "MinimapIcon",
    "DisableDropSound",
    "EnableDropSound",
    "DisableDropSoundIfAlertSound",
    "EnableDropSoundIfAlertSound",
    "Continue",
}
# Values of these keywords are names and are written in quotes.
QUOTED_KEYWORDS = {"Class", "BaseType", "HasExplicitMod", "HasEnchantment", "CustomAlertSound", "CustomAlertSoundOptional"}
COLOR_ACTIONS = {"SetTextColor", "SetBorderColor", "SetBackgroundColor"}
MAX_FONT_SIZE = 45
MIN_FONT_SIZE = 1


class FilterError(ValueError):
    """Raised for filter text or edits that cannot be applied."""


def _split_comment(text: str) -> tuple[str, str | None]:
    """Split a line into code and its trailing '# comment', ignoring '#' inside quotes."""
    quoted = False
    for index, char in enumerate(text):
        if char == '"':
            quoted = not quoted
        elif char == "#" and not quoted:
            return text[:index].rstrip(), text[index + 1 :].strip()
    return text.rstrip(), None


@dataclass
class Line:
    """One condition or action line inside a block."""

    keyword: str
    op: str | None = None
    values: list[str] = field(default_factory=list)
    comment: str | None = None
    raw: str | None = None

    @classmethod
    def parse(cls, text: str) -> "Line":
        code, comment = _split_comment(text)
        try:
            tokens = shlex.split(code, posix=True)
        except ValueError:
            tokens = code.split()
        if not tokens:
            raise FilterError(f"Empty filter line: {text!r}")
        keyword, rest = tokens[0], tokens[1:]
        op = None
        if rest:
            match = re.match(r"^(==|!=|<=|>=|<|>|=)(.*)$", rest[0])
            if match:
                op = match.group(1)
                rest = ([match.group(2)] if match.group(2) else []) + rest[1:]
        return cls(keyword, op, rest, comment, text)

    @property
    def is_condition(self) -> bool:
        return self.keyword in CONDITIONS

    @property
    def is_action(self) -> bool:
        return self.keyword in ACTIONS

    def render(self) -> str:
        parts = [self.keyword]
        values = list(self.values)
        if self.op and self.keyword in MOD_CONDITIONS and values and values[0].isdigit():
            parts.append(self.op + values.pop(0))  # match count, as in HasExplicitMod >=2 "..."
        elif self.op:
            parts.append(self.op)
        for value in values:
            if '"' in value or "\n" in value or "\r" in value or "#" in value:
                # A filter has no escape for these, so the line would not read back as written.
                raise FilterError(f"{self.keyword} value {value!r} contains a quote, '#' or a line break.")
            quoted = self.keyword in QUOTED_KEYWORDS or " " in value
            parts.append(f'"{value}"' if quoted else value)
        text = "\t" + " ".join(parts)
        return f"{text} # {self.comment}" if self.comment else text

    def text(self) -> str:
        return self.raw if self.raw is not None else self.render()

    def summary(self) -> str:
        return " ".join([self.keyword, *([self.op] if self.op else []), *self.values])


@dataclass
class Block:
    visibility: str
    lines: list[Line] = field(default_factory=list)
    comment: str | None = None
    leading: list[str] = field(default_factory=list)
    raw: list[str] | None = None
    start_line: int = 0

    @property
    def conditions(self) -> list[Line]:
        return [line for line in self.lines if not line.is_action]

    @property
    def actions(self) -> list[Line]:
        return [line for line in self.lines if line.is_action and line.keyword != "Continue"]

    @property
    def continues(self) -> bool:
        return any(line.keyword == "Continue" for line in self.lines)

    def touch(self) -> None:
        """Mark the block as edited so it is rendered from its parsed form."""
        self.raw = None
        for line in self.lines:
            line.raw = None

    def get(self, keyword: str) -> Line | None:
        return next((line for line in self.lines if line.keyword == keyword), None)

    def set(self, keyword: str, values: Iterable[Any], op: str | None = None) -> None:
        values = [str(value) for value in values]
        existing = self.get(keyword)
        if existing:
            existing.op, existing.values = op, values
        else:
            line = Line(keyword, op, values)
            if line.is_action or keyword == "Continue":
                self.lines.insert(len(self.lines) - (1 if self.continues and keyword != "Continue" else 0), line)
            else:
                self.lines.insert(len(self.conditions), line)
        self.touch()

    def remove(self, keyword: str) -> bool:
        before = len(self.lines)
        self.lines = [line for line in self.lines if line.keyword != keyword]
        if len(self.lines) != before:
            self.touch()
            return True
        return False

    def render(self) -> list[str]:
        if self.raw is not None:
            return list(self.raw)
        head = f"{self.visibility} # {self.comment}" if self.comment else self.visibility
        return [head, *(line.text() for line in self.lines)]

    def text(self) -> str:
        return "\n".join(self.render())

    def style(self) -> dict[str, list[str]]:
        return {line.keyword: line.values for line in self.actions}

    def summary(self, index: int) -> dict[str, Any]:
        return {
            "block": index,
            "line": self.start_line,
            "visibility": self.visibility,
            "comment": self.comment,
            "conditions": [line.summary() for line in self.conditions],
            "style": {key: " ".join(values) for key, values in self.style().items()},
            "continue": self.continues,
        }


@dataclass
class Filter:
    blocks: list[Block] = field(default_factory=list)
    trailer: list[str] = field(default_factory=list)
    newline_at_end: bool = True

    @classmethod
    def parse(cls, text: str) -> "Filter":
        lines = text.splitlines()
        result = cls(newline_at_end=text.endswith("\n") or not text)
        pending: list[str] = []
        current: Block | None = None

        def close() -> None:
            nonlocal current
            if current is not None:
                result.blocks.append(current)
                current = None

        for number, text_line in enumerate(lines, start=1):
            stripped = text_line.strip()
            code, comment = _split_comment(stripped)
            first = code.split(maxsplit=1)[0] if code else ""
            if first in VISIBILITIES and code == first:
                close()
                current = Block(first, comment=comment, leading=pending, raw=[text_line], start_line=number)
                pending = []
            elif current is not None and code:
                current.lines.append(Line.parse(text_line))
                current.raw.append(text_line)  # type: ignore[union-attr]
            elif current is not None and not stripped:
                close()
                pending.append(text_line)
            elif current is not None:
                # A comment line inside a block: keep it in the block's text, not as a rule.
                current.raw.append(text_line)  # type: ignore[union-attr]
            else:
                pending.append(text_line)
        close()
        result.trailer = pending
        return result

    def render(self) -> str:
        out: list[str] = []
        for block in self.blocks:
            out.extend(block.leading)
            out.extend(block.render())
        out.extend(self.trailer)
        text = "\n".join(out)
        return text + "\n" if self.newline_at_end and text else text

    def header_info(self) -> dict[str, str]:
        """Name, version and type lines from the comment header (online and NeverSink filters)."""
        return self.read_header(self.blocks[0].leading if self.blocks else self.trailer)

    @staticmethod
    def read_header(lines: list[str]) -> dict[str, str]:
        info: dict[str, str] = {}
        for line in lines[:60]:
            if _split_comment(line.strip())[0] in VISIBILITIES:
                break
            match = re.match(r"^#\s*(name|version|filterVersion|filterType|lastUpdate):(.*)$", line.strip())
            if match:
                info[match.group(1)] = match.group(2).strip()
            match = re.match(r"^#\s*(VERSION|TYPE|STYLE|AUTHOR):\s*(.*)$", line.strip())
            if match:
                info.setdefault(match.group(1).lower(), match.group(2).strip())
        return info

    def search(self, query: str | None = None, visibility: str | None = None) -> list[tuple[int, Block]]:
        needle = query.lower() if query else None
        found = []
        for index, block in enumerate(self.blocks):
            if visibility and block.visibility.lower() != visibility.lower():
                continue
            if needle and needle not in block.text().lower() and needle not in "\n".join(block.leading).lower():
                continue
            found.append((index, block))
        return found


def parse_blocks(text: str) -> list[Block]:
    """Blocks from a snippet of filter text, for inserting into a filter."""
    blocks = Filter.parse(text).blocks
    if not blocks:
        raise FilterError("The text holds no Show, Hide or Minimal block.")
    for block in blocks:
        block.touch()
    return blocks


# Evaluation ------------------------------------------------------------------------------


@dataclass
class FilterItem:
    """The properties of a dropped item that filter conditions look at."""

    item_class: str
    base_type: str
    rarity: str = "Normal"
    item_level: int = 1
    area_level: int | None = None
    drop_level: int = 1
    quality: int = 0
    stack_size: int = 1
    sockets: int = 0
    width: int = 1
    height: int = 1
    gem_level: int = 0
    waystone_tier: int = 0
    unidentified_tier: int = 0
    base_armour: int = 0
    base_evasion: int = 0
    base_energy_shield: int = 0
    identified: bool = False
    corrupted: bool = False
    mirrored: bool = False
    twice_corrupted: bool = False
    any_enchantment: bool = False
    vaal_unique: bool = False
    vaal_unique_mod: bool = False
    explicit_mods: list[str] = field(default_factory=list)
    enchantments: list[str] = field(default_factory=list)
    label: str | None = None

    def __post_init__(self) -> None:
        if self.area_level is None:
            self.area_level = self.item_level
        if self.rarity not in RARITIES:
            matches = [rarity for rarity in RARITIES if rarity.lower() == str(self.rarity).lower()]
            if not matches:
                raise FilterError(f"Unknown rarity {self.rarity!r}; use one of {', '.join(RARITIES)}.")
            self.rarity = matches[0]

    @property
    def name(self) -> str:
        return self.label or f"{self.rarity} {self.base_type}"

    @classmethod
    def from_text(cls, text: str, area_level: int | None = None) -> "FilterItem":
        """An item from the text the game copies with Ctrl+C."""
        lines = [line.strip() for line in text.replace("\r", "").split("\n")]
        sections: list[list[str]] = [[]]
        for line in lines:
            if line.startswith("--------"):
                sections.append([])
            elif line:
                sections[-1].append(line)
        header = sections[0]
        fields: dict[str, str] = {}
        for line in lines:
            key, sep, value = line.partition(": ")
            if sep:
                fields.setdefault(key, value)
        item_class = fields.get("Item Class")
        if not item_class:
            raise FilterError("The item text has no 'Item Class:' line; copy the item with Ctrl+C in game.")
        rarity = fields.get("Rarity", "Normal")
        names = [line for line in header if ": " not in line]
        base_type = names[-1] if names else item_class
        if rarity == "Magic" and names:
            base_type = names[-1]  # magic names include affixes; the base is inside the name
        number = lambda key, default=0: int(re.sub(r"[^\d]", "", fields.get(key, "").split("/")[0] or "") or default)
        sockets = fields.get("Sockets", "")
        # Endgame drops can read 'Unidentified (Tier 5)': the tier culls low modifiers on identify.
        unid = [match for line in lines if (match := re.fullmatch(r"Unidentified(?: \(Tier (\d+)\))?", line))]
        unidentified = bool(unid)
        unidentified_tier = int(unid[0].group(1)) if unid and unid[0].group(1) else 0
        mod_lines = []
        if not unidentified and len(sections) > 2:
            for section in sections[1:]:
                if not any(": " in line for line in section):
                    mod_lines.extend(section)
        # Advanced copies (Ctrl+Alt+C) add lines like '{ Suffix Modifier "of Static" (Tier: 5) }'.
        # HasExplicitMod matches these modifier names, not the stat text.
        mod_names = [match.group(1) for line in lines if (match := re.match(r'\{ .*Modifier "([^"]+)"', line))]
        return cls(
            item_class=item_class,
            base_type=base_type,
            rarity=rarity,
            item_level=number("Item Level", 1),
            area_level=area_level,
            quality=number("Quality"),
            stack_size=number("Stack Size", 1),
            sockets=len(sockets.split()) if sockets else 0,
            gem_level=number("Level") if "Gem" in item_class else 0,
            waystone_tier=number("Waystone Tier"),
            identified=not unidentified,
            unidentified_tier=unidentified_tier,
            corrupted=any(line == "Corrupted" for line in lines),
            mirrored=any(line == "Mirrored" for line in lines),
            explicit_mods=mod_lines + mod_names,
        )


def _compare(actual: float, op: str | None, expected: float) -> bool:
    if op in (None, "=", "=="):
        return actual == expected
    return {
        "!=": actual != expected,
        "<": actual < expected,
        "<=": actual <= expected,
        ">": actual > expected,
        ">=": actual >= expected,
    }[op]


def _numbers(line: Line) -> list[float]:
    out = []
    for value in line.values:
        try:
            out.append(float(value))
        except ValueError as exc:
            raise FilterError(f"{line.keyword} expects numbers, got {value!r}") from exc
    return out


def _lowered_values(line: Line) -> list[str]:
    """The line's values in lower case, kept on the line while its values stay the same.

    Previews evaluate every sample drop against thousands of base filter blocks, so lowering the
    same BaseType lists again for each drop was a large share of a preview. The copy of the
    values the cache was made from detects any later change to them, in place or not.
    """
    cached = line.__dict__.get("_lowered")
    if cached is not None and cached[0] == line.values:
        return cached[1]
    lowered = [value.lower() for value in line.values]
    line.__dict__["_lowered"] = (list(line.values), lowered)
    return lowered


def condition_holds(line: Line, item: FilterItem) -> bool | None:
    """Whether one condition holds for the item; None when the evaluator does not know it."""
    keyword = line.keyword
    if keyword in NUMERIC_CONDITIONS:
        actual = getattr(item, NUMERIC_CONDITIONS[keyword])
        numbers = _numbers(line)
        if line.op in (None, "=", "=="):
            return any(actual == number for number in numbers)
        return bool(numbers) and _compare(actual, line.op, numbers[0])
    if keyword == "Rarity":
        actual = RARITIES.index(item.rarity)
        ranks = [RARITIES.index(value) for value in line.values if value in RARITIES]
        if line.op in (None, "=", "=="):
            return actual in ranks
        if line.op == "!=":
            return actual not in ranks
        return bool(ranks) and _compare(actual, line.op, ranks[0])
    if keyword in STRING_CONDITIONS:
        actual = getattr(item, STRING_CONDITIONS[keyword]).lower()
        values = _lowered_values(line)
        if line.op == "==":
            return actual in values
        hit = any(value in actual for value in values)
        return not hit if line.op == "!=" else hit
    if keyword in MOD_CONDITIONS:
        mods = [mod.lower() for mod in getattr(item, MOD_CONDITIONS[keyword])]
        values = list(line.values)
        count_op, count = None, None
        if line.op and values and values[0].isdigit():
            count_op, count = line.op, int(values.pop(0))
        matched = sum(1 for value in values if any(value.lower() in mod for mod in mods))
        if count_op:
            return _compare(matched, count_op, count)  # type: ignore[arg-type]
        return matched > 0
    if keyword in BOOL_CONDITIONS:
        attribute = BOOL_CONDITIONS[keyword]
        if attribute is None:
            return None
        expected = (line.values[0].lower() == "true") if line.values else True
        return getattr(item, attribute) == expected
    return None


def block_matches(block: Block, item: FilterItem) -> tuple[bool, list[str]]:
    """Whether the block applies to the item, and which of its conditions could not be evaluated.

    A block with a condition the evaluator does not know is treated as not matching, and the
    condition is reported, so an unknown condition never makes a block swallow every item.
    """
    uncertain = []
    # The lines directly rather than block.conditions, which builds a new list on every call.
    for line in block.lines:
        if line.keyword in ACTIONS:
            continue
        result = condition_holds(line, item)
        if result is None:
            uncertain.append(line.summary())
        elif not result:
            return False, []
    return not uncertain, uncertain


def evaluate(filter_: Filter, item: FilterItem) -> dict[str, Any]:
    """How the game would show the item: visibility, the deciding block and the final style."""
    style: dict[str, list[str]] = {}
    continued: list[int] = []
    uncertain: list[dict[str, Any]] = []
    for index, block in enumerate(filter_.blocks):
        matched, unknown = block_matches(block, item)
        if unknown:
            uncertain.append({"block": index, "line": block.start_line, "conditions": unknown})
        if not matched:
            continue
        for key, values in block.style().items():
            style[key] = values
        if block.continues:
            continued.append(index)
            continue
        return {
            "item": item.name,
            "areaLevel": item.area_level,
            "shown": block.visibility != "Hide",
            "visibility": block.visibility,
            "block": index,
            "line": block.start_line,
            "comment": block.comment,
            "style": {key: " ".join(values) for key, values in style.items()},
            "continuedThrough": continued,
            "uncertain": uncertain,
        }
    last = filter_.blocks[continued[-1]] if continued else None
    return {
        "item": item.name,
        "areaLevel": item.area_level,
        "shown": last.visibility != "Hide" if last else True,
        "visibility": last.visibility if last else "Show",
        "block": continued[-1] if continued else None,
        "line": last.start_line if last else None,
        "comment": last.comment if last else "no block matched; the game shows unmatched items",
        "style": {key: " ".join(values) for key, values in style.items()},
        "continuedThrough": continued,
        "uncertain": uncertain,
    }


# Validation ------------------------------------------------------------------------------


def unknown_keywords(filter_: Filter) -> set[str]:
    return {line.keyword for block in filter_.blocks for line in block.lines if line.keyword not in CONDITIONS and line.keyword not in ACTIONS}


def write_check(before: Filter, after: Filter | str, problems: list[dict[str, Any]]) -> list[str]:
    """Reasons not to write a filter: errors in the text as it will be saved, or keywords that
    were not in the filter before (a typo in an edit would otherwise only be a warning)."""
    reasons = [problem["message"] for problem in problems if problem["severity"] == "error"]
    new = sorted(unknown_keywords(Filter.parse(after) if isinstance(after, str) else after) - unknown_keywords(before))
    reasons += [f"Unknown keyword {keyword!r}; the game would reject the filter." for keyword in new]
    return reasons


def validate(filter_: Filter, base_names: set[str] | None = None, class_names: set[str] | None = None) -> list[dict[str, Any]]:
    """Problems the game would reject or that make a rule silently match nothing."""
    problems: list[dict[str, Any]] = []
    lower_bases = {name.lower() for name in base_names or ()}
    lower_classes = {name.lower() for name in class_names or ()}

    def report(block: Block, index: int, severity: str, message: str) -> None:
        problems.append({"block": index, "line": block.start_line, "severity": severity, "message": message})

    for index, block in enumerate(filter_.blocks):
        if block.visibility == "Minimal":
            report(block, index, "error", "Path of Exile 2 does not accept Minimal blocks; use Show with a small style.")
        for line in block.lines:
            keyword = line.keyword
            if keyword not in CONDITIONS and keyword not in ACTIONS:
                report(block, index, "warning", f"Unknown keyword {keyword!r}; the game may reject the filter.")
                continue
            try:
                if keyword in NUMERIC_CONDITIONS:
                    _numbers(line)
            except FilterError as exc:
                report(block, index, "error", str(exc))
            if keyword == "Rarity":
                bad = [value for value in line.values if value not in RARITIES]
                if bad:
                    report(block, index, "error", f"Unknown rarity {', '.join(bad)}.")
            if keyword == "BaseType" and lower_bases:
                for value in line.values:
                    lowered = value.lower()
                    hit = lowered in lower_bases if line.op == "==" else any(lowered in name for name in lower_bases)
                    if not hit:
                        report(block, index, "warning", f"BaseType {value!r} matches no item base in the game data.")
            if keyword == "Class" and lower_classes:
                for value in line.values:
                    lowered = value.lower()
                    hit = lowered in lower_classes if line.op == "==" else any(lowered in name for name in lower_classes)
                    if not hit:
                        report(block, index, "warning", f"Class {value!r} matches no item class in the game data.")
            if keyword in COLOR_ACTIONS:
                try:
                    channels = [int(value) for value in line.values]
                except ValueError:
                    channels = []
                if len(channels) not in (3, 4) or any(not 0 <= value <= 255 for value in channels):
                    report(block, index, "error", f"{keyword} needs 3 or 4 numbers from 0 to 255.")
            if keyword == "SetFontSize":
                try:
                    size = int(line.values[0])
                except (IndexError, ValueError):
                    size = -1
                if not MIN_FONT_SIZE <= size <= MAX_FONT_SIZE:
                    report(block, index, "error", f"SetFontSize must be from {MIN_FONT_SIZE} to {MAX_FONT_SIZE}.")
    return problems
