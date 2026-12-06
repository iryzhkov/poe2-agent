# poe2-agent

Tools for Path of Exile 2: a second-screen companion for running the campaign fast, item filters that
change as you level, vendor and stash searches you paste into the game, and build analysis with Path of
Building's own engine. Everything runs on your PC; the companion is a web page any device on your home
network can open.

![The companion on an iPad: the zone's permanent upgrade, its exits and pace against your best run](docs/images/field-upgrade-ipad.webp)

The build tools can preview a passive path, compare a jewel across tree sockets and describe a
gem's level and quality effects. Use `poe2 tree whatif`, `poe2 item jewel-sockets` and
`poe2 gem info`, or their MCP equivalents. The [reference](docs/reference.md) covers point costs
and effects the engine cannot model. Browse ascendancies with `poe2 tree ascendancies`, rank anoints
with `poe2 tree suggest --source anoint`, and test compatible supports with `poe2 gem support-options`.
Ask whether an idea works as a league starter on cheap campaign gear with `poe2 starter check`, and rank
ideas with `poe2 starter compare`. `poe2 starter combos` finds skills that chain into each other.
Build summaries show PoB warnings and label minion damage. Support rankings show cooldowns and flag
cases where PoB's DPS can miss their cost. `poe2 tree optimize --max-seconds 20` budgets time for testing swaps.

## Crafting odds and profit

For a rough cost, say what you want: `poe2 craft cost ring life 'two resistances'`. It tries every known recipe
and answers with the average cost and the steps.

`craft_profit` compares what an item costs to craft with what it sells for, and `gear_demand` shows which
modifiers the players of a build want in each slot. The [reference](docs/reference.md) has the details.

Use `craft_mods` to see what can fill the open slots on a base or a copied item. Use
`craft_odds` to compare currency tiers and omens, including the risk to affixes you want to
keep. Hold Alt while copying to include modifier ranges and fracture information.
When the item has affixes to protect, the best chance on that one item leads.
Use `--detail full` for the full breakdown.

`craft_plan` takes a base, or the item as it is now, and the modifiers you want. It lists them
hardest first by their chance per roll on their side, gives the minimum item level for the tiers
you ask for, and names the ones that need an essence, a
desecration (with the Abyssal lord's omen), a rune, or cannot roll on the base at all. It suggests
an order, and for the item as it is it compares blockers: a revealed desecrated modifier or a Perfect
essence's that closes a side or a modifier group, scored by the odds of each Chaos method.

```sh
poe2 craft mods 'Sapphire Ring' --ilvl 82 --query 'lightning resistance' --method perfect-exalt
poe2 craft odds @item.txt --want 'lightning res T2' --method chaos --method perfect-chaos
poe2 craft plan '{"base":"Sapphire Ring","mods":["maximum mana T1","maximum life T1","dexterity T8"]}' 'cold res T1' 'fire res T2' 'maximum mana T1' 'maximum life T1'
```

Run `poe2 data affix-weights update` to cache Craft of Exile estimates. Currency prices come
from the existing poe.ninja cache. See the [crafting reference](docs/reference.md#crafting-odds)
for selectors, supported methods and how to read the estimates.

## Build tools

Load a PoB code, link or Build Planner export and use `build_summary` to see the calculated build
and the versions behind it. The MCP server keeps the last five replaced builds in `build_history`.
After a patch, run `poe2 data update` to check and activate new data, or `poe2 data check` to test the
active install. After upgrading poe2-agent itself, reconnect the MCP client so it starts the new
server code. See the [tool reference](docs/reference.md) for build and patch workflows.

## The companion: a second screen for campaign speed-runs

Run `poe2 companion` on the PC that plays the game. It follows the game's log file and serves a page
that any device with a browser on the same network can open: an iPad or an old tablet propped up next
to the monitor, a phone, a spare monitor, a TV, a laptop. It is built to be read from a metre away out
of the corner of your eye while you play, so it shows one thing per zone, large, in colours that mean
the same everywhere: amber is something to do in this zone, red is under level or behind, green is
ahead or all clear, grey is nothing to do.

No account, no overlay on the game and nothing to install on the second screen.

### What it shows

**It moves on by itself.** With a controller in your hands nobody taps a page, so it only leads with what
the game's log can confirm: a boss, a permanent reward, an item to kill for, the way out. When the log
confirms one, the next takes its place; nothing waits for a tap.

**This zone at a glance.** Whether the zone has a permanent upgrade (passive points, resistances,
Spirit, life, charm slots, ascendancy) and which, led by what to do for it ("Follow the blood trails
to The Crowbell and kill it") with the reward on one line above it, how many exits are still to find, and the
run's pace against your best run ("Run 0:35 ahead"). The strip under the zone name is the act: one segment per zone, coloured by how
each went against your baseline, with the upgrade icons on the zones that have one.

| iPad | Phone |
|---|---|
| ![An upgrade still to do in Deshar](docs/images/field-upgrade-ipad.webp) | ![The same on a phone](docs/images/field-upgrade-phone.webp) |

**Exits, including locked ones.** With one exit left to find, its destination in large type ("Find
Path of Mourning") with its compass point and how the notes say to find it; with several, how many, with one door per exit: found, to find, or locked until
an objective is done. With every open exit found and one still locked, the exit the route takes now
leads ("Exit to Infested Barrens", or "Open exit · Infested Barrens" while something in the zone is
still to do) with the locked one in a line under it ("Matlan Waterways locked ·
return later: bring the Large Soul Core to the Stone Altar"); when no open exit is the way on, what
opens the locked one leads in amber ("Use the Soul Core altar", "Opens Matlan Waterways").

**The next trial.** A small chip in the header: grey until its level is reached, then amber with the
key still to get ("Trial 22 · needs Barya"). At the trial, or in the zone where its key drops, it is
a strip under the tiles ("Trial level reached · Djinn Barya drops here"), and on a phone one amber
line above them. The log cannot see the trial's key item, so it says the key is needed unless the
kill that gives the key was confirmed.

![Jungle Ruins with one exit found and one locked](docs/images/field-exits-locked-ipad.webp)

**Levelling advice.** Under the zone's level, a band says what to do about it from the route ahead:
farm here, or how far under level you are and the zone a few steps away that guides call good for
experience ("6 under · farm at Keth in 2 zones"), with a gauge from your level to the level to reach. In the last good levelling zone before a
hard stretch it says so while you are still on level.

| iPad | Phone |
|---|---|
| ![Six levels under in Mastodon Badlands: push on, farm at Keth in two zones](docs/images/field-farm-ipad.webp) | ![The same on a phone](docs/images/field-farm-phone.webp) |

**The zone-entry takeover.** On entering a zone the whole screen shows what to do there for a few seconds,
amber with an upgrade to get ("+2 passives" under it) and red while under level, then shrinks into the tiles.

![The takeover on entering Deshar](docs/images/zone-takeover-ipad.webp)

**Hub acts.** In Act IV the islands can be done in any order from Kingsmarch. The companion follows the
order you play them in, suggests the order by area level, and a quick sail to a later island for a
shop shows as a calm visit instead of an under-level warning.

![A brief visit to Arastas](docs/images/field-visiting-ahead-ipad.webp)

**Town.** The vendor search for your level is ready to copy into the game's shop search, with what
comes next in the act. **Targets** picks what you are shopping for (boots with movement speed, wands
with spell levels, an amulet with Spirit, and about twenty more), saved per class. The starting sets
leave out the noisy ones (elemental resistance, cast speed, spell damage, mana); tick them by hand.

![Kingsmarch with the vendor search and the islands still to do](docs/images/town-vendor-search-ipad.webp)

**End of an act and the run.** A card at the end of each act (its time against your baseline, the run
so far, the finish at your pace and any missed upgrades), and a Run view with the pace by act, each
act's zone splits, the slowest zones and the finish at your pace, with the padded projection and its
assumption ("if the rest is 20% slower: +11:16") in grey.

| End of an act | Run |
|---|---|
| ![The end-of-act card](docs/images/act-card-ipad.webp) | ![The Run view](docs/images/run-summary-ipad.webp) |

![The Run view on a phone](docs/images/run-summary-phone.webp)

**Trials.** In the Trial of the Sekhemas and the Trial of Chaos the page becomes a trial view: the
room (or round) clock large, the room's type with its icon once the log names it, the Death Crystals
still to reach in amber, keys, deaths, and beside the run clock two figures of one size: the run
against your best run at the last room exit (your best with the same ascendancy when there is one,
named under it: "Stormweaver · room 3 exit"; green when ahead, red when more than two seconds
behind) and against your medians (the rooms done so far against your median
for their type); the rooms done sit along the bottom with their times against the same medians,
each type taken on its own floor. The room clock counts down to your best for the room's type ("0:12
to best", then "0:01 over best" in the same place for the whole room) and is green while you can
still beat it, white up to the median and red past it; the median sits on the line under it. A room
whose type the log names only when it is done counts down to the next threshold of the types it may
be on this floor ("0:11 to Other room best", then "0:19 to Ritual median"), with their best and median
times in a table under it, each time dimmed as the clock passes it; its clock stays white, never
green for a guessed type, and turns red once it has passed every median. The header's split says
where the run stands against your best run at the last room exit ("Run at room 3 exit, +0:18 behind
best Stormweaver"), beside the run clock. In the lobby before a run a route plan
ranks each floor's room types from your fastest to your slowest (rooms the log did not name stand
unranked, with a "?", at their place by time). Every coloured delta is grey while
it is about even, green when faster and red when slower; a new best gets a green tag. A room just
done shows its delta to the median large. Chaos shows the round, its encounter and every modifier chosen as an amber
warning, the newest one largest. After the trial a summary compares the run with its median and with your
best overall and for the same class and ascendancy, and charts each room type's time over your last
20 trials in the same league and patch, so you can see the times fall while you tune and then settle;
each row says in one pill whether it is getting faster (and by how much) or has settled, and a tap
opens its chart large. A run of
several floors shows one floor's rooms at a time, the others folded to their headline (the floor's
time against its median and its best), with the whole run's trend at the top.

**Item searches.** Stash and shop searches by item slot, copied to the PC's clipboard for the game's
search box.

![The Searches tab](docs/images/searches-ipad.webp)

All screenshots are the page's built-in example data (`?fixture=NAME`); `scripts/readme_shots.py`
renders them again.

### Open it on your device

1. Start it on the PC: `poe2 companion` (it listens on port 8099 on all interfaces;
   `--port` changes that).
2. Find the PC's address on your network (`ipconfig` on Windows, `ip addr` on Linux, System
   Settings, Network on macOS) and open `http://<pc-ip>:8099` on the other device.
3. **Add to Home Screen** runs it full screen like an app: on an iPad or iPhone, Share, then Add to
   Home Screen; on Android, the browser menu, then Add to Home screen or Install.
4. **Keep awake:** the page keeps the device's screen on while it is open, with the Screen Wake Lock
   where the browser offers it (it needs HTTPS, for example behind a reverse proxy) and a silent looping
   video everywhere else.
5. **Sound:** browsers play nothing before the first tap, so the page asks once, full screen, for a tap
   to start. After that a speaker in the top bar opens mute and volume.

**Display glasses:** `/glasses` is the same companion for Meta Ray-Ban Display glasses: one screen to
take in from the corner of the eye, with nothing to press. It needs the page behind HTTPS; [how to set it up](docs/reference.md#display-glasses).

**Windows firewall:** the first time the companion starts, Windows asks whether Python may accept
connections. Allow it on **Private networks**. If you dismissed the prompt, allow it from an
administrator terminal:

```powershell
netsh advfirewall firewall add rule name="poe2 companion" dir=in action=allow protocol=TCP localport=8099 profile=private
```

macOS asks once as well; allow incoming connections for Python.

## Quick start

You need [uv](https://docs.astral.sh/uv/) (it brings its own Python) and git.

### Linux

```sh
git clone https://github.com/iryzhkov/poe2-agent && cd poe2-agent
uv sync
uv run poe2 companion
```

The companion finds the game's log in any Steam library (including the Flatpak Steam); run
`uv run poe2 doctor` to see what it found. If yours is elsewhere, set `game.client_log` in the
settings file (see [Settings](#settings)) to the full path of `logs/Client.txt`. Vendor and stash
searches are copied to the Wayland clipboard and to the game's (Proton) clipboard.

For headless Path of Building, install LuaJIT 2.1 from July 20, 2026 or newer (PoB pins
commit `2460b3ff`) and the Lua 5.1 build of luautf8. Older distro packages can fail when PoB
parses its Lua files. On Arch, use `pacman -S luajit lua51-luautf8` and run `uv run poe2 setup`, which downloads Path of
Building and the game data.

### Windows (preview)

Windows support is in progress: the companion, filters and searches work, and the game is found
in Steam (any library) or the standalone client, with the Documents folder wherever Windows keeps it
(OneDrive too). Copying to the clipboard is Linux-only for now.

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
git clone https://github.com/iryzhkov/poe2-agent; cd poe2-agent
uv sync
uv run poe2 doctor
uv run poe2 companion
```

`poe2 doctor` shows the log and game folder it found, the address to open on the tablet and the
firewall rule to add if the tablet cannot connect. The vendor search shows on the page; copy it from
there by hand.

### macOS (preview)

The same steps as Linux (`brew install uv` or the uv installer). Finding the game on macOS is best
effort and not yet checked on a real install; if `poe2 doctor` finds nothing, set `game.client_log`
and `game.filter_dir` in the settings file. The clipboard is not done yet.

## Settings

One optional file holds everything you might want to change: the game's paths, the league, the
vendor search profile (including your own profiles), the companion's port and thresholds, the
default sound, and whether bulk trade studies run. Without the file nothing changes.

```sh
uv run poe2 settings init       # writes a commented template and prints where
uv run poe2 settings show       # every value in effect and where it came from
uv run poe2 settings validate   # names the exact key of anything wrong
```

The file is `~/.config/poe2-agent/config.toml` on Linux, `%APPDATA%\poe2-agent\config.toml` on
Windows and `~/Library/Application Support/poe2-agent/config.toml` on macOS. A command-line flag
wins over a `POE2AGENT_*` environment variable, which wins over the file. Every key is in
[docs/reference.md](docs/reference.md#settings).

## Features

- **Campaign companion** (above): zone notes as numbered steps, permanent upgrades per zone and act,
  exits, level against the zone and levelling advice, pace and splits against your best run of the same
  class, the end-of-act card and the Run report. [Details](docs/reference.md#campaign-companion).
- **Item filters** (`poe2 filter`): fork a filter from the game's folder, edit blocks safely with undo,
  simulate what an item would look like, and compile staged plans that change with the area level as
  you level. [Details](docs/reference.md#item-filters).
- **Shop search** (`poe2 vendor-regex`): the vendor search string for your level (movement speed,
  skill levels, charms) within the game's 250-character limit; the companion offers it in town, and
  its vendor targets let you choose what to look for per class, split into several searches when
  they need more room. [Details](docs/reference.md#vendor-targets).
- **Stash searches** (`poe2 stash`, the Stash tab): searches by task (check first, crafting bases,
  keep and trash, sell in bands at today's study prices) from one set of rules, proven against the
  game data and split, never cut, to fit the game's search box; the older goal editor stays as
  Custom search (`poe2 search`). [Details](docs/reference.md#bulk-keep-and-sell-searches).
- **Mapping keep search** (the Stash tab's While mapping card, `poe2 search mapping-keep`): a
  search, copied on hideout entry while mapping, that highlights waystones with a top property
  (including most 8-modifier corrupted ones) and the tablets with a reward worth keeping, in one
  search (a second one appears only if more is switched on than fits). Golfed patterns, proven
  against every stash line. [Details](docs/reference.md#mapping-keep-search).
- **Build planning** (`poe2 load`, `tree`, `item`, `gem`, `library`): Path of Building Community's
  PoE2 engine run headless, for what-if questions about the passive tree, items and gems, levelling
  plans checked against the campaign, and gear theorycrafting. Compare skill stat sets and see the
  enemy settings behind the numbers. Item tests use the pasted quality and can carry over compatible
  runes and anoints on request. Previews show granted skills lost when replacing gear. The MCP
  server gives agents the same tools. [Details](docs/reference.md).
- **Economy coach** (`poe2 economy`): how currency and stackable items moved over an archived league,
  and what to sell, convert or hold on a given league day; how to split wealth between Exalted Orbs,
  Divine Orbs and rising goods; at which hour or weekday items are cheapest; and a crafting log that
  turns recorded crafts and sales into profit per hour, day and night prices and a Mirror projection.
  [Details](docs/reference.md#economy-coach).

What the project is for, and what changes are held against, is in [docs/direction.md](docs/direction.md). What to do when the game is patched is in
[docs/launch-day.md](docs/launch-day.md).

Every command prints JSON and `poe2 --help` lists them all. The full reference, with every command,
setting and how each part works, is in [docs/reference.md](docs/reference.md).

## Credits and licence

poe2-agent is released under the [MIT licence](LICENSE).

Path of Building Community (PoE2) provides the calculation engine; it is downloaded by `poe2 setup`
under its own licence, not bundled. Game data comes from the
[RePoE PoE2 export](https://github.com/repoe-fork/poe2). Prices come from poe.ninja, and bulk
price studies use the official trade site only when you switch them on. The companion's zone notes
are written for this project from public guides, which each zone lists as its sources. No build
guides are bundled: `poe2 guide` reads guides you supply (see the
[reference](docs/reference.md#campaign-guides)). [THIRD_PARTY.md](THIRD_PARTY.md) lists every
third-party source, what is bundled and what is fetched at run time, and their licences.

This project is not affiliated with or endorsed by Grinding Gear Games. Path of Exile is a trademark of
Grinding Gear Games. Game data, names and text are © Grinding Gear Games.
