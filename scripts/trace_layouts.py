"""Redraw endgame map layouts as our own simplified vector outlines for the companion's map card.

The references are community minimap screenshots (game imagery, Grinding Gear Games; poe2wiki.net and
the pathofexile.com forum's map-layout thread). They are only read from a scratch folder and are never
committed, nor is any raster made from them. What this script writes is a coarse silhouette of the
walkable area: the outline pixels are picked out by colour, gaps in them closed, the regions they
enclose classified as floor or void, and the result smoothed, traced and simplified into a few hundred
points of SVG path in a fixed-width viewBox, in the game's isometric orientation.

Per-map tuning (crop, outline colour, gap closing, simplification) lives in trace_layouts.toml next to
this file. Run from the repository root; opencv and numpy are tools for this script only:

    uv run --no-project --with opencv-python-headless --with numpy python scripts/trace_layouts.py \\
        --images ~/.cache/map-layouts/all [--write] [--preview DIR] [--only MapAugury ...]

--write rewrites src/poe2agent/companion/content/map-layouts.yaml from the config and the traces.
--preview writes, per map, the reference with the trace drawn over it and the trace alone in the
companion's colours, plus contact-sheet.png comparing them; keep those in a scratch folder (they
contain the reference image) and never commit them.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
CONFIG = Path(__file__).with_suffix(".toml")
OUT = ROOT / "src" / "poe2agent" / "companion" / "content" / "map-layouts.yaml"
WORK = 800  # the reference is scaled so its longer side is this many pixels before tracing
WIDTH = 200  # viewBox width; the height follows the traced shape's aspect
PAD = 3  # viewBox units of margin around the shape
# Where the game draws its UI over a full-screen screenshot: buffs top left, life and flasks bottom
# left, skills and mana bottom right (fractions, as for blank).
HUD = [[0.0, 0.0, 0.16, 0.07], [0.0, 0.8, 0.22, 1.0], [0.78, 0.84, 1.0, 1.0], [0.0, 0.965, 1.0, 1.0]]

DEFAULTS = {
    "crop": [0.0, 0.0, 1.0, 1.0],  # left, top, right, bottom as fractions of the image
    "blank": [],  # [left, top, right, bottom] fractions to ignore (game UI, the player's marker)
    "hud": True,  # also ignore the game UI's usual corners (HUD below)
    "line_v": 200,  # outline pixels: value at least this
    "line_s": 60,  # and saturation at most this (0-255)
    "line_hue": None,  # or [low, high] OpenCV hue (0-180) for a tinted outline
    "close": 5,  # px at WORK scale: gaps in the outline (or the floor) this wide are closed
    # The minimap tints its floor a flat grey: where the reference shows that (clean screenshots on a
    # dark background), floor is the outline plus pixels at least floor_v bright and at most floor_s
    # saturated. None: floor is whatever the closed outline encloses (an outline over game art).
    "floor_v": None,
    "floor_s": 40,
    # With floor_v None, a region the outline encloses is still a hole (not floor) when its median
    # value is under hole_v or its median saturation over hole_s (None: never).
    "hole_v": None,
    "hole_s": None,
    # An outline drawn over game art with wide gaps (a poe2wiki overlay): floor is the outline closed
    # with a kernel as wide as the floor's own features, since the minimap draws many inner outlines.
    "solid": False,
    "min_hole": 0.004,  # holes smaller than this fraction of the shape's box are filled
    "min_island": 0.01,  # pieces smaller than this fraction of the shape's box are dropped
    "smooth": 7,  # px at WORK scale: open and close the floor with this kernel
    "epsilon": 1.6,  # simplification tolerance in viewBox units
}


def load_config(path: Path = CONFIG) -> dict[str, dict]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return {area: DEFAULTS | entry for area, entry in data.items()}


def _box(frac, w: int, h: int) -> tuple[int, int, int, int]:
    return int(frac[0] * w), int(frac[1] * h), int(frac[2] * w), int(frac[3] * h)


def prepare(image: np.ndarray, cfg: dict) -> tuple[np.ndarray, float, tuple[int, int]]:
    """The cropped reference at WORK scale, the scale used and the crop's offset in the original."""
    h, w = image.shape[:2]
    x0, y0, x1, y1 = _box(cfg["crop"], w, h)
    crop = image[y0:y1, x0:x1]
    scale = WORK / max(crop.shape[:2])
    return cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA), scale, (x0, y0)


def floor_mask(img: np.ndarray, cfg: dict) -> np.ndarray:
    """255 where the reference's walkable area is, 0 elsewhere."""
    h, w = img.shape[:2]
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    hue, sat, val = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    line = (val >= cfg["line_v"]) & (sat <= cfg["line_s"])
    if cfg["line_hue"]:
        low, high = cfg["line_hue"]
        line |= (val >= cfg["line_v"]) & (hue >= low) & (hue <= high)
    if cfg["floor_v"] is not None:
        line |= (val >= cfg["floor_v"]) & (sat <= cfg["floor_s"])
    line = line.astype(np.uint8) * 255
    for frac in cfg["blank"] + (HUD if cfg["hud"] else []):
        bx0, by0, bx1, by1 = _box(frac, w, h)
        line[by0:by1, bx0:bx1] = 0
    if cfg["floor_v"] is not None:
        line = cv2.medianBlur(line, 5)  # speckles of grey game art are not floor
    k = cfg["close"]
    if k > 1:
        line = cv2.morphologyEx(line, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    if cfg["floor_v"] is not None or cfg["solid"]:
        floor = line  # holes in the floor stay holes; trace() fills the small ones
    else:
        # Whatever the outline encloses: every region it does not cover and that does not reach the
        # image's edge.
        count, labels, stats, _ = cv2.connectedComponentsWithStats(255 - line, connectivity=4)
        edge = set(np.unique(np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]]))) - {0}
        void = np.zeros(count, dtype=bool)
        void[list(edge)] = True
        if cfg["hole_v"] is not None or cfg["hole_s"] is not None:
            for label in range(1, count):
                if void[label] or stats[label, cv2.CC_STAT_AREA] < 200:
                    continue
                inside = labels == label
                dark = cfg["hole_v"] is not None and np.median(val[inside]) < cfg["hole_v"]
                tinted = cfg["hole_s"] is not None and np.median(sat[inside]) > cfg["hole_s"]
                void[label] = dark or tinted
        floor = np.where(void[labels] & (line == 0), 0, 255).astype(np.uint8)
    # Small holes are filled before smoothing, so opening the floor cannot break one out to the edge.
    contours, hierarchy = cv2.findContours(floor, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    if contours:
        outer = [c for c, row in zip(contours, hierarchy[0]) if row[3] < 0]
        bx, by, bw, bh = cv2.boundingRect(np.concatenate(outer))
        small = [c for c, row in zip(contours, hierarchy[0]) if row[3] >= 0 and cv2.contourArea(c) < cfg["min_hole"] * bw * bh]
        cv2.drawContours(floor, small, -1, 255, cv2.FILLED)
    s = cfg["smooth"]
    if s > 1:
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (s, s))
        floor = cv2.morphologyEx(cv2.morphologyEx(floor, cv2.MORPH_CLOSE, kernel), cv2.MORPH_OPEN, kernel)
    return floor


def trace(img: np.ndarray, cfg: dict) -> dict:
    """The floor as SVG path data in a viewBox WIDTH wide, holes as further subpaths (even-odd)."""
    floor = floor_mask(img, cfg)
    contours, hierarchy = cv2.findContours(floor, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    if not contours:
        raise ValueError("nothing traced")
    outer = [i for i, row in enumerate(hierarchy[0]) if row[3] < 0]
    x, y, w, h = cv2.boundingRect(np.concatenate([contours[i] for i in outer]))
    box = float(w * h)
    keep_outer = [i for i in outer if cv2.contourArea(contours[i]) >= cfg["min_island"] * box]
    keep = []
    for i in keep_outer:
        keep.append(i)
        child = hierarchy[0][i][2]
        while child >= 0:
            if cv2.contourArea(contours[child]) >= cfg["min_hole"] * box:
                keep.append(child)
            child = hierarchy[0][child][0]
    x, y, w, h = cv2.boundingRect(np.concatenate([contours[i] for i in keep_outer]))
    unit = (WIDTH - 2 * PAD) / w  # viewBox units per WORK pixel
    height = round(h * unit + 2 * PAD)
    parts = []
    for i in keep:
        poly = cv2.approxPolyDP(contours[i], cfg["epsilon"] / unit, True).reshape(-1, 2)
        if len(poly) < 3:
            continue
        pts = [(round((px - x) * unit + PAD), round((py - y) * unit + PAD)) for px, py in poly]
        pts = [p for n, p in enumerate(pts) if p != pts[n - 1]]
        parts.append("M" + " ".join(f"{px} {py}" for px, py in pts) + "Z")
    return {"viewBox": f"0 0 {WIDTH} {height}", "path": "".join(parts), "origin": (x, y), "unit": unit}


def subpaths(path: str) -> list[np.ndarray]:
    out = []
    for chunk in re.findall(r"M([^MZ]+)Z", path):
        nums = [float(n) for n in chunk.split()]
        out.append(np.array(nums, dtype=np.float64).reshape(-1, 2))
    return out


def render(path: str, view_box: str, width: int = 600) -> np.ndarray:
    """The trace alone in the companion's map-card colours (even-odd fill, as the page draws it)."""
    _, _, vw, vh = (float(n) for n in view_box.split())
    k = width / vw
    h = int(vh * k)
    mask = np.zeros((h, width), np.uint8)
    for poly in subpaths(path):
        one = np.zeros_like(mask)
        cv2.fillPoly(one, [np.round(poly * k).astype(np.int32)], 255)
        mask ^= one
    out = np.full((h, width, 3), 0x11, np.uint8)
    out[mask > 0] = (0x26, 0x26, 0x26)
    for poly in subpaths(path):
        cv2.polylines(out, [np.round(poly * k).astype(np.int32)], True, (0x80, 0x80, 0x80), 2, cv2.LINE_AA)
    return out


def overlay(img: np.ndarray, result: dict) -> np.ndarray:
    """The reference (at WORK scale, cropped) with the trace drawn over it in orange."""
    out = img.copy()
    ox, oy = result["origin"]
    unit = result["unit"]
    for poly in subpaths(result["path"]):
        pts = np.round((poly - PAD) / unit + (ox, oy)).astype(np.int32)
        cv2.polylines(out, [pts], True, (0, 140, 255), 2, cv2.LINE_AA)
    return out


def _fit(img: np.ndarray, w: int, h: int) -> np.ndarray:
    scale = min(w / img.shape[1], h / img.shape[0])
    small = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    cell = np.full((h, w, 3), 0x11, np.uint8)
    y, x = (h - small.shape[0]) // 2, (w - small.shape[1]) // 2
    cell[y:y + small.shape[0], x:x + small.shape[1]] = small
    return cell


def contact_sheet(rows: list[tuple[str, np.ndarray, np.ndarray, np.ndarray]]) -> np.ndarray:
    cw, ch = 420, 300
    lines = []
    for name, ref, over, alone in rows:
        cells = [_fit(ref, cw, ch), _fit(over, cw, ch), _fit(alone, cw, ch)]
        line = np.hstack(cells)
        cv2.putText(line, name, (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2, cv2.LINE_AA)
        lines.append(line)
        lines.append(np.full((6, line.shape[1], 3), 60, np.uint8))
    return np.vstack(lines)


def q(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def write_yaml(config: dict[str, dict], traces: dict[str, dict], path: Path = OUT) -> None:
    """The content file, every entry crediting the reference it was redrawn from."""
    lines = [
        "# Map layouts for the companion's map card: our own simplified vector redraws of the walkable",
        "# area, traced by scripts/trace_layouts.py from community minimap screenshots and credited to them",
        "# below. The screenshots themselves are game imagery (Grinding Gear Games) and are not in this",
        "# repository. Each path is a coarse silhouette in the game's isometric view, not a pixel copy.",
        "# Layouts are as of the patch named per entry; a later patch may have changed a map.",
        "# Only maps whose layout is fixed (the same every run) are here: fixed says why, from two",
        "# independent screenshots showing the same shape, source text, or a handcrafted unique map.",
        "# references are the pages the screenshots come from (the traced one first), images the",
        "# screenshots themselves (the traced one first).",
        "",
        "layouts:",
    ]
    for area in sorted(traces):
        cfg, result = config[area], traces[area]
        lines += [
            f"  {area}:",
            f"    name: {q(cfg['name'])}",
            f"    viewBox: {q(result['viewBox'])}",
            f"    path: {q(result['path'])}",
            "    references:",
            *[f"    - {q(url)}" for url in cfg["references"]],
            "    images:",
            *[f"    - {q(url)}" for url in cfg["images"]],
            f"    fixed: {q(cfg['fixed'])}",
            f"    source: {q(cfg['source'])}",
            f"    captured: {q(cfg['captured'])}",
            f"    patch: {q(cfg['patch'])}",
        ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--images", type=Path, required=True, help="folder holding the reference screenshots")
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--only", nargs="*", default=None, help="area ids to trace (default: all)")
    parser.add_argument("--write", action="store_true", help="rewrite content/map-layouts.yaml")
    parser.add_argument("--preview", type=Path, help="scratch folder for overlays and the contact sheet")
    args = parser.parse_args(argv)
    config = load_config(args.config)
    traces, rows = {}, []
    for area, cfg in config.items():
        if args.only and area not in args.only:
            continue
        source = args.images.expanduser() / cfg["file"]
        image = cv2.imread(str(source))
        if image is None:
            print(f"{area}: no image at {source}", file=sys.stderr)
            return 1
        img, _, _ = prepare(image, cfg)
        result = trace(img, cfg)
        traces[area] = result
        points = result["path"].count(" ") // 2 + result["path"].count("M")
        print(f"{area}: {len(result['path'])} bytes, ~{points} points, viewBox {result['viewBox']}")
        if args.preview:
            rows.append((cfg["name"], img, overlay(img, result), render(result["path"], result["viewBox"])))
    if args.preview:
        args.preview.mkdir(parents=True, exist_ok=True)
        for name, _, over, alone in rows:
            stem = re.sub(r"\W+", "-", name.lower())
            cv2.imwrite(str(args.preview / f"{stem}-overlay.png"), over)
            cv2.imwrite(str(args.preview / f"{stem}-trace.png"), alone)
        cv2.imwrite(str(args.preview / "contact-sheet.png"), contact_sheet(rows))
    if args.write:
        if args.only:
            print("--write traces every map; leave out --only", file=sys.stderr)
            return 2
        write_yaml(config, traces)
    return 0


if __name__ == "__main__":
    sys.exit(main())
