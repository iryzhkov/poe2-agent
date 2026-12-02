"use strict";

const filterPinKey = "companion.filterEditPin";
let filterDevicePin;
let filterDesk;

function filterButton(action, label, value, primary = false) {
  return '<button type="button" data-fm-action="' + action + '"' +
    (value === undefined ? "" : ' data-value="' + esc(value) + '"') +
    (["delete", "confirm-delete", "delete-filter", "confirm-delete-filter"].includes(action) ? ' class="fm-danger"' :
      primary ? ' class="fm-primary"' : "") + ">" + esc(label) + "</button>";
}

async function filterRequest(path, body, method = "GET", pin = null) {
  const headers = body ? { "Content-Type": "application/json" } : {};
  if (pin !== null) headers["X-Edit-Pin"] = pin;
  const response = await fetch("/api/filter/" + path, {
    method, headers, body: body ? JSON.stringify(body) : undefined, cache: "no-store",
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(data.error || "Could not complete the request (" + response.status + ").");
    error.status = response.status;
    error.code = data.code;
    error.fields = data.fields || [];
    throw error;
  }
  return data;
}

function filterProfilePath(profile) {
  return "profiles/" + encodeURIComponent(profile);
}

async function loadLocalFilters(desk) {
  try { desk.filters = await filterRequest("filters"); }
  catch (_) { /* The list is optional; the next refresh tries again. */ }
}

// Asks the server for NeverSink's latest release (at most every 12 hours), so nothing waits for it.
async function loadBaseFilters(desk) {
  try { desk.base = await filterRequest("base"); }
  catch (_) { return; /* The card keeps what it last showed. */ }
  if (filterDesk === desk && desk.view === "list" && !desk.dialog && !desk.busy) drawFilterDesk(desk);
}

async function refreshFilterDesk(desk, created = null) {
  if (!desk.list) return;
  const refresh = desk.refresh = (desk.refresh || 0) + 1;
  if (created) {
    desk.readyProfile = created.name;
    desk.list = { ...desk.list, profiles: [created, ...desk.list.profiles.filter(row => row.name !== created.name)] };
    if (desk.view === "list" && !desk.dialog && !desk.busy) drawFilterDesk(desk);
  }
  try {
    const [next, filters] = await Promise.all([filterRequest("profiles"), filterRequest("filters").catch(() => desk.filters)]);
    if (filterDesk !== desk || desk.refresh !== refresh) return;
    if (created && !next.profiles.some(row => row.name === created.name)) return;
    const changed = JSON.stringify(desk.list) !== JSON.stringify(next) ||
      JSON.stringify(desk.filters) !== JSON.stringify(filters) ||
      desk.stage !== state?.filterStage || desk.warning !== state?.filterWarning;
    desk.list = next;
    desk.filters = filters;
    if (desk.readyProfile === next.active || !next.profiles.some(row => row.name === desk.readyProfile)) {
      desk.readyProfile = null;
    }
    if (changed && desk.view === "list" && !desk.dialog && !desk.busy) drawFilterDesk(desk);
  } catch (_) { /* The Desk will retry on its next refresh. */ }
}

async function mountFilterDesk(root) {
  if (filterDesk?.root === root) {
    if (!fixture && filterDesk.view === "list" && !filterDesk.busy) return refreshFilterDesk(filterDesk);
    return;
  }
  const example = fixture?.filterManager;
  const desk = {
    root, view: "list", list: { profiles: [], active: null }, errors: [], message: "", busy: true,
    editorOpen: new Set(), form: {}, ...(example || {}),
  };
  filterDesk = desk;
  root.onclick = event => filterDeskClick(desk, event);
  root.oninput = event => filterDeskInput(desk, event);
  root.onchange = event => filterDeskInput(desk, event);
  root.onsubmit = event => {
    event.preventDefault();
    if (event.target.matches(".fm-pin-form")) submitFilterPin(desk);
    if (event.target.matches(".fm-name-form")) submitFilterName(desk);
    if (event.target.matches(".fm-rename-form")) submitFilterRename(desk);
  };
  root.innerHTML = "<p>Loading profiles…</p>";
  try {
    if (fixture) {
      desk.list = example?.list || { profiles: fixture.filterPlans || [], active: null };
      desk.filters = example?.filters;
      desk.editorOpen = new Set((example?.fixtureOpen || []).map(key =>
        JSON.stringify(key.split(".").map(part => /^\d+$/.test(part) ? Number(part) : part))));
    } else {
      const [list, metadata] = await Promise.all([filterRequest("profiles"), filterRequest("schema"), loadLocalFilters(desk)]);
      desk.metadata = metadata;
      if (!desk.refresh) desk.list = list;
    }
  } catch (error) {
    desk.message = error.message;
  } finally {
    desk.busy = false;
    drawFilterDesk(desk);
    if (!fixture) void loadBaseFilters(desk);
  }
}

function filterLoadText(plan) {
  if (plan.load?.state === "loaded") return " · Loaded in game";
  if (plan.load?.state === "not-loaded") return " · Selected but not loaded";
  return plan.needsReload ? " · Reload needed" :
    plan.selected ? " · Selected in game. Reload it if you have not since the last compile." : "";
}

function filterListMarkup(desk) {
  const rows = desk.list.profiles.map(plan => '<li><strong>' + esc(plan.name) + '</strong><span>' +
    (desk.list.active === plan.name || plan.selected ? "Active profile · " : "") +
    (desk.readyProfile === plan.name ? "Ready to select" : plan.compiledAt == null ? "Uncompiled" : "Compiled") +
    filterLoadText(plan) + '</span>' +
    (plan.load?.state === "not-loaded" ? '<p class="warn">The game names ' + esc(plan.load.lastLoaded || "no filter") +
      " as its last loaded filter. Reload this one in Options → Game → Item Filter; if it stays this way, the game refused it.</p>" : "") + (plan.staleReason ? '<span class="warn">Filter stale · ' + esc(plan.staleReason) + '</span>' : "") +
    (plan.loadWarnings || []).map(message => '<p class="warn">' + esc(message) + "</p>").join("") +
    '<div class="fm-profile-actions"><div class="fm-controls">' + filterButton("edit", "Edit", plan.name) +
    filterButton("wanted", "Wanted list", plan.name) + filterButton("copy", "Copy", plan.name) +
    filterButton("rename", "Rename", plan.name) +
    '</div><div class="fm-controls fm-delete-action">' + filterButton("delete", "Delete", plan.name) + "</div></div></li>");
  return '<div class="fm-controls">' + filterButton("new", "Advanced: preset profile") +
    filterButton("shared", "Shared settings") + "</div>" +
    (rows.length ? '<ul class="desk-list fm-profiles">' + rows.join("") + "</ul>" : "<p>No loot profiles yet.</p>") +
    baseFilterMarkup(desk) + localFiltersMarkup(desk.filters);
}

function baseFilterMarkup(desk) {
  return (desk.base?.bases || []).map(base => {
    const source = desk.baseSource?.[base.name] ?? "official:" + base.strictness;
    return '<section class="fm-quick-section fm-base"><h4>Base filter</h4><p><strong>' + esc(base.name) + "</strong> · " +
      esc([base.version || "Unknown version", base.strictness].filter(Boolean).join(" · ")) + "</p>" +
      (base.updateAvailable ? '<p class="fm-reload">Update available: NeverSink ' + esc(desk.base.latest) + "</p>" :
        desk.base.latest ? '<p class="fm-help">Latest NeverSink release: ' + esc(desk.base.latest) + "</p>" : "") +
      (base.releaseNote ? '<p class="fm-help">' + esc(base.releaseNote) + "</p>" : "") +
      '<p class="fm-help">Used by ' + esc(base.plans.join(", ")) + "</p>" +
      '<label>New base from<select data-fm-base-source="' + esc(base.name) + '">' +
      Object.entries(base.sources).map(([value, label]) => '<option value="' + esc(value) + '"' +
        (value === source ? " selected" : "") + ">" + esc(label) + "</option>").join("") + "</select></label>" +
      '<div class="fm-controls">' + filterButton("base-preview", "Preview base update", base.name, base.updateAvailable) +
      (base.canUndo ? filterButton("base-undo", "Undo base update", base.name) : "") + "</div></section>";
  }).join("");
}

function basePreviewList(title, rows) {
  return rows.length ? '<details class="fm-group"><summary>' + esc(title) + " (" + rows.length + ")</summary><ul>" +
    rows.map(row => "<li>" + esc(row) + "</li>").join("") + "</ul></details>" : "";
}

function basePreviewMarkup(desk) {
  const preview = desk.basePreview;
  const version = side => [side.version || "Unknown version", side.strictness].filter(Boolean).join(" · ");
  const groups = { newlyHidden: "Newly hidden", newlyShown: "Newly shown", up: "Level up", down: "Level down" };
  return '<dl class="fm-filter-status"><div><dt>Current</dt><dd>' + esc(version(preview.current)) +
    "</dd></div><div><dt>New</dt><dd>" + esc(version(preview.new)) + "</dd></div></dl>" +
    (preview.identical ? "<p>The new base has the same rules as the current one.</p>" : "") +
    preview.errors.map(error => '<p class="fm-error">' + esc(error.plan + ": " + error.message) + "</p>").join("") +
    preview.warnings.map(message => '<p class="warn">' + esc(message) + "</p>").join("") +
    (preview.token ? '<div class="fm-controls">' + (preview.older ?
      filterButton("base-older", "Replace with this older filter…") :
      filterButton("base-apply", "Apply and compile", undefined, true)) + "</div>" :
      "<p>This base cannot be applied. Nothing was changed.</p>") +
    preview.plans.filter(plan => plan.changes).map(plan => "<h4>" + esc(plan.plan) + "</h4>" +
      '<p class="fm-preview-summary">' + Object.entries(groups).map(([key, label]) =>
        esc(label + " " + plan.changes[key].count)).join(" · ") + "</p>" +
      Object.entries(groups).map(([key, label]) => basePreviewList(label, plan.changes[key].items.map(row =>
        row.item + (row.stacks ? " (stack of " + row.stacks.join(", ") + ")" : "") + ": " + row.from + " → " + row.to + (row.where ? " (" + row.where.join(", ") + ")" : "")))).join("")).join("") +
    basePreviewList("New item names", preview.newItems) + basePreviewList("Removed item names", preview.removedItems) +
    basePreviewList("Blocks shown, hidden or off differently", preview.blocks.map(row =>
      row.block + ": " + row.current + " → " + row.new)) +
    basePreviewList("NeverSink tiers without a level of ours", preview.unmapped) +
    basePreviewList("Names the game data lacks", preview.unknownNames);
}

function localFiltersMarkup(filters) {
  if (!filters || (!filters.local.length && !filters.online.length)) return "";
  const local = filters.local.map(item => "<li><strong>" + esc(item.name) + "</strong><span>" +
    (item.selected ? "Selected in game · " : "") + "Modified " + esc(new Date(item.modified * 1000).toLocaleString()) +
    "</span>" + (item.baseFor ? '<p class="fm-help">Base filter of ' + esc(item.baseFor.join(", ")) + "</p>" : "") +
    (item.deletable === false ? "" :
      '<div class="fm-controls fm-delete-action">' + filterButton("delete-filter", "Delete", item.name) + "</div>") + "</li>");
  const online = filters.online.map(item => "<li><strong>" + esc(item.name) + "</strong><span>" +
    (item.selected ? "Selected in game · " : "") + "Online subscription · managed on the website</span></li>");
  return '<h4 class="fm-section">Local filters</h4><p class="fm-help">Filters in the game folder that no profile compiles.</p>' +
    (local.length || online.length ? '<ul class="desk-list fm-local-filters">' + local.join("") + online.join("") + "</ul>" : "");
}

function filterProfileOutput(desk, name) {
  const plan = desk.list.profiles.find(row => row.name === name);
  return plan && plan.compiledAt != null ? plan.output : null;
}

function filterEditorMarkup(desk) {
  const shared = desk.profile === null;
  const schema = desk.metadata.schemas[shared ? "shared" : "policy"];
  const context = filterFormContext(schema, desk.document, desk.metadata, desk.errors, shared);
  const defaults = filterDeskDefaults(desk);
  return '<div class="fm-controls">' + filterButton("preview", "Preview changes", undefined, true) +
    filterButton("history", "History") + "</div>" +
    (shared ? "" : '<label>Base filter<select data-fm-base><option value="">None</option>' +
      Object.entries(desk.metadata.baseFilters || {}).map(([value, label]) => '<option value="' + esc(value) + '"' +
        (value === desk.baseFilter ? " selected" : "") + ">" + esc(label) + "</option>").join("") + "</select></label>") +
    filterFields(schema, desk.document, [], context, defaults);
}

function filterHistoryMarkup(desk) {
  if (!desk.versions.length) return "<p>No previous saves yet.</p>";
  const canUndo = desk.versions.some(version => version.reason !== "price refresh");
  return '<div class="fm-controls">' + (canUndo ? filterButton("undo", "Undo last save", undefined, true) : "") +
    '</div><ul class="desk-list">' + desk.versions.map(version => "<li><strong>" +
      esc(new Date(version.savedAt).toLocaleString()) + (version.reason ? " · " + esc(version.reason) : "") +
      '</strong><div class="fm-controls">' +
      (version.reason === "price refresh" ? "" : filterButton("restore", "Preview restore", version.id)) + "</div></li>").join("") + "</ul>";
}

function filterMilestoneLabel(value) {
  const text = String(value);
  const match = /^(act|waystone|tier|area|level|clvl):(\d+)$/i.exec(text);
  const labels = { act: "Act", waystone: "Waystone Tier", tier: "Waystone Tier",
    area: "Area Level", level: "Area Level", clvl: "Area Level" };
  if (match) return labels[match[1].toLowerCase()] + " " + match[2];
  if (/^(maps|endgame|waystones)$/i.test(text)) return "Maps";
  if (/^\d+$/.test(text)) return "Area Level " + text;
  return text;
}

function filterWantedMarkup(desk) {
  const options = desk.options || { classes: [], bases: [] };
  const form = desk.form;
  const selector = (label, key, choices) => '<label>' + label + '<select aria-label="' + esc(label) +
    '" data-fm-form="' + key + '"><option value="">Choose ' +
    label.toLowerCase() + "</option>" + choices.map(name => '<option' + (name === form[key] ? " selected" : "") +
      ">" + esc(name) + "</option>").join("") + "</select></label>";
  const input = (label, key, placeholder, list = "") => '<label>' + label + '<input aria-label="' + esc(label) +
    '" data-fm-form="' + key +
    '" value="' + esc(form[key]) + '" placeholder="' + esc(placeholder) + '"' + list + "></label>";
  const wantedErrors = key => desk.errors.filter(error => error.path.at(-1) === key).map(error =>
    '<p class="fm-error">' + esc(error.message) + '</p>').join("");
  return '<div class="fm-wanted-form">' + selector("Item Class", "class", options.classes) + wantedErrors("class") +
    input("Base", "base", "Type to find a base", ' list="fm-bases"') + wantedErrors("base") +
    '<datalist id="fm-bases">' + options.bases.map(name => '<option value="' + esc(name) + '"></option>').join("") + "</datalist>" +
    input("Note", "note", "Optional") + wantedErrors("note") +
    '<label>Ends before<select aria-label="Expiry milestone" data-fm-form="to"><option value="">No expiry</option>' +
    (options.milestones || []).map(value => '<option value="' + esc(value) + '"' +
      (value === form.to ? " selected" : "") + ">" + esc(filterMilestoneLabel(value)) + "</option>").join("") +
    "</select></label>" + wantedErrors("to") +
    '<p class="fm-help">Choose an Item Class or a Base. When both are set, the Base is used.</p>' +
    filterButton("add-wanted", "Preview add", undefined, true) + "</div>" +
    (desk.wanted.length ? '<ul class="desk-list">' + desk.wanted.map((entry, index) =>
      "<li><strong>" + esc(entry.base || entry.class || entry.currency || entry.unique) + "</strong>" +
      (entry.note ? "<span>" + esc(entry.note) + "</span>" : "") +
      (entry.to ? "<span>Ends before " + esc(filterMilestoneLabel(entry.to)) + "</span>" : "") +
      '<div class="fm-controls">' + filterButton("remove-wanted", "Remove", index) + "</div></li>"
    ).join("") + "</ul>" : "<p>This profile has no wanted items.</p>");
}

function filterDialogMarkup(desk) {
  if (desk.dialog === "pin") {
    return '<form class="fm-dialog fm-pin-form"><h3>Unlock filter editing</h3><p>The PIN is remembered on this device.</p>' +
      '<label>PIN<input name="pin" type="password" autocomplete="off" required></label>' +
      '<div class="fm-controls"><button class="fm-primary" type="submit">Unlock</button>' +
      filterButton("cancel-dialog", "Cancel") + "</div></form>";
  }
  if (desk.dialog === "delete") {
    const output = filterProfileOutput(desk, desk.dialogValue);
    const selected = desk.list.profiles.find(row => row.name === desk.dialogValue)?.selected;
    return '<div class="fm-dialog"><h3>Delete ' + esc(desk.dialogValue) + '?</h3>' +
      (output ? '<label class="fm-check"><input type="checkbox" data-fm-delete-filter> Also delete the compiled filter ' +
        esc(output) + ".filter</label><p class=\"fm-help\">A backup of the filter is kept. Otherwise it stays selectable in game.</p>" +
        (selected ? '<p class="warn">This filter is selected in game. If you delete it, select another filter in Options → Game → Item Filter.</p>' : "") :
        "<p>This profile has no compiled filter.</p>") +
      '<div class="fm-controls">' +
      filterButton("confirm-delete", "Delete profile", undefined, true) + filterButton("cancel-dialog", "Cancel") +
      "</div></div>";
  }
  if (desk.dialog === "delete-filter") {
    return '<div class="fm-dialog"><h3>Delete ' + esc(desk.dialogValue) + '.filter?</h3>' +
      "<p>The file is removed from the game's filter folder. A backup is kept.</p>" +
      (desk.filters?.local?.find(item => item.name === desk.dialogValue)?.selected ?
        '<p class="warn">This filter is selected in game. Select another filter in Options → Game → Item Filter.</p>' : "") +
      '<div class="fm-controls">' +
      filterButton("confirm-delete-filter", "Delete filter", undefined, true) + filterButton("cancel-dialog", "Cancel") +
      "</div></div>";
  }
  if (desk.dialog === "base-older") {
    return '<div class="fm-dialog"><h3>Replace your base with an older one?</h3><p>Your base is ' +
      esc(desk.basePreview.current.version) + ". The new one is " + esc(desk.basePreview.new.version) +
      ', which is older.</p><div class="fm-controls">' + filterButton("base-apply", "Use the older filter", undefined, true) +
      filterButton("cancel-dialog", "Cancel") + "</div></div>";
  }
  if (desk.dialog === "rename") {
    return '<form class="fm-dialog fm-rename-form"><h3>Rename ' + esc(desk.dialogValue) + '</h3>' +
      '<label>New name<input name="name" maxlength="80" required value="' + esc(desk.dialogValue) + '"></label>' +
      "<p class=\"fm-help\">The compiled filter is renamed too. Select it again in game afterwards.</p>" +
      '<div class="fm-controls"><button type="submit" class="fm-primary">Rename profile</button>' +
      filterButton("cancel-dialog", "Cancel") + "</div></form>";
  }
  if (desk.dialog === "new" || desk.dialog === "copy") {
    const presets = Object.entries(desk.metadata?.presets || {});
    return '<form class="fm-dialog fm-name-form"><h3>' + (desk.dialog === "new" ? "Advanced profile setup" : "Copy profile") +
      '</h3><label>Profile name<input name="name" maxlength="80" required></label>' +
      (desk.dialog === "new" ? '<label>Preset<select name="preset">' +
        presets.map(([value, label]) => '<option value="' + esc(value) + '">' + esc(label) + "</option>").join("") +
        "</select></label>" + '<label>Base filter<select name="baseFilter"><option value="">None</option>' +
        Object.entries(desk.metadata?.baseFilters || {}).map(([value, label]) => '<option value="' + esc(value) + '">' + esc(label) + "</option>").join("") +
        "</select></label>" : "") + '<div class="fm-controls"><button type="submit" class="fm-primary">Save profile</button>' +
      filterButton("cancel-dialog", "Cancel") + "</div></form>";
  }
  return "";
}

function drawFilterDesk(desk) {
  const priorView = desk.root.dataset.fmView;
  const open = [...desk.root.querySelectorAll("details[open][data-fm-open]")].map(node => node.dataset.fmOpen);
  if (desk.root.querySelector("[data-fm-open]")) {
    if (desk.root.dataset.fmView === desk.view && desk.view === "preview") desk.openBands = new Set(open);
    if (desk.root.dataset.fmView === desk.view && desk.view === "editor") desk.editorOpen = new Set(open);
  }
  const headings = { editor: desk.profile ?? "Shared settings", history: "Policy history", base: "Preview base update",
    wanted: "Wanted items", preview: "Preview filter changes" };
  const stateStage = desk.stage = state?.filterStage;
  const warning = desk.warning = state?.filterWarning;
  const reload = warning?.kind === "reload" || Boolean(warning?.reload) ||
    desk.list.profiles.some(plan => plan.selected && plan.needsReload);
  const reminder = state?.filterReminder ? "<p>Select filter " + esc(state.filterReminder) + " in the game's options.</p>" : "";
  const status = stateStage?.filter || state?.filter?.filter || "No filter reported";
  const stage = `<dl class="fm-filter-status">
      <div><dt>Active profile</dt><dd>${esc(desk.list.active || stateStage?.plan || (desk.readyProfile ? "Awaiting in-game selection" : "None"))}</dd></div>
      <div><dt>In game</dt><dd>${esc(status)}</dd></div>
      <div><dt>Next change</dt><dd>${esc(stateStage?.next?.where || "None scheduled")}</dd></div>
    </dl>${reload ? `<p class="fm-reload">${deskIcon("warning")}Reload the filter in the game's options.</p>` : ""}
    ${desk.list.onlineError ? `<p class="fm-error">The game did not load the online filter ${esc(desk.list.onlineError.filter)}${
      desk.list.onlineError.type ? ` (${esc(desk.list.onlineError.type)})` : ""}: ${esc(desk.list.onlineError.message || "no reason given")}</p>` : ""}
    ${stateStage?.active?.length ? `<details class="fm-group" data-fm-open="active-rules"${open.includes("active-rules") ? " open" : ""}>
      <summary>Active rules (${stateStage.active.length})</summary>
      <ul>${stateStage.active.map(rule => "<li>" + esc(rule) + "</li>").join("")}</ul></details>` : ""}`;
  const content = {
    list: filterListMarkup, editor: filterEditorMarkup, history: filterHistoryMarkup, wanted: filterWantedMarkup,
    base: basePreviewMarkup,
    preview: desk => '<div class="fm-controls fm-preview-actions">' + filterPreviewSummary(desk.preview) +
      filterButton("apply", "Apply and compile", undefined, true) +
      "</div>" + filterPreviewMarkup(desk.preview, desk.metadata, desk.openBands),
  };
  desk.root.dataset.fmView = desk.view;
  desk.root.innerHTML = '<div class="fm-stack">' +
    (desk.view === "list" ? stage + reminder : '<div class="fm-controls">' + filterButton("back", "Back") +
      '</div><h3>' + esc(headings[desk.view]) + "</h3>") +
    (desk.message ? '<p class="' + (desk.failed ? "fm-error" : "fm-notice") + '" role="status">' + esc(desk.message) + "</p>" : "") +
    (desk.busy ? '<p role="status">Working…</p>' : "") + filterDialogMarkup(desk) +
    '<fieldset class="fm-surface"' + (desk.busy || desk.dialog ? " disabled" : "") + ">" +
    content[desk.view](desk) + "</fieldset></div>";
  if (desk.view === "editor") {
    for (const node of desk.root.querySelectorAll("details[data-fm-open]")) {
      if (desk.editorOpen.has(node.dataset.fmOpen)) node.open = true;
    }
  }
  if (priorView !== desk.view && (desk.view !== "list" || desk.dialog)) {
    const scroller = $("desk");
    const card = desk.root.closest(".desk-card");
    scroller.scrollTop += card.getBoundingClientRect().top - scroller.getBoundingClientRect().top - 14;
  }
}

async function filterWork(desk, work) {
  desk.busy = true;
  desk.message = "";
  desk.errors = [];
  desk.failed = false;
  drawFilterDesk(desk);
  try { await work(); }
  catch (error) {
    desk.message = error.message;
    desk.errors = error.fields || [];
    desk.failed = true;
  } finally {
    desk.busy = false;
    drawFilterDesk(desk);
  }
}

function openFilterEditor(desk, profile) {
  return filterWork(desk, async () => {
    const path = profile === null ? "shared" : filterProfilePath(profile);
    const [result, shared] = await Promise.all([filterRequest(path), profile === null ? null : filterRequest("shared")]);
    desk.document = result.document;
    desk.baseFilter = result.baseFilter || "";
    desk.baseDocument = structuredClone(result.document);
    desk.shared = shared?.document;
    desk.profile = profile;
    desk.editorOpen.clear();
    desk.view = "editor";
  });
}

function openFilterWanted(desk, profile) {
  return filterWork(desk, async () => {
    const [result, options] = await Promise.all([filterRequest(filterProfilePath(profile) + "/wanted"), filterRequest("options")]);
    desk.wanted = result.wanted;
    desk.options = options;
    desk.form = {};
    desk.profile = profile;
    desk.view = "wanted";
  });
}

function previewFilterChange(desk, body) {
  return filterWork(desk, async () => {
    desk.previewBody = { ...body, profile: desk.profile };
    desk.preview = await filterRequest("preview", desk.previewBody, "POST");
    desk.previewFrom = desk.view;
    desk.openBands = undefined;
    desk.view = "preview";
  });
}

function filterSavedPin() {
  if (filterDevicePin !== undefined) return filterDevicePin;
  try { return localStorage.getItem(filterPinKey); } catch (_) { return null; }
}

function rememberFilterPin(pin) {
  filterDevicePin = pin;
  try {
    if (pin === null) localStorage.removeItem(filterPinKey);
    else localStorage.setItem(filterPinKey, pin);
  } catch (_) { /* Storage can be disabled. */ }
}

function writeFilterChange(desk, operation, pin = filterSavedPin()) {
  desk.pendingWrite = operation;
  if (pin === null) {
    desk.dialog = "pin";
    drawFilterDesk(desk);
    desk.root.querySelector('input[name="pin"]').focus();
    return;
  }
  desk.dialog = null;
  return filterWork(desk, async () => {
    let result;
    try {
      result = await filterRequest(operation.path, operation.body, operation.method || "POST", pin);
    } catch (error) {
      if (error.status === 401) {
        rememberFilterPin(null);
        desk.dialog = "pin";
        desk.message = "PIN rejected. Enter the current edit PIN.";
        desk.failed = true;
        return;
      }
      throw error;
    }
    rememberFilterPin(pin);
    desk.pendingWrite = null;
    desk.view = "list";
    desk.message = result.inGame || operation.message;
    try { [desk.list] = await Promise.all([filterRequest("profiles"), loadLocalFilters(desk)]); }
    catch (_) { /* The Desk refreshes the list periodically. */ }
    void loadBaseFilters(desk);
  }).then(() => desk.root.querySelector('input[name="pin"]')?.focus());
}

function submitFilterPin(desk) {
  const pin = desk.root.querySelector('input[name="pin"]')?.value;
  if (pin && desk.pendingWrite) writeFilterChange(desk, desk.pendingWrite, pin);
}

function submitFilterName(desk) {
  const values = new FormData(desk.root.querySelector(".fm-name-form"));
  const body = { name: values.get("name") };
  if (desk.dialog === "copy") body.source = desk.dialogValue;
  else { body.preset = values.get("preset"); body.baseFilter = values.get("baseFilter"); }
  return writeFilterChange(desk, { path: "profiles", body, message: "Profile saved. Open it to preview and compile." });
}

function submitFilterRename(desk) {
  const name = new FormData(desk.root.querySelector(".fm-rename-form")).get("name");
  return writeFilterChange(desk, { path: filterProfilePath(desk.dialogValue) + "/rename", body: { newName: name },
    message: "Profile renamed." });
}

function filterDeskDefaults(desk) {
  if (desk.defaults) return desk.defaults;
  if (desk.profile === null) return desk.metadata.defaults;
  const mapping = { ...desk.shared?.mapping };
  delete mapping.keep_search;
  return { overrides: { ...desk.shared, mapping } };
}

function filterGet(document, path) {
  return path.reduce((value, key) => value?.[key], document);
}

function filterDraftParent(desk, path) {
  const defaults = filterDeskDefaults(desk);
  const parentPath = path.slice(0, -1);
  let node = desk.document;
  for (const [index, key] of parentPath.entries()) {
    if (!Object.hasOwn(node, key)) {
      const inherited = filterGet(defaults, parentPath.slice(0, index + 1));
      node[key] = Array.isArray(inherited) ? structuredClone(inherited) : {};
    }
    node = node[key];
  }
  return node;
}

function refreshFilterDefaults(desk) {
  const defaults = filterDeskDefaults(desk);
  const controlValue = path => {
    const value = filterGet(desk.document, path);
    const inherited = filterGet(defaults, path);
    return [value, inherited, JSON.stringify(value) === JSON.stringify(inherited)];
  };
  for (const node of desk.root.querySelectorAll("[data-fm-default]")) {
    const [value, , same] = controlValue(JSON.parse(node.dataset.fmDefault));
    node.hidden = value === undefined || same;
  }
  for (const node of desk.root.querySelectorAll("[data-fm-control]")) {
    const [value, inherited, same] = controlValue(JSON.parse(node.dataset.fmControl));
    node.classList.toggle("fm-inherited", inherited !== undefined && (value === undefined || same));
  }
}

function filterEditorSchema(desk) {
  return desk.metadata.schemas[desk.profile === null ? "shared" : "policy"];
}

function filterDeskInput(desk, event) {
  if (event.target.matches("[data-fm-base]")) { desk.baseFilter = event.target.value; return; }
  if (event.target.matches("[data-fm-base-source]")) {
    desk.baseSource = { ...desk.baseSource, [event.target.dataset.fmBaseSource]: event.target.value };
    return;
  }
  const input = event.target;
  if (input.dataset.fmAddField && event.type === "change" && input.value) {
    const path = [...JSON.parse(input.dataset.fmAddField), input.value];
    return changeFilterField(desk, { dataset: { path: JSON.stringify(path), fmField: "add" } });
  }
  if (input.dataset.fmValue) {
    const path = JSON.parse(input.dataset.fmValue);
    const parent = filterDraftParent(desk, path);
    const key = path.at(-1);
    parent[key] = input.tagName === "SELECT" ? JSON.parse(input.value) ?? undefined :
      input.type === "number" ? (input.value === "" ? undefined : input.valueAsNumber) : input.value;
    if (parent[key] === undefined) delete parent[key];
    refreshFilterDefaults(desk);
  }
  if (input.dataset.fmForm) {
    desk.form[input.dataset.fmForm] = input.value;
    if (input.dataset.fmForm === "class" && event.type === "change") {
      const itemClass = input.value;
      desk.form.base = "";
      return filterWork(desk, async () => {
        desk.options = await filterRequest("options" + (itemClass ? "?class=" + encodeURIComponent(itemClass) : ""));
      });
    }
  }
}

function changeFilterField(desk, button) {
  const path = JSON.parse(button.dataset.path);
  const key = path.at(-1);
  const schema = filterEditorSchema(desk);
  const parent = filterDraftParent(desk, path);
  const spec = filterSchemaAt(schema, path);
  const inherited = filterGet(filterDeskDefaults(desk), path);
  const present = filterGet(desk.document, path);
  switch (button.dataset.fmField) {
    case "add":
      parent[key] = spec.anyOf && desk.context?.milestones && (key === "from" || key === "to") ?
        (key === "to" ? "maps" : desk.context.milestones[0]) :
        filterFieldValue(spec, key === "overrides" ? undefined : inherited);
      break;
    case "reset":
      if (inherited !== undefined && (desk.profile === null || path.some(part => typeof part === "number"))) {
        parent[key] = structuredClone(inherited);
      }
      else {
        delete parent[key];
        // Empty optional objects can violate required fields or a one-of choice.
        for (let depth = path.length - 1; depth > 2; depth--) {
          const parentPath = path.slice(0, depth);
          const name = parentPath.at(-1);
          const object = filterGet(desk.document, parentPath);
          const container = filterGet(desk.document, parentPath.slice(0, -1));
          if (Array.isArray(container) || !object || Array.isArray(object) || Object.keys(object).length) break;
          if (filterSchemaAt(schema, parentPath.slice(0, -1)).required?.includes(name)) break;
          delete container[name];
        }
      }
      break;
    case "remove": parent.splice(key, 1); break;
    case "append": {
      const rows = present || filterFieldValue(spec, inherited);
      rows.push(filterFieldValue(spec.items));
      parent[key] = rows;
      break;
    }
    case "record": {
      const name = window.prompt("Entry name")?.trim();
      const record = present || filterFieldValue(spec, inherited);
      if (name && !Object.hasOwn(record, name)) {
        parent[key] = record;
        Object.defineProperty(record, name, { enumerable: true, configurable: true, writable: true,
          value: filterFieldValue(spec.additionalProperties) });
      }
      break;
    }
  }
  desk.errors = [];
  (desk.render || drawFilterDesk)(desk);
}

function filterDeskClick(desk, event) {
  const button = event.target.closest("button[data-fm-action], button[data-fm-field]");
  if (!button || desk.busy || fixture) return;
  if (button.dataset.fmField) return changeFilterField(desk, button);
  const value = button.dataset.value;
  switch (button.dataset.fmAction) {
    case "new": case "copy": case "delete": case "rename": case "delete-filter": case "base-older":
      desk.dialog = button.dataset.fmAction;
      desk.dialogValue = value;
      drawFilterDesk(desk);
      desk.root.querySelector(".fm-dialog input, .fm-dialog button")?.focus();
      break;
    case "cancel-dialog":
      desk.dialog = null;
      desk.pendingWrite = null;
      desk.message = "";
      drawFilterDesk(desk);
      break;
    case "confirm-delete": {
      const deleteFilter = Boolean(desk.root.querySelector("[data-fm-delete-filter]")?.checked);
      return writeFilterChange(desk, { path: filterProfilePath(desk.dialogValue), method: "DELETE",
        body: { confirm: true, deleteFilter }, message: deleteFilter ? "Profile and filter deleted." : "Profile deleted." });
    }
    case "confirm-delete-filter":
      return writeFilterChange(desk, { path: "filters/" + encodeURIComponent(desk.dialogValue), method: "DELETE",
        body: { confirm: true }, message: "Filter deleted. A backup is kept." });
    case "base-preview": {
      const source = [...desk.root.querySelectorAll("[data-fm-base-source]")].find(node => node.dataset.fmBaseSource === value)?.value;
      return filterWork(desk, async () => {
        desk.basePreview = await filterRequest("base/preview", { base: value, source }, "POST");
        desk.view = "base";
      });
    }
    case "base-apply": {
      const { base, source, token } = desk.basePreview;
      return writeFilterChange(desk, { path: "base/update",
        body: { base, source, token, allowOlder: desk.dialog === "base-older" } });
    }
    case "base-undo": return writeFilterChange(desk, { path: "base/undo", body: { base: value } });
    case "edit": return openFilterEditor(desk, value);
    case "shared": return openFilterEditor(desk, null);
    case "wanted": return openFilterWanted(desk, value);
    case "preview":
      return previewFilterChange(desk, { document: desk.document, baseDocument: desk.baseDocument,
        ...(desk.profile == null ? {} : { baseFilter: desk.baseFilter }) });
    case "history":
      return filterWork(desk, async () => {
        const query = desk.profile === null ? "" : "?profile=" + encodeURIComponent(desk.profile);
        desk.versions = (await filterRequest("history" + query)).versions;
        desk.view = "history";
      });
    case "undo": return previewFilterChange(desk, { mode: "undo" });
    case "restore": return previewFilterChange(desk, { mode: "undo", version: value });
    case "add-wanted": {
      const { base, class: itemClass, note, to } = desk.form;
      const add = { ...(base ? { base } : itemClass ? { class: itemClass } : {}),
        ...(note ? { note } : {}), ...(to ? { to } : {}) };
      return previewFilterChange(desk, { mode: "wanted", add });
    }
    case "remove-wanted":
      return previewFilterChange(desk, { mode: "wanted", remove: Number(value), entry: desk.wanted[value] });
    case "apply": {
      const body = { ...desk.previewBody, token: desk.preview.token };
      const path = body.mode === "wanted" ? filterProfilePath(desk.profile) + "/wanted" :
        body.mode === "undo" ? "undo" : "apply";
      return writeFilterChange(desk, { path, body });
    }
    case "back":
      if (desk.view === "preview" && desk.preview?.token) {
        filterRequest("preview", { token: desk.preview.token }, "DELETE").catch(() => {});
      }
      desk.view = desk.view === "preview" ? desk.previewFrom : desk.view === "history" ? "editor" : "list";
      desk.errors = [];
      desk.message = "";
      drawFilterDesk(desk);
      break;
  }
}
