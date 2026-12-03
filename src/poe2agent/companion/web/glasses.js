// The companion on display glasses (Meta Ray-Ban Display). The server decides what the cards say
// (companion/glasses.py); this page shows one at a time. The Neural Band and the touchpad arrive as
// arrow keys and Enter: left and right change the card, up goes back to the first one, and Enter
// presses the button on the last card.
"use strict";

const $ = (id) => document.getElementById(id);
const TURN = { N: 0, NE: 45, E: 90, SE: 135, S: 180, SW: 225, W: 270, NW: 315 };
const SILENCE_MS = 45000; // the stream sends something every 20 s, so this long without is a dead link
const FIRST_MS = 6000; // no stream message by then: this browser or proxy cannot stream, so ask instead
const POLL_MS = 3000;

let view = null;
let receivedAt = 0;
let at = 0;
let lost = false;
let alerted = null; // the key of the last alert, so one that goes and comes back is said once
let speech = stored();

function stored() {
  try { return localStorage.getItem("glasses-speech") === "on"; } catch (_) { return false; }
}

function clock(seconds) {
  const total = Math.max(0, Math.floor(seconds));
  const pad = (n) => String(n).padStart(2, "0");
  const hours = Math.floor(total / 3600), minutes = Math.floor(total / 60) % 60;
  return hours ? `${hours}:${pad(minutes)}:${pad(total % 60)}` : `${minutes}:${pad(total % 60)}`;
}

// ---------- drawing ----------

function cards() {
  return [...view.cards, { id: "speech", label: "Speech", title: speech ? "Reminders are spoken" : "Reminders are silent", tone: "calm", lines: [] }];
}

function element(tag, text) {
  const el = document.createElement(tag);
  if (text != null) el.textContent = text;
  return el;
}

// Drawn, not a character: fonts differ in how large and how centred their arrows are.
function arrow(point) {
  const el = element("i");
  el.innerHTML = point === "C" ? '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="6"/></svg>'
    : `<svg viewBox="0 0 24 24" style="transform:rotate(${TURN[point]}deg)"><path d="M12 22V3M4 11l8-8 8 8"/></svg>`;
  return el;
}

function render() {
  if (!view) {
    $("title").textContent = lost ? "The companion does not answer" : "Connecting…";
    return;
  }
  const all = cards();
  at = Math.min(at, all.length - 1);
  const card = all[at];
  $("card").dataset.tone = card.tone;
  $("label").textContent = card.label;
  $("title").textContent = card.title;
  $("title").classList.toggle("long", card.title.length > 34);
  $("way").hidden = !card.at;
  $("way").replaceChildren(...(card.at ? [arrow(card.at), element("span", card.at === "C" ? "middle" : card.at)] : []));
  $("lines").replaceChildren(...card.lines.map((line) => {
    const li = element("li");
    if (line.tone) li.dataset.tone = line.tone;
    if (line.at) {
      const where = element("em");
      where.append(arrow(line.at), line.at === "C" ? "" : line.at);
      li.append(where);
    }
    li.append(element("span", line.text));
    return li;
  }));
  const button = $("speech");
  button.hidden = card.id !== "speech";
  button.textContent = speech ? "Turn speech off" : "Turn speech on";
  if (button.hidden) button.blur(); else button.focus();
  const alert = lost ? { text: "No connection. Trying again…", tone: "bad" } : view.alert;
  $("alert").hidden = !alert;
  $("alert").textContent = alert ? alert.text : "";
  $("alert").dataset.tone = alert ? alert.tone : "";
  $("dots").replaceChildren(...all.map((_, k) => Object.assign(element("i"), { className: k === at ? "on" : "" })));
  tick();
  // A line that does not fit is left out, never cut in half.
  const bottom = $("card").getBoundingClientRect().bottom + 1;
  while ($("lines").lastChild && $("lines").lastChild.getBoundingClientRect().bottom > bottom) $("lines").lastChild.remove();
}

// The figures above the title; the clocks among them count on between two messages.
function tick() {
  const stats = view ? cards()[at].stats || [] : [];
  $("stats").replaceChildren(...stats.map((stat) => {
    const row = element("p", stat.label);
    const time = stat.seconds == null ? null : stat.seconds + (stat.running && !lost ? (Date.now() - receivedAt) / 1000 : 0);
    row.append(element("b", stat.text || (time == null ? "–" : clock(time))));
    if (stat.word) row.append(stat.target == null ? stat.word : `${stat.word} ${clock(stat.target)}`);
    const over = time != null && stat.target != null && Math.floor(time) > Math.floor(stat.target); // the seconds shown
    row.dataset.tone = stat.tone || (over ? "bad" : time != null && stat.target != null && !stat.running ? "good" : "");
    return row;
  }));
}

// ---------- speech ----------

function say(text) {
  if (!speech || !window.speechSynthesis) return;
  speechSynthesis.cancel(); // only the newest reminder matters
  speechSynthesis.speak(new SpeechSynthesisUtterance(text));
}

function accept(next) {
  const before = view;
  const shown = before && (cards()[at] || {}).id;
  view = next;
  receivedAt = Date.now();
  lost = false;
  // A new place starts at its first card; otherwise the card on screen stays, wherever it is now.
  at = !before || before.place !== next.place ? 0 : Math.max(0, cards().findIndex((card) => card.id === shown));
  const words = [];
  if (next.alert && next.alert.key !== alerted) {
    words.push(next.alert.text);
    alerted = next.alert.key;
  }
  if (before && before.place !== next.place && next.say) words.push(next.say);
  if (before && words.length) say(words.join(". "));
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
  lost = true;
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
  else { lost = true; render(); }
  clearTimeout(retry);
  retry = setTimeout(poll, POLL_MS);
}

function watch() {
  if (polling || !source) return;
  if (!streamed && Date.now() - opened > FIRST_MS) { polling = true; connect(); }
  else if (streamed && Date.now() - Math.max(receivedAt, opened) > SILENCE_MS) { drop(); connect(); }
}

// ---------- input ----------

document.addEventListener("keydown", (event) => {
  if (!view) return;
  const count = cards().length;
  if (event.key === "ArrowRight") at = (at + 1) % count;
  else if (event.key === "ArrowLeft") at = (at + count - 1) % count;
  else if (event.key === "ArrowUp") at = 0;
  else return;
  event.preventDefault();
  render();
});

$("speech").addEventListener("click", () => {
  speech = !speech;
  try { localStorage.setItem("glasses-speech", speech ? "on" : "off"); } catch (_) { /* this visit only */ }
  if (speech) say("Speech is on");
  else if (window.speechSynthesis) speechSynthesis.cancel();
  render();
});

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
