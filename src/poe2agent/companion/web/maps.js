// Mapping mode (companion.maps, companion.trade): after the campaign the Field view is a map card while
// in a map, and in the hideout a Session panel and a Trade panel. The same colours and fixed slots as
// the campaign glance: racing colours only for times against the player's own average, red only for
// deaths and stale data that needs attention, everything else quiet. Shared helpers (esc, clock,
// signed, icon, post, render, state) come from app.js, which loads after this file.
"use strict";

const MAP_KINDS = ["map", "expedition", "hideout", "hub", "sanctum"];
const TRADE_REFRESH_MS = 120000; // the Trade panel's data is read again at most this often
const MAP_EVEN = 10; // within this many seconds of the average a map time is level with it
const UNIT_WORDS = { exalted: "ex", divine: "div" };
const DEATHS_PER_MAP_BAD = 0.25; // the session's deaths per map turn red from here

let tradeData = null; // GET /api/trade: {pulse, sell, study}
let tradeAt = 0;
let tradeLoading = false;
let hideoutPick = { entered: null, pick: null }; // a tap's choice of panel for this hideout visit
let hideoutTimer = null;
let tradeOpen = null; // phone: the one-line Trade panel expanded by a tap; null follows the panel that leads
let moversOpen = null; // the pulse row showing its 7-day chart (and movers, for an index row)
let keepPick = { entered: null, id: null }; // the keep search last copied by a tap in this hideout visit

function mapsActive(st) {
  return !!(st && st.maps && MAP_KINDS.includes(st.maps.kind));
}

function mapPace(seconds, average) {
  if (average == null || seconds == null) return "";
  if (Math.abs(seconds - average) <= MAP_EVEN) return "even";
  return seconds < average ? "good" : "bad";
}

// The live map clock for tick(): the map's time so far, coloured against the player's own average.
function mapTimer(el, kind, drift) {
  const card = state && state.maps && state.maps.map;
  if (kind !== "mapclock" || !card) return "";
  const seconds = card.seconds + drift;
  const pace = mapPace(seconds, card.average);
  for (const name of ["good", "bad", "even"]) el.classList.toggle(name, pace === name);
  // A longer time ("12:40", "1:02:40") steps the type down so it still fits the tile's width.
  const words = clock(seconds);
  el.classList.toggle("long", words.length >= 5);
  el.classList.toggle("longer", words.length >= 7);
  return words;
}

function mapsFieldHtml() {
  const m = state.maps;
  if (m.kind === "map" && m.map) return mapCardHtml(m);
  return hideoutHtml(m);
}

// ---------- in a map ----------

// The live timer is the hero: as large as its tile allows, coloured against the player's own average
// for this map, with the experience rate beside it. How often the map was run and the deaths in it
// are one compact row (deaths gain weight only when there are any); the notes or the traced layout
// take the rest.
function mapCardHtml(m) {
  const card = m.map;
  const tag = card.special ? `<span class="mtag ${esc(card.special)}">${card.special === "pinnacle" ? "Pinnacle" : "Unique map"}</span>` : "";
  const head = `<header class="mhero"><div class="mzb"><div class="labrow"><span class="lab">${esc(["Map", card.tierWords].filter(Boolean).join(" · "))}</span>${tag}</div><div class="mname">${esc(card.name)}</div></div></header>`;
  const timer = `<section class="mtime"><div class="lab">This map</div><div class="mclock" data-timer="mapclock">–</div><div class="msub">${esc(card.average != null ? `your average ${clock(card.average)}` : "no time yet")}</div></section>`;
  const times = card.count ? `avg ${clock(card.average)} · best ${clock(card.best)}` : "first time this league";
  const record = `<span class="mrec"><b>${esc(ordinalWord(card.ordinal))}</b> ${esc(times)}</span>`;
  const deaths = `<span class="mdth${card.deaths ? " bad" : ""}"><b>${esc(card.deaths)}</b> ${card.deaths === 1 ? "death" : "deaths"} here</span>`;
  const notes = card.special ? specialTileHtml(card) : notesTileHtml(card);
  // Without a traced layout the experience rate is a line under the timer, and the notes take the
  // room its tile had; beside a traced layout it keeps its own tile.
  if (!card.trace) {
    const time = `<section class="mtime"><div class="lab">This map</div><div class="mclock" data-timer="mapclock">–</div><div class="msub">${esc(card.average != null ? `your average ${clock(card.average)}` : "no time yet")}</div>${xpLineHtml(m.xp)}</section>`;
    return `${head}<div class="mgrid folded">${time}<div class="mrow">${record}${deaths}</div>${notes}</div>${sessionStripHtml(m)}`;
  }
  const xp = xpTileHtml(m.xp);
  return `${head}<div class="mgrid">${timer}${xp}<div class="mrow">${record}${deaths}</div>${notes}</div>${sessionStripHtml(m)}`;
}

function ordinalWord(number) {
  const n = Number(number) || 1;
  const suffix = n % 100 >= 11 && n % 100 <= 13 ? "th" : ({ 1: "st", 2: "nd", 3: "rd" }[n % 10] || "th");
  return `${n}${suffix} time`;
}

function notesTileHtml(card) {
  const notes = card.notes;
  const trace = card.trace ? layoutTrace(card.trace) : "";
  // With a traced layout the words sit beside the drawing; without one the tile is as it was.
  const tile = (cls, inner) => trace
    ? `<section class="mtile nts traced${cls}"><div class="mtx">${inner}</div>${trace}</section>`
    : `<section class="mtile nts${cls}">${inner}</section>`;
  if (!notes) return tile(" quiet", `<div class="lab">Map notes</div><b class="say">No notes</b><span>no sourced notes for this map yet</span>`);
  const unsure = notes.confidence === "low" ? " · notes unsure" : "";
  const head = notes.line || notes.note || "";
  const more = [notes.line ? notes.note : "", trace ? "" : notes.juice].filter(Boolean);
  // Beside a traced layout the first note line keeps the size it has without one; the tier line is a
  // quiet footer under the drawing.
  const juice = trace && notes.juice ? `<div class="mjuice">${esc(notes.juice)}</div>` : "";
  const inner = `<div class="lab">Map notes${esc(unsure)}</div>${head ? `<b class="say">${esc(head)}</b>` : ""}${more.map((text) => `<span>${esc(text)}</span>`).join("")}`;
  return trace ? `<section class="mtile nts traced"><div class="mtx">${inner}</div>${layoutTrace(card.trace)}${juice}</section>` : tile("", inner);
}

// The map's layout as our own traced outline (content/map-layouts.yaml), in the game's isometric
// view, with the patch and the source it was redrawn from. Quiet colours: it is a reminder of the
// shape, not a minimap.
function layoutTrace(trace) {
  return `<figure class="mtrace" title="${esc(trace.reference || "")}"><svg viewBox="${esc(trace.viewBox)}" aria-hidden="true"><path d="${esc(trace.path)}" /></svg><figcaption>${esc(trace.caption || "")}</figcaption></figure>`;
}

// A pinnacle or unique map: its bosses (game data), the fight note, and its traced layout, else a
// schematic only when the notes document the layout (never for a random-layout map).
function specialTileHtml(card) {
  const bosses = (card.bosses || []).slice(0, 3).join(" · ");
  const words = [card.fight, card.notes && card.notes.note].filter(Boolean)[0] || "";
  const sketch = card.trace ? layoutTrace(card.trace) : card.layout ? layoutSchematic(card.layout) : "";
  return `<section class="mtile nts special${sketch ? " withmap" : ""}${card.trace ? " traced" : ""}"><div class="mtx"><div class="lab">${esc(card.special === "pinnacle" ? "Pinnacle boss" : "Unique map")}</div><b class="say">${esc(bosses || words || card.name)}</b>${bosses && words ? `<span>${esc(words)}</span>` : ""}</div>${sketch}</section>`;
}

// The documented layout as a schematic: the shape, where one starts and where the boss is, in the
// notes' words. It draws no more than they say (no compass bearing they do not give).
function layoutSchematic(layout) {
  const shape = layout.shape || "arena";
  const paths = {
    linear: `<path d="M10 50 H90" /><circle cx="10" cy="50" r="5" class="st"/><circle cx="90" cy="50" r="7" class="bo"/>`,
    ring: `<circle cx="50" cy="50" r="34" /><circle cx="50" cy="84" r="5" class="st"/><circle cx="50" cy="16" r="7" class="bo"/>`,
    arena: `<rect x="14" y="14" width="72" height="72" rx="10" /><circle cx="50" cy="80" r="5" class="st"/><circle cx="50" cy="45" r="7" class="bo"/>`,
    branching: `<path d="M50 50 L18 18 M50 50 L82 18 M50 50 L18 82 M50 50 L82 82" /><circle cx="50" cy="50" r="5" class="st"/><circle cx="82" cy="18" r="7" class="bo"/>`,
  };
  const svg = paths[shape] || paths.arena;
  const where = [layout.entrance ? `start ${layout.entrance}` : "", layout.boss ? `boss ${layout.boss}` : ""].filter(Boolean).join(" · ");
  return `<figure class="mschem" title="${esc(layout.note || "")}"><svg viewBox="0 0 100 100" aria-hidden="true">${svg}</svg><figcaption>${esc(where || layout.shape)}</figcaption></figure>`;
}

function xpTileHtml(xp) {
  if (!xp || xp.rate == null) {
    return `<section class="mtile xpt quiet"><div class="lab">Experience</div><b class="say">${xp && xp.level ? `Level ${esc(xp.level)}` : "–"}</b><span>rate after two level-ups</span></section>`;
  }
  const next = xp.minutes == null ? "" : xp.minutes < 1 ? "next level any minute" : `next level in ~${xp.minutes < 10 ? xp.minutes.toFixed(0) : Math.round(xp.minutes)} min`;
  return `<section class="mtile xpt" title="${esc(xp.note || "")}"><div class="lab">Experience · level ${esc(xp.level)}</div><b>${esc(xp.rateWords)}</b><span>${esc(next)}</span></section>`;
}

// The experience rate as one line under the map timer: the rate large, the level and the time to the
// next level after it.
function xpLineHtml(xp) {
  if (!xp || xp.rate == null) {
    return `<div class="mxp quiet"><span>XP</span><em>${xp && xp.level ? `level ${esc(xp.level)} · ` : ""}rate after two level-ups</em></div>`;
  }
  const next = xp.minutes == null ? "" : xp.minutes < 1 ? "next level any minute" : `next level in ~${xp.minutes < 10 ? xp.minutes.toFixed(0) : Math.round(xp.minutes)} min`;
  return `<div class="mxp" title="${esc(xp.note || "")}"><span>XP</span><b>${esc(xp.rateWords)}</b><em>${esc([`level ${xp.level}`, next].filter(Boolean).join(" · "))}</em></div>`;
}

// One line under the map card: the session so far.
function sessionStripHtml(m) {
  const s = m.session || {};
  const parts = [
    `${s.maps || 0} map${s.maps === 1 ? "" : "s"}`,
    s.perHour != null ? `${s.perHour}/h` : "",
    s.averageSeconds != null ? `avg ${clock(s.averageSeconds)}` : "",
    s.deaths ? `${s.deaths} death${s.deaths === 1 ? "" : "s"}` : "",
  ].filter(Boolean);
  return `<div class="mstrip"><span class="lab">Session</span><span>${esc(parts.join(" · "))}</span></div>`;
}

// ---------- in the hideout ----------

function hideoutHtml(m) {
  loadTrade();
  const lead = hideoutLead(m);
  return `${hideoutHeadHtml(m)}<div class="hide2" data-lead="${esc(lead)}"><section class="hpanel hsum" data-hpanel="summary">${summaryHtml(m)}</section><section class="hpanel htrade${tradeExpanded(lead) ? " open" : ""}" data-hpanel="trade">${tradeHtml(lead)}</section></div>`;
}

// On a phone the Trade panel is one line until it leads (after the summary's time) or is opened.
function tradeExpanded(lead) {
  return tradeOpen ?? lead === "trade";
}

function hideoutHeadHtml(m) {
  const who = m.character && m.character.name ? [m.character.name, m.character.level ? `level ${m.character.level}` : ""].filter(Boolean).join(" · ") : "";
  const place = { hideout: "Hideout", hub: "Hub", sanctum: "Sanctum", expedition: "Expedition" }[m.kind] || "Between maps";
  return `<header class="mhero hhead"><div class="mzb"><div class="labrow"><span class="lab">Mapping · ${esc(place)}</span></div><div class="mname">${esc(m.place || place)}</div></div>${keepSwitchHtml(m)}<div class="mstat"><div class="lab">${esc(who)}</div></div></header>`;
}

// The keep search switch (server.py keepSearch): one large tap target per mapping keep search, the
// one on the game's clipboard amber, the other grey. On entering the hideout that is search 1 when
// it is the selected goal (it is copied by itself then); otherwise none is until a tap copies one.
function keepSwitchHtml(m) {
  const keep = m.keepSearch;
  if (!keep || !keep.cards || !keep.cards.length) return "";
  const active = keepPick.entered === m.entered ? keepPick.id : keep.auto ? keep.cards[0].id : null;
  const keys = keep.cards.map((card) => {
    const on = card.id === active;
    return `<button class="hkey${on ? " on" : ""}" data-keep="${esc(card.id)}" aria-pressed="${on}" title="${esc(`${card.length}/250 characters`)}"><b>${esc(card.number)}</b><span>${esc(card.label)}</span></button>`;
  }).join("");
  return `<nav class="hkeep" aria-label="Keep search"><span class="lab">Keep search</span><div class="hkeys">${keys}</div></nav>`;
}

// The server compiles the search again from its card ID (the Stash tab's mapping cards), so only the
// companion's own searches reach the clipboard.
async function copyKeep(id) {
  const entered = state.maps.entered;
  if (await post("/api/stash/copy", { card: id, source: "mapping" }, "Copying the keep search", true) == null) return;
  keepPick = { entered, id };
  render();
}

// Which panel leads: the summary for summarySeconds after entering, then Trade; a tap picks either.
function hideoutLead(m) {
  if (hideoutPick.entered === m.entered && hideoutPick.pick) return hideoutPick.pick;
  const now = (state.now || 0) + (Date.now() - receivedAt) / 1000;
  const left = (m.summarySeconds ?? 20) - (now - (m.entered || now));
  if (left > 0) {
    if (hideoutTimer == null) {
      hideoutTimer = setTimeout(() => { hideoutTimer = null; applyHideoutLead(); }, left * 1000 + 50);
    }
    return "summary";
  }
  return "trade";
}

// The lead is set on the existing element, so the change cross-fades instead of redrawing.
function applyHideoutLead() {
  const box = document.querySelector(".hide2");
  if (!box || !state || !state.maps) return;
  const lead = hideoutLead(state.maps);
  // A phone's Trade panel that follows the lead opens with it: that needs a redraw.
  if (tradeOpen == null && box.dataset.lead !== lead) return void render();
  box.dataset.lead = lead;
}

function toggleHideoutLead() {
  const m = state && state.maps;
  if (!m) return;
  const current = hideoutLead(m);
  hideoutPick = { entered: m.entered, pick: current === "summary" ? "trade" : "summary" };
  applyHideoutLead();
}

function summaryHtml(m) {
  const s = m.session || {};
  const last = m.lastMap;
  const lastHtml = last
    ? `<div class="hlast"><div class="lab">Last map</div><div class="hrow"><b>${esc(last.name)}</b><small>${esc(last.tierWords || "")}</small><span class="hclock ${mapPace(last.seconds, last.average)}">${clock(last.seconds)}</span></div><div class="hsub">${esc([last.average != null ? `avg ${clock(last.average)}` : "first time", last.deaths ? `${last.deaths} death${last.deaths === 1 ? "" : "s"}` : "no deaths"].join(" · "))}</div></div>`
    : `<div class="hlast quiet"><div class="lab">Last map</div><div class="hrow"><b>None yet this session</b></div></div>`;
  const stat = (label, value, cls = "", sub = "") => `<div class="hstat${cls ? " " + cls : ""}"><span>${esc(label)}</span><b>${esc(value)}</b>${sub ? `<small>${esc(sub)}</small>` : ""}</div>`;
  const stats = [
    stat("Maps", String(s.maps || 0)),
    stat("Per hour", s.perHour != null ? String(s.perHour) : "–"),
    stat("Average", s.averageSeconds != null ? clock(s.averageSeconds) : "–"),
    // The slowest map's name sits under its time, not on a line of its own.
    stat("Slowest", s.slowest ? `${clock(s.slowest.seconds)}` : "–", "", s.slowest ? s.slowest.name : ""),
    // Red only from one death in every four maps: an occasional death is no alarm.
    stat("Deaths/map", s.deathsPerMap != null ? String(s.deathsPerMap) : "–", s.deathsPerMap != null && s.deathsPerMap >= DEATHS_PER_MAP_BAD ? "bad" : ""),
    // Time in the hideout between two maps; a short label keeps every label on one line on a phone.
    stat("In hideout", s.hideoutSeconds != null ? clock(s.hideoutSeconds) : "–"),
  ].join("");
  const xp = m.xp && m.xp.rate != null
    ? `<div class="hxp" title="${esc(m.xp.note || "")}"><span class="lab">XP</span><b>${esc(m.xp.rateWords)}</b><span>${esc(m.xp.minutes == null ? "" : m.xp.minutes < 1 ? "next level any minute" : `next level ~${Math.round(m.xp.minutes)} min`)}</span></div>`
    : "";
  return `<div class="lab hlab">Session</div>${lastHtml}<div class="hstats">${stats}</div>${xp}`;
}

// ---------- the Trade panel ----------

function loadTrade() {
  if (fixture) {
    tradeData = fixture.trade || null;
    return;
  }
  if (tradeLoading || Date.now() - tradeAt < TRADE_REFRESH_MS) return;
  tradeLoading = true;
  fetch("/api/trade").then((response) => (response.ok ? response.json() : null)).then((data) => {
    tradeData = data;
    tradeAt = Date.now();
  }).catch(() => { tradeAt = Date.now(); }).finally(() => {
    tradeLoading = false;
    render();
  });
}

function spark(values) {
  const points = (values || []).map((value, index) => [index, value]).filter(([, value]) => value != null);
  if (points.length < 2) return `<svg class="spk" viewBox="0 0 48 14" aria-hidden="true"></svg>`;
  const ys = points.map(([, value]) => value);
  const low = Math.min(...ys), high = Math.max(...ys), span = high - low || 1;
  const last = (values.length - 1) || 1;
  const d = points.map(([index, value], n) => `${n ? "L" : "M"}${(index / last * 46 + 1).toFixed(1)} ${(13 - (value - low) / span * 12).toFixed(1)}`).join(" ");
  return `<svg class="spk" viewBox="0 0 48 14" aria-hidden="true"><path d="${d}" /></svg>`;
}

// A price change in racing colours: dearer is green (the item gained against what it is priced in).
function changeHtml(change) {
  if (change == null) return `<em class="chg none">–</em>`;
  const up = change > 0, flat = Math.abs(change) < 0.5;
  return `<em class="chg ${flat ? "even" : up ? "good" : "bad"}">${flat ? "▬" : up ? "▲" : "▼"}${Math.abs(change).toFixed(Math.abs(change) < 10 ? 1 : 0)}%</em>`;
}

function num(value) {
  if (value == null) return "–";
  const v = Number(value);
  return v >= 100 ? Math.round(v).toLocaleString("en") : v >= 10 ? v.toFixed(1) : v.toFixed(2);
}

// A tapped pulse row's 7 days: one point every 4 hours, a faint line at each day, and the week's
// high and low.
function weekChart(values, unit) {
  const points = (values || []).map((value, index) => [index, value]).filter(([, value]) => value != null);
  if (points.length < 2) return `<div class="ewk"><div class="ewkl"><span>7 days</span><span>not enough history yet</span></div></div>`;
  const ys = points.map(([, value]) => value);
  const low = Math.min(...ys), high = Math.max(...ys), span = high - low || 1;
  const last = (values.length - 1) || 1;
  const x = (index) => (index / last * 296 + 2).toFixed(1);
  const d = points.map(([index, value], n) => `${n ? "L" : "M"}${x(index)} ${(84 - (value - low) / span * 78).toFixed(1)}`).join(" ");
  const days = [];
  for (let index = last - 6; index > 0; index -= 6) days.push(`<line x1="${x(index)}" x2="${x(index)}" y1="0" y2="90" />`);
  return `<div class="ewk"><svg viewBox="0 0 300 90" preserveAspectRatio="none" aria-hidden="true"><g>${days.join("")}</g><path d="${d}" /></svg><div class="ewkl"><span>7 days</span><span>high ${num(high)} · low ${num(low)} ${esc(unit)}</span></div></div>`;
}

function pulseRowsHtml(pulse) {
  const rows = (pulse && pulse.rows) || [];
  if (!rows.length) return `<div class="erow none"><span>Economy pulse</span><em class="chg none">no data yet</em></div>`;
  return rows.map((row) => {
    // Mirror · Lock carries both items as parts, each value labelled with its item ("Mirror 6,782 ·
    // Lock 2,139 div"); the others are one value.
    const values = row.parts && row.parts.length
      ? row.parts.map((part) => ({ label: partLabel(part.name), value: part.value, unit: "" }))
      : [{ label: "", value: row.value, unit: UNIT_WORDS[row.unit] || row.unit || "" }];
    const value = values.map((v) => (v.value == null ? `${v.label ? v.label + " " : ""}no data` : `${v.label ? v.label + " " : ""}${num(v.value)} ${v.unit || ""}`.trim())).join(" · ");
    const open = moversOpen === row.key;
    const chart = open && row.week ? weekChart(row.week, UNIT_WORDS[row.unit] || row.unit || "") : "";
    const movers = row.movers && open
      ? `<div class="emov">${[...(row.movers.up || []), ...(row.movers.down || [])].map((m) => `<span>${esc(String(m.name).replace(/^Omen of /, ""))} ${changeHtml(m.changePct)}</span>`).join("")}${row.mean != null ? `<span class="eavg">median ${num(row.value)} · mean ${num(row.mean)} ${esc(UNIT_WORDS[row.unit] || row.unit || "")}</span>` : ""}</div>`
      : "";
    const tappable = row.movers || row.week ? ` data-pulse="${esc(row.key)}"` : "";
    const unit = row.parts ? " div" : "";
    // With its values labelled the row needs no label of its own: the labelled values take its place.
    return `<div class="erow${row.value == null ? " none" : ""}${row.parts && row.parts.length ? " parts" : ""}"${tappable}><span class="elab">${esc(row.label)}${tappable ? (open ? " ▾" : " ›") : ""}</span><b>${esc(value + unit)}</b>${changeHtml(row.changePct)}${spark(row.sparkline)}</div>${chart}${movers}`;
  }).join("");
}

// An item's name cut to its word that is read ("Mirror of Kalandra" is "Mirror", "Hinekora's Lock"
// is "Lock").
function partLabel(name) {
  const words = String(name || "");
  return words.includes(" of ") ? words.split(" of ")[0] : words.split(" ").pop();
}

function sellRowsHtml(sell) {
  const bands = (sell && sell.bands) || [];
  if (!bands.length) return `<div class="srow none"><span>No sell bands yet</span><small>price a class in the Stash tab</small></div>`;
  return bands.map((band) => {
    const stale = band.freshness !== "fresh";
    const age = band.hours != null ? (band.hours < 1 ? "just now" : `${Math.round(band.hours)} h old`) : "";
    return `<button class="srow${stale ? " stale" : ""}" data-band="${esc(band.id)}" data-class="${esc(band.itemClass)}"><span>${esc(band.label)}</span><b>${esc(band.listAt || "")}</b><small>${esc([band.count != null ? `~${band.count}` : "", stale ? age : ""].filter(Boolean).join(" · "))}</small></button>`;
  }).join("") + `<div class="smore" hidden></div>`; // app.js fit() says how many bands found no room
}

// Between leagues the pulse is the last one stored (pulse.stale), so it says whose prices and when.
function staleHtml(pulse) {
  if (!pulse || !pulse.stale) return "";
  const when = pulse.lastFetch ? new Date(pulse.lastFetch).toLocaleString("en", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "";
  return `<div class="study">Last prices: ${esc([pulse.league, when].filter(Boolean).join(", "))}</div>`;
}

function studyHtml(study) {
  if (!study) return "";
  return `<div class="study${study.attention ? " attn" : ""}">${esc(study.words || "")}</div>`;
}

// Phone: the Trade panel collapses to one line, the divine rate and how many bands are ready.
function tradeLineHtml(data, lead) {
  const rows = (data && data.pulse && data.pulse.rows) || [];
  const divine = rows.find((row) => row.key === "divine");
  const rate = divine && divine.value != null ? `1 div = ${num(divine.value)} ex` : "Trade";
  const ready = data && data.sell ? data.sell.ready : 0;
  return `<button class="tline" data-trade-toggle><span>${esc(rate)}</span>${divine ? changeHtml(divine.changePct) : ""}<span>· ${ready} band${ready === 1 ? "" : "s"} ready</span><i>${tradeExpanded(lead) ? "▾" : "›"}</i></button>`;
}

function tradeHtml(lead) {
  const data = tradeData;
  if (!data) return `${tradeLineHtml(null, lead)}<div class="tbody"><div class="lab hlab">Trade</div><div class="empty">Reading prices…</div></div>`;
  return `${tradeLineHtml(data, lead)}<div class="tbody"><div class="lab hlab">Trade</div><div class="epulse">${pulseRowsHtml(data.pulse)}</div>${staleHtml(data.pulse)}${arbitrageHtml(data.arbitrage)}<div class="lab hlab">Ready to sell <span class="fine">tap to copy the search</span></div><div class="sells">${sellRowsHtml(data.sell)}</div>${studyHtml(data.study)}</div>`;
}

// ---------- arbitrage (the Trade panel and the town view) ----------

const ARB_ROWS = 3; // rows shown per list; the server sends up to five

function pctWords(value) {
  if (value == null) return "–";
  const v = Math.abs(Number(value));
  return `${v.toFixed(v < 10 ? 1 : 0)}%`;
}

function arbRow(kind, what, value, sub, cls = "", mark = "") {
  return `<div class="arow${cls ? " " + cls : ""}"><span class="ak">${esc(kind)}</span><span class="aw">${esc(what)}${mark}</span><b>${esc(value)}</b><small>${esc(sub)}</small></div>`;
}

// The last arbitrage scan (trade.py arbitrage_panel), compact. In a league's first week the Exalted
// loops lead ("+33 ex per Omen of Light", "~9/day"), then momentum, seasonal picks from the archived
// leagues, spot routes (a dot when the previous scan had the route too) and hourly moves; later the
// loops follow the spot routes. A route or loop starting in a falling currency says "stale listings,
// act fast". One fine line says how old the scan is, how many suspect spreads were left out, and that
// these are poe.ninja averages.
function arbitrageHtml(arb) {
  if (!arb) return "";
  const rows = [];
  const loopRows = () => {
    for (const l of (arb.loops || []).slice(0, ARB_ROWS)) {
      rows.push(arbRow("Loop", l.label, l.capacityWords || "", `${l.loop} · ${num(l.costExalted)} ex in${l.withInflation ? " · stale listings, act fast" : ""}`));
    }
  };
  if (arb.loopsFirst) loopRows();
  for (const m of (arb.momentum || []).slice(0, ARB_ROWS)) {
    rows.push(arbRow("Rising", m.item, `+${pctWords(m.risePct)} 48 h`, `${num(m.volumeDivine)} div/day · day ${m.leagueDay}`));
  }
  for (const s of (arb.seasonal || []).slice(0, ARB_ROWS)) {
    rows.push(arbRow("Season", s.item, `+${pctWords(s.minGainPct)} 3 d`, `in ${s.leagues} league${s.leagues === 1 ? "" : "s"}`));
  }
  for (const r of (arb.routes || []).slice(0, ARB_ROWS)) {
    const seen = r.seenBefore ? `<i class="aseen" title="also in the previous scan">●</i>` : "";
    rows.push(arbRow("Spot", r.route, `+${pctWords(r.spreadPct)}`, `${num(r.buyVolumeDivine)} / ${num(r.sellVolumeDivine)} div/day${r.withInflation ? " · stale listings, act fast" : ""}`, "", seen));
  }
  if (!arb.loopsFirst) loopRows();
  for (const t of (arb.temporal || []).slice(0, ARB_ROWS)) {
    const hours = t.cheapest && t.dearest ? `low ${t.cheapest.slice(0, 5)} · high ${t.dearest.slice(0, 5)} UTC` : `moves ${pctWords(t.move3hPct)} in 3 h`;
    const median = t.vsDayMedianPct == null ? "" : `${t.vsDayMedianPct < 0 ? "−" : "+"}${pctWords(t.vsDayMedianPct)} vs 24 h median`;
    rows.push(arbRow("Hourly", t.item, hours, median));
  }
  const age = arb.ageHours == null ? "" : arb.ageHours < 1 ? "this hour" : `${Math.round(arb.ageHours)} h ago`;
  const body = rows.length ? rows.join("") : `<div class="arow none"><span class="aw">${esc(arb.reason || "Nothing above the threshold")}</span></div>`;
  const suspect = arb.suspectCount ? `${arb.suspectCount} suspect spread${arb.suspectCount === 1 ? "" : "s"} left out` : "";
  const fine = [age ? `scanned ${age}` : "", suspect, arb.caveat || "poe.ninja averages, check the exchange"].filter(Boolean).join(" · ");
  return `<section class="arb" aria-label="Arbitrage"><div class="lab hlab">Arbitrage</div>${body}<div class="afine">${esc(fine)}</div></section>`;
}

async function copyBand(id, itemClass) {
  await post("/api/stash/copy", { card: id, source: "band", band: { itemClass } }, "Copying the search", true);
}

// ---------- the Run tab ----------

function mapsRunHtml() {
  const m = state && state.maps;
  if (!m) return "";
  const s = m.session || {};
  const parts = [
    `${s.maps || 0} map${s.maps === 1 ? "" : "s"}`,
    s.perHour != null ? `${s.perHour} per hour` : "",
    s.averageSeconds != null ? `average ${clock(s.averageSeconds)}` : "",
    s.slowest ? `slowest ${s.slowest.name} ${clock(s.slowest.seconds)}` : "",
    s.deathsPerMap != null ? `${s.deathsPerMap} deaths per map` : "",
    s.hideoutSeconds != null ? `${clock(s.hideoutSeconds)} in the hideout between maps` : "",
    m.xp && m.xp.rate != null ? `XP ${m.xp.rateWords}` : "",
  ].filter(Boolean);
  return `<div class="mrun"><span class="lab">Mapping session</span><span>${esc(parts.join(" · "))}</span></div>`;
}

document.addEventListener("click", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  if (!target || !state || !state.maps) return;
  const keep = target.closest("[data-keep]");
  if (keep) return void copyKeep(keep.dataset.keep);
  const band = target.closest("[data-band]");
  if (band) return void copyBand(band.dataset.band, band.dataset.class);
  const toggle = target.closest("[data-trade-toggle]");
  if (toggle) {
    tradeOpen = !tradeExpanded(hideoutLead(state.maps));
    return void render();
  }
  const pulse = target.closest("[data-pulse]");
  if (pulse) {
    moversOpen = moversOpen === pulse.dataset.pulse ? null : pulse.dataset.pulse;
    return void render();
  }
  if (target.closest(".hpanel") && !target.closest("button")) toggleHideoutLead();
});
