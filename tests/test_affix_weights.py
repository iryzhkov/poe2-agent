import json

import pytest

from poe2agent import affix_weights as aw
from poe2agent.gamedata import GameData


@pytest.fixture
def weighted(tmp_path, monkeypatch):
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path))
    data = {
        "bases": {"seq": [{"id_base": "2", "name_base": "Amulet"},
                          {"id_base": "3", "name_base": "Helmet (INT)"}]},
        "modifiers": {"seq": [
            {"id_modifier": "s", "modgroups": '["BaseSpirit"]', "affix": "prefix", "id_mgroup": "1"},
            {"id_modifier": "m", "modgroups": '["Mana"]', "affix": "prefix", "id_mgroup": "1", "name_modifier": "Mana"},
            {"id_modifier": "r", "modgroups": '["Res"]', "affix": "suffix", "id_mgroup": "1"},
            {"id_modifier": "x", "modgroups": '["Missing"]', "affix": "prefix", "id_mgroup": "1"},
            {"id_modifier": "e", "modgroups": '["BaseSpirit"]', "affix": "prefix", "id_mgroup": "2"}]},
        "tiers": {
            "s": {"2": [{"ilvl": "16", "weighting": "100", "nvalues": "[[30,33]]"},
                        {"ilvl": "54", "weighting": "50", "nvalues": "[[47,50]]"}]},
            "m": {"2": [{"ilvl": "1", "weighting": "300", "nvalues": "[[10,20]]"}],
                  "3": [{"ilvl": "1", "weighting": "250", "nvalues": "[[10,20]]"}]},
            "r": {"2": [{"ilvl": "1", "weighting": "10000", "nvalues": "[[5,10]]"}]},
            "x": {"2": [{"ilvl": "1", "weighting": "50", "nvalues": "[[1,2]]"}]},
            "e": {"2": [{"ilvl": "1", "weighting": "999", "nvalues": "[[30,33]]"}]}}}
    mods = {}
    for mod_id, group, level, pair, kind, tags in [
        ("spirit1", "BaseSpirit", 16, (30, 33), "prefix", ["amulet"]),
        ("spirit2", "BaseSpirit", 54, (47, 50), "prefix", ["amulet"]),
        ("mana", "Mana", 1, (10, 20), "prefix", ["amulet", "int_armour"]),
        ("res", "Res", 1, (5, 10), "suffix", ["amulet"]),
        ("wrong-range", "BaseSpirit", 16, (34, 40), "prefix", ["amulet"]),
    ]:
        mods[mod_id] = {"groups": [group], "required_level": level, "domain": "item",
                        "generation_type": kind, "stats": [{"id": group, "min": pair[0], "max": pair[1]}],
                        "text": group, "spawn_weights": [{"tag": tag, "weight": 1} for tag in tags]}
    bases = {"amulet": {"name": "Test Amulet", "item_class": "Amulet", "domain": "item",
                         "tags": ["amulet", "default"]},
             "helmet": {"name": "ES Hat", "item_class": "Helmet", "domain": "item",
                        "tags": ["helmet", "int_armour", "default"]}}
    game = GameData(tmp_path)
    game.mods, game.bases = mods, bases
    cache = aw.cache_path()
    cache.parent.mkdir()
    cache.write_text(json.dumps({"data": data, "metadata": {"lastModified": "Tue, 16 Jun 2026 00:00:00 GMT"}}))
    return game, data


def test_cli_parses_without_disturbing_version_commands():
    from poe2agent.cli import build_parser
    parser = build_parser()
    for command in ("update", "status"):
        args = parser.parse_args(["data", "affix-weights", command])
        assert args.weights_command == command
    assert parser.parse_args(["data", "status"]).data_command == "status"


def test_mapping_uses_ranges_and_defence(weighted):
    game, _ = weighted
    weights = aw.load()
    assert weights is not None
    mapped = weights.mapped(game, game.bases["amulet"])
    assert mapped is not None
    assert mapped["weights"] == {"spirit1": 100, "spirit2": 50, "mana": 300, "res": 10000}
    assert (mapped["matched"], mapped["unmatched"]) == (4, 1)
    helmet = weights.mapped(game, game.bases["helmet"])
    assert helmet is not None
    assert helmet["weights"] == {"mana": 250}
    assert aw.base_key("Body Armour (STR/INT)") == ("Body Armour", "str_int_armour")
    assert aw.base_key("Shield (DEX)") == ("Buckler", "dex_armour")
    assert aw.item_key({"item_class": "Wand", "tags": ["cold_implicit_skill"]}) == ("Ice Wand", None)


def test_shares_include_unmatched_but_exclude_other_affix_and_essence(weighted):
    game, _ = weighted
    # Unknown RePoE tier prevents a falsely complete family total.
    del game.mods["wrong-range"]
    result = game.mods_for_base("Test Amulet", 50, query="Spirit")
    family = result["families"][0]
    assert family["weight"] == 100
    assert family["share"] == pytest.approx(100 * 100 / 450, abs=0.0001)
    assert [t["weight"] for t in family["tiers"]] == [100]
    assert result["note"].startswith("Craft of Exile estimates (2026-06-16)")
    higher = game.mods_for_base("Test Amulet", 100, query="Spirit")["families"][0]
    assert higher["weight"] == 150
    assert higher["share"] == 30
    assert aw.rarity(5) == "common"
    assert aw.rarity(1) == "uncommon"
    assert aw.rarity(0.99) == "rare"


def test_shared_group_disambiguates_by_text_and_keeps_families_separate(weighted):
    from copy import deepcopy
    game, _ = weighted
    other = deepcopy(game.mods["mana"])
    other["stats"][0]["id"] = "OtherStat"
    other["text"] = "Other stat"
    game.mods["other"] = other
    result = game.mods_for_base("Test Amulet", query="Mana")
    mana = next(f for f in result["families"] if f["tiers"][0]["id"] == "mana")
    assert mana["weight"] == 300
    assert [t["id"] for t in mana["tiers"]] == ["mana"]


def test_partial_family_has_no_total(weighted):
    game, _ = weighted
    family = game.mods_for_base("Test Amulet", 50, query="Spirit")["families"][0]
    assert "weight" not in family


def test_missing_and_corrupt_cache_are_optional(weighted):
    game, _ = weighted
    aw.cache_path().unlink()
    assert not aw.status()["available"]
    assert "weights are not available" in game.mods_for_base("Test Amulet")["note"]
    aw.cache_path().write_text('{"data": {"bases": {"seq": []}}}')
    assert aw.load() is None


def test_parser_never_executes_assignment(weighted):
    _, data = weighted
    assert aw.parse_data("poecd=" + json.dumps(data) + ";") == data
    with pytest.raises(ValueError):
        aw.parse_data("poecd=" + json.dumps(data) + ";throw Error('bad')")
    data["tiers"]["s"]["2"][0]["weighting"] = "-1"
    with pytest.raises(ValueError):
        aw.parse_data(json.dumps(data))
    data["tiers"]["s"]["2"][0]["weighting"] = "1"
    data["modifiers"]["seq"][0]["affix"] = []
    with pytest.raises(ValueError):
        aw.parse_data(json.dumps(data))


def test_guided_badge(weighted):
    game, _ = weighted
    del game.mods["wrong-range"]
    mods = [{"id": "spirit2"}]
    aw.guided_weights(game, ("Amulet",), None, mods, 82)
    assert mods[0]["weight"] == 150
    assert mods[0]["rarity"] == "common"


def test_update_is_explicit_and_atomic(weighted, monkeypatch):
    _, data = weighted
    class Response:
        headers = {"Last-Modified": "Tue, 16 Jun 2026 00:00:00 GMT"}
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def read(self, limit):
            return ("poecd=" + json.dumps(data)).encode()
    seen = []
    def fetch(request, **kwargs):
        seen.append(request)
        return Response()
    monkeypatch.setattr(aw.urllib.request, "urlopen", fetch)
    stamp = aw.update()
    assert stamp["lastModified"].startswith("Tue")
    assert aw.status()["available"]
    assert seen[0].full_url == aw.URL
    assert seen[0].get_header("User-agent") == "poe2-agent/0.1"
