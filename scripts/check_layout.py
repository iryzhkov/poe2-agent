"""Check the companion page's layout across every example fixture, tab and screen size.

Renders each fixture in web/fixtures/ on each tab (Field, Items, Searches, Run) at phone, iPad and
desktop sizes in a headless Chromium, plus an iPad top safe-area inset, reduced motion and the
zone-change and act-card overlays, and looks for layout faults a glance from a metre away would
catch:

  overlap     two in-flow siblings whose boxes intersect
  clip        a text line cut by a clipping ancestor (vertically, or sideways without an ellipsis)
  offscreen   a visible element past the left or right edge of the screen
  hscroll     the page, or the screen element, scrolls sideways
  column      the same column of a list or table starting at different x positions (over 2 px)
  empty       a coloured box (background or border) with nothing in it
  tiny        text under 8.5 CSS px (the page's floor is 9 px)
  contrast    text below WCAG contrast (4.5, or 3 for large text) against its background
  tap         a button or other tap target under 32 px on a touch-sized screen
  repeat      the same sentence shown twice on one screen
  console     console errors, page errors and failed requests

Run it from the repository root. It starts the real companion with a scratch home (so the Searches
tab has its live example goals) and needs Playwright and a Chromium; the test suite's dependencies
are not enough:

    uv run --with playwright python scripts/check_layout.py --chromium /usr/bin/chromium \\
        [--shots DIR] [--fixture NAME ...] [--size NAME ...] [--json FILE]

It prints each fault once with every render it appeared in and exits 1 when there is any fault not
listed in ACCEPTED below. --shots saves a screenshot of every render.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from readme_shots import FREEZE, free_port, start_server  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "src" / "poe2agent" / "companion" / "web" / "fixtures"
TABS = ["field", "items", "searches", "run"]
# name: (width, height, device scale, touch screen)
SIZES = {
    "phone": (390, 844, 2, True),
    "phone-land": (844, 390, 2, True),
    "ipad-land": (1180, 820, 1, True),
    "ipad-port": (820, 1180, 1, True),
    "ipad-mini-land": (1024, 768, 1, True),
    "ipad-pro-land": (1366, 1024, 1, True),
    "desktop": (1920, 1080, 1, False),
}
IPADS = [name for name in SIZES if name.startswith("ipad")]
# A notched iPad (or one with the status bar over the page) reports a top inset; the page reads it
# through --sat, which the check sets directly because headless Chromium has no safe areas.
INSET = ":root { --sat: 24px !important; }"

# Faults that are part of the design, by kind and element; each with the reason it stays.
ACCEPTED: dict[tuple[str, str], str] = {
    ("overlap", "div#scr > nav.top"): "the top bar's box is as tall as its 44 px hit areas; negative margins give the room back",
    ("overlap", "div#scr > nav.top.c1"): "the same top bar, with its cluster shortened",
    ("overlap", "header.hero > div.zb > div.labrow"): "the fixed-height label row and the zone name's line box touch by a few px at desktop size",
    ("repeat", "div.bar > div.seg.current > span.sl"): "the strip labels the current segment with the zone's name on purpose",
    ("repeat", "div.seg.current > span.sl > span.sln"): "the strip labels the current segment with the zone's name on purpose",
    ("repeat", "div.seg.current > span.sl.ell > span.sln"): "the same label, cut with an ellipsis on a narrow strip",
    ("repeat", "li.step.current > div.tx > div.st"): "a return trip's tile leads with the current step, then the trip back; an upgrade card names the step that gets it",
    ("repeat", "li.step.todo > div.tx > div.st"): "an upgrade card names the route step that gets it; the step list keeps it in route order",
    ("repeat", "div.pacts > button.pact.on > div.pa2"): "several acts can each be not finished",
    ("repeat", "div.pacts > button.pact.open > div.pa2"): "several acts can each be not finished",
    ("repeat", "div.pend > div.row > em"): "fixture rewards share a placeholder name",
    ("repeat", "div.sub > div.kv.noted > span"): "the slowest zone also has its row in the split table",
    ("repeat", "div.thens > div.then > span.tn"): "the next zone is also where the exit to find leads",
    ("contrast", "button.pact.on > div.pa1 > em.slow"): "dim red is the design's 'slightly behind' colour",
    ("contrast", "div.sps > div.sp > em.slow"): "dim red is the design's 'slightly behind' colour",
    ("contrast", "span.snote > span > b.delta.slow"): "dim red is the design's 'slightly behind' colour",
    ("contrast", "ol.steps > li.step.done > span.at"): "done steps are greyed out on purpose",
    ("contrast", "div.tx > div.st > span.dir"): "a done step's compass chip is greyed out with the step, as its row-end tag was",
    ("repeat", "ol.upl > li.upr.open > b"): "the Halls of the Dead's three totem tests each give the same choice of reward",
    ("contrast", "section.gslot.trial > div.gq > b"): "'no trial ahead' is a calm, nothing-to-do state",
    ("contrast", "div.stat > div.aux > span"): "the header dims in town (the page's dim mode)",
    ("contrast", "header.hero.split > div.stat > div.big"): "the header dims in town (the page's dim mode)",
    ("contrast", "header.hero.split > div.stat > div.lab"): "the header dims in town (the page's dim mode)",
    ("column", "div.pend > div.row > span"): "a side boss row is a line of text (name, zone, reward), not table cells",
    ("clip", "div.zb > div.zrow > div.zone"): "fit() shrinks the zone name to its floor and then wraps; a 1 px rounding at the floor",
    ("clip", "div.sps > div.sp > i.pb"): "1 px rounding of the PB tag at phone landscape",
    ("repeat", "li.step.current > div.tx > div.rw.up"): "the step the upgrade card is about carries the card's reward as its badge, so card and list agree",
    ("repeat", "li.step.todo > div.tx > div.rw.up"): "the step the upgrade card is about carries the card's reward as its badge, so card and list agree",
    ("repeat", "li.upr.open > span > small.upk"): "the Halls of the Dead's three totem tests each offer the same choice; each row names its own test first",
    ("repeat", "div.amiss > div.amx > b"): "two zones of an act can each give +2 passives; each missed line names its zone under it",
    ("repeat", "div.tm-cx > div.tm-cap > em.tm-trend.good"): "each room type's chart carries its own trend; two types can move by the same seconds",
    ("repeat", "div.tm-cx > div.tm-cap > em.tm-trend.bad"): "each room type's chart carries its own trend; two types can move by the same seconds",
    ("repeat", "div.tm-cx > div.tm-cap > em.tm-trend"): "each room type's chart carries its own trend (flat, or too few trials yet)",
    ("repeat", "div.tm-sx > small > em.tm-cons"): "each room type says how its own last trials scatter; two types can vary by the same seconds",
    ("repeat", "div.tm-stat-row.tap > div.tm-sx > span"): "the summary's room chips name their room, and the room type's row names it again with its statistics",
    ("repeat", "div.tm-stat-row > div.tm-sx > span"): "the summary's room chips name their room, and the room type's row names it again with its statistics",
    ("repeat", "section.tm-pfloor.tm-pcompact > div.tm-pfoot > span"): "each later floor of the route plan has its own unranked other rooms, with their own median",
    ("repeat", "div.tm-sx > small > em.tm-cons.good"): "each room type says how its own last trials scatter; several can be consistent",
    ("repeat", "button.vt-row > span.vt-t > small"): "vendor targets that roll on the same item classes say so on each row",
    ("repeat", "button.vt-row.on > span.vt-t > small"): "vendor targets that roll on the same item classes say so on each row",
    ("repeat", "button.vt-row.wait > span.vt-t > small"): "vendor targets that roll on the same item classes say so on each row",
    ("repeat", "button.vt-row.on.wait > span.vt-t > small"): "vendor targets that roll on the same item classes say so on each row",
    ("repeat", "div.fm-diff-pair > div > span.fm-drop"): "the before and after labels use the same drop name",
    ("repeat", "div.fm-diff-pair > div > small.fm-display-tier"): "sample labels say which display tier and sound each drop uses",
    ("repeat", "div.fm-diff-row > small.fm-sample-area"): "campaign samples may share an area level",
    ("repeat", "div.fm-step > div.fm-step-sample > small.fm-example-caption"): "each ladder step has its own Example drop",
}

CHECK = r"""(opts) => {
  const out = [];
  const vw = innerWidth, vh = innerHeight;
  const root = opts.root ? document.querySelector(opts.root) : document.getElementById("app");
  if (!root) return out;
  const name = (el) => {
    const parts = [];
    for (let e = el; e && e !== document.body && parts.length < 3; e = e.parentElement) {
      let p = e.tagName.toLowerCase();
      if (e.id) p += "#" + e.id;
      else if (typeof e.className === "string" && e.className.trim()) p += "." + e.className.trim().split(/\s+/).slice(0, 2).join(".");
      parts.unshift(p);
      if (e.id) break;
    }
    return parts.join(" > ");
  };
  const add = (kind, el, detail) => out.push({ kind, where: name(el), detail });
  const shown = (el) => {
    if (!el.getClientRects().length) return false;
    const s = getComputedStyle(el);
    if (s.visibility === "hidden" || Number(s.opacity) === 0) return false;
    for (let e = el; e; e = e.parentElement) if (Number(getComputedStyle(e).opacity) === 0) return false;
    return true;
  };
  const clipsX = (s) => ["hidden", "clip", "auto", "scroll"].includes(s.overflowX);
  const clipsY = (s) => ["hidden", "clip", "auto", "scroll"].includes(s.overflowY);
  // The part of an element that can be seen: its box cut by every clipping ancestor.
  const visibleBox = (el) => {
    const r = el.getBoundingClientRect();
    let l = r.left, t = r.top, rr = r.right, b = r.bottom;
    for (let up = el.parentElement; up && up !== document.documentElement; up = up.parentElement) {
      const s = getComputedStyle(up);
      if (!clipsX(s) && !clipsY(s)) continue;
      const box = up.getBoundingClientRect();
      if (clipsX(s)) { l = Math.max(l, box.left); rr = Math.min(rr, box.right); }
      if (clipsY(s)) { t = Math.max(t, box.top); b = Math.min(b, box.bottom); }
    }
    return { l, t, r: rr, b, w: rr - l, h: b - t };
  };
  const all = [...root.querySelectorAll("*")].filter((el) => !["SCRIPT", "STYLE", "BR", "TEMPLATE"].includes(el.tagName) && !el.closest("svg *") && shown(el));
  const inView = (el) => { const v = visibleBox(el); return v.w > 1 && v.h > 1; };
  const visible = all.filter(inView);

  // Page or screen scrolling sideways.
  const se = document.scrollingElement;
  if (se.scrollWidth > vw + 1) add("hscroll", document.body, `page ${se.scrollWidth} > ${vw}`);
  const scr = document.getElementById("scr");
  if (scr && scr.scrollWidth > scr.clientWidth + 1) add("hscroll", scr, `${scr.scrollWidth} > ${scr.clientWidth}`);
  for (const el of visible) {
    const s = getComputedStyle(el);
    if (["auto", "scroll"].includes(s.overflowX) && el.scrollWidth > el.clientWidth + 1 && el !== scr && !el.dataset.scrollx)
      add("hscroll", el, `${el.scrollWidth} > ${el.clientWidth}`);
  }

  // Past the screen's edge.
  for (const el of visible) {
    const v = visibleBox(el);
    if (v.l < -1 || v.r > vw + 1) add("offscreen", el, `x ${Math.round(v.l)}..${Math.round(v.r)} of ${vw}`);
  }

  // Siblings in normal flow whose boxes intersect.
  const inflow = (el) => {
    const s = getComputedStyle(el);
    // Inline boxes that wrap have bounding boxes that overlap their neighbours' by nature.
    return !["absolute", "fixed"].includes(s.position) && !["contents", "inline"].includes(s.display) && s.float === "none";
  };
  for (const parent of new Set(visible.map((el) => el.parentElement))) {
    if (!parent) continue;
    const kids = [...parent.children].filter((el) => visible.includes(el) && inflow(el));
    if (kids.length < 2 || kids.length > 80) continue;
    const boxes = kids.map((el) => visibleBox(el));
    for (let i = 0; i < kids.length; i++) for (let j = i + 1; j < kids.length; j++) {
      const a = boxes[i], b = boxes[j];
      const w = Math.min(a.r, b.r) - Math.max(a.l, b.l), h = Math.min(a.b, b.b) - Math.max(a.t, b.t);
      if (w > 4 && h > 4) add("overlap", kids[i], `with ${name(kids[j])} by ${Math.round(w)}x${Math.round(h)}`);
    }
  }

  // Text: clipped lines, tiny type, contrast, repeats.
  const parse = (c) => { const m = c.match(/[\d.]+/g); return m ? m.map(Number) : [0, 0, 0, 0]; };
  const lum = ([r, g, b]) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }; return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b); };
  const background = (el) => {
    // The first opaque-enough background behind the text, blending translucent layers over it. The
    // zone takeover's colour is a layer of its own beside the words, not an ancestor of them.
    const flash = el.closest(".zoneflash");
    const block = flash && flash.querySelector(".zfbg");
    if (block) return parse(getComputedStyle(block).backgroundColor).slice(0, 3);
    const layers = [];
    for (let e = el; e; e = e.parentElement) {
      const c = parse(getComputedStyle(e).backgroundColor);
      const a = c.length > 3 ? c[3] : 1;
      if (a > 0) { layers.push([c[0], c[1], c[2], a]); if (a >= 0.99) break; }
    }
    let base = [10, 10, 10];
    for (const [r, g, b, a] of layers.reverse()) base = [r * a + base[0] * (1 - a), g * a + base[1] * (1 - a), b * a + base[2] * (1 - a)];
    return base;
  };
  const seen = new Map();
  for (const el of visible) {
    let direct = "";
    for (const n of el.childNodes) if (n.nodeType === 3) direct += n.textContent;
    direct = direct.replace(/\s+/g, " ").trim();
    if (!direct) continue;
    const s = getComputedStyle(el);
    const size = parseFloat(s.fontSize);
    if (size < 8.5) add("tiny", el, `${size.toFixed(1)}px "${direct.slice(0, 30)}"`);
    if (opts.contrast) {
      const fg = parse(s.color), bg = background(el);
      let alpha = (fg.length > 3 ? fg[3] : 1);
      for (let e = el; e; e = e.parentElement) alpha *= Number(getComputedStyle(e).opacity);
      if (alpha < 0.5) continue; // dimmed on purpose (in town, or a quiet state): not meant to be read
      const mixed = [0, 1, 2].map((i) => fg[i] * alpha + bg[i] * (1 - alpha));
      const l1 = lum(mixed), l2 = lum(bg);
      const ratio = (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
      const large = size >= 24 || (size >= 18.66 && Number(s.fontWeight) >= 700);
      if (ratio < (large ? 3 : 4.5) && /[A-Za-z0-9]/.test(direct)) add("contrast", el, `${ratio.toFixed(2)} "${direct.slice(0, 30)}"`);
    }
    if (direct.length >= 12 && !/^[\d\s:.,+\-−%·]+$/.test(direct)) {
      const key = direct.toLowerCase();
      if (seen.has(key)) {
        const other = seen.get(key);
        if (!other.contains(el) && !el.contains(other)) add("repeat", el, `"${direct.slice(0, 40)}" also at ${name(other)}`);
      } else seen.set(key, el);
    }
  }
  const ellipsised = (node, upto) => {
    for (let e = node.parentElement; e && e !== upto.parentElement; e = e.parentElement) {
      const s = getComputedStyle(e);
      if (s.textOverflow === "ellipsis" || s.webkitLineClamp !== "none" && s.webkitLineClamp) return true;
    }
    return false;
  };
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (!node.textContent.trim() || !node.parentElement || !visible.includes(node.parentElement)) continue;
    const range = document.createRange();
    range.selectNodeContents(node);
    for (const line of range.getClientRects()) {
      if (line.height < 1 || line.width < 1) continue;
      for (let up = node.parentElement; up && up !== document.body; up = up.parentElement) {
        const s = getComputedStyle(up);
        if (!clipsX(s) && !clipsY(s)) continue;
        if (up === scr || up.id === "app") break;
        // A list that scrolls, or fades out at its edge, shows part of a row on purpose.
        if (["auto", "scroll"].includes(s.overflowY) || (s.maskImage && s.maskImage !== "none") || (s.webkitMaskImage && s.webkitMaskImage !== "none")) break;
        const box = up.getBoundingClientRect();
        const top = box.top + up.clientTop, bottom = top + up.clientHeight;
        const left = box.left + up.clientLeft, right = left + up.clientWidth;
        const inY = line.bottom > top + 0.5 && line.top < bottom - 0.5;
        const inX = line.right > left + 0.5 && line.left < right - 0.5;
        if (!inY || !inX) break; // wholly outside: a row cut from the end of a list
        // A text line's box is the font's whole ascent and descent, taller than a tight line height,
        // so a line cut by under a fifth of its size loses at most a sliver of a descender; past
        // that, glyphs go. (check_text_clipping.py checks the display type to the pixel.)
        const slack = Math.max(1, 0.18 * parseFloat(getComputedStyle(node.parentElement).fontSize));
        const cutY = clipsY(s) && (line.bottom - bottom > slack || top - line.top > slack);
        const cutX = clipsX(s) && (line.right - right > 1 || left - line.left > 1) && !ellipsised(node, up);
        if (cutY || cutX) {
          add("clip", node.parentElement, `"${node.textContent.trim().slice(0, 30)}" by ${name(up)} ${cutY ? "vertically" : "sideways"} ${Math.round(Math.max(line.bottom - bottom, top - line.top, line.right - right, left - line.left))}px`);
          break;
        }
      }
    }
  }

  // Coloured boxes with nothing in them.
  const meaningful = (el) => el.matches(opts.meaningful) || el.closest(opts.meaningful);
  for (const el of visible) {
    if (el.textContent.trim() || el.querySelector("svg, img, canvas, video, input, select, textarea") || ["SVG", "IMG", "CANVAS", "VIDEO", "INPUT", "SELECT", "TEXTAREA", "HR"].includes(el.tagName.toUpperCase())) continue;
    const s = getComputedStyle(el);
    const r = el.getBoundingClientRect();
    if (r.width < 24 || r.height < 24) continue;
    const bg = parse(s.backgroundColor);
    const painted = (bg.length > 3 ? bg[3] > 0 : true) || s.backgroundImage !== "none" || parseFloat(s.borderTopWidth) > 0 || s.boxShadow !== "none";
    if (!painted || el.matches(".app, .scr, #scr") || meaningful(el)) continue;
    if ([...el.querySelectorAll("*")].some((k) => getComputedStyle(k).backgroundColor !== "rgba(0, 0, 0, 0)")) continue;
    add("empty", el, `${Math.round(r.width)}x${Math.round(r.height)} ${s.backgroundColor}`);
  }

  // Tap targets on a touch screen.
  if (opts.touch) {
    for (const el of visible.filter((e) => e.matches("button, a[href], [data-action], [data-step], [data-run], [data-ract], [data-boss], input, select, [role=button]"))) {
      if (el.parentElement && el.parentElement.closest("button, a[href], [data-action]")) continue;
      const r = el.getBoundingClientRect();
      // A target can reach past its drawn box with an absolutely placed ::after (the hit area).
      let w = r.width, h = r.height;
      const after = getComputedStyle(el, "::after");
      if (after.content !== "none" && after.position === "absolute" && getComputedStyle(el).position !== "static") {
        const px = (v) => (v.endsWith("px") ? parseFloat(v) : 0);
        w = Math.max(w, px(after.width), r.width - px(after.left) - px(after.right));
        h = Math.max(h, px(after.height), r.height - px(after.top) - px(after.bottom));
      }
      if (Math.min(w, h) < 32 && getComputedStyle(el).pointerEvents !== "none") add("tap", el, `${Math.round(w)}x${Math.round(h)}`);
    }
  }

  // Columns: rows of the same class with the same cells; a cell's text should start at the same x
  // in every row (or end there, for right-aligned cells; or share a centre).
  const groups = new Map();
  for (const el of visible) {
    const kids = [...el.children].filter((k) => visible.includes(k) && inflow(k));
    if (kids.length < 2 || !el.parentElement || typeof el.className !== "string") continue;
    const s = getComputedStyle(el);
    if (!["flex", "grid", "table-row", "inline-flex"].includes(s.display) && el.tagName !== "TR") continue;
    if (s.flexWrap === "wrap" || getComputedStyle(el.parentElement).flexWrap === "wrap") continue;
    const sig = kids.map((k) => k.tagName + "." + k.className).join("|");
    const key = el.parentElement;
    if (!groups.has(key)) groups.set(key, new Map());
    const bySig = groups.get(key);
    const k2 = el.tagName + "." + el.className.split(/\s+/)[0] + "/" + sig;
    if (!bySig.has(k2)) bySig.set(k2, []);
    bySig.get(k2).push(kids);
  }
  const textEdge = (cell) => {
    const s = getComputedStyle(cell);
    const range = document.createRange();
    range.selectNodeContents(cell);
    const rects = [...range.getClientRects()].filter((r) => r.width > 0);
    const r = rects.length ? rects[0] : cell.getBoundingClientRect();
    if (["right", "end"].includes(s.textAlign) || s.justifyContent === "flex-end") return ["right", Math.max(...rects.map((x) => x.right), r.right)];
    if (s.textAlign === "center" || s.justifyContent === "center") return ["centre", (r.left + r.right) / 2];
    return ["left", r.left];
  };
  for (const bySig of groups.values()) for (let rows of bySig.values()) {
    // Rows of a table: stacked one under another, starting at the same x.
    const rowBox = (cells) => cells[0].parentElement.getBoundingClientRect();
    const lefts = rows.map((cells) => rowBox(cells).left);
    if (Math.max(...lefts) - Math.min(...lefts) > 2) continue;
    const tops = rows.map((cells) => Math.round(rowBox(cells).top));
    if (new Set(tops).size !== tops.length) continue;
    if (rows.length < 3) continue;
    const n = rows[0].length;
    for (let i = 0; i < n; i++) {
      const edges = rows.map((cells) => textEdge(cells[i]));
      // Aligned on any one edge (left, right or centre) is a column.
      const boxes = rows.map((cells) => cells[i].getBoundingClientRect());
      const spreadOf = (vals) => Math.max(...vals) - Math.min(...vals);
      if (Math.min(spreadOf(boxes.map((b) => b.left)), spreadOf(boxes.map((b) => b.right)), spreadOf(boxes.map((b) => b.left + b.right))) <= 2) continue;
      const xs = edges.map((e) => e[1]);
      const spread = Math.max(...xs) - Math.min(...xs);
      if (spread > 2) add("column", rows[xs.indexOf(Math.max(...xs))][i], `cell ${i + 1} ${edges[0][0]} edges spread ${spread.toFixed(1)}px over ${rows.length} rows`);
    }
  }
  return out;
}"""

# Elements whose emptiness is the data: bars, dots, the map, gauges.
MEANINGFUL = ", ".join([
    ".pace", ".bar", ".fill", ".dot", ".dots", ".pip", ".seg", ".gauge", ".board", ".map", ".mapf", ".track",
    ".spark", ".meter", ".zfbg", "[class*=bar]", "[class*=dot]", "[class*=fill]", ".sw", ".swatch", ".ico",
])


def renders(fixtures: list[str], sizes: list[str]):
    """(label, size, query, tab, extra CSS, reduced motion, root to check) for every render."""
    for fixture in fixtures:
        for size in sizes:
            desk = fixture.startswith("desk-")
            for tab in ("desk",) if desk else TABS:
                yield f"{fixture}/{tab}/{size}", size, f"fixture={fixture}", tab, "", False, None
            if size in IPADS:
                for tab in ("desk",) if desk else ("field", "run"):
                    yield f"{fixture}/{tab}/{size}+inset", size, f"fixture={fixture}", tab, INSET, False, None
    field_fixtures = [fixture for fixture in fixtures if not fixture.startswith("desk-")]
    for size in sizes:
        for fixture in field_fixtures[:1] + [f for f in ("act-summary", "upgrades") if f in fixtures]:
            yield f"{fixture}/flash/{size}", size, f"fixture={fixture}&flash=1", None, "", False, "#zoneflash"
        if "act-summary" in fixtures:
            yield f"act-summary/actcard/{size}", size, "fixture=act-summary", None, "", False, "#actcard"
        if "upgrades" in fixtures:
            yield f"upgrades/field/{size}+reduced", size, "fixture=upgrades", "field", "", True, None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--chromium", default=None, help="Chromium to use (default: Playwright's own)")
    parser.add_argument("--shots", type=Path, default=None, help="save a screenshot of every render here")
    parser.add_argument("--fixture", action="append", help="only these fixtures (repeatable)")
    parser.add_argument("--size", action="append", choices=list(SIZES), help="only these sizes (repeatable)")
    parser.add_argument("--json", type=Path, default=None, help="write every fault with its renders here")
    args = parser.parse_args()
    from playwright.sync_api import sync_playwright

    fixtures = args.fixture or sorted(path.stem for path in FIXTURES.glob("*.json"))
    sizes = args.size or list(SIZES)
    faults: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    count = 0
    with tempfile.TemporaryDirectory(prefix="check-layout-") as folder:
        port = free_port()
        server, thread = start_server(Path(folder), port)
        try:
            with sync_playwright() as play:
                browser = play.chromium.launch(executable_path=args.chromium) if args.chromium else play.chromium.launch()
                contexts = {}
                for label, size, query, tab, css, reduced, root in renders(fixtures, sizes):
                    width, height, scale, touch = SIZES[size]
                    key = (size, reduced)
                    if key not in contexts:
                        contexts[key] = browser.new_context(
                            viewport={"width": width, "height": height}, device_scale_factor=scale,
                            has_touch=touch, reduced_motion="reduce" if reduced else "no-preference",
                        )
                        contexts[key].add_init_script(FREEZE)
                    page = contexts[key].new_page()
                    errors: list[str] = []
                    page.on("pageerror", lambda error, errors=errors: errors.append(f"page error: {error}"))
                    page.on("console", lambda msg, errors=errors: errors.append(f"console: {msg.text}") if msg.type == "error" else None)
                    page.on("requestfailed", lambda req, errors=errors: errors.append(f"request failed: {req.url}") if "fonts.g" not in req.url else None)
                    page.on("response", lambda res, errors=errors: errors.append(f"HTTP {res.status}: {res.url}") if res.status >= 400 else None)
                    page.goto(f"http://127.0.0.1:{port}/?{query}")
                    page.wait_for_timeout(700)
                    page.evaluate("document.fonts.ready.then(() => true)")
                    if css:
                        page.add_style_tag(content=css)
                        page.evaluate("window.dispatchEvent(new Event('resize'))")
                    if tab and page.get_attribute("#scr", "data-view") != tab:
                        page.evaluate("(tab) => document.querySelector(`.tab[data-view=${tab}]`).click()", tab)
                    if tab == "searches":
                        try:
                            page.wait_for_selector("#searches .search-loading", state="detached", timeout=15000)
                        except Exception:
                            errors.append("searches did not load")
                    page.wait_for_timeout(500 if root else 350)
                    if root and not page.is_visible(root):
                        page.close()
                        continue
                    hits = page.evaluate(CHECK, {"root": root, "touch": touch, "contrast": True, "meaningful": MEANINGFUL})
                    hits += [{"kind": "console", "where": "page", "detail": error} for error in errors]
                    for hit in hits:
                        faults[(hit["kind"], hit["where"], hit["detail"])].append(label)
                    if args.shots:
                        args.shots.mkdir(parents=True, exist_ok=True)
                        page.screenshot(path=str(args.shots / (label.replace("/", "__").replace("+", "_") + ".png")))
                    count += 1
                    page.close()
                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=10)
    # One line per fault, with where it appeared; the same element's fault at other sizes folds in.
    merged: dict[tuple[str, str], dict] = {}
    for (kind, where, detail), labels in faults.items():
        entry = merged.setdefault((kind, where), {"details": set(), "renders": set()})
        entry["details"].add(detail)
        entry["renders"].update(labels)
    failing = 0
    for (kind, where), entry in sorted(merged.items()):
        accepted = ACCEPTED.get((kind, where))
        failing += not accepted
        renders_ = sorted(entry["renders"])
        details = sorted(entry["details"])
        print(f"{'accepted ' if accepted else ''}{kind:9} {where}: {details[0]}{f' (+{len(details) - 1} more)' if len(details) > 1 else ''}"
              f"  [{len(renders_)} renders, e.g. {', '.join(renders_[:3])}]")
    if args.json:
        args.json.write_text(json.dumps([
            {"kind": k, "where": w, "accepted": ACCEPTED.get((k, w)), "details": sorted(e["details"]), "renders": sorted(e["renders"])}
            for (k, w), e in sorted(merged.items())
        ], indent=1), encoding="utf-8")
    print(f"{count} renders checked, {failing} faults ({len(merged) - failing} accepted)")
    return 1 if failing else 0


if __name__ == "__main__":
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    sys.exit(main())
