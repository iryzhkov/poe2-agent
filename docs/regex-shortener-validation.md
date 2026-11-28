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

For optional real-data checks, set POE2AGENT_VALIDATION_CORPUS to a tar archive containing
mods.json, base_items.json and item_classes.json. Extraction and receipts stay under the
test scratch home. Checks cover tier endpoints, neighbouring rolls, distractor headers,
complete search Boolean behaviour and keep-search coverage.
