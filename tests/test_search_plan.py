"""The stash search compiler, checked against items rendered from RePoE tiers.

Every card is evaluated with item_check.search_matches (the game's search rules as the companion
models them) on synthetic items: one item per rendered tier roll of every family the class can
roll, with and without the roll range the game shows, and the scope's near misses (another class,
another rarity, a unique, an unidentified item, a clashing base). An independent oracle says
which of those items the rule accepts; the cards of the rule must highlight exactly those.
"""

import itertools
from decimal import Decimal

import pytest

from poe2agent import bulk_items, item_check, search_plan, stash_rules
from poe2agent import search_goals as goals

BUILD = "caster-lightning-ci"
OTHER_CLASS = {"Rings": "Amulets", "Amulets": "Rings", "Belts": "Rings", "Wands": "Staves", "Staves": "Wands",
               "Foci": "Wands", "Jewels": "Rings", "Tablet": "Jewels"}


def _value(number: Decimal) -> str:
    return format(number.normalize(), "f")


def _rendered(data, item_class: str) -> list[tuple[tuple[str, ...], Decimal, str]]:
    """(words, first value, line) for every tier roll of every one-line family of the class, Breach
    Genesis pools included, at the low and high roll, the high roll with its range shown."""
    pool = stash_rules.class_pool(data, item_class, breach=item_class in stash_rules.JEWELLERY)
    found = {}
    for tiers in pool.values():
        for _, _, rows in tiers:
            if len(rows) != 1:
                continue
            (words, ranges), = rows
            if not ranges:
                found[(words, None, words[0])] = None
                continue
            for pick in (0, 1):
                values = [pair[pick] for pair in ranges]
                line = goals._render_roll(words, [_value(v) for v in values])
                found[(words, values[0], line)] = None
            lo, hi = ranges[0]
            if lo != hi:
                shown = [f"{_value(hi)}({_value(lo)}-{_value(hi)})"] + [_value(p[1]) for p in ranges[1:]]
                found[(words, hi, goals._render_roll(words, shown))] = None
    return list(found)


def _base(data, item_class: str, scope: stash_rules.Scope) -> str:
    if scope.bases:
        return scope.bases[0]
    specials = {base["name"] for base in stash_rules.special_bases()}
    names = goals.SearchGoals(data).bases(item_class)
    return next(name for name in names if name not in specials and not name.startswith("Time-Lost"))


def _item(item_class: str, rarity: str, base: str, mods: list[str], *, level: int = 82,
          unidentified: bool = False) -> list[str]:
    name = {"Normal": [base], "Magic": [f"Ample {base} of Testing"], "Rare": ["Doom Loop", base],
            "Unique": ["Some Unique", base]}[rarity]
    return [f"Item Class: {item_class}", f"Rarity: {rarity}", *name, f"Item Level: {level}",
            *(["Unidentified"] if unidentified else mods)]


def _accepts_line(line: stash_rules.Line, words: tuple, value) -> bool:
    if tuple(w.casefold() for w in words) != tuple(w.casefold() for w in line.words):
        return False
    return line.minimum is None or (value is not None and value >= line.minimum)


def _expected(rule: stash_rules.Rule, item_class: str, rarity: str, base: str, mods: list, level: int,
              unidentified: bool) -> bool:
    """The oracle: what the rule says about an item, without any regex."""
    scope = rule.scope
    if item_class != scope.item_class:
        return False
    if scope.rarity and rarity not in scope.rarity:
        return False
    if scope.skip_uniques and rarity == "Unique":
        return False
    if scope.bases and base not in scope.bases:
        return False
    if base in scope.exclude_bases:
        return False
    if scope.min_item_level and level < scope.min_item_level:
        return False
    if unidentified and scope.skip_unidentified:
        return False
    shown = [] if unidentified else mods
    for group in rule.groups:
        if not any(_accepts_line(line, words, value) for words, value, _ in shown for line in group.lines):
            return False
    return not any(_accepts_line(line, words, value) for words, value, _ in shown for line in rule.exclude.lines)


def _highlighted(cards, lines) -> bool:
    return any(item_check.search_matches(card.regex, lines) for card in cards)


def _check(data, rule, cards, *, sample: int = 0):
    item_class = rule.scope.item_class
    corpus = _rendered(data, item_class)
    base = _base(data, item_class, rule.scope)
    rarities = rule.scope.rarity or ("Normal", "Magic", "Rare")
    if len(rule.groups) <= 1:
        mod_sets = [[mod] for mod in corpus] + [[]]
    else:
        # Two groups: every accepted line of one group with a sample of the other's near misses.
        first, second = rule.groups[:2]
        def picks(group):
            hits = [mod for mod in corpus if any(_accepts_line(l, mod[0], mod[1]) for l in group.lines)]
            near = [mod for mod in corpus if not any(_accepts_line(l, mod[0], mod[1]) for l in group.lines)
                    and any(tuple(w.casefold() for w in mod[0]) == tuple(w.casefold() for w in l.words)
                            for l in group.lines)]
            return hits[::max(1, len(hits) // (sample or 12))] + near[::max(1, len(near) // 6)]
        mod_sets = [list(pair) for pair in itertools.product(picks(first), picks(second))]
    checked = 0
    for mods in mod_sets:
        for rarity in rarities:
            lines = _item(item_class, rarity, base, [text for _, _, text in mods])
            expected = _expected(rule, item_class, rarity, base, mods, 82, False)
            assert _highlighted(cards, lines) == expected, (rule.id, lines, [c.regex for c in cards])
            checked += 1
    # Near misses of the scope, with a mod set the rule accepts when there is one.
    accepted = next((mods for mods in mod_sets
                     if _expected(rule, item_class, rarities[0], base, mods, 82, False)), [])
    texts = [text for _, _, text in accepted]
    # Another class shows its own base; a ring base on an amulet cannot happen.
    other = _base(data, OTHER_CLASS[item_class], stash_rules.Scope(OTHER_CLASS[item_class]))
    misses = [(OTHER_CLASS[item_class], rarities[0], other, False), (item_class, "Unique", base, False),
              (item_class, rarities[0], base, True)]
    misses += [(item_class, rarity, base, False) for rarity in ("Normal", "Magic", "Rare") if rarity not in rarities]
    misses += [(item_class, rarities[0], name, False) for name in rule.scope.exclude_bases[:2]]
    for other_class, rarity, other_base, unidentified in misses:
        lines = _item(other_class, rarity, other_base, texts, unidentified=unidentified)
        expected = _expected(rule, other_class, rarity, other_base, accepted, 82, unidentified)
        assert _highlighted(cards, lines) == expected, (rule.id, lines, [c.regex for c in cards])
    if rule.scope.min_item_level:
        lines = _item(item_class, rarities[0], base, texts, level=rule.scope.min_item_level - 1)
        assert not _highlighted(cards, lines)
    return checked


def _flows():
    yield "Rings", None
    yield "Rings", "Breach Ring"
    yield "Amulets", None
    yield "Belts", None
    yield "Wands", None
    yield "Staves", None
    yield "Foci", None
    yield "Jewels", "Sapphire"
    yield "Tablet", "Breach"


@pytest.mark.parametrize("stage", stash_rules.STAGES)
@pytest.mark.parametrize("item_class, variant", list(_flows()))
def test_cards_highlight_exactly_what_the_rule_accepts(stash_data, stage, item_class, variant):
    build = stash_rules.archetype(BUILD)
    for intent in ("craft", "keep", "sell", "trash"):
        rules = stash_rules.intent_rules(stash_data, item_class, intent, stage, build=build, variant_name=variant)
        for rule in rules:
            if rule.bulk:
                continue
            try:
                cards = search_plan.compile_rule(stash_data, rule)
            except search_plan.CompileError:
                # Only a trash search may need more exclusions than one search holds.
                assert rule.intent == "trash", rule.id
                continue
            assert all(len(card.regex) <= search_plan.LIMIT for card in cards)
            assert [card.part for card in cards] == list(range(1, len(cards) + 1))
            assert _check(stash_data, rule, cards) > 0


@pytest.mark.parametrize("stage", stash_rules.STAGES)
def test_check_first_cards(stash_data, stage):
    for rule in stash_rules.valuable_rules(stash_data, stage):
        cards = search_plan.compile_rule(stash_data, rule)
        assert len(cards) == 1 and len(cards[0].regex) <= search_plan.LIMIT, rule.id
        if rule.groups and rule.groups[0].lines:
            _check(stash_data, rule, cards)
    result = search_plan.check_first(stash_data, stage)
    assert result["unavailable"] == [] and result["cards"][0]["rule"] == "breach-bases-rings"


def test_split_cards_together_equal_the_whole_rule(stash_data):
    rule = next(r for r in stash_rules.intent_rules(stash_data, "Amulets", "craft", "late") if r.id.endswith("-top"))
    whole = search_plan.compile_rule(stash_data, rule, limit=2000)
    split = search_plan.compile_rule(stash_data, rule, limit=150)
    assert len(whole) == 1 and len(split) > 2
    assert all(len(card.regex) <= 150 for card in split)
    assert {card.regex.split('" "')[0] for card in split} == {whole[0].regex.split('" "')[0]}
    for words, value, line in _rendered(stash_data, "Amulets"):
        lines = _item("Amulets", "Magic", "Gold Amulet", [line])
        assert _highlighted(split, lines) == _highlighted(whole, lines), line
    pair = next(r for r in stash_rules.intent_rules(stash_data, "Rings", "craft", "late") if r.id.endswith("-pair"))
    cards = search_plan.compile_rule(stash_data, pair, limit=180)
    assert len(cards) > 1 and len({card.part for card in cards}) == len(cards)
    _check(stash_data, pair, cards, sample=4)


def _card_for(stash_data, item_class, intent, stage, **options):
    return search_plan.plan(stash_data, item_class, intent, stage, build=BUILD, **options)["cards"]


def test_owner_rules_wands_and_staves(stash_data):
    def wand(text, item_class="Wands", rarity="Magic"):
        return _item(item_class, rarity, "Withered Wand", [text])

    late_wand = _card_for(stash_data, "Wands", "sell", "late")
    assert len(late_wand) == 1
    regex = late_wand[0]["regex"]
    assert item_check.search_matches(regex, wand("+4 to Level of all Spell Skills", rarity="Rare"))
    assert item_check.search_matches(regex, wand("+5 to Level of all Cold Spell Skills", rarity="Rare"))
    assert not item_check.search_matches(regex, wand("+3 to Level of all Spell Skills", rarity="Rare"))
    assert not item_check.search_matches(regex, wand("+4 to Level of all Lightning Spell Skills", rarity="Rare"))
    assert not item_check.search_matches(regex, wand("+5 to Level of all Cold Spell Skills", "Staves", "Rare"))
    staff = _card_for(stash_data, "Staves", "craft", "late")[0]["regex"]
    assert item_check.search_matches(staff, _item("Staves", "Magic", "Ashen Staff", ["+6(5-6) to Level of all Spell Skills"]))
    assert not item_check.search_matches(staff, _item("Staves", "Magic", "Ashen Staff", ["+5(5-6) to Level of all Spell Skills"]))
    assert item_check.search_matches(staff, _item("Staves", "Magic", "Ashen Staff", ["+7 to Level of all Fire Spell Skills"]))
    trash, = _card_for(stash_data, "Wands", "trash", "late")
    assert item_check.search_matches(trash["regex"], wand("+3 to Level of all Spell Skills"))
    assert not item_check.search_matches(trash["regex"], wand("+4 to Level of all Spell Skills"))
    assert not item_check.search_matches(trash["regex"], _item("Wands", "Unique", "Withered Wand", []))
    keep, = _card_for(stash_data, "Wands", "keep", "late")
    assert not item_check.search_matches(keep["regex"], wand("+5 to Level of all Cold Spell Skills"))
    assert item_check.search_matches(keep["regex"], wand("+5 to Level of all Lightning Spell Skills"))


def test_owner_rules_amulets_breach_and_tablets(stash_data):
    cards = {card["rule"]: card for card in search_plan.check_first(stash_data, "late")["cards"]}
    amulet = cards["amulet-spell-levels"]["regex"]
    for rarity in ("Magic", "Rare"):
        assert item_check.search_matches(amulet, _item("Amulets", rarity, "Gold Amulet", ["+3 to Level of all Spell Skills"]))
    assert not item_check.search_matches(amulet, _item("Amulets", "Rare", "Gold Amulet", ["+2 to Level of all Spell Skills"]))
    assert not item_check.search_matches(amulet, _item("Staves", "Rare", "Ashen Staff", ["+3 to Level of all Spell Skills"]))
    assert "of the Sorcerer" in " ".join(cards["amulet-spell-levels"]["accepts"])
    rings = cards["breach-bases-rings"]
    for base in ("Breach Ring", "Refined Breach Ring", "Mnemonic Ring"):
        assert item_check.search_matches(rings["regex"], _item("Rings", "Magic", base, []))
    assert not item_check.search_matches(rings["regex"], _item("Rings", "Magic", "Ruby Ring", []))
    assert rings["unverified"][0]["id"] == "breach-provenance"
    breach = _card_for(stash_data, "Rings", "craft", "late", variant="Breach Ring")
    assert all("Refined Breach Ring" in card["regex"] and '"!' in card["regex"] for card in breach)
    jackpot = cards["tablet-jackpots-breach"]["regex"]
    lines = ["35% increased Quantity of Hiveblood found in Map", "40% increased Quantity of Wombgifts found in Map",
             "Wombgifts have 12% chance to drop one Level higher in Map"]
    assert item_check.search_matches(jackpot, _item("Tablet", "Magic", "Breach Tablet", lines))
    assert not item_check.search_matches(jackpot, _item("Tablet", "Magic", "Breach Tablet", lines[:2]))


def test_bulk_cards_and_explanations(stash_data, stash_repoe, monkeypatch):
    monkeypatch.setenv("POE2AGENT_REPOE", str(stash_repoe))
    run, = _card_for(stash_data, "Waystones", "keep", "late")
    assert run["regex"] == bulk_items.run_waystones()["regex"]
    tablet, = _card_for(stash_data, "Tablet", "keep", "late", variant="Breach")
    assert tablet["regex"] and not any(note.startswith("Saved ") for note in tablet["accepts"])
    assert tablet["unverified"][0]["id"] == "corrupted-tablet-mods"
    craft = search_plan.plan(stash_data, "Rings", "craft", "late")
    top = next(card for card in craft["cards"] if card["rule"] == "craft-rings-top")
    assert "+41% to Fire Resistance or more (T1 of Tzteosh)" in " ".join(top["accepts"])
    assert "unidentified items" in top["skips"]
    assert top["partLabel"] == ("" if top["parts"] == 1 else f"Search 1 of {top['parts']}")
    base = next(card for card in craft["cards"] if card["rule"] == "craft-rings-base")
    assert item_check.search_matches(base["regex"], _item("Rings", "Normal", "Ruby Ring", [], level=82))
    assert not item_check.search_matches(base["regex"], _item("Rings", "Normal", "Ruby Ring", [], level=81))
    with pytest.raises(ValueError, match="build template"):
        search_plan.plan(stash_data, "Rings", "keep", "late", build="")
