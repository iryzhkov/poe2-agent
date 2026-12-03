# Third-party software, data and services

poe2-agent's own code and documentation are under the [MIT licence](LICENSE). It builds on the
projects and services below. For each one this file says whether anything from it is bundled in
this repository or the Python package, what is fetched at run time, and under which terms. Where
a licence is not stated here, follow the upstream project's terms ("see upstream").

This project is not affiliated with or endorsed by Grinding Gear Games. Path of Exile is a
trademark of Grinding Gear Games. Game data, item and skill names and game text are © Grinding
Gear Games.

## Path of Building Community (PoE2)

- Upstream: <https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2>
- Bundled: nothing. `src/poe2agent/lua/bridge.lua` is this project's own code; it loads PoB the
  way PoB's `HeadlessWrapper.lua` does but contains no PoB source.
- Fetched: `poe2 setup` and `poe2 data update` clone the repository into the user's data folder.
  The calculation engine, gem data, passive tree and unique item data used at run time come from
  that clone.
- Licence: MIT (Copyright (c) 2016 David Gowor), per the upstream `LICENSE.md`, which also lists
  the licences of the third-party components PoB itself ships. The game data inside PoB is
  Grinding Gear Games' (see below).

## RePoE export of the game files

- Upstream: <https://github.com/repoe-fork/repoe> (tool) and <https://repoe-fork.github.io/poe2/>
  (the PoE2 export).
- Fetched: `poe2 setup` and `poe2 data update` download the exported JSON (base items, modifiers
  and so on) into the user's data folder.
- Bundled: small excerpts only. `tests/fixtures/bulk_keep_repoe.json` holds a few modifier
  templates and values from the export for the trade-study tests;
  `tests/fixtures/stash_repoe.json.gz` holds the ring, amulet, belt, wand, staff, focus, jewel and
  tablet bases and the modifiers that can roll on them (written by `scripts/stash_fixture.py`) for
  the stash rule tests, so they run without a full export; `tests/fixtures/vendor_repoe.json.gz`
  holds the equipment and charm bases a campaign vendor sells and the modifiers that can roll on
  them (written by `scripts/vendor_fixture.py`) for the vendor target tests; and the shipped
  `src/poe2agent/data/vendor_profiles.yaml`, `vendor_targets.yaml` and `search_goals.yaml` quote
  item and modifier text as it appears in game.
- Licence: the RePoE code is MIT (Copyright (c) 2016 brather1ng). Its licence states that the
  generated data files are owned by Grinding Gear Games and may be used only in accordance with
  their terms of use.

## Grinding Gear Games: game data and the official trade API

- Game data: item, skill and area names, modifier text and log lines quoted in tests and data
  files are game content © Grinding Gear Games, used to interoperate with the game.
- The game's own `Client.txt` log and item filter folder are read (and filters written) on the
  user's machine; nothing from them is bundled.
- Official trade API (<https://www.pathofexile.com/api/trade2>): used only for bulk price
  studies, which are off on a new install and must be switched on (`trade.studies = true`).
  Requests identify the tool and, if configured, the user's contact address in the User-Agent,
  and follow the rate limits the site returns. Use is subject to Grinding Gear Games' terms of
  use and API policy (see upstream).

## Map layout references (poe2wiki.net and the pathofexile.com forum)

- References: minimap screenshots on poe2wiki.net map pages (site content CC BY-NC-SA 3.0) and
  the community layout images linked from the pathofexile.com forum thread
  <https://www.pathofexile.com/forum/view-thread/3669497> (hosted on imgur). The screenshots are
  game imagery © Grinding Gear Games.
- Bundled: no image and no raster made from one. `src/poe2agent/companion/content/map-layouts.yaml`
  holds this project's own coarse vector redraws of each map's walkable area, made by
  `scripts/trace_layouts.py` from a screenshot kept outside the repository, only for maps whose
  layout is fixed; every entry names the pages its screenshots come from, why the layout counts as
  fixed and the patch the screenshots showed.
- Fetched: nothing at run time.

## NeverSink's item filters

- Upstream: <https://github.com/NeverSinkDev/NeverSink-Filter-for-PoE2>
- Bundled: nothing. Fetched: the latest release's name and, when you preview or apply a base
  update, its filter file, from GitHub. The filter tools can fork and edit a filter the user
  already has in the game's filter folder (for example NeverSink's, installed through the
  game's filter website) and use it as the base below a plan's own rules; the `.filter`
  format handling is written to keep such a fork diffable against its source.
- Licence: see upstream.

## poe.ninja

- Upstream: <https://poe.ninja>
- Bundled: nothing. Fetched: currency and item exchange prices from poe.ninja's PoE2 API,
  cached in the user's data folder (`economy`, `prices`), and Path of Building codes from
  poe.ninja build links when the user loads one.
- Terms: poe.ninja's (see upstream). Please keep request volume low; the tool caches responses.

## Craft of Exile

- Upstream: <https://www.craftofexile.com>
- Bundled: nothing. Fetched only on request (`poe2 data affix-weights update`): its estimated
  PoE2 affix weights JSON, stored in the user's data folder. The downloaded JavaScript is never
  executed.
- Terms: see upstream.

## Build link hosts

- pobb.in and Pastebin: when the user loads a build link, the PoB code is fetched from that site.
  Nothing is bundled. Terms: see upstream.

## Companion page

- Fonts: the page loads Inter and Inter Tight from Google Fonts at run time (SIL Open Font
  License 1.1). Nothing is bundled.
- Icons and images under `src/poe2agent/companion/web/` and the screenshots under `docs/images/`
  were made for this project (the screenshots render the page from its own example fixtures).
- Zone notes (`src/poe2agent/companion/content/act*.yaml`) are written for this project from
  public campaign guides; each zone lists the pages it was checked against under `sources`.

## Campaign build guides

No build guides are bundled. `poe2 guide` reads guide JSON files that the user writes or obtains
and keeps in their own guides folder (see docs/reference.md, "Campaign guides"). The guide
fixtures under `tests/fixtures/guides/` are synthetic.

## Python dependencies

Installed from PyPI by `uv`, not vendored: `mcp`, `platformdirs`, `PyYAML`, `starlette`,
`uvicorn` and their dependencies, each under its own licence (see `uv.lock` for exact versions).
