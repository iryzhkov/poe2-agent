"""Read the build and game choices used by the Desk setup wizards."""

import json
import logging
from threading import Lock

from .. import economy_history, loot_policy, mapping_mods, paths, vendor_targets
from ..library import WAYSTONE_TIER_OFFSET
from ..search_goals import game_data
from ..filter_store import Milestones, build_item_classes, defence_mix
from ..gamedata import GameData, game_data_revision
from ..filters import FilterError
from ..library import clean_source
from ..service import Session

logger = logging.getLogger(__name__)


def build_defaults(game):
    session = Session(persist=False)
    if not session.state_file.is_file():
        return None
    try:
        equipped = session.call("items")["items"]
    except Exception:  # A missing or incompatible PoB install still allows manual setup.
        logger.warning("Could not read the loaded build for Campaign setup.", exc_info=True)
        return None
    finally:
        session.close()
    classes = build_item_classes(equipped, game)
    armour = [base for item in equipped if (base := game.base(item.get("base") or ""))
              and base["itemClass"] in loot_policy.ARMOUR]
    mixes = list(dict.fromkeys(mix.replace("ES", "energy_shield") for base in armour if (mix := defence_mix(base))))
    unresolved = list(dict.fromkeys(
        name for item in equipped if str(item.get("slot", "")).startswith("Weapon")
        and (name := item.get("base")) and not game.base(name)
    ))
    if not classes and not mixes and not unresolved:
        return None
    defaults = loot_policy.storm_caster_policy(classes)["campaign"]
    return {"weapons": defaults["weapons"], "offhand": defaults["offhand"],
            "defences": mixes, "unresolvedWeapons": unresolved}


class BuildPrefill:
    """Share the last saved build's gear across setup requests."""

    def __init__(self):
        self.entry = None
        self.lock = Lock()

    @staticmethod
    def identity(game):
        state = paths.state_dir() / "current.xml"
        revision = paths.file_revision(state)
        return (state, revision, paths.pob_dir(), game.dir, game_data_revision(game.dir)) if revision else None

    def peek(self, game):
        identity = self.identity(game)
        entry = self.entry
        if identity is None:
            return None, False
        if entry and entry[0] == identity:
            return entry[1], False
        return None, True

    def load(self, game):
        with self.lock:
            build, pending = self.peek(game)
            if not pending:
                return build
            identity = self.identity(game)
            build = build_defaults(game)
            if self.identity(game) == identity:
                self.entry = identity, build
                return build
            return None


def level_choices():
    """The levels the setup offers for signals_from and for each waystone band's hide_below."""
    name = loot_policy.styles.level_name
    return {"signalLevels": [{"value": level, "label": name(level)} for level in loot_policy.styles.SIGNAL_LEVELS],
            "hideLevels": [{"value": level, "label": "Nothing extra" if level == loot_policy.NO_EXTRA_HIDING
                            else f"Below {name(level)}"} for level in loot_policy.SHOW_LEVELS]}


def crafting_breakpoints(shared, game):
    """Each crafting base class's breakpoints and what they unlock, from the game data."""
    from .. import loot_policy_bases

    config = {**loot_policy.default_shared_policy()["crafting_bases"], **(shared.get("crafting_bases") or {})}
    try:
        table = loot_policy_bases.breakpoint_table(config, game)
    except (FilterError, OSError, ValueError, KeyError):
        logger.warning("Could not read the crafting base breakpoints for setup.", exc_info=True)
        return {}
    return {item_class: [{"level": point["level"], "unlocks": [row["text"] for row in point["unlocks"]]}
                         for point in points] for item_class, points in table.items()}


def setup_options(desk, flow, active, prefill):
    plan = active or {}
    shared = desk.plans.shared_policy()
    result = {"profile": plan.get("name"), "policy": plan.get("policy"), "shared": shared,
              "baseFilters": desk.base_options, "baseFilter": plan.get("base") or desk.choose_base({}),
              **level_choices(), "craftingBreakpoints": crafting_breakpoints(shared, desk.store.game)}
    if flow == "campaign":
        weapons = set().union(*(classes for kind, classes in vendor_targets.KINDS if kind.endswith("weapons")))
        try:
            ladder = desk.stage.ladder()
        except FileNotFoundError as exc:
            raise FilterError("Campaign area data is missing. Run poe2 data update, then reopen setup.") from exc
        milestones = Milestones(ladder, plan.get("milestones"))
        campaign = (result["policy"] or {}).get("campaign", {})
        build, build_pending = prefill.peek(desk.store.game)
        weapons.update(campaign.get("weapons", []))
        if build:
            weapons.update(build["weapons"])
        acts = sorted(ladder.acts(), key=lambda act: act["areaLevels"][0])
        acts = [act for act in acts if 0 < act["areaLevels"][0] < loot_policy.MAPS_AREA_LEVEL]
        defence = [(milestones.level(row.get("from")) or 1,
                    milestones.level(row.get("to")) or loot_policy.MAPS_AREA_LEVEL, row["allow"])
                   for row in campaign.get("defence", [])]
        interludes = {area.act for area in ladder.campaign if area.key.startswith("P")}
        used_names = {name.casefold() for candidate in desk.plans.all()
                      for name in (candidate["name"], candidate.get("output") or candidate["name"])}
        used_names.update(name.casefold() for name in result["baseFilters"])
        new_name = "Campaign"
        suffix = 2
        while new_name.casefold() in used_names:
            new_name = f"Campaign {suffix}"
            suffix += 1
        result.update(
            newName=new_name,
            build=build,
            buildPending=build_pending,
            tripleDefence=any(base["itemClass"] in loot_policy.ARMOUR and base["dropLevel"] < loot_policy.MAPS_AREA_LEVEL
                              and (defence_mix(base) or "").count("/") == 2 for base in desk.store.game.bases),
            weaponFamilies={family: sorted(classes) for family, classes in vendor_targets.WEAPON_FAMILIES.items()},
            defaults=loot_policy.storm_caster_policy()["campaign"],
            weapons=sorted(weapons),
            acts=[{"number": act["act"],
                   "label": "Interludes" if not act["act"] or act["act"] in interludes else f"Act {act['act']}",
                   "start": f"act:{act['act']}" if act["act"] else str(act["areaLevels"][0])} for act in acts],
            defenceByAct=[next((allow for start, end, allow in defence if start <= act["areaLevels"][0] < end),
                               [] if defence else None) for act in acts],
        )
    else:
        result["areaOffset"] = WAYSTONE_TIER_OFFSET
        result["leagueAge"] = economy_history.league_age()
        result["modUnlocks"] = mapping_mods.mod_unlocks(game_data(desk.store.game.dir)) or None
        result["keep"] = [{"id": entry.id, "name": f"Waystone {entry.label}" if entry.waystone else entry.label,
                           "group": "Waystones" if entry.waystone else entry.group_label,
                           "enabled": entry.enabled, "minimum": entry.minimum}
                          for entry in mapping_mods.entries(enabled_only=False)]
    return result


def unique_catalogue():
    """The unique library the filter compiler caches, or None before a compile has built it.
    This never starts Path of Building: the picker waits for the cache instead."""
    cache = paths.home() / "loot-unique-catalogue.json"
    try:
        rows = json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return rows if isinstance(rows, list) else None


def chance_uniques(rows, game):
    """Uniques with a base in the game data, for the Orb of Chance picker. A Unique with a
    restricted source (a boss or encounter) cannot be made by chancing its base, so it is flagged."""
    found = {}
    for row in rows:
        name, base_name = row.get("name"), row.get("base")
        base = game.base(base_name) if name and base_name else None
        if base is None:
            continue
        restricted = clean_source(row.get("source"))
        found.setdefault(name.casefold(), {
            "name": name, "base": base["name"], "itemClass": base["itemClass"],
            "chanceable": not restricted, **({"restrictedSource": restricted} if restricted else {}),
        })
    return sorted(found.values(), key=lambda entry: entry["name"].casefold())


# Recent keep search previews by settings and game data revision. Proving the patterns against
# RePoE takes most of a second, and setup asks again after every change on the mapping step, often
# for settings it has already seen (a toggle switched off and on again, or an unrelated card).
_KEEP_PREVIEWS: dict = {}
_KEEP_PREVIEW_LIMIT = 16
_KEEP_PREVIEW_LOCK = Lock()


def keep_preview(shared):
    key = (json.dumps(shared, sort_keys=True), game_data_revision(paths.repoe_dir()))
    with _KEEP_PREVIEW_LOCK:
        cached = _KEEP_PREVIEWS.pop(key, None)
        if cached is not None:
            _KEEP_PREVIEWS[key] = cached
            return json.loads(cached)
    result = mapping_mods.compile_cards(GameData(), shared=shared)
    preview = {key: result[key] for key in ("cards", "conditions", "roundedFloors", "waystoneTierMinimum")}
    with _KEEP_PREVIEW_LOCK:
        _KEEP_PREVIEWS[key] = json.dumps(preview)
        while len(_KEEP_PREVIEWS) > _KEEP_PREVIEW_LIMIT:
            _KEEP_PREVIEWS.pop(next(iter(_KEEP_PREVIEWS)))
    return preview
