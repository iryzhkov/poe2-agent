"""Write request checks for the Desk filter manager."""

import hmac
from collections import deque
from dataclasses import dataclass, field
from math import ceil
from time import monotonic
from urllib.parse import urlsplit

from starlette.exceptions import HTTPException

from .. import settings


ATTEMPT_IDLE_SECONDS = 300
PENALTY_IDLE_SECONDS = 3600


@dataclass
class Attempts:
    failures: deque = field(default_factory=deque)
    until: float = 0
    penalty: int = 0
    seen: float = 0

    def expires(self):
        idle = PENALTY_IDLE_SECONDS if self.penalty else ATTEMPT_IDLE_SECONDS
        return max(self.seen, self.until) + idle


def _origin(url):
    parsed = urlsplit(url)
    port = parsed.port
    if port is None:
        port = {"http": 80, "https": 443}.get(parsed.scheme)
    return parsed.scheme, parsed.hostname, port


class FilterWriteAuth:
    def __init__(self):
        self.clients: dict[str, Attempts] = {}
        self.next_cleanup = 0.0

    def check(self, request):
        if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
            raise HTTPException(415, "Filter edits require application/json.")
        origin = request.headers.get("origin")
        if origin is not None:
            try:
                parsed = urlsplit(origin)
                same_origin = (not (parsed.path or parsed.query or parsed.fragment or parsed.username is not None)
                               and _origin(origin) == _origin(str(request.url)))
            except ValueError:
                same_origin = False
            if not same_origin:
                raise HTTPException(403, "Filter edits require the companion's own origin.")

        now = monotonic()
        client = request.client.host if request.client else ""
        if now >= self.next_cleanup:
            self.clients = {key: entry for key, entry in self.clients.items()
                            if now < entry.expires()}
            self.next_cleanup = now + 60

        entry = self.clients.get(client)
        if entry and now < entry.until:
            remaining = str(ceil(entry.until - now))
            raise HTTPException(429, f"Too many PIN attempts. Try again in {remaining} seconds.",
                                headers={"Retry-After": remaining})

        supplied = request.headers.get("X-Edit-Pin")
        if supplied is None:
            raise HTTPException(401, "Enter the edit PIN.")
        actual = settings.current().get("companion.edit_pin")
        if hmac.compare_digest(supplied.encode(), actual.encode()):
            self.clients.pop(client, None)
            return

        if entry is None or now >= entry.expires():
            entry = self.clients[client] = Attempts()
        entry.seen = now
        while entry.failures and entry.failures[0] <= now - 60:
            entry.failures.popleft()
        entry.failures.append(now)
        if len(entry.failures) >= 5:
            entry.penalty = min(480, max(60, entry.penalty * 2))
            entry.until = now + entry.penalty
            entry.failures.clear()
        raise HTTPException(401, "The edit PIN was rejected.")
