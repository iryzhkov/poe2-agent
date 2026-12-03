# A new patch, in order

What to do when a patch adds items, zones or classes, such as Path of Exile 2's 1.0. The companion keeps
tracking zones, levels, deaths and bosses meanwhile, as long as the game's log keeps its format; a zone
without notes shows its name, the levels and the clock.

## Before

1. Have a second filter in the game's filter folder that the game is known to load, such as the NeverSink
   filter your plan is built on. The game gives no reason when it refuses a local filter, and a compile
   without errors is not proof that it loads.
2. Note the active data version: `poe2 data status`.

## Once the game is patched

| Step | Command | Wait for | If it goes wrong |
| --- | --- | --- | --- |
| 1. Play with the current filter | | Nothing. Its plan rules hide only known kinds of gear, and new kinds of items are shown | Select the second filter in the game |
| 2. Install the new game data | `poe2 data update --no-activate`, look at the version, then `poe2 data use VERSION` | Path of Building and the game data export, hours to days after the patch. They are published apart from each other, so check that both are of the new patch | `poe2 data use previous` |
| 3. Look at the new base filter | `poe2 filter base status`, then `poe2 filter base preview --base NAME` | NeverSink's release, usually on the day | Nothing is written by a preview. A refused preview names what it did not understand |
| 4. Install it | `poe2 filter base update TOKEN --base NAME` with the token of the preview. It compiles the plans built on the base | | `poe2 filter base undo --base NAME` |
| 5. Load it in the game | Options, Game, Item Filter: reload, or select it again. Look at a few drops | | Select the second filter |
| 6. Sort the new items | Read the compile report: tiers that `loot_types.yaml` does not map, and items NeverSink does not know | | |
| 7. Add the new zones | `poe2 content unknown` prints the campaign zones the log has seen and the notes do not know | Playing through them once | |

Step 4 replaces a base that was exported from FilterBlade with the official file, without the changes made
there. The preview says so. Export the filter again from FilterBlade to keep them.

The companion reads its zone notes and the game data when it starts, so restart it after steps 2 and 7.

## During the first weeks

- **Early league** is a switch in the mapping setup and is on by default. It shows and raises currency and
  crafting drops, and keeps the campaign's Rare gear visible in the first maps. Turn it off when the market
  has settled, after about two to three weeks, and compile.
- NeverSink's tiers for the new economy come with its later releases, so repeat steps 3 to 5 after a week.
