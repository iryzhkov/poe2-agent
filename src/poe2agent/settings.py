"""User settings: one TOML file, layered over environment variables, auto-detection and defaults.

The file is config.toml in the platform's config folder (platformdirs.user_config_dir):
~/.config/poe2-agent on Linux (or $XDG_CONFIG_HOME/poe2-agent), %APPDATA%\\poe2-agent on Windows
and ~/Library/Application Support/poe2-agent on macOS. POE2AGENT_CONFIG names another file.

Each value is chosen in this order, highest first: a command-line flag (where the command has one),
the key's POE2AGENT_* environment variable, the config file, auto-detection, the built-in default.
Every default is what the tool did before the file existed, so a missing or empty file changes
nothing. `poe2 settings show` prints each value with where it came from.

The file is checked for changes (modification time and size) whenever settings are read, so a
running companion picks up an edit without a restart. If an edit makes the file invalid while a
process runs, that process keeps its last valid settings and says so once; a process that starts
with an invalid file stops with the list of errors, each naming its key.
"""

from __future__ import annotations

import difflib
import json
import logging
import math
import os
import sys
import time
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import platformdirs

APP_NAME = "poe2-agent"
CONFIG_ENV = "POE2AGENT_CONFIG"
SCHEMA_VERSION = 1
AUTO = "auto"
# Environment values that turn a switch off; anything else turns it on, as before the config file.
_OFF = ("0", "off", "false", "no")
logger = logging.getLogger(__name__)


class SettingsError(ValueError):
    """The settings are invalid. errors has one message per problem, each starting with its key."""

    def __init__(self, path: Path | None, errors: list[str]) -> None:
        self.path = path
        self.errors = errors
        super().__init__((f"{path}: " if path else "") + "; ".join(errors))


@dataclass(frozen=True)
class Key:
    name: str  # dotted, as in the file: [companion] port = 8099 is companion.port
    default: Any
    kind: str  # str, str_list, path, int, float or bool
    help: str
    env: str | None = None
    minimum: float | None = None
    maximum: float | None = None
    auto: bool = False  # "auto" is also accepted and means auto-detect (or decide at use)
    choices: tuple[str, ...] = ()  # a str key that takes only these values


KEYS: tuple[Key, ...] = (
    Key("game.league", AUTO, "str", "League for prices and trade studies; auto picks the current softcore "
        "challenge league.", auto=True),
    Key("game.client_log", AUTO, "path", "The game's logs/Client.txt, which the companion follows.",
        env="POE2AGENT_CLIENT_LOG", auto=True),
    Key("game.filter_dir", AUTO, "path", "The game's 'My Games/Path of Exile 2' folder, where item filters live.",
        env="POE2AGENT_FILTER_DIR", auto=True),
    Key("game.build_planner_dir", AUTO, "path", "The game's BuildPlanner folder; auto is BuildPlanner inside "
        "filter_dir.", auto=True),
    Key("paths.data_dir", AUTO, "path", "Where poe2-agent keeps Path of Building, game data, runs and saved "
        "searches; auto is the platform's data folder (~/.local/share/poe2-agent on Linux).",
        env="POE2AGENT_HOME", auto=True),
    Key("paths.guides_dir", AUTO, "path", "Folder of campaign guide JSON files for poe2 guide; auto is guides "
        "under the data folder.", env="POE2AGENT_GUIDES_DIR", auto=True),
    Key("vendor.profile", "sorceress-campaign", "str", "Vendor search profile for vendor-regex and the "
        "companion: a shipped one or one under [vendor.profiles].", env="POE2AGENT_VENDOR_PROFILE"),
    Key("vendor.auto_copy", True, "bool", "Copy the level band's vendor search to the clipboard on town entry.",
        env="POE2AGENT_VENDOR_AUTO_COPY"),
    Key("companion.host", "0.0.0.0", "str", "Address the companion listens on: 0.0.0.0 is every network "
        "(for a tablet), 127.0.0.1 this computer only."),
    Key("companion.port", 8099, "int", "Port of the companion page.", minimum=1, maximum=65535),
    Key("companion.allowed_hosts", (), "str_list", "Extra hostnames accepted by the companion.",
        env="POE2AGENT_COMPANION_ALLOWED_HOSTS"),
    Key("companion.edit_pin", "0000", "str", "PIN for editing filters from the Desk.",
        env="POE2AGENT_EDIT_PIN"),
    Key("companion.under_level_margin", 3, "int", "A character more than this many levels below the zone "
        "counts as under-levelled.", minimum=0, maximum=20),
    Key("companion.projection_factor", 1.2, "float", "The projected finish assumes the rest of the run goes "
        "this much slower than the baseline run (1.2 is 20% slower).", minimum=0.5, maximum=5),
    Key("companion.afk_idle_seconds", 90, "int", "No controller input for this long counts as AFK.",
        minimum=10, maximum=86400),
    Key("companion.silence_seconds", 600, "int", "A log silence this long is an unknown gap: not counted "
        "beyond its first minute.", minimum=60, maximum=86400),
    Key("companion.hideout_summary_seconds", 20, "int", "On entering the hideout while mapping, the session "
        "summary leads for this long, then the Trade panel takes over (a tap switches any time).",
        minimum=0, maximum=600),
    Key("companion.sound.enabled", True, "bool", "Sound on for a device that has not chosen yet."),
    Key("companion.sound.volume", 0.5, "float", "Volume (0 to 1) for a device that has not chosen yet.",
        minimum=0, maximum=1),
    Key("filters.watchdog", True, "bool", "No longer used: filters do not use prices, so nothing is recompiled "
        "when the game starts. Kept so older settings files still load.", env="POE2AGENT_FILTER_WATCHDOG"),
    Key("economy.hourly_snapshots", True, "bool", "While the companion runs, store poe.ninja's exchange prices "
        "once an hour (one request per category, about 13 an hour, conditional and paced) for the Trade panel's "
        "economy pulse. On by default because the companion itself is opt-in, the load matches one page view an "
        "hour, and a missed hour cannot be fetched later.", env="POE2AGENT_ECONOMY_HOURLY_SNAPSHOTS"),
    Key("economy.arbitrage_scan", True, "bool", "After each hourly snapshot, scan poe.ninja's exchange for "
        "arbitrage (spreads between the Divine, Exalted and Chaos price of an item, and hourly moves) on a "
        "background thread, for the Trade panel and the town view. Mostly cached: about one paced request per "
        "scanned item an hour.", env="POE2AGENT_ECONOMY_ARBITRAGE_SCAN"),
    Key("trade.studies", AUTO, "bool", "Bulk price studies on the official trade site. They send many "
        "requests, so they are opt-in: auto keeps them on only where studies were run before.",
        env="POE2AGENT_TRADE_STUDIES", auto=True),
    Key("trade.contact", "", "str", "How the trade site can reach you (an email or URL), sent in the "
        "User-Agent of trade requests; needed when studies = true."),
    Key("stash.league_stage", "early", "str", "League stage for the stash searches: early keeps the top two "
        "tiers of a good mod, late only the top tier (and only top spell levels on wands and staves). "
        "Nothing switches it for you.", choices=("early", "late")),
    Key("stash.archetype", "", "str", "Build template for 'keep for my build' stash searches, from "
        "stash_rules.yaml (such as caster-lightning-ci); empty hides those searches."),
)
BY_NAME = {key.name: key for key in KEYS}
# Sections that hold keys, such as companion and companion.sound.
SECTIONS = sorted({key.name.rsplit(".", 1)[0] for key in KEYS} | {"companion", "vendor.profiles"})
PROFILE_FIELDS = ("extends", "bands", "patterns", "gates", "targets")


@dataclass(frozen=True)
class Settings:
    path: Path
    exists: bool
    values: dict[str, Any]
    sources: dict[str, str]  # default, file or env:NAME
    vendor_profiles: dict[str, dict[str, Any]]  # from [vendor.profiles], merged over the shipped ones

    def get(self, name: str) -> Any:
        return self.values[name]

    def source(self, name: str) -> str:
        return self.sources[name]


def config_path() -> Path:
    configured = os.environ.get(CONFIG_ENV)
    if configured:
        return Path(configured).expanduser()
    return Path(platformdirs.user_config_dir(APP_NAME, appauthor=False, roaming=True)) / "config.toml"


def default_data_dir() -> Path:
    """The platform's data folder; on Linux the same ~/.local/share/poe2-agent as before."""
    return Path(platformdirs.user_data_dir(APP_NAME, appauthor=False))


def _show(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _expected(key: Key) -> str:
    if key.choices:
        return "one of " + ", ".join(f'"{choice}"' for choice in key.choices)
    kind = {"str_list": "an array of hostnames", "str": "a string", "path": "a path", "bool": "true or false"}.get(key.kind)
    if kind is None:
        noun = "an integer" if key.kind == "int" else "a number"
        if key.minimum is not None and key.maximum is not None:
            bounds = (int(key.minimum), int(key.maximum)) if key.kind == "int" else (key.minimum, key.maximum)
            kind = f"{noun} from {bounds[0]:g} to {bounds[1]:g}"
        else:
            kind = noun
    return f'{kind} or "auto"' if key.auto else kind


def _convert(key: Key, value: Any, base: Path | None) -> Any:
    """The value checked and converted for its key; ValueError names what was expected."""
    if key.auto and value == AUTO:
        return AUTO
    ok = False
    if key.kind == "bool":
        ok = isinstance(value, bool)
    elif key.kind == "int":
        ok = isinstance(value, int) and not isinstance(value, bool)
    elif key.kind == "float":
        ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        value = float(value) if ok else value
    elif key.kind == "str_list":
        ok = isinstance(value, list) and all(isinstance(item, str) and item.strip() for item in value)
        if ok:
            value = tuple(item.strip() for item in value)
    elif key.kind in ("str", "path"):
        ok = isinstance(value, str) and (key.kind == "str" or value.strip() != "")
    if ok and key.kind in ("int", "float"):
        ok = (key.minimum is None or value >= key.minimum) and (key.maximum is None or value <= key.maximum)
    if ok and key.choices:
        ok = value in key.choices
    if not ok:
        if key.name == "companion.edit_pin":
            raise ValueError(f"expected {_expected(key)}")
        raise ValueError(f"expected {_expected(key)}, got {_show(value)}")
    if key.kind == "path":
        path = Path(value).expanduser()
        # A relative path in the file is relative to the file's folder.
        return str(base / path if base is not None and not path.is_absolute() else path)
    return value


def _from_env(key: Key, raw: str) -> Any:
    if key.auto and raw.strip().lower() == AUTO:
        return AUTO
    if key.kind == "str_list":
        return _convert(key, raw.split(",") if raw.strip() else [], None)
    if key.kind == "bool":
        return raw.strip().lower() not in _OFF
    if key.kind == "path":
        return raw
    if key.kind in ("int", "float"):
        try:
            number = int(raw) if key.kind == "int" else float(raw)
        except ValueError:
            raise ValueError(f"expected {_expected(key)}, got {_show(raw)}") from None
        return _convert(key, number, None)
    return raw


def _suggest(name: str) -> str:
    match = difflib.get_close_matches(name, [*BY_NAME, *SECTIONS, "schema"], n=1, cutoff=0.6)
    return f" (did you mean {match[0]}?)" if match else ""


def _walk(table: dict[str, Any], prefix: str, found: dict[str, Any], errors: list[str]) -> None:
    for name, value in table.items():
        dotted = f"{prefix}{name}"
        if dotted == "schema":
            if value != SCHEMA_VERSION:
                errors.append(f"schema: expected {SCHEMA_VERSION}, got {_show(value)}")
        elif dotted in BY_NAME or dotted == "vendor.profiles":
            found[dotted] = value
        elif dotted in SECTIONS:
            if isinstance(value, dict):
                _walk(value, dotted + ".", found, errors)
            else:
                errors.append(f"{dotted}: expected a table, got {_show(value)}")
        else:
            errors.append(f"{dotted}: unknown key{_suggest(dotted)}")


def _check_profiles(raw: Any, errors: list[str]) -> dict[str, dict[str, Any]]:
    """Vendor profiles from the file, each merged over the shipped profile it extends (or the shipped
    profile of the same name), and compiled once to find bad patterns and searches that are too long."""
    from . import vendor

    if not isinstance(raw, dict):
        errors.append(f"vendor.profiles: expected a table of profiles, got {_show(raw)}")
        return {}
    shipped = vendor.shipped_profiles()
    profiles: dict[str, dict[str, Any]] = {}
    for name, table in raw.items():
        where = f"vendor.profiles.{name}"
        if not isinstance(table, dict):
            errors.append(f"{where}: expected a table, got {_show(table)}")
            continue
        before = len(errors)
        for field in table:
            if field not in PROFILE_FIELDS:
                match = difflib.get_close_matches(field, PROFILE_FIELDS, n=1)
                errors.append(f"{where}.{field}: unknown key" + (f" (did you mean {match[0]}?)" if match else ""))
        extends = table.get("extends")
        if extends is not None and extends not in shipped:
            errors.append(f"{where}.extends: expected a shipped profile ({', '.join(sorted(shipped))}), got {_show(extends)}")
            continue
        profile = {field: value for field, value in shipped.get(extends or name, {}).items()}
        profile.update({field: table[field] for field in ("bands", "patterns", "gates", "targets") if field in table})
        if "targets" in table:
            from . import vendor_targets

            known = vendor_targets.targets()
            listed = table["targets"]
            if not isinstance(listed, list) or not all(isinstance(item, str) and item in known for item in listed):
                errors.append(f"{where}.targets: expected a list of vendor target ids from data/vendor_targets.yaml, "
                              f"got {_show(listed)}")
        bands = profile.get("bands")
        if not isinstance(bands, list) or not bands:
            errors.append(f"{where}.bands: expected a list of bands such as {{ level = 1, movement = 10 }}")
        else:
            previous = 0
            for index, band in enumerate(bands):
                spot = f"{where}.bands[{index}]"
                if not isinstance(band, dict):
                    errors.append(f"{spot}: expected a table, got {_show(band)}")
                    continue
                level = band.get("level")
                if not isinstance(level, int) or isinstance(level, bool) or not previous < level <= 100:
                    errors.append(f"{spot}.level: expected a character level from {previous + 1} to 100, "
                                  f"higher than the band before, got {_show(level)}")
                else:
                    previous = level
                for field, value in band.items():
                    numeric = isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 999
                    if field != "level" and not (numeric or isinstance(value, str)):
                        errors.append(f"{spot}.{field}: expected a minimum from 1 to 999 or text, got {_show(value)}")
        for field in ("patterns", "gates"):
            value = profile.get(field, [] if field == "gates" else None)
            if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value) or (
                    field == "patterns" and not value):
                errors.append(f"{where}.{field}: expected a list of search patterns, got {_show(value)}")
        if len(errors) == before:
            for index, band in enumerate(profile["bands"]):
                try:
                    vendor.compile_band(name, profile, band["level"], None)
                except KeyError as exc:
                    errors.append(f"{where}.bands[{index}]: the patterns use {{{exc.args[0]}}}, which this band does "
                                  "not set")
                except (ValueError, IndexError) as exc:
                    errors.append(f"{where}.bands[{index}]: {exc}")
        if len(errors) == before:
            profiles[name] = profile
    return profiles


def parse(text: str, path: Path | None = None) -> tuple[dict[str, Any], dict[str, dict[str, Any]], list[str]]:
    """Check a config file's text: (values by dotted key, vendor profiles, errors)."""
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        return {}, {}, [f"not valid TOML: {exc}"]
    found: dict[str, Any] = {}
    errors: list[str] = []
    _walk(raw, "", found, errors)
    base = path.parent if path is not None else None
    values: dict[str, Any] = {}
    for name, value in found.items():
        if name == "vendor.profiles":
            continue
        try:
            values[name] = _convert(BY_NAME[name], value, base)
        except ValueError as exc:
            errors.append(f"{name}: {exc}")
    profiles = _check_profiles(found["vendor.profiles"], errors) if "vendor.profiles" in found else {}
    if "vendor.profile" in values:
        from . import vendor

        named = found.get("vendor.profiles")
        known = {*vendor.shipped_profiles(), *(named if isinstance(named, dict) else ())}
        if values["vendor.profile"] not in known:
            errors.append(f"vendor.profile: expected one of {', '.join(sorted(known))}, "
                          f"got {_show(values['vendor.profile'])}")
    if values.get("stash.archetype"):
        from . import stash_rules

        templates = stash_rules.rules_data()["archetypes"]
        if values["stash.archetype"] not in templates:
            errors.append(f"stash.archetype: expected one of {', '.join(sorted(templates))} or \"\", "
                          f"got {_show(values['stash.archetype'])}")
    if values.get("trade.studies") is True and not values.get("trade.contact", "").strip():
        errors.append("trade.contact: needed when trade.studies is true, so the trade site can reach you "
                      "(an email address or a URL)")
    return values, profiles, errors


def load(path: Path | None = None, environ: Mapping[str, str] | None = None) -> Settings:
    """The settings from a file (default: config_path()) and the environment. Raises SettingsError."""
    path = path or config_path()
    environ = os.environ if environ is None else environ
    try:
        text = path.read_text(encoding="utf-8")
        exists = True
    except FileNotFoundError:
        text, exists = "", False
    except OSError as exc:
        raise SettingsError(path, [f"could not read the file: {exc}"]) from exc
    values, profiles, errors = parse(text, path)
    if errors:
        raise SettingsError(path, errors)
    effective: dict[str, Any] = {}
    sources: dict[str, str] = {}
    env_errors = []
    for key in KEYS:
        raw = environ.get(key.env) if key.env else None
        if raw:  # an empty variable counts as unset, as it always has
            try:
                effective[key.name], sources[key.name] = _from_env(key, raw), f"env:{key.env}"
            except ValueError as exc:
                env_errors.append(f"{key.env} ({key.name}): {exc}")
        elif key.name in values:
            effective[key.name], sources[key.name] = values[key.name], "file"
        else:
            effective[key.name], sources[key.name] = key.default, "default"
    if env_errors:
        raise SettingsError(None, env_errors)
    return Settings(path, exists, effective, sources, profiles)


_cache: dict[str, Any] = {}


def current() -> Settings:
    """The settings in effect, read again when the file or a POE2AGENT_* variable changes."""
    path = config_path()
    try:
        stat = path.stat()
        stamp: tuple[int, int] | None = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        stamp = None
    key = (str(path), stamp, tuple(os.environ.get(item.env or "") for item in KEYS if item.env))
    cached = _cache.get("entry")
    # A file changed in the last two seconds is read again: two quick saves of the same size can
    # share a modification time on file systems with coarse timestamps.
    settled = stamp is None or time.time_ns() - stamp[0] > 2_000_000_000
    if cached is not None and cached[0] == key and settled:
        return cached[1]
    try:
        settings = load(path)
    except SettingsError as exc:
        previous = cached[1] if cached is not None and cached[1].path == path else None
        if previous is None:
            raise
        if _cache.get("warned") != key:
            _cache["warned"] = key
            print(f"settings: keeping the last valid settings: {exc}", file=sys.stderr, flush=True)
        return previous
    _cache["entry"] = (key, settings)
    return settings


def get(name: str) -> Any:
    return current().get(name)


def data_dir(settings: Settings | None = None) -> Path:
    configured = (settings or current()).get("paths.data_dir")
    return default_data_dir() if configured == AUTO else Path(configured)


def trade_studies(settings: Settings | None = None) -> tuple[bool, str]:
    """Whether bulk trade studies may run, and why. With "auto" (the default) they stay on where they
    were used before: the data folder already holds a study or a study queue. A new install has
    neither, so there they are off until trade.studies = true."""
    settings = settings or current()
    value = settings.get("trade.studies")
    if value != AUTO:
        return bool(value), settings.source("trade.studies")
    folder = data_dir(settings) / "trade"
    try:
        used = any((folder / "studies").glob("*.json")) or (folder / "study-queue.json").exists()
    except OSError:
        used = False
    if used:
        return True, f"auto: earlier studies in {folder}"
    return False, "auto: no earlier studies (off for a new install)"


def user_agent_contact(settings: Settings | None = None) -> str:
    return str((settings or current()).get("trade.contact")).strip()


def _toml(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    return json.dumps(value, ensure_ascii=False)  # a TOML basic string


TEMPLATE_HEADER = """\
# poe2-agent settings. Every key is optional: a key left commented out keeps its default, which is
# what the tool does without this file. A POE2AGENT_* environment variable named next to a key
# takes precedence over the file, and a command-line flag (such as companion --port) over both.
# Check the file with `poe2 settings validate` and the values in effect with `poe2 settings show`.

schema = 1
"""

PROFILE_EXAMPLE = """\

# Your own vendor search profiles, used when vendor.profile names them. A profile with the name of a
# shipped one (sorceress-campaign) replaces the parts it sets; "extends" starts from a shipped one.
# Each band starts at a character level; numbers are minimum values (movement speed), text is
# put into the patterns as written. Patterns are joined with | into one search term, gates are
# separate terms; the whole search must stay within the game's 250 characters.
#
# [vendor.profiles.my-witch]
# extends = "sorceress-campaign"
# bands = [
#   { level = 1, movement = 10, skills = '(ld|os) sp.*ls$' },
#   { level = 33, movement = 20, skills = '(ld|os) sp.*ls$' },
# ]
# patterns = ['^{movement}% inc.*mov', '^\\+\\d.* to .*{skills}', '^(stone|thawing) ch']
"""


def template() -> str:
    """A config file with every key commented out at its default, grouped by section."""
    lines = [TEMPLATE_HEADER]
    section = None
    for key in KEYS:
        table, _, name = key.name.rpartition(".")
        if table != section:
            lines.append(f"\n[{table}]")
            section = table
        lines.append(f"# {key.help}" + (f" Environment: {key.env}." if key.env else ""))
        lines.append(f"# {name} = {_toml(key.default)}")
        if key.name == "vendor.auto_copy":
            lines.append(PROFILE_EXAMPLE.rstrip("\n"))
    return "\n".join(lines) + "\n"


def init(path: Path | None = None, force: bool = False) -> Path:
    """Write the commented template; an existing file is kept unless force is set."""
    path = path or config_path()
    if path.exists() and not force:
        raise FileExistsError(f"{path} already exists; pass --force to replace it with the template")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(template())
    return path


def set_value(name: str, value: Any, path: Path | None = None) -> Settings:
    """Write one key into the config file and return the settings now in effect. The rest of the
    file (comments, order, other keys) stays as it is; a missing file is created. The new file is
    checked before it replaces the old one, so an invalid value raises SettingsError and changes
    nothing."""
    key = BY_NAME.get(name)
    if key is None:
        raise SettingsError(None, [f"{name}: unknown key{_suggest(name)}"])
    path = path or config_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = f"schema = {SCHEMA_VERSION}\n"
    table, _, field = name.rpartition(".")
    entry = f"{field} = {_toml(value)}"
    lines = text.splitlines()
    start = next((index for index, line in enumerate(lines) if line.strip() == f"[{table}]"), None)
    if start is None:
        lines += ["", f"[{table}]", entry]
    else:
        end = next((index for index in range(start + 1, len(lines)) if lines[index].lstrip().startswith("[")),
                   len(lines))
        existing = next((index for index in range(start + 1, end)
                         if lines[index].split("=", 1)[0].strip() == field and "=" in lines[index]), None)
        if existing is not None:
            lines[existing] = entry
        else:
            # After the section's last line that is not blank, so a commented default stays above it.
            while end > start + 1 and not lines[end - 1].strip():
                end -= 1
            lines.insert(end, entry)
    updated = "\n".join(lines) + "\n"
    _, _, errors = parse(updated, path)
    if errors:
        raise SettingsError(path, errors)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(updated)
    os.replace(temporary, path)
    _cache.clear()
    return load(path)


def validate(path: Path | None = None) -> list[str]:
    """Every problem in a config file (and the environment), each naming its key; [] when valid."""
    try:
        load(path)
    except SettingsError as exc:
        return exc.errors
    return []


def effective(settings: Settings | None = None) -> list[dict[str, Any]]:
    """Every key's value in effect and where it came from, with auto values detected now."""
    from . import gamepaths, paths

    settings = settings or current()
    system = gamepaths.System.current()

    def client_log() -> tuple[Any, str]:
        found = gamepaths.client_logs(system)
        if found:
            return str(found[0].path), f"auto: {found[0].where}"
        return str(gamepaths.default_client_log(system)), "auto: not found yet (waits for this path)"

    def filter_dir() -> tuple[Any, str]:
        found = gamepaths.documents_dir(system)
        return (str(found.path), f"auto: {found.where}") if found else (None, "auto: not found")

    def build_planner_dir() -> tuple[Any, str]:
        try:
            return str(paths.build_planner_dir(system)), "auto"
        except FileNotFoundError:
            return None, "auto: not found"

    detectors = {
        "game.client_log": client_log,
        "game.filter_dir": filter_dir,
        "game.build_planner_dir": build_planner_dir,
        "paths.data_dir": lambda: (str(paths.home()), "auto"),
        "paths.guides_dir": lambda: (str(paths.guides_dir()), "auto"),
    }
    rows = []
    for key in KEYS:
        value, source = settings.get(key.name), settings.source(key.name)
        if key.name == "companion.edit_pin":
            value = "(hidden)"
        if key.name == "trade.studies":
            enabled, why = trade_studies(settings)
            if value == AUTO:
                value, source = enabled, why
        elif value == AUTO and key.name in detectors:
            value, source = detectors[key.name]()
        rows.append({"key": key.name, "value": value, "source": source})
    for name in sorted(settings.vendor_profiles):
        rows.append({"key": f"vendor.profiles.{name}", "value": settings.vendor_profiles[name], "source": "file"})
    return rows
