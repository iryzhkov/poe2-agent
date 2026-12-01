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
      ${filterFieldErrors(["campaign", "crafting", "action"], editor.context)}
      ${filterFieldErrors(["campaign", "rares", "action"], editor.context)}
    </section>
    <details class="fm-group" data-quick-more${more ? " open" : ""}>
      <summary>More options</summary><div class="fm-section-body">
        ${target}
        <div data-setup-prices>${setupPriceMarkup(info)}</div>
        ${setupField(editor, ["overrides", "campaign", "currency", "ladder"], "Currency worth ladder")}
        ${setupField(editor, ["wanted"])}
      </div>
    </details></div>`;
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
      ${row("jewellery", "Jewellery", "Rings and amulets at every rarity")}
      ${row("currency", "Crafting materials", "Always shown · economy tiers highlight valuable drops")}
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
  ["breach", "Breach jewellery", "jewellery"], ["jewels", "Jewels", "gems"],
  ["crafting", "Exceptional and ilvl 82 bases", "craft"], ["reroll", "Boot reroll bases", "armour"],
  ["atlas", "Tablets and waystones", "waystones"], ["relics", "Sekhema relics", "quest"],
  ["high_tier", "High-tier magic and rares", "weapon"],
];

function mappingSetupMax(wizard) {
  return filterSchemaAt(wizard.metadata.schemas.shared, ["mapping", "waystones", "min_tier"]).maximum;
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
    currency: { ...document.campaign?.currency, ...document.mapping.currency, ...band.overrides.currency },
    waystones: band.overrides.waystones ?? document.mapping.waystones,
  };
}

function mappingSetupPreset(defaults, tier, preset) {
  const band = defaults.mapping.bands?.find(row => row.from <= tier && tier < (row.to ?? Infinity));
  const currency = mappingSetupSettings(defaults, band ?? { overrides: {} }).currency;
  const floor = currency.hide_below ?? { value: 0, unit: "exalted" };
  if (preset === "all") return { ...floor, value: 0 };
  if (preset === "strict") return currency.ladder?.at(-1)?.at ?? { ...floor, value: Math.max(1, floor.value) };
  return floor;
}

function mappingSetupTierLabel(from, to) {
  return to === from + 1 ? "T" + from : "T" + from + "–" + (to - 1);
}

function mappingSetupPriceStatus(info) {
  return !info.prices?.length ? "No exchange prices cached yet." :
    info.prices.every(price => new Date(price.observed).toDateString() === new Date().toDateString()) ?
      "Today’s exchange prices" : "Recent exchange prices";
}

const mappingCurrencyUnits = { exalted: "ex", divine: "div", chaos: "c" };

function mappingConvertFloor(floor, unit, info) {
  if (floor.unit === unit || floor.value === 0) return { value: floor.value, unit };
  const quote = info.prices?.find(price => price.worth?.[floor.unit] > 0 && price.worth?.[unit] > 0);
  if (!quote) return null;
  return { value: Number((floor.value * quote.worth[unit] / quote.worth[floor.unit]).toPrecision(4)), unit };
}

function mappingWaystoneLabel(value) {
  if (value?.min_tier != null) return "T" + value.min_tier + "+";
  const offset = value?.relative_to_current ?? -1;
  return "Current map tier" + (offset < 0 ? " − " + -offset : offset > 0 ? " + " + offset : "");
}

function mappingBandPrices(info, floor) {
  const shown = [], below = [];
  for (const price of info.prices ?? []) {
    const worth = price.worth?.[floor.unit] ?? (floor.unit === "exalted" ? price.value : null);
    if (worth == null) continue;
    const items = worth < floor.value && (price.worth?.divine ?? 0) < 1 ? below : shown;
    items.push(esc(price.name) + " " + Number(worth.toPrecision(3)));
  }
  return [[shown, "Shown"], [below, "Quiet or hidden"]].filter(([items]) => items.length)
    .map(([items, label]) => `<div><strong>${label}</strong> ${items.join(" · ")}</div>`).join("");
}

function mappingBandMarkup(wizard, band, index, rows) {
  const { draft, info, metadata } = wizard;
  const offset = info.areaOffset ?? 64;
  const { currency, waystones } = mappingSetupSettings(draft.document, band);
  const floor = currency.hide_below ?? { value: 0, unit: "exalted" };
  const first = offset + band.from;
  const levels = band.to === band.from + 1 ? first : first + "–" + (offset + band.to - 1);
  const label = mappingSetupTierLabel(band.from, band.to);
  const activePreset = ["default", "all", "strict"].find(preset =>
    setupEqual(floor, mappingSetupPreset(metadata.defaults, band.from, preset)));
  const next = rows[index + 1];
  const options = (end, make) => Array.from({ length: end - band.from - 1 }, (_, i) => make(i + band.from + 1)).join("");
  const invalid = Boolean(draft.invalidFloors?.[index]);
  const suggested = band.from < 14 && band.to === 16;
  return `<section class="fm-mapping-band">
    <div class="fm-band-title"><h5>${deskIcon("waystones")}${label} · Area ${levels}</h5>
      <span>${info.modUnlocks ? (info.modUnlocks[first] ?? 0) + " mod tiers unlock at " + first : "RePoE counts unavailable"}${first === 80 ?
        " · drops can reach ilvl 82" : ""}</span></div>
    <label>Currency floor <span class="fm-mapping-pair">
      <input type="number" min="0" step="any" required value="${invalid ? "" : floor.value}" data-mapping="currency" data-band="${index}"
        aria-label="${label} currency floor" aria-invalid="${invalid}" aria-describedby="mapping-floor-error-${index}">
      <select data-mapping="unit" data-band="${index}" aria-label="${label} currency unit">
        ${(metadata.units ?? ["exalted", "divine", "chaos"]).map(unit =>
          `<option value="${unit}"${floor.unit === unit ? " selected" : ""}${mappingConvertFloor(floor, unit, info) ? "" : " disabled"}>
            ${esc(filterUnitLabels[unit] ?? unit)}</option>`).join("")}
      </select></span><small class="fm-error" id="mapping-floor-error-${index}"${invalid ? "" : " hidden"}>Enter a floor of 0 or more</small></label>
    <label>Lowest waystone
      <select data-mapping="waystone" data-band="${index}" aria-label="${label} lowest waystone">
        <option value="">${mappingWaystoneLabel({ relative_to_current: waystones?.relative_to_current ??
          draft.document.mapping.waystones?.relative_to_current ?? -1 })}</option>
        ${Array.from({ length: mappingSetupMax(wizard) }, (_, i) => i + 1).map(tier =>
          `<option value="${tier}"${waystones?.min_tier === tier ? " selected" : ""}>Tier ${tier}</option>`).join("")}
      </select></label>
    <div class="fm-band-presets" role="group" aria-label="${label} currency presets">
      ${["all", "default", "strict"].map(preset => {
        const amount = mappingSetupPreset(metadata.defaults, band.from, preset);
        return `<button type="button" data-setup="mapping-preset" data-band="${index}" data-preset="${preset}"
          aria-pressed="${!invalid && preset === activePreset}">${esc(filterLabel(preset))}
          ${amount.value}${amount.value ? " " + mappingCurrencyUnits[amount.unit] : ""}</button>`;
      }).join("")}</div>
    <div class="fm-band-edges">
      ${next ? `<select data-mapping="edge" data-band="${index}" aria-label="${label} end tier">${options(next.to, edge =>
        `<option value="${edge}"${edge === band.to ? " selected" : ""}>Band ends at T${edge - 1}</option>`)}</select>` : ""}
      ${band.to > band.from + 1 ? `<select data-mapping="split" data-band="${index}" aria-label="Split ${label}"><option value="">Split band…</option>${options(band.to, split =>
        `<option value="${split}">Start new band at T${split}</option>`)}</select>` : ""}
      ${suggested ? `<button type="button" data-setup="mapping-suggestion" data-band="${index}">Start new band at T14</button>` : ""}
    </div>
    <div class="fm-band-prices" data-mapping-prices="${index}" aria-label="${label} example prices">${invalid ? "" : mappingBandPrices(info, floor)}</div>
  </section>`;
}

function setupMappingMarkup(wizard, editor) {
  const { draft, info } = wizard;
  const mapping = draft.document.mapping;
  if (draft.step === 0) {
    const rows = mappingSetupBands(mapping, mappingSetupMax(wizard));
    return `<p class="fm-help" data-setup-prices>${mappingSetupPriceStatus(info)}.
      Below the floor, stackable currency stays quiet and other priced drops are hidden. Divine value and above stands out.</p>
      <div class="fm-mapping-bands">${rows.map((band, index) => mappingBandMarkup(wizard, band, index, rows)).join("")}</div>
      ${filterFieldErrors(["mapping", "bands"], editor.context)}`;
  }
  return `<div class="fm-mapping-loot">
    <section class="fm-quick-section">
      <h4>${deskIcon("spell")}Spell skill levels</h4>
      <label>Minimum bonus <input type="number" min="0" max="10" step="1" value="${mapping.spell_levels ?? 0}"
        data-mapping="spell" aria-label="Minimum spell skill levels"></label>
      <p class="fm-help">Wands, staves, sceptres and amulets. Zero keeps the existing highlights.</p>
    </section>
    <section class="fm-quick-section">
      <h4>${deskIcon("maps")}Collectables</h4>
      <div class="fm-mapping-tiles">${mappingCollectables.map(([key, label, icon]) => setupToggleTile({
        label, icons: [icon], action: "mapping-toggle", pressed: mapping.collectables?.[key] !== false,
        attributes: `data-collectable="${key}"`,
      })).join("")}</div>
    </section>
    <details class="fm-group" data-setup-group="wanted"${wizard.openSetupGroups?.has("wanted") ? " open" : ""}>
      <summary>Wanted items</summary><div class="fm-section-body">${setupField(editor, ["wanted"])}</div></details>
    <details class="fm-group" data-setup-group="keep"${wizard.openSetupGroups?.has("keep") ? " open" : ""}>
      <summary>Keep search settings</summary><div class="fm-section-body">${setupKeepMarkup(wizard, editor)}</div></details>
  </div>`;
}

function setupMappingReview(wizard) {
  const { draft, preview } = wizard;
  const max = mappingSetupMax(wizard);
  const previous = draft.baseShared;
  const current = draft.document;
  const rows = mappingSetupBands(current.mapping, max);
  const past = mappingSetupBands(previous.mapping, max);
  const floorLabel = (floor, compact = false) => {
    const amount = floor ?? { value: 0, unit: "exalted" };
    if (compact) return amount.value ? amount.value + " " + mappingCurrencyUnits[amount.unit] : "0";
    const units = { exalted: "Exalted", divine: "Divine", chaos: "Chaos" };
    return amount.value + " " + units[amount.unit];
  };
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
  if (!setupEqual(previous.wanted ?? [], current.wanted ?? [])) {
    const wanted = document => (document.wanted ?? []).map(entry =>
      entry.base || entry.unique || entry.class || entry.currency).join(", ") || "None";
    add("Wanted items", wanted(previous), wanted(current));
  }
  const tile = (icon, value) => `<span>${deskIcon(icon)}${esc(value)}</span>`;
  const details = [];
  const comparisons = rows.map(band => {
    const label = mappingSetupTierLabel(band.from, band.to);
    const { currency, waystones } = mappingSetupSettings(current, band);
    const overlapping = past.filter(old => old.from < band.to && old.to > band.from);
    const oldSettings = overlapping.map(old => mappingSetupSettings(previous, old));
    const unique = (values) => [...new Set(values)].join(" / ");
    add(label + " floor", unique(oldSettings.map(old => floorLabel(old.currency.hide_below))), floorLabel(currency.hide_below));
    add(label + " waystones", unique(oldSettings.map(old => mappingWaystoneLabel(old.waystones))), mappingWaystoneLabel(waystones));
    const collectables = { ...current.mapping.collectables, ...band.overrides.collectables };
    const spell = band.overrides.spell_levels ?? current.mapping.spell_levels;
    details.push(`<section class="fm-mapping-band fm-mapping-review"><h5>${label}</h5>
      ${tile("currency", currency.hide_below?.value ? floorLabel(currency.hide_below) + " floor" : "All currency")}
      ${tile("waystones", mappingWaystoneLabel(waystones))}
      ${tile("maps", collectables.atlas === false ? "Tablets and waystones stay quiet" : "Tablets and waystones")}
      ${spell ? tile("spell", "+" + spell + " spell skill levels") : ""}
      ${mappingCollectables.filter(([key]) => key !== "atlas" && collectables[key] !== false)
        .map(([, name, icon]) => tile(icon, name)).join("")}</section>`);
    return `<tr><th scope="row">${label}</th>
      <td>${esc(unique(oldSettings.map(old => floorLabel(old.currency.hide_below, true))))}</td>
      <td>${esc(floorLabel(currency.hide_below, true))}</td>
      <td>${esc(unique(oldSettings.map(old => mappingWaystoneLabel(old.waystones))))}</td>
      <td>${esc(mappingWaystoneLabel(waystones))}</td></tr>`;
  }).join("");
  const atlasOn = current.mapping.collectables?.atlas !== false;
  return `<section class="fm-quick-section"><h4>${deskIcon("ready")}Changes</h4>
    ${changes.length ? "<ul class='fm-mapping-changes'>" + changes.join("") + "</ul>" : "<p>No changes to quick mapping settings.</p>"}</section>
    <div class="fm-mapping-comparison"><table>
      <thead><tr><th rowspan="2" scope="col">Band</th><th colspan="2" scope="colgroup">Currency floor</th>
        <th colspan="2" scope="colgroup">Tablets and waystones${atlasOn ? "" : " · quiet"}</th></tr>
      <tr><th scope="col">Before</th><th scope="col">After</th><th scope="col">Before</th><th scope="col">After</th></tr></thead>
      <tbody>${comparisons}</tbody>
    </table></div>
    <details class="fm-group"><summary>What stands out in each band</summary><div class="fm-mapping-bands">${details.join("")}</div></details>
    ${preview ? setupKeepReview(wizard) : ""}`;
}
