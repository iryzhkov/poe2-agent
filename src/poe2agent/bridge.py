"""Client for the Lua bridge that runs Path of Building headless."""

from __future__ import annotations

import itertools
import json
import queue
import re
import time
import shutil
import subprocess
import threading
from difflib import get_close_matches
from pathlib import Path
from typing import Any

from . import paths

RESPONSE_PREFIX = "\x1ePOE2AGENT "
LUAJIT_MINIMUM = "LuaJIT 2.1 from July 20, 2026 or newer (PoB's pinned commit is 2460b3ff)"


class BridgeError(RuntimeError):
    """PoB refused a request or the bridge process failed."""


def clean_error(message: str) -> str:
    lines = [line.strip() for line in message.splitlines() if line.strip()]
    first = lines[0] if lines else "PoB failed"
    prefixes = ("PoB reported an error: ", "PoB failed to start: ")
    category = next((prefix for prefix in prefixes if first.startswith(prefix)), "")
    detail = first.removeprefix(category)
    if detail.rstrip(":") == "Error" and len(lines) > 1:
        detail = lines[1]
    detail = re.sub(r"^In '[^']+': ", "", detail)
    detail = re.sub(r"^(?:[^\n]*?\.lua:\d+:\s*)+", "", detail)
    if category == "PoB failed to start: " and re.search(r"(unexpected symbol|syntax error).*['\"](?:\+|=|-|\*)['\"]", detail):
        return f"PoB could not parse its Lua syntax. Install {LUAJIT_MINIMUM}."
    detail = re.sub(r"""(['"])(?:[A-Za-z]:[\\/]|/)(?!/)[^'"\r\n]*\1""", "[path]", detail)
    detail = re.sub(r"""(?<![\w:/])(?:[A-Za-z]:[\\/]|/)(?!/)[^\s'";,)]+""", "[path]", detail)
    return category + detail


class PobBridge:
    """One long-lived LuaJIT process running Path of Building's engine."""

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
        self._ids = itertools.count(1)
        self._generation = 0
        self._lock = threading.RLock()
        self._log_path = paths.state_dir() / "bridge.log"

    @property
    def generation(self) -> int | None:
        """Identify the live engine and the build loaded into it."""
        process = self._process
        return self._generation if process and process.poll() is None else None

    def transaction(self):
        """Keep a sequence of calls on one bridge exclusive."""
        return self._lock

    def _check_install(self) -> Path:
        src = self.pob_dir / "src"
        if not (src / "Launch.lua").is_file():
            raise BridgeError("Path of Building PoE2 is not installed. Run `poe2 setup`.")
        if shutil.which(self.luajit) is None:
            raise BridgeError(f"Install {LUAJIT_MINIMUM} and the lua51-luautf8 module.")
        return src

    def start(self) -> None:
        with self._lock:
            if self.generation is not None:
                return
            self.close()
            src = self._check_install()
            self._log_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                with self._log_path.open("a", encoding="utf-8") as log:
                    self._process = subprocess.Popen(
                        [self.luajit, str(paths.bridge_script())],
                        cwd=src,
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=log,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        bufsize=1,
                    )
                self._lines: queue.Queue[str | None] = queue.Queue()
                threading.Thread(target=self._pump, args=(self._process, self._lines), daemon=True).start()
                ready = self._next_response(self.startup_timeout)
                if not ready.get("ok"):
                    raise BridgeError(clean_error(ready.get("error") or "PoB failed to start"))
                self._generation += 1
            except BaseException:
                self.close(kill=True)
                raise

    @staticmethod
    def _pump(process: subprocess.Popen[str], lines: queue.Queue[str | None]) -> None:
        assert process.stdout is not None
        try:
            for line in process.stdout:
                if line.startswith(RESPONSE_PREFIX):
                    lines.put(line[len(RESPONSE_PREFIX) :])
        finally:
            process.stdout.close()
            lines.put(None)

    def _next_response(self, timeout: float) -> dict[str, Any]:
        try:
            line = self._lines.get(timeout=timeout)
        except queue.Empty as exc:
            raise BridgeError(f"PoB did not answer within {timeout:.1f}s") from exc
        if line is None:
            raise BridgeError("PoB exited unexpectedly. See bridge.log for details.")
        try:
            return json.loads(line)
        except ValueError as exc:
            raise BridgeError("PoB sent an invalid response") from exc

    def call(self, cmd: str, *, _generation: int | None = None, **params: Any) -> Any:
        """Run a command, optionally requiring the same engine and loaded build."""
        with self._lock:
            if _generation is None:
                self.start()
            elif self.generation != _generation:
                raise BridgeError("PoB stopped or changed builds during the request. Try again.")
            assert self._process is not None and self._process.stdin is not None
            request_id = next(self._ids)
            payload = {"id": request_id, "cmd": cmd, "params": {k: v for k, v in params.items() if v is not None}}
            try:
                wire = json.dumps(payload, allow_nan=False) + "\n"
            except ValueError as exc:
                raise BridgeError("PoB arguments must contain finite numbers") from exc
            try:
                self._process.stdin.write(wire)
                self._process.stdin.flush()
                deadline = time.monotonic() + self.request_timeout
                while True:
                    response = self._next_response(max(0, deadline - time.monotonic()))
                    if response.get("id") in (request_id, None):
                        break
            except OSError as exc:
                self.close(kill=True)
                raise BridgeError("PoB process is gone. See bridge.log for details.") from exc
            except BaseException:
                self.close(kill=True)
                raise
            if not response.get("ok"):
                message = clean_error(response.get("error") or f"{cmd} failed")
                match = re.match(r"Unknown gem: (.*?)\. (?:Close names|Use gem_search)", message)
                if match and cmd != "gem_search":
                    catalog = self.call("gem_search", query="", limit=5000)
                    names = {row["name"].casefold(): row["name"] for row in catalog["results"]}
                    close = get_close_matches(match[1].casefold(), names, n=5)
                    if close:
                        message = f"Unknown gem: {match[1]}. Did you mean {', '.join(names[name] for name in close)}?"
                raise BridgeError(message)
            if cmd in {"load_xml", "load_character_json", "new_build"}:
                self._generation += 1
            return response.get("result")

    def close(self, *, kill: bool = False) -> None:
        with self._lock:
            process, self._process = self._process, None
            if process is None:
                return
            if kill and process.poll() is None:
                process.kill()
            try:
                if process.stdin:
                    process.stdin.close()
                process.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                if process.poll() is None:
                    process.kill()
                process.wait()

    def __enter__(self) -> PobBridge:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
