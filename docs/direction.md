# Direction

What this project is for, and what a change is held against. The rest of the documentation says how
things work; this page says which things are worth having.

## The purpose

Help one player, on a controller, get through a new league's campaign quickly and into maps, without
looking away from the game for long. Two things do that:

- **The companion** says the one thing that matters now, on a screen beside the game or on glasses.
- **The loot filter** makes a drop's worth obvious before its name is read, and removes what this
  character cannot use.

Everything else (build planning, searches, the economy tools) prepares for play or is used between
sessions. It must not add anything to the screens used while playing.

## Rules for the screens used while playing

1. **Right without being touched.** The player does not tap the page. Whatever leads must be something
   the game log can confirm, and it moves on by itself when the log does. A hint the log can never tick
   off may be listed, but it never leads.
2. **One thing leads.** Every view has one largest element, in a fixed place. It is the next action; a
   clock leads only while time is the task.
3. **Say nothing rather than guess.** In an unknown zone show its name, the levels and the clock. Never
   fill the space with advice that may be wrong.
4. **A colour has one meaning.** Amber is something to act on. Red is a shortfall and comes with a word
   or a signed number. Green is ahead or complete. White is a fact, grey is for comparison.
5. **Time lost is the measure.** Deaths, being under the zone's level and time in town have cost the most
   in the recorded runs, far more than missing an exit. New features should reduce one of these.

## Rules for the filter

1. **Nothing useful is invisible.** When the filter does not know an item, it shows the item.
2. **Worth is read first, type second.** The size, the border and the signals (sound, beam and icon)
   grow with the level in the same way for every type. The colour says the type.
3. **A sound means change your route.** Nothing else makes one.
4. **Unusable gear goes away,** as soon as it is certain that this character will not use it.
5. **Early league is its own economy.** While it is on, basic currency and crafting drops are worth
   picking up. Later they are not.
6. **Worth comes from NeverSink's tiers,** with the player's own exceptions on top. Prices do not change
   the filter.

## Limits

- The game is only ever read through its log file. No memory reading, no sent input, no overlay.
- Filters are written to the game's filter folder and loaded by the player.
- No accounts or credentials of the game are used.

## How it is checked

Fixtures show that a view can be right. Only a real log shows that it was. Changes to what the companion
says are replayed over the recorded runs, and changes to the filter are run over every item base in the
game data at the area levels of the campaign and of maps, before they are used in play.
