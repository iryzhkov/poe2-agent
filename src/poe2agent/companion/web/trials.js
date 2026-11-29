// Trials mode (companion.trials): while in the Trial of the Sekhemas or the Trial of Chaos the Field
// view is the trial view, and after it ends a summary card until it is closed. The campaign glance's
// colour language: amber only for something to do here (the Death Crystals left, keys to spend),
// green ahead of the best, red behind it or a death, purple a new best, grey everything else. Shared
// helpers (esc, clock, signed, paceClass, post, render, state) come from app.js, which loads after it.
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
};
// Encounters drawn with a room's icon: survive is an hourglass, kill in circles a ritual.
const TRIAL_ICON_ALIAS = { unnamed: "kill", survive: "hourglass", circles: "ritual" };
const KEY_WORDS = { bronze: "Bronze", silver: "Silver", gold: "Gold" };
const TREND_WORDS = { faster: "faster", slower: "slower", flat: "steady" };
const MODS_SHOWN = 5; // the newest modifiers listed; older ones are counted
const TREND_MIN = 4; // trials.TREND_MIN_TRIALS: a trend needs this many trials

let trialDismissed = null; // the summary closed on this device, until the server says so too

function trialIcon(kind, cls = "") {
  const key = TRIAL_ICON_PATHS[kind] ? kind : TRIAL_ICON_ALIAS[kind] || "unknown";
  return `<svg class="ico tmi tmi-${key}${cls ? " " + cls : ""}" viewBox="0 0 24 24" aria-hidden="true">${TRIAL_ICON_PATHS[key]}</svg>`;
}

function trialActive(st) {
  const t = st && st.trial;
  return !!t && (t.phase === "live" || (t.phase === "summary" && trialDismissed !== t.id));
}

// A delta against a best in racing colours: purple a new best, else paceClass (green ahead, red behind).
function trialDelta(delta, pb) {
  if (delta == null) return "";
  return `<em class="tm-d ${pb ? "pb" : paceClass(delta)}">${signed(delta)}</em>`;
}

// The live clocks for tick(): run, floor and room (or round), coloured red once past their best.
function trialTimer(el, kind, drift) {
  const t = state && state.trial;
  if (!t || t.phase !== "live") return "";
  let seconds = null;
  let best = null;
  if (kind === "trialrun") {
    seconds = t.seconds + (t.running ? drift : 0);
    best = t.best && t.best.overall;
  } else if (kind === "trialfloor" && t.floor) {
    seconds = t.floor.seconds + (t.floor.running ? drift : 0);
    best = t.floor.best && t.floor.best.overall;
  } else if (kind === "trialroom") {
    const r = t.kind === "chaos" ? t.round : t.room;
    if (r) {
      seconds = r.seconds + (r.running ? drift : 0);
      best = r.best;
    }
  }
  el.classList.toggle("over", best != null && seconds != null && seconds > best);
  const words = clock(seconds);
  el.classList.toggle("long", words.length >= 5);
  el.classList.toggle("longer", words.length >= 7);
  return words;
}

function trialFieldHtml() {
  const t = state.trial;
  if (t.phase === "summary") return trialSummaryHtml(t);
  return t.kind === "chaos" ? chaosLiveHtml(t) : sekhemaLiveHtml(t);
}

function bestWords(best, what = "best") {
  return best && best.overall != null ? `${what} ${clock(best.overall)}` : "no best yet";
}

// One chip per finished room or round: its icon, its time and the delta to the best for its type.
function trialStripHtml(items, label) {
  if (!items.length) return `<div class="tm-strip quiet"><span class="lab">${esc(label)}</span><span class="tm-none">none done yet</span></div>`;
  const chip = (item) => {
    const unknown = item.type === "unknown" || item.result === "died" || item.result === "left";
    const words = item.result === "died" ? "died" : "";
    return `<span class="tm-chip${unknown ? " dim" : ""}${item.result === "died" ? " died" : ""}" title="${esc(item.label)}">${trialIcon(item.icon || item.type)}<b>${clock(item.seconds)}</b>${words ? `<i>${words}</i>` : trialDelta(item.delta, item.pb)}</span>`;
  };
  return `<div class="tm-strip"><span class="lab">${esc(label)}</span><div class="tm-chips">${items.map(chip).join("")}</div></div>`;
}

function trialHeadHtml(lab, name, nameIcon, cls = "") {
  const t = state.trial;
  // The run clock's target: the best time to the end of this floor (Sekhemas), or of the attempt.
  const best = t.kind === "sekhema" && t.best && t.best.overall != null && (t.floors > 1 || t.mode === "endgame")
    ? `best ${clock(t.best.overall)} to floor ${t.floor.index} end`
    : bestWords(t.best);
  return `<header class="tm-hero${cls ? " " + cls : ""}"><div class="tm-zb"><div class="lab">${esc(lab)}</div><div class="tm-name">${nameIcon || ""}<span>${esc(name)}</span></div></div><div class="tm-stat"><div class="lab">${esc(t.kind === "chaos" ? "Attempt" : "Run")}</div><div class="tm-clock" data-timer="trialrun">–</div><div class="tm-sub">${esc(best)}</div></div></header>`;
}

// ---------- the Trial of the Sekhemas ----------

function keysHtml(keys) {
  const held = Object.entries(keys || {}).filter(([, count]) => count > 0);
  if (!held.length) return `<div class="tm-row quiet">${trialIcon("key")}<span>No keys yet</span></div>`;
  // Each key a small swatch of its metal and its name; the names stay neutral (amber means to do).
  return `<div class="tm-row">${trialIcon("key")}<span>${held.map(([colour, count]) => `<b><i class="sw key-${esc(colour)}"></i>${count > 1 ? count + " " : ""}${esc(KEY_WORDS[colour] || colour)}</b>`).join(" ")}</span></div>`;
}

function sekhemaLiveHtml(t) {
  const room = t.room;
  const just = t.justDone;
  const floorDone = t.floor.done;
  const seq = just ? just.seq : room ? room.seq : t.rooms.length;
  const lab = ["Trial of the Sekhemas", `${t.floor.name}${t.floors > 1 || t.mode === "endgame" ? ` · floor ${t.floor.index}` : ""}`, floorDone ? `${t.floor.boss || "boss"} down` : `room ${seq}`].join(" · ");
  let name;
  let nameIcon;
  if (floorDone) [name, nameIcon] = ["Floor done", trialIcon("boss", "done")];
  else if (just) [name, nameIcon] = [`${just.label} done`, trialIcon(just.icon)];
  else if (room && room.known) [name, nameIcon] = [room.label, trialIcon(room.icon)];
  else [name, nameIcon] = [`Room ${seq}`, trialIcon("unknown")];
  const head = trialHeadHtml(lab, name, nameIcon, floorDone ? "done" : "");
  let tile;
  if (floorDone) {
    // The reward room: the floor's time is the result; keys still held are the one thing left to do here.
    const best = t.floor.best && t.floor.best.overall;
    const keys = Object.entries(t.keys || {}).filter(([, count]) => count > 0);
    const todo = keys.length ? `<div class="tm-obj"><b>${keys.reduce((sum, [, c]) => sum + c, 0)}</b> key${keys.length === 1 && keys[0][1] === 1 ? "" : "s"} to spend on caches</div>` : "";
    tile = `<section class="tm-tile main"><div class="lab">Floor ${esc(t.floor.index)} · ${esc(t.floor.name)}</div><div class="tm-big ${best != null ? paceClass(t.floor.seconds - best) : ""}">${clock(t.floor.seconds)}</div><div class="tm-sub">${esc(bestWords(t.floor.best, "best floor"))}</div>${todo}</section>`;
  } else if (just) {
    // A room just done leads for a few seconds: its time against the best for its type.
    tile = `<section class="tm-tile main justdone"><div class="lab">${esc(just.label)} done · room ${esc(just.seq)}</div><div class="tm-big ${just.pb ? "pb" : paceClass(just.delta)}">${clock(just.seconds)}</div><div class="tm-sub">${just.best != null ? `best ${clock(just.best)} · ${just.pb ? "new best" : signed(just.delta)}` : "first of its kind"}</div><div class="tm-next"><span>Room ${esc(room ? room.seq : seq + 1)}</span><b data-timer="trialroom">–</b></div></section>`;
  } else {
    const obj = room && room.objective;
    // The Death Crystals still to reach: the one thing to do here, in amber.
    const objective = obj ? `<div class="tm-obj${obj.remaining === 0 ? " done" : ""}"><b>${esc(obj.remaining)}</b> Death Crystal${obj.remaining === 1 ? "" : "s"} left</div>` : "";
    const sub = !room || !room.known ? "its type shows when Balbala calls it" : room.type === "merchant" ? "the merchant is not timed against a best" : bestWords({ overall: room.best });
    tile = `<section class="tm-tile main${obj ? " obj" : ""}"><div class="lab">This room</div><div class="tm-big" data-timer="trialroom">–</div>${objective}<div class="tm-sub">${esc(sub)}</div></section>`;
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

function modifiersHtml(mods) {
  if (!mods.length) return `<div class="tm-mods quiet"><div class="lab">Modifiers</div><span class="tm-none">none chosen yet</span></div>`;
  // Newest first; the newest one is the change to watch for. A long list keeps its newest five.
  const shown = mods.slice(0, MODS_SHOWN);
  const more = mods.length > shown.length ? `<div class="tm-mod more"><span>+${mods.length - shown.length} earlier</span></div>` : "";
  return `<div class="tm-mods"><div class="lab">Modifiers · ${mods.length}</div>${shown.map((m, i) => `<div class="tm-mod${i === 0 ? " new" : ""}${m.kind === "hazard" ? " hazard" : ""}"><i></i><span>${esc(m.warning)}</span></div>`).join("")}${more}</div>`;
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
    tile = `<section class="tm-tile main"><div class="lab">Round ${esc(r.n)}${esc(total)}</div><div class="tm-big" data-timer="trialroom">–</div><div class="tm-sub">${esc(bestWords({ overall: r.best }))}</div></section>`;
  } else if (t.lastRound) {
    const last = t.lastRound;
    const died = last.result === "died";
    tile = `<section class="tm-tile main${died ? " died" : ""}"><div class="lab">Round ${esc(last.n)} · ${esc(last.label)} ${died ? "lost" : "won"}</div><div class="tm-big ${died ? "bad" : last.pb ? "pb" : paceClass(last.delta)}">${clock(last.seconds)}</div><div class="tm-sub">${died ? `${t.deaths} death${t.deaths === 1 ? "" : "s"} · the attempt ends here` : last.best != null ? `best ${clock(last.best)} · ${last.pb ? "new best" : signed(last.delta)}` : "first of its kind"}</div></section>`;
  } else {
    tile = `<section class="tm-tile main quiet"><div class="lab">Round 1${esc(total)}</div><div class="tm-big">0:00</div><div class="tm-sub">starts when the Trialmaster calls it</div></section>`;
  }
  const deaths = `<div class="tm-row${t.deaths ? " bad" : " quiet"}">${trialIcon("death")}<span><b>${esc(t.deaths)}</b> ${t.deaths === 1 ? "death" : "deaths"}</span></div>`;
  const side = `<section class="tm-tile side">${modifiersHtml(t.modifiers || [])}${deaths}</section>`;
  return `${head}<div class="tm-grid">${tile}${side}</div>${trialStripHtml(t.rounds, "Rounds")}`;
}

// ---------- the summary ----------

// Time over the last trials as a small line chart: lower is faster, so a line falling to the right is
// tuning that works, and a flat one is consistency. The dashed line is the median; this trial is the
// large dot, coloured against it.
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
    const pace = median == null || points.length < 2 ? "" : paceClass(p.seconds - median);
    return `<path class="dot cur ${pace}" d="${at(i, p.seconds)}"/>`;
  }).join("");
  return svg(`${mid}${points.length > 1 ? `<path class="ln" d="${path}"/>` : ""}${dots}`);
}

function statRowHtml(row) {
  const detail = [
    row.best != null ? `best ${clock(row.best)}` : "",
    row.spread != null ? `±${clock(row.spread / 2)} ${row.consistency || ""}`.trim() : "",
    `${row.trials} trial${row.trials === 1 ? "" : "s"}`,
  ].filter(Boolean).join(" · ");
  const trend = row.trend ? `<em class="tm-trend ${row.trend === "faster" ? "good" : row.trend === "slower" ? "bad" : ""}">${esc(TREND_WORDS[row.trend])}</em>` : "";
  return `<div class="tm-stat-row${row.key === "run" ? " whole" : ""}">${trialIcon(row.icon)}<div class="tm-sx"><span>${esc(row.label)}</span><small>${esc(detail)}</small></div><b title="median">${clock(row.median)}</b>${trend}${trialChart(row.series, row.median)}</div>`;
}

function segmentChipHtml(s) {
  const unknown = s.type === "unknown" || s.type === "merchant" || (s.result && s.result !== "won");
  const note = s.type === "unknown" ? (s.provisional ? "no completion line; a countdown ran" : "no completion line") : s.median != null ? `median ${clock(s.median)}` : "";
  const after = s.result === "died" ? `<i>died</i>` : s.pb ? `<em class="tm-d pb">best</em>` : trialDelta(s.delta);
  return `<span class="tm-chip${unknown ? " dim" : ""}${s.result === "died" ? " died" : ""}" title="${esc([s.label, note].filter(Boolean).join(" · "))}">${trialIcon(s.icon || s.type)}<b>${clock(s.seconds)}</b>${after}</span>`;
}

function trialSummaryHtml(t) {
  const who = t.character && t.character.classWords ? t.character.classWords : "";
  const timed = t.outcome === "completed" || t.outcome === "won";
  const lab = [t.title, t.outcomeWords, who].filter(Boolean).join(" · ");
  const vs = (label, best, delta, pb, none) => best == null
    ? `<div class="tm-vs quiet"><span>${esc(label)}</span><b>–</b><em>${esc(none)}</em></div>`
    : `<div class="tm-vs"><span>${esc(label)}</span><b>${clock(best)}</b>${timed ? trialDelta(delta, pb) : "<em></em>"}</div>`;
  const result = timed
    ? (t.pb ? `<span class="tm-res pb">New best</span>` : t.first ? `<span class="tm-res">First timed run this league</span>` : `${trialDelta(t.delta.overall)}<span class="tm-res quiet">vs best</span>`)
    : `<span class="tm-res bad">${esc(t.outcomeWords)}</span>`;
  const head = `<header class="tm-hero sum"><div class="tm-zb"><div class="lab">${esc(lab)}</div><div class="tm-name"><span class="tm-total${timed ? "" : " untimed"}">${clock(t.seconds)}</span>${result}</div></div><button class="btn tm-done" data-trial-done="${esc(t.id)}">Done</button></header>`;
  const bests = `<div class="tm-bests">${vs("Best overall", t.best.overall, t.delta.overall, t.pb, "no earlier run")}${vs(`Best ${who || "this class"}`, t.best.class, t.delta.class, t.pb, "none yet")}</div>`;
  // Rooms (rounds) as chips against their type's median, a row per floor with the floor's time.
  const chips = (items) => `<div class="tm-chips sum">${items.map(segmentChipHtml).join("")}</div>`;
  let segs;
  if (t.kind === "sekhema" && (t.floors || []).length) {
    segs = t.floors.map((f) => {
      const best = f.best.overall != null ? `best ${clock(f.best.overall)}` : "";
      return `<div class="tm-fhead"><span class="lab">Floor ${esc(f.index)} · ${esc(f.name)}</span><b class="${f.done ? "" : "dim"}">${clock(f.seconds)}</b>${f.done ? trialDelta(f.delta.overall) : `<em class="tm-d">${esc(f.done ? "" : "not finished")}</em>`}<small>${esc(best)}</small></div>${chips(t.segments.filter((s) => s.floor === f.index))}`;
    }).join("");
  } else {
    segs = `<div class="tm-fhead"><span class="lab">Rounds</span></div>${chips(t.segments)}`;
  }
  segs = `<div class="tm-key">Each ${t.kind === "chaos" ? "round" : "room"}: its time, and against your median for its type</div>${segs}`;
  const mods = t.kind === "chaos" && t.modifiers.length ? `<div class="tm-modline"><span class="lab">Modifiers</span> ${esc(t.modifiers.join(" · "))}</div>` : "";
  const stats = `<div class="lab tm-lab">${t.kind === "chaos" ? "Encounters" : "Room types"} · ${esc(t.historyWords)}</div><div class="tm-stats"><div class="tm-stat-head"><span>median</span><span>${[t.whole, ...t.types].some((row) => !row.trend) ? `each trial · trends from ${TREND_MIN} trials` : "each trial · lower is faster"}</span></div>${[t.whole, ...t.types].map(statRowHtml).join("")}</div>`;
  return `${head}<div class="tm-sgrid"><section class="tm-scol">${bests}${segs}${mods}</section><section class="tm-scol">${stats}</section></div>`;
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
