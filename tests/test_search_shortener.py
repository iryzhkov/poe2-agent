"""Template proofs and full item selection equivalence."""
import re

from poe2agent.search_shortener import Shortener, for_scope
from poe2agent import search_goals
from test_search_goals import searches, matches  # noqa: F401


def test_unique_fragment_keeps_threshold_and_header_traps():
    corpus = [
        ("+", " to maximum Energy Shield"),
        ("+", " to maximum Energy Shield from Equipped Focus"),
        ("Energy Shield: ", ""),
        ("+", " to maximum Mana"),
    ]
    shortener = Shortener(corpus)
    long = r"^\+(9[1-9]|\d{3,}) to maximum Energy Shield$"
    short = shortener.shorten(long)
    assert len(short) < len(long)
    assert r"(9[1-9]|\d{3,})" in short
    for words in corpus:
        for n in range(1200):
            line = words[0] + str(n) + words[1]
            assert bool(re.search(short, line, re.I)) == bool(re.search(long, line, re.I))
    assert not re.search(short, "Energy Shield: 150", re.I)
    assert not re.search(short, "+150 to maximum Energy Shield from Equipped Focus", re.I)


def test_keep_wildcards_prove_competing_and_multinumber_tails():
    long = r"^(1[5-9]|[2-9]\d|\d{3,})% increased maximum Mana$"
    corpus = [("", "% increased maximum Mana"),
              ("", "% increased maximum Life"),
              ("", "% increased maximum Mana per ", " Intelligence")]
    short = Shortener(corpus).compact_keep(long)
    assert len(short) < len(long)
    for amount in (0, 14, 15, 19, 20, 99, 100, 1000):
        for words in corpus:
            line = str(amount) + "123".join(words[1:])
            assert bool(re.search(short, line, re.I)) == bool(re.search(long, line, re.I))
    # A colliding tail blocks the historical abbreviation.
    corpus.append(("", "% increased restored maximum Mana"))
    short = Shortener(corpus).compact_keep(long)
    assert not re.search(short, "25% increased restored maximum Mana", re.I)


def test_jewel_class_guard_is_kept_for_a_colliding_base_name(searches, monkeypatch):
    from poe2agent import bulk_items
    monkeypatch.setattr(bulk_items, "features", lambda scope, data: [
        bulk_items.Feature("Cast speed", "#% increased Cast Speed", (4,))])
    scope = bulk_items.select_scopes("jewels", "sapphire")[0]
    data = searches.data
    result = bulk_items.keep(scope, data, 1)
    assert "Item Class" not in result["regex"]
    data.bases["collision"] = {"name": "Sapphire", "item_class": "Ring",
                               "domain": "item", "tags": ["ring"]}
    result = bulk_items.keep(scope, data, 1)
    assert "Item Class" in result["regex"]


def test_unknown_or_multinumber_pattern_stays_long():
    shortener = Shortener([("+", " to maximum Mana")])
    for pattern in (r"^\+\d+ to Spirit$", r"^Adds \d+ to \d+ Fire Damage$",
                    r"^\+.* to maximum Mana$"):
        assert shortener.shorten(pattern) == pattern


def test_guided_top_helmet_all_requirements_fit(searches):
    result = searches.compile_guided({"item_class": "Helmet", "defence": "int_armour",
                                      "goals": ["Top defence"], "strictness": "top"})
    assert result["regex"] and result["length"] <= 250
    assert len(result["requirements"]) == 3
    assert result["savedCharacters"] > 0
    assert not any("Left out" in note for note in result["notes"])


def test_generated_tiers_and_search_boolean_equivalence(searches, monkeypatch):
    guided = {"item_class": "Helmet", "defence": "int_armour",
              "goals": ["Top defence"], "strictness": "top"}
    short = searches.compile_guided(guided, examples=False)
    # Use a large limit so a full form which exceeds the real limit remains inspectable.
    with monkeypatch.context() as patch:
        patch.setattr(search_goals.vendor, "SEARCH_LIMIT", 10000)
        patch.setattr(Shortener, "shorten", lambda self, pattern: pattern)
        long = searches.compile_guided(guided, examples=False)
    example = searches._guided_examples(short["requirements"], ("Helmet",), "int_armour")[0]
    good = [*example["scope"], *example["mods"]]
    texts = [good, good + ["Rarity: Rare", "Item Level: 82"]]
    for mod in searches.data.mods.values():
        for words, rolls in search_goals._translations(mod):
            values = [[lo, hi, lo - 1, hi + 1] for lo, hi in rolls]
            for endpoints in zip(*values):
                line = search_goals._render_roll(words, list(endpoints))
                texts.append([*example["scope"], line])
                for i in range(len(example["mods"])):
                    replaced = example["mods"][:]
                    replaced[i] = line
                    texts.append([*example["scope"], *replaced])
    for text in texts:
        assert matches(short, *text) == matches(long, *text), text


def test_special_affixes_are_in_scope_corpus(searches):
    for name, domain, essence, weights in [
        ("abyss", "desecrated", False, [{"tag": "helmet", "weight": 1}]),
        ("essence", "item", True, [{"tag": "default", "weight": 0}]),
        ("crafted", "item", False, [{"tag": "default", "weight": 0}]),
    ]:
        searches.data.mods[name] = {
            "text": f"+(1-10) to {name}", "domain": domain,
            "generation_type": "prefix", "is_essence_only": essence,
            "spawn_weights": weights,
        }
    corpus = for_scope(searches.data, ("Helmet",))
    for name in ("abyss", "essence", "crafted"):
        assert ("+", f" to {name}") in corpus.templates


def test_focus_without_fitting_base_has_no_example(searches):
    for base in searches.data.bases.values():
        if base["item_class"] == "Helmet":
            base["properties"] = {"armour": 10}
    assert searches._guided_examples([], ("Helmet",), "int_armour") == []
