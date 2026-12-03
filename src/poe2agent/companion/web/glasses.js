// The companion on display glasses (Meta Ray-Ban Display). The server decides what to show
// (companion/glasses.py); this page only draws it. It takes no input on purpose: the Neural Band reads
// the hand that holds the controller, so a key, a tap or a swipe here would mostly be a false one.
"use strict";

const $ = (id) => document.getElementById(id);
const TURN = { N: 0, NE: 45, E: 90, SE: 135, S: 180, SW: 225, W: 270, NW: 315 };
const SILENCE_MS = 45000; // the stream sends something every 20 s, so this long without is a dead link
const FIRST_MS = 6000; // no stream message by then: this browser or proxy cannot stream, so ask instead
const POLL_MS = 3000;

let view = null;
let receivedAt = 0;
let lost = 0; // when the link was lost: the clocks stop there

function clock(seconds) {
  const total = Math.max(0, Math.floor(seconds));
  const pad = (n) => String(n).padStart(2, "0");
  const hours = Math.floor(total / 3600), minutes = Math.floor(total / 60) % 60;
  return hours ? `${hours}:${pad(minutes)}:${pad(total % 60)}` : `${minutes}:${pad(total % 60)}`;
}

// ---------- drawing ----------

// Drawn, not a character: fonts differ in how large and how centred their arrows are.
function arrow(point) {
  if (!point) return "";
  return point === "C" ? '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="5"/></svg>'
    : `<svg viewBox="0 0 24 24"><path transform="rotate(${TURN[point]} 12 12)" d="M12 21V3M4 11l8-8 8 8"/></svg>`;
}

function render() {
  $("do").textContent = view ? view.do : lost ? "The companion does not answer" : "Connecting…";
  $("do").className = $("do").textContent.length > 48 ? "long" : "";
  $("way").innerHTML = arrow(view && view.at);
  const note = lost && view ? { text: "No connection", warn: true } : view && view.note;
  $("note").textContent = note ? note.text : "";
  $("note").className = note && note.warn ? "warn" : "";
  tick();
}

// A time counts on between two messages. It is amber once it is over its target.
function put(el, time) {
  const seconds = time.seconds == null ? null : time.seconds + (time.running ? ((lost || Date.now()) - receivedAt) / 1000 : 0);
  const over = seconds != null && time.target != null && Math.floor(seconds) > Math.floor(time.target); // the seconds shown
  el.textContent = time.text || clock(seconds);
  el.className = over || time.tone === "warn" ? "warn" : time.tone || "";
  el.classList.toggle("long", el.textContent.length > 5);
}

function tick() {
  const time = view && view.clock;
  if (time) put($("clock"), time); else $("clock").textContent = "";
  $("target").textContent = time ? time.target == null ? time.word : `${time.word} ${clock(time.target)}` : "";
  $("facts").replaceChildren(...(view ? view.facts : []).map((fact) => {
    const cell = document.createElement("div"), label = document.createElement("small"), value = document.createElement("span");
    label.textContent = fact.label;
    put(value, fact);
    cell.append(label, value);
    return cell;
  }));
}

function accept(next) {
  view = next;
  receivedAt = Date.now();
  lost = 0;
  render();
}

// ---------- the link ----------

let source = null;
let polling = false;
let streamed = false; // the open stream has sent something
let asking = null; // the AbortController of the request under way
let retry = 0;
let opened = 0;

function connect() {
  clearTimeout(retry);
  if (source) source.close();
  source = null;
  if (polling || !window.EventSource) { polling = true; poll(); return; }
  opened = Date.now();
  streamed = false;
  source = new EventSource("/api/glasses/stream");
  source.onmessage = (message) => { streamed = true; accept(JSON.parse(message.data)); };
  source.onerror = () => {
    if (!streamed) polling = true;
    drop();
    retry = setTimeout(connect, polling ? 0 : POLL_MS);
  };
}

function drop() {
  if (source) source.close();
  source = null;
  lost = lost || Date.now();
  render();
}

async function poll() {
  // Waking the display asks at once; an older request must not answer over the newer one.
  if (asking) asking.abort();
  const mine = asking = new AbortController();
  const limit = setTimeout(() => mine.abort(), FIRST_MS);
  let next = null;
  try {
    const response = await fetch("/api/glasses", { cache: "no-store", signal: mine.signal });
    if (response.ok) next = await response.json();
  } catch (_) { /* no answer */ }
  clearTimeout(limit);
  if (asking !== mine) return;
  asking = null;
  if (next) accept(next);
  else { lost = lost || Date.now(); render(); }
  clearTimeout(retry);
  retry = setTimeout(poll, POLL_MS);
}

function watch() {
  if (polling || !source) return;
  if (!streamed && Date.now() - opened > FIRST_MS) { polling = true; connect(); }
  else if (streamed && Date.now() - Math.max(receivedAt, opened) > SILENCE_MS) { drop(); connect(); }
}

// Keep the display on where the browser can; the glasses may still turn it off.
async function keepAwake() {
  try { if (navigator.wakeLock && !document.hidden) await navigator.wakeLock.request("screen"); } catch (_) { /* not allowed here */ }
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden) return;
  keepAwake();
  connect(); // a link that slept with the display may be dead without saying so
});

keepAwake();
connect();
setInterval(() => { tick(); watch(); }, 1000);
