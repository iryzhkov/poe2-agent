"use strict";

// The vendor search on the Items tab and its target picker (vendor_targets.py on the server).
//
// The search card shows the level band's search: one row per search when the picks need more than
// one ("split, never cut"). The first is copied by itself on entering town; the others are amber,
// to do, with their own Copy buttons. Targets opens the picker over the page: the catalogue by
// group as tap-sized checkboxes, archetype presets, and how long the search is. Every tap saves at
// once and the server copies the new first search again. A ticked target is green while it is in
// the search and grey while it waits for the level its mod first rolls at.
//
// A fixture can carry the picker's data as "vendorTargets" (the GET /api/vendor-targets answer)
// and open it with "vendorOpen": true; taps then change only the page.

const vendorPick = { open: false, view: null, busy: false };

function vendorCards(search) {
  if (search.cards) return search.cards;
  return search.regex ? [{ regex: search.regex, length: search.regex.length, limit: 250, labels: [] }] : [];
}

function vendorHtml(st) {
  const search = st.vendorSearch;
  if (!search) return "";
  const cards = vendorCards(search);
  const picks = search.picks ?? 0;
  const waiting = (search.waiting || []).length;
  const words = [`Levels ${search.band}`, search.campaignFamilies ? "campaign profile" : search.default ? "default targets" : `${picks} target${picks === 1 ? "" : "s"}`, waiting ? `${waiting} later` : ""].filter(Boolean).join(" · ");
  const rows = cards.map((card, i) => {
    const part = cards.length > 1 ? `<span class="vs-part${i ? " warn" : ""}">${i ? `Search ${i + 1} of ${cards.length} · copy at the vendor` : `Search 1 of ${cards.length} · copied in town`}</span>` : "";
    const targets = search.campaignFamilies && i === 0 ? `<span class="vs-part">${esc(card.labels.join(" · "))}</span>` : "";
    return `<div class="vs-card${i ? " todo" : ""}">${part}${targets}<code>${esc(card.regex)}</code><button class="btn" data-vendor="copy" data-card="${i}" aria-label="Copy vendor search ${i + 1} to the desktop and game clipboards">Copy</button></div>`;
  }).join("");
  const none = cards.length ? "" : `<div class="vs-card"><span class="vs-none">No target can roll at this level yet</span></div>`;
  return `<section class="vendor-search${cards.length > 1 ? " multi" : ""}" aria-label="Vendor search">
    <div class="vs-lab"><span class="lab">Vendor search</span><span class="fine">${esc(words)}</span></div>
    <div class="vs-cards">${rows}${none}</div>
    <button class="btn quiet vs-edit" data-vendor="edit" aria-expanded="${vendorPick.open}">Targets</button>
  </section>`;
}

function vendorSame(a, b) {
  return a.length === b.length && a.every((pick) => b.includes(pick));
}

function vendorSheetHtml() {
  const view = vendorPick.view;
  if (!view) return `<div class="vt-in"><header class="vt-head"><h2>Vendor targets</h2><button class="btn" data-vendor="close">Done</button></header><p class="vt-note">Loading…</p></div>`;
  if (view.error) return `<div class="vt-in"><header class="vt-head"><h2>Vendor targets</h2><button class="btn" data-vendor="close">Done</button></header><p class="vt-note bad">${esc(view.error)}</p></div>`;
  const picks = view.picks || [];
  const who = [view.characterClass || "Any class", `level ${view.level}`, `band ${view.band}`].join(" · ");
  const presets = [{ id: "default", label: "Default", picks: view.defaultPicks || [] }, ...(view.presets || [])];
  const presetButtons = presets.map((p) => `<button data-vendor="preset" data-preset="${esc(p.id)}" aria-pressed="${p.id === "default" ? !!view.default : !view.default && vendorSame(picks, p.picks)}">${esc(p.label)}</button>`).join("");
  const cards = view.cards || [];
  const lengths = cards.map((card) => `${card.length}`).join(" + ");
  const sum = !cards.length
    ? `<p class="vt-sum">Nothing to search for at this level: tick a target, or wait for a dimmed one.</p>`
    : cards.length === 1
      ? `<p class="vt-sum ok">One search · ${esc(lengths)} of 250 characters · copied on entering town</p>`
      : `<p class="vt-sum warn">${cards.length} searches · ${esc(lengths)} characters · the first is copied on entering town, copy the others at the vendor</p>`;
  const groups = (view.groups || []).map((group) => {
    const rows = group.targets.map((t) => {
      const state = t.picked ? (t.ready ? "on" : "on wait") : (t.ready ? "" : "wait");
      const later = t.ready ? "" : `<em>level ${esc(t.minLevel)}+</em>`;
      return `<button class="vt-row ${state}" role="checkbox" aria-checked="${t.picked}" data-vendor="toggle" data-id="${esc(t.id)}"><i class="vt-box" aria-hidden="true"><svg viewBox="0 0 20 20"><path d="M5 10.5l3.5 3.5 6.5-7"/></svg></i><span class="vt-t"><b>${esc(t.label)}</b><small>${esc(t.where)}</small></span>${later}</button>`;
    }).join("");
    return `<section class="vt-group"><div class="lab">${esc(group.label)}</div>${rows}</section>`;
  }).join("");
  return `<div class="vt-in">
    <header class="vt-head"><div class="vt-title"><h2>Vendor targets</h2><p>${esc(who)}</p></div><button class="btn" data-vendor="close">Done</button></header>
    <div class="vt-presets"><span class="lab">Start from</span><div class="vt-chips">${presetButtons}</div></div>
    ${sum}
    ${view.campaignFamilies ? '<p class="vt-note">The first search follows your campaign profile. Extra targets get their own search.</p>' : ""}
    ${(view.dropped || []).length ? `<p class="vt-note">Left out after Act 1: ${esc(view.dropped.join(", "))}. Only spell and minion levels stay in the campaign search.</p>` : ""}
    <div class="vt-groups">${groups}</div>
    <p class="vt-note">Saved for this class. Minimums for movement speed, life and resistances follow the level band.</p>
  </div>`;
}

// Called from render(): the picker is drawn only over the Items tab.
function renderVendorSheet(visible) {
  const sheet = document.getElementById("vtsheet");
  if (!sheet) return;
  const show = visible && vendorPick.open;
  sheet.hidden = !show;
  setHtml("vtsheet", show ? vendorSheetHtml() : "");
}

async function vendorLoad() {
  if (fixture) {
    vendorPick.view = fixture.vendorTargets || { error: "This example has no target list." };
    return;
  }
  try {
    const response = await fetch("/api/vendor-targets");
    const data = await response.json();
    vendorPick.view = response.ok ? data : { error: data.error || "Could not load the targets" };
  } catch (_) {
    vendorPick.view = { error: "No connection to the companion" };
  }
}

// In a fixture a tap changes only the page: the ticks and the preset buttons, not the searches.
function vendorFixtureChange(body) {
  const view = vendorPick.view;
  let picks = body.picks;
  if (body.reset) picks = view.defaultPicks || [];
  if (body.preset) picks = (view.presets.find((p) => p.id === body.preset) || {}).picks || [];
  view.picks = picks;
  view.default = !!body.reset || vendorSame(picks, view.defaultPicks || []);
  for (const group of view.groups) for (const t of group.targets) t.picked = picks.includes(t.id);
}

async function vendorSave(body) {
  if (vendorPick.busy || !vendorPick.view || vendorPick.view.error) return;
  if (fixture) {
    vendorFixtureChange(body);
    return render();
  }
  vendorPick.busy = true;
  const data = await post("/api/vendor-targets", body, "vendor targets", true);
  vendorPick.busy = false;
  if (data && data.groups) vendorPick.view = data;
  render();
}

async function vendorAct(el) {
  const what = el.dataset.vendor;
  if (what === "edit") {
    vendorPick.open = !vendorPick.open;
    if (vendorPick.open) {
      vendorPick.view = null;
      render();
      await vendorLoad();
    }
    return render();
  }
  if (what === "close") {
    vendorPick.open = false;
    return render();
  }
  if (what === "copy") return post("/api/vendor-regex/copy", { card: Number(el.dataset.card) || 0 }, "vendor search", true);
  const view = vendorPick.view;
  if (!view || view.error) return;
  if (what === "toggle") {
    const id = el.dataset.id;
    const picks = view.picks.includes(id) ? view.picks.filter((pick) => pick !== id) : [...view.picks, id];
    return vendorSave({ picks });
  }
  if (what === "preset") {
    return vendorSave(el.dataset.preset === "default" ? { reset: true } : { preset: el.dataset.preset });
  }
}

// A fixture with "vendorOpen": true starts with the picker open.
function vendorFixture(data) {
  vendorPick.open = !!data.vendorOpen;
  vendorPick.view = data.vendorOpen ? data.vendorTargets || null : null;
}
