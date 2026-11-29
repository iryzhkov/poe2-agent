// Trials mode (companion.trials): while in the Trial of the Sekhemas or the Trial of Chaos the Field
// view is the trial view, and after it ends a summary card until it is closed. The campaign glance's
// colour language: amber only for something to do here (the Death Crystals left, keys to spend),
// green faster, red slower or a death, grey level or nothing. Every delta is coloured by one rule,
// the server's tone: grey inside an even band around its reference (trials.band, a share of it),
// green faster and red slower outside it. A new best is green with a small "best" tag. The one
// baseline of every chip is the median of its room type over the character's last trials; the best
// is kept for the room just done and the records. Shared helpers (esc, clock, signed, post, render,
// state) come from app.js, which loads after it.
"use strict";

// Room and encounter icons, line drawings on the 24 unit grid of the other icons.
const TRIAL_ICON_PATHS = {
  // Escape: a Death Crystal.
  escape: `<path d="M12 2.5l6.5 7.5L12 21.5 5.5 10z"/><path d="M5.5 10h13M9.5 10L12 21.5 14.5 10M9.5 10L12 2.5l2.5 7.5"/>`,
  hourglass: `<path d="M6 2.5h12M6 21.5h12M7.5 2.5c0 5.5 4.5 6.5 4.5 9.5s-4.5 4-4.5 9.5M16.5 2.5c0 5.5-4.5 6.5-4.5 9.5s4.5 4 4.5 9.5"/><path d="M9.5 18.5h5"/>`,
  // Ritual: a summoning circle.
  ritual: `<circle cx="12" cy="12" r="9.5"/><path d="M12 3.5l5 15.4L4 9.4h16L7 18.9z"/>`,
  chalice: `<path d="M6 3h12v3a6 6 0 0 1-12 0zM12 12v5.5M8 21h8M9.5 17.5h5"/>`,
  // Gauntlet: a row of spikes, the trap room.
  gauntlet: `<path d="M2.5 20.5h19M4 20.5l2.5-8 2.5 8M9.5 20.5l2.5-11 2.5 11M15 20.5l2.5-8 2.5 8"/>`,
  // A horned skull for every boss.
  boss: `<path d="M4.5 3l3 5M19.5 3l-3 5"/><path d="M6 13a6 6 0 0 1 12 0v3l-2 1.5v3.5H8v-3.5L6 16z"/><circle cx="9.6" cy="13.2" r="1.3"/><circle cx="14.4" cy="13.2" r="1.3"/>`,
  // Merchant: a coin purse.
  merchant: `<path d="M9 3h6l-1.6 3.2h-2.8z"/><path d="M10.6 6.2C6.5 8.6 4.5 12 4.5 15.2A5.3 5.3 0 0 0 9.8 20.5h4.4a5.3 5.3 0 0 0 5.3-5.3c0-3.2-2-6.6-6.1-9"/><path d="M12 11v6"/>`,
  // Fountain: a basin under a drop.
  well: `<path d="M12 2.5s3 3.4 3 5.4a3 3 0 0 1-6 0c0-2 3-5.4 3-5.4z"/><path d="M3.5 13h17a8.5 8 0 0 1-17 0z"/>`,
  key: `<circle cx="7.5" cy="16" r="4.5"/><path d="M10.7 12.8L20.5 3M17 6.5l2.5 2.5M14.5 9l2 2"/>`,
  // A locked cache: a chest.
  cache: `<rect x="3.5" y="9" width="17" height="11.5" rx="1.5"/><path d="M3.5 9c0-3 3.8-5.5 8.5-5.5s8.5 2.5 8.5 5.5M3.5 13.5h17M12 12v3.5"/>`,
  // A room that said only that it was done: a doorway.
  room: `<path d="M5 21V10a7 7 0 0 1 14 0v11M3 21h18"/><circle cx="15" cy="15" r=".9"/>`,
  unknown: `<path d="M8.5 8.5a3.5 3.5 0 1 1 5.2 3c-1.2.7-1.7 1.4-1.7 2.8v.7"/><circle cx="12" cy="19" r=".9"/>`,
  // Chaos encounters: crossed blades to kill, a monument, an idol, the escort's path.
  kill: `<path d="M4 4l12 12M20 4L8 16M14 18l4-4M6 14l4 4M3 21l3-3M21 21l-3-3"/>`,
  monument: `<path d="M9 21l1.5-14.5L12 3l1.5 3.5L15 21zM5.5 21h13"/>`,
  idols: `<circle cx="12" cy="6" r="3"/><path d="M8 21v-5.5L12 9l4 6.5V21zM5.5 21h13"/>`,
  escort: `<path d="M5 6l6 6-6 6M12 6l6 6-6 6"/>`,
  // The whole run: a stopwatch.
  run: `<circle cx="12" cy="13.5" r="7.5"/><path d="M12 13.5V9.5M9.5 2.5h5M12 2.5v3.5"/>`,
  death: `<path d="M12 3v18M7 8.5h10"/>`,
  // A Trial of Chaos modifier: a warning sign, the same for every one of them.
  warn: `<path d="M12 3.5L21.5 20h-19z"/><path d="M12 10v4.5"/><circle cx="12" cy="17.2" r=".9"/>`,
};
// Encounters drawn with a room's icon: survive is an hourglass, kill in circles a ritual.
const TRIAL_ICON_ALIAS = { unnamed: "kill", survive: "hourglass", circles: "ritual" };
const KEY_WORDS = { bronze: "Bronze", silver: "Silver", gold: "Gold" };
// The trend says which way times move; the spread (tight or loose) says how far they scatter.
const TREND_WORDS = { faster: "getting faster", slower: "getting slower", flat: "flat" };
// Its arrow, drawn (a text arrow falls back to a font that sets it too small to read).
const TREND_ARROWS = { faster: "M2 3l7.5 7M10 4.5V10H4.5", slower: "M2 10l7.5-7M4.5 2.5H10V8", flat: "M1.5 6h9M7 2.5L10.5 6 7 9.5" };
const MODS_SHOWN = 8; // the newest modifiers listed; older ones are counted
const TONES = ["good", "bad", "even"];
const TREND_MIN = 4; // trials.TREND_MIN_TRIALS: a trend needs this many trials

let trialDismissed = null; // the summary closed on this device, until the server says so too

function trialIcon(kind, cls = "") {
  const key = TRIAL_ICON_PATHS[kind] ? kind : TRIAL_ICON_ALIAS[kind] || "unknown";
  return `<svg class="ico tmi tmi-${key}${cls ? " " + cls : ""}" viewBox="0 0 24 24" aria-hidden="true">${TRIAL_ICON_PATHS[key]}</svg>`;
}

function trialActive(st) {
  const t = st && st.trial;
  return !!t && (t.phase === "live" || t.phase === "plan" || (t.phase === "summary" && trialDismissed !== t.id));
}

// The tone of a delta the browser works out itself (a running clock), by the server's rule.
function toneOf(delta, band) {
  if (delta == null) return "";
  if (band == null || Math.abs(delta) <= band) return "even";
  return delta < 0 ? "good" : "bad";
}

function setTone(el, tone) {
  for (const name of TONES) el.classList.toggle(name, tone === name);
}

// A delta in its tone; a new best is green with a small "best" tag. A star marks a delta against the
// type's median across all floors, used while its own floor has no earlier time.
function trialDelta(delta, tone, pb, fallback) {
  const tag = pb ? `<i class="tm-pb">best</i>` : "";
  if (delta == null) return tag;
  const star = fallback ? `<sup class="tm-fb" title="against all floors">*</sup>` : "";
  return `<em class="tm-d ${pb ? "good" : tone || ""}">${delta === 0 ? "±0:00" : signed(delta)}${star}</em>${tag}`;
}

// The note that explains the star, when any delta on the screen carries one.
function fallbackNote(items) {
  return items.some((item) => item.fallback && item.delta != null) ? ` <span class="tm-vsm">· * all floors (none yet on this one)</span>` : "";
}

// The live clocks for tick(): run, floor and room (or round), the run's pace and the running room's
// time past its median. The room clock turns red once past its median by more than the even band.
function trialTimer(el, kind, drift) {
  const t = state && state.trial;
  if (!t || t.phase !== "live") return "";
  const r = t.kind === "chaos" ? t.round : t.room;
  const roomSeconds = r ? r.seconds + (r.running ? drift : 0) : null;
  const past = r && r.median != null ? roomSeconds - r.median : null;
  if (kind === "trialpace") {
    // The finished rooms against their medians, plus the running room's time past its median.
    const p = t.pace;
    const extra = past != null && past > 0 ? past : 0;
    if (!p && !extra) {
      setTone(el, "");
      return "";
    }
    const value = (p ? p.seconds : 0) + extra;
    setTone(el, toneOf(value, p ? p.band : r.band));
    return signed(value);
  }
  if (kind === "trialroompace") {
    if (past == null || past <= 0) {
      setTone(el, "");
      return "";
    }
    setTone(el, toneOf(past, r.band));
    return signed(past);
  }
  let seconds = null;
  let over = false;
  if (kind === "trialrun") {
    seconds = t.seconds + (t.running ? drift : 0);
  } else if (kind === "trialfloor" && t.floor) {
    seconds = t.floor.seconds + (t.floor.running ? drift : 0);
    const best = t.floor.best && t.floor.best.overall;
    over = best != null && seconds - best > (t.floor.band || 0);
  } else if (kind === "trialroom" && r) {
    seconds = roomSeconds;
    over = past != null && past > (r.band || 0);
  }
  el.classList.toggle("over", over);
  const words = clock(seconds);
  el.classList.toggle("long", words.length >= 5);
  el.classList.toggle("longer", words.length >= 7);
  return words;
}

function trialFieldHtml() {
  const t = state.trial;
  if (t.phase === "summary") return trialSummaryHtml(t);
  if (t.phase === "plan") return trialPlanHtml(t);
  return t.kind === "chaos" ? chaosLiveHtml(t) : sekhemaLiveHtml(t);
}

function bestWords(best, what = "best") {
  return best && best.overall != null ? `${what} ${clock(best.overall)}` : "no best yet";
}

// One chip per finished room or round: its icon, its time and the delta to the median for its type.
function trialStripHtml(items, label) {
  if (!items.length) return `<div class="tm-strip quiet"><span class="lab">${esc(label)}</span><span class="tm-none">none done yet</span></div>`;
  const chip = (item) => {
    const unknown = item.type === "unknown" || item.type === "merchant" || item.result === "died" || item.result === "left";
    const words = item.result === "died" ? "died" : "";
    return `<span class="tm-chip${unknown ? " dim" : ""}${item.result === "died" ? " died" : ""}" title="${esc(item.label)}">${trialIcon(item.icon || item.type)}<b>${clock(item.seconds)}</b>${words ? `<i>${words}</i>` : trialDelta(item.delta, item.tone, item.pb, item.fallback)}</span>`;
  };
  return `<div class="tm-strip"><span class="lab">${esc(label)} <span class="tm-vsm">· vs median</span>${fallbackNote(items)}</span><div class="tm-chips">${items.map(chip).join("")}</div></div>`;
}

// The header: the room's (round's) name, and the run clock with the run's pace beside it at half its
// size, the target to the end of the floor (or the attempt) on a small labelled line under them.
function trialHeadHtml(lab, name, nameIcon, cls = "") {
  const t = state.trial;
  const target = t.kind === "sekhema" && (t.floors > 1 || t.mode === "endgame")
    ? `floor ${t.floor.index} end · ${t.best && t.best.overall != null ? `best ${clock(t.best.overall)}` : "no best yet"}`
    : `${t.kind === "chaos" ? "attempt" : "run"} · ${bestWords(t.best)}`;
  const pace = `<div class="tm-pc"><div class="lab">vs median</div><b class="tm-pace" data-timer="trialpace"></b></div>`;
  const run = `<div class="tm-rc"><div class="lab">${esc(t.kind === "chaos" ? "Attempt" : "Run")}</div><div class="tm-clock" data-timer="trialrun">–</div></div>`;
  return `<header class="tm-hero${cls ? " " + cls : ""}"><div class="tm-zb"><div class="lab">${esc(lab)}</div><div class="tm-name">${nameIcon || ""}<span>${esc(name)}</span></div></div><div class="tm-stat"><div class="tm-clocks">${pace}${run}</div><div class="tm-sub">${esc(target)}</div></div></header>`;
}

// The running room's (round's) clock, its time past its median once it is past it, and its references.
function roomClockHtml() {
  return `<div class="tm-big" data-timer="trialroom">–</div><div class="tm-rp"><b data-timer="trialroompace"></b><span>past the median</span></div>`;
}

function referenceWords(median, best, fallback) {
  const parts = [median != null ? `median ${clock(median)}${fallback ? " (all floors)" : ""}` : "", best != null ? `best ${clock(best)}` : ""].filter(Boolean);
  return parts.length ? parts.join(" · ") : "no time for this type yet";
}

// A room (round) just done: its time large and neutral, and its delta to the best as a second large
// figure in its tone (green with "new best" on a record); the best and median small under them.
function justDoneHtml(item, label, extra = "") {
  const delta = item.best == null
    ? `<div class="tm-bd quiet"><span>first of its kind</span></div>`
    : `<div class="tm-bd ${item.pb ? "good" : item.bestTone || ""}"><b>${signed(item.bestDelta)}</b><span>${item.pb ? "new best" : "vs best"}</span></div>`;
  // The chip this room becomes is against the median; the line under says so, in the chip's tone.
  const median = item.median != null && item.delta != null
    ? `${trialDelta(item.delta, item.tone)} vs median ${clock(item.median)}${item.fallback ? " (all floors)" : ""}${item.best != null ? ` · best ${clock(item.best)}` : ""}`
    : esc(referenceWords(item.median, item.best, item.fallback));
  return `<section class="tm-tile main justdone"><div class="lab">${esc(label)}</div><div class="tm-big">${clock(item.seconds)}</div>${delta}<div class="tm-sub">${median}</div>${extra}</section>`;
}

// ---------- the Trial of the Sekhemas ----------

function keysHtml(keys) {
  const held = Object.entries(keys || {}).filter(([, count]) => count > 0);
  if (!held.length) return `<div class="tm-row quiet">${trialIcon("key")}<span>No keys yet</span></div>`;
  // Each key a small swatch of its metal and its name; the names stay neutral (amber means to do).
  return `<div class="tm-row keys">${trialIcon("key")}<span>${held.map(([colour, count]) => `<b><i class="sw key-${esc(colour)}"></i>${count > 1 ? count + " " : ""}${esc(KEY_WORDS[colour] || colour)}</b>`).join(" ")}</span></div>`;
}

function sekhemaLiveHtml(t) {
  const room = t.room;
  const just = t.justDone;
  const floorDone = t.floor.done;
  const seq = just ? just.seq : room ? room.seq : t.rooms.length;
  const lab = ["Trial of the Sekhemas", `${t.floor.name}${t.floors > 1 || t.mode === "endgame" ? ` · floor ${t.floor.index}` : ""}`, floorDone ? `${t.floor.boss || "boss"} down` : `room ${seq}`].join(" · ");
  let name;
  let nameIcon;
  if (floorDone) [name, nameIcon] = ["Floor done", trialIcon("boss")];
  else if (just) [name, nameIcon] = [`${just.label} done`, trialIcon(just.icon)];
  else if (room && room.known) [name, nameIcon] = [room.label, trialIcon(room.icon)];
  else [name, nameIcon] = [`Room ${seq}`, trialIcon("unknown")];
  const head = trialHeadHtml(lab, name, nameIcon);
  let tile;
  if (floorDone) {
    // The reward room: the floor's delta to its best is the result, large in its tone (the floor's
    // time is the run clock's on the first floor, so it is written only from the second); keys still
    // held are the one thing left to do here.
    const f = t.floor;
    const best = f.best && f.best.overall;
    const keys = Object.entries(t.keys || {}).filter(([, count]) => count > 0);
    const todo = keys.length ? `<div class="tm-obj"><b>${keys.reduce((sum, [, c]) => sum + c, 0)}</b> key${keys.length === 1 && keys[0][1] === 1 ? "" : "s"} to spend on caches</div>` : "";
    const floorTime = f.index > 1 ? `floor ${clock(f.seconds)}` : "";
    const big = best != null
      ? `<div class="tm-big ${f.tone || ""}">${signed(f.delta)}</div><div class="tm-sub">${esc([`vs best floor ${clock(best)}`, floorTime].filter(Boolean).join(" · "))}</div>`
      : `<div class="tm-big${f.index > 1 ? "" : " dim"}">${clock(f.seconds)}</div><div class="tm-sub">first time to this floor's end</div>`;
    tile = `<section class="tm-tile main"><div class="lab">Floor ${esc(f.index)} · ${esc(f.name)} done</div>${big}${todo}</section>`;
  } else if (just) {
    // A room just done leads for a few seconds: its time, and its delta to the best for its type.
    tile = justDoneHtml(just, `${just.label} done · room ${just.seq}`, `<div class="tm-next"><span>Room ${esc(room ? room.seq : seq + 1)}</span><b data-timer="trialroom">–</b></div>`);
  } else {
    const obj = room && room.objective;
    // The Death Crystals still to reach: the one thing to do here, in amber.
    const objective = obj ? `<div class="tm-obj${obj.remaining === 0 ? " done" : ""}"><b>${esc(obj.remaining)}</b> Death Crystal${obj.remaining === 1 ? "" : "s"} left</div>` : "";
    const sub = !room || !room.known ? "its type shows when Balbala calls it" : room.type === "merchant" ? "the merchant is not timed" : referenceWords(room.median, room.best, room.fallback);
    tile = `<section class="tm-tile main${obj ? " obj" : ""}"><div class="lab">This room</div>${roomClockHtml()}${objective}<div class="tm-sub">${esc(sub)}</div></section>`;
  }
  const deaths = `<div class="tm-row${t.deaths ? " bad" : " quiet"}">${trialIcon("death")}<span><b>${esc(t.deaths)}</b> ${t.deaths === 1 ? "death" : "deaths"}</span></div>`;
  const wells = t.wells ? `<div class="tm-row quiet">${trialIcon("well")}<span>${esc(t.wells)} fountain${t.wells === 1 ? "" : "s"}</span></div>` : "";
  // The floor's own clock from the second floor on; on the first it is the run's.
  const floorClock = !floorDone && t.floor.index > 1
    ? `<div class="tm-floor"><span class="lab">Floor ${esc(t.floor.index)}</span><b data-timer="trialfloor">–</b><small>${esc(bestWords(t.floor.best))}</small></div>`
    : "";
  const side = `<section class="tm-tile side">${floorClock}${keysHtml(t.keys)}${wells}${deaths}</section>`;
  return `${head}<div class="tm-grid">${tile}${side}</div>${trialStripHtml(t.rooms, `Rooms · ${t.floor.name}`)}`;
}

// ---------- the Trial of Chaos ----------

// Every modifier chosen stays active for the rest of the attempt, so each is a warning: white on the
// companion's danger treatment (a red edge on dark red), the newest one two to three times larger
// with a "new" tag and the round it came in. A very long list keeps its newest MODS_SHOWN.
function modifiersHtml(mods) {
  if (!mods.length) return `<div class="tm-mods quiet"><div class="lab">Active modifiers</div><span class="tm-none">none chosen yet</span></div>`;
  const shown = mods.slice(0, MODS_SHOWN);
  const more = mods.length > shown.length ? `<div class="tm-mod more"><span>+${mods.length - shown.length} earlier</span></div>` : "";
  const row = (m, i) => `<div class="tm-mod${i === 0 ? " new" : ""}">${trialIcon("warn")}<span>${esc(m.warning)}</span>${i === 0 ? `<i class="tm-newtag">new · round ${esc(m.round)}</i>` : ""}</div>`;
  return `<div class="tm-mods${mods.length > 5 ? " many" : ""}"><div class="lab">Active modifiers · ${mods.length}</div>${shown.map(row).join("")}${more}</div>`;
}

function chaosLiveHtml(t) {
  const r = t.round;
  const total = t.roundsTotal ? ` of ${t.roundsTotal}` : "";
  let lab;
  let name;
  let nameIcon;
  let cls = "";
  if (t.result === "failed") {
    const last = t.lastRound;
    [lab, name, nameIcon, cls] = [`Trial of Chaos · ${last ? `round ${last.n}` : "attempt"}`, "Attempt failed", trialIcon("death"), "failed"];
  } else if (t.result) {
    [lab, name, nameIcon, cls] = [`Trial of Chaos · ${t.rounds.length} rounds`, t.resultWords, trialIcon("boss", "done"), "done"];
  } else if (r) {
    [lab, name, nameIcon] = [`Trial of Chaos · round ${r.n}${total}`, r.label, trialIcon(r.icon)];
  } else {
    [lab, name, nameIcon] = [`Trial of Chaos · round ${t.next}${total} next`, "Choose a modifier", trialIcon("unknown")];
  }
  const head = trialHeadHtml(lab, name, nameIcon, cls);
  let tile;
  if (r && !t.result) {
    tile = `<section class="tm-tile main"><div class="lab">Round ${esc(r.n)}${esc(total)}</div>${roomClockHtml()}<div class="tm-sub">${esc(referenceWords(r.median, r.best))}</div></section>`;
  } else if (t.lastRound && t.lastRound.result === "died") {
    const last = t.lastRound;
    tile = `<section class="tm-tile main died"><div class="lab">Round ${esc(last.n)} · ${esc(last.label)} lost</div><div class="tm-big bad">${clock(last.seconds)}</div><div class="tm-sub">${t.deaths} death${t.deaths === 1 ? "" : "s"} · the attempt ends here</div></section>`;
  } else if (t.lastRound) {
    const last = t.lastRound;
    tile = justDoneHtml(last, `Round ${last.n} · ${last.label} won`);
  } else {
    tile = `<section class="tm-tile main quiet"><div class="lab">Round 1${esc(total)}</div><div class="tm-big">0:00</div><div class="tm-sub">starts when the Trialmaster calls it</div></section>`;
  }
  const deaths = `<div class="tm-row${t.deaths ? " bad" : " quiet"}">${trialIcon("death")}<span><b>${esc(t.deaths)}</b> ${t.deaths === 1 ? "death" : "deaths"}</span></div>`;
  const side = `<section class="tm-tile side">${modifiersHtml(t.modifiers || [])}${deaths}</section>`;
  return `${head}<div class="tm-grid chaos">${tile}${side}</div>${trialStripHtml(t.rounds, "Rounds")}`;
}

// ---------- the summary ----------

// Time over the last trials as a small line chart: lower is faster, so a line falling to the right is
// tuning that works, and a flat one is consistency. The dashed line is the median; this trial is the
// large dot, in its tone against the median (the server's). The range of the last trials is written
// beside it, so the chart has a scale.
// The chart stretches to its box; its dots are zero-length strokes with round caps, so they stay round.
function trialChart(series, median) {
  const points = (series || []).filter((p) => p.seconds != null);
  const svg = (inner) => `<svg class="tm-chart" viewBox="0 0 120 36" preserveAspectRatio="none" aria-hidden="true">${inner}</svg>`;
  if (!points.length) return svg("");
  const values = points.map((p) => p.seconds);
  const low = Math.min(...values), high = Math.max(...values), span = high - low || 1;
  const x = (i) => (points.length === 1 ? 60 : 4 + (i * 112) / (points.length - 1));
  const y = (v) => (high === low ? 18 : 31 - ((v - low) / span) * 26);
  const at = (i, v) => `M${x(i).toFixed(1)} ${y(v).toFixed(1)}h0`;
  const path = points.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(p.seconds).toFixed(1)}`).join(" ");
  const mid = median != null && high !== low ? `<path class="md" d="M1 ${y(median).toFixed(1)} H119"/>` : "";
  const dots = points.map((p, i) => {
    if (!p.current) return `<path class="dot" d="${at(i, p.seconds)}"/>`;
    return `<path class="dot cur ${p.tone || ""}" d="${at(i, p.seconds)}"/>`;
  }).join("");
  return svg(`${mid}${points.length > 1 ? `<path class="ln" d="${path}"/>` : ""}${dots}`);
}

// A room type's row: its name with its best, spread and count; its median large; its chart with the
// trend (which way times move) and the last trials' range beside it.
// A type seen in fewer trials than the summary covers says how many; one trial has no chart yet.
function statRowHtml(row, total) {
  const detail = [
    row.best != null ? `best ${clock(row.best)}` : "",
    row.spread != null && row.trials > 1 ? `spread ±${clock(row.spread / 2)} ${row.consistency || ""}`.trim() : "",
    row.trials === 1 && total > 1 ? "1 trial" : "",
  ].filter(Boolean).join(" · ");
  const trend = row.trend
    ? `<em class="tm-trend ${row.trend === "faster" ? "good" : row.trend === "slower" ? "bad" : ""}"><svg class="tm-arrow" viewBox="0 0 12 12" aria-hidden="true"><path d="${TREND_ARROWS[row.trend]}"/></svg>${esc(TREND_WORDS[row.trend])}${row.trend !== "flat" && row.trendBy ? ` ${signed(row.trendBy)}` : ""}</em>`
    : `<em class="tm-trend">trend from ${TREND_MIN} trials</em>`;
  const recent = row.recent && row.trials > 1
    ? `<span>last ${esc(row.recent.trials)}: ${row.recent.low === row.recent.high ? clock(row.recent.low) : `${clock(row.recent.low)}–${clock(row.recent.high)}`}</span>`
    : "";
  const chart = row.trials > 1 ? `<div class="tm-cx">${trialChart(row.series, row.median)}<div class="tm-cap">${trend}${recent}</div></div>` : `<div class="tm-cx none"></div>`;
  return `<div class="tm-stat-row${row.key === "run" ? " whole" : ""}">${trialIcon(row.icon)}<div class="tm-sx"><span>${esc(row.label)}</span><small>${esc(detail)}</small></div><b title="median">${clock(row.median)}</b>${chart}</div>`;
}

function segmentChipHtml(s) {
  const unknown = s.type === "unknown" || s.type === "merchant" || (s.result && s.result !== "won");
  const note = s.type === "unknown" ? (s.provisional ? "no completion line; a countdown ran" : "no completion line") : s.median != null ? `median ${clock(s.median)}` : "";
  const after = s.result === "died" ? `<i>died</i>` : trialDelta(s.delta, s.tone, s.pb, s.fallback);
  return `<span class="tm-chip${unknown ? " dim" : ""}${s.result === "died" ? " died" : ""}" title="${esc([s.label, note].filter(Boolean).join(" · "))}">${trialIcon(s.icon || s.type)}<b>${clock(s.seconds)}</b>${after}</span>`;
}

function trialSummaryHtml(t) {
  const who = t.character && t.character.classWords ? t.character.classWords : "";
  const timed = t.outcome === "completed" || t.outcome === "won";
  const lab = [t.title, t.outcomeWords, who].filter(Boolean).join(" · ");
  const tones = t.tone || {};
  // The floor a run that did not finish ended on.
  const unfinished = !timed && t.kind === "sekhema" ? (t.floors || []).find((f) => !f.done) : null;
  const vs = (label, best, delta, tone, pb, none) => best == null
    ? `<div class="tm-vs quiet"><span>${esc(label)}</span><b>–</b><em>${esc(none)}</em></div>`
    : `<div class="tm-vs"><span>${esc(label)}</span><b>${clock(best)}</b>${timed ? `<div>${trialDelta(delta, tone, pb)}</div>` : "<em></em>"}</div>`;
  const result = timed
    ? (t.pb ? `<span class="tm-res good">New best</span>` : t.first ? `<span class="tm-res first">First timed run this league</span>` : `<span class="tm-res">${trialDelta(t.delta.overall, tones.overall)}<small>vs best</small></span>`)
    : `<span class="tm-res bad">${esc(t.outcomeWords)}${unfinished ? ` <small>on floor ${esc(unfinished.index)}</small>` : ""}</span>`;
  const head = `<header class="tm-hero sum"><div class="tm-zb"><div class="lab">${esc(lab)}</div><div class="tm-name"><span class="tm-total${timed ? "" : " untimed"}">${clock(t.seconds)}</span>${result}</div></div><button class="btn tm-done" data-trial-done="${esc(t.id)}">Done</button></header>`;
  // A run that did not finish has no whole time to compare; its floors and rooms still do.
  const bests = !timed ? "" : `<div class="tm-bests">${vs("Best overall", t.best.overall, t.delta.overall, tones.overall, t.pb, "no earlier run")}${vs(`Best ${who || "this class"}`, t.best.class, t.delta.class, tones.class, t.pb, "none yet")}</div>`;
  // Rooms (rounds) as chips against their type's median, a row per floor with the floor's time.
  const chips = (items) => `<div class="tm-chips sum">${items.map(segmentChipHtml).join("")}</div>`;
  let segs;
  if (t.kind === "sekhema" && (t.floors || []).length) {
    segs = t.floors.map((f) => {
      const best = f.best.overall != null ? `best ${clock(f.best.overall)}` : "";
      return `<div class="tm-fhead"><span class="lab">Floor ${esc(f.index)} · ${esc(f.name)}</span><b class="${f.done ? "" : "dim"}">${clock(f.seconds)}</b>${f.done ? trialDelta(f.delta.overall, (f.tone || {}).overall) : `<em class="tm-d">not finished</em>`}<small>${esc(best)}</small></div>${chips(t.segments.filter((s) => s.floor === f.index))}`;
    }).join("");
  } else {
    segs = `<div class="tm-fhead"><span class="lab">Rounds</span></div>${chips(t.segments)}`;
  }
  const fallback = t.segments.some((s) => s.fallback && s.delta != null) ? " · * against all floors (none yet on its own)" : "";
  segs = `<div class="tm-key">Each ${t.kind === "chaos" ? "round" : "room"} against your median for its type${t.kind === "chaos" ? "" : " on its floor"} · grey is about even${fallback}</div>${segs}`;
  const mods = t.kind === "chaos" && t.modifiers.length ? `<div class="tm-modline"><span class="lab">Modifiers</span> ${esc(t.modifiers.join(" · "))}</div>` : "";
  // Sekhema room types are grouped by floor (the same type plays differently on each), the types
  // taken across all floors (no earlier time on the floor) last.
  const floorName = (n) => ((t.floors || []).find((f) => f.number === n) || {}).name || "";
  let group = undefined;
  const rows = [t.whole, ...t.types].filter((row) => row.trials > 0).map((row) => {
    let head = "";
    if (t.kind === "sekhema" && row.key !== "run" && row.floor !== group) {
      group = row.floor;
      head = `<div class="tm-sfloor">${row.floor == null ? "All floors · no earlier time on their own floor" : `${esc(floorName(row.floor) || "Floor")} · floor ${esc(row.floor)} room types`}</div>`;
    }
    return head + statRowHtml(row, t.trials);
  });
  // A long list (floor headers counted) is set tighter so it fits a landscape screen.
  const dense = rows.length + rows.filter((html) => html.startsWith("<div class=\"tm-sfloor")).length > 9 ? " dense" : "";
  const stats = `<div class="lab tm-lab">${t.kind === "chaos" ? "Encounters" : "Room types by floor"} · ${esc(t.historyWords)}</div><div class="tm-ver">${esc(t.version)}</div><div class="tm-stats${dense}"><div class="tm-stat-head"><span>median</span><span>oldest → newest · dashed = median</span></div>${rows.join("")}</div>`;
  return `${head}<div class="tm-sgrid"><section class="tm-scol">${bests}${segs}${mods}</section><section class="tm-scol">${stats}</section></div>`;
}

// ---------- the route plan ----------

// In the Sekhema lobby before a run: per floor, the room types ranked fastest to slowest by this
// character's median, with best, spread and count, to pick a fast route on the trial map. Neutral
// colours: a ranking, not a verdict.
function trialPlanHtml(t) {
  const who = t.character && t.character.classWords ? t.character.classWords : "this class";
  const lab = [t.title, "before the run", who].join(" · ");
  const head = `<header class="tm-hero sum"><div class="tm-zb"><div class="lab">${esc(lab)}</div><div class="tm-name"><span>Route plan</span></div></div></header>`;
  if (!t.trials || !(t.floors || []).length) {
    return `${head}<div class="tm-pempty"><b>No timed rooms yet</b><span>No Sekhema run of ${esc(who)} in ${esc(t.version)} to rank rooms by. After this run each floor's rooms are listed here fastest first.</span></div>`;
  }
  const roomRow = (r, i) => {
    const detail = [r.best != null ? `best ${clock(r.best)}` : "", r.spread != null && r.count > 1 ? `±${clock(r.spread / 2)} ${r.consistency || ""}`.trim() : "", `${r.count} room${r.count === 1 ? "" : "s"}`].filter(Boolean).join(" · ");
    return `<li class="tm-prow"><span class="tm-rank">${i + 1}</span>${trialIcon(r.icon)}<div class="tm-sx"><span>${esc(r.label)}</span><small>${esc(detail)}</small></div><b>${clock(r.median)}</b></li>`;
  };
  const floors = t.floors.map((f) => {
    const boss = f.boss ? `<div class="tm-pboss">${trialIcon("boss")}<span>${esc(f.boss.label)}</span><b>${clock(f.boss.median)}</b></div>` : "";
    return `<section class="tm-pfloor"><div class="lab">Floor ${esc(f.number)} · ${esc(f.name)} · fastest first</div><ol class="tm-plist">${f.rooms.map(roomRow).join("")}</ol>${boss}</section>`;
  }).join("");
  return `${head}<div class="tm-ver tm-pver">median of your last ${esc(t.trials)} run${t.trials === 1 ? "" : "s"} · ${esc(t.version)}</div><div class="tm-pgrid">${floors}</div>`;
}

document.addEventListener("click", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  const done = target && target.closest("[data-trial-done]");
  if (!done) return;
  const id = Number(done.dataset.trialDone);
  trialDismissed = id;
  render();
  post("/api/trials/dismiss", { id }, "Closing the summary");
});
