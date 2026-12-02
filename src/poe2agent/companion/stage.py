"""Which part of a staged item filter is active at the current area level, and what changes next.

The game reports which filter it loaded. If that filter was compiled from a filter plan, the plan's
rules and milestones say which rules apply at each area level.

Which filter is loaded comes from two places. The settings file names the local filter selected in
the options and is written when the selection changes. The log names an online filter each time
the game loads it, which it does at every start while one is selected; a local filter leaves no
line. So an online filter is taken to be loaded when the log reported it after the last game start
and after the settings file was last written, and otherwise the settings file's filter is. A
local filter was last loaded at the later of the game start and the settings change.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from .. import paths
from ..filter_store import DATA_VERSION_HEADER, Milestones, PlanStore, describe_level
from ..library import AreaLadder

logger = logging.getLogger(__name__)


def selected_filter(key: str = "item_filter_loaded_successfully") -> str | None:
    """The filter the game last loaded successfully, from its settings file. The key item_filter
    is the one chosen in the options, which the game may have refused.

    The log only reports reloads of online filters, so the settings file is the reliable source
    for a local filter selected in the options.
    """
    try:
        config = paths.filter_dir() / "poe2_production_Config.ini"
        text = config.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    match = re.search(rf"^{key}=(.+)$", text, re.MULTILINE)
    return match.group(1).strip() or None if match else None


def _mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def stale_input(plans, name, compiled, output=None):
    if compiled is None:
        return "Filter has not been compiled"
    if output is not None:
        try:
            with output.open(encoding="utf-8", errors="replace") as file:
                recorded = next((line.removeprefix(DATA_VERSION_HEADER).strip()
                                 for _, line in zip(range(4), file)
                                 if line.startswith(DATA_VERSION_HEADER)), None)
        except OSError:
            recorded = None
        if recorded is not None and recorded != (paths.active_version() or {}).get("id"):
            return "Game data changed"
    inputs = (
        ("Profile changed", plans._path(name)),
        ("Shared settings changed", plans.dir / plans.SHARED_FILE),
        ("Game data changed", paths.repoe_dir() / "base_items.json"),
        ("Game data changed", paths.repoe_dir() / "item_classes.json"),
    )
    return next((reason for reason, path in inputs if (_mtime(path) or 0) > compiled), None)


# A compiled filter written within this many seconds of the load is taken to be the loaded one.
RELOAD_SLACK_SECONDS = 2.0


class FilterStage:
    """Called on every state push, so the settings file and the plans are read again only when
    their modification times change, and the answer is kept for the same inputs."""

    def __init__(self, use_settings: bool = True) -> None:
        self._ladder: AreaLadder | None = None
        self.use_settings = use_settings
        self._selected: tuple[float | None, str | None] | None = None
        self._plans: tuple[tuple[Any, ...], list[dict[str, Any]]] | None = None
        self._answer: tuple[tuple[Any, ...], dict[str, Any] | None] | None = None

    def ladder(self) -> AreaLadder:
        if self._ladder is None:
            self._ladder = AreaLadder.from_pob()
        return self._ladder

    def _selected_filter(self) -> str | None:
        stamp = _mtime(paths.filter_dir() / "poe2_production_Config.ini")
        if self._selected is None or self._selected[0] != stamp:
            self._selected = (stamp, selected_filter())
        return self._selected[1]

    def _all_plans(self) -> tuple[tuple[Any, ...], list[dict[str, Any]]]:
        store = PlanStore()
        files = sorted(store.dir.glob("*.json")) if store.dir.is_dir() else []
        signature = tuple((path.name, _mtime(path)) for path in files)
        if self._plans is None or self._plans[0] != signature:
            self._plans = (signature, store.all())
        return self._plans

    def loaded(self, last_filter: dict[str, Any] | None, game_start: float | None) -> dict[str, Any] | None:
        """The filter the game has loaded and when it loaded it, from the settings file and the
        log's last filter line (see the module notes): {filter, time, source}, where source is
        "log" or "settings"."""
        logged = last_filter if last_filter and last_filter.get("ok") is not False and last_filter.get("filter") else None
        selected, stamp = None, None
        if self.use_settings:
            selected = self._selected_filter()
            stamp = self._selected[0] if self._selected else None
        log_time = float(logged["time"]) if logged and logged.get("time") else None
        if logged and (not selected or (log_time is not None and log_time >= (game_start or 0) and log_time > (stamp or 0))):
            return {"filter": logged["filter"], "time": log_time, "source": "log"}
        if selected:
            times = [moment for moment in (stamp, game_start) if moment]
            return {"filter": selected, "time": max(times) if times else None, "source": "settings"}
        return None

    def plan_summaries(self, loaded: dict[str, Any] | None) -> list[dict[str, Any]]:
        _, plans = self._all_plans()
        return [self.plan_summary(plan, loaded) for plan in plans]

    def plan_summary(self, plan: dict[str, Any], loaded: dict[str, Any] | None) -> dict[str, Any]:
        output = plan.get("output") or plan["name"]
        compiled, loaded_at, selected, reload = self._output_status(output, loaded)
        return {
            "name": plan["name"],
            "base": plan.get("base"),
            "output": output,
            "ruleCount": len(plan.get("rules", [])),
            "compiledAt": compiled,
            "loadedAt": loaded_at,
            "selected": selected,
            "needsReload": reload,
            **({"loadWarnings": plan["loadWarnings"]} if plan.get("loadWarnings") else {}),
        }

    @staticmethod
    def _output_status(output: str, loaded: dict[str, Any] | None) -> tuple[float | None, float | None, bool, bool]:
        compiled = _mtime(paths.filter_dir() / f"{output}.filter")
        selected = bool(loaded and loaded["filter"].removesuffix(".filter").lower() == output.lower())
        loaded_at = loaded["time"] if selected and loaded else None
        reload = compiled is not None and loaded_at is not None and compiled > loaded_at + RELOAD_SLACK_SECONDS
        return compiled, loaded_at, selected, reload

    def load_status(self, output: str, loaded: dict[str, Any] | None, game_start: float | None) -> dict[str, Any] | None:
        """Whether the game loaded a plan's compiled filter, as far as its files show.

        state is "loaded" when the game started after the compile and its settings file names the
        filter as both chosen and loaded, or the log says it loaded since. It is "not-loaded" when
        the filter is chosen but another one, or none, is named as loaded (lastLoaded), and "unknown"
        otherwise: a local filter leaves no line in the log, and any changed option writes the
        settings file, so its time does not prove a reload. None before the first compile.
        """
        compiled, _, selected, reload = self._output_status(output, loaded)
        if compiled is None:
            return None
        if loaded and loaded.get("source") == "log":
            if selected and loaded["time"] and loaded["time"] >= compiled:
                return {"state": "loaded", "time": loaded["time"]}
        elif self.use_settings and (selected_filter("item_filter") or "").removesuffix(".filter").lower() == output.lower():
            if selected and game_start and game_start >= compiled:
                return {"state": "loaded", "time": game_start}
            if not selected:
                return {"state": "not-loaded", "lastLoaded": loaded["filter"].removesuffix(".filter") if loaded else None}
        return {"state": "unknown", "selected": selected, "needsReload": reload}

    def online_error(self, last_filter: dict[str, Any] | None) -> dict[str, Any] | None:
        """Why the game refused an online filter, unless a local filter was chosen since."""
        if not last_filter or last_filter.get("ok") is not False:
            return None
        if self.use_settings and (selected_filter("item_filter") or "").lower().endswith(".filter"):
            written = _mtime(paths.filter_dir() / "poe2_production_Config.ini")
            if written and written > last_filter.get("time", 0):
                return None
        return last_filter

    def warning(self, loaded: dict[str, Any] | None) -> dict[str, Any] | None:
        """A warning when the loaded filter is not the output of any filter plan (unplanned), or
        when its plan was compiled again after the game loaded it (reload). None without plans."""
        if not loaded:
            return None
        try:
            _, plans = self._all_plans()
            outputs = {str(plan.get("output") or plan["name"]): plan for plan in plans}
        except Exception:  # noqa: BLE001 - a broken plan folder must not break the live page
            return None
        if not outputs:
            return None
        name = loaded["filter"].removesuffix(".filter")
        output = next((output for output in outputs if output.lower() == name.lower()), None)
        if output is None:
            return {"kind": "unplanned", "filter": name, "source": loaded["source"], "planned": sorted(outputs)}
        compiled, loaded_at, _, reload = self._output_status(output, loaded)
        plan = outputs[output]
        reload_warning = ({"kind": "reload", "filter": output, "plan": plan["name"],
                           "compiled": compiled, "loaded": loaded_at} if reload else None)
        if "policy" in plan:
            reason = self.stale_reason(plan["name"], compiled, output)
            if reason:
                return {"kind": "stale", "filter": output, "plan": plan["name"], "reason": reason,
                        **({"reload": reload_warning} if reload_warning else {})}
        return reload_warning

    def stale_reason(self, name, compiled, output=None):
        plans = PlanStore()
        path = paths.filter_dir() / f"{output or name}.filter" if compiled is not None else None
        reason = stale_input(plans, name, compiled, path)
        return reason + " - Apply in Desk" if reason else None

    def __call__(self, filter_name: str | None, area_level: int, *, selected: bool = False) -> dict[str, Any] | None:
        """The plan's stage for a filter at an area level. `selected` says the name is already the
        loaded filter (from loaded()); otherwise the settings file's filter is preferred."""
        if self.use_settings and not selected:
            filter_name = self._selected_filter() or filter_name
        if not filter_name or not area_level:
            return None
        try:
            signature, plans = self._all_plans()
        except Exception:  # noqa: BLE001 - a broken plan folder must not break the live page
            return {"filter": filter_name, "plan": None}
        key = (filter_name, area_level, signature, _mtime(PlanStore().dir / PlanStore.SHARED_FILE))
        if self._answer is None or self._answer[0] != key:
            self._answer = (key, self._compute(filter_name, area_level, plans))
        return self._answer[1]

    @staticmethod
    def _plan_for(filter_name: str, plans: list[dict[str, Any]]) -> dict[str, Any] | None:
        name = filter_name.removesuffix(".filter").lower()
        return next((p for p in plans if (p.get("output") or p["name"]).lower() == name), None)

    def active_profile(self, loaded: dict[str, Any] | None) -> dict[str, Any] | None:
        """The profile whose output matches the result of loaded()."""
        if loaded is None:
            return None
        _, plans = self._all_plans()
        plan = self._plan_for(loaded["filter"], plans)
        return plan if plan and "policy" in plan else None

    def _compute(self, filter_name: str, area_level: int, plans: list[dict[str, Any]]) -> dict[str, Any] | None:
        plan = None
        try:
            plan = self._plan_for(filter_name, plans)
            if plan is None:
                return {"filter": filter_name, "plan": None}
            milestones = Milestones(self.ladder(), plan.get("milestones"))
            rules = []
            for rule in plan.get("rules", []):
                if rule.get("disabled"):
                    continue
                rules.append((rule, milestones.level(rule.get("from")), milestones.level(rule.get("to"))))
            if "policy" in plan:
                rules.append(({"name": "loot-policy", "note": "Loot policy"}, None, None))
                campaign = plan["policy"].get("campaign", {})
                if area_level < milestones.level("maps") and campaign.get("hide_other_armour"):
                    previous = None
                    for row in campaign.get("defence", []):
                        start, end = milestones.level(row.get("from")), milestones.level(row.get("to"))
                        if previous and previous[2] == start and previous[0]["allow"] == row["allow"]:
                            previous = (previous[0], previous[1], end)
                            rules[-1] = previous
                        else:
                            previous = ({"name": "armour-selection", "allow": row["allow"]}, start, end)
                            rules.append(previous)
                for entry in (*plan["policy"].get("wanted", []), *PlanStore().shared_policy().get("wanted", [])):
                    if "from" in entry or "to" in entry:
                        name = next(entry[key] for key in ("base", "class", "unique", "currency") if key in entry)
                        rules.append(({"name": name, "note": entry.get("note")}, milestones.level(entry.get("from")),
                                      milestones.level(entry.get("to"))))
        except Exception:
            logger.exception("Could not compute filter stage for %s", filter_name)
            return {"filter": filter_name, "plan": plan["name"] if plan else None}
        label = lambda rule: rule.get("note") or rule["name"].replace("-", " ")  # noqa: E731
        active = [label(rule) for rule, start, end in rules if (start or 1) <= area_level and (end is None or area_level < end)]
        upcoming = sorted({level for _, start, end in rules for level in (start, end) if level is not None and level > area_level})
        change = None
        if upcoming:
            at = upcoming[0]
            change = {
                "areaLevel": at,
                "where": describe_level(self.ladder(), at),
                "starts": [label(rule) for rule, start, _ in rules if start == at],
                "ends": [label(rule) for rule, _, end in rules if end == at],
            }
        return {"filter": filter_name, "plan": plan["name"], "active": active, "next": change}
