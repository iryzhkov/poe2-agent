"""Turn whatever the user pastes into something Path of Building can load.

Accepts PoB codes, PoB XML, Build Planner JSON, passive ID lists, files holding
those formats, and links to pobb.in, poe.ninja or Pastebin.
"""

from __future__ import annotations

import base64
import errno
import json
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) poe2-agent/0.1"


class BuildSourceError(ValueError):
    """The input could not be turned into a build."""


@dataclass
class ResolvedBuild:
    """Resolved PoB XML, Build Planner data, or character JSON."""

    source: str
    xml: str | None = None
    character_json: str | None = None
    name: str | None = None
    planner_json: dict | None = None


def decode_code(code: str) -> str:
    """Decode a PoB build code (URL-safe base64 of zlib-compressed XML) into XML."""
    cleaned = re.sub(r"\s+", "", code).replace("+", "-").replace("/", "_")
    try:
        raw = base64.urlsafe_b64decode(cleaned + "=" * (-len(cleaned) % 4))
        return zlib.decompress(raw).decode("utf-8")
    except (ValueError, zlib.error) as exc:
        raise BuildSourceError("This is not a valid Path of Building code") from exc


def encode_xml(xml: str) -> str:
    """Encode PoB XML as a shareable build code."""
    return base64.urlsafe_b64encode(zlib.compress(xml.encode("utf-8"), 9)).decode("ascii")


def fetch_text(url: str, timeout: float = 20.0) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise BuildSourceError(f"{url} returned HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise BuildSourceError(f"Could not reach {url}: {exc.reason}") from exc


_SCHEMELESS_POBB = re.compile(r"^(?:www\.)?pobb\.in/", re.I)

# (pattern, raw-code URL template, label). Each pattern captures the paste id.
PASTE_SITES: list[tuple[re.Pattern[str], str, str]] = [
    (re.compile(r"^https?://(?:www\.)?pobb\.in/(?:pob/)?([\w-]+)(?:/raw)?/?$"), "https://pobb.in/pob/{0}", "pobb.in"),
    (
        re.compile(r"^https?://(?:www\.)?poe2?\.ninja/(?:poe2/)?pob/(?:raw/)?([\w-]+)/?$"),
        "https://poe.ninja/poe2/pob/raw/{0}",
        "poe.ninja",
    ),
    (re.compile(r"^https?://(?:www\.)?pastebin\.com/(?:raw/)?(\w+)/?$"), "https://pastebin.com/raw/{0}", "pastebin"),
]


def paste_url(link: str) -> tuple[str, str] | None:
    """Return (raw code URL, site label) for a supported paste link, or None."""
    if _SCHEMELESS_POBB.match(link):
        link = "https://" + link
    url = urlsplit(link)
    raw = url._replace(netloc=url.netloc.lower(), query="", fragment="").geturl()
    for pattern, template, label in PASTE_SITES:
        match = pattern.match(raw)
        if match:
            return template.format(match.group(1)), label
    return None


def looks_like_xml(text: str) -> bool:
    head = text.lstrip()[:200]
    return head.startswith("<?xml") or head.startswith("<PathOfBuilding")


def resolve(text: str) -> ResolvedBuild:
    """Resolve a pasted code, XML, file path or link into a loadable build."""
    resolved = _resolve(text)
    if resolved.xml is not None:
        check_poe2(resolved.xml)
    return resolved


def check_poe2(xml: str) -> ET.Element:
    """Validate the full document before passing it to PoB."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise BuildSourceError(f"Invalid or incomplete Path of Building XML ({exc}).") from exc
    if root.tag == "PathOfBuilding":
        raise BuildSourceError("This is a Path of Exile 1 build. Only Path of Exile 2 builds can be loaded.")
    if root.tag != "PathOfBuilding2":
        raise BuildSourceError("Expected Path of Building 2 XML.")
    return root


def _resolve(text: str) -> ResolvedBuild:
    value = text.strip()
    if not value:
        raise BuildSourceError("Nothing to load")

    if looks_like_xml(value):
        return ResolvedBuild(source="xml", xml=value)

    if value.startswith(("{", "[")):
        try:
            data = json.loads(value)
        except json.JSONDecodeError as exc:
            raise BuildSourceError(f"Invalid build JSON: {exc.msg} at line {exc.lineno}, column {exc.colno}.") from exc
        if isinstance(data, list):
            return ResolvedBuild(source="passive list", planner_json={"passives": data})
        planner_fields = {"passives", "skills", "class", "ascendancy", "inventory_slots"}
        if "character" in data or "equipment" in data or "items" in data:
            return ResolvedBuild(source="character JSON", character_json=value)
        if data.keys() & planner_fields or isinstance(data.get("name"), str):
            return ResolvedBuild(source="Build Planner JSON", planner_json=data)
        raise BuildSourceError("Expected a Build Planner object or a list of passive IDs.")

    if value.startswith(("http://", "https://")) or _SCHEMELESS_POBB.match(value):
        site = paste_url(value)
        if site:
            url, label = site
            try:
                body = fetch_text(url).strip()
                xml = body if looks_like_xml(body) else decode_code(body)
                check_poe2(xml)
            except (BuildSourceError, UnicodeError, TimeoutError) as exc:
                raise BuildSourceError(f"Could not load the {label} build: {exc}") from exc
            return ResolvedBuild(source=label, xml=xml)
        from . import ninja

        if ninja.is_character_link(value):
            return ninja.resolve_character(value)
        raise BuildSourceError(
            "Unsupported link. Use a pobb.in, poe.ninja or pastebin link, a poe.ninja character page, or a PoB code."
        )

    if len(value) < 4096 and "\n" not in value:
        candidate = Path(value).expanduser()
        try:
            if candidate.is_file():
                return _resolve(candidate.read_text(encoding="utf-8-sig"))
        except OSError as exc:
            if exc.errno != errno.ENAMETOOLONG:
                raise BuildSourceError(f"Could not read the build file: {exc.strerror}") from exc

    return ResolvedBuild(source="code", xml=decode_code(value))
