"""Render the README's screenshots from the companion's example fixtures.

Starts the real companion server on a random local port with a scratch data folder and an empty game
log (so nothing personal can show), opens its ?fixture= pages in a headless Chromium at iPad and phone
sizes, and writes WebP images to docs/images/. The Searches tab is the live view of the shipped
example goals. The page's clock is frozen and motion is reduced, so the images come out the same each
run.

    uv run --with playwright --with pillow python scripts/readme_shots.py [--chromium /usr/bin/chromium]

Playwright's own Chromium is used unless --chromium names one (`playwright install chromium` fetches
it).
"""

from __future__ import annotations

import argparse
import io
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "images"
IPAD = {"width": 1194, "height": 834, "scale": 1}  # iPad Pro 11 in landscape
PHONE = {"width": 390, "height": 844, "scale": 2}  # a 6.1-inch phone in portrait

# (file name, size, query or view, what to do before the shot)
SHOTS = [
    ("field-upgrade-ipad", IPAD, "fixture=upgrades", None),
    ("field-upgrade-phone", PHONE, "fixture=upgrades", None),
    ("field-exits-locked-ipad", IPAD, "fixture=jungle-locked", None),
    ("field-farm-ipad", IPAD, "fixture=levelling-ahead", None),
    ("field-farm-phone", PHONE, "fixture=levelling-ahead", None),
    ("zone-takeover-ipad", IPAD, "fixture=upgrades&flash=1", None),
    ("field-visiting-ahead-ipad", IPAD, "fixture=hub-visit", None),
    ("act-card-ipad", IPAD, "fixture=act-summary", None),
    ("run-summary-ipad", IPAD, "fixture=run-summary", None),
    ("run-summary-phone", PHONE, "fixture=run-summary", None),
    ("town-vendor-search-ipad", IPAD, "fixture=hub-town", "vendor"),
    ("searches-ipad", IPAD, "", "searches"),
]

# A fixed clock for the page: timers and "x minutes ago" read the same every run.
FREEZE = """(() => {
  const fixed = new Date('2026-11-24T12:00:00Z').getTime();
  const start = performance.now();
  Date.now = () => fixed + (performance.now() - start);
})();"""


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def start_server(scratch: Path, port: int):
    """The companion with a scratch home and an empty log, served in a thread. The installed game data
    (RePoE, for the Searches tab) is only read, so its place is resolved before the home moves."""
    from poe2agent import paths

    os.environ.setdefault("POE2AGENT_REPOE", str(paths.repoe_dir()))
    os.environ.setdefault("POE2AGENT_POB", str(paths.pob_dir()))
    os.environ.update({
        "POE2AGENT_HOME": str(scratch / "home"),
        "POE2AGENT_CLIENT_LOG": str(scratch / "Client.txt"),
        "POE2AGENT_VENDOR_AUTO_COPY": "0",
        "POE2AGENT_FILTER_DIR": str(scratch / "filters"),
        "POE2AGENT_FILTER_WATCHDOG": "0",
    })
    (scratch / "Client.txt").write_text("", encoding="utf-8")
    import uvicorn

    from poe2agent.companion.server import Companion, create_app

    companion = Companion(db_path=scratch / "home" / "companion.db", log=scratch / "Client.txt")
    server = uvicorn.Server(uvicorn.Config(create_app(companion), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            return server, thread
        time.sleep(0.1)
    raise RuntimeError("the companion did not start")


def vendor_card() -> dict:
    """The vendor search the live companion shows in town, for the fixture's level."""
    from poe2agent import vendor

    search = vendor.vendor_search(45)
    return {"band": search.band, "regex": search.regex}


def save(png: bytes, name: str) -> Path:
    from PIL import Image

    image = Image.open(io.BytesIO(png)).convert("RGB")
    path = OUT / f"{name}.webp"
    image.save(path, "WEBP", quality=80, method=6)
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--chromium", default=None, help="Chromium to use (default: Playwright's own)")
    args = parser.parse_args()
    from playwright.sync_api import sync_playwright

    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="readme-shots-") as folder:
        scratch = Path(folder)
        port = free_port()
        server, thread = start_server(scratch, port)
        errors: list[str] = []
        try:
            with sync_playwright() as play:
                browser = play.chromium.launch(executable_path=args.chromium) if args.chromium else play.chromium.launch()
                for name, size, query, step in SHOTS:
                    page = browser.new_page(
                        viewport={"width": size["width"], "height": size["height"]},
                        device_scale_factor=size["scale"], reduced_motion="reduce",
                    )
                    page.on("pageerror", lambda error, shot=name: errors.append(f"{shot}: {error}"))
                    page.add_init_script(FREEZE)
                    page.goto(f"http://127.0.0.1:{port}/?{query}")
                    page.wait_for_timeout(900)
                    page.evaluate("document.fonts.ready")
                    if step == "vendor":
                        page.evaluate("(card) => { state.vendorSearch = card; render(); }", vendor_card())
                    if step == "searches":
                        # The live page first asks for the tap that unlocks sound; answer it.
                        if page.is_visible("[data-action=start-ok]"):
                            page.click("[data-action=start-ok]")
                        page.click(".tab[data-view=searches]")
                        page.wait_for_selector("#searches .search-loading", state="detached", timeout=15000)
                    # A tap wakes a page dimmed in town, as on the tablet; on other pages it does nothing.
                    page.mouse.click(size["width"] - 2, size["height"] - 2)
                    page.wait_for_timeout(1400)
                    path = save(page.screenshot(), name)
                    print(f"{path.relative_to(ROOT)}  {path.stat().st_size // 1024} KB")
                    page.close()
                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=10)
    for error in errors:
        print("page error:", error, file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
