# A new patch, in order

What to do when a patch adds items, zones or classes, such as Path of Exile 2's 1.0. The companion keeps
tracking zones, levels, deaths and bosses meanwhile, as long as the game's log keeps its format; a zone
without notes shows its name, the levels and the clock.

## Patch-day checklist

The short version. The table further down says what each step waits for and how to undo it.

1. **Update the game data and Path of Building:** `poe2 data update`. It installs a new version next to
   the old one and only switches to it when its checks pass. Look at `gameVersion` in the result: the
   game data export and PoB are published apart from each other, so check that both are of the new
   patch. `poe2 diff --build none` lists the bases and modifiers that changed; when the new PoB does not
   start, it still lists the game data changes and says so in `pobError`.
2. **Update the NeverSink base filter:** `poe2 filter base status`, then
   `poe2 filter base preview --base NAME`, then `poe2 filter base update TOKEN --base NAME` with the
   token the preview printed. The update compiles the plans built on that base.
3. **Recompile every plan:** `poe2 filter plan compile NAME` for each plan in `poe2 filter plan list`.
4. **Validate the result:** `poe2 filter validate OUTPUT` for each compiled filter. Errors mean the game
   will probably refuse the filter; warnings name things the game data does not know.
5. **Read the unknown-items report:** `poe2 filter plan compile NAME --dry-run` and look at
   `unknownItems` and `warnings`. `unknownItems.notInGameData` lists names the base filter uses that
   the game data lacks (the game data is probably still the old one). `unknownItems.notInBaseFilter`
   lists game items that only reach NeverSink's catch-all; it is long even on a normal day, so compare it
   with the list from before the patch. Also read the warnings about the waystone area levels and about
   names that were left out.
6. **Have a fallback ready:** keep the plain NeverSink filter in the game's filter folder and select
   it under Options, Game, Item Filter if the compiled filter does not load. Then roll back with
   `poe2 filter base undo --base NAME` or `poe2 data use previous`, compile again and reload.

`poe2 patch-day` runs steps 1 to 4 in a row and prints a short summary: the data version, each base
filter, and for each plan the errors, warnings, unknown-item counts and the validation. A step that
fails is reported and the following steps still run on what is installed, and the command exits 1.
`poe2 patch-day --dry-run` installs and writes nothing: it previews the bases and compiles in memory.
`--no-data` and `--no-base` skip those steps. It applies a new base without stopping at the preview,
so run `poe2 filter base preview` first when you want to look at what the new base changes.

### What cannot be checked before the patch

- The new acts' zones, towns and bosses. The companion shows a zone without notes with its name from
  the log, its area level and "No guide for this zone yet"; `poe2 content unknown` prints them as a
  stub for the notes once they have been played.
- The area level of the first map. The filter assumes maps start at area level 65
  (`MAPS_AREA_LEVEL` in `library.py`) and that Waystone Tier N drops at area level 64 + N. A compile
  warns when the game data disagrees. If 1.0 moves the first map, the campaign's last zones or the
  first maps get the wrong rules until the constant is changed.
- Whether the game removed or renamed a base or a class. Our rules leave out names the installed game
  data does not know, so an old data version can still name something the game no longer has. That is
  why the data update comes before the compile.

  GGG usually publishes the item filter information for a major patch before the game data export
  has it. For 1.0 it is in `data/item_changes.yaml` (from https://pathofexile2.com/news/1420): the
  Shield class split into Tower Shields, Crest Shields and Targes, and the renamed and removed items.
  While the installed export is older than that version, every compile renames and removes those
  names and splits the classes, in the plan rules and in the base filter, so the old NeverSink base
  still gives a filter the new game loads. New bases are known by name and class only: until the
  export has them, they reach the rules that choose items by class, not those that choose by base
  level or defences. The file stops applying by itself once the export is of the new version. For a
  later patch, replace the file with that patch's information.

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
