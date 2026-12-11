# poe2-agent reference

The full reference for every part of poe2-agent. For what the project is, the companion's screens
and a quick start, see the [README](../README.md).

Tooling that lets an agent (or you, from a shell) reason about Path of Exile 2 builds.

It runs the Path of Building Community PoE2 calculation engine headless and exposes it as an
MCP server and a CLI, together with item and modifier data mined from the game files and models
for skill mechanics that Path of Building does not calculate.

## Crafting odds

`craft_mods(item, item_level, query, side, method)` lists eligible additions and a chance
per tier. Pass a base name with its item level, or the copied item. An optional method applies
its currency minimum and side restriction before the first draw. The preview uses the current
open slots, before any removal. Query and side filters leave the probability denominator alone.

`craft_odds(item, want, match, keep, methods, fractured, league)` takes a copied item or an
object such as `{"base":"Sapphire Ring","item_level":82,"mods":["maximum life T2"]}`. The
object defaults to rare. Supply `"rarity":"magic"` or `"rarity":"normal"` for those crafts.
Use advanced item copy if a roll is fractured, has multiple lines or overlaps another tier.
Plain copy can sum rolls from multiple affixes into one line. When several explanations fit,
the tool shows alternatives with sides and tiers and asks you to hold Alt while copying.
You can also supply a list of original affixes in `fractured`.

- For `want`, use `lightning res T2`, `T2 lightning res` or `lightning resistance tier 2`
  for tier 2 or better, or
  `>=40% lightning resistance`, meaning a tier whose lowest roll meets the value. Use
  `match="all"` (default) or `match="any"`. Current modifiers, `keep` and `fractured` name
  exact tiers. A modifier ID can disambiguate similar lines.
- Methods are `chaos`, `exalt`, `annul`, `annul-exalt`, `regal`, `augment` and
  `transmute`. Except for annul, add `greater-` or `perfect-` for higher tiers.
- Use `+whittling`, `+prefix-erasure` or `+suffix-erasure` with Chaos. Use
  `+prefix-annulment` or `+suffix-annulment` on Annulment and
  `+prefix-exaltation`, `+suffix-exaltation` or `+greater-exaltation` on Exalted.
  Greater Exaltation rolls both additions in sequence. An annul-exalt cycle can use
  one removal omen and one addition omen. A side-restricted Exalt after an Annulment on
  an unrestricted or different side is a one-use method because the added side can fill.
- Replacement methods repeat on the same item. By default, Whittling keeps every modifier
  above the first removable tier's required level and all fractures. Other methods keep
  wanted modifiers already on the item. Pass `keep` to override this. Stop on loss halts
  when an original kept affix is removed, even if the same tier rolls again immediately.
  Whittling stops on loss and compares success per item, uses per item and currency cost per
  success across identical starting items. Replacement items are excluded from the cost.
- Quantiles count attempts from the starting item. If fewer than 90% of attempts can
  reach the goal, there is no 90% count. The first use is enumerated. Repeat estimates use
  an absorbing Markov chain that tracks target groups, blocked slots, fractures and affixes
  that change spawn tags. Large pools group interchangeable unwanted affixes by side and
  approximate their blocked weight. Long percentiles may use a checked geometric tail.
  Oversized chains use seeded simulation. When trials remain unfinished, the tool estimates
  the mean from uses per resolved trial and reports sampling error. With zero hits it reports
  observed spend through the horizon. Sampled quantiles cover the observed distribution.
- Costs use the cached Currency and Ritual categories for the chosen league. If a price is
  missing, the tool still reports the currency counts. With an explicit keep list, a wanted
  affix already present, or a nearly finished Whittling candidate, the headline gives the
  method with the best chance on this item under a shared stop-on-loss policy, the cheaper one
  when chances are equal, and the items and currency per success. Replacement items are not priced.
  Otherwise it compares repeat-to-hit costs and reports one-use results separately.

`craft_plan(item, want, methods, item_level, fractured)` plans a rare from a base name or the item
as it is now (an object with `mods`, or a copied item; item level 82 unless given).

- `hardestFirst` ranks the wanted modifiers. Ones that cannot be rolled lead: `desecration only`
  (with the Abyssal lord's omen; only Jawbones and Collarbones take one), `essence only`, `rune only`
  (from Path of Building's `ModRunes.lua`), `alloy only` (a Verisium alloy modifier, such as Celestial
  Alloy's maximum Mana and +1 to Level of all Spell Skills; the data does not say which item classes
  each alloy takes), `rune unlock`, `higher item level`, `not on this base`
  and `unclear` (a name that matches several modifiers; it says which). `rune unlock` means a rune
  for the slot lets the base roll another pool, such as Kolr's Hunt on gloves opening Marksman
  modifiers (+2 to Level of all Projectile Skills from item level 65); `runeUnlocks` names the
  rune. Give `"runes": ["Kolr's Hunt"]` in the item when one is socketed, and that pool joins the
  rolls. Craft of Exile has no weights for these pools, so their chance and the blockers for them
  are not scored. Natural
  ones follow by their chance per roll on their side, an empty item and the first method's minimum
  level, from Craft of Exile weights. Each line names the essences that give the modifier and
  their tier, marked when it is lower than wanted, and the lowest item level that can roll a wanted
  tier (`minItemLevel`). A natural want also gets `desecrationOffer`: a reveal shows one Abyssal
  modifier and two ordinary ones of the side (level 40 and up with an Ancient bone), so it estimates how
  often one bone, and one bone with Omen of Abyssal Echoes, offers the wanted tier. The top-level `minItemLevel` is the highest of these, and the answer names
  the modifier that sets it, so you know which bases are worth buying.
- `order` first lists wants that cannot share one item: more than a rare's three of a side, two
  that each need the one essence modifier, or two in one modifier group. It then suggests starting from a base with the hardest natural roll (or fracturing it), the
  essence that gives a wanted modifier for certain (ordinary essences turn a magic item rare;
  Perfect ones replace a random modifier of a side on a rare), and a desecration last. Only one
  desecrated modifier fits on an item.
- `blockers` (only when the item has modifiers) compares the item as it is with the item plus a
  blocker, for each method: by default `chaos+whittling`, `greater-chaos+whittling` and, when the
  missing modifiers are all on one side, `greater-chaos` with that side's erasure omen. A blocker
  is a revealed modifier added to an open slot with the side's necromancy omen (an Abyssal one or any
  ordinary one the reveal offers; the highest-level ordinary one that blocks nothing wanted stands for
  those, since Whittling removes it last), or a
  Perfect essence's modifier, which replaces a removable modifier of its side with the side's
  crystallisation omen (the chance it removes a kept one counts as failure). Blockers that would
  take a slot or group a wanted modifier needs are left out; so are ones Whittling would remove
  first. Blockers that change the pool the same way are shown once. Each line gives the share of
  attempts that reach the goal, the uses per success and how that compares with no blocker, from
  the exact chain where it is small enough and otherwise 4000 seeded trials with a 95% range.
  `why` explains a hopeless start in words: too few modifiers for Chaos (which keeps the count),
  Whittling's lowest-level modifier being one you keep, or a kept modifier holding a wanted group.
- An unrevealed desecrated modifier counts as level 1 for Whittling (PoE2 wiki, Omen of
  Whittling), so it is removed first. The blockers assume the desecration is revealed.

The CLI exposes the same results as `poe2 craft mods`, `poe2 craft odds` and `poe2 craft plan`. They accept
`@file` or `-` for stdin. Use repeated `--want` and `--method` flags to compare targets
and methods. The [0.5.x rules file](../src/poe2agent/data/crafting.yaml) records the sources and
assumptions. Weight coverage distinguishes anonymous Craft of Exile weight included in the
pool from game tiers with unknown weight. The default gives one line per method or family
when no family query is supplied. Use `detail="full"` or `--detail full` for the full breakdown.

## What it can do

- Load PoB code, PoB XML, Build Planner JSON or a list of passive IDs. Paste the input,
  pass a file path or use a supported build link.
- Report offence and defence as PoB calculates them, with the enemy level, boss type and elemental
  resistance penalty. `breakdown` explains the selected main skill. `main-skill --part` selects a
  stat set by label or 1-based index. `all-skills` reports each selectable stat set separately.
  Full DPS includes the skills marked for it in PoB, wherever that metric appears in a comparison.
- Rank reachable passive nodes by gain per point in any output (DPS, EHP, life, maximum hit
  taken), counting the whole path; evaluate adding or removing nodes without changing the build.
- Explain any passive node: stats, neighbours, path from the current tree, what removing it also
  removes, and the notables, keystones and jewel sockets within a few steps. Paths follow the
  loaded ascendancy variant, prerequisites and one-point allocations granted by jewels or
  ascendancies. Unreachable previews explain what is missing. Pass `hypothetical=true` to value
  nodes alone with no path or unlock. Choose `attribute="Str"`, `"Dex"` or `"Int"` for new travel
  passives. Allocation can also use weapon set 1 or 2, with 0 for shared points. Search results,
  previews and rankings show `notCalculated` when PoB cannot model a passive's stat lines.
- Optimise the tree for the same number of points (`tree optimize`): a local search that swaps
  small removable branches for reachable paths, keeps the best swap each step, and never lets the
  guarded metrics or resource sustain get worse. Sockets holding jewels are never removed. Each
  move lists side effects PoB's DPS may not price, such as a shorter skill duration. The result says
  when the search reaches its time budget. Set `max_seconds` (`--max-seconds` in the CLI) to
  adjust the 20-second default. Part of the budget is reserved for testing combinations.
- Judge sustain (`sustain`): mana, life and energy shield spend per second against regeneration,
  leech and recoup, how long nonstop casting lasts, and the casting uptime recovery supports.
  It times Arcane Surge support uptime and Sigil of Power stages from the mana spend rate, and
  flips each configured buff to show which assumptions sustain depends on. For triggered skills
  it reports when PoB has no trigger rate and leaves the spend-per-second verdict open.
- Swap items and gems hypothetically. Item swaps validate the slot, identify a displaced off-hand,
  and say when removing the item loses the main skill. Pasted items keep their quality, with a
  separate 20% quality estimate when applicable. Use `--carry-over` or MCP `carry_over` to transfer
  compatible runes and anoints. Swaps report which granted skills the replacement removes and
  keep the main skill when the replacement grants it. Cost warnings compare a cast with the
  payable unreserved pool.
  Gems added without a level use the highest natural level allowed by character level. The
  result lists unmet character-level and attribute requirements.
  Use `jewel_sockets` to see what each tree socket holds and which
  passives its radii cover. The compact counts follow the response's radius order. Pass a socket ID
  for notable names, or copied jewel text to evaluate compatible reachable sockets and show the top
  eight. Each valuation gives the jewel's gain and the gain with the socket's path. `item_whatif` picks among allocated sockets when you omit the slot. Use
  `"Jewel <id>"` to include the cost and stats of the path to a specific socket. Timeless jewel
  previews only cover effects the installed PoB implements.
- `gem_info` gives level lines in words and attribute requirements at that level. It describes
  both quality effects at 20% and per quality point. `additionalQualityAdds` lists the amount added
  to the skill when the build activates the additional effect. Use `raw=true` for PoB stat identifiers.
  PoB sets the levels of item- and ascendancy-granted skills. A requested level change to one
  of those skills appears as a warning in `gem_whatif` or `gem_apply`.
- Look up gems, which supports fit a skill, uniques, item bases, and every modifier that can roll
  on a base at an item level with its tiers. See [crafting odds](#crafting-odds) for estimates
  based on the optional Craft of Exile weight cache.
- Item library (`library`). Search every unique PoB knows (current variant, level requirement,
  restricted source such as a boss, lines PoB does not calculate), every base of an item class,
  and every modifier tier on a base. Each tier and base says where it first drops: item level
  equals area level, mapped to a campaign zone or a waystone tier using PoB's world area data.
- Gear theorycrafting for the loaded build. `library rank-uniques` values every unique that fits
  a slot against the equipped item. `library rank-affixes` values each modifier family on a blank
  base. `library ideal` builds a rare with up to three prefixes, three suffixes and one modifier per
  group, then checks whether swapping one affix improves the score. Rankings show the enemy
  profile and which compatible runes and anoints were carried from the equipped item. At a
  specified character level, only runes usable by that level carry over. Use `--no-carry-over` or MCP `carry_over=false` to compare without them.
  `library progression` uses released bases of the same defence type and the plan-check enemy
  preset at each stage, with the loaded tree and gems. Rankings use weights such as
  `CombinedDPS=1,TotalEHP=0.5`. Modifier lookups include jewels, flasks and charms.
- Data versions for patches (`data`, `refs`, `diff`). `poe2 data update` installs the latest PoB
  (or a branch, tag or commit) and game data as a new version next to the old one, so a bad PoB
  release can be rolled back with `poe2 data use previous`. Reference builds (`poe2 refs add`)
  are re-measured after every update; a change there means PoB or the game data changed, not
  the build. `poe2 diff` runs two versions side by side: for a build it compares the numbers,
  converts the tree to the newer latest tree and lists nodes that did not survive, and names the
  changed uniques and notables the build uses; for the game data it lists added, removed and
  changed uniques, gems, notables, keystones, modifiers and bases.
- Model mechanics PoB skips. Ember Fusillade style skills (accumulate Embers, release them as a
  volley, each Ember dealing more damage than the last) get volley damage, time to build a full
  volley from zero, and sustained DPS by volley size, next to PoB's own number. Wildshards I/II
  and Sione's Temper procs are modelled exactly (expected, median and 90th percentile time to a
  full volley), as is the mana cost averaged over the volley cycle.
- Change PoB configuration (enemy type, charges, conditions) and the build itself. `config_set`
  validates option names and values and returns the old and new values. Pass `"__unset__"` to use
  PoB's default. The server saves successful changes and reloads the last committed build if PoB stops.
- Coach the in-game economy (`economy`): how currency, essences, omens, catalysts and other
  stackable items moved over a whole archived league, and what to sell, convert or hold on a
  given league day.

### MCP build state

`new_build` accepts `class_name`, `ascendancy` and `level`. Before replacing a build, the server keeps
a copy in `build_history`. Call it without arguments for the date, class, level and ID of each of
the last five readable copies. Damaged entries are marked separately. Pass `restore` with an ID
to recover it. Use `build_history(restore="current")` to adopt another session's saved build.
If that file is damaged or needs a newer engine, load a build, start a new one or restore a
history ID to replace it. Use `export_build` to get your own session's last saved build.

`load_build` validates XML before loading and lists unmapped gems and passives. Share links from
pobb.in can omit the scheme and may include a query or fragment. `compare_build` measures a second
build in a separate engine. `build_summary` reports the active tree, engine date and game data version.
`tree_convert` saves the build on the latest tree and lists passives that were lost.

`gem_info` resolves exact names before prefixes and substrings. If a skill and a support share an
exact name, it picks the skill. Use a gem ID from `gem_search` for a specific gem. Ambiguous partial
names return the matching names. Gem changes prefer the support when the group already has an
active skill and list the IDs added. Socket-group imports validate every gem before adding the
group. Gem and tree searches match every word in any order.

The what-if tools return the requested deltas and warnings. Pass `detail="full"` for the full list of
changed stats. The CLI uses `--detail full`. An item comparison without a ring slot tries both rings and reports which item
each result replaces.

### Checking patch data

`poe2 data check` parses the installed RePoE files and runs a small PoB calculation. An update
downloads and runs these checks in a staging directory before switching versions. If the PoB
calculation fails, the previous version stays active and the report names the failed check.
`poe2 data update --force` or `data_update(force=true)` can activate the candidate despite a failed
PoB calculation. Updates require valid RePoE data. Running MCP servers pick up switches on their
next tool call. `data_versions` shows the paths in use, including environment overrides.

Character pages on poe.ninja cannot be imported: poe.ninja blocks automated character fetches.
Use the page's Path of Building export and paste the code or link instead.

## Install

Requirements for the build tools are Python 3.11+, uv, git, LuaJIT 2.1 from July 20, 2026 or newer
(PoB pins `2460b3ff`), and the Lua 5.1 build of luautf8. Recent Arch builds are available with
`pacman -S luajit lua51-luautf8`. Reconnect the MCP client after updating poe2-agent itself.

```sh
uv sync
uv run poe2 setup      # clones PathOfBuilding-PoE2 and downloads RePoE game data
```

Data lives under the platform's data folder: `~/.local/share/poe2-agent` on Linux,
`%LOCALAPPDATA%\poe2-agent` on Windows and `~/Library/Application Support/poe2-agent` on macOS
(override with `paths.data_dir` in the settings or `POE2AGENT_HOME`; point
`POE2AGENT_POB` at an existing PoB2 checkout or `POE2AGENT_REPOE` at game data to use them
instead of the installed versions). After a patch, run `poe2 data update` (or `poe2 setup`,
which does the same once installed). Each version is a PoB git worktree made from the shared
clone plus its own game data, about 450 MB; `poe2 data prune --keep 3` removes old ones.

## Settings

Everything a user might want to change lives in one TOML file, `config.toml` in the platform's
config folder:

| OS | Settings file |
|---|---|
| Linux | `~/.config/poe2-agent/config.toml` (or under `$XDG_CONFIG_HOME`) |
| Windows | `%APPDATA%\poe2-agent\config.toml` |
| macOS | `~/Library/Application Support/poe2-agent/config.toml` |

`POE2AGENT_CONFIG` names another file. The file is optional, and every key in it is optional:
without it the tool behaves exactly as it did before the file existed.

```sh
poe2 settings path       # where the settings file and the data folder are
poe2 settings init       # write a template with every key commented out at its default
poe2 settings show       # every value in effect and where it came from
poe2 settings show companion --json
poe2 settings validate   # exit 1 with one line per problem, each naming its key
```

Each value is taken from the first of these that sets it: a command-line flag (such as
`poe2 companion --port` or `poe2 vendor-regex --profile`), the key's `POE2AGENT_*` environment
variable, the settings file, auto-detection, the built-in default. `settings show` labels each
value `default`, `file`, `env:NAME` or `auto`. The file is read again when it changes, so the
companion picks up an edit without a restart; if an edit breaks the file while the companion runs,
it keeps the last valid settings and prints why once. A command started with an invalid file stops
with the list of errors, such as
`companion.port: expected an integer from 1 to 65535, got "80a"`. Unknown keys are errors too, with
a suggestion for a likely typo.

| Key | Default | Environment | Meaning |
|---|---|---|---|
| `game.league` | `"auto"` | | League for prices and trade studies; auto is the current softcore challenge league |
| `game.client_log` | `"auto"` | `POE2AGENT_CLIENT_LOG` | The game's `logs/Client.txt` |
| `game.filter_dir` | `"auto"` | `POE2AGENT_FILTER_DIR` | The game's `My Games/Path of Exile 2` folder (item filters) |
| `game.build_planner_dir` | `"auto"` | | The game's `BuildPlanner` folder; auto is inside `filter_dir` |
| `paths.data_dir` | `"auto"` | `POE2AGENT_HOME` | Where poe2-agent keeps its data (see Install) |
| `paths.guides_dir` | `"auto"` | `POE2AGENT_GUIDES_DIR` | Folder of campaign guide JSON files; auto is `guides` under the data folder (see Campaign guides) |
| `vendor.profile` | `"sorceress-campaign"` | `POE2AGENT_VENDOR_PROFILE` | Vendor search profile for `vendor-regex` and the companion |
| `vendor.auto_copy` | `true` | `POE2AGENT_VENDOR_AUTO_COPY` | Copy the vendor search on town entry |
| `companion.host` | `"0.0.0.0"` | | Listen address; `127.0.0.1` keeps the page on this computer |
| `companion.port` | `8099` | | Port of the page |
| `companion.allowed_hosts` | `[]` | `POE2AGENT_COMPANION_ALLOWED_HOSTS` | Extra companion hostnames. Use a TOML array or a comma-separated environment value |
| `companion.under_level_margin` | `3` | | Levels below the zone that count as under-levelled |
| `companion.projection_factor` | `1.2` | | The projected finish assumes the rest goes this much slower than the baseline run |
| `companion.afk_idle_seconds` | `90` | | No controller input for this long counts as AFK, from the last input |
| `companion.silence_seconds` | `600` | | A log silence this long is an unknown gap: not counted beyond its first minute |
| `companion.sound.enabled` | `true` | | Sound for a device that has not chosen yet |
| `companion.sound.volume` | `0.5` | | Volume (0 to 1) for a device that has not chosen yet |
| `filters.watchdog` | `true` | `POE2AGENT_FILTER_WATCHDOG` | No longer used; kept so older settings files load |
| `economy.hourly_snapshots` | `true` | `POE2AGENT_ECONOMY_HOURLY_SNAPSHOTS` | While the companion runs, store poe.ninja prices hourly for the economy pulse (see Hourly price store) |
| `economy.arbitrage_scan` | `true` | `POE2AGENT_ECONOMY_ARBITRAGE_SCAN` | After each hourly snapshot, run the arbitrage scan in the background for the Trade panel and the town view (see Arbitrage) |
| `trade.studies` | `"auto"` | `POE2AGENT_TRADE_STUDIES` | Bulk trade studies (see below) |
| `trade.contact` | `""` | | An email or URL sent in the trade User-Agent; needed with `studies = true` |
| `stash.league_stage` | `"early"` | | `early` or `late`: how strict the stash searches are (top two tiers or the top tier; see Stash rules) |
| `stash.archetype` | `""` | | Build template for "keep for my build" searches, from `stash_rules.yaml`; empty hides them |

The `auto` paths are detected (see [Finding the game](#finding-the-game) below), and `settings show`
says where each one was found. A device's own sound choice (the speaker button on the page) is kept
in its browser and wins over `companion.sound`.

### Finding the game

`game.client_log` and `game.filter_dir` set to `"auto"` (the default) are found like this:

- **Steam libraries.** Linux: `~/.local/share/Steam`, `~/.steam/steam`, the Flatpak Steam
  (`~/.var/app/com.valvesoftware.Steam`) and the Snap Steam. Windows: the Steam folder from the
  registry (`HKCU\Software\Valve\Steam` `SteamPath`, then the machine-wide `InstallPath`), then
  `Program Files (x86)\Steam`. macOS: `~/Library/Application Support/Steam`. Every library listed
  in each Steam's `steamapps/libraryfolders.vdf` is searched too, and the game's folder name comes
  from its `appmanifest_2694490.acf`.
- **The standalone client (Windows).** Its uninstall entry in the registry (display name
  "Path of Exile 2", install location), then `Program Files (x86)\Grinding Gear Games\Path of Exile 2`.
- **The log** is `logs/Client.txt` in an install. With several installs, the one written most
  recently is used. With none, the companion waits for the log where the first Steam would put it.
- **The game's folder** (`My Games/Path of Exile 2`, with the filters, `BuildPlanner` and
  `poe2_production_Config.ini`): on Windows inside the Documents folder from the Known Folders API,
  which follows a Documents folder moved to OneDrive or another drive, then `%USERPROFILE%\Documents`.
  On Linux it is `~/Documents`, then the Proton prefix of each Steam library
  (`steamapps/compatdata/2694490/pfx/drive_c/users/steamuser/Documents`).
- **macOS** is best effort, because no real install has been checked yet: Steam's library, the log in
  `~/Library/Caches/com.GGG.PathOfExile2/Logs`, and `~/Documents`. Set the paths in the settings
  file if they are elsewhere.

### poe2 doctor

`poe2 doctor` checks everything the tool needs on this computer and prints one line per check, with
a fix for each problem (`--json` for scripts). It exits 1 when something the companion or the filter
tools need is missing.

- **settings**: the settings file is valid (or absent, so the defaults apply).
- **data folder**: exists and is writable.
- **game install**, **game log**: which installs and which `Client.txt` were found, and how. The
  check warns when the log is empty or has not been written for a week (probably another install),
  and fails when there is none or a configured path does not exist.
- **game folder**, **build planner**: the `My Games/Path of Exile 2` folder, that a file can be
  written in it, and that it holds `poe2_production_Config.ini`, which shows the game uses it.
- **companion**: that `companion.port` is free, or already used by a running companion; the
  addresses to open on a tablet (`http://<address>:8099`); a warning when `companion.host` keeps
  the page on this computer.
- **firewall** (Windows): whether a "poe2 companion" inbound rule exists, and the `netsh` line that
  adds one.
- **clipboard**: `wl-copy` and `xclip` on Linux; elsewhere, that copying is not supported yet.
- **path of building**: whether PoB and `luajit` are installed (only the build tools need them).
- **trade studies**: on or off, and why.

**Trade studies are opt-in.** Bulk price studies send many requests to the official trade site, so a
new install has them off: `poe2 trade study`, the Sell tab's study buttons and the study queue refuse
with a message saying how to turn them on (`studies = true` and a `contact` under `[trade]`). With
the default `"auto"`, an install that already ran studies keeps them on: the data folder holds
`trade/studies/*.json` or `trade/study-queue.json`, and `settings show` says so
(`trade.studies = true [auto: earlier studies in ...]`). Saved sell tiers are always readable.

**Vendor profiles.** The shipped profiles are in `src/poe2agent/data/vendor_profiles.yaml`. The
settings file can add profiles under `[vendor.profiles.NAME]` with the same fields (`bands`,
`patterns`, optional `gates` and `targets`), and choose one with `vendor.profile`. `targets` lists
the vendor targets (see [Vendor targets](#vendor-targets)) the profile's own search stands for;
the companion shows them ticked until the player picks their own. A profile with a shipped
profile's name replaces only the fields it sets, and `extends = "sorceress-campaign"` starts a new
profile from a shipped one. Each band starts at a character level; numbers in a band are minimum
values (`movement = 15` matches 15% and more), and text is inserted into the patterns as written.
Every band is compiled when the file is checked, so a placeholder a band does not set, or a search
over the game's 250 characters, is reported with the band's key:

```toml
[vendor]
profile = "boots-and-charms"

[vendor.profiles.boots-and-charms]
bands = [
  { level = 1, movement = 10 },
  { level = 16, movement = 15 },
  { level = 33, movement = 20 },
  { level = 51, movement = 25 },
]
patterns = ['^{movement}% inc.*mov', '^thaw|one ch']
```

## Use from an agent (MCP)

```sh
claude mcp add --scope user poe2 -- uv run --project /path/to/poe2-agent poe2-mcp
```

The server's instructions explain where numbers come from and which tools to use for what.

## Use from a shell

```sh
poe2 load https://pobb.in/XXXXXXXX
poe2 summary
poe2 tree suggest --metrics CombinedDPS,TotalEHP --max-cost 3
poe2 item whatif @ring.txt --slot "Ring 2"
poe2 item jewel-sockets --jewel @jewel.txt
poe2 gem info Fireball --level 20
poe2 gem whatif 1 --add "Controlled Destruction"
poe2 mechanics
poe2 sustain
poe2 tree optimize --metrics CombinedDPS,TotalEHP,Life
poe2 tree node "Wildsurge Incantation"
poe2 item mods "Sapphire Ring" --ilvl 82 --grep resist
poe2 config set enemyIsBoss='"Pinnacle"'
poe2 library uniques "spell skills" --slot Amulet --max-level 40
poe2 library tiers "Sorcerous Tiara" --grep "Energy Shield"
poe2 library rank-uniques Helmet --weights CombinedDPS=1,TotalEHP=0.5
poe2 library ideal Gloves --require "Cold Resistance"
poe2 library progression Helmet --stages 20,40,60,75
poe2 refs add my-build
poe2 data update
poe2 diff --build current
poe2 data use previous
```

Every command prints JSON. `poe2 --help` lists everything.

Optional estimated affix weights can be fetched with `poe2 data affix-weights update`.
`poe2 data affix-weights status` reports the fetch time, Last-Modified and matched/unmatched
CoE tier counts per base class. The third-party cache lives under `POE2AGENT_HOME/affix-weights`,
separate from RePoE versions; queries never download it automatically. Missing or invalid
cache data leaves tier queries available without weights.

`library tiers` adds per-tier weights and complete-family totals and percentage shares from
Craft of Exile. Shares use the full CoE prefix or suffix pool at the requested item level,
including unmatched tiers, before crafting methods or existing-mod exclusions. Partial
families have tier weights but no family total. Guided modifier badges use the family share
at item level 82: common >=5%, uncommon >=1%, rare <1%. Combined base pools omit badges.
The source date is the CoE Last-Modified date, not a verified game version; estimates may
differ from the current patch.

Item library assumptions: item level equals the area level an item dropped in; waystone tier N
is area level 64 + N; an item's level requirement is the higher of its base's requirement and
80% of its highest modifier level (the rule from the first game, not confirmed for PoE2).
Levelling stages are valued with the loaded build's final tree and gems unless a levelling
build is loaded.

## Leveling plans

```sh
poe2 build plan --levels 10,20,30,40,50,60
poe2 build export --name "My Leveling Guide" --no-write
poe2 build export --name "My Leveling Guide"
```

Start with `poe2 load`. Title your PoB tree specs, skill sets and item sets with a stage level
such as `Level 12`, `Lvl 12`, `L12`, `Lv 30`, `Act 2 (28)` or `38 - Trial`. Each list has its own milestones.
A stage starts at its named level. When the next stage drops a passive, gem, support or unique,
the old entry ends the level before. Untitled tree specs use PoB order and the point budget.
A single tree spec titled exactly `Level N` sets its own start level. Other single specs infer
connected allocations using the shortest paths to notables and keystones. The plan lists timing assumptions and entries it could not export.
A passive that a later tree stage adds for the first time starts as soon as the point budget covers
it, in path order from the nodes already planned, but never before the previous stage; weapon set
nodes also wait for weapon set points. So a long gap between stages does not leave the player with
nothing to take. Removals keep their levels, and so does a node taken again after a respec.

The export writes a `.build` file to the game's `BuildPlanner` folder, next to its item filters,
and backs up any file it replaces. Use `--no-write` to inspect the game JSON first.
The equivalent MCP tools are `build_plan` and `build_plan_export`.

### Check a plan against the campaign

Run `poe2 build check` or MCP `plan_check` for the staged PoB calculations. You can
pass `--levels 14,52,65` to sample specific levels and `--preset act3-boss` to use one
enemy profile throughout. Enemy hits are generic PoB estimates for the area's level.

A stage with zero or one equipped armour, jewellery or weapon slot uses the rough
campaign gear estimate below. PoB adds these flat values with Custom Modifiers,
interpolates between levels, and holds the level 65 values for later levels. It adds
enough elemental resistance to reach the character's caps after the campaign
penalty. Missing gem attributes appear as gear needs. Damage and Mana estimates
assume those attributes can be supplied.

| Level | Added Life | Added Energy Shield | Added Evasion |
| ---: | ---: | ---: | ---: |
| 1 | 0 | 0 | 20 |
| 15 | 75 | 60 | 160 |
| 30 | 150 | 150 | 320 |
| 45 | 245 | 260 | 500 |
| 65 | 360 | 450 | 800 |

Stages with two or more equipped slots use their selected item set. Use `--gear none`
or MCP `gear="none"` to disable the estimate for checks or exports. A tree titled
with `full planned tree` or tagged `[defer-ci-eb]` is a display stage for Chaos
Inoculation and Eldritch Battery if a later playable tree takes those keystones at
level 65 or higher. Checks and exports defer the keystones to that playable stage.

The export also saves the plan to `<poe2-agent home>/build-plans/last-export.json`, and the campaign
companion reads it from there (`companion/plan.py`, `buildPlan` in the live state and in
`companion_state`). For the running character's level it shows the plan's next passives, new gems
and uniques, the ascendancy points it expects, anything it drops, and the next level at which it
changes: the whole list in the Items view in town, and in a zone only the points chip ("2 points →
Arcane Blossom") and one line in the footer. Passives are matched by the node ids the game log
names, so a node the log saw allocated is not asked for again. With Path of Building installed, the
next passives are listed in an order the player can take them: next to what is allocated, along the
shortest path to the nearest notable first. A node the plan gives up is listed
as a refund with the level the plan took it at (several nodes share a name), and a node it keeps
but moves to another weapon set is one move, not a refund and a node to take. Gems, uniques,
weapon set moves and ascendancy timing are the plan's level estimates: the log cannot confirm
them, so new ones stay listed for four levels. A plan for another base class is not shown, and without an export nothing changes.

### Import a Build Planner file

```sh
poe2 load "My Leveling Guide.build"
poe2 load '["spells18", 18845]'
poe2 load - < guide.json
```

`load_build` and `poe2 load` accept a pasted Build Planner object or a `.build` or `.json`
path. The object can contain an `ascendancy` game ID such as `Sorceress1`, `passives` with
game string IDs, and `skills` with gem metadata IDs and nested `support_skills`. Gem IDs
are case-insensitive and accept either `Metadata/Items/Gem/` or `Metadata/Items/Gems/`.
An entry can be an ID alone or an object with `id` and `level_interval`. An interval is
an inclusive `[min, max]` or a start level through 100. Bare IDs are active at every level.
Passive entries can specify `weapon_set` 1 or 2.

The importer turns interval changes into `Level N` tree specs and skill sets. A bare array
accepts game string IDs and PoB numeric IDs. When an ascendancy is absent, the importer
looks for the class start connected to the supplied passives. If classes share a start,
the response reports the ambiguity. Set `class` by name on the JSON object to choose.
The response lists unmapped IDs and inventory entries. Entry-level notes and guide
metadata such as author and link are outside this import.

### Craft items to sell

Three questions, in this order:

1. **What do players of a build need?** `gear_demand` (or `poe2 craft demand`) reads up to 30 Path of
   Building codes, links or files and shows, per item class, the bases, uniques and modifiers they wear
   with the usual rolls. poe.ninja refuses tools that read its characters, so export a few characters
   there yourself, or use links from guides.
2. **What does such an item cost to make, and what does it sell for?** `craft_profit` (or
   `poe2 craft profit`) takes a base, its item level and the wanted modifiers. It simulates every known
   recipe and counts each miss as a loss. The official trade site gives the asking
   price of finished items and plain bases. If too few are listed on that base, it searches the whole
   item class. Trade searches need `trade.studies` in the settings and are half a minute apart. Give
   `sell_price` and `base_price` to skip them.

   A wanted minimum such as `>=44` means exactly that: lower rolls of the same tier count as misses, and
   the trade search asks for 44 too. Recipes must end with a rare item, because rare items are what is
   priced. A base nobody lists is priced at what rolling it yourself costs, and `breakEvenBase` says the
   most a base may cost. `profitAtWorst` allows for the luck of the simulation.
3. **Which craft is best?** `craft_compare` ranks the saved results by return on cost. `uses` is the
   number of currency clicks one finished item takes.

**Only a rough cost?** `craft_cost` (or `poe2 craft cost`) takes plain words, tries every recipe and answers in
5 to 30 seconds without the trade site:

```sh
poe2 craft cost ring life 'two resistances'
poe2 craft cost 'energy shield boots' '30+ movement speed' '2 of fire res, cold res, chaos res' --quality decent
poe2 craft cost quarterstaff 'flat phys' 'attack speed' --have '% physical damage' --fractured
```

- `understood` says which modifier and which least roll every wish was taken for. Without a number or a tier,
  `quality` decides: `top` is the best tier, `good` the best third, `decent` the best two thirds.
- `cost` is for one finished item with its failed bases: the average, and what half and nine of ten items stay under.
- A base that comes with a modifier is priced at what rolling it yourself costs. `ifYouFindCheapBases` says what
  you may pay for a listed one.
- "phys" on a weapon means the percentage, and "flat phys" the other one.
- `have` names the modifiers your own base already has, and `fractured` that the first of them is fractured.

`craft_recipes` lists the recipes. The cheap ones put an essence, a bone and exalts on a magic base. The
expensive ones fracture a bought rare, then use chaos, whittling and bones with the side, lord and second
reveal omens. Save your own way of crafting there and it is tried too:

- `buy` in the first step is the base: its rarity, `with` how many of the wanted modifiers (the first ones you
  name), and `mods` in all. Without it the base is a normal one.
- `use` is a `craft_odds` method, an essence, `fracture` or `desecrate`, with omens after a `+`. `essence` and
  `perfect-essence` take the one that gives a wanted modifier. `+side`, `+fill` and `+lord` take the omen that
  fits the item at that moment.
- A list in `use` takes the first method that cannot lose a wanted modifier. Chaos in a list waits until the
  other side is full and the lowest modifiers are unwanted, so the new modifier lands where it is needed.
- `until` repeats the step until that many wanted modifiers are on the item, `"all"`, or `"rest"`, which is all
  but the one left for the last bone. When that fails, a new base is started unless `restart` is false.
- `mods` repeats the step until the item has that many modifiers. Repeating `desecrate` removes the bad
  modifier with an Omen of Light and an annulment first.

```sh
poe2 craft demand https://pobb.in/first https://pobb.in/second --class Ring
poe2 craft profit 'Sapphire Ring' --ilvl 82 --want '>=28 Adds # to # Cold damage to Attacks' --want 'fire resistance T3'
poe2 craft recipes --save 'my rings' '[{"buy": "magic", "with": 1}, {"use": "essence"},
  {"use": "desecrate+side"}, {"use": "greater-exalt", "until": "all"}]'
poe2 craft compare
```

Recombination, corruption and essences that give one of several modifiers are not simulated. The game does not
publish the odds of a reveal. The simulation takes one of the three choices to be an Abyssal modifier and two to
be ordinary ones. Asking prices are not sales, so treat a small profit as none.

### Find or judge a league starter

A direction is an ascendancy with a main skill. `starter_check` (or `poe2 starter check`) builds it
from nothing at levels 28, 50 and 68 and says whether it is viable on cheap gear. You can also name
the weapon, passives, supports or helper skills. It chooses the rest:

1. A weapon type, then the two items with one useful modifier each that raise damage most. The
   modifiers are average rolls that can drop by that level.
2. Supports, and helper skills such as curses and offerings. Minion skills also try one of each
   reviving minion, because Muster only pays off once the others are there.
3. Ascendancy passives, then the passive tree by damage and effective health per point.
4. The two items again, now that the tree is there.

Leave the ascendancy out (`any` on the command line) to try all that start in a part of the tree that fits
the gem. `ascendancyOptions` ranks them by damage times effective health. Leech, triggers and speed are not in
that, so read the passives of the runners-up too.

It does not choose what only pays off in special situations: supports that need a condition first, a second
mark, Voltaic Mark, an offering without skeletons, keystones, or passives for projectiles at close range. Name them to use
them. A part of a skill that needs a setup, such as an infusion, is shown as
`strongerPartWithSetup` and not counted. Neither are parts that only reach enemies beside the target. A named
support becomes its lower rank at levels where the named one does not drop yet. `worksWith` lists skills whose
game text names the main skill or spreads it, such as Contagion for Essence Drain.

Skills whose game text needs something first, such as Glory, a Corpse or a full charge-up, get a caveat. `combo`
names the skills used before every main skill, and `auto` tries each one that can set it up. The main skill is
then calculated set up, and `rotation` has the damage and the time of every skill in one round. The round lasts
until the setup can be ready again: an Orb of Storms leaves its Infusion only when it expires. Until then the main
skill counts without the setup, as `mainSkillWithoutSetup`. A setup counts only when the texts say that it gives
what the main skill uses, in the order you name them, and when the setup gets what it needs itself. The round
repeats, so that can come from any skill in it, also from the main one. Ice Nova only leaves Chilled Ground with a
Cold Infusion, so `auto` adds a third skill such as Snap when one setup is not enough. A Shocked enemy takes more
damage from every hit, so a skill that Shocks, such as Thunderstorm, sets up any main skill: PoB measures the gain
as if the enemy were always Shocked, shown as `debuffTimesTheDamage`. Other debuffs that PoB can set count the
same way: Broken Armour, Exposure, Critical Weakness, Freeze, Ignite, Poison, Bleeding, Curse, Daze, Maim, Hinder,
Blind, Wither, Electrocute and Pin. A debuff that adds nothing for the main skill is left out. A setup skill can carry
a support gem that brings a debuff, written as `Pounce + Mark for Death`: Pounce triggers a Mark, and Mark for Death
breaks Armour for Physical hits such as Kelari's. A named combo first tries the weapons its setup skills need.
`auto` tries the four quickest skills for each debuff, and supports only where the main skill cannot carry them
itself. Other setup skills have no supports, and nothing checks that the setup succeeds, such as a boss being
Frozen in time.

`skill_combos` (or `poe2 starter combos`) finds what chains into what. It reads the game texts against
`data/combos.yaml`: one skill leaves a Frozen enemy, an Infusion, a Charge or gas, and another uses it. Name a
skill for what goes before and after it and for chains of up to four skills, or leave it out to see every state.
A chain with `startsOverThrough` feeds itself. It says what fits together and not how strong it is.

The chosen tree is only a start. Name the passives you would take yourself, list others in `avoid`, or lower
`defence_weight` to 0.3 for more damage and less survival. `passiveOrder` lists the named ones first, and
`refundedSinceLastLevel` the notables that an earlier level had and this one does not.

`steps` shows what each part added. `monsterLivesPerSecond` is the damage measured in lives of a
normal monster of that area, so levels can be compared. `dpsWithoutEasyItems` shows how much depends
on the two items. `nextUpgrades` lists the best modifiers in the other slots, and `mana` is `free`
for skills that do not spend any. Results and one build file per level are saved in `starters/` in
the data folder; open a level with `load_build`.

`starter_compare` ranks every saved result, and with a name it gives one in full. `poe2 starter scan` fills it with every skill an
ascendancy grants and every active gem, at level 68, in one to two hours. Skills that gain from a setup are tried
once more with the best one, under a name that ends in `combo`. Gems are tried on one
ascendancy of their main attribute, so a better ascendancy may exist. Run the scan again after a
data update.

Every direction gets the same rules, so use the numbers to compare directions. They are not what a
finished build does. Path of Building does not judge area clear, range or feel. It counts Djinns as
minion types for Muster. Two bonuses for using skills again are in PoB's data but not in its numbers, so the check
adds them: Kelari's Deception deals 50% more for each use in a row, up to 300%, counted as its average over a minute
of using it in a row, and Ruzhan deals 10% more for each damaging skill used in the last 4 seconds, counted from the
uses the check knows about. Both are in `repeat_bonus` in `data/combos.yaml`.

```sh
poe2 starter check 'Disciple of Varashta' 'Kelari, the Tainted Sands' --minion-skill "Kelari's Deception"
poe2 starter check any 'Essence Drain'
poe2 starter combos 'Falling Thunder'
poe2 starter check Stormweaver Arc --combo 'Orb of Storms'
poe2 starter check 'Disciple of Varashta' 'Kelari, the Tainted Sands' --minion-skill "Kelari's Deception" --combo 'Pounce + Mark for Death,Thunderstorm'
poe2 starter check Titan Boneshatter --weapon 'Two Hand Mace' --levels 14,28,50,68
poe2 starter scan
poe2 starter compare
poe2 starter show 'Titan Boneshatter'
```

`set_main_skill` also takes `minion_skill`, and `all_skills_dps` lists every skill of each minion.

### Inspect and grow the passive tree

`tree_search` returns up to 20 hits by default with stats, path cost, a short region,
and any unlock note. `tree_node` includes group and node coordinates in PoB tree units, the
closest class starts by graph steps, a sector by angle, and an approximate radial ring
for nodes on the main tree. They also report named connections, active class variants,
attribute choices, jewel radius support and sinister status, anoint recipes, ascendancy
membership, unlock prerequisites, multiple-choice flags and free allocations where applicable.

- `tree_path(to, from_node?)` returns PoB's cheapest route with node IDs and names. Omit the
  source to route from the allocated tree. An unlock requires the prerequisite in the loaded build.
- `tree_grow(targets, base?, final?, hold_keystones_until?, apply?)` uses campaign and trial
  budgets to plan staged changes toward ordered targets. A named PoB spec can supply the base.
  A final spec or full list limits the routes and lets the plan refund base-only nodes once the
  final tree fits. Set `apply=true` to replace the tree specs with the completed plan and make
  its stages available to `build_plan_export`.
- `ascendancies(name?, class_name?)` lists the tree's classes and ascendancies without a build.
  Name an ascendancy for its passives, shortest routes, choices, unlocks and granted skills.
- `tree_suggest(source="anoint")` ranks anointable notables by gain in the first metric and lists
  their stats, Distilled Emotion recipes and price. It previews replacing the equipped amulet's first
  anoint. Without an amulet it values each notable on its own. `max_divine` is the budget for the
  whole recipe, `query` filters by name or stat text, and `bestByPrice` lists the best gain at each
  lower price. `overBudget` and `unpriced` count the notables a budget left out. Prices come from
  poe.ninja for `league`, or the current league. Ancient emotions only work on Time-Lost jewels, so
  their prices are never used.
- `support_options(skill?, level?, limit?, offset?)` ranks compatible supports for the main skill
  or another active skill in the build. Rows show mana cost, effect lines and side effects such as
  cooldown. Rows whose DPS can ignore the cooldown appear below the DPS ranking alongside supports
  whose effects PoB cannot calculate. For a skill outside the build, it lists compatible
  families by earliest uncut gem drop level and shows lineage names separately. In rankings,
  level filters uncut tiers and known lineage drop levels. Each page defaults to 20 results.

`build_summary` shows PoB's warnings. Item, gem and passive previews show warnings introduced
by the change, such as negative Spirit, unmet attribute requirements, jewel limits or duplicate
lineage supports. A Gem Studded tie names the colour PoB actually applies. When the selected skill
deals its damage through a minion, summary and preview damage metrics use that minion's values.
`FullDPS` still uses PoB's aggregate and `build_output` shows the raw player and minion tables.

```sh
poe2 tree node 'Hidden Forms'
poe2 tree path 'Touch the Arcane'
poe2 tree ascendancies 'Abyssal Lich'
poe2 tree suggest --source anoint --max-divine 5
poe2 tree grow 'Touch the Arcane' 'Chaos Inoculation' --hold-keystones-until 65
poe2 gem support-options 'Ember Fusillade' --level 33
```

## Item filters

`poe2 filter` manages the `.filter` files in the game's filter folder. It finds the folder in the
Windows Documents folder or, on Linux, inside the game's Steam Proton prefix;
`POE2AGENT_FILTER_DIR` overrides it. Filters you subscribed to on the website sit in
`OnlineFilters/`; they are read-only here and are named `online:NAME`.

```sh
poe2 filter list                                   # local filters, online subscriptions, plans
poe2 filter fork online:campaign_energy_wand_staff "My Campaign"
poe2 filter blocks "My Campaign" --query Wands     # numbered blocks with conditions and style
poe2 filter edit "My Campaign" '[{"op": "set", "block": 20, "keyword": "SetFontSize", "values": [45]}]'
poe2 filter simulate "My Campaign" '{"itemClass": "Wands", "rarity": "Rare"}' "Divine Orb" --area-level 20
poe2 filter diff "My Campaign"                     # against the version before the last change
poe2 filter undo "My Campaign"
```

Parsing is lossless, so a fork stays line-for-line comparable with its source; only edited blocks
are rewritten. An edit applies all of its operations or none, refuses to leave a syntax error,
and keeps the old file as a backup under the poe2-agent home (the last 40 versions per filter).

A filter plan describes a filter that changes as the character progresses. Filters cannot test
character level, but they can test `AreaLevel`, the level of the zone an item dropped in, so a
plan is a list of rules with `from`/`to` milestones: an area level, `act:N`, `maps`,
`waystone:N`, `level:N`, a zone name or id, or a named milestone. Compiling writes one static
filter: the rules, in order, above an optional base filter that decides everything else.

```sh
poe2 filter plan new "League Start" --base online:campaign_energy_wand_staff --windows "1..4,act:2..19"
poe2 filter plan edit "League Start" '[{"op": "set_milestone", "name": "rush_end", "value": "act:4"}]'
poe2 filter plan compile "League Start"
poe2 filter plan timeline "League Start"           # what shows and hides at each stage
```

The `campaign-rush` preset shows only gold, currency, uniques, uncut gems and quest items until
`rush_end`, plus magic and rare items of the build's weapon classes during short gear windows
at the start of each act. Compiling warns when a hide rule would hide gold, currency, uncut gems
or uniques. Select the compiled filter in the game's options once and reload it after each
compile.

Filters do not use prices. Compiling reads the plan, the shared settings, the base filter and
the game data only, and makes no price or network request. A rule saved with a `price` range
by an older version still loads, but compiling leaves it out with a warning. The
`filters.watchdog` setting is no longer used and is kept only so older settings files load.

Before a compiled filter is written it is checked as strictly as the game's rules are known: syntax,
`Minimal` blocks, and item classes and exact base types that our own rules add but neither the game
data nor the base filter has. An error stops the write and the previous compiled filter stays. Names
that come from the base filter itself are only warnings.

### Update the base filter

NeverSink publishes a new filter around each league launch. `poe2 filter base`, the **Base filter**
card in Desk's filter manager and the MCP tool `filter_base_update` replace the local base filter of
your plans with it:

```sh
poe2 filter base status                 # version, latest release, sources
poe2 filter base preview                # what would change; prints a token, writes nothing
poe2 filter base update TOKEN           # install exactly what was previewed and compile the plans
poe2 filter base undo                   # the old base again, byte for byte, with its plans compiled
```

`--source` chooses where the new base comes from. `official:3-STRICT` and the other strictness
names are the files of NeverSink's latest release on
[GitHub](https://github.com/NeverSinkDev/NeverSink-Filter-for-PoE2); the default is the strictness of
the current base. `filter:NAME` is another installed filter, local or `filter:online:ID`, for a
filter made with FilterBlade. `--base` is needed only when your plans use several local bases. Plans
on an `online:` base have nothing to update here: the game updates the subscription, and compiling
the plan picks it up.

Versions are compared without FilterBlade's build date, so `0.10.4a.2026.327.17` counts as `0.10.4a`.
An official file of the same release replaces the item lists FilterBlade refreshed since. A base older
than the current one is marked "Older than your base" and needs a separate confirmation in Desk, or
`--allow-older`. The release is looked up when Desk's filters open or `status` runs, at most every 12
hours, or 15 minutes after a failed check, and nothing is reported without a connection. A download that is too large, cut off, does not parse or has
no NeverSink version and tier tags is refused.

The preview compiles each plan on the old and the new base with your settings, and compares the level
of every item either base names, its Unique for gear, and the best gear of each class and rarity, in
the campaign (area level 30) and at waystone tiers 1, 11 and 16. It lists newly hidden, newly shown,
raised and lowered drops; new and removed item names; NeverSink tiers `loot_types.yaml` does not map;
and blocks one base shows, hides or has commented out and the other does not. The official file does
not have choices made in FilterBlade, so check those blocks before you replace a FilterBlade export.
Items are also compared at and next to the stack sizes either base tells apart. Quality, item mods and
other conditions are not varied. When the new base names items the
game data lacks, run `poe2 data update` first.

An update compiles every plan on the new base in memory first. If one has an error, nothing is
written. If writing fails, every file is put back. The old base is kept as a backup under the
poe2-agent home. Undo is offered until the base is changed again.

### Did the game load it

Desk shows one status for each compiled filter, from the game's log and its
`poe2_production_Config.ini`:

- **Loaded in game**: the game started after the compile, with the filter chosen (`item_filter`) and
  named as the last one loaded (`item_filter_loaded_successfully`).
- **Selected but not loaded**: the filter is chosen (`item_filter`), but the last one loaded is
  another, or none.
- **Reload needed**: the file and the last game start are older than the compile.
- **Selected in game**: the file is newer than the compile, but any changed option writes it, so it
  does not prove a reload. Reload the filter if you have not since the last compile.

The log reports online filters only. When the game refuses one, Desk shows its message. A local
filter leaves no line in the log, so Desk cannot say why the game refused it.

### Loot profiles

A filter plan with a `policy` is a reusable loot profile. The game selects it by its compiled
output name. The companion uses that selection to find the plan. Gear defaults from a loaded
build are copied into the profile at creation.

```sh
poe2 filter plan new "Caster" --preset storm-caster
poe2 filter plan check "Caster"
poe2 filter plan compile "Caster"
poe2 filter plan copy "Caster" "Second caster"
poe2 filter plan searches "Caster" --area-level 22
poe2 filter plan shared
```

Use the plan edit `set` operation to set `policy`. The example shows the build-specific part.
The shared settings are written to `.loot-policy.json` beside the plans with
`poe2 filter plan shared --set @FILE`. Partial saves keep the shipped defaults and previously
saved settings. The file stores only differences from the defaults. Set a key to `null`
to restore its shipped default. An explicit list replaces the previous list. A profile changes named shared
settings only under `overrides` and can add temporary `wanted` entries. Custom plan rules run first, then generated `policy-` rules, then the base
filter. Generated rules have `generated: true` in the compile report and are rebuilt on compile.

```json
{
  "campaign": {
    "weapons": ["Wands"],
    "offhand": ["Foci", "Shields"],
    "defence": [
      {"to": "act:2", "allow": ["energy_shield"]},
      {"from": "act:2", "allow": ["energy_shield", "evasion/energy_shield"]}
    ],
    "rares": {"action": "minimal", "to": "maps"},
    "crafting": {"action": "show", "to": "maps"}
  },
  "wanted": [{"class": "Wands", "rarity": "Rare", "min_item_level": 20, "to": "act:3"}]
}
```

#### Desk setup wizards

Choose **Desk → New campaign profile**. Name the profile, pick defences for each act,
and choose weapon and off-hand classes. Each pure or hybrid armour column matches
that exact mix. Use **↑ Same** to repeat the previous act and the column header to
set or clear a defence in every act. Play styles filter the gear tiles. Selected
classes stay visible, and **All weapons** reveals every class. A weapon combination
replaces both slots and sets matching defences until you edit armour by hand.

A saved Path of Building build can prefill its equipped items with the game closed.
The companion's last-seen character record has class and level. Equipment comes
from the saved build. Without one, the gear selections start empty.
**Salvage: quality and sockets** shows white, magic and rare gear with quality or
sockets. **Rares for gold** is on by default and shows other rares in the quietest
style. While it is on, every Magic and Rare gear item (weapons, armour, off-hands,
jewellery, jewels, flasks and charms) also shows at the rares level (`on_the_way`
unless `campaign.levels.rares` changes it) from the start of the campaign until
`campaign.rares.all_gear_until`, for the first gold to buy a useful wand or sceptre.
By default that is area level 11, Freythorn (`G1_12`), so The Riverbank, Clearfell, Mud Burrow,
The Grelwood, The Red Vale, The Grim Tangle, the Cemetery of the Eternals and its two
tombs, and The Hunting Grounds are covered. Turn it off to hide rares that match neither the build nor the salvage rules. Build drops
keep their stronger styles and gear text keeps its rarity colour. **More options**
includes currency tiers, wanted drops and updating the active profile.

Quick setup uses NeverSink Campaign if available. Change the base in the profile
editor. **Advanced: preset profile** opens the preset and base filter form.

Campaign loot policy shows uniques, quest drops and permanent quest rewards,
rings and amulets of all rarities, crafting materials, and uncut skill, support
and spirit gems. Higher-rarity jewellery has a stronger default signal. Uncut
gems get a large label, beam, sound and minimap icon. Every drop shows in the
Riverbank, the only level-1 area.

Selecting a wand, staff or sceptre enables highlights for spell levels or Spirit
on identified spell weapons. Selecting an attack weapon enables highlights for
melee or projectile levels and physical affixes from the level-46 tiers upward.
These rules work throughout the campaign. Magic weapons can highlight on the
ground. Rare drops are unidentified, so use the shop search or identify the item
to see its affixes. The first vendor search for the loaded campaign profile
matches rings, amulets, movement-speed boots, and terms for its weapon families.
Additional saved vendor targets get their own search cards. For spell weapons the
first search also matches increased Spell Damage in Act 1 only. From character
level 16, where Act 2 starts (Vastiri Outskirts, area level 16), the campaign
search keeps only spell and minion levels: increased Spell Damage is left out,
also when the **Spell damage** target is ticked, and the picker says so. Cast
speed and the other targets are unchanged.

Mapping defaults keep Waystones from current tier minus one at detour, and Magic
and Rare Tablets. Rare gear that no collection rule picks out is sorted by size:
small rares stay barely shown for selling, and big rares are hidden from Waystone
Tier 11 (see `mapping.small_rares` below). Other Normal and Magic map gear follows
`mapping.other_gear`.
`mapping.rares_by_class` maps item classes to display tiers. Mapping compilation
warns about unmatched map samples, with a target of zero.

Mapping setup saves account-wide settings. The **Early league** switch on top shows and raises
every currency and crafting item (see Early league below). Choose the level from which drops get the alert
sound, beam and minimap icon (`signals_from`), and for each band the level below which drops
are hidden and the lowest Waystone Tier; **Change band edges** moves band edges or splits a
band. The default bands are T1–4, T5–10, T11–14, T15 and T16; T1–10 hide nothing extra,
T11–14 hide below notable, and T15 and T16 hide below detour. The level of a drop comes from
the base filter's tiers (see Levels from NeverSink tiers below). From T11 the default bands
also make late maps quieter: big rares are hidden, Runes, Soul Cores and Talismans the base
filter tiers below notable are hidden, single Orbs of Transmutation and Augmentation and
splinter stacks below 5 are hidden, and a large Gold stack is 1000 (T11–14) or 2000 (T15
and T16) instead of 500.

The second screen shows one card per category. Each card has a switch where the
policy has one (the mapping collectables), a one-line summary, and settings:

- **Magic and rare gear**: Unidentified Item Tiers for Magic and Rare gear with their
  display tiers (`mapping.magic_tiers`, `magic_level`, `rare_tiers`, `rare_level`), and
  the spell skill level minimum. A zero spell minimum keeps the existing rules.
- **Rings, amulets and belts**: modifier presets (caster, attack, minion, spirit,
  life and mana, and life and resistances), the Breach ring bases switch and display tiers, the
  matching modifier counts, and an editable `jewellery.wanted_mods` list per class
  with best tiers, chase and Breach flags.
- **Sekhema relics**: shown rarities and `relics.hide_non_unique_sizes`.
- **Valuable bases**: the editable `chance_bases.always_include` list, with a button
  to restore the shipped entries. Typing a target unique suggests names from the
  unique library the filter compiler caches (`GET /api/filter/setup/uniques`; before the
  first compile builds that cache the list is empty and says so); picking one fills its base, for
  example Adonia's Ego fills Siphoning Wand. Uniques with a restricted source (a boss
  or encounter) are not suggested and are flagged when typed, because chancing the
  base cannot make them. A base can still be typed by hand. The chance rules show
  Normal, uncorrupted items of each base from the base's drop level, from the first
  campaign area through maps; the campaign wizard's More options links to this list.
- **Always visible**: the `mapping.always_show` switches.
- **Currency**: a summary of the hidden levels, which are set on the first screen.
- **Waystones and tablets**, **Jewels**, **Crafting bases** and **Boot reroll bases**.
- **Quieter late maps**: small and big rares, the large Gold stack in maps, the level
  below which Runes, Soul Cores and Talismans are hidden, and the smallest Transmutation,
  Augmentation and splinter stacks shown. The shipped values of the T11–14, T15 and T16
  bands differ from the shared ones, so the summary names them.

A card changes the shared value only. Band overrides stay as saved, and the card
summary names the bands that differ, for example "T16 differs". A preset adds the
modifiers missing from the list and, when switched off, removes only the entries it
added that no other active preset includes. Presets the saved list already holds are
marked as included. The jewellery card's Breach switch covers only the Breach ring
bases (`mapping.collectables.breach`). Blank modifier and base rows are dropped before
preview. The shared wanted list and
keep search settings are under **More options**. The ground filter uses the minimum possible roll of each identified affix
tier, while searches can inspect the actual roll. Keep search settings retain
their existing exact-floor choice. Fixed band waystone cutoffs get labelled stash
searches with their own tier guards, each within 250 characters. The default
relative waystone filter uses the map tier. The stash search has no map-tier
context for that relative cutoff.

Back and Next keep a draft
in this browser. Choose Finish later and reopen the same wizard to resume, or use
Cancel to discard the draft. If the saved settings have changed, choose Update draft
to current settings. The wizard carries your edits forward and lets you keep or
drop each edit that conflicts with a saved change. Review compares ground labels
by act and Waystone Tier. Apply uses the same edit PIN, backups and profile history
as the filter manager. Select a new filter or reload an updated one in the game's
Item Filter options.

Unchanged shipped wanted modifiers that do not resolve in the installed game data appear in
the resolved-modifier notes once rather than as first-use warnings. Custom entries still warn.
Profile Waystone and Tablet overrides are disabled by the server switch
`SETUP_PROFILE_WAYSTONE_OVERRIDES`; validation and the exported editor schema enforce it.
Loading an older saved profile strips these disabled overrides in memory, with Desk warnings
naming each dropped value. It neither rewrites that file nor moves values into shared settings.
Unique display tiers start at on-the-way.

#### Settings and game terms

| Key | Display label or game term | Default or meaning |
| --- | --- | --- |
| `campaign.weapons`, `offhand` | Weapon and off-hand item classes | Wands, Foci and Shields in the storm caster preset |
| `campaign.defence` | Base Armour, Base Evasion, Base Energy Shield | Exclusive `from`/`to` windows. A mix is written in Armour, Evasion, Energy Shield order |
| `campaign.defence_colours` | Defence colours | No longer has any effect. It is still accepted, so saved settings that have it keep loading, but armour pieces look like any other wanted gear: the label's colour shows why an item is shown, not its defence type |
| `campaign.rares`, `crafting` | Other Rare items, Quality and Sockets for salvage | `show`, `minimal` or `hide` in the configured windows |
| `campaign.rares.all_gear_until` | Early gold: all Magic and Rare gear | A milestone. Unless `campaign.rares.action` is `hide`, every Magic and Rare weapon, armour piece, off-hand, piece of jewellery, jewel, flask and charm shows at the `campaign.levels.rares` level from the start of the campaign up to this milestone, which is not included. It wins over the campaign's hide rules, `hide_other_armour` and its other-gear hide. Rules that show an item at a higher level, such as the chosen weapons and armour, keep their level. Defaults to area level 11, Freythorn (`G1_12`), so the window ends after The Hunting Grounds. It must fall after the start of the campaign; a milestone past the first map ends the window there. `2` keeps the window to The Riverbank alone, which shows every drop anyway |
| `campaign.levels` | Display tier by group | Weapon, off-hand and defence matches default to `detour` |
| `early_league` | Early league | On by default, also when the settings file lacks the key. Every currency and crafting item is shown and raised to the minimums in `loot_types.yaml` (see Early league below), in the campaign and in all maps, and Rare gear of the campaign's last choice stays visible up to Waystone Tier 5. Turn it off when the market settles |
| `signals_from` | Sound, beam and minimap icon from | `wanted` by default. Drops at this level and above, in generated rules and restyled base filter blocks alike, get an alert sound, a beam and a minimap icon; they always come together. Quest items always carry them |
| `items` | Item levels | A base name mapped to a level or `hidden`; it wins over the base filter's tier everywhere. `loot_types.yaml` has its own `items` map that these override |
| `mapping.hide_below` | Hide drops below | A level per band (`quiet` hides nothing extra). Restyled base filter drops below it are hidden in that band, except the mapping `always_show` types and currency `always_show` entries. Older settings with an Exalted Orb floor are converted on load: the floor becomes the level whose old cutoff range holds it (0.2 notable, 1.5 detour, 6 valuable, 40 wanted; below 0.2 nothing extra), and the file is copied next to itself with a UTC stamp before the first save that drops the old keys |
| (removed) price settings | Worth ladders, price floors, `below_floor`, `quality_never_hide`, `confidence`, `price_refresh`, Unique, chance base and lineage gem price cutoffs | No longer used. Loading older settings converts waystone band floors to `hide_below` (see above) and drops the rest, listing each change in the compile warnings |
| `currency.always_show`, `hide` | Always show, explicitly hide | Each accepts `bases` and `classes`. `always_show` with a `level` pins those drops at that level; without one it only keeps them from being hidden by a band's `hide_below`. It defaults to Exalted Orb tiers, Vaal Orbs, Whetstones and Scraps. `hide` hides the listed bases or classes (in the campaign, not crafting materials by class) |
| `mapping.bands` | Waystone Tier bands | Ordered `from` and optional exclusive `to`, with `overrides`. Area Level is the Waystone Tier plus 64 |
| `mapping.waystones`, `tablets` | Waystone Tier, tablet rarities | Schema accepts `min_tier` or `relative_to_current` and tablet `rarities`. Unselected tablet rarities stay hidden when the `atlas` collectable is off |
| `mapping.magic_tiers`, `exceptional`, `keep_search` | Unidentified Item Tier, Exceptional, mapping keep search | Mapping magic tiers accept `magic_classes`. Shared `keep_search.entries` switches catalogue IDs on or off. `keep_search.floors` sets waystone property floors |
| `mapping.magic_tiers`, `magic_level`, `rare_tiers`, `rare_level` | Unidentified Item Tier by rarity | Magic and Rare gear each choose their own Unidentified Item Tiers (1 to 5) and display tier, `detour` when no level is given. They take precedence over `unidentified.rules` in maps and follow the `high_tier` collectable. No tiers are selected by default |
| `mapping.always_show` | Always shown in maps | `quest`, `jewels`, `tablets`, `socketables` (the Augment class: Runes, Soul Cores, Talismans and Idols), `uncut_gems` and `uniques`, all on by default (also when the settings file lacks the key) and switchable per band. Quest items show at `detour` in maps as in the campaign. The others show at least `on_the_way`: quiet rules, `hide_below` and hiding fallbacks cannot hide or quiet them, and items the policy leaves to the base filter are shown. Explicit hides, such as tablet `rarities` and currency `hide` lists, still apply. Uniques and socketables take their level from the base filter's tiers. With `uniques` off, `hide_below` and the base filter's own Hide blocks apply to Uniques in that band; the campaign always shows them |
| `wanted` | Wanted items | One `base`, `class`, `currency` or `unique` per entry, optional `rarity`, `min_item_level`, `to` and `note`. The shared default wants Talismans up to The Red Vale (`to: 6`, area level 6 is The Grim Tangle), because every character can use a Talisman's wolf form; a saved shared `wanted` list replaces it |
| `relics` | Trial of the Sekhemas Relics | `rarities` and `levels` by rarity. `hide_non_unique_sizes` hides Normal, Magic and Rare relics whose inventory size in cells (width times height from the game data) is listed, from the start of mapping. The default `[]` shows every size; `[3]` would hide Amphora and Tapestry Relics in maps. Unique relics and priced top relics are never hidden by size |
| `jewels.levels` | Magic and Rare Jewels | Magic `on_the_way`, Rare `detour` |
| `unidentified.rules` | Unidentified Item Tier on gear | Numeric `item_tier`, display `tier`, and optional `classes` and `rarities`. Magic above rare: Tier 5 and Tier 4 Magic `top`, Tier 5 Rare `on_the_way` |
| `gems` | Uncut and Lineage Support Gems | In the campaign every uncut gem is `wanted`. In maps uncut Skill and Spirit Gems of level 20 are `top`, those from `min_gem_level` (default 19) `valuable`, and the rest are shown `on_the_way`. Lineage Support Gems take NeverSink's `gems->lineage` tiers |
| `gold` | Gold stack size | 500 is a large stack in the campaign and in maps unless a band sets `mapping.gold_large_stack`. Stacks below the large stack go quiet from `quiet_from` (Waystone Tier 11) and are hidden from `hide_small_from` (Waystone Tier 15) |
| `mapping.small_rares`, `big_rares` | Small and big Rare gear | `quiet` (barely shown) or `hide`, per band, for Rare gear in maps that no other rule shows. A small rare takes at most 4 inventory cells (width times height in the game data): rings, amulets, belts, gloves, boots, helmets, wands, daggers, claws, spears, staves and talismans. Bigger ones are big; in the game data they take 6 or 8 cells, as body armours, one-handed axes, maces and swords, sceptres, foci, shields, quivers, bows, crossbows, quarterstaves and two-handed weapons do. No gear base takes exactly 5 cells. Both default to `quiet`, and the shipped bands hide big rares from Waystone Tier 11. Wanted gear, crafting and breakpoint bases, `rares_by_class`, extra-socket and quality gear, jewellery modifiers and bases, unidentified tier rules and the early league gear come first and keep their level. Jewels have their own levels. An unset value leaves those rares to `other_gear` |
| `mapping.gold_large_stack` | Large Gold stack in maps | Per band, the Gold stack size that counts as large; it replaces `gold.large_stack` in maps. Unset in the shared settings, 1000 in the T11–14 band and 2000 in the T15 and T16 bands |
| `mapping.socketables_hide_below` | Hide Runes, Soul Cores and Talismans below | Per band, a level: Augment class drops (Runes, Soul Cores, Talismans and Idols) whose tier in the base filter has a lower level are hidden, although the `socketables` always-show switch keeps them from `hide_below`. The level comes from NeverSink's `sockets->general` tiers through `loot_types.yaml`, so plain and Lesser Runes (NeverSink's lowest tiers, `on_the_way`) count as low. `quiet` hides nothing and is the shared value; the shipped bands from Waystone Tier 11 use `notable`. Item levels and wanted entries still win |
| `mapping.orb_min_stack`, `splinter_min_stack` | Smallest stacks shown | Per band, stacks smaller than this are hidden: Orbs of Transmutation and Augmentation, and the Breach, Simulacrum, Ritual, Petition, Crescent and Runic Splinters. 1 hides nothing and is the shared value; the shipped bands from Waystone Tier 11 use 3 and 5. Greater and Perfect orbs, Breachlord and Timeless splinters and other currency are never hidden by stack size. The account's own currency `always_show` entries, wanted entries and item levels still win |
| `flasks_and_charms` | Flask and Charm bases and Quality | In the campaign the best flask of the area and every charm, as each charm does something else. In maps the highest drop-level base by class or explicit `bases`, at least 15% Quality, and other drops hidden from Waystone Tier 6 |
| `jewellery.bases`, `wanted_mods`, `counts` | Identified jewellery bases and modifiers | The Breach rings (Breach Ring, Refined Breach Ring, Mnemonic Ring) and Breach amulets (Lament, Portent, Absent and Corona Amulet) are `wanted` whatever their mods. Modifier counts 1, 2 and 3 raise the drop to `on_the_way`, `detour` and `wanted`; a skill level paired with Spirit on an amulet is `wanted`, and a chase modifier (spell, minion, melee or projectile skill levels) makes the item `top` on its own. The route signals follow `signals_from` like every other rule |
| `chance_bases` | Orb of Chance bases | Normal, uncorrupted bases. `always_include` is an editable list of `{base, unique, note}` entries shown at `detour` from the item level their Unique drops at, checked before reroll bases; NeverSink's chancing tiers cover other chance bases: Heavy Belt (Headhunter), Utility Belt (Mageblood), Stellar Amulet (Astramentis) and Gold Ring (Andvarius) by default. An older saved base-to-Unique object is read as a list over the earlier Heavy Belt and Utility Belt defaults, matching base names without regard to case |
| `reroll_bases` | Reroll bases, Item Level | Boots with Item Level 65+ start at `on_the_way`, or `detour` for Rare. From Waystone Tier 16 only Item Level 82+ qualifies, at `detour` or `wanted` for Rare |
| `crafting_bases` | Crafting bases, Item Level | From the first Area Level where Item Level 82 can drop, show uncorrupted Normal and Magic selected bases of every class at `valuable`. `add` and `remove` adjust the computed list; names the game data does not know give a compile warning. `from` and `to` can select a campaign window. The bases come from the game data: armour by defence mix and implicit, Runic Ward picks as the normal source base of the best Runeforged form (Runeforged and Runemastered names never drop), weapons by base damage and implicit. Wands and Staves are grouped by the spell levels they can roll: bases that roll every element's (preferred) form one family and each element's locked bases another; Chiming Staff is in the default `add`, and a Spellslinger base is added when the game data has one |
| `crafting_bases.breakpoints` | Breakpoint crafting bases | Per class, `{class, mods}` names the key modifier families by id prefix (`MovementVelocity` matches `MovementVelocity1` to `MovementVelocity6`). A breakpoint is an item level where one of them gains a tier; levels of 5 or less are dropped and a level less than 2 below the next is merged into it. `currency_breakpoints` adds 55 (Greater Transmutation and Augmentation) and 70 (Perfect). Each breakpoint has a window from its eligible Area Level (item level minus 2) to the next one's, showing uncorrupted Normal and Magic items of the class at or above the breakpoint `slack_breakpoints` before it (default 1, 0 is strict) and only the bases picked for that window: up to `keep_per_family` (default 2, 1 to 5) per family, a runner-up only within `near_best` (default 0.9) of the best. `breakpoint_levels` sets the level for `preferred` (the profile's own classes and armour mixes) and `other` bases, Magic above Normal: `valuable` and `detour` for both by default, because bases are crafted for other players too. Rares are left alone. In the campaign the windows start at `breakpoint_from` (`act:4` by default) and `breakpoints_in_campaign: false` turns them off. Exceptional, Orb of Chance, wanted and unidentified tier rules come first. Belts and Flails have no default breakpoints |
| `crafting_bases.hide_below_top` | Hide below the top breakpoint | `{from, classes}`. From `from` (default Waystone Tier 15, Area Level 79) Normal and Magic uncorrupted items of these classes below their highest breakpoint are hidden, and only the top breakpoint's window shows. Default classes: Body Armours, Helmets, Gloves, Boots, Shields, Bucklers, Foci, Rings and Amulets. It never hides extra-socket, Orb of Chance, wanted or unidentified tier matches |
| Exceptional gear | Extra sockets | Uncorrupted Normal, Magic and Rare gear with more sockets than its class normally takes (two for Body Armours and two-handed weapons, one for other socketed gear, from Path of Building's socket limits of 4 and 3) shows at `top` everywhere, on any base and at any item level, ahead of every hide or quiet rule. It has NeverSink's look for such gear instead of the usual top look (see below). `mapping.exceptional` (off by default) adds more than 20% quality in maps |

Generated rules follow one visual language: the construction of a label shows its level and its
colour shows the type of the drop. The display levels match NeverSink's currency tiers S to E.
Every step up adds to the label in the same way for every kind of drop, so the worth reads
without telling colours apart. Plain types (currency, Omens, Sagas, fragments and so on) use their
type colour. Gear, and any item with a Magic, Rare or Unique rarity, has the game's rarity colour
as its text instead (Normal light grey, Magic blue, Rare yellow, Unique orange-brown) and shows
its type through the border. Red and the star icon are used only for top drops, and sound 6 only
for top drops. Top drops look the same whatever they are. The palette and level actions are
exported as data in `loot_policy_styles`, and every generated value is one that the Path of
Exile 2 filter documentation lists, because the game refuses a whole filter for one invalid
line. The Desk's filter manager shows a legend card with sample labels drawn from the same data.

The icon and sound columns are what a level gets when it is at or above `signals_from` (`wanted`
by default): a lasting beam in the type's colour, a minimap icon in the type's colour and shape,
and the type's sound. They always come together. The short beam of valuable drops is part of
their look, not a signal. The setup wizard shows each level by its short name and NeverSink
letter, such as Detour (C).

| Level | NeverSink tier | Display label | Font | Text, border and fill | Beam | Icon size and volume with signals |
| --- | --- | --- | ---: | --- | --- | --- |
| `hidden` | | Hidden | | | | |
| `quiet` | | Barely shown | 26 | type colour as text, no drop sound | none | none |
| `on_the_way` | E | Pick up if on the way | 32 | type colour as text, no border or fill | none | size 2, 160 |
| `notable` | D | Worth a look | 35 | type colour as text and border, game's default background | none | size 2, 180 |
| `detour` | C | Go out of the way | 38 | type colour as text and border on dark grey (55 55 60) | none | size 2, 200 |
| `valuable` | B | Valuable: go out of the way | 42 | type colour as text and border on navy (28 40 115) | short beam in the type's colour | size 2, 220 |
| `wanted` | A | Go out of the way for a wanted item | 45 | black on a fill of the type colour, white border | lasting beam in the type's colour | size 1, 250 |
| `top` | S | Top | 45 | red on white, red border | red beam | red star, size 0, sound 6 at 300 |

Gear at `wanted` is filled with its rarity's colour behind black text and keeps its type's border,
which says why it is shown. Extra-socket gear is a top drop with NeverSink's look: text and border
125 255 89, background 0 50 0, font 45, a red beam, a red star of size 0 and sound 6 at 300.
Unidentified Magic gear of Item Tier 4 and 5 is a top drop by default (`unidentified.rules`).

Drops below `signals_from` stay readable on the ground without pulling the route. They keep only
the game's own drop sound. In plans with a loot policy, base filter blocks with `Continue` lose
their sound, beam and icon, so a drop's signals come only from its own level.

| Type | Type colour | Beam and icon | Sound |
| --- | --- | --- | ---: |
| Currency (also Essences and Gold) | 240 207 132 | Yellow Circle | 2 |
| Sagas (Expedition logbooks of Runes of Aldur, Omens to the game) | 130 205 255 | Blue Cross | 5 |
| Omens (Ritual) | 255 130 190 | Pink Moon | 5 |
| Delirium (distilled emotions, Simulacrum) | 225 225 240 | Grey Raindrop | 5 |
| Breach (splinters, catalysts, wombgifts) | 195 145 255 | Purple Kite | 5 |
| Expedition (artifacts, coinage, logbooks) | 225 205 160 | Brown Kite | 5 |
| Abyss (bones) | 140 235 140 | Green Moon | 5 |
| Fragments and splinters | 240 130 255 | Pink Hexagon | 8 |
| Runes, Soul Cores and Idols | 240 230 140 | Yellow Hexagon | 8 |
| Gems | 20 240 240 | Cyan Triangle | 7 |
| Uniques | 175 96 37 | Brown UpsideDownHouse | 3 |
| Trial of the Sekhemas Relics | 210 188 237 | Purple Square | 10 |
| Waystones | 200 200 200 | White Square | 10 |
| Tablets | 255 145 60 | Orange Diamond | 10 |
| Jewels | 100 150 255 | Blue Diamond | 12 |
| Flasks and Charms | 225 75 135 | Pink Raindrop | 4 |
| Wanted gear | rarity colour, border 0 200 150 | Green Kite | 9 |
| Crafting and chance bases | rarity colour, border 145 215 40 | Yellow Pentagon | 9 |
| High-tier and Exceptional gear | rarity colour, border 255 50 180 | Pink Triangle | 9 |
| Salvage | rarity colour, border 105 135 100 | Green Square | 9 |
| Quest items | 74 230 58, game border and background | Green Pentagon | 3 |

#### Levels from NeverSink tiers

The levels, colours, types and the sorting of drops into types live in
`src/poe2agent/data/loot_types.yaml`, so adding a Path of Exile 2 1.0 item or moving one to
another type is an edit to that file; it starts with a short guide and is checked when the
program starts.

The campaign's catch-all rules hide or quiet only known kinds of gear. Anything else, and above all an
item or an item class a new patch adds, is left to the base filter, which shows what it does not know.
The keys of the two ascension trials are `wanted` in the campaign. Gear bases NeverSink
sets apart as exotic are `wanted`: the compiler reads their names from the base filter by the tiers under
`neversink.bases` and writes rules of its own, ahead of the rules for whole gear classes. Your own
hide lists come first. Other exotic tiers keep NeverSink's look where no rule of ours decides. Unique jewels and relics take NeverSink's Unique tiers.

A drop's level comes from the base filter, not from prices. NeverSink marks its tiered blocks
with comments such as `$type->currency $tier->c`. In a plan with a loot policy, each Show block
of a NeverSink type the YAML maps is restyled in place with `filter_style(type, level)`: tiers
S, A, B, C, D and E become `top`, `wanted`, `valuable`, `detour`, `notable` and `on_the_way`,
and the YAML maps special tiers such as splinter stack tiers and NeverSink's Unique tiers. A
block whose base types belong to several of our types (one Omen tier holds Sagas and Omens) is
split into one block per type with the same conditions and place. NeverSink's Hide blocks stay
hidden, except that the mapping `always_show` types get a Show copy in maps. Uniques get one in
front of every Hide block that could catch them, in the campaign and in maps, so a base filter
never hides a Unique unless `mapping.always_show.uniques` is off. In each waystone band, a Hide
copy bounded by Area Level goes in front of a restyled block below the band's `hide_below`. Blocks without tags, and tiers or types the YAML does not map, keep NeverSink's
look (route signals only on its apex drops, which all get the top drop's alert sound; NeverSink's unknown-item blocks, tier `restex`, lose theirs). The compile report's `neversink` section lists the
unmapped tiers and NeverSink's unknown items (tier `restex`) so the YAML can follow a NeverSink
update.

#### Early league

At the start of a league all currency and crafting material is worth picking up, so NeverSink's
tiers, made for an established economy, are too low. While `early_league` is on, the minimum
levels in the `early_league` section of `loot_types.yaml` apply in the campaign and in all maps.
Each minimum gives a level for types or name patterns, the first match wins, and `except` lists
items that keep NeverSink's tier (Scrolls of Wisdom, and Gold, which has its own settings). A
minimum only raises: a Divine Orb stays `top`. Raised drops are never hidden by `hide_below`,
NeverSink's Hide blocks or small-stack rules, and their signals follow `signals_from`.

The compiler puts the raised drops in front of each base filter block that would show them lower
or hide them, with that block's own conditions. Drops a block catches by class or name pattern
are raised by class where possible, so new items the game data does not know yet are covered too.
Every covered drop takes our style and the signals of its level, also where NeverSink's own look is
already high enough. The game refuses a filter that names an unknown item, so names shipped in
`loot_types.yaml` and in the default currency `always_show` list are only written when the
installed game data has them; names in your own `always_show` list are written as typed, and stop the
compile when neither the game data nor the base filter has them.
The account's hide lists and item levels come first, then `items` in `loot_types.yaml`, then the
minimums, then NeverSink's tier. Gems, Uniques, waystones, tablets, jewels and Gold never change.

The first maps are run in campaign gear, so while the switch is on Rare rings, amulets and belts, and
Rare weapons, off-hands and armour of the kinds the campaign rules showed as Rare at its end, stay visible at
`on_the_way` up to Waystone Tier 5 (`EARLY_GEAR_MAX_TIER`). With the switch off, the compiled filter holds none of this. Without game data nothing
is raised.

The switch never changes by itself. Mapping setup shows the league's day next to it, such as
"Runes of Aldur: day 186", when its start is known: from the launch dates in `economy_history.py`, or
the day the official league list first had it, if the list was also checked at most two days before.
Early pricing has lasted about two to three weeks: in Runes of Aldur a Divine Orb was worth 35 Exalted
Orbs on day 0, 86 on day 7, 133 on day 14, 235 on day 21 and 388 on day 28.

#### Jewellery and crafting details

| Jewellery group | Confirmed examples from the game data |
| --- | --- |
| Caster | Amulet spell levels `GlobalSpellGemsLevel3` at Item Level 75, Amulet Cast Speed `CastSpeedJewellery6` at 66, Ring Cast Speed `CastSpeedJewellery5` at 60 |
| Critical hit | Amulet `CriticalStrikeChance6` at 72 and `CriticalMultiplier6` at 74 |
| Attack | Amulet `GlobalMeleeSkillGemLevel3` and `GlobalProjectileSkillGemLevel3` at Item Level 75. Ring `AddedPhysicalDamage9`, `AddedFireDamage9`, `AddedColdDamage9` and `AddedLightningDamage9` at 75 |
| Minion | Amulet minion levels `GlobalMinionSpellSkillGemLevel3` at 75 |
| Defence | Amulet Spirit `IncreasedSpirit5` at 54, Ring maximum Mana and Belt maximum Life |
| Breach | Ring spell levels `GlobalIncreaseSpellSkillGemLevel1` at 45 in the Genesis tree caster pool. The available data does not confirm which Rings can roll `AlloySpellLevelManaHybrid1` or a minion-level Ring modifier, so they do not get rules on that basis |

The simulator interprets `HasExplicitMod >=2` as a count of matching affix names. One actual
affix can satisfy overlapping names in the simulator. The compiler drops overlapping names,
including overlaps among selected names and on reroll bases. The modifier tier comes from
the game data, with two tiers admitted when a configured offensive tier requires Item Level
above 80. The count behavior is covered by a simulation fixture. It uses `Identified True` and the modifiers' Item Level.
Chase skill levels get `top`, and the combination of top skill levels and top Spirit on an
Amulet gets `wanted`. The Genesis pool evidence describes spawn eligibility under the Genesis tags. It
does not establish that those modifiers drop naturally. RePoE has no ordinary Amulet, Ring
or Belt spawn weight for the requested spell-only Critical Hit Chance or Attack Speed.
The shared selectors compile those only when the data supplies an eligible modifier.

Crafting candidates with their exact implicits appear in `craftingBases` on compile. Armour
keeps the strongest base for each defence mix and wanted implicit family, such as Movement
Speed, Spirit, life regeneration or resistances. Profiles can add implicit keywords, such as
Energy Shield recharge. Weapons use damage and distinct implicit families. Rings, Amulets
and Belts use their strongest implicits by family. Exceptional quality above 20% or sockets
above the ordinary class limit adds a tier. A matching profile preference adds a tier.
Item Level 82 can drop from Rare and Unique monsters in Area Level 80. The reroll rule excludes
Corrupted items and prefers Rare bases. Normal and Magic items need an upgrade to Rare before
Desecration. Whether desecrated modifiers follow the ordinary Item Level requirements is
unverified. The ordinary movement tiers are `MovementVelocity5` (30% at Item Level 65)
and `MovementVelocity6` (35% at 82). Orb of Chance candidates come from unrestricted Unique drops and approved
chase bases. The compiled report identifies the target and any known minimum drop level.

Campaign jewellery defaults
to Rare at on-the-way and Magic at quiet. The best available Flask and Charm bases by drop level
show at on-the-way. Reroll-base hides at Tier 16 apply only to Normal and Magic items.

The committed probe is `tests/test_loot_real_data.py`. The storm caster probe combines the
shipped modifier fixture with a trimmed, released exchange base catalogue from game data
0.5.5.10. It exercises every generated block, and generated samples and the two campaign
market probes have zero disagreements. Set `LOOT_PROBE_BASE` to an isolated copy of that filter when running the probe to repeat
the base-size measurement. Run pytest through Chaldea with a scratch HOME and TMPDIR.

#### Filter and search agreement

The compilers and `loot_policy_search.compare_policy` use the ordered
`loot_policy.policy_decision` rules. The harness checks the filter's verdict and display tier.
It checks the keep, salvage, sell, wanted, chance, crafting and reroll searches by verdict,
since ordinary cards do not encode a display tier. `loot_policy_schema.export_schemas()`
exposes the JSON Schemas used by validation. It reports
`decidedByBase` when the base filter's block took over. Every card is at most 250 characters.
Omit the plan name from `poe2 filter plan searches` to use the selected filter's profile.

The searches record no opinion when the English tooltip cannot reliably identify the base
defence, an affix, the base under a Magic name, a base-dependent worth rule or a custom
override. Missing tooltip data and unknown item classes are also explicit. Mapping compilation applies the tier-specific Waystone floors, tablet rarities, magic tiers
and Exceptional rules. The shipped mapping keep search continues to use its own catalogue.
Compiling reads no prices; a write compile can refresh the Unique catalogue.

## Vendor and stash search

```sh
poe2 vendor-regex --level 20
poe2 vendor-regex --level 20 --copy
```

Paste the entire output, including the quotes, into the in-game search box. The
same search is available through the `vendor_regex` MCP tool. The default
`sorceress-campaign` profile looks for what the campaign Sorceress buys from
vendors, and raises the movement speed minimum as you level:

| Character level | Movement speed |
| --- | ---: |
| 1–15 | 10% |
| 16–32 | 15% |
| 33–50 | 20% |
| 51+ | 25% |

Every band also looks for +levels to all spell skills, fire spell skills,
lightning spell skills and projectile skills, and for Stone and Thawing charms.
Life, resistances, attributes, Spirit and cast speed are left out on purpose:
highlighting them made the search too noisy. Pick them as vendor targets in the
companion instead (below). The search is one quoted term, so there is no item
class filter. The 250-character limit includes the quotes. The patterns use
English item text and are tested line by line with Python's case-insensitive
regex matching as an approximation of the game client.

The companion's Items view shows the current band and search. Its **Copy**
button writes to the desktop's Wayland clipboard and, when `xclip` is installed,
to the X clipboard used by the running game. The companion also copies
when you enter a town or hideout, when it starts with an active run, when a
run starts, when the character moves into a different band, and when you change
the vendor targets. It skips repeating the same automatic copy within three
seconds. In town without an active run it uses the last recorded character
level, or level 1 if there is no record. An active run with no recorded level
starts in the first band. Set `POE2AGENT_VENDOR_AUTO_COPY=0` in the companion
service environment to turn off automatic copying. The **Copy** button still
works.

### Vendor targets

**Targets** beside the vendor search opens a picker over the Items view: what
you are shopping for, such as wands and staves with levels to all spell skills,
boots with movement speed or an amulet with Spirit. Each target is one tap-sized
checkbox, grouped as All builds, Caster, Minion and Attack, with the item
classes it rolls on under its name. **Default**, **Caster**, **Minion** and
**Attack** replace the ticks with a starting set. **Caster** ticks movement
speed, levels to all, fire, cold and lightning spell skills, Spirit and the
charms. No starting set ticks elemental resistance, which rolls on nearly every
armour and jewellery piece, or cast speed, spell damage and maximum mana, which
also light up wands, staves and sceptres that have nothing else. Those stay in
the list to tick by hand. Every tap is saved at once, the search is rebuilt
and, with automatic copying on, copied again.

- **Per class.** The picks are saved per base class in `vendor-targets.json` in
  the data folder, so a Sorceress and a Mercenary keep their own lists. Until you
  change anything, a class uses the profile's search exactly as before; the
  profile's `targets` list says which ticks that search stands for.
- **Numbers from the band.** Movement speed, maximum life and elemental
  resistance targets take their minimums from the level band (`movement`,
  `life` and `res` in the profile's bands, or the catalogue's `thresholds`).
  The shipped bands ask for life 10, 30, 40 and 60 and each resistance at 6%,
  11%, 16% and 21%.
- **Not yet.** A target whose modifier cannot roll at your level yet (Spirit
  before 16, for example) stays ticked but grey, with the level it starts at,
  and is left out of the search until then.
- **Split, never cut.** When the picks need more than 250 characters they are
  split into several searches in priority order. The first is the one copied on
  entering town; the others are amber, still to do, with their own **Copy**
  buttons. The item check tries each of them.

The catalogue is `src/poe2agent/data/vendor_targets.yaml`. Each target has a
short pattern and the full wording it stands for, and
`tests/test_vendor_targets.py` proves them equal on every line an item of a
campaign vendor can show (rendered from the RePoE export in
`tests/fixtures/vendor_repoe.json.gz`, written by `scripts/vendor_fixture.py`).
The same test checks each target's item classes and first item level against
the RePoE spawn weights, so a label never promises less than the search finds.

The patterns are golfed: `scripts/vendor_golf.py` tries every piece of the
wording (with `^` or `$` where it starts or ends the line) and prints the
shortest one the proof accepts, such as `all spe` for levels to all spell
skills or `ll pr` for projectile skills. Pieces have at least four characters,
two on each side of a space, so they are unlikely to sit inside a rare item's
random name. Movement speed never rolls 100% on one line, so its minimum stops
at two digits (`vendor.MAXIMUMS`; the test checks the largest roll in the data).
Every starting set is one search at every band: 22–79 characters for Default
(the profile's own search is 68–77), 22–93 for Caster, 32–69 for Minion and
77–112 for Attack. Ticking every target still needs three searches.
The API is `GET /api/vendor-targets` (the picker) and `POST /api/vendor-targets`
with `{"picks": [...]}`, `{"preset": "caster"}` or `{"reset": true}`.
`POST /api/vendor-regex/copy` takes `{"card": n}` to copy the nth search.

### The Stash tab

The companion's **Stash** tab starts from the task, not the item slot. On the
left: **Check first** (the mapping keep search below, then valuable-as-is items: Breach and special bases, amulets
with +3 to all spell skills, wands and staves with top spell levels, tablet
jackpots), **Find crafting bases**, **Sort loot** (keep for the build template
and trash) and **Sell in bands**, then the item class and an optional base,
tablet type or spell element. On the right, the cards: each rule once with what
it accepts and skips and any fact not yet confirmed in game, then one row per
search with a large **Copy** button. A copy leaves a receipt on the row
("Copied 14:02 ✓") and the next search of the rule is highlighted; on the
gaming PC itself the browser's clipboard is written too. **Sell in bands**
lists today's study bands highest first, each with its list price, sample
size and how old the prices are. The header switches the league stage
(`stash.league_stage`). On a portrait iPad or a phone the picker folds into a
one-line crumb once a choice is made. **Custom search** opens the goal editor
described below, unchanged.

### Mapping keep search

Stash searches for mapping: they highlight every tablet with a reward
modifier worth keeping and every waystone with a top property, so you can
craft or reforge the rest. The first is the **Stash → Check first → While
mapping** card and the default goal copied on hideout entry while mapping. The
catalogue is `src/poe2agent/data/mapping_mods.yaml`, one entry per modifier or
waystone property, each with an `enabled` flag. `mapping_mods.py` packs the
enabled entries into searches of at most 250 characters, first fit in priority
order (waystone totals, then the tablet groups), so switching one off moves the
next ones up.

The searches have no item class term, so every pattern is proven against
every line a stash item can show, rendered from RePoE: a tablet pattern must
match a line of each modifier it names and no line of any other tablet or
waystone modifier, equipment, jewel, flask or relic modifier, base or affix
name, currency description or header line; a waystone total must match its
property line exactly from its minimum up, for every value from 0 to 999, and
no other line. Each entry also has one line it must find and one it must skip.
The patterns are golfed: `scripts/mapping_golf.py` prints the shortest piece
the proof accepts (at least four characters, two on each side of a space, so
it is unlikely to sit inside a rare item's random name), such as `vebl` for
Hiveblood or `of way` for waystone quantity. Waystone totals are a piece of
the property name, `.+` and the floor, and totals with the same floor share
one number pattern: `(em R.+|r R.+)([6-9]|\d\d)\d`.

On game 0.5.5 everything fits in one search of exactly 250 characters:

| Kept when the item shows |
| --- |
| Waystones: Item Rarity or Monster Rarity 60%+, Pack Size 30%+, Waystone Drop Chance 100%+ |
| Any tablet: increased Quantity of Waystones; additional random Modifiers |
| Breach: additional Rare Monsters when Stabilised; Hiveblood; Wombgift quantity or level |
| Ritual: extra, cheaper or free Favour rerolls; Sacrificed Monsters Tribute; Omens |
| Delirium: Simulacrum or Breach Splinters; Unique Bosses; Mirror Shards |
| Expedition: Verisium Remnants or Sentries; duplicated Runic Monsters; Logbook quantity (`logb`, which also lights up the Logbooks themselves) |
| Abyss: four additional Abysses; Rare Monsters or Desecrated Currency |
| Overseer: map boss quantity, rarity and waystones; Temple: Unique Monsters and Crystals; Rare Monsters on any tablet |

The CLI, Stash tab and hideout use the same account-wide settings from
`.loot-policy.json` beside the filter plans. Under `mapping.keep_search`,
set `entries` to a map of catalogue IDs to true or false and `floors` to
a map of waystone property IDs to minimum percentages. For example, turn
off `extra-modifiers` and `ritual-rerolls` to make room for an
`item-rarity` floor of 56% and a `pack-size` floor of 23%.

Set `exact_floors` to true to keep the requested thresholds across as many
search cards as needed. Otherwise the compiler tries the requested thresholds first.
If needed to fit one search, it tries rounding thresholds upward to a multiple of 10 or 100,
keeping higher-priority catalogue entries exact where possible. The search
notes list any changed thresholds. Each resulting card has at most 250
characters. The hideout shows a card switch when entries require a second
search.

The stash has no current map tier. Keep-search settings belong directly
under shared `mapping`. When every shared band has an absolute waystone
tier floor, the compiler can exclude tiers below the lowest floor across
those bands. It adds that guard only if the search still fits in one card.
The notes report an omitted guard and list any entries that overflow.
The consistency report records no opinion for waystones with missing tier
text or when the ground filter applies a tier restriction the stash search
cannot represent within its budget.

A stash search reads one line at a time: it cannot count modifiers, and it
cannot require Corrupted in the same OR as a tablet line. Corrupted waystones
with 8 modifiers are caught through Waystone Drop Chance, which every
modifier adds to: every 8-modifier waystone in a November 2026 trade sample
had 105% or more, against half of the 7-modifier ones and one in seven
6-modifier ones (strong waystones worth keeping anyway). The default floor of
100% uses a shorter pattern and still catches all of them. Revives Available
reads 0 from six modifiers up, so it cannot tell them apart.

```sh
poe2 search mapping-keep --json      # the keep card, with the second card in the notes
poe2 search mapping-keep --copy
```

### Mapping item searches

Open **Stash → Custom search** on the companion or use **Items** in a mapping hideout.
**Mapping · keep tablets and waystones** is selected by default; **Generic loot**
and the other goals stay one tap away. Choose a goal and tap **Copy to PC**,
then paste the entire string, including quotes, into the stash or vendor search.
On hideout entry after the tracker has seen a map or recorded a finished campaign, the companion copies the
selected goal with the current depth. The same automatic-copy setting applies.
A goal you selected earlier stays selected; the **While mapping** card offers
**Copy this one instead** to switch back to the mapping keep search.

**Top 2** is the default. Switch to **Top 1** to use the best available tier for
each roll. A custom goal can pin Top 1, 2 or 3. The companion remembers the global
depth, selected goal and named custom goals in `item-searches.json` under
`POE2AGENT_HOME`. Open **Custom goal** to select a class, optional base type,
and the item level to use when looking up rolls. **Require** checks the displayed
value against the minimum of the selected tiers, including stacked and catalysed
rolls above the natural maximum. **Exclude** rejects the displayed modifier at any
tier. The companion displays the last mapping goal and depth sent to the PC.

```sh
poe2 search --list
poe2 search boots --copy
poe2 search wand --json
poe2 search --class Wand --stat spell-levels --exclude flat-mana --depth 1
```

MCP exposes `list_search_goals` and `search_goal_regex`. Both interfaces use the
active RePoE data and work without opening Path of Building. The default item
level is 82. The limit is 250 characters across all quoted blocks. The preview
reports any required modifier left out to stay within the limit. Exclusions
are kept.

Generic loot uses one OR block across classes and rarities. It includes spell
level thresholds derived from wands, staves and amulets, plus local defences
and boot movement speed. When
different classes display the same wording and number, the game search may
highlight a lower tier on one class because the same roll is a higher tier on
another. Choose a class-specific goal when crafting for a particular item.
The patterns use ordinary English item lines. Identical displayed lines,
including implicits that use the same wording and number, are indistinguishable.

### Stash rules

`src/poe2agent/data/stash_rules.yaml` is the one place that says which mods are
desirable per item class, which items are valuable as they are (amulets with +3
to all spell skills, wands and staves with top spell levels, Breach and special
bases, tablet jackpots), which build templates exist for "keep for my build",
and the bulk keep, run and jackpot presets below. It names mod families, not
tiers: tiers, rolls and affix names come from the RePoE export
(`stash_rules.top_tiers`), so a game patch updates every rule, and affix names
are always scoped by item class ("of the Sorcerer" is the top amulet tier but
the second wand tier).

The `stash.league_stage` setting (`early` or `late`) sets how strict the rules
are. Nothing switches it for you:

| | Early | Late |
| --- | --- | --- |
| A good mod | top two tiers | top tier |
| Crafting pair (prefix + suffix) | top three tiers each | top two tiers each |
| Wands | +3 all spells, +4 one element | +4 all spells, +5 one element |
| Staves | +4 all spells, +5 one element | +6 all spells, +7 one element |
| Crafting base item level | the top tier of the class's first desirable mod | the highest top-tier level of its desirable mods |
| One-tier mods (tablets, many jewel mods) | any roll | the upper half of the range |

Breach items (Wombgift hatches) can also roll the Genesis Tree pools, such as
Runic spell damage on rings and +2 minion skill levels on belts; rules for a
Breach or special base include them. What could not be confirmed from game data
is listed under `unverified` in the file and shown next to the rules that
depend on it: whether the other special ring, amulet and belt bases come from
Breach, whether Breach drops arrive identified, whether every Wombgift item can
roll the Genesis pools, what corrupted tablets can roll, and what a "T15
tablet" is (taken as item level 80 or higher).

### Stash search cards

`search_plan.py` compiles the stash rules into cards: one search of at most 250
characters each, with a title, what it accepts and skips in plain words, and the
open questions it depends on. When a rule does not fit one search it is split,
never cut: the alternatives are packed into "Search 1 of N" cards that share the
same scope and exclusions, the most wanted mods first. Exclusions are never
split or loosened, so a trash search whose good mods do not fit one search is
reported as unavailable (use the keep searches; what they leave unhighlighted
is the trash). Waystone and tablet keep searches still come from the bulk keep
search below.

```sh
poe2 stash check                                # valuable as is: run these first
poe2 stash plan ring --intent craft             # crafting bases
poe2 stash plan staff --intent sell --stage late
poe2 stash plan ring --intent craft --variant "Breach Ring" --copy 1
poe2 stash plan tablet --intent craft --variant Breach
poe2 stash plan amulet --intent keep --build caster-lightning-ci
poe2 stash bands rings                          # sell bands from today's saved studies
poe2 stash stage late                           # set stash.league_stage
```

Sell bands read the saved trade studies only (no market requests). The lowest
band lists at about 0.5 divine, written as a whole number of exalted orbs at the
study's exchange rate; cheaper tiers are not banded. Jackpots and probes too
thin to band are listed to price individually. Each band shows how fresh its
study is: fresh under 6 hours, aging under 24, stale after.

The companion serves the same cards: `GET /api/stash/flows` (classes, variants,
tasks, stage, build and the check-first cards), `POST /api/stash/plan`
`{itemClass, intent, variant?, element?, stage?}`, `GET /api/stash/bands?class=`,
`POST /api/stash/stage {stage}` and `POST /api/stash/copy {source, card, ...}`,
which recompiles the card on the server, copies it and keeps a receipt that the
cards show until their search changes. MCP exposes `stash_search` and
`stash_bands`; `search_goal_regex` and `sell_tiers` stay for saved custom goals
and the raw study tiers.

### Bulk keep and sell searches

Keep goals cover T1, T7, T11, corrupted T15 and T16 waystones, eight tablet
types, jewels, rare rings and rare amulets. Tablet goals include mechanic and
shared-mod options. Jewellery goals include caster, defence and resistance
options, with separate Breach and Refined Breach ring bases. The all-rings goal
includes both Breach bases.

```sh
poe2 search keep-waystones-15 --penalty exposure --copy
poe2 search keep-jewels-sapphire --json
poe2 search learn-item
poe2 trade targets --enable t16 --disable t1 --disable t7
poe2 trade study waystones --tier t15 --plan
poe2 trade study waystones --tier t15
poe2 trade sell-tiers waystones --tier t15 --history
poe2 trade refresh --plan
```

Copy a waystone or tablet in the game and run `learn-item` to see which
clipboard fragments match. For waystones, the helper records observed property
labels so the companion can mark them as verified. The default Stormweaver
search skips Smothering and five pure Abyss penalties. Exposure, Fatigue,
Hexwarding, Drought, Ignited Ground and Prism (monster elemental resistance)
can be added independently.

The **Run · good and safe waystones** goal picks maps to run rather than to
sell. It highlights identified waystones of any tier that have at least one
good total and none of the mods that hurt an elemental caster: Prism,
Penetrating, Exposure, Smothering, Mana Siphoning Ground and the pure Abyss
penalties. Chaos damage mods are allowed. Top 1 uses
higher summed waystone cutoffs and higher tablet or jewel rolls. Jewel and
jewellery keep strings highlight any of the shown strong rolls. The search
preview identifies thresholds omitted to fit the game's 250-character limit.

In companion **Stash → Custom search → Sell**, choose a kind and tap **Queue study**
on the target you want priced. The companion works through the queue one
target at a time, even with the tablet closed. The estimated time includes
studies ahead of yours and uses the current trade search spacing. Some
studies take more than an hour. Move waiting targets to the front or
remove them from the queue. A paused study resumes from its checkpoints
when the trade limiter allows requests again.

Completed targets show when their filters were prepared. Tap **Refresh**
when a study is more than 24 hours old to queue a new one. Studies start
only on request, and saved filters remain available while a refresh runs.

```sh
poe2 trade queue add tablets-breach
poe2 trade queue add rings-all
poe2 trade queue list
poe2 trade queue remove rings-all
```

**Study settings** contains the bulk ceiling and the manual whole-kind
study. Existing target preferences still apply to manual CLI and MCP
studies. They never populate the queue. A study permits at most 400 planned
searches per kind.
`poe2 trade study --budget N` sets a lower search limit.
`poe2 trade refresh --budget N` caps combined search and fetch calls across
enabled kinds. The plan allows one search and one fetch per probe, plus up
to three count-only searches for each potential bulk tier.
`--ttl-hours` controls cache lifetime (default 24 hours).
The official league list selects the current softcore challenge league.
Sell and `poe2 trade sell-tiers` use the cached current league. If the
league catalog is unavailable, they use the newest saved study's league.
Pass `--league` to study or read a different league. Resumes and turnover
comparisons are scoped to one league.

The study searches instant-buyout listings indexed in the last three days.
From up to ten fetched listings, it starts at the lowest ask with at least
three listings within 10% of that price. If there is no such cluster, it
takes the median of the cheapest five. When at least three listings are five
minutes old, younger listings below the older listings' going price are
excluded. Requests use at most a third of each announced rate-limit window
and are spaced at least two seconds apart. Searches are spaced at least 30
seconds apart, because the site also enforces search limits it does not
announce. Every HTTP 429 doubles that spacing (up to eight times), and the
spacing halves again after each six hours without one.

Bulk tiers require at least 20 matching listings and a going price of at most
10 divine. Set **Bulk ceiling (div)** in Sell or pass `--bulk-ceiling` to set a
different maximum. Check sparse or expensive matches under **Price individually**
before using broader stash searches. Process bulk tiers top-down and move the
highlighted items before copying the next tier.

Copy **Check individually** searches first. They work without a study and
show a price hint when a fetched listing matches. The tablet searches require
three mechanic-specific reward mods. The waystone search highlights any
property in the highest configured bracket. The separate reward families
compete for affix slots, so all their highest brackets cannot fit on one
waystone.

The second pass counts buyouts at or below 1×, 1.25×, and 1.5× the going
price for the market floor and each bulk tier. It converts each cap to
exalted-orb equivalents so it can count mixed-currency asks in one search.
Use the highest band under the bulk ceiling with at most 10% of the probe's
total listings at or below that price. When all eligible bands are more
crowded, use the going price.

Depth is the search's listing count. Fresh is the number of fetched listings
younger than five minutes. Turnover per day estimates how many previously
sampled listings left the same search, including sales, delistings, and
listings that aged out or moved beyond the returned results. It needs two
observations from different times. A merged tier shows the metrics from the
probe that set its price. When turnover is positive, the time-to-sell
estimate divides the share of listings priced at or below the chosen band by
daily turnover. It assumes similar turnover across the search and is a rough
estimate. Loss per item is the average positive gap between
sampled asks and that price. Prices use poe.ninja exchange rates and studies
save the samples locally.

### Item check

Hover an item in the game, press Ctrl+C, and tap **Check copied item** in the
companion's Items view. The companion reads the game's clipboard with `xclip`
only at that moment. It never reads the clipboard on a timer or on log events,
and it sends nothing to the game.

The answer has four parts. The first is the parsed item: its class, rarity,
item level and modifiers, plus the lines Path of Building cannot parse. The
second lists which companion searches the item lights up: the selected stash
keep search, the saved guided and custom goals, the saved sell tiers and
jackpots, and the vendor search for the current level band. Each search is
evaluated as the game reads it. Quoted terms must all match, each on some line
and ignoring case, and a term that starts with `!` must match no line. A rolled
value copied with its range, such as `27(21-28)%`, is also tried without the
range. The third part is the change to the saved build (`poe2 load`) when the
item is equipped in its natural slot: DPS, EHP, life, energy shield and
resistances. Without a saved build this part is skipped with a note. The last
part is a one-line verdict. **Equip** means DPS or EHP rises by at least 5%
while the other falls by no more than 3%. **Keep** means a keep search, saved
goal or sell tier matches. **Sell** covers everything else.

Path of Building runs in the companion process on a worker thread. It starts on
the first check and is reused, and it reloads the saved build when the file
changes. It never saves the build. Starting PoB and loading a build can take
longer than the 45-second limit on the first check. In that case the answer
carries a note instead of the build change, and the next tap is fast. For
testing, or when `xclip` fails, POST `{"text": "..."}` with the item text to
`/api/item-check`. The route accepts JSON only and up to 20,000 characters.

## Economy coach

`poe2 prices` shows today's poe.ninja exchange prices. `poe2 economy` looks at how those prices
moved over a whole league and turns that into advice on where to store wealth and when to sell,
use or hold crafting materials.

```sh
poe2 economy archive                      # archived leagues, days and items
poe2 economy archive refresh              # full daily history of the current league (~400 requests)
poe2 economy outlook                      # Divine-to-Exalted rate and every category's curve
poe2 economy outlook --category Essences
poe2 economy outlook --item "Hinekora's Lock"
poe2 economy advice --day 2 --holdings '{"Exalted Orb": 300, "Essence of Horror": 5}'
poe2 economy advice                       # today's league day in the current league
poe2 economy portfolio --holdings '{"Exalted Orb": 3000, "Divine Orb": 40}' --spend 500
poe2 economy cycles --by hour             # strongest hour-of-day cycles in the market
poe2 economy cycles --item "Omen of Whittling" --by weekday
```

poe.ninja only keeps the current league, so the tool keeps its own archive: one file per league
under `<home>/economy/archive/`, with each item's value in Divine Orbs and traded volume per day,
and the Divine-to-Exalted rate per day. `archive refresh` fetches every item's full history one
request at a time with a pause in between; every price lookup (such as `poe2 prices`)
also adds a daily point, and `archive snapshot` does so on purpose, so a league is archived even
if it ends before a refresh. A raw history dump named `*-history.json` in `<home>/economy/` is
imported on first use and kept.

Every point is placed on a league day (day 0 is launch day) and smoothed with a three-day
median. An item's curve is its value relative to day 3, in Divine Orbs and in Exalted Orbs; a
category's curve is the median over its items. Items are classed by their Divine curve:

- store-of-value: the Divine Orb;
- hold: 1.5x or more at the end of the league, peaking on day 30 or later;
- sell-fast: 0.6x or less by day 14 and still under 0.8x at the end;
- dip-recover: 0.6x or less by day 14 but back to 0.8x or more at the end;
- slow-fade: 0.6x or less by day 30 or at the end, without the fast fall;
- stable: everything else.

Advice for a league day looks forward from that day: sell what is expected to lose a quarter of
its value within 14 days and not recover, hold what is expected to end at 1.5x or more, convert
Exalted Orbs to Divine Orbs while the Divine Orb is still gaining on them, and for each group of
crafting materials (essences, omens, catalysts, desecration and sanctification materials,
distilled emotions) whether to use or sell them now, use them now and buy later during a dip,
hold them, or use them as needed. Each line carries the curve numbers it rests on and a
confidence. Items worth under one Exalted Orb are left out, and thinly traded items are listed
after liquid ones.

**Portfolio** (`economy portfolio`, MCP `economy_portfolio`) says how to split wealth on a league
day, for rebalancing at the start and end of a play day and before a crafting session:

- **Exalted Orbs**: keep what the planned spending (`--spend`, in Exalted Orbs) needs over the
  horizon (`--horizon`, default 7 days), with 20% to spare. Early in a league the Exalted Orb
  loses value against the Divine Orb, so the rest is better stored elsewhere.
- **Goods**: up to six items that reached 1.15x or more of their Divine value over the horizon in
  the archived leagues and traded at least 1 Divine Orb a day. Each gets a share of the remaining
  wealth in proportion to its gain, at most 20% each and 60% in all, and never more than a
  quarter of its median daily traded value. Goods whose one unit costs more than their share are
  listed as skipped. `--categories` limits them, for example to `Currency,Ritual,Abyss`.
- **Divine Orbs**: the rest.

With `--holdings` the shares become counts and trades. Held items that kept 95% or more of their
value over the horizon are kept as they are; the others are sold. Unit values come from the
current league's archived prices when known. `buyLater` lists goods that fell to 80% or less within
14 days and recovered by the league's end, with the day they were cheapest.

**Cycles** (`economy cycles`, MCP `economy_cycles`) finds the UTC hour of the day (`--by hour`,
from the hourly store, current league only, at least 3 days) or the weekday (`--by weekday`, from
the daily archive of every league, after each league's first 14 days) when an item was cheapest
and dearest. Each reading is compared with the mean of the readings within 12 hours (hours) or 3
days (weekdays) either side, so the league's own trend drops out. A cycle is reported when the
swing between the cheapest and dearest slot exceeds three times its standard error. Without
`--item`, it scans every item that trades at least 20 Divine Orbs a day, and the Divine-to-Exalted
rate. Small swings are eaten by trading costs.

**Arbitrage** (`economy arbitrage [spot|temporal|exchange]`, MCP `economy_arbitrage`) looks for trades that
poe.ninja's averages say should pay. Both kinds take `--min-spread` (default 0.15, that is 15%)
and `--league`, and print JSON. Spot also takes `--min-loop-gain` (default 0.05) and
`--min-volume-exalted` (default 150: every leg must trade 150 Exalted Orbs' worth a day, converted
to Divine Orbs at the scan's own rate, so the bar stays low on a league's first days, when a Divine
Orb is worth 47 Exalted Orbs rather than 400). `--min-volume` sets a fixed minimum in Divine Orbs a
day instead; for temporal it is the liquidity bar (default 20).

```sh
poe2 economy arbitrage                    # spot routes in the current league
poe2 economy arbitrage temporal           # hourly moves, momentum and seasonal picks
poe2 economy arbitrage exchange           # Exalted-Chaos three-way trades and orbs worth breaking down
poe2 economy arbitrage --min-spread 0.25 --max-items 30
```

The exchange kind looks for trades that come from the exchange's whole-number ratios. The Chaos Orb
is worth far more than the Exalted Orb, so a cheap item's price in Chaos sits on a coarse grid of
small ratios while its price in Exalted can be almost exact. When the two disagree, buying the item
with one currency, selling it for the other and converting back pays. The result lists the trades
that beat a 2% allowance for the gold fee, ranked by that edge times the thinner side's daily
volume; a watch list of busy items whose Chaos price sits within 3% of a small ratio but that do not
pay now; and the Greater and Perfect orbs that cost less than the three orbs of the tier below they
break into. The companion shows the same lists, from its hourly scan, on the Exchange page
(`/exchange`, linked from the Desk).

- **Spot** compares an item's price in Divine, Exalted and Chaos Orbs (poe.ninja's per-pair
  rates) with the market's own exchange rate. Buying the item with one currency and selling it for
  another returns `rate_B / rate_A` of the second currency per unit of the first; the spread is that
  over the direct rate, minus one. The base currencies' own pairs give the Divine, Exalted and Chaos
  loop the same way. Every leg must trade at least the minimum volume, because thin pairs show
  capped fake rates (2000 Exalted Orbs on under one Divine Orb of volume), and a route or loop
  gaining over 300% goes to `suspect` instead of the main lists: almost always a thin or mispriced
  pair (the companion shows only how many). The scan reads every
  category's overview, keeps the `--max-items` (default 60) most traded items and fetches their
  details one at a time, a second apart, from the hour-long cache when it can. Each route has its
  two rates, the market rate, the spread, both leg volumes, `drift` (the start currency's change
  against the Divine Orb over 24 hours, from the hourly store or else poe.ninja's daily history),
  `withInflation` (that currency lost more than 10%) and `seenBefore` (the previous stored scan had
  the route too). Replayed over the first week of Forbidden Rites, most routes ran from the
  inflating Exalted or Chaos Orb into a stronger currency: an item's price in a falling currency
  trails the market, so such a route starts in stale listings. Act fast and check the order book;
  early in a league those listings are the opportunity, so the flag does not demote anything.
  Routes are sorted by spread. A route seen in two scans in a row is more likely real.
- **Loops** (part of spot) are round trips that start and end in Exalted Orbs: Exalted -> item ->
  Divine (or Chaos) -> Exalted, or Exalted -> Divine (or Chaos) -> item -> Exalted, gaining at least
  `--min-loop-gain`. Each has the Exalted Orbs paid and got back per item, `profitExalted`, the
  gain, the items the thinner leg trades a day (its Divine volume over the item's Divine value) and
  `exaltedPerDay`: profit per item times a rough capacity of a quarter of those items, at most 50 a
  day. The capacity is a guess; the order book decides. On the first day of Forbidden Rites (47
  Exalted per Divine), Exalted -> Omen of Light -> Divine -> Exalted made about 33 Exalted Orbs per
  omen bought for 35, and Greater Jeweller's Orbs about 16 per orb bought for 11. Loops are sorted
  by `exaltedPerDay`.
- **Temporal** reads the hourly store over the last 3 days (at least 48 hourly readings per item,
  otherwise it says why there is nothing): each liquid item's typical three-hour move (the 90th
  percentile of the change between a reading and the one three hours later), its hour-of-day cycle
  (as in Cycles: cheapest and dearest UTC hour and the swing) and its current value against its
  24-hour median. Items whose move or swing reaches the minimum are listed, and the Chaos Orb's
  price in Exalted Orbs always gets a line of its own. The value against the median is information
  only: buying items below their recent median lost money in the first week of Forbidden Rites
  (median -3.7% a trade, 44% wins).
- **Momentum** (part of temporal): items whose Divine value rose 15% or more over the last 48 hours,
  liquid at both ends, from the hourly store or, while that is short, the league's daily archive,
  each with its `leagueDay` and `weekOne` (league day 7 or earlier). Held three days, such items
  returned a median +38% (90% wins) on days 2 to 7 of Forbidden Rites, and about nothing from day 8.
- **Seasonal** (part of temporal): items that gained 30% or more against the Divine Orb from
  today's league day to three days later in every archived league with data for them, with each
  league's gain. Picks made this way from Runes of Aldur gained a median +77% to +141% over the same
  days of Forbidden Rites, against +6% to +87% for all liquid items. Two leagues are a small sample.

These are leads, not trades: poe.ninja publishes averages, not a live order book. The in-game
exchange charges a gold fee per trade, and its order book decides whether a spread can be filled,
so check it in game first. While the companion runs, the same scan runs in the background after
each hourly snapshot (setting `economy.arbitrage_scan`, default `true`; one scan per snapshot,
never two at once), and the hideout's Trade panel and the town view show its top lines: on league
days 0 to 7 the loops first ("+33 ex per Omen of Light, ~9/day"), then momentum, seasonal picks,
the spot routes that are not already a listed loop (a dot for `seenBefore`) and hourly moves;
later in a league the loops follow the spot routes. A fine line counts the suspect spreads left out. The last result is kept in `<home>/economy/arbitrage.json`, so
a restart shows it with its age; a failed scan keeps the previous one.

**Crafting log** (`economy craftlog`, MCP `craft_log`) records each craft attempt and what became
of it, in `<home>/economy/crafting.db`. Amounts are Exalted Orbs (`40` or `40ex`) or Divine Orbs
(`3div`), and the Divine-to-Exalted rate of the moment is stored with each, taken from the hourly
store unless `--rate` gives it. The actions are:

- `add`: a recipe name (`--recipe "dagger flat"`), the cost of one attempt, the outcome (`miss`,
  `hit` or `great`), `--count` for several alike, and optionally `--price` to list at once and
  `--minutes` per attempt.
- `list --id N --price P`: list an item, or reprice it. The wait restarts at the new price.
- `sell --id N`: the item sold, at its listed price unless `--price` says otherwise.
- `show`: the newest entries; `--unsold` shows only those still waiting.
- `delete --id N`: remove an entry.
- `report`: the figures below, per recipe or for one `--recipe`.

The report works in Divine Orbs:

- **Profit per attempt**: each outcome's share times its usual price (the median of its sales, or
  of its listings before any sell), minus the mean cost. A miss that sells near its cost is close to
  break-even, so most of the profit comes from the hits.
- **Pace**: attempts per hour, from the minutes entered or the median gap between attempts within
  a session (20 an hour until the log shows one; `--pace` overrides it).
- **Hold model**: how long a listing waits at a markup (list price over the outcome's usual price).
  The log's sales fit it once there are six at different markups. Until then it assumes 6 hours at
  the usual price, doubling for each 15% of markup.
- **Day markup**: the markup with the most profit per hour that keeps at least 5% profit per
  attempt and sells within 4 hours, the length of a crafting session. With `--wealth`, the
  currency in unsold listings limits how many attempts can be paid for (attempts per hour at most
  wealth over cost times hold hours). When that limit applies, a lower price that sells faster
  earns more, and `capitalBound` says so.
- **Night markup**: the highest markup that still sells within the hours of sleep (`--sleep`,
  default 8), for listings left overnight, when nothing is crafted anyway.
- **Stale listings**: unsold items that have waited more than twice their expected hold, with a
  price to relist them at.
- **Projection**, with `--wealth`: wealth on league days 7, 14, 21 and 30 at `--hours` of crafting
  a day (default 7), starting from `--day` (default today in the current league), against the
  archived Mirror of Kalandra price on each day, and the first day wealth reaches it. It assumes the
  same recipe and prices every day and that every item sells.

With fewer than 20 attempts a recipe's figures are marked `rough`.

The first archived league is Runes of Aldur (2026-05-30). With one league the confidence is
always low: it shows a shape, not a rule. Patch 1.0 (2026-12-11) starts the first free-to-play
league; many more players will likely make farmable items lose value faster and chase items rise
faster than this archive shows.

### Hourly price store

poe.ninja recomputes its exchange overviews about once an hour but keeps only daily history, so
the daily archive above cannot show what moved today. While the companion runs, it also stores
every hourly overview in `<home>/economy/hourly.db` (SQLite), which the Trade panel's economy
pulse reads. Only a category whose prices changed is stored again, and the store keeps the current
league only: after a scheduled snapshot of the default league, rows of every other league are
deleted. `snapshots run --league NAME` stores that league and deletes nothing.

```sh
poe2 economy snapshots                    # rows, first and last fetch, file size and bytes per day
poe2 economy snapshots run                # one snapshot now
poe2 economy snapshots backfill           # daily archive points into the store (safe to repeat)
poe2 economy snapshots backfill --refresh # fetch full daily history first (~400 paced requests)
poe2 economy snapshots pulse              # the five pulse rows as JSON
poe2 economy snapshots export --name "Divine Orb" --resolution hourly --out divine.csv
```

- **What is stored.** One row per item per snapshot: fetch time, the time poe.ninja's CDN built
  the response (from its `Date` and `Age` headers), league, category, item id and name, value in
  Exalted Orbs, the Divine-to-Exalted rate at that fetch, traded volume (in Divine Orbs) and the
  resolution, `hourly` or `daily`. The Divine Orb has its own row worth the rate. All thirteen
  exchange categories are kept: Currency, Fragments, Runes, Essences, Ritual, SoulCores, Idols,
  Abyss, Delirium, Breach, Expedition, UncutGems and LineageSupportGems.
- **Cadence.** A snapshot runs a few minutes after each hour (5 minutes plus up to 4 minutes of
  random jitter), and never within 50 minutes of the previous one. After a start it runs within
  two minutes if the last stored fetch is over an hour old.
- **Politeness.** One request per category per snapshot (13 an hour), one at a time with a
  second between them, conditional on the last response's ETag and sent with the tool's
  User-Agent. A category whose content has not changed is not stored again; a check row records
  that its values still held. After a failure the next try waits 5, 10, 20 and 40 minutes, then an
  hour; a 429 waits at least 15 minutes, or longer when `Retry-After` asks for it.
- **Backfill** copies the daily archive (see above) into the same table as `daily` rows dated at
  midnight UTC, so the pulse has a value from 24 hours ago before a day of hourly data exists.
- **Filters.** Snapshots do not touch item filters: filter levels come from the base filter's
  NeverSink tiers, not from prices. The active filter is marked stale when its profile, shared
  settings or game data changed since it was compiled.
- **Setting.** `economy.hourly_snapshots` (default `true`) turns the companion's snapshots on or
  off, and takes effect without a restart. The companion itself is opt-in, the load is about one
  page view an hour, and a missed hour cannot be fetched later, so it is on by default.
  `snapshots run` and `backfill` work regardless of the setting.

The **economy pulse** has five rows, each with its current value, change against the value about
24 hours earlier, and a 24-point hourly sparkline:

- **Mirror · Lock**: the Mirror of Kalandra and Hinekora's Lock in Divine Orbs.
- **Divine**: Exalted Orbs per Divine Orb.
- **Fracturing**: the Fracturing Orb in Divine Orbs.
- **Omens**: the median and mean price of every `Omen of ...` in poe.ninja's Ritual category, in
  Exalted and Divine Orbs, with the three biggest rises and falls over 24 hours.
- **Desecration**: the same index over the Abyss category (the desecration bones and the Abyssal
  Gazes).

An item or category without stored data shows `no data`. Between challenge leagues, when
poe.ninja indexes none, the hourly snapshots store Standard (which poe.ninja still prices) and
prune nothing, so the pulse shows Standard. When no row has a current value at all, the pulse is
the one at the store's last fetch, marked `stale`, and the hideout shows "Last prices:" with that
league and time.

## Campaign companion

`poe2 companion` serves a page for a tablet next to the monitor. It follows the game's log file
(`Client.txt`) and shows, for the zone you are in: what to do there as numbered steps, the act's
permanent upgrades (see below), your level against the zone's level, and timers for the zone, the
act and the run. A rough orientation sketch of the zone opens in place of the upgrades with the
Layout button; the page remembers that choice on the device.

```sh
poe2 companion                  # listens on port 8099 on all interfaces
```

Open `http://<this computer>:8099/` on the tablet and add it to the home screen to run it full
screen. `POE2AGENT_CLIENT_LOG` overrides the log location (default: the Steam install on Linux).
Both play screens reconnect when the stream goes quiet. If the log shows three loading screens
without a readable zone entry, the tablet, glasses, service journal and `poe2 doctor` report that
zones are not being read. A later zone entry clears that warning.

### Running under systemd

Use `Restart=on-failure` and `RestartSec=5s` in `[Service]`, with `StartLimitIntervalSec=0` in
`[Unit]` so a port that is still in use or a temporarily unreadable settings or content file
can recover after repeated failures. Check the journal for the startup error. When the game
log is missing, the service waits and rechecks its location while the page stays available.

On the measured Linux service, process RSS peaked at 82 MiB after startup backfills, 88 MiB
after loading game data and 171 MiB during a filter compile. The unit's memory peak was
515 MiB including file cache. The workload completed with `MemoryMax=768M`. Use at least that
much if setting a cap. Larger game data or filter profiles may need more headroom.

The service keeps up to five daily and five pre-change SQLite snapshots in
`companion.db.backups` in the data directory. It takes a snapshot before a pending schema or
history change, once per change version, and for each UTC day it runs. If SQLite finds a damaged database during startup, the service leaves
it and its sidecar files under a `companion.db.corrupt-*` name. It tries the newest readable
snapshot first and otherwise rebuilds from the available log. The journal and Desk show what
happened.

Runs are timed from the log. A run starts when a character enters The Riverbank with no run
active, or by hand from the page, and ends when that character first enters an endgame map (a run at
level 40 or more that has left Act I). A map entered during an earlier run is another character's: the
run pauses, the page shows the map, its time and deaths go to the endgame's history, and the next
campaign zone takes the run up again.
Walking back onto The Riverbank does not end a run by itself: the run is marked uncertain until
the next level-up shows whether a new character (level 2 or 3, or a level reset) is playing. A run
started by hand in the middle of the campaign begins in the zone you are in and is marked partial.

Time counts while the log moves. A minute after its last line (`QUIET_SECONDS` in `tracker.py`) the live
clocks wait; the next line gives them the time in between, so they never go back. A silence of ten
minutes or more (`SILENCE_SECONDS`) is an unknown gap: the game may have been closed or left idle, the
log cannot tell which, so beyond that minute it is not counted, and the report lists it as uncertain.
Chat keeps the log moving while nobody plays, so two things stop the clocks whatever the log does: the
game's own AFK flag, until it goes off or a zone is entered, and the game starting again, until a zone is
entered. Visits already recorded keep their times: a database from before this rule can hold a visit hours
too long, and maps entered during a run then were not recorded. After a run, the report lists where the time went per act (zones, towns and their
total, the same figure as the live act clock), per zone against one baseline run, re-entries,
town trips, deaths and loading screens (which happen inside zone time, not on top of it). The sum
of best is listed apart: the fastest time per zone over all runs, which no single run played. Runs
are kept in `companion.db` under the poe2-agent home.

A gamepad left alone for 90 seconds (`AFK_IDLE_SECONDS` in `tracker.py`) also shows as AFK, but that time
still counts in the zone, act and run timers, since you may have gone over to the keyboard; the page
shows it as a small figure under each timer ("AFK 3:40") and the Run view lists it per act. The controller is read from the `/dev/input/event*` devices your user can already read,
and only the time of the last input is kept, never which button.

Under the timers an act strip shows the act's zones in route order against one baseline run: the
fastest other run that finished this act, a full run before a partial practice run (its id is
`run.baselineRun` in the state; the zone figures and the act best come from the same run). An act is
finished when the log shows its boss beaten or the run playing on in a later act; a run given up in the
act, and time in hideouts, trials and maps, is never a baseline. Every
zone is one segment of the same width with no text in it, except the current zone, which is framed
in white, carries its name and fills as you play (red past its best time). Finished zones are a
neutral grey with a thin racing-colour edge along the bottom; zones ahead are dim. A zone with a
permanent upgrade carries the reward's icon, small (passive points, resistances, Spirit, life, mana,
charm slot, ascendancy and so on): amber while it is still to do, here or ahead, green once
collected and red once passed by (`ups` on each of `actDots`, from `views.zone_upgrades`). Each
finished zone's time and delta are in its tooltip; the line under the strip writes out only the
last finished zone's delta and the current zone's live one. The big "vs best" figure is the live
delta: the gap when you entered the zone, growing once the zone takes longer than the baseline's.
Without a finished earlier run the strip has no colour edges.

The Run view shows the run being played (else the last finished one) around its timing. The
headline is two lines, "Now · 3:00:07 · 7:53 ahead now" and "Finish · 4:32:42 · at your pace · if the
rest is 20% slower: +11:16", with the times in white. Only where the run is now is coloured; the
finish is the one at this run's own pace, and the padded projection follows it in grey with its
assumption in words, so the screen has one ahead or behind figure. Rows with nothing in them (no loading
time logged) are left out. Stopping the run sits apart from starting one and takes a press and hold. Under it, by act: the act's time and
its delta against that act's baseline run (for the act being played, the time gained or lost over
its finished zones so far), the baseline and the best possible act (the zone records added up), and
the act's strip with its upgrade icons; a tap on an act shows its zones in the split table next to
it (time, delta in racing colours, PB for a zone faster than every other run) with its three
slowest zones against the baseline. The predicted finish of the act and the run (the baseline's
remaining zones made 20% worse, and at this run's own pace) says which later acts no run finished
and were counted with the sum of best (`fallbackActs`). Upgrades collected, missed and still to do
and deaths take one line per act. The report's figures are `pace`, and per act `baseline`, `delta`,
`bestPossible`, `finished`, `upgrades` and `deaths`, with `record` and `ups` per zone.

The zone notes live in `src/poe2agent/companion/content/act*.yaml`, keyed by the zone ids the log
uses (for example `G1_2`). They are written for this project from public guides, which each zone
lists as sources, and are approximate: campaign zones are generated from a seed each time, so the
sketches show the usual pattern, not the exact map. Each act file records the patch it was
written for (`patch`, `contentRevision`), and every run stores that revision. Loading refuses a
key written twice or a zone id claimed twice. Steps that lead into another zone complete by
themselves when you enter that zone after entering this one; any step can be tapped done or not
done, and that mark wins over the log.

What nothing later needs is listed, with what you lose by leaving it out: the side bosses with verdict `skip`
(`lose` replaces the words made from the reward) and the act file's `canSkip` (`what`, `zone`, `lose`). The exit
card names those that are here or start here ("Can skip · Mud Burrow W"), and the Run view lists them for the
picked act with what each costs. An `optional` step never
leads, and its way in is not one to find.

A step says what else in the log shows it done in `doneWhen`: `{boss: name}` (the line that proves the
boss beaten, from `actBoss`, a side boss's `defeat` or the act's `defeats`), `{upgrade: name}` (the
reward was announced) or `{zone: id}` (you went straight from this zone to that one, such as a portal to
town to talk to somebody). `after` on such a step lists what has to come first, in order, where the zone's
own steps do not say it (the Runic Seals: The Rust King, then Renly in town). `opens` names a zone nobody
gets to without the step, so being there shows it done whatever lines the log is missing. A step the log has shown done
stays done. Finishing one finishes the story steps that lead to it. A boss whose last words
nobody has noted is only heard, and counts as beaten once you go on as after a win.

The state's `goal` (`views.zone_goal`) is the one instruction for a visit to a zone: the next of those
steps, a boss, a way out, or an item to kill for until the zone's boss is met. An item to take for a
permanent reward (`pickup` on a chain's link: Una's lute, the Fallen Dekhara's letter) leads before the way out, with the way out beside
it, although the log only confirms it when it is handed in. Advice to farm here comes
before it (`views.lead`). The glasses, the tablet's takeover on entering a zone and its zone card all show
these words, and the step list marks the goal's step as the current one. The other steps ("Follow a wall toward the far side", "Take
the waypoint") are hints: they stay in the list and never lead, because the log cannot tick them off. A
zone with nothing to confirm shows its `objective`, and one with everything done the next zone. `goal.note`
is one thing to know beside it: what comes next when the log has no word for the end of this one ("Then:
kill Kabala, Constrictor Queen"), an item that may still be missing, or a quest item to pick up here.

A zone nobody has written notes for (a later patch's, or a league's) shows its name from the loading
screen, its level against yours and the clocks, and counts in the run like any other. `areas.place` alone
decides what an area id is (campaign, town, hideout, map, expedition, trial, hub or other) and which act it
belongs to: `G5_*` is Act V, and an id of an unknown kind belongs to none. `poe2 content unknown` lists
those zones.

**Desk mode.** Auto opens Desk when the game closes and follows Field or Items again when the
client starts. Tap Desk to pin it while the game is running. Tap Auto to resume automatic view
selection. Desk lists recent runs with links to their reports and the detected game process,
last log line age and log path. Setup is reserved for the campaign and mapping wizards.

The **Filter manager** shows each loot profile's compile and loaded status. The filter selected
in game determines the active profile. Create a profile from the Storm caster or Mapping
preset, copy one under a new name, or confirm its deletion. Deletion leaves the compiled
filter in the game. Open a profile or Shared settings to edit. The form uses the exported
policy JSON Schemas. Inherited values appear muted. Reset to default appears when an optional
setting changes. Worth ladder steps sort by value within each currency unit and display a
sample label beside the tier picker. Shared values are inherited until explicitly overridden
in a profile. Mapping keep search appears only in Shared settings under Mapping.

Preview shows sample drops before and after the edit at campaign levels and Waystone Tier
bands. It includes ground label styles, sound names or numbers, filter and search consistency,
base-filter coverage, compile warnings, resolved modifiers and a collapsible raw diff.
Preview and Apply use the cached prices. Applying a profile change compiles that profile.
Applying shared settings compiles every saved loot profile. After applying, select or reload
the filter under Options > Game > Item Filter. In Wanted list, choose an Item Class or Base,
optionally set a note and an expiry milestone, and preview the add or remove before applying.

History keeps the 10 previous policy documents per profile and for Shared settings under
`filter-plans/.policy-history`. Undo previews the most recent saved version, and the history
list can preview any retained version. A restore that changes policy also saves the outgoing
version. Deleting a profile archives its policy history separately. The Desk, CLI and MCP
share the same compiled-filter backups and undo chain under `filter-backups`. The companion remembers the active profile for each
character the tracker identifies. If that character returns with a different filter loaded,
the companion prompts you to select the remembered filter. Character identity comes from
level-up lines, so the prompt can be delayed until the tracker recognises the character.

Set `companion.edit_pin` as a quoted string in `config.toml` or set
`POE2AGENT_EDIT_PIN`. The default is `0000`. Reads and dry preview are open.
The browser remembers a successful PIN in local storage for this origin and asks again if
the server rejects it. Filter writes also require the `X-Edit-Pin` header. Five wrong
PINs from the same client in a minute trigger a one-minute pause. Repeated lockouts can
increase the pause up to eight minutes. The escalation expires after one idle hour
following the last lockout or failed attempt. A successful PIN clears it immediately.

Every companion route checks the HTTP Host header. It accepts IPv4 and IPv6 literals,
`localhost`, the machine hostname, its first label and the short `.local` name. Add custom DNS names to
`companion.allowed_hosts` as a TOML array, such as `allowed_hosts = ["desk.example.net"]`
under `[companion]`. The `POE2AGENT_COMPANION_ALLOWED_HOSTS` environment variable overrides
that array with a comma-separated list. Requests to other hosts receive HTTP 400.
A TLS-terminating proxy must preserve the public request scheme so the companion can check the
Origin. If the proxy cannot preserve it, reach the companion directly.
Write requests require `Content-Type: application/json`. If the request includes an Origin,
it must match the companion origin. Browsers that send `Sec-Fetch-Site` must report
`same-origin` or `none`.

| Endpoint under `/api/filter` | Method | Purpose |
| --- | --- | --- |
| `schema` | GET | Policy schemas, shared defaults, signal grammar and presets |
| `profiles` | GET, POST | List and create profiles. Send `name` and either `preset` or `source` to copy |
| `profiles/{name}` | GET, DELETE | Read a profile policy or delete its plan with `confirm: true` |
| `shared` | GET | Read effective shared settings |
| `options` | GET | Read game item classes, bases and expiry milestones. Use `class` to filter bases |
| `preview` | POST | Dry compile. Send a `document` or use `mode: "wanted"` or `mode: "undo"` |
| `apply` | POST | Save the proposed `document` and compile |
| `history` | GET | List previous versions. Use `?profile=NAME` for a profile |
| `undo` | POST | Apply a previewed restore. Send `version` to pick a retained version |
| `profiles/{name}/wanted` | GET, POST | Read wanted entries or apply a previewed `add` or `remove` |

Use `profile` in the preview and apply bodies for a profile edit and omit it for Shared
settings. Apply, undo and wanted writes require the token returned by the matching preview.
To remove a wanted entry, send its zero-based index as `remove` and the original entry as
`entry`. The server resolves all filter outputs from saved plan names.

On Linux the server reads process names and command-line arguments from `/proc` every three seconds,
matching process names and executable basenames that start with `pathofexile`, regardless of case.
A separate argument with that prefix and an `.exe` suffix also matches under Wine or Proton.
When process detection is unavailable, Auto opens Desk after the log has been quiet for
`companion.silence_seconds` (600 seconds by default). Run timers still follow the log.

The page is meant for a tablet a metre or two away, read mostly out of the corner of the eye. Each
zone has one verdict, decided on the server in one place (`views.zone_verdict`, `verdict` in the
state) so no part of the page contradicts another: collect (a permanent upgrade here is still to
do), farm here (the last good levelling zone before a stretch that would leave the character under
level, no good levelling zone left in the act, or under level in a levelling zone), farm at another
zone (under level with a levelling zone one to three zones ahead), or push on.

Under the strip two tiles of the same size never move between zones. The left one says the zone's goal,
and by its colour whether there is a permanent upgrade here: still to do is the one filled tile on the
page, solid amber with black type, the reward's own glyph and the reward in words over the goal ("+2
passives · +2 weapon set"; a tap marks it done, which Details spells out). When the goal is something
else, what the upgrade takes follows under it ("Also: Loot Una's Lute Box in her hut"). An item that only
drops from monsters uses the same card, with what it is for as the reward line ("+1 charm slot"). With
nothing (more) to collect the tile is dark, with what was collected or where the next upgrade is under the
goal ("Next upgrade: 2 zones · Keth"). The step the card is about carries the card's reward as an amber badge in
the step list, so the card and the list never disagree about which step gives what. The right
one, outline only, is the exits: the number still to find as large as the tile's height, with a
door pip per exit beside it (hollow amber to find, filled dim green found, a padlock while locked;
at most four, then "+n"). With every open exit found and a locked one left, the open exit the route
goes on through (its next zone) leads ("Exit to Infested Barrens", labelled "Exit now"; while
something in the zone is still to do, a level to farm here, an upgrade or an item to collect, it is
"Open exit · Infested Barrens", labelled "Exit found") and the locked one is a line
under it in the route's words ("Matlan Waterways locked · return later: bring the Large Soul Core to
the Stone Altar"); when no open exit is the way on, what opens the locked one leads in amber at an
exit name's size ("Use the Soul Core altar", or "Exit locked"), where it leads under it ("Opens
Matlan Waterways"), and the count is a small grey note; "All found"
turns green only once every known exit is found. Lit means "to do here": everything clear is quiet,
at about 40% luminance and without a border. Yellow is only for things to do in the zone.

Under the zone's level the level chip is always the red deficit ("−2", "−6"). From three levels a
band takes the top of the tile area as well (the tiles get shorter, nothing below moves): its largest
text is the levelling verdict ("Farm to 20"), the deficit second ("−5 vs zone · good XP here"), and a
gauge runs from the character's level to the level to reach ("15 — 21 zone",
labelled "zone" when that is the zone's level). Before an act boss the boss's own level is named as
its target ("boss target level 14, you're 12"), apart from the zone level. Three or four levels short
is a dark burgundy band with red type and a fat left bar; five or more is filled red; farming advice
while on level is amber. Anything but farming here is not something to do in this zone, so the band only
says how far under level you are ("6 under") and, when a later zone is good for it, where to make it
up ("Farm at Keth in 2 zones"; "ahead" is kept for doing well). Advice for a later zone is
always in the dark band, never the filled one. The exit's card is amber only when the zone's goal is that exit;
while something else comes first it is grey and starts with "Then". The band pulses once when the deficit changes. The page's background takes a
dark tint for peripheral vision: red while three or more levels under, else amber while an upgrade
here is still to do.

Pace is one chip beside the zone name, the whole run's: "Run 0:35 ahead" (green), "Run 1:10 behind"
(red), "Run on pace" or "No baseline" (neutral). The deltas under the strip name their scope: the
last finished zone by its name, the zone being played as "This zone". The zone, act and run clocks
are near-white, the zone's larger when no pace chip sits beside it; their figures are proportional
(two 1s never stand apart) and each clock holds the width of its widest figures, so it never
changes width as it ticks; the projected finish is in the Run view. Within ten seconds of the baseline is on pace: neutral when level or ahead, a dim red
when slightly behind (on the strip and the pace bar too). An exit that opens only after an
objective (`opensAfter: {text, step, boss, zone}` on its step in the act files) is shown locked with what
opens it and is not counted until that step is done, the boss is beaten, the zone the key comes from was
entered, or the exit is.

Display text that sits in a box that clips keeps room for its descenders ("Kingsmarch" keeps the
tail of its g). `scripts/check_text_clipping.py` renders the example fixtures at phone and iPad sizes
with long zone names in the title, the tiles, the band, the takeover and the chips, and reports any
line of text cut vertically (`uv run --with playwright python scripts/check_text_clipping.py`).

The state still carries `hero` (`views.hero_signal`, the single most important signal) for other
clients, and `actDots` (each zone's progress and upgrade mark), which the strip uses for its dots.
Only news moves: the widget that changed (a new
zone, an upgrade collected, an exit found, the level status) pulses once for 0.6 s, or only flashes with
reduced motion. A live zone change shows the zone's verdict full screen in its colour for four and a
half seconds ("+2 passives" amber, "Farm to 20" red, "No upgrade · 1 exit" grey), which then
shrinks into the tiles, or only fades with reduced motion; a tap closes it.
On a phone, portrait or landscape, the page keeps the strip, the two tiles and the pace bar, and the
next trial, steps, notes and act list wait behind a Details button. On a portrait phone the Details
row is the route's current step (the next step still to do, labelled "Next", when the card above
already says the current one; the next zone when no step here can be done now), with up to two more
steps under it while the screen has room, and the strip under the tiles, when it says to do something
here (a defence to get before the act boss, a trial key that drops here, the trial itself), stays as
one amber line between the level band and the tiles. The exit card is left aligned, its compass chip
on the headline's row; with nothing to collect it is the card that leads and its type scales with
its height.

Every state has one primary instruction (app.js, "the one thing to do now"): the current step is the
zone's `goal` (a step through an exit that is still locked, and the step that unlocks it, are marked
"later" in the list), and the zone card says it. Everything else is secondary: the warning about a zone left behind is one line
(the loss, the zone and "+2 more", the rest in its tooltip), the level band is a slim strip with
near-white subtext, boss prep and the trial are a compact strip under the cards, and the exit card
beside an amber card is an outline with a smaller headline. In town every errand to collect is an
amber row, the first the largest, and the "Worth going back?" offers stay lit while town dims. Off
the act's route (a town, a round trip's zone) the strip marks where the player is after the last
zone played, with the round-trip glyph on a trip.

The level chip shows the character's level: a green tick when on or over the zone's level, red with
the levels short when one or two under. The next trial is a chip in the header, grey until its
level is reached and amber after ("Trial 22 · needs Barya"), and a strip under the tiles at the
trial or where its key drops. Under the current step the following steps fill the room left, the
act boss's step kept to the last; on a portrait screen with the zone's sketch, the steps done fold
into one line ("3 done") to make room for it, and the sketch is left out whole when there is still
too little.

For a tablet the player mostly does not look at, the page also:

- plays short synthesized tones (Web Audio, no sound files): a rising chime on entering a zone with
  something to do, a bright ding when the log announces an upgrade collected, and a low falling tone
  when a zone is left with something still to do. The first load asks once, full screen, for the tap
  that unlocks audio (iPad Safari plays nothing before a user gesture); after that the sound control
  is a grey speaker in the top bar that opens a panel with mute, volume (kept on the device), and
  full screen or the Add to Home Screen hint;
- warns right after leaving a zone that still had an upgrade not done or a counted exit not found
  (not a zone the route says to skip): a yellow edge flash and a banner that leads with the loss,
  "Missed +1 charm slot · Valley of the Titans", anything else left there in a smaller line, with
  "It's done" (confirms those upgrades) and OK;
- dims to its timers in town, in a hideout, while AFK or while the log is quiet, keeping the rewards
  still to collect lit: in town the first one is an amber slab across the page under the timers, its
  errand in the largest type ("Get the Verisium Spikes from Dannig"), any others listed under it;
  the decisions made in town stay readable too: the first Next up zone, the order to take a hub's
  islands in ("Do Whakapanu Island (46) before Arastas (52)") and the unspent passive points chip; a
  tap wakes it for a minute;
- draws a thick pace bar along the bottom that fills toward the baseline run's act time, green ahead,
  neutral or dim red on pace, red behind, purple when the projected act beats the best possible act
  (the same colours as the strip's edges);
- shows a large end-of-act card over an opaque backdrop after entering a new act (act time against
  the baseline, the card's one ahead or behind figure; the run so far; the finish at this run's
  pace with the padded projection and its assumption in grey,
  upgrades collected, each missed upgrade on its own red line ("Missed +1 charm slot", its zone
  under it), deaths, and "Where time
  went": the zones that lost the most time against the baseline, each with the reasons the log
  shows (re-entries, deaths, under-levelled, AFK, long town trips) and one tip from the zone's
  notes, the same evidence as the agent's run report); a missed upgrade that can still be
  collected says what a trip back costs on its line ("Worth it? ≈2 min via the Spires of
  Deshar waypoint"); the card fills the screen, its type scaled to it; it closes after twelve seconds, on the next zone change, or on a tap. The
  known-campaign-done card has no predicted finish;
- in town, lists missed permanent upgrades still worth going back for under "Worth going back?",
  cheapest first: from town by the nearest waypoint to the upgrade's zone, through the zones
  between, then half that zone and a portal back, each zone at the player's own fastest time
  (else a default of 2:30). A × hides one for the rest of the run. Ascendancy trials and
  upgrades the notes mark `collectLater: false` are left out. Never on the field glance;
- before an act boss (in the zone before its zone on the route, and in its zone) the glance's slot
  says the defence its notes source (`actBoss.prep` in the act files: resistances and a level,
  taken from the zone's own tips) against the build plan's check at the character's level:
  "Count Geonor: cold −12% · get cold res" in amber when short, "ready" in green, "no prep
  notes" in grey for a boss whose notes name nothing (Doryani and Tavakai today). Without a
  build plan a sourced resistance reads "matters · no build check";
- keeps the screen on with the Screen Wake Lock API, or a muted looping video where that API is
  missing, and has a web app manifest so it can run full screen from the home screen.

The zone view is built to be read at a glance while running. Its top answers whether the zone
holds anything besides the main quest: this zone's permanent upgrades as large tiles with an icon
for what they give (passive points, ascendancy, Spirit, fire, cold and lightning resistance, life,
mana, flask recovery, charm slot, defences, a choice of buffs), side objectives worth doing as
small tiles, or a quiet "Nothing extra here". Under it, the zone's exits the notes name (steps
that lead into another zone) and how many this run has found, so nothing needs a trip back; an
optional side zone is listed but not counted, and "?" marks one the notes place with low
confidence. The step list is cut to the current step and opens on a tap. When the character is
under the zone's level the level badge turns large and red and says by how much. Zones that at
least two guides call good for gaining levels carry a `levelling` entry in the act files (rating,
reason, sources) and a Good XP tag, which says "farm here" while under-levelled and shows on the
next-zone lines too.

An act played from a hub town says so in its act file: `hub` names the town, and `anyOrder` lists
the legs that can be played in any order from it (Act IV: Kingsmarch, and the Hooded One's three
islands, each island's zones in order). There the route follows the run: islands played come first,
then the one being played, then the rest lowest area level first, so the strip, the next zones, the
level look-ahead and the projection use the island one would sensibly do next; the islands still to
do are marked as one group on the strip and listed together in town with the order to take them in
when it matters ("Do Whakapanu Island (46) before Arastas (52)"). A player may sail to a later
island for a shop or a waypoint and straight back. A zone at least four levels above the lowest zone
still to do in the act, for its first three minutes, is a visit ahead (`visitingAhead`): a calm grey
"Visiting ahead" with the island to go back to instead of an under-level band, a calm takeover, and
no left-behind warning on leaving it. A zone left within three minutes does not count as played
(`views.played_zones`), so the route, the islands' upgrades and the projection still count it as
to do. After three minutes in it the zone is treated as played on, and under level is said as usual.

The companion also looks ahead along the route for levelling. Every act's route in order and each
zone's fixed area level (`content/area-levels.yaml`, copied from Path of Building's world area data)
say how far under level the character would be in the zones to come; only the zones the act files
tag with `levelling` count as good places to gain levels (`views.level_ahead`, as `levelAdvice` in
the state). The look-ahead runs up to the next levelling zone and never past the first zone of the
next act, and "under" means the same as everywhere else (more than `UNDER_LEVEL_MARGIN` levels
below the zone). In a levelling zone, when a zone before the next one would leave the character
under level, a yellow band says "Last good XP before Deshar · farm to ~25": the level that would
no longer be under there, capped at the level this zone still gives full experience at (3 + level
/ 16 over the area). While under level the red band carries the advice instead of "slow down":
"Good XP in 2 zones: Keth · push on and farm there" when a levelling zone is one to three zones
ahead in the act, or "No good XP zone before Dreadnought · farm here" when the act has none left.
On level elsewhere nothing is shown. The next ascendancy trial gets one line: where it is, its area level, the key
it needs and where that drops, the level the exported build plan takes those points at, and
whether to go ("ready", or "wait until ~38" when under its level or when the plan's build check
says danger); it is marked "now" in the trial's act town or the zone with its entrance.

Comparisons prefer runs of the same base class: the baseline is the fastest other run of the same
base class (a Stormweaver is a Sorceress, from PoB's tree data) that finished the act, else the
fastest of any class, and the page says which ("vs best Sorceress", or "vs best · Witch"). The sum
of best and the per-zone records follow the same preference. A run that did not finish the campaign
gives records only for the zones before the furthest one it reached on the route, since it may have
given up a few seconds into a zone. The strip's edges use racing colours:
purple for a zone faster than every other run (a personal best), green ahead of the baseline by more
than ten seconds, yellow within ten seconds, red behind.

Under the strip a projected finish (ETA) for the act and the run adds the baseline run's
remaining zone times, made 20% worse (`PROJECTION_FACTOR` in `views.py`), to the time played; later
acts count with their baseline act times. Zones or acts without a baseline time fall back to the
sum of best, and the line says so. Each ETA is coloured against the baseline's own total, and the
projection at this run's own pace (its ratio to the baseline over finished zones) follows in small
type. The level badge and the Good XP tag are an icon with a number or "XP".

The act-wide list of permanent upgrades sits behind a one-line summary ("Act II upgrades: 3 open ·
1 missed · +2 earlier") in the Field view and in town; a tap opens it. Open and missed count this
act's upgrades only, the same set as the footer's "1 of 5 this act" (done + open + missed is that
total; the state carries them as `upgrades.open`, `missed` and `total`); what earlier acts left is a
separate count after them (`upgrades.earlierMissing`). A missed count is grey, and amber only while a
trip back for one is recommended. Where the line is narrow it says "Act II" instead of "Act II
upgrades". In a zone the notes do not know, one grey line with its level against yours takes
the place of the tiles and the list is open.

The upgrade card in a zone leads with the zone's goal, in the route's words ("Follow the blood trails to
The Crowbell and kill it"), with the reward as one line above it ("+2
passives · +2 weapon set"). A single exit to find shows its compass point and how the notes say to find it, and
every step's compass point leads its words as a chip.

The permanent upgrades list shows the side objectives of the current act that leave a lasting
reward: passive skill points, Spirit, resistances, maximum life or mana, charm slots, other
permanent buffs and the ascendancy trials. Each row is the reward in a few words ("+2 passives",
"+10% cold res"), where it is, and its state: done, here (in the zone you are in, in yellow), still
open, or missed (red: its zone is behind you). Under the list, earlier acts show only what is still
missing there. A tap on a row or chip marks it done, a tap on a done row takes that back. The
rewards come from the act files' `upgrade` lines, with `passives` and `ascendancy` giving the points;
they were checked against PoB's `QuestRewards` data for game 0.5.5 and poe2db's quest page, and the
entries the sources disagree on are marked unverified in the act files. An ascendancy trial counts
as done by itself once the log shows its ascendancy nodes allocated. Acts V and VI, new in 1.0,
have files (`act5.yaml`, `act6.yaml`) written from poe2db before any 1.0 log was read: zone names,
area levels, the route from the main quests' steps and the known rewards, but no layouts and no boss
lines yet. Until the log has the Beast's lines, the campaign counts as done when the run reaches the
Ziggurat Refuge (`G_Endgame_Town`) after Act VI. The 0.5 interludes keep their own file
(`act5-interludes.yaml`, numbered 7 so it sorts after every act) with their permanent rewards and
zone names, for runs played on 0.5.

The game announces most permanent rewards in its log ("You have received 2 Passive Skill Points.",
"Hero has received +30 to [Spirit|Spirit].", the Trialmaster's blessing). The companion stores them
(table `rewards`) with the zone they came in and marks the matching upgrade done by itself: one of
the same kind in that zone or the one just left, then a choice of buffs there, then the one of that
kind in the act whose zone was entered last (a quest item handed in in town). The upgrades list says
"from log" or "by tap"; a tap still overrides. When a run has announced passive points they are
the count for both the shared tree and the weapon sets, instead of the estimate below; shared
nodes beyond the shared points are then counted in the weapon sets. A database from before this
reads the rewards once from the part of the log it had already read.

A side boss's lines in the log only show it was met. Tap it on the page when it is beaten, and tap
the reward reminder in town when the reward is collected; quest passive points count confirmed
bosses only. A quest reward of passive points gives as many shared tree points as weapon set points
("+2 passives" is two of each), as PoB counts them. Altars and quest chains the log cannot see are
marked `detect: manual`. The unspent
passive points leave out the build plan's weapon set nodes, nodes allocated twice (one in each
weapon set) and ascendancy nodes; weapon set points are counted on their own. Quest points from an
open side boss in an act already left behind count only as far as the allocations need them, and
the page never shows a negative number of points to spend.

The footer warns when the loaded item filter is not the output of any filter plan (the game had
another campaign filter selected), and asks for a reload when the loaded plan's filter was compiled
again after the game loaded it. Corrections
made on the tablet ("exit was elsewhere", notes) apply to the zone in general or to one instance
(`scope: instance`); `poe2 runs overrides` lists and resets them and `poe2 companion
export-overrides` prints the general ones as a YAML patch to review into the act files.

Agents read the same data through the MCP tools `companion_state`, `companion_runs`,
`companion_run_report` and `companion_overrides`, or `poe2 runs list|report|state|overrides`. They
read the database the server writes, so their answers include `observation`: how old the last log
line is and whether a companion server is following the log at all.

The server only reads the log; it never touches the game. Player chat in the log is ignored and
not stored. It has no login, so expose it only on a trusted home network.

### Display glasses

`/glasses` shows the companion on Meta Ray-Ban Display glasses: a black 600 by 600 page (black is
see-through) made for the corner of the eye. It is one screen, always laid out the same way:

- an arrow to the goal, where the notes know the way
- the time in the zone, with your best run's under it (your best in this zone where that run has none)
- the character's level against the zone's, and the time it took to get to the zone's boss (grey: the
  best time, until you have reached it)
- one instruction: the zone's goal (see the zone notes above), the same step the tablet marks, or the
  advice to farm here. It moves on when the log confirms it, and never shows a route hint the log cannot
  tick off
- a note, only when something needs attention or has just happened: an upgrade in this zone, one left
  behind, an errand of the route not done, the act boss's gaps, the time to a boss as you reach it, a boss
  beaten, or what stands beside the goal. In town an exit left behind gives way to what is to be handed in

White is what is so, grey is what to compare it with, and amber needs attention: a time over its best,
a level further under the zone's than `companion.under_level_margin`. In town the large time is how far the run is behind (+) or ahead
of (−) your best, and the note says what to spend, or that the filter needs a reload. Maps show the time
against your average, trials the room or round against your usual time and the newest danger. A
finished trial's result stands for half a minute, or until you leave the trial's lobby.

The time to a boss is the time played in its zone, every visit together, until the boss first speaks in
the log. Bosses that say nothing have none, and a boss that speaks as you enter its zone (Count Geonor)
has an early one; one heard outside its zone does not count. A boss the log shows beaten without having
heard it before has no time either. Map bosses have none yet. Earlier runs count too.

The page takes no input: the Neural Band reads the hand that holds the controller, so most of what it
would send is not meant. The glasses' own gestures, such as Back and the menu, are handled before a page
sees them. If they get in the way, take the band off while you play; Meta calls it optional, and the
touchpad on the glasses works without it.

The glasses open only HTTPS pages with a valid certificate, so put a reverse proxy in front of the
companion and add its name to `companion.allowed_hosts`. Then, in the Meta AI app:

1. Turn on Developer Mode: Settings, App Info, then tap the app version five times.
2. In App Settings, App connections, choose **Add a Web App** and enter `https://<your name>/glasses`.

Meta asks for a publicly reachable address; whether one that exists only on the home network works
depends on how the glasses connect. The page is read-only and holds no character names, file paths or
searches. It uses `GET /api/glasses` and the event stream `/api/glasses/stream`; where a browser or
proxy cannot stream, the page asks every three seconds instead.

### Coach mode

An agent session can follow a live run and give short feedback as you play. The server appends
notable moments to a journal in `companion.db` (table `events`, code in `journal.py`), only when
something changes: runs started, finished, abandoned or stopped; zone entries (campaign zones and
towns); level-ups; deaths; side bosses met; acts finished; passive points left unspent (two or more
for two minutes, once each time); falling behind the baseline run at a zone entry; entering a zone
more than three levels under it; leaving a must-do side boss's zone for a later one without
meeting it; and AFK starting and ending. Each entry carries a compact snapshot (zone, act, level,
run and act time, delta against the baseline at entry, next step and zone) and hints: short facts
the server worked out, such as "7 levels under for this zone", "+1:20 behind your baseline at
entry (run 4)", "Clearfell cost 0:45 more than baseline", "Beira of the Rotten Pack (+10% Cold
Resistance) is a must-do here" or "2 unspent passive points".

Entries have a priority. High: deaths, act and run finished, a must-do boss skipped, five minutes
or more behind. Normal: first entries into campaign zones, runs started, bosses met, unspent
points, under-levelled and smaller deltas. Low: towns, re-entries, level-ups and AFK. Readers ask
for `normal` (the default) or `high`, and consecutive zone entries are collapsed into the latest
(`passedThrough` lists the zones skipped over), so an agent gets one event per zone plus anything
important.

```sh
poe2 runs next-event --since 3f9a1c0d2b4e6f70:42 --wait 600   # events after that cursor, or the next one within 10 minutes
poe2 runs next-event                        # from now; recent events are included as context
poe2 runs follow --min-priority high        # one JSON line per event until interrupted
```

`next-event` exits 0 with events and 2 when the wait ended with none. Every result has `cursor`
(an opaque string, `<journal id>:<event id>`; pass it as `--since` next time), `more` (a page was left for the next call), `timedOut`, and
`observation` (`gameRunning`, `serverRunning`, `ageSeconds`), so an agent can tell a quiet zone
from a closed game. The MCP tool `companion_next_events(since, wait_seconds, min_priority, limit)`
returns the same data and waits up to 50 seconds per call.

The loop works for any agent that can run a command in the background, whatever its provider
(Claude, Codex or Gemini in T3, for example):

1. Start `poe2 runs next-event --since <cursor> --wait 600` as a background command. Leave out
   `--since` the first time.
2. When it exits, comment on each event in one or two sentences built on its hints. At
   `act_finished`, `run_finished` and deaths, look deeper with `companion_run_report`. Say
   nothing when an event adds nothing useful.
3. Start the command again with the returned cursor. If `observation.gameRunning` is false, say
   once that the game looks closed and keep waiting rather than polling faster.

Claude Code can instead watch `poe2 runs follow` with its Monitor tool, one line per event.

### Mapping mode

After the campaign, and whenever a map is entered during a run, the same page follows the endgame
(`companion/maps.py`). The log has the area of
every map (`MapAugury`, `MapUberBoss_JadeCitadel`, `MapUniqueUntaintedParadise`), the hideout, hubs
and the Sanctum, plus level-ups, deaths and AFK; it has no map modifiers and no loot, so the page
never claims either. Outside a run, or while a map has paused one, the companion keeps those visits, deaths and AFK under run 0 (the
endgame's own history) and every level-up in the `levels` table.

- **In a map** the Field view is a map card: the map's name (Path of Building's world area data,
  else the map notes, else the area id) and tier (area level minus 64, "T16"), its live time
  coloured against your own average for that map, "2nd time · avg 4:10 · best 3:02", deaths in
  it, its notes and your experience per hour. A map instance is one map (area and seed) until
  another map is entered, so portals back to the hideout do not split it and hideout time is not
  map time. A pinnacle or unique map shows its bosses (game data) and the fight note, and a small
  schematic only when the notes document its layout; random-layout maps never get one.
- **Map notes** live in `companion/content/maps.yaml`: one line per map (layout, where the boss
  usually is, what sources say it is good for juicing with), each entry with the URLs it comes
  from and a confidence. Maps no source describes are listed under `unsourced` and show "No notes".
- **In the hideout** the Session panel leads for `companion.hideout_summary_seconds` (20 s) after
  entering, then the Trade panel takes focus; a tap switches at any time, re-entering the hideout
  starts again, and with reduced motion the change is instant. Where both fit they sit side by side
  with the one in focus framed; a portrait tablet cross-fades them in one slot; a phone stacks them
  with Trade folded into one line ("1 div = 312 ex ▲4% · 3 bands ready ›") that opens on a tap.
- **Session**: maps since the last pause of 30 minutes or more, maps per hour, average and slowest
  map, deaths per map, hideout time between maps, and the last map's time against its average. The
  Run tab shows the same line above the report.
- **Experience per hour** comes from level-ups: each level's experience (the game's table, from
  poe2db) over the active time it took, AFK and unknown gaps left out, over the level-ups of the
  last two hours (else the last three), and "next level in ~X min" at that pace. The log does not
  show experience lost on death, so the rate is net of it and says so.
- **Trade panel** (`GET /api/trade`, `companion/trade.py`): the five-row economy pulse from the
  hourly poe.ninja store (see Hourly price store), the sell bands with a saved price from the Stash tab's bands
  (`stash_bands.bands`; a tap copies that band's search through `/api/stash/copy`, stale bands show
  their age in grey) and what the background price study is doing, in amber only when it looks
  stuck or prices are more than three hours old.

### Trials mode

The Trial of the Sekhemas and the Trial of Chaos, campaign and endgame alike, are timed from the log
(`companion/trials.py`; the voice lines it reads are in `companion/content/trials.yaml`, verbatim
from the game data). While in a trial the Field view is the trial view, and after it a summary card
until **Done** is tapped (`POST /api/trials/dismiss`) or you play on elsewhere; `GET /api/trials`
lists the latest runs and attempts.

What the log gives, and how it is read:

- **Sekhemas.** Each floor is one instance (`Sanctum_<floor>_Foyer_<n>`); a run starts on the first
  floor and ends on leaving the floors. The log has no line for entering a room, so a room runs from
  the previous room's completion line (or the floor's start) to its own. Balbala's completion line
  names the type: "Impressive endurance." / "Stand tall." the Escape room (seen in a log, always after
  the Death Crystal countdown), "Good riddance." a Ritual (seen), "A great challenge, overcome." a
  Chalice and "That was close." / "Swift magnificence." an Hourglass (game data only), and the
  generic "Success!" / "Onward!" lines "another room" (named "Other room"; probably the Gauntlet,
  which has no line of its own). A room whose own first line (its
  countdown, the boss's introduction, the merchant's greeting) comes more than 75 seconds after the
  previous completion splits off an "unknown" segment for the time before it (a key room that said
  nothing); a room left without a completion line is "unknown" too, never dropped. Such a segment is
  shown as an "Untimed gap" with its own glyph (a dashed doorway with a question mark), apart from
  the "Other room" doorway, and the summary's legend explains each glyph it uses. The floor boss's
  death ends the floor. Keys, locked caches, fountains and the merchant are recorded as events.
  `[SCENE] Set Source [(unknown)]` is a full-screen panel, not a room change, and is ignored.
- **Chaos.** Each attempt is a fresh `G3_10` instance. The Trialmaster announces each modifier
  (shown as a plain warning, a paraphrase of the game's own name for it), each round's encounter or
  boss, each round won at the pedestal, and the end: the reward room, an early cash-out or a failure.
- **Outcomes.** Completed (the last floor's boss died) or won; died or failed; abandoned on leaving
  early or when the game restarts mid-trial.
- **Comparisons.** Every run stores the league (`game.league`, or the current league from saved
  data) and patch (the installed game data's major.minor) it was played in, its mode (campaign below
  area level 65, else endgame), the character, class and ascendancy. Runs are only compared within
  the same kind, league, patch and mode: best overall and best for the same class and ascendancy,
  for the whole run, each floor and each room type (each floor's boss its own type). The summary's
  statistics per room type cover the character's last 20 trials: count, median, best and trend (the
  newer half's median against the older half's, from four trials: getting faster, flat or getting
  slower), each with a line chart of the type's time per trial (the average of the trial's rooms of
  that type; this run's end point says "avg ×2" under its time, as legible as the row's other
  figures, when it had several): the dashed line its median,
  the first and last trials' times at its ends, this run the large dot (green on a new best), the
  line green while the times fall and red while they rise. Beside the median each row has one
  verdict pill: the trend with its size ("↘ −0:10", the recent half's median against the earlier
  half's, which the summary's legend says, so it is never read as the chart's two ends), else over
  the last five trials "flat · consistent" (green; half the range within 6% of their median) or
  "varies ±0:14". The last five trials' range and the best are dim words under the type's name.
  Each floor's group of room types is headed by the floor's own median and verdict. The whole
  run's row heads the right column, above the room types and on their columns, so its trend is
  never below the fold. The summary's headline is the run against its median, each floor's time
  against that floor's median; the bests are cards ("previous best" when this run beat one, its
  gain in green), their times aligned at the foot of the cards whether a label takes one line or
  two. A run of more than one floor shows one floor open at a time (the last one played, or the
  floor header tapped): the other floors are their headlines (time, gap to the floor's median and
  to the best floor before this run, of the class when there is one: `record`), in the rooms column
  and among the room types alike, so a two-floor run fits a landscape screen. On a landscape
  tablet the open floor's room chips go two to a row (a new best a small green star, as on a
  phone), and the room type rows keep to two lines.
- **Per floor.** A Sekhema room type plays differently on each floor (an Escape room is easy on the
  first floor and hard on the fourth), so its medians, bests, chips, colour band, summary
  statistics and charts are taken for that type on that floor. Only when that floor has no earlier
  time for the type is the type across all floors used instead; such a delta carries a star and
  the summary lists the type under "All floors".
- **Route plan.** In the Sekhema lobby (`G2_13`; whether the endgame uses another area is not
  confirmed) before a run, once the last summary is closed, the Field view is a route plan: per
  floor, the room types ranked fastest to slowest by the character's median (its last 20 runs with
  the same class and ascendancy, in the same league, patch and mode), with best, spread ("consistent"
  when within 10% of the median) and how many rooms the median is of, and the floor's boss; types
  with the same median share their rank ("2="), the steadier one first, so a fast route can be picked on the trial map. Rooms
  that only said they were done are not ranked (no map node is called that): "Other (likely
  Gauntlet)" is a grey row with "?" for its rank, at its place by time among the ranked types
  (`other.at`). With no such run it says so. With more than two floors the
  floor about to be played (the first) leads, full size, and the later floors are compact cards
  beside it, their ranked types in a fixed grid of cells (rank, icon, name, median) two to a row,
  set as large as the card allows, with "Other (likely Gauntlet) · not ranked" as a full-width
  footnote under the grid.
- **Baselines and colours.** Every coloured delta has one kind of baseline, a median over the
  character's last trials: a room (round) chip, live and on the summary, and the room just done
  against the median of its type on its floor; a finished floor against that floor's median; the
  summary's headline against the whole run's median (green beside its tag on a new best). The
  header's median figure, labelled as run pace (`paceWords`: "Run vs median", "Attempt vs median",
  "Floor 2 vs median" on a floor done) with what it covers as its caption (`paceScope`: "rooms so
  far", "rounds 1–6", "whole floor"), is the sum
  of the room deltas for the rooms done, plus the running room's time past its median (on a floor
  done, the floor against its median, the same value as the reward room's tile). Beside it at the
  same size, next to the run clock and set apart from the median figure by a rule, is the run's
  split: the run's cumulative time at its latest room exit (or floor end, or Chaos round end)
  against the same point in the best comparable run (`checkpoint`), preferring the best run of the
  same class and ascendancy. Its label says it is the run's time there, never the room's own
  (`split`: "Run at room 3 exit", "Run at floor 1 end", "Attempt at round 6"), and its caption
  which way and against which best (`versusWords`: "behind best Stormweaver", "ahead of best
  overall"); "best" inside the room tile means only the room
  type's best. On a phone each label breaks before its "vs" or after its "at". That run's time to the floor's end is a caption under the run clock (`target`,
  "best to floor 2 end"; "best run" for a one-floor run, "best attempt" for Chaos); once a floor
  is done the caption moves on to the next floor's end, or goes when no earlier run reached it. The three header figures keep the same order on every screen. On a floor done the reward
  room leads with the run at the floor's finish against that best (a green "new best" tag when
  ahead), the median second. A delta against a median is coloured by `trials.tone`: grey within an
  even band of 8% of the median (at least 2 and at most 20 seconds) either way, green faster and red
  slower outside it; the header's "vs median" keeps its rooms-so-far band at the floor's finish, so
  a deficit that grew room by room never turns grey. A delta against a best is coloured by
  `trials.best_tone`: green for any time under it, grey level or up to 2 seconds over, red further
  over. From the second floor on the side tile shows the floor's clock against the best time for
  the floor (of the same class and ascendancy when there is one); on the first floor that clock
  would only repeat the run clock. At the merchant (not timed) the main tile counts down
  the time left before the run falls behind the best run's floor end. The summary's floor headers
  carry their labelled deltas against the floor's median and its bests, and each room chip names its
  room ("Ritual 2:01 −0:19"). In a run of more than one floor each floor header is one tap target
  across its row (at least 44 px, a caret at the right). Each room type's row shows its last trials'
  range ("last 5: 1:38–1:50") in larger type, and a tap opens its chart large under it, as wide as
  the column, with its slowest, median and fastest times on the axis. The running room's clock
  counts down to its type's best (green while under the best, white up to the median's band, red
  past it); the gap to the best ("0:12 to best", "0:23 over best") keeps its place for the whole
  room, and the median stays on the dim line under it, which once past it says by how much, in red. A room of unknown type instead lists the types it may be on its
  floor (`ladder`, captioned "Could be": their best and median, fastest first; every name stays
  equally legible, each time greys once the clock passes it, and the next time to pass is boxed;
  the Escape room drops out 12 seconds in without a countdown). The ladder is supporting weight:
  above it, in the place and size of the known room's "to best" line, a live countdown names the
  boxed threshold ("0:11 to Other room best", then "0:19 to Ritual median"; past every median "0:08
  over Ritual median" in red). Its clock (`trials.ladder_tone`, `ladderTone`) is white, never green
  for a guessed type, and red once past the slowest of the candidates' medians. A room just done holds the main tile for 10 seconds with the next
  room's running clock on the right of the card at about half its size (under it on a phone). A new
  best gets a small green tag, its delta green beside it. A failed Chaos attempt shows "Failed in
  round N" with its final time and no pace, and its modifiers as plain grey lines captioned "active
  when you died" (no new tag, no amber). The Chaos modifiers are warnings, amber (something to
  play around here): the newest one largest, in a strong amber treatment (an amber edge, tag and
  sign); the ones carried over on neutral cards with an amber warning sign. Red stays for behind and
  for a death, so a red behind-pace figure still stands out; the deaths row is kept at the foot of
  their tile.
- **During a room the log is silent about its type** except for the Escape room (its Death Crystal
  countdown), the merchant and the floor boss: an Hourglass, Ritual, Chalice or Gauntlet room shows as
  a room of unknown type until its completion line, and is timed against its type's median from then.
- **What the log does not say**: honour, the room you are about to enter, a Gauntlet room (no line is
  known), and whether the endgame lobby or the later floors look like the campaign's. The constants
  at the top of `trials.py` hold every mapping so an unconfirmed one is one change.

## Campaign guides

`poe2 guide build NAME` turns a levelling guide into a Path of Building file with one tree spec
and one skill set per stage, filling in the support gems each stage's level allows from the
active PoB gem data. `--export` also writes it to the game's Build Planner (`--plan-name` names
the plan). No guides ship with poe2-agent: you write or obtain them yourself and keep them in the
guides folder, `guides/` under the data folder (for example `~/.local/share/poe2-agent/guides` on
Linux), or the folder `paths.guides_dir` in the settings or `POE2AGENT_GUIDES_DIR` names.
`poe2 guide list` prints the folder and the guides in it, and says what to do when it is empty.
The built `NAME.xml` is written to the same folder unless `--out` names another path.

A guide is one JSON file, `NAME.json`, where `NAME` is the id used on the command line:

```json
{
  "schema_version": 1,
  "name": "Example Spark Sorceress",
  "notes": "Free text copied into PoB's Notes tab.",
  "build": {"className": "Sorceress", "ascendClassName": "Stormweaver", "level": "16"},
  "tree_metadata": {
    "treeVersion": "0_5", "className": "Sorceress", "classId": "1",
    "classInternalId": "sorceress", "startNode": "54447",
    "ascendancies": {"Sorceress1": {"id": "1", "name": "Stormweaver"}}
  },
  "support_plan": {"Spark": ["Pierce", "Rapid Casting"]},
  "stages": [
    {"title": "Level 16", "level": 16, "tree": ["1", "2"], "ascendancy": "Stormweaver",
     "weapon_sets": {"1": ["3"]},
     "gems": [{"skill": "Spark", "supports": ["Pierce I"]}]}
  ]
}
```

- `name` is shown by `guide list` and is the default Build Planner plan name; `notes` is optional.
- `build` holds the attributes of PoB's `<Build>` element; `className` must match
  `tree_metadata.className`.
- `tree_metadata` pins the passive tree identity as PoB's tree data has it: tree version, class
  ids, the class start node, and the ascendancies by PoB internal id with their tree id and name.
- `support_plan` maps a skill to support gem families in order of preference. For each stage
  every tier of a family that the stage's `level` allows is added after the hand-picked
  `supports` (tier I at level 1, II at 16, III at 33, IV at 45, V at 55). A name that is not a
  family is taken as a single gem. `"expand": false` on a gem group turns this off.
- `stages` are written in order. A stage with `tree` becomes a tree spec (passive node ids as
  strings; `ascendancy` by internal id or name; `weapon_sets` maps a set number to node ids). A
  stage with `gems` becomes a skill set, one socket group per entry with `skill` (the active gem)
  and optional `supports`. A gem group may instead give `attributes` and `gem_attributes` to
  write PoB's `<Skill>` and `<Gem>` attributes verbatim.

Gem names must match the active PoB version's gem data; an unknown name stops the build with the
name it could not find.

## How it works

`src/poe2agent/lua/bridge.lua` starts PoB the same way PoB's own `HeadlessWrapper.lua` does and
answers JSON requests on stdin. What-if questions use PoB's own misc calculator, the mechanism
behind its power report, so they do not modify the build. Build codes, links and compression are
handled in Python, because the headless PoB has no zlib or network access.

Game data comes from the [RePoE PoE2 export](https://github.com/repoe-fork/poe2). Path of
Building is not vendored; `poe2 setup` clones it separately under its own licence. What is
bundled and what is fetched at run time, with each source's licence, is listed in
[THIRD_PARTY.md](../THIRD_PARTY.md).

## Tests

```sh
uv run pytest
```

Integration tests run only when Path of Building and LuaJIT are installed.
