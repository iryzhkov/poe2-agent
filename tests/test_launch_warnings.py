import os

import pytest

from poe2agent.companion import plan
from poe2agent.companion.server import Companion
from poe2agent import paths


@pytest.mark.parametrize("end", [".", ""])  # plan_check ends the sentence
def test_past_gem_requirement_does_not_warn_at_unlock_level(end):
    reason = f"Orb of Storms requires character level 6{end}"
    build = {"name": "Fixture", "passives": [], "skills": [], "supports": [], "uniques": [],
             "checks": [{"level": 1, "verdict": "danger", "danger": reason, "reasons": [reason]}]}
    assert plan.due_now(build, 5, set())["check"]["danger"] == reason
    assert not (plan.due_now(build, 6, set()).get("check") or {}).get("danger")


def test_filter_does_not_ask_for_reload_when_game_is_closed(tmp_path, monkeypatch):
    companion = Companion(db_path=tmp_path / "companion.db", log=tmp_path / "Client.txt")
    monkeypatch.setenv("POE2AGENT_FILTER_DIR", str(tmp_path / "filters"))
    folder = paths.filter_dir()
    folder.mkdir(exist_ok=True)
    config = folder / "poe2_production_Config.ini"
    config.write_text("item_filter=Fixture.filter\nitem_filter_loaded_successfully=Fixture.filter\n")
    os.utime(config, (100, 100))
    output = folder / "Fixture.filter"
    output.write_text("Show\n")
    os.utime(output, (300, 300))
    monkeypatch.setattr(companion.filter_stage, "_all_plans", lambda: ((), [{"name": "Fixture"}]))
    monkeypatch.setattr(companion.game_process, "running", lambda: False)
    companion.tracker.game_start = 200
    try:
        assert companion.state()["filterWarning"] is None
    finally:
        config.unlink()
        output.unlink()


def test_interrupted_filter_transaction_is_undone_before_next_write(tmp_path):
    from poe2agent.filter_store import FilterStore, _recover_files

    store = FilterStore(directory=tmp_path)
    store.write("Fixture", "Show\n", "initial")
    path = tmp_path / "Fixture.filter"
    try:
        with _recover_files([path], [store._backup_dir("Fixture")]):
            store.write("Fixture", "Hide\n", "interrupted")
            raise SystemExit
    except SystemExit:
        pass

    store.write("Another", "Show\n", "next write")
    assert path.read_text() == "Show\n"
    assert store.history("Fixture") == []


def test_companion_can_report_missing_log_and_filter_folder(tmp_path, monkeypatch):
    from poe2agent.companion import stage

    def missing():
        raise FileNotFoundError("game folder not found")

    monkeypatch.setattr(stage.paths, "filter_dir", missing)
    companion = Companion(db_path=tmp_path / "companion.db", log=tmp_path / "Client.txt")
    companion.catch_up()
    assert companion.state()["game"]["logWarning"] == "Waiting for the game log"
