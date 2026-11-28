const strictnessLabels = { top: "Top tiers", good: "Good rolls", any: "Any tier" };
const guidedHeadings = { slot: "Choose an item slot", defence: "Choose a defence base", goals: "What matters?" };
const combinedSlots = new Set(["All armour pieces", "Ring + Amulet"]);
const keepSlug = (text) => text.toLowerCase().replaceAll(" + ", "-").replaceAll(" ", "-");
const keepEntry = (entry) => Array.isArray(entry) ? entry : [entry];

function freshGuided(item_class = null, defence = null) {
  return { item_class, defence, goals: [], strictness: "good", added: [], removed: [], depths: {} };
}

function keepTile({ id, name }, step, selected) {
  const icon = step === "goals" ? "" : `<img src="/static/icons/keep/${esc(keepSlug(id))}.svg" alt="">`;
  return `<button class="btn keep-tile" data-search-action="guided-choice" data-choice="${esc(id)}"
    aria-pressed="${selected}">${icon}<span>${esc(name)}</span></button>`;
}

function drawGuidedSearch() {
  const { step, guided, guidedOptions, slots } = itemSearch;
  const slot = slots.find(entry => entry.id === guided.item_class);
  const base = slot?.bases.find(entry => entry.id === guided.defence);
  const saved = itemSearch.listing.goals.filter(entry => entry.guided);
  const crumbs = [
    ["slot", slot?.name || "Slot"],
    ...(slot?.bases.length && (base || step !== "slot") ? [["defence", base?.name || "Defence base"]] : []),
    ...(guidedOptions ? [["goals", guided.goals.join(", ") || "Goals"]] : []),
    ...(guided.goals.length || guided.added.length ? [["strictness", strictnessLabels[guided.strictness]]] : []),
  ];
  const choices = { slot: slots, defence: slot?.bases,
    goals: guidedOptions?.goals.map(name => ({ id: name, name })) }[step] || [];
  return `<section id="keep-guided" class="search-guided" aria-labelledby="search-guided-heading">
    ${step === "slot" ? `<div class="keep-saved">
      <h2>My searches</h2>
      ${saved.length ? `<div class="keep-saved-list">${saved.map(entry => `<div class="keep-saved-item">
        <button class="btn" data-search-action="guided-copy-saved" data-choice="${esc(entry.id)}">${esc(entry.name)}</button>
        <button class="btn" data-search-action="guided-edit-saved" data-choice="${esc(entry.id)}"
          aria-label="Edit ${esc(entry.name)}">Edit</button></div>`).join("")}</div>` :
        '<p>Save a search to copy it from here next time.</p>'}
    </div>` : ""}
    ${slot ? `<nav class="keep-crumbs" aria-label="Search choices">${crumbs.map(([key, label]) =>
      `<button class="btn" data-search-action="guided-jump" data-choice="${key}"
        ${key === step ? 'aria-current="step"' : ""}>${esc(label)}</button>`).join("")}</nav>` : ""}
    <div class="keep-workspace ${step === "goals" ? "keep-workspace-split" : ""}">
      <div>
        <h2 id="search-guided-heading">${guidedHeadings[step]}</h2>
        ${step === "goals" ? '<p class="keep-hint">Items must match every selected goal. Tap a selected goal to see its modifiers.</p>' : ""}
        ${step !== "slot" && combinedSlots.has(guided.item_class) ?
          '<p class="keep-hint">Uses the lowest qualifying roll across slots. Slot-only mods, such as movement speed, are omitted.</p>' : ""}
        <div class="keep-tiles keep-tiles-${step}">${choices.map(entry => keepTile(entry, step,
          step === "goals" ? guided.goals.includes(entry.id) : entry.id === (step === "slot" ? guided.item_class : guided.defence))).join("")}</div>
        ${step === "goals" ? drawKeepMods() + '<div id="keep-example-panel"></div>' : '<p id="search-status" class="search-status" role="status"></p>'}
      </div>
      ${step === "goals" ? '<aside class="search-preview keep-preview" id="search-preview"></aside>' : ""}
    </div>
  </section>`;
}

function keepModLabel(id) {
  return itemSearch.guidedOptions?.mods.find(mod => mod.id === id)?.label || id;
}

function keepSelectedMods(guided = itemSearch.guided) {
  return new Set([...guided.goals.flatMap(name => itemSearch.guidedOptions.groups[name].flatMap(keepEntry))
    .filter(id => !guided.removed.includes(id)), ...guided.added]);
}

function drawKeepMods() {
  const { guided, guidedOptions, keepExpanded, keepAdd } = itemSearch;
  const expanded = guided.goals.includes(keepExpanded);
  const chips = (ids) => ids.map(id => `<button class="btn" data-search-action="guided-remove-mod"
    data-choice="${esc(id)}" aria-label="Remove ${esc(keepModLabel(id))}">${esc(keepModLabel(id))} ×</button>`).join("");
  return `
    ${expanded ? `<div class="keep-mods">
      <div class="keep-section-head"><h3>${esc(keepExpanded)}</h3>
        <button class="btn" data-search-action="guided-remove-goal" data-choice="${esc(keepExpanded)}">Remove goal</button></div>
      <div class="keep-chips">${chips(guidedOptions.groups[keepExpanded].flatMap(keepEntry).filter(id => !guided.removed.includes(id)))}</div>
    </div>` : ""}
    ${guided.added.length ? `<div class="keep-chips keep-mods">${chips(guided.added)}</div>` : ""}
    <button class="btn keep-add" data-search-action="guided-add-toggle" aria-expanded="${!!keepAdd}">+ Add a mod</button>
    ${keepAdd ? `<div class="keep-mods">
      ${keepAdd === "all" ? '<label class="keep-filter">Find a modifier<input type="search" id="keep-mod-filter"></label>' : ""}
      <div class="keep-chips" id="keep-mod-candidates"></div>
      ${keepAdd === "curated" ? '<button class="btn keep-add" data-search-action="guided-more">More…</button>' : ""}
      <p id="keep-mod-hint" class="keep-hint" role="status"></p>
    </div>` : ""}`;
}

function keepWithMod(mod) {
  const guided = structuredClone(itemSearch.guided);
  const removed = guided.removed.includes(mod);
  guided.removed = guided.removed.filter(id => id !== mod);
  if (!removed || !keepSelectedMods(guided).has(mod)) guided.added.push(mod);
  return guided;
}

async function loadKeepCandidates() {
  const container = $("keep-mod-candidates");
  if (!container) return;
  const { keepAdd, guidedOptions } = itemSearch;
  const selected = keepSelectedMods();
  const filter = ($("keep-mod-filter")?.value || "").trim().toLowerCase();
  const available = guidedOptions.mods.filter(mod => !selected.has(mod.id) &&
    (keepAdd === "all" ? mod.label.toLowerCase().includes(filter) : mod.curated));
  const pageSize = keepAdd === "all" ? 12 : 8;
  const page = itemSearch.keepModPage || 0;
  const shown = available.slice(page * pageSize, (page + 1) * pageSize);
  const revision = ++itemSearch.keepCandidateRevision;
  const hint = $("keep-mod-hint");
  const render = (lengths) => {
    container.innerHTML = shown.map(({ id, label }, index) => {
      const fits = lengths?.[index]?.fits;
      return `<button class="btn" data-search-action="guided-add-mod" data-choice="${esc(id)}"
        ${fits ? "" : "disabled"}>${esc(label)}${lengths && !fits ? " · Too long" : ""}</button>`;
    }).join("") + (page ? '<button class="btn" data-search-action="guided-page" data-choice="-1">Previous</button>' : "") +
      ((page + 1) * pageSize < available.length && keepAdd === "all" ?
        '<button class="btn" data-search-action="guided-page" data-choice="1">Next</button>' : "");
  };
  render(null);
  hint.textContent = shown.length ? "Checking character space…" : "No matching modifiers.";
  if (!shown.length) return;
  try {
    const { candidates } = await searchRequest("/preview", { candidates: shown.map(mod => keepWithMod(mod.id)) });
    if (revision !== itemSearch.keepCandidateRevision || container !== $("keep-mod-candidates")) return;
    render(candidates);
    hint.textContent = candidates.some(entry => !entry.fits) ? "Remove a modifier or adjust its tier to free space." : "";
  } catch (error) {
    if (revision === itemSearch.keepCandidateRevision) hint.textContent = error.message;
  }
}

async function loadGuidedGoals() {
  const { guided } = itemSearch;
  const revision = ++itemSearch.revision;
  const query = new URLSearchParams({ guided: 1, item_class: guided.item_class });
  if (guided.defence) query.set("defence", guided.defence);
  try {
    const options = await searchRequest("/options?" + query);
    if (revision !== itemSearch.revision) return;
    itemSearch.guidedOptions = options;
    guided.goals = guided.goals.filter(goal => options.goals.includes(goal));
    itemSearch.step = "goals";
    redrawKeep();
  } catch (error) {
    if (revision === itemSearch.revision) searchStatus(error.message, true);
  }
}

function redrawKeep(recompile = true) {
  const scroll = $("keep-guided")?.scrollTop || 0;
  const filter = $("keep-mod-filter")?.value || "";
  if (recompile) itemSearch.preview = null;
  if (recompile) itemSearch.keepModPage = 0;
  drawSearches();
  $("keep-guided").scrollTop = scroll;
  if ($("keep-mod-filter")) $("keep-mod-filter").value = filter;
  if (recompile && itemSearch.step === "goals" && (itemSearch.guided.goals.length || itemSearch.guided.added.length)) {
    refreshSearchPreview();
  } else if (recompile) ++itemSearch.revision;
  loadKeepCandidates();
}

async function guidedAction(action, choice) {
  const { step, guided, slots } = itemSearch;
  if (action === "guided-copy-saved" || action === "guided-edit-saved") {
    const saved = itemSearch.listing.goals.find(entry => entry.id === choice);
    if (action === "guided-copy-saved") {
      itemSearch.busy = true;
      try {
        const result = await searchRequest("/copy", { goal: choice });
        updateLastSearchSent(result.lastSent);
        searchStatus(`Sent ${saved.name} to PC.`);
      } catch (error) {
        searchStatus(error.message, true);
      } finally {
        itemSearch.busy = false;
      }
      return;
    }
    itemSearch.guided = structuredClone(saved.guided);
    itemSearch.keepSaved = saved.id;
    itemSearch.keepName = saved.name;
    itemSearch.keepSaving = false;
    itemSearch.keepExpanded = null;
    itemSearch.keepAdd = null;
    itemSearch.preview = null;
    return loadGuidedGoals();
  }
  if (action === "guided-save-toggle") {
    itemSearch.keepSaving = !itemSearch.keepSaving;
    drawSearchPreview();
    $("keep-preset-name")?.focus();
    return;
  }
  if (action === "guided-save") {
    itemSearch.busy = true;
    try {
      itemSearch.listing = await searchRequest("/save", {
        guided, goal: itemSearch.keepSaved || undefined, name: itemSearch.keepName,
      });
      itemSearch.keepSaved = itemSearch.listing.selected;
      itemSearch.keepSaving = false;
      itemSearch.busy = false;
      drawSearchPreview();
      searchStatus("Preset saved.");
    } catch (error) {
      searchStatus(error.message, true);
    } finally {
      itemSearch.busy = false;
    }
    return;
  }
  if (action === "guided-jump") {
    if (choice === "strictness") {
      const control = $("keep-strictness")?.querySelector('[aria-pressed="true"]');
      control?.focus();
      control?.scrollIntoView({ block: "nearest" });
      return;
    }
    itemSearch.step = choice;
    itemSearch.keepAdd = null;
    return redrawKeep();
  }
  if (action === "guided-strictness") {
    guided.strictness = choice;
    return redrawKeep();
  }
  if (action === "guided-tier") {
    const [direction, key] = JSON.parse(choice);
    const row = itemSearch.preview.requirements.find(entry => entry.key === key);
    guided.depths[key] = Math.min(row.maxDepth, row.depth ?? row.maxDepth) + direction;
    return redrawKeep();
  }
  if (action === "guided-add-toggle" || action === "guided-more" || action === "guided-page") {
    if (action === "guided-page") itemSearch.keepModPage += Number(choice);
    else {
      itemSearch.keepModPage = 0;
      itemSearch.keepAdd = action === "guided-more" ? "all" : itemSearch.keepAdd ? null : "curated";
    }
    redrawKeep(false);
    if (action === "guided-more") $("keep-mod-filter")?.focus();
    return;
  }
  if (action === "guided-add-mod") {
    itemSearch.guided = keepWithMod(choice);
    return redrawKeep();
  }
  if (action === "guided-remove-mod") {
    guided.added = guided.added.filter(id => id !== choice);
    guided.removed = [...new Set([...guided.removed, choice])];
    return redrawKeep();
  }
  if (action === "guided-remove-goal") {
    guided.goals = guided.goals.filter(name => name !== choice);
    itemSearch.keepExpanded = null;
    return redrawKeep();
  }
  if (step === "slot" || step === "defence") {
    const slot = step === "slot" ? choice : guided.item_class;
    const defence = step === "defence" ? choice : slot === guided.item_class ? guided.defence : null;
    if (slot !== guided.item_class || defence !== guided.defence) {
      itemSearch.guided = freshGuided(slot, defence);
      Object.assign(itemSearch, { guidedOptions: null, keepSaved: null, keepName: "", keepSaving: false,
        keepExpanded: null, keepAdd: null, preview: null });
    }
    if (step === "slot" && slots.find(entry => entry.id === slot).bases.length) {
      itemSearch.step = "defence";
      return redrawKeep();
    }
    return loadGuidedGoals();
  }
  if (guided.goals.includes(choice)) {
    itemSearch.keepExpanded = itemSearch.keepExpanded === choice ? null : choice;
    return redrawKeep(false);
  }
  guided.goals.push(choice);
  const restored = new Set(itemSearch.guidedOptions.groups[choice].flatMap(keepEntry));
  guided.removed = guided.removed.filter(id => !restored.has(id));
  return redrawKeep();
}

function keepThreshold(row) {
  const minima = row.mods.map(mod => mod.tiers[0].rolls.map((_, i) =>
    Math.min(...mod.tiers.map(tier => Number(tier.rolls[i][0])))));
  const words = row.mods.map(mod => mod.label);
  const known = {
    "+# to maximum Life": "Life", "+# to maximum Mana": "Mana",
    "#% increased Movement Speed": "Movement speed",
  };
  const res = words.map(word => /^\+#% to (.+) Resistance$/.exec(word)?.[1]);
  if (res.every(Boolean) && minima.every(([value]) => value === minima[0][0])) {
    const label = new Intl.ListFormat("en", { type: "disjunction" }).format(res);
    return [`${label} resistance`, `≥ ${minima[0][0]}%`];
  }
  if (words.length === 1 && minima[0].length === 1) {
    const label = known[words[0]] || words[0].replace(/^[+#%]+(?: to | increased | )?/, "");
    return [label, `≥ ${minima[0][0]}${words[0].includes("#%") ? "%" : ""}`];
  }
  return [words.map((word, index) => {
    let value = 0;
    return word.replaceAll("#", () => `≥${minima[index][value++]}`);
  }).join(" or "), ""];
}

function evaluateKeepRegex(regex, lines) {
  const blocks = [...regex.matchAll(/"([^"]+)"/g)].map(([, block]) => {
    const exclusion = block.startsWith("!");
    const pattern = new RegExp(exclusion ? block.slice(1) : block, "i");
    const hits = lines.flatMap((line, index) => pattern.test(line) ? [index] : []);
    return { pass: exclusion ? !hits.length : !!hits.length, exclusion, hits };
  });
  return { matches: !!blocks.length && blocks.every(block => block.pass), blocks };
}

function buildKeepExampleCards(regex, example) {
  const lines = [...example.scope, ...example.mods];
  const match = evaluateKeepRegex(regex, lines);
  if (!match.matches) return [];
  for (let i = lines.length - 1; i >= example.scope.length; i--) {
    for (const alternative of example.alternatives?.[i - example.scope.length] || []) {
      const lower = lines.map((line, index) => index === i ? alternative : line);
      const evaluation = evaluateKeepRegex(regex, lower);
      if (!evaluation.matches) return [
        { lines, evaluation: match, changed: -1 },
        { lines: lower, evaluation, changed: i },
      ];
    }
    const missing = lines.map((line, index) => index === i ? "" : line);
    const without = evaluateKeepRegex(regex, missing);
    if (!without.matches) return [
      { lines, evaluation: match, changed: -1 },
      { lines: missing, evaluation: without, changed: i, missing: lines[i] },
    ];
  }
  return [];
}

function drawKeepExamples(result) {
  const item = result?.examples?.[0];
  if (!item || !result.regex) return "";
  const cards = buildKeepExampleCards(result.regex, item);
  if (!cards.length) return "";
  return `<div class="keep-examples" aria-label="Example items">${cards.map(({ lines, evaluation, changed, missing }) => {
    const hits = new Set(evaluation.blocks.filter(block => !block.exclusion && block.pass).flatMap(block => block.hits));
    return `<article class="keep-example">
      <h3>${evaluation.matches ? "Matches" : "Near miss"}</h3><strong>${esc(item.name)}</strong>
      <ul>${lines.map((line, index) => `<li class="${index === changed ? "bad" : hits.has(index) ? "keep-match" : ""}">
        ${esc(line || `Missing ${missing}`)}</li>`).join("")}</ul></article>`;
  }).join("")}</div>`;
}

function drawKeepPreview(panel) {
  const { preview: result, guided, keepSaving, keepSaved, keepName } = itemSearch;
  const slot = itemSearch.slots.find(entry => entry.id === guided.item_class);
  const base = slot?.bases.find(entry => entry.id === guided.defence);
  const title = [slot?.name, base?.name].filter(Boolean).join(" · ");
  const regexOpen = panel.querySelector("details")?.open;
  const size = result?.length || 0;
  const limit = result?.limit || 250;
  const rows = (result?.requirements || []).map(row => {
    const [label, value] = keepThreshold(row);
    const depth = Math.min(row.depth ?? row.maxDepth, row.maxDepth);
    const step = (amount, symbol, labelText, disabled) => `<button class="btn" data-search-action="guided-tier"
      data-choice="${esc(JSON.stringify([amount, row.key]))}" aria-label="${labelText} ${esc(label)}" ${disabled ? "disabled" : ""}>${symbol}</button>`;
    return `<li class="keep-threshold"><span>${esc(label)}</span><strong>${esc(value)}</strong>
      <div>${step(1, "−", "Lower minimum for", depth >= row.maxDepth)}${step(-1, "+", "Raise minimum for", depth <= 1)}</div></li>`;
  }).join("");
  panel.innerHTML = `<h2>${esc(title || "Stash search")}</h2>
    ${guided.goals.length || guided.added.length ? `
      <div class="search-toggle keep-strictness" id="keep-strictness" aria-label="Starting tiers" role="group">
        ${Object.entries(strictnessLabels).map(([key, label]) => `<button data-search-action="guided-strictness"
          data-choice="${key}" aria-pressed="${guided.strictness === key}">${label}</button>`).join("")}
      </div>
      ${rows ? `<ul class="keep-thresholds">${rows}</ul>` : `<p class="keep-hint">${result ? "Choose modifiers to build a search." : "Building search…"}</p>`}
      <div class="keep-budget ${size > limit ? "bad" : ""}"><span>Character budget</span><strong>${size} / ${limit}</strong>
        <progress aria-label="Character budget" value="${Math.min(size, limit)}" max="${limit}"></progress></div>
      ${size > limit ? '<p class="keep-hint bad">Remove a modifier or adjust its tier to fit.</p>' : ""}
      ${result?.notes?.length ? `<ul class="search-notes">${result.notes.map(note => `<li>${esc(note)}</li>`).join("")}</ul>` : ""}
      <div class="search-preview-actions">
        <button class="btn search-primary" data-search-action="copy" ${result?.regex && !itemSearch.busy ? "" : "disabled"}>Copy to PC</button>
        <button class="btn" data-search-action="guided-save-toggle" ${result?.regex ? "" : "disabled"}>${keepSaved ? "Update preset" : "Save preset"}</button>
        <button class="btn" data-search-action="edit-guided" ${result?.regex ? "" : "disabled"}>Edit in Advanced</button>
      </div>
      ${keepSaving ? `<div class="keep-save"><label for="keep-preset-name">Preset name</label>
        <input id="keep-preset-name" maxlength="60" value="${esc(keepName || "")}" placeholder="${esc(title)}">
        <button class="btn" data-search-action="guided-save">Save</button></div>` : ""}
      ${result?.regex ? `<details class="search-code" ${regexOpen ? "open" : ""}><summary>Stash regex</summary><code>${esc(result.regex)}</code></details>` : ""}` : '<p class="keep-hint">Choose a goal or add a modifier to build a stash search.</p>'}
    <p id="search-last-sent" class="search-last-sent" role="status" hidden></p>
    <p id="search-status" class="search-status" role="status"></p>`;
  $("keep-example-panel").innerHTML = drawKeepExamples(result);
  updateLastSearchSent(itemSearch.lastSent);
}
