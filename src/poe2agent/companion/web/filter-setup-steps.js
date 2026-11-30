"use strict";

const setupSteps = {
  campaign: [
    ["Build", "Start with your equipped weapon classes, or choose the classes you want to see."],
    ["Weapons and off-hand", "Matching weapons and off-hands stand out while you level."],
    ["Defence by act", "Show armour bases that match the defences you plan to use."],
    ["Other Rare items", "Early Rares can fill empty slots. Lower their visibility once you have suitable gear."],
    ["Crafting and salvage", "Quality and sockets turn into useful crafting materials at the Salvage Bench."],
    ["Currency", "A worth ladder makes valuable drops easier to spot while you level."],
    ["Wanted items", "Give a specific drop extra emphasis. Leave this empty if you are happy with the gear rules."],
  ],
  mapping: [
    ["Waystones", "Keep Waystones near the tier you are running, or pick a fixed minimum tier."],
    ["Tablet rarities", "Keep the tablet rarities you use for your Atlas."],
    ["Currency and fragments", "The shipped worth floors rise with Waystone Tier. Check the example prices before tightening them."],
    ["Uniques and chance bases", "Uniques stay visible. Valuable candidates for an Orb of Chance get more emphasis."],
    ["Crafting and reroll bases", "Start with Item Level 82 crafting bases and Boots that can roll the Movement Speed you want."],
    ["Breach jewellery and modifiers", "Keep useful Breach Ring bases and choose modifier groups for your builds."],
    ["Jewels and unidentified gear", "The default tiers make Rare Jewels and unidentified Tier 5 gear worth a detour."],
    ["Relics", "Keep the rarities you would use in the Trial of the Sekhemas."],
    ["Mapping keep search", "Choose what to keep in the stash. Exact floors use additional searches if needed."],
  ],
};
const setupOffhands = { Foci: "Focus", Shields: "Shield", Bucklers: "Buckler", Quivers: "Quiver" };
const setupGroups = ["caster", "attack", "minion", "defence"];

function setupField(editor, path, label, spec) {
  const context = editor.context;
  if (label) context.labels[path.join(".")] = label;
  const value = filterGet(editor.document, path);
  const inherited = filterGet(editor.defaults, path);
  return filterFields(spec || filterSchemaAt(filterEditorSchema(editor), path),
    value, path, context, inherited);
}

function setupCheckField(editor, path, label, values, labels) {
  const current = filterGet(editor.document, path) ?? filterGet(editor.defaults, path) ?? [];
  return '<div class="fm-choice-group" role="group" aria-label="' + esc(label) + '"><h4>' + esc(label) +
    "</h4>" + filterChecklist(values, current, path, labels) + filterFieldErrors(path, editor.context) + "</div>";
}

function setupChoice(wizard, key, label, choices, value, type = "choice") {
  // Keep wizard-only choices out of the policy document.
  const spec = type === "choice" ? { enum: Object.keys(choices) } : { type: "string" };
  const context = { choiceLabels: choices, signal: wizard.metadata.signal };
  return '<label data-setup-choice="' + key + '">' + esc(label) +
    filterInput(spec, value, [key], context, label) + "</label>";
}

function setupPriceMarkup(info) {
  if (!info.prices.length) return '<p class="fm-help">No exchange prices cached yet.</p>';
  const today = new Date().toDateString();
  const fresh = info.prices.every(price => price.observed && new Date(price.observed).toDateString() === today);
  return '<div class="fm-price-examples"><h4>' + (fresh ? "Today's exchange prices" : "Recent exchange prices") +
    (info.league ? " · " + esc(info.league) : "") +
    '</h4><dl>' + info.prices.map(price => "<div><dt>" + esc(price.name) + "</dt><dd>" +
      esc(price.value.toLocaleString(undefined, { maximumFractionDigits: 3 })) + " Exalted Orbs" +
      (price.observed ? " · " + esc(new Date(price.observed).toLocaleDateString()) : "") +
      "</dd></div>").join("") + "</dl></div>";
}

function setupCampaignMarkup(wizard, editor) {
  const { draft, info } = wizard;
  const campaign = editor.document.campaign;
  const field = (path, label, spec) => setupField(editor, ["campaign", ...path], label, spec);
  switch (draft.step) {
    case 0: {
      const choices = { new: "Create a new loot profile" };
      if (draft.profile) choices.active = "Update " + draft.profile;
      const build = { manual: "Pick weapon classes manually" };
      if (draft.build?.weapons.length) build.loaded = "Use the loaded build";
      const unresolved = draft.build?.unresolvedWeapons || [];
      return setupChoice(wizard, "target", "Loot profile", choices, draft.target) +
        (draft.target === "new" ? setupChoice(wizard, "newName", "Profile name", null, draft.newName, "text") +
          (editor.context.errors.some(issue => issue.path[0] === "newName") ?
            '<div role="alert" data-setup-name-errors>' + filterFieldErrors(["newName"], editor.context) + "</div>" : "") : "") +
        setupChoice(wizard, "baseFilter", "Base filter",
          { "": "None", ...wizard.info.baseFilters }, draft.baseFilter || "") +
        (unresolved.length ? '<p class="fm-help">Could not identify these weapon bases: ' +
          esc(unresolved.join(", ")) + ". Check the weapon classes below.</p>" : "") +
        setupChoice(wizard, "buildMode", "Gear defaults", build, draft.buildMode) +
        (draft.buildMode === "loaded" ? "<p>" + esc([...draft.build.weapons, ...draft.build.offhand.map(name => setupOffhands[name] || name)].join(", ") ||
          "Defences from equipped armour") + "</p>" :
          setupCheckField(editor, ["campaign", "weapons"], "Weapon classes", info.weapons));
    }
    case 1:
      return setupCheckField(editor, ["campaign", "weapons"], "Weapon classes", info.weapons) +
        setupCheckField(editor, ["campaign", "offhand"], "Off-hand classes", Object.keys(setupOffhands), setupOffhands);
    case 2: {
      const mixes = filterSchemaAt(filterEditorSchema(editor), ["campaign", "defence", 0, "allow", 0]).enum;
      const labels = Object.fromEntries(mixes.map(value =>
        [value, value.split("/").map(part => filterDefenceLabels[part].replace(/^Base /, "")).join(" / ") +
          (draft.build?.defences.includes(value) ? " (from build)" : "")]));
      return campaign.defence.map((_, index) => {
        const id = String(index);
        const issue = editor.context.errors.some(error => error.path[1] === "defence" && error.path[2] === index);
        const open = issue || (wizard.openSetupGroups ? wizard.openSetupGroups.has(id) : index === 0);
        return '<details class="fm-group" data-setup-group="' + id + '"' + (open ? " open" : "") +
          '><summary>' + esc(setupActLabel(info.acts[index])) + '</summary><div class="fm-section-body">' +
          setupCheckField(editor, ["campaign", "defence", index, "allow"], "Show armour bases with", mixes, labels) +
          "</div></details>";
      }).join("") + filterFieldErrors(["campaign", "defence"], editor.context);
    }
    case 3: {
      const choices = { start: "From the start", maps: "After the campaign" };
      info.acts.slice(1).forEach((act, index) => { choices[setupActStart(act)] = "After " + setupActLabel(info.acts[index]); });
      const after = campaign.rares?.before_action ? String(campaign.rares.from) :
        campaign.rares?.action === "show" ? "maps" : "start";
      return setupChoice(wizard, "rareAt", "Lower visibility", choices, Object.hasOwn(choices, after) ? after : "start") +
        (after === "maps" ? "" : field(["rares", "action"], "Visibility afterward", { enum: ["minimal", "hide"] })) +
        filterFieldErrors(["campaign", "rares"], editor.context);
    }
    case 4:
      return field(["crafting", "action"], "Quality and sockets for salvage") +
        '<p class="fm-help">Whetstones, Scraps, Exalted Orbs and Vaal Orbs remain visible by default.</p>' +
        setupField(editor, ["overrides", "campaign", "currency", "always_show", "bases"], "Other crafting currency to always show");
    case 5:
      return '<div data-setup-prices>' + setupPriceMarkup(info) + "</div>" +
        setupField(editor, ["overrides", "campaign", "currency", "hide_below"], "Hide drops worth less than") +
        setupField(editor, ["overrides", "campaign", "currency", "ladder"], "Currency worth ladder");
    case 6:
      return setupField(editor, ["wanted"]);
  }
  return "";
}

function setupWaystoneExample(wizard, floor) {
  if (floor?.relative_to_current == null) return "";
  const max = filterSchemaAt(wizard.metadata.schemas.shared, ["mapping", "waystones", "min_tier"]).maximum;
  const minimum = Math.max(1, Math.min(max, 10 + floor.relative_to_current));
  return "At Waystone Tier 10, show Tier " + minimum + " and higher.";
}

function setupWaystones(wizard, editor, profile = false) {
  const path = profile ? ["overrides", "mapping", "waystones"] : ["mapping", "waystones"];
  const floor = filterGet(editor.document, path);
  const choices = { relative_to_current: "Relative to current tier", min_tier: "Fixed minimum tier" };
  if (profile) choices.inherit = "Use shared settings";
  const mode = floor?.min_tier !== undefined ? "min_tier" : floor ? "relative_to_current" : "inherit";
  return setupChoice(wizard, profile ? "profileWaystoneMode" : "waystoneMode", "Waystone floor", choices, mode) +
    (mode === "inherit" ? "" : setupField(editor, [...path, mode], mode === "min_tier" ? "Minimum Waystone Tier" :
      "Tiers above or below the current tier")) + (mode === "relative_to_current" ?
      '<p class="fm-help" data-setup-waystone-example>' + esc(setupWaystoneExample(wizard, floor)) + "</p>" : "") +
    filterFieldErrors(path, editor.context);
}

function setupMappingOverrideNote(info, key) {
  const mapping = info.policy?.overrides?.mapping;
  if (!mapping?.[key] && !mapping?.bands?.some(band => band.overrides?.[key])) return "";
  return '<div><p class="fm-help">The active profile has a ' + (key === "waystones" ? "Waystone" : "Tablet") +
    ' override, so its filter can differ from the stash search.</p>' +
    '<a class="fm-profile-editor-link" href="#desk-filters" data-setup-profile-editor="' +
    esc(info.profile) + '">Open profile editor to remove it</a></div>';
}

function setupMappingDefaults(wizard, document) {
  const defaults = wizard.metadata.defaults;
  const floor = { value: 0, unit: "exalted" };
  const currency = wizard.info.shared.campaign.currency;
  const fallback = { ...currency, ...document.mapping.currency };
  const fragments = { hide_below: floor, ...document.mapping.fragments };
  return { ...defaults, mapping: {
    ...defaults.mapping, currency, fragments: { hide_below: floor },
    bands: (document.mapping.bands || []).map(band => ({
      ...band, overrides: { currency: fallback, fragments },
    })),
  } };
}

function setupMappingBandCurrency(wizard, editor) {
  const bandSchema = filterSchemaAt(filterEditorSchema(editor), ["mapping", "bands", 0, "from"]);
  const max = bandSchema.maximum;
  function range(start, end) { return start === end ? String(start) : start + "–" + end; }
  function group(id, label, path, first) {
    const error = editor.context.errors.some(issue => path.every((key, index) => issue.path[index] === key) &&
      (id !== "other" || issue.path[1] !== "bands"));
    return '<details class="fm-group" data-setup-group="' + id + '"' +
      (error || (wizard.openSetupGroups ? wizard.openSetupGroups.has(id) : first) ? " open" : "") +
      '><summary>' + esc(label) + '</summary><div class="fm-section-body">' +
      setupField(editor, [...path, "currency", "hide_below"], "Currency hide floor") +
      setupField(editor, [...path, "currency", "ladder"], "Currency worth ladder") +
      setupField(editor, [...path, "fragments", "hide_below"], "Fragment hide floor") + "</div></details>";
  }
  const bands = editor.document.mapping.bands || [];
  const gaps = [];
  let next = 1;
  for (const band of bands) {
    if (band.from > next) gaps.push(range(next, band.from - 1));
    next = band.to ?? max + 1;
  }
  if (next <= max) gaps.push(range(next, max));
  return (gaps.length ? group("other", "Waystone Tiers " + gaps.join(", "), ["mapping"], true) : "") +
    bands.map((band, index) => group(String(index),
      "Waystone Tiers " + range(band.from, (band.to ?? max + 1) - 1),
      ["mapping", "bands", index, "overrides"], index === 0 && gaps.length === 0)).join("");
}

function setupKeepMarkup(wizard, editor) {
  const keep = editor.document.mapping.keep_search;
  const groups = new Map();
  for (const entry of wizard.info.keep) {
    if (!groups.has(entry.group)) groups.set(entry.group, []);
    groups.get(entry.group).push(entry);
  }
  const spec = filterSchemaAt(filterEditorSchema(editor), ["mapping", "keep_search", "floors", "entry"]);
  return setupField(editor, ["mapping", "keep_search", "exact_floors"], "Keep floors exact") +
    '<div data-setup-search aria-live="polite">' + setupSearchMarkup(wizard) + "</div>" +
    [...groups].map(([label, rows]) => '<details class="fm-group"' + (label === "Waystones" ? " open" : "") +
      "><summary>" + esc(label) + '</summary><div class="fm-section-body">' +
      rows.map(entry => {
        const entries = ["mapping", "keep_search", "entries", entry.id];
        const floors = ["mapping", "keep_search", "floors", entry.id];
        return '<div class="fm-keep-row"><label>' + esc(entry.name) +
          filterInput({ type: "boolean" }, keep.entries?.[entry.id] ?? entry.enabled, entries, editor.context, entry.name) +
          "</label>" + (entry.minimum == null ? "" : "<label>Minimum (%)" +
          filterInput(spec, keep.floors?.[entry.id] ?? entry.minimum, floors, editor.context, entry.name + " minimum") +
          "</label>" + filterFieldErrors(floors, editor.context)) + filterFieldErrors(entries, editor.context) + "</div>";
      }).join("") + "</div></details>").join("");
}

function setupKeepConditions(conditions) {
  const waystones = [];
  const tablets = new Set();
  for (const { label, minimum } of conditions) {
    if (minimum == null) tablets.add(label.toLowerCase());
    else waystones.push("at least " + minimum + "% " + label);
  }
  const list = new Intl.ListFormat(undefined, { type: "disjunction" });
  const clauses = [];
  if (waystones.length) clauses.push("Waystones with " + list.format(waystones));
  if (tablets.size) {
    const names = [...tablets];
    clauses.push("Tablets with " + list.format(names.slice(0, 2)) +
      (names.length > 2 ? " or " + (names.length - 2) + " other selected rewards" : ""));
  }
  return "Matches " + clauses.join(", and ") + ".";
}

function setupKeepReview(wizard) {
  const { draft, info, preview } = wizard;
  const before = draft.baseShared.mapping.keep_search || {};
  const after = draft.document.mapping.keep_search;
  const changes = [];
  for (const entry of info.keep) {
    const enabled = after.entries?.[entry.id] ?? entry.enabled;
    if (enabled !== (before.entries?.[entry.id] ?? entry.enabled)) {
      changes.push(entry.name + " switched " + (enabled ? "on" : "off"));
    }
    const floor = after.floors?.[entry.id] ?? entry.minimum;
    const savedFloor = before.floors?.[entry.id] ?? entry.minimum;
    if (floor !== savedFloor) changes.push(entry.name + " floor changed from " + savedFloor + "% to " + floor + "%");
  }
  if (Boolean(before.exact_floors) !== Boolean(after.exact_floors)) {
    changes.push("Exact floors switched " + (after.exact_floors ? "on" : "off"));
  }
  const cards = (preview.keepSearch || wizard.search)?.cards;
  const count = cards ? "<p>" + cards.length + (cards.length === 1 ? " search card" : " search cards") +
    (cards.length ? " · " + cards.map(card => card.length + " characters").join(", ") : "") + "</p>" : "";
  return '<section class="fm-field-group"><h4>Stash search changes</h4>' +
    (changes.length ? "<ul>" + changes.map(change => "<li>" + esc(change) + "</li>").join("") + "</ul>" :
      "<p>No changes to keep conditions.</p>") + count + "</section>";
}

function setupSearchMarkup(wizard) {
  const saved = Boolean(wizard.draft.baseShared.mapping.keep_search?.exact_floors);
  const exact = Boolean(wizard.draft.document.mapping.keep_search.exact_floors);
  const pending = saved === exact ? "" :
    '<p class="fm-notice">Pending change. Exact floors will switch ' + (exact ? "on" : "off") + " when applied.</p>";
  if (wizard.searchError) return pending + '<p class="fm-error">' + esc(wizard.searchError) + "</p>";
  if (!wizard.search) return pending + "<p>Calculating stash search…</p>";
  if (!wizard.search.cards.length) return pending + "<p>Choose an entry to make a stash search.</p>";
  const names = Object.fromEntries(wizard.info.keep.map(entry => [entry.id, entry.name]));
  return pending + "<h4>Stash search</h4><p>" + esc(setupKeepConditions(wizard.search.conditions)) + "</p>" +
    wizard.search.cards.map((card, index) => '<div class="fm-search-result"><p>' +
    (wizard.search.cards.length > 1 ? "Search " + (index + 1) + " · " : "") +
    card.length + " / " + card.limit + " characters</p><code>" + esc(card.regex) + "</code></div>").join("") +
    wizard.search.roundedFloors.map(row => "<p>" + esc(names[row.id]) +
      " uses " + row.used + "% instead of " + row.requested + "%.</p>").join("");
}

function setupModifierGroup(wizard, group) {
  const catalogue = wizard.metadata.defaults.jewellery.wanted_mods;
  const saved = wizard.draft.baseShared.jewellery.wanted_mods;
  const byModifier = new Map();
  for (const mod of [...catalogue, ...saved]) {
    if (mod.archetype === group) byModifier.set(JSON.stringify([mod.class, mod.text, mod.source]), mod);
  }
  return [...byModifier.values()];
}

function setupProfileMappingMarkup(wizard, key, rarities) {
  if (!setupProfileOverrides(wizard.draft)) return setupMappingOverrideNote(wizard.info, key);
  const editor = wizard.profileEditor;
  const path = ["overrides", "mapping", "tablets"];
  const tablets = filterGet(editor.document, path);
  const body = key === "waystones" ? setupWaystones(wizard, editor, true) :
    setupChoice(wizard, "profileTabletMode", "Tablet rarities",
      { inherit: "Use shared settings", custom: "Choose rarities" }, tablets ? "custom" : "inherit") +
    (tablets ? setupCheckField(editor, [...path, "rarities"], "Keep these rarities for this profile", rarities) : "");
  return '<section class="fm-field-group" data-setup-profile-override><h4>' +
    esc(wizard.draft.profile) + " override</h4>" + body + "</section>";
}

function setupMappingMarkup(wizard, editor) {
  const { draft } = wizard;
  const path = ["mapping"];
  const fields = (...paths) => paths.map(parts => setupField(editor, parts)).join("");
  switch (draft.step) {
    case 0:
      return (draft.profile ? setupChoice(wizard, "baseFilter", "Base filter",
        { "": "None", ...wizard.info.baseFilters }, draft.baseFilter || "") : "") +
        setupWaystones(wizard, editor) + setupProfileMappingMarkup(wizard, "waystones");
    case 1: {
      const tabletPath = [...path, "tablets", "rarities"];
      const rarities = filterSchemaAt(filterEditorSchema(editor), [...tabletPath, 0]).enum;
      return setupCheckField(editor, tabletPath, "Keep these tablet rarities", rarities) +
        setupProfileMappingMarkup(wizard, "tablets", rarities);
    }
    case 2: return '<div data-setup-prices>' + setupPriceMarkup(wizard.info) + "</div>" +
      setupMappingBandCurrency(wizard, editor);
    case 3: return fields(["mapping", "uniques", "detour_at"], ["chance_bases", "on_the_way_at"],
      ["chance_bases", "detour_at"], ["chance_bases", "always_include"]);
    case 4:
      return setupField(editor, ["crafting_bases", "min_item_level"], "Crafting base Item Level") +
        fields(["crafting_bases", "add"], ["crafting_bases", "remove"]) +
        (editor.document.reroll_bases || []).map((row, i) => row.class === "Boots" ?
          row.bands.map((band, j) => '<section class="fm-field-group"><h4>Reroll Boots · ' +
            esc(band.from ? filterMilestoneLabel(band.from) + "+" : "Early maps") + "</h4>" +
            fields(["reroll_bases", i, "bands", j, "min_item_level"],
              ["reroll_bases", i, "bands", j, "level"], ["reroll_bases", i, "bands", j, "rare_level"]) +
            "</section>").join("") : "").join("");
    case 5: {
      const mods = editor.document.jewellery.wanted_mods;
      const groups = setupGroups.filter(group => mods.some(mod => mod.archetype === group));
      const list = setupGroups.map(group => '<details class="fm-group"><summary>' + esc(filterLabel(group)) +
        "</summary><ul>" + setupModifierGroup(wizard, group).map(mod =>
          "<li>" + esc(mod.class + " · " + mod.text) + "</li>").join("") + "</ul></details>").join("");
      return fields(["jewellery", "bases"]) + '<div role="group" aria-label="Wanted modifier groups">' +
        '<h4>Wanted modifier groups</h4>' +
        filterChecklist(setupGroups, groups, ["modifierGroups"], Object.fromEntries(setupGroups.map(g => [g, filterLabel(g)]))) +
        "</div>" + list;
    }
    case 6:
      return fields(["jewels", "levels"], ["unidentified", "rules"]);
    case 7: {
      const path = ["relics", "rarities"];
      const rarities = filterSchemaAt(filterEditorSchema(editor), [...path, 0]).enum;
      return setupCheckField(editor, path, "Keep these Relic rarities", rarities) +
        fields(["relics", "levels"], ["relics", "unique_detour_at"]);
    }
    case 8: return setupKeepMarkup(wizard, editor);
  }
  return "";
}
