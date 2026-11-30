// Trials mode (companion.trials): while in the Trial of the Sekhemas or the Trial of Chaos the Field
// view is the trial view, and after it ends a summary card until it is closed. The campaign glance's
// colour language: amber only for something to do here (the Death Crystals left, keys to spend) and
// the Chaos modifiers, warnings to play around (the newest in a strong amber treatment),
// green faster, red slower or a death, grey level or nothing. Every delta is coloured by one rule,
// the server's tone: grey inside an even band around its reference (trials.band, a share of it),
// green faster and red slower outside it. The one baseline of every coloured delta is the median (of
// the room type on its floor, the floor, the whole run) over the character's last trials, its band
// capped (trials.BAND_MAX_SECONDS) so a long floor's deficit still shows. A delta against a best (the
// header's "vs best" figure, a floor's or run's best) has no wide band (trials.best_tone): any time
// under the best is green, up to two seconds over grey, further over red. The running room counts
// down to its best; a new best gets a green "best" tag. Shared helpers (esc, clock, signed, post,
// render, state) come from app.js, which loads after it.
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
  // A room without a named type, whether it said only that it was done ("Other room") or is still
  // running: a doorway.
  room: `<path d="M5 21V10a7 7 0 0 1 14 0v11M3 21h18"/><circle cx="15" cy="15" r=".9"/>`,
  // An untimed gap (no completion line, so no room the log named): a dashed doorway with a question mark.
  unknown: `<path d="M5 21V10a7 7 0 0 1 14 0v11" stroke-dasharray="2.4 2.2"/><path d="M3 21h18"/><path d="M9.8 11.4a2.2 2.2 0 1 1 3.2 2c-.7.4-1 .8-1 1.5v.6"/><circle cx="12" cy="18" r=".9"/>`,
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
// The trend ("getting faster", "getting slower", "flat") says which way times move; "consistent" or
// "varies" says how far the last few scatter.
// Its arrow, drawn (a text arrow falls back to a font that sets it too small to read).
const TREND_ARROWS = { faster: "M2 3l7.5 7M10 4.5V10H4.5", slower: "M2 10l7.5-7M4.5 2.5H10V8", flat: "M1.5 6h9M7 2.5L10.5 6 7 9.5" };
const MODS_SHOWN = 8; // the newest modifiers listed; older ones are counted
const TONES = ["good", "bad", "even"];
const TREND_MIN = 4; // trials.TREND_MIN_TRIALS: a trend needs this many trials

let trialDismissed = null; // the summary closed on this device, until the server says so too
let trialOpen = null; // { id, floor }: the floor opened on this device in a long run's summary
let trialBig = null; // { id, key }: the room type whose chart is opened large on this device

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

// A delta in its tone (against the median); a new best adds a small green "best" tag, and its delta
// is green with it (a record is never grey beside its own badge). A star marks a delta against the
// type's median across all floors, used while its own floor has no earlier time.
function trialDelta(delta, tone, pb, fallback) {
  // Its word in a span of its own, so a narrow chip can show a small star in its place (trials.css).
  const tag = pb ? `<i class="tm-pb"><span>best</span></i>` : "";
  if (delta == null) return tag;
  const star = fallback ? `<sup class="tm-fb" title="against all floors">*</sup>` : "";
  return `<em class="tm-d ${pb ? "good" : tone || ""}">${delta === 0 ? "±0:00" : signed(delta)}${star}</em>${tag}`;
}

// The note that explains the star, when any delta on the screen carries one.
function fallbackNote(items) {
  return items.some((item) => item.fallback && item.delta != null) ? ` <span class="tm-vsm">· * all floors (none yet on this one)</span>` : "";
}

// The live clocks for tick(): run, floor and room (or round), the run's pace and the running room's
// countdown to its best. The room clock is green while under its best, white up to its median's even
// band and red past it.
function trialTimer(el, kind, drift) {
  const t = state && state.trial;
  if (!t || t.phase !== "live") return "";
  const r = t.kind === "chaos" ? t.round : t.room;
  const roomSeconds = r ? r.seconds + (r.running ? drift : 0) : null;
  const past = r && r.median != null ? roomSeconds - r.median : null;
  const toBest = r && r.best != null ? r.best - roomSeconds : null;
  if (kind === "trialrung") {
    // A rung of the unknown room's ladder: its time greys once the room clock passes it; past the
    // median the whole rung greys; the Escape rung goes once its countdown would have started. The
    // next time the clock will pass is boxed.
    const at = Number(el.dataset.at);
    const passed = roomSeconds != null && roomSeconds > at;
    el.classList.toggle("passed", passed);
    // The names stay equally legible whatever the clock has passed: only the passed times grey.
    const next = ladderNext(r, roomSeconds);
    el.classList.toggle("next", !passed && next != null && at === next.at);
    const rung = el.parentElement;
    if (el.dataset.until) rung.hidden = roomSeconds != null && roomSeconds > Number(el.dataset.until);
    return clock(at);
  }
  if (kind === "trialnext" || kind === "trialnextlab") {
    // The unknown room's countdown, in the slot and size of Escape's "to best": the time to the next
    // threshold on its ladder (the boxed one), "0:11 to Other room best", then "0:19 to Ritual
    // median"; past every median, how far past the slowest one, in red. Never green: the type is a guess.
    const next = ladderNext(r, roomSeconds);
    if (next) {
      if (kind === "trialnextlab") return `to ${next.label} ${next.role}`;
      setTone(el, "");
      // Rounded up, so it never reads 0:00 a second before the threshold is passed.
      return clock(Math.ceil(next.at - roomSeconds));
    }
    const last = ladderSlowest(r, roomSeconds);
    if (!last) return "";
    if (kind === "trialnextlab") return `over ${last.label} median`;
    setTone(el, "bad");
    return clock(roomSeconds - last.median);
  }
  if (kind === "trialleft" || kind === "trialleftlab") {
    // At the merchant: the time left before the run falls behind the best run's time to this floor's
    // end ("3:02 left", green), then how far past it the run is ("0:12 over", red).
    const tg = t.target;
    if (!tg) return "";
    const left = tg.seconds - (t.seconds + (t.running ? drift : 0));
    if (kind === "trialleftlab") return left > 0 ? "left to beat it" : "over it";
    setTone(el, left > 0 ? "good" : "bad");
    return clock(Math.abs(left));
  }
  // Past its median's even band the room clock is red, and the line under it says by how much.
  const overMedian = past != null && past > (r.band || 0);
  if (kind === "trialroombest" || kind === "trialroombestlab") {
    // The gap to the room type's best keeps this place for the whole room: "0:12 to best" (green)
    // while it can still be beaten, then "0:01 over best", red with the clock once it is past the
    // median. With no best yet, only the median's "0:08 over median" once past it.
    if (toBest == null) {
      if (!overMedian) return "";
      if (kind === "trialroombestlab") return "over median";
      setTone(el, "bad");
      return clock(past);
    }
    if (kind === "trialroombestlab") return toBest > 0 ? "to best" : "over best";
    setTone(el, toBest > 0 ? "good" : overMedian ? "bad" : "");
    return clock(Math.abs(toBest));
  }
  if (kind === "trialroomsub") {
    // The dim reference line is the median throughout; past it, it says by how much, in red.
    if (!r || r.median == null) return el.dataset.words || "";
    const allFloors = r.fallback ? " (all floors)" : "";
    setTone(el, overMedian && toBest != null ? "bad" : "");
    return overMedian && toBest != null ? `median ${clock(r.median)}${allFloors} · ${clock(past)} over` : `median ${clock(r.median)}${allFloors}`;
  }
  if (kind === "trialpace") {
    // A floor done: the floor against its median, the one value the reward room's tile shows too.
    const fp = t.kind === "sekhema" && t.floor && t.floor.done ? t.floor.par : null;
    if (fp && fp.delta != null) {
      setTone(el, fp.tone || "");
      return fp.delta === 0 ? "±0:00" : signed(fp.delta);
    }
    // The finished rooms against their medians, plus the running room's time past its median.
    const p = t.pace;
    const extra = past != null && past > 0 ? past : 0;
    if (!p && !extra) {
      setTone(el, "");
      return "–";
    }
    const value = (p ? p.seconds : 0) + extra;
    setTone(el, toneOf(value, p ? p.band : r.band));
    return signed(value);
  }
  let seconds = null;
  let over = false;
  let under = false;
  if (kind === "trialrun") {
    seconds = t.seconds + (t.running ? drift : 0);
  } else if (kind === "trialfloor" && t.floor) {
    seconds = t.floor.seconds + (t.floor.running ? drift : 0);
    const best = floorBest(t).seconds;
    over = best != null && seconds - best > (t.floor.band || 0);
  } else if (kind === "trialroom" && r) {
    seconds = roomSeconds;
    over = past != null && past > (r.band || 0);
    under = toBest != null && toBest > 0 && el.classList.contains("tm-big");
    // A room of unknown type is neutral until it is past the slowest median of the types it may still
    // be, then red: never green, which a guessed type cannot earn.
    const rungs = (r.ladder || []).filter((row) => row.until == null || roomSeconds <= row.until);
    if (!r.known && rungs.length) {
      over = roomSeconds > Math.max(...rungs.map((row) => row.median));
      under = false;
    }
  }
  el.classList.toggle("over", over);
  el.classList.toggle("under", under);
  const words = clock(seconds);
  el.classList.toggle("long", words.length >= 5);
  el.classList.toggle("longer", words.length >= 7);
  return words;
}

// The next time the unknown room's clock will pass on its ladder (the boxed one): its value, which
// type and whether it is that type's best or median; null once past every median.
function ladderNext(r, seconds) {
  if (!r || !r.ladder || seconds == null) return null;
  let next = null;
  for (const row of r.ladder) {
    if (row.until != null && seconds > row.until) continue;
    for (const [at, role] of [[row.best, "best"], [row.median, "median"]]) {
      if (at != null && at >= seconds && (next == null || at < next.at)) next = { at, role, label: row.label };
    }
  }
  return next;
}

// The type with the slowest median the unknown room may still be, once its clock is past every
// threshold: what its red countdown is measured from.
function ladderSlowest(r, seconds) {
  if (!r || !r.ladder || seconds == null) return null;
  const rows = r.ladder.filter((row) => (row.until == null || seconds <= row.until) && row.median != null);
  return rows.length ? rows.reduce((a, b) => (b.median > a.median ? b : a)) : null;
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

// The best time for the floor being played that its clock is held to: of this class and ascendancy
// when there is one (the header's "vs best" prefers the same), else overall.
function floorBest(t) {
  const best = (t.floor && t.floor.best) || {};
  if (best.class != null) return { seconds: best.class, words: `best ${(t.character && t.character.classWords) || "this class"} ${clock(best.class)}` };
  if (best.overall != null) return { seconds: best.overall, words: `best overall ${clock(best.overall)}` };
  return { seconds: null, words: "no best yet" };
}

// One chip per finished room or round: its icon, its time and the delta to the median for its type.
// The strip keeps the height of two rows of chips from the first room on (live), so the room clock
// above it never moves as the floor's rooms fill it.
function trialStripHtml(items, label, live = false) {
  if (!items.length) return `<div class="tm-strip quiet${live ? " live" : ""}"><span class="lab">${esc(label)}</span><div class="tm-chips"><span class="tm-none">none done yet</span></div></div>`;
  const chip = (item) => {
    const unknown = item.type === "unknown" || item.type === "merchant" || item.result === "died" || item.result === "left";
    const words = item.result === "died" ? "died" : "";
    // An untimed gap (no completion line) says so in a word and is a thinner chip: not a room the
    // log named, so not one to compare.
    const gap = item.type === "unknown";
    return `<span class="tm-chip${unknown ? " dim" : ""}${gap ? " gap" : ""}${item.result === "died" ? " died" : ""}" title="${esc(item.label)}">${trialIcon(item.icon || item.type)}${gap ? `<span class="tm-gw">gap</span>` : ""}<b>${clock(item.seconds)}</b>${words ? `<i>${words}</i>` : trialDelta(item.delta, item.tone, item.pb, item.fallback)}</span>`;
  };
  return `<div class="tm-strip${live ? " live" : ""}"><span class="lab">${esc(label)} <span class="tm-vsm">· vs median</span>${fallbackNote(items)}</span><div class="tm-chips">${items.map(chip).join("")}</div></div>`;
}

// A signed delta, "±0:00" when level.
function signedZ(delta) {
  return delta === 0 ? "±0:00" : signed(delta);
}

// The header: the room's (round's) name on one line; on the right two figures of one size, then the
// run clock, in this order on every screen: the run against its medians ("Run vs median", what it
// covers as its caption: "rooms so far", "rounds 1–6"), then the run's split against the best
// comparable run (of this class and ascendancy when there is one) at the latest boundary both have,
// grouped with the run clock it belongs to: "Run at room 3 exit +0:18 behind best Stormweaver" (the
// run's time there, never the room's own, so it cannot be read as a room against its type's best),
// then the run clock with the best run's time to the floor's end as a small caption. lab may be
// [long, short]: the short eyebrow on narrow screens.
function trialHeadHtml(lab, name, nameIcon, cls = "") {
  const t = state.trial;
  const cp = t.checkpoint;
  const failed = t.result === "failed";
  const floorDone = t.kind === "sekhema" && t.floor && t.floor.done;
  // Which best ("Stormweaver", "overall") leads the caption, on a line of its own where the header is narrow.
  const words = cp ? cp.whichWords : t.target ? t.target.whichWords : "best";
  const who = words.startsWith("best ") ? words.slice(5) : "";
  const where = (at) => (who ? `<span class="tm-who">${esc(who)}</span><span class="tm-at"><span class="tm-sep"> · </span>${esc(at)}</span>` : esc(at));
  // A label breaks where the header is narrow: "Run" / "vs median", "Run at" / "room 3 exit".
  const twoPart = (words) => {
    const vs = words.indexOf(" vs ");
    const at = words.indexOf(" at ");
    const [first, rest] = vs >= 0 ? [words.slice(0, vs), words.slice(vs + 1)] : at >= 0 ? [words.slice(0, at + 3), words.slice(at + 4)] : [words, ""];
    return rest ? `${esc(first)} <span class="tm-vsw">${esc(rest)}</span>` : esc(first);
  };
  const fig = (label, value, tone, caption, timer, cls = "") => `<div class="tm-pc${cls ? " " + cls : ""}"><div class="lab">${label}</div><b class="tm-pace ${tone}"${timer ? ` data-timer="${timer}"` : ""}>${value}</b><small>${caption}</small></div>`;
  // "behind best Stormweaver": which way, then which best, on two lines where the header is narrow.
  const versus = (words) => {
    const at = words.indexOf("best ");
    return at > 0 ? `<span class="tm-at">${esc(words.slice(0, at).trim())}</span><span class="tm-sep"> </span><span class="tm-who">${esc(words.slice(at))}</span>` : esc(words);
  };
  const chaos = t.kind === "chaos";
  const vsBest = cp
    ? fig(twoPart(cp.split), signedZ(cp.delta), cp.tone || "even", versus(cp.versusWords || `vs ${cp.whichWords}`), "", "split")
    : fig(`${chaos ? "Attempt" : "Run"} vs best`, "–", "none", t.target ? where(chaos ? "from round 1's end" : "from room 1's exit") : "no best yet", "", "split");
  const medianWords = t.paceWords || (floorDone ? `Floor ${t.floor.index} vs median` : `${chaos ? "Attempt" : "Run"} vs median`);
  const vsMedian = fig(twoPart(medianWords), "", "", esc(t.paceScope || ""), "trialpace");
  const tg = t.target;
  const caption = tg ? `${esc(tg.label)} ${clock(tg.seconds)}` : "";
  const run = `<div class="tm-rc"><div class="lab">${esc(t.kind === "chaos" ? "Attempt" : "Run")}</div><div class="tm-clock" data-timer="trialrun">–</div><small>${caption}</small></div>`;
  // The split sits next to the run clock, its own figure: the median pace first.
  const figures = failed ? "" : `<div class="tm-figs">${vsMedian}${vsBest}</div>`;
  const [long, short] = Array.isArray(lab) ? lab : [lab, null];
  const eyebrow = short ? `<div class="lab"><span class="tm-long">${esc(long)}</span><span class="tm-short">${esc(short)}</span></div>` : `<div class="lab">${esc(long)}</div>`;
  // A name given in parts ("Round 3 ·", "Kill all") wraps only between them.
  const named = Array.isArray(name) ? name.map((part) => `<b class="tm-np">${esc(part)}</b>`).join(" ") : esc(name);
  return `<header class="tm-hero${cls ? " " + cls : ""}"><div class="tm-zb">${eyebrow}<div class="tm-name">${nameIcon || ""}<span>${named}</span></div></div><div class="tm-stat"><div class="tm-clocks">${figures}${run}</div></div></header>`;
}

// The header's name stays on one line: a name too long for it ("Other room done", "Round 7 · Kill in
// circles") is set smaller until it fits, so the header never grows a line and moves what is under it.
// Called by app.js fit() after every render.
function fitTrialNames() {
  // An eyebrow with a short form (the reward room's, with the boss's name) falls back to it whenever
  // the full one does not fit on its line, at every size, rather than being cut.
  for (const lab of document.querySelectorAll(".tm-hero .tm-zb > .lab")) {
    if (!lab.querySelector(".tm-short")) continue;
    lab.classList.remove("short");
    if (lab.offsetParent && lab.scrollWidth > lab.clientWidth + 1) lab.classList.add("short");
  }
  for (const name of document.querySelectorAll(".tm-hero:not(.sum) .tm-name > span")) {
    name.style.fontSize = "";
    if (!name.offsetParent || name.scrollWidth <= name.clientWidth + 1) continue;
    name.style.fontSize = `${Math.max(0.5, (name.clientWidth / name.scrollWidth) * 0.98).toFixed(3)}em`;
  }
}

// The running room's (round's) clock, tinted by its best and median, with its countdown to the best
// beside it ("0:12 to best", then "0:01 over best"). A room of unknown type counts down to the next
// threshold on its ladder in the same place ("0:11 to Other room best").
function roomClockHtml(unknown = false) {
  const [value, words] = unknown ? ["trialnext", "trialnextlab"] : ["trialroombest", "trialroombestlab"];
  return `<div class="tm-big" data-timer="trialroom">–</div><div class="tm-rb"><b data-timer="${value}"></b><span data-timer="${words}"></span></div>`;
}

// The dim line under the room clock: its reference words, which trialTimer swaps from the median to the
// best once the clock is past the median.
function roomSubHtml(words) {
  return `<div class="tm-sub" data-timer="trialroomsub" data-words="${esc(words)}">${esc(words)}</div>`;
}

// A room whose type the log names only when it is done: a ladder of the types it may be on this
// floor, fastest median first, with their best and median times to pass. Every name stays equally
// legible; each time greys as the room clock passes it and the next one is boxed, named by the
// countdown above the ladder ("0:19 to Ritual median") (trialTimer, trialrung, trialnext). The
// ladder is set smaller than that countdown: it supports it.
function ladderHtml(rows) {
  if (!rows || !rows.length) return "";
  const star = (r) => (r.fallback ? `<sup class="tm-fb">*</sup>` : "");
  const rung = (r) => `<div class="tm-lr">${trialIcon(r.icon)}<span>${esc(r.label)}${star(r)}</span><b data-timer="trialrung" data-at="${esc(r.best)}"${r.until != null ? ` data-until="${esc(r.until)}"` : ""}>${clock(r.best)}</b><b class="md" data-timer="trialrung" data-role="median" data-at="${esc(r.median)}">${clock(r.median)}</b></div>`;
  const note = rows.some((r) => r.fallback) ? `<div class="tm-lnote">* all floors: none yet on this one</div>` : "";
  return `<div class="tm-ladder"><div class="tm-lr tm-lh"><span></span><span>Could be</span><span>best</span><span>median</span></div>${rows.map(rung).join("")}${note}</div>`;
}

// A room (round) just done: its time large and neutral, and its delta to its type's median as a
// second large figure in its tone, as the chip it becomes; a new best adds a green "new best" tag
// and its gain on the previous best in green. The best is neutral words under them otherwise. With no
// median yet the delta to the best stands in, grey.
function justDoneHtml(item, label, extra = "") {
  const tag = item.pb ? `<i class="tm-pb">new best</i>` : "";
  let delta;
  if (item.delta != null) {
    delta = `<div class="tm-bd ${item.tone || ""}"><b>${item.delta === 0 ? "±0:00" : signed(item.delta)}</b><span>vs median ${clock(item.median)}${item.fallback ? " (all floors)" : ""}</span>${tag}</div>`;
  } else if (item.best != null) {
    delta = `<div class="tm-bd ${item.bestTone || ""}"><b>${signedZ(item.bestDelta)}</b><span>vs best</span>${tag}</div>`;
  } else {
    delta = `<div class="tm-bd quiet"><span>first of its kind</span></div>`;
  }
  let sub = item.delta != null && item.best != null ? esc(`${item.pb ? "previous best" : "best"} ${clock(item.best)}`) : item.delta == null && item.best != null ? "no median for its type yet" : "";
  if (item.pb && item.delta != null && item.bestDelta != null) sub += ` <em class="tm-d good">${signed(item.bestDelta)}</em>`;
  // With the next room's clock beside it (extra), the room just done keeps the left of the card and
  // the running clock the right, about half its size, so the done card never hides what is running.
  const done = `<div class="lab">${esc(label)}</div><div class="tm-big">${clock(item.seconds)}</div>${delta}${sub ? `<div class="tm-sub">${sub}</div>` : ""}`;
  return extra
    ? `<section class="tm-tile main justdone withnext"><div class="tm-jd">${done}</div>${extra}</section>`
    : `<section class="tm-tile main justdone">${done}</section>`;
}

// The next room's clock beside a room just done: "now · room 4" over its running time, a dot showing
// it runs.
function nextClockHtml(seq) {
  return `<div class="tm-next"><span><i class="tm-live" aria-hidden="true"></i>now · room ${esc(seq)}</span><b data-timer="trialroom">–</b></div>`;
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
  const numbered = t.floors > 1 || t.mode === "endgame";
  const long = ["Trial of the Sekhemas", `${t.floor.name}${numbered ? ` · floor ${t.floor.index}` : ""}`, floorDone ? `${t.floor.boss || "boss"} down` : `room ${seq}`].join(" · ");
  // On a narrow screen the reward room's eyebrow (with the boss's name the longest) is shortened
  // rather than cut.
  const lab = floorDone ? [long, `Sekhemas · floor ${t.floor.index} · boss down`] : long;
  let name;
  let nameIcon;
  if (floorDone) [name, nameIcon] = ["Floor done", trialIcon("boss")];
  else if (just) [name, nameIcon] = [`${just.label} done`, trialIcon(just.icon)];
  else if (room && room.known) [name, nameIcon] = [room.label, trialIcon(room.icon)];
  else [name, nameIcon] = [`Room ${seq}`, trialIcon("room")];
  const head = trialHeadHtml(lab, name, nameIcon);
  let tile;
  if (floorDone) {
    // The reward room: the run at the floor's finish against the best run there leads, large in its
    // tone, and the floor against its median comes second (the same value as the header's vs
    // median); with no best run yet the median leads. The best floor is neutral words. Keys still held
    // are the one thing left to do here.
    const f = t.floor;
    const best = f.best && f.best.overall;
    const par = f.par || {};
    const cp = t.checkpoint && t.checkpoint.label.startsWith("floor ") ? t.checkpoint : null;
    const keys = Object.entries(t.keys || {}).filter(([, count]) => count > 0);
    const todo = keys.length ? `<div class="tm-obj"><b>${keys.reduce((sum, [, c]) => sum + c, 0)}</b> key${keys.length === 1 && keys[0][1] === 1 ? "" : "s"} to spend on caches</div>` : "";
    const later = f.index > 1 && best != null ? [`best floor ${clock(best)}`] : [];
    // The floor's own time stands beside the large delta, so the card says what the delta is of.
    const hero = (cls, value) => `<div class="tm-fdone"><div class="tm-big ${cls}">${value}</div><div class="tm-ftime"><b>${clock(f.seconds)}</b><small>floor time</small></div></div>`;
    let big;
    if (cp) {
      const words = cp.delta < 0 ? "ahead of" : cp.delta > 0 ? "behind" : "level with";
      const median = par.delta != null ? `<div class="tm-bd ${par.tone || ""}"><b>${signedZ(par.delta)}</b><span>vs median floor ${clock(par.median)}</span></div>` : "";
      // Ahead of the best run at the floor's finish is a new best to this point: a green tag, as on the summary.
      const tag = cp.delta < 0 ? ` <i class="tm-pb">new best</i>` : "";
      big = `${hero(cp.tone || "", signedZ(cp.delta))}<div class="tm-sub">${esc([`${words} ${cp.whichWords} ${clock(cp.best)}`, ...later].filter(Boolean).join(" · "))}${tag}</div>${median}`;
    } else if (par.delta != null) {
      big = `${hero(par.tone || "", signedZ(par.delta))}<div class="tm-sub">${esc([`vs median floor ${clock(par.median)}`, ...later].filter(Boolean).join(" · "))}</div>`;
    } else if (best != null) {
      big = `<div class="tm-big">${clock(f.seconds)}</div><div class="tm-sub">${esc(["no median for this floor yet", ...later].filter(Boolean).join(" · "))}</div>`;
    } else {
      big = `<div class="tm-big${f.index > 1 ? "" : " dim"}">${clock(f.seconds)}</div><div class="tm-sub">first time to this floor's end</div>`;
    }
    const head = cp ? `${f.index > 1 ? "Run at floor" : "Floor"} ${esc(f.index)} · ${esc(f.name)} finish · vs ${esc(cp.whichWords)}` : `Floor ${esc(f.index)} · ${esc(f.name)} done`;
    tile = `<section class="tm-tile main"><div class="lab">${head}</div>${big}${todo}</section>`;
  } else if (just) {
    // A room just done leads for a few seconds: its time, and its delta to the best for its type.
    tile = justDoneHtml(just, `${just.label} done · room ${just.seq}`, nextClockHtml(room ? room.seq : seq + 1));
  } else if (room && room.type === "merchant") {
    // The merchant is not timed: its clock is small and grey. The tile's large figure is what the
    // shopping costs: the time left before the run falls behind the best run's time to this floor's
    // end (green), then how far past it the run is (red). The keys stay in the side tile.
    const tg = t.target;
    const what = tg ? `${tg.whichWords}'s ${tg.floor != null ? "floor end" : "run"} ${clock(tg.seconds)}` : "";
    const left = tg
      ? `<div class="tm-mleft"><div class="lab">Run vs ${esc(what)}</div><div class="tm-big" data-timer="trialleft">–</div><div class="tm-sub" data-timer="trialleftlab"></div></div>`
      : `<div class="tm-sub">no best run to this floor's end yet</div>`;
    tile = `<section class="tm-tile main merchant"><div class="lab">Merchant · not timed</div><div class="tm-mclock"><b data-timer="trialroom">–</b><span>at the merchant</span></div>${left}</section>`;
  } else {
    const obj = room && room.objective;
    // The Death Crystals still to reach: the one thing to do here, in amber.
    const objective = obj ? `<div class="tm-obj${obj.remaining === 0 ? " done" : ""}"><b>${esc(obj.remaining)}</b> Death Crystal${obj.remaining === 1 ? "" : "s"} left</div>` : "";
    const sub = !room || !room.known ? "its type shows when Balbala calls it" : room.median != null ? `median ${clock(room.median)}${room.fallback ? " (all floors)" : ""}` : room.best != null ? "no median for its type yet" : "no time for this type yet";
    // A room of unknown type: the ladder of the types it may be stands in for its best and median.
    const lad = room && !room.known ? ladderHtml(room.ladder) : "";
    const lab = lad ? `This room · its type shows when it is done` : "This room";
    tile = `<section class="tm-tile main${obj ? " obj" : ""}${lad ? " lad" : ""}"><div class="lab">${lab}</div>${roomClockHtml(!!lad)}${objective}${lad || roomSubHtml(sub)}</section>`;
  }
  const deaths = `<div class="tm-row${t.deaths ? " bad" : " quiet"}">${trialIcon("death")}<span><b>${esc(t.deaths)}</b> ${t.deaths === 1 ? "death" : "deaths"}</span></div>`;
  const wells = t.wells ? `<div class="tm-row quiet">${trialIcon("well")}<span>${esc(t.wells)} fountain${t.wells === 1 ? "" : "s"}</span></div>` : "";
  // The floor's own clock against the best time for this floor (red once past it), from the second
  // floor on: on the first floor it is the run clock again.
  const floorClock = !floorDone && t.floor.index > 1
    ? `<div class="tm-floor"><span class="lab">Floor ${esc(t.floor.index)} · ${esc(t.floor.name)}</span><b data-timer="trialfloor">–</b><small>${esc(floorBest(t).words)}</small></div>`
    : "";
  const side = `<section class="tm-tile side">${floorClock}${keysHtml(t.keys)}${wells}${deaths}</section>`;
  return `${head}<div class="tm-grid">${tile}${side}</div>${trialStripHtml(t.rooms, `Rooms · ${t.floor.name}`, true)}`;
}

// ---------- the Trial of Chaos ----------

// Every modifier chosen stays active for the rest of the attempt, so each is a warning: something to
// play around here, amber. The newest is in a strong amber treatment (an amber edge on dark amber, an
// amber "new" tag and sign), two to three times larger, with the round it came in; the ones carried
// over are neutral cards with an amber warning sign. Red stays for behind and for a death, so a red
// behind-pace figure still stands out. A very long list keeps its newest MODS_SHOWN. Once the attempt
// is lost (over) there is nothing left to play around: every modifier is a plain grey line, captioned
// "active when you died", with no new tag.
function modifiersHtml(mods, over = false) {
  if (!mods.length) return `<div class="tm-mods quiet"><div class="lab">Active modifiers</div><span class="tm-none">none chosen yet</span></div>`;
  const shown = mods.slice(0, MODS_SHOWN);
  const more = mods.length > shown.length ? `<div class="tm-mod more"><span>+${mods.length - shown.length} earlier</span></div>` : "";
  if (over) {
    return `<div class="tm-mods gone"><div class="lab">Modifiers · active when you died</div><div class="tm-older">${shown.map((m) => `<div class="tm-mod gone">${trialIcon("warn")}<span>${esc(m.warning)}</span></div>`).join("")}${more}</div></div>`;
  }
  const row = (m, i) => `<div class="tm-mod${i === 0 ? " new" : " old"}">${trialIcon("warn")}<span>${esc(m.warning)}</span>${i === 0 ? `<i class="tm-newtag">new · round ${esc(m.round)}</i>` : ""}</div>`;
  // The newest leads; the older ones share a list that goes to two columns when there are many.
  const [first, ...older] = shown;
  const rest = older.length ? `<div class="tm-older">${older.map((m, i) => row(m, i + 1)).join("")}${more}</div>` : "";
  return `<div class="tm-mods${mods.length > 4 ? " many" : ""}"><div class="lab">Active modifiers · ${mods.length}</div>${row(first, 0)}${rest}</div>`;
}

function chaosLiveHtml(t) {
  const r = t.round;
  const total = t.roundsTotal ? ` of ${t.roundsTotal}` : "";
  let lab;
  let name;
  let nameIcon;
  let cls = "";
  if (t.result === "failed") {
    // The attempt's final time stands in the header; no pace (the rounds won keep their chips).
    [lab, name, nameIcon, cls] = ["Trial of Chaos · attempt over", `Failed in round ${t.failedRound || 1}`, trialIcon("death"), "failed"];
  } else if (t.result) {
    [lab, name, nameIcon, cls] = [`Trial of Chaos · ${t.rounds.length} rounds`, t.resultWords, trialIcon("boss", "done"), "done"];
  } else if (r) {
    // The round's number leads the heading: "Round 2 · Kill all".
    [lab, name, nameIcon] = [`Trial of Chaos${t.roundsTotal ? ` · ${t.roundsTotal} rounds` : ""}`, [`Round ${r.n} ·`, r.label], trialIcon(r.icon)];
  } else {
    [lab, name, nameIcon] = [`Trial of Chaos · round ${t.next}${total} next`, "Choose a modifier", trialIcon("warn")];
  }
  const head = trialHeadHtml(lab, name, nameIcon, cls);
  let tile;
  if (r && !t.result) {
    tile = `<section class="tm-tile main"><div class="lab">This round</div>${roomClockHtml()}${roomSubHtml(r.median != null ? `median ${clock(r.median)}` : r.best != null ? "no median for this encounter yet" : "no time for this encounter yet")}</section>`;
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
  // The deaths row keeps its place at the foot of the side tile; the modifiers fill what is above it.
  const side = `<section class="tm-tile side chaos">${modifiersHtml(t.modifiers || [], t.result === "failed")}<div class="tm-foot">${deaths}</div></section>`;
  return `${head}<div class="tm-grid chaos">${tile}${side}</div>${trialStripHtml(t.rounds, "Rounds", true)}`;
}

// ---------- the summary ----------

// Time over the last trials as a line chart: lower is faster, so a line falling to the right is
// tuning that works, and a flat one is consistency. The dashed line is the median; this trial is the
// large dot, in its tone against the median (the server's), green on a new best. The first and last
// trials' times are written at its two ends, so every chart carries its own scale.
// The chart stretches to its box; its dots are zero-length strokes with round caps, so they stay round.
function trialChart(series, median, line = "") {
  const points = (series || []).filter((p) => p.seconds != null);
  const svg = (inner) => `<svg class="tm-chart" viewBox="0 0 120 36" preserveAspectRatio="none" aria-hidden="true">${inner}</svg>`;
  if (!points.length) return svg("");
  // This run's end point, when it had several rooms of the type, says it is their average ("0:34
  // avg ×2"), as legible as the row's other figures.
  const last = points[points.length - 1];
  const agg = last.current && last.rooms > 1 ? `<small>avg ×${esc(last.rooms)}</small>` : "";
  const ends = (inner) => `<div class="tm-cw"><span>${clock(points[0].seconds)}</span>${svg(inner)}<span class="tm-end">${clock(last.seconds)}${agg}</span></div>`;
  const values = points.map((p) => p.seconds);
  const low = Math.min(...values), high = Math.max(...values), span = high - low || 1;
  const x = (i) => (points.length === 1 ? 60 : 4 + (i * 112) / (points.length - 1));
  const y = (v) => (high === low ? 18 : 31 - ((v - low) / span) * 26);
  const at = (i, v) => `M${x(i).toFixed(1)} ${y(v).toFixed(1)}h0`;
  const path = points.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(p.seconds).toFixed(1)}`).join(" ");
  const mid = median != null && high !== low ? `<path class="md" d="M1 ${y(median).toFixed(1)} H119"/>` : "";
  const dots = points.map((p, i) => {
    if (!p.current) return `<path class="dot" d="${at(i, p.seconds)}"/>`;
    return `<path class="dot cur ${p.pb ? "good" : p.tone || ""}" d="${at(i, p.seconds)}"/>`;
  }).join("");
  return ends(`${mid}${points.length > 1 ? `<path class="ln${line ? " " + line : ""}" d="${path}"/>` : ""}${dots}`);
}

// A row's one verdict, a toned pill beside its median: which way the times move when they move ("↘
// −0:10" green, "↗ +0:10" red: the recent half's median against the earlier half's), else how far the
// last few scatter ("flat · consistent" green, "varies ±0:06" grey). small: the floor headers' size.
function verdictHtml(v, small = false) {
  if (!v) return `<span class="tm-verdict none"></span>`;
  const cls = `tm-verdict ${v.tone || ""}${small ? " sm" : ""}`;
  if (v.kind === "faster" || v.kind === "slower") {
    const arrow = `<svg class="tm-arrow" viewBox="0 0 12 12" aria-hidden="true"><path d="${TREND_ARROWS[v.kind]}"/></svg>`;
    return `<em class="${cls}" title="getting ${esc(v.kind)}: the recent half of these trials against the earlier half">${arrow}${v.by ? signed(v.by) : esc(v.kind)}</em>`;
  }
  // "flat · consistent" says only "flat" where its column is narrow (a phone), rather than wrap.
  if (v.kind === "consistent") return `<em class="${cls}" title="${v.flat ? "flat, " : ""}consistent">${v.flat ? `flat<span class="tm-vcw"> · consistent</span>` : "consistent"}</em>`;
  return `<em class="${cls}">varies ±${clock(v.by)}</em>`;
}

// The same chart opened large under its row, as wide as the column: the slowest, median and fastest
// times on its left axis, this run's time at its end, oldest and newest under it, so a small change
// over the trials can be read.
function trialChartLarge(series, median, line = "") {
  const points = (series || []).filter((p) => p.seconds != null);
  if (points.length < 2) return "";
  const values = points.map((p) => p.seconds);
  const low = Math.min(...values), high = Math.max(...values), span = high - low || 1;
  // y as a share of the plot's height, so the axis labels sit at the same heights as the line.
  const y = (v) => (high === low ? 50 : 90 - ((v - low) / span) * 80);
  const x = (i) => 3 + (i * 194) / (points.length - 1);
  const path = points.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(p.seconds).toFixed(1)}`).join(" ");
  const mid = median != null && high !== low ? `<path class="md" d="M0 ${y(median).toFixed(1)} H200"/>` : "";
  const dots = points.map((p, i) => `<path class="dot${p.current ? ` cur ${p.pb ? "good" : p.tone || ""}` : ""}" d="M${x(i).toFixed(1)} ${y(p.seconds).toFixed(1)}h0"/>`).join("");
  // The axis: slowest at the top, the median on its dashed line, fastest at the bottom; an end that
  // would sit on the median's label gives way to it.
  const shows = median != null && high !== low;
  const clear = (v) => !shows || Math.abs(y(median) - y(v)) > 13;
  const ticks = [[high, ""], [low, ""]].filter(([v]) => clear(v));
  if (shows) ticks.push([median, "md"]);
  const axis = (high === low ? [[high, ""]] : ticks).map(([v, cls]) => `<span class="${cls}" style="top:${y(v).toFixed(1)}%">${clock(v)}${cls ? "<small>median</small>" : ""}</span>`).join("");
  const last = points[points.length - 1];
  const agg = last.current && last.rooms > 1 ? ` · avg ×${esc(last.rooms)}` : "";
  const end = `<span style="top:${y(last.seconds).toFixed(1)}%">${clock(last.seconds)}<small>${last.current ? "this run" : "latest"}${agg}</small></span>`;
  const svg = `<svg class="tm-chart" viewBox="0 0 200 100" preserveAspectRatio="none" aria-hidden="true">${mid}<path class="ln${line ? " " + line : ""}" d="${path}"/>${dots}</svg>`;
  return `<div class="tm-lg"><div class="tm-lgax">${axis}</div><div class="tm-lgplot">${svg}</div><div class="tm-lgend">${end}</div><div class="tm-lgx"><span>oldest</span><span>newest</span></div></div>`;
}

// A room type's row: its name, with the last trials' range ("last 5: 1:38–1:50", set larger) and its
// best under it; its median large with the verdict pill beside it; its chart (this run's end point
// marked "avg of 2" when it had several rooms of the type), its line tinted by the trend. A type seen in
// fewer trials than the summary covers says how many; one trial has no chart yet. A row with a chart
// is tapped to open it large under the row (trialBig), and tapped again to close it.
function statRowHtml(row, total, id = null) {
  const best = row.best != null ? `best ${clock(row.best)}` : "";
  const rc = row.recent;
  const range = rc && row.trials > 1 ? `last ${rc.trials}: ${rc.low === rc.high ? clock(rc.low) : `${clock(rc.low)}–${clock(rc.high)}`}` : "";
  const few = row.trials === 1 && total > 1 ? "1 trial" : row.trials > 1 && row.trials < TREND_MIN && !row.verdict ? `trend from ${TREND_MIN} trials` : "";
  const detail = [best, few].filter(Boolean).join(" · ");
  const v = row.verdict;
  const line = v && (v.kind === "faster" || v.kind === "slower") ? v.tone : "";
  const chart = row.trials > 1 ? `<div class="tm-cx">${trialChart(row.series, row.median, line)}</div>` : `<div class="tm-cx none"></div>`;
  const tappable = id != null && row.trials > 1;
  const open = tappable && !!trialBig && trialBig.id === id && trialBig.key === row.key;
  const attrs = tappable ? ` data-trial-type="${esc(row.key)}" role="button" tabindex="0" aria-expanded="${open}"` : "";
  const sx = `<div class="tm-sx"><span>${esc(row.label)}</span>${range ? `<small class="tm-rng">${esc(range)}</small>` : ""}${detail ? `<small>${esc(detail)}</small>` : ""}</div>`;
  const large = open ? trialChartLarge(row.series, row.median, line) : "";
  return `<div class="tm-stat-row${row.key === "run" ? " whole" : ""}${tappable ? " tap" : ""}${open ? " open" : ""}"${attrs}>${trialIcon(row.icon)}${sx}<b title="median"${clock(row.median).length >= 5 ? ` class="long"` : ""}>${clock(row.median)}</b>${verdictHtml(row.trials > 1 ? v : null)}${chart}${large}</div>`;
}

// The disclosure caret of a tappable header or row: pointing right when closed, down when open.
function caretHtml(open) {
  return `<svg class="tm-caret${open ? " open" : ""}" viewBox="0 0 12 12" aria-hidden="true"><path d="M4.5 2.5L8 6l-3.5 3.5"/></svg>`;
}

function segmentChipHtml(s) {
  const unknown = s.type === "unknown" || s.type === "merchant" || (s.result && s.result !== "won");
  const note = s.type === "unknown" ? (s.provisional ? "no completion line; a countdown ran" : "no completion line") : s.median != null ? `median ${clock(s.median)}` : "";
  const after = s.result === "died" ? `<i>died</i>` : trialDelta(s.delta, s.tone, s.pb, s.fallback);
  // Each chip names its room ("Ritual 2:01 −0:19"), so a split reads without knowing the icons.
  return `<span class="tm-chip${unknown ? " dim" : ""}${s.result === "died" ? " died" : ""}" title="${esc([s.label, note].filter(Boolean).join(" · "))}">${trialIcon(s.icon || s.type)}<span class="tm-cn">${esc(s.label)}</span><b>${clock(s.seconds)}</b>${after}</span>`;
}

function trialSummaryHtml(t) {
  const who = t.character && t.character.classWords ? t.character.classWords : "";
  const timed = t.outcome === "completed" || t.outcome === "won";
  const lab = [t.title, t.outcomeWords, who].filter(Boolean).join(" · ");
  // The floor a run that did not finish ended on.
  const unfinished = !timed && t.kind === "sekhema" ? (t.floors || []).find((f) => !f.done) : null;
  // The bests are records: neutral words and the run's distance to them in grey; when this run beat
  // one it is the previous best.
  // The run's distance to each best in the best's colour rule: green under it, red over it.
  const vs = (label, best, delta, tone, pb, none) => best == null
    ? `<div class="tm-vs quiet"><span>Best ${esc(label)}</span><b>–</b><em>${esc(none)}</em></div>`
    : `<div class="tm-vs"><span>${pb ? "Previous best" : "Best"} ${esc(label)}</span><b>${clock(best)}</b>${timed ? `<em class="tm-d ${tone || ""}">${signedZ(delta)}</em>` : "<em></em>"}</div>`;
  // The headline: the run against its median over the last trials (the chart's dashed line), in its
  // tone; a new best adds a green tag.
  const par = t.par || {};
  const tag = t.pb ? `<i class="tm-pb">new best</i>` : "";
  let result;
  if (!timed) result = `<span class="tm-res bad">${esc(t.outcomeWords)}${unfinished ? ` <small>on floor ${esc(unfinished.index)}</small>` : ""}</span>`;
  // A new best's delta is green beside its tag, even inside the median's even band (a record is never
  // grey beside its own badge, as on the chips).
  else if (par.delta != null) result = `<span class="tm-res">${trialDelta(par.delta, t.pb && par.delta <= 0 ? "good" : par.tone)}<small>vs median ${clock(par.median)}</small>${tag}</span>`;
  else if (t.pb) result = `<span class="tm-res good">New best</span>`;
  else if (t.first) result = `<span class="tm-res first">First timed run this league</span>`;
  else result = `<span class="tm-res"><em class="tm-d ${(t.tone || {}).overall || ""}">${signedZ(t.delta.overall)}</em><small>vs best</small></span>`;
  // A run that did not finish has no whole time to compare; its floors and rooms still do.
  const tones = t.tone || {};
  const bests = !timed ? "" : `<div class="tm-bests">${vs("overall", t.best.overall, t.delta.overall, tones.overall, t.pb, "no earlier run")}${vs(who || "this class", t.best.class, t.delta.class, tones.class, t.pbClass, "none yet")}</div>`;
  const head = `<header class="tm-hero sum"><div class="tm-zb"><div class="lab">${esc(lab)}</div><div class="tm-name"><span class="tm-total${timed ? "" : " untimed"}">${clock(t.seconds)}</span>${result}</div></div>${bests}<button class="btn tm-done" data-trial-done="${esc(t.id)}">Done</button></header>`;
  // Rooms (rounds) as chips against their type's median, a row per floor with the floor's time.
  const chips = (items) => `<div class="tm-chips sum">${items.map(segmentChipHtml).join("")}</div>`;
  // A run of more than two floors shows one floor's rooms and room types at a time (the last played,
  // or the one tapped); the others are their headlines, tapped to open.
  const open = trialOpen && trialOpen.id === t.id ? trialOpen.floor : t.openFloor;
  const shut = (n) => !!t.collapsed && n !== open;
  const tapAttrs = (n) => (t.collapsed ? ` data-trial-floor="${esc(n)}" role="button" tabindex="0" aria-expanded="${shut(n) ? "false" : "true"}"` : "");
  let segs;
  if (t.kind === "sekhema" && (t.floors || []).length) {
    // Each floor's time, then its labelled deltas as on the run's header: against the floor's median
    // (in the median's tone), against the best floor of this class and ascendancy and the best overall
    // (in the best's tone; one figure when they are the same time), a new best tagged.
    segs = t.floors.map((f) => {
      const par = f.par || {};
      const fig = (delta, tone, pb, words) => `<span class="tm-fd">${trialDelta(delta, tone, pb)}<small>${esc(words)}</small></span>`;
      const median = f.done && par.delta != null ? fig(par.delta, par.tone, false, `vs median ${clock(par.median)}`) : "";
      const figs = [];
      const tone = f.tone || {};
      const pb = f.pb || {};
      const same = f.best.class != null && f.best.class === f.best.overall;
      if (f.done && f.best.class != null && !same) figs.push(fig(f.delta.class, tone.class, pb.class, `vs best ${who || "this class"} ${clock(f.best.class)}`));
      if (f.done && f.best.overall != null) figs.push(fig(f.delta.overall, tone.overall, pb.overall, `vs best${same || f.best.class == null ? "" : " overall"} ${clock(f.best.overall)}`));
      const mine = t.segments.filter((s) => s.floor === f.index);
      const closed = shut(f.number);
      // A closed floor is its headline: its time against its median, and its gap to the best floor
      // before this run (of this class when there is one), a new best tagged; its deltas to each
      // best come with its rooms when it is opened.
      const rec = f.record;
      const record = closed && rec ? `<span class="tm-fd">${trialDelta(rec.delta, rec.tone, rec.pb)}<small>vs best</small></span>` : "";
      const bests = closed ? record : figs.length ? `<span class="tm-fds">${figs.join("")}</span>` : "";
      const after = f.done ? `${median}${bests || (median ? "" : `<small>first time on this floor</small>`)}` : `<em class="tm-d">not finished</em>`;
      // The whole header row is the tap target; its hint never wraps away from the caret.
      const more = t.collapsed ? `<span class="tm-more">${closed ? `${mine.length} rooms` : ""}${caretHtml(!closed)}</span>` : "";
      return `<div class="tm-fhead${t.collapsed ? " tap" : ""}${closed ? " shut" : ""}"${tapAttrs(f.number)}><span class="lab">Floor ${esc(f.index)} · ${esc(f.name)}</span><b class="${f.done ? "" : "dim"}">${clock(f.seconds)}</b><span class="tm-fafter">${after}</span>${more}</div>${closed ? "" : chips(mine)}`;
    }).join("");
  } else {
    segs = `<div class="tm-fhead"><span class="lab">Rounds</span></div>${chips(t.segments)}`;
  }
  const fallback = t.segments.some((s) => s.fallback && s.delta != null) ? " · * against all floors" : "";
  // The two glyphs without a named type: the doorway of a room that only said it was done, and the
  // dashed doorway of an untimed gap (no completion line at all), each explained when it is there.
  const has = (type) => t.kind === "sekhema" && t.segments.some((s) => s.type === type);
  const doorway = has("room") ? ` · ${trialIcon("room", "tm-keyico")} a room with no named type` : "";
  const gap = has("unknown") ? ` · ${trialIcon("unknown", "tm-keyico")} untimed gap: no completion line` : "";
  segs = `<div class="tm-key">Each ${t.kind === "chaos" ? "round" : "room"} against your median for its type${t.kind === "chaos" ? "" : " on its floor"} · grey is about even${fallback}${doorway}${gap} · ${esc(t.version)}</div>${segs}`;
  const mods = t.kind === "chaos" && t.modifiers.length ? `<div class="tm-modline"><span class="lab">Modifiers</span> ${esc(t.modifiers.join(" · "))}</div>` : "";
  // Sekhema room types are grouped by floor (the same type plays differently on each), each group
  // headed by the floor's own median and verdict over the last trials; the types taken across all
  // floors (no earlier time on the floor) come last. A long run's closed floors are their headers.
  const floorName = (n) => ((t.floors || []).find((f) => f.number === n) || {}).name || "";
  const floorRow = (n) => (t.floorRows || []).find((row) => row.floor === n);
  const shown = t.types.filter((row) => row.trials > 0);
  let group = undefined;
  let heads = 0;
  let medianSaid = false;
  const rows = [];
  for (const row of shown) {
    if (t.kind === "sekhema" && row.floor !== group) {
      group = row.floor;
      heads += 1;
      if (row.floor == null) {
        rows.push(`<div class="tm-sfloor"><span class="tm-sfn">All floors · no earlier time on their own floor</span></div>`);
      } else {
        const fr = floorRow(row.floor);
        const count = shown.filter((other) => other.floor === row.floor).length;
        const closed = shut(row.floor);
        const figures = fr && fr.trials > 1 ? `<b title="median floor">${clock(fr.median)}</b>${verdictHtml(fr.verdict, true)}` : "";
        const name = floorName(row.floor) || "Floor";
        const more = t.collapsed ? `<span class="tm-more">${closed ? `${count} ${esc(name)} types` : ""}${caretHtml(!closed)}</span>` : "";
        // "floor median" is said once, on the first floor's header.
        const said = figures && !medianSaid ? `<small>floor median</small>` : "";
        if (figures) medianSaid = true;
        rows.push(`<div class="tm-sfloor${t.collapsed ? " tap" : ""}${closed ? " shut" : ""}"${tapAttrs(row.floor)}><span class="tm-sfn">${esc(name)} · floor ${esc(row.floor)}</span>${figures ? `<span class="tm-sff">${said}${figures}</span>` : ""}${more}</div>`);
      }
    }
    if (!(t.kind === "sekhema" && row.floor != null && shut(row.floor))) rows.push(statRowHtml(row, t.trials, t.id));
  }
  const statRows = rows.filter((html) => html.startsWith("<div class=\"tm-stat-row")).length;
  const charted = [t.whole, ...t.types].some((row) => row.trials > 1);
  const trending = [t.whole, ...t.types].some((row) => row.verdict && (row.verdict.kind === "faster" || row.verdict.kind === "slower"));
  // The whole run's row heads the right column, straight under the headline and on the same columns
  // as the room types under it, so its trend is never below the fold on a landscape screen.
  const wholeRow = t.whole.trials > 0 ? statRowHtml(t.whole, t.trials, t.id) : "";
  // A long list (floor headers and the whole run counted) is set tighter so it fits a landscape screen.
  const dense = statRows + heads + (wholeRow ? 1 : 0) > 7 ? " dense" : "";
  // Each figure column named over it: the median, the trend pill beside it, the chart.
  const head2 = (chart) => `<div class="tm-stat-head"><span>median</span><span>${chart ? "trend" : ""}</span><span>${chart ? "oldest → newest" : ""}</span></div>`;
  // One short line says what the arrows measure, so "↘ −4:32" is never read as the chart's ends.
  const trendWords = "↘ = recent half vs earlier half";
  const legend = charted ? [trending ? trendWords : "", "dashed = median · dot = this run · tap a row for a larger chart"].filter(Boolean).join(" · ") : "";
  const types = t.kind === "chaos" ? "encounters" : "room types by floor";
  const title = wholeRow && rows.length ? `${t.whole.label} and ${types}` : wholeRow ? t.whole.label : `${types[0].toUpperCase()}${types.slice(1)}`;
  const stats = wholeRow || rows.length ? `<div class="lab tm-lab">${esc(title)} · ${esc(t.historyWords)}</div>${legend ? `<div class="tm-ver">${legend}</div>` : ""}<div class="tm-stats${dense}">${head2(charted)}${wholeRow}${rows.join("")}</div>` : "";
  requestAnimationFrame(markMore);
  return `${head}<div class="tm-sgrid"><section class="tm-scol">${segs}${mods}</section><section class="tm-scol">${stats}</section></div>`;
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
  // Each row: best, spread and how many rooms the median is of; "consistent" only when the spread
  // is tight, nothing said when it is not. Types with the same median share their rank ("2="), the
  // steadier one listed first.
  const rooms = (n) => `${n} room${n === 1 ? "" : "s"}`;
  const detail = (r) => [r.best != null ? `best ${clock(r.best)}` : "", r.spread != null && r.count > 1 ? `±${clock(r.spread / 2)}` : "", r.consistency === "tight" && r.count > 1 ? "consistent" : "", rooms(r.count)].filter(Boolean).join(" · ");
  const roomRow = (r, i) => `<li class="tm-prow"><span class="tm-rank">${esc(r.rank || i + 1)}${r.tied ? "=" : ""}</span>${trialIcon(r.icon)}<div class="tm-sx"><span>${esc(r.label)}</span><small>${esc(detail(r))}</small></div><b>${clock(r.median)}</b></li>`;
  const ties = t.floors.some((f) => f.rooms.some((r) => r.tied)) ? " · = a tie, the steadier first" : "";
  const full = (f) => {
    const boss = f.boss ? `<div class="tm-pboss">${trialIcon("boss")}<span>${esc(f.boss.label)}</span><b>${clock(f.boss.median)}</b></div>` : "";
    // The rooms that only said they were done are no map node: grey and not ranked ("?" in the rank
    // column), but listed at their place by time among the ranked types (f.other.at).
    const otherRow = (tag) => `<${tag} class="tm-pother"><span class="tm-rank">?</span>${trialIcon("room")}<div class="tm-sx"><span>${esc(f.other.label)}</span><small>not ranked · its type is a guess · ${esc(rooms(f.other.count))}</small></div><b>${clock(f.other.median)}</b></${tag}>`;
    let list;
    let other = "";
    if (f.rooms.length) {
      const rows = f.rooms.map(roomRow);
      if (f.other) rows.splice(Math.min(f.other.at != null ? f.other.at : rows.length, rows.length), 0, otherRow("li"));
      list = `<ol class="tm-plist">${rows.join("")}</ol>`;
    } else {
      list = `<div class="tm-none">no named room timed on this floor yet</div>`;
      other = f.other ? otherRow("div") : "";
    }
    const lead = t.compact && f.lead ? "next · " : "";
    return `<section class="tm-pfloor${t.compact && f.lead ? " tm-plead" : ""}"><div class="lab">${lead}Floor ${esc(f.number)} · ${esc(f.name)} · fastest first</div>${list}${other}${boss}</section>`;
  };
  // A later floor of a long run, compact: its ranked types two to a row (rank, icon, name, median)
  // and the boss after them, set as large as the card's height allows; the rooms that only said they
  // were done are a full-width grey footnote under the grid, not a cell in it.
  const compact = (f) => {
    const item = (r, i) => `<li class="tm-pi"><i>${esc(r.rank || i + 1)}${r.tied ? "=" : ""}</i>${trialIcon(r.icon)}<span>${esc(r.label)}</span><b>${clock(r.median)}</b></li>`;
    const boss = f.boss ? `<li class="tm-pi tm-piboss"><i></i>${trialIcon("boss")}<span>${esc(f.boss.label)}</span><b>${clock(f.boss.median)}</b></li>` : "";
    const list = f.rooms.length || boss ? `<ol class="tm-pmini">${f.rooms.map(item).join("")}${boss}</ol>` : `<div class="tm-none">no named room timed on this floor yet</div>`;
    const other = f.other ? `<div class="tm-pfoot">${trialIcon("room")}<span>${esc(f.other.label)} · not ranked</span><b>${clock(f.other.median)}</b></div>` : "";
    return `<section class="tm-pfloor tm-pcompact"><div class="lab">Floor ${esc(f.number)} · ${esc(f.name)} · fastest first</div>${list}${other}</section>`;
  };
  // The floor about to be played leads; with more than two floors the later ones are compact beside it.
  const floors = t.compact
    ? `${t.floors.filter((f) => f.lead).map(full).join("")}<div class="tm-pside">${t.floors.filter((f) => !f.lead).map(compact).join("")}</div>`
    : t.floors.map(full).join("");
  return `${head}<div class="tm-ver tm-pver">median of your last ${esc(t.trials)} run${t.trials === 1 ? "" : "s"}${ties} · ${esc(t.version)}</div><div class="tm-pgrid${t.compact ? " compact" : ""}">${floors}</div>`;
}

// A summary column with more below its fold fades at the bottom until it is scrolled to its end. A
// dense row's best, beside its range, is left out whole where it would be cut.
function markMore() {
  for (const small of document.querySelectorAll(".tm-stats.dense .tm-sx > small:not(.tm-rng)")) {
    small.style.visibility = "";
    if (small.scrollWidth > small.clientWidth + 1) small.style.visibility = "hidden";
  }
  for (const col of document.querySelectorAll(".tm-scol")) {
    col.classList.toggle("tm-fade", col.scrollHeight - col.clientHeight - col.scrollTop > 4);
  }
}
document.addEventListener("scroll", (event) => {
  if (event.target instanceof Element && event.target.classList.contains("tm-scol")) markMore();
}, true);
window.addEventListener("resize", () => requestAnimationFrame(markMore));

// A long run's summary: a floor's header opens that floor's rooms and room types (one at a time).
function openTrialFloor(el) {
  const t = state && state.trial;
  if (!t || t.phase !== "summary") return;
  trialOpen = { id: t.id, floor: Number(el.dataset.trialFloor) };
  render();
}
// A room type's row opens its chart large under it, or closes it; the columns keep their scroll.
function toggleTrialChart(el) {
  const t = state && state.trial;
  if (!t || t.phase !== "summary") return;
  const key = el.dataset.trialType;
  trialBig = trialBig && trialBig.id === t.id && trialBig.key === key ? null : { id: t.id, key };
  const tops = [...document.querySelectorAll(".tm-scol")].map((col) => col.scrollTop);
  render();
  document.querySelectorAll(".tm-scol").forEach((col, i) => { if (tops[i] != null) col.scrollTop = tops[i]; });
}

document.addEventListener("keydown", (event) => {
  const target = event.target instanceof Element ? event.target.closest("[data-trial-floor], [data-trial-type]") : null;
  if (target && (event.key === "Enter" || event.key === " ")) {
    event.preventDefault();
    if (target.dataset.trialType != null) toggleTrialChart(target);
    else openTrialFloor(target);
  }
});

document.addEventListener("click", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  const floor = target && target.closest("[data-trial-floor]");
  if (floor) {
    openTrialFloor(floor);
    return;
  }
  const type = target && target.closest("[data-trial-type]");
  if (type) {
    toggleTrialChart(type);
    return;
  }
  const done = target && target.closest("[data-trial-done]");
  if (!done) return;
  const id = Number(done.dataset.trialDone);
  trialDismissed = id;
  render();
  post("/api/trials/dismiss", { id }, "Closing the summary");
});
