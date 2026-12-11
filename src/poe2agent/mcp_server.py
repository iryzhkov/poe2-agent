"""MCP server that lets an agent reason about Path of Exile 2 builds."""

from __future__ import annotations

import atexit
import json
import threading
from functools import wraps
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import ValidationError

from .bridge import BridgeError, PobBridge, clean_error

from . import build_plan as planner
from . import compare, economy, filter_base, filter_store, mechanics, paths, plan_check as checks, tree_growth, versions
from . import combos, search_goals, starter, vendor
from .economy_coach import ArchiveUnavailable
from .gamedata import GameData, local_game_version
from .library import ItemLibrary
from .service import Session

INSTRUCTIONS = """\
Path of Exile 2 tool map

- Start or switch builds with load_build, new_build (class_name, ascendancy, level), build_history and build_summary. Compare with compare_build or export with export_build.
- Skills and damage: list_skills, set_main_skill, gem_search, gem_info, support_options, gem_whatif and skill_mechanics. For mana, life and buffs use sustainability and config_list. For why a number changed use stat_breakdown or mod_sources.
- Passives and ascendancies: ascendancies, tree_search, tree_node, tree_path, tree_suggest and tree_optimize. Use jewel_sockets to find sockets and evaluate jewels. Use tree_convert for the newest passive tree.
- Gear: parse_item, item_whatif, rank_uniques_for_slot, rank_affixes_for_slot, ideal_rare and item_progression. Find items with base_search, library_uniques and affix_tiers. For crafting use craft_mods and craft_odds, and craft_cost for what an item costs to make.
- Which build to play, or is an idea viable as a league starter: starter_compare ranks saved ideas, starter_check tests one.
- Which skills chain into each other: skill_combos. starter_check with combo measures a chain.
- Progression: build_plan, plan_check and availability_ladder. Follow campaign progress with companion_state, companion_runs and companion_run_report.
- Patch day: data_versions, data_update, patch_diff and refs_check.
- What to craft for profit: gear_demand shows what a build's players wear, craft_profit compares cost and sale price, craft_compare ranks.
- Prices and selling: economy_prices, economy_outlook, economy_advice, economy_arbitrage and sell_tiers. Find items in stash or vendors with stash_search, search_goal_regex and vendor_regex.
- Filters: filter_blocks, filter_edit and filter_simulate. Use filter_plan_new, filter_plan_edit and filter_plan_compile to build campaign stages.

Build recovery. If another session saved a build, export_build still exports this session's last
commit. Use build_history to adopt the shared file or restore by ID. Load or start a build to
replace a damaged shared file. Tree conversion saves its previous tree in build_history. After
upgrading poe2-agent, reconnect the MCP client to start the new server code.

Where the numbers come from. Build numbers (damage, defences, what-if deltas) come from the
Path of Building Community PoE2 calculation engine, run headless. They inherit PoB's model and
its configuration: enemy type, charges, buffs and conditions on the Configuration tab change
results a lot. Before trusting or comparing numbers, look at config_list(set_only=True) and say
which assumptions matter. Item bases and modifier pools come from the RePoE export of the game
files. Gem and skill data come from PoB's copy of the game data.

What PoB does not know. Item lines that PoB cannot parse are listed as unsupportedLines in item
results; they contribute nothing to the numbers, so call them out. Some skills have mechanics PoB
does not calculate. Passive results list those lines in notCalculated. gem_info describes normal
and additional quality effects and flags effects without an engine stat mapping.
skill_mechanics recognises some unsupported complex skills (currently Ember Fusillade style
accumulate-and-release skills) and returns a corrected model with its assumptions. If PoB's DPS for
such a skill differs from skill_mechanics, prefer skill_mechanics and explain why.

PoB shows DPS even when the build cannot pay for the skill. Use sustainability for cost, recovery,
casting uptime, and which buffs sustain depends on. For triggered skills, check whether PoB has a
trigger rate before quoting DPS or spend per second. Compare a single cast with the payable pool,
including Energy Shield when it protects Mana.

Suggested workflow. load_build with the user's PoB code, Build Planner JSON, passive ID list,
build link or file path. Then build_summary. Use list_skills and set_main_skill to pick the skill being
discussed. Pass the stat set label or index as part when the skill has multiple stat sets.
Read the enemy settings with the numbers and use the breakdown for the selected main skill.
For "how do I improve" questions use tree_suggest, tree_optimize, item_whatif and
gem_whatif, which never change the build. tree_optimize answers "is there a better tree for the
same points"; tree_node explains a node and what is near it. Use tree_allocate, equip_item, gem_apply and config_set only when the user
wants the build changed. Item swaps use the pasted quality and report lost item-granted skills and
displaced off-hands. Use carry_over to transfer compatible runes and anoints. Keep explicit gem levels and
check unmet requirements. Use mod_sources to explain where a number comes from.

Passive paths follow PoB's unlocks and one-point jewel or ascendancy effects. If a passive is
unreachable, tree_whatif returns the reason. Only use hypothetical=true for the node in isolation.
Use jewel_sockets for radius coverage or to rank copied jewels by their gain with the socket path.
An explicit "Jewel <id>" slot in item_whatif also includes any points to allocate the socket.
Use ascendancies to browse class passives without a build. For amulets, tree_suggest(source="anoint")
ranks recipes by gain and prices them; max_divine sets a budget. support_options ranks compatible supports for a loaded skill by DPS and
shows mana cost and effect lines. Check sideEffects for cooldown and speed. Supports without a
reliable DPS comparison appear below the ranking. Skills outside the build get families by drop level.
Read warnings in build_summary and in previews that introduce new PoB warnings. When the main
skill deals damage through a minion, use the numbers labeled as minion damage.

Data versions. Several versions of PoB and the game data can be installed side by side
(data_versions). After a patch, data_update installs the new one and keeps the old; refs_check
shows whether reference builds' numbers moved, and patch_diff shows what changed for the loaded
build (numbers, nodes lost in the tree conversion, changed uniques and notables it uses) and in
the game data. Say which version numbers came from when it matters.

Item library. library_uniques, library_unique, affix_tiers and bases_for_class say what items can
exist, their level requirements and where they first drop (campaign zone or waystone tier, from
availability_ladder). For gearing questions use rank_uniques_for_slot (every unique valued in the
build), rank_affixes_for_slot (which affixes matter for a slot), ideal_rare (the best rare that can
roll) and item_progression (the best rare and uniques at each level from campaign to endgame).
Rankings carry compatible runes and anoints by default. item_progression uses the plan-check enemy
preset at each stage. Pick weights to match the goal, such as {"CombinedDPS": 1, "TotalEHP": 0.5}.
Mention lines PoB does not calculate and uniques with a restricted source.

Crafting. craft_mods shows the current addition pool. craft_odds compares currency and omens on
a copied item or a base with explicit tiers. Lead with the lowest comparable cost, then give
the chance of losing a kept affix. When the tool protects existing affixes, lead with the chance
on this one item, then how many such items and how much currency one success takes.
Use detail="full" for the breakdown. Ask for Alt copy when merged affixes have several explanations.
Mention the Craft of Exile cache date and any methods with incomparable costs.

Item filters. The filter_* tools manage .filter files in the game's filter folder. Local filters
are editable; website subscriptions are 'online:NAME' and read-only, so fork one first. Find
blocks with filter_blocks, change them with filter_edit (all-or-none, backed up, filter_undo
reverts), and check the effect with filter_simulate. For a filter that changes as the character
progresses, use a plan: filter_plan_new, filter_plan_edit, then filter_plan_compile and
filter_plan_timeline to show what is visible at each stage. Filters cannot see character
level, only the zone's AreaLevel, so stages are tied to zones and acts. Tell the user to
select the compiled filter in game once and reload it after each compile.

Economy. economy_prices gives today's poe.ninja prices. economy_outlook shows how prices moved
over a whole archived league on a league-day axis (day 0 is launch day): an item's or category's
curve in Divine and in Exalted Orbs, its peak day and a class (sell-fast, slow-fade, dip-recover,
hold, stable; the Divine Orb is the store of value). economy_advice turns that into what to sell
now, what to convert (Exalted to Divine early in a league), what to hold and what to do with
crafting materials (essences, omens, catalysts, desecration and sanctification materials) on a
given league day, with the curve numbers as evidence; pass holdings to judge the player's stash.
poe.ninja keeps no past leagues, so the tool keeps its own archive (economy_archive: status,
refresh, snapshot). Always say how many leagues the advice rests on (reference.leaguesUsed) and
its confidence, and pass on the caveats: with one archived league the shape is low confidence,
and patch 1.0 (2026-12-11, the first free-to-play league) will likely make farmable items lose
value faster and chase items rise faster than the archive shows. craft_log records crafts and
sales and reports expected profit per attempt and per hour, day and night markups that weigh
profit against how long currency waits in listings, and progress toward a Mirror.
economy_arbitrage finds spreads between an item's Divine, Exalted and Chaos prices (spot) and
items whose hourly price moves or cycles enough to trade on (temporal); always say they are
poe.ninja averages to check on the in-game exchange, and that withInflation routes are usually lag.

Campaign runs. The companion (`poe2 companion`, a tablet page) records campaign runs from the game
log. companion_state shows what the player sees now; companion_runs and companion_run_report say
where time went, against one baseline run per act (compact by default; detail="full" for every
zone). The log cannot prove everything: long silences are unknown gaps, a boss heard is not a boss
beaten, and the data is only fresh while a companion server runs (observation.serverRunning). Use
the report to coach: name the biggest losses against the baseline and a concrete change for each.
companion_overrides lists, resets and exports the player's corrections to the zone notes.

Coach mode. To follow a live run and coach the player as they go, read the companion's event
journal in a loop. Agents that can run background commands start
`poe2 runs next-event --since <cursor> --wait 600` in the background; it prints one JSON object
and exits (0 with events, 2 when the wait ended with none), the agent wakes on its exit, comments
and starts it again with the returned cursor. Agents with a line monitor can stream
`poe2 runs follow`; otherwise call companion_next_events with wait_seconds up to 50. Comment in
one or two sentences per event, built on its hints (they are facts the server worked out, such as
levels under the zone, time against the baseline, a must-do boss or unspent points). Do a deeper
analysis with companion_run_report at act_finished, run_finished and after deaths. Stay quiet
when an event adds nothing useful, and when observation shows the game is not running say so
once and wait rather than polling quickly. This works the same for any agent and provider.

Output keys. Common offence keys: CombinedDPS (all damage incl. DoT), TotalDPS (hits), FullDPS (all
skills marked for full DPS), AverageHit, Speed, CritChance. Common defence keys: Life, EnergyShield,
TotalEHP, <Type>MaximumHitTaken, resistances, Armour, Evasion, BlockChance, DeflectChance.
build_output(pattern) lists every key PoB produced.
"""

class PoeMCP(MCPServer):
    async def call_tool(self, name, arguments, context=None):
        try:
            result = await super().call_tool(name, arguments, context)
        except ToolError as exc:
            if not isinstance(exc.__cause__, ValidationError):
                raise
            errors = exc.__cause__.errors(include_url=False, include_input=False)
            details = [f"{'.'.join(map(str, error['loc']))}: {error['msg']}" for error in errors]
            raise ToolError(clean_error("Invalid arguments. " + "; ".join(details))) from exc
        if isinstance(result, CallToolResult):
            for block in result.content:
                if isinstance(block, TextContent) and block.text.startswith(("{", "[")):
                    try:
                        value = json.loads(block.text)
                        if isinstance(value, dict) and "summary" in value:
                            first = {key: value.pop(key) for key in ("summary", "warnings") if key in value}
                            value = {**first, **value}
                        block.text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
                    except ValueError:
                        pass
        return result


mcp = PoeMCP("poe2", instructions=INSTRUCTIONS)
_session: Session | None = None
_gamedata: GameData | None = None
_library: ItemLibrary | None = None
_data_lock = threading.RLock()


def tool(*, read_only: bool = True, destructive: bool = False):
    def register(fn):
        @wraps(fn)
        def invoke(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except (BridgeError, versions.DataVersionError, ArchiveUnavailable, ValueError, KeyError, OSError) as exc:
                if isinstance(exc, OSError):
                    message = exc.strerror or str(exc)
                else:
                    message = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
                raise ToolError(clean_error(str(message))) from exc

        mcp.add_tool(invoke, annotations=ToolAnnotations(read_only_hint=read_only, destructive_hint=destructive))
        return fn
    return register


def session() -> Session:
    global _session, _library
    with _data_lock:
        if _session is None:
            _session = Session()
            atexit.register(_session.close)
        else:
            directory = paths.pob_dir()
            if _session.bridge.pob_dir != directory:
                _session.switch_pob(directory)
                _library = None
        return _session


def gamedata() -> GameData:
    global _gamedata, _library
    with _data_lock:
        directory = paths.repoe_dir()
        if _gamedata is None or _gamedata.directory != directory:
            _gamedata = GameData(directory)
            _library = None
        return _gamedata


def library() -> ItemLibrary:
    global _library
    with _data_lock:
        current, game = session(), gamedata()
        if _library is None:
            _library = ItemLibrary(current, game)
        return _library


def _page(result: dict[str, Any], key: str, limit: int, offset: int) -> dict[str, Any]:
    if not 1 <= limit <= 100 or offset < 0:
        raise ValueError("Limit must be 1 to 100 and offset must be nonnegative.")
    rows = result[key]
    return {**result, key: rows[offset:offset + limit], "total": len(rows), "offset": offset}


# Build ------------------------------------------------------------------------


@tool(read_only=False, destructive=True)
def load_build(source: str) -> dict[str, Any]:
    """Load PoB code/XML or Build Planner JSON, pasted or from a file, or a supported build link.

    Planner passives use game string IDs, gems use metadata IDs, and inclusive level intervals
    become titled PoB stages. A bare JSON list of game or numeric PoB node IDs also works.
    Replaces the current build and reports any entries that could not be mapped.
    """
    return session().load(source)


@tool(read_only=False, destructive=True)
def new_build(class_name: str | None = None, ascendancy: str | None = None, level: int = 1) -> dict[str, Any]:
    """Start an empty build for a class and optional ascendancy at level 1 to 100. Saves the previous build in history."""
    return session().call("new_build", className=class_name, ascendancy=ascendancy, level=level)


@tool(read_only=False, destructive=True)
def build_history(restore: str | None = None) -> dict[str, Any]:
    """List five recoverable builds and any damaged entries. Restore by ID or reload another session's saved build with 'current'."""
    current = session()
    return {"builds": current.history()} if restore is None else current.restore(restore)


@tool()
def compare_build(source: str) -> dict[str, Any]:
    """Compare a PoB code, link, file or planner input with the current build without changing it."""
    current = session()
    with PobBridge(pob_dir=current.bridge.pob_dir) as bridge:
        before = compare.measure(bridge, current.build_xml())
        other = Session(bridge=bridge, persist=False)
        loaded = other.load(source)
        after = compare.measure(bridge, other.build_xml())
    return {"summary": compare.compare_measurements(before, after), "unmapped": loaded.get("unmapped", [])}


@tool(read_only=False, destructive=True)
def tree_convert() -> dict[str, Any]:
    """Convert the current build to the engine's newest passive tree and list allocations lost."""
    return session().call("tree_convert")


@tool()
def build_summary() -> dict[str, Any]:
    """Character, main skill, and the key offence and defence numbers of the current build."""
    current = session()
    result = library().build_summary()
    engine = versions.describe_pob(current.bridge.pob_dir)
    game_version = local_game_version(gamedata().directory)
    warnings = versions.version_warnings({"treeVersion": result["latestTreeVersion"], "gameVersion": game_version})
    if result["treeVersion"] != result["latestTreeVersion"]:
        warnings.insert(0, "This build uses an older passive tree. Use tree_convert to update it and see lost passives.")
    result.update({"engineDate": engine["commitDate"], "gameVersion": game_version, "warnings": warnings})
    return result


@tool()
def build_plan(levels: list[int] | None = None, detail: Literal["brief", "full"] = "brief") -> dict[str, Any]:
    """Plan the loaded build at character levels (defaults to every ten levels).

    Title PoB tree specs, skill sets and item sets with a leading number, Level 12, Lv 30
    or Act 2 (28) to set stage boundaries, including respecs. Untitled specs use their
    PoB order and point budget. A lone tree spec without a canonical Level N title uses inferred allocations.
    Each requested milestone lists changes since the previous milestone and its active totals.
    """
    result = planner.from_session(session()).report(levels)
    if detail == "brief" and levels is None:
        result["stages"] = [{key: value for key, value in row.items()
                             if key in {"level", "counts", "passive_budget", "ascendancy_budget", "weapon_set_budget"}}
                            for row in result["stages"]]
    return result


@tool(read_only=False)
def starter_check(
    skill: str,
    ascendancy: str | None = None,
    minion_skill: str | None = None,
    weapon: str | None = None,
    ascendancy_passives: list[str] | None = None,
    passives: list[str] | None = None,
    supports: list[str] | None = None,
    helpers: list[str] | None = None,
    avoid: list[str] | None = None,
    combo: list[str] | None = None,
    levels: list[int] | None = None,
    defence_weight: float = 1.0,
    name: str | None = None,
    notes: str | None = None,
    detail: Literal["brief", "full"] = "brief",
) -> dict[str, Any]:
    """Is this build direction viable as a league starter on cheap campaign gear?

    Give a main skill (a gem, or a skill the ascendancy grants) and an ascendancy. Without an ascendancy
    every one that fits the gem is tried and ascendancyOptions ranks them. For a minion,
    minion_skill names the skill it uses, for example "Kelari's Deception" with skill "Kelari, the
    Tainted Sands". Whatever you leave out is chosen for you at each level (default 28, 50 and 68):
    weapon type, the two single-modifier items that help most, supports, helper skills such as curses,
    offerings or one of each minion, ascendancy passives and the passive tree. Anything you name is
    used as given, and avoid lists passives never to take. worksWith names skills made for the main one,
    which PoB cannot value. A higher defence_weight spends more passives on survival, and 0.3 goes for damage. The
    chosen tree is only a start: naming the passives you would take often gives more.

    combo names the skills used before every main skill to set it up, for example ["Orb of Storms"] for
    Arc, or ["auto"] to try every one that can, with a third skill where one is not enough. The main skill is then calculated set up, and rotation
    has the damage of each skill per round, in the order you name them. A round lasts until the setup can
    be ready again. Debuffs that a setup leaves, such as Shock, Exposure or Broken Armour, count for any main
    skill. A setup can carry a support gem that brings a debuff, as "Pounce + Mark for Death". Find such chains
    with skill_combos.

    steps shows how much each part adds, so you can see what carries the build. The result is saved
    under name for starter_compare, and builds holds a file per level for load_build. The loaded
    build does not change. Takes half a minute, or two minutes without an ascendancy. Read assumptions before quoting numbers. It is
    for starters, not for endgame builds that depend on crafted gear, uniques or interactions. Look
    online for players using the idea before advising it, since PoB says nothing about clear or feel.
    """
    result = starter.check(
        paths.pob_dir(), gamedata(), ascendancy=ascendancy, skill=skill, minion_skill=minion_skill, weapon=weapon,
        ascendancy_passives=ascendancy_passives, passives=passives, supports=supports, helpers=helpers, levels=levels, avoid=avoid,
        combo=combo, defence_weight=defence_weight, name=name, notes=notes)
    return result if detail == "full" else starter.brief(result)


@tool()
def skill_combos(skill: str | None = None, state: str | None = None, ascendancy: str | None = None, weapon: str | None = None,
                 length: int = 3, limit: int = 12) -> dict[str, Any]:
    """Which skills chain into each other: Essence Drain then Contagion, Ice Nova then Navira's Fracturing then Snap.

    Read from the game texts: one skill leaves something (a Frozen enemy, an Infusion, a Charge, gas, a
    Corpse) that another one uses. With skill: what goes before and after it, and chains of up to length
    skills (2 to 4). A list inside a chain means any of these. startsOverThrough means the last skill sets up
    the first again. Without skill: every state with the skills that make and use it. Narrow with
    ascendancy (also its granted skills only), weapon (class) or state.

    This says what fits together, not how strong it is. Measure promising ones with starter_check and combo.
    Supports, passives and uniques that chain skills are not in it.
    """
    return combos.find(paths.pob_dir(), skill, state=state, ascendancy=ascendancy, weapon=weapon, length=length, limit=limit)


@tool()
def starter_compare(query: str | None = None, source: Literal["direction", "scan"] | None = None, limit: int = 15,
                    name: str | None = None) -> dict[str, Any]:
    """Find a league starter: rank every saved starter result, viable ones with the most damage first.

    Holds the directions checked with starter_check and, once `poe2 starter scan` has run, every
    ascendancy skill and gem tried at one level. Use query to filter by the direction, its skill text,
    items, gems or passives. Check promising scan rows with starter_check at all levels before advising.
    Pass name to read one saved result in full.
    """
    return starter.saved(name) if name else starter.compare(limit, query, source)


@tool()
def plan_check(levels: list[int] | None = None, preset: str | None = None,
               gear: Literal["auto", "none"] = "auto", detail: Literal["brief", "full"] = "brief") -> dict[str, Any]:
    """Calculate damage, defence, Mana sustain and Spirit at the loaded build's plan stages.

    Defaults to authored stage levels (or milestones for inferred plans) and the enemy preset
    for each stage's campaign chapter or early maps. Use preset to override all stages,
    for example act3-boss or maps-t5. Estimated enemy hits are generic and per damage type.
    Gear "auto" fills sparse sets with a rough campaign baseline. "none" disables that assumption.
    """
    result = checks.check(session(), levels, preset, gear=gear)
    if detail == "brief":
        result.pop("campaign_gear_table", None)
        result["presets"] = list(result["presets"])
    return result


@tool(read_only=False)
def build_plan_export(name: str | None = None, write: bool = True, gear: Literal["auto", "none"] = "auto") -> dict[str, Any]:
    """Export the loaded build plan as a game .build file, with a backup when replacing it.

    Use write=False to preview the Build JSON. Tree, skill and item stage titles can use
    Level 12, Lv 30, Act 2 (28) or a leading number. Untitled tree specs use the point budget.
    Companion checks use a campaign gear estimate for sparse sets. Gear "none" disables the estimate.
    """
    return checks.export(session(), name, write=write, gear=gear)


@tool()
def build_output(pattern: str | None = None, include_weapon_hands: bool = False) -> dict[str, Any]:
    """Every number PoB calculated for the main skill and character, filtered by a regex on the key names."""
    return session().output(pattern, include_weapon_hands)


@tool()
def export_build() -> dict[str, str]:
    """The current build as a PoB code the user can import into Path of Building."""
    return {"code": session().export_code()}


@tool()
def stat_breakdown(stat: str | None = None) -> dict[str, Any]:
    """Break down a stat for the main skill. Omit stat to list available breakdowns."""
    return session().call("breakdown", stat=stat)


@tool()
def mod_sources(name: str, mod_type: str | None = None, scope: str = "skill") -> dict[str, Any]:
    """Every modifier contributing to an internal PoB mod name, with its source.

    name: PoB mod name such as Damage, FireDamage, CritChance, Life, Armour, ElementalResist.
    mod_type: BASE, INC, MORE or FLAG (all types when omitted).
    scope: skill (the main skill's view, default), player, or enemy.
    """
    return session().call("mod_sources", name=name, type=mod_type, scope=scope)


# Skills -----------------------------------------------------------------------


@tool()
def list_skills() -> dict[str, Any]:
    """Socket groups with their gems, active skills and skill parts. Shows which one is the main skill."""
    return session().call("skills")


@tool(read_only=False, destructive=True)
def set_main_skill(group: int, active_skill: int | None = None, part: int | str | None = None,
                   stat_set: int | str | None = None, minion_skill: int | str | None = None) -> dict[str, Any]:
    """Choose the group and active skill by index. Select a stat set by label or 1-based index.

    minion_skill picks which of a minion's own skills is calculated, by name or index from
    list_skills, such as Kelari's Deception. A stat set then belongs to that minion skill.
    """
    return session().call("set_main_skill", group=group, activeSkill=active_skill, part=part, statSet=stat_set,
                          minionSkill=minion_skill)


@tool()
def all_skills_dps() -> dict[str, Any]:
    """Damage numbers for each active skill, its selectable stat sets and each skill its minion can use."""
    return session().call("all_skills")


@tool()
def skill_mechanics(
    embers_per_cast: int | None = None,
    max_embers: int | None = None,
    duration: float | None = None,
    cast_time: float | None = None,
    shard_chance_pct: float | None = None,
    shard_extra_embers: int | None = None,
    shard_stacking: bool | None = None,
    list_models: bool = False,
) -> dict[str, Any]:
    """Model mechanics PoB does not calculate for the main skill, such as Ember Fusillade volleys.

    Returns full volley damage, time to build a full volley from zero, sustained DPS by volley size,
    mana cost over the volley cycle, and how that compares with PoB's DPS. Wildshards I/II and Sione's
    Temper on the skill are detected: their procs add Embers at once, so the result includes the expected,
    median and 90th percentile casts and seconds to a full volley, and the full distribution.
    Optional arguments override what was read from PoB (shard_chance_pct is per cast, or per Wildshard
    stack when shard_stacking is true; shard_extra_embers is Embers added per proc, default 8).
    """
    if list_models:
        return {"models": mechanics.describe_models()}
    return session().skill_mechanics(
        embers_per_cast=embers_per_cast,
        max_embers=max_embers,
        duration=duration,
        cast_time=cast_time,
        shard_chance_pct=shard_chance_pct,
        shard_extra_embers=shard_extra_embers,
        shard_stacking=shard_stacking,
    )


@tool()
def sustainability(scan_config: bool = True) -> dict[str, Any]:
    """Can the build keep casting its main skill? Mana, Life and Energy Shield spend per second against
    regeneration, leech and recoup, seconds and casts until empty, and the casting uptime recovery supports.

    Also models mana-spend mechanics: Arcane Surge support uptime from the spend rate (with the DPS it
    adds), and Sigil of Power stages over its duration (time to max stages and time-averaged DPS).
    With scan_config, each enabled buff or condition on the Configuration tab is switched off in turn
    to show which assumptions the sustain depends on.
    """
    return session().sustain(scan_config=scan_config)


@tool()
def gem_info(name: str, level: int | None = None, raw: bool = False) -> dict[str, Any]:
    """Gem level lines, attribute requirements, and normal and additional quality effects. Raw includes stat IDs."""
    return session().call("gem_info", name=name, level=level, raw=raw)


@tool()
def gem_search(query: str, support: bool | None = None, limit: int = 40) -> dict[str, Any]:
    """Find gems whose name, description or tags contain the text. support=True for supports only."""
    return session().call("gem_search", query=query, support=support, limit=limit)


@tool()
def support_options(skill: str | None = None, level: int | None = None, limit: int = 20,
                    offset: int = 0) -> dict[str, Any]:
    """Rank compatible supports by DPS gain and show mana cost, or browse families for a skill outside the build.

    Omit skill for the main skill. Level filters by known drop levels.
    """
    return planner.support_options(session(), skill, level, limit=limit, offset=offset)


@tool()
def gem_whatif(
    group: int,
    add: list[str] | None = None,
    remove: list[str] | None = None,
    set_levels: list[dict[str, Any]] | None = None,
    metrics: list[str] | None = None,
    detail: Literal["brief", "full"] = "brief",
) -> dict[str, Any]:
    """Try gem changes in a socket group without keeping them, and report what changes.

    Add by name or ID. If a name belongs to a skill and a support, a group with an active skill
    picks the support. The result lists the gem IDs chosen. Remove by name or ID.
    set_levels: [{"name": ..., "level": ..., "quality": ..., "enabled": ...}]. PoB sets granted skill levels.
    """
    return session().call("gem_whatif", group=group, add=add, remove=remove, set=set_levels, metrics=metrics, detail=detail)


@tool(read_only=False, destructive=True)
def gem_apply(
    group: int,
    add: list[str] | None = None,
    remove: list[str] | None = None,
    set_levels: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Change gems and save. A shared skill/support name picks the support in a group with an active skill. Gem IDs override this rule."""
    return session().call("gem_apply", group=group, add=add, remove=remove, set=set_levels)


@tool(read_only=False)
def add_socket_group(text: str, make_main: bool = False) -> dict[str, Any]:
    """Add one gem per line. Use a bare name for the highest level allowed, or 'Fireball 20/0 1'."""
    return session().call("add_socket_group", text=text, makeMain=make_main)


@tool(read_only=False, destructive=True)
def remove_socket_group(group: int) -> dict[str, Any]:
    """Remove a socket group by index."""
    return session().call("remove_socket_group", group=group)


# Passive tree -----------------------------------------------------------------


@tool()
def ascendancies(name: str | None = None, class_name: str | None = None) -> dict[str, Any]:
    """List ascendancies by class, or give a named ascendancy's passives and prerequisites. Works without a build."""
    return session().call("ascendancies", name=name, className=class_name)


@tool()
def tree_allocated(notables_only: bool = False, limit: int = 30, offset: int = 0) -> dict[str, Any]:
    """List allocated nodes. Use limit and offset to page through the tree."""
    result = session().call("tree_allocated", notablesOnly=notables_only)
    return _page(result, "nodes", limit, offset)


@tool()
def tree_search(query: str, node_type: str | None = None, limit: int = 20) -> dict[str, Any]:
    """Find passive nodes by name or stat text, with optional type filter.

    Hits show stats, path cost, a short region and any unlock note. Use tree_node for full detail.
    """
    return session().call("tree_search", query=query, type=node_type, limit=limit)


@tool()
def tree_suggest(
    metrics: list[str] | None = None,
    max_cost: int = 3,
    node_types: list[str] | None = None,
    include_ascendancy: bool = False,
    limit: int = 15,
    attribute: Literal["Str", "Dex", "Int"] | None = None,
    source: Literal["tree", "anoint"] = "tree",
    max_divine: float | None = None,
    query: str | None = None,
    league: str | None = None,
) -> dict[str, Any]:
    """Rank reachable passives by gain per point or anoints by gain with recipes and prices.

    The first PoB metric ranks (default CombinedDPS). FullDPS uses skills marked for full DPS.
    max_cost limits path length in points for source="tree". For source="anoint", max_divine is the
    budget for all three emotions, query filters name and stat text, and bestByPrice lists the best
    gain at each lower price. Prices are poe.ninja's for league (default the current one).
    """
    if source == "anoint":
        from . import anoints

        return anoints.suggest(session().call, metrics, limit, max_divine, query, league)
    if max_divine is not None or query or league:
        raise ValueError('max_divine, query and league need source="anoint". Use tree_search to find passives by text.')
    return session().call(
        "tree_suggest",
        metrics=metrics,
        maxCost=max_cost,
        types=node_types,
        includeAscendancy=include_ascendancy,
        limit=limit,
        attribute=attribute,
        source=source,
    )


@tool()
def tree_whatif(
    add: list[str] | None = None,
    remove: list[str] | None = None,
    metrics: list[str] | None = None,
    attribute: Literal["Str", "Dex", "Int"] | None = None,
    hypothetical: bool = False,
    detail: Literal["brief", "full"] = "brief",
) -> dict[str, Any]:
    """Preview passive changes by ID or name. Hypothetical values nodes alone, ignoring paths and prerequisites."""
    return session().call(
        "tree_whatif", add=add, remove=remove, metrics=metrics, attribute=attribute, hypothetical=hypothetical, detail=detail
    )


@tool()
def tree_node(node: str, radius: int = 4) -> dict[str, Any]:
    """Inspect a passive by exact name, PoB ID or game ID.

    Includes tree coordinates, nearest class starts and sector, named connections, active class
    variants, attribute choices, jewel radii, anoint recipe, prerequisites and path from the build.
    The radius argument lists nearby notables, keystones and sockets by graph steps.
    """
    return session().call("tree_node", node=node, radius=radius)


@tool()
def tree_path(to: str, from_node: str | None = None) -> dict[str, Any]:
    """Find PoB's cheapest route from the allocated tree or an explicit source node.

    Use exact names, PoB IDs or game IDs. Cost counts new allocations, and unlocks
    require their prerequisite nodes to be allocated in the loaded build.
    """
    return session().call("tree_path", to=to, **{"from": from_node})


@tool(read_only=False, destructive=True)
def tree_grow(
    targets: list[str | int],
    base: str | None = None,
    final: str | list[str | int] | None = None,
    hold_keystones_until: int | None = None,
    apply: bool = False,
) -> dict[str, Any]:
    """Grow a passive tree toward ordered targets using campaign and ascendancy point budgets.

    Base defaults to the current tree or accepts an exact spec title. Final is an optional
    spec title or complete list of nodes that limits the routes and defines the eventual respec.
    Returns a base and staged changes. Apply replaces the tree specs with the completed schedule.
    """
    return tree_growth.grow(session(), targets, base, final, hold_keystones_until, apply)


@tool(read_only=False, destructive=True)
def tree_optimize(
    metrics: list[str] | None = None,
    max_loss_pct: float = 0.0,
    max_respec: int = 12,
    max_steps: int = 6,
    max_seconds: float = 20,
    max_remove: int = 4,
    max_cost: int = 5,
    apply: bool = False,
    attribute: Literal["Str", "Dex", "Int"] | None = None,
) -> dict[str, Any]:
    """Search for a nearby tree with the same number of points that does better.

    Local search: each step swaps a small removable branch (up to max_remove points) for a reachable
    path (up to max_cost points), evaluating the swap together in PoB, and keeps the best swap. The first
    metric is maximised; the other metrics are guarded and may not drop more than max_loss_pct percent
    below the starting tree. max_respec caps the total points refunded. Returns each move, a respec plan
    (nodes to remove and add) and before/after numbers. The build is left unchanged unless apply=True.
    Travel passives use PoB's current attribute choice unless you specify Str, Dex or Int.
    max_seconds is the search budget, including time reserved for swap tests.
    """
    return session().call(
        "tree_optimize",
        metrics=metrics,
        maxLossPct=max_loss_pct,
        maxRespec=max_respec,
        maxSteps=max_steps,
        maxSeconds=max_seconds,
        maxRemove=max_remove,
        maxCost=max_cost,
        apply=apply,
        attribute=attribute,
    )


@tool(read_only=False, destructive=True)
def tree_allocate(
    add: list[str] | None = None,
    remove: list[str] | None = None,
    attribute: Literal["Str", "Dex", "Int"] | None = None,
    weapon_set: Literal[0, 1, 2] | None = None,
) -> dict[str, Any]:
    """Apply passive changes by ID or name. Weapon set 0 is shared, 1 or 2 specializes eligible nodes."""
    return session().call("tree_alloc", add=add, remove=remove, attribute=attribute, weaponSet=weapon_set)


# Items ------------------------------------------------------------------------


@tool()
def list_items() -> dict[str, Any]:
    """Equipped items and jewels with full text and any lines PoB does not understand."""
    return session().call("items")


@tool()
def parse_item(text: str) -> dict[str, Any]:
    """Parse item text (as copied in game with Ctrl+C) and show which lines PoB understands."""
    return session().call("parse_item", text=text)


@tool()
def item_whatif(
    text: str, slot: str | None = None, metrics: list[str] | None = None,
    detail: Literal["brief", "full"] = "brief", carry_over: bool = False,
) -> dict[str, Any]:
    """Compare the build with an item swapped into a slot (default: the item's natural slot), without keeping it.

    For a jewel, omit slot to use the best compatible allocated tree socket. Use "Jewel <id>"
    to value a specific socket, including any points to reach it.
    """
    return session().call("item_whatif", text=text, slot=slot, metrics=metrics, detail=detail, carryOver=carry_over)


@tool()
def jewel_sockets(
    jewel: str | None = None, metrics: list[str] | None = None, socket: int | str | None = None
) -> dict[str, Any]:
    """List socket coverage or rank the top eight sockets for copied jewel text. Pass a socket ID for detail."""
    return session().call("jewel_sockets", jewel=jewel, metrics=metrics, socket=socket)


@tool(read_only=False, destructive=True)
def equip_item(text: str, slot: str | None = None, carry_over: bool = False) -> dict[str, Any]:
    """Equip pasted gear. Set carry_over to transfer compatible runes and anoints."""
    return session().call("equip_item", text=text, slot=slot, carryOver=carry_over)


@tool(read_only=False)
def vendor_regex(level: int, profile: str | None = None, copy: bool = False) -> dict[str, Any]:
    """Build a quoted PoE2 vendor/stash search for a character's level. Copy only on request.

    profile defaults to vendor.profile in the user's settings (sorceress-campaign unless changed)."""
    search = vendor.vendor_search(level, profile)
    result: dict[str, Any] = {"regex": search.regex, "band": search.band}
    if copy:
        error = vendor.copy_to_clipboard(search.regex)
        result["copied"] = error is None
        if error:
            result["warning"] = error
    return result


@tool(read_only=False)
def trade_targets(enable: list[str] | None = None, disable: list[str] | None = None) -> list[dict]:
    """List targets or set legacy preferences for manually started bulk studies. This does not enqueue work."""
    from . import trade_study

    return trade_study.targets(enable, disable)


@tool(read_only=False)
def trade_study(kind: str, variant: str | None = None, league: str | None = None,
                budget: int = 400, ttl_hours: float = 24, run: bool = False,
                bulk_ceiling: float = 10.0) -> dict[str, Any]:
    """Plan a manual bulk study using legacy target preferences. Set run=true to start it in the background."""
    from . import trade_study as bulk_trade

    bulk_trade.validate_bulk_ceiling(bulk_ceiling)
    plans = bulk_trade.plan(kind, variant, budget)
    result = bulk_trade.describe(plans)
    if run and plans:
        return bulk_trade.start_background(kind, variant, league=league, budget=budget,
                                           ttl_hours=ttl_hours, plans=plans, bulk_ceiling=bulk_ceiling)
    return result


@tool()
def sell_tiers(kind: str | None = None, variant: str | None = None,
               league: str | None = None, history: bool = False) -> dict[str, Any]:
    """Read saved bulk sell tiers and study progress without making market requests.

    Legacy: stash_bands gives the same tiers as sell bands (lowest band about 0.5 divine)."""
    from . import trade_study

    return trade_study.sell_tiers(kind, variant, league=league, history=history)


@tool()
def list_search_goals() -> dict[str, Any]:
    """List built-in and saved item searches, the selected goal, and the global tier depth."""
    return search_goals.SearchGoals().listing()


@tool(read_only=False)
def search_goal_regex(
    goal: str | None = None, spec: dict[str, Any] | None = None, copy: bool = False,
) -> dict[str, Any]:
    """Generate a PoE2 stash/vendor search. Omit goal and spec for the selected goal.

    Legacy: stash_search builds task-based searches (crafting bases, keep, sell, trash) from the
    shared stash rules; use this one for saved custom goals.

    An ad-hoc spec has item_class, optional base, stats, exclude, item_level (default
    82), and depth (1–3, otherwise follows the companion). Stats and exclude are lists
    of mod IDs, group or stat IDs, or friendly keys. Nest a list for alternatives.
    """
    result = search_goals.SearchGoals(search_goals.game_data()).compile(goal, spec)
    if copy:
        error = vendor.copy_to_clipboard(result["regex"]) if result["regex"] else "No search to copy"
        result["copied"] = error is None
        if error:
            result["warning"] = error
    return result


@tool(read_only=False)
def stash_search(item_class: str, intent: str, variant: str | None = None, stage: str | None = None,
                 element: str | None = None, copy_card: int | None = None) -> dict[str, Any]:
    """Stash searches for one task, from the shared stash rules (data/stash_rules.yaml).

    item_class: ring, amulet, belt, wand, staff, focus, jewel, tablet or waystone. intent: craft
    (crafting bases), keep (for the build in stash.archetype), sell or trash; "check" returns the
    valuable-as-is searches to run first (item_class is then ignored). variant: a base such as
    Breach Ring or Sapphire, a tablet type such as Breach (required for tablets) or a waystone tier.
    stage: early or late (default: stash.league_stage). element narrows wand and staff spell levels.
    Each card is one in-game search (at most 250 characters) with what it accepts and skips, and
    the open questions it depends on. copy_card (1 is the first) copies that card's search; copy
    only when the user asks."""
    from . import search_plan

    data = search_goals.game_data()
    if intent == "check":
        result = search_plan.check_first(data, stage)
    else:
        result = search_plan.plan(data, search_plan.item_class(item_class), intent, stage, element=element,
                                  variant=variant)
    if copy_card is not None:
        cards = result["cards"]
        if not 1 <= copy_card <= len(cards):
            raise ValueError(f"copy_card must be from 1 to {len(cards)}")
        error = vendor.copy_to_clipboard(cards[copy_card - 1]["regex"])
        result["copied"] = error is None
        if error:
            result["warning"] = error
    return result


@tool()
def stash_bands(item_class: str, variant: str | None = None) -> dict[str, Any]:
    """Sell bands from today's saved trade studies, highest price first, without market requests.

    item_class: ring, amulet, jewel, tablet or waystone; variant: a base, tablet type or waystone
    tier. Each band has a stash search, the price to list at, its sample size and how fresh the
    study is. The lowest band lists at about 0.5 divine (a whole number of exalted orbs); cheaper
    tiers are left out. Jackpots and thin probes are listed to price individually."""
    from . import search_plan, stash_bands as bands

    return bands.bands(search_plan.item_class(item_class), variant)


@tool()
def base_search(query: str, item_class: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
    """Find item bases by name: class, tags, implicits, base properties and requirements."""
    return gamedata().find_bases(query, item_class, limit)


@tool()
def mods_for_base(
    base: str,
    item_level: int = 82,
    kinds: list[str] | None = None,
    query: str | None = None,
    include_essence_only: bool = False,
) -> dict[str, Any]:
    """Every modifier that can roll on an item base at an item level, grouped into families with tiers.

    kinds defaults to prefix and suffix; corrupted and other generation types can be requested.
    PoE2's game files do not include roll weights, so this says what can roll, not how often.
    """
    return gamedata().mods_for_base(base, item_level, tuple(kinds or ("prefix", "suffix")), query, include_essence_only)


@tool()
def mod_search(query: str, domain: str | None = "item", limit: int = 30) -> list[dict[str, Any]]:
    """Find modifiers by text or id, with where they can spawn."""
    return gamedata().search_mods(query, domain, limit)


# Item library --------------------------------------------------------------------


@tool()
def library_uniques(
    query: str | None = None, slot: str | None = None, max_level: int | None = None, limit: int = 25
) -> dict[str, Any]:
    """Search every unique by name, base or modifier text, optionally for one slot and wearable by a level.

    Each result has its current-variant lines, level requirement, where its base starts dropping,
    any restricted source (a boss or encounter), and lines PoB does not calculate.
    """
    return library().uniques(query, slot, max_level, limit)


@tool()
def library_unique(name: str, roll: float = 1.0) -> dict[str, Any]:
    """One unique in full, with availability and item text at a roll (0 worst, 1 best) for item_whatif."""
    return library().unique(name, roll)


@tool()
def affix_tiers(
    base: str,
    item_level: int = 100,
    query: str | None = None,
    kinds: list[str] | None = None,
    include_essence_only: bool = False,
    limit: int = 15,
    offset: int = 0,
) -> dict[str, Any]:
    """Modifier families on a base with every tier, item level, first drop area and wear level."""
    result = library().affix_tiers(base, item_level, query, tuple(kinds or ("prefix", "suffix")), include_essence_only)
    return _page(result, "families", limit, offset)


@tool()
def craft_mods(
    item: str | dict[str, Any],
    item_level: int | None = None,
    query: str | None = None,
    side: Literal["prefix", "suffix"] | None = None,
    method: str | None = None,
    detail: Literal["compact", "full"] = "compact",
) -> dict[str, Any]:
    """Show what can fill an open slot on this item. Example method: greater-exalt.

    item is a base name, copied item text (hold Alt) or {"base": "Sapphire Ring", "item_level": 82,
    "rarity": "rare", "mods": ["cold res T2"]}.
    """
    from . import crafting_tools

    return crafting_tools.craft_mods(search_goals.game_data(), item, item_level, query, side, method, detail)


@tool()
def craft_odds(
    item: str | dict[str, Any],
    want: list[str],
    match: Literal["all", "any"] = "all",
    keep: list[str] | None = None,
    methods: list[str] | None = None,
    fractured: list[str] | None = None,
    league: str | None = None,
    detail: Literal["compact", "full"] = "compact",
) -> dict[str, Any]:
    """Compare crafting odds, kept-affix risk and cached costs of every chaos, exalt, annul and omen method.

    item as in craft_mods. want: ["lightning res T2", ">=40% cold resistance"], a tier means that tier or
    better. keep and fractured name modifiers on the item. Example method: greater-chaos+whittling.
    """
    from . import crafting_tools

    return crafting_tools.craft_odds(search_goals.game_data(), item, want, match, keep, methods, fractured, league, detail)


@tool()
def craft_plan(
    item: str | dict[str, Any],
    want: list[str],
    methods: list[str] | None = None,
    item_level: int | None = None,
    fractured: list[str] | None = None,
    detail: Literal["compact", "full"] = "compact",
) -> dict[str, Any]:
    """Plan a rare: wanted modifiers hardest first, which need an essence, desecration (and which Abyssal lord's
    omen), a rune or cannot roll, which need a rune that opens another pool (Kolr's Hunt opens Marksman
    modifiers on gloves), the minimum item level, a suggested order, and which blocker helps the next rolls.

    item as in craft_mods; give its current mods to compare blockers, such as {"base": "Sapphire Ring",
    "item_level": 82, "mods": ["maximum mana T1", "dexterity T8"]}. Add "runes": ["Kolr's Hunt"] when such
    a rune is socketed. want as in craft_odds. Blockers are
    a revealed desecrated modifier or a Perfect essence's, scored by the odds of each method (default
    chaos and greater chaos with whittling, and greater chaos with the erasure omen of the side to roll).
    """
    from . import craft_plan as plans

    return plans.craft_plan(search_goals.game_data(), paths.pob_dir(), item, want, methods, item_level, fractured, detail)


@tool()
def gear_demand(builds: list[str], item_class: str | None = None) -> dict[str, Any]:
    """What do players of a build wear in each slot? Bases, uniques and modifiers with their usual rolls.

    builds are Path of Building codes, pobb.in or poe.ninja PoB links, or files, up to 30. poe.ninja does
    not let tools read its characters, so ask the user to export a few characters of the ascendancy and
    skill there, or use links from guides. Each modifier has a want text for craft_profit.
    """
    from . import craft_profit as crafts

    return crafts.demand(paths.pob_dir(), gamedata(), builds, item_class)


@tool()
def craft_cost(
    item: str,
    want: list[str],
    have: list[str] | None = None,
    fractured: bool = False,
    rarity: Literal["magic", "rare"] | None = None,
    item_level: int = 82,
    quality: Literal["top", "good", "decent", "any"] = "good",
    base_price: float = 0.02,
    league: str | None = None,
) -> dict[str, Any]:
    """Roughly what would it cost to craft this? Use this first for any crafting cost question.

    Plain words work. item is a base or a kind of item: "ring", "energy shield boots", "quarterstaff". want
    takes "life", "80+ life", "+3 minion skills", "flat phys", "% physical damage", "fire res T2", "two
    resistances", "cold res or fire res", "2 of fire res, cold res, chaos res". Without a number or tier,
    quality decides: good is the best third of the tiers, decent the best two thirds. Check understood, which
    says what each wish was taken for, and tell the player.
    For a base the player already has, put its modifiers worth keeping in have, and set fractured if the first
    one is. Costs are in Divine Orbs for one finished item, failed bases included: average, what half of the
    tries stay under and what nine of ten stay under. ifYouFindCheapBases says when buying bases that
    already have a modifier is better. No trade site and nothing is saved. Takes 5 to 30 seconds. For what the
    item sells for use craft_profit, for the next click on an item use craft_odds.
    """
    from . import craft_cost as costs

    return costs.estimate(search_goals.game_data(), item, want, have=have, fractured=fractured, rarity=rarity,
                          item_level=item_level, quality=quality, base_price=base_price, league=league)


@tool(read_only=False)
def craft_profit(
    base: str,
    item_level: int,
    want: list[str],
    recipe: str | list[dict[str, Any]] | None = None,
    sell_price: float | None = None,
    base_price: float | None = None,
    league: str | None = None,
    name: str | None = None,
    detail: Literal["brief", "full"] = "brief",
) -> dict[str, Any]:
    """Is this item worth crafting to sell? Cost per finished item, asking price now, profit and return.

    want uses texts from gear_demand (">=28 Adds # to # Cold Damage to Attacks") or craft_odds selectors
    ("fire resistance T3"), and the plain words of craft_cost, where a good roll is meant. accepts shows
    what was understood. Put the modifier a bought base should already have first. Modifiers from perfect
    essences and desecration work too. Without recipe, every known way is simulated and the cheapest leads:
    slamming, chaos, essence with a bone and exalts, and fracturing with whittling and bones. A recipe is a
    name from craft_recipes or steps, described there.
    It must end with a rare item. A minimum such as >=28 counts lower rolls as misses. breakEvenBase
    is the most a base may cost. A base nobody lists is priced at what rolling it yourself costs, so read the notes: finding one cheaper lowers the cost. Simulating takes half a minute. Prices are in Divine Orbs.
    Give sell_price and base_price to skip the trade site, which is slow on purpose: two to five searches,
    half a minute apart. base_price is for the base the recipe buys, or a normal base without a recipe. Results are saved for craft_compare.
    """
    from . import craft_profit as crafts

    try:
        result = crafts.evaluate(search_goals.game_data(), base, item_level, want, recipe=recipe, sell_price=sell_price,
                                 base_price=base_price, league=league, name=name)
        return result if detail == "full" else crafts.brief(result)
    except (crafts.TradeError, economy.FetchError) as exc:
        raise ValueError(f"{exc} Give sell_price and base_price to calculate without the trade site.") from exc


@tool()
def craft_compare(query: str | None = None, league: str | None = None, limit: int = 20) -> dict[str, Any]:
    """Rank the saved craft_profit results by return on what they cost."""
    from . import craft_profit as crafts

    return crafts.compare(limit, query, league)


@tool(read_only=False)
def craft_recipes(save: str | None = None, steps: list[dict[str, Any]] | None = None, delete: str | None = None) -> dict[str, Any]:
    """List the crafting recipes, save how the player crafts under a name with steps, or delete an own one.

    The first step can be the base to buy: {"buy": "rare", "with": 1, "mods": 4} has the first wanted modifier
    and four in all. Add "fractured": true when that one is fractured already. Without it the base is normal. Every other step has use, once: a craft_odds method, an
    essence name, essence or perfect-essence (the one that gives a wanted modifier), fracture, or desecrate
    (also ancient-desecrate and gnawed-desecrate). Add omens with +, as in chaos+whittling or
    desecrate+side+lord+echoes. +side picks the side omen that helps, +fill the side to fill up first, +lord the
    Abyssal lord with a wanted modifier, +echoes a second reveal. A list of methods takes the first one that
    cannot lose a wanted modifier. Chaos in a list waits until the other side is full.
    until repeats the step until that many wanted modifiers are on the item, "all", or "rest" (all but the one
    left for the last bone). mods repeats until the item has that many modifiers. max limits the uses. When
    until fails, a new base is started unless restart is false. Repeating desecrate uses an Omen of Light and
    an annulment each time.
    """
    from . import craft_profit as crafts

    if save and delete:
        raise ValueError("Save or delete, not both.")
    if save:
        if not steps:
            raise ValueError("Give the steps to save.")
        crafts.save_recipe(save, steps)
    elif delete:
        crafts.save_recipe(delete, None)
    return {"recipes": crafts.recipes()}


@tool()
def bases_for_class(item_class: str, max_level: int | None = None, limit: int = 25, offset: int = 0) -> dict[str, Any]:
    """Item bases in drop-level order. Use limit and offset to page through the class."""
    return _page({"bases": library().bases_for_class(item_class, max_level)}, "bases", limit, offset)


@tool()
def availability_ladder() -> dict[str, Any]:
    """Area levels of each act and the waystone mapping that availability answers are based on."""
    return library().availability()


@tool()
def rank_uniques_for_slot(
    slot: str,
    max_level: int | None = None,
    metrics: list[str] | None = None,
    weights: dict[str, float] | None = None,
    roll: float = 1.0,
    limit: int = 15,
    carry_over: bool = True,
) -> dict[str, Any]:
    """Value every unique that fits a slot against the item equipped there, best first. Never changes the build.

    weights maps output keys to weights on their percent change, for example
    {"CombinedDPS": 1, "TotalEHP": 0.5}; the default ranks by the first metric.
    """
    return library().rank_uniques(slot, max_level, metrics, weights, roll, limit, carry_over)


@tool()
def rank_affixes_for_slot(
    slot: str,
    base: str | None = None,
    item_level: int = 82,
    character_level: int | None = None,
    metrics: list[str] | None = None,
    weights: dict[str, float] | None = None,
    roll: float = 1.0,
    limit: int = 20,
    carry_over: bool = True,
) -> dict[str, Any]:
    """Value each modifier family's best available tier for a slot, one at a time on a blank base.

    This is a stat-weight table for the slot: which affixes the build gains most from.
    """
    return library().rank_affixes(slot, base, item_level, character_level, metrics, weights, roll, limit, carry_over)


@tool()
def ideal_rare(
    slot: str,
    base: str | None = None,
    item_level: int = 82,
    character_level: int | None = None,
    metrics: list[str] | None = None,
    weights: dict[str, float] | None = None,
    roll: float = 1.0,
    required: list[str] | None = None,
    carry_over: bool = True,
) -> dict[str, Any]:
    """Choose a high-scoring rare for a slot and compare it with the equipped item.

    required names modifier groups or text that must be on the item, such as a resistance.
    """
    return library().ideal_rare(slot, base, item_level, character_level, metrics, weights, roll,
                                required=required, carry_over=carry_over)


@tool()
def item_progression(
    slot: str,
    base: str | None = None,
    stages: list[int] | None = None,
    metrics: list[str] | None = None,
    weights: dict[str, float] | None = None,
    roll: float = 0.5,
    carry_over: bool = True,
) -> dict[str, Any]:
    """Best rare and top uniques for a slot at each character level from campaign to endgame, with where each drops."""
    return library().progression(slot, base, stages, metrics, weights, roll, carry_over=carry_over)


# Data versions, reference builds and patch diffs -----------------------------------


@tool()
def data_versions() -> dict[str, Any]:
    """Installed versions and the PoB and RePoE paths in use by this server."""
    with _data_lock:
        status = versions.status()
        status["inUse"] = {"pob": str(session().bridge.pob_dir), "repoe": str(gamedata().directory)}
        return {"status": status, "versions": versions.list_versions()}


@tool(read_only=False)
def data_update(ref: str | None = None, activate: bool = True, check_refs: bool = True, force: bool = False) -> dict[str, Any]:
    """Download and check new PoB and game data. Force can bypass a failed PoB smoke check."""
    result = versions.update(ref, activate=activate, force=force)
    if result["activated"]:
        session()
        gamedata()
    if check_refs and not result["unchanged"] and result["smoke"]["ok"] and compare.list_refs():
        result["refs"] = compare.check_refs(version=result["version"]["id"])
    return result


@tool(read_only=False)
def data_use(version: str) -> dict[str, Any]:
    """Switch the active data version. Use 'previous' to roll back."""
    result = versions.use(version)
    session()
    gamedata()
    return result


@tool(read_only=False)
def refs_add(name: str, source: str | None = None) -> dict[str, Any]:
    """Save a build (default: the loaded build) as a reference build and measure it under the active version."""
    return compare.add_ref(name, session().build_xml(source), source=source or "loaded build")


@tool()
def refs_list() -> list[dict[str, Any]]:
    """Reference builds and the versions each was measured under."""
    return compare.list_refs()


@tool()
def refs_check(version: str | None = None, against: str | None = None, threshold_pct: float = 0.5) -> dict[str, Any]:
    """Re-measure reference builds under a version and report what changed against an earlier version.

    Run this after every update before trusting numbers: a change here means PoB's calculation
    or the game data changed, not the build.
    """
    return compare.check_refs(version, against, threshold_pct)


@tool()
def patch_diff(
    from_version: str = "previous",
    to_version: str | None = None,
    build: str = "current",
    include_data: bool = True,
    threshold_pct: float = 0.5,
    limit: int = 40,
) -> dict[str, Any]:
    """What changed between two data versions: for a build and for the game data.

    build is 'current' (the loaded build), 'none', 'ref:NAME', or a PoB code, link or file. The
    build section compares the numbers on both sides, then converts the tree to the newer latest
    tree and lists nodes that did not survive, plus changed uniques and notables the build uses.
    The data section lists added, removed and changed uniques, gems, notables, keystones,
    modifiers and bases.
    """
    if build == "none":
        xml = None
    elif build == "current":
        xml = session().build_xml() if session().state_file.is_file() else None
    elif build.startswith("ref:"):
        xml = compare._ref_files(build[4:])[0].read_text(encoding="utf-8")
    else:
        xml = session().build_xml(build)
    return compare.diff(from_version, to_version, xml, include_data, threshold_pct, limit)


# Item filters --------------------------------------------------------------------


def _filters() -> filter_store.FilterStore:
    return filter_store.FilterStore()


@tool()
def filter_list() -> dict[str, Any]:
    """Item filters in the game's filter folder: local (editable) and online subscriptions (read-only), plus plans."""
    result = _filters().list()
    result["plans"] = [
        {"name": plan["name"], "output": plan.get("output"), "base": plan.get("base"), "rules": len(plan.get("rules", []))}
        for plan in filter_store.PlanStore().all()
    ]
    return result


@tool()
def filter_blocks(
    name: str, query: str | None = None, visibility: str | None = None, offset: int = 0, limit: int = 40
) -> dict[str, Any]:
    """Blocks of a filter with their number, line, conditions and style; query searches block text and section comments.

    Online filters are named 'online:NAME'. Block numbers are what filter_edit takes.
    """
    return _filters().blocks(name, query, visibility, offset, limit)


@tool()
def filter_block(name: str, block: int) -> dict[str, Any]:
    """The full text of one block and the section comments above it."""
    return _filters().block(name, block)


@tool(read_only=False)
def filter_fork(source: str, name: str, overwrite: bool = False) -> dict[str, Any]:
    """Copy a filter (local, or 'online:NAME' for a website subscription) to a new editable local filter."""
    return _filters().fork(source, name, overwrite)


@tool(read_only=False)
def filter_create(name: str, template: str = "basic", overwrite: bool = False) -> dict[str, Any]:
    """Create a new local filter from a template: 'basic' (gold, currency, uniques, rares, rest), 'show-all' or 'blank'."""
    return _filters().create(name, template, overwrite)


@tool(read_only=False, destructive=True)
def filter_edit(name: str, operations: list[dict[str, Any]], dry_run: bool = False) -> dict[str, Any]:
    """Edit a local filter. All operations apply or none do; the old file is backed up so filter_undo can restore it.

    Block numbers refer to the filter before this edit (from filter_blocks). Each operation has 'op':
    set_visibility {block|blocks|select, visibility: Show|Hide|Minimal};
    set {block|blocks|select, keyword, values: [...], operator?} adds or replaces a line, e.g.
    {"op": "set", "block": 12, "keyword": "SetFontSize", "values": [45]};
    remove_line {block|blocks|select, keyword}; comment {block|blocks|select, text};
    delete {block|blocks|select}; replace {block, text}; insert {text, at: top|end | before|after: N};
    move {block, at|before|after}. select is {"query": text, "visibility": ...} and hits every match.
    dry_run returns the diff without writing. Edits that leave a syntax error are refused.
    """
    return _filters().edit(name, operations, dry_run)


@tool()
def filter_history(name: str) -> list[dict[str, Any]]:
    """Kept earlier versions of a local filter, newest first."""
    return _filters().history(name)


@tool(read_only=False, destructive=True)
def filter_undo(name: str) -> dict[str, Any]:
    """Restore a local filter to how it was before its most recent change (edit, compile, fork or delete)."""
    return _filters().undo(name)


@tool(read_only=False, destructive=True)
def filter_base_update(action: str = "status", base: str | None = None, source: str | None = None, token: str | None = None,
                       allow_older: bool = False) -> dict[str, Any]:
    """Update the local NeverSink base filter that filter plans are compiled on.

    action: status (versions, the latest NeverSink release and the sources), preview (what a new base
    changes under the user's settings; writes nothing), update (needs the preview's token with the same
    base and source; show the user the preview first), or undo (the base from before the last update).
    update and undo also compile every plan on that base, or change nothing. source is official:STRICTNESS
    (default: the base's own strictness) or filter:NAME for an installed filter.
    A base older than the current one needs allow_older, only after the user confirmed exactly that.
    """
    return filter_base.run(action, base, source, token, allow_older)


@tool(read_only=False, destructive=True)
def filter_delete(name: str) -> dict[str, Any]:
    """Delete a local filter; a backup is kept and filter_undo brings it back."""
    return _filters().delete(name)


@tool()
def filter_diff(name: str, other: str | None = None) -> dict[str, Any]:
    """Line diff of a filter against another filter, or against its version before the last change."""
    return _filters().diff(name, other)


@tool()
def filter_validate(name: str) -> dict[str, Any]:
    """Errors and warnings: bad syntax, unknown keywords, and class or base names no item has."""
    return _filters().validate(name)


@tool()
def filter_simulate(name: str, items: list[Any], area_level: int | None = None) -> list[dict[str, Any]]:
    """Whether a filter shows each item and which block decides.

    An item is the text the game copies with Ctrl+C, a base name, or fields such as
    {"itemClass": "Wands", "rarity": "Rare", "itemLevel": 20} (the base defaults to the best one
    that drops at the area level) or {"baseType": "Gold", "stackSize": 300}.
    """
    return _filters().simulate(name, items, area_level)


@tool(read_only=False)
def filter_plan_new(
    name: str,
    preset: str = "campaign-rush",
    base: str | None = None,
    output: str | None = None,
    classes: list[str] | None = None,
    gear_windows: list[list[Any]] | None = None,
    rush_until: Any = "maps",
    overwrite: bool = False,
) -> dict[str, Any]:
    """Start a staged filter plan. Compile it with filter_plan_compile.

    preset 'campaign-rush': until rush_until only gold, currency, uniques, uncut gems and quest
    items show; during each gear window magic and rare items of the given classes show too; then
    the base filter decides. classes default to the loaded build's weapon and off-hand classes.
    gear_windows are [from, to] milestone pairs. preset 'empty' has no rules.
    Preset 'storm-caster' creates a reusable loot policy. base is the filter
    the rules sit above (a local name or 'online:NAME'), or none to show everything else.
    """
    plans = filter_store.PlanStore()
    if not overwrite and any(plan["name"].lower() == name.lower() for plan in plans.all()):
        raise ValueError(f"A plan named {name!r} exists; pass overwrite or use filter_plan_edit.")
    if classes is None and preset in ("campaign-rush", "storm-caster") and session().state_file.is_file():
        try:
            classes = filter_store.build_item_classes(session().call("items")["items"], filter_store.GameItems()) or None
        except Exception:  # noqa: BLE001 - the build is optional here
            classes = None
    return plans.save(filter_store.new_plan(name, preset, base, output, classes, gear_windows, rush_until))


@tool()
def filter_plan_get(name: str) -> dict[str, Any]:
    """A plan's rules and milestones, with each rule's resolved area-level range and zone."""
    plan = filter_store.PlanStore().get(name)
    compiler = filter_store.PlanCompiler(_filters())
    plan["resolved"] = [
        {"rule": entry["rule"]["name"], "from": entry["fromWhere"] or "start", "until": entry["toWhere"] or "end"}
        for entry in compiler.ranges(plan)
    ]
    return plan


@tool(read_only=False, destructive=True)
def filter_plan_edit(name: str, operations: list[dict[str, Any]]) -> dict[str, Any]:
    """Change a plan. Rules are checked top to bottom, the first match decides.

    A rule is {name, action: show|hide|minimal, from?, to?, match: {Keyword: values}, style?, continue?, note?, disabled?}.
    from/to are milestones: an area level, 'act:N', 'maps', 'waystone:N', 'level:N', a zone name
    or id, or a name in the plan's milestones; 'to' is exclusive. match values are a list (e.g.
    {"Class": ["Wands"], "Rarity": ["Magic", "Rare"]}), a string with an operator (">= 3"), or
    {"op": "==", "values": [...]}. style is a preset (currency, highlight, unique, gem, minor,
    quiet, salvage, none) or {Action: values}. Operations: add_rule {rule, at|before|after}, update_rule
    {name, fields}, remove_rule {name}, move_rule {name, at|before|after}, set {field: base|output|description|league|policy, value},
    set_milestone {name, value}. Filters no longer use prices: a rule saved with "price" is left out
    when the plan is compiled. A plan with a loot policy takes drop levels from the base filter's
    NeverSink tiers.
    """
    return filter_store.PlanStore().edit(name, operations, filter_store.PlanCompiler(_filters()))


@tool(read_only=False, destructive=True)
def filter_plan_compile(name: str, write: bool = True) -> dict[str, Any]:
    """Compile a plan into its output .filter in the game folder (the old file is backed up).

    Reports each rule's area-level range and the zone it starts in, errors, and warnings when a
    hide rule would hide gold, currency, uncut gems or uniques.
    """
    return filter_store.PlanStore().compile(name, filter_store.PlanCompiler(_filters()), write)


@tool()
def filter_plan_timeline(
    name: str, classes: list[str] | None = None, items: list[Any] | None = None, levels: list[int] | None = None
) -> dict[str, Any]:
    """What the compiled plan shows and hides at each stage: sample currency, gems and items of the plan's classes.

    Each stage lists what changed from the stage before. items adds extra samples (as for filter_simulate).
    """
    plan = filter_store.PlanStore().get(name)
    return filter_store.PlanCompiler(_filters()).timeline(plan, classes, items, levels)


@tool()
def economy_prices(
    league: str | None = None,
    min_value: float | None = None,
    max_value: float | None = None,
    unit: str = "exalted",
    categories: list[str] | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Current poe.ninja prices of currency, fragments, runes, essences, omens, soul cores and similar items.

    league defaults to the current softcore challenge league; unit is exalted, divine or chaos.
    Item filters do not use these prices.
    """
    snapshot = economy.prices(league)
    chosen = economy.select(snapshot, min_value, max_value, unit, categories)
    return {key: value for key, value in snapshot.items() if key != "items"} | {"count": len(chosen), "items": chosen[:limit]}


@tool()
def economy_outlook(item: str | None = None, category: str | None = None) -> dict[str, Any]:
    """How prices moved over an archived league, by league day (day 0 is launch day).

    With item: its curve (value / day-3 value, in Divine and Exalted), peak day, class
    (sell-fast, slow-fade, dip-recover, hold, stable, store-of-value), typical values, and its
    current value and league day. With category (Currency, Essences, Ritual, Breach, Abyss, ...):
    the median curve over the category and each member's class. With neither: the Divine-to-Exalted
    rate over the league and every category's summary. reference says how many leagues were used.
    """
    from . import economy_coach

    return economy_coach.outlook(item, category)


@tool()
def economy_advice(
    league_day: int | None = None, holdings: dict[str, float] | None = None, categories: list[str] | None = None
) -> dict[str, Any]:
    """What to sell now, convert, hold and do with crafting materials on a league day.

    league_day defaults to today in the current league (day 0 is launch day). holdings is an
    optional {item name: count} to judge one by one, with their value now and expected later.
    categories limits the sell and hold lists and the crafting groups. Each line carries its
    evidence (curve ratios from that day on) and a confidence; caveats must be passed on.
    """
    from . import economy_coach

    return economy_coach.advise(league_day, holdings, categories)


@tool()
def economy_portfolio(
    league_day: int | None = None,
    holdings: dict[str, float] | None = None,
    spend_exalted: float = 0.0,
    horizon_days: int = 7,
    categories: list[str] | None = None,
) -> dict[str, Any]:
    """How to split wealth on a league day: Exalted Orbs to spend, Divine Orbs and rising goods.

    For rebalancing at the start and end of a play day and before crafting sessions. spend_exalted
    is what the next horizon_days of crafting and buying will cost; those Exalted Orbs are kept and
    the rest goes to Divine Orbs and to goods that gained against the Divine Orb over the horizon in
    the archived leagues (shares capped per good and in all, sized to market depth). holdings
    ({item: count}) turns shares into counts and trades. buyLater lists goods that dipped soon after
    this day and recovered. categories limits the goods (e.g. ["Currency", "Ritual"]). Pass on the
    caveats: one archived league is a shape, not a rule.
    """
    from . import economy_coach

    return economy_coach.portfolio(league_day, holdings, spend_exalted, horizon_days, categories)


@tool()
def economy_cycles(item: str | None = None, by: str = "hour", unit: str = "divine", limit: int = 10) -> dict[str, Any]:
    """Daily and weekly price cycles: at which UTC hour or weekday an item was cheapest and dearest.

    by="hour" reads the hourly snapshots of the current league (needs 3 days of them); by="weekday"
    reads the daily archive of every league, past each league's first two weeks. Each reading is
    compared with the mean around it, so the league's trend drops out. With item: every slot's
    mean deviation and error, the cheapest and dearest slot, the swing and whether it beats noise.
    Without: the strongest cycles among items trading at least 20 Divine a day. unit is divine or
    exalted (the Divine Orb is always measured in Exalted Orbs).
    """
    from . import economy_cycles

    return economy_cycles.cycles(item, by, unit, limit=limit)


@tool()
def economy_arbitrage(kind: str = "spot", min_spread: float = 0.15, min_volume: float | None = None, max_items: int = 60,
                      league: str | None = None, min_volume_exalted: float = 150, min_loop_gain: float = 0.05) -> dict[str, Any]:
    """Arbitrage leads on poe.ninja's exchange: spreads between currencies now, or moves over hours.

    kind="spot": routes of two trades (buy an item with one of Divine, Exalted or Chaos Orbs, sell it
    for another) that beat converting directly by min_spread (0.15 is 15%), and loops: round trips
    from Exalted back to Exalted through an item and the Divine or Chaos Orb, either order, gaining
    min_loop_gain (default 5%), with cost and profit in Exalted per item and exaltedPerDay (profit
    times a rough capacity, a quarter of the thinner leg's daily items, at most 50). Every leg must
    trade min_volume_exalted Exalted' worth a day (default 150, at the scan's rate; min_volume in
    Divine overrides it), over the max_items most traded items. Routes carry rates, market rate,
    spreadPct, leg volumes, drift, withInflation (starts in a falling currency: often stale listings,
    act fast and check the order book; not demoted) and seenBefore (also in the previous stored scan).
    Gains over 300% are listed under suspect: likely a thin or mispriced pair.
    kind="temporal": items in the hourly store whose typical three-hour move or hour-of-day swing
    reaches min_spread over the last 3 days, each with its cheapest and dearest UTC hour and where it
    stands against its 24-hour median (information only, not a buy signal), plus a Chaos-in-Exalted
    line; a reason when data is short. Temporal also returns momentum (items up 15% or more over 48
    hours, with leagueDay and weekOne: momentum paid only in a league's first week) and seasonal
    (items that gained 30% or more over the next three league days in every archived league).
    kind="exchange": trades that come from the exchange's whole-number ratios. threeWay: Exalted ->
    item -> Chaos -> Exalted, or the reverse, that beat a 2% gold-fee allowance (edgePct), ranked by
    edge times the thinner leg's volume, each with the nearest small Chaos ratio (chaosRatio, such as
    "2 : 7") and nearRound; watch: busy items whose Chaos price sits within 3% of a small ratio but
    do not pay now; disenchant: Greater and Perfect orbs against three orbs of the tier below.
    Pass on the caveats: these are poe.ninja averages, not a live order book; the in-game exchange's
    gold fee and order-book depth decide whether a lead is real, so check it in game first; in a
    league's first week prices trend fast and most spreads are lag, not profit.
    """
    from . import arbitrage

    return arbitrage.arbitrage(kind, league, min_spread, min_volume, max_items, min_volume_exalted, min_loop_gain)


@tool(read_only=False)
def craft_log(
    action: str = "report",
    recipe: str | None = None,
    cost: float | str | None = None,
    outcome: str | None = None,
    count: int = 1,
    price: float | str | None = None,
    id: int | None = None,
    minutes: float | None = None,
    note: str | None = None,
    unsold: bool = False,
    wealth_divine: float | None = None,
    hours_per_day: float = 7.0,
    sleep_hours: float = 8.0,
    attempts_per_hour: float | None = None,
    league_day: int | None = None,
    divine_rate: float | None = None,
) -> dict[str, Any]:
    """Crafting log: record crafts and sales, then see profit per attempt and per hour and how to price.

    Amounts are Exalted Orbs (a number or "40ex") or Divine Orbs ("3div"); the Divine rate of the
    moment comes from the hourly price store unless divine_rate is given. Actions:
    add (recipe, cost, outcome miss|hit|great, count for several alike, price to list at once,
    minutes per attempt, note); list (id, price; again to reprice); sell (id, price defaults to the
    listing); delete (id); show (recipe, unsold); report (recipe or all). The report gives outcome
    shares, usual prices from the log's sales, expected profit per attempt and per hour, a daytime
    markup that trades profit per item against how long currency waits in listings (give
    wealth_divine to see whether unsold listings hold crafting back), a night markup that still
    sells within sleep_hours, stale listings to reprice and, with wealth_divine, wealth on league
    days 7, 14, 21 and 30 against the archived Mirror of Kalandra price. Say when it is rough.
    """
    from . import crafting_log

    return crafting_log.run_action(
        action, recipe=recipe, cost=cost, outcome=outcome, count=count, price=price, id=id, minutes=minutes,
        note=note, unsold=unsold, wealth_divine=wealth_divine, hours_per_day=hours_per_day,
        sleep_hours=sleep_hours, attempts_per_hour=attempts_per_hour, league_day=league_day,
        divine_rate=divine_rate,
    )


@tool(read_only=False)
def economy_archive(action: str = "status", league: str | None = None, categories: list[str] | None = None) -> dict[str, Any]:
    """The per-league price archive that economy_outlook and economy_advice read.

    status: archived leagues, their days and items. refresh: fetch every item's full daily history
    for the current league from poe.ninja (about 400 polite requests, several minutes; categories
    limits it). snapshot: record today's overview prices (13 requests). Every price lookup also
    records a daily point, so a league is archived even without a refresh.
    """
    from . import economy_history

    return economy_history.run_action(action, league, categories)


@tool(read_only=False, destructive=True)
def filter_plan_delete(name: str) -> dict[str, Any]:
    """Delete a plan. Its compiled filter stays in the game folder."""
    return filter_store.PlanStore().delete(name)


# Campaign companion runs ---------------------------------------------------------


@tool()
def companion_runs(limit: int = 20, status: str | None = None) -> dict[str, Any]:
    """Campaign runs recorded from the game log, newest first: character, level reached, played
    seconds, deaths, status (active, finished, stopped, abandoned), partial (a practice run started
    by hand away from The Riverbank) and start_area. limit is 1 to 200; total says how many exist.
    observation says how fresh the data is: without a running companion server nothing new is read."""
    from .companion import agent

    return agent.runs(limit, status)


@tool()
def companion_run_report(run: str = "last", baseline: int | None = None, detail: str = "compact", act: str | None = None) -> dict[str, Any]:
    """Where the time went in a run ('last', 'current' or an id), against one baseline run per act:
    the fastest other run that finished the act, full runs before partial ones, or the run given as
    baseline. compact (default): totals, per-act field/town/AFK/total, the baseline run ids, and the
    zones that lost the most time with evidence (re-entries, deaths, under-levelled, AFK) and the
    zone's route advice. full: every zone, split bars, AFK intervals, deaths, unknown gaps, loading
    and the sum of best (the fastest time per zone over all runs; not a run that happened). act
    ('2' or 'Act 2') narrows it to one act.

    Limits of what the log shows: silences of 10 minutes or more are unknown gaps, not counted and
    not known to be breaks; AFK is part of the times; loading screens are inside zone times; a boss
    heard in the log was met, not necessarily beaten (only player-confirmed bosses count); zone
    notes are approximate and written for patch 0.5.5. Use it to coach: name the biggest losses
    against the baseline and a concrete change for each."""
    from .companion import agent

    return agent.report(run, baseline, detail, act)


@tool()
def companion_state(detail: str = "compact") -> dict[str, Any]:
    """What the companion page shows right now: zone, steps, side bosses (open, encountered in the
    log, or confirmed and collected by the player), level, timers, the baseline comparison and
    passive points. compact (default) keeps the essentials; full is the page's whole state.

    observation.ageSeconds is the time since the last log line, observation.gameRunning whether the
    log is still moving, observation.serverRunning whether a companion server is following the log.
    When serverRunning is false this is the state as last recorded, possibly old. run.identity is
    'uncertain' after the character walked back onto The Riverbank, until a level-up tells a new
    character from the same one."""
    from .companion import agent

    return agent.state(detail)


@mcp.tool()
async def companion_next_events(since: str | int | None = None, wait_seconds: int = 0, min_priority: str = "normal", limit: int = 20) -> dict[str, Any]:
    """Coach mode: the companion's journal of notable moments in the live run, after the cursor
    since (left out: from now, with the last few events under recent as context). Kinds:
    run_started, run_finished, run_abandoned, run_stopped, zone_entered, level_up, death,
    boss_encountered, act_finished, passives_unspent, behind_baseline, under_levelled,
    boss_skipped, afk_started, afk_ended. Each event has priority (low, normal, high), a compact
    snapshot (zone, act, level, run time, delta against the baseline at entry, next step) and
    hints: short facts worked out by the server to build a comment on. min_priority 'normal'
    (default) leaves out towns, re-entries, level-ups and AFK; 'high' keeps deaths, act and run
    ends, skipped must-do bosses and big deltas. Consecutive zone entries are collapsed into the
    latest (passedThrough lists the others).

    With wait_seconds > 0 (at most 50) the call waits for the next event. Pass the returned
    cursor (an opaque string such as "3f9a1c0d2b4e6f70:42") back as since next time. If the
    companion database was replaced, cursorReset is true and the events restart at the new
    database's current run. timedOut is true when nothing came; observation says whether the game
    (gameRunning, ageSeconds) and the companion server (serverRunning) are running, so a quiet
    journal with the game closed is told apart from a quiet zone."""
    import asyncio

    from .companion import agent

    wait = max(0, min(int(wait_seconds), agent.MCP_MAX_WAIT_SECONDS))
    return await asyncio.to_thread(agent.next_events, since, wait, min_priority, limit)


@tool(read_only=False, destructive=True)
def companion_overrides(action: str = "list", area: str | None = None, seed: str | None = None) -> Any:
    """Corrections the player made on the tablet (exit direction, a note) for a zone, either general
    or for one instance (seed). action: list; reset (area required; seed for one instance's, '*' for
    every scope, none for the general one); export (a YAML patch for the zone notes, to review)."""
    from .companion import agent

    return agent.overrides(action, area, seed)


# Configuration -----------------------------------------------------------------


@tool()
def config_list(query: str | None = None, set_only: bool = False, limit: int = 30, offset: int = 0) -> dict[str, Any]:
    """PoB configuration options (enemy, charges, buffs, conditions) with current values. set_only=True shows only those set."""
    result = session().call("config_list", query=query, setOnly=set_only)
    return _page(result, "options", limit, offset)


@tool(read_only=False, destructive=True)
def config_set(values: dict[str, Any]) -> dict[str, Any]:
    """Set configuration options by var name, for example {"enemyIsBoss": "Pinnacle", "usePowerCharges": true}.

    Use the value "__unset__" to clear an option. Returns the new summary.
    """
    return session().call("config_set", values=values)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
