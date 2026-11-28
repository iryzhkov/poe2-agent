"""Client for the Lua bridge that runs Path of Building headless."""

from __future__ import annotations

import itertools
import json
import queue
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

from . import paths

RESPONSE_PREFIX = "\x1ePOE2AGENT "


class BridgeError(RuntimeError):
    """PoB refused a request or the bridge process failed."""


class PobBridge:
    """One long-lived LuaJIT process running Path of Building's engine.

    Requests are JSON lines; responses are JSON lines marked with RESPONSE_PREFIX so that
    any stray output from PoB cannot be mistaken for a reply.
    """

    def __init__(
        self,
        pob_dir: Path | None = None,
        luajit: str = "luajit",
        startup_timeout: float = 120.0,
        request_timeout: float = 300.0,
    ) -> None:
        self.pob_dir = pob_dir or paths.pob_dir()
        self.luajit = luajit
        self.startup_timeout = startup_timeout
        self.request_timeout = request_timeout
        self._process: subprocess.Popen[str] | None = None
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        self._log_path = paths.state_dir() / "bridge.log"

    def _check_install(self) -> Path:
        src = self.pob_dir / "src"
        if not (src / "Launch.lua").is_file():
            raise BridgeError(f"Path of Building PoE2 is not installed at {self.pob_dir}. Run `poe2 setup`.")
        if shutil.which(self.luajit) is None:
            raise BridgeError("luajit is not installed. Install LuaJIT and the lua51-luautf8 module.")
        return src

    def start(self) -> None:
        if self._process and self._process.poll() is None:
            return
        src = self._check_install()
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        log = open(self._log_path, "a", encoding="utf-8")
        self._process = subprocess.Popen(
            [self.luajit, str(paths.bridge_script())],
            cwd=src,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        log.close()
        self._lines = queue.Queue()
        threading.Thread(target=self._pump, args=(self._process,), daemon=True).start()
        ready = self._next_response(self.startup_timeout)
        if not ready.get("ok"):
            self.close()
            raise BridgeError(ready.get("error") or "PoB failed to start")

    def _pump(self, process: subprocess.Popen[str]) -> None:
        assert process.stdout is not None
        for line in process.stdout:
            if line.startswith(RESPONSE_PREFIX):
                self._lines.put(line[len(RESPONSE_PREFIX) :])
        self._lines.put(None)

    def _log_tail(self, lines: int = 15) -> str:
        try:
            return "\n".join(self._log_path.read_text(encoding="utf-8").splitlines()[-lines:])
        except OSError:
            return ""

    def _next_response(self, timeout: float) -> dict[str, Any]:
        try:
            line = self._lines.get(timeout=timeout)
        except queue.Empty as exc:
            self.close()
            raise BridgeError(f"PoB did not answer within {timeout:.0f}s") from exc
        if line is None:
            self._process = None
            raise BridgeError("PoB exited unexpectedly. Last log lines:\n" + self._log_tail())
        return json.loads(line)

    def call(self, cmd: str, **params: Any) -> Any:
        """Run one bridge command and return its result, raising BridgeError on failure."""
        with self._lock:
            self.start()
            assert self._process is not None and self._process.stdin is not None
            request_id = next(self._ids)
            payload = {"id": request_id, "cmd": cmd, "params": {k: v for k, v in params.items() if v is not None}}
            try:
                self._process.stdin.write(json.dumps(payload) + "\n")
                self._process.stdin.flush()
            except BrokenPipeError as exc:
                self._process = None
                raise BridgeError("PoB process is gone. Last log lines:\n" + self._log_tail()) from exc
            while True:
                response = self._next_response(self.request_timeout)
                if response.get("id") in (request_id, None):
                    break
            if not response.get("ok"):
                raise BridgeError(response.get("error") or f"{cmd} failed")
            return response.get("result")

    def close(self) -> None:
        process, self._process = self._process, None
        if process and process.poll() is None:
            try:
                if process.stdin:
                    process.stdin.close()
                process.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                process.kill()

    def __enter__(self) -> PobBridge:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
