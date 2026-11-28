"""Exercise the bridge's source matcher without starting PoB."""
import shutil
import subprocess
from pathlib import Path

import pytest

from poe2agent import paths


def matcher():
    text = paths.bridge_script().read_text()
    return text.split("\tlocal function grantedSources(name)", 1)[1].split("\n\tlocal groups = {}", 1)[0]


def run_matcher(bases):
    if not shutil.which("luajit"):
        pytest.skip("LuaJIT is not installed")
    script = """
local spec = { nodes = {} }
local build = { data = { itemBases = BASES } }
local function stripColors(s) return s end
local function grantedSources(name) MATCHER
for _, name in ipairs({"Arctic Armour", "Blink", "Archmage"}) do
    local sources = grantedSources(name)
    print(name .. ":" .. table.concat(sources, ","))
end
""".replace("BASES", bases).replace("MATCHER", matcher())
    return subprocess.run(["luajit", "-"], input=script, text=True, capture_output=True, check=True).stdout


def test_tagged_base_implicits():
    result = run_matcher(r"""{
        ["Lament Amulet"] = { implicit = "{variant:1}{other:yes}Grants Skill: Level (1-20) Arctic Armour" },
        ["Portent Amulet"] = { implicit = "{variant:2}Grants Skill: Level 20 Blink" },
        ["Absent Amulet"] = { implicit = "Grants Skill: Archmage" },
        ["Unrelated"] = { implicit = "No granted skill" }
    }""")
    assert result.splitlines() == [
        "Arctic Armour:Lament Amulet", "Blink:Portent Amulet", "Archmage:Absent Amulet"]
