"""Scope rejection tests never execute systemd-run or a real study worker."""
import os
import subprocess

import pytest

# The worker inherits the study lock's descriptor (pass_fds) and may run in a systemd scope: POSIX only.
fcntl = pytest.importorskip("fcntl")
pytestmark = pytest.mark.linux_only

from poe2agent import trade_study as study
from poe2agent.trade_client import file_lock, write_json


@pytest.mark.parametrize("outcome,retry", [(1, True), (0, False), ("timeout", False),
                                         ("missing", True), ("finished", False), ("crashed", False)])
def test_scope_startup(outcome, retry, scratch_home, monkeypatch):
    monkeypatch.setenv("POE2AGENT_HOME", str(scratch_home))
    monkeypatch.setattr(study, "_own_scope", lambda: ["fake-scope"])
    queued = study.directory() / "queued.json"
    write_json(queued, {"status": "queued"})
    # A marker left by a previous worker must not suppress a genuine retry.
    (study.directory() / "started").touch()
    calls = []

    class Process:
        def wait(self, timeout):
            assert timeout == 1
            if outcome == "timeout":
                raise subprocess.TimeoutExpired("fake-scope", timeout)
            if outcome in ("finished", "crashed"):
                (study.directory() / "started").touch()
            if outcome == "crashed":
                assert queued.exists()
                return 1
            if outcome == "finished":
                queued.unlink()
                return 1
            return outcome

    def popen(command, **kwargs):
        calls.append((command, kwargs))
        fd, = kwargs["pass_fds"]
        os.fstat(fd)  # Parent must retain the descriptor until the retry inherits it.
        with (study.directory() / "study.lock").open("a") as contender:
            with pytest.raises(BlockingIOError):
                fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if len(calls) == 1 and outcome == "missing":
            raise FileNotFoundError("fake-scope")
        return Process()

    monkeypatch.setattr(study.subprocess, "Popen", popen)
    with file_lock(study.directory() / "study.lock") as lock:
        result = study._launch_worker(lock.fileno(), "{}", None)
        assert isinstance(result, Process)
    assert len(calls) == (2 if retry else 1)
    if retry:
        assert calls[1][0] == calls[0][0][1:]
        assert calls[1][1] == calls[0][1]
        assert calls[1][1]["start_new_session"]
        assert calls[1][0][-2] == str(calls[1][1]["pass_fds"][0])
