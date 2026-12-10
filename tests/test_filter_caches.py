"""The caches that keep setup previews fast must never answer for changed input."""

import os

from poe2agent.filter_store import _parsed_base
from poe2agent.filters import FilterItem, Line, condition_holds

BASE = 'Show\n\tBaseType == "Iron Ring"\n\tSetFontSize 40\n'


def test_parsed_base_is_reused_until_the_file_changes(tmp_path):
    path = tmp_path / "Base.filter"
    path.write_text(BASE, encoding="utf-8")
    first = _parsed_base(path, "local")
    assert _parsed_base(path, "local") is first
    path.write_text(BASE.replace("Iron Ring", "Gold Ring"), encoding="utf-8")
    # A rewrite within the same clock tick still changes the size or the times the revision holds.
    os.utime(path, ns=(1, 2))
    second = _parsed_base(path, "local")
    assert second is not first
    assert second.blocks[0].get("BaseType").values == ["Gold Ring"]


def test_lowered_values_follow_changes_to_the_line():
    line = Line("BaseType", "==", ["Iron Ring"])
    ring = FilterItem("Rings", "Gold Ring")
    assert condition_holds(line, ring) is False
    line.values.append("Gold Ring")
    assert condition_holds(line, ring) is True
    line.values = ["Iron Ring"]
    assert condition_holds(line, ring) is False
