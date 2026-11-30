"use strict";

// One panel shared by the Searches tab and Items in a mapping hideout.
const itemSearch = {
  listing: null, preview: null, draft: null, classes: [], mods: [],
  busy: false, revision: 0, sample: null, filter: "", lastSent: null,
  mode: "keep", penalties: [], advanced: false,
  slots: null, step: "slot", guided: freshGuided(), guidedOptions: null,
  keepCandidateRevision: 0, keepModPage: 0, searchKind: "Gear",
};

// The Stash tab (stash.js) hosts this panel as "Custom search" in its own container; without it
// the panel draws into the whole Searches view as before.
function searchRoot() {
  return $("stash-custom") || $("searches");
}

async function searchRequest(action = "", body = null) {
  if (itemSearch.sample) {
    const example = itemSearch.sample;
    if (!action) return example.listing;
    if (action.startsWith("/options?")) {
      return example.options[new URLSearchParams(action.split("?")[1]).get("item_class")];
    }
    if (action === "/options") return { classes: example.classes };
    if (action === "/preview" || action === "/copy") {
      const goal = body.goal || "draft";
      const depth = body.spec?.depth ?? itemSearch.listing.depth;
      const preview = example.previews[goal + ":" + depth] ?? example.previews[goal];
      const name = body.name || itemSearch.listing.goals.find(entry => entry.id === goal)?.name || "Custom goal";
      return action === "/copy" ? { ...preview, copied: true, lastSent: { name, depth: preview.depth } } : preview;
    }
    if (action === "/select") return { ...itemSearch.listing, selected: body.goal };
    if (action === "/depth") return { ...itemSearch.listing, depth: body.depth };
    throw new Error("Saving is available in the live companion.");
  }
  const response = await fetch("/api/searches" + action, body === null ? undefined : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || result.detail || "Search request failed");
  return result;
}

function openSearches(sample) {
  if (itemSearch.listing || itemSearch.busy || searchRoot().dataset.ready) return;
  searchRoot().dataset.ready = "true";
  itemSearch.sample = sample || null;
  itemSearch.advanced = !!sample;
  searchRoot().innerHTML = `<p class="search-loading" role="status">Loading searches…</p>`;
  loadSearches();
}

async function loadSearches() {
  try {
    itemSearch.listing = await searchRequest();
    if (!itemSearch.sample) itemSearch.slots = (await searchRequest("/options?guided=1")).slots;
    if (itemSearch.advanced) {
      itemSearch.searchKind = searchKind(itemSearch.listing.goals.find(goal => goal.id === itemSearch.listing.selected) || {});
    }
    drawSearches();
    if (itemSearch.advanced) await refreshSearchPreview();
  } catch (error) {
    searchRoot().innerHTML = `<p class="search-loading bad" role="status">${esc(error.message)}</p>
      <button class="btn search-retry" data-search-action="reload">Retry</button>`;
  }
}

function searchStatus(message = "", failed = false) {
  const status = $("search-status");
  if (status) {
    status.textContent = message;
    status.classList.toggle("bad", failed);
  }
}

function updateLastSearchSent(sent) {
  itemSearch.lastSent = sent ?? null;
  const row = $("search-last-sent");
  if (!row) return;
  row.hidden = !sent;
  row.textContent = sent ? `Last sent to PC · ${sent.name} · ${sent.depth === null ? "Any tier" : `Top ${sent.depth}`}` : "";
}

function updateSearchActions() {
  const save = $("search-preview")?.querySelector("[data-search-action=save]");
  if (!save) return;
  const primary = !!itemSearch.preview?.regex && !!$("search-name").value.trim();
  save.disabled = !primary || itemSearch.busy;
  save.classList.toggle("search-primary", primary);
  $("search-preview").querySelector("[data-search-action=copy]").classList.toggle("search-primary", !primary);
}

function searchBody() {
  if (!itemSearch.advanced) return { guided: itemSearch.guided };
  return itemSearch.draft ? { spec: itemSearch.draft } :
    { goal: itemSearch.listing.selected, penalties: itemSearch.penalties };
}

function drawSearchPreview() {
  const result = itemSearch.preview;
  const panel = $("search-preview");
  if (!panel) return;
  if (!itemSearch.advanced) return drawKeepPreview(panel);
  const goal = itemSearch.listing.goals.find((entry) => entry.id === itemSearch.listing.selected);
  const title = itemSearch.draft ? "Preview" : goal?.name || "Search";
  const depth = result?.depth ?? itemSearch.draft?.depth ?? goal?.depth ?? itemSearch.listing.depth;
  const custom = !!itemSearch.draft;
  const picked = custom ? [["Required", "stats"], ["Excluded", "exclude"]].map(([label, key]) => {
    const names = itemSearch.draft[key].map(entry => keepEntry(entry).map(id => itemSearch.mods.find(mod => mod.id === id)?.label || id).join(" or "));
    return names.length ? `<dt>${label}</dt><dd>${esc(names.join(" · "))}</dd>` : "";
  }).join("") : "";
  panel.innerHTML = `
    <div class="search-preview-head">
      <h2>${esc(title)}</h2><span class="search-depth-label">${itemSearch.draft?.any_depth || (result && result.depth === null) ? "Any tier" : `Top ${depth}`}</span>
    </div>
    ${picked ? `<dl class="search-picked">${picked}</dl>` : ""}
    <div class="search-code">
      <div class="search-code-label"><span>Paste into stash or vendor</span><span>${result ? `${result.length} / ${result.limit}` : "— / 250"}</span></div>
      <code>${esc(result?.regex || (result ? "No search fits." : custom ? "Choose modifiers to preview the search." : "Building search…"))}</code>
    </div>
    ${result?.notes?.length ? `<ul class="search-notes">${result.notes.map((note) => `<li>${esc(note)}</li>`).join("")}</ul>` : ""}
    ${Object.entries(result?.penaltyOptions ?? {}).length ? `<div class="sell-chips" aria-label="Optional penalty exclusions">
      ${Object.entries(result.penaltyOptions).map(([id, [name]]) => `<button class="btn" data-search-action="penalty"
        data-penalty="${esc(id)}" aria-pressed="${itemSearch.penalties.includes(id)}">${esc(name)}</button>`).join("")}
    </div>` : ""}
    <div class="search-preview-actions">
      <button class="btn search-primary" data-search-action="copy" ${result?.regex && !itemSearch.busy ? "" : "disabled"}>Copy to PC</button>
      ${custom ? `<button class="btn" data-search-action="save" disabled>Save goal</button>` :
        goal?.custom ? `<button class="btn" data-search-action="delete">Delete goal</button>` : ""}
    </div>
    <p id="search-last-sent" class="search-last-sent" role="status" hidden></p>
    <p id="search-status" class="search-status" role="status"></p>`;
  updateLastSearchSent(itemSearch.lastSent);
  updateSearchActions();
}

const searchKinds = ["Mapping", "Gear", "Waystones", "Tablets", "Jewels", "Rings and amulets", "Mine"];

function searchKind(goal) {
  if (goal.custom) return "Mine";
  if (goal.kind === "mapping") return "Mapping";
  if (["rings", "amulets"].includes(goal.kind)) return "Rings and amulets";
  for (const [kind, itemClass] of [["Waystones", "Waystone"], ["Tablets", "Tablet"], ["Jewels", "Jewel"]]) {
    if (goal.kind === kind.toLowerCase() || goal.item_class?.includes(itemClass)) return kind;
  }
  if (["Ring", "Amulet"].includes(goal.item_class)) return "Rings and amulets";
  return "Gear";
}

function drawSearches() {
  const { goals, selected, depth } = itemSearch.listing;
  const advanced = itemSearch.mode === "keep" && itemSearch.advanced;
  searchRoot().innerHTML = `
    <header class="search-head">
      <div><h1>Item searches</h1>
        <div class="search-toggle search-mode" role="group" aria-label="Search mode">
          ${["keep", "sell"].map(mode => `<button data-search-action="mode" data-mode="${mode}"
            aria-pressed="${mode === itemSearch.mode}">${mode === "keep" ? "Keep" : "Sell"}</button>`).join("")}
        </div>
      </div>
      ${itemSearch.mode === "keep" && !itemSearch.sample ? `<button class="btn" data-search-action="toggle-advanced">${itemSearch.advanced ? "Guided" : "Advanced"}</button>` : ""}
      ${advanced ? '<button class="btn search-new" data-search-action="edit">+ Custom goal</button>' : ""}
      <div class="search-toggle" role="group" aria-label="Global tier depth" ${itemSearch.mode === "sell" || !itemSearch.advanced ? "hidden" : ""}>
        ${[2, 1].map((n) => `<button data-search-action="depth" data-depth="${n}" aria-pressed="${n === depth}">Top ${n}</button>`).join("")}
      </div>
    </header>
    ${itemSearch.mode === "sell" ? '<div id="sell-panel"></div>' : !itemSearch.advanced ? drawGuidedSearch() : `<div class="search-layout">
      <div class="search-goals">
        <div class="search-toggle keep-kinds" role="group" aria-label="Preset kind">
          ${searchKinds.map(kind => `<button data-search-action="kind" data-kind="${kind}"
            aria-pressed="${kind === itemSearch.searchKind}">${kind}</button>`).join("")}
        </div>
        <div class="search-goal-list">
          ${goals.filter(goal => searchKind(goal) === itemSearch.searchKind).map((goal) => `<button class="search-goal${goal.id === "generic-loot" ? " search-generic" : ""}" data-search-action="select"
              data-goal="${esc(goal.id)}" aria-pressed="${goal.id === selected}">
              <strong>${esc(goal.name)}</strong>${goal.id === "generic-loot" ? "<span>Spell levels, defences and movement speed</span>" : goal.depth ? `<span>Top ${goal.depth} pinned</span>` : ""}
            </button>`).join("")}
        </div>

      </div>
      <aside class="search-preview" id="search-preview"></aside>
    </div>`}`;
  if (itemSearch.mode === "sell") drawSell();
  else drawSearchPreview();
}

async function refreshSearchPreview() {
  const revision = ++itemSearch.revision;
  try {
    const result = await searchRequest("/preview", searchBody());
    if (revision !== itemSearch.revision) return;
    itemSearch.preview = result;
    drawSearchPreview();
  } catch (error) {
    if (revision === itemSearch.revision) searchStatus(error.message, true);
  }
}

const searchOptions = (entries, chosen) => entries.map(({ id, name }) =>
  `<option value="${esc(id)}"${id === chosen ? " selected" : ""}>${esc(name)}</option>`).join("");

function drawSearchEditor() {
  const draft = itemSearch.draft;
  searchRoot().innerHTML = `
    <header class="search-head">
      <div><h1>Custom goal</h1><p>Choose what the item needs and which modifiers block your craft.</p></div>
      <button class="btn" data-search-action="back">Back to goals</button>
    </header>
    <div class="search-layout">
      <div class="search-editor">
        <div class="search-fields">
          <label>Goal name<input id="search-name" maxlength="60" value="${esc(itemSearch.draftName || "")}" placeholder="e.g. ES boots"></label>
          <label>Item class<select id="search-class">${searchOptions(itemSearch.classes, draft.item_class)}</select></label>
          <label>Base type<select id="search-base"><option value="">Any base</option></select></label>
          <label>Item level<input id="search-level" type="number" min="1" max="100" value="${draft.item_level}"></label>
          <label>Tier depth<select id="search-pin">
            ${searchOptions([{ id: "", name: `Follow global (Top ${itemSearch.listing.depth})` }, { id: "any", name: "Any tier" }, ...[1, 2, 3].map(n => ({ id: n, name: `Pin Top ${n}` }))], (draft.any_depth ? "any" : draft.depth) ?? "")}
          </select></label>
        </div>
        <div class="search-filter">
          <label>Find modifiers<input type="search" id="search-filter" placeholder="e.g. movement speed"></label>
          <span id="search-count"></span>
        </div>
        <div id="search-mods" class="search-mods"></div>
      </div>
      <aside class="search-preview" id="search-preview"></aside>
    </div>`;
  drawSearchPreview();
}

function drawSearchMods() {
  const { mods, draft, filter } = itemSearch;
  const shown = mods.filter((mod) =>
    `${mod.label} ${mod.group} ${mod.id}`.toLowerCase().includes(filter.trim().toLowerCase()));
  $("search-count").textContent = `${draft.stats.length} required · ${draft.exclude.length} excluded`;
  const unavailable = draft.exclude.filter(id => !mods.some(mod => mod.id === id));
  const missing = unavailable.length ? `<h3>Unavailable exclusions</h3>` + unavailable.map(id => `
    <div class="search-mod"><span>${esc(id)}</span>
      <button data-search-action="modifier" data-key="exclude" data-mod="${esc(id)}">Remove</button>
    </div>`).join("") : "";
  $("search-mods").innerHTML = (missing + ["prefix", "suffix"].map((kind) => {
    const rows = shown.filter((mod) => mod.kind === kind);
    if (!rows.length) return "";
    return `<h3>${kind === "prefix" ? "Prefixes" : "Suffixes"}</h3>` + rows.map((mod) => `
      <div class="search-mod"><span>${esc(mod.label)}${mod.rarity ? ` <small class="weight-badge" title="${esc(mod.weightSource)} · ${esc(String(mod.share))}% of ${esc(mod.kind)} pool">${esc(mod.rarity)}</small>` : ""}</span>
        ${[["stats", "Require"], ["exclude", "Exclude"]].map(([key, label]) => `<button
          data-search-action="modifier" data-key="${key}" data-mod="${esc(mod.id)}"
          aria-label="${label} ${esc(mod.label)}" aria-pressed="${draft[key].some(entry => keepEntry(entry).includes(mod.id))}">${label}</button>`).join("")}
      </div>`).join("");
  }).join("")) || "<p>No matching modifiers.</p>";
}

async function loadSearchMods() {
  const draft = itemSearch.draft;
  const revision = ++itemSearch.revision;
  const query = new URLSearchParams({ item_class: draft.item_class, item_level: draft.item_level });
  if (draft.base) query.set("base", draft.base);
  try {
    if (draft.guided_scope) {
      query.set("guided", "1");
      if (draft.guided_scope.defence) query.set("defence", draft.guided_scope.defence);
    }
    const { bases = [], mods } = await searchRequest("/options?" + query);
    if (revision !== itemSearch.revision) return;
    itemSearch.mods = mods;
    const defence = itemSearch.slots?.find(slot => slot.id === draft.item_class)
      ?.bases.find(base => base.id === draft.guided_scope?.defence)?.name;
    $("search-base").innerHTML = searchOptions([{ id: "", name: defence || "Any base" },
      ...bases.map(base => ({ id: base, name: base }))], draft.base || "");
    const available = new Set(mods.map((mod) => mod.id));
    draft.stats = draft.stats.map(entry => keepEntry(entry).filter(id => available.has(id)))
      .filter(entry => entry.length).map(entry => entry.length === 1 ? entry[0] : entry);
    $("search-base").disabled = !!draft.guided_scope;
    $("search-level").disabled = !!draft.guided_scope;
    drawSearchMods();
    if (draft.stats.length || draft.exclude.length) await refreshSearchPreview();
    else drawSearchPreview();
  } catch (error) {
    if (revision === itemSearch.revision) searchStatus(error.message, true);
  }
}

async function searchAction(button) {
  const action = button.dataset.searchAction;
  if (itemSearch.busy) return;
  if (action.startsWith("guided-")) return guidedAction(action, button.dataset.choice);
  if (action === "kind") {
    itemSearch.searchKind = button.dataset.kind;
    drawSearches();
    return;
  }
  if (action === "mode" || action === "toggle-advanced") {
    ++itemSearch.revision;
    itemSearch.preview = null;
    if (action === "mode") itemSearch.mode = button.dataset.mode;
    else itemSearch.advanced = !itemSearch.advanced;
    drawSearches();
    if (itemSearch.mode === "sell") return refreshSell(true);
    if (itemSearch.advanced) return refreshSearchPreview();
    if (itemSearch.step === "goals") {
      loadKeepCandidates();
      if (itemSearch.guided.goals.length || itemSearch.guided.added.length) return refreshSearchPreview();
    }
    return;
  }
  if (action === "penalty") {
    const key = button.dataset.penalty;
    itemSearch.penalties = itemSearch.penalties.includes(key) ?
      itemSearch.penalties.filter(id => id !== key) : [...itemSearch.penalties, key];
    return refreshSearchPreview();
  }
  if (action === "reload") {
    button.disabled = true;
    return loadSearches();
  }
  if (action === "select" && button.dataset.goal === itemSearch.listing.selected) return;
  if (action === "depth" && Number(button.dataset.depth) === itemSearch.listing.depth) return;
  if (action === "back") {
    itemSearch.draft = null;
    itemSearch.preview = null;
    ++itemSearch.revision;
    if (itemSearch.fromGuided) {
      itemSearch.fromGuided = false;
      itemSearch.advanced = false;
      return redrawKeep();
    }
    drawSearches();
    return refreshSearchPreview();
  }
  if (action === "modifier") {
    const { key, mod } = button.dataset;
    const draft = itemSearch.draft;
    const other = key === "stats" ? "exclude" : "stats";
    const without = entries => entries.flatMap(entry => {
      if (!keepEntry(entry).includes(mod)) return [entry];
      const remaining = keepEntry(entry).filter(id => id !== mod);
      return remaining.length ? [remaining] : [];
    });
    draft[other] = without(draft[other]);
    draft[key] = draft[key].some(entry => keepEntry(entry).includes(mod)) ? without(draft[key]) : [...draft[key], mod];
    const scroll = $("search-mods").scrollTop;
    drawSearchMods();
    $("search-mods").scrollTop = scroll;
    itemSearch.preview = null;
    drawSearchPreview();
    if (draft.stats.length || draft.exclude.length) return refreshSearchPreview();
    ++itemSearch.revision;
    return;
  }

  if (action === "delete" && !confirm("Delete this saved goal?")) return;
  itemSearch.busy = true;
  let refresh = false;
  try {
    if (action === "copy") {
      button.disabled = true;
      const result = await searchRequest("/copy", { ...searchBody(), name: $("search-name")?.value });
      itemSearch.preview = result;
      itemSearch.busy = false;
      drawSearchPreview();
      if (result.copied) updateLastSearchSent(result.lastSent);
    } else if (action === "edit" || action === "edit-guided") {
      const { classes } = await searchRequest("/options");
      const seed = action === "edit-guided" ? itemSearch.preview.advancedSpec : null;
      itemSearch.fromGuided = !!seed;
      itemSearch.advanced = true;
      itemSearch.draftName = seed ? itemSearch.keepName || "" : "";
      itemSearch.classes = seed && !classes.some(entry => entry.id === seed.item_class) ?
        [...classes, { id: seed.item_class, name: seed.item_class }] : classes;
      itemSearch.draft = seed ? { item_level: 82, base: null, exclude: [], ...structuredClone(seed) } : { item_class: classes.find((entry) => entry.id === "Boots")?.id || classes[0].id,
        stats: [], exclude: [], item_level: 82, base: null, depth: null };
      itemSearch.preview = null;
      itemSearch.mods = [];
      itemSearch.filter = "";
      drawSearchEditor();
      await loadSearchMods();
    } else {
      const body = action === "save" ? { ...searchBody(), name: $("search-name").value } :
        action === "select" ? { goal: button.dataset.goal } :
        action === "delete" ? { goal: itemSearch.listing.selected } : { depth: Number(button.dataset.depth) };
      itemSearch.listing = await searchRequest("/" + action, body);
      if (action === "save") itemSearch.searchKind = "Mine";
      itemSearch.fromGuided = false;
      itemSearch.draft = null;
      itemSearch.preview = null;
      drawSearches();
      refresh = true;
    }
  } catch (error) {
    searchStatus(error.message, true);
    if (action === "copy") button.disabled = false;
  } finally {
    itemSearch.busy = false;
  }
  if (refresh) await refreshSearchPreview();
}

document.addEventListener("click", (event) => {
  const button = event.target.closest?.("[data-search-action]");
  if (button) searchAction(button);
});

document.addEventListener("input", (event) => {
  if (event.target.id === "keep-preset-name") {
    itemSearch.keepName = event.target.value;
    return;
  }
  if (event.target.id === "keep-mod-filter") {
    itemSearch.keepModPage = 0;
    return loadKeepCandidates();
  }
  if (event.target.id === "search-name") return updateSearchActions();
  if (event.target.id !== "search-filter") return;
  itemSearch.filter = event.target.value;
  drawSearchMods();
});

document.addEventListener("change", (event) => {
  const draft = itemSearch.draft, input = event.target;
  if (!draft) return;
  if (itemSearch.busy) return;
  if (input.id === "search-pin") {
    draft.any_depth = input.value === "any";
    draft.depth = input.value && !draft.any_depth ? Number(input.value) : null;
    draft.selector_depths = {};
    itemSearch.preview = null;
    drawSearchPreview();
    if (draft.stats.length || draft.exclude.length) refreshSearchPreview();
    return;
  }
  if (input.id === "search-class") {
    draft.item_class = input.value;
    draft.guided_scope = null;
    draft.selector_depths = {};
    draft.base = null;
    draft.stats = [];
    draft.exclude = [];
  } else if (input.id === "search-base") draft.base = input.value || null;
  else if (input.id === "search-level") {
    if (!input.value || !input.checkValidity()) {
      input.value = draft.item_level;
      return;
    }
    draft.item_level = Number(input.value);
  } else return;
  itemSearch.preview = null;
  itemSearch.mods = [];
  drawSearchMods();
  drawSearchPreview();
  loadSearchMods();
});
