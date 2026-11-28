"""poe.ninja character pages.

Character pages come in two shapes:
  https://poe.ninja/poe2/builds/<league>/character/<account-slug>/<name>
  https://poe.ninja/poe2/profile/<account-slug>/<league>/character/<name>

Since November 2026 poe.ninja serves character data only from /api/protected/ routes that
block automated clients, and it asks tools not to import characters automatically. So these
links are recognised and answered with instructions instead of being fetched. poe.ninja
Path of Building share links (/poe2/pob/<id>) still work and are handled in buildcode.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import unquote

from .buildcode import BuildSourceError, ResolvedBuild

_BUILDS = re.compile(
    r"^https?://(?:www\.)?poe\.ninja/poe2/builds/(?P<league>[\w-]+)/character/(?P<account>[^/?#]+)/(?P<name>[^/?#]+)"
)
_PROFILE = re.compile(
    r"^https?://(?:www\.)?poe\.ninja/poe2/profile/(?P<account>[^/?#]+)/(?:(?P<league>[\w-]+)/)?character/(?P<name>[^/?#]+)"
)


@dataclass
class CharacterLink:
    account: str
    name: str
    league: str | None

    @property
    def account_name(self) -> str:
        """poe.ninja writes Name#1234 as Name-1234 in URLs."""
        head, sep, tail = self.account.rpartition("-")
        return f"{head}#{tail}" if sep and tail.isdigit() else self.account


def parse_character_link(link: str) -> CharacterLink | None:
    for pattern in (_BUILDS, _PROFILE):
        match = pattern.match(link)
        if match:
            return CharacterLink(
                account=unquote(match.group("account")),
                name=unquote(match.group("name")),
                league=match.group("league"),
            )
    return None


def is_character_link(link: str) -> bool:
    return parse_character_link(link) is not None


def resolve_character(link: str) -> ResolvedBuild:
    character = parse_character_link(link)
    who = f"{character.name} ({character.account_name})" if character else "this character"
    raise BuildSourceError(
        f"poe.ninja no longer allows tools to fetch character pages, so {who} cannot be imported from this link. "
        "On the poe.ninja page, use the Path of Building export button and paste the code here, "
        "or share it through pobb.in or poe.ninja's PoB link and paste that link."
    )
