"""Check the Host header and browser write requests before dispatch."""

import ipaddress
import re
import socket
from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse

from .. import settings


# An IPv6 address in an HTTP authority must be bracketed.
_AUTHORITY = re.compile(r"(\[[0-9a-fA-F:.]+\]|[a-zA-Z0-9_.-]+)(?::[0-9]+)?")


def _allowed(authority, names):
    match = _AUTHORITY.fullmatch(authority)
    if match is None:
        return False
    host = match[1].lower()
    if host.startswith("["):
        try:
            return ipaddress.ip_address(host[1:-1]).version == 6
        except ValueError:
            return False
    if host.rstrip(".") in names:
        return True
    try:
        return ipaddress.ip_address(host).version == 4
    except ValueError:
        return False


def _origin(url):
    parsed = urlsplit(url)
    port = parsed.port
    if port is None:
        port = {"http": 80, "https": 443}.get(parsed.scheme)
    return parsed.scheme, parsed.hostname, port


def _write_rejection(request):
    if request.method in {"GET", "HEAD", "OPTIONS", "TRACE"}:
        return None
    sites = request.headers.getlist("sec-fetch-site")
    if sites and sites not in (["same-origin"], ["none"]):
        return JSONResponse({"error": "Writes require a same-origin request."}, status_code=403)
    origins = request.headers.getlist("origin")
    if origins:
        try:
            parsed = urlsplit(origins[0])
            same_origin = (len(origins) == 1
                           and not (parsed.path or parsed.query or parsed.fragment or parsed.username is not None)
                           and _origin(origins[0]) == _origin(str(request.url)))
        except ValueError:
            same_origin = False
        if not same_origin:
            return JSONResponse({"error": "Writes require the companion's own origin."}, status_code=403)
    content_types = request.headers.getlist("content-type")
    if (len(content_types) != 1
            or content_types[0].partition(";")[0].strip().lower() != "application/json"):
        return JSONResponse({"error": "Expected application/json"}, status_code=415)
    return None


class TrustedHosts:
    def __init__(self, app):
        self.app = app
        hostname = socket.gethostname().lower().rstrip(".")
        short_name = hostname.partition(".")[0]
        self.local_names = {"localhost", hostname, short_name, short_name + ".local", hostname + ".local"}

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            hosts = [value.decode("latin-1") for key, value in scope["headers"] if key == b"host"]
            names = self.local_names | {
                name.lower().rstrip(".") for name in settings.get("companion.allowed_hosts")
            }
            if len(hosts) != 1 or not _allowed(hosts[0], names):
                rejected = ", ".join(repr(host) for host in hosts) or "(missing)"
                message = (f"Invalid host header: {rejected}. To allow an extra hostname, set "
                           "companion.allowed_hosts or POE2AGENT_COMPANION_ALLOWED_HOSTS.")
                await PlainTextResponse(message, status_code=400)(scope, receive, send)
                return
            rejection = _write_rejection(Request(scope))
            if rejection is not None:
                await rejection(scope, receive, send)
                return
        await self.app(scope, receive, send)
