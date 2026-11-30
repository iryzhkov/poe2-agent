"use strict";

// The Stash tab: searches by task, from the shared stash rules (/api/stash/*).
//   Check first      the mapping keep search (tablets and waystones worth keeping) and
//                    valuable-as-is items (Breach bases, +3 amulets, top spell levels, jackpots)
//   Crafting bases   magic items with a top mod or a good prefix and suffix, and white bases
//   Sort loot        keep (with a build template) and trash
//   Sell in bands    today's study prices, highest band first
//   Custom search    the older goal editor (searches.js), unchanged
// Each card is one search of at most 250 characters with a big Copy button; a copy leaves a
// receipt on the card ("Copied 14:02") and the next search of the same rule is highlighted.

const stash = {
  flows: null, task: "check", itemClass: null, variant: "", element: "", plans: {}, bands: {},
  loading: false, error: "", pickOpen: true, expanded: {}, notice: "", copying: null,
};
const STASH_TASKS = [
  { id: "check", label: "Check first", hint: "Valuable as it is" },
  { id: "craft", label: "Find crafting bases", hint: "Magic items worth finishing" },
  { id: "sort", label: "Sort loot", hint: "Keep and trash" },
  { id: "sell", label: "Sell in bands", hint: "Today's prices" },
];
const STASH_PARTS_SHOWN = 4;

function stashSaved() {
  try {
    const saved = JSON.parse(localStorage.getItem("stash-choice") || "{}");
    for (const key of ["task", "itemClass", "variant", "element"]) if (typeof saved[key] === "string") stash[key] = saved[key];
  } catch (error) { /* private mode or no storage: start fresh */ }
}

function stashSave() {
  try {
    localStorage.setItem("stash-choice", JSON.stringify({ task: stash.task, itemClass: stash.itemClass || "",
      variant: stash.variant, element: stash.element }));
  } catch (error) { /* ignore */ }
}

async function stashRequest(path, body = null) {
  const response = await fetch("/api/stash" + path, body === null ? undefined : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(result.error || result.detail || "Stash request failed");
    error.regex = result.regex;
    throw error;
  }
  return result;
}

function openStash() {
  const root = $("searches");
  if (root.dataset.ready) return;
  root.dataset.ready = "stash";
  stashSaved();
  root.innerHTML = `<p class="search-loading" role="status">Loading searches…</p>`;
  loadStash();
}

async function loadStash() {
  try {
    stash.flows = await stashRequest("/flows");
    const classes = stash.flows.classes.map((row) => row.id);
    if (stash.itemClass && !classes.includes(stash.itemClass)) stash.itemClass = null;
    stash.error = "";
    drawStash();
    await stashLoadCards();
  } catch (error) {
    $("searches").innerHTML = `<p class="search-loading bad" role="status">${esc(error.message)}</p>
      <button class="btn search-retry" data-stash="reload">Retry</button>`;
  }
}

function stashClass(id = stash.itemClass) {
  return stash.flows?.classes.find((row) => row.id === id) || null;
}

// The classes a task offers: crafting and sorting work on every class with that intent, selling
// on every class (bands where studies exist, rule searches elsewhere).
function stashClasses() {
  if (!stash.flows) return [];
  const intents = { craft: ["craft"], sort: ["keep", "trash"], sell: ["sell"] }[stash.task] || [];
  return stash.flows.classes.filter((row) => row.intents.some((intent) => intents.includes(intent)));
}

function stashIntents() {
  const row = stashClass();
  if (!row) return [];
  const wanted = { craft: ["craft"], sort: ["keep", "trash"], sell: ["sell"] }[stash.task] || [];
  return row.intents.filter((intent) => wanted.includes(intent));
}

function stashReady() {
  if (stash.task === "check") return true;
  const row = stashClass();
  return !!row && stashClasses().includes(row) && (!row.variantRequired || !!stash.variant);
}

function planKey(intent) {
  return [stash.flows?.stage, stash.itemClass, intent, stash.variant, stash.element].join("|");
}

async function stashLoadCards(force = false) {
  if (!stashReady() || stash.task === "check") return drawStashCards();
  const jobs = [];
  for (const intent of stashIntents()) {
    const key = planKey(intent);
    if (force || !stash.plans[key]) {
      jobs.push(stashRequest("/plan", { itemClass: stash.itemClass, intent, variant: stash.variant || null,
        element: stash.element || null }).then((plan) => { stash.plans[key] = plan; }));
    }
  }
  const row = stashClass();
  const bandKey = [stash.itemClass, stash.variant].join("|");
  if (stash.task === "sell" && row?.bands && (force || !stash.bands[bandKey])) {
    jobs.push(stashRequest(`/bands?class=${encodeURIComponent(stash.itemClass)}` +
      (stash.variant ? `&variant=${encodeURIComponent(stash.variant)}` : "")).then((bands) => { stash.bands[bandKey] = bands; }));
  }
  if (!jobs.length) return drawStashCards();
  stash.loading = true;
  drawStashCards();
  try {
    await Promise.all(jobs);
    stash.error = "";
  } catch (error) {
    stash.error = error.message;
  }
  stash.loading = false;
  drawStashCards();
}

// ---------- drawing ----------

function drawStash() {
  const flows = stash.flows;
  if (stash.task === "custom") return drawStashCustom();
  const build = flows.build ? `Build: ${flows.build.label}` : "No build template";
  $("searches").innerHTML = `
    <header class="stash-head">
      <h1>Stash</h1>
      <div class="stash-head-r">
        <span class="stash-build" title="stash.archetype in the settings">${esc(build)}</span>
        <div class="search-toggle" role="group" aria-label="League stage">
          ${flows.stages.map((stage) => `<button data-stash="stage" data-stage="${stage.id}"
            aria-pressed="${stage.id === flows.stage}">${esc(stage.label)}</button>`).join("")}
        </div>
      </div>
    </header>
    <div class="stash-body">
      <aside class="stash-pick" id="stash-pick"></aside>
      <section class="stash-cards" id="stash-cards" aria-live="polite"></section>
    </div>`;
  drawStashPick();
  drawStashCards();
}

function drawStashCustom() {
  $("searches").innerHTML = `
    <div class="stash-back"><button class="btn sm" data-stash="task" data-task="check">‹ Back to Stash</button></div>
    <div class="stash-custom" id="stash-custom"></div>`;
  itemSearch.listing = null;
  openSearches();
}

function stashCrumb() {
  const task = STASH_TASKS.find((row) => row.id === stash.task);
  const row = stashClass();
  return [task?.label, stash.task !== "check" && row ? row.label : "", stash.variant, stash.element]
    .filter(Boolean).join(" · ");
}

function drawStashPick() {
  const pick = $("stash-pick");
  if (!pick) return;
  const flows = stash.flows;
  const checkCount = flows.check.length;
  const tasks = STASH_TASKS.map((task) => `<button class="stash-task" data-stash="task" data-task="${task.id}"
      aria-pressed="${task.id === stash.task}"><strong>${esc(task.label)}</strong>
      <span>${task.id === "check" ? `${checkCount} searches · ${esc(task.hint)}` : esc(task.hint)}</span></button>`).join("");
  let choices = "";
  if (stash.task !== "check") {
    const classes = stashClasses();
    choices += `<div class="stash-label">Item class</div><div class="stash-chips">${classes.map((row) =>
      `<button data-stash="class" data-class="${esc(row.id)}" aria-pressed="${row.id === stash.itemClass}">${esc(row.label)}</button>`).join("")}</div>`;
    const row = stashClass();
    if (row && classes.includes(row) && row.variants.length) {
      const any = row.variantRequired ? "" : `<button data-stash="variant" data-variant="" aria-pressed="${!stash.variant}">Any</button>`;
      choices += `<div class="stash-label">${row.id === "Tablet" ? "Tablet type" : row.id === "Waystones" ? "Tier" : "Base"}</div>
        <div class="stash-chips">${any}${row.variants.map((name) => `<button data-stash="variant" data-variant="${esc(name)}"
          aria-pressed="${name === stash.variant}">${esc(row.id === "Waystones" ? `T${name}` : name)}</button>`).join("")}</div>`;
    }
    if (row && classes.includes(row) && row.elements.length) {
      choices += `<div class="stash-label">Spell element</div><div class="stash-chips">
        <button data-stash="element" data-element="" aria-pressed="${!stash.element}">Any</button>${row.elements.map((name) =>
        `<button data-stash="element" data-element="${name}" aria-pressed="${name === stash.element}">${esc(name[0].toUpperCase() + name.slice(1))}</button>`).join("")}</div>`;
    }
  }
  const ready = stashReady();
  pick.classList.toggle("folded", ready && !stash.pickOpen);
  pick.innerHTML = `
    <button class="stash-crumb" data-stash="pick" aria-expanded="${!ready || stash.pickOpen}">
      <span>${esc(stashCrumb())}</span><b>Change</b></button>
    <div class="stash-pick-body">
      <div class="stash-tasks">${tasks}</div>
      ${choices}
      <button class="stash-custom-open" data-stash="task" data-task="custom">Custom search ›</button>
    </div>`;
}

function receiptText(receipt) {
  if (!receipt) return "";
  const when = new Date(receipt.sentAt);
  const time = isNaN(when) ? "" : when.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
  return `Copied ${time} ✓`;
}

function stashCopyButton(card, source, next) {
  const busy = stash.copying === card.id;
  return `<div class="scard-act">
    <button class="scard-copy${next ? " next" : ""}" data-stash="copy" data-source="${source}" data-card="${esc(card.id)}"
      ${busy ? "disabled" : ""}>${busy ? "Copying…" : card.receipt ? "Copy again" : "Copy"}</button>
    ${card.receipt ? `<span class="scard-receipt">${esc(receiptText(card.receipt))}</span>` : ""}
  </div>`;
}

// The summary starts with the search's own first characters, so two cards on one screen never
// show the same line and the player can tell them apart before opening one.
function stashCode(card) {
  const start = card.regex.length > 22 ? `${card.regex.slice(0, 20)}…` : card.regex;
  return `<details class="scard-code"><summary>Show ${esc(start)} <span>${card.regex.length}/250</span></summary>
    <code>${esc(card.regex)}</code></details>`;
}

function stashQuestions(questions) {
  if (!questions?.length) return "";
  return `<details class="scard-unverified"><summary>Not confirmed in game (${questions.length})</summary>
    <ul>${questions.map((q) => `<li>${esc(q.text)}</li>`).join("")}</ul></details>`;
}

function stashAccepts(lines) {
  if (!lines?.length) return "";
  const shown = lines.slice(0, 3);
  const more = lines.slice(3);
  return `<ul class="scard-accepts">${shown.map((line) => `<li>${esc(line)}</li>`).join("")}</ul>
    ${more.length ? `<details class="scard-more"><summary>${more.length} more</summary><ul class="scard-accepts">
      ${more.map((line) => `<li>${esc(line)}</li>`).join("")}</ul></details>` : ""}`;
}

// Cards of one rule: the rule once (title, what it accepts and skips), then one row per search.
function stashRule(cards, source) {
  const first = cards[0];
  const next = cards.find((card) => !card.receipt);
  const open = stash.expanded[first.rule];
  const shown = open ? cards : cards.slice(0, STASH_PARTS_SHOWN);
  const done = cards.every((card) => card.receipt);
  const parts = shown.map((card) => `<div class="spart${card.receipt ? " done" : ""}${card === next && cards.length > 1 ? " next" : ""}">
      <div class="spart-main">${cards.length > 1 ? `<span class="spart-label">${esc(card.partLabel)}</span>` : ""}${stashCode(card)}</div>
      ${stashCopyButton(card, source, card === next)}
    </div>`).join("");
  const more = cards.length > shown.length
    ? `<button class="spart-more" data-stash="expand" data-rule="${esc(first.rule)}">${cards.length - shown.length} more searches for this rule</button>` : "";
  return `<article class="srule${done ? " done" : ""}">
    <header><h3>${esc(first.title)}</h3>${cards.length > 1 ? `<span class="srule-count">${cards.length} searches</span>` : ""}</header>
    <p class="srule-why">${esc(first.explanation)}</p>
    ${stashAccepts(first.accepts)}
    ${first.skips?.length ? `<p class="srule-skips">Skips ${esc(first.skips.join("; "))}</p>` : ""}
    ${stashQuestions(first.unverified)}
    <div class="sparts">${parts}${more}</div>
  </article>`;
}

function stashRules(cards, source) {
  const groups = [];
  for (const card of cards) {
    const group = groups.find((row) => row[0].rule === card.rule);
    if (group) group.push(card);
    else groups.push([card]);
  }
  return groups.map((group) => stashRule(group, source)).join("");
}

function stashUnavailable(rows) {
  return (rows || []).map((row) => `<article class="srule off"><header><h3>${esc(row.title)}</h3></header>
    <p class="srule-why">${esc(row.reason)}</p></article>`).join("");
}

function stashAge(freshness) {
  if (!freshness || freshness.hours == null) return `<span class="sfresh none">No study yet</span>`;
  const hours = freshness.hours < 1 ? "under an hour" : `${Math.round(freshness.hours)} h`;
  return `<span class="sfresh ${freshness.state}">Prices ${hours} old</span>`;
}

function stashBands(result) {
  if (!result) return "";
  const groups = result.groups.filter((group) => group.bands.length || group.individual.length);
  if (!groups.length) {
    return `<p class="stash-empty">No saved prices for ${esc(stashClass()?.label || "")} yet. A trade study fills these bands.</p>`;
  }
  return groups.map((group) => {
    const individual = group.individual.length ? `<article class="srule check"><header><h3>Check individually</h3></header>
      <ul class="scard-accepts">${group.individual.map((card) => `<li>${esc(card.title)}${card.hint ? ` · ${esc(card.hint)}` : ""}</li>`).join("")}</ul>
      <div class="sparts">${group.individual.filter((card) => card.regex).map((card) => `<div class="spart${card.receipt ? " done" : ""}">
        <div class="spart-main"><span class="spart-label">${esc(card.title)}</span>${stashCode(card)}</div>
        ${stashCopyButton(card, "band", false)}</div>`).join("")}</div></article>` : "";
    const next = group.bands.find((card) => !card.receipt);
    const bands = group.bands.map((card, index) => `<article class="srule band${card.receipt ? " done" : ""}">
      <header><h3>${esc(card.title)}</h3><span class="srule-count">Band ${index + 1} of ${group.bands.length}</span></header>
      <p class="srule-why">${esc(card.name)}</p>
      <p class="srule-skips">${esc(card.confidence)}</p>
      ${index ? `<p class="srule-skips">Move the items from the bands above first: this search also finds them.</p>` : ""}
      <div class="sparts"><div class="spart${card.receipt ? " done" : ""}${card === next ? " next" : ""}">
        <div class="spart-main">${stashCode(card)}</div>${stashCopyButton(card, "band", card === next)}</div></div>
    </article>`).join("");
    return `<section class="sband"><header class="sband-head"><h2>${esc(group.name)}</h2>${stashAge(group.freshness)}
        <span class="sband-floor">Lowest band ${esc(group.floor.label)}</span></header>
      ${individual}${bands}${group.note ? `<p class="stash-empty">${esc(group.note)}</p>` : ""}</section>`;
  }).join("");
}

function drawStashCards() {
  const box = $("stash-cards");
  if (!box) return;
  drawStashPick();
  const notice = stash.notice ? `<p class="stash-notice${stash.notice.bad ? " bad" : ""}" role="status">${esc(stash.notice.text)}</p>` : "";
  if (stash.error) {
    box.innerHTML = `${notice}<p class="search-loading bad" role="status">${esc(stash.error)}</p>
      <button class="btn search-retry" data-stash="refresh">Retry</button>`;
    return;
  }
  if (stash.task === "check") {
    box.innerHTML = `${notice}${stashMapping()}<h2 class="stash-title">Check these first</h2>
      <p class="stash-lead">Valuable as they are: price them one by one before any other search.</p>
      ${stashRules(stash.flows.check, "check")}${stashUnavailable(stash.flows.checkUnavailable)}`;
    return;
  }
  if (!stashReady()) {
    const row = stashClass();
    box.innerHTML = `<p class="stash-empty">${row?.variantRequired ? "Choose a tablet type." : "Choose an item class."}</p>`;
    return;
  }
  if (stash.loading) {
    box.innerHTML = `<p class="search-loading" role="status">Building searches…</p>`;
    return;
  }
  let html = notice;
  const row = stashClass();
  if (stash.task === "sell" && row.bands) {
    html += `<h2 class="stash-title">Sell ${esc(row.label.toLowerCase())} in bands</h2>
      <p class="stash-lead">Highest band first. Copy a band, list what it highlights at its price, then copy the next.</p>`;
    html += stashBands(stash.bands[[stash.itemClass, stash.variant].join("|")]);
  }
  for (const intent of stashIntents()) {
    const plan = stash.plans[planKey(intent)];
    if (!plan) continue;
    const title = { craft: "Crafting bases", keep: "Keep for my build", trash: "Trash", sell: row.bands ? "More sell searches (no prices yet)" : "Sell" }[intent];
    html += `<h2 class="stash-title">${esc(title)}</h2>${stashRules(plan.cards, "plan")}${stashUnavailable(plan.unavailable)}`;
  }
  if (stash.task === "sort" && !stash.flows.build) {
    html += `<p class="stash-empty">Keep for my build needs a build template: set stash.archetype in the settings.</p>`;
  }
  box.innerHTML = html;
}

// The mapping keep search (mapping_mods.py): what to keep while mapping, and whether its first card is
// the search copied on hideout entry.
function stashMapping() {
  const cards = stash.flows?.mapping || [];
  const notes = (stash.flows?.mappingNotes || []).map((note) => `<p class="srule-skips">${esc(note)}</p>`).join("");
  if (!cards.length) return notes;
  const hideout = stash.flows.mappingDefault
    ? `<p class="stash-lead">The first search is copied by itself when you enter your hideout while mapping.</p>`
    : `<p class="stash-lead">Another search is copied on hideout entry. <button class="btn sm" data-stash="mapping-default">Copy this one instead</button></p>`;
  return `<h2 class="stash-title">While mapping</h2>
    <p class="stash-lead">Tablets and waystones worth keeping light up; craft or reforge the rest.</p>
    ${hideout}${notes}${stashRules(cards, "mapping")}`;
}

// ---------- actions ----------

function stashCards() {
  const cards = [...(stash.flows?.mapping || []), ...(stash.flows?.check || [])];
  for (const plan of Object.values(stash.plans)) cards.push(...plan.cards);
  for (const bands of Object.values(stash.bands)) {
    for (const group of bands.groups) cards.push(...group.bands, ...group.individual);
  }
  return cards;
}

async function stashCopy(button) {
  const id = button.dataset.card;
  const source = button.dataset.source;
  const card = stashCards().find((row) => row.id === id && (source !== "plan" || row.rule));
  if (!card) return;
  const body = { source, card: id };
  if (source === "plan") {
    const intent = card.intent;
    body.flow = { itemClass: stash.itemClass, intent, variant: stash.variant || null, element: stash.element || null };
  }
  if (source === "band") body.band = { itemClass: stash.itemClass, variant: stash.variant || null };
  stash.copying = id;
  drawStashCards();
  // On the gaming PC itself (a secure context) the browser's clipboard works on every system.
  const local = window.isSecureContext && ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
  if (local && navigator.clipboard?.writeText) {
    try { await navigator.clipboard.writeText(card.regex); } catch (error) { /* the server copy still runs */ }
  }
  try {
    const result = await stashRequest("/copy", body);
    for (const row of stashCards()) if (row.id === id && row.regex === result.receipt.regex) row.receipt = result.receipt;
    stash.notice = { text: `${receiptText(result.receipt)} · ${card.title}${card.partLabel ? ` · ${card.partLabel}` : ""}. Paste it into the stash search.` };
  } catch (error) {
    stash.notice = { text: local ? `${error.message} The search is on this computer's clipboard.` : error.message, bad: !local };
    if (local) for (const row of stashCards()) if (row.id === id) row.receipt = { sentAt: new Date().toISOString(), regex: row.regex };
  }
  stash.copying = null;
  drawStashCards();
}

async function stashAction(button) {
  const action = button.dataset.stash;
  if (action === "reload") {
    $("searches").dataset.ready = "";
    return openStash();
  }
  if (action === "refresh") return stashLoadCards(true);
  if (action === "copy") return stashCopy(button);
  if (action === "mapping-default") {
    button.disabled = true;
    try {
      const response = await fetch("/api/searches/select", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ goal: "mapping-keep" }),
      });
      if (!response.ok) throw new Error((await response.json()).error || "Could not choose the search");
      stash.flows.mappingDefault = true;
      stash.notice = { text: "The mapping keep search is now copied on hideout entry while mapping." };
    } catch (error) {
      stash.notice = { text: error.message, bad: true };
    }
    return drawStashCards();
  }
  if (action === "expand") {
    stash.expanded[button.dataset.rule] = true;
    return drawStashCards();
  }
  if (action === "pick") {
    stash.pickOpen = !stash.pickOpen;
    return drawStashPick();
  }
  if (action === "stage") {
    if (button.dataset.stage === stash.flows.stage) return;
    try {
      await stashRequest("/stage", { stage: button.dataset.stage });
      stash.plans = {};
      stash.flows = await stashRequest("/flows");
      drawStash();
      return stashLoadCards();
    } catch (error) {
      stash.notice = { text: error.message, bad: true };
      return drawStashCards();
    }
  }
  stash.notice = "";
  if (action === "task") {
    const wasCustom = stash.task === "custom";
    stash.task = button.dataset.task;
    if (stash.task === "custom") {
      stashSave();
      return drawStashCustom();
    }
    if (stash.itemClass && !stashClasses().includes(stashClass())) {
      stash.itemClass = null;
      stash.variant = "";
      stash.element = "";
    }
    stash.pickOpen = stash.task === "check" || !stashReady();
    stashSave();
    if (wasCustom) drawStash();
  } else if (action === "class") {
    stash.itemClass = button.dataset.class;
    stash.variant = "";
    stash.element = "";
    stash.pickOpen = !stashReady();
    stashSave();
  } else if (action === "variant") {
    stash.variant = button.dataset.variant;
    stash.pickOpen = false;
    stashSave();
  } else if (action === "element") {
    stash.element = button.dataset.element;
    stashSave();
  }
  drawStashPick();
  return stashLoadCards();
}

document.addEventListener("click", (event) => {
  const button = event.target.closest?.("[data-stash]");
  if (button && $("searches").contains(button)) stashAction(button);
});
