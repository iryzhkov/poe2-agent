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
  if (schema.enum || schema.type === "boolean") {
    const choices = schema.enum || [true, false];
    return "<select " + attr + ">" + choices.map(option => {
      const defence = path.at(-2) === "allow" && option.split("/").map(part => filterDefenceLabels[part]).join(" / ");
      const title = context.signal.levels[option]?.label || filterUnitLabels[option] || defence ||
        (key === "action" ? filterActionLabels[option] : null) ||
        (typeof option === "boolean" ? (option ? "Yes" : "No") : null) || option;
      return '<option value="' + esc(JSON.stringify(option)) + '"' +
        (option === value ? " selected" : "") + ">" + esc(title) + "</option>";
    }).join("") + "</select>";
  }
  const numeric = ["integer", "number"].includes(schema.type);
  const min = schema.minimum === undefined ? "" : ' min="' + schema.minimum + '"';
  const max = schema.maximum === undefined ? "" : ' max="' + schema.maximum + '"';
  const milestone = schema.anyOf && ["from", "to", "quiet_from", "hide_from"].includes(key);
  return '<input ' + attr + ' type="' + (numeric ? "number" : "text") + '" value="' + esc(value) + '"' +
    (numeric ? min + max + ' step="' + (schema.type === "number" ? "any" : "1") + '"' : "") +
    (milestone ? ' placeholder="e.g. maps"' : "") + ">";
}

function filterFieldAction(action, path, label, title = label) {
  return '<button type="button" data-fm-field="' + action + '" data-path="' + filterFieldPath(path) +
    '" aria-label="' + esc(title) + '">' + esc(label) + "</button>";
}

function filterFields(schema, value, path, context, inherited, level = 0, compact = false) {
  const key = path.at(-1);
  const label = filterLabel(key);
  const required = context.required.has(path.join("."));
  const error = filterFieldErrors(path, context);
  const help = !compact && filterHelp[key] ? '<p class="fm-help">' + esc(filterHelp[key]) + "</p>" : "";
  if (value === undefined) {
    return '<div class="fm-optional">' + filterFieldAction("add", path, "Add " + label) + error + "</div>";
  }
  const remove = path.length && !required ? filterFieldAction("remove", path, "Remove", "Remove " + label) : "";
  const worth = schema.type === "object" && schema.properties?.value && schema.properties?.unit;
  if (worth) {
    return '<div class="fm-field"><div>' + esc(label) + '</div><div class="fm-inline fm-worth">' +
      filterInput(schema.properties.value, value.value, [...path, "value"], context, label + " value") +
      filterInput(schema.properties.unit, value.unit, [...path, "unit"], context, label + " unit") + remove +
      "</div>" + help + error + filterFieldErrors([...path, "value"], context) +
      filterFieldErrors([...path, "unit"], context) + "</div>";
  }
  if (schema.type !== "array" && schema.type !== "object") {
    return '<div class="fm-field"><label>' + (compact ? "" : esc(label)) +
      filterInput(schema, value, path, context, label) + "</label>" + help + error + remove + "</div>";
  }

  let contents;
  if (schema.type === "array") {
    if (key === "bands" && schema.items.properties?.from) {
      const columns = Object.keys(schema.items.properties).filter(k => ["from", "to", "overrides"].includes(k));
      if (columns.length === 3) {
        contents = '<table class="fm-band-table"><thead><tr>' + columns.map(k =>
          "<th scope=\"col\">" + esc(k === "overrides" ? "Overrides" : k === "from" ? "From tier" : "Before tier") + "</th>").join("") +
          "</tr></thead><tbody>" + value.map((entry, index) =>
            "<tr>" + columns.map(k => "<td>" + filterFields(schema.items.properties[k], entry[k],
              [...path, index, k], context, undefined, level + 1, true) +
              (k === "overrides" ? filterFieldAction("remove", [...path, index], "Remove band") : "") +
              "</td>").join("") + "</tr>").join("") + "</tbody></table>";
      }
    }
    contents ??= value.map((entry, index) =>
      filterFields(schema.items, entry, [...path, index], context, undefined, level + 1)).join("");
    contents += filterFieldAction("append", path, key === "bands" ? "Add band" : "Add entry");
  } else {
    const properties = schema.properties || Object.fromEntries(Object.keys(value).map(k => [k, schema.additionalProperties]));
    let keys = Object.keys(properties);
    const order = !path.length && context.shared || key === "overrides" ? filterSharedOrder : null;
    const rank = child => order.includes(child) ? order.indexOf(child) : order.length;
    if (order) keys.sort((left, right) => rank(left) - rank(right));
    contents = keys.map(child => filterFields(properties[child], value[child],
      [...path, child], context, inherited?.[child], level + 1)).join("");
    if (!schema.properties) contents += filterFieldAction("record", path, "Add entry");
  }
  if (!level) return contents + error;
  if (compact) return '<details class="fm-group"' + (error ? " open" : "") + '><summary>' + esc(label) +
    "</summary>" + help + error + contents + remove + "</details>";
  // Top-level sections stay separate, with errors opening the affected section.
  return '<details class="fm-group" data-fm-open="' + filterFieldPath(path) + '"' + (error || context.errors.some(e =>
    path.every((part, i) => String(part) === String(e.path[i]))) ? " open" : "") + "><summary>" +
    esc(label) + "</summary>" + help + error + contents + remove + "</details>";
}

function filterSchemaAt(schema, path) {
  return path.reduce((spec, key) => spec.items || spec.properties?.[key] || spec.additionalProperties, schema);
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
