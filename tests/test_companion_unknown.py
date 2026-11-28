"""Content the zone notes do not know: unknown campaign zones and unrecognised reward lines in the
companion database, the YAML stub, `poe2 content unknown`, and the doctor's content checks."""

import json
import time

import pytest
import yaml

from poe2agent import cli, doctor, paths
from poe2agent.companion import unknown
from poe2agent.companion.content import Content
from poe2agent.companion.tracker import Tracker

START = 1_790_000_000.0
NEW_ZONE = "G9_1"  # an act the notes will not have for a long while
REWARD = "12% increased Example Effect"


def _visit(tracker, area, level, entered):
    tracker.db.execute(
        "insert into visits (run_id, area, area_level, entered, left) values (1, ?, ?, ?, ?)",
        (area, level, entered, entered + 60),
    )


@pytest.fixture
def data_home(tmp_path, monkeypatch):
    home = tmp_path / "data"
    home.mkdir()
    monkeypatch.setenv("POE2AGENT_HOME", str(home))
    assert paths.home() == home
    return home


@pytest.fixture
def tracker(data_home):
    tracker = Tracker(data_home / "companion.db")
    _visit(tracker, "G1_1", 1, START)  # known zone
    _visit(tracker, "G1_town", 1, START + 100)  # known town
    _visit(tracker, NEW_ZONE, 60, START + 200)
    _visit(tracker, "G9_town", 60, START + 300)
    _visit(tracker, NEW_ZONE, 61, START + 400)
    _visit(tracker, "P9_2", 62, START + 500)
    _visit(tracker, "MapExampleGrove", 70, START + 600)  # an endgame map: not for the zone notes
    _visit(tracker, "HideoutExample", 70, START + 700)
    tracker.set_meta("area_names", json.dumps({NEW_ZONE: "The Example Reach", "G9_town": "Example: Camp"}))
    tracker.db.executemany(
        "insert into rewards (run_id, time, area, kind, amount, text, character) values (1, ?, ?, ?, ?, ?, ?)",
        [
            (START + 410, NEW_ZONE, "other", None, REWARD, "ExampleSorceress"),
            (START + 510, "P9_2", "other", None, REWARD, "ExampleSorceress"),
            (START + 520, "P9_2", "passives", 2, "You have received 2 Passive Skill Points.", None),
        ],
    )
    tracker.db.commit()
    yield tracker
    tracker.close()


@pytest.fixture(scope="module")
def content():
    notes = Content()
    assert notes.zone(NEW_ZONE) is None and notes.act("G9_town") is None and notes.zone("G1_1") is not None
    return notes


def test_unknown_zones_and_rewards(tracker, content):
    found = unknown.unknown_content(tracker, content)
    assert [zone["area"] for zone in found["zones"]] == [NEW_ZONE, "G9_town", "P9_2"]
    first = found["zones"][0]
    assert first == {"area": NEW_ZONE, "name": "The Example Reach", "areaLevel": 61, "firstSeen": START + 200,
                     "visits": 2, "act": 9}
    assert found["zones"][2]["act"] == "interlude" and found["zones"][2]["name"] is None
    assert found["rewards"] == [{"text": REWARD, "kind": "other", "area": NEW_ZONE, "firstSeen": START + 410, "count": 2}]
    later = unknown.unknown_content(tracker, content, since=START + 450)
    assert [zone["area"] for zone in later["zones"]] == ["P9_2"]
    assert later["rewards"][0]["count"] == 1 and later["rewards"][0]["area"] == NEW_ZONE


def test_yaml_stub_pastes_into_a_zones_mapping(tracker, content):
    stub = unknown.as_yaml_stub(unknown.unknown_content(tracker, content))
    parsed = yaml.safe_load(stub)
    day = time.strftime("%Y-%m-%d", time.localtime(START + 200))
    assert parsed["zones"][NEW_ZONE] == {"name": "The Example Reach", "sources": [f"Client.txt seen {day}"]}
    assert parsed["zones"]["G9_town"]["name"] == "Example: Camp"
    assert parsed["zones"]["P9_2"]["name"] == "TODO"
    assert "# act 9, area level 61, first seen" in stub and "2 visits" in stub
    assert f'# - "{REWARD}"' in stub and "2x" in stub
    assert "Nothing unknown" in unknown.as_yaml_stub({"zones": [], "rewards": []})


def test_cli_prints_the_stub_and_json(tracker, capsys):
    assert cli.main(["content", "unknown"]) == 0
    out = capsys.readouterr().out
    assert f"  {NEW_ZONE}: {{name: The Example Reach" in out
    assert cli.main(["--compact", "content", "unknown", "--json", "--since", str(START + 450)]) == 0
    found = json.loads(capsys.readouterr().out)
    assert [zone["area"] for zone in found["zones"]] == ["P9_2"] and found["rewards"][0]["text"] == REWARD


def test_content_version_hint(content):
    hint = unknown.content_version_hint(content, ["4.9.0.1", "4.2.0.3"])
    notes = hint["notesPatch"]
    assert unknown.patch_tuple(notes) < (0, 9)
    assert hint["dataVersion"] == "4.9.0.1" and hint["dataPatch"] == "0.9.0" and hint["newer"]
    assert hint["message"] == f"zone notes are for {notes}; game data is 0.9.0 (4.9.0.1)"
    same = unknown.content_version_hint(content, [notes])
    assert not same["newer"] and same["dataPatch"] == notes
    nothing = unknown.content_version_hint(content, [])
    assert nothing["dataVersion"] is None and not nothing["newer"] and "no game data" in nothing["message"]


def test_doctor_reports_unknown_content_and_newer_data(tracker, monkeypatch):
    monkeypatch.setattr(unknown, "local_data_versions", lambda: ["4.9.0.1"])
    checks = {check.name: check for check in doctor._content_checks()}
    notes = checks["zone notes"]
    assert notes.status == "info" and "game data is 0.9.0" in notes.detail and "poe2 content unknown" in notes.fix
    found = checks["unknown content"]
    assert found.status == "info" and "3 zones and 1 reward line" in found.detail
    assert "poe2 content unknown" in found.fix


def test_doctor_skips_the_database_when_there_is_none(data_home, monkeypatch):
    monkeypatch.setattr(unknown, "local_data_versions", lambda: [])
    checks = doctor._content_checks()
    assert [check.name for check in checks] == ["zone notes"] and checks[0].status == "info"
    assert not (data_home / "companion.db").exists()
