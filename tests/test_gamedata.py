import json

import pytest

from poe2agent.gamedata import GameData, clean_text


@pytest.fixture
def data(tmp_path):
    bases = {
        "Metadata/Items/Rings/Ring1": {"domain": "item", "name": "Sapphire Ring", "item_class": "Ring", "tags": ["ring", "default"], "implicits": ["ColdResImplicit"], "release_state": "released"},
        "Metadata/Items/Rings/AbstractRing": {"domain": "item", "name": "Ring", "item_class": "Ring", "tags": ["ring"]},
    }
    mods = {
        "ColdResImplicit": {"domain": "item", "generation_type": "unique", "text": "+(20-30)% to [ColdResist|Cold Resistance]", "spawn_weights": []},
        "FireRes1": {"domain": "item", "generation_type": "suffix", "groups": ["FireResistance"], "required_level": 1, "text": "+(6-10)% to Fire Resistance", "spawn_weights": [{"tag": "ring", "weight": 1}, {"tag": "default", "weight": 0}]},
        "FireRes8": {"domain": "item", "generation_type": "suffix", "groups": ["FireResistance"], "required_level": 82, "text": "+(41-45)% to Fire Resistance", "spawn_weights": [{"tag": "ring", "weight": 1}]},
        "Life1": {"domain": "item", "generation_type": "prefix", "groups": ["Life"], "required_level": 1, "text": "+(10-19) to maximum Life", "spawn_weights": [{"tag": "ring", "weight": 1}]},
        "BodyOnly": {"domain": "item", "generation_type": "prefix", "groups": ["Armour"], "required_level": 1, "text": "+10 to Armour", "spawn_weights": [{"tag": "body_armour", "weight": 1}, {"tag": "default", "weight": 0}]},
        "EssenceLife": {"domain": "item", "generation_type": "prefix", "groups": ["Life"], "required_level": 1, "is_essence_only": True, "text": "+50 to maximum Life", "spawn_weights": [{"tag": "ring", "weight": 1}]},
    }
    (tmp_path / "base_items.json").write_text(json.dumps(bases))
    (tmp_path / "mods.json").write_text(json.dumps(mods))
    return GameData(tmp_path)


def test_clean_text_drops_link_markup():
    assert clean_text("+5 to [Strength|Strength] and [Life]") == "+5 to Strength and Life"


def test_mods_for_base_filters_by_tag_and_item_level(data):
    result = data.mods_for_base("sapphire ring", item_level=50)
    groups = {f["group"]: f for f in result["families"]}
    assert set(groups) == {"FireResistance", "Life"}
    assert [t["id"] for t in groups["FireResistance"]["tiers"]] == ["FireRes1"]
    assert result["base"]["implicits"] == ["+(20-30)% to Cold Resistance"]


def test_tiers_are_ordered_best_first(data):
    result = data.mods_for_base("Sapphire Ring", item_level=82, query="fire")
    tiers = result["families"][0]["tiers"]
    assert [(t["tier"], t["id"]) for t in tiers] == [(1, "FireRes8"), (2, "FireRes1")]


def test_essence_only_mods_are_opt_in(data):
    without = data.mods_for_base("Sapphire Ring", kinds=("prefix",))
    with_essence = data.mods_for_base("Sapphire Ring", kinds=("prefix",), include_essence_only=True)
    assert len(without["families"][0]["tiers"]) == 1
    assert len(with_essence["families"][0]["tiers"]) == 2


def test_unknown_base_suggests_names(data):
    with pytest.raises(KeyError, match="Sapphire Ring"):
        data.mods_for_base("Sapphire")


def test_abstract_bases_are_hidden(data):
    assert [b["name"] for b in data.find_bases("ring")] == ["Sapphire Ring"]
