"""Mapping override guards and base changes must agree at the API boundary."""

from copy import deepcopy

import pytest

from poe2agent import loot_policy, loot_policy_schema
from poe2agent.filters import FilterError
from test_filter_manager import desk, post, preview, create  # noqa: F401
from test_filters import game, ladder  # noqa: F401


@pytest.mark.parametrize("field, value", [
    ("waystones", {"min_tier": 10}), ("tablets", {"rarities": ["Rare"]}),
])
def test_profile_overrides_rejected(field, value):
    document = {"overrides": {"mapping": {field: value}}}
    with pytest.raises(FilterError, match="overrides are disabled"):
        loot_policy.validate_policy(document)
    with pytest.raises(FilterError):
        loot_policy_schema.validate_document("policy", document)
    loot_policy.validate_shared_policy({"mapping": {field: value}})


def test_unique_cannot_be_quiet():
    with pytest.raises(FilterError):
        loot_policy.validate_shared_policy({"campaign": {"levels": {"unique": "quiet"}}})


def test_base_change_uses_preview_apply(desk):
    from poe2agent.filter_store import FilterStore, PlanStore

    client, _ = desk
    original = create(client)["policy"]
    store = FilterStore()
    store.dir.mkdir(exist_ok=True)
    (store.dir / "NeverSink fixture.filter").write_text("Show\n")
    body = {"profile": "Caster", "document": deepcopy(original), "baseDocument": original,
            "baseFilter": "NeverSink fixture"}
    result, apply = preview(client, body)
    assert result["profiles"][0]["coverage"]["base"] == "NeverSink fixture"
    assert post(client, "apply", apply).status_code == 200
    assert PlanStore().get("Caster")["base"] == "NeverSink fixture"
