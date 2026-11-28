# Tooltip predicate shortening

The shortener builds a corpus from RePoE modifier translations and tooltip headers.
It removes literal context only when every matching template identifies the same
complete modifier line. Numeric predicates retain their original lower bound and
accept summed or quality-scaled values. Missing data and unsupported expressions
keep their full form; builders still drop optional thresholds to fit 250 characters.

Scopes include every tier and item level, matching desecrated affixes, essence-only
and zero-weight item affixes, and globally included non-affix generations. This is
deliberately broader than the goal compiler's ordinary roll pool. Cached corpora
belong to one GameData instance and class scope and must be rebuilt after data changes.

Keep searches can abbreviate common phrases with .* after proving that the tail
matches no competing template at any numeric position. Their numeric predicate remains
intact. Exact shared numeric prefixes are factored across alternatives. Numeric fields in competing tails are represented symbolically, so the proof
does not depend on sampled rolls or a guessed numeric cap.

Tests model quoted groups as AND, alternatives as OR, ! as negation, and ^/$ as
individual line anchors, with case-insensitive English text and unpadded decimals.
Python re equivalence is not a live game-client qualification. Clipboard annotations,
line splitting, language, unsupported operators and future data omissions remain limits.
Stash text merges hybrid defence percentages with pure percentages. A mixed defence
requirement can therefore also match an equal or higher pure Life/Mana roll.

## Stash search compiler (search_plan.py)

The stash rule compiler checks every shortened pattern a second way: against the class's
rendered corpus (each template of the class, its Breach Genesis Tree lines and the tooltip
headers, with a value the threshold accepts and one it rejects, with and without the roll range
the game shows). A candidate is used only when it matches exactly the rendered lines the full
pattern matches. This catches one gap in the symbolic proofs above: the roll range `\S*` after a
number also consumes a `%` sign, so `\+N\S* to al` (meant for "+N to all Attributes") would also
match "+N% to all Elemental Resistances". The symbolic shortener is unchanged; the compiler
falls back to the full pattern whenever the rendered check fails.

The compiler also merges lines that share their words before the number and their threshold,
such as `\+(4[1-9]|[5-9]\d|\d{3,})\S*% to (Fire|Cold|Lightning) R`, and replaces a differing
single word with `\w+` where the corpus allows it. Both are proven the same way.

tests/test_search_plan.py evaluates every compiled card with `item_check.search_matches` on
synthetic items rendered from the RePoE excerpt, against an oracle that reads the rule without
any regex: one item per tier roll of every family the class can roll, plus another class,
another rarity, a unique, an unidentified item, a clashing base and a too-low item level. Split
searches are checked to highlight together exactly what the unsplit search highlights.

Shapes new to these searches that still need one paste in game each:

- a negated alternation of mod lines (`"!...|..."`), as in the trash searches;
- `\S*` after a fixed value such as `+4` with no range;
- base names inside a magic item's name (`\bBreach Ring($| of )` on "Ample Breach Ring of the Fox");
- `\w+` in place of one word (`to Level of all \w+ Spell Skills`);
- `^Item Level: (8[2-9]|9\d|\d{3,})$` on a white base.

For optional real-data checks, set POE2AGENT_VALIDATION_CORPUS to a tar archive containing
mods.json, base_items.json and item_classes.json. Extraction and receipts stay under the
test scratch home. Checks cover tier endpoints, neighbouring rolls, distractor headers,
complete search Boolean behaviour and keep-search coverage.
