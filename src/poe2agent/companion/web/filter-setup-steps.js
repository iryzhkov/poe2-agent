"use strict";

const setupSteps = {
  campaign: [["Choose your gear", ""]],
  mapping: [["Tier bands and currency", "Shared by all profiles unless overridden."], ["What to highlight", ""]],
};
const setupOffhands = { Foci: "Focus", Shields: "Shield", Bucklers: "Buckler", Quivers: "Quiver" };
const setupGroups = ["caster", "attack", "minion", "defence"];

function setupField(editor, path, label, spec) {
  const context = editor.context;
  if (label) context.labels[path.join(".")] = label;
  const value = filterGet(editor.document, path);
  const inherited = filterGet(editor.defaults, path);
  const field = spec || filterSchemaAt(filterEditorSchema(editor), path);
  return field ? filterFields(field, value, path, context, inherited) : "";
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

// Labels for the hide_below and signals_from levels the setup offers (filter_setup.level_choices).
function mappingHideLabel(info, level) {
  if (!level || level === "quiet") return "Nothing extra";
  return (info.hideLevels ?? []).find(row => row.value === level)?.label ?? "Below " + level.replaceAll("_", " ");
}

// The same words inside a sentence; only the first letter changes, so "Detour (C)" keeps its capitals.
function mappingHideWords(info, level) {
  return mappingHideLabel(info, level).replace(/^./, letter => letter.toLowerCase());
}

function mappingChoiceSelect(choices, selected, attributes) {
  return `<select ${attributes}>${(choices ?? []).map(row =>
    `<option value="${esc(row.value)}"${row.value === selected ? " selected" : ""}>${esc(row.label)}</option>`).join("")}</select>`;
}

const deskIcons = {
  currency: "M16 7c0 3-3 5-7 5S2 10 2 7s3-5 7-5 7 2 7 5Zm0 0v4c0 3-3 5-7 5s-7-2-7-5V7m17 2c2 1 3 2 3 4v4c0 3-3 5-7 5-3 0-6-1-7-3",
  weapon: "m4 21 5-5m-4-3 6 6m-3-5L19 3h3v3L11 17",
  spell: "M11 3c1 5 3 7 8 8-5 1-7 3-8 8-1-5-3-7-8-8 5-1 7-3 8-8Zm8 0v4m-2-2h4M19 17v4m-2-2h4",
  bow: "M4 4c10-1 16 5 16 16L4 4Zm1 15L19 5m-5 0h5v5",
  crossbow: "M12 4v17M10 6l2-2 2 2M3 11q9-7 18 0M3 11l9 4 9-4M10 19h4",
  staff: "M12 22V11M8 4q0 7 4 7t4-7M12 3a2 2 0 1 0 0 4 2 2 0 0 0 0-4Z",
  wand: "m4 21 13-15m-1-3v3m3 3h3M9 5v4m-2-2h4",
  sceptre: "M12 22v-9m-3 3h6m-5 6h4M7 8a5 5 0 1 0 10 0A5 5 0 0 0 7 8Zm5-5v10M7 8h10",
  mace: "m4 20 7-7M10 10c0-4 3-7 7-7 2 0 4 2 4 4 0 4-3 7-7 7l-4-4Zm-4 9 2 2M15 6h.01M18 9h.01M14 10h.01",
  axe: "M9 3v19m0-16 6-4q6 6 0 14l-6-4M9 5 5 7l4 2",
  dagger: "m5 21 5-5m-4-3 7 6m-3-4 2-7 9-5-4 9-5 5m-1-2 7-9",
  claw: "M4 21q1-10 8-16M9 21q1-7 7-11m-2 11q1-4 6-6M3 21h12",
  flail: "M5 22v-9M5 13Q5 4 11 4q6 0 7 8M18 12a3 3 0 1 0 0 6 3 3 0 0 0 0-6Zm0 6v2m3-5h2m-8 0h-2",
  spear: "M12 23V11M8 12h8m-4-11 4 8-4 3-4-3 4-8Zm0 3v7",
  quarterstaff: "M4 21 20 3m-18 16 4 4M18 1l4 4M7 16l2 2M15 7l2 2",
  talisman: "M8 6 6 2l6 2 6-2-2 4 3 4-2 8-5 4-5-4-2-8 3-4m0 5 2 1m4 0 2-1m-5 6h2",
  buckler: "M12 3 18 5l3 5-1 6-4 4-4 1-5-2-4-5 1-6 3-4 5-1Zm0 6 3 3-3 3-3-3Z",
  focus: "m12 2 7 9-7 11-7-11 7-9Zm0 3v14m-7-8h14",
  quiver: "M7 10h10l-2 12H9L7 10Zm3 0V4m4 6V3M8.5 2.5 10 4l1.5-1.5m1-1L14 3l1.5-1.5M7 14h10",
  armour: "m8 3-5 3 1 6 4-1v10h8V11l4 1 1-6-5-3c0 3-2 4-4 4S8 6 8 3Z",
  shield: "M12 22c-5-3-8-7-8-12V5l8-3 8 3v5c0 5-3 9-8 12Zm0-15v9m-4-5h8",
  evasion: "M3 19 21 4m-17 9C6 6 12 3 21 4c0 9-5 14-12 15m5-9 1 5m1-6h4",
  jewellery: "m9 8-2-4 2-2h6l2 2-2 4M8 7a7 7 0 1 0 8 0",
  gems: "m3 9 4-6h10l4 6-9 12L3 9Zm0 0h18M7 3l5 18 5-18",
  maps: "m2 5 7-3 6 3 7-3v17l-7 3-6-3-7 3V5Zm7-3v17m6-14v17",
  waystones: "M7 3h10l3 6-2 12H6L4 9l3-6Zm5 5v9m-3-6 3 3 3-3",
  quest: "M4 4h13l3 3v13H4m0-16c-2 0-2 4 0 4v12m4-10h8m-8 4h8",
  unique: "m12 2 3 7 7 1-5 5 1 7-6-4-6 4 1-7-5-5 7-1 3-7Z",
  craft: "m15 3 6 6-3 3-3-3-9 12-3-3 12-9-3-3 3-3Z",
  game: "M4 4h16v12H4zM8 21h8m-4-5v5",
  runs: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18Zm0 4v5l4 2",
  ready: "m5 12 4 4L19 6",
  warning: "M12 3 2 21h20L12 3Zm0 6v5m0 3v1",
  grid: "M3 3h7v7H3zm11 0h7v7h-7zM3 14h7v7H3zm11 0h7v7h-7z",
  relic: "M9 3h6m-5 0v3C7 7 5 10 5 14c0 4 3 7 7 7s7-3 7-7c0-4-2-7-5-8V3m-8 11h12",
  rune: "M12 2 20 7v10l-8 5-8-5V7l8-5Zm0 5v10m-3-7 3 2 3-2",
};

function deskIcon(name) {
  return `<svg class="desk-icon icon-${name}" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${deskIcons[name]}"/></svg>`;
}

const setupDefences = [
  ["armour", "Armour", "Ar", ["armour"]],
  ["evasion", "Evasion", "Ev", ["evasion"]],
  ["energy_shield", "Energy Shield", "ES", ["shield"]],
  ["armour/evasion", "Armour / Evasion", "Ar/Ev", ["armour", "evasion"]],
  ["armour/energy_shield", "Armour / Energy Shield", "Ar/ES", ["armour", "shield"]],
  ["evasion/energy_shield", "Evasion / Energy Shield", "Ev/ES", ["evasion", "shield"]],
  ["armour/evasion/energy_shield", "Armour / Evasion / Energy Shield", "Ar/Ev/ES", ["armour", "evasion", "shield"]],
];
const setupWeaponIcons = {
  Wands: "wand", Staves: "staff", Sceptres: "sceptre", Bows: "bow", Crossbows: "crossbow",
  Claws: "claw", Daggers: "dagger", Flails: "flail", Quarterstaves: "quarterstaff",
  Spears: "spear", Talismans: "talisman", "One Hand Axes": "axe", "Two Hand Axes": "axe",
  "One Hand Maces": "mace", "Two Hand Maces": "mace",
  "One Hand Swords": "weapon", "Two Hand Swords": "weapon",
  Foci: "focus", Shields: "shield", Bucklers: "buckler", Quivers: "quiver",
};
const setupGearCombinations = [
  ["Wand + Focus", "Wands", "Foci", ["energy_shield", "evasion/energy_shield"]],
  ["Staff", "Staves", null, ["energy_shield", "armour/energy_shield"]],
  ["Sceptre + Shield", "Sceptres", "Shields", ["armour", "energy_shield", "armour/energy_shield"]],
  ["Bow + Quiver", "Bows", "Quivers", ["evasion", "evasion/energy_shield"]],
  ["Crossbow", "Crossbows", null, ["armour", "evasion", "armour/evasion"]],
  ["Quarterstaff", "Quarterstaves", null, ["evasion", "energy_shield", "evasion/energy_shield"]],
  ["Spear + Shield", "Spears", "Shields", ["armour", "evasion", "armour/evasion"]],
  ["Mace + Shield", "One Hand Maces", "Shields", ["armour", "armour/evasion"]],
  ["Two-handed mace", "Two Hand Maces", null, ["armour", "armour/evasion"]],
];
function setupPlayStyles(info) {
  const { spell = [], attack = [] } = info.weaponFamilies || {};
  return [
    ["spell", "Spell", "spell", spell, ["Foci", "Shields"]],
    ["melee", "Melee", "weapon", attack.filter(name => !["Bows", "Crossbows"].includes(name)), ["Shields", "Bucklers"]],
    ["ranged", "Ranged", "bow", attack.filter(name => ["Bows", "Crossbows", "Spears"].includes(name)), ["Quivers"]],
  ];
}

function setupStylesForWeapons(weapons, info) {
  return setupPlayStyles(info).filter(([, , , classes]) => classes.some(name => weapons.includes(name))).map(([style]) => style);
}

function setupVisibleGear(draft, info) {
  const { weapons, offhand } = draft.document.campaign;
  const styles = setupPlayStyles(info).filter(([style]) => draft.playStyles.includes(style));
  return {
    weapons: info.weapons.filter(name => draft.showAllWeapons || weapons.includes(name) ||
      styles.some(([, , , classes]) => classes.includes(name))),
    offhand: Object.keys(setupOffhands).filter(name => draft.showAllWeapons || offhand.includes(name) ||
      styles.some(([, , , , classes]) => classes.includes(name))),
    combinations: setupGearCombinations.filter(([, weapon]) => info.weapons.includes(weapon) &&
      (draft.showAllWeapons || styles.some(([, , , classes]) => classes.includes(weapon)))),
  };
}

function setupCombinationArmour(draft, types) {
  if (draft.armourEdited) return;
  for (const row of draft.document.campaign.defence) row.allow = [...types];
}

function setupCombinationSelected(campaign, [, weapon, offhand]) {
  return campaign.weapons.length === 1 && campaign.weapons[0] === weapon &&
    (offhand ? campaign.offhand.length === 1 && campaign.offhand[0] === offhand : campaign.offhand.length === 0);
}

function setupDefenceColumn(rows, type) {
  const selected = rows.filter(row => row.allow.includes(type)).length;
  return selected === 0 ? "false" : selected === rows.length ? "true" : "mixed";
}

function setupDefenceMixes(picked) {
  return setupDefences.map(([type]) => type).filter(type => picked.has(type));
}

function migrateSetupDefence(mixes) {
  const picked = new Set(mixes);
  for (const [type] of setupDefences.slice(3)) {
    if (type.split("/").every(part => mixes.includes(part))) picked.add(type);
  }
  return setupDefenceMixes(picked);
}

function setupToggleTile({ label, name = label, icons = [], pressed, action, attributes = "", variant = "", hint = "" }) {
  return `<button type="button" class="fm-toggle-tile${variant ? " " + variant : ""}" data-setup="${action}"
    aria-label="${esc(name)}" aria-pressed="${pressed}" ${attributes}>
    ${icons.length ? `<span class="fm-tile-icons">${icons.map(deskIcon).join("")}</span>` : ""}
    ${label ? `<span>${esc(label)}</span>` : ""}${hint}</button>`;
}

function setupGearTiles(editor, group, label, classes, labels) {
  const path = ["campaign", group];
  const picked = editor.document.campaign[group];
  return `<div class="fm-gear-group" role="group" aria-label="${label}"><h5>${label}</h5>
    <div class="fm-gear-tiles">${classes.map(name => {
      const fullName = labels[name] || name;
      const shortName = fullName === "Quarterstaves" ? "Quarterstaff" :
        fullName.replace("One Hand ", "1H ").replace("Two Hand ", "2H ");
      return setupToggleTile({
        label: shortName, icons: [setupWeaponIcons[name] || "weapon"],
        pressed: picked.includes(name), action: "gear-class",
        attributes: `data-gear-group="${group}" data-gear-class="${esc(name)}"`,
      });
    }).join("")}</div>
    ${filterFieldErrors(path, editor.context)}</div>`;
}

function setupDefenceChips(types, short = false) {
  return setupDefences.filter(([type]) => types.includes(type)).map(([type, label, abbreviation]) =>
    `<span class="fm-defence-chip" data-defence-type="${type}" title="${label}">${short ? abbreviation : label}</span>`).join("");
}

function setupArmourCombinationNote(draft) {
  return draft.armourEdited ? "Armour kept as you set it" : "Also sets armour for all acts until you change it";
}

function setupCampaignMarkup(wizard, editor) {
  const { draft, info } = wizard;
  const campaign = editor.document.campaign;
  const visible = setupVisibleGear(draft, info);
  const columns = info.tripleDefence || campaign.defence.some(row => row.allow.includes(setupDefences.at(-1)[0])) ?
    setupDefences : setupDefences.slice(0, -1);

  const target = draft.profile ? setupChoice(wizard, "target", "Loot profile",
    { new: "Create a new loot profile", active: "Update " + draft.profile }, draft.target) : "";
  const more = wizard.moreOptions || editor.context.errors.some(({ path }) =>
    ["wanted", "overrides"].includes(path[0]) || path[1] === "rares");
  return `<div class="fm-quick-setup">
    <div class="fm-profile-name">${draft.target === "new" ?
      setupChoice(wizard, "newName", "Profile name", null, draft.newName, "text") :
      `<p>Updating <strong>${esc(draft.profile)}</strong></p>`}
      ${editor.context.errors.some(issue => issue.path[0] === "newName") ?
        '<div role="alert" data-setup-name-errors>' + filterFieldErrors(["newName"], editor.context) + "</div>" : ""}</div>
    <section class="fm-quick-section">
      <h4>${deskIcon("armour")}Armour by act</h4>
      <p class="fm-help">Choose the exact mixes to show. Tap a header to set all acts.</p>
      <div class="fm-defence-table"><table class="fm-defence-grid">
        <thead><tr><th scope="col">Act</th>${columns.map(([type, label, short, icons]) =>
          `<th scope="col" title="${label}" aria-label="${label}" class="${type === "armour/evasion" ? "fm-hybrid-start" : ""}">
            ${setupToggleTile({
              label: short, name: short + ": " + label + " for all acts", icons, pressed: setupDefenceColumn(campaign.defence, type),
              action: "all-act-defence", variant: "fm-defence-tile",
              attributes: `data-defence-column="${type}" data-defence-type="${type}"`,
            })}
          </th>`).join("")}<th scope="col">Copy</th></tr></thead>
        <tbody>${campaign.defence.map(({ allow }, index) => {
          const act = setupActLabel(info.acts[index]);
          return `<tr><th scope="row">${esc(act)}</th>${columns.map(([type, label]) =>
            `<td class="${type === "armour/evasion" ? "fm-hybrid-start" : ""}">
              ${setupToggleTile({
                name: act + " " + label, pressed: allow.includes(type), action: "act-defence", variant: "fm-defence-cell",
                attributes: `data-setup-defence="${index}" data-defence-type="${type}"`,
              })}</td>`).join("")}
            <td>${index ? `<button type="button" data-setup="copy-defence" data-act="${index}"
              aria-label="${esc("Same: copy previous act armour to " + act)}">↑<span> Same</span></button>` : ""}</td></tr>`;
        }).join("")}</tbody>
      </table></div>
      ${filterFieldErrors(["campaign", "defence"], editor.context)}
    </section>
    <section class="fm-quick-section fm-weapon-section">
      <div class="fm-weapon-heading">
        <h4>${deskIcon("weapon")}Weapons and off-hand</h4>
        ${setupToggleTile({
          label: "All weapons", icons: ["grid"], pressed: Boolean(draft.showAllWeapons),
          action: "show-all-weapons", variant: "fm-show-all",
        })}
      </div>
      <div class="fm-play-styles" role="group" aria-label="Play style">
        ${setupPlayStyles(info).map(([style, label, icon]) => setupToggleTile({
          label, icons: [icon], pressed: draft.playStyles.includes(style),
          action: "play-style", attributes: `data-play-style="${style}"`,
        })).join("")}
      </div>
      ${visible.combinations.length ? `<div class="fm-gear-combinations" role="group" aria-label="Weapon combinations">
        ${visible.combinations.map(combination => {
          const [label, weapon, offhand, types] = combination;
          const armour = setupDefences.filter(([type]) => types.includes(type)).map(([, name]) => name);
          return setupToggleTile({
            label, name: draft.armourEdited ? label : label + ": " + armour.join(", "), icons: [weapon, offhand].filter(Boolean).map(name => setupWeaponIcons[name]),
            pressed: setupCombinationSelected(campaign, combination), action: "gear-combination",
            attributes: `data-combination="${setupGearCombinations.indexOf(combination)}"`,
            hint: draft.armourEdited ? "" :
              `<span class="fm-defence-chips" data-combination-armour>${setupDefenceChips(types, true)}</span>`,
          });
        }).join("")}
      </div><p class="fm-help" role="status" data-armour-combination-note>${setupArmourCombinationNote(draft)}</p>` : ""}
      <div class="fm-gear-groups">
        ${visible.weapons.length ? setupGearTiles(editor, "weapons", "Weapon classes", visible.weapons, {}) : ""}
        ${visible.offhand.length ? setupGearTiles(editor, "offhand", "Off-hand", visible.offhand, setupOffhands) : ""}
      </div>
    </section>
    <section class="fm-quick-section fm-salvage-section">
      <h4>${deskIcon("craft")}Salvage and selling</h4>
      <div class="fm-salvage-tiles">
        ${setupToggleTile({
          label: "Salvage: quality and sockets", name: "Salvage: quality and sockets: show gear with quality or sockets",
          icons: ["craft"], pressed: campaign.crafting.action === "show", action: "salvage",
        })}
        ${setupToggleTile({
          label: "Rares for gold", name: "Rares for gold: show other rares to sell", icons: ["currency"],
          pressed: campaign.rares?.action !== "hide", action: "gold-rares",
        })}
      </div>
      <p class="fm-help" role="status" data-early-gold>${esc(setupEarlyGoldNote(campaign))}</p>
      ${filterFieldErrors(["campaign", "crafting", "action"], editor.context)}
      ${filterFieldErrors(["campaign", "rares", "action"], editor.context)}
      ${filterFieldErrors(["campaign", "rares", "all_gear_until"], editor.context)}
    </section>
    ${setupCraftingMarkup(wizard, editor)}
    <details class="fm-group" data-quick-more${more ? " open" : ""}>
      <summary>More options</summary><div class="fm-section-body">
        ${target}
        ${setupField(editor, ["wanted"])}
        <p class="fm-help">Orb of Chance bases, such as Siphoning Wand for Adonia's Ego, are shared settings and also
          apply in the campaign. <button type="button" class="fm-link-button" data-setup="mapping">Edit them in Mapping setup</button></p>
      </div>
    </details></div>`;
}

const setupCraftingPrefix = ["overrides", "crafting_bases"];

// A profile override falls back to the shared crafting base setting, then the shipped default.
function setupCraftingValue(wizard, key, fallback) {
  return mappingValue(wizard, [...setupCraftingPrefix, key], mappingValue(wizard, ["crafting_bases", key], fallback));
}

function setupCraftingFrom(wizard) {
  const from = setupCraftingValue(wizard, "breakpoint_from", "act:4");
  return String(from).replace(/^act:(\d+)$/, "Act $1");
}

function setupCraftingSummary(wizard) {
  return setupCraftingValue(wizard, "breakpoints_in_campaign", true) === false ?
    "Off in the campaign" : "Magic and white bases at item level breakpoints, from " + setupCraftingFrom(wizard);
}

function setupCraftingMarkup(wizard, editor) {
  // Breakpoint crafting bases in the campaign are a profile override of the shared crafting base settings.
  const on = setupCraftingValue(wizard, "breakpoints_in_campaign", true) !== false;
  const from = setupCraftingValue(wizard, "breakpoint_from", "act:4");
  return `<section class="fm-quick-section fm-crafting-section">
    <h4>${deskIcon("craft")}Crafting bases</h4>
    <div class="fm-switch-row">${deskIcon("craft")}<span><strong>Breakpoint bases in the campaign</strong>
      <span data-crafting-summary>${esc(setupCraftingSummary(wizard))}</span></span>
      ${mappingSwitch("Breakpoint bases in the campaign", on, [...setupCraftingPrefix, "breakpoints_in_campaign"])}</div>
    <label class="fm-text-field">Start from<input type="text" value="${esc(from)}" required
      data-mapping-set="${esc(JSON.stringify([...setupCraftingPrefix, "breakpoint_from"]))}"
      aria-label="Breakpoint bases start from" placeholder="act:4"></label>
    <p class="fm-help">Act 4 by default, where the crafting bench opens. Use act:N, a zone name or an area level.</p>
    ${craftingBreakpointMarkup(wizard, setupCraftingPrefix, false)}
    ${filterFieldErrors(setupCraftingPrefix, editor.context)}
  </section>`;
}

// The end of the early all-gear window of Rares for gold (campaign.rares.all_gear_until). The
// default, area level 11, is Freythorn, the zone after The Hunting Grounds.
const setupEarlyGoldDefault = 11;

function setupEarlyGoldSpan(campaign) {
  if (campaign.rares?.action === "hide") return "";
  const until = campaign.rares?.all_gear_until ?? setupEarlyGoldDefault;
  if (String(until) === String(setupEarlyGoldDefault) || String(until).toUpperCase() === "G1_12") {
    return "through The Hunting Grounds";
  }
  return "until " + String(until).replace(/^act:(\d+)$/, "Act $1").replace(/^(\d+)$/, "area level $1");
}

function setupEarlyGoldNote(campaign) {
  const span = setupEarlyGoldSpan(campaign);
  return span ? "Rares for gold also shows every magic and rare item " + span + ", for the first gold." :
    "Rares for gold is off: no early magic and rare items for gold.";
}

function setupCampaignReview(wizard) {
  const { draft, info, preview } = wizard;
  const campaign = draft.document.campaign;
  const gear = [...campaign.weapons, ...campaign.offhand.map(name => setupOffhands[name] || name)];
  const { spell = [], attack = [] } = info.weaponFamilies || {};
  const families = [spell.some(name => campaign.weapons.includes(name)) ? "Spell levels and Spirit" : "",
    attack.some(name => campaign.weapons.includes(name)) ? "Physical damage and attack skill levels" : ""].filter(Boolean);
  const row = (icon, label, value) => `<li>${deskIcon(icon)}<div><strong>${label}</strong><p>${esc(value)}</p></div></li>`;
  const name = draft.target === "active" ? draft.profile : draft.newName;
  const emptyActs = campaign.defence.flatMap(({ allow }, index) => allow.length ? [] : [setupActLabel(info.acts[index])]);
  const warnings = [
    ...(!campaign.weapons.length ? ["No weapons chosen: weapon drops will not be highlighted."] : []),
    ...(emptyActs.length ? ["No armour type selected for " + emptyActs.join(", ") + ". Armour bases can be hidden in those acts."] : []),
  ];
  return `<h4>${esc(preview?.profiles[0]?.plan || name)}</h4>
    ${warnings.length ? `<div class="fm-review-warnings">
      ${warnings.map(message => `<p>${deskIcon("warning")}${esc(message)}</p>`).join("")}
      <button type="button" data-setup="back">Edit gear selections</button>
    </div>` : ""}
    <ul class="fm-review-categories">
      ${gear.length ? row("weapon", "Magic and rare weapons and off-hand", gear.join(", ")) : ""}
      ${families.length ? row("spell", "Weapon affix highlights", families.join(" · ") +
        ". Magic weapons can highlight on the ground. Rare drops are unidentified. Check the shop search or identify the rare to see its affixes.") : ""}
      ${row("craft", "Salvage gear", campaign.crafting.action === "hide" ? "Salvage highlighting off" : "White, magic and rare gear with quality or sockets")}
      ${row("currency", "Other rares for gold", campaign.rares?.action === "hide" ? "Hidden" : "Barely shown")}
      ${setupEarlyGoldSpan(campaign) ? row("currency", "Early gold", "Every magic and rare item " + setupEarlyGoldSpan(campaign)) : ""}
      ${row("craft", "Crafting bases", setupCraftingSummary(wizard))}
      ${row("jewellery", "Jewellery", "Rings and amulets at every rarity")}
      ${row("currency", "Crafting materials", "Always shown · the base filter's tiers highlight valuable drops")}
      ${row("gems", "Uncut gems", "Prominent skill, support and spirit gems")}
      ${row("unique", "Uniques and quest drops", "Always shown")}
    </ul>
    <div class="fm-act-review">${campaign.defence.map(({ allow }, index) =>
      `<div>${deskIcon("armour")}<strong>${esc(setupActLabel(info.acts[index]))}</strong>
        <span class="fm-defence-chips">${setupDefenceChips(allow) || "No armour selected"}</span></div>`).join("")}</div>
    <p class="fm-help">All drops show on the Riverbank.</p>`;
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
  const hide = document.mapping.hide_below ?? "quiet";
  return { ...defaults, mapping: {
    ...defaults.mapping, hide_below: "quiet",
    bands: (document.mapping.bands || []).map(band => ({ ...band, overrides: { hide_below: hide } })),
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
      setupField(editor, [...path, "hide_below"], "Hide drops below") + "</div></details>";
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
  for (const entry of wizard.info.keep || []) { // a draft saved before the list existed has none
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
  const count = cards?.length ? '<details class="fm-group"><summary>' + cards.length +
    (cards.length === 1 ? " stash search" : " stash searches") + "</summary><ul>" + cards.map(card =>
      "<li>" + esc(card.title) + " · " + card.length + " characters</li>").join("") + "</ul></details>" : "";
  return '<section class="fm-field-group"><h4>Stash search changes</h4>' +
    (changes.length ? "<ul>" + changes.map(change => "<li>" + esc(change) + "</li>").join("") + "</ul>" : "") +
    count + "</section>";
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
    esc(card.title) + " · " + card.length + " / " + card.limit + " characters</p><code>" + esc(card.regex) + "</code></div>").join("") +
    (exact && wizard.search.cards.length > 1 ? "<p>Exact percentage floors are retained across " +
      wizard.search.cards.length + " search cards.</p>" : "") +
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

const mappingCollectables = [
  ["breach", "Breach ring bases", "jewellery"], ["jewels", "Jewels", "gems"],
  ["crafting", "Exceptional and ilvl 82 bases", "craft"], ["reroll", "Boot reroll bases", "armour"],
  ["atlas", "Tablets and waystones", "waystones"], ["relics", "Sekhema relics", "quest"],
  ["high_tier", "High-tier magic and rares", "weapon"],
];

function mappingSetupMax(wizard) {
  return filterSchemaAt(wizard.metadata.schemas.shared, ["mapping", "waystones", "min_tier"])?.maximum ?? 16;
}

function mappingSetupBands(mapping, max) {
  const rows = [];
  let from = 1;
  for (const band of mapping.bands ?? []) {
    if (band.from > from) rows.push({ from, to: band.from, overrides: {} });
    from = band.to ?? max + 1;
    rows.push({ ...band, to: from });
  }
  if (from <= max) rows.push({ from, to: max + 1, overrides: {} });
  return rows;
}

function mappingSetupSettings(document, band) {
  return {
    hide_below: band.overrides.hide_below ?? document.mapping.hide_below ?? "quiet",
    waystones: band.overrides.waystones ?? document.mapping.waystones,
  };
}

function mappingSetupTierLabel(from, to) {
  return to === from + 1 ? "T" + from : "T" + from + "–" + (to - 1);
}

function mappingWaystoneLabel(value) {
  if (value?.min_tier != null) return "T" + value.min_tier + "+";
  const offset = value?.relative_to_current ?? -1;
  return "Current map tier" + (offset < 0 ? " − " + -offset : offset > 0 ? " + " + offset : "");
}

function mappingBandMarkup(wizard, band, index) {
  const { draft, info } = wizard;
  const offset = info.areaOffset ?? 64;
  const { hide_below: hide, waystones } = mappingSetupSettings(draft.document, band);
  const first = offset + band.from;
  const levels = band.to === band.from + 1 ? first : first + "–" + (offset + band.to - 1);
  const label = mappingSetupTierLabel(band.from, band.to);
  const suggested = band.from < 14 && band.to === 16;
  return `<section class="fm-mapping-band">
    <div class="fm-band-title"><h5>${deskIcon("waystones")}${label} · Area ${levels}</h5>
      <span>${info.modUnlocks ? (info.modUnlocks[first] ?? 0) + " mod tiers unlock" : "RePoE counts unavailable"}${first === 80 ?
        " · ilvl 82 drops" : ""}</span></div>
    <label>Hide drops
      ${mappingChoiceSelect(info.hideLevels, hide, `data-mapping="hide" data-band="${index}" aria-label="${label} hide drops below"`)}</label>
    <label>Lowest waystone
      <select data-mapping="waystone" data-band="${index}" aria-label="${label} lowest waystone">
        <option value="">${mappingWaystoneLabel({ relative_to_current: waystones?.relative_to_current ??
          draft.document.mapping.waystones?.relative_to_current ?? -1 })}</option>
        ${Array.from({ length: mappingSetupMax(wizard) }, (_, i) => i + 1).map(tier =>
          `<option value="${tier}"${waystones?.min_tier === tier ? " selected" : ""}>Tier ${tier}</option>`).join("")}
      </select></label>
    ${suggested ? `<button type="button" class="fm-band-suggestion" data-setup="mapping-suggestion" data-band="${index}">Start new band at T14</button>` : ""}
  </section>`;
}

function mappingBandEdges(wizard, rows) {
  // Band edges change rarely, so they sit behind one disclosure instead of on every band.
  const open = wizard.openSetupGroups?.has("band-edges") ? " open" : "";
  return `<details class="fm-group fm-band-layout" data-setup-group="band-edges"${open}>
    <summary>Change band edges</summary><div class="fm-band-edge-rows">${rows.map((band, index) => {
      const label = mappingSetupTierLabel(band.from, band.to);
      const next = rows[index + 1];
      const options = (end, make) => Array.from({ length: end - band.from - 1 }, (_, i) => make(i + band.from + 1)).join("");
      if (!next && band.to <= band.from + 1) return "";
      return `<div class="fm-band-edges"><strong>${label}</strong>
        ${next ? `<select data-mapping="edge" data-band="${index}" aria-label="${label} end tier">${options(next.to, edge =>
          `<option value="${edge}"${edge === band.to ? " selected" : ""}>Ends at T${edge - 1}</option>`)}</select>` : ""}
        ${band.to > band.from + 1 ? `<select data-mapping="split" data-band="${index}" aria-label="Split ${label}"><option value="">Split band…</option>${options(band.to, split =>
          `<option value="${split}">New band at T${split}</option>`)}</select>` : ""}</div>`;
    }).join("")}</div></details>`;
}

function setupMappingMarkup(wizard, editor) {
  const { draft, info } = wizard;
  const mapping = draft.document.mapping;
  if (draft.step === 0) {
    const rows = mappingSetupBands(mapping, mappingSetupMax(wizard));
    return `<div class="fm-switch-row">${deskIcon("currency")}<span><strong>${esc(filterLabel("early_league"))}</strong>
        ${esc(filterHelp.early_league)}</span>${mappingSwitch(filterLabel("early_league"),
          mappingValue(wizard, ["early_league"], true) !== false, ["early_league"])}</div>
      ${info.leagueAge ? `<p class="fm-help">${esc(info.leagueAge.league)}: day ${esc(info.leagueAge.day)}.
        Early pricing has lasted about two to three weeks.</p>` : ""}
      <p class="fm-help">Drops take the level of their tier in the base filter. In each band, drops below
      the chosen level are hidden; Uniques, Runes, Soul Cores and other always-shown types never are.</p>
      <label>Sound, beam and minimap icon from
        ${mappingChoiceSelect(info.signalLevels, draft.document.signals_from ?? "wanted",
          'data-mapping="signals" aria-label="Sound, beam and minimap icon from"')}</label>
      <div class="fm-mapping-bands">${rows.map((band, index) => mappingBandMarkup(wizard, band, index)).join("")}</div>
      ${mappingBandEdges(wizard, rows)}
      ${filterFieldErrors(["mapping", "bands"], editor.context)}`;
  }
  const more = ["wanted", "keep"].some(key => wizard.openSetupGroups?.has(key)) ||
    editor.context.errors.some(({ path }) => path[0] === "wanted" || path[1] === "keep_search");
  return `<div class="fm-mapping-loot">
    <div class="fm-category-grid">${mappingCategories(wizard, editor).map(card => mappingCard(wizard, editor, card)).join("")}</div>
    <details class="fm-group" data-setup-group="more"${more || wizard.openSetupGroups?.has("more") ? " open" : ""}>
      <summary>More options</summary><div class="fm-section-body">
      <details class="fm-group" data-setup-group="wanted"${wizard.openSetupGroups?.has("wanted") ? " open" : ""}>
        <summary>Wanted items</summary><div class="fm-section-body">${setupField(editor, ["wanted"])}</div></details>
      <details class="fm-group" data-setup-group="keep"${wizard.openSetupGroups?.has("keep") ? " open" : ""}>
        <summary>Keep search settings</summary><div class="fm-section-body">${setupKeepMarkup(wizard, editor)}</div></details>
    </div></details>
  </div>`;
}

const mappingLevels = ["quiet", "on_the_way", "notable", "detour", "valuable", "wanted", "top"];
const mappingRarities = ["Normal", "Magic", "Rare", "Unique"];
const mappingJewelleryClasses = ["Rings", "Amulets", "Belts"];
const mappingAlwaysShow = [
  ["quest", "Quest items", "quest"], ["jewels", "Jewels", "gems"], ["tablets", "Tablets", "waystones"],
  ["socketables", "Runes, Soul Cores and Talismans", "rune"], ["uncut_gems", "Uncut gems", "gems"],
  ["uniques", "Uniques", "unique"],
];
const mappingResistances = ["Fire", "Cold", "Lightning"].map(name => "+#% to " + name + " Resistance");
// Presets reuse the shipped modifier catalogue by archetype; life and resistances add plain suffixes.
const mappingModPresets = [
  ["caster", "Caster", "spell"], ["attack", "Attack", "weapon"], ["minion", "Minion", "staff"],
  ["defence", "Spirit, life and mana", "armour"], ["resists", "Life and resistances", "shield"],
];

function mappingPresetMods(wizard, key) {
  if (key !== "resists") {
    const byModifier = new Map();
    for (const mod of [...wizard.metadata.defaults.jewellery?.wanted_mods ?? [],
      ...wizard.draft.baseShared?.jewellery?.wanted_mods ?? []]) {
      if (mod.archetype === key) byModifier.set(mappingModKey(mod), mod);
    }
    return [...byModifier.values()];
  }
  const resist = text => ({ text, min_tier: 2 });
  return [
    ...[...mappingResistances, "+#% to all Elemental Resistances", "+#% to Chaos Resistance"]
      .flatMap(text => ["Rings", "Amulets"].map(item => ({ class: item, ...resist(text) }))),
    { class: "Amulets", text: "+# to maximum Life", min_tier: 2 },
    { class: "Belts", text: "+# to maximum Life", min_tier: 2 },
    ...[...mappingResistances, "+#% to Chaos Resistance"].map(text => ({ class: "Belts", ...resist(text) })),
  ];
}

function mappingModKey(mod) {
  return JSON.stringify([mod.class, mod.text.toLowerCase(), mod.source ?? "ordinary"]);
}

function mappingPresetState(wizard, key) {
  // "true": this draft added the preset and can take it out again. "saved": the list already
  // holds every entry, so there is nothing the preset could remove without deleting saved work.
  if (wizard.draft.presetActive?.includes(key)) return "true";
  const keys = path => new Set((filterGet(path === "saved" ? wizard.draft.initialDocument : wizard.draft.document,
    ["jewellery", "wanted_mods"]) ?? filterGet(wizard.metadata.defaults, ["jewellery", "wanted_mods"]) ?? []).map(mappingModKey));
  const present = keys("current"), saved = keys("saved");
  const mods = mappingPresetMods(wizard, key).map(mappingModKey);
  if (mods.length && mods.every(modKey => saved.has(modKey) && present.has(modKey))) return "saved";
  return mods.some(modKey => present.has(modKey)) ? "mixed" : "false";
}

function mappingValue(wizard, path, fallback) {
  return filterGet(wizard.draft.document, path) ?? filterGet(wizard.metadata.defaults, path) ?? fallback;
}

function mappingSetValue(wizard, path, value, fallback) {
  // Cards change the shared value only. Band overrides stay as saved and the card summary names them.
  const { document, initialDocument } = wizard.draft;
  const initial = filterGet(initialDocument, path);
  const sameMembers = Array.isArray(value) && Array.isArray(initial) && value.length === initial.length &&
    value.every(item => initial.some(other => setupEqual(item, other)));
  if (initial !== undefined && (sameMembers || setupEqual(value, initial))) value = structuredClone(initial);
  if (initial === undefined && setupEqual(value, filterGet(wizard.metadata.defaults, path) ?? fallback)) {
    // Back to the starting value: drop the key and any parent this draft created, so the document matches again.
    const parents = [];
    let node = document;
    for (const key of path.slice(0, -1)) {
      if (!node?.[key] || typeof node[key] !== "object") return;
      parents.push([node, key]);
      node = node[key];
    }
    delete node[path.at(-1)];
    for (let index = parents.length - 1; index >= 0; index--) {
      const [parent, key] = parents[index];
      if (Object.keys(parent[key]).length || filterGet(initialDocument, path.slice(0, index + 1)) !== undefined) break;
      delete parent[key];
    }
    return;
  }
  const parent = path.slice(0, -1).reduce((node, key) => node[key] ??= {}, document);
  parent[path.at(-1)] = value;
}

function mappingBandsDiffering(wizard, paths) {
  const document = wizard.draft.document;
  const max = mappingSetupMax(wizard);
  const labels = (document.mapping.bands ?? []).filter(band => paths.some(path => {
    const override = filterGet(band.overrides, path.slice(1));
    return override !== undefined && !setupEqual(override, mappingValue(wizard, path));
  })).map(band => mappingSetupTierLabel(band.from, band.to ?? max + 1));
  return labels.length ? labels.join(", ") + (labels.length === 1 ? " differs" : " differ") : "";
}

function mappingErrors(editor, prefix) {
  return editor.context.errors.filter(({ path }) => prefix.every((key, index) => String(path[index]) === String(key)));
}

function mappingSwitch(label, on, path, fallback = true) {
  return `<button type="button" role="switch" class="fm-switch" data-setup="mapping-switch" data-fallback="${fallback}"
    data-path="${esc(JSON.stringify(path))}" aria-checked="${on}" aria-label="${esc(label)}"><span></span></button>`;
}

function mappingLevelSelect(wizard, path, label, fallback) {
  const value = mappingValue(wizard, path, fallback);
  return `<label class="fm-level-field">${esc(label)}<select data-mapping-set="${esc(JSON.stringify(path))}">${mappingLevels.map(level =>
    `<option value="${level}"${level === value ? " selected" : ""}>${esc(mappingLevelLabel(wizard, level))}</option>`).join("")}
    </select></label>`;
}

function mappingChoiceTiles(wizard, path, label, values, labels = {}, fallback = []) {
  const current = mappingValue(wizard, path, fallback);
  return `<div class="fm-choice-tiles" role="group" aria-label="${esc(label)}">${values.map(value => setupToggleTile({
    label: labels[value] ?? String(value), name: label + ": " + (labels[value] ?? value), pressed: current.includes(value),
    action: "mapping-list", attributes: `data-path="${esc(JSON.stringify(path))}" data-value="${esc(JSON.stringify(value))}"`,
  })).join("")}</div>`;
}

function mappingSelect(wizard, path, label, options, fallback) {
  const value = mappingValue(wizard, path, fallback);
  return `<label class="fm-level-field">${esc(label)}<select data-mapping-set="${esc(JSON.stringify(path))}">${options.map(([option, name]) =>
    `<option value="${esc(option)}"${option === value ? " selected" : ""}>${esc(name)}</option>`).join("")}
    </select></label>`;
}

// The late map settings: rares by size, the large Gold stack, low tier socketables and small currency stacks.
const mappingLateFields = ["small_rares", "big_rares", "gold_large_stack", "socketables_hide_below", "orb_min_stack",
  "splinter_min_stack"];
const mappingRareActions = [["quiet", "Barely shown"], ["hide", "Hidden"]];

function mappingLateSummary(wizard) {
  const value = (key, fallback) => mappingValue(wizard, ["mapping", key], fallback);
  const rare = key => value(key, "quiet") === "hide" ? "hidden" : "quiet";
  const socketables = value("socketables_hide_below", "quiet");
  const orbs = value("orb_min_stack", 1), splinters = value("splinter_min_stack", 1);
  return [
    "Small rares " + rare("small_rares"), "big rares " + rare("big_rares"),
    "large Gold " + value("gold_large_stack", mappingValue(wizard, ["gold", "large_stack"], 500)) + "+",
    socketables === "quiet" ? "" : "socketables hidden " + mappingHideWords(wizard.info, socketables),
    orbs > 1 ? "Transmutation and Augmentation below " + orbs + " hidden" : "",
    splinters > 1 ? "splinters below " + splinters + " hidden" : "",
  ].filter(Boolean).join(" · ");
}

function mappingLateMarkup(wizard) {
  const field = key => ["mapping", key];
  return `<p class="fm-help">Rares are picked up to sell for gold. A small rare takes at most 4 inventory cells:
      rings, amulets, belts, gloves, boots, helmets, wands, daggers, claws, spears, staves and talismans. Anything
      bigger, such as body armours, one-handed maces, axes and swords, foci, shields, bows and two-handed weapons, is big.
      Rules that show a rare for a better reason still win.</p>
    ${mappingSelect(wizard, field("small_rares"), "Small rares", mappingRareActions, "quiet")}
    ${mappingSelect(wizard, field("big_rares"), "Big rares", mappingRareActions, "quiet")}
    ${mappingNumber(wizard, field("gold_large_stack"), "Large Gold stack", 1, 1000000,
      mappingValue(wizard, ["gold", "large_stack"], 500))}
    <p class="fm-help">Smaller Gold stacks go quiet and then hidden at the tiers the Gold settings name.</p>
    ${mappingSelect(wizard, field("socketables_hide_below"), "Hide Runes, Soul Cores and Talismans",
      mappingLevels.map(level => [level, mappingHideLabel(wizard.info, level)]), "quiet")}
    ${mappingNumber(wizard, field("orb_min_stack"), "Smallest Transmutation and Augmentation stack shown", 1, 100, 1)}
    ${mappingNumber(wizard, field("splinter_min_stack"), "Smallest splinter stack shown", 1, 100, 1)}
    <p class="fm-help">These values apply to every band. The shipped bands from T11 on hide big rares, Runes, Soul Cores
      and Talismans the base filter tiers below notable, single Transmutation and Augmentation orbs and splinter stacks
      below 5, and raise the large Gold stack to 1000 (T11 to T14) and 2000 (T15 and T16). Your own currency
      always-show entries still show.</p>`;
}

function mappingNumber(wizard, path, label, min, max, fallback) {
  return `<label class="fm-number-field">${esc(label)}<input type="number" min="${min}" max="${max}" step="1" required
    value="${esc(mappingValue(wizard, path, fallback))}" data-mapping-set="${esc(JSON.stringify(path))}"></label>`;
}

function mappingList(items, empty = "None") {
  return items.length ? items.join(", ") : empty;
}

function mappingLevelLabel(wizard, level) {
  return wizard.metadata.signal?.names?.[level] ?? filterLabel(level);
}

function mappingCategorySummaries(wizard) {
  const value = (path, fallback) => mappingValue(wizard, path, fallback);
  const on = key => value(["mapping", "collectables", key], true) !== false;
  const tiers = key => [...value(["mapping", key + "_tiers"], [])].sort((a, b) => a - b);
  const mods = value(["jewellery", "wanted_mods"], []);
  const chance = value(["chance_bases", "always_include"], []);
  const always = value(["mapping", "always_show"], {});
  const sizes = value(["relics", "hide_non_unique_sizes"], []);
  const rows = mappingSetupBands(wizard.draft.document.mapping, mappingSetupMax(wizard));
  const floors = rows.map(band => mappingSetupTierLabel(band.from, band.to) + " " +
    mappingHideWords(wizard.info, mappingSetupSettings(wizard.draft.document, band).hide_below));
  const spell = wizard.draft.document.mapping.spell_levels ?? 0;
  const magic = tiers("magic"), rare = tiers("rare");
  return {
    gear: !on("high_tier") ? "Off: no unidentified tier highlights" :
      [magic.length ? "Magic tier " + magic.join(", ") : "", rare.length ? "Rare tier " + rare.join(", ") : "",
        spell ? "+" + spell + " spell levels" : ""].filter(Boolean).join(" · ") || "No unidentified tiers picked",
    jewellery: mappingJewelleryClasses.map(name => name + " " + mods.filter(mod => mod.class === name).length)
      .join(" · ") + " modifiers" + (on("breach") ? " · Breach ring bases shown" : " · Breach ring bases off"),
    relics: !on("relics") ? "Off in maps" : mappingList(value(["relics", "rarities"], mappingRarities)) +
      (sizes.length ? " · hides non-unique " + sizes.join(", ") + "-cell relics" : ""),
    chance: chance.length ? chance.length + " bases: " + chance.slice(0, 2).map(row => row.base + " → " + row.unique).join(", ") +
      (chance.length > 2 ? ", …" : "") : "No curated bases",
    always: mappingAlwaysShow.filter(([key]) => always[key] !== false).length + " of " + mappingAlwaysShow.length +
      " never hidden",
    currency: "Hidden: " + floors.join(" · "),
    atlas: !on("atlas") ? "Waystones and tablets stay quiet" : "Tablets: " + mappingList(value(["mapping", "tablets", "rarities"], [])),
    jewels: !on("jewels") ? "Off in maps" : "Magic: " + mappingLevelLabel(wizard, value(["jewels", "levels", "Magic"], "on_the_way")) +
      " · Rare: " + mappingLevelLabel(wizard, value(["jewels", "levels", "Rare"], "detour")),
    crafting: !on("crafting") ? "Off in maps" : "Item level " + value(["crafting_bases", "min_item_level"], 82) + "+ bases" +
      (wizard.draft.document.mapping.exceptional ? " · Quality above 20%" : "") + " · " + craftingBreakpointSummary(wizard, ["crafting_bases"]) +
      (value(["crafting_bases", "hide_below_top", "classes"], []).length ?
        " · below top breakpoint hidden for " + value(["crafting_bases", "hide_below_top", "classes"], []).length + " classes" : ""),
    reroll: !on("reroll") ? "Off in maps" : "Boots item level 65+, 82+ from T16",
    late: mappingLateSummary(wizard),
  };
}

function mappingCategories(wizard, editor) {
  const value = (path, fallback) => mappingValue(wizard, path, fallback);
  const collectable = (key, label) => ({ label, path: ["mapping", "collectables", key] });
  const mapped = (...keys) => keys.map(key => ["mapping", ...key.split(".")]);
  const relicMax = filterSchemaAt(wizard.metadata.schemas.shared, ["relics", "hide_non_unique_sizes"])?.maximum ?? 8;
  const spell = wizard.draft.document.mapping.spell_levels ?? 0;
  return [
    { key: "gear", icon: "weapon", title: "Magic and rare gear", toggle: collectable("high_tier", "Gear highlights"),
      errors: [["mapping", "magic_tiers"], ["mapping", "rare_tiers"], ["mapping", "magic_level"], ["mapping", "rare_level"]],
      bands: mapped("collectables.high_tier", "magic_tiers", "rare_tiers", "magic_level", "rare_level", "spell_levels"),
      body: `<p class="fm-help">Unidentified items show an Item Tier from 1 to 5. Higher tiers roll better modifiers.</p>
        ${["magic", "rare"].map(key => `<div class="fm-tier-picker"><h6>${key === "magic" ? "Magic" : "Rare"}</h6>
          ${mappingChoiceTiles(wizard, ["mapping", key + "_tiers"], (key === "magic" ? "Magic" : "Rare") + " unidentified tiers",
            [1, 2, 3, 4, 5], { 1: "T1", 2: "T2", 3: "T3", 4: "T4", 5: "T5" })}
          ${mappingLevelSelect(wizard, ["mapping", key + "_level"], "Highlight", "detour")}</div>`).join("")}
        <label class="fm-number-field">Spell skill levels<input type="number" min="0" max="10" step="1" value="${spell}"
          data-mapping="spell" aria-label="Minimum spell skill levels"></label>
        <p class="fm-help">Wands, staves, sceptres and amulets with at least this many spell levels. Zero keeps the existing highlights.</p>` },
    { key: "jewellery", icon: "jewellery", title: "Rings, amulets and belts",
      errors: [["jewellery"]], bands: mapped("collectables.breach"), body: mappingJewelleryMarkup(wizard) },
    { key: "relics", icon: "relic", title: "Sekhema relics", toggle: collectable("relics", "Relic highlights"),
      errors: [["relics"]], bands: mapped("collectables.relics"),
      body: `${mappingChoiceTiles(wizard, ["relics", "rarities"], "Relic rarities shown", mappingRarities, {}, mappingRarities)}
        <h6>Hide non-unique relics of this size</h6>
        ${mappingChoiceTiles(wizard, ["relics", "hide_non_unique_sizes"], "Hide non-unique relics by cells",
          Array.from({ length: relicMax }, (_, i) => i + 1), Object.fromEntries(Array.from({ length: relicMax }, (_, i) =>
            [i + 1, i + 1 + (i ? " cells" : " cell")])))}
        <p class="fm-help">3 cells covers Amphora and Tapestry relics. None are hidden by default. Unique relics and valuable relics always show.</p>` },
    { key: "chance", icon: "unique", title: "Valuable bases", errors: [["chance_bases"]], body: mappingChanceMarkup(wizard) },
    { key: "always", icon: "ready", title: "Always visible", errors: [["mapping", "always_show"]], inline: true,
      bands: mappingAlwaysShow.map(([key]) => ["mapping", "always_show", key]),
      body: `<div class="fm-switch-rows">${mappingAlwaysShow.map(([key, label, icon]) => `<div class="fm-switch-row">
        ${deskIcon(icon)}<span>${esc(label)}</span>${mappingSwitch(label + " always visible",
          value(["mapping", "always_show", key], true) !== false, ["mapping", "always_show", key])}</div>`).join("")}</div>` },
    { key: "currency", icon: "currency", title: "Currency", errors: [["mapping", "currency"]], inline: true,
      bands: mapped("hide_below"),
      body: `<p class="fm-help">Currency, Omens, runes and fragments take their level from the base filter's tiers.</p>
        <button type="button" data-setup="back" class="fm-link-button">Change hidden levels and signals</button>` },
    { key: "atlas", icon: "waystones", title: "Waystones and tablets", toggle: collectable("atlas", "Waystone and tablet highlights"),
      errors: [["mapping", "tablets"]], bands: mapped("collectables.atlas", "tablets.rarities"),
      body: `${mappingChoiceTiles(wizard, ["mapping", "tablets", "rarities"], "Tablet rarities shown", mappingRarities.slice(0, -1))}
        <p class="fm-help">The lowest waystone is set per band on the previous step.</p>` },
    { key: "jewels", icon: "gems", title: "Jewels", toggle: collectable("jewels", "Jewel highlights"), errors: [["jewels"]],
      bands: mapped("collectables.jewels"),
      body: mappingLevelSelect(wizard, ["jewels", "levels", "Magic"], "Magic jewels", "on_the_way") +
        mappingLevelSelect(wizard, ["jewels", "levels", "Rare"], "Rare jewels", "detour") },
    { key: "crafting", icon: "craft", title: "Crafting bases", toggle: collectable("crafting", "Crafting base highlights"),
      errors: [["crafting_bases"], ["mapping", "exceptional"]], bands: mapped("collectables.crafting", "exceptional"),
      body: `<div class="fm-switch-rows"><div class="fm-switch-row">${deskIcon("armour")}<span>Quality above 20%</span>
        ${mappingSwitch("Quality above 20%", Boolean(wizard.draft.document.mapping.exceptional), ["mapping", "exceptional"], false)}</div></div>
        <p class="fm-help">Gear with more sockets than its class normally takes always shows at the top level, in the
          campaign and in maps, on any base and at any item level.</p>
        ${mappingNumber(wizard, ["crafting_bases", "min_item_level"], "Minimum item level", 1, 100, 82)}
        ${craftingBreakpointMarkup(wizard, ["crafting_bases"], true)}` },
    { key: "reroll", icon: "armour", title: "Boot reroll bases", toggle: collectable("reroll", "Boot reroll bases"),
      bands: mapped("collectables.reroll") },
    { key: "late", icon: "maps", title: "Quieter late maps", errors: mappingLateFields.map(key => ["mapping", key]),
      bands: mapped(...mappingLateFields), body: mappingLateMarkup(wizard) },
  ];
}

function mappingCardSummary(wizard, card, summaries) {
  const differs = mappingBandsDiffering(wizard, card.bands ?? []);
  return summaries[card.key] + (differs ? " · " + differs : "");
}

function mappingCard(wizard, editor, card) {
  const summary = mappingCardSummary(wizard, card, mappingCategorySummaries(wizard));
  const errors = (card.errors ?? []).flatMap(path => mappingErrors(editor, path));
  const on = card.toggle ? mappingValue(wizard, card.toggle.path, true) !== false : true;
  const id = "cat-" + card.key;
  const open = errors.length || wizard.openSetupGroups?.has(id) ? " open" : "";
  const body = card.body ? card.inline ? `<div class="fm-category-body">${card.body}</div>` :
    `<details class="fm-category-more" data-setup-group="${id}"${open}><summary>Settings</summary>
      <div class="fm-category-body">${card.body}</div></details>` : "";
  return `<section class="fm-category${on ? "" : " fm-category-off"}" data-category="${card.key}">
    <div class="fm-category-head">${deskIcon(card.icon)}<div><h5>${esc(card.title)}</h5>
      <p class="fm-category-summary" data-category-summary="${card.key}">${esc(summary)}</p></div>
      ${card.toggle ? mappingSwitch(card.toggle.label, on, card.toggle.path) : ""}</div>
    ${body}${[...new Set(errors.map(error => error.message))].map(message => `<p class="fm-error">${esc(message)}</p>`).join("")}
  </section>`;
}

function mappingJewelleryMarkup(wizard) {
  const mods = mappingValue(wizard, ["jewellery", "wanted_mods"], []);
  const bases = mappingValue(wizard, ["jewellery", "bases"], {});
  const classes = [...new Set([...mappingJewelleryClasses, ...mods.map(mod => mod.class)])];
  const counts = [["on_the_way", "Pick up"], ["detour", "Detour"], ["wanted", "Wanted"]];
  return `<h6>Presets</h6><div class="fm-preset-tiles" role="group" aria-label="Modifier presets">${mappingModPresets.map(([key, label, icon]) => {
    const state = mappingPresetState(wizard, key);
    return setupToggleTile({ label, name: label + (state === "saved" ? ": already in your list" : ""), icons: [icon],
      pressed: state === "saved" ? "true" : state, action: "mod-preset",
      attributes: `data-preset="${key}"${state === "saved" ? " disabled" : ""}` });
  }).join("")}</div>
    <p class="fm-help">A preset adds its modifiers. Switching it off removes only what it added. Presets your saved list already holds are marked as included.</p>
    <h6>Breach ring bases</h6>
    <div class="fm-switch-rows"><div class="fm-switch-row">${deskIcon("jewellery")}<span>Show Breach Ring, Refined Breach Ring and Mnemonic Ring drops</span>
      ${mappingSwitch("Breach ring bases", mappingValue(wizard, ["mapping", "collectables", "breach"], true) !== false,
        ["mapping", "collectables", "breach"])}</div></div>
    <div class="fm-level-grid">${Object.keys(bases).map(name =>
      mappingLevelSelect(wizard, ["jewellery", "bases", name], name, "on_the_way")).join("")}</div>
    <h6>Matching modifiers needed</h6><div class="fm-count-grid">${counts.map(([level, label]) =>
      mappingNumber(wizard, ["jewellery", "counts", level], label, 1, 6, { on_the_way: 1, detour: 2, wanted: 3 }[level])).join("")}</div>
    ${classes.map(name => {
      const rows = mods.map((mod, index) => [mod, index]).filter(([mod]) => mod.class === name);
      const id = "mods-" + name;
      return `<details class="fm-group fm-mod-group" data-setup-group="${esc(id)}"${wizard.openSetupGroups?.has(id) ? " open" : ""}>
        <summary>${esc(name)} · ${rows.length} ${rows.length === 1 ? "modifier" : "modifiers"}</summary>
        <div class="fm-mod-rows">${rows.length ? `<div class="fm-mod-row fm-mod-head" aria-hidden="true"><span>Modifier</span>
          <span>Best tiers</span><span>Flags</span></div>` : ""}${rows.map(([mod, index]) => `<div class="fm-mod-row">
          <textarea rows="1" required data-mod-index="${index}" data-mod-field="text" title="${esc(mod.text)}"
            aria-label="${esc(name)} modifier text" placeholder="e.g. +#% to Fire Resistance">${esc(mod.text)}</textarea>
          <input type="number" min="1" max="20" step="1" required value="${mod.min_tier ?? 1}"
            data-mod-index="${index}" data-mod-field="min_tier" aria-label="${esc(mod.text || name + " modifier")} best tiers">
          <div class="fm-mod-flags">
          <label class="fm-mod-flag"><input type="checkbox" data-mod-index="${index}" data-mod-field="chase"${mod.chase ? " checked" : ""}>Chase</label>
          ${name === "Rings" ? `<label class="fm-mod-flag"><input type="checkbox" data-mod-index="${index}" data-mod-field="breach"${mod.source === "breach" ? " checked" : ""}>Breach</label>` : ""}</div>
          <button type="button" data-setup="mod-remove" data-mod-index="${index}" aria-label="Remove ${esc(mod.text || name + " modifier")}">×</button>
        </div>`).join("")}
        <button type="button" data-setup="mod-add" data-mod-class="${esc(name)}">Add ${esc(name.toLowerCase().replace(/s$/, ""))} modifier</button></div>
      </details>`;
    }).join("")}
    <p class="fm-help">Use # for numbers and * for any text. Best tiers 1 means only the top tier. Chase modifiers are wanted on their own. Breach modifiers are looked for on Breach rings.</p>`;
}

function mappingChanceUnique(wizard, name) {
  const wanted = String(name ?? "").trim().toLowerCase();
  return wanted ? (wizard.uniques ?? []).find(unique => unique.name.toLowerCase() === wanted) : undefined;
}

function mappingChanceTitle(row) {
  return (row.base || "Base") + " → " + (row.unique || "Target unique");
}

function mappingChanceOptions(wizard) {
  return (wizard.uniques ?? []).filter(unique => unique.chanceable).map(unique =>
    `<option value="${esc(unique.name)}">${esc(unique.base)}</option>`).join("");
}

function mappingChanceStatus(wizard) {
  if (!wizard.uniques) return "Loading the unique list…";
  if (wizard.uniquesReady === false) {
    return "The unique list is not ready yet. It is built the first time a filter compiles. Manual base entry still works.";
  }
  return wizard.uniques.length ? "" : "The unique list is unavailable. Type the base and unique yourself.";
}

function mappingChanceNote(wizard, row, index) {
  const match = mappingChanceUnique(wizard, row.unique);
  if (!match) return "";
  if (!match.chanceable) {
    return `<p class="fm-error">${esc(match.name)} drops only from ${esc(match.restrictedSource)}, so chancing its base cannot make it.</p>`;
  }
  return row.base?.trim().toLowerCase() === match.base.toLowerCase() ? "" :
    `<p class="fm-help">${esc(match.name)} uses ${esc(match.base)}.
      <button type="button" class="fm-link-button" data-setup="chance-fill" data-chance-index="${index}">Use ${esc(match.base)}</button></p>`;
}

function mappingChanceMarkup(wizard) {
  const rows = mappingValue(wizard, ["chance_bases", "always_include"], []);
  return `<p class="fm-help">Type the unique you want and its base fills in, or type a base yourself. The filter shows
    Normal, uncorrupted items of each base, in the campaign and in maps alike.
    Uniques that drop only from a boss or encounter cannot be made with an Orb of Chance and are not suggested.</p>
    <p class="fm-help" data-chance-status>${esc(mappingChanceStatus(wizard))}</p>
    <datalist id="setup-chance-uniques">${mappingChanceOptions(wizard)}</datalist>
    <div class="fm-chance-rows">${rows.map((row, index) => {
      return `<div class="fm-chance-row"><p class="fm-chance-title" data-chance-title="${index}">${esc(mappingChanceTitle(row))}</p>
      ${[["unique", "Target unique"], ["base", "Base"], ["note", "Note"]].map(([field, label]) =>
        `<label>${label}<input type="text"${field === "note" ? "" : " required"} value="${esc(row[field] ?? "")}"
          data-chance-index="${index}" data-chance-field="${field}"${field === "unique" ?
            ' list="setup-chance-uniques" autocomplete="off" placeholder="Search uniques"' : ""}></label>`).join("")}
      <button type="button" data-setup="chance-remove" data-chance-index="${index}" aria-label="Remove ${esc(row.base || "base")}">×</button>
      <div class="fm-chance-note" data-chance-note="${index}">${mappingChanceNote(wizard, row, index)}</div></div>`;
    }).join("")}</div>
    <div class="fm-controls"><button type="button" data-setup="chance-add">Add base</button>
      <button type="button" data-setup="chance-reset">Restore defaults</button></div>`;
}

const craftingRanks = [["preferred", "Your classes"], ["other", "Other classes"]];
const craftingDefaultLevels = { preferred: { Magic: "valuable", Normal: "detour" }, other: { Magic: "valuable", Normal: "detour" } };
const craftingDefaultHide = ["Body Armours", "Helmets", "Gloves", "Boots", "Shields", "Bucklers", "Foci", "Rings", "Amulets"];
const craftingHideClasses = ["Body Armours", "Boots", "Gloves", "Helmets", "Shields", "Bucklers", "Foci", "Rings", "Amulets", "Belts",
  "Wands", "Staves", "Sceptres", "Bows", "Crossbows", "Quarterstaves", "Spears", "One Hand Maces", "Two Hand Maces", "Talismans"];

function craftingBreakpointSummary(wizard, prefix) {
  const classes = mappingValue(wizard, [...prefix, "breakpoints"], []).length;
  if (!classes) return "No breakpoint bases";
  const levels = mappingValue(wizard, [...prefix, "breakpoint_levels"], craftingDefaultLevels);
  const magic = levels.preferred?.Magic ?? craftingDefaultLevels.preferred.Magic;
  return "Breakpoint bases for " + classes + " classes, magic " + mappingLevelLabel(wizard, magic) +
    ", keeping " + mappingValue(wizard, [...prefix, "keep_per_family"], 2) + " per family";
}

function craftingBreakpointList(wizard, hideClasses) {
  // The breakpoints come from the game data: each one is an item level where a key modifier gains a tier.
  const table = wizard.info?.craftingBreakpoints ?? {};
  const names = Object.keys(table);
  if (!names.length) return '<p class="fm-help">Breakpoints appear once the game data is installed.</p>';
  return names.map(name => {
    const points = table[name];
    const top = points.at(-1);
    const id = "breakpoints-" + name;
    return `<details class="fm-group fm-mod-group" data-setup-group="${esc(id)}"${wizard.openSetupGroups?.has(id) ? " open" : ""}>
      <summary>${esc(name)} · ${points.map(point => point.level).join(", ")}${hideClasses.includes(name) ? " · hides below " + top.level : ""}</summary>
      <ul class="fm-breakpoint-list">${points.map(point => `<li><strong>${point.level}</strong> (from area ${Math.max(1, point.level - 2)}):
        ${esc(point.unlocks.join("; "))}</li>`).join("")}</ul></details>`;
  }).join("");
}

function craftingBreakpointMarkup(wizard, prefix, mapping) {
  const levels = craftingRanks.map(([group, label]) => ["Magic", "Normal"].map(rarity =>
    mappingLevelSelect(wizard, [...prefix, "breakpoint_levels", group, rarity], label + ": " + rarity.toLowerCase(),
      craftingDefaultLevels[group][rarity])).join("")).join("");
  const hidePath = [...prefix, "hide_below_top", "classes"];
  const hideClasses = mappingValue(wizard, hidePath, []);
  const table = wizard.info?.craftingBreakpoints ?? {};
  const tops = Object.fromEntries(Object.entries(table).map(([name, points]) => [name, points.at(-1)]));
  const names = (path, label) => `<label class="fm-text-field">${esc(label)}<input type="text" data-mapping-names="${esc(JSON.stringify(path))}"
    value="${esc(mappingValue(wizard, path, []).join(", "))}" placeholder="Base names, separated by commas"></label>`;
  return `<h6>Breakpoint bases</h6>
    <p class="fm-help">Normal and Magic bases at or above an item level where a key modifier gains a tier. Magic ranks
      above Normal: a magic base at a breakpoint is better crafting stock than a rare. Rares are left to gold selling.</p>
    <div class="fm-level-grid">${levels}</div>
    ${mappingNumber(wizard, [...prefix, "slack_breakpoints"], "Breakpoints of slack", 0, 3, 1)}
    <p class="fm-help">With 1, once a new breakpoint can drop, bases at the previous breakpoint still show. 0 shows only the newest.</p>
    ${mapping ? `<div class="fm-count-grid">${mappingNumber(wizard, [...prefix, "keep_per_family"], "Bases kept per family", 1, 5, 2)}
      <label class="fm-number-field">Runner-up within (share of best)<input type="number" min="0.5" max="1" step="0.05" required
        value="${esc(mappingValue(wizard, [...prefix, "near_best"], 0.9))}" data-mapping-set="${esc(JSON.stringify([...prefix, "near_best"]))}"></label></div>
    ${names([...prefix, "add"], "Always add bases")}${names([...prefix, "remove"], "Never show bases")}` : ""}
    ${mapping ? `<h6>Hide below the top breakpoint, from Waystone Tier 15</h6>
      <p class="fm-help">Normal and Magic items of a chosen class below its highest breakpoint are hidden. Exceptional,
        Orb of Chance, wanted and unidentified tier highlights still show.</p>
      ${mappingChoiceTiles(wizard, hidePath, "Hide below top breakpoint", craftingHideClasses,
        Object.fromEntries(craftingHideClasses.map(name => [name, tops[name] ?
          name + " < " + tops[name].level + ": " + tops[name].unlocks.at(-1) : name])))}` : ""}
    <h6>Breakpoints by class</h6>${craftingBreakpointList(wizard, mapping ? hideClasses : [])}`;
}

function mappingRefreshSummaries(wizard) {
  if (wizard.draft?.flow !== "mapping") return;
  const summaries = mappingCategorySummaries(wizard);
  const cards = Object.fromEntries(mappingCategories(wizard, wizard.editor).map(card => [card.key, card]));
  for (const node of wizard.root.querySelectorAll("[data-category-summary]")) {
    const card = cards[node.dataset.categorySummary];
    node.textContent = card ? mappingCardSummary(wizard, card, summaries) : "";
  }
}

function mappingToggleList(wizard, path, value) {
  const current = [...mappingValue(wizard, path, [])];
  const next = current.includes(value) ? current.filter(item => item !== value) : [...current, value];
  const order = typeof value === "number" ? (a, b) => a - b : (a, b) => mappingRarities.indexOf(a) - mappingRarities.indexOf(b);
  mappingSetValue(wizard, path, next.sort(order));
}

function mappingPresetRows(wizard) {
  // Draft-only ownership: presetRows[i] names the preset that added wanted_mods[i], or null.
  // It lives beside the document, so it never reaches preview, apply or the saved settings.
  const { draft } = wizard;
  const mods = filterGet(draft.document, ["jewellery", "wanted_mods"]) ?? [];
  const rows = draft.presetRows ?? [];
  draft.presetRows = mods.map((_, index) => rows[index] ?? null);
  return draft.presetRows;
}

function mappingDisownMod(wizard, index) {
  // A row edited or removed by hand is no longer the preset's, so switching the preset off leaves it alone.
  mappingPresetRows(wizard)[index] = null;
}

function mappingApplyPreset(wizard, key) {
  // Each active preset owns the rows it appended. Saved rows are never owned, so never removed.
  const { draft } = wizard;
  const state = mappingPresetState(wizard, key);
  if (state === "saved") return;
  const jewellery = draft.document.jewellery ??= {};
  const mods = jewellery.wanted_mods ??= structuredClone(mappingValue(wizard, ["jewellery", "wanted_mods"], []));
  const owners = mappingPresetRows(wizard);
  if (state === "true") {
    draft.presetActive = draft.presetActive.filter(other => other !== key);
    for (let index = mods.length - 1; index >= 0; index--) {
      if (owners[index] !== key) continue;
      // A row another active preset also lists passes to it; otherwise the row goes.
      const heir = draft.presetActive.find(other =>
        mappingPresetMods(wizard, other).some(mod => mappingModKey(mod) === mappingModKey(mods[index])));
      if (heir) owners[index] = heir;
      else {
        mods.splice(index, 1);
        owners.splice(index, 1);
      }
    }
  } else {
    draft.presetActive = [...draft.presetActive ?? [], key];
    const present = new Set(mods.map(mappingModKey));
    for (const mod of mappingPresetMods(wizard, key).filter(mod => !present.has(mappingModKey(mod)))) {
      mods.push(structuredClone(mod));
      owners.push(key);
    }
  }
  if (setupEqual(jewellery.wanted_mods, filterGet(draft.initialDocument, ["jewellery", "wanted_mods"]))) {
    jewellery.wanted_mods = structuredClone(filterGet(draft.initialDocument, ["jewellery", "wanted_mods"]));
  }
}

function mappingPruneBlankRows(document, draft) {
  // Blank rows are drafts of an entry, so they are left out instead of failing validation.
  if (Array.isArray(document.jewellery?.wanted_mods)) {
    const keep = document.jewellery.wanted_mods.map(mod => Boolean(mod.text?.trim()));
    document.jewellery.wanted_mods = document.jewellery.wanted_mods.filter((_, index) => keep[index]);
    if (draft?.presetRows) draft.presetRows = draft.presetRows.filter((_, index) => keep[index]);
  }
  if (Array.isArray(document.chance_bases?.always_include)) {
    document.chance_bases.always_include = document.chance_bases.always_include.filter(row => row.base?.trim() || row.unique?.trim());
  }
}

function setupMappingReview(wizard) {
  const { draft, preview } = wizard;
  mappingPruneBlankRows(draft.document, draft);
  const max = mappingSetupMax(wizard);
  const previous = draft.baseShared;
  const current = draft.document;
  const rows = mappingSetupBands(current.mapping, max);
  const past = mappingSetupBands(previous.mapping, max);
  const floorLabel = level => mappingHideLabel(wizard.info, level);
  const changes = [];
  const add = (label, before, after) => {
    if (before !== after) changes.push(`<li><strong>${esc(label)}</strong> ${esc(before)} → ${esc(after)}</li>`);
  };
  const labels = bands => bands.map(band => mappingSetupTierLabel(band.from, band.to)).join(", ");
  add("Tier bands", labels(past), labels(rows));
  for (const [key, label] of mappingCollectables) {
    add(label, previous.mapping.collectables?.[key] === false ? "off" : "on", current.mapping.collectables?.[key] === false ? "off" : "on");
  }
  add("Spell skill level minimum", previous.mapping.spell_levels ?? 0, current.mapping.spell_levels ?? 0);
  const shown = (document, path, fallback) => {
    const value = filterGet(document, path) ?? filterGet(wizard.metadata.defaults, path) ?? fallback;
    if (Array.isArray(value)) return value.length ? value.join(", ") : "none";
    if (typeof value === "boolean") return value ? "on" : "off";
    return mappingLevels.includes(value) ? mappingLevelLabel(wizard, value) : String(value);
  };
  for (const [label, path, fallback] of [
    [filterLabel("early_league"), ["early_league"], true],
    ["Sound, beam and minimap icon from", ["signals_from"], "wanted"],
    ["Magic unidentified tiers", ["mapping", "magic_tiers"], []], ["Magic tier highlight", ["mapping", "magic_level"], "detour"],
    ["Rare unidentified tiers", ["mapping", "rare_tiers"], []], ["Rare tier highlight", ["mapping", "rare_level"], "detour"],
    ["Relic rarities", ["relics", "rarities"], []], ["Hidden non-unique relic sizes", ["relics", "hide_non_unique_sizes"], []],
    ["Tablet rarities", ["mapping", "tablets", "rarities"], []], ["Quality above 20%", ["mapping", "exceptional"], false],
    ["Small rares", ["mapping", "small_rares"], "quiet"], ["Big rares", ["mapping", "big_rares"], "quiet"],
    ["Large Gold stack in maps", ["mapping", "gold_large_stack"], filterGet(wizard.metadata.defaults, ["gold", "large_stack"]) ?? 500],
    ["Runes, Soul Cores and Talismans hidden below", ["mapping", "socketables_hide_below"], "quiet"],
    ["Smallest Transmutation and Augmentation stack", ["mapping", "orb_min_stack"], 1],
    ["Smallest splinter stack", ["mapping", "splinter_min_stack"], 1],
    ["Magic jewels", ["jewels", "levels", "Magic"], "on_the_way"], ["Rare jewels", ["jewels", "levels", "Rare"], "detour"],
    ["Crafting base item level", ["crafting_bases", "min_item_level"], 82],
    ["Breakpoints of slack", ["crafting_bases", "slack_breakpoints"], 1],
    ["Crafting bases kept per family", ["crafting_bases", "keep_per_family"], 2],
    ["Crafting base runner-up share", ["crafting_bases", "near_best"], 0.9],
    ["Always added crafting bases", ["crafting_bases", "add"], ["Chiming Staff"]],
    ["Never shown crafting bases", ["crafting_bases", "remove"], []],
    ["Hidden below top breakpoint", ["crafting_bases", "hide_below_top", "classes"], craftingDefaultHide],
    ...craftingRanks.flatMap(([group, label]) => ["Magic", "Normal"].map(rarity => [
      "Breakpoint bases, " + label.toLowerCase() + ", " + rarity.toLowerCase(),
      ["crafting_bases", "breakpoint_levels", group, rarity], craftingDefaultLevels[group][rarity]])),
    ...mappingAlwaysShow.map(([key, name]) => [name + " always visible", ["mapping", "always_show", key], true]),
    ...Object.keys(current.jewellery?.bases ?? {}).map(name => [name, ["jewellery", "bases", name], "wanted"]),
    ...["on_the_way", "detour", "wanted"].map(level => ["Modifiers for " + mappingLevelLabel(wizard, level),
      ["jewellery", "counts", level], { on_the_way: 1, detour: 2, wanted: 3 }[level]]),
  ]) {
    add(label, shown(previous, path, fallback), shown(current, path, fallback));
  }
  const modCount = document => mappingJewelleryClasses.map(name => name + " " +
    (document.jewellery?.wanted_mods ?? []).filter(mod => mod.class === name).length).join(", ");
  if (!setupEqual(previous.jewellery?.wanted_mods, current.jewellery?.wanted_mods)) {
    add("Jewellery modifiers", modCount(previous), modCount(current) + (modCount(previous) === modCount(current) ? " (edited)" : ""));
  }
  if (!setupEqual(previous.chance_bases?.always_include, current.chance_bases?.always_include)) {
    const bases = document => (document.chance_bases?.always_include ?? []).map(row => row.base).join(", ") || "None";
    add("Valuable bases", bases(previous), bases(current) + (bases(previous) === bases(current) ? " (edited)" : ""));
  }
  if (!setupEqual(previous.wanted ?? [], current.wanted ?? [])) {
    const wanted = document => (document.wanted ?? []).map(entry =>
      entry.base || entry.unique || entry.class || entry.currency).join(", ") || "None";
    add("Wanted items", wanted(previous), wanted(current));
  }
  const tile = (icon, value) => `<span>${deskIcon(icon)}${esc(value)}</span>`;
  const details = [];
  const comparisons = rows.map(band => {
    const label = mappingSetupTierLabel(band.from, band.to);
    const { hide_below: hide, waystones } = mappingSetupSettings(current, band);
    const overlapping = past.filter(old => old.from < band.to && old.to > band.from);
    const oldSettings = overlapping.map(old => mappingSetupSettings(previous, old));
    const unique = (values) => [...new Set(values)].join(" / ");
    add(label + " hidden", unique(oldSettings.map(old => floorLabel(old.hide_below))), floorLabel(hide));
    add(label + " waystones", unique(oldSettings.map(old => mappingWaystoneLabel(old.waystones))), mappingWaystoneLabel(waystones));
    const collectables = { ...current.mapping.collectables, ...band.overrides.collectables };
    const spell = band.overrides.spell_levels ?? current.mapping.spell_levels;
    details.push(`<section class="fm-mapping-band fm-mapping-review"><h5>${label}</h5>
      ${tile("currency", "Hidden: " + mappingHideWords(wizard.info, hide))}
      ${tile("waystones", mappingWaystoneLabel(waystones))}
      ${tile("maps", collectables.atlas === false ? "Tablets and waystones stay quiet" : "Tablets and waystones")}
      ${spell ? tile("spell", "+" + spell + " spell skill levels") : ""}
      ${mappingCollectables.filter(([key]) => key !== "atlas" && collectables[key] !== false)
        .map(([, name, icon]) => tile(icon, name)).join("")}</section>`);
    return `<tr><th scope="row">${label}</th>
      <td>${esc(unique(oldSettings.map(old => floorLabel(old.hide_below))))}</td>
      <td>${esc(floorLabel(hide))}</td>
      <td>${esc(unique(oldSettings.map(old => mappingWaystoneLabel(old.waystones))))}</td>
      <td>${esc(mappingWaystoneLabel(waystones))}</td></tr>`;
  }).join("");
  const atlasOn = current.mapping.collectables?.atlas !== false;
  return `<section class="fm-quick-section"><h4>${deskIcon("ready")}Changes</h4>
    ${changes.length ? "<ul class='fm-mapping-changes'>" + changes.join("") + "</ul>" : "<p>No changes to quick mapping settings.</p>"}</section>
    <div class="fm-mapping-comparison"><table>
      <thead><tr><th rowspan="2" scope="col">Band</th><th colspan="2" scope="colgroup">Hidden</th>
        <th colspan="2" scope="colgroup">Tablets and waystones${atlasOn ? "" : " · quiet"}</th></tr>
      <tr><th scope="col">Before</th><th scope="col">After</th><th scope="col">Before</th><th scope="col">After</th></tr></thead>
      <tbody>${comparisons}</tbody>
    </table></div>
    <details class="fm-group"><summary>What stands out in each band</summary><div class="fm-mapping-bands">${details.join("")}</div></details>
    ${preview ? setupKeepReview(wizard) : ""}`;
}
