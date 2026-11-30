"""Check the Host header before dispatching companion requests."""

import ipaddress
import re
import socket

from starlette.responses import PlainTextResponse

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


class TrustedHosts:
    def __init__(self, app):
        self.app = app
        hostname = socket.gethostname().lower().rstrip(".")
        self.local_names = {"localhost", hostname, hostname + ".local"}

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            hosts = [value.decode("latin-1") for key, value in scope["headers"] if key == b"host"]
            names = self.local_names | {
                name.lower().rstrip(".") for name in settings.get("companion.allowed_hosts")
            }
            if len(hosts) != 1 or not _allowed(hosts[0], names):
                await PlainTextResponse("Invalid host header", status_code=400)(scope, receive, send)
                return
        await self.app(scope, receive, send)
