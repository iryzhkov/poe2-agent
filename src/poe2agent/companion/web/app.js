// Campaign companion page: live state from the server over Server-Sent Events, timers ticking locally.
// Follow Field and Items with the game. Searches and the Run report can be opened manually.
// Open with ?fixture=NAME to draw /static/fixtures/NAME.json instead of live data; a preview file can
// also set window.__FIXTURE__ before this script loads.
"use strict";

const $ = (id) => document.getElementById(id);

let state = null; // latest live state from the server (or from a fixture)
let receivedAt = 0; // when that state arrived, for local timer ticking
let fixture = null; // set when the page draws example data instead of the server's
let override = null; // a view picked by hand; null follows the game (field or items)
let lastMode = null;
let link = ""; // "live", "down" or "" before the first connection
let runs = null; // list from /api/runs
let report = null; // report from /api/runs/{id}
let reportId = null;
let reportAct = null; // the act the Run view's split table shows (null: the act being played, else the last)
let reportAt = 0; // when the report was fetched, to refresh the active run's now and then
let lastActiveRun = null;
let timerShape = "";
let fixing = false; // "the exit was here" mode on the sketch
let pick = null; // compass point chosen in that mode, before it is confirmed
let serverState = null; // the last state the server sent, restored when a change is not saved
let saving = null; // { status: "pending" | "saved" | "failed", what } for the small save indicator
let savingTimer = null;
let draftNote = null; // note text that was not saved, offered again on the next try
let planOpen = false; // the build plan shows every gem change, opened from its "+N more" row
let itemCheck = null; // the last answer from /api/item-check, shown until closed
let checking = false; // an item check is on its way
// The layout sketch is opened by hand in place of the permanent upgrades; the choice is kept on this
// device only, and the page works the same without storage.
let mapOpen = false;
let stepsOpen = false; // the whole step list, opened from its "N more steps" row
let actOpen = false; // the act's permanent upgrades, opened from their one-line summary
try { mapOpen = localStorage.getItem("companion.mapOpen") === "1"; } catch (_) { /* no storage */ }

// ---------- helpers ----------

function esc(text) {
  return String(text ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

function clock(seconds) {
  if (seconds == null || isNaN(seconds)) return "–";
  seconds = Math.max(0, Math.floor(seconds));
  const h = Math.floor(seconds / 3600), m = Math.floor((seconds % 3600) / 60), s = seconds % 60;
  const two = (n) => String(n).padStart(2, "0");
  return h ? `${h}:${two(m)}:${two(s)}` : `${m}:${two(s)}`;
}

// Views are redrawn only when their markup changes, so a state push that changes nothing costs nothing.
const drawnHtml = {};
function setHtml(id, html) {
  if (drawnHtml[id] !== html) {
    $(id).innerHTML = html;
    drawnHtml[id] = html;
  }
}

const KIND_LABEL = { "zone-exit": "Exit", exit: "Exit", waypoint: "Waypoint", checkpoint: "Checkpoint", boss: "Boss", sideboss: "Side boss", quest: "Quest", loot: "Loot", deadend: "Dead end" };
const COMPASS_NAME = { N: "North", NE: "North-east", E: "East", SE: "South-east", S: "South", SW: "South-west", W: "West", NW: "North-west", C: "Centre" };
const SHAPE_LABEL = { open: "open area", corridor: "corridor", branching: "branching paths", ring: "ring", maze: "maze", linear: "one path", arena: "arena", multilevel: "several levels" };
const LEVEL_LABEL = { on: "on level", under: "under-levelled", over: "over-levelled" };

function compass(where) {
  let key = String(where ?? "").trim().toUpperCase();
  if (key === "CENTER" || key === "CENTRE") key = "C";
  return COMPASS_NAME[key] ? key : null;
}

function zoneName(id) {
  const zone = ((state && state.nextZones) || []).find((z) => z.id === id);
  return zone ? zone.name : "";
}

// Steps as drawn: `view` is done, current, todo or skip, and `n` numbers the steps that are real work.
// Advice to skip something (kind "skip") is never the current step and gets no number or marker.
// A step that cannot be done yet (`later`, see laterSteps) stays in the list as a todo step but is
// never the current one: the current step is the first step in route order that can be done now.
function stepsOf(st) {
  let found = false, shown = 0;
  const later = laterSteps(st);
  return (st.steps || []).map((raw, k) => {
    const step = typeof raw === "string" ? { text: raw } : { ...raw };
    const done = step.status === "done";
    if (step.kind === "skip") {
      step.view = done ? "done" : "skip";
      step.n = null;
    } else {
      step.later = !done && later.has(k);
      step.view = done ? "done" : found || step.later ? "todo" : "current";
      if (!done && !step.later) found = true;
      step.n = ++shown;
    }
    return step;
  });
}

// The steps that wait on something the route has not given yet, by their place in st.steps: the step
// through an exit that is still locked ("Enter The Matlan Waterways"), and the step that unlocks it
// (opensAfter.step: "Return later: use the Large Soul Core on the Stone Altar") while it stays locked.
// The route goes on elsewhere first, so neither is the thing to do now.
function laterSteps(st) {
  const later = new Set();
  const raw = (st.steps || []).map((s) => (typeof s === "string" ? { text: s } : s));
  const locked = ((st.exits && st.exits.items) || []).filter((item) => item.locked && !item.found);
  raw.forEach((step, k) => {
    if (!step.opensAfter || step.status === "done" || !locked.some((item) => item.zone && item.zone === step.zone)) return;
    later.add(k);
    const gate = typeof step.opensAfter === "object" && step.opensAfter.step != null ? raw.findIndex((s) => s.index === step.opensAfter.step) : -1;
    if (gate >= 0 && raw[gate].status !== "done") later.add(gate);
  });
  return later;
}

// A zone's short name, which the server sends with the split bar's zones, for places with little room.
function shortZone(id, name) {
  const zone = id ? splitsOf(state).find((z) => z.area === id) : null;
  return (zone && zone.shortName) || name || "";
}

// How the zone stands once its steps are done. `complete` is the server's word that nothing is left
// here: every step done and no side boss here that must be done still unconfirmed. `owed` lists those
// side bosses while the steps are done and the zone is not complete.
// Advice to skip something is not a step to finish, here or on the server. A server that does not
// send the field is answered from the page's own data.
function zoneEnd(st) {
  const steps = stepsOf(st);
  const work = steps.filter((s) => s.kind !== "skip");
  const allDone = work.length > 0 && work.every((s) => s.view === "done");
  if (!allDone) return { allDone, complete: false, owed: [] };
  if (st.zoneComplete === true) return { allDone, complete: true, owed: [] };
  const owed = (st.sideBosses || []).filter((b) => (b.here || b.status === "here") && b.verdict === "must" && b.status !== "done");
  const told = typeof st.zoneComplete === "boolean";
  return { allDone, complete: told ? false : !owed.length, owed };
}

// The note of the point of interest a step is about: one at the step's compass point and of its
// kind, or one the step's text names. The step has room for two lines, so it is the whole note, not
// the sketch legend's cut-down short form.
function poiHint(st, step) {
  const text = String(step.text || "").toLowerCase();
  const at = compass(step.at);
  for (const poi of (st.layout && st.layout.pois) || []) {
    if (!poi.short && !poi.note) continue;
    const label = String(poi.label || "").toLowerCase();
    if ((label && text.includes(label)) || (at && compass(poi.at) === at && poi.kind === step.kind)) return poi.note || poi.short;
  }
  return "";
}

function signed(seconds) {
  return (seconds < 0 ? "−" : "+") + clock(Math.abs(seconds));
}

// ---------- act strip ----------
// One segment of equal width per zone of the act's route, with no words in it except the current
// zone's name. Finished zones are a neutral grey with a thin racing-colour edge along the bottom
// (purple a personal best, green ahead of the baseline, yellow level with it, red behind); their times
// are in the tooltip, and the line under the strip writes out only the last finished zone's delta and
// the current one's. The current zone is framed in white and fills as it is played; zones ahead are
// dim. A small dot on a segment marks a permanent upgrade there: amber while open, red when missed.
// The baseline is one run, picked by the server: the fastest other run that finished this act. Without
// one finished zones have no colour edge.

const EVEN = 10; // seconds either side of the baseline that count as level with it (yellow)

// The colour class for a delta against the baseline: good (ahead), even (within EVEN seconds), bad.
function paceClass(delta) {
  // Within EVEN seconds is on pace: neutral when level or ahead, a dim red when slightly behind.
  // Yellow is kept for things to do in the zone.
  return delta == null ? "" : delta < -EVEN ? "good" : delta > EVEN ? "bad" : delta > 0 ? "slow" : "even";
}

// The projected finish of the act and the run under the split bar: the baseline's remaining times
// made worse by the server's factor (+20%), coloured against the baseline's own totals, with the
// projection at this run's own pace after it in small type.
function etaHtml(run, lead) {
  const p = run && run.projection;
  lead = lead || "";
  // Without a projection the line keeps its height, so what is under it does not move.
  if (!p || !p.act || !(p.act.remaining > 0)) return run ? `<div class="eta">${lead}</div>` : "";
  const part = (label, figure) => {
    if (figure.eta == null) return "";
    const delta = figure.baseline ? figure.eta - figure.baseline : null;
    const vs = delta == null ? "" : ` <small class="${paceClass(delta)}">${signed(delta)}</small>`;
    return `<span>${label} <b class="${paceClass(delta)}">${clock(figure.eta)}</b>${vs}</span>`;
  };
  const pace = [p.act.pace, p.run.pace].every((v) => v != null) ? `at your pace ${clock(p.act.pace)} · ${clock(p.run.pace)}` : "";
  const percent = Math.round((p.factor - 1) * 100);
  const note = [percent ? `${percent > 0 ? "+" : ""}${percent}% on the baseline` : "", pace, p.act.fallback.length || p.run.partial ? "some zones from sum of best" : ""].filter(Boolean).join(" · ");
  return `<div class="eta">${lead}<span class="lab">ETA</span>${part("act", p.act)}${part("run", p.run)}<em>${esc(note)}</em></div>`;
}

// The racing colour of a finished zone: a personal best beats every other run's time for it, then
// the delta against the baseline decides between good, even and bad.
function zonePace(z) {
  if (z.record != null && z.seconds < z.record) return "pb";
  return z.best != null ? paceClass(z.seconds - z.best) : "";
}

// A zone's permanent upgrades as one small glyph on its segment: the reward's icon, amber while still
// to do (here or ahead), red once missed, green once collected. With several, the one that needs
// attention shows (to do, then missed); every upgrade is in the tooltip.
function upgradeMark(ups) {
  if (!ups || !ups.length) return null;
  const status = ups.some((u) => u.status === "todo") ? "todo" : ups.some((u) => u.status === "missed") ? "missed" : "done";
  const shown = ups.find((u) => u.status === status) || ups[0];
  const words = { todo: "to do", missed: "missed", done: "collected" };
  const tip = ups.map((u) => ` · ${u.upgrade} ${words[u.status]}`).join("");
  // A zone with several upgrades shows their count in the glyph's place, in the same status colour:
  // how many in all, or left/all once some are done.
  if (ups.length > 1) {
    const left = ups.filter((u) => u.status === "todo").length;
    return { status, html: `<b class="mk mkn">${left && left < ups.length ? `${left}/${ups.length}` : ups.length}</b>`, tip };
  }
  return { status, html: `<b class="mk">${icon(shown.kind || "boon")}</b>`, tip };
}

// marks maps an area id to its upgrades (zone_upgrades: kind, upgrade, status) when the zones do not
// carry them themselves (state.actDots for the live strip; report splits carry ups per zone).
function barHtml(zones, mini, marks) {
  zones = zones || [];
  if (!zones.length) return "";
  marks = marks || {};
  let html = "";
  for (const z of zones) {
    const status = z.status === "current" ? "current" : z.status === "done" && z.seconds != null ? "done" : "todo";
    // Islands that can be played in any order and are still to do are marked as one group.
    let cls = `seg ${status}${z.anyOrder ? " anyo" : ""}`, tip = (z.name || "") + (z.anyOrder ? " · any order" : ""), inner = "";
    if (status === "done") {
      const pace = zonePace(z);
      if (pace) cls += ` p-${pace}`;
      tip += ` · ${clock(z.seconds)}`;
      if (z.best != null) tip += ` · ${signed(z.seconds - z.best)} vs baseline`;
      if (pace === "pb") tip += " · personal best";
    }
    const mark = upgradeMark(z.ups || marks[z.area]);
    if (mark) {
      cls += ` m-${mark.status}`;
      tip += mark.tip;
    }
    if (status === "current" && z.off) {
      // Off the route (placedZones): framed and named, nothing to fill.
      cls += " off";
      tip += z.trip ? " · round trip" : " · off the route";
      inner = mini ? "" : `<span class="sl"><span class="sln">${esc(z.shortName || z.name)}</span>${z.trip ? `<b class="mk">${icon("trip")}</b>` : ""}</span>`;
    } else if (status === "current") {
      if (z.best != null) cls += " timed";
      // The current zone's glyph sits after its name, so the segment is widened for both (fit).
      inner = `<i data-timer="segfill"></i>${mini ? (mark ? mark.html : "") : `<span class="sl"><span class="sln">${esc(z.shortName || z.name)}</span>${mark ? mark.html : ""}</span>`}`;
    } else if (mark) inner += mark.html;
    html += `<div class="${cls}" title="${esc(tip)}">${inner}</div>`;
  }
  return `<div class="bar${mini ? " mini" : ""}">${html}</div>`;
}

// The two deltas written out under the strip: the zone finished last, and the current zone live.
function stripNoteHtml(zones) {
  zones = zones || [];
  if (!zones.length) return "";
  let last = null;
  for (const z of zones) {
    if (z.status === "done" && z.seconds != null && z.best != null && (!last || (z.atEntry || 0) > (last.atEntry || 0))) last = z;
  }
  const prev = last ? `<span>${esc(last.shortName || last.name)} <b class="${zonePace(last)}">${signed(last.seconds - last.best)}</b></span>` : "";
  // Each delta names what it compares: the zone finished last by its name, the one being played as
  // "This zone" (the pace chip beside the zone name is the whole run's).
  const now = zones.some((z) => z.status === "current") ? `<span>This zone <b class="delta" data-timer="zonelab"></b></span>` : "";
  return prev || now ? `<span class="snote">${prev}${now}</span>` : "";
}

// The strip's zones, with a marker for where the player is when the zone is not on the act's route (a
// town, a side zone on a round trip): framed like the current zone, after the last zone played, with
// the trip glyph on a round trip, so the strip always shows where the player is.
function placedZones(st) {
  const zones = splitsOf(st);
  if (!zones.length || zones.some((z) => z.status === "current") || !st.zoneName) return zones;
  let at = 0;
  zones.forEach((z, k) => { if (z.status === "done") at = k + 1; });
  const name = String(st.zoneName).replace(/^The /, "");
  const here = { area: st.area, name: st.zoneName, shortName: name, status: "current", off: true, trip: !!st.chainLink };
  return [...zones.slice(0, at), here, ...zones.slice(at)];
}

function stripMarks(st) {
  const marks = {};
  for (const dot of (st && st.actDots) || []) if (dot.ups && dot.ups.length) marks[dot.zone] = dot.ups;
  return marks;
}

function splitsOf(st) {
  return (st && st.run && st.run.splits && st.run.splits.zones) || [];
}

// The live delta against the baseline run: the gap on entering the zone entered last, plus what
// that zone has gained or lost. While a zone is being played only time past its best is added, so the
// number holds still until the zone starts costing time.
function liveDelta(st, drift) {
  const run = st && st.run;
  if (!run) return null;
  let anchor = null;
  for (const z of splitsOf(st)) {
    if (z.atEntry != null && z.bestAtEntry != null && (!anchor || z.atEntry > anchor.atEntry)) anchor = z;
  }
  if (!anchor) return run.versusBest && run.versusBest.entryDelta != null ? run.versusBest.entryDelta : null;
  let delta = anchor.atEntry - anchor.bestAtEntry;
  if (anchor.best != null) {
    const spent = (anchor.seconds || 0) + (anchor.status === "current" ? drift : 0);
    delta += anchor.status === "current" ? Math.max(0, spent - anchor.best) : spent - anchor.best;
  }
  return delta;
}

// ---------- layout sketch ----------
// A schematic, not a map: compass points on an ellipse inside a blob. The viewBox is 640 x 560.
// It answers one question at a glance, which way to go from the entrance, so it draws places and not
// steps: everything at one compass point is one marker, named in a word or two. The place to go to
// now and the leg to it are yellow, the place after it is white, later places are small and grey and
// finished ones shrink to a dot.

const CX = 320, CY = 280, RX = 228, RY = 180, DIAG = 0.66;
const UNIT = { N: [0, -1], NE: [DIAG, -DIAG], E: [1, 0], SE: [DIAG, DIAG], S: [0, 1], SW: [-DIAG, DIAG], W: [-1, 0], NW: [-DIAG, -DIAG], C: [0, 0] };
const POI_COLOUR = { waypoint: "#4aa8ff", checkpoint: "#a8a8a8", boss: "#ff5a4f", sideboss: "#ff5a4f", quest: "#ffffff", loot: "#ffffff", deadend: "#7d7d7d" };
const n1 = (v) => Math.round(v * 10) / 10;

function ring(at, scale) {
  const [ux, uy] = UNIT[at] || UNIT.C;
  return [CX + ux * RX * scale, CY + uy * RY * scale];
}

function seeded(text) {
  let a = 2166136261;
  for (const ch of String(text)) a = Math.imul(a ^ ch.charCodeAt(0), 16777619);
  return () => {
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function closedCurve(points) {
  const n = points.length;
  let d = `M${n1(points[0][0])},${n1(points[0][1])}`;
  for (let i = 0; i < n; i++) {
    const p0 = points[(i - 1 + n) % n], p1 = points[i], p2 = points[(i + 1) % n], p3 = points[(i + 2) % n];
    d += ` C${n1(p1[0] + (p2[0] - p0[0]) / 6)},${n1(p1[1] + (p2[1] - p0[1]) / 6)} ${n1(p2[0] - (p3[0] - p1[0]) / 6)},${n1(p2[1] - (p3[1] - p1[1]) / 6)} ${n1(p2[0])},${n1(p2[1])}`;
  }
  return d + "Z";
}

function blob(seed, rx, ry, wobble) {
  const random = seeded(seed);
  const points = [];
  for (let i = 0; i < 14; i++) {
    const angle = (i / 14) * Math.PI * 2;
    const r = 0.98 + (random() - 0.5) * 2 * wobble;
    points.push([CX + Math.cos(angle) * rx * r, CY + Math.sin(angle) * ry * r]);
  }
  return closedCurve(points);
}

function ground(layout, seed, routePoints) {
  const shape = layout.shape || "open";
  const outline = `fill="#1c1c1c" stroke="#8c8c8c" stroke-width="3" stroke-linejoin="round"`;
  if ((shape === "corridor" || shape === "linear") && routePoints.length > 1) {
    const d = "M" + routePoints.map((p) => `${n1(p.x)},${n1(p.y)}`).join(" L");
    const band = `fill="none" stroke-linecap="round" stroke-linejoin="round"`;
    return `<path d="${d}" ${band} stroke="#8c8c8c" stroke-width="136"/><path d="${d}" ${band} stroke="#1c1c1c" stroke-width="130"/>`;
  }
  if (shape === "arena") {
    return `<ellipse cx="${CX}" cy="${CY}" rx="292" ry="258" ${outline}/><ellipse cx="${CX}" cy="${CY}" rx="120" ry="104" fill="none" stroke="#3a3a3a" stroke-width="3" stroke-dasharray="4 12" stroke-linecap="round"/>`;
  }
  const body = blob(seed, 296, 266, 0.05);
  let extra = "";
  if (shape === "ring") {
    extra = `<path d="${blob(seed + "hole", 112, 92, 0.08)}" fill="#101010" stroke="#8c8c8c" stroke-width="3"/>`;
  } else if (shape === "maze") {
    let lines = "";
    for (let x = 60; x < 640; x += 58) lines += `M${x},0 V560 `;
    for (let y = 48; y < 560; y += 58) lines += `M0,${y} H640 `;
    extra = `<clipPath id="gclip"><path d="${body}"/></clipPath><path d="${lines}" clip-path="url(#gclip)" fill="none" stroke="#303030" stroke-width="3"/>`;
  } else if (shape === "branching") {
    const random = seeded(seed + "stubs");
    for (let i = 0; i < 5; i++) {
      const angle = (i / 5) * Math.PI * 2 + random() * 0.9;
      const x1 = CX + Math.cos(angle) * 60, y1 = CY + Math.sin(angle) * 52;
      const x2 = CX + Math.cos(angle + 0.25) * 180, y2 = CY + Math.sin(angle + 0.25) * 158;
      extra += `<path d="M${n1(x1)},${n1(y1)} Q${n1((x1 + x2) / 2 + 18)},${n1((y1 + y2) / 2 - 14)} ${n1(x2)},${n1(y2)}" fill="none" stroke="#343434" stroke-width="5" stroke-linecap="round"/>`;
    }
  } else if (shape === "multilevel") {
    extra = `<path d="${blob(seed + "upper", 190, 160, 0.07)}" fill="#242424" stroke="#5a5a5a" stroke-width="3" stroke-dasharray="10 9"/>`;
  }
  return `<path d="${body}" ${outline}/>${extra}`;
}

// One leg of the route, from marker `a` to marker `b`, as a gently bowed line. `others` are the markers
// the leg is not about: the leg being walked now bends further, to either side, when its line or its
// arrowhead would otherwise run under one of them.
function segment(a, b, kind, others = []) {
  const dx = b.x - a.x, dy = b.y - a.y, length = Math.hypot(dx, dy);
  if (length < 96) return { html: "", points: [] };
  const ux = dx / length, uy = dy / length;
  const active = kind === "active", head = active ? 50 : 40;
  const weight = active ? 3 : 1;
  const towardCentre = (CX - (a.x + b.x) / 2) * -uy + (CY - (a.y + b.y) / 2) * ux;
  const side = towardCentre >= 0 ? 1 : -1;
  // A curve with its ends on the straight line between the markers (`bend` null), or one bowed by
  // `bend` whose ends leave and arrive along the curve, so the arrowhead points at the marker.
  const curve = (bend) => {
    let x1 = a.x + ux * 38, y1 = a.y + uy * 38, x2 = b.x - ux * head, y2 = b.y - uy * head;
    let qx, qy;
    if (bend == null) {
      const bow = Math.min(54, length * 0.15) * side;
      qx = (x1 + x2) / 2 - uy * bow;
      qy = (y1 + y2) / 2 + ux * bow;
    } else {
      qx = (a.x + b.x) / 2 - uy * bend;
      qy = (a.y + b.y) / 2 + ux * bend;
      const out = Math.hypot(qx - a.x, qy - a.y), back = Math.hypot(b.x - qx, b.y - qy);
      x1 = a.x + ((qx - a.x) / out) * 38; y1 = a.y + ((qy - a.y) / out) * 38;
      x2 = b.x - ((b.x - qx) / back) * head; y2 = b.y - ((b.y - qy) / back) * head;
    }
    // Points along the curve and its arrowhead, so that labels can keep clear of the line.
    const points = [];
    for (let i = 0; i <= 8; i++) {
      const t = i / 8, u = 1 - t;
      points.push({ cx: u * u * x1 + 2 * u * t * qx + t * t * x2, cy: u * u * y1 + 2 * u * t * qy + t * t * y2, rad: 9, weight });
    }
    if (active) {
      const tip = Math.hypot(x2 - qx, y2 - qy) || 1;
      points.push({ cx: x2 + ((x2 - qx) / tip) * 14, cy: y2 + ((y2 - qy) / tip) * 14, rad: 15, weight });
    }
    // How far the curve runs under other markers, or off the board.
    let cost = 0;
    for (const p of points) {
      if (p.cx < 20 || p.cx > 620 || p.cy < 20 || p.cy > 540) cost += 60;
      for (const o of others) cost += Math.max(0, 34 + p.rad - Math.hypot(p.cx - o.x, p.cy - o.y));
    }
    return { d: `M${n1(x1)},${n1(y1)} Q${n1(qx)},${n1(qy)} ${n1(x2)},${n1(y2)}`, points, cost };
  };
  let best = curve(null);
  if (active && best.cost > 0) {
    for (const share of [0.3, 0.45, 0.6, 0.8]) {
      for (const way of [side, -side]) {
        const tried = curve(length * share * way);
        if (tried.cost < best.cost) best = tried;
      }
      if (best.cost === 0) break;
    }
  }
  const { d, points } = best;
  const path = (look) => ({ html: `<path d="${d}" fill="none" stroke-linecap="round" ${look}/>`, points });
  if (kind === "done") return path(`stroke="#555" stroke-width="5"`);
  // Yellow is the leg being walked now; the legs after it are quiet grey dots.
  if (kind === "active") return path(`stroke="#ffd23f" stroke-width="8" marker-end="url(#ah)"`);
  return path(`stroke="#8c8c8c" stroke-width="5" stroke-dasharray="1 12"`);
}

// Whether a label's box touches something already drawn: a circle { cx, cy, rad } or a box { l, t, r, b }.
function touches(box, block) {
  if (block.rad != null) {
    const dx = Math.max(box.l - block.cx, 0, block.cx - box.r), dy = Math.max(box.t - block.cy, 0, block.cy - box.b);
    return dx * dx + dy * dy < block.rad * block.rad;
  }
  return box.l < block.r && box.r > block.l && box.t < block.b && box.b > block.t;
}

// A marker's label is one or more lines, each { text, size, colour, attrs }, set as one box. It tries
// the places around its marker in order of preference: above or below it (the side the route does not
// arrive from first), each centred or shifted to one side, then beside it.
// It takes the first place that touches nothing in `blocks` (markers, route lines, other labels), or
// the place that touches least. The label then becomes a block itself. Widths are estimated.
// `opt.gap` is how far the label keeps from the centre of what it names (a large marker by default,
// less for a small one or the glyph of a point of interest) and `opt.beside` tries the places beside
// it first.
function labelAt(item, from, lines, blocks, opt = {}) {
  lines = lines.filter((line) => line.text).map((line) => ({ ...line, text: String(line.text).toUpperCase() }));
  if (!lines.length) return "";
  const gap = opt.gap || 46;
  const width = Math.max(...lines.map((line) => line.text.length * line.size * 0.64));
  const first = lines[0].size, last = lines[lines.length - 1].size;
  // Lines are 1.12 of their size apart; a line's ink reaches .84 above its baseline and .14 below it.
  const height = lines.reduce((sum, line) => sum + line.size * 1.12, 0) - last * 0.14;
  const up = item.y - gap + last * 0.14 - height, down = item.y + gap - first * 0.1, beside = item.y - height / 2;
  const above = from && Math.abs(from.y - item.y) > 20 ? from.y > item.y : item.y <= CY;
  // Each place is [left edge, top edge, how the lines are aligned in the box].
  const places = [];
  for (const top of above ? [up, down] : [down, up]) {
    places.push([item.x - width / 2, top, "middle"], [item.x - 30, top, "start"], [item.x + 30 - width, top, "end"]);
  }
  const leftOf = [item.x - (gap - 2) - width, beside, "end"], rightOf = [item.x + gap - 2, beside, "start"];
  const inner = item.x > CX ? leftOf : rightOf, outer = item.x > CX ? rightOf : leftOf;
  if (opt.beside) places.unshift(outer, inner);
  else places.push(inner, outer);
  let best = null;
  places.forEach(([wanted, top, anchor], order) => {
    const left = Math.max(12, Math.min(wanted, 628 - width));
    const box = { l: left - 4, r: left + width + 4, t: top, b: top + height };
    let cost = order + (box.t < 6 || box.b > 554 ? 1000 : 0) + Math.abs(left - wanted) * 2;
    for (const block of blocks) if (touches(box, block)) cost += 100 * (block.weight || 1);
    if (!best || cost < best.cost) best = { cost, left, top, anchor, box };
  });
  blocks.push({ ...best.box, weight: 3 });
  const x = n1(best.anchor === "middle" ? best.left + width / 2 : best.anchor === "end" ? best.left + width : best.left);
  let html = "", y = best.top;
  for (const line of lines) {
    html += `<text class="halo" x="${x}" y="${n1(y + line.size * 0.84)}" font-size="${line.size}" fill="${line.colour}" text-anchor="${best.anchor}" letter-spacing=".04em"${line.attrs || ""}>${esc(line.text)}</text>`;
    y += line.size * 1.12;
  }
  return html;
}
// ---------- words on the sketch ----------
// The sketch names places with a word or two instead of step numbers. The route notes have no short
// form for a step, so one is made from the step's kind and text; a step that carries `short` uses that.

const WORD_MAX = 24;
const LEAD_IN = /^(?:back|later|then|once|after|when|now|optional)\b/i;
const VERB = /^(?:talk to|speak to|speak with|pick up|open|loot|pull|take|grab|collect|find|touch|tag|activate|use|read|get|enter|clear|press|light|free|rescue|search|check|destroy|break)\s+/i;
const TAIL = new Set(["next", "near", "by", "beside", "behind", "in", "into", "on", "onto", "at", "inside", "under", "over", "from", "through", "past", "and", "then", "for", "with", "without", "to", "toward", "towards", "off", "before", "after", "while", "until", "unless", "if", "when", "where", "which", "or", "but"]);

// A zone name short enough for a label, by the rule the server uses for the split bar: no leading
// "The" and no "of the ..." tail.
function briefZone(name) {
  return String(name || "").replace(/^The /, "").split(" of the ")[0];
}

// A step in a word or two: where an exit leads, a boss by name, otherwise the thing the step is about
// ("Back at the entrance, open the Memorial Gate next to the waypoint" becomes "Memorial Gate").
function stepWord(step) {
  if (step.short) return String(step.short);
  const kind = step.kind;
  if (kind === "zone-exit") {
    const name = step.zone ? briefZone(shortZone(step.zone, step.zoneName || zoneName(step.zone))) : "";
    return name ? `→ ${name}` : "Exit";
  }
  let text = String(step.text || "").trim();
  if (kind === "waypoint" || kind === "checkpoint") {
    // Named by the landmark the text puts it at ("Find the Grelwood gate and take its waypoint" reads
    // "Grelwood waypoint"): the first run of capitalised words after the opening verb.
    const place = /\s((?:[A-Z][\w']+)(?:\s(?:of|the)?\s?[A-Z][\w']+)*)/.exec(text);
    const name = place && !/^(?:Waypoint|Checkpoint)$/.test(place[1]) ? `${place[1]} ${KIND_LABEL[kind].toLowerCase()}` : "";
    return name && name.length <= WORD_MAX ? name : KIND_LABEL[kind];
  }
  if (kind === "boss" || kind === "sideboss") {
    // A boss goes by the first part of its name, when the text gives a name.
    const kill = /\b(?:kill|defeat|slay|beat)\s+(.+)/i.exec(text);
    const name = kill ? kill[1].split(/,| \(| of | and | in | at | on | for | to | when | with | before | after /)[0].trim() : "";
    return /^[A-Z]/.test(name) && name.length <= WORD_MAX ? name : KIND_LABEL[kind];
  }
  const colon = text.indexOf(": ");
  if (colon > 0 && colon < 14) text = text.slice(colon + 2);
  const clauses = text.split("; ")[0].split(", ");
  if (clauses.length > 1) text = LEAD_IN.test(clauses[0]) ? clauses.slice(1).join(", ") : clauses[0];
  else text = clauses[0];
  // The verbs go, also a pair of them ("Loot and use the ..."), and the article after them.
  let verb = false;
  for (let found = VERB.exec(text); found; found = VERB.exec(text)) {
    text = text.slice(found[0].length).replace(/^and\s+/, "");
    verb = true;
  }
  text = text.replace(/^(?:the|a|an|its)\s+/, "");
  // The thing ends where the text starts saying where it is or what follows.
  const words = text.split(/\s+/).filter(Boolean);
  let end = words.length;
  for (let k = verb ? 1 : 2; k < words.length; k++) {
    if (TAIL.has(words[k].toLowerCase()) || words[k][0] === "(") {
      end = k;
      break;
    }
  }
  let word = "", used = 0;
  for (; used < end; used++) {
    const longer = word ? `${word} ${words[used]}` : words[used];
    if (word && longer.length > WORD_MAX) break;
    word = longer;
  }
  if (used < end) word = word.replace(/(?:\s+(?:the|of|to|a|an|and|its))+$/i, "") + "…";
  return word || KIND_LABEL[kind] || "";
}

// Several words as one line, at most `budget` characters: the first ones in full, the rest as a count.
// A word that repeats an earlier one as a possessive drops it ("Lachlann", "Lachlann's ring" reads
// "Lachlann · ring").
function joinWords(words, budget) {
  const list = [];
  for (let word of words) {
    for (const earlier of list) {
      if (word.toLowerCase().startsWith(earlier.toLowerCase() + "'s ")) word = word.slice(earlier.length + 3);
    }
    if (word && !list.includes(word)) list.push(word);
  }
  let shown = list.length;
  const text = () => list.slice(0, shown).join(" · ") + (shown < list.length ? ` +${list.length - shown}` : "");
  while (shown > 1 && text().length > budget) shown--;
  return text();
}

// How a place is drawn depends on how soon it matters. The place to go to now is large and yellow, the
// place after it is white, places for later are small and grey, and a place where everything is done
// shrinks to a dot.
const MARK_R = { current: 25, next: 20, later: 11, done: 6 };

// A place's marker. Its shape is the kind of the first thing still to do there: a square with an arrow
// for a way out, a diamond for a waypoint, a circle otherwise, with a core for a boss. A dashed
// outline says the notes are unsure of the place. A tap marks the first unfinished step there done.
function placeMark(place, at) {
  const role = place.role, r = place.r;
  if (role === "done") return `<g class="mk-done" transform="${at}"><circle r="${r}"/></g>`;
  const first = place.lead.pending[0];
  const big = r >= 20;
  let shape = `<circle class="sh" r="${r}"/>`, inner = "";
  if (first.out) {
    const half = n1(r * 0.96), k = n1(r / 23);
    shape = `<rect class="sh" x="${-half}" y="${-half}" width="${2 * half}" height="${2 * half}" rx="${n1(r * 0.36)}"/>`;
    if (big) inner = `<path class="ic" transform="scale(${k})" d="M-10,0 H9 M2,-8 L10,0 L2,8"/>`;
  } else if (first.kind === "waypoint") {
    const d = n1(r * 1.3);
    shape = `<path class="sh" d="M0,${-d} L${d},0 L0,${d} L${-d},0 z"/>`;
  } else if ((first.kind === "boss" || first.kind === "sideboss") && big) {
    inner = `<circle class="core" r="${n1(r * 0.3)}"/>`;
  }
  const danger = first.kind === "boss" || first.kind === "sideboss" ? " danger" : "";
  const unsure = place.lead.pending.every((entry) => entry.low) ? " unsure" : "";
  const tap = place.lead.pending.find((entry) => entry.step && entry.tap !== false);
  const mine = place.lead.pending.some((entry) => entry.yours) ? `<circle class="mine" r="${r + 14}"/>` : "";
  return `<g class="mk mk-${role}${danger}${unsure}"${tap ? ` data-step="${tap.i}"` : ""} transform="${at}">${mine}${role === "current" ? `<circle class="pulse" r="27"/>` : ""}${shape}${inner}${tap ? `<circle class="hit" r="36"/>` : ""}</g>`;
}

// The lines of a place's label: what is still to do on this visit, then where a way out here leads,
// then, quietly, what a later visit to the same place is for. A place that is done has no label.
function placeLines(place) {
  const lead = place.lead;
  if (!lead) return [];
  const role = place.role;
  const size = role === "current" ? 22 : role === "next" ? 19 : 16;
  const colour = role === "current" ? "#ffd23f" : role === "next" ? "#ffffff" : "#a8a8a8";
  const attrs = role === "later" ? ` style="font-weight:700"` : "";
  const lines = [];
  const now = role === "current" ? lead.pending.find((entry) => entry.view === "current") : null;
  if (now) {
    // Here now: only the current step is the yellow headline; the rest of this visit is quieter.
    lines.push({ text: joinWords([now.word], 32), size, colour, attrs });
    const rest = lead.pending.filter((entry) => entry !== now);
    if (rest.length) lines.push({ text: `Then ${joinWords(rest.map((entry) => entry.word), 30)}`, size: 15, colour: "#d8d8d8", attrs: ` style="font-weight:700"` });
  } else {
    const todo = lead.pending.filter((entry) => !entry.out), ways = lead.pending.filter((entry) => entry.out);
    if (todo.length) lines.push({ text: joinWords(todo.map((entry) => entry.word), 32), size, colour, attrs });
    if (ways.length) lines.push({ text: joinWords(ways.map((entry) => entry.word), 32), size: todo.length ? size - 3 : size, colour, attrs });
  }
  // The notes are unsure of this place. Other markers say so with a dashed outline; the solid marker
  // of the place to go to now says it in words.
  if (role === "current" && lead.pending.every((entry) => entry.low)) lines.push({ text: "Maybe here", size: 15, colour: "#c9a633", attrs: ` style="font-weight:700"` });
  const later = place.stops.filter((stop) => stop !== lead && stop.view === "todo").flatMap((stop) => stop.pending);
  if (later.length) lines.push({ text: `Later: ${joinWords(later.map((entry) => entry.word), 30)}`, size: 15, colour: "#8c8c8c", attrs: ` style="font-weight:700"` });
  return lines;
}

function sketch(st) {
  const layout = st.layout;
  const steps = stepsOf(st);
  const exit = layout.exit || {};
  const exitAt = compass(exit.direction);
  const yours = exit.confidence === "yours" && !!exitAt;
  const end = zoneEnd(st);

  // The steps that have a place, in route order. Advice to skip something has none.
  const located = [];
  steps.forEach((step, i) => {
    const at = compass(step.at);
    if (!at || step.kind === "skip") return;
    located.push({ at, i, step, view: step.view, kind: step.kind, out: step.kind === "zone-exit", low: step.atConfidence === "low", word: stepWord(step) });
  });
  const exitSteps = located.filter((entry) => entry.out);
  if (exitSteps.length) {
    const last = exitSteps[exitSteps.length - 1];
    // The route ends at its last exit: that one is named as the way out, the others as side trips.
    if (last.word.startsWith("→")) last.word = `Exit ${last.word}`;
    if (yours) {
      // The player said where the exit really was: the last exit step moves there.
      last.at = exitAt;
      last.yours = true;
      last.low = false;
    }
    if (end.allDone) {
      // Every step is done: the way out is the exit step that leads to the next zone. A zone can have
      // several exits, so it is matched by where it leads; with no match it is the last exit on the
      // route. It is the place to go to now only when the zone is complete; while a side boss here
      // is still owed it is shown as what comes after.
      const nextZone = ((st.nextZones || [])[0] || {}).id;
      const way = exitSteps.find((entry) => nextZone && entry.step.zone === nextZone) || last;
      way.view = end.complete ? "current" : "todo";
      way.tap = false; // a tap here would reopen the exit step
    }
  } else if (exitAt) {
    // No step leaves the zone: the exit from the layout notes is a place of its own.
    located.push({ at: exitAt, i: Infinity, step: null, view: end.complete ? "current" : "todo", kind: "zone-exit", out: true, low: false, yours, word: exit.label ? `Exit → ${briefZone(exit.label)}` : "Exit" });
  }

  // A stop is a run of consecutive steps at the same compass point: one visit, however many steps.
  const stops = [];
  for (const entry of located) {
    const last = stops[stops.length - 1];
    if (last && last.at === entry.at) last.entries.push(entry);
    else stops.push({ at: entry.at, entries: [entry] });
  }
  for (const stop of stops) {
    stop.pending = stop.entries.filter((entry) => entry.view !== "done");
    stop.view = stop.pending.some((entry) => entry.view === "current") ? "current" : stop.pending.length ? "todo" : "done";
  }
  // `cur` is the stop to go to now. `next` is the first stop after the current step that is somewhere
  // else; when the current step has no place of its own, it is the nearest thing to a place to go to.
  const cur = stops.find((stop) => stop.view === "current") || null;
  const pivot = cur ? cur.pending.find((entry) => entry.view === "current").i : steps.findIndex((step) => step.view === "current");
  const waiting = stops.filter((stop) => stop.view === "todo" && (!cur || stop.at !== cur.at));
  const next = waiting.find((stop) => stop.pending[0].i > pivot) || (cur ? null : waiting[0]) || null;

  // A place is everything at one compass point, drawn as one marker whatever the number of steps or
  // visits. How soon it matters decides how it is drawn: see MARK_R.
  const entrance = { type: "in", at: compass(layout.entrance) || "S", r: 23 };
  const items = [entrance], byAt = {};
  for (const stop of stops) {
    let place = byAt[stop.at];
    if (!place) items.push((place = byAt[stop.at] = { type: "place", at: stop.at, stops: [] }));
    place.stops.push(stop);
  }
  const places = items.slice(1);
  for (const place of places) {
    place.lead = place.stops.includes(cur) ? cur : place.stops.includes(next) ? next : place.stops.find((stop) => stop.view === "todo") || null;
    place.role = !place.lead ? "done" : place.lead === cur ? "current" : place.lead === next ? "next" : "later";
    place.r = MARK_R[place.role];
  }
  // Where the player comes from on the way to a stop: the last finished stop before it, else the entrance.
  const cameFrom = (stop) => {
    for (let k = stops.indexOf(stop) - 1; k >= 0; k--) if (stops[k].view === "done") return byAt[stops[k].at];
    return entrance;
  };

  // Things at the same compass point sit side by side (one above the other on the east and west edges).
  const groups = {};
  for (const item of items) (groups[item.at] = groups[item.at] || []).push(item);
  for (const at of Object.keys(groups)) {
    const group = groups[at];
    const [bx, by] = ring(at, 1);
    const vertical = at === "E" || at === "W";
    const gap = 70, span = (group.length - 1) * gap;
    const low = vertical ? 96 : at === "N" || at === "S" ? 150 : 112;
    const high = vertical ? 464 : at === "N" || at === "S" ? 490 : 528;
    const start = Math.max(low, Math.min((vertical ? by : bx) - span / 2, high - span));
    group.forEach((item, k) => {
      item.x = vertical ? bx : start + k * gap;
      item.y = vertical ? start + k * gap : by;
    });
  }

  // Everything drawn is also noted in `blocks`, which the labels are placed around.
  const blocks = items.map((item) => ({ cx: item.x, cy: item.y, rad: item.r + 9, weight: 3 }));
  const clearOf = (item) => blocks.filter((b) => b.cx !== item.x || b.cy !== item.y);
  // Two legs at most: the yellow one being walked now, and a dotted one on to the place after it.
  // Finished legs and the legs of later places are not drawn; the step list has the order.
  let route = "";
  const leg = (a, b, kind) => {
    if (a === b) return;
    const drawn = segment(a, b, kind, items.filter((it) => it !== a && it !== b && it.role !== "done"));
    route += drawn.html;
    blocks.push(...drawn.points);
  };
  const here = cur ? byAt[cur.at] : null, then = next ? byAt[next.at] : null;
  // A stop with something already done at it needs no leg to it: the player is there.
  const begun = (stop) => stop.entries.some((entry) => entry.view === "done");
  if (here && !begun(cur)) leg(cameFrom(cur), here, "active");
  if (then && (here || !begun(next))) leg(here || cameFrom(next), then, "todo");

  // A point of interest that a step is about is that step's place, so it is not drawn a second time
  // somewhere else: one of a step's own kind at its compass point, or one that a step's text names, is
  // left out. The rest sit at their own compass point on an inner ring and stay there: when something
  // is in the way, the label moves and the point does not.
  // One with no compass point has no known place: it is listed in the corner instead of drawn in the middle.
  let pois = "";
  const stacked = {}, unplaced = [], points = [];
  for (const poi of layout.pois || []) {
    if (poi.kind === "exit") continue;
    const at = compass(poi.at);
    if (!at) {
      unplaced.push(poi);
      continue;
    }
    const named = String(poi.label || "").toLowerCase();
    const about = (entry) => entry.at === at && entry.step && (entry.kind === poi.kind || (named && String(entry.step.text || "").toLowerCase().includes(named)));
    if (located.some(about)) continue;
    const colour = POI_COLOUR[poi.kind] || "#a8a8a8";
    const slot = stacked[at] || 0;
    stacked[at] = slot + 1;
    const diagonal = at.length === 2;
    let [x, y] = ring(at, 0.6);
    if (at === "C" && byAt.C) y += 66;
    y += slot * (diagonal ? 30 : 52) * (y > CY + 70 ? -1 : 1);
    let glyph;
    if (poi.kind === "waypoint") glyph = `<path d="M0,-11 L11,0 L0,11 L-11,0 z" fill="${colour}"/>`;
    else if (poi.kind === "deadend") glyph = `<path d="M-7,-7 L7,7 M7,-7 L-7,7" stroke="${colour}" stroke-width="4" stroke-linecap="round"/>`;
    else if (poi.kind === "boss" || poi.kind === "sideboss") glyph = `<circle r="10" fill="${colour}"/>`;
    else glyph = `<circle r="7.5" fill="none" stroke="${colour}" stroke-width="4"/>`;
    // Its label is placed further down, after the labels of the places, which matter more.
    blocks.push({ cx: x, cy: y, rad: 15, weight: 2 });
    points.push({ x, y, text: poi.label || KIND_LABEL[poi.kind] || poi.kind || "", colour, beside: diagonal });
    pois += `<g transform="translate(${n1(x)},${n1(y)})">${glyph}</g>`;
  }

  let marks = "", labels = "";
  for (const item of items) {
    const at = `translate(${n1(item.x)},${n1(item.y)})`;
    if (item.type === "in") marks += `<g transform="${at}"><circle r="23" fill="#3ddc84" stroke="#101010" stroke-width="4"/><text y="7" text-anchor="middle" font-size="19" fill="#04200f" letter-spacing=".04em">IN</text></g>`;
    else marks += placeMark(item, at);
  }
  // Labels are placed in the order they matter, so the place to go to now gets the best spot.
  const rank = { current: 0, next: 1, later: 2, done: 3 };
  for (const place of [...places].sort((a, b) => rank[a.role] - rank[b.role])) {
    const from = place.role === "current" ? cameFrom(cur) : place.role === "next" ? here || cameFrom(next) : null;
    labels += labelAt(place, from === place ? null : from, placeLines(place), clearOf(place), { gap: place.r + 21 });
  }
  // Names of the points of interest that have a point of their own.
  const quiet = ` style="font-weight:700"`;
  for (const point of points) labels += labelAt(point, null, [{ text: point.text, size: 17, colour: point.colour, attrs: quiet }], clearOf(point), { gap: 20, beside: point.beside });
  // Up to two points of interest whose place is not known, named in the corner of the board with the
  // short note on how to find them. Without any note the row itself says that the place varies.
  const listed = unplaced.slice(0, 2);
  const noted = listed.some((poi) => poi.short);
  const also = listed.length
    ? `<div class="also">${noted ? `<i>Place varies</i>` : ""}${listed.map((poi) => `<span><b>${esc(poi.label || KIND_LABEL[poi.kind] || poi.kind || "")}</b>${esc(poi.short || (noted ? "" : "place varies"))}</span>`).join("")}</div>`
    : "";

  const defs = `<defs><marker id="ah" viewBox="0 0 12 12" refX="5" refY="6" markerWidth="3.6" markerHeight="3.6" orient="auto"><path d="M0,0 L12,6 L0,12 z" fill="#ffd23f"/></marker></defs>`;
  const drawn = `${ground(layout, st.area || st.zoneName || "zone", items)}${route}${pois}${marks}${labels}`;
  const shape = SHAPE_LABEL[layout.shape] || "";
  if (fixing) {
    // "The exit was here": nine targets over the dimmed sketch; a tap picks the nearest one.
    let targets = "";
    for (const at of Object.keys(UNIT)) {
      const [x, y] = ring(at, 1);
      const on = at === pick;
      targets += `<g transform="translate(${n1(x)},${n1(y)})"><circle r="34" fill="${on ? "#fff" : "#101010"}" stroke="#fff" stroke-width="3"${on ? "" : ` stroke-dasharray="3 8" stroke-linecap="round"`}/><text y="8" text-anchor="middle" font-size="22" fill="${on ? "#000" : "#fff"}">${at}</text></g>`;
    }
    const svg = `<svg class="fixing" viewBox="0 0 640 560" preserveAspectRatio="xMidYMid meet" role="img" aria-label="Tap where the exit was"><g opacity=".28">${defs}${drawn}</g>${targets}</svg>`;
    const ask = pick ? `Exit at ${COMPASS_NAME[pick].toLowerCase()}?` : "Tap the point nearest to where the exit was.";
    return `<div class="map"><div class="maph"><span class="lab on">Where was the exit?</span><span class="fine">saved for this zone on later runs</span></div><div class="board">${svg}</div><div class="mapf"><div class="note ask">${ask}</div>${pick ? `<button class="btn sm" data-action="fix-ok">Save</button>` : ""}<button class="tiny" data-action="fix-cancel">Cancel</button></div></div>`;
  }
  const svg = `<svg viewBox="0 0 640 560" preserveAspectRatio="xMidYMid meet" role="img" aria-label="Rough layout sketch of the zone">${defs}${drawn}</svg>`;
  const confidence = yours ? "exit placed by you" : layout.confidence ? `${layout.confidence} confidence` : "";
  // The exit rule comes first; fit() drops the parts after it that do not fit whole.
  const note = [exit.rule, confidence, layout.note].filter(Boolean).map((part, i) => `<span>${i ? " · " : ""}${esc(part)}</span>`).join("");
  const back = st.upgrades ? `<button class="tiny" data-action="map">Show upgrades</button>` : `<span class="fine">semi-random layout · not to scale</span>`;
  return `<div class="map"><div class="maph"><span class="lab">Rough layout${shape ? " · " + esc(shape) : ""}</span>${back}</div><div class="board">${svg}${also}</div><div class="mapf"><div class="note">${note}</div><button class="tiny" data-action="fix">Exit was elsewhere</button><button class="tiny" data-action="note">${st.yourNote ? "Edit note" : "Add note"}</button></div></div>`;
}
function nearestCompass(svg, event) {
  const point = svg.createSVGPoint();
  point.x = event.clientX;
  point.y = event.clientY;
  const p = point.matrixTransform(svg.getScreenCTM().inverse());
  let best = null, distance = Infinity;
  for (const at of Object.keys(UNIT)) {
    const [x, y] = ring(at, 1);
    const d = Math.hypot(p.x - x, p.y - y);
    if (d < distance) { distance = d; best = at; }
  }
  return best;
}

// ---------- field ----------

function heroHtml(st) {
  const run = st.run;
  const where = [st.act, st.areaLevel ? `zone level ${st.areaLevel}` : ""].filter(Boolean).join(" · ");
  let badge = "";
  // While the character is uncertain (back on The Riverbank) the stored level may be an earlier character's.
  if (run && run.level && !(run.identity && run.identity.status === "uncertain")) {
    // The level against the zone as an icon and a number: chevrons down and the levels short in red
    // (the one state to act on, with a short hint after it), a tick for on level, chevrons up and the
    // levels over in grey. The badge's title says it in words.
    // Under the zone's level the chip is always the red "−N", whatever its size, so one deficit never
    // shows as a plain grey level beside the band that explains it.
    const severity = st.verdict ? st.verdict.severity : null;
    // A brief visit ahead of the route is not under level: the chip stays plain.
    const visiting = !!(st.verdict && st.verdict.visiting);
    const raw = visiting ? "plain" : (run.levelGap || 0) > 0 || severity === "mild" || run.levelState === "under" ? "under" : run.levelState;
    // Over the zone's level is nothing to do: the same green tick and level as on level, never "+34".
    const state = raw === "over" ? "on" : raw;
    const gap = Math.abs(run.levelGap || 0);
    const kind = state === "under" ? "under" : state === "over" ? "over" : state === "on" ? "onlevel" : "";
    const words = state === "under" ? `−${gap}` : state === "over" ? `+${gap}` : String(run.level);
    const title = `You ${run.level}${LEVEL_LABEL[raw] ? " · " + LEVEL_LABEL[raw] : ""}`;
    badge = `<span class="lvl ${esc(state || "")}" data-news="level" title="${esc(title)}">${kind ? icon(kind) : ""}<b>${esc(words)}</b></span>`;
  }
  // Guides call this zone a good place to gain levels; when under-levelled it is the thing to do here.
  // The tag keeps its place when the zone has none (hidden, not removed), so the badges never move;
  // the hints come last, after both.
  // The XP tag says the zone is good for levelling; what to do about it is the verdict's (the band).
  const xp = st.levelling;
  badge += `<span class="xp${xp ? "" : " off"}"${xp ? ` title="Good for levelling: ${esc(xp.reason || "")}"` : ` aria-hidden="true"`}>${icon("xp")}<b>XP</b></span>`;
  badge += pointsChipHtml(run);
  badge += trialChipHtml(st);
  // The zone, its clocks small and grey, and one pace verdict beside the zone name.
  const away = !!st.afk || st.zoneAfkSeconds >= 1 || !!(run && run.afkSeconds >= 1);
  const stat = (label, timer, afk) => `<div class="stat"><div class="lab">${label}</div><div class="big" data-timer="${timer}">–</div>${away ? `<div class="aux">${afk ? `<span data-timer="${afk}"></span>` : ""}</div>` : ""}</div>`;
  let stats = "";
  if (st.zoneSeconds != null) stats += stat("Zone", "zone", "zoneafk");
  if (run) stats += stat("Act", "act", "actafk") + stat("Run", "run", "runafk");
  const versus = run && run.baselineClass ? `against the best ${run.baselineMatch === "same-class" ? "" : "run of any class · "}${run.baselineClass} run` : "against the best run";
  // Ahead or behind is a filled chip (a full-width strip on a phone); without a baseline it is a few
  // words in small grey type, not a pill.
  const chip = run ? `<span class="pchip none" data-timer="pacechip" title="${esc(versus)}">–</span>` : "";
  const note = stripNoteHtml(splitsOf(st));
  const bar = barHtml(placedZones(st), false, stripMarks(st)) + (run ? `<div class="eta">${note}</div>` : "");
  return `<header class="hero${bar ? " split" : ""}"><div class="zb"><div class="labrow"><span class="lab">${esc(where)}</span>${badge}</div><div class="zrow"><div class="zone" data-news="zone" data-fit="4.4,3">${esc(st.zoneName || "Waiting for the game…")}</div>${chip}</div></div>${stats}</header>${bar}`;
}

// Unspent passive points beside the level chip, in words ("14 unspent", "2 weapon set"), amber: points
// waiting to be spent are a thing to do. A tap opens the build plan in Items.
function pointsChipHtml(run) {
  const points = run && run.passivePoints ? run.passivePoints.unspent : 0;
  const sets = (run && run.passivePoints && run.passivePoints.weaponSet && run.passivePoints.weaponSet.unspent) || 0;
  if (!(points > 0 || sets > 0)) return "";
  const words = [points > 0 ? `${points} unspent` : "", sets > 0 ? `${sets} weapon set` : ""].filter(Boolean).join(" · ");
  return `<button class="ptchip todo" data-action="plan" title="${esc(`${points} unspent passive points${sets ? ` · ${sets} weapon set points` : ""}`)}">${esc(words)}</button>`;
}

// The next trial while there is nothing to do about it in this zone: a small chip in the header row.
// Grey while its level is not reached ("Trial 22"), amber once it is ("Trial 22 · needs Barya": the
// key is the thing still to get), red when the build check says wait. At the trial, or where its key
// drops, it is the large strip under the tiles instead (trialHtml).
function trialChipHtml(st) {
  const trial = st.nextTrial;
  if (!trial || trialActionable(trial)) return "";
  const danger = trial.check && trial.check.verdict === "danger";
  const at = Math.max(trial.areaLevel, trial.planLevel || 0);
  const title = `${trial.name} · area ${trial.areaLevel}${trial.key ? ` · needs a ${trial.key}` : ""}`;
  const key = String(trial.key || "").split(" ").pop();
  const ready = !danger && trial.ready;
  const words = danger ? `Trial: wait${trial.planLevel ? ` to ${trial.planLevel}` : ""}`
    : ready ? `Trial ${at} · ${key && trial.keyHeld !== true ? `needs ${key}` : "ready"}` : `Trial ${at}`;
  // A short form for a narrow header (fit): the crown and what is still needed ("needs Barya"; the
  // bare key name alone did not say it was a thing to get).
  const brief = danger ? "wait" : ready && key && trial.keyHeld !== true ? `needs ${key}` : String(at);
  return `<span class="trchip${danger ? " bad" : ready ? " todo" : ""}" title="${esc(title)}">${icon("ascendancy")}<b class="trl">${esc(words)}</b><b class="trs">${esc(brief)}</b></span>`;
}

// The trial is something to do in this zone only at the trial itself or where its key drops.
function trialActionable(trial) {
  return !!(trial && (trial.now || trial.keyHere));
}

// The pace verdict in words, for the chip beside the zone name and the Run view's lead line.
function paceWords(delta) {
  if (delta == null) return "No baseline";
  const pace = paceClass(delta);
  return pace === "good" ? `${clock(-delta)} ahead` : pace === "bad" ? `${clock(delta)} behind` : "On pace";
}

function stepsHtml(st) {
  const steps = stepsOf(st);
  const work = steps.filter((s) => s.kind !== "skip");
  const done = work.filter((s) => s.view === "done").length;
  const end = zoneEnd(st);
  const head = !work.length ? "In this zone" : end.owed.length ? `Steps done · side boss${end.owed.length > 1 ? "es" : ""} left` : `Do this here · ${done} of ${work.length} done`;
  let html = `<div class="lab">${head}</div>`;
  if (st.objective) html += `<div class="obj">${esc(st.objective)}</div>`;
  if (st.yourNote) html += `<div class="mine" data-action="note"><b>Your note</b><span>${esc(st.yourNote)}</span></div>`;
  // A zone the notes do not know says so once, in the line where the tiles would be.
  if (unknownZone(st) && !st.yourNote) return "";
  if (!steps.length && !st.objective) html += `<div class="empty">No route notes for this zone yet.</div>`;
  // Under the glance strip the list is cut to the current step and a row that opens the rest.
  const short = !!st.upgrades && !stepsOpen;
  const others = work.filter((s) => s.view !== "done" && s.view !== "current").length;
  if (steps.length) {
    html += `<ol class="steps">`;
    // Where the list says a step is: the exit the player moved by hand counts for the last exit step,
    // as on the sketch.
    const exit = (st.layout && st.layout.exit) || {};
    const movedExit = exit.confidence === "yours" ? compass(exit.direction) : null;
    const lastExit = movedExit ? steps.reduce((found, step, k) => (step.kind === "zone-exit" && compass(step.at) ? k : found), -1) : -1;
    const stepAt = (step) => (steps.indexOf(step) === lastExit ? movedExit : compass(step.at));
    const placeOf = (step) => (step.kind === "skip" ? null : stepAt(step));
    // The step the zone card describes carries the card's reward as an amber badge; every other step
    // with a reward says it in the same words as the cards (stepReward).
    const hero = heroStep(st);
    const row = (step, i, grouped, peek) => {
      const at = stepAt(step);
      const status = step.view + (peek ? " peek" : "");
      const skip = step.kind === "skip";
      const leadsTo = step.zone ? zoneName(step.zone) : "";
      // What a side objective leaves you with, shown where the work is ("+10% Cold Resistance"); on
      // the step the card above is about, as the card's amber badge.
      const carded = !!hero && hero.at === i && !!hero.words;
      const words = carded ? hero.words : stepReward(st, step);
      const reward = words ? `<div class="rw${carded ? " up" : ""}">${esc(words)}</div>` : "";
      // The compass point leads the step's words as a chip at their size (the current step's too), so
      // the way to go reads with the step instead of in small grey type at the row's far end.
      const dir = !grouped && !skip ? at || "" : "";
      const tag = grouped ? "" : skip ? "skip" : "";
      const meta = [step.later ? "later" : "", dir ? "" : at ? COMPASS_NAME[at] : "", KIND_LABEL[step.kind] || "", leadsTo ? "to " + leadsTo : ""].filter(Boolean).join(" · ");
      // The current step also says how to find the place it is about, when the layout notes know.
      const hint = status === "current" ? poiHint(st, step) : "";
      // A step that waits on a locked exit says so, quietly: it is not the thing to do now.
      return `<li class="step ${status}${skip ? " skipped" : ""}${step.later ? " waits" : ""}" data-step="${i}"${step.kind ? ` data-kind="${esc(step.kind)}"` : ""}><span class="num">${step.n ?? "×"}</span><div class="tx"><div class="st">${dir ? `<span class="dir" title="${esc(COMPASS_NAME[dir])}">${dir}</span>` : ""}${esc(step.text)}</div>${reward}${meta ? `<div class="meta">${esc(meta)}</div>` : ""}${hint ? `<div class="hint">${esc(hint)}</div>` : ""}</div>${tag ? `<span class="at">${tag}</span>` : ""}</li>`;
    };
    // The steps after it follow at a lower weight, as many as the column has room for (fit() cuts the
    // rest and the row under the list counts them), so free height shows what comes next.
    let peeks = 0;
    // The full list starts with a line that stands for the steps done once fit() folds them away.
    if (!short) html += `<li class="donel" hidden></li>`;
    if (short) {
      const k = steps.findIndex((s) => s.view === "current");
      if (k >= 0) html += row(steps[k], k, false);
      for (let i = k + 1; k >= 0 && i < steps.length; i++) {
        if (steps[i].view !== "todo") continue;
        html += row(steps[i], i, false, true);
        peeks++;
      }
    }
    // Steps that follow each other at the same compass point are one visit: they share a bracket and
    // one compass tag instead of repeating it on every row. Each row is still its own step to tap.
    for (let i = 0; !short && i < steps.length; ) {
      const at = placeOf(steps[i]);
      let j = i + 1;
      while (at && j < steps.length && placeOf(steps[j]) === at) j++;
      if (j - i > 1) {
        const run = steps.slice(i, j);
        const state = run.some((step) => step.view === "current") ? " now" : run.every((step) => step.view === "done") ? " done" : "";
        html += `<li class="grp${state}"><ol>${run.map((step, k) => row(step, i + k, true)).join("")}</ol><span class="gat">${at}</span></li>`;
      } else html += row(steps[i], i, false);
      i = j;
    }
    // The zone is complete: the row the eye is used to finding now says where to go. While a side
    // boss here is still owed there is no such row, and the side boss box below is the thing to do.
    if (end.complete) {
      const next = (st.nextZones || [])[0];
      html += `<li class="step current go"><span class="num">→</span><div class="tx"><div class="st">${esc(next ? "Go to " + next.name : "All done here")}</div><div class="meta">All steps done</div></div></li>`;
    } else if (end.allDone && !end.owed.length) {
      // Not complete, and the page cannot tell why: it says so and sends the player nowhere.
      html += `<li class="step current go"><span class="num">✓</span><div class="tx"><div class="st">All steps done</div><div class="meta">Zone not finished yet</div></div></li>`;
    }
    // Filled in by fit() when the list is cut short: how many steps are not shown.
    html += `<li class="more" hidden></li></ol>`;
    if (st.upgrades && (others || stepsOpen)) {
      // Its count is set by fit(), which knows how many of the following steps found room.
      const rest = others - peeks;
      html += `<button class="tiny stepx" data-action="steps" data-rest="${rest}" data-done="${done}"${!stepsOpen && !rest && !done ? " hidden" : ""}>${stepsOpen ? "Show the current step only" : restWords(rest, done)}</button>`;
    }
  }
  return html;
}

// The row that opens the whole step list: the steps not shown, then the ones done.
function restWords(rest, done) {
  return rest ? `${plural(rest, "more step")}${done ? ` · ${done} done` : ""}` : `${done} done · show all`;
}

// ---------- glance ----------
// The top of the zone view answers one question while running: is there anything to do here besides
// the main quest? Permanent upgrades in this zone are large tiles with their icon, other side
// objectives worth doing small ones; with none it says so quietly. Under it, the ways out of the zone
// and which are found, so nothing needs a trip back.

const ICON_PATHS = {
  passives: `<circle cx="12" cy="12" r="3.2"/><circle cx="12" cy="12" r="7.5"/><path d="M12 1.5v3M12 19.5v3M1.5 12h3M19.5 12h3"/>`,
  weapon: `<path d="M4 4l12 12M20 4L8 16M14 18l4-4M6 14l4 4M3 21l3-3M21 21l-3-3"/>`,
  ascendancy: `<path d="M3 19h18M4.5 19L3 7.5l5 4 4-7 4 7 5-4L19.5 19"/>`,
  spirit: `<path d="M12 2.5l2.2 7.3 7.3 2.2-7.3 2.2L12 21.5l-2.2-7.3L2.5 12l7.3-2.2z"/>`,
  fire: `<path d="M12 2.5c3.5 4 6.5 6.6 6.5 11a6.5 6.5 0 0 1-13 0c0-3 1.8-4.6 3-6.5.8 2 1.6 3 3 3.2-.4-3.2.2-5.4.5-7.7z"/>`,
  // A six-armed snowflake: three lines through the centre at 0, 60 and 120 degrees, each arm with a
  // V-shaped branch at 60% of its length opening outwards.
  cold: `<path d="M12 2.5v19M20.23 7.25L3.77 16.75M20.23 16.75L3.77 7.25M9.62 4.44L12 6.1l2.38-1.66M17.36 6.16l-.25 2.89 2.63 1.23M19.74 13.72l-2.63 1.23.25 2.89M14.38 19.56L12 17.9l-2.38 1.66M6.64 17.84l.25-2.89-2.63-1.23M4.26 10.28l2.63-1.23-.25-2.89"/>`,
  lightning: `<path d="M13.5 2L4.5 13.5h6.5L10 22l9.5-12H13z"/>`,
  life: `<path d="M12 20.5s-8-4.8-8-10.8A4.4 4.4 0 0 1 12 7a4.4 4.4 0 0 1 8 2.7c0 6-8 10.8-8 10.8z"/>`,
  mana: `<path d="M12 2.5s6.5 7.6 6.5 12a6.5 6.5 0 0 1-13 0c0-4.4 6.5-12 6.5-12z"/>`,
  flask: `<path d="M9 2.5h6M10 2.5v6.5l-5.2 9.3A2 2 0 0 0 6.5 21h11a2 2 0 0 0 1.7-2.7L14 9V2.5M7 15h10"/>`,
  charm: `<path d="M6.5 2.5L12 9l5.5-6.5"/><circle cx="12" cy="15.5" r="5.5"/><circle cx="12" cy="15.5" r="1.6"/>`,
  defences: `<path d="M12 2.5l8 3v6.2c0 5-3.6 8.5-8 9.8-4.4-1.3-8-4.8-8-9.8V5.5z"/>`,
  boon: `<path d="M12 2.5l8.2 4.7v9.6L12 21.5l-8.2-4.7V7.2z"/><circle cx="12" cy="12" r="2.6"/>`,
  gem: `<path d="M6.5 3.5h11l3.5 5.5L12 21 3 9z"/><path d="M3 9h18M9.5 3.5L8 9l4 12 4-12-1.5-5.5"/>`,
  xp: `<circle cx="7" cy="8" r="3"/><circle cx="17" cy="8" r="3"/><circle cx="12" cy="16.5" r="3"/><path d="M3 21h18"/>`,
  exit: `<path d="M5 21V4.5L14 3v18M14 5h5v16M2.5 21h19"/><circle cx="11" cy="12.5" r=".9"/>`,
  under: `<path d="M6 6.5l6 6 6-6M6 12.5l6 6 6-6"/>`,
  over: `<path d="M6 17.5l6-6 6 6M6 11.5l6-6 6 6"/>`,
  onlevel: `<path d="M4.5 12.5l5 5L19.5 7"/>`,
  // Keep moving: two chevrons pointing on. Stay and farm: a loop.
  push: `<path d="M5 6l6 6-6 6M12 6l6 6-6 6"/>`,
  farm: `<path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3"/><path d="M19.8 3.5v4h-4"/>`,
  speaker: `<path d="M4 9.5h3.5L12 5.5v13l-4.5-4H4z"/><path d="M15.5 9a4 4 0 0 1 0 6M18 6.5a7.5 7.5 0 0 1 0 11"/>`,
  muted: `<path d="M4 9.5h3.5L12 5.5v13l-4.5-4H4z"/><path d="M16 9.5l5 5M21 9.5l-5 5"/>`,
  lock: `<rect x="5" y="10.5" width="14" height="10" rx="1.5"/><path d="M8 10.5V7.5a4 4 0 0 1 8 0v3"/>`,
  // A key: an item that only drops from monsters (kill until the Chapel Key drops).
  drop: `<circle cx="7.5" cy="16" r="4.5"/><path d="M10.7 12.8L20.5 3M17 6.5l2.5 2.5M14.5 9l2 2"/>`,
  // Two arrows, there and back: a round trip between a zone and town.
  trip: `<path d="M3.5 8.5h15l-4-4M20.5 15.5h-15l4 4"/>`,
  // A question mark: a zone or reward the notes do not know yet.
  unknown: `<path d="M8.5 8.5a3.5 3.5 0 1 1 5.2 3c-1.2.7-1.7 1.4-1.7 2.8v.7"/><circle cx="12" cy="19" r=".9"/>`,
};

// A small line drawing for a kind of reward, in its colour (set by the .ico-KIND class).
function icon(kind) {
  const paths = ICON_PATHS[kind] || ICON_PATHS.boon;
  return `<svg class="ico ico-${esc(ICON_PATHS[kind] ? kind : "boon")}" viewBox="0 0 24 24" aria-hidden="true">${paths}</svg>`;
}

// ---------- the hero and the act dots ----------
// The one signal shown huge (the server picks it: views.hero_signal) and a row of dots, one per zone of
// the act: filled done, ringed current, hollow ahead; amber marks an upgrade still open there, red one
// passed by. Both read without words from across the room.

let detailsOpen = false; // phone: steps and notes shown under the glance

// The twin tiles: this zone (its permanent upgrade, or push on) and its exits (the number still to
// find), always both, the same size and the same type scale, so neither outweighs the other. A red
// band above them says by how much the character is under the zone's level, only while it is, and
// carries the levelling advice from the route ahead (views.level_ahead) when there is any. In the
// last good levelling zone before a stretch that would leave the character under level, the band
// is yellow even when on level now: farming here is the thing to do.
function twinHtml(st, line = "") {
  const verdict = st.verdict || {};
  const level = verdict.level;
  let band = "";
  const visit = verdict.visiting;
  if (visit) {
    // A brief hop to a later island (a shop, a waypoint): calm grey, and the island to go back to.
    const back = visit.next ? `next: ${String(visit.next.zoneName).replace(/^The /, "")} (${visit.next.areaLevel})` : "";
    band = `<section class="uband visit" data-news="level" title="${esc(`${visit.zoneName} is level ${visit.areaLevel}; ${back}`)}">${icon("exit")}<div class="ubx"><b>Visiting ahead</b><span>${esc([`${visit.zoneName} · level ${visit.areaLevel}`, back].filter(Boolean).join(" · "))}</span></div></section>`;
  } else if (verdict.band && level) {
    // The verdict is the largest text ("Farm at Keth"), the deficit second, and a gauge from the
    // character's level to the level to reach, so recovery shows. Three or four levels short is a
    // dark band, five or more a filled one; farming advice while on level is amber.
    const short = level.gap > 0;
    // Advice for a later zone ("farm at Keth in 2 zones") is not this zone's action: it leads with what
    // to do here (push on) in the quieter outline band; the filled band is only for farming here.
    const later = level.kind === "farm-at";
    const tone = !short ? "farm" : later ? "warn" : level.severity === "severe" ? "severe" : "warn";
    // The level to reach says it is the zone's level when it is (push on to it), so it never reads as
    // a third answer beside the act boss's target level; a level to farm to is in the headline already.
    const goal = level.target === st.areaLevel ? " zone" : "";
    const gauge = level.level && level.target && level.target > level.level
      ? `<span class="gauge"><b>${esc(level.level)}</b><s>→</s><i><em style="width:${Math.max(6, Math.min(100, 100 - (level.target - level.level) * 10))}%"></em></i><b>${esc(level.target)}${goal ? `<small>${goal}</small>` : ""}</b></span>`
      : "";
    // The deficit is against the zone's level, the gauge against the level to farm to: each says which,
    // so "−5 vs zone" and "18 → 20" never read as two answers to one question.
    const deficit = short ? `−${level.gap} vs zone` : "";
    const say = later ? "Push on" : level.kind === "farm-here" && level.target && level.level && level.target > level.level ? `Farm to ${level.target}` : level.words;
    // "Farm at Keth in 2 zones": the later zone's advice in the line under "Push on".
    const detail = later ? [level.words, level.detail].filter(Boolean).join(" ") : level.detail;
    // The colour says how far under level (red) or that farming is the thing to do here (amber); the
    // icon says which advice it is, so "Push on" (keep moving, a forward arrow) never reads as "Farm
    // here" (stay, a loop) at the same colour.
    const action = level.kind === "push" || later ? "push" : "farm";
    band = `<section class="uband ${tone} a-${action}" data-news="level" title="${esc([say, detail, deficit].filter(Boolean).join(" · "))}">${icon(action)}<div class="ubx"><b>${esc(say)}</b><span>${esc((later ? [detail, deficit] : [deficit, detail]).filter(Boolean).join(" · "))}</span></div>${gauge}</section>`;
  }
  // A zone the notes do not know, with nothing here to do: one grey line says so, once, and the room
  // goes to the act's upgrades (fieldHtml).
  if (unknownZone(st)) {
    return `<div class="twin unk${band ? " banded" : ""}${line ? " lined" : ""}">${band}${line}<section class="unkline" data-news="here">${icon("unknown")}<b>Zone guide unavailable</b><span>upgrades and exits unknown${st.areaLevel ? ` · level ${esc(st.areaLevel)}` : ""}</span></section></div>`;
  }
  // A zone with no exits recorded gives the upgrade tile the whole width and says so in one line.
  const noExits = !st.noNotes && !(st.exits && st.exits.items && st.exits.items.length);
  // Nothing to collect here: the exits take the whole width and the upgrade side is one grey line.
  const noUp = noUpgradeLine(st);
  return `<div class="twin${band ? " banded" : ""}${noExits ? " noexit" : ""}${noUp ? " noup" : ""}${line ? " lined" : ""}">${band}${line}${zoneTileHtml(st)}${exitTileHtml(st)}</div>`;
}

// A zone without notes and with nothing known to do in it: no upgrade here, no item to drop, no trip.
function unknownZone(st) {
  const here = ((st.upgrades && st.upgrades.items) || []).some((item) => item.here);
  return !!st.noNotes && !here && !(st.drop && !st.drop.optional) && !st.chainLink && !(st.campaign && st.campaign.show)
    && !(st.steps || []).length && !st.objective;
}

// An upgrade's words as a large figure and its unit: "+2 passives" is "+2" over "passives".
function upgradeParts(words) {
  const match = /^([+−-]?\d+%?)\s+(.+)$/.exec(String(words || ""));
  return match ? { big: match[1], unit: match[2], short: false } : { big: String(words || ""), unit: "", short: true };
}

// An upgrade's reward as one line. Quest passive points come with as many weapon set points (content
// quest_points), so "+2 passives" is said as "+2 passives · +2 weapon set".
function rewardLine(item) {
  const words = String(item.upgrade || "");
  const parts = upgradeParts(words);
  return item.kind === "passives" && !parts.short ? `${words} · ${parts.big} weapon set` : words;
}

// Where an exit is, when the notes know: the compass point of the route's step that takes it (or the
// one the player moved it to), and the notes' words on how to find it ("farthest edge of the building
// section"). Null when nothing says.
function exitWhere(st, item) {
  const layoutExit = (st.layout && st.layout.exit) || {};
  const step = stepsOf(st).find((s) => s.kind === "zone-exit" && s.zone && s.zone === item.zone && compass(s.at));
  const only = ((st.exits && st.exits.items) || []).filter((x) => !x.optional).length === 1;
  let at = step ? compass(step.at) : null;
  if (layoutExit.confidence === "yours" || (!at && only)) at = compass(layoutExit.direction) || at;
  if (!at) return null;
  const name = String(item.name || "").replace(/^The /, "").toLowerCase();
  const poi = ((st.layout && st.layout.pois) || []).find((p) => (p.kind === "exit" || p.kind === "zone-exit") && String(p.label || "").replace(/^The /, "").toLowerCase() === name);
  const rule = compass(layoutExit.direction) === at && layoutExit.rule ? layoutExit.rule : "";
  const note = rule || (poi && (poi.note || poi.short)) || "";
  return { at, note: String(note).replace(/…$/, "") };
}

// The left tile answers one question: is there a permanent upgrade here? Still to do: a solid amber
// fill with black type and the reward's own glyph (the same as on the strip), its figure as large as
// the tile allows. Collected: a quiet green tick. None: dim, with where the next one is.
function zoneTileHtml(st) {
  const ups = ((st.upgrades && st.upgrades.items) || []).filter((item) => item.here);
  const open = ups.filter((item) => item.status !== "done");
  // An item that only drops from monsters comes first: the player keeps killing instead of running
  // past. A tap marks it found.
  // It uses the upgrade card's template: what it is for as the reward line ("+1 charm slot"), the
  // route's own step as the action in sentence case ("Kill snakes until the Kabala Clan Relic drops").
  const drop = st.drop && !st.drop.optional ? st.drop : null;
  if (drop) {
    const at = (st.steps || []).findIndex((step) => step && step.drop && step.status !== "done");
    const step = at >= 0 ? stepsOf(st)[at] : null;
    const reward = dropReward(st, drop, step);
    const say = step && step.text ? sequenceWords(st, step) : `Kill until the ${drop.item} drops`;
    const seq = !!step && say !== String(step.text);
    const why = [reward.place ? `${drop.item} for ${reward.place}` : drop.item, say.toLowerCase().includes(String(drop.from || "").split(" ")[0].toLowerCase()) ? "" : drop.from].filter(Boolean).join(" · ");
    return `<section class="tile tzone todo doing drop${seq ? " seq" : ""}" data-news="here"${at >= 0 ? ` data-step="${at}"` : ""} title="${esc(drop.long)}">${icon("drop")}<div class="tbx"><strong class="rwd">${esc(reward.line || "Item to find")}</strong><b class="say">${esc(say)}</b><span>${esc(why)}<em class="hint"> · tap when found</em></span></div></section>`;
  }
  // A round trip with a link due here, or a return to make right after one.
  const link = st.chainLink;
  // The return comes after what is left to do here: the zone's current step leads, the trip back
  // follows under it.
  const doing = link && link.when !== "now" ? stepsOf(st).find((s) => s.view === "current") : null;
  if (doing) {
    const back = String(link.words).replace(/^Then: /, "");
    return `<section class="tile tzone todo wordy trip then" data-news="here" title="${esc(link.words)}">${icon("trip")}<div class="tbx"><strong>Now</strong><b class="say">${esc(doing.text)}</b><span class="thn">Then ${esc(back.charAt(0).toLowerCase() + back.slice(1))}</span><span>${esc(link.quest)} · step ${link.index} of ${link.total}</span></div></section>`;
  }
  if (link) {
    const head = link.when === "now" ? (st.mode === "items" ? "Before you leave" : "Now") : "Then";
    const words = link.when === "now" ? link.do : String(link.words).replace(/^Then: /, "");
    return `<section class="tile tzone todo wordy trip" data-news="here" data-chain="${esc(link.chain)}" data-link="${link.when === "now" ? link.link : ""}" title="${esc(link.words)}">${icon("trip")}<div class="tbx"><strong>${esc(head)}</strong><b class="say">${esc(words)}</b><span>${esc(link.quest)} · step ${link.index} of ${link.total}${link.when === "now" ? `<em class="hint"> · tap when done</em>` : ""}</span></div></section>`;
  }
  // The known campaign is done: a calm card, never a hunt for a next zone.
  const camp = st.campaign && st.campaign.show ? st.campaign : null;
  if (camp && !open.length) {
    return `<section class="tile tzone clear campaign" data-news="here">${icon("onlevel")}<div class="tbx"><strong>${esc(camp.acts)}</strong><b class="say">Known campaign done</b><span>${esc(camp.later)}</span></div></section>`;
  }
  if (st.noNotes && !ups.length) {
    return `<section class="tile tzone none unknown" data-news="here">${icon("unknown")}<div class="tbx"><b class="say">No notes</b><span>for this zone yet${st.areaLevel ? ` · level ${st.areaLevel}` : ""}</span></div></section>`;
  }
  // Several upgrades in this zone (the Halls of the Dead's three totem tests and Yama): how many are
  // left as the figure, and a row of their glyphs, one per upgrade, each tapped on its own.
  if (open.length && ups.length > 1) {
    const all = open.length === ups.length;
    const chips = ups.map((item) => {
      const status = item.status === "done" ? "done" : item.status === "missed" ? "missed" : "todo";
      const words = `${item.upgrade} · ${shortBoss(item.name)}${status === "done" ? " · collected, tap to undo" : " · tap when done"}`;
      return `<button class="uchip ${status}" data-boss="${esc(item.name)}" data-to="${status === "done" ? "open" : "confirmed"}" title="${esc(words)}" aria-label="${esc(words)}">${icon(item.kind || "boon")}</button>`;
    }).join("");
    const picked = ups.filter((item) => item.choice).map((item) => item.choice.label);
    const choiceLine = picked.length ? `<span class="pick">picked: ${esc(picked.join(" · "))}</span>` : open[0].pick ? `<span class="pick">${esc(open[0].pick)}</span>` : "";
    // The current step leads when it is not one of the upgrades' own steps (rule 2 of the primary).
    const now = currentStep(st);
    const owns = now && open.some((item) => (upgradeStep(st, item) || {}).text === now.text);
    const nowLine = now && !owns ? `<span class="nowl">Now: ${esc(now.text)}</span>` : "";
    return `<section class="tile tzone todo several" data-news="here">${icon(open[0].kind || "boon")}<div class="tbx"><b>${all ? ups.length : `${open.length} of ${ups.length}`}</b><strong>${all ? "upgrades here" : "left here"}</strong>${nowLine}<div class="uchips">${chips}</div>${choiceLine}</div></section>`;
  }
  if (open.length) {
    const first = open[0];
    const parts = upgradeParts(first.upgrade);
    // A choice upgrade says its options in one short line under the figure.
    const pick = first.pick ? `<span class="pick">${esc(first.pick)}</span>` : "";
    // What to do for it leads as the headline, in the route's own words ("Kill snakes until the Kabala
    // Clan Relic drops"), or the boss or place to do when no step says; the reward stays prominent as
    // one line above it ("+2 passives · +2 weapon set"), with its glyph, on the amber card.
    const own = upgradeStep(st, first);
    const how = own ? sequenceWords(st, own) : "";
    const seq = !!own && how !== String(own.text || "");
    const action = how || shortBoss(first.name);
    const named = !!how && how.toLowerCase().includes(shortBoss(first.name).toLowerCase());
    const meta = [
      how && !named ? shortBoss(first.name) : "",
      open.length > 1 ? `+${open.length - 1} more` : "",
      first.progress === "encountered" ? "met" : "",
    ].filter(Boolean).join(" · ");
    if (action) {
      return `<section class="tile tzone todo doing${pick ? " choice" : ""}${seq ? " seq" : ""}" data-news="here" data-boss="${esc(first.name)}" data-to="confirmed" title="${esc(first.reward || "")}">${icon(first.kind)}<div class="tbx"><strong class="rwd">${esc(rewardLine(first))}</strong><b class="say">${esc(action)}</b>${pick}<span>${esc(meta)}<em class="hint">${meta ? " · " : ""}tap when done</em></span></div></section>`;
    }
    return `<section class="tile tzone todo${parts.short ? " wordy" : ""}${pick ? " choice" : ""}" data-news="here" data-boss="${esc(first.name)}" data-to="confirmed" title="${esc(first.reward || "")}">${icon(first.kind)}<div class="tbx"><b>${esc(parts.big)}</b>${parts.unit ? `<strong>${esc(parts.unit)}</strong>` : ""}${pick}<span>${esc(meta)}<em class="hint">${meta ? " · " : ""}tap when done</em></span></div></section>`;
  }
  if (ups.length) {
    // Collected; a choice upgrade says which option was picked.
    const words = ups.map((item) => (item.choice ? `${item.choice.label} (picked)` : item.upgrade)).join(" · ");
    return `<section class="tile tzone clear" data-news="here">${icon("onlevel")}<div class="tbx"><b class="say">Collected</b><span>${esc(words)}</span></div></section>`;
  }
  // Nothing to collect here: one quiet grey line under the exits (twinHtml gives them the width), with
  // where the next upgrade is in readable type.
  const next = st.verdict && st.verdict.nextUpgrade;
  const where = next ? String(next.zoneName).replace(/^The /, "") : "";
  const ahead = !next ? "No more upgrades this act" : next.distance ? `Next upgrade: ${next.distance} zone${next.distance === 1 ? "" : "s"} · ${where}` : `Next upgrade: ${where}`;
  return `<section class="tile tzone none line" data-news="here">${next ? icon(next.kind) : icon("onlevel")}<div class="tbx"><b class="say">No upgrade here</b><span>${esc(ahead)}</span></div></section>`;
}

// True when the zone tile is the one grey "No upgrade here" line (zoneTileHtml's last case).
function noUpgradeLine(st) {
  const ups = ((st.upgrades && st.upgrades.items) || []).filter((item) => item.here);
  if (ups.length || (st.drop && !st.drop.optional) || st.chainLink || st.noNotes) return false;
  return !(st.campaign && st.campaign.show);
}

// What a drop objective is for: the upgrade its step names (doneWhen), said as the upgrade card says
// rewards, else the reward in brackets in its notes ("Relic Altar (+1 charm slot)").
function dropReward(st, drop, step) {
  const name = step && step.drop && step.drop.doneWhen ? step.drop.doneWhen.upgrade : null;
  const item = name ? ((st.upgrades && st.upgrades.items) || []).find((up) => up.name === name) : null;
  if (item) return { line: rewardLine(item), place: shortBoss(item.name) };
  const match = /^(.*?)\s*\(([^)]+)\)\s*$/.exec(String(drop.neededFor || ""));
  return match ? { line: match[2], place: match[1] } : { line: "", place: String(drop.neededFor || "") };
}

// ---------- the one thing to do now ----------
// Every campaign state shows exactly one primary instruction, chosen by one rule in route order:
//   1. The current step is the first step of the zone's route that is not done and can be done now
//      (stepsOf; a step waiting on a locked exit comes later, see laterSteps).
//   2. The amber zone card says it. When the card's upgrade, drop or errand is earned at a later step,
//      the card says the sequence under its reward line ("Cross the empty first section, then check
//      building bases for the Fallen Dekhara"), so the card and the highlighted step never disagree.
//   3. With nothing to collect in the zone the exit card is the primary and takes the width.
// Everything else is secondary, drawn smaller or quieter: the banner about a zone left behind is one
// line, the level band a slim strip with its subtext near-white, boss prep and the trial a compact
// strip under the cards, the exit card beside an amber card an outline, and the phone's step row
// starts after what the card already says (labelled "Next" when it is not the current step).
function currentStep(st) {
  const steps = stepsOf(st);
  const k = steps.findIndex((step) => step.view === "current");
  return k >= 0 ? steps[k] : null;
}

// The words of the card for the step it is about: the step itself when it is the current one, else the
// current step first and this one after it (rule 2 above).
function sequenceWords(st, step) {
  const now = currentStep(st);
  const text = String((step && step.text) || "");
  if (!now || !text || now.text === text) return text;
  return `${now.text}, then ${text.charAt(0).toLowerCase()}${text.slice(1)}`;
}

// The single upgrade the zone card leads with (zoneTileHtml), or null when the card is something else:
// an item to drop, a round trip, several upgrades at once or nothing open.
function cardUpgrade(st) {
  if ((st.drop && !st.drop.optional) || st.chainLink) return null;
  const ups = ((st.upgrades && st.upgrades.items) || []).filter((item) => item.here);
  const open = ups.filter((item) => item.status !== "done");
  return open.length && ups.length === 1 ? open[0] : null;
}

// The step the zone card describes and the reward it says, so the step list marks that step with the
// card's amber reward badge: one rule for every card that names a step (an upgrade's or a drop's).
// at is the step's place in stepsOf(st); null when the card names no step.
function heroStep(st) {
  const steps = stepsOf(st);
  const drop = st.drop && !st.drop.optional ? st.drop : null;
  if (drop) {
    const at = steps.findIndex((step) => step.drop && step.view !== "done");
    return at >= 0 ? { at, words: dropReward(st, drop, steps[at]).line } : null;
  }
  const item = cardUpgrade(st);
  const step = item ? upgradeStep(st, item) : null;
  const at = step ? steps.findIndex((s) => s.text === step.text) : -1;
  return at >= 0 ? { at, words: rewardLine(item) } : null;
}

// A step's reward as the cards say it: "+2 passives" is "+2 passives · +2 weapon set" (rewardLine).
function stepReward(st, step) {
  if (!step.reward) return "";
  const words = String(step.reward);
  const item = ((st.upgrades && st.upgrades.items) || []).find((up) => String(up.upgrade || "").toLowerCase() === words.toLowerCase());
  return item ? rewardLine(item) : words;
}

// The step of the route that gets an upgrade: the current step when it carries the reward or names
// the boss, else the first step still to do that does. Null when no step says.
function upgradeStep(st, item) {
  const boss = shortBoss(item.name).toLowerCase();
  const reward = String(item.upgrade || "").toLowerCase();
  const about = (step) => !!step && step.view !== "done" && step.kind !== "skip"
    && ((!!step.reward && String(step.reward).toLowerCase() === reward) || (!!boss && String(step.text || "").toLowerCase().includes(boss)));
  const steps = stepsOf(st);
  const current = steps.find((step) => step.view === "current");
  return (about(current) ? current : steps.find(about)) || null;
}

// The compass chip again at the start of the exit's headline, for a phone, which puts it on the
// headline's row (left aligned) and its note on the line under it; a tablet shows it beside the note.
function headChip(where) {
  return where ? `<i class="xch" title="${esc(COMPASS_NAME[where.at])}">${esc(where.at)}</i>` : "";
}

// A locked exit as one line: where it leads and what opens it, in the route's own words when a step
// says ("Matlan Waterways locked · return later: use the Large Soul Core on the Stone Altar").
function lockedLine(st, item) {
  const name = String(item.name || "").replace(/^The /, "");
  const steps = stepsOf(st);
  const exit = steps.find((step) => step.zone === item.zone && step.opensAfter && typeof step.opensAfter === "object");
  const gate = exit && exit.opensAfter.step != null ? steps.find((step) => step.index === exit.opensAfter.step && step.view !== "done") : null;
  const text = gate ? String(gate.text || "") : "";
  const how = text ? text.charAt(0).toLowerCase() + text.slice(1) : item.opensAfter ? `opens after ${item.opensAfter}` : "opens later";
  return `${name} locked · ${how}`;
}

// Something in this zone still to do before leaving it: levelling advice to farm here, a permanent
// upgrade here not yet done, or an item to collect (a quest drop that is not optional).
function zoneOutstanding(st) {
  const level = st.verdict && st.verdict.band ? st.verdict.level : null;
  const farm = !!(level && level.kind === "farm-here");
  const upgrade = ((st.upgrades && st.upgrades.items) || []).some((item) => item.here && item.status !== "done");
  return farm || upgrade || !!(st.drop && !st.drop.optional);
}

// Side exits the notes say to skip (Mud Burrow off Clearfell) are not counted, but the tile still
// names them on one dim line, with where they are when a step says, so an entrance seen on the way
// is recognised; a side zone already entered carries a tick.
function sideExitsHtml(st) {
  const side = ((st.exits && st.exits.items) || []).filter((item) => item.optional);
  if (!side.length) return "";
  const steps = stepsOf(st);
  const one = (item) => {
    const step = steps.find((s) => s.zone === item.zone && compass(s.at));
    const at = step ? ` ${compass(step.at)}` : "";
    return `${String(item.name).replace(/^The /, "")}${at}${item.found ? " ✓" : ""}`;
  };
  return `<span class="side">Side · ${esc(side.map(one).join(" · "))}</span>`;
}

// The exits tile is outline only, never filled, so it is never taken for the upgrade tile. The number
// still to find is the dominant figure, scaled to the tile's height, with a door pip per exit beside
// it: hollow amber to find, filled dim green found, a padlock while locked (at most four, then +n).
// Green "All found" only once every known exit is found; with a locked one left it says so.
function exitTileHtml(st) {
  const exits = st.exits;
  if (st.noNotes) {
    return `<section class="tile texit none" data-news="exits"><div class="tbx"><b class="say">Exits unknown</b><span>no notes for this zone yet</span></div></section>`;
  }
  if (!exits || !exits.items || !exits.items.length) {
    return `<section class="tile texit none line" data-news="exits"><div class="tbx"><b class="say">No exits</b><span>none recorded for this zone</span></div></section>`;
  }
  const toFind = Math.max(exits.total - exits.found, 0);
  const counted = exits.items.filter((item) => !item.optional);
  const pip = (item) => `<i class="pip ${item.found ? "on" : item.locked ? "locked" : "to"}" title="${esc(String(item.name).replace(/^The /, ""))}${item.locked ? ` · opens after ${esc(item.opensAfter || "an objective")}` : ""}">${item.locked ? icon("lock") : ""}</i>`;
  const pips = `<span class="pips">${counted.slice(0, 4).map(pip).join("")}${counted.length > 4 ? `<em>+${counted.length - 4}</em>` : ""}</span>`;
  const names = (list) => list.map((item) => String(item.name).replace(/^The /, "")).join(" · ");
  const open = counted.filter((item) => !item.found && !item.locked);
  const locked = counted.filter((item) => item.locked && !item.found);
  if (toFind > 0) {
    const lockedNote = locked.length ? ` · ${locked.length} locked` : "";
    // One exit to find: its destination leads in large type ("Find Bone Pits"), the count is small.
    if (open.length === 1) {
      // Where it is, when the notes know: a compass chip and how to find it ("N · farthest edge…").
      const where = exitWhere(st, open[0]);
      const dir = where ? `<span class="xdir"><i>${esc(where.at)}</i>${where.note ? `<em>${esc(where.note)}</em>` : `<em>${esc(COMPASS_NAME[where.at].toLowerCase())}</em>`}</span>` : "";
      return `<section class="tile texit todo one${where ? " withdir" : ""}" data-news="exits"><div class="tbx"><strong>${pips}<em>1 exit to find${esc(lockedNote)}</em></strong><b class="say">${headChip(where)}Find ${esc(names(open))}</b>${dir}${sideExitsHtml(st)}</div></section>`;
    }
    return `<section class="tile texit todo several" data-news="exits"><div class="xnum"><b>${toFind}</b>${pips}</div><div class="tbx"><strong>to find${esc(lockedNote)}</strong><span class="xnames">${esc(names(open))}</span>${sideExitsHtml(st)}</div></section>`;
  }
  if (locked.length) {
    // Every open exit is found and one is locked. When the route goes on through an open one (its next
    // zone), that exit is the one to take now and leads; the locked one is a line under it for later.
    const nextId = ((st.nextZones || [])[0] || {}).id;
    const now = nextId ? counted.find((item) => !item.locked && item.zone === nextId) : null;
    if (now) {
      const where = exitWhere(st, now);
      const dir = where ? `<span class="xdir"><i>${esc(where.at)}</i>${where.note ? `<em>${esc(where.note)}</em>` : `<em>${esc(COMPASS_NAME[where.at].toLowerCase())}</em>`}</span>` : "";
      // "Exit now" only once nothing else in the zone is outstanding (no level to farm here, no upgrade
      // or item to collect); before that the exit is only where the way on is: "Open exit · Barrens".
      const busy = zoneOutstanding(st);
      const label = busy ? `Exit found · ${locked.length} locked` : `Exit now · ${locked.length} locked`;
      const head = busy ? `Open exit · ${esc(names([now]))}` : `Exit to ${esc(names([now]))}`;
      return `<section class="tile texit todo one nowexit${where ? " withdir" : ""}" data-news="exits"><div class="tbx"><strong>${pips}<em>${label}</em></strong><b class="say">${headChip(where)}${head}</b>${dir}<span class="why">${esc(lockedLine(st, locked[0]))}</span>${sideExitsHtml(st)}</div></section>`;
    }
    // Otherwise what opens it leads, in words at the size of an exit name and in amber ("Use the Soul
    // Core altar"), where it leads under it; the zero is only a note.
    const gate = String(locked[0].opensAfter || "");
    const thing = /^the /i.test(gate);
    const lead = thing ? `Use ${gate}` : "Exit locked";
    const opens = thing || !gate ? `Opens ${names(locked)}` : `Opens ${names(locked)} after ${gate}`;
    return `<section class="tile texit todo one locked" data-news="exits"><div class="tbx"><strong><em>0 open to find · ${locked.length} locked</em></strong><b class="say">${esc(lead)}</b><span class="why">${esc(opens)}</span></div></section>`;
  }
  return `<section class="tile texit clear" data-news="exits"><div class="xnum">${pips}</div><div class="tbx"><b class="say">All found</b><span>${esc(names(counted))}</span>${sideExitsHtml(st)}</div></section>`;
}

// Side objectives that give uncut gems are tracked whatever their verdict: a "skip" for speed is
// still worth knowing about when the gems matter to the build.
function gemCount(boss) {
  return (boss.gems || []).length;
}
function gemWord(boss) {
  const n = gemCount(boss);
  return n === 1 ? "1 uncut gem" : `${n} uncut gems`;
}
function tracked(boss) {
  return boss.verdict !== "skip" || gemCount(boss) > 0;
}

function infoHtml(st) {
  const tips = (st.tips || []).slice(0, 2);
  const tipsHtml = tips.length ? `<div class="tips">${tips.map((tip) => `<p>${esc(tip)}</p>`).join("")}</div>` : "";
  // With the steps done and a side boss here still owed, its box is the thing to do: it takes the
  // current step's yellow, says so and moves above the tips.
  const owed = zoneEnd(st).owed;
  let first = "", rest = "";
  // Side objectives with nothing lasting (no permanent bonus, no uncut gem) are not shown at all, and
  // with the glance strip everything here is in it already: a box comes back only once it is owed.
  const listed = (b) => !!(st.upgrades && !owed.includes(b));
  for (const boss of (st.sideBosses || []).filter((b) => (b.here || b.status === "here") && b.status !== "done" && tracked(b) && !listed(b))) {
    const skip = !tracked(boss);
    const due = owed.includes(boss);
    const gems = gemCount(boss) && boss.verdict === "skip";
    const verdict = skip ? "skip it" : gems ? gemWord(boss) : boss.verdict === "must" ? "do it" : boss.verdict === "recommended" ? "worth doing" : "";
    // The log shows a boss was met, never that it was beaten: the player confirms with a tap.
    const heard = boss.progress === "encountered" ? "met · tap when beaten" : due ? "tap when beaten" : "tap when done";
    const sure = boss.confidence === "low" ? "notes unsure" : "";
    // When it was met, or a done step already names it, only the player's confirmation is missing:
    // asking to finish it would contradict the crossed-out step above.
    const named = stepsOf(st).some((s) => s.view === "done" && String(s.text || "").includes(boss.name));
    const lead = boss.progress === "encountered" || named ? "Confirm the kill before you leave" : "Finish before you leave";
    const words = (due ? [lead, heard, sure] : ["Side boss here", verdict, heard, sure]).filter(Boolean).join(" · ");
    const box = `<div class="boss${skip ? " skip" : ""}${due ? " due" : ""}" data-boss="${esc(boss.name)}" data-to="confirmed"><div class="dot"></div><div class="n">${esc(boss.name)}</div><div class="r">${esc(boss.reward || "")}</div><div class="w">${esc(words)}</div></div>`;
    if (due) first += box;
    else rest += box;
  }
  let html = first + tipsHtml + rest;
  const next = (st.nextZones || []).slice(0, 2);
  if (next.length) {
    const xp = (z) => (z.levelling ? `<span class="xp sm" title="${esc(z.levelling.reason || "")}">${icon("xp")}XP</span>` : "");
    html += `<div class="thens">${next.map((z, i) => `<div class="then"><b>${i ? "Then" : "Next"}</b><span class="tn">${esc(z.name)}</span>${xp(z)}<span class="to">${esc(z.objective || "")}</span></div>`).join("")}</div>`;
  }
  return html;
}

// ---------- permanent upgrades ----------
// state.upgrades lists the side objectives with a lasting reward in this act, in route order, and
// those still not done in earlier acts. Each row is the reward in a few words, then where it is. The
// one in this zone is yellow, a missed one red, a done one dim. A tap says it is done (the log cannot
// see altars and quest items), and a tap on a done one takes that back.

const UP_WORD = { done: "done", here: "here", open: "", missed: "missed" };

// "Sacrificial Dais (Aggorat)" is "Sacrificial Dais", "Ervig, the Rotted Druid" is "Ervig".
function shortBoss(name) {
  return String(name || "").split(/,| \(/)[0].trim();
}

function upWhere(item) {
  const name = shortBoss(item.name), zone = String(item.zoneName || "").replace(/^The /, "");
  return !zone || name.toLowerCase().includes(zone.toLowerCase()) || zone.toLowerCase().includes(name.toLowerCase()) ? name : `${name} · ${zone}`;
}

// The act's upgrades in one line ("Act II upgrades: 3 open · 1 missed"), a tap opens the whole list.
// Open and missed count this act's items only, the same set as the footer's "done of total this act"
// (views.permanent_upgrades), so done + open + missed is that total; what earlier acts left is a
// separate, labelled count after them ("3 open · 1 missed · +2 earlier"). Counted from the items, so a tap's optimistic update
// (setBoss) moves them at once.
function actCounts(ups) {
  const items = ups.items || [];
  return {
    open: items.filter((item) => item.status === "open" || item.status === "here").length,
    missed: items.filter((item) => item.status === "missed").length,
    earlier: (ups.earlier || []).reduce((sum, group) => sum + group.items.length, 0),
  };
}

function actLineHtml(st, open) {
  const ups = st.upgrades;
  open = open || actOpen;
  const counts = actCounts(ups);
  // Missed is history, not a thing to do: a grey count, amber only while a trip back for one is
  // recommended now (views.go_back), which is a thing to do.
  const backs = (st.goBack || []).filter((g) => !goBackHidden.includes(goBackKey(g.name)));
  const here = new Set((ups.items || []).map((item) => item.name));
  const back = backs.some((g) => here.has(g.name));
  const backEarlier = backs.some((g) => !here.has(g.name));
  const words = [
    counts.open ? `<b>${counts.open} open</b>` : "",
    counts.missed ? `<b class="${back ? "here" : "miss"}">${counts.missed} missed</b>` : "",
  ].filter(Boolean).join("<b>·</b>") || "<b>all done</b>";
  // Still missing from earlier acts: another set than this act's, so it says which.
  const earlier = counts.earlier ? `<b class="${backEarlier ? "here" : "miss"} upea" title="${counts.earlier} still missing from earlier acts">+${counts.earlier} earlier</b>` : "";
  const all = earlier ? `${words}<b>·</b>${earlier}` : words;
  const toggle = st.layout ? `<button class="tiny" data-action="map">Layout</button>` : "";
  return `<div class="actline"><button class="actup${open ? " on" : ""}" data-action="act-ups"><span class="lab">${esc(ups.act || "Act")}<span class="lw"> upgrades</span></span>${all}<i>${open ? "▾" : "▸"}</i></button>${toggle}</div>`;
}

// The next ascendancy trial as one large line read from a metre away ("Trial ready", "Trial at 22 ·
// you're 18"), the crown coloured by the same verdict; which trial, its key item and the plan follow
// in small type for when the player actually looks.
// Only while it is something to do: the trial can be taken (level reached), the player is at it, or
// its key drops in this zone; otherwise it is a small chip in the header (trialChipHtml). Amber, the
// colour of a thing to do here. The log cannot see the key item, so level reached is not "ready"
// unless the server knows the key is held (keyHeld): it says the key is still needed.
function trialHtml(st) {
  const trial = st.nextTrial;
  if (!trialActionable(trial)) return "";
  const check = trial.check || {};
  const key = trial.key || "";
  const words = trialWords(trial);
  const from = key ? `${key}: ${trial.keyFrom || "key item"}` : "";
  const level = trial.ready ? "" : `trial at ${Math.max(trial.areaLevel, trial.planLevel || 0)}, you're ${trial.level ?? "?"}`;
  const plan = trial.planLevel ? `plan: points at ${trial.planLevel}` : "";
  const danger = check.verdict === "danger" ? `build check: ${check.danger || "danger"}` : "";
  const detail = [`${trial.name} · area ${trial.areaLevel}`, level, danger, plan, trial.keyHeld === true ? `${key} held` : from].filter(Boolean).join(" · ");
  const cls = check.verdict === "danger" ? " danger" : " todo";
  return `<section class="gslot trial${cls}" aria-label="Next trial"><div class="trrow">${icon("ascendancy")}<div class="trx2"><b class="trw" data-fit="3.1,2.4">${esc(words)}</b><span class="trd">${esc(detail)}</span></div></div></section>`;
}

// The strip's large line: "Trial here · needs Djinn Barya", "Trial level reached · Djinn Barya drops here".
function trialWords(trial) {
  const key = trial.key || "";
  const needs = key && trial.keyHeld !== true ? ` · needs ${key}` : "";
  if (trial.now) return trial.ready ? `Trial here${needs || " · ready"}` : `Trial here · level ${trial.areaLevel}`;
  if (trial.ready) return !needs ? "Trial ready" : trial.keyHere ? `Trial level reached · ${key} drops here` : `Trial level reached${needs}`;
  return `${key || "Trial key"} drops here`;
}

// On a phone the strip under the tiles waits behind Details, so what it says to do here stays on the
// first screen as one amber line between the level band and the tiles: the defence to get before the
// act boss, the trial key that drops here, the trial itself (red when the build check says wait).
function glanceLineHtml(st) {
  if (campaignSlotHtml(st)) return "";
  const prep = st.bossPrep;
  if (bossPrepHtml(st) && prep.state === "gap") {
    const words = prep.headline || prep.words;
    return `<section class="gline todo">${icon((prep.resists || [])[0] || "defences")}<b data-fit="1.15,.85">${esc(words)}</b></section>`;
  }
  const trial = st.nextTrial;
  if (bossPrepHtml(st) || !trialActionable(trial)) return "";
  const danger = trial.check && trial.check.verdict === "danger";
  return `<section class="gline ${danger ? "danger" : "todo"}">${icon("ascendancy")}<b data-fit="1.15,.85">${esc(trialWords(trial))}</b></section>`;
}

function upgradesHtml(st) {
  const ups = st.upgrades;
  const items = ups.items || [];
  let html = "";
  if (!items.length) html += `<div class="upnone">Nothing permanent in this act.</div>`;
  else {
    html += `<ol class="upl">${items.map((item) => {
      const met = item.status !== "done" && item.progress === "encountered";
      // Done by the log (an announced reward) or by a tap: the word says which, quietly.
      const word = met ? "met · tap" : item.status === "done" ? (item.auto ? "from log" : "by tap") : UP_WORD[item.status] || "";
      const to = item.status === "done" ? "open" : "confirmed";
      const title = item.status === "done" ? "Tap if not done" : "Tap when done";
      // A choice upgrade: its options while open, the option picked once collected.
      // Where it is comes first, so a narrow row never loses it; the options follow and give way first
      // (a phone leaves them out and puts where on a second line under the reward).
      const pick = item.choice ? "picked" : item.pick && item.status !== "done" ? item.pick : "";
      return `<li class="upr ${esc(item.status)}" data-boss="${esc(item.name)}" data-to="${to}" title="${title}: ${esc(item.reward || "")}"><i></i>${icon(item.kind)}<b>${esc(item.choice ? item.choice.label : item.upgrade)}</b><span>${esc(upWhere(item))}${pick ? `<small class="upk"> · ${esc(pick)}</small>` : ""}</span>${word ? `<em>${esc(word)}</em>` : ""}</li>`;
    }).join("")}</ol>`;
  }
  // Rewards the log announced that nothing here recognises (a later patch's): listed, not dropped.
  for (const item of ups.unrecognised || []) {
    html += `<div class="upr unknown">${icon("unknown")}<b>Unrecognised reward</b><span>${esc(item.text)}${item.zoneName ? ` · ${esc(item.zoneName)}` : ""}</span></div>`;
  }
  // Earlier acts: only what is still missing, one short line per act, each reward a chip to confirm.
  const earlier = ups.earlier || [];
  if (earlier.length) {
    html += `<div class="upe">${earlier.map((group) => `<div class="upa"><span class="lab">${esc(group.act)}</span>${group.items.map((item) => `<button class="upc" data-boss="${esc(item.name)}" data-to="confirmed" title="Tap when done: ${esc(item.reward || "")}">${esc(item.upgrade)}<small>${esc(shortBoss(item.name))}</small></button>`).join("")}</div>`).join("")}</div>`;
  }
  html += `<div class="fine upf">tap when done · the log cannot see altars or quest items</div>`;
  return `<section class="ups" aria-label="Permanent upgrades">${html}</section>`;
}

function footHtml(st, plain) {
  const run = st.run;
  let html = "";
  if (run) {
    html += `<div><span class="lab">Deaths this act</span><b class="${run.deathsThisAct ? "bad" : ""}">${esc(run.deathsThisAct ?? 0)}<small>run ${esc(run.deaths ?? 0)}</small></b></div>`;
  } else if (plain) {
    // The Items view has its own button to start a run.
    html += `<div><span class="lab">No run active</span></div>`;
  } else {
    html += `<div><span class="lab">No run active</span><button class="btn" data-action="start">Start a run</button></div>`;
  }
  const ups = st.upgrades;
  const bosses = (st.sideBosses || []).filter((b) => b.verdict !== "skip");
  if (ups && ups.total) html += `<div><span class="lab">Upgrades</span><b>${esc(ups.done)}<small>of ${esc(ups.total)} this act</small></b></div>`;
  else if (bosses.length) html += `<div><span class="lab">Side bosses</span><b>${bosses.filter((b) => b.status === "done").length}<small>of ${bosses.length}</small></b></div>`;
  const gems = run && run.uncutGems;
  if (gems && gems.available) html += `<div><span class="lab">Uncut gems</span><b>${esc(gems.collected)}<small>of ${esc(gems.available)} so far</small></b></div>`;
  // The Items view shows the whole plan, so only the field gets the one line about it.
  if (!plain) html += planFootHtml(st);
  // A filter that is not one of the filter plans' outputs hides what the plan would show; a
  // recompiled one takes effect only after a reload in the game's options.
  const warning = st.filterWarning;
  if (warning && (warning.kind !== "stale" || currentView() !== "field")) html += filterWarningHtml(warning);
  if (st.filterReminder) {
    html += '<div class="shrink"><span class="lab warn">Filter</span><em class="warn">Select filter ' +
      esc(st.filterReminder) + " in the game's options</em></div>";
  }
  // A wrong filter's warning names it already, and the stage would be another filter's.
  const unplanned = !!warning && warning.kind === "unplanned";
  const stage = unplanned ? null : st.filterStage;
  if (stage) {
    const active = (stage.active || []).join(", ") || stage.filter || stage.plan || "";
    const next = stage.next;
    const change = next ? `<span class="nx">next change at ${esc(next.where || "")}${next.areaLevel ? ` (area level ${esc(next.areaLevel)})` : ""}</span>` : "";
    html += `<div class="shrink"><span class="lab">Filter</span><em>${esc(active)}</em>${change}</div>`;
  } else if (!unplanned && st.filter && st.filter.filter) {
    html += `<div class="shrink"><span class="lab">Filter</span><em class="${st.filter.ok === false ? "bad" : ""}">${esc(st.filter.filter)}${st.filter.ok === false ? " · not loaded" : ""}</em></div>`;
  }
  html += saveHtml();
  if (fixture) html += `<div class="ex">example data</div>`;
  return `<footer class="foot">${html}</footer>`;
}

function filterWarningHtml(warning) {
  if (warning.kind === "reload") {
    return `<div class="shrink first"><span class="lab warn">Filter · reload</span><em class="warn">${esc(warning.filter)} was compiled again; reload it in the game's options</em></div>`;
  }
  if (warning.kind === "stale") {
    return `<div class="shrink first"><span class="lab warn">Filter · stale</span><em class="warn">${esc(warning.reason)}. Check Desk.</em></div>` +
      (warning.reload ? filterWarningHtml(warning.reload) : "");
  }
  const loaded = `${warning.source === "log" ? "online filter " : ""}${warning.filter}`;
  const wanted = (warning.planned || []).join(" or ");
  return `<div class="shrink first"><span class="lab bad">Filter · wrong</span><em class="bad">${esc(loaded)} is loaded${wanted ? `, not ${esc(wanted)}` : ""}</em></div>`;
}

// The small pending / saved / not saved indicator for changes sent from the page.
function saveHtml() {
  if (!saving) return "";
  const labels = saving.copy ? { pending: "Copying…", saved: "Copied", failed: "Copy failed" }
    : { pending: "Saving…", saved: "Saved", failed: "Not saved" };
  const label = labels[saving.status];
  return `<div class="shrink"><span class="lab${saving.status === "failed" ? " bad" : ""}">${label}</span><em class="${saving.status === "failed" ? "bad" : ""}">${esc(saving.what || "")}</em></div>`;
}

function fieldHtml() {
  if (!state) {
    return `${heroHtml({})}<div class="main nomap"><div class="left"><div class="empty">Open Path of Exile 2. This page fills in as soon as the game writes to its log.</div></div></div>`;
  }
  const st = state;
  // With permanent upgrades from the server they are the side column; the layout sketch opens in their
  // place on a tap. A server without them gets the sketch (or the notes) as before.
  if (st.upgrades) {
    // Left: this zone at a glance, the next trial, then the current step. Right: the act's upgrades
    // behind a one-line summary, tips and the next zones; or the layout sketch when opened.
    const map = mapOpen && st.layout;
    const left = `<div class="left">${stepsHtml(st)}${map ? `<div class="info">${infoHtml(st)}</div>` : ""}</div>`;
    // In a zone the notes do not know the act's upgrades are open: the one useful list there.
    const unknown = unknownZone(st);
    const right = `<div class="aside">${actLineHtml(st, unknown)}${actOpen || unknown ? upgradesHtml(st) : ""}<div class="info">${infoHtml(st)}</div></div>`;
    // On a phone the steps, tips and act list wait behind a Details button (shown there only).
    // Closed, the button is the route's current step ("1 Floor 1: cross the bridge…"), so the first
    // screen still says what to do next.
    // A tile that already says the current step (the upgrade's own step, a trip's work here) keeps
    // the plain label, so the sentence is not said twice.
    // The row always says a step, on one line (fit() shrinks it): the current one, or the next one
    // still to do when the card above already says the current one.
    const twin = twinHtml(st, glanceLineHtml(st));
    const all = stepsOf(st);
    const hero = heroStep(st);
    const said = (k) => (!!hero && hero.at === k) || twin.includes(esc(all[k].text));
    // The steps still to take in route order: the current one, then those that can be done now (a
    // step waiting on a locked exit is left to the list, where it says so).
    const k0 = all.findIndex((step) => step.view === "current");
    const open = all.map((step, j) => j).filter((j) => j >= k0 && k0 >= 0 && (j === k0 || (all[j].view === "todo" && !all[j].later)));
    let rows = open.filter((j) => !said(j));
    if (!rows.length && k0 >= 0 && !twin.includes(esc(all[k0].text))) rows = [k0];
    // The row says the current step, or the next one ("Next") when the cards already say the current
    // one; up to two more follow on a phone with room for them (fit() leaves them out otherwise).
    const stepLine = (j, more) => `<span class="dl${more ? " dl2" : ""}" data-fit="1.07,.8">${j !== k0 && !more ? `<em class="nx">Next</em>` : ""}<i>${esc(all[j].n ?? "")}</i>${esc(all[j].text)}</span>`;
    // With no step left to take here, the next zone on the route.
    const zone = (st.nextZones || [])[0];
    const zoneLine = !rows.length && zone ? `<span class="dl" data-fit="1.07,.8"><em class="nx">Next</em>${esc(zone.name)}${zone.objective ? ` · ${esc(zone.objective)}` : ""}</span>` : "";
    const lines = rows.slice(0, 3).map((j, n) => stepLine(j, n > 0)).join("") || zoneLine;
    const label = detailsOpen ? "Hide steps &amp; notes" : lines ? `<span class="dls">${lines}</span>` : "Steps &amp; notes";
    const details = `<button class="btn sm detailsbtn${!detailsOpen && lines ? " now" : ""}" data-action="details" title="Steps &amp; notes">${!detailsOpen && lines ? label : `<span>${label}</span>`}</button>`;
    // The strip under the tiles shows only when it has something to say; its room goes to the steps.
    const slot = campaignSlotHtml(st) || bossPrepHtml(st) || trialHtml(st);
    return heroHtml(st) + `<div class="glance2${unknown ? " unk" : ""}">${twin}${slot ? `<div class="grow solo">${slot}</div>` : ""}</div>` + (unknown ? "" : details) + (map ? `<div class="main">${left}${sketch(st)}</div>` : `<div class="main withups${unknown ? " unk" : ""}">${left}${right}</div>`) + footHtml(st);
  }
  const main = st.layout
    ? `<div class="main"><div class="left">${stepsHtml(st)}<div class="info">${infoHtml(st)}</div></div>${sketch(st)}</div>`
    : `<div class="main nomap"><div class="left">${stepsHtml(st)}</div><div class="aside"><div class="lab">Good to know</div>${infoHtml(st)}<div class="mapf"><div class="note">No layout notes for this zone yet.</div><button class="tiny" data-action="note">${st.yourNote ? "Edit note" : "Add note"}</button></div></div></div>`;
  return heroHtml(st) + main + footHtml(st);
}

// ---------- build plan ----------
// state.buildPlan is what the exported build plan says at the character's level; without a plan it is
// absent and nothing here is drawn. The game log names the passives it allocates, so the plan's nodes
// still missing are known. Gems, uniques and ascendancy points are the plan's level estimates, which
// the log cannot confirm, so they are listed by level and not ticked off.

function planOf(st) {
  const plan = st && st.buildPlan;
  return plan && plan.passives && !plan.mismatch ? plan : null;
}

function plural(count, word) {
  return `${count} ${word}${count === 1 ? "" : "s"}`;
}

function capital(text) {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

// A gem entry in a few words, for one line: "cut Orb of Storms +2 supports", "Frost Bomb: Spell Echo".
function gemWords(gem) {
  const supports = gem.supports || [];
  if (gem.cut) return `cut ${gem.skill}${supports.length ? ` +${plural(supports.length, "support")}` : ""}`;
  return `${gem.skill ? gem.skill + ": " : "support "}${supports.join(", ")}`;
}

// Everything the plan changes at its next level, as one line.
function planNextWords(next) {
  const parts = (next.gems || []).map(gemWords);
  for (const unique of next.uniques || []) parts.push(`wear ${unique.name}`);
  if (next.ascendancy) parts.push(plural(next.ascendancy, "ascendancy point"));
  for (const gem of next.drop || []) parts.push(`take out ${gem.cut ? gem.skill : (gem.supports || []).join(", ")}`);
  if (next.refund) parts.push(`refund ${plural(next.refund, "passive")}`);
  if (next.move) parts.push(`move ${plural(next.move, "passive")} to another weapon set`);
  return parts.join(" · ");
}

function gearCheckWords(check) {
  return [check.gearNeeds, check.gearMode === "baseline" ? "estimated campaign gear" : ""].filter(Boolean).join(" · ");
}

// Keep immediate changes and danger ahead of upcoming gear requirements.
function planFootHtml(st) {
  const plan = planOf(st);
  if (!plan) return "";
  if (plan.check?.verdict === "danger" && plan.check.danger) {
    return `<div class="shrink first"><span class="lab bad">Build · danger</span><em class="bad">${esc(plan.check.danger)}</em></div>`;
  }
  const now = ((plan.gems && plan.gems.new) || []).filter((gem) => gem.level === plan.level);
  if (now.length) return `<div class="shrink first"><span class="lab warn">Build · new</span><em class="warn">${esc(capital(now.map(gemWords).join(" · ")))}</em></div>`;
  const gear = plan.gearCheck;
  const gearLine = gear ? `<div class="shrink first"><span class="lab">Gear</span><em>${esc(gearCheckWords(gear))}</em></div>` : "";
  if (gear?.level === plan.level) return gearLine;
  const words = plan.next ? planNextWords(plan.next) : "";
  return words ? `<div class="shrink first"><span class="lab">Build · at ${esc(plan.next.level)}</span><em>${esc(capital(words))}</em></div>` : gearLine;
}

function planCheckLine(check, label) {
  if (!check) return "";
  const change = check.dpsChangePct;
  const parts = [
    check.shortfall > 0 ? `${check.resist} res ${check.shortfall} points short` : "",
    Number.isFinite(change) ? `DPS ${change > 0 ? "+" : ""}${change}%` : "",
  ].filter(Boolean);
  return `${label} ${check.level} · ${parts.join(" · ") || check.verdict}`;
}

// One gem entry of the card: the skill gem to cut with its supports, or the supports for a skill the
// character already has. `out` words it as something to take out of the sockets instead.
function planGemHtml(gem, out) {
  const supports = gem.supports || [];
  const level = out ? "" : `<span class="lv">level ${esc(gem.level)}</span>`;
  if (gem.cut) {
    const kind = out ? "Take out skill gem" : gem.main ? "Cut skill gem · main skill" : "Cut skill gem";
    return `<div class="pg"><span class="k">${kind}</span>${level}<b>${esc(gem.skill)}</b>${supports.length ? `<span class="s">with ${esc(supports.join(" · "))}</span>` : ""}</div>`;
  }
  const kind = `${out ? "Take out support" : "Support"}${supports.length === 1 ? "" : "s"}${gem.skill ? ` ${out ? "from" : "for"} ${esc(gem.skill)}` : ""}`;
  return `<div class="pg"><span class="k">${kind}</span>${level}<b class="two">${esc(supports.join(" · "))}</b></div>`;
}

// The plan in the Items view: its sections in order of how soon they matter. fit() leaves out whole
// sections from the end when the column is too short for all of them, and cuts the list of new gems
// short behind a row that opens all of them (planOpen).
function planCardHtml(st, below) {
  const raw = st.buildPlan;
  if (!raw) return "";
  const gap = below ? " gapped" : "";
  if (raw.mismatch) {
    return `<div class="lab${gap}">Build plan</div><div class="pnote">${esc(raw.name)} is a plan for a ${esc(raw.mismatch.plan)}, so it says nothing for this ${esc(raw.mismatch.character)}.</div>`;
  }
  const plan = planOf(st);
  if (!plan) return "";
  const p = plan.passives, gems = plan.gems || {};
  const points = p.unspent > 0 ? p.unspent : 0;
  const title = `<div class="labs${gap}"><span class="lab">Build plan · level ${esc(plan.level)}</span><span class="fine">${esc(plan.name)}</span></div>`;
  const fresh = gems.new || [], drops = gems.drop || [];
  const freshHead = `<div class="lab">Gems · new since level ${esc(gems.since)}</div>`;
  const dropsHead = `<div class="lab">Gems · the plan drops</div>`;
  if (planOpen && fresh.length + drops.length) {
    // Every gem change and nothing else. This is the one state of the plan that may scroll.
    const all = [fresh.length ? `${freshHead}<div>${fresh.map((gem) => planGemHtml(gem, false)).join("")}</div>` : "", drops.length ? `${dropsHead}<div>${drops.map((gem) => planGemHtml(gem, true)).join("")}</div>` : ""];
    return `${title}<div class="plan open">${all.filter(Boolean).map((section) => `<section class="ps">${section}</section>`).join("")}</div><button class="pmore back" data-action="plan-gems"><span>All gem changes</span><em>Back to the plan</em></button>`;
  }
  // A passive: a notable is set larger, and the nodes the unspent points pay for are yellow. `lead` is
  // a small label over the name and `tags` are the words to its right.
  const node = (n, now, lead, tags) => {
    const tag = [...(tags || []), n.weaponSet ? `weapon set ${esc(n.weaponSet)}` : "", n.notable ? "notable" : ""].filter(Boolean).join(" · ");
    return `<li class="pn${n.notable ? " notable" : ""}${now ? " now" : ""}${lead ? " led" : ""}"><i></i><div class="nm">${lead ? `<span class="k">${lead}</span>` : ""}<b>${esc(n.name)}</b></div>${tag ? `<span>${tag}</span>` : ""}</li>`;
  };
  const sections = [];
  const granted = plan.grantedSkills || [];
  if (granted.length) {
    const words = granted.map((skill) => {
      const source = skill.sources.length ? ` (from ${skill.sources.join(" or ")})` : "";
      const links = skill.supports.length ? `: ${skill.supports.join(", ")}` : "";
      return skill.name + source + links;
    }).join(" · ");
    sections.push(`<div class="pnote">Not in the in-game planner: ${esc(words)}</div>`);
  }
  const check = plan.check;
  if (check || plan.nextCheck) {
    const line = check ? planCheckLine(check, "Stage") : planCheckLine(plan.nextCheck, "Next stage");
    const shown = check || plan.nextCheck;
    const warning = shown.danger || (shown.reasons || []).find((reason) => !reason.startsWith("DPS dropped"));
    const gearWords = gearCheckWords(shown);
    const gear = gearWords ? `<div class="pnote">Gear · ${esc(gearWords)}</div>` : "";
    sections.push(`<div class="pnote">${esc(line)}</div>` + gear
      + (warning ? `<div class="pnote ${shown.danger ? "bad" : "warn"}">${esc(warning)}</div>` : ""));
  }

  const next = p.next || [], refunds = p.refund || [], moves = p.move || [];
  const refunded = new Set(refunds.map((r) => r.name));
  // Two to four of them: more while there are points to spend on them.
  const shown = next.slice(0, Math.max(points ? 3 : 2, Math.min(4, points)));
  const head = points && next.length ? `<span class="lab warn">Passives · ${plural(points, "point")} to spend</span>` : `<span class="lab">Passives · next in the plan</span>`;
  const notes = [p.due > shown.length ? `+${p.due - shown.length} more due by level ${esc(plan.level)}` : "", p.offPlan ? `${plural(p.offPlan, "taken node")} not in the plan` : ""].filter(Boolean).join(" · ");
  sections.push(
    `<div class="labs">${head}<span class="fine">${esc(p.taken)} of ${esc(p.planned)} taken</span></div>` +
      // The first one says "Next", so the order reads before a notable's larger type does. A node
      // that shares its name with one to refund says it is another node.
      (next.length ? `<ol class="pns">${shown.map((n, i) => node(n, i < points, i ? "" : "Next", refunded.has(n.name) ? ["another node"] : [])).join("")}</ol>` : `<div class="pnote">On plan: nothing more to take at level ${esc(plan.level)}.</div>`) +
      (notes ? `<div class="fine pfine">${notes}</div>` : "")
  );
  // What the plan gives up or rearranges. A node that stays and changes weapon set is one move, never
  // a refund and a node to take. A refund names the level the plan took the node at, because several
  // nodes share a name.
  if (refunds.length || moves.length) {
    const sets = (set) => (set ? `set ${esc(set)}` : "both sets");
    const rows = moves.map((m) => node({ name: m.name }, false, `Move to ${m.to ? `weapon set ${esc(m.to)}` : "both weapon sets"} · from ${sets(m.from)}`, [m.notable ? "notable" : ""]));
    for (const r of refunds) rows.push(node({ name: r.name, weaponSet: r.weaponSet }, false, `Refund · planned at level ${esc(r.level)}`, [r.notable ? "notable" : ""]));
    const total = moves.length + Math.max(p.refundDue || 0, refunds.length);
    const counts = [refunds.length ? `refund ${total - moves.length}` : "", moves.length ? `move ${moves.length}` : ""].filter(Boolean).join(" · ");
    sections.push(`<div class="lab">Respec · ${counts}</div><ol class="pns">${rows.slice(0, 4).join("")}</ol>${total > 4 ? `<div class="fine pfine">+${total - 4} more</div>` : ""}`);
  }

  const asc = plan.ascendancy;
  if (asc && asc.next.length) {
    sections.push(`<div class="labs"><span class="lab">Ascendancy · after the trial</span><span class="fine">${plural(asc.due, "point")}</span></div><ol class="pns">${asc.next.map((n) => node(n, false)).join("")}</ol>`);
  }
  // New gems are the one long list: fit() takes entries off its end and counts them on the row under
  // it, which opens the whole list.
  if (fresh.length) {
    sections.push(`${freshHead}<div class="pgs">${fresh.map((gem) => planGemHtml(gem, false)).join("")}</div><button class="pmore" data-action="plan-gems" hidden><span></span><em>Show all</em></button>`);
  }
  if (drops.length) sections.push(`${dropsHead}<div>${drops.slice(0, 3).map((gem) => planGemHtml(gem, true)).join("")}</div>`);
  const uniques = plan.uniques || [];
  if (uniques.length) {
    sections.push(`<div class="lab">Uniques · new in the plan</div><div>${uniques.slice(0, 3).map((u) => `<div class="pg"><span class="k">${esc(u.slot || "Unique")}</span><span class="lv">level ${esc(u.level)}</span><b>${esc(u.name)}</b></div>`).join("")}</div>`);
  }
  const then = plan.next ? planNextWords(plan.next) : "";
  if (then) sections.push(`<div class="lab">Then · at level ${esc(plan.next.level)}</div><p class="pt">${esc(capital(then))}</p>`);

  return `${title}<div class="plan">${sections.map((section) => `<section class="ps">${section}</section>`).join("")}</div>`;
}

// ---------- items (town) ----------

function itemsHtml() {
  if (!state) return fieldHtml();
  const st = state, run = st.run;
  // The vendor search and its target picker live in vendor.js.
  const vendor = vendorHtml(st);
  let summary = `<div class="lab">This run</div>`;
  if (run) {
    summary += `<div>`;
    summary += `<div class="kv"><span>Character</span><b class="txt">${esc(run.character || "New character")}</b></div>`;
    if (run.identity && run.identity.status === "uncertain") summary += `<div class="kv"><span>Same character?</span><b class="txt">next level-up decides</b></div>`;
    if (run.partial) summary += `<div class="kv"><span>Partial run</span><b class="txt">from ${esc(run.startAreaName || run.startArea || "mid-campaign")}</b></div>`;
    summary += `<div class="kv"><span>Level</span><b>${esc(run.level ?? "–")}<small>${esc(run.class || "")}</small></b></div>`;
    summary += `<div class="kv"><span>Deaths</span><b class="${run.deaths ? "bad" : ""}">${esc(run.deaths ?? 0)}<small>${esc(run.deathsThisAct ?? 0)} this act</small></b></div>`;
    summary += `<div class="kv"><span>Best for this act</span><b>${run.best ? clock(run.best) : "–"}</b></div>`;
    if (run.label) summary += `<div class="kv"><span>Label</span><b class="txt">${esc(run.label)}</b></div>`;
    summary += `</div>`;
  } else {
    summary += `<div class="empty">No run active. A run starts by itself when a new character enters the first zone.</div>`;
  }
  summary += `<div class="sp"></div><div class="btns"><button class="btn" data-action="start">Start a new run</button>${run ? `<button class="btn bad hold" data-hold="stop" title="Press and hold to stop the run"><i></i><span>Hold to stop run</span></button>` : ""}</div>`;

  // In a hub town the islands still to do come as one group, any order, lowest level first.
  const grouped = (st.nextZones || []).filter((z) => z.anyOrder);
  const next = grouped.length ? (st.nextZones || []) : (st.nextZones || []).slice(0, 3);
  let middle = `<div class="lab">${grouped.length ? `Next up · ${grouped.length} island${grouped.length === 1 ? "" : "s"} in any order` : "Next up"}</div>`;
  // The first zone is marked: in dimmed town it stays at medium brightness (style.css).
  const zoneRow = (z, i) => `<div class="nz${z.anyOrder ? " anyo" : ""}${i === 0 ? " first" : ""}"><div class="n">${esc(z.name)}${z.areaLevel ? ` <small>${esc(z.areaLevel)}</small>` : ""}</div>${z.objective && !grouped.length ? `<div class="o">${esc(z.objective)}</div>` : ""}</div>`;
  middle += next.length
    ? `<div>${next.map(zoneRow).join("")}</div>${st.orderHint ? `<p class="ohint">${esc(capital(st.orderHint))}</p>` : ""}`
    : `<div class="empty">${esc(st.objective || "Nothing queued. Take a breath.")}</div>`;
  // After the known campaign there is no next zone to queue: the campaign card takes its place.
  if (st.campaign && st.campaign.show) middle = campaignCardHtml(st);
  // With permanent upgrades from the server the act's list is behind its one-line summary here too.
  const pending = st.upgrades ? [] : (st.sideBosses || []).filter((b) => b.status !== "done" && tracked(b)).slice(0, 4);
  if (st.upgrades) middle += `<div class="pend">${actLineHtml({ ...st, layout: null })}${actOpen ? upgradesHtml(st) : ""}</div>`;
  if (pending.length) {
    middle += `<div class="pend"><div class="labs"><span class="lab">Side bosses still open</span><span class="fine">tap when done</span></div>${pending.map((b) => `<div class="row" data-boss="${esc(b.name)}" data-to="confirmed"><b>${esc(b.name)}</b><span>${esc([b.zone, b.progress === "encountered" ? "met" : "", gemCount(b) ? gemWord(b) : ""].filter(Boolean).join(" · "))}</span><em>${esc(b.reward || "")}</em></div>`).join("")}</div>`;
  }

  const rewards = (st.rewardsToCollect || []).slice(0, 5);
  // A round-trip link due in this town is in the same list, with its glyph and its step.
  // The first errand is the one thing to do in town: an amber slab across the page under the timers,
  // its words the largest type on the screen (two lines at most), the quest and step small under
  // them. Any further ones are amber rows beneath it, a size smaller: each is a thing to do here.
  const heroRow = (w, small) => {
    const attrs = w.chain ? `data-chain="${esc(w.chain)}" data-link="${w.link}"` : `data-boss="${esc(w.name)}" data-to="collected"`;
    const sub = w.chain ? `${w.name} · step ${w.index} of ${w.total}` : [w.status === "encountered" ? "Met, unconfirmed" : "", w.name, w.zone].filter(Boolean).join(" · ");
    return `<div class="chero${small ? " sm" : ""}" ${attrs}>${icon(w.chain ? "trip" : "boon")}<div class="chx"><b>${esc(w.reward || "Reward")}</b><span>${esc(sub)}</span></div></div>`;
  };
  const collect = rewards.length
    ? `<section class="collect" aria-label="Collect before you leave"><div class="labs"><span class="lab warn">Collect before you leave</span><span class="fine">tap when done</span></div>${heroRow(rewards[0])}${rewards.length > 1 ? `<div class="chrest">${rewards.slice(1).map((w) => heroRow(w, true)).join("")}</div>` : ""}</section>`
    : "";
  // With an exported build plan the right-hand column says what it wants at this level; without one
  // the column keeps its placeholder.
  // Missed upgrades still worth a trip back, with what it costs from here (town only, never the field).
  const backRows = goBackHtml(st.goBack, true);
  const back = backRows ? `<div class="labs"><span class="lab">Worth going back?</span><span class="fine">× if not</span></div>${backRows}` : "";
  const planned = planCardHtml(st, !!back);
  // A finished item check takes the right-hand column until it is closed.
  const right = itemCheck && itemCheck.checked
    ? itemCheckHtml(itemCheck)
    : `${back}${planned || (back ? "" : `<div class="lab">Checked item</div><div class="later"><b>Nothing checked yet</b><span>The verdict on a checked item shows here.</span></div>`)}`;
  // What to collect comes straight under the timers at every size, full width above the columns.
  return `${heroHtml(st)}${collect}${vendor}${itemCheckBarHtml()}<div class="cols town${planOf(st) ? " planned" : ""}"><div class="col">${summary}</div><div class="col">${middle}</div><div class="col">${right}</div></div>${footHtml(st, true)}`;
}

// ---------- item check ----------

// The row with the button and the one-line verdict.
function itemCheckBarHtml() {
  const c = itemCheck;
  let line = `<span class="hint">Ctrl+C an item in the game, then tap.</span>`;
  if (checking) line = `<span class="hint">Checking…</span>`;
  else if (c && c.checked === false) line = `<span class="hint warn">${esc(c.error)}. ${esc(c.hint || "")}</span>`;
  else if (c && c.verdict) line = `<b class="verdict ${esc(c.verdict.action)}">${esc(c.verdict.label)}</b><span class="reason">${esc(c.verdict.reason)}</span>`;
  return `<section class="item-check" aria-label="Item check"><span class="lab">Item check</span><div class="ic-line">${line}</div><button class="btn" data-action="check-item"${checking ? " disabled" : ""}>Check copied item</button></section>`;
}

function number(value) {
  return Math.abs(value) >= 100 ? Math.round(value).toLocaleString() : String(Math.round(value * 10) / 10);
}

function changeText(row) {
  const sign = row.delta > 0 ? "+" : "";
  if (/Resist$/.test(row.key)) return `${sign}${number(row.delta)} → ${number(row.after)}%`;
  return `${sign}${number(row.delta)}<small>${sign}${esc(row.percent)}%</small>`;
}

// The full answer: the item, the searches it lights up, the build change and the notes.
function itemCheckHtml(c) {
  const item = c.item || {};
  const title = [item.name, item.base].filter(Boolean).join(" · ") || "Item";
  const facts = [item.rarity, item.itemClass, item.itemLevel ? `item level ${item.itemLevel}` : "", item.corrupted ? "corrupted" : ""].filter(Boolean).join(" · ");
  const mods = (item.mods || []).map((m) => `<li class="${m.understood === false ? "unsup" : ""}">${esc(m.line)}</li>`).join("");
  const unsupported = item.unsupported && item.unsupported.length
    ? `<div class="ic-note">PoB cannot parse ${item.unsupported.length === 1 ? "this line" : "these lines"}: ${esc(item.unsupported.join("; "))}</div>` : "";
  const hits = (c.searches || []).filter((s) => s.matched);
  const searches = hits.length ? hits.map((s) => `<li>${esc(s.name)}</li>`).join("") : `<li class="none">No companion search matches</li>`;
  let build = "";
  if (c.build) {
    const rows = (c.build.changes || []).filter((r) => r.delta);
    build = `<div class="ic-sub">If equipped${c.build.slot ? ` · ${esc(c.build.slot)}` : ""}</div>` + (rows.length
      ? rows.map((r) => `<div class="kv"><span>${esc(r.label)}</span><b class="${r.delta > 0 ? "up" : "down"}">${changeText(r)}</b></div>`).join("")
      : `<div class="ic-note">No change to DPS, EHP, life, energy shield or resistances</div>`);
  }
  const notes = (c.notes || []).map((n) => `<div class="ic-note">${esc(n)}</div>`).join("");
  return `<div class="labs"><span class="lab">Item check</span><button class="btn quiet" data-action="close-check">Close</button></div>
    <div class="ic"><div class="ic-title">${esc(title)}</div><div class="ic-facts">${esc(facts)}</div>
    <ul class="ic-mods">${mods}</ul>${unsupported}
    <div class="ic-sub">Lights up</div><ul class="ic-hits">${searches}</ul>${build}${notes}</div>`;
}

// ---------- run report ----------

function runTitle(run) {
  return run.label || run.character || `Run ${run.id}`;
}

function day(epoch) {
  if (!epoch) return "";
  return new Date(epoch * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

// The end-of-act card stays in the Run view after it leaves the Field view.
function lastActRun() {
  return state && state.lastAct ? `<div class="actrun">${actCardBody(state.lastAct, { dismiss: true, coachLimit: 2 })}</div>` : "";
}

function runHtml() {
  const active = state && state.run;
  // Start and Stop are apart, and Stop needs a press and hold (data-hold), so neither happens by a stray tap.
  const stopButton = active ? `<button class="btn bad hold" data-hold="stop" title="Press and hold to stop the run"><i></i><span>Hold to stop run</span></button>` : "";
  const buttons = `<div class="btns"><button class="btn" data-action="start">Start a new run</button>${report && !fixture ? `<button class="btn quiet" data-action="label">Rename</button>` : ""}</div>`;
  // The run being played ticks with the live clock (the same one as the header's Now), so the list never
  // shows a second, older time for it from when the list was fetched.
  const runTime = (r) => (active && r.id === state.run.id && r.status === "active" ? `<b data-timer="run">${clock(state.run.seconds)}</b>` : `<b>${clock(r.seconds)}</b>`);
  const list = (runs || []).length
    ? `<div class="runs">${runs.map((r) => `<button class="rr${r.id === reportId ? " cur" : ""}${r.status === "active" ? " act" : ""}" data-run="${esc(r.id)}"><div style="min-width:0"><div class="n">${esc(runTitle(r))}</div><div class="s">${esc([r.status === "active" ? "running now" : day(r.started), r.class, plural(r.deaths ?? 0, "death")].filter(Boolean).join(" · "))}</div></div>${runTime(r)}</button>`).join("")}</div>`
    : `<div class="empty">No runs recorded yet.</div>`;
  const foot = fixture || saving ? `<footer class="foot">${saveHtml()}${fixture ? `<div class="ex">example data</div>` : ""}</footer>` : "";

  if (!report) {
    const title = runs == null ? "Loading runs…" : "No finished run yet";
    const text = runs == null ? "" : "The report appears here when a run is stopped.";
    return `<header class="hero"><div class="zb"><div class="labrow"><span class="lab">Run report</span></div><div class="zone" data-fit="5.6,3.8">${title}</div></div></header>${lastActRun()}<div class="cols report"><div class="col"><div class="empty">${text}</div></div><div class="col"></div><div class="col"><div class="lab">All runs</div>${list}${buttons}</div></div>${foot}`;
  }

  const r = report, run = r.run || {};
  const deaths = r.deaths || [];
  const splits = r.splits || [];
  // The run being played: its headline numbers tick with the live clock and its projection is the
  // live one. A finished run shows its own figures and no prediction.
  const live = !!(state && state.run && run.id === state.run.id && run.status === "active");
  const proj = live ? state.run.projection : null;
  const where = ["Run report", run.character, run.class, run.partial ? "partial run" : "", run.status === "active" ? "still running" : day(run.ended || run.started)].filter(Boolean).join(" · ");

  // The headline: how far ahead or behind the baselines, the run time, and the predicted finish.
  // The headline in two lines read left to right: where the run is now against its baselines, and
  // where it is heading. Times are white, how far ahead or behind is coloured.
  const paceDelta = r.pace ? r.pace.delta : null;
  const lead = (label, time, words, cls, timers) => `<div class="lead"><span>${label}</span><b${timers ? ` data-timer="${timers[0]}"` : ""}>${time}</b><em class="${cls}"${timers ? ` data-timer="${timers[1]}"` : ""}>${words}</em></div>`;
  let leads = live
    ? lead("Now", "–", "–", "", ["run", "pacewords"])
    : lead("Total", clock(run.seconds), paceWords(paceDelta), paceDelta == null ? "none" : paceClass(paceDelta) === "good" || paceClass(paceDelta) === "bad" ? paceClass(paceDelta) : "");
  // One verdict leads, where the run is now (the screen's one ahead or behind figure). The finish is
  // the one at this run's own pace, white; the padded projection follows it in grey with its
  // assumption in words ("if the rest is 20% slower: +11:16"), so it never reads as a second verdict.
  if (proj && proj.run && (proj.run.pace != null || proj.run.eta != null)) {
    const padded = paddedWords(proj, proj.run);
    if (proj.run.pace != null) leads += lead("Finish", clock(proj.run.pace), ["at your pace", padded].filter(Boolean).join(" · "), "none proj");
    else leads += lead("Finish", clock(proj.run.eta), padded || "no baseline total", "none proj");
  } else if (r.sumOfBest) leads += lead("Sum of best", clock(r.sumOfBest), "", "");
  const hero = `<header class="hero runhead"><div class="zb"><div class="labrow"><span class="lab">${esc(where)}</span></div><div class="zone" data-fit="4.4,3">${esc(runTitle(run))}</div></div><div class="leads">${leads}</div></header>`;

  // Pace by act: each act's time against its baseline run (finished acts), or the time gained or lost
  // over its finished zones (the act being played); a tap picks the act for the split table.
  const pick = splits.find((s) => s.act === reportAct) || (live ? splits.find((s) => !s.finished) : null) || splits[splits.length - 1];
  const actRow = (s) => {
    const delta = s.delta == null ? `<em class="none">no baseline</em>` : `<em class="${paceClass(s.delta)}">${signed(s.delta)}</em>`;
    const sub = s.finished
      ? [s.campaignEnd ? "known campaign done" : "", s.baseline != null ? `baseline ${clock(s.baseline)}` : "", s.bestPossible != null ? `best possible ${clock(s.bestPossible)}` : ""]
      : [live ? "so far" : "not finished", s.delta != null ? "delta at this point" : "", s.baseline != null ? `baseline act ${clock(s.baseline)}` : ""];
    // The act being played ticks with the live act clock, as the run's Now does.
    const nowAct = live && !s.finished && state.run.actSeconds != null && (!state.run.splits || state.run.splits.act === s.title);
    const time = nowAct ? `<b data-timer="act">${clock(state.run.actSeconds)}</b>` : `<b>${clock(s.seconds)}</b>`;
    return `<button class="pact${s === pick ? " on" : ""}${s.finished ? "" : " open"}" data-ract="${esc(s.act)}"><div class="pa1"><span>${esc(s.title)}</span>${time}${delta}</div><div class="pa2">${esc(sub.filter(Boolean).join(" · "))}</div>${barHtml(s.zones, true)}</button>`;
  };
  // The acts the notes know are all finished: said once, with the later acts still ahead.
  const known = r.campaign ? `<div class="lab good">Known acts finished · ${esc(r.campaign.acts)} · ${esc(r.campaign.later)}</div>` : "";
  const left = `${known}<div class="lab">Pace by act</div><div class="pacts">${splits.length ? splits.map(actRow).join("") : `<div class="empty">No zones timed.</div>`}</div>${live ? predictHtml(proj) : ""}`;

  // The picked act zone by zone in racing colours, and its slowest zones against the baseline.
  const currentZone = live && state.run.splits ? state.run.splits.current : null;
  const zoneRows = (pick ? pick.zones : []).map((z) => {
    const now = z.area === currentZone;
    const done = z.status === "done" && !now;
    const delta = done && z.best != null ? z.seconds - z.best : null;
    const pb = done && z.record != null && z.seconds < z.record;
    const mark = upgradeMark(z.ups);
    return `<div class="sp${now ? " now" : done ? "" : " todo"}${mark ? " m-" + mark.status : ""}"${mark ? ` title="${esc(mark.tip.slice(3))}"` : ""}><span class="spn">${mark ? mark.html : "<i></i>"}${esc(z.shortName || z.name)}</span><b>${z.seconds != null ? clock(z.seconds) : "–"}</b><em class="${done ? zonePace(z) : ""}">${now ? "now" : delta != null ? signed(delta) : ""}</em><i class="pb">${pb ? "PB" : ""}</i></div>`;
  }).join("");
  const slow = (pick ? pick.zones : []).filter((z) => z.status === "done" && z.area !== currentZone && z.best != null && z.seconds > z.best).sort((a, b) => (b.seconds - b.best) - (a.seconds - a.best)).slice(0, 3);
  let middle = `<div class="lab">Splits · ${esc(pick ? pick.title : "")}</div><div class="sps">${zoneRows || `<div class="empty">No zones timed.</div>`}</div>`;
  if (pick && pick.coaching) middle += pick.coaching.length ? `<div class="sub">${coachHtml(pick.coaching, 3)}</div>` : `<div class="sub"><div class="lab">Where time went</div><div class="empty">No zone lost much against the baseline.</div></div>`;
  else middle += `<div class="sub"><div class="lab">Slowest against the baseline</div>${slow.length ? slow.map((z) => `<div class="kv noted"><span>${esc(z.shortName || z.name)}<small>${clock(z.seconds)} · baseline ${clock(z.best)}</small></span><b class="bad">+${clock(z.seconds - z.best)}</b></div>`).join("") : `<div class="empty">Every zone matched the baseline.</div>`}</div>`;

  // Upgrades and deaths per act, one line each.
  let right = `${stopButton ? `<div class="stoprow">${stopButton}</div>` : ""}<div class="lab">Upgrades and deaths</div><div class="uds">${splits.map((s) => {
    const ups = s.upgrades || { done: [], missed: [], todo: [] };
    const title = [ups.done.length ? `collected: ${ups.done.join(", ")}` : "", ups.missed.length ? `missed: ${ups.missed.join(", ")}` : "", ups.todo.length ? `to do: ${ups.todo.join(", ")}` : ""].filter(Boolean).join(" · ");
    return `<div class="ud" title="${esc(title)}"><span>${esc(s.title)}</span><b class="good">${icon("onlevel")}${ups.done.length}</b><b class="${ups.missed.length ? "bad" : "zero"}">${ups.missed.length} missed</b>${ups.todo.length ? `<b class="here">${ups.todo.length} to do</b>` : ""}<b class="${s.deaths ? "bad" : "zero"}">${s.deaths || 0} death${s.deaths === 1 ? "" : "s"}</b></div>`;
  }).join("")}</div>`;

  const town = r.town || {}, loading = r.loading || {}, gaps = r.unknownGaps || {};
  // Town is on top of the zone times; loading screens and AFK are shares of the times already shown.
  right += `<div class="sub"><div class="lab">Where else the time went</div><div>`;
  // The explanation sits under the name, so a long one never pushes the time out of the column.
  // Rows with nothing in them (no loading time logged, no town trip) are left out.
  const also = (name, note, seconds) => (seconds === 0 ? "" : `<div class="kv noted"><span>${name}<small>${esc(note)}</small></span><b>${seconds == null ? "–" : clock(seconds)}</b></div>`);
  right += also("Town", `${town.trips ?? 0} trip${town.trips === 1 ? "" : "s"}`, town.seconds);
  right += also("Loading", `${loading.screens ?? 0} screens · inside zone times`, loading.seconds);
  if (gaps.count) right += also("Log silent", "not counted · closed or idle", gaps.seconds);
  const afk = r.afk || {};
  if (afk.seconds >= 1) {
    const breaks = (afk.intervals || []).length;
    right += also("AFK", `${breaks} break${breaks === 1 ? "" : "s"} · inside the times`, afk.seconds);
  }
  if (deaths.length) {
    const places = {};
    for (const death of deaths) places[death.zone || death.area || "?"] = (places[death.zone || death.area || "?"] || 0) + 1;
    right += also("Deaths", Object.entries(places).map(([zone, count]) => `${zone}${count > 1 ? " ×" + count : ""}`).join(" · "), null).replace("<b>–</b>", `<b class="bad">${deaths.length}</b>`);
  }
  right += `</div></div>`;
  right += `<div class="sub" style="flex:1;min-height:0;display:flex;flex-direction:column"><div class="lab">All runs</div>${list}</div>${buttons}`;

  return `${hero}<div class="cols report"><div class="col">${left}</div><div class="col">${middle}</div><div class="col">${right}</div></div>${foot}`;
}

// The predicted finish of the act being played and of the run: the baseline's remaining zone times
// made worse by the server's factor, against the baseline's own totals, with the same at this run's
// own pace, and which parts had no baseline (sum of best instead).
function predictHtml(proj) {
  if (!proj || !proj.act) return `<div class="sub"><div class="lab">Predicted finish</div><div class="empty">Needs an earlier run that finished this act.</div></div>`;
  // The finish at this run's own pace leads in white; the padded projection is a grey line under it
  // that says its assumption. Neither is coloured: the run's one verdict is the lead line's.
  const row = (label, figure) => {
    const own = figure.pace != null;
    const time = own ? figure.pace : figure.eta;
    if (time == null) return "";
    const sub = [own ? "at your pace" : "", figure.baseline ? `baseline ${clock(figure.baseline)}` : "no baseline total"].filter(Boolean).join(" · ");
    // Without its own-pace figure the time shown is the padded one, and the grey line says so.
    const padded = paddedWords(proj, figure, true);
    return `<div class="kv noted"><span>${label}<small>${esc(sub)}</small></span><b>${clock(time)}</b></div>${padded ? `<p class="padx">${esc(padded)}</p>` : ""}`;
  };
  const fallback = [
    (proj.act.fallback || []).length ? "some zones of this act from sum of best" : "",
    (proj.run.fallbackActs || []).length ? `${proj.run.fallbackActs.join(", ")} from sum of best` : "",
    proj.run.missing ? `${proj.run.missing} act${proj.run.missing === 1 ? "" : "s"} with no time at all` : "",
  ].filter(Boolean);
  const note = fallback.join(" · ");
  return `<div class="sub pred"><div class="lab">Predicted finish</div>${row("This act", proj.act)}${row("Run", proj.run)}${note ? `<p class="fine">${esc(note)}</p>` : ""}</div>`;
}


// The padded projection in words, with its assumption: "if the rest is 20% slower: +11:16" against
// the baseline's total (or the finish time without one). `full` adds the finish time itself.
function paddedWords(proj, figure, full) {
  if (!figure || figure.eta == null) return "";
  const percent = Math.round(((proj.factor || 1) - 1) * 100);
  const assume = percent > 0 ? `if the rest is ${percent}% slower` : percent < 0 ? `if the rest is ${-percent}% faster` : "at the baseline's pace";
  const vs = figure.baseline ? signed(figure.eta - figure.baseline) : "";
  const value = full ? [clock(figure.eta), vs].filter(Boolean).join(" · ") : vs || clock(figure.eta);
  return `${assume}: ${value}`;
}

// ---------- drawing ----------

function autoView() {
  if (state?.game?.offline) return "desk";
  // Mapping: the Field view is the map card in a map and the Session and Trade panels in the hideout
  // (maps.js); the Stash searches stay one tab away. A trial, and its summary until closed, is the
  // Field view too (trials.js), in town as well.
  if (trialActive(state) || mapsActive(state)) return "field";
  return state && state.mode === "items" ? "items" : "field";
}

function currentView() {
  return override || autoView();
}

let dismissedPriceReload;
try { dismissedPriceReload = localStorage.getItem("companion.priceReloadDismissed"); } catch (_) { /* Storage is optional. */ }

function renderPriceReload(prompt) {
  const notice = $("price-reload");
  notice.hidden = !prompt || dismissedPriceReload === prompt.id;
  if (notice.hidden) return;
  const itemWord = prompt.count === 1 ? "item" : "items";
  $("price-reload-text").textContent = "Reload the item filter in Options > Game > Item Filter (" + prompt.count + " " + itemWord + " changed tier)";
  $("price-reload-dismiss").onclick = () => {
    dismissedPriceReload = prompt.id;
    try { localStorage.setItem("companion.priceReloadDismissed", prompt.id); } catch (_) { /* Storage is optional. */ }
    notice.hidden = true;
  };
}

function render() {
  renderPriceReload(state?.priceReload);
  const view = currentView();
  if (view !== "items" || !planOf(state)) planOpen = false;
  $("scr").dataset.view = view;
  const searchView = view === "searches" || (view === "items" && state?.mapping);
  $("scr").classList.toggle("show-searches", !!searchView);
  if (searchView) {
    openStash();
    if (!fixture) updateLastSearchSent(state?.lastSearchSent);
  }
  for (const tab of document.querySelectorAll(".tab")) tab.classList.toggle("on", tab.dataset.view === view);
  const auto = $("auto");
  auto.classList.toggle("manual", !!override);
  // The words sit in a span so a narrow top bar can keep only the coloured dot (fitTop).
  const autoWords = override ? "Manual · tap to return to Auto" : !state ? "Auto" : view === "desk" ? "Auto · Desk" : state.mode === "items" ? "Auto · in town" : "Auto · in a zone";
  auto.innerHTML = `<span>${esc(autoWords)}</span>`;
  auto.title = autoWords;
  const run = state && state.run;
  $("who").textContent = run ? [run.character || "New character", run.class, run.level ? `level ${run.level}` : ""].filter(Boolean).join(" · ") : "";
  // Unspent passive points, and with a build plan the node it takes next. A tap opens the plan in Items.
  // Weapon set points are their own pool, so they are counted apart and never shown as negative.
  const points = run && run.passivePoints ? run.passivePoints.unspent : 0;
  const setPoints = (run && run.passivePoints && run.passivePoints.weaponSet && run.passivePoints.weaponSet.unspent) || 0;
  const plan = planOf(state);
  const nextNode = plan && plan.passives.next[0];
  const setWords = setPoints > 0 ? `${setPoints} weapon set point${setPoints === 1 ? "" : "s"}` : "";
  $("points").hidden = !(points > 0 || setPoints > 0);
  const pointWords = !(points > 0) ? setWords
    : (nextNode ? `${points} point${points === 1 ? "" : "s"} → ${nextNode.name}` : `${points} unspent passive point${points === 1 ? "" : "s"}`) + (setWords ? ` · ${setWords}` : "");
  // A short form for a narrow top bar, in words as the Field tab's chips say them, one under the
  // other: "43 passives" over "8 weapon set".
  const pointShort = [points > 0 ? `<i>${points} passive${points === 1 ? "" : "s"}</i>` : "", setPoints > 0 ? `<i>${setPoints} weapon set</i>` : ""].join("");
  // And a bare one for the narrowest phones: "1+2" (shared points + weapon set points).
  const pointBare = [points > 0 ? points : "", setPoints > 0 ? setPoints : ""].filter(Boolean).join("+");
  $("points").innerHTML = `<span class="pts-full">${esc(pointWords)}</span><span class="pts-short">${pointShort}</span><span class="pts-bare">${esc(pointBare)}</span>`;
  $("points").title = pointWords;
  const quiet = gameQuiet();
  const chip = $("afk");
  chip.hidden = view === "desk" || !(quiet || (state && state.afk));
  chip.classList.toggle("quiet", quiet);
  if (quiet) {
    const last = Number(state.game.lastLine);
    const minutes = last > 1e9 && state.now ? Math.floor((state.now - last) / 60) : 0;
    chip.textContent = (state.game.process === true ? "Log quiet · game running" : state.game.process === false ? "Log quiet · game closed" : "Log quiet · game closed or idle") + (minutes >= 1 ? (minutes >= 120 ? ` ${Math.floor(minutes / 60)} h` : ` ${minutes} min`) : "");
  } else chip.textContent = "AFK";
  chip.classList.toggle("away", !quiet);
  $("scr").classList.toggle("away", !quiet && !!(state && state.afk));
  $("scr").classList.toggle("stale", view !== "desk" && quiet);
  // The whole background takes a dark tint for peripheral vision, by the verdict: red while under
  // the zone's level (from three levels), else amber while an upgrade here is still to do.
  const verdict = state && state.verdict;
  const trialView = view === "field" && trialActive(state);
  const under = view === "field" && !trialView && !!verdict && ["warn", "severe"].includes(verdict.severity);
  const todo = view === "field" && !trialView && !!verdict && verdict.kind === "collect";
  $("scr").classList.toggle("cue-under", under);
  $("scr").classList.toggle("cue-todo", todo && !under);
  // Points sit beside the level chip wherever the zone header shows (Field, and Items in town), and
  // in the top bar elsewhere, never in both.
  if (view === "field" || (view === "items" && !searchView)) $("points").hidden = true;
  const linkEl = $("link");
  linkEl.className = "link " + link;
  const linkWords = fixture ? "" : link === "live" ? "Live" : link === "down" ? "Reconnecting…" : "";
  linkEl.innerHTML = linkWords ? `<span>${linkWords}</span>` : "";
  linkEl.title = linkWords;
  if (view === "field") {
    const stale = state?.filterWarning?.kind === "stale"
      ? `<div class="filter-stale" role="status">${filterWarningHtml(state.filterWarning)}</div>` : "";
    setHtml("field", stale + (trialView ? trialFieldHtml() : mapsActive(state) ? mapsFieldHtml() : fieldHtml()));
  }
  else if (view === "items" && !searchView) setHtml("items", itemsHtml());
  else if (view === "run") setHtml("run", mapsRunHtml() + runHtml());
  renderDesk(view === "desk");
  renderVendorSheet(view === "items" && !searchView && !!state?.vendorSearch);
  $("scr").classList.toggle("trialmode", trialView);
  // The summary and the lobby's route plan are cards to read, not clocks.
  $("scr").classList.toggle("trialsum", trialView && state.trial.phase !== "live");
  $("scr").classList.toggle("mapping", view === "field" && !trialView && mapsActive(state));
  peripheral();
  tick();
  fit();
}

// The top bar is one row at every width. When its right-hand cluster does not fit, it gives way one
// step at a time, each step keeping the ones before: c1 drops the character line, c2 keeps only the
// Auto dot, c3 makes the sound button an icon, c4 shortens the points chip ("1 passive" over "2 weapon
// set"), c5 keeps
// only the connection dot, c6 tightens the tabs and c7 leaves the points chip its numbers ("1+2"). Anything still too long is cut with an ellipsis; the tabs never move.
const TOP_STEPS = 7; // c6 tightens the tabs, c7 leaves the points chip its bare numbers
function fitTop() {
  const top = document.querySelector(".top");
  const right = top && top.querySelector(".topr");
  if (!right || !right.offsetParent) return;
  for (let level = 0; level <= TOP_STEPS; level++) {
    for (let step = 1; step <= TOP_STEPS; step++) top.classList.toggle(`c${step}`, step <= level);
    // Fits when nothing runs past the cluster and nothing in it is cut short by its ellipsis.
    const cut = [...right.querySelectorAll("*")].some(
      (el) => el.offsetParent && el.clientWidth && el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).textOverflow === "ellipsis"
    );
    // Measured from the boxes, not scrollWidth: a control's 44 px hit area (::after) may reach past the edge.
    const shown = [...right.children].filter((el) => el.offsetParent && el.getBoundingClientRect().width);
    const edge = right.getBoundingClientRect().right;
    // An icon squeezed past the edge has no ellipsis to show it, so its own box counts too.
    const icons = [...right.querySelectorAll(".ico")].filter((el) => el.getBoundingClientRect().width);
    if (!cut && [...shown, ...icons].every((el) => el.getBoundingClientRect().right <= edge + 1)) break;
  }
}

// Shrinks one-line headings until they fit, then loosens the step list if it is taller than its column.
// [box, its rows] for fit(): boxes that clip their lists at the bottom.
const CUT_ROWS = [
  // The Next and Then rows are cut one by one (not their box as a whole), so Next shows whenever it fits.
  [".main .aside", ".actline, .boss, .then, .tips p, .upr, .upe, .upf"],
  [".main .left", ".step, .more, .then, .stepx"],
  [".plan", ".pn, .pg"],
  [".gslot", ".trk, .tra"],
  [".sps", ".sp"],
  [".cols .col", ".kv, .pend .row, .rew, .nz, .pact, .gb, .btns > .btn, .pend .actline, .later"],
  [".hide2 .sells", ".srow"],
];

function fit() {
  fitTop();
  fitTrialNames();
  // The header's chip row is one line: on a narrow screen the chips that do not fit are left out
  // whole, the trial chip first (it is also in the strip behind Details), never cut through.
  for (const row of document.querySelectorAll(".hero .labrow")) {
    const chips = [...row.querySelectorAll(":scope > .trchip"), ...row.querySelectorAll(":scope > .xp:not(.off)")];
    for (const chip of chips) chip.style.display = "";
    // The trial chip first shortens to its crown and the key it needs ("Barya"), then gives way.
    const trial = row.querySelector(":scope > .trchip");
    if (trial) trial.classList.remove("short");
    if (trial && row.scrollWidth > row.clientWidth + 1) trial.classList.add("short");
    while (chips.length && row.scrollWidth > row.clientWidth + 1) chips.shift().style.display = "none";
  }
  // The act's upgrade line says "Act IV" instead of "Act IV upgrades" where its counts need the room.
  for (const line of document.querySelectorAll(".actup")) {
    line.classList.remove("tight");
    if (line.offsetParent && line.scrollWidth > line.clientWidth + 1) line.classList.add("tight");
    else if (line.offsetParent && [...line.querySelectorAll("b, .lab")].some((b) => b.scrollWidth > b.clientWidth + 1)) line.classList.add("tight");
  }
  // A phone's step row shows up to two more steps under its first while the screen has room for them;
  // they give way from the last, so the screen never scrolls for them.
  const extra = [...document.querySelectorAll(".detailsbtn .dl.dl2")];
  for (const el of extra) el.hidden = false;
  const screen = $("scr");
  while (extra.length && extra[0].offsetParent && screen.scrollHeight > screen.clientHeight + 1) extra.pop().hidden = true;
  for (const el of document.querySelectorAll("[data-fit]")) {
    if (!el.offsetParent) continue;
    const [max, min] = el.dataset.fit.split(",").map(Number);
    el.classList.remove("wrap");
    let size = max;
    el.style.fontSize = size + "em";
    while (el.scrollWidth > el.clientWidth + 1 && size > min) {
      size = Math.max(min, Math.round((size - 0.2) * 10) / 10);
      el.style.fontSize = size + "em";
    }
    if (el.scrollWidth > el.clientWidth + 1) el.classList.add("wrap");
  }
  // The current zone's segment is made wide enough for its label, the zone's short name, as long as
  // that takes no more than a quarter of the bar; the other segments give up the room between them.
  // On a narrow bar (a phone) it may take up to two fifths; a name still longer than that is cut with
  // an ellipsis, so the current segment never stands empty.
  for (const label of document.querySelectorAll(".bar:not(.mini) .seg.current .sl")) {
    const seg = label.parentElement;
    seg.style.minWidth = "";
    label.classList.remove("off", "ell");
    const whole = label.scrollWidth;
    const wanted = whole + 22;
    const bar = seg.parentElement.clientWidth;
    const share = bar < 600 ? 0.4 : 0.25;
    if (whole && wanted > seg.clientWidth) seg.style.minWidth = Math.min(wanted, bar * share) + "px";
    if (whole && wanted > seg.clientWidth + 1) label.classList.add("ell");
  }
  // Any other split bar segment shows its label only when the whole label fits inside it.
  for (const label of document.querySelectorAll(".seg:not(.current) .sl")) {
    const room = label.parentElement.clientWidth;
    if (room) label.classList.toggle("off", label.offsetWidth > room - 8);
  }
  // The note under the sketch is made of parts, the exit rule first. A part that would be cut off is
  // left out whole, last part first, so the note never ends in the middle of a sentence it could finish.
  for (const note of document.querySelectorAll(".mapf .note")) {
    const parts = [...note.children];
    for (const part of parts) part.hidden = false;
    while (parts.length > 1 && note.scrollHeight > note.clientHeight + 1) parts.pop().hidden = true;
  }
  // The footer is one line. When something in it is cut short, the filter's next change gives way; the
  // line about the build is cut short itself only when the footer is still too long without that.
  for (const foot of document.querySelectorAll(".foot")) {
    if (!foot.offsetParent) continue;
    foot.classList.remove("tight");
    const change = foot.querySelector(".nx");
    if (change) {
      change.hidden = false;
      change.hidden = [...foot.querySelectorAll(".shrink")].some((part) => part.scrollWidth > part.clientWidth + 1);
    }
    if (foot.scrollWidth > foot.clientWidth + 1) foot.classList.add("tight");
    // A part squeezed narrower than its own label says nothing readable: it is left out whole (the
    // filter after a warning about the filter, on a narrow footer) instead of showing a sliver.
    for (const part of foot.querySelectorAll(".shrink")) {
      part.style.display = "";
      const label = part.querySelector(".lab");
      if (label && part.clientWidth < label.offsetWidth) part.style.display = "none";
    }
  }
  // The build plan never scrolls, and its sections are in order of how soon they matter. When it is
  // taller than its column, the sections after the new gems are left out, last first; then the list of
  // new gems gives up entries from its end, down to one, and says how many; then more sections go.
  for (const card of document.querySelectorAll(".plan:not(.open)")) {
    if (!card.offsetParent) continue;
    for (const el of card.querySelectorAll("[hidden]")) el.hidden = false;
    // The row that opens the whole gem list takes room only once the list has been cut.
    for (const more of card.querySelectorAll(".pmore")) more.hidden = true;
    const fits = () => card.scrollHeight <= card.clientHeight + 1;
    const parts = [...card.children];
    const gemsAt = parts.findIndex((part) => part.querySelector(".pgs"));
    while (gemsAt >= 0 && parts.length > gemsAt + 1 && !fits()) parts.pop().hidden = true;
    for (const list of card.querySelectorAll(".pgs")) {
      const rows = [...list.children], more = list.nextElementSibling;
      let left = 0;
      const say = () => {
        more.hidden = !left;
        more.firstElementChild.textContent = left ? `+${left} more` : "";
      };
      say();
      while (rows.length > 1 && !fits()) {
        rows.pop().hidden = true;
        left++;
        say();
      }
    }
    while (parts.length > 1 && !fits()) parts.pop().hidden = true;
  }
  const main = document.querySelector("#field .main");
  const left = main && main.querySelector(".left");
  if (left && left.offsetParent) {
    const more = left.querySelector(".more");
    // Under the glance tiles the row that opens the whole list counts the steps left out instead.
    const stepx = stepsOpen ? null : left.querySelector(".stepx");
    const sayRest = (hidden) => {
      if (!stepx) return;
      const rest = Number(stepx.dataset.rest || 0) + hidden, done = Number(stepx.dataset.done || 0);
      stepx.textContent = restWords(rest, done);
      stepx.hidden = !rest && !done;
    };
    for (const cut of left.querySelectorAll(".step.cut")) cut.classList.remove("cut");
    if (more) more.hidden = true;
    sayRest(0);
    // The sketch beside or under the list is shown whole or not at all: under a portrait screen's
    // list it needs a fifth of the screen's height, which the list makes room for by getting denser
    // (folding the steps done into one line); when even that leaves too little, it is left out.
    const map = main.querySelector(":scope > .map");
    const board = map && map.querySelector(".board");
    if (map) map.hidden = false;
    const roomy = () => !board || map.hidden || board.getBoundingClientRect().height >= Math.max(180, innerHeight / 5);
    const fits = () => left.scrollHeight <= left.clientHeight + 1;
    // From the density that hides the steps done, one line counts them ("3 done").
    const doneLine = left.querySelector(".donel");
    const doneCount = left.querySelectorAll(".step.done:not(.skipped)").length;
    if (doneLine) doneLine.textContent = `${doneCount} done`;
    const densify = () => {
      for (let density = 0; density <= 6; density++) {
        main.dataset.d = density;
        if (doneLine) doneLine.hidden = !(density >= 4 && doneCount);
        if (fits() && roomy()) break;
      }
    };
    densify();
    if (!roomy()) {
      map.hidden = true;
      densify();
    }
    // Still too tall at the last level: nothing scrolls, so the list is cut from the end instead and
    // a line says how many steps are left out. They come back into view as the steps before them are done.
    if (more && !fits()) {
      // The steps after the current one, in list order; some sit inside a group of their own.
      const all = [...left.querySelectorAll(".step")];
      const from = all.findIndex((el) => el.classList.contains("current"));
      const rows = from < 0 ? [] : all.slice(from + 1).filter((el) => !el.classList.contains("go"));
      if (!stepx) more.hidden = false;
      let hidden = 0;
      while (rows.length && !fits()) {
        // The act boss's step goes last: it is what the zone leads to.
        let k = rows.length - 1;
        while (k > 0 && rows[k].dataset.kind === "boss") k--;
        rows.splice(k, 1)[0].classList.add("cut");
        more.textContent = `+ ${++hidden} more step${hidden === 1 ? "" : "s"}`;
        sayRest(hidden);
      }
      if (!hidden) more.hidden = true;
    }
  }
  // A Run view that scrolls (a portrait screen) ends its first screen on a section boundary: a
  // section the screen's lower edge would cut through starts just under that edge instead.
  const scr = $("scr");
  for (const sub of document.querySelectorAll("#run .sub[data-fold]")) {
    sub.style.marginTop = "";
    delete sub.dataset.fold;
  }
  if (currentView() === "run" && scr.scrollHeight > scr.clientHeight + 1) {
    const origin = scr.getBoundingClientRect().top - scr.scrollTop;
    for (const sub of document.querySelectorAll("#run .sub")) {
      const box = sub.getBoundingClientRect();
      const y = box.top - origin;
      if (y < scr.clientHeight && y + box.height > scr.clientHeight) {
        sub.style.marginTop = `${parseFloat(getComputedStyle(sub).marginTop) + scr.clientHeight - y}px`;
        sub.dataset.fold = "1";
        break;
      }
    }
  }
  // The bands ready to sell give up whole rows from the end when the Trade panel is short, and a
  // last line says how many are not shown.
  for (const sells of document.querySelectorAll(".hide2 .sells")) {
    const rows = [...sells.querySelectorAll(".srow")];
    const more = sells.querySelector(".smore");
    for (const row of rows) row.hidden = false;
    if (!more) continue;
    more.hidden = true;
    if (!sells.offsetParent) continue;
    const fits = () => sells.scrollHeight <= sells.clientHeight + 1;
    let left = 0;
    while (rows.length > 1 && !fits()) {
      rows.pop().hidden = true;
      left++;
      more.hidden = false;
      more.textContent = `+${left} more ready to sell`;
    }
  }
  // A list in a box that clips (the zones after this one, the split table, a town column, the steps)
  // shows whole rows only: a row the box would cut through is hidden but keeps its place, so nothing
  // under or beside it moves. Last, once the step list has found its density.
  for (const [box, rows] of CUT_ROWS) {
    for (const el of document.querySelectorAll(box)) {
      const list = [...el.querySelectorAll(rows)];
      for (const row of list) row.style.visibility = "";
      if (!el.offsetParent || getComputedStyle(el).overflowY !== "hidden") continue;
      const bottom = el.getBoundingClientRect().bottom;
      for (const row of list) if (row.getBoundingClientRect().bottom > bottom + 1) row.style.visibility = "hidden";
    }
  }
}

// The game is closed or its log has gone quiet: timers stop ticking and the screen says so.
function gameQuiet() {
  return !!(state && state.game && state.game.running === false);
}

function tick() {
  if (!state) return;
  if (currentView() === "desk") tickDesk();
  const drift = gameQuiet() ? 0 : (Date.now() - receivedAt) / 1000;
  paceTick(drift);
  // The page dims again a minute after a tap woke it, and the edge flash ends on its own.
  $("scr").classList.toggle("dim", dimmed());
  $("scr").classList.toggle("flash", Date.now() < flashUntil);
  const run = state.run;
  const zone = state.zoneSeconds != null ? state.zoneSeconds + drift : null;
  const act = run && run.actSeconds != null ? run.actSeconds + drift : null;
  const total = run && run.seconds != null ? run.seconds + drift : null;
  // AFK time counts in every timer; while AFK its share grows with them.
  const away = state.afk ? drift : 0;
  const afkText = (seconds) => (seconds != null && seconds + away >= 1 ? `AFK ${clock(seconds + away)}` : "");
  const delta = liveDelta(state, drift);
  const here = splitsOf(state).find((z) => z.status === "current");
  const over = run && run.best && act != null && act > run.best;
  const zoneBest = run && run.versusBest ? run.versusBest.zoneBest : null;
  const zoneDelta = zoneBest != null && zone != null ? zone - zoneBest : null;
  let shape = "";
  for (const el of document.querySelectorAll("[data-timer]")) {
    const kind = el.dataset.timer;
    let text = "";
    if (kind === "segfill") {
      // The current zone's segment fills up to its best time, then turns red.
      const spent = here ? (here.seconds || 0) + drift : 0;
      const share = here && here.best > 0 ? Math.min(1, spent / here.best) : 0;
      const width = (share * 100).toFixed(1) + "%";
      if (el.style.width !== width) el.style.width = width;
      el.parentElement.classList.toggle("over", !!(here && here.best > 0 && spent > here.best));
      continue;
    }
    if (kind === "zone") text = clock(zone);
    else if (kind === "mapclock") text = mapTimer(el, kind, drift);
    else if (kind.startsWith("trial")) text = trialTimer(el, kind, drift);
    else if (kind === "delta") {
      text = delta == null ? "–" : signed(delta);
      const pace = paceClass(delta);
      for (const name of ["good", "bad", "even", "slow"]) el.classList.toggle(name, pace === name);
    }
    else if (kind === "pacechip" || kind === "pacewords") {
      // Ahead and behind are filled; on pace stays neutral, and no baseline is quiet small type.
      // In the Run view's lead line the verdict says it is about now, so a projection beside it
      // cannot read as a contradiction.
      // The chip beside the zone name says it is the whole run's, apart from the zone deltas under the strip.
      text = kind === "pacewords" ? paceWords(delta) + (delta != null ? " now" : "") : delta == null ? paceWords(delta) : `Run ${paceWords(delta).toLowerCase()}`;
      const pace = paceClass(delta);
      el.classList.toggle("good", pace === "good");
      el.classList.toggle("bad", pace === "bad");
      el.classList.toggle("none", delta == null);
    }
    else if (kind === "zoneafk") text = afkText(state.zoneAfkSeconds || 0);
    else if (kind === "actafk") text = afkText(run && run.actAfkSeconds != null ? run.actAfkSeconds : null);
    else if (kind === "runafk") text = afkText(run ? run.afkSeconds || 0 : null);
    else if (kind === "zonelab") {
      text = zoneDelta == null ? "" : signed(zoneDelta);
      const pace = paceClass(zoneDelta);
      for (const name of ["good", "bad", "even", "slow"]) el.classList.toggle(name, pace === name);
    }
    else if (kind === "run") text = clock(total);
    else if (kind === "act") text = clock(act);
    else if (kind === "actlab") {
      // Within EVEN seconds of the baseline's act time is level with it (yellow), past it is red.
      const gap = run && run.best && act != null ? act - run.best : null;
      text = !run || !run.best ? "" : gap >= -EVEN ? signed(gap) : `best ${clock(run.best)}`;
      el.classList.toggle("bad", gap != null && gap > EVEN);
      el.classList.toggle("even", gap != null && Math.abs(gap) <= EVEN);
    }
    if (el.textContent !== text) el.textContent = text;
    if (el.matches(".big, .mclock, .pchip, .lead b, .tm-clock, .tm-big")) holdWidth(el, text);
    shape += text.length + ",";
  }
  // A timer that gained a digit changes how much room the zone name has.
  if (shape !== timerShape) {
    timerShape = shape;
    fit();
  }
}

// Large timers use proportional figures, so two 1s never stand apart ("1 1"); to keep them from
// changing width every second, each holds a minimum width: its text with every digit replaced by the
// widest digit, measured once per shape ("0:00", "00:00") and font size.
function holdWidth(el, text) {
  const shape = text.replace(/\d/g, "0");
  // Measured again once it is shown, at another size, or after the web fonts have loaded.
  const key = `${shape}|${getComputedStyle(el).fontSize}|${el.offsetParent ? 1 : 0}|${document.fonts ? document.fonts.status : ""}`;
  if (el.dataset.hold === key) return;
  el.dataset.hold = key;
  if (!/\d/.test(shape) || !el.offsetParent) {
    el.style.minWidth = "";
    return;
  }
  const probe = document.createElement("span");
  probe.style.cssText = "position:absolute;visibility:hidden;white-space:nowrap;left:0;top:0";
  el.appendChild(probe);
  let widest = 0;
  for (const digit of "0123456789") {
    probe.textContent = shape.replace(/0/g, digit);
    widest = Math.max(widest, probe.getBoundingClientRect().width);
  }
  probe.remove();
  const box = getComputedStyle(el);
  const pad = parseFloat(box.paddingLeft) + parseFloat(box.paddingRight);
  el.style.minWidth = `${Math.ceil(widest + (box.boxSizing === "border-box" ? pad : 0))}px`;
}

// ---------- actions ----------

// Sends a change. Resolves to the server's JSON answer, or null when the server refused the change
// or could not be reached; the save indicator says which. Nothing is sent again by itself.
async function post(path, body, what, copy = false) {
  if (fixture) return {};
  const show = (status, text) => showSaving(status, text, copy);
  show("pending", what);
  try {
    const response = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
    if (!response.ok) {
      let reason = `refused (${response.status})`;
      try {
        const data = await response.json();
        if (data && (data.error || data.detail)) reason = data.error || data.detail;
      } catch (_) { /* not JSON */ }
      show("failed", `${what}: ${reason}`);
      return null;
    }
    const data = await response.json().catch(() => ({}));
    show("saved", what);
    return data || {};
  } catch (_) {
    show("failed", `${what}: no connection`);
    return null;
  }
}

function showSaving(status, what, copy) {
  saving = { status, what, copy };
  clearTimeout(savingTimer);
  if (status === "saved") savingTimer = setTimeout(() => { saving = null; render(); }, 2500);
  render();
}

// A change the server did not take: show what the server last said instead of the hopeful version.
function restore() {
  if (serverState) state = serverState;
  render();
}

// Tapping a step marks it done, or not done again. The mark is kept for that step and wins over what
// the log says; the server's state then has the same marks.
async function tapStep(index) {
  if (!state || !state.steps || !state.steps[index]) return;
  const plain = (s) => (typeof s === "string" ? { text: s } : s);
  const step = plain(state.steps[index]);
  const done = step.status !== "done";
  state = { ...state, steps: state.steps.map((s, i) => (i === index ? { ...plain(s), status: done ? "done" : "todo" } : s)) };
  render();
  const saved = await post("/api/steps", { area: state.area, step: step.id ?? String(index), done }, done ? "step done" : "step reopened");
  if (!saved) restore();
}

// A round-trip link done by hand: the server keeps the mark and its next state moves the trip on.
async function tapChain(chain, link) {
  if (!state || !chain || Number.isNaN(link)) return;
  state = {
    ...state,
    chainLink: null,
    rewardsToCollect: (state.rewardsToCollect || []).filter((w) => !(w.chain === chain && w.link === link)),
  };
  render();
  const saved = await post("/api/chains", { chain, link, done: true }, "step done");
  if (!saved) restore();
}

// The player's word on a side boss: beaten (confirmed), its reward taken (collected), or not done
// after all (open). The server's next state has the real standing; this one only shows the tap now.
async function setBoss(name, to) {
  if (!state || !name) return;
  const undo = to === "open";
  const progress = to === "collected" ? "collected" : undo ? "open" : "confirmed";
  const mark = (b) => (b.name === name ? { ...b, status: undo ? (b.here ? "here" : "open") : "done", progress } : b);
  let upgrades = state.upgrades;
  if (upgrades) {
    const items = (upgrades.items || []).map(mark);
    const earlier = (upgrades.earlier || []).map((g) => ({ ...g, items: g.items.filter((item) => item.name !== name || undo) })).filter((g) => g.items.length);
    const count = (status) => items.filter((item) => item.status === status).length;
    upgrades = { ...upgrades, items, earlier, done: count("done"), open: count("open") + count("here"), missed: count("missed"), earlierMissing: earlier.reduce((sum, g) => sum + g.items.length, 0) };
  }
  state = {
    ...state,
    upgrades,
    sideBosses: (state.sideBosses || []).map((b) => (b.name === name ? { ...b, status: undo ? (b.here ? "here" : "pending") : "done", progress } : b)),
    rewardsToCollect: to === "collected" ? (state.rewardsToCollect || []).filter((w) => w.name !== name) : state.rewardsToCollect,
  };
  render();
  const saved = await post("/api/bosses", { name, status: to }, to === "collected" ? "reward collected" : undo ? "marked not done" : "marked done");
  if (!saved) restore();
}

async function loadRuns(pick) {
  if (fixture) return;
  try {
    runs = await (await fetch("/api/runs")).json();
    if (pick != null) reportId = pick;
    if (reportId == null || !runs.some((r) => r.id === reportId)) {
      // The run being played first: its pace so far and predicted finish; else the last finished one.
      const shown = runs.find((r) => r.status === "active") || runs.find((r) => r.status !== "active");
      reportId = shown ? shown.id : null;
    }
    report = reportId != null ? await (await fetch(`/api/runs/${reportId}`)).json() : null;
    reportAt = Date.now();
    if (report && report.error) report = null;
  } catch (_) {
    if (runs == null) runs = [];
  }
  render();
}

async function act(action) {
  if (action === "auto") {
    override = null;
    render();
  } else if (action === "plan") {
    // The points chip: the build plan is in the Items view.
    override = autoView() === "items" ? null : "items";
    render();
  } else if (action === "prefs") {
    prefsOpen = audible() ? !prefsOpen : prefsOpen;
    render();
  } else if (action === "sound-toggle") {
    prefs.on = !prefs.on;
    savePrefs();
    render();
  } else if (action === "fullscreen") {
    document.documentElement.requestFullscreen?.().catch(() => {});
    prefsOpen = false;
    render();
  } else if (action === "left-ok" && state && state.leftBehind) {
    dismissed.left = state.leftBehind.at;
    render();
  } else if (action === "left-done" && state && state.leftBehind) {
    const left = state.leftBehind;
    dismissed.left = left.at;
    for (const item of left.upgrades) await setBoss(item.name, "confirmed");
    render();
  } else if (action === "act-ok" && state && state.lastAct) {
    dismissed.act = state.lastAct.at;
    render();
  } else if (action === "details") {
    detailsOpen = !detailsOpen;
    render();
  } else if (action === "zone-ok") {
    zoneFlashUntil = 0;
    zoneFlashLeave();
  } else if (action === "start-ok") {
    startShown = true;
    render();
  } else if (action === "act-ups") {
    actOpen = !actOpen;
    render();
  } else if (action === "steps") {
    stepsOpen = !stepsOpen;
    render();
  } else if (action === "map") {
    mapOpen = !mapOpen;
    try { localStorage.setItem("companion.mapOpen", mapOpen ? "1" : "0"); } catch (_) { /* no storage */ }
    render();
  } else if (action === "plan-gems") {
    planOpen = !planOpen;
    render();
  } else if (action === "check-item") {
    // Reads the game's clipboard once, now, on the player's tap.
    if (checking) return;
    checking = true;
    render();
    const data = await post("/api/item-check", {}, "item check");
    checking = false;
    if (data && "checked" in data) itemCheck = data;
    render();
  } else if (action === "close-check") {
    itemCheck = null;
    render();
  } else if (action === "start") {
    if (state && state.run && !confirm("Start a new run? The current run is ended.")) return;
    // Never retried by itself: a second start would end the run the first one began.
    if (await post("/api/runs/start", {}, "new run")) loadRuns();
  } else if (action === "stop") {
    // Reached by holding the Stop button (data-hold), so no second question.
    const id = state && state.run ? state.run.id : null;
    if (await post("/api/runs/stop", {}, "stop run")) loadRuns(id);
  } else if (action === "fix") {
    fixing = true;
    pick = null;
    render();
  } else if (action === "fix-cancel") {
    fixing = false;
    render();
  } else if (action === "fix-ok" && state && state.layout && pick) {
    const exit = { ...(state.layout.exit || {}), direction: pick, confidence: "yours" };
    const area = state.area;
    state = { ...state, layout: { ...state.layout, exit } };
    fixing = false;
    render();
    if (!(await post("/api/notes", { area, exitAt: pick }, "exit"))) restore();
  } else if (action === "note" && state) {
    // A note that did not save is offered again, so the text is not lost.
    const note = prompt("One-line note for this zone", draftNote ?? state.yourNote ?? "");
    if (note == null) return;
    const text = note.trim().slice(0, 200);
    const area = state.area;
    state = { ...state, yourNote: text || null };
    render();
    if (await post("/api/notes", { area, note: text }, "note")) draftNote = null;
    else {
      draftNote = text;
      restore();
    }
  } else if (action === "label" && report && report.run) {
    const label = prompt("Label for this run", report.run.label || "");
    if (label == null) return;
    if (await post(`/api/runs/${report.run.id}/label`, { label }, "label")) loadRuns();
  }
}

document.addEventListener("click", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  if (!target) return;
  const board = fixing ? target.closest("svg.fixing") : null;
  if (board) {
    pick = nearestCompass(board, event);
    return render();
  }
  const step = target.closest("[data-step]");
  if (step) return tapStep(Number(step.dataset.step));
  const chain = target.closest("[data-chain]");
  if (chain && chain.dataset.link !== "") return tapChain(chain.dataset.chain, Number(chain.dataset.link));
  const boss = target.closest("[data-boss]");
  if (boss) return setBoss(boss.dataset.boss, boss.dataset.to);
  const tab = target.closest(".tab");
  if (tab) {
    override = tab.dataset.view === autoView() ? null : tab.dataset.view;
    if (tab.dataset.view === "run") loadRuns();
    return render();
  }
  const deskRun = target.closest("[data-desk-run]");
  if (deskRun) {
    override = "run";
    reportAct = null;
    loadRuns(Number(deskRun.dataset.deskRun));
    return render();
  }
  const row = target.closest("[data-run]");
  if (row) {
    reportAct = null;
    return loadRuns(Number(row.dataset.run));
  }
  const actRow = target.closest("[data-ract]");
  if (actRow) {
    reportAct = actRow.dataset.ract;
    return render();
  }
  const skip = target.closest("[data-goback]");
  if (skip) return hideGoBack(skip.dataset.goback);
  const vendorButton = target.closest("[data-vendor]");
  if (vendorButton) return vendorAct(vendorButton);
  const button = target.closest("[data-action]");
  if (button) act(button.dataset.action);
});

// ---------- peripheral: sound, warnings, dimming, pace bar, act card ----------
// For a tablet a metre or two away that the player mostly does not look at: short synthesized tones
// (no sound files) for the moments that matter, a screen-edge flash and banner when a zone is left
// with something still to do, a dimmed page in town or while away, a thick racing-coloured pace bar
// along the bottom, and a large card when an act ends.

const PREFS_KEY = "companion.sound";
const prefs = { on: true, volume: 0.5 };
// Until this device chooses, the server's defaults (companion.sound in the settings) apply.
let prefsChosen = false;
try {
  const saved = localStorage.getItem(PREFS_KEY);
  if (saved) { Object.assign(prefs, JSON.parse(saved)); prefsChosen = true; }
} catch (_) { /* defaults */ }
let audio = null; // made on the first tap: iPad Safari plays nothing before a user gesture
let prefsOpen = false;
let startShown = false; // the one-time "tap to start" overlay was answered
let flashUntil = 0; // the yellow edge after leaving a zone with something to do
let wakeUntil = 0; // a tap wakes a dimmed page for a minute
const dismissed = { left: null, act: null }; // the leftBehind.at / lastAct.at the player closed

function savePrefs() {
  prefsChosen = true;
  try { localStorage.setItem(PREFS_KEY, JSON.stringify(prefs)); } catch (_) { /* not kept */ }
}

// The first tap anywhere makes (or resumes) the audio context; a silent note completes the unlock
// on iOS. Without Web Audio the page simply stays silent.
function unlockAudio() {
  const Context = window.AudioContext || window.webkitAudioContext;
  if (!Context) return;
  try {
    if (!audio) {
      audio = new Context();
      const osc = audio.createOscillator(), gain = audio.createGain();
      gain.gain.value = 0;
      osc.connect(gain).connect(audio.destination);
      osc.start();
      osc.stop(audio.currentTime + 0.02);
    }
    if (audio.state === "suspended") audio.resume();
  } catch (_) {
    audio = null;
  }
}

function audible() {
  return !!(audio && audio.state === "running");
}

// Each sound is a few notes: [frequency, start, length, waveform]. Quiet, short and distinct: a rising
// two-note chime for something to do here, a bright ding for an upgrade the log announced, a low
// falling tone for leaving a zone with something still to do.
const SOUNDS = {
  todo: [[784, 0, 0.2], [1047, 0.13, 0.32]],
  collected: [[1319, 0, 0.14], [1760, 0.09, 0.45]],
  behind: [[247, 0, 0.32, "triangle"], [175, 0.22, 0.5, "triangle"]],
};

function play(name) {
  if (!prefs.on || !audible() || fixture) return;
  const start = audio.currentTime + 0.02;
  for (const [freq, at, length, type] of SOUNDS[name] || []) {
    const osc = audio.createOscillator(), gain = audio.createGain();
    osc.type = type || "sine";
    osc.frequency.value = freq;
    const peak = 0.22 * Math.max(0, Math.min(prefs.volume, 1));
    gain.gain.setValueAtTime(0.0001, start + at);
    gain.gain.exponentialRampToValueAtTime(Math.max(peak, 0.0002), start + at + 0.015);
    gain.gain.exponentialRampToValueAtTime(0.0001, start + at + length);
    osc.connect(gain).connect(audio.destination);
    osc.start(start + at);
    osc.stop(start + at + length + 0.05);
  }
}

function hereTodo(st) {
  return ((st && st.upgrades && st.upgrades.items) || []).some((item) => item.here && item.status !== "done");
}

function autoDone(st) {
  return new Set(((st && st.upgrades && st.upgrades.items) || []).filter((item) => item.status === "done" && item.auto).map((item) => item.name));
}

// Motion only for news: the widget that changed pulses once (NEWS_MS), nothing else moves.
const NEWS_MS = 600;
const ZONE_FLASH_MS = 4000; // the verdict takeover after a zone change, before it leaves
const ZONE_ENTER_MS = 220; // its entry: a fade and a slight scale-up
const ZONE_LEAVE_MS = 500; // its exit: the colour block moves into its tile
const ZONE_FADE_MS = 150; // entry and exit with reduced motion: a cross-fade only
const ZONE_EASE = "cubic-bezier(.2, .8, .2, 1)";
let zoneFlashShown = false; // the takeover is on screen (entering, holding or leaving)
let zoneFlashLeaving = false;
const news = {}; // data-news key -> until (ms)
let zoneFlashUntil = 0; // the full-screen zone name after a live zone change

function announce(...keys) {
  for (const key of keys) news[key] = Date.now() + NEWS_MS;
  setTimeout(render, NEWS_MS + 50);
}

// Which widgets changed between two states, for announce().
function newsOf(before, after) {
  const keys = [];
  if (after.area !== before.area) keys.push("zone", "hero", "dots", "exits", "here");
  const was = autoDone(before);
  if ([...autoDone(after)].some((name) => !was.has(name))) keys.push("here", "hero");
  if (after.area === before.area && ((after.exits || {}).found || 0) > ((before.exits || {}).found || 0)) keys.push("exits", "hero");
  // The level band pulses once when the deficit changes, not on every update.
  const level = (st) => `${st.run && st.run.levelState}|${st.verdict && st.verdict.level ? st.verdict.level.gap : ""}`;
  if (level(after) !== level(before)) keys.push("level", "hero");
  return [...new Set(keys)];
}

// What changed between two states that deserves a sound or a flash.
function react(before, after) {
  if (!before || !after || (before.run && after.run && before.run.id !== after.run.id)) return;
  const keys = newsOf(before, after);
  if (keys.length) announce(...keys);
  if (after.area !== before.area && after.zoneName && after.mode === "field") zoneFlashUntil = Date.now() + ZONE_FLASH_MS;
  const left = after.leftBehind;
  if (left && left.at !== (before.leftBehind && before.leftBehind.at) && dismissed.left !== left.at) {
    flashUntil = Date.now() + 4000;
    play("behind");
    setTimeout(render, 4100);
  } else if (after.area !== before.area && hereTodo(after)) {
    play("todo");
  }
  const was = autoDone(before);
  if ([...autoDone(after)].some((name) => !was.has(name))) play("collected");
}

// The sound button in the top bar: "Tap for sound" until audio is unlocked, then a speaker that opens
// a small panel (sound on or off, volume, full screen or the home-screen hint).
function prefsHtml() {
  const button = $("prefs");
  const ready = audible();
  // A grey speaker in the top bar; the first load asks once, full screen, for the tap that starts sound.
  button.innerHTML = `${icon(prefs.on && ready ? "speaker" : "muted")}`;
  button.title = ready ? (prefs.on ? "Sound on" : "Muted") : "Sound starts with a tap";
  const start = $("startover");
  if (start) {
    start.hidden = currentView() === "desk" || startShown || ready || !!fixture;
    if (!start.hidden) setHtml("startover", `<div class="stin" data-action="start-ok"><b>Tap to start</b><span>sound and keeping the screen on need one tap</span></div>`);
  }
  const panel = $("prefpanel");
  panel.hidden = !prefsOpen;
  if (!prefsOpen) return;
  const standalone = window.navigator.standalone === true || window.matchMedia("(display-mode: standalone)").matches;
  const full = document.fullscreenEnabled && !document.fullscreenElement;
  const screen = full ? `<button class="btn sm" data-action="fullscreen">Full screen</button>`
    : standalone ? "" : `<p>For full screen on an iPad: Share, then Add to Home Screen.</p>`;
  const awake = navigator.wakeLock ? "Screen stays on while this page is open." : "Screen kept on by a silent video (no Wake Lock here).";
  setHtml("prefpanel", `<button class="btn sm" data-action="sound-toggle">${prefs.on ? "Mute" : "Unmute"}</button><label>Volume <input id="volume" type="range" min="0" max="1" step="0.05" value="${prefs.volume}"></label>${screen}<p>${awake}</p>${notesHint()}`);
}

// Which patch the zone notes were written for, said in the settings only (never on the glance), with
// a note when the game data is newer.
function notesHint() {
  const hint = state && state.contentVersion;
  if (!hint || !hint.notesPatch) return "";
  return `<p class="fine">Notes are for ${esc(hint.notesPatch)}${hint.newer && hint.dataPatch ? ` · game data is ${esc(hint.dataPatch)}; zones and rewards the notes lack show as "no notes"` : ""}.</p>`;
}

// Town, hideouts, AFK and a quiet log dim the page to its timers; a tap wakes it for a minute.
function dimmed() {
  if (!state || currentView() === "desk" || Date.now() < wakeUntil || prefsOpen) return false;
  // A trial dims only while away; its summary is read once, in town too.
  if (trialActive(state)) return !!state.afk || gameQuiet();
  // The mapping hideout's Session and Trade panels are read between maps, so they are not dimmed.
  return (state.mode === "items" && !mapsActive(state)) || !!state.afk || gameQuiet();
}

// The warning about a zone left with something still to do sits in the page's flow right under the
// zone header (hero and strip), full width, so it never covers the zone's name. The views are redrawn
// from markup, which drops it from the view, so it is kept here and put back after each redraw.
const leftBar = $("leftbar");
function placeLeftBar(bar) {
  const shown = [...document.querySelectorAll(".scr > .view")].find((el) => getComputedStyle(el).display !== "none");
  const hero = shown && shown.querySelector(":scope > .hero, :scope > .mhero");
  if (hero) {
    // After the zone strip and the pace line under the header, when the view has them.
    let anchor = hero;
    const next = (el) => (el.nextElementSibling === bar ? bar.nextElementSibling : el.nextElementSibling);
    while (next(anchor) && next(anchor).matches(".bar, .eta")) anchor = next(anchor);
    if (anchor.nextElementSibling !== bar) anchor.after(bar);
  } else if (bar.parentElement !== $("scr")) {
    // A view without a zone header: the bar goes above the view, under the top bar.
    $("scr").insertBefore(bar, $("actcard"));
  }
}

function leftHtml() {
  const left = state && state.leftBehind;
  const bar = leftBar;
  if (!left || dismissed.left === left.at) {
    bar.hidden = true;
    return;
  }
  // The loss leads ("Missed +2 passives · Ogham Farmlands"): the upgrades left there, else the item,
  // the errand or the exit; whatever else was left follows in the smaller line.
  const exits = left.exits.map((name) => `exit to ${String(name).replace(/^The /, "")}`);
  const drops = (left.drops || []).map((item) => `${item} (drop)`);
  const links = (left.links || []).map((link) => `${link.do} (${link.quest} ${link.index}/${link.total})`);
  const ups = left.upgrades.map((item) => item.upgrade);
  const lead = ups.length ? `Missed ${ups.join(" · ")}` : drops.length ? `Missed ${drops.shift()}` : links.length ? `Not done: ${links.shift()}` : `Missed ${exits.shift()}`;
  const rest = [...exits, ...drops, ...links];
  const done = left.upgrades.length ? `<button class="btn sm" data-action="left-done">It's done</button>` : "";
  bar.hidden = false;
  // The banner is about a zone already left, so it is secondary to this zone's card: one line, the loss
  // and the zone, with a count of whatever else was left; the whole list is in its tooltip.
  const where = String(left.zoneName || "").replace(/^The /, "");
  const title = [`${lead} · ${where}`, rest.length ? `Also left: ${rest.join(" · ")}` : ""].filter(Boolean).join("\n");
  const html = `${icon("exit")}<div title="${esc(title)}"><b data-fit="2.6,2.2">${esc(lead)} · ${esc(where)}${rest.length ? `<small> · +${rest.length} more</small>` : ""}</b></div>${done}<button class="btn sm quiet" data-action="left-ok">OK</button>`;
  if (drawnHtml.leftbar !== html) {
    bar.innerHTML = html;
    drawnHtml.leftbar = html;
  }
  placeLeftBar(bar);
}

const ACT_CARD_SECONDS = 12; // the end-of-act card closes by itself, or on the next zone change
let actCardArea = null; // the zone the card was first shown in

// The end-of-act card: the act's time against its baseline large, then the timing that matters next,
// the run so far against the baselines and the predicted finish, then upgrades and deaths.
function actCardBody(last, opts = {}) {
  const delta = last.delta;
  const vs = delta == null ? "" : `<span class="acd ${paceClass(delta)}">${signed(delta)}</span>`;
  const ups = `${last.collected.length} of ${last.collected.length + last.missed.length}`;
  // Missed upgrades as red chips naming the zone each was in.
  const where = last.missedWhere || last.missed.map((upgrade) => ({ upgrade }));
  // A missed upgrade still worth a trip back (views.go_back) says the cost inside its chip.
  const backs = (last.goBack || []).filter((g) => !goBackHidden.includes(goBackKey(g.name)));
  const backOf = (item) => backs.find((g) => g.name === item.name);
  // Each on its own line under the upgrade count: "Missed +1 charm slot", the zone under it.
  const row = (item) => {
    const back = item.name ? backOf(item) : null;
    const zone = item.zoneName ? String(item.zoneName).replace(/^The /, "") : "";
    return `<div class="amiss${back ? " back" : ""}">${icon(item.kind || "boon")}<div class="amx"><b>Missed ${esc(item.upgrade)}</b>${zone ? `<span>${esc(zone)}</span>` : ""}${back ? `<em class="gbw">${esc(back.words)}</em>` : ""}</div></div>`;
  };
  const missed = where.length ? `<div class="amisses">${where.map(row).join("")}</div>` : "";
  const slow = last.slowest ? `<p>Slowest: ${esc(last.slowest.zoneName)} <span class="bad">+${clock(last.slowest.lost)}</span></p>` : "";
  const timing = [];
  // The act's own delta is the card's one ahead or behind figure. The run so far is its time only,
  // except on the campaign-done card, where the run against its baseline is the result.
  if (last.runSeconds != null) {
    timing.push(`<span><em>Run so far</em><b>${clock(last.runSeconds)}</b>${opts.campaign && last.runDelta != null ? `<small class="${paceClass(last.runDelta)}">${signed(last.runDelta)}</small>` : ""}</span>`);
  }
  // The campaign-done card has no finish left to predict: the run so far and the final act's time say it.
  // Otherwise the finish at this run's pace, white, with the padded projection and its assumption in grey.
  const proj = !opts.campaign && state && state.run && state.run.projection;
  if (proj && proj.run && (proj.run.pace != null || proj.run.eta != null)) {
    const own = proj.run.pace != null;
    const padded = paddedWords(proj, proj.run);
    timing.push(`<span><em>${own ? "Finish at your pace" : "Predicted finish"}</em><b>${clock(own ? proj.run.pace : proj.run.eta)}</b>${padded ? `<small class="padx">${esc(padded)}</small>` : ""}</span>`);
  }
  const base = last.baseline != null ? `<div class="actb">baseline ${clock(last.baseline)}</div>` : "";
  // Coaching (views.coaching) replaces the one slowest zone when the server sends it.
  const coach = last.coaching ? coachHtml(last.coaching, opts.coachLimit || 3) : slow;
  // Without chips naming them (an older server), the trips back are listed on their own.
  const back = last.missedWhere ? "" : goBackHtml(last.goBack, !!opts.dismiss);
  return `<div class="lab">${esc(last.title)} done</div><div class="act1"><b>${clock(last.seconds)}</b>${vs}</div>${base}${timing.length ? `<div class="act3">${timing.join("")}</div>` : ""}<div class="act2"><span>${icon("passives")}<b>${ups}</b> upgrades</span><span><b class="${last.deaths ? "bad" : ""}">${last.deaths}</b> ${last.deaths === 1 ? "death" : "deaths"}</span></div>${missed}${back}${coach}`;
}

// Where an act lost time against its baseline (views.coaching): the zone and the time lost, the
// reasons the log shows (or that it shows none) and one tip from the zone's notes.
function coachHtml(items, limit) {
  const rows = (items || []).slice(0, limit);
  if (!rows.length) return "";
  const row = (c) => `<div class="crow"><div class="cr1"><b>${esc(String(c.zoneName || "").replace(/^The /, ""))}</b><span class="clost bad">+${clock(c.lost)}</span></div><div class="cr2">${esc((c.reasons || []).length ? c.reasons.join(" · ") : "nothing in the log says why")}</div>${c.tip ? `<p class="ctip">${esc(c.tip)}</p>` : ""}</div>`;
  return `<div class="coach"><div class="lab">Where time went</div>${rows.map(row).join("")}</div>`;
}

// Missed upgrades worth a trip back (views.go_back): a calm suggestion with its cost from town. The ×
// hides one for the rest of the run on this device.
const GO_BACK_KEY = "companion.goBackHidden";
let goBackHidden = [];
try { goBackHidden = JSON.parse(localStorage.getItem(GO_BACK_KEY) || "[]"); } catch (_) { goBackHidden = []; }
function goBackKey(name) {
  return `${(state && state.run && state.run.id) ?? "-"}:${name}`;
}
function hideGoBack(name) {
  goBackHidden = [...goBackHidden.filter((key) => key !== goBackKey(name)), goBackKey(name)].slice(-50);
  try { localStorage.setItem(GO_BACK_KEY, JSON.stringify(goBackHidden)); } catch (_) { /* not kept */ }
  render();
}
function goBackHtml(items, dismissable) {
  const shown = (items || []).filter((g) => !goBackHidden.includes(goBackKey(g.name)));
  if (!shown.length) return "";
  const row = (g) => `<div class="gb">${icon(g.kind || "boon")}<div class="gbx"><b>${esc(g.upgrade)}</b><span>${esc(g.words)}</span></div>${dismissable ? `<button class="tiny gbx-x" data-goback="${esc(g.name)}" aria-label="Not worth it: hide">×</button>` : ""}</div>`;
  return `<div class="goback">${shown.map(row).join("")}</div>`;
}

// The known campaign done in the glance's one slot: the final act's time and the run so far against
// their baselines on one line (the full card is in the Items view).
function campaignSlotHtml(st) {
  const c = st.campaign;
  if (!c || !c.show) return "";
  const vs = (delta) => (delta != null ? ` <span class="${paceClass(delta)}">${signed(delta)}</span>` : "");
  const act = c.seconds != null ? `${esc(c.title)} ${clock(c.seconds)}${vs(c.delta)}` : "";
  const run = c.runSeconds != null ? `run ${clock(c.runSeconds)}${vs(c.runDelta)}` : "";
  return `<section class="gslot prep ready camp"><div class="lab">Known campaign done · ${esc(c.acts)}</div><div class="prow">${icon("onlevel")}<div class="prx"><b>${[act, run].filter(Boolean).join(" · ")}</b></div></div></section>`;
}

// Before an act boss (views.boss_prep): one line on the defence its notes say matters, against the
// build check. Calm unless something falls short; a boss without notes stays neutral. In the zone
// before the boss a trial being played keeps the slot.
function bossPrepHtml(st) {
  const prep = st.bossPrep;
  if (!prep || (prep.where === "before" && st.nextTrial && st.nextTrial.now)) return "";
  const kind = (prep.resists || [])[0] || "defences";
  const head = prep.where === "boss" ? "Act boss here" : "Act boss next";
  // What to do before the fight leads in large type ("Get cold resistance before Count Geonor"); the
  // figures behind it ("now: cold −12% · level 12 of 14") follow, readable. An older server sends
  // only its one line of words.
  const big = prep.headline || prep.words;
  // Under it one readable line: the figures ("now: cold −12% · boss target level 14, you're 12"); in
  // the zone before the boss, where the boss is first. In the boss's own zone that goes without saying.
  const where = prep.where === "boss" ? "" : `${head} · ${String(prep.zoneName || "").replace(/^The /, "")}`;
  const detail = [where, prep.headline ? prep.detail : ""].filter(Boolean).join(" · ") || head;
  return `<section class="gslot prep ${esc(prep.state)}"><div class="prow">${icon(kind)}<div class="prx"><b data-fit="3.1,2.4">${esc(big)}</b><span>${esc(detail)}</span></div></div></section>`;
}

// The known campaign done (views.campaign_summary): the final act and the whole run against their
// baselines, every upgrade of the acts collected or missed, and the deaths. It says "known": the acts
// after the notes are still ahead.
function campaignCardHtml(st) {
  const c = st.campaign;
  if (!c || !c.show) return "";
  const body = actCardBody({ ...c, title: c.title, runSeconds: c.runSeconds, runDelta: c.runDelta }, { campaign: true, dismiss: true });
  const total = c.runBaseline != null ? ` · run baseline ${clock(c.runBaseline)}` : "";
  return `<section class="actrun campaign"><div class="lab good">Known campaign done · ${esc(c.acts)}</div>${body}<div class="fine">${esc(c.later)}${esc(total)}</div></section>`;
}

function actCardHtml() {
  const card = $("actcard");
  const last = state && state.lastAct;
  const age = last && state.now ? state.now + (Date.now() - receivedAt) / 1000 - last.at : Infinity;
  if (last && !card.hidden && actCardArea && state.area !== actCardArea) dismissed.act = last.at; // the next zone closes it
  if (!last || dismissed.act === last.at || age > (fixture ? 30 : ACT_CARD_SECONDS) || currentView() !== "field") {
    card.hidden = true;
    actCardArea = null;
    return;
  }
  if (card.hidden) actCardArea = state.area;
  setTimeout(render, Math.max(ACT_CARD_SECONDS - age, 0) * 1000 + 50);
  card.hidden = false;
  setHtml("actcard", `<div class="acin" data-action="act-ok">${actCardBody(last, { coachLimit: 2 })}<em>tap to close</em></div>`);
}

// The pace bar: how far into the baseline's act time this act is, in racing colours (purple when
// the projection beats the best possible act). Updated every second from the live clock.
function paceTick(drift) {
  const bar = $("pace");
  const run = state && state.run;
  const pace = run && run.paceBar;
  if (!pace || run.actSeconds == null) {
    bar.hidden = true;
    return;
  }
  bar.hidden = false;
  const fill = Math.max(0, Math.min((run.actSeconds + drift) / pace.baseline, 1));
  const live = liveDelta(state, drift);
  const colour = pace.colour === "pb" ? "pb" : paceClass(live) || "even";
  const inner = bar.firstElementChild;
  const width = (fill * 100).toFixed(1) + "%";
  if (inner.style.width !== width) inner.style.width = width;
  bar.className = `pace ${colour}`;
  bar.title = `Act ${clock(run.actSeconds + drift)} of the baseline's ${clock(pace.baseline)}`;
}

// The zone-entry takeover: on a live zone change the zone's verdict fills the screen in its colour
// ("+2 passives" amber, "Farm at Keth" red, "No upgrade · 1 exit" grey) for a few seconds, then
// moves into the tile that keeps saying it. A tap closes it the same way. Only transform and opacity
// animate, so nothing under it is laid out again, and the page under it never moves.
function zoneFlashHtml() {
  const box = $("zoneflash");
  if (zoneFlashLeaving) return; // the exit runs to its end on its own
  const left = zoneFlashUntil - Date.now();
  const on = !!state && left > 0;
  if (!on) {
    if (zoneFlashShown) zoneFlashLeave();
    return;
  }
  const verdict = state.verdict || { headline: state.zoneName || "", tone: "calm" };
  box.className = `zoneflash tone-${verdict.tone || "calm"}`;
  const level = verdict.level && verdict.kind === "collect" && verdict.band ? `<em>${esc(verdict.level.words)}</em>` : "";
  // Several upgrades here: their glyphs in a row under the count, each in its state.
  const several = verdict.kind === "collect" && verdict.several
    ? `<span class="zchips">${verdict.several.items.map((item) => `<i class="zchip ${esc(item.status)}">${icon(item.kind || "boon")}</i>`).join("")}</span>`
    : "";
  setHtml("zoneflash", `<div class="zfbg"></div><div class="zfin" data-action="zone-ok">${verdict.headline === state.zoneName ? "" : `<span class="lab">${esc(state.zoneName || "")}</span>`}<b data-fit-flash>${esc(verdict.headline)}</b>${several}${level}</div>`);
  if (!zoneFlashShown) {
    zoneFlashShown = true;
    box.hidden = false;
    const frames = reducedMotion()
      ? [{ opacity: 0 }, { opacity: 1 }]
      : [{ opacity: 0, transform: "scale(.96)" }, { opacity: 1, transform: "none" }];
    box.style.willChange = "transform, opacity";
    box.animate(frames, { duration: reducedMotion() ? ZONE_FADE_MS : ZONE_ENTER_MS, easing: "ease-out" })
      .finished.then(() => { box.style.willChange = ""; }, () => {});
  }
  clearTimeout(zoneFlashHtml.timer);
  zoneFlashHtml.timer = setTimeout(render, left + 30);
}

function reducedMotion() {
  return !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
}

// The tile the verdict lands in: the upgrade tile for an upgrade here, the levelling band for farming,
// the exits tile for "No upgrade · N exits"; none (a fade only) for push on and visiting ahead, or
// when that tile is not on screen.
function zoneFlashTarget() {
  const verdict = state && state.verdict;
  if (!verdict || currentView() !== "field") return null;
  const field = $("field");
  let target = null;
  if (verdict.kind === "collect") target = field.querySelector(".tile.tzone");
  else if (verdict.kind === "farm-here" || verdict.kind === "farm-at") target = field.querySelector(".uband") || field.querySelector(".tile.tzone");
  else if (verdict.kind === "push" && /exit/i.test(verdict.headline || "")) target = field.querySelector(".tile.texit");
  if (!target) return null;
  const rect = target.getBoundingClientRect();
  const onScreen = rect.width > 0 && rect.height > 0 && rect.top >= 0 && rect.bottom <= innerHeight && rect.left >= 0 && rect.right <= innerWidth;
  return onScreen ? { el: target, rect } : null;
}

// The exit: the words fade, and the colour block moves and scales into its tile's exact box while it
// cross-fades into the tile under it (FLIP: measured once in a frame, then only transformed). Without
// a tile the whole takeover fades. With reduced motion it is a short cross-fade only.
function zoneFlashLeave() {
  const box = $("zoneflash");
  if (!zoneFlashShown || zoneFlashLeaving) {
    if (!zoneFlashShown) box.hidden = true;
    return;
  }
  zoneFlashLeaving = true;
  box.classList.add("leaving");
  const done = (target) => {
    box.hidden = true;
    box.classList.remove("leaving");
    // The exit's last frames are held (fill: forwards) until the box is hidden; drop them so the next
    // takeover starts from its own first frame.
    for (const animation of box.getAnimations({ subtree: true })) animation.cancel();
    for (const el of box.querySelectorAll("*")) el.style.willChange = "";
    box.style.willChange = "";
    zoneFlashShown = false;
    zoneFlashLeaving = false;
    if (target) {
      target.classList.remove("arrive");
      void target.offsetWidth; // restart the pulse if it ran before
      target.classList.add("arrive");
      setTimeout(() => target.classList.remove("arrive"), 500);
    }
    render();
  };
  requestAnimationFrame(() => {
    if (reducedMotion()) {
      box.animate([{ opacity: 1 }, { opacity: 0 }], { duration: ZONE_FADE_MS, easing: "linear", fill: "forwards" })
        .finished.then(() => done(null), () => done(null));
      return;
    }
    const bg = box.querySelector(".zfbg");
    const words = box.querySelector(".zfin");
    const found = zoneFlashTarget();
    const from = box.getBoundingClientRect();
    if (words) {
      // The words ride along toward the tile's centre, shrinking, and are gone before the block lands.
      let end = "scale(.94)";
      if (found) {
        const w = words.getBoundingClientRect(), to = found.rect;
        const k = Math.min(to.width / w.width, to.height / w.height, 1);
        end = `translate(${to.left + to.width / 2 - (w.left + w.width / 2)}px, ${to.top + to.height / 2 - (w.top + w.height / 2)}px) scale(${k})`;
      }
      words.style.willChange = "transform, opacity";
      words.animate([
        { opacity: 1, transform: "none", easing: ZONE_EASE },
        { opacity: 0, transform: end, offset: 0.6 },
        { opacity: 0, transform: end },
      ], { duration: ZONE_LEAVE_MS, fill: "forwards" });
    }
    if (!found || !bg) {
      box.style.willChange = "opacity";
      box.animate([{ opacity: 1 }, { opacity: 0 }], { duration: ZONE_LEAVE_MS * 0.9, easing: ZONE_EASE, fill: "forwards" })
        .finished.then(() => done(null), () => done(null));
      return;
    }
    const to = found.rect;
    const sx = to.width / from.width, sy = to.height / from.height;
    const move = `translate(${to.left - from.left}px, ${to.top - from.top}px) scale(${sx}, ${sy})`;
    bg.style.willChange = "transform, opacity";
    // Two thirds of the time to travel (eased), the last third to cross-fade into the tile.
    bg.animate([
      { transform: "none", opacity: 1, easing: ZONE_EASE },
      { transform: move, opacity: 1, offset: 0.65, easing: "ease-out" },
      { transform: move, opacity: 0 },
    ], { duration: ZONE_LEAVE_MS, fill: "forwards" })
      .finished.then(() => done(found.el), () => done(found.el));
  });
}

function peripheral() {
  prefsHtml();
  leftHtml();
  actCardHtml();
  zoneFlashHtml();
  const now = Date.now();
  for (const el of document.querySelectorAll("[data-news]")) el.classList.toggle("news", (news[el.dataset.news] || 0) > now);
  const scr = $("scr");
  scr.classList.toggle("details", detailsOpen);
  scr.classList.toggle("dim", dimmed());
  scr.classList.toggle("flash", Date.now() < flashUntil);
}

// ---------- data ----------

function accept(next) {
  const before = state;
  state = next;
  serverState = next;
  receivedAt = Date.now();
  if (!prefsChosen && next.prefsDefaults) Object.assign(prefs, next.prefsDefaults);
  if (fixing && (!state.layout || state.mode !== "field")) fixing = false;
  if (state.mode !== lastMode) {
    // The game moved between a zone and town: follow it again.
    if (lastMode !== null && override !== "desk") override = null;
    lastMode = state.mode;
  }
  const activeRun = state.run ? state.run.id : null;
  if (activeRun !== lastActiveRun) {
    const ended = lastActiveRun;
    lastActiveRun = activeRun;
    if (ended != null) loadRuns(ended);
  }
  react(before, next);
  // The active run's report follows the run while the Run view is open, at most twice a minute.
  if (currentView() === "run" && report && report.run && report.run.status === "active" && Date.now() - reportAt > 30000) {
    reportAt = Date.now();
    loadRuns();
  }
  render();
}

function connect() {
  const source = new EventSource("/api/stream");
  source.onopen = () => { link = "live"; render(); };
  source.onmessage = (message) => {
    link = "live";
    accept(JSON.parse(message.data));
  };
  source.onerror = () => {
    source.close();
    link = "down";
    render();
    setTimeout(connect, 3000);
  };
}

// Keep the tablet's screen on. The Screen Wake Lock API exists only on HTTPS (a reverse proxy with a
// certificate in front of the companion provides that); Safari may refuse it until the first tap, and the system drops
// the lock whenever the page is hidden, so it is asked for again on load, on taps and on return.
// Without the Wake Lock API (older iPad Safari) a muted, looping, inline video keeps the screen on,
// started on a tap like any media there.
let wakeLock = null;
let wakeVideo = null;
async function keepAwake() {
  if (!navigator.wakeLock) {
    if (document.hidden) return;
    if (!wakeVideo) {
      wakeVideo = Object.assign(document.createElement("video"), { muted: true, loop: true, playsInline: true, src: "/static/keepawake.mp4" });
      wakeVideo.setAttribute("playsinline", "");
      wakeVideo.setAttribute("muted", "");
      wakeVideo.style.cssText = "position:fixed;width:1px;height:1px;opacity:0;pointer-events:none";
      document.body.appendChild(wakeVideo);
    }
    if (wakeVideo.paused) wakeVideo.play().catch(() => { /* needs a tap first */ });
    return;
  }
  if (document.hidden || (wakeLock && !wakeLock.released)) return;
  try {
    wakeLock = await navigator.wakeLock.request("screen");
    wakeLock.addEventListener("release", () => { wakeLock = null; });
  } catch (_) { /* not allowed yet: the next tap tries again */ }
}

function useFixture(data) {
  // A fixture is { state?, runs?, report?, view? }; a bare state object works too.
  fixture = data.state || data.report || data.runs ? data : { state: data };
  runs = fixture.runs || [];
  report = fixture.report || null;
  reportId = report && report.run ? report.run.id : null;
  if (fixture.view) override = fixture.view;
  else if (!fixture.state) override = "run";
  // "planOpen": true draws the build plan with every gem change open, as after a tap on "+N more".
  planOpen = !!fixture.planOpen;
  vendorFixture(fixture);
  if (fixture.state) {
    lastMode = fixture.state.mode;
    lastActiveRun = fixture.state.run ? fixture.state.run.id : null;
    state = fixture.state;
    receivedAt = Date.now();
    // A fixture just after leaving a zone shows the edge flash as a live page would.
    if (state.leftBehind) flashUntil = Date.now() + 4000;
  }
  render();
}

async function begin() {
  let data = window.__FIXTURE__ || null;
  const name = new URLSearchParams(location.search).get("fixture");
  if (!data && name && /^[\w-]+$/.test(name)) {
    try { data = await (await fetch(`/static/fixtures/${name}.json`)).json(); } catch (_) { data = null; }
  }
  render();
  // ?flash=1 shows the zone-change flash on a fixture, for previews; ?news=hero pulses that widget.
  const params = new URLSearchParams(location.search);
  if (data) {
    useFixture(data);
    if (params.get("flash")) zoneFlashUntil = Date.now() + 60000;
    if (params.get("news")) for (const key of params.get("news").split(",")) news[key] = Date.now() + 60000;
    render();
  }
  if (!data) {
    connect();
    loadRuns();
  }
}

keepAwake();
// Any tap unlocks sound (iPad Safari needs a gesture) and wakes a dimmed page for a minute.
document.addEventListener("pointerdown", () => {
  const was = audible();
  unlockAudio();
  if (dimmed()) {
    wakeUntil = Date.now() + 60000;
    $("scr").classList.remove("dim");
  }
  if (!was) setTimeout(render, 150);
});
// Press and hold: a button with data-hold runs its action only when held for HOLD_MS; letting go
// earlier cancels it. Its fill shows the hold.
const HOLD_MS = 1200;
let holding = null;
document.addEventListener("pointerdown", (event) => {
  const button = event.target.closest && event.target.closest("[data-hold]");
  if (!button) return;
  button.classList.add("holding");
  holding = { button, timer: setTimeout(() => { button.classList.remove("holding"); holding = null; act(button.dataset.hold); }, HOLD_MS) };
});
for (const type of ["pointerup", "pointercancel", "pointerleave"]) {
  document.addEventListener(type, () => {
    if (!holding) return;
    clearTimeout(holding.timer);
    holding.button.classList.remove("holding");
    holding = null;
  }, true);
}
document.addEventListener("input", (event) => {
  if (event.target && event.target.id === "volume") {
    prefs.volume = Number(event.target.value);
    savePrefs();
    play("collected");
  }
});
document.addEventListener("click", keepAwake);
document.addEventListener("touchend", keepAwake);
document.addEventListener("visibilitychange", () => { if (!document.hidden) keepAwake(); });
window.addEventListener("resize", fit);
if (document.fonts && document.fonts.ready) document.fonts.ready.then(fit);
setInterval(tick, 1000);
begin();
