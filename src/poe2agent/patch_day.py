"""One command for a patch day: update the game data, update the base filters, compile every plan
and validate what was written, with a short summary of each step.

It chains the commands docs/launch-day.md lists and adds nothing of its own. A step that fails is
reported and the next one still runs, because an older base or older game data still compiles a
filter the game loads. With dry_run nothing is installed or written: the base filters are only
previewed and the plans are compiled in memory.
"""

from __future__ import annotations

from typing import Any, Callable

from . import filter_base, filter_store, versions

FALLBACK = ("If the game refuses a compiled filter, select the plain base filter (for example NeverSink's) "
            "under Options > Game > Item Filter, then `poe2 filter base undo --base NAME` or `poe2 data use previous`.")


def _error(exc: Exception) -> str:
    return exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)


def _data_step(ref: str | None, dry_run: bool) -> dict[str, Any]:
    if dry_run:
        status = versions.status()
        active = status.get("active") or {}
        return {"skipped": "dry run", "version": active.get("id"), "gameVersion": active.get("gameVersion")}
    result = versions.update(ref, activate=True)
    entry, smoke = result["version"], result["smoke"]
    row = {"version": entry["id"], "gameVersion": entry.get("gameVersion"), "unchanged": result["unchanged"],
           "activated": result["activated"], "checksOk": smoke["ok"], "warnings": result.get("warnings", [])}
    if not smoke["ok"]:
        row["failedChecks"] = {name: text for name, text in smoke["checks"].items() if text != "ok"}
    if result.get("next"):
        row["next"] = result["next"]
    return row


def _base_steps(dry_run: bool, updater: filter_base.BaseUpdater) -> list[dict[str, Any]]:
    rows = []
    for base in updater.status()["bases"]:
        row: dict[str, Any] = {"base": base["name"], "version": base.get("version")}
        rows.append(row)
        if not base.get("updateAvailable"):
            row["result"] = "up to date"
            continue
        try:
            preview = updater.preview(base["name"])
            row["newVersion"] = preview["new"].get("version")
            row["newlyHidden"] = sum(((plan.get("changes") or {}).get("newlyHidden") or {}).get("count", 0)
                                     for plan in preview["plans"])
            row["unknownNames"] = len(preview.get("unknownNames") or [])
            row["warnings"] = preview.get("warnings", [])
            if preview["errors"] or not preview["token"]:
                row["result"] = "refused"
                row["errors"] = [error.get("message", str(error)) for error in preview["errors"]]
            elif dry_run:
                row["result"] = "previewed (dry run)"
            else:
                updater.commit(updater.prepare_update(preview["token"], base["name"]))
                row["result"] = "updated"
        except Exception as exc:  # noqa: BLE001 - one base must not stop the others or the compiles
            row["result"] = "failed"
            row["errors"] = [_error(exc)]
    return rows


def _plan_steps(dry_run: bool) -> list[dict[str, Any]]:
    store = filter_store.FilterStore()
    plans = filter_store.PlanStore()
    compiler = filter_store.PlanCompiler(store)
    rows = []
    for plan in plans.all():
        name = plan["name"]
        output = plan.get("output") or name
        row: dict[str, Any] = {"plan": name, "output": output}
        rows.append(row)
        try:
            report = plans.compile(name, compiler, write=not dry_run)
        except Exception as exc:  # noqa: BLE001 - one plan must not stop the others
            row["result"] = "failed"
            row["errors"] = [_error(exc)]
            continue
        unknown = report.get("unknownItems") or {}
        missing = unknown.get("notInGameData") or {}
        row.update({
            "result": "compiled in memory (dry run)" if dry_run else "written",
            "blocks": report.get("blocks"),
            "errors": [problem.get("message", str(problem)) for problem in report.get("errors", [])],
            "warnings": report.get("warnings", []),
            "notInGameData": sum(len(names) for names in missing.values()) if isinstance(missing, dict) else len(missing),
            "notInBaseFilter": len(unknown.get("notInBaseFilter") or []),
        })
        if not dry_run:
            try:
                checked = store.validate(output)
                row["validate"] = {"errors": checked["errors"],
                                   "warnings": sum(problem["severity"] != "error" for problem in checked["problems"])}
            except Exception as exc:  # noqa: BLE001
                row["validate"] = {"failed": _error(exc)}
    return rows


def _summary(data: dict[str, Any], bases: list[dict[str, Any]], plans: list[dict[str, Any]]) -> list[str]:
    lines = []
    if data.get("error"):
        lines.append(f"Game data: update failed ({data['error']}); the previous data is still in use.")
    elif data.get("skipped"):
        lines.append(f"Game data: not updated (dry run); in use: {data.get('version')}.")
    else:
        state = "unchanged" if data["unchanged"] else "activated" if data["activated"] else "installed but NOT activated"
        lines.append(f"Game data: {data['version']} (game {data.get('gameVersion')}), {state}."
                     + ("" if data["checksOk"] else " Some checks failed: " + ", ".join(data.get("failedChecks", {})) + "."))
    for row in bases:
        if "error" in row and "base" not in row:
            lines.append(f"Base filters: {row['error']}")
            continue
        text = f"Base {row['base']} {row.get('version')}: {row['result']}"
        if row.get("newVersion"):
            text += f" to {row['newVersion']}, {row.get('newlyHidden', 0)} sample items newly hidden"
        lines.append(text + (" - " + "; ".join(row["errors"]) if row.get("errors") else "") + ".")
    for row in plans:
        text = f"Plan {row['plan']} -> {row['output']}: {row['result']}"
        if row["result"] != "failed":
            text += (f", {len(row['errors'])} errors, {len(row['warnings'])} warnings, "
                     f"{row['notInGameData']} base filter names not in the game data, "
                     f"{row['notInBaseFilter']} game items the base filter does not know")
            if "validate" in row:
                checked = row["validate"]
                text += (f"; validate failed: {checked['failed']}" if "failed" in checked
                         else f"; validate: {checked['errors']} errors, {checked['warnings']} warnings")
        else:
            text += " - " + "; ".join(row["errors"])
        lines.append(text + ".")
    if not plans:
        lines.append("No filter plans to compile.")
    return lines


def run(*, ref: str | None = None, update_data: bool = True, update_bases: bool = True, dry_run: bool = False,
        updater_factory: Callable[[], filter_base.BaseUpdater] = filter_base.BaseUpdater) -> dict[str, Any]:
    """Steps 1 to 4 of the patch-day checklist. ok is false when a step failed or a written filter has errors."""
    if update_data:
        try:
            data = _data_step(ref, dry_run)
        except Exception as exc:  # noqa: BLE001 - the old data still compiles
            data = {"error": _error(exc)}
    else:
        data = {"skipped": "not asked", "version": (versions.status().get("active") or {}).get("id")}
    bases: list[dict[str, Any]] = []
    if update_bases:
        try:
            bases = _base_steps(dry_run, updater_factory())
        except Exception as exc:  # noqa: BLE001 - for example no network: compile on the installed bases
            bases = [{"error": f"could not check for new base filters: {_error(exc)}"}]
    plans = _plan_steps(dry_run)
    ok = ("error" not in data and data.get("checksOk", True)
          and all(row.get("result") not in ("failed", "refused") and "error" not in row for row in bases)
          and all(row["result"] != "failed" and not row["errors"] and not row.get("validate", {}).get("errors")
                  and "failed" not in row.get("validate", {}) for row in plans))
    return {"ok": bool(ok), "summary": _summary(data, bases, plans), "data": data, "bases": bases, "plans": plans,
            "next": ["Reload the compiled filters in the game and look at a few drops.",
                     "Read the warnings and the unknown items with `poe2 filter plan compile NAME --dry-run`.",
                     FALLBACK]}
