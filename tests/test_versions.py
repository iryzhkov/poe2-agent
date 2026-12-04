"""Data versions, reference builds and patch diffs.

Every test here gets its own POE2AGENT_HOME under pytest's temporary directory and asserts it
before writing. PoB-backed tests register the real PoB and RePoE as versions without copying them.
"""

import shutil

import pytest

from poe2agent import compare, paths, versions
from poe2agent.bridge import PobBridge


@pytest.fixture
def home(tmp_path, monkeypatch, scratch_home):
    real_pob, real_repoe = paths.pob_dir(), paths.repoe_dir()
    target = tmp_path / "home"
    monkeypatch.setenv("POE2AGENT_HOME", str(target))
    assert paths.home() == target and target.is_relative_to(tmp_path), "tests must write only under a scratch home"
    return {"home": target, "pob": real_pob, "repoe": real_repoe}


def _fake_pob(directory, version="0.23.1", trees=('"0_4"', '"0_5"')):
    (directory / "src").mkdir(parents=True)
    (directory / "src" / "Launch.lua").write_text("-- fake")
    (directory / "src" / "GameVersions.lua").write_text(f"treeVersionList = {{ {', '.join(trees)} }}\n")
    (directory / "manifest.xml").write_text(f'<PoBVersion>\n\t<Version number="{version}" />\n</PoBVersion>')


def test_version_parsing_helpers():
    assert versions._pob_version_from_manifest('<Version number="0.23.1" />') == "0.23.1"
    assert versions._latest_tree_version('treeVersionList = { "0_1", "0_5" }') == "0_5"
    assert versions.make_id("0.23.1", "601768bd1058", "0.5.5.10") == "pob0.23.1-601768b-game0.5.5.10"
    assert versions.make_id(None, None, None) == "pobunknown-unknown-gameunknown"


def test_bootstrap_use_and_prune(home, monkeypatch):
    monkeypatch.delenv("POE2AGENT_POB")
    monkeypatch.delenv("POE2AGENT_REPOE")
    _fake_pob(paths.pob_clone())
    (paths.home() / "repoe").mkdir()
    registry = versions.bootstrap()
    original = registry["active"]
    assert original.startswith("pob0.23.1-") and paths.pob_dir() == paths.pob_clone()

    for index in range(3):
        target = paths.versions_dir() / f"v{index}"
        _fake_pob(target / "pob2", version=f"1.{index}")
        (target / "repoe").mkdir()
        registry = versions.load_registry()
        entry = versions._entry(f"v{index}", target / "pob2", target / "repoe")
        entry["created"] = f"2026-12-1{index}T00:00:00+00:00"
        registry["versions"][f"v{index}"] = entry
        versions.save_registry(registry)

    versions.use("v2")
    assert paths.pob_dir() == paths.versions_dir() / "v2" / "pob2"
    assert versions.get("previous")["id"] == original
    versions.use("previous")
    assert versions.status()["active"]["id"] == original

    result = versions.prune(keep=1)
    # v2 is newest, the original is active, v1 and v0 go; the original's files are never deleted.
    assert set(result["removed"]) == {"v0", "v1"}
    assert not (paths.versions_dir() / "v0").exists()
    assert (paths.pob_clone() / "src" / "Launch.lua").is_file()
    with pytest.raises(KeyError):
        versions.get("v0")


def test_environment_override_is_reported(home):
    _fake_pob(paths.pob_clone())
    (paths.home() / "repoe").mkdir()
    versions.bootstrap()
    assert versions.status()["overriddenByEnvironment"]["POE2AGENT_POB"] == str(home["pob"])


def test_metric_and_measurement_comparison():
    changes = compare.metric_changes({"A": 100.0, "B": 10.0, "C": 1.0}, {"A": 100.2, "B": 12.0, "D": 5.0})
    assert "A" not in changes and changes["B"]["percent"] == 20.0
    assert changes["C"] == {"before": 1.0, "after": None} and changes["D"]["before"] is None
    before = {"metrics": {"X": 1.0}, "skills": {"Spark": 10.0}, "unsupportedLines": {"Ring 1": ["odd line"]}, "mainSkill": "Spark"}
    after = {"metrics": {"X": 1.0}, "skills": {"Spark": 15.0}, "unsupportedLines": {}, "mainSkill": "Spark"}
    result = compare.compare_measurements(before, after)
    assert result["skills"]["Spark"]["percent"] == 50.0
    assert result["itemLines"]["Ring 1"]["nowUnderstood"] == ["odd line"]
    assert compare._skills_by_name([{"name": "Spark"}, {"name": "Spark", "offence": {"CombinedDPS": 3}}]) == {"Spark": None, "Spark (2)": 3}


def test_catalog_diff_and_capping():
    def unique(name, lines, level=10):
        return {"name": name, "base": "Ring", "implicits": [], "explicits": lines, "levelRequirement": level}

    old = {
        "treeVersion": "0_5",
        "uniques": [unique("Kept", ["+10 to Life"]), unique("Gone", [])],
        "gems": {"Spark": {"statSets": [{"stats": {"damage": 10}}]}, "Old Gem": {}},
        "nodes": {"Notable": {"stats": ["10% more"]}},
    }
    new = {
        "treeVersion": "1_0",
        "uniques": [unique("Kept", ["+20 to Life"], level=20), unique("Fresh", [])],
        "gems": {"Spark": {"statSets": [{"stats": {"damage": 12}}]}, "Old Gem": {}, "New Gem": {}},
        "nodes": {"Notable": {"stats": ["10% more"]}, "Other": {"stats": []}},
    }
    result = compare.diff_catalogs(old, new)
    assert result["uniques"]["added"]["items"] == ["Fresh"] and result["uniques"]["removed"]["items"] == ["Gone"]
    kept = result["uniques"]["changed"]["items"][0]
    assert kept["removedLines"] == ["+10 to Life"] and kept["levelRequirement"] == {"before": 10, "after": 20}
    assert result["gems"]["changed"]["items"][0]["changes"] == {"statSets[1].stats.damage": {"before": 10, "after": 12}}
    assert result["notablesAndKeystones"]["added"]["items"] == ["Other"]
    capped = compare._cap({"a": {"count": 3, "items": [1, 2, 3]}}, 2)
    assert capped == {"a": {"count": 3, "items": [1, 2]}}


needs_pob = pytest.mark.skipif(
    shutil.which("luajit") is None
    or not (paths.pob_dir() / "src" / "Launch.lua").is_file()
    or not (paths.repoe_dir() / "mods.json").is_file(),
    reason="Path of Building PoE2, LuaJIT or RePoE data are not installed",
)


@needs_pob
def test_refs_and_diff_with_real_pob(home):
    registry = {"active": "one", "versions": {}}
    for version_id, created in (("one", "2026-11-01T00:00:00+00:00"), ("two", "2026-11-02T00:00:00+00:00")):
        registry["versions"][version_id] = {
            "id": version_id, "pob": str(home["pob"]), "repoe": str(home["repoe"]), "created": created,
        }
    versions.save_registry(registry)
    with PobBridge(pob_dir=home["pob"]) as bridge:
        bridge.call("new_build")
        bridge.call("add_socket_group", text="Spark 20/0 1", makeMain=True)
        xml = bridge.call("export_xml")["xml"]
        converted = bridge.call("tree_convert", version="0_4")
        assert converted["converted"] and converted["to"] == "0_4"

    first = compare.add_ref("spark", xml, source="test")
    assert first["status"] == "baseline" and first["metrics"]["CombinedDPS"] > 0
    assert (paths.refs_dir() / "spark.xml").is_file() and paths.refs_dir().is_relative_to(home["home"])
    again = compare.check_refs(version="one")["refs"][0]
    assert again["repeatable"] is True
    second = compare.check_refs(version="two")["refs"][0]
    assert second["against"] == "one" and second["status"] == "unchanged"

    result = compare.diff("one", "two", xml=xml, limit=5)
    assert result["build"]["metrics"] == {}
    assert result["data"]["uniques"]["changed"]["count"] == 0
    assert result["data"]["gems"]["added"]["count"] == 0
    assert result["data"]["gems"]["changed"]["count"] == 0
    with pytest.raises(ValueError):
        compare.diff("one", "one")
    compare.remove_ref("spark")
    assert compare.list_refs() == []


def test_legacy_skill_keys_compare_to_the_same_skill():
    before = {"metrics": {}, "skills": {"3.1 Icestorm": 123}}
    after = {"metrics": {}, "skills": {"Icestorm": 123}}
    assert compare.compare_measurements(before, after) == {"metrics": {}}


def test_data_update_stages_candidate_and_keeps_active_on_failure(home, monkeypatch):
    import json
    import subprocess

    from poe2agent import gamedata

    monkeypatch.delenv("POE2AGENT_POB")
    monkeypatch.delenv("POE2AGENT_REPOE")
    upstream = home["home"] / "upstream"
    _fake_pob(upstream)

    def git(*args, cwd=upstream):
        subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)

    git("init", "-q")
    git("add", ".")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "engine")
    git("clone", "-q", str(upstream), str(paths.pob_clone()))
    original = versions.bootstrap()["active"]

    def download(directory):
        directory.mkdir()
        for name in gamedata.REPOE_FILES:
            value = ["test"] if name == "tags.json" else {"test": {}}
            (directory / name).write_text(json.dumps(value))
        (directory / "version.json").write_text('{"gameVersion":"1.0.0"}')
        if corrupt:
            (directory / "tags.json").write_text("<html>rate limited</html>")

    corrupt = True
    monkeypatch.setattr(gamedata, "download", download)
    with pytest.raises(ValueError, match="Invalid RePoE data.*tags.json"):
        versions.update(force=True)
    assert versions.load_registry()["active"] == original
    assert not list(paths.versions_dir().iterdir())

    corrupt = False
    failed = versions.update()
    assert not failed["activated"]
    assert failed["smoke"]["dataOk"] and not failed["smoke"]["ok"]
    assert "PoB calculation" in failed["smoke"]["checks"]
    assert versions.load_registry()["active"] == original
    assert not list(paths.versions_dir().iterdir())

    forced = versions.update(force=True)
    assert forced["activated"]
    assert versions.load_registry()["active"] == forced["version"]["id"]
    assert forced["warnings"]
    assert (paths.pob_dir() / "src" / "Launch.lua").is_file()
    assert (paths.repoe_dir() / "tags.json").is_file()
    assert not list(paths.versions_dir().glob(".update-*"))


def test_second_data_update_refuses_held_lock(home):
    with versions._registry_lock():
        with pytest.raises(ValueError, match="Another data update"):
            versions.update()
