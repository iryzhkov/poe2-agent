"""What has to work on every OS the CI runs (Linux, Windows, macOS): every module imports, the
command line starts, the vendor regex prints, the filter commands run, the companion server answers,
and the study lock excludes a second holder."""

import importlib
import json
import pkgutil
import sys

import pytest
from starlette.testclient import TestClient

import poe2agent
from poe2agent import cli
from poe2agent._lock import file_lock
from poe2agent.companion.inputwatch import ControllerWatch
from poe2agent.companion.server import Companion, create_app


def test_every_module_imports():
    names = [info.name for info in pkgutil.walk_packages(poe2agent.__path__, "poe2agent.")]
    assert "poe2agent.trade_client" in names and "poe2agent.companion.server" in names
    for name in names:
        importlib.import_module(name)


def test_the_command_line_starts(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--help"])
    assert exit_info.value.code == 0
    assert "vendor-regex" in capsys.readouterr().out


def test_vendor_regex_prints(capsys):
    assert cli.main(["vendor-regex", "--level", "20"]) == 0
    out = capsys.readouterr().out.strip()
    assert out and len(out) <= 250


def test_filter_list_runs(capsys):
    assert cli.main(["filter", "list"]) == 0
    assert isinstance(json.loads(capsys.readouterr().out), (dict, list))


def test_the_companion_server_answers(tmp_path):
    log = tmp_path / "Client.txt"
    log.write_text("", encoding="utf-8")
    companion = Companion(db_path=tmp_path / "companion.db", log=log, controller=ControllerWatch())
    with TestClient(create_app(companion)) as client:
        assert client.get("/api/state").status_code == 200
        assert client.get("/").status_code == 200


def test_a_second_holder_cannot_take_the_lock(tmp_path):
    path = tmp_path / "study.lock"
    with file_lock(path, blocking=False):
        with pytest.raises(BlockingIOError):
            with file_lock(path, blocking=False):
                pass
    with file_lock(path, blocking=False):
        pass  # released when the first block ended


def test_no_controller_off_linux():
    if sys.platform.startswith("linux"):
        pytest.skip("Linux reads /dev/input")
    assert ControllerWatch().poll() is None
