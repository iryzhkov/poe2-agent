import pytest

from poe2agent.buildcode import BuildSourceError, resolve
from poe2agent.ninja import parse_character_link


def test_builds_page_link():
    link = parse_character_link("https://poe.ninja/poe2/builds/forbiddenrites/character/aer0_-2690/GassiusClay")
    assert (link.account, link.name, link.league) == ("aer0_-2690", "GassiusClay", "forbiddenrites")
    assert link.account_name == "aer0_#2690"


def test_profile_page_links_with_and_without_league():
    with_league = parse_character_link("https://poe.ninja/poe2/profile/aer0_-2690/forbiddenrites/character/GassiusClay")
    assert (with_league.name, with_league.league) == ("GassiusClay", "forbiddenrites")
    without = parse_character_link("https://poe.ninja/poe2/profile/aer0_-2690/character/GassiusClay")
    assert (without.name, without.league) == ("GassiusClay", None)


def test_character_links_explain_how_to_export():
    with pytest.raises(BuildSourceError, match="Path of Building export"):
        resolve("https://poe.ninja/poe2/builds/forbiddenrites/character/aer0_-2690/GassiusClay")
