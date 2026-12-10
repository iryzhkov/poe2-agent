"""The patch-day tools: rolling back without a previous version, a patch diff whose new Path of
Building does not start, and `poe2 patch-day`, which chains the data update, the base filter
update, the plan compiles and the validation.

Every test runs under the session's scratch home (conftest.py) or its own one below, asserted
before anything is written. The base filter updater and the plan store are replaced by fakes, so
no test goes to the network or compiles a real filter.
"""

import pytest

from poe2agent import cli, compare, filter_store, patch_day, paths, versions
from poe2agent.bridge import BridgeError


@pytest.fixture
def home(tmp_path, monkeypatch, scratch_home):
    target = tmp_path / "home"
    monkeypatch.setenv("POE2AGENT_HOME", str(target))
    monkeypatch.delenv("POE2AGENT_POB")
    monkeypatch.delenv("POE2AGENT_REPOE")
    assert paths.home() == target and target.is_relative_to(tmp_path), "tests must write only under a scratch home"
    return target


def _register(version_id):
    target = paths.versions_dir() / version_id
    registry = versions.load_registry()
    registry["versions"][version_id] = {"id": version_id, "pob": str(target / "pob2"), "repoe": str(target / "repoe"),
                                        "created": "2026-12-10T00:00:00+00:00"}
    registry.setdefault("active", version_id)
    versions.save_registry(registry)


def test_rolling_back_without_a_previous_version_says_so(home):
    _register("v1")
    registry = versions.load_registry()
    registry["active"], registry["previous"] = "v1", None
    versions.save_registry(registry)
    with pytest.raises(KeyError, match="no previous data version") as raised:
        versions.use("previous")
    assert "None" not in str(raised.value)
    assert versions.status()["active"]["id"] == "v1"


def test_a_patch_diff_keeps_the_game_data_when_pob_does_not_start(monkeypatch):
    entries = {"old": {"id": "old", "repoe": "/old"}, "new": {"id": "new", "repoe": "/new"}}
    monkeypatch.setattr(compare.versions, "get", lambda version=None: entries[version or "new"])
    monkeypatch.setattr(compare, "GameData", lambda path: path)
    monkeypatch.setattr(compare, "diff_game_data", lambda old, new, limit: {"bases": {"added": ["Brand New Base"], "removed": []}})

    def no_pob(entry):
        raise BridgeError("PoB failed to start: PoB did not initialise its main object")

    monkeypatch.setattr(compare, "_bridge_for", no_pob)
    monkeypatch.setattr(compare, "_cap", lambda data, limit: data)
    result = compare.diff("old", "new", xml="<PathOfBuilding2/>")
    assert result["data"]["bases"]["added"] == ["Brand New Base"]
    assert result["pobError"].startswith("PoB failed to start: PoB did not initialise its main object. Uniques")
    assert "build" not in result
    # Without the game data part there is nothing left to show, so the PoB error is the answer.
    with pytest.raises(BridgeError):
        compare.diff("old", "new", xml="<PathOfBuilding2/>", include_data=False)


class _FakeUpdater:
    def __init__(self, bases, previews, commits):
        self.bases, self.previews, self.commits = bases, previews, commits

    def status(self):
        return {"bases": self.bases}

    def preview(self, base):
        result = self.previews[base]
        if isinstance(result, Exception):
            raise result
        return result

    def prepare_update(self, token, base):
        return (token, base)

    def commit(self, change):
        self.commits.append(change)


class _FakePlans:
    def __init__(self, reports, calls):
        self.reports, self.calls = reports, calls

    def all(self):
        return [{"name": name, "output": f"{name} out"} for name in self.reports]

    def compile(self, name, compiler, write=True):
        self.calls.append((name, write))
        report = self.reports[name]
        if isinstance(report, Exception):
            raise report
        return report


class _FakeStore:
    validated = []

    def validate(self, name):
        self.validated.append(name)
        return {"filter": name, "errors": 0, "problems": [{"severity": "warning", "message": "old name"}]}


def _report(**extra):
    return {"blocks": 10, "errors": [], "warnings": ["a warning"],
            "unknownItems": {"notInGameData": {"Class": [], "BaseType": ["Removed Base"]},
                             "notInBaseFilter": ["Brand New Orb", "Brand New Base"]}, **extra}


@pytest.fixture
def fakes(monkeypatch):
    calls, commits = [], []
    _FakeStore.validated = []
    state = {"plans": {"Campaign": _report(), "Maps": _report()},
             "bases": [{"name": "NeverSink", "version": "0.10", "updateAvailable": True},
                       {"name": "Other", "version": "0.9", "updateAvailable": False}],
             "previews": {"NeverSink": {"new": {"version": "1.0"}, "errors": [], "token": "t1", "warnings": [],
                                        "unknownNames": [], "plans": [{"changes": {"newlyHidden": {"count": 2}}}]}}}
    monkeypatch.setattr(filter_store, "FilterStore", _FakeStore)
    monkeypatch.setattr(filter_store, "PlanCompiler", lambda store: object())
    monkeypatch.setattr(filter_store, "PlanStore", lambda: _FakePlans(state["plans"], calls))
    monkeypatch.setattr(versions, "update", lambda ref, activate: {
        "version": {"id": "v-new", "gameVersion": "1.0.0.1"}, "unchanged": False, "activated": True,
        "smoke": {"ok": True, "checks": {}}, "warnings": []})
    monkeypatch.setattr(versions, "status", lambda: {"active": {"id": "v-old", "gameVersion": "0.5.5"}})
    state["updater"] = lambda: _FakeUpdater(state["bases"], state["previews"], commits)
    return {"state": state, "calls": calls, "commits": commits}


def test_patch_day_runs_every_step_and_summarises(fakes):
    result = patch_day.run(updater_factory=fakes["state"]["updater"])
    assert result["ok"] is True
    assert fakes["commits"] == [("t1", "NeverSink")]
    assert fakes["calls"] == [("Campaign", True), ("Maps", True)]
    assert _FakeStore.validated == ["Campaign out", "Maps out"]
    summary = "\n".join(result["summary"])
    assert "Game data: v-new (game 1.0.0.1), activated." in summary
    assert "Base NeverSink 0.10: updated to 1.0, 2 sample items newly hidden." in summary
    assert "Base Other 0.9: up to date." in summary
    assert ("Plan Campaign -> Campaign out: written, 0 errors, 1 warnings, 1 base filter names not in the game data, "
            "2 game items the base filter does not know; validate: 0 errors, 1 warnings.") in summary
    assert any("plain base filter" in line for line in result["next"])


def test_a_dry_run_installs_and_writes_nothing(fakes, monkeypatch):
    monkeypatch.setattr(versions, "update", lambda *args, **kwargs: pytest.fail("a dry run must not install data"))
    result = patch_day.run(dry_run=True, updater_factory=fakes["state"]["updater"])
    assert result["ok"] is True
    assert fakes["commits"] == []
    assert fakes["calls"] == [("Campaign", False), ("Maps", False)]
    assert _FakeStore.validated == []
    assert result["bases"][0]["result"] == "previewed (dry run)"
    assert result["summary"][0] == "Game data: not updated (dry run); in use: v-old."


def test_a_failed_step_does_not_stop_the_others(fakes, monkeypatch):
    def broken_update(ref, activate):
        raise RuntimeError("no network")

    monkeypatch.setattr(versions, "update", broken_update)
    fakes["state"]["previews"]["NeverSink"] = {**fakes["state"]["previews"]["NeverSink"], "token": None,
                                               "errors": [{"message": "unknown keyword"}]}
    fakes["state"]["plans"]["Campaign"] = filter_store.FilterError("the base filter is missing")
    result = patch_day.run(updater_factory=fakes["state"]["updater"])
    assert result["ok"] is False
    assert fakes["commits"] == []
    assert result["data"] == {"error": "no network"}
    assert result["bases"][0]["result"] == "refused" and result["bases"][0]["errors"] == ["unknown keyword"]
    assert [row["result"] for row in result["plans"]] == ["failed", "written"]
    assert "the previous data is still in use" in result["summary"][0]


def test_no_network_for_the_base_filters_still_compiles(fakes):
    def offline():
        raise OSError("network is unreachable")

    result = patch_day.run(update_data=False, updater_factory=offline)
    assert result["ok"] is False
    assert "network is unreachable" in result["bases"][0]["error"]
    assert [row["result"] for row in result["plans"]] == ["written", "written"]


def test_the_command_line_exits_1_when_a_step_failed(fakes, monkeypatch, capsys):
    monkeypatch.setattr(patch_day, "run", lambda **kwargs: {"ok": False, "summary": [], "kwargs": kwargs})
    assert cli.main(["patch-day", "--dry-run", "--no-base"]) == 1
    assert '"update_bases": false' in capsys.readouterr().out
