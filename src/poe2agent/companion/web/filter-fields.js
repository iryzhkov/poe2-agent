"use strict";

const filterLabels = {
  campaign: "Campaign", mapping: "Mapping", weapons: "Weapon item classes", offhand: "Off-hand item classes",
  defence: "Base Armour, Base Evasion and Base Energy Shield", rares: "Other Rare items",
  crafting: "Quality and Sockets for salvage", wanted: "Wanted items", overrides: "Shared settings overrides",
  levels: "Display tiers by group", currency: "Currency", ladder: "Worth ladder", at: "Worth at least",
  hide_below: "Hide floor", always_show: "Always show", hide: "Explicitly hide", confidence: "Price confidence",
  min_volume: "Exchange volume", min_listings: "Stash listings", history_hours: "History (hours)",
  bands: "Waystone Tier bands", waystones: "Waystones", tablets: "Tablet rarities", fragments: "Fragment worth",
  uniques: "Unique worth", detour_at: "Worth for a detour", on_the_way_at: "Worth if on the way",
  min_tier: "Minimum tier", relative_to_current: "Tier relative to current area",
  magic_tiers: "Unidentified Item Tier", exceptional: "Exceptional", keep_search: "Mapping keep search",
  relics: "Trial of the Sekhemas Relics", jewels: "Magic and Rare Jewels", unidentified: "Unidentified Item Tier on gear",
  gems: "Uncut and Lineage Support Gems", gold: "Gold stack size", large_stack: "Large stack",
  flasks_and_charms: "Flask and Charm bases and Quality", quality: "Quality (%)",
  jewellery: "Identified jewellery bases and modifiers", wanted_mods: "Wanted modifiers",
  chance_bases: "Orb of Chance bases", reroll_bases: "Reroll bases", crafting_bases: "Crafting bases",
  min_item_level: "Minimum Item Level", item_tier: "Item Tier", min_gem_level: "Minimum Gem Level",
  from: "Starts at", to: "Ends before", class: "Item Class", tiers: "Tiers",
  unique_detour_at: "Unique worth for a detour", lineage_wanted_at: "Lineage Support Gem worth for Wanted",
};
const filterHelp = {
  defence: "Choose the allowed defence mixes in each milestone window.",
  ladder: "Set ascending worth steps in each currency unit. The highest matching tier wins.",
  hide_below: "A live price can hide drops below this worth. Other observations use the fallback rules.",
  bands: "Overrides apply from the first Waystone Tier up to, but excluding, the end tier.",
  wanted: "Choose one base, class, currency or Unique. End the entry at a milestone when it is no longer needed.",
  keep_search: "Choose catalogue entries and property floors for the Mapping keep search.",
  chance_bases: "Normal, uncorrupted bases with a valuable eligible Unique.",
  crafting_bases: "Uncorrupted Normal and Magic bases. Add or remove bases from the computed list.",
  overrides: "Add only the shared settings this profile should change.",
  from: "Area Level, act:2, maps, waystone:6, or a named milestone.",
  to: "Area Level, act:2, maps, waystone:6, or a named milestone.",
};
const filterSharedOrder = [
  "campaign", "mapping", "confidence", "wanted", "relics", "jewels", "unidentified", "gems", "gold",
  "flasks_and_charms", "jewellery", "chance_bases", "reroll_bases", "crafting_bases",
];
const filterUnitLabels = { exalted: "Exalted Orbs", divine: "Divine Orbs", chaos: "Chaos Orbs" };
const filterActionLabels = { show: "Show", minimal: "Barely shown", hide: "Hidden" };
const filterDefenceLabels = { armour: "Base Armour", evasion: "Base Evasion", energy_shield: "Base Energy Shield" };

function filterLabel(key) {
  if (key === undefined) return "Settings";
  if (typeof key === "number") return "Entry " + (key + 1);
  return filterLabels[key] || key.replaceAll("_", " ").replace(/^./, (letter) => letter.toUpperCase());
}

function filterFieldPath(path) {
  return esc(JSON.stringify(path));
}

function filterFieldValue(schema, inherited) {
  if (inherited !== undefined) return structuredClone(inherited);
  if (schema.enum) return schema.enum[0];
  if (schema.type === "object") {
    return Object.fromEntries((schema.required || []).map(key => [key, filterFieldValue(schema.properties[key])]));
  }
  if (schema.type === "array") return [];
  if (schema.type === "number" || schema.type === "integer") return Math.max(schema.minimum ?? 0, 0);
  if (schema.type === "boolean") return false;
  return "";
}

function filterFieldErrors(path, context) {
  return context.errors.filter(error => {
    const key = error.path.map(String).join(".");
    const field = path.map(String).join(".");
    return key === field || (key.startsWith(field + ".") && !context.known.has(key));
  }).map(error => '<p class="fm-error">' + esc(error.message) + '</p>').join("");
}

function filterInput(schema, value, path, context, label) {
  const attr = 'data-fm-value="' + filterFieldPath(path) + '" aria-label="' + esc(label) + '"';
  const key = path.at(-1);
  const milestone = schema.anyOf && ["from", "to", "quiet_from", "hide_from"].includes(key);
  if (milestone && context.milestones) {
    const options = [...new Set([...(value ? [value] : []), ...context.milestones])];
    const choiceLabels = Object.fromEntries(options.map(option => [option, filterMilestoneLabel(option)]));
    return filterInput({ enum: [null, ...options] }, value || null, path,
      { ...context, choiceLabels: { null: "No limit", ...choiceLabels } }, label);
  }
  if (schema.enum || schema.type === "boolean") {
    const choices = schema.enum || [true, false];
    return "<select " + attr + ">" + choices.map(option => {
      const defence = path.at(-2) === "allow" && option.split("/").map(part => filterDefenceLabels[part]).join(" / ");
      const title = context.choiceLabels?.[option] || context.signal.levels[option]?.label || filterUnitLabels[option] || defence ||
        (key === "action" ? filterActionLabels[option] : null) ||
        (typeof option === "boolean" ? (option ? "Yes" : "No") : null) || option;
      return '<option value="' + esc(JSON.stringify(option)) + '"' +
        (option === value ? " selected" : "") + ">" + esc(title) + "</option>";
    }).join("") + "</select>";
  }
  const numeric = ["integer", "number"].includes(schema.type);
  const min = schema.minimum === undefined ? "" : ' min="' + schema.minimum + '"';
  const max = schema.maximum === undefined ? "" : ' max="' + schema.maximum + '"';
  return '<input ' + attr + ' type="' + (numeric ? "number" : "text") + '" value="' + esc(value) + '"' +
    (numeric ? min + max + ' step="' + (schema.type === "number" ? "any" : "1") + '"' : "") +
    (milestone ? ' placeholder="e.g. maps"' : "") + ">";
}

function filterChecklist(choices, value, path, labels = {}) {
  return '<div class="fm-choices">' + choices.map(choice => {
    const checked = value.includes(choice) ? " checked" : "";
    return '<label><input type="checkbox" data-fm-choice="' + filterFieldPath(path) +
      '" value="' + esc(JSON.stringify(choice)) + '"' + checked + '> <span>' +
      esc(labels[choice] ?? choice) + "</span></label>";
  }).join("") + "</div>";
}

function filterFieldAction(action, path, label, title = label) {
  return '<button type="button" data-fm-field="' + action + '" data-path="' + filterFieldPath(path) +
    '" aria-label="' + esc(title) + '">' + esc(label) + "</button>";
}

function filterDefaultText(value, context) {
  if (value === undefined) return "Not set";
  if (Array.isArray(value)) return value.length + (value.length === 1 ? " entry" : " entries");
  if (typeof value === "object" && value !== null) {
    return "unit" in value ? value.value + " " + (filterUnitLabels[value.unit] || value.unit) : "Inherited settings";
  }
  if (typeof value === "boolean") return value ? "Yes" : "No";
  return context.signal.levels[value]?.label || filterActionLabels[value] || String(value);
}

function filterFieldDefault(path, value, inherited, context, required) {
  if (!path.length || required || typeof path.at(-1) === "number") return "";
  const serialized = JSON.stringify(inherited);
  const changed = value !== undefined && JSON.stringify(value) !== serialized;
  return '<div class="fm-default" data-fm-default="' + filterFieldPath(path) + '"' + (changed ? "" : " hidden") + '>' +
    '<small>' + (inherited === undefined ? "Default: Not set" : "Default: " + esc(filterDefaultText(inherited, context))) +
    "</small>" + filterFieldAction("reset", path, "Reset to default", "Reset " + filterLabel(path.at(-1)) + " to default") +
    "</div>";
}

function filterWorthInputs(schema, value, path, context, label) {
  return filterInput(schema.properties.value, value?.value, [...path, "value"], context, label + " value") +
    filterInput(schema.properties.unit, value?.unit, [...path, "unit"], context, label + " unit");
}

function filterTierSample(tier, signal, unit) {
  const appearance = signal.levels[tier];
  const currency = signal.categories?.currency || {};
  if (!appearance || tier === "hidden") return '<small class="fm-tier-hidden">Hidden</small>';
  const style = {
    SetFontSize: appearance.font,
    SetTextColor: currency.text,
    SetBorderColor: currency.border,
    MinimapIcon: appearance.colour && currency.shape ? [appearance.size, appearance.colour, currency.shape].join(" ") : "",
    PlayEffect: appearance.beam,
  };
  const name = (filterUnitLabels[unit] || "Exalted Orbs").slice(0, -1);
  return filterDrop(name, { visibility: "Show", tier, style }, signal, false);
}

function filterWorthExample(step, signal) {
  const { value, unit } = step.at || {};
  if (value == null || !filterUnitLabels[unit]) return "";
  const currency = filterUnitLabels[unit];
  const worth = value + " " + (value === 1 ? currency.slice(0, -1) : currency);
  const tier = signal.levels[step.tier]?.label || step.tier;
  return "A drop worth " + worth + " meets this threshold and is shown as ‘" + tier + "’.";
}

function filterLadder(schema, value, path, context) {
  return '<div class="fm-steps">' + value.map((step, index) => {
    const row = [...path, index];
    const label = "Step " + (index + 1);
    const errors = [row, [...row, "at"], [...row, "at", "value"], [...row, "at", "unit"], [...row, "tier"]]
      .map(p => filterFieldErrors(p, context)).join("");
    const worth = filterWorthInputs(schema.items.properties.at, step.at, [...row, "at"], context,
      context.guided ? "Worth at least" : label + " worth");
    const tier = filterInput(schema.items.properties.tier, step.tier, [...row, "tier"], context,
      context.guided ? "Show as" : label + " display tier");
    return '<div class="fm-step' + (context.guided ? " fm-step-guided" : "") + '">' +
      (context.guided ? '<div><small>Worth at least</small><div class="fm-step-worth">' + worth +
        '</div></div><div><small>Show as</small>' + tier + "</div>" :
        '<div class="fm-step-worth">' + worth + "</div>" + tier +
        '<div class="fm-step-sample"><small class="fm-example-caption">Example drop</small><div data-fm-tier-sample>' +
        filterTierSample(step.tier, context.signal, step.at?.unit) + "</div></div>") +
      filterFieldAction("remove", row, "×", "Remove " + label) +
      (context.guided ? '<p class="fm-help" data-fm-worth-example>' + esc(filterWorthExample(step, context.signal)) + "</p>" : "") +
      errors + "</div>";
  }).join("") + "</div>" + filterFieldAction("append", path, "Add step");
}

function filterRows(schema, value, path, context, inherited) {
  const key = path.at(-1);
  const fields = schema.items.properties;
  if (key === "ladder" && fields?.at && fields.tier) return filterLadder(schema, value, path, context);
  const bands = key === "bands";
  const action = bands ? "Add band" : key === "wanted" ? "Add wanted item" :
    key === "wanted_mods" ? "Add modifier" : "Add entry";
  let previousArchetype = null;
  const entries = value.map((entry, index) => ({ entry, index }));
  if (key === "wanted_mods") entries.sort((a, b) => (a.entry.archetype || "Other").localeCompare(b.entry.archetype || "Other"));
  const rows = entries.map(({ entry, index }) => {
    const archetype = key === "wanted_mods" ? entry.archetype || "Other" : null;
    const heading = archetype && archetype !== previousArchetype ? "<h4>" + esc(filterLabel(archetype)) + "</h4>" : "";
    previousArchetype = archetype;
    const row = [...path, index];
    const remove = filterFieldAction("remove", row, "×", "Remove " + (bands ? "band " : "entry ") + (index + 1));
    if (!fields) {
      return '<div class="fm-row fm-list-value">' + filterInput(schema.items, entry, row, context,
        filterLabel(key) + " " + (index + 1)) + remove + filterFieldErrors(row, context) + "</div>";
    }
    const required = new Set(schema.items.required || []);
    const visible = Object.keys(fields).filter(field => Object.hasOwn(entry, field) || required.has(field) ||
      (bands && (field === "from" || field === "to")));
    const optional = Object.keys(fields).filter(field => !visible.includes(field));
    const inheritedRow = inherited?.[index];
    const addField = optional.length ? '<select data-fm-add-field="' + filterFieldPath(row) +
      '" aria-label="Add an optional field"><option value="">Add optional field</option>' +
      optional.map(field => '<option value="' + esc(field) + '">' + esc(filterLabel(field)) + "</option>").join("") +
      "</select>" : "";
    const rowRole = bands ? ' role="row"' : "";
    const cellRole = bands ? ' role="cell"' : "";
    const removeCell = bands ? '<div role="cell">' + remove + "</div>" : remove;
    return heading + '<div class="fm-row fm-object-row"' + rowRole + '><div class="fm-row-fields"' + cellRole + ">" +
      visible.map(field => filterFields(fields[field], entry[field], [...row, field], context,
        inheritedRow?.[field], true)).join("") + addField + filterFieldErrors(row, context) +
      "</div>" + removeCell + "</div>";
  }).join("");
  const group = bands ? '<div class="fm-band-rows" role="table" aria-label="' +
    esc(filterLabel(key)) + '">' + rows + "</div>" : rows;
  return group + filterFieldAction("append", path, action);
}

function filterFields(schema, value, path, context, inherited, compact = false) {
  const key = path.at(-1);
  const label = context.labels?.[path.join(".")] ??
    (key === "overrides" && path.length > 1 ? "Band overrides" : filterLabel(key));
  const error = filterFieldErrors(path, context);
  const help = !context.guided && !compact && filterHelp[key] ? '<p class="fm-help">' + esc(filterHelp[key]) + "</p>" : "";
  const editable = value === undefined ? inherited : value;
  const required = context.required.has(path.join("."));
  const worth = schema.type === "object" && schema.properties?.value && schema.properties?.unit;
  const fieldDefault = !context.guided && (schema.type !== "object" || worth) ?
    filterFieldDefault(path, value, inherited, context, required) : "";
  const muted = editable !== undefined && JSON.stringify(editable) === JSON.stringify(inherited) ? " fm-inherited" : "";
  const fieldClass = 'class="fm-field' + muted + '" data-fm-control="' + filterFieldPath(path) + '"';

  if (worth) {
    if (editable === undefined) return '<div class="fm-optional">' + filterFieldAction("add", path, "Set " + label) + error + "</div>";
    return "<div " + fieldClass + "><div>" + esc(label) + '</div><div class="fm-worth">' +
      filterWorthInputs(schema, editable, path, context, label) + "</div>" + help + error +
      filterFieldErrors([...path, "value"], context) + filterFieldErrors([...path, "unit"], context) + fieldDefault + "</div>";
  }
  if (schema.type !== "array" && schema.type !== "object") {
    if (editable === undefined && !compact) {
      return '<div class="fm-optional">' + filterFieldAction("add", path, "Set " + label) + error + "</div>";
    }
    return "<div " + fieldClass + "><label>" + esc(label) +
      filterInput(schema, editable, path, context, label) + "</label>" + help + error + fieldDefault + "</div>";
  }

  let contents;
  if (schema.type === "array") {
    contents = filterRows(schema, editable || [], path, context, inherited);
  } else {
    const properties = schema.properties || Object.fromEntries(Object.keys(editable || {}).map(k => [k, schema.additionalProperties]));
    let keys = Object.keys(properties);
    const order = !path.length && context.shared || key === "overrides" ? filterSharedOrder : null;
    if (order) {
      const rank = child => order.includes(child) ? order.indexOf(child) : order.length;
      keys.sort((left, right) => rank(left) - rank(right));
    }
    contents = keys.map(child => filterFields(properties[child], value?.[child],
      [...path, child], context, inherited?.[child], compact)).join("");
    if (!schema.properties) contents += filterFieldAction("record", path, "Add entry");
  }
  if (!path.length) return contents + error;
  if (path.length === 1 && !context.guided) {
    const showError = context.errors.some(issue => String(issue.path[0]) === String(key));
    return '<details class="fm-group fm-editor-section" data-fm-open="' + filterFieldPath(path) + '"' +
      (showError ? " open" : "") + "><summary>" + esc(label) + "</summary><div class=\"fm-section-body\">" +
      help + error + contents + fieldDefault + "</div></details>";
  }
  return '<section class="fm-field-group"><h5>' + esc(label) + "</h5>" + help + error + contents + fieldDefault + "</section>";
}

function filterSortLadder(rows, units) {
  return rows.slice().sort((left, right) => units.indexOf(left.at?.unit) - units.indexOf(right.at?.unit) ||
    (left.at?.value ?? Infinity) - (right.at?.value ?? Infinity));
}

function filterSchemaAt(schema, path) {
  return path.reduce((spec, key) => spec?.items || spec?.properties?.[key] || spec?.additionalProperties, schema);
}

function filterFormContext(schema, document, metadata, errors, shared) {
  const required = new Set();
  const known = new Set();
  function walk(spec, value, path) {
    known.add(path.join("."));
    if (spec.type === "array" && Array.isArray(value)) {
      value.forEach((entry, index) => walk(spec.items, entry, [...path, index]));
    }
    if (spec.type === "object" && value && typeof value === "object") {
      for (const key of spec.required || []) required.add([...path, key].join("."));
      const properties = spec.properties || Object.fromEntries(Object.keys(value).map(key => [key, spec.additionalProperties]));
      for (const [key, child] of Object.entries(properties)) walk(child, value[key], [...path, key]);
    }
  }
  walk(schema, document, []);
  return { signal: metadata.signal, errors, required, known, shared };
}
