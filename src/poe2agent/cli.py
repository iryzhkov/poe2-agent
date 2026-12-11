"""Command-line interface: `poe2 <command>`. Vendor search prints paste-ready text.

The loaded build persists between invocations, so `poe2 load <link>` followed by
`poe2 tree suggest` works across separate commands.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Callable

from . import anoints, build_plan, combos, compare, economy, filter_base, filter_store, install, paths, plan_check, starter, tree_growth, vendor, versions
from . import search_goals, settings
from .bridge import BridgeError
from .buildcode import BuildSourceError
from .gamedata import GameData
from .library import ItemLibrary
from .service import Session


def _text(value: str) -> str:
    """Item text from an argument, from a file with @path, or from stdin with '-'."""
    if value == "-":
        return sys.stdin.read()
    if value.startswith("@"):
        with open(value[1:], encoding="utf-8") as handle:
            return handle.read()
    return value.replace("\\n", "\n")


def _csv(value: str | None) -> list[str] | None:
    return [part.strip() for part in value.split(",") if part.strip()] if value else None


def _weights(value: str | None) -> dict[str, float] | None:
    """'CombinedDPS=1,TotalEHP=0.5' as a metric-to-weight mapping."""
    if not value:
        return None
    weights = {}
    for part in _csv(value) or []:
        metric, _, weight = part.partition("=")
        weights[metric.strip()] = float(weight) if weight else 1.0
    return weights


def _ints(value: str | None) -> list[int] | None:
    return [int(part) for part in _csv(value) or []] or None


def _add_library_parser(sub: Any) -> None:
    library = sub.add_parser("library", help="item library: uniques, bases, affix tiers, availability, build value")
    lib = library.add_subparsers(dest="library_command", required=True)
    uniques = lib.add_parser("uniques", help="search uniques by name, base or modifier text")
    uniques.add_argument("query", nargs="?")
    uniques.add_argument("--slot")
    uniques.add_argument("--max-level", type=int, help="only uniques wearable at this character level")
    uniques.add_argument("--limit", type=int, default=25)
    unique = lib.add_parser("unique", help="one unique: lines, level, where it drops, item text at a roll")
    unique.add_argument("name")
    unique.add_argument("--roll", type=float, default=1.0, help="0 is the worst roll, 1 the best")
    tiers = lib.add_parser("tiers", help="modifier tiers on a base with item level, first drop area and wear level")
    tiers.add_argument("base")
    tiers.add_argument("--ilvl", type=int, default=100)
    tiers.add_argument("--grep")
    tiers.add_argument("--kinds", default="prefix,suffix")
    tiers.add_argument("--essence", action="store_true")
    bases = lib.add_parser("bases", help="every base of an item class in drop order")
    bases.add_argument("item_class", help="for example Helmet, Gloves, Wand, Staff, Ring")
    bases.add_argument("--max-level", type=int)
    lib.add_parser("areas", help="area level ladder used for availability")
    for name, help_text in (
        ("rank-uniques", "value every unique for a slot against the equipped item"),
        ("rank-affixes", "value each modifier family on a blank base for a slot"),
        ("ideal", "build the best rare for a slot from the modifier pool"),
        ("progression", "best rare and uniques for a slot at each character level"),
    ):
        command = lib.add_parser(name, help=help_text)
        command.add_argument("slot", help="Helmet, Gloves, Amulet, Ring 1, Weapon 1, ...")
        command.add_argument("--metrics", help="comma-separated output keys to report")
        command.add_argument("--weights", help="metric=weight pairs for ranking, e.g. CombinedDPS=1,TotalEHP=0.5")
        command.add_argument("--roll", type=float, default=0.5 if name == "progression" else 1.0)
        command.add_argument("--no-carry-over", dest="carry_over", action="store_false",
                             help="leave equipped runes and anoints out of the comparison")
        if name == "rank-uniques":
            command.add_argument("--max-level", type=int)
            command.add_argument("--limit", type=int, default=15)
        else:
            command.add_argument("--base", help="item base; default is the base equipped in the slot")
        if name in ("rank-affixes", "ideal"):
            command.add_argument("--ilvl", type=int, default=82)
            command.add_argument("--level", type=int, help="character level the item must be wearable at")
        if name == "ideal":
            command.add_argument("--require", help="comma-separated modifier groups or text that must be on the item")
        if name == "progression":
            command.add_argument("--stages", help="comma-separated character levels")


def _run_library(args: argparse.Namespace, library: ItemLibrary) -> Any:
    sub = args.library_command
    if sub == "uniques":
        return library.uniques(args.query, args.slot, args.max_level, args.limit)
    if sub == "unique":
        return library.unique(args.name, args.roll)
    if sub == "tiers":
        return library.affix_tiers(args.base, args.ilvl, args.grep, tuple(_csv(args.kinds) or ()), args.essence)
    if sub == "bases":
        return library.bases_for_class(args.item_class, args.max_level)
    if sub == "areas":
        return library.availability()
    metrics, weights = _csv(args.metrics), _weights(args.weights)
    if sub == "rank-uniques":
        return library.rank_uniques(args.slot, args.max_level, metrics, weights, args.roll, args.limit, args.carry_over)
    if sub == "rank-affixes":
        return library.rank_affixes(args.slot, args.base, args.ilvl, args.level, metrics, weights, args.roll,
                                    carry_over=args.carry_over)
    if sub == "ideal":
        return library.ideal_rare(
            args.slot, args.base, args.ilvl, args.level, metrics, weights, args.roll,
            required=_csv(args.require), carry_over=args.carry_over
        )
    if sub == "progression":
        return library.progression(args.slot, args.base, _ints(args.stages), metrics, weights, args.roll,
                                   carry_over=args.carry_over)
    raise SystemExit(f"Unhandled library command {sub}")


def _json_arg(value: str) -> Any:
    """JSON from an argument, from a file with @path, or from stdin with '-'."""
    return json.loads(_text(value))


def _item_arg(value: str) -> Any:
    """An item for simulation: JSON fields, @file with copied item text, or a base name."""
    if value.startswith("{"):
        return json.loads(value)
    return _text(value)


def _windows(value: str | None) -> list[list[str]] | None:
    """'act:2..19,act:3..36' as [from, to] milestone pairs."""
    if value is None:
        return None
    pairs = []
    for part in _csv(value) or []:
        start, sep, end = part.partition("..")
        if not sep:
            raise ValueError(f"Gear window {part!r} must look like FROM..TO, for example act:2..19.")
        pairs.append([start.strip(), end.strip()])
    return pairs


def _add_filter_parser(sub: Any) -> None:
    filters = sub.add_parser("filter", help="item filters: list, fork, create, edit, undo, simulate, staged plans")
    fsub = filters.add_subparsers(dest="filter_command", required=True)
    fsub.add_parser("list", help="local and online filters in the game folder, and plans")
    blocks = fsub.add_parser("blocks", help="blocks with number, line, conditions and style")
    blocks.add_argument("name", help="local filter name, or online:NAME")
    blocks.add_argument("--query")
    blocks.add_argument("--visibility", choices=["Show", "Hide", "Minimal"])
    blocks.add_argument("--offset", type=int, default=0)
    blocks.add_argument("--limit", type=int, default=40)
    block = fsub.add_parser("block", help="full text of one block")
    block.add_argument("name")
    block.add_argument("number", type=int)
    fork = fsub.add_parser("fork", help="copy a filter (local or online:NAME) to a new editable filter")
    fork.add_argument("source")
    fork.add_argument("name")
    fork.add_argument("--overwrite", action="store_true")
    create = fsub.add_parser("create", help="new filter from a template")
    create.add_argument("name")
    create.add_argument("--template", default="basic", choices=["basic", "show-all", "blank"])
    create.add_argument("--overwrite", action="store_true")
    edit = fsub.add_parser("edit", help="apply edit operations (JSON list, @file or -)")
    edit.add_argument("name")
    edit.add_argument("operations")
    edit.add_argument("--dry-run", action="store_true")
    for name, help_text in (("history", "kept earlier versions"), ("undo", "restore the version before the last change"), ("delete", "delete a local filter (kept as a backup)"), ("validate", "syntax errors and unknown names")):
        fsub.add_parser(name, help=help_text).add_argument("name")
    diff = fsub.add_parser("diff", help="diff against another filter or the previous version")
    diff.add_argument("name")
    diff.add_argument("--against")
    simulate = fsub.add_parser("simulate", help="how the filter shows items")
    simulate.add_argument("name")
    simulate.add_argument("items", nargs="+", help='base name, JSON fields like {"itemClass":"Wands","rarity":"Rare"}, or @file with copied item text')
    simulate.add_argument("--area-level", type=int)

    base = fsub.add_parser("base", help="update the NeverSink base filter that plans are compiled on")
    bsub = base.add_subparsers(dest="base_command", required=True)
    for name, help_text in (("status", "base filters, their version and the latest NeverSink release"),
                            ("preview", "what a new base would change; writes nothing and prints the token for update"),
                            ("update", "install the previewed base and compile its plans"),
                            ("undo", "put the base from before the last update back and compile its plans")):
        command = bsub.add_parser(name, help=help_text)
        if name != "status":
            command.add_argument("--base", help="base filter, when plans use several")
        if name in ("preview", "update"):
            command.add_argument("--source", help="official:STRICTNESS or filter:NAME, from status (default: official, same strictness)")
        if name == "update":
            command.add_argument("token", help="the token preview printed, for the same base and source")
            command.add_argument("--allow-older", action="store_true", help="confirm a base that is older than the current one")

    plan = fsub.add_parser("plan", help="staged filters that change with area level")
    psub = plan.add_subparsers(dest="plan_command", required=True)
    psub.add_parser("list")
    psub.add_parser("show").add_argument("name")
    psub.add_parser("check", help="validate a plan and its policy").add_argument("name")
    copy = psub.add_parser("copy", help="copy a loot profile under a new name")
    copy.add_argument("source")
    copy.add_argument("name")
    shared = psub.add_parser("shared", help="read or replace the shared loot policy")
    shared.add_argument("--set", metavar="JSON", help="policy object, @file or -")
    searches = psub.add_parser("searches", help="compile campaign search cards from a loot profile")
    searches.add_argument("name", nargs="?", help="default: the profile selected in the game")
    searches.add_argument("--area-level", type=int, required=True)
    new = psub.add_parser("new", help="start a plan from a preset")
    new.add_argument("name")
    new.add_argument("--preset", default="campaign-rush", choices=filter_store.PLAN_PRESETS)
    new.add_argument("--base", help="filter the rules sit above (local name or online:NAME)")
    new.add_argument("--output", help="name of the compiled filter (default: the plan name)")
    new.add_argument("--classes", help="comma-separated item classes for gear windows (default: the build's weapons)")
    new.add_argument("--windows", help="gear windows as FROM..TO pairs, e.g. 1..4,act:2..19")
    new.add_argument("--rush-until", default="maps")
    new.add_argument("--overwrite", action="store_true")
    pedit = psub.add_parser("edit", help="apply plan operations (JSON list, @file or -)")
    pedit.add_argument("name")
    pedit.add_argument("operations")
    compile_ = psub.add_parser("compile", help="write the plan's filter to the game folder")
    compile_.add_argument("name")
    compile_.add_argument("--dry-run", action="store_true")
    timeline = psub.add_parser("timeline", help="what shows and hides at each stage")
    timeline.add_argument("name")
    timeline.add_argument("--classes")
    timeline.add_argument("--levels", help="comma-separated area levels to check")
    psub.add_parser("delete").add_argument("name")

    prices = sub.add_parser("prices", help="poe.ninja prices of currency and other stackable items")
    prices.add_argument("--league", help="default: the current softcore challenge league")
    prices.add_argument("--min", type=float, dest="min_value")
    prices.add_argument("--max", type=float, dest="max_value")
    prices.add_argument("--unit", default="exalted", choices=["exalted", "divine", "chaos"])
    prices.add_argument("--categories", help="comma-separated, e.g. Currency,Runes,Ritual")
    prices.add_argument("--limit", type=int, default=50)

    econ = sub.add_parser("economy", help="economy coach: price curves over a league, and what to sell, convert or hold")
    esub = econ.add_subparsers(dest="economy_command", required=True)
    outlook = esub.add_parser("outlook", help="how an item, a category or the whole market moved over a league")
    outlook.add_argument("--item")
    outlook.add_argument("--category")
    advice = esub.add_parser("advice", help="what to sell, convert, hold and craft with on a league day")
    advice.add_argument("--day", type=int, dest="league_day", help="league day (0 is launch day); default: today in the current league")
    advice.add_argument("--holdings", help='JSON object {item: count}, @file or -, e.g. \'{"Exalted Orb": 300}\'')
    advice.add_argument("--categories", help="comma-separated, e.g. Essences,Ritual")
    folio = esub.add_parser("portfolio", help="how to split wealth between Exalted Orbs, Divine Orbs and rising goods")
    folio.add_argument("--day", type=int, dest="league_day", help="league day (0 is launch day); default: today in the current league")
    folio.add_argument("--holdings", help='JSON object {item: count}, @file or -, e.g. \'{"Exalted Orb": 300}\'')
    folio.add_argument("--spend", type=float, default=0.0, help="Exalted Orbs the next days of crafting and buying will cost")
    folio.add_argument("--horizon", type=int, default=7, help="days until the next judgement of the holdings (default 7)")
    folio.add_argument("--categories", help="comma-separated goods categories, e.g. Currency,Ritual")
    cyc = esub.add_parser("cycles", help="hour-of-day or weekday price cycles for an item or the whole market")
    cyc.add_argument("--item")
    cyc.add_argument("--by", choices=["hour", "weekday"], default="hour")
    cyc.add_argument("--unit", choices=["divine", "exalted"], default="divine")
    cyc.add_argument("--limit", type=int, default=10)
    arb = esub.add_parser("arbitrage", help="spreads between an item's Divine, Exalted and Chaos prices (spot), hourly moves "
                                            "(temporal), or Exalted-Chaos and break-down trades (exchange)")
    arb.add_argument("kind", nargs="?", default="spot", choices=["spot", "temporal", "exchange"])
    arb.add_argument("--league", help="default: the current softcore challenge league (Standard between leagues)")
    arb.add_argument("--min-spread", type=float, default=0.15, help="smallest spread or move to report, as a fraction (default 0.15)")
    arb.add_argument("--min-volume-exalted", type=float, default=150.0,
                     help="spot: Exalted Orbs' worth traded a day on every leg, at the scan's rate (default 150)")
    arb.add_argument("--min-volume", type=float, default=None,
                     help="a fixed minimum in Divine Orbs a day instead (spot); temporal's liquidity bar (default 20)")
    arb.add_argument("--min-loop-gain", type=float, default=0.05,
                     help="spot: smallest gain of an Exalted round trip, as a fraction (default 0.05)")
    arb.add_argument("--max-items", type=int, default=60, help="spot: most traded items to fetch details for; temporal: items listed (default 60)")
    clog = esub.add_parser("craftlog", help="crafting log: record crafts and sales; report profit, markups and a Mirror projection")
    clog.add_argument("action", choices=["add", "list", "sell", "delete", "show", "report"])
    clog.add_argument("--recipe", help="a name for the craft, such as 'dagger flat'")
    clog.add_argument("--cost", help="add: what one attempt cost, Exalted ('40' or '40ex') or Divine ('3div')")
    clog.add_argument("--outcome", choices=["miss", "hit", "great"])
    clog.add_argument("--count", type=int, default=1, help="add: several attempts alike")
    clog.add_argument("--price", help="add/list/sell: listing or sale price, Exalted or Divine ('3div')")
    clog.add_argument("--id", type=int, help="list/sell/delete: the entry")
    clog.add_argument("--minutes", type=float, help="add: minutes one attempt took")
    clog.add_argument("--note")
    clog.add_argument("--unsold", action="store_true", help="show: only entries not sold yet")
    clog.add_argument("--wealth", type=float, dest="wealth_divine", help="report: wealth on hand in Divine Orbs")
    clog.add_argument("--hours", type=float, default=7.0, dest="hours_per_day", help="report: crafting hours a day")
    clog.add_argument("--sleep", type=float, default=8.0, dest="sleep_hours", help="report: hours listings wait overnight")
    clog.add_argument("--pace", type=float, dest="attempts_per_hour", help="report: attempts per hour (default: from the log)")
    clog.add_argument("--day", type=int, dest="league_day", help="report: league day to project from")
    clog.add_argument("--rate", type=float, dest="divine_rate", help="Exalted Orbs per Divine Orb (default: newest known)")
    archive = esub.add_parser("archive", help="the per-league price archive: status, refresh (full history) or snapshot (today)")
    archive.add_argument("action", nargs="?", default="status", choices=["status", "refresh", "snapshot"])
    archive.add_argument("--league", help="default: the current softcore challenge league")
    archive.add_argument("--categories", help="refresh only these categories (comma-separated)")
    snapshots = esub.add_parser("snapshots", help="the hourly price store: status, run, backfill, pulse or export")
    snapshots.add_argument("action", nargs="?", default="status", choices=["status", "run", "backfill", "pulse", "export"])
    snapshots.add_argument("--league", help="default: the current softcore challenge league")
    snapshots.add_argument("--refresh", action="store_true", help="backfill: fetch full daily history from poe.ninja first (~400 paced requests)")
    snapshots.add_argument("--name", help="export: the item, such as 'Divine Orb'")
    snapshots.add_argument("--category", help="export: only rows of this category")
    snapshots.add_argument("--resolution", choices=["hourly", "daily"], help="export: only hourly or only daily rows")
    snapshots.add_argument("--out", type=Path, help="export: the CSV file to write")


def _run_filters(args: argparse.Namespace, session: Session) -> Any:
    sub = args.filter_command
    if sub == "base":
        return filter_base.run(args.base_command, getattr(args, "base", None), getattr(args, "source", None),
                               getattr(args, "token", None), getattr(args, "allow_older", False))
    store = filter_store.FilterStore()
    if sub == "list":
        result = store.list()
        result["plans"] = [plan["name"] for plan in filter_store.PlanStore().all()]
        return result
    if sub == "blocks":
        return store.blocks(args.name, args.query, args.visibility, args.offset, args.limit)
    if sub == "block":
        return store.block(args.name, args.number)
    if sub == "fork":
        return store.fork(args.source, args.name, args.overwrite)
    if sub == "create":
        return store.create(args.name, args.template, args.overwrite)
    if sub == "edit":
        return store.edit(args.name, _json_arg(args.operations), args.dry_run)
    if sub == "history":
        return store.history(args.name)
    if sub == "undo":
        return store.undo(args.name)
    if sub == "delete":
        return store.delete(args.name)
    if sub == "validate":
        return store.validate(args.name)
    if sub == "diff":
        return store.diff(args.name, args.against)
    if sub == "simulate":
        return store.simulate(args.name, [_item_arg(item) for item in args.items], args.area_level)
    plans = filter_store.PlanStore()
    compiler = filter_store.PlanCompiler(store)
    command = args.plan_command
    if command == "list":
        return plans.all()
    if command == "shared":
        return plans.shared_policy() if args.set is None else plans.save_shared_policy(_json_arg(args.set))
    if command == "copy":
        return plans.copy_profile(args.source, args.name)
    if command == "searches":
        from .companion.stage import FilterStage
        from .loot_policy_search import compile_policy_searches

        if args.name is None:
            stage = FilterStage()
            plan = stage.active_profile(stage.loaded(None, None))
            if plan is None:
                raise ValueError("The selected filter has no loot profile. Pass the name of a plan.")
        else:
            plan = plans.get(args.name)
        return compile_policy_searches(plan, compiler, args.area_level)
    if command == "check":
        plan = plans.get(args.name)
        filter_store.check_plan(plan)
        compiler.ranges(plan)
        return {"plan": plan["name"], "valid": True}
    if command == "show":
        plan = plans.get(args.name)
        plan["resolved"] = [
            {"rule": entry["rule"]["name"], "from": entry["fromWhere"] or "start", "until": entry["toWhere"] or "end"}
            for entry in compiler.ranges(plan)
        ]
        return plan
    if command == "new":
        if not args.overwrite and any(plan["name"].lower() == args.name.lower() for plan in plans.all()):
            raise ValueError(f"A plan named {args.name!r} exists; pass --overwrite or use plan edit.")
        classes = _csv(args.classes)
        if classes is None and args.preset in ("campaign-rush", "storm-caster") and session.state_file.is_file():
            classes = filter_store.build_item_classes(session.call("items")["items"], store.game) or None
        plan = filter_store.new_plan(args.name, args.preset, args.base, args.output, classes, _windows(args.windows), args.rush_until)
        compiler.ranges(plan)
        return plans.save(plan)
    if command == "edit":
        return plans.edit(args.name, _json_arg(args.operations), compiler)
    if command == "compile":
        return plans.compile(args.name, compiler, write=not args.dry_run)
    if command == "timeline":
        return compiler.timeline(plans.get(args.name), _csv(args.classes), None, _ints(args.levels))
    if command == "delete":
        return plans.delete(args.name)
    raise SystemExit(f"Unhandled filter command {sub} {command}")


def _add_version_parsers(sub: Any) -> None:
    data = sub.add_parser("data", help="versions of Path of Building and the game data")
    data_sub = data.add_subparsers(dest="data_command", required=True)
    weights_parser = data_sub.add_parser("affix-weights", help="Craft of Exile estimated weights")
    weights_sub = weights_parser.add_subparsers(dest="weights_command", required=True)
    weights_sub.add_parser("update")
    weights_sub.add_parser("status")
    data_sub.add_parser("status", help="the active version and what is in use")
    data_sub.add_parser("list", help="every installed version")
    data_sub.add_parser("check", help="check the active RePoE files and run a small PoB calculation")
    update = data_sub.add_parser("update", help="install the latest PoB and game data as a new version, keeping the old one")
    update.add_argument("--ref", help="PoB branch, tag or commit (default: the default branch)")
    update.add_argument("--no-activate", action="store_true", help="install without switching to it")
    update.add_argument("--force", action="store_true", help="allow activation if only the PoB calculation check fails")
    update.add_argument("--no-check", action="store_true", help="skip re-measuring reference builds")
    use = data_sub.add_parser("use", help="switch the active version ('previous' rolls back)")
    use.add_argument("version")
    prune = data_sub.add_parser("prune", help="delete old versions, keeping the newest N, the active and the previous")
    prune.add_argument("--keep", type=int, default=3)

    refs = sub.add_parser("refs", help="reference builds re-measured after every update")
    refs_sub = refs.add_subparsers(dest="refs_command", required=True)
    add = refs_sub.add_parser("add", help="save a build as a reference (default: the loaded build)")
    add.add_argument("name")
    add.add_argument("source", nargs="?", help="PoB code, link or file; default is the loaded build")
    refs_sub.add_parser("list")
    remove = refs_sub.add_parser("remove")
    remove.add_argument("name")
    check = refs_sub.add_parser("check", help="measure references under a version and compare with an earlier one")
    check.add_argument("--version", help="default: the active version")
    check.add_argument("--against", help="default: the most recent other version measured")
    check.add_argument("--threshold", type=float, default=0.5, help="smallest change reported, in percent")

    patch = sub.add_parser("patch-day", help="update the game data and base filters, compile every plan and validate it, with a summary")
    patch.add_argument("--ref", help="PoB branch, tag or commit for the data update (default: the default branch)")
    patch.add_argument("--dry-run", action="store_true", help="install and write nothing: preview the bases and compile in memory")
    patch.add_argument("--no-data", action="store_true", help="skip the game data update")
    patch.add_argument("--no-base", action="store_true", help="skip the base filter update")

    diff = sub.add_parser("diff", help="what changed between two data versions, for a build and the game data")
    diff.add_argument("--from", dest="from_version", default="previous")
    diff.add_argument("--to", dest="to_version", help="default: the active version")
    diff.add_argument("--build", default="current", help="'current', 'none', 'ref:NAME', or a PoB code, link or file")
    diff.add_argument("--no-data", action="store_true", help="skip the game data comparison")
    diff.add_argument("--threshold", type=float, default=0.5)
    diff.add_argument("--limit", type=int, default=40)


def _diff_xml(build: str, session: Session) -> str | None:
    if build == "none":
        return None
    if build == "current":
        return session.build_xml() if session.state_file.is_file() else None
    if build.startswith("ref:"):
        xml_file = compare._ref_files(build[4:])[0]
        if not xml_file.is_file():
            raise KeyError(f"No reference build named {build[4:]!r}.")
        return xml_file.read_text(encoding="utf-8")
    return session.build_xml(build)


def _run_versions(args: argparse.Namespace, session: Session) -> Any:
    if args.command == "patch-day":
        from . import patch_day

        return patch_day.run(ref=args.ref, update_data=not args.no_data, update_bases=not args.no_base, dry_run=args.dry_run)
    if args.command == "data":
        sub = args.data_command
        if sub == "status":
            return versions.status()
        if sub == "list":
            return versions.list_versions()
        if sub == "check":
            return versions.check()
        if sub == "update":
            result = versions.update(args.ref, activate=not args.no_activate, force=args.force)
            if not args.no_check and not result["unchanged"] and result["smoke"]["ok"] and compare.list_refs():
                result["refs"] = compare.check_refs(version=result["version"]["id"])
            return result
        if sub == "use":
            return versions.use(args.version)
        if sub == "prune":
            return versions.prune(args.keep)
    if args.command == "refs":
        sub = args.refs_command
        if sub == "add":
            return compare.add_ref(args.name, session.build_xml(args.source), source=args.source or "loaded build")
        if sub == "list":
            return compare.list_refs()
        if sub == "remove":
            return compare.remove_ref(args.name)
        if sub == "check":
            return compare.check_refs(args.version, args.against, args.threshold)
    if args.command == "diff":
        return compare.diff(
            args.from_version,
            args.to_version,
            _diff_xml(args.build, session),
            include_data=not args.no_data,
            threshold_pct=args.threshold,
            limit=args.limit,
        )
    raise SystemExit(f"Unhandled command {args.command}")


def _config_values(pairs: list[str]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for pair in pairs:
        key, _, raw = pair.partition("=")
        try:
            values[key] = json.loads(raw)
        except json.JSONDecodeError:
            values[key] = raw
    return values


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="poe2", description="Path of Exile 2 build analysis on Path of Building's engine.")
    parser.add_argument("--compact", action="store_true", help="print JSON on one line")
    sub = parser.add_subparsers(dest="command", required=True)

    craft = sub.add_parser("craft", help="estimate the modifier pool and currency costs")
    craft_sub = craft.add_subparsers(dest="craft_command", required=True)
    mods = craft_sub.add_parser("mods", help="show eligible additions")
    odds = craft_sub.add_parser("odds", help="compare crafting methods")
    for command in (mods, odds):
        command.add_argument("item", help="base, JSON item, copied item text, @file or - for stdin")
        command.add_argument("--detail", choices=("compact", "full"), default="compact")
    craft_cost = craft_sub.add_parser("cost", help="roughly what an item costs to craft, in plain words")
    craft_cost.add_argument("item", help='a base or a kind of item, such as "energy shield boots"')
    craft_cost.add_argument("want", nargs="+", help='such as "80+ life" "two resistances"')
    craft_cost.add_argument("--have", action="append", metavar="MODIFIER", help="a modifier your base already has")
    craft_cost.add_argument("--fractured", action="store_true", help="the first --have is fractured")
    craft_cost.add_argument("--rarity", choices=("magic", "rare"))
    craft_cost.add_argument("--ilvl", type=int, default=82)
    craft_cost.add_argument("--quality", choices=("top", "good", "decent", "any"), default="good")
    craft_cost.add_argument("--base-price", type=float, default=0.02, help="Divine Orbs for a normal base")
    craft_cost.add_argument("--league")
    profit = craft_sub.add_parser("profit", help="cost, asking price and profit of crafting an item to sell")
    profit.add_argument("base")
    profit.add_argument("--ilvl", type=int, required=True)
    profit.add_argument("--want", action="append", required=True)
    profit.add_argument("--recipe", help="recipe name or JSON steps (default: try every known recipe)")
    profit.add_argument("--sell-price", type=float, help="in Divine Orbs, instead of asking the trade site")
    profit.add_argument("--base-price", type=float, help="in Divine Orbs, instead of asking the trade site")
    profit.add_argument("--league")
    profit.add_argument("--name")
    crafts = craft_sub.add_parser("compare", help="rank the saved profit checks")
    crafts.add_argument("query", nargs="?")
    crafts.add_argument("--league")
    crafts.add_argument("--limit", type=int, default=20)
    craft_plan = craft_sub.add_parser("plan", help="hardest modifiers first, special sources and the best blocker")
    craft_plan.add_argument("item", help="base, JSON item with its mods, copied item text, @file or - for stdin")
    craft_plan.add_argument("want", nargs="+", help='such as "cold res T1" "maximum mana T2"')
    craft_plan.add_argument("--method", action="append", help="such as greater-chaos+whittling (repeatable)")
    craft_plan.add_argument("--fractured", action="append", help="a fractured modifier on the item")
    craft_plan.add_argument("--ilvl", type=int)
    craft_plan.add_argument("--detail", choices=("compact", "full"), default="compact")
    craft_demand = craft_sub.add_parser("demand", help="what builds wear, from PoB codes, links or files")
    craft_demand.add_argument("builds", nargs="+")
    craft_demand.add_argument("--class", dest="item_class")
    craft_recipes = craft_sub.add_parser("recipes", help="list recipes, or save or delete your own")
    craft_recipes.add_argument("--save", nargs=2, metavar=("NAME", "STEPS_JSON"))
    craft_recipes.add_argument("--delete", metavar="NAME")
    mods.add_argument("--ilvl", type=int)
    mods.add_argument("--query")
    mods.add_argument("--side", choices=("prefix", "suffix"))
    mods.add_argument("--method")
    odds.add_argument("--want", action="append", required=True)
    odds.add_argument("--match", choices=("all", "any"), default="all")
    odds.add_argument("--keep", action="append")
    odds.add_argument("--method", action="append")
    odds.add_argument("--fractured", action="append")
    odds.add_argument("--league")

    guide = sub.add_parser("guide", help="build a versioned campaign guide from your guide JSON files (paths.guides_dir)")
    guide_sub = guide.add_subparsers(dest="guide_command", required=True)
    guide_sub.add_parser("list", help="list the guides in the guides folder")
    guide_build = guide_sub.add_parser("build", help="render a guide to a Path of Building file")
    guide_build.add_argument("name", help="guide id: the file name without .json")
    guide_build.add_argument("--out", type=Path)
    guide_build.add_argument("--export", action="store_true")
    guide_build.add_argument("--plan-name")

    search = sub.add_parser("vendor-regex", help="print a level-tiered vendor and stash search")
    search.add_argument("--level", type=int, required=True)
    search.add_argument("--profile", help="vendor profile (default: vendor.profile in the settings)")
    search.add_argument("--copy", action="store_true", help="also copy to the desktop and game clipboards")

    mapping_search = sub.add_parser("search", help="list or generate mapping item searches")
    mapping_search.add_argument("goal", nargs="?", help="saved goal ID (defaults to the selected goal)")
    mapping_search.add_argument("--list", action="store_true", help="list goals and current settings")
    mapping_search.add_argument("--class", dest="item_class", help="item class for an ad-hoc goal")
    mapping_search.add_argument("--base", help="optional exact base type")
    mapping_search.add_argument("--stat", action="append", default=[], help="required modifier (repeatable)")
    mapping_search.add_argument("--exclude", action="append", default=[], help="excluded modifier (repeatable)")
    mapping_search.add_argument("--item-level", type=int, help="item level (default 82)")
    mapping_search.add_argument("--depth", type=int, choices=[1, 2, 3], help="pin tier depth for the ad-hoc goal")
    mapping_search.add_argument("--copy", action="store_true", help="copy to the desktop and game clipboards")
    mapping_search.add_argument("--json", action="store_true", help="include tier values, length, and notes")
    mapping_search.add_argument("--penalty", action="append", default=[], help="exclude a situational waystone penalty")

    stash = sub.add_parser("stash", help="stash searches by task: check first, crafting bases, keep, sell bands, trash")
    stash_sub = stash.add_subparsers(dest="stash_command", required=True)
    stash_sub.add_parser("flows", help="item classes, variants and tasks, with the league stage and build")
    stash_check = stash_sub.add_parser("check", help="valuable-as-is searches to run before any other")
    stash_check.add_argument("--stage", choices=("early", "late"), help="league stage (default: stash.league_stage)")
    stash_check.add_argument("--copy", type=int, metavar="N", help="copy search N (1 is the first)")
    stash_check.add_argument("--json", action="store_true", help="print the cards as JSON")
    stash_plan = stash_sub.add_parser("plan", help="the searches for one item class and task")
    stash_plan.add_argument("item_class", help="ring, amulet, belt, wand, staff, focus, jewel, tablet or waystone")
    stash_plan.add_argument("--intent", required=True, choices=("craft", "keep", "sell", "trash"))
    stash_plan.add_argument("--stage", choices=("early", "late"), help="league stage (default: stash.league_stage)")
    stash_plan.add_argument("--variant", help="a base (Breach Ring, Sapphire), a tablet type (Breach) or a waystone tier")
    stash_plan.add_argument("--element", choices=("lightning", "fire", "cold", "chaos", "physical"),
                            help="wands and staves: one spell element")
    stash_plan.add_argument("--build", help="build template for keep (default: stash.archetype)")
    stash_plan.add_argument("--copy", type=int, metavar="N", help="copy search N (1 is the first)")
    stash_plan.add_argument("--json", action="store_true", help="print the cards as JSON")
    stash_bands = stash_sub.add_parser("bands", help="sell bands from today's saved trade studies")
    stash_bands.add_argument("item_class", help="ring, amulet, jewel, tablet or waystone")
    stash_bands.add_argument("--variant", help="a base, a tablet type or a waystone tier")
    stash_bands.add_argument("--json", action="store_true")
    stash_stage = stash_sub.add_parser("stage", help="show or set the league stage (stash.league_stage)")
    stash_stage.add_argument("stage", nargs="?", choices=("early", "late"))

    from .bulk_items import KINDS
    from .trade_study import BULK_CEILING_DIVINE

    trade = sub.add_parser("trade", help="study prices and generate bulk stash searches")
    trade_sub = trade.add_subparsers(dest="trade_command", required=True)
    study = trade_sub.add_parser("study", help="run or resume a study of enabled targets")
    study.add_argument("kind", choices=KINDS)
    study.add_argument("--tier", "--variant", dest="variant", help="restrict to one enabled tier or base")
    study.add_argument("--plan", action="store_true", help="show the planned count without network requests")
    refresh = trade_sub.add_parser("refresh", help="run or resume studies for all enabled item kinds")
    refresh.add_argument("--plan", action="store_true", help="show planned counts without network requests")
    for parser_with_study in (study, refresh):
        parser_with_study.add_argument("--league")
        parser_with_study.add_argument("--budget", type=int, help="maximum searches per study or HTTP calls per refresh")
        parser_with_study.add_argument("--ttl-hours", type=float, default=24)
        parser_with_study.add_argument("--bulk-ceiling", type=float, default=BULK_CEILING_DIVINE,
                                       help="maximum bulk price in divine orbs")
    tiers = trade_sub.add_parser("sell-tiers", help="show saved tiers and study progress")
    tiers.add_argument("kind", nargs="?", choices=KINDS)
    tiers.add_argument("--tier", "--variant", dest="variant")
    tiers.add_argument("--league")
    tiers.add_argument("--history", action="store_true")
    targets = trade_sub.add_parser("targets", help="list or toggle individual study targets")
    targets.add_argument("--enable", action="append", default=[], metavar="ID")
    targets.add_argument("--disable", action="append", default=[], metavar="ID")
    queue = trade_sub.add_parser("queue", help="manage the companion's bulk study queue")
    queue_sub = queue.add_subparsers(dest="queue_command", required=True)
    queue_sub.add_parser("list", help="show study order, progress and estimated time remaining")
    add = queue_sub.add_parser("add", help="queue one study target")
    add.add_argument("target")
    add.add_argument("--bulk-ceiling", type=float, default=BULK_CEILING_DIVINE)
    remove = queue_sub.add_parser("remove", help="remove a waiting study target")
    remove.add_argument("target")

    setup = sub.add_parser("setup", help="install or update Path of Building PoE2 and the game data")
    setup.add_argument("--no-update", action="store_true", help="do not pull a newer PoB if one is installed")

    load = sub.add_parser("load", help="load PoB or Build Planner JSON, a passive ID list, or a build link")
    load.add_argument("source", help="code, JSON, link, file path, or - for stdin")
    sub.add_parser("new", help="start an empty build")
    sub.add_parser("summary", help="character, main skill, offence and defence")
    output = sub.add_parser("output", help="all PoB output values, filtered by regex")
    output.add_argument("pattern", nargs="?")
    output.add_argument("--hands", action="store_true", help="include per-weapon values")
    breakdown = sub.add_parser("breakdown", help="PoB's breakdown of one stat (no stat lists available ones)")
    breakdown.add_argument("stat", nargs="?")
    sources = sub.add_parser("mod-sources", help="modifiers contributing to a PoB mod name")
    sources.add_argument("name")
    sources.add_argument("--type", choices=["BASE", "INC", "MORE", "FLAG", "LIST", "OVERRIDE"])
    sources.add_argument("--scope", choices=["skill", "player", "enemy"], default="skill")
    sub.add_parser("export", help="print the current build as a PoB code")

    build = sub.add_parser("build", help="show or export a leveling plan for the loaded build")
    build_commands = build.add_subparsers(dest="build_command", required=True)
    build_plan_parser = build_commands.add_parser("plan", help="show leveling stages")
    build_plan_parser.add_argument("--levels", type=_ints, metavar="10,20,...")
    build_check_parser = build_commands.add_parser("check", help="calculate damage, survival and sustain at plan stages")
    build_check_parser.add_argument("--levels", type=_ints, metavar="10,20,...")
    build_check_parser.add_argument("--preset", help="override the area preset, for example act3-boss or maps-t5")
    build_check_parser.add_argument("--gear", choices=["auto", "none"], default="auto",
                                    help="use baseline gear for sparse sets, or disable estimates with none")
    build_export_parser = build_commands.add_parser("export", help="export a game Build Planner file")
    build_export_parser.add_argument("--name")
    build_export_parser.add_argument("--gear", choices=["auto", "none"], default="auto",
                                     help="gear assumption for the companion checks")
    build_export_parser.add_argument("--no-write", action="store_true", help="preview the Build JSON without writing")

    starters = sub.add_parser("starter", help="test and compare league starter ideas on cheap campaign gear")
    starter_commands = starters.add_subparsers(dest="starter_command", required=True)
    starter_check = starter_commands.add_parser("check", help="is an ascendancy with a main skill viable?")
    starter_check.add_argument("ascendancy", help="an ascendancy, or any to try all that fit the gem")
    starter_check.add_argument("skill")
    starter_check.add_argument("--minion-skill", help="which of the minion's skills to calculate")
    starter_check.add_argument("--weapon", help="weapon class or base (default: the best one)")
    for option in ("ascendancy-passives", "passives", "supports", "helpers", "avoid"):
        starter_check.add_argument(f"--{option}", type=_csv, metavar="NAME,NAME")
    starter_check.add_argument("--levels", type=_ints, metavar="28,50,68")
    starter_check.add_argument("--defence-weight", type=float, default=1.0)
    starter_check.add_argument("--name", help="name to save the result under")
    starter_check.add_argument("--notes")
    starter_check.add_argument("--combo", type=_csv, metavar="NAME,NAME", help="skills used before the main one to set it up, or auto")
    starter_combos = starter_commands.add_parser("combos", help="which skills chain into each other")
    starter_combos.add_argument("skill", nargs="?")
    starter_combos.add_argument("--state", help="only links through this, such as Frozen")
    starter_combos.add_argument("--ascendancy")
    starter_combos.add_argument("--weapon")
    starter_combos.add_argument("--length", type=int, default=3, help="skills in a chain, 2 to 4")
    starter_combos.add_argument("--limit", type=int, default=12)
    starter_list = starter_commands.add_parser("compare", help="rank the saved results")
    starter_list.add_argument("query", nargs="?")
    starter_list.add_argument("--source", choices=["direction", "scan"])
    starter_list.add_argument("--limit", type=int, default=20)
    starter_commands.add_parser("show", help="one saved result with its passive order").add_argument("name")
    starter_scan = starter_commands.add_parser("scan", help="try every ascendancy skill and gem at one level (slow)")
    starter_scan.add_argument("--level", type=int, default=starter.SCAN_LEVEL)
    starter_scan.add_argument("--only", help="only directions whose ascendancy or skill contains this text")

    sub.add_parser("skills", help="socket groups and gems")
    main_skill = sub.add_parser("main-skill", help="choose the main skill")
    main_skill.add_argument("group", type=int)
    main_skill.add_argument("--active", type=int)
    main_skill.add_argument("--part", help="stat set label or 1-based index")
    main_skill.add_argument("--minion-skill", help="which of the minion's skills to calculate, by name or index")
    sub.add_parser("all-skills", help="damage of every active skill")
    mech = sub.add_parser("mechanics", help="model mechanics PoB does not calculate for the main skill")
    mech.add_argument("--embers-per-cast", type=int)
    mech.add_argument("--max-embers", type=int)
    mech.add_argument("--duration", type=float)
    mech.add_argument("--cast-time", type=float)
    mech.add_argument("--shard-chance", type=float, help="Wildshards proc chance %% (per stack with --shard-stacking)")
    mech.add_argument("--shard-extra-embers", type=int, help="Embers a Wildshards proc adds (default 8)")
    mech.add_argument("--shard-stacking", action="store_true", default=None, help="Sione's Temper style stacking chance")
    sustain = sub.add_parser("sustain", help="mana/life/ES sustain, Arcane Surge and Sigil of Power")
    sustain.add_argument("--no-config-scan", action="store_true", help="skip flipping each enabled buff")

    gem = sub.add_parser("gem", help="gem knowledge and gem changes").add_subparsers(dest="gem_command", required=True)
    gem_info = gem.add_parser("info")
    gem_info.add_argument("name")
    gem_info.add_argument("--level", type=int)
    gem_info.add_argument("--raw", action="store_true", help="include raw PoB stats and IDs")
    gem_search = gem.add_parser("search")
    gem_search.add_argument("query")
    gem_search.add_argument("--supports", action="store_true", help="support gems only")
    support_options = gem.add_parser("support-options", help="rank or browse compatible supports")
    support_options.add_argument("skill", nargs="?")
    support_options.add_argument("--level", type=int)
    support_options.add_argument("--limit", type=int, default=20)
    support_options.add_argument("--offset", type=int, default=0)
    for name in ("whatif", "apply"):
        change = gem.add_parser(name)
        change.add_argument("group", type=int)
        change.add_argument("--add", help="comma-separated gem names")
        change.add_argument("--remove", help="comma-separated gem names")
        if name == "whatif":
            change.add_argument("--detail", choices=("brief", "full"), default="brief")
    add_group = gem.add_parser("add-group", help="add a socket group: lines like 'Fireball 20/0 1'")
    add_group.add_argument("text")
    add_group.add_argument("--main", action="store_true")
    remove_group = gem.add_parser("remove-group")
    remove_group.add_argument("group", type=int)

    tree = sub.add_parser("tree", help="passive tree").add_subparsers(dest="tree_command", required=True)
    allocated = tree.add_parser("allocated")
    allocated.add_argument("--notables", action="store_true")
    tree_search = tree.add_parser("search")
    tree_search.add_argument("query")
    tree_search.add_argument("--type", choices=["Normal", "Notable", "Keystone"])
    tree_search.add_argument("--limit", type=int, default=20)
    ascendancies = tree.add_parser("ascendancies", help="list ascendancies or inspect one")
    ascendancies.add_argument("name", nargs="?")
    ascendancies.add_argument("--class", dest="class_name")
    suggest = tree.add_parser("suggest", help="rank reachable passives or anoints")
    suggest.add_argument("--source", choices=["tree", "anoint"], default="tree")
    suggest.add_argument("--metrics", help="comma-separated output keys; the first ranks")
    suggest.add_argument("--max-cost", type=int, default=3)
    suggest.add_argument("--types", help="comma-separated node types")
    suggest.add_argument("--ascendancy", action="store_true")
    suggest.add_argument("--limit", type=int, default=15)
    suggest.add_argument("--attribute", choices=["Str", "Dex", "Int"])
    suggest.add_argument("--max-divine", type=float, help="anoints: budget for the whole recipe")
    suggest.add_argument("--query", help="anoints: filter by name or stat text")
    suggest.add_argument("--league", help="anoints: league for prices")
    node = tree.add_parser("node", help="one node: stats, neighbours, path, nearby notables")
    node.add_argument("node", help="node id or exact name")
    node.add_argument("--radius", type=int, default=4)
    path = tree.add_parser("path", help="cheapest route to a passive")
    path.add_argument("to")
    path.add_argument("--from", dest="from_node")
    grow = tree.add_parser("grow", help="plan staged allocations toward ordered passives")
    grow.add_argument("targets", nargs="*", help="ordered node IDs or names")
    grow.add_argument("--base", help="base spec title")
    grow.add_argument("--final", help="final spec title")
    grow.add_argument("--hold-keystones-until", type=int)
    grow.add_argument("--apply", action="store_true", help="replace the build's tree specs with the stages")
    optimize = tree.add_parser("optimize", help="search for a better tree with the same points")
    optimize.add_argument("--metrics", help="comma-separated output keys; the first is maximised, the rest must not drop")
    optimize.add_argument("--max-loss-pct", type=float, default=0.0, help="allowed drop of the guarded metrics")
    optimize.add_argument("--max-respec", type=int, default=12, help="most points to refund in total")
    optimize.add_argument("--max-steps", type=int, default=6)
    optimize.add_argument("--max-seconds", type=float, default=20, help="search budget including swap tests")
    optimize.add_argument("--max-remove", type=int, default=4, help="largest branch removed in one swap")
    optimize.add_argument("--max-cost", type=int, default=5, help="longest path added in one swap")
    optimize.add_argument("--apply", action="store_true", help="keep the optimised tree")
    optimize.add_argument("--attribute", choices=["Str", "Dex", "Int"])
    for name in ("whatif", "alloc"):
        change = tree.add_parser(name)
        if name == "whatif":
            change.add_argument("--detail", choices=("brief", "full"), default="brief")
        change.add_argument("--add", help="comma-separated node ids or names")
        change.add_argument("--remove", help="comma-separated node ids or names")
        change.add_argument("--attribute", choices=["Str", "Dex", "Int"])
        if name == "whatif":
            change.add_argument("--hypothetical", action="store_true")
        else:
            change.add_argument("--weapon-set", type=int, choices=[0, 1, 2])

    items = sub.add_parser("item", help="items").add_subparsers(dest="item_command", required=True)
    items.add_parser("list")
    jewel_sockets = items.add_parser("jewel-sockets", help="tree jewel sockets and radius coverage")
    jewel_sockets.add_argument("--jewel", help="item text, @file or - for stdin")
    jewel_sockets.add_argument("--socket")
    jewel_sockets.add_argument("--metrics", help="comma-separated output keys; the first ranks")
    for name in ("parse", "whatif", "equip"):
        change = items.add_parser(name, help="item text, @file or - for stdin")
        change.add_argument("text")
        if name != "parse":
            change.add_argument("--slot")
            change.add_argument("--carry-over", action="store_true", help="carry compatible runes and anoints")
        if name == "whatif":
            change.add_argument("--detail", choices=("brief", "full"), default="brief")
    uniques = items.add_parser("uniques")
    uniques.add_argument("query")
    bases = items.add_parser("bases")
    bases.add_argument("query")
    bases.add_argument("--class", dest="item_class")
    mods = items.add_parser("mods", help="modifiers that can roll on a base")
    mods.add_argument("base")
    mods.add_argument("--ilvl", type=int, default=82)
    mods.add_argument("--kinds", default="prefix,suffix")
    mods.add_argument("--grep")
    mods.add_argument("--essence", action="store_true", help="include essence-only modifiers")
    mod_search = items.add_parser("mod-search")
    mod_search.add_argument("query")

    _add_library_parser(sub)
    _add_version_parsers(sub)
    _add_filter_parser(sub)

    runs = sub.add_parser("runs", help="campaign runs recorded by the companion")
    runs_sub = runs.add_subparsers(dest="runs_command", required=True)
    runs_list = runs_sub.add_parser("list", help="recorded runs, newest first, with played time and deaths")
    runs_list.add_argument("--limit", type=int, default=20, help="1 to 200 (default 20)")
    runs_list.add_argument("--status", choices=("active", "finished", "stopped", "abandoned"))
    report = runs_sub.add_parser("report", help="where the time went in one run, against a baseline run")
    report.add_argument("run", nargs="?", default="last", help="run id, 'last' (default) or 'current'")
    report.add_argument("--baseline", type=int, help="compare with this run instead of the one chosen per act")
    report.add_argument("--detail", choices=("compact", "full"), default="compact")
    report.add_argument("--act", help="only this act, for example 2")
    runs_state = runs_sub.add_parser("state", help="what the companion page shows right now, with how fresh it is")
    runs_state.add_argument("--detail", choices=("compact", "full"), default="compact")
    runs_overrides = runs_sub.add_parser("overrides", help="corrections made on the tablet; --reset AREA removes one")
    runs_overrides.add_argument("--reset", metavar="AREA", help="remove the general correction for this zone")
    runs_overrides.add_argument("--seed", help="with --reset: one instance's correction instead, or '*' for every scope")
    next_event = runs_sub.add_parser(
        "next-event",
        help="coaching journal: the events after a cursor, or wait for the next one; exit 2 when the wait ends with none",
    )
    next_event.add_argument("--since", help="cursor from the last call (default: from now, with recent events as context)")
    next_event.add_argument("--wait", type=float, default=0, metavar="SECONDS", help="wait up to this long for an event (default 0)")
    next_event.add_argument("--min-priority", choices=("low", "normal", "high"), default="normal")
    next_event.add_argument("--limit", type=int, default=20, help="1 to 200 (default 20)")
    follow = runs_sub.add_parser("follow", help="coaching journal as one JSON line per event, until interrupted")
    follow.add_argument("--since", help="cursor to start after (default: from now)")
    follow.add_argument("--min-priority", choices=("low", "normal", "high"), default="normal")

    companion = sub.add_parser("companion", help="serve the campaign companion page for a tablet")
    companion.add_argument("--host", help="address to listen on (default: companion.host in the settings, "
                                             "0.0.0.0: all, for the home network)")
    companion.add_argument("--port", type=int, help="port (default: companion.port in the settings, 8099)")
    companion_sub = companion.add_subparsers(dest="companion_command")
    companion_sub.add_parser("export-overrides", help="print the tablet's corrections as a YAML patch for the zone notes")

    content_parser = sub.add_parser("content", help="the companion's zone notes")
    content_sub = content_parser.add_subparsers(dest="content_command", required=True)
    content_unknown = content_sub.add_parser(
        "unknown", help="campaign zones and reward lines seen in the game log that the zone notes do not know, as a YAML stub"
    )
    content_unknown.add_argument("--since", help="only what was seen from this date (YYYY-MM-DD) or epoch time on")
    content_unknown.add_argument("--json", action="store_true", help="print JSON instead of the YAML stub")

    user_settings = sub.add_parser("settings", help="your settings file: where it is, what is in effect, a template")
    settings_sub = user_settings.add_subparsers(dest="settings_command", required=True)
    settings_sub.add_parser("path", help="where the settings file and the data folder are")
    settings_show = settings_sub.add_parser("show", help="every setting in effect and where it came from")
    settings_show.add_argument("key", nargs="?", help="one key, or a section such as companion")
    settings_show.add_argument("--json", action="store_true", help="print JSON")
    settings_init = settings_sub.add_parser("init", help="write a commented template with every default")
    settings_init.add_argument("--force", action="store_true", help="replace an existing file")
    settings_init.add_argument("--print", action="store_true", help="print the template instead of writing it")
    settings_validate = settings_sub.add_parser("validate", help="check the settings file; exit 1 with each problem")
    settings_validate.add_argument("file", nargs="?", type=Path, help="a file to check (default: the settings file)")

    doctor = sub.add_parser("doctor", help="check the game paths, companion port, clipboard and tools; exit 1 on a problem")
    doctor.add_argument("--json", action="store_true", help="print JSON")

    config = sub.add_parser("config", help="PoB configuration").add_subparsers(dest="config_command", required=True)
    config_list = config.add_parser("list")
    config_list.add_argument("query", nargs="?")
    config_list.add_argument("--set", action="store_true", help="only options that are set")
    config_set = config.add_parser("set", help="var=value pairs; values are JSON when they parse")
    config_set.add_argument("pairs", nargs="+")
    return parser


def _run_economy(args: argparse.Namespace) -> Any:
    from . import economy_coach, economy_history

    sub = args.economy_command
    if sub == "outlook":
        return economy_coach.outlook(args.item, args.category)
    if sub == "advice":
        holdings = json.loads(_text(args.holdings)) if args.holdings else None
        if holdings is not None and not isinstance(holdings, dict):
            raise ValueError("--holdings must be a JSON object of item name to count.")
        return economy_coach.advise(args.league_day, holdings, _csv(args.categories))
    if sub == "cycles":
        from . import economy_cycles

        return economy_cycles.cycles(args.item, args.by, args.unit, limit=args.limit)
    if sub == "arbitrage":
        from . import arbitrage

        return arbitrage.arbitrage(args.kind, args.league, args.min_spread, args.min_volume, args.max_items,
                                   args.min_volume_exalted, args.min_loop_gain)
    if sub == "craftlog":
        from . import crafting_log

        return crafting_log.run_action(
            args.action, recipe=args.recipe, cost=args.cost, outcome=args.outcome, count=args.count, price=args.price,
            id=args.id, minutes=args.minutes, note=args.note, unsold=args.unsold, wealth_divine=args.wealth_divine,
            hours_per_day=args.hours_per_day, sleep_hours=args.sleep_hours, attempts_per_hour=args.attempts_per_hour,
            league_day=args.league_day, divine_rate=args.divine_rate)
    if sub == "portfolio":
        holdings = json.loads(_text(args.holdings)) if args.holdings else None
        if holdings is not None and not isinstance(holdings, dict):
            raise ValueError("--holdings must be a JSON object of item name to count.")
        return economy_coach.portfolio(args.league_day, holdings, args.spend, args.horizon, _csv(args.categories))
    if sub == "snapshots":
        from . import economy_snapshots

        return economy_snapshots.run_action(args.action, args.league, refresh=args.refresh, name=args.name,
                                            category=args.category, resolution=args.resolution, out=args.out)
    return economy_history.run_action(args.action, args.league, _csv(args.categories))


def run(args: argparse.Namespace, session: Session) -> Any:
    if args.command == "craft":
        from . import craft_profit, crafting_tools

        if args.craft_command == "cost":
            from . import craft_cost

            return craft_cost.estimate(search_goals.game_data(), args.item, args.want, have=args.have, fractured=args.fractured,
                                       rarity=args.rarity, item_level=args.ilvl, quality=args.quality, base_price=args.base_price,
                                       league=args.league)
        if args.craft_command == "demand":
            return craft_profit.demand(paths.pob_dir(), GameData(), [_text(source) for source in args.builds], args.item_class)
        if args.craft_command == "compare":
            return craft_profit.compare(args.limit, args.query, args.league)
        if args.craft_command == "recipes":
            if args.save:
                craft_profit.save_recipe(args.save[0], json.loads(_text(args.save[1])))
            if args.delete:
                craft_profit.save_recipe(args.delete, None)
            return craft_profit.recipes()
        if args.craft_command == "profit":
            recipe = json.loads(args.recipe) if args.recipe and args.recipe.lstrip().startswith("[") else args.recipe
            return craft_profit.evaluate(search_goals.game_data(), args.base, args.ilvl, args.want, recipe=recipe,
                                         sell_price=args.sell_price, base_price=args.base_price, league=args.league,
                                         name=args.name)
        raw = _text(args.item)
        item = json.loads(raw) if raw.lstrip().startswith("{") else raw
        game = search_goals.game_data()
        if args.craft_command == "plan":
            from . import craft_plan

            return craft_plan.craft_plan(game, paths.pob_dir(), item, args.want, args.method, args.ilvl,
                                         args.fractured, args.detail)
        if args.craft_command == "mods":
            return crafting_tools.craft_mods(game, item, args.ilvl, args.query, args.side, args.method, args.detail)
        return crafting_tools.craft_odds(game, item, args.want, args.match, args.keep,
                                         args.method, args.fractured, args.league, args.detail)
    if args.command == "data" and args.data_command == "affix-weights":
        from . import affix_weights

        if args.weights_command == "update":
            try:
                affix_weights.update()
            except OSError as exc:
                raise RuntimeError(f"Could not fetch Craft of Exile weights: {exc}") from exc
        return affix_weights.status(GameData())
    if args.command == "guide":
        from . import guide_build

        if args.guide_command == "list":
            return guide_build.catalogue()
        destination = guide_build.build(args.name, args.out)
        result: dict[str, Any] = {"path": str(destination)}
        if args.export:
            session.load(str(destination))
            result["export"] = plan_check.export(
                session, args.plan_name or guide_build.load_guide(args.name)["name"])
        return result
    if args.command == "economy":
        return _run_economy(args)
    data = GameData()
    command = args.command
    simple: dict[str, Callable[[], Any]] = {
        "setup": lambda: install.setup(update=not args.no_update),
        "new": lambda: session.call("new_build"),
        "summary": lambda: ItemLibrary(session).build_summary(),
        "skills": lambda: session.call("skills"),
        "all-skills": lambda: session.call("all_skills"),
        "export": lambda: {"code": session.export_code()},
    }
    if command in simple:
        return simple[command]()
    if command == "starter":
        if args.starter_command == "check":
            return starter.brief(starter.check(
                paths.pob_dir(), data, ascendancy=None if args.ascendancy.lower() == "any" else args.ascendancy,
                skill=args.skill, minion_skill=args.minion_skill, avoid=args.avoid,
                weapon=args.weapon, ascendancy_passives=args.ascendancy_passives, passives=args.passives,
                supports=args.supports, helpers=args.helpers, levels=args.levels, defence_weight=args.defence_weight,
                name=args.name, notes=args.notes, combo=args.combo))
        if args.starter_command == "combos":
            return combos.find(paths.pob_dir(), args.skill, state=args.state, ascendancy=args.ascendancy, weapon=args.weapon,
                               length=args.length, limit=args.limit)
        if args.starter_command == "show":
            return starter.saved(args.name)
        if args.starter_command == "scan":
            return starter.scan(paths.pob_dir(), data, level=args.level, only=args.only,
                                progress=lambda text: print(text, file=sys.stderr, flush=True))
        return starter.compare(args.limit, args.query, args.source)
    if command == "build":
        if args.build_command == "plan":
            return build_plan.from_session(session).report(args.levels)
        if args.build_command == "check":
            return plan_check.check(session, args.levels, args.preset, gear=args.gear)
        return plan_check.export(session, args.name, write=not args.no_write, gear=args.gear)
    if command == "load":
        return session.load(_text(args.source) if args.source == "-" else args.source)
    if command == "output":
        return session.output(args.pattern, args.hands)
    if command == "breakdown":
        return session.call("breakdown", stat=args.stat)
    if command == "mod-sources":
        return session.call("mod_sources", name=args.name, type=args.type, scope=args.scope)
    if command == "main-skill":
        return session.call("set_main_skill", group=args.group, activeSkill=args.active, part=args.part,
                            minionSkill=args.minion_skill)
    if command == "mechanics":
        return session.skill_mechanics(
            embers_per_cast=args.embers_per_cast,
            max_embers=args.max_embers,
            duration=args.duration,
            cast_time=args.cast_time,
            shard_chance_pct=args.shard_chance,
            shard_extra_embers=args.shard_extra_embers,
            shard_stacking=args.shard_stacking,
        )
    if command == "sustain":
        return session.sustain(scan_config=not args.no_config_scan)
    if command == "gem":
        sub = args.gem_command
        if sub == "info":
            return session.call("gem_info", name=args.name, level=args.level, raw=args.raw)
        if sub == "search":
            return session.call("gem_search", query=args.query, support=True if args.supports else None)
        if sub == "support-options":
            return build_plan.support_options(session, args.skill, args.level, limit=args.limit, offset=args.offset)
        if sub in ("whatif", "apply"):
            return session.call(f"gem_{sub}", group=args.group, add=_csv(args.add), remove=_csv(args.remove),
                                detail=getattr(args, "detail", None))
        if sub == "add-group":
            return session.call("add_socket_group", text=_text(args.text), makeMain=args.main)
        if sub == "remove-group":
            return session.call("remove_socket_group", group=args.group)
    if command == "tree":
        sub = args.tree_command
        if sub == "ascendancies":
            return session.call("ascendancies", name=args.name, className=args.class_name)
        if sub == "allocated":
            return session.call("tree_allocated", notablesOnly=args.notables)
        if sub == "search":
            return session.call("tree_search", query=args.query, type=args.type, limit=args.limit)
        if sub == "suggest":
            if args.source == "anoint":
                return anoints.suggest(session.call, _csv(args.metrics), args.limit, args.max_divine, args.query, args.league)
            if args.max_divine is not None or args.query or args.league:
                raise ValueError("--max-divine, --query and --league need --source anoint.")
            return session.call(
                "tree_suggest",
                metrics=_csv(args.metrics),
                maxCost=args.max_cost,
                types=_csv(args.types),
                includeAscendancy=args.ascendancy,
                limit=args.limit,
                attribute=args.attribute,
                source=args.source,
            )
        if sub == "node":
            return session.call("tree_node", node=args.node, radius=args.radius)
        if sub == "path":
            return session.call("tree_path", to=args.to, **{"from": args.from_node})
        if sub == "grow":
            return tree_growth.grow(session, args.targets, args.base, args.final, args.hold_keystones_until, args.apply)
        if sub == "optimize":
            return session.call(
                "tree_optimize",
                metrics=_csv(args.metrics),
                maxLossPct=args.max_loss_pct,
                maxRespec=args.max_respec,
                maxSteps=args.max_steps,
                maxSeconds=args.max_seconds,
                maxRemove=args.max_remove,
                maxCost=args.max_cost,
                apply=args.apply,
                attribute=args.attribute,
            )
        if sub == "whatif":
            return session.call("tree_whatif", add=_csv(args.add), remove=_csv(args.remove),
                                attribute=args.attribute, hypothetical=args.hypothetical, detail=args.detail)
        if sub == "alloc":
            return session.call("tree_alloc", add=_csv(args.add), remove=_csv(args.remove),
                                attribute=args.attribute, weaponSet=args.weapon_set)
    if command == "item":
        sub = args.item_command
        if sub == "list":
            return session.call("items")
        if sub == "jewel-sockets":
            return session.call("jewel_sockets", jewel=_text(args.jewel) if args.jewel else None,
                                socket=args.socket, metrics=_csv(args.metrics))
        if sub == "parse":
            return session.call("parse_item", text=_text(args.text))
        if sub == "whatif":
            return session.call("item_whatif", text=_text(args.text), slot=args.slot, detail=args.detail, carryOver=args.carry_over)
        if sub == "equip":
            return session.call("equip_item", text=_text(args.text), slot=args.slot, carryOver=args.carry_over)
        if sub == "uniques":
            return session.call("unique_search", query=args.query)
        if sub == "bases":
            return data.find_bases(args.query, args.item_class)
        if sub == "mods":
            return data.mods_for_base(args.base, args.ilvl, tuple(_csv(args.kinds) or ()), args.grep, args.essence)
        if sub == "mod-search":
            return data.search_mods(args.query)
    if command == "library":
        return _run_library(args, ItemLibrary(session, data))
    if command in ("data", "refs", "diff", "patch-day"):
        return _run_versions(args, session)
    if command == "filter":
        return _run_filters(args, session)
    if command == "runs":
        from .companion import agent

        if args.runs_command == "list":
            return agent.runs(args.limit, args.status)
        if args.runs_command == "state":
            return agent.state(args.detail)
        if args.runs_command == "overrides":
            if args.reset:
                return agent.overrides("reset", args.reset, args.seed)
            return agent.overrides("list")
        return agent.report(args.run, args.baseline, args.detail, args.act)
    if command == "prices":
        snapshot = economy.prices(args.league)
        chosen = economy.select(snapshot, args.min_value, args.max_value, args.unit, _csv(args.categories))
        return {key: value for key, value in snapshot.items() if key != "items"} | {"count": len(chosen), "items": chosen[: args.limit]}
    if command == "config":
        if args.config_command == "list":
            return session.call("config_list", query=args.query, setOnly=args.set)
        return session.call("config_set", values=_config_values(args.pairs))
    raise SystemExit(f"Unhandled command {command}")


def _since(text: str | None) -> float | None:
    """--since as epoch seconds: a number, or a local date YYYY-MM-DD."""
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        from datetime import datetime

        return datetime.strptime(text, "%Y-%m-%d").timestamp()


def _run_content(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    """poe2 content unknown: what the companion saw that the zone notes do not know."""
    from .companion import agent, unknown

    try:
        since = _since(args.since)
    except ValueError:
        parser.error("--since must be a date (YYYY-MM-DD) or epoch seconds")
    with agent.opened() as (tracker, content):
        found = unknown.unknown_content(tracker, content, since)
    if args.json:
        print(json.dumps(found, indent=None if args.compact else 2, ensure_ascii=False))
    else:
        print(unknown.as_yaml_stub(found), end="")
    return 0


def _run_journal(args: argparse.Namespace) -> int:
    """The coaching journal readers. next-event prints one JSON object and exits 0 with events or
    2 when the wait ended without any; follow prints one JSON line per event until interrupted."""
    from .companion import agent

    try:
        if args.runs_command == "next-event":
            result = agent.next_events(args.since, args.wait, args.min_priority, args.limit)
            print(json.dumps(result, ensure_ascii=False), flush=True)
            return 0 if result["events"] else 2
        for event in agent.follow_events(args.since, args.min_priority):
            print(json.dumps(event, ensure_ascii=False), flush=True)
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        pass
    return 0


def _run_search(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    try:
        store = search_goals.SearchGoals(search_goals.game_data())
        ad_hoc = args.item_class or args.base or args.stat or args.exclude or args.item_level is not None or args.depth
        if args.goal == "learn-item":
            if ad_hoc or args.list or args.copy or args.penalty:
                parser.error("learn-item reads the game clipboard directly")
            print(json.dumps(store.learn_item(), indent=2, ensure_ascii=False))
            return 0
        if args.list:
            if args.goal or ad_hoc or args.copy:
                parser.error("--list takes no goal, modifiers, or --copy")
            print(json.dumps(store.listing(), indent=None if args.compact else 2, ensure_ascii=False))
            return 0
        spec = None
        if ad_hoc:
            if not args.item_class:
                parser.error("An ad-hoc search needs --class")
            spec = {"item_class": args.item_class, "base": args.base, "stats": args.stat,
                    "exclude": args.exclude, "depth": args.depth,
                    "item_level": args.item_level if args.item_level is not None else search_goals.DEFAULT_LEVEL}
        result = store.compile(args.goal, spec, penalties=args.penalty)
        if args.copy and result["regex"]:
            if error := vendor.copy_to_clipboard(result["regex"]):
                result["notes"].append(error)
                result["copied"] = False
            else:
                result["copied"] = True
        if args.json:
            print(json.dumps(result, indent=None if args.compact else 2, ensure_ascii=False))
        else:
            for note in result["notes"]:
                print(note, file=sys.stderr)
            if result["regex"]:
                print(result["regex"])
        return 0 if result["regex"] and result.get("copied", True) else 1
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


def _print_cards(cards: list[dict], unavailable: list[dict]) -> None:
    """Cards for people: number, title, what it accepts, then the search on its own line."""
    for number, card in enumerate(cards, 1):
        part = f" ({card['partLabel']})" if card.get("partLabel") else ""
        print(f"{number}. {card['title']}{part}")
        for line in card.get("accepts", [])[:6]:
            print(f"   accepts: {line}")
        if card.get("skips"):
            print("   skips: " + "; ".join(card["skips"]))
        for question in card.get("unverified", []):
            print(f"   unverified: {question['text']}")
        print(f"   {card['regex']}")
    for row in unavailable:
        print(f"- {row['title']}: {row['reason']}")


def _run_stash(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    from . import search_plan, stash_bands

    def emit(value):
        print(json.dumps(value, indent=None if args.compact else 2, ensure_ascii=False))

    def copy(cards: list[dict], number: int | None) -> int:
        if number is None:
            return 0
        if not 1 <= number <= len(cards):
            parser.error(f"--copy takes a search number from 1 to {len(cards)}")
        if error := vendor.copy_to_clipboard(cards[number - 1]["regex"]):
            print(error, file=sys.stderr)
            return 1
        print(f"Copied search {number}: {cards[number - 1]['title']}", file=sys.stderr)
        return 0

    try:
        command = args.stash_command
        if command == "stage":
            if args.stage:
                settings.set_value("stash.league_stage", args.stage)
            print(settings.get("stash.league_stage"))
            return 0
        if command == "bands":
            result = stash_bands.bands(search_plan.item_class(args.item_class), args.variant)
            if args.json:
                emit(result)
                return 0
            for group in result["groups"]:
                if not group["bands"] and not group["individual"]:
                    continue
                age = group["freshness"]
                print(f"{group['name']}: studied {group['studied'] or 'never'}"
                      + (f" ({age['hours']} h ago, {age['state']})" if age["hours"] is not None else ""))
                for card in group["individual"]:
                    print(f"  check individually: {card['title']} {card['hint']}".rstrip())
                for card in group["bands"]:
                    print(f"  {card['title']} - {card['name']} - {card['confidence']}")
                    print(f"    {card['regex']}")
                if group["note"]:
                    print(f"  {group['note']}")
            return 0
        data = search_goals.game_data()
        if command == "flows":
            emit(search_plan.flows(data))
            return 0
        if command == "check":
            result = search_plan.check_first(data, args.stage)
        else:
            result = search_plan.plan(data, search_plan.item_class(args.item_class), args.intent, args.stage,
                                      build=args.build, element=args.element, variant=args.variant)
        if args.json:
            emit(result)
        else:
            _print_cards(result["cards"], result["unavailable"])
        return copy(result["cards"], args.copy)
    except settings.SettingsError as exc:
        for error in exc.errors:
            print(error, file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


def _run_trade(args: argparse.Namespace) -> int:
    from . import bulk_items, study_queue, trade_study

    def emit(value, *, stream=sys.stdout):
        print(json.dumps(value, indent=None if args.compact else 2, ensure_ascii=False), file=stream, flush=True)

    try:
        if args.trade_command == "targets":
            emit(trade_study.targets(args.enable, args.disable))
        elif args.trade_command == "queue":
            if args.queue_command == "list":
                emit(study_queue.queue_status())
            else:
                emit(study_queue.change_queue(args.queue_command, args.target,
                                              getattr(args, "bulk_ceiling", trade_study.BULK_CEILING_DIVINE)))
        elif args.trade_command == "sell-tiers":
            if args.variant and not args.kind:
                raise ValueError("--variant requires an item kind")
            emit(trade_study.sell_tiers(args.kind, args.variant, league=args.league, history=args.history))
        else:
            kinds = (args.kind,) if args.trade_command == "study" else bulk_items.KINDS
            refresh = args.trade_command == "refresh"
            search_budget = trade_study.BUDGET if refresh or args.budget is None else args.budget
            plans = {kind: trade_study.plan(kind, getattr(args, "variant", None), search_budget) for kind in kinds}
            counts = {kind: trade_study.describe(plan) for kind, plan in plans.items()}
            if refresh:
                searches = sum(count["planned"] for count in counts.values())
                calls = sum(count["plannedHttpCalls"] for count in counts.values())
                budget = args.budget if args.budget is not None else 2 * trade_study.BUDGET * len(kinds)
                if budget < 1 or calls > budget:
                    raise ValueError(f"Refresh plans {searches} searches and up to {calls} search/fetch HTTP calls, "
                                     f"above the {budget}-call budget")
                summary = {"planned": searches, "plannedHttpCalls": calls, "budgetLimit": budget, "kinds": counts}
            else:
                summary = counts[args.kind]
            if args.plan:
                emit(summary)
                return 0
            emit(summary, stream=sys.stderr)
            results = {}
            for kind, plan in plans.items():
                if plan:
                    result = trade_study.study(kind, plan, league=args.league, ttl=args.ttl_hours * 3600,
                                               bulk_ceiling=args.bulk_ceiling)
                    results[kind] = result
                    if result["status"] == "paused":
                        break
            emit((results.get(args.kind) or {"status": "complete", "done": 0, **counts[args.kind]})
                 if args.trade_command == "study" else results)
            return int(any(result["status"] == "paused" for result in results.values()))
    except (OSError, RuntimeError, ValueError) as exc:
        emit({"error": str(exc)}, stream=sys.stderr)
        return 1
    return 0


def _run_settings(args: argparse.Namespace) -> int:
    """poe2 settings: text for people by default; show --json for scripts."""
    command = args.settings_command
    if command == "validate":
        path = args.file or settings.config_path()
        if args.file is not None and not path.exists():
            print(f"{path}: no such file", file=sys.stderr)
            return 1
        errors = settings.validate(path)
        for error in errors:
            print(f"{path}: {error}", file=sys.stderr)
        if not errors:
            print(f"{path}: valid" if path.exists() else f"{path}: no file; the defaults are in effect")
        return 1 if errors else 0
    if command == "init":
        if args.print:
            print(settings.template(), end="")
            return 0
        try:
            path = settings.init(force=args.force)
        except FileExistsError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(f"Wrote {path}")
        return 0
    current = settings.current()
    if command == "path":
        print(f"settings file: {current.path}" + ("" if current.exists else " (not created yet: poe2 settings init)"))
        print(f"data folder:   {paths.home()}")
        return 0
    rows = settings.effective(current)
    if args.key:
        rows = [row for row in rows if row["key"] == args.key or row["key"].startswith(args.key + ".")]
        if not rows:
            print(f"{args.key}: unknown key", file=sys.stderr)
            return 1
    if args.json:
        print(json.dumps({"file": str(current.path), "exists": current.exists, "settings": rows},
                         indent=None if args.compact else 2, ensure_ascii=False))
        return 0
    print(f"# {current.path}" + ("" if current.exists else " (not created yet; defaults in effect)"))
    for row in rows:
        value = row["value"]
        shown = "(none)" if value is None else json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
        print(f"{row['key']} = {shown}    [{row['source']}]")
    return 0


def main(argv: list[str] | None = None) -> int:
    # Results are printed as UTF-8 JSON with characters such as "–"; a Windows console defaults to a
    # code page that cannot encode them. On Linux stdout is already UTF-8 and nothing changes.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and (stream.encoding or "").lower().replace("-", "") != "utf8":
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "doctor":
        from . import doctor as checkup

        checks = checkup.run()
        if args.json:
            print(json.dumps(checkup.as_json(checks), indent=None if args.compact else 2, ensure_ascii=False))
        else:
            print(checkup.report(checks))
        return int(any(check.status == "fail" for check in checks))
    if args.command == "settings":
        try:
            return _run_settings(args)
        except settings.SettingsError as exc:
            for error in exc.errors:
                print(f"{exc.path or 'environment'}: {error}", file=sys.stderr)
            return 1
    try:
        settings.current()
    except settings.SettingsError as exc:
        # Stop before any command runs with settings the user did not mean.
        print(json.dumps({"error": f"Invalid settings: {exc}", "errors": exc.errors}, ensure_ascii=False), file=sys.stderr)
        return 1
    if args.command == "search":
        return _run_search(args, parser)
    if args.command == "stash":
        return _run_stash(args, parser)
    if args.command == "trade":
        return _run_trade(args)
    if args.command == "vendor-regex":
        try:
            print(vendor.vendor_regex(args.level, args.profile, copy=args.copy))
        except ValueError as exc:
            parser.error(str(exc))
        return 0
    if args.command == "companion":
        if args.companion_command == "export-overrides":
            from .companion import agent

            print(agent.overrides("export"), end="")
            return 0
        from .companion.server import serve

        serve(args.host, args.port)
        return 0
    if args.command == "runs" and args.runs_command in ("next-event", "follow"):
        return _run_journal(args)
    if args.command == "content":
        return _run_content(args, parser)
    session = Session()
    try:
        result = run(args, session)
    except (BridgeError, BuildSourceError, KeyError, FileNotFoundError, ValueError, RuntimeError) as exc:
        message = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
        print(json.dumps({"error": message}), file=sys.stderr)
        return 1
    finally:
        session.close()
    print(json.dumps(result, indent=None if args.compact else 2, ensure_ascii=False))
    if args.command == "patch-day":
        return int(not result["ok"])
    if args.command == "data":
        if args.data_command == "check":
            return int(not result["ok"])
        if args.data_command == "update":
            forced = args.force and result["activated"] and result["smoke"]["dataOk"]
            return int(not (result["smoke"]["ok"] or forced))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
