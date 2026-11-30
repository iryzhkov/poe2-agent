"""Check that no display text on the companion page is cut off vertically.

Large display type with a tight line height inside a box that clips (overflow hidden, an ellipsis, a
fixed height) loses the bottom of its descenders: "Kingsmarch" without the tail of its g. This
renders the example fixtures at phone and iPad sizes in a headless Chromium, puts long names with
ascenders and descenders into the zone title, the tiles, the levelling band, the takeover and the
chips, and checks every text line against each ancestor that clips it: a line partly outside its
clip box is reported. Lines wholly outside (rows cut from the end of a list) are not.

Run it from the repository root (Playwright and a Chromium are needed, not the test suite's
dependencies):

    uv run --with playwright python scripts/check_text_clipping.py [--chromium /usr/bin/chromium] [--shots DIR]

It exits 1 when any text is clipped and prints where.
"""

from __future__ import annotations

import argparse
import functools
import http.server
import sys
import threading
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "src" / "poe2agent" / "companion" / "web"
NAMES = ["Kingsmarch", "Jiquani's Machinarium", "Apex of Filth", "Ngakanu", "Mastodon Badlands", "Spires of Deshar"]
FIXTURES = ["upgrades", "levelling-ahead", "levelling-last", "jungle-locked", "nothing-extra"]
SIZES = {"phone": (390, 844), "phone-land": (844, 390), "ipad-land": (1180, 820), "ipad-port": (820, 1180)}
SELECTORS = ", ".join([
    ".zone", ".pchip", ".ptchip", ".lvl", ".xp", ".tbx > b", ".tbx > strong", ".tbx > span", ".uband b", ".uband span",
    ".zfin b", ".zfin .lab", ".seg .sl", ".ec", ".snote span", ".lead b", ".lead em", ".mchip",
    ".price-reload span", ".price-reload button",
    ".desk-card h2", ".desk-card li", ".desk-card p", ".desk-game dt", ".desk-game dd",
    ".fm-stack h3", ".fm-stack h4", ".fm-stack label", ".fm-stack summary", ".fm-stack button", ".fm-drop",
])

# Puts the name everywhere a zone name can appear, then draws the page with the takeover showing.
SET_NAME = """(name) => {
  const st = state;
  st.zoneName = name;
  if (st.exits && st.exits.items) for (const item of st.exits.items) item.name = name;
  const v = st.verdict;
  if (v) {
    v.headline = name;
    if (v.level) { v.level.words = `Farm at ${name}`; v.level.detail = `last good XP before ${name}`; }
    if (v.nextUpgrade) v.nextUpgrade.zoneName = name;
  }
  const zones = st.run && st.run.splits ? st.run.splits.zones : [];
  for (const z of zones) if (z.status === "current") { z.shortName = name; z.name = name; }
  for (const item of (st.upgrades && st.upgrades.items) || []) if (item.here) item.name = name;
  zoneFlashUntil = Date.now() + 60000;
  render();
}"""

# Every text line under the selected elements, against every ancestor that clips it.
FIND_CLIPPED = """(selectors) => {
  const out = [];
  const clips = (el) => {
    const s = getComputedStyle(el);
    return ["hidden", "clip"].includes(s.overflowY) || ["hidden", "clip"].includes(s.overflow);
  };
  for (const el of document.querySelectorAll(selectors)) {
    if (!el.getClientRects().length || getComputedStyle(el).visibility === "hidden") continue;
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (!node.textContent.trim()) continue;
      const range = document.createRange();
      range.selectNodeContents(node);
      for (const line of range.getClientRects()) {
        if (line.height < 1) continue;
        for (let up = node.parentElement; up && up !== document.body; up = up.parentElement) {
          // A line passing through a scroll viewport can be brought fully into view.
          if (["auto", "scroll"].includes(getComputedStyle(up).overflowY) && up.scrollHeight > up.clientHeight) break;
          if (!clips(up)) continue;
          const box = up.getBoundingClientRect();
          const top = box.top + up.clientTop, bottom = top + up.clientHeight;
          const inside = line.bottom > top + 0.5 && line.top < bottom - 0.5;
          const cut = line.bottom - bottom > 0.75 || top - line.top > 0.75;
          if (inside && cut) {
            out.push({ text: node.textContent.trim().slice(0, 40), element: el.className || el.tagName, clippedBy: up.className || up.tagName, over: Math.round(Math.max(line.bottom - bottom, top - line.top) * 10) / 10 });
            break;
          }
        }
      }
    }
  }
  return out;
}"""


class Handler(http.server.SimpleHTTPRequestHandler):
    """Serves the page as the companion does: index.html at / and the web folder under /static/."""

    def translate_path(self, path: str) -> str:
        path = path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            return str(WEB / "index.html")
        if path.startswith("/static/"):
            return str(WEB / path[len("/static/") :])
        return str(WEB / "missing")

    def log_message(self, *args: object) -> None:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--chromium", default=None, help="Chromium to use (default: Playwright's own)")
    parser.add_argument("--shots", type=Path, default=None, help="save a screenshot of each size with the first name here")
    parser.add_argument("--fixture", action="append", help="only these fixtures (repeatable)")
    args = parser.parse_args()
    fixtures = args.fixture or FIXTURES
    from playwright.sync_api import sync_playwright

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    problems = []
    checked = 0
    with sync_playwright() as play:
        browser = play.chromium.launch(executable_path=args.chromium) if args.chromium else play.chromium.launch()
        for size, (width, height) in SIZES.items():
            page = browser.new_page(viewport={"width": width, "height": height})
            for fixture in fixtures:
                tab = "&tab=desk" if fixture.startswith("desk-") else ""
                page.goto(f"{base}/?fixture={fixture}{tab}")
                page.wait_for_timeout(600)
                page.evaluate("document.fonts.ready.then(() => true)")
                for name in NAMES:
                    page.evaluate(SET_NAME, name)
                    page.wait_for_timeout(120)
                    for hit in page.evaluate(FIND_CLIPPED, SELECTORS):
                        problems.append({"size": size, "fixture": fixture, "name": name, **hit})
                    checked += 1
                    if args.shots and fixture == fixtures[0] and name == NAMES[0]:
                        args.shots.mkdir(parents=True, exist_ok=True)
                        page.evaluate("zoneFlashUntil = 0; render()")
                        page.wait_for_timeout(120)
                        page.screenshot(path=str(args.shots / f"clip-{NAMES[0].lower()}-{size}.png"))
            page.close()
        browser.close()
    server.shutdown()
    for hit in problems:
        print(f"{hit['size']} {hit['fixture']} {hit['name']!r}: {hit['text']!r} in {hit['element']} clipped by {hit['clippedBy']} ({hit['over']} px)")
    print(f"{checked} renders checked, {len(problems)} clipped lines")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
