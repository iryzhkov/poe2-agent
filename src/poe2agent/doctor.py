"""poe2 doctor: checks what the tool needs on this computer and says how to fix what is missing.

Each check has a status: ok, info (worth knowing, nothing to do), warn (something works less well)
or fail (something the companion or the filter tools need is missing). `poe2 doctor` exits 1 when
any check fails. Everything the checks touch outside the settings (the computer's folders, ports,
network addresses, programs and the Windows firewall) comes from a Probes object, so tests run every
check against a fake computer.
"""

from __future__ import annotations

import json
import re
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import time
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import gamepaths, paths, settings
from .bridge import LUAJIT_MINIMUM

STALE_LOG_DAYS = 7  # a log not written for this long is probably not the install that is played
FIREWALL_RULE = "poe2 companion"


@dataclass(frozen=True)
class Check:
    name: str
    status: str  # ok, info, warn or fail
    detail: str
    fix: str | None = None


def _port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("0.0.0.0" if host in ("", "::") else host, port))
        except OSError:
            return False
    return True


def _companion_answers(port: int) -> bool:
    """Whether a companion page already answers on this computer's port."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=2) as response:
            return isinstance(json.loads(response.read()), dict)
    except (OSError, ValueError):
        return False


def _lan_addresses() -> list[str]:
    """This computer's IPv4 addresses that a tablet on the same network could use."""
    found = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            udp.connect(("192.0.2.1", 9))  # picks the outgoing interface; nothing is sent
            found.append(udp.getsockname()[0])
    except OSError:
        pass
    try:
        found += [info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        pass
    return [address for address in dict.fromkeys(found) if not address.startswith(("127.", "0.", "169.254."))]


def _firewall_rule(port: int) -> bool | None:
    """Windows: whether an inbound rule named FIREWALL_RULE exists for the port (None: unknown)."""
    try:
        result = subprocess.run(["netsh", "advfirewall", "firewall", "show", "rule", f"name={FIREWALL_RULE}"],
                                capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.returncode == 0 and str(port) in result.stdout


def _lua_version(program: str) -> str | None:
    try:
        result = subprocess.run([program, "-v"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return (result.stdout or result.stderr).strip() if result.returncode == 0 else None


@dataclass
class Probes:
    system: gamepaths.System = field(default_factory=gamepaths.System.current)
    now: Callable[[], float] = time.time
    port_free: Callable[[str, int], bool] = _port_free
    companion_answers: Callable[[int], bool] = _companion_answers
    lan_addresses: Callable[[], list[str]] = _lan_addresses
    which: Callable[[str], str | None] = shutil.which
    lua_version: Callable[[str], str | None] = _lua_version
    firewall_rule: Callable[[int], bool | None] = _firewall_rule


def _age(seconds: float) -> str:
    if seconds < 90:
        return f"{max(seconds, 0):.0f} s"
    if seconds < 5400:
        return f"{seconds / 60:.0f} min"
    if seconds < 2 * 86400:
        return f"{seconds / 3600:.0f} h"
    return f"{seconds / 86400:.0f} days"


def _writable(folder: Path) -> str | None:
    """None when a file can be created in the folder, else why not."""
    try:
        with tempfile.NamedTemporaryFile(dir=folder, prefix=".poe2-doctor-", delete=True):
            pass
    except OSError as exc:
        return str(exc)
    return None


def _settings_check() -> Check:
    try:
        current = settings.current()
    except settings.SettingsError as exc:
        return Check("settings", "fail", "; ".join(exc.errors),
                     f"fix the keys named above in {exc.path or 'the environment'} (poe2 settings validate)")
    if current.exists:
        return Check("settings", "ok", f"{current.path}")
    return Check("settings", "info", f"no settings file, so the defaults apply ({current.path})",
                 "poe2 settings init writes a commented template there")


def _log_checks(probes: Probes) -> list[Check]:
    current = settings.current()
    source = current.source("game.client_log")
    found = gamepaths.client_logs(probes.system)
    log = paths.client_log(probes.system)
    hint = "set game.client_log in the settings file to the game's logs/Client.txt (poe2 settings path)"
    if source != "default":
        where = f"from {source}" if source.startswith("env") else "from the settings file"
        if not log.is_file():
            return [Check("game log", "fail", f"{log} ({where}) does not exist", "correct the path; " + hint)]
    elif not found:
        installs = gamepaths.install_dirs(probes.system)
        detail = (f"no logs/Client.txt in {', '.join(str(item.path) for item in installs)}" if installs
                  else "no Path of Exile 2 install found in the Steam libraries or the standalone client's folders")
        return [Check("game log", "fail", detail, "start the game once, or " + hint)]
    else:
        where = f"found: {found[0].where}"
    checks = []
    stat = log.stat()
    age = probes.now() - stat.st_mtime
    if stat.st_size == 0:
        checks.append(Check("game log", "warn", f"{log} ({where}) is empty", "start the game once"))
    elif age > STALE_LOG_DAYS * 86400:
        checks.append(Check("game log", "warn", f"{log} ({where}) was last written {_age(age)} ago",
                            "if you play another install, " + hint))
    else:
        checks.append(Check("game log", "ok", f"{log} ({where}), last written {_age(age)} ago"))
    others = [item for item in found if item.path != log]
    if others:
        checks.append(Check("game log", "info", "other logs: " + ", ".join(f"{item.path} ({item.where})" for item in others)))
    return checks


def _game_folder_checks(probes: Probes) -> list[Check]:
    current = settings.current()
    hint = "set game.filter_dir in the settings file to the game's 'My Games/Path of Exile 2' folder"
    try:
        folder = paths.filter_dir(probes.system)
    except FileNotFoundError:
        tried = ", ".join(str(item.path) for item in gamepaths.documents_candidates(probes.system)[:4])
        return [Check("game folder", "fail", f"the 'My Games/Path of Exile 2' folder was not found (tried {tried})",
                      "start the game once, or " + hint)]
    source = current.source("game.filter_dir")
    found = gamepaths.documents_dir(probes.system) if source == "default" else None
    where = found.where if found else ("from the settings file" if source == "file" else f"from {source}")
    if not folder.is_dir():
        return [Check("game folder", "fail", f"{folder} ({where}) does not exist", hint)]
    if (problem := _writable(folder)) is not None:
        return [Check("game folder", "fail", f"{folder} ({where}) is not writable: {problem}",
                      "filters and Build Planner files are written there; check the folder's permissions")]
    checks = [Check("game folder", "ok", f"{folder} ({where}), writable")]
    if not (folder / "poe2_production_Config.ini").is_file():
        checks.append(Check("game folder", "warn", "no poe2_production_Config.ini in it: the game has not used this folder",
                            "start the game once, or " + hint))
    try:
        planner = paths.build_planner_dir(probes.system)
        checks.append(Check("build planner", "ok" if planner.is_dir() else "info",
                            f"{planner}" + ("" if planner.is_dir() else " (created on the first plan export)")))
    except FileNotFoundError:
        pass
    return checks


def _companion_checks(probes: Probes) -> list[Check]:
    current = settings.current()
    host, port = current.get("companion.host"), current.get("companion.port")
    checks = []
    if probes.port_free(host, port):
        checks.append(Check("companion", "ok", f"port {port} is free for poe2 companion"))
    elif probes.companion_answers(port):
        checks.append(Check("companion", "ok", f"a companion is already running on port {port}"))
    else:
        checks.append(Check("companion", "fail", f"port {port} is used by another program",
                            "set companion.port in the settings file to a free port, or poe2 companion --port N"))
    if host in ("127.0.0.1", "localhost", "::1"):
        checks.append(Check("companion", "warn", f"companion.host is {host}: only this computer can open the page",
                            'set companion.host = "0.0.0.0" to open it on a tablet'))
    else:
        addresses = probes.lan_addresses() if host in ("0.0.0.0", "::", "") else [host]
        if addresses:
            checks.append(Check("companion", "info", "open on a tablet on the same network: "
                                + ", ".join(f"http://{address}:{port}" for address in addresses)))
        else:
            checks.append(Check("companion", "warn", "no network address found: a tablet cannot reach this computer",
                                "connect this computer to the same network as the tablet"))
        if probes.system.windows:
            rule = probes.firewall_rule(port)
            command = (f'netsh advfirewall firewall add rule name="{FIREWALL_RULE}" dir=in action=allow '
                       f"protocol=TCP localport={port} profile=private")
            if rule:
                checks.append(Check("firewall", "ok", f"the '{FIREWALL_RULE}' rule allows port {port}"))
            else:
                checks.append(Check("firewall", "warn" if rule is False else "info",
                                    "Windows Firewall may block the tablet: allow Python on private networks when "
                                    "Windows asks, or add a rule", f"in an administrator terminal: {command}"))
    return checks


def _clipboard_checks(probes: Probes) -> list[Check]:
    if not probes.system.platform.startswith("linux"):
        return [Check("clipboard", "warn", "copying searches to the clipboard works on Linux only for now",
                      "the companion page shows each search; copy it from there")]
    checks = []
    if probes.which("wl-copy"):
        checks.append(Check("clipboard", "ok", "wl-copy (Wayland clipboard)"))
    else:
        checks.append(Check("clipboard", "warn", "wl-copy not found: searches are not copied to the desktop clipboard",
                            "install wl-clipboard"))
    if probes.which("xclip"):
        checks.append(Check("clipboard", "ok", "xclip (the game's X clipboard under Proton)"))
    else:
        checks.append(Check("clipboard", "warn", "xclip not found: the game under Proton may not see copied searches",
                            "install xclip"))
    return checks


def _pob_check(probes: Probes) -> Check:
    pob = paths.pob_dir()
    luajit = probes.which("luajit")
    if pob.is_dir() and luajit:
        version = probes.lua_version(luajit) or ""
        timestamp = re.match(r"LuaJIT 2\.1\.(\d+)", version)
        if not timestamp or int(timestamp[1]) < 1784580905:
            return Check("path of building", "warn", "LuaJIT may be too old for PoB's Lua syntax.",
                         f"Install {LUAJIT_MINIMUM} and lua-utf8.")
        return Check("path of building", "ok", f"PoB has a recent LuaJIT. Minimum: {LUAJIT_MINIMUM}.")
    missing = [name for name, ok in (("Path of Building (poe2 setup)", pob.is_dir()), ("luajit", bool(luajit))) if not ok]
    return Check("path of building", "info", "not available: " + ", ".join(missing),
                 f"Build tools need {LUAJIT_MINIMUM} and lua-utf8. The companion and filters can run without them.")


def _content_checks() -> list[Check]:
    """The zone notes' patch against the game data, and content the companion saw that the notes
    do not know. Informational only; the database is skipped when the companion has not run."""
    from .companion import unknown
    from .companion.content import Content
    from .companion.tracker import Tracker

    try:
        content = Content()
    except (OSError, ValueError) as exc:
        return [Check("zone notes", "warn", f"the zone notes could not be read: {exc}")]
    checks = []
    hint = unknown.content_version_hint(content)
    if hint is not None:
        status = "info" if hint["newer"] or hint["dataVersion"] is None else "ok"
        checks.append(Check("zone notes", status, hint["message"],
                            "the game is newer than the notes: poe2 content unknown lists new zones and rewards seen"
                            if hint["newer"] else None))
    db = paths.home() / "companion.db"
    if not db.is_file():
        return checks
    try:
        tracker = Tracker(db)
        try:
            if warning := tracker.log_format_warning():
                checks.append(Check("game log", "warn", warning))
            found = unknown.unknown_content(tracker, content)
        finally:
            tracker.close()
    except (OSError, sqlite3.Error) as exc:
        return checks + [Check("unknown content", "warn", f"could not read {db}: {exc}")]
    zones, rewards = len(found["zones"]), len(found["rewards"])
    if not zones and not rewards:
        checks.append(Check("unknown content", "ok", "every campaign zone and reward line the companion saw is in the zone notes"))
    else:
        checks.append(Check("unknown content", "info",
                            f"{zones} zone{'s' if zones != 1 else ''} and {rewards} reward line{'s' if rewards != 1 else ''} "
                            "seen by the companion are not in the zone notes",
                            "poe2 content unknown prints them as a YAML stub for the zone notes"))
    return checks


def run(probes: Probes | None = None) -> list[Check]:
    probes = probes or Probes()
    first = _settings_check()
    if first.status == "fail":
        return [first]  # every other check reads the settings
    checks = [first]
    data = paths.home()
    if data.is_dir():
        problem = _writable(data)
        checks.append(Check("data folder", "fail" if problem else "ok", f"{data}" + (f" is not writable: {problem}" if problem else ""),
                            "set paths.data_dir in the settings file to a writable folder" if problem else None))
    else:
        checks.append(Check("data folder", "info", f"{data} (created when first needed)"))
    installs = gamepaths.install_dirs(probes.system)
    if installs:
        checks.append(Check("game install", "ok", ", ".join(f"{item.path} ({item.where})" for item in installs)))
    else:
        checks.append(Check("game install", "info", "no install found in the Steam libraries or the standalone client's folders"))
    checks += _log_checks(probes)
    checks += _game_folder_checks(probes)
    checks += _companion_checks(probes)
    checks += _clipboard_checks(probes)
    checks.append(_pob_check(probes))
    enabled, why = settings.trade_studies()
    checks.append(Check("trade studies", "info", f"{'on' if enabled else 'off'} ({why})"))
    checks += _content_checks()
    return checks


def report(checks: list[Check]) -> str:
    width = max(len(check.name) for check in checks)
    lines = []
    for check in checks:
        lines.append(f"{check.status.upper():<5} {check.name:<{width}}  {check.detail}")
        if check.fix and check.status != "ok":
            lines.append(f"{'':<5} {'':<{width}}  fix: {check.fix}")
    failed = sum(check.status == "fail" for check in checks)
    warned = sum(check.status == "warn" for check in checks)
    lines.append(f"\n{failed} problem{'s' if failed != 1 else ''}, {warned} warning{'s' if warned != 1 else ''}")
    return "\n".join(lines)


def as_json(checks: list[Check]) -> list[dict]:
    return [asdict(check) for check in checks]
