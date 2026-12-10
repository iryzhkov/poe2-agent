// Run from the repository with node scripts/check_setup_drafts.mjs.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const web = new URL("../src/poe2agent/companion/web/", import.meta.url);
const read = path => readFileSync(new URL(path, web), "utf8");
const fixture = JSON.parse(read("fixtures/desk-setup-campaign-build.json")).filterSetup;
for (const name of ["waystones", "tablets", "currency", "keep", "review"]) {
  const mapping = JSON.parse(read("fixtures/desk-setup-mapping-" + name + ".json")).filterSetup;
  assert.ok(mapping.step >= 0 && mapping.step <= 2, name + " must use a quick mapping step");
}
const mappingExample = JSON.parse(read("fixtures/desk-setup-mapping-keep.json")).filterSetup;
const stored = new Map();
const sandbox = vm.createContext({
  assert, structuredClone, example: fixture, mappingExample, fixture: true,
  esc: String, fetch: async () => sandbox.response, CSS: { escape: String },
  setInterval, clearInterval, setTimeout, clearTimeout, logged: [],
  $: () => ({ scrollTop: 0, getBoundingClientRect: () => ({ top: 0 }) }), getComputedStyle: () => ({ overflowY: "auto" }),
  console: { error: error => sandbox.logged.push(error) },
  localStorage: { getItem: key => stored.get(key) ?? null, setItem: (key, value) => stored.set(key, value),
    removeItem: key => stored.delete(key) },
});
for (const file of ["filter-fields", "filter-manager", "filter-setup-steps", "filter-setup"]) {
  vm.runInContext(read(file + ".js"), sandbox, { filename: file + ".js" });
}

await vm.runInContext(`
async function failPreview(wizard, status, payload) {
  response = { ok: false, status, json: async () => payload };
  try {
    await filterRequest("preview");
    assert.fail("Expected preview to fail");
  } catch (error) {
    assert.equal(error.status, status);
    setupError(wizard, error);
  }
  drawSetup(wizard);
}

(async () => {
  let cleared = false;
  const root = {
    dataset: {}, querySelectorAll: () => [],
    querySelector: selector => selector === "[data-setup-name-errors]" ?
      { remove: () => { cleared = true; } } : null,
  };
  const campaign = { root, info: example.info, metadata: example.metadata, errors: [] };
  createSetupDraft(campaign, "campaign");
  assert.equal(setupSteps.campaign.length, 1);
  assert.deepEqual(setupDefenceMixes(new Set(["armour", "energy_shield"])), ["armour", "energy_shield"]);
  assert.deepEqual(migrateSetupDefence(["armour", "energy_shield"]), ["armour", "energy_shield", "armour/energy_shield"]);
  const legacyArmour = structuredClone(campaign.draft);
  delete legacyArmour.armourMixVersion;
  legacyArmour.document.campaign.defence[0].allow = ["armour", "energy_shield"];
  restoreSetupDraft(campaign, legacyArmour);
  assert.equal(legacyArmour.document.campaign.defence[0].allow.join(","), "armour,energy_shield,armour/energy_shield");
  assert.equal(legacyArmour.armourEdited, true);
  legacyArmour.document.campaign.defence[0].allow = ["armour/energy_shield"];
  const mace = setupGearCombinations.find(([label]) => label === "Mace + Shield");
  setupCombinationArmour(legacyArmour, mace[3]);
  assert.equal(legacyArmour.document.campaign.defence[0].allow.join(","), "armour/energy_shield");
  legacyArmour.armourEdited = false;
  setupCombinationArmour(legacyArmour, mace[3]);
  assert.ok(legacyArmour.document.campaign.defence.every(row => row.allow.join(",") === "armour,armour/evasion"));
  const styleInfo = {
    weapons: [...example.info.weapons, "Spears"],
    weaponFamilies: { ...example.info.weaponFamilies, attack: [...example.info.weaponFamilies.attack, "Spears"] },
  };
  assert.deepEqual(setupStylesForWeapons(["Spears"], styleInfo), ["melee", "ranged"]);
  assert.deepEqual(setupStylesForWeapons(["Spears"], { weaponFamilies: { spell: ["Spears"] } }), ["spell"]);
  legacyArmour.playStyles = ["ranged"];
  legacyArmour.document.campaign.weapons = ["Wands"];
  legacyArmour.document.campaign.offhand = ["Foci"];
  const gear = setupVisibleGear(legacyArmour, { ...styleInfo, weapons: ["Wands", "Staves", "Bows", "Crossbows", "Spears"] });
  assert.deepEqual(gear.weapons, ["Wands", "Bows", "Crossbows", "Spears"]);
  assert.deepEqual(gear.offhand, ["Foci", "Quivers"]);
  assert.deepEqual(gear.combinations.map(([label]) => label), ["Bow + Quiver", "Crossbow", "Spear + Shield"]);
  legacyArmour.playStyles = ["melee", "ranged"];
  assert.ok(setupVisibleGear(legacyArmour, { ...styleInfo, weapons: ["One Hand Maces", "Bows"] })
    .combinations.some(([label]) => label === "Mace + Shield"));
  legacyArmour.showAllWeapons = true;
  assert.ok(setupVisibleGear(legacyArmour, { weapons: ["Staves"] }).weapons.includes("Staves"));
  assert.equal(campaign.draft.document.campaign.gear_rarities.join(","), "Magic,Rare");
  assert.equal(campaign.draft.document.campaign.crafting.rarities.join(","), "Normal,Magic,Rare");
  assert.equal(campaign.draft.document.campaign.rares.action, "minimal");
  assert.ok(!Object.hasOwn(setupBody(campaign), "baseFilter"));
  campaign.draft.step = setupSteps.campaign.length;
  await failPreview(campaign, 409, {
    error: "That name is already in use.",
    fields: [{ path: ["newName"], message: "That name is already in use." }],
  });
  assert.match(root.innerHTML, /data-setup="next"/);
  assert.doesNotMatch(root.innerHTML, /data-setup="rebase"/);
  changeSetupChoice(campaign, "newName", "Another Campaign");
  assert.equal(campaign.errors.length, 0);
  assert.equal(campaign.message, "");
  assert.ok(cleared);

  campaign.draft.step = setupSteps.campaign.length;
  await failPreview(campaign, 409, { error: "The filter changed. Preview the change again." });
  assert.match(root.innerHTML, /data-setup="preview"/);
  assert.doesNotMatch(root.innerHTML, /data-setup="rebase"/);
  await failPreview(campaign, 409, { error: "The saved settings changed.", code: "stale-base" });
  assert.match(root.innerHTML, /data-setup="rebase"/);

  const oldCampaign = { root, info: { ...example.info, build: null, defenceByAct: [] } };
  createSetupDraft(oldCampaign, "campaign");
  const old = oldCampaign.draft;
  assert.ok(old.document.campaign.defence.every(row => row.allow.length === 0));
  assert.equal(old.document.campaign.weapons.length, 0);
  assert.equal(old.document.campaign.offhand.length, 0);
  old.target = "active";
  old.baseProfile = { campaign: {} };
  delete old.gearDefaultsVersion;
  Object.assign(old.document.campaign, { weapons: ["Wands"], offhand: ["Foci"] });
  old.initialDocument = structuredClone(old.document);
  restoreSetupDraft(oldCampaign, old);
  const rebased = setupCampaignDocument(oldCampaign, { campaign: { rares: { action: "hide" } } });
  const oldChanges = setupRebaseChanges(old.initialDocument, old.document, rebased);
  assert.ok(oldChanges.some(change => change.path.join(".") === "campaign.weapons" && change.draft[0] === "Wands"));
  assert.ok(oldChanges.some(change => change.path.join(".") === "campaign.offhand" && change.draft[0] === "Foci"));

  const base = {
    selection: "first",
    reselected: "original",
    obsolete: true,
    campaign: { defence: [{ to: "act:2", allow: ["armour"] }, { from: "act:2", allow: ["evasion"] }] },
    mapping: { waystones: { relative_to_current: -1 } },
  };
  const draft = structuredClone(base);
  draft.selection = "second";
  draft.reselected = "temporary";
  draft.reselected = "original";
  delete draft.obsolete;
  draft.campaign.defence[0].allow = ["energy_shield"];
  draft.mapping.waystones = { min_tier: 10 };
  const saved = structuredClone(base);
  saved.selection = "second";
  saved.reselected = "new saved value";
  saved.campaign.defence[1].allow = ["armour"];
  saved.mapping.waystones = { relative_to_current: -2 };
  const changes = setupRebaseChanges(base, draft, saved);
  const changedPaths = changes.map(change => change.path.join("."));
  assert.ok(!changedPaths.includes("selection"));
  assert.ok(changedPaths.includes("obsolete"));
  assert.ok(changedPaths.includes("campaign.defence.0.allow"));
  assert.equal(changes.filter(change => change.conflict).length, 1);
  assert.equal(changes.find(change => change.conflict).path.join("."), "mapping.waystones");
  for (const keep of [true, false]) {
    const document = structuredClone(saved);
    const wizard = {
      root: { querySelector: () => ({ checked: keep }) },
      draft: { flow: "mapping", step: 0 },
      rebase: { info: { shared: saved }, document, changes },
    };
    finishSetupRebase(wizard);
    assert.ok(!Object.hasOwn(document, "obsolete"));
    assert.equal(document.selection, "second");
    assert.equal(document.reselected, "new saved value");
    assert.equal(document.campaign.defence[0].allow[0], "energy_shield");
    assert.equal(document.campaign.defence[1].allow[0], "armour");
    assert.ok(setupEqual(document.mapping.waystones, keep ? { min_tier: 10 } : { relative_to_current: -2 }));
    assert.ok(setupEqual(wizard.draft.initialDocument, saved));
  }

  const legacy = {
    flow: "mapping", step: 9,
    baseShared: { mapping: {} },
    document: { mapping: { keep_search: { exact_floors: true }, tablets: { rarities: ["Rare"] } },
      relics: { rarities: ["Rare"] } },
  };
  assert.deepEqual(legacyMappingChanges(legacy), ["Tablet rarities", "Relics"]);
  const legacyInfo = { shared: { mapping: {} }, baseFilter: "Saved base" };
  assert.deepEqual(legacyMappingChanges({ ...legacy, baseFilter: "Different base", baseProfile: {},
    profileDocument: { overrides: { mapping: {} } } }, legacyInfo),
    ["Tablet rarities", "Relics", "Profile overrides", "Base filter"]);
  assert.deepEqual(legacyMappingChanges({ ...legacy, baseFilter: "Saved base", baseProfile: {},
    profileDocument: {} }, legacyInfo), ["Tablet rarities", "Relics"]);

  const build = { weapons: ["Wands"], offhand: ["Foci"], defences: ["energy_shield"] };
  const pendingGear = { target: "new", step: 0, playStyles: [], document: { campaign: {
    weapons: [], offhand: [], defence: [{ allow: [] }],
  } } };
  const prefillWizard = { draft: pendingGear, info: { weaponFamilies: { spell: ["Wands"] } } };
  assert.equal(applySetupBuild(prefillWizard, pendingGear, build), true);
  assert.equal(pendingGear.document.campaign.weapons[0], "Wands");
  assert.equal(pendingGear.document.campaign.defence[0].allow[0], "energy_shield");
  pendingGear.weaponsEdited = true;
  assert.equal(applySetupBuild(prefillWizard, pendingGear, build), false);
  pendingGear.weaponsEdited = false;
  pendingGear.armourEdited = true;
  assert.equal(applySetupBuild(prefillWizard, pendingGear, build), false);
  assert.equal(applySetupBuild({ ...prefillWizard, draft: {} }, pendingGear, build), false);
  const discarded = { info: legacyInfo, legacyMapping: structuredClone(legacy) };
  resolveLegacyMapping(discarded, false);
  assert.match(discarded.mappingNotice, /Discarded the old mapping draft/);
  assert.equal(discarded.draft.document.relics, undefined);
  assert.deepEqual(legacyMappingChanges({ ...legacy, document: { mapping: { keep_search: { exact_floors: true } } } }), []);
  const wizard = { info: legacyInfo, legacyMapping: legacy };
  resolveLegacyMapping(wizard, true);
  assert.match(wizard.mappingNotice, /Kept the old mapping draft/);
  assert.deepEqual(wizard.draft.document.relics, { rarities: ["Rare"] });
  assert.equal(legacy.document.mapping.keep_search.exact_floors, true);
  assert.equal(legacy.step, 0);
  assert.equal(legacy.quickMapping, true);
  assert.match(setupSearchMarkup(wizard), /Pending change.*will switch on/);
  const hideLevels = { hideLevels: [{ value: "quiet", label: "Nothing extra" }, { value: "detour", label: "Below Detour (C)" }] };
  assert.equal(mappingHideLabel(hideLevels, "detour"), "Below Detour (C)");
  assert.equal(mappingHideWords(hideLevels, "detour"), "below Detour (C)");
  assert.equal(mappingHideLabel(hideLevels, undefined), "Nothing extra");

  // Mapping category cards: a saved profile with non-default settings opens, renders and round-trips.
  const mapRoot = { dataset: {}, querySelectorAll: () => [], querySelector: () => null };
  const caster = { class: "Rings", text: "+# to Level of all Spell Skills", min_tier: 1, chase: true, source: "breach", archetype: "caster" };
  const metadata = structuredClone(mappingExample.metadata);
  const beltLife = { class: "Belts", text: "+# to maximum Life", min_tier: 1, archetype: "defence" };
  metadata.defaults.jewellery = { bases: { "Breach Ring": "on_the_way" }, counts: { on_the_way: 1, detour: 2, wanted: 3 }, wanted_mods: [
    caster, beltLife, { class: "Rings", text: "+# to maximum Mana", min_tier: 1, archetype: "defence" },
    { class: "Rings", text: "+# to maximum Mana", min_tier: 1, archetype: "minion" },
  ] };
  metadata.defaults.chance_bases = { always_include: [{ base: "Heavy Belt", unique: "Headhunter" }, { base: "Utility Belt", unique: "Mageblood" }] };
  const shared = structuredClone(mappingExample.info.shared);
  Object.assign(shared, {
    relics: { rarities: ["Unique"], hide_non_unique_sizes: [2, 3], levels: {} },
    chance_bases: { always_include: [{ base: "Heavy Belt", unique: "Headhunter", note: "Keep" }] },
    jewellery: { bases: { "Breach Ring": "detour" }, counts: { on_the_way: 1, detour: 2, wanted: 4 },
      wanted_mods: [{ class: "Rings", text: "+# to maximum Mana", min_tier: 2, include_second_above: 80 }] },
    jewels: { levels: { Magic: "quiet", Rare: "wanted" } },
  });
  shared.mapping = { ...shared.mapping, magic_tiers: [5], rare_level: "wanted", exceptional: true,
    always_show: { quest: true, jewels: false }, tablets: { rarities: ["Rare", "Magic", "Unique"] },
    collectables: { relics: false } };
  shared.mapping.bands = [
    { from: 6, to: 11, overrides: { hide_below: "notable", always_show: { jewels: true } } },
    { from: 16, overrides: { hide_below: "wanted" } },
  ];
  const mapWizard = { root: mapRoot, metadata, info: { ...structuredClone(mappingExample.info), shared }, errors: [] };
  createSetupDraft(mapWizard, "mapping");
  mapWizard.draft.step = 1;
  drawSetup(mapWizard);
  for (const key of ["gear", "jewellery", "relics", "chance", "always", "currency", "atlas", "jewels", "crafting", "reroll"]) {
    assert.match(mapRoot.innerHTML, new RegExp('data-category="' + key + '"'), key + " card must render");
  }
  const untouched = setupBody(mapWizard);
  assert.ok(setupEqual(untouched.document, setupMappingDocument(shared)), "an untouched draft must round-trip");
  assert.ok(setupEqual(untouched.baseDocument, shared));
  const summaries = mappingCategorySummaries(mapWizard);
  assert.match(summaries.relics, /Off in maps/);
  assert.match(summaries.gear, /Magic tier 5/);
  assert.match(summaries.always, /5 of 6/);

  const doc = mapWizard.draft.document;
  const button = (dataset, attributes = {}) => ({ dataset, getAttribute: name => attributes[name] ?? null });
  const act = (action, dataset, attributes) => changeMappingCard(mapWizard, action, button(dataset, attributes),
    dataset.path ? JSON.parse(dataset.path) : null);
  act("mapping-list", { path: '["mapping","rare_tiers"]', value: "5" });
  act("mapping-list", { path: '["mapping","rare_tiers"]', value: "3" });
  assert.equal(doc.mapping.rare_tiers.join(), "3,5");
  act("mapping-list", { path: '["relics","hide_non_unique_sizes"]', value: "2" });
  assert.equal(doc.relics.hide_non_unique_sizes.join(), "3");
  assert.doesNotMatch(mapRoot.innerHTML, /Tablet rarities shown: Unique/, "tablet rules have no Unique choice");
  // Card switches change the shared value only; band overrides survive, and off then on restores the document.
  const roundTrip = (label, flip) => {
    const before = structuredClone(doc);
    flip();
    assert.ok(!setupEqual(doc, before), label + " must change the draft");
    flip();
    assert.ok(setupEqual(doc, before), label + " off then on must restore the draft: " + JSON.stringify(doc.mapping));
  };
  const flipSwitch = path => () => act("mapping-switch", { path: JSON.stringify(path) },
    { "aria-checked": String(mappingValue(mapWizard, path, true) !== false) });
  assert.match(mappingCardSummary(mapWizard, { key: "currency", bands: [["mapping", "hide_below"]] },
    mappingCategorySummaries(mapWizard)), /T6–10 below Notable .D. .*T16 below Wanted .A..*T6–10, T16 differ/);
  roundTrip("Jewels always visible", flipSwitch(["mapping", "always_show", "jewels"]));
  roundTrip("Tablets always visible", flipSwitch(["mapping", "always_show", "tablets"]));
  roundTrip("Breach ring bases", flipSwitch(["mapping", "collectables", "breach"]));
  roundTrip("Tablet rarity", () => act("mapping-list", { path: '["mapping","tablets","rarities"]', value: '"Normal"' }));
  roundTrip("Unidentified tier", () => act("mapping-list", { path: '["mapping","magic_tiers"]', value: "2" }));
  assert.ok(setupEqual(doc.mapping.bands, shared.mapping.bands), "switches never touch band overrides");
  act("mapping-switch", { path: '["mapping","collectables","relics"]' }, { "aria-checked": "false" });
  assert.equal(doc.mapping.collectables.relics, true);
  const jewelleryCard = mappingCategories(mapWizard, mapWizard.editor).find(card => card.key === "jewellery");
  assert.equal(jewelleryCard.toggle, undefined, "the jewellery card has no category-wide switch");
  assert.match(jewelleryCard.body, /aria-label="Breach ring bases"/);

  // Presets own only what they added; shared entries pass to another active preset, saved entries stay.
  const savedMods = structuredClone(doc.jewellery.wanted_mods);
  assert.equal(mappingPresetState(mapWizard, "minion"), "saved");
  mappingApplyPreset(mapWizard, "minion");
  assert.ok(setupEqual(doc.jewellery.wanted_mods, savedMods), "a saved preset changes nothing");
  const beltLifeCount = () => doc.jewellery.wanted_mods.filter(mod => mod.class === "Belts" && mod.text === beltLife.text).length;
  mappingApplyPreset(mapWizard, "defence");
  assert.equal(beltLifeCount(), 1);
  assert.equal(doc.jewellery.wanted_mods.filter(mod => mod.text === "+# to maximum Mana").length, 1, "saved Mana entry is not duplicated");
  mappingApplyPreset(mapWizard, "resists");
  assert.equal(beltLifeCount(), 1);
  assert.ok(doc.jewellery.wanted_mods.some(mod => mod.class === "Belts" && mod.text === "+#% to Fire Resistance"));
  mappingApplyPreset(mapWizard, "defence");
  assert.equal(beltLifeCount(), 1, "an entry shared with an active preset stays");
  assert.ok(doc.jewellery.wanted_mods.some(mod => mod.text === "+# to maximum Mana"), "a saved entry stays");
  mappingApplyPreset(mapWizard, "resists");
  assert.equal(beltLifeCount(), 0);
  assert.ok(setupEqual(doc.jewellery.wanted_mods, savedMods), "presets on and off restore the list");
  mappingApplyPreset(mapWizard, "resists");
  mappingApplyPreset(mapWizard, "defence");
  mappingApplyPreset(mapWizard, "resists");
  mappingApplyPreset(mapWizard, "defence");
  assert.ok(setupEqual(doc.jewellery.wanted_mods, savedMods), "any order restores the list");
  // Ownership belongs to the row the preset added: a removed and re-added or hand-edited row stays.
  const editMod = (index, field, value) => setupMappingCardInput(mapWizard, {
    dataset: { modIndex: String(index), modField: field }, type: field === "min_tier" ? "number" : "text",
    value: String(value), valueAsNumber: Number(value), checked: false, tagName: "INPUT", validity: { valid: true },
  }, { type: "input" });
  const fireBelt = () => doc.jewellery.wanted_mods.findIndex(mod => mod.class === "Belts" && mod.text === "+#% to Fire Resistance");
  mappingApplyPreset(mapWizard, "resists");
  act("mod-remove", { modIndex: String(fireBelt()) });
  act("mod-add", { modClass: "Belts" });
  editMod(doc.jewellery.wanted_mods.length - 1, "text", "+#% to Fire Resistance");
  const coldBelt = doc.jewellery.wanted_mods.findIndex(mod => mod.class === "Belts" && mod.text === "+#% to Cold Resistance");
  editMod(coldBelt, "min_tier", 3);
  mappingApplyPreset(mapWizard, "resists");
  assert.ok(fireBelt() >= 0, "a hand-made row with the same text survives the preset switching off");
  assert.ok(doc.jewellery.wanted_mods.some(mod => mod.class === "Belts" && mod.text === "+#% to Cold Resistance" && mod.min_tier === 3),
    "a hand-edited preset row survives the preset switching off");
  assert.ok(!doc.jewellery.wanted_mods.some(mod => mod.class === "Belts" && mod.text === "+#% to Lightning Resistance"),
    "untouched preset rows are still removed");
  // Reviewer scenario: a hand-made row whose flags are edited until it matches a preset row by
  // content is still not the preset's, so switching the preset off removes only the preset's own row.
  doc.jewellery.wanted_mods = structuredClone(savedMods);
  mapWizard.draft.presetRows = [];
  mapWizard.draft.presetActive = [];
  const coldRings = () => doc.jewellery.wanted_mods.filter(mod => mod.class === "Rings" && mod.text === "+#% to Cold Resistance");
  mappingApplyPreset(mapWizard, "resists");
  act("mod-add", { modClass: "Rings" });
  const manual = doc.jewellery.wanted_mods.length - 1;
  editMod(manual, "text", "+#% to Cold Resistance");
  editMod(manual, "min_tier", 3);
  for (const checked of [true, false]) {
    setupMappingCardInput(mapWizard, { dataset: { modIndex: String(manual), modField: "breach" }, type: "checkbox",
      checked, value: "on", tagName: "INPUT", validity: { valid: true } }, { type: "change" });
  }
  assert.equal(coldRings().length, 2, "the manual row now matches the preset row by content");
  mappingApplyPreset(mapWizard, "resists");
  assert.equal(coldRings().length, 1, "only the preset's own row is removed");
  assert.equal(coldRings()[0].min_tier, 3, "the manual row, not the preset's, is the one kept");
  assert.equal(doc.jewellery.wanted_mods.length, savedMods.length + 1);
  assert.equal(mapWizard.draft.presetRows.length, doc.jewellery.wanted_mods.length);
  assert.ok(mapWizard.draft.presetRows.every(owner => owner === null));
  assert.ok(!JSON.stringify(setupBody(mapWizard)).includes("presetRows"), "ownership never leaves the draft");
  doc.jewellery.wanted_mods = structuredClone(savedMods);
  mapWizard.draft.presetRows = [];
  mappingApplyPreset(mapWizard, "caster");
  assert.ok(setupEqual(doc.jewellery.wanted_mods.at(-1), caster));
  act("mod-add", { modClass: "Amulets" });
  assert.equal(doc.jewellery.wanted_mods.at(-1).class, "Amulets");
  act("chance-add", {});
  act("chance-remove", { chanceIndex: "0" });
  assert.equal(doc.chance_bases.always_include.length, 1);
  const body = setupBody(mapWizard);
  assert.equal(body.mode, "mapping-setup");
  assert.ok(!body.document.jewellery.wanted_mods.some(mod => !mod.text), "blank modifier rows are dropped");
  assert.equal(body.document.chance_bases.always_include.length, 0, "blank base rows are dropped");
  act("chance-reset", {});
  for (const [after, before] of [[doc.chance_bases.always_include, metadata.defaults.chance_bases.always_include],
    [doc.chance_bases.detour_at, shared.chance_bases.detour_at], [doc.jewellery.bases, shared.jewellery.bases],
    [doc.jewellery.counts, shared.jewellery.counts], [doc.jewels, shared.jewels], [doc.relics.rarities, ["Unique"]]]) {
    assert.ok(setupEqual(after, before), JSON.stringify(after) + " must equal " + JSON.stringify(before));
  }
  assert.equal(doc.mapping.exceptional, true);
  assert.equal(doc.mapping.magic_tiers.join(), "5");
  // Chance-base picker: a unique fills its base; a boss-only unique is not suggested and is flagged.
  mapWizard.uniques = [
    { name: "Adonia's Ego", base: "Siphoning Wand", itemClass: "Wands", chanceable: true },
    { name: "Boss Ring", base: "Gold Ring", itemClass: "Rings", chanceable: false, restrictedSource: "Some Boss" },
  ];
  act("chance-add", {});
  const pick = doc.chance_bases.always_include.length - 1;
  const typed = (field, value, type = "input") => setupMappingCardInput(mapWizard, {
    dataset: { chanceIndex: String(pick), chanceField: field }, type: "text", value, tagName: "INPUT", validity: { valid: true },
  }, { type });
  typed("unique", "adonia's");
  assert.equal(doc.chance_bases.always_include[pick].base, "", "a partial name fills nothing");
  typed("unique", "adonia's ego");
  assert.ok(setupEqual(doc.chance_bases.always_include[pick], { base: "Siphoning Wand", unique: "Adonia's Ego" }));
  assert.match(mapRoot.innerHTML, /Siphoning Wand → Adonia&#39;s Ego|Siphoning Wand → Adonia's Ego/);
  assert.match(mapRoot.innerHTML, /<option value="Adonia's Ego">Siphoning Wand<.option>/);
  assert.doesNotMatch(mapRoot.innerHTML, /<option value="Boss Ring"/, "boss-only uniques are not suggested");
  const chanceNote = { innerHTML: "" };
  mapRoot.querySelector = selector => selector.includes("data-chance-note") ? chanceNote : null;
  typed("base", "Rattling Sceptre");
  assert.match(chanceNote.innerHTML, /Adonia's Ego uses Siphoning Wand/, "a manual base that differs is pointed out");
  typed("base", "siphoning wand");
  assert.equal(chanceNote.innerHTML, "", "the hint clears once the base matches");
  typed("base", "Rattling Sceptre");
  mapRoot.querySelector = () => null;
  drawSetup(mapWizard);
  assert.match(mapRoot.innerHTML, /Adonia's Ego uses Siphoning Wand/);
  act("chance-fill", { chanceIndex: String(pick) });
  assert.equal(doc.chance_bases.always_include[pick].base, "Siphoning Wand");
  typed("unique", "Boss Ring", "change");
  assert.equal(doc.chance_bases.always_include[pick].base, "Siphoning Wand", "a boss-only unique fills nothing");
  assert.match(mapRoot.innerHTML, /Boss Ring drops only from Some Boss/);
  act("chance-remove", { chanceIndex: String(pick) });
  mapWizard.uniquesReady = false;
  assert.match(mappingChanceStatus(mapWizard), /not ready yet.*Manual base entry still works/);
  mapWizard.draft.step = 2;
  mapWizard.preview = null;
  drawSetup(mapWizard);
  assert.match(mapRoot.innerHTML, /Rare unidentified tiers/);
  assert.match(mapRoot.innerHTML, /Jewellery modifiers/);

  // Drafts saved before the category cards (main 2f47d53 and earlier) hold chance bases as a
  // base-to-Unique object and lack always_show, relic sizes and magic tiers. They resume at every step.
  const oldShared = structuredClone(mappingExample.info.shared);
  oldShared.chance_bases = { always_include: { "Heavy Belt": "Headhunter", "stellar amulet": "Astramentis" },
    detour_at: { value: 1, unit: "divine" } };
  delete oldShared.mapping.always_show;
  delete oldShared.mapping.magic_tiers;
  delete oldShared.relics?.hide_non_unique_sizes;
  const oldDraft = { flow: "mapping", step: 1, quickMapping: true, profile: "", baseFilter: "",
    baseShared: oldShared, document: structuredClone(oldShared), initialDocument: structuredClone(oldShared) };
  for (const step of [0, 1, 2]) {
    localStorage.setItem(setupDraftKey("mapping"), JSON.stringify({ ...oldDraft, step }));
    const saved = readSetupDraft("mapping");
    for (const key of ["baseShared", "document", "initialDocument"]) {
      assert.equal(JSON.stringify(saved[key].chance_bases.always_include), JSON.stringify([{ base: "Heavy Belt", unique: "Headhunter" },
        { base: "Utility Belt", unique: "Mageblood" }, { base: "stellar amulet", unique: "Astramentis" }]),
        "the old chance base object migrates like loot_policy.migrate_settings");
    }
    const oldWizard = { root: mapRoot, metadata, info: structuredClone(mappingExample.info), errors: [] };
    restoreSetupDraft(oldWizard, saved);
    drawSetup(oldWizard);
    assert.equal(oldWizard.draftFailure, undefined, "step " + step + " draws: " + oldWizard.draftFailure?.message);
    assert.match(mapRoot.innerHTML, step === 2 ? /Review and apply/ : /data-setup="next"/);
    if (step === 1) assert.match(mapRoot.innerHTML, /data-category="chance"/);
    assert.ok(setupEqual(setupBody(oldWizard).document.chance_bases, saved.document.chance_bases));
  }

  // A draft that cannot be drawn shows an error with Discard instead of leaving setup busy.
  const damaged = { root: mapRoot, metadata, info: structuredClone(mappingExample.info), errors: [], busy: true };
  const broken = structuredClone(oldDraft);
  broken.document.jewellery = { wanted_mods: "broken" };
  restoreSetupDraft(damaged, broken);
  drawSetup(damaged);
  assert.equal(damaged.busy, false);
  assert.ok(damaged.draftFailure);
  assert.equal(logged.length, 1);
  assert.match(mapRoot.innerHTML, /This saved draft could not be opened/);
  assert.match(mapRoot.innerHTML, /data-setup="discard-draft"/);
  assert.throws(() => restoreSetupDraft(damaged, { flow: "mapping", step: 0, quickMapping: true }), /no mapping settings/);

  // A slow preview shows elapsed time and Stop. Stop returns to the last step at once and keeps the draft;
  // the request is not aborted, and a token it returns later is released instead of shown.
  const focusRoot = { dataset: {}, querySelectorAll: () => [], closest: () => ({ getBoundingClientRect: () => ({ top: 0 }) }),
    querySelector: selector => selector === "[data-setup-heading]" ? { focus() {} } : null };
  const quick = fetch;
  const calls = [];
  let answer;
  const reply = data => ({ ok: true, json: async () => structuredClone(data) });
  globalThis.fetch = async (url, options) => {
    calls.push({ url, method: options.method, body: options.body });
    if (url === "/api/filter/preview" && options.method === "POST") return new Promise(resolve => { answer = resolve; });
    if (url === "/api/filter/schema") return reply(metadata);
    if (url.startsWith("/api/filter/setup/mapping")) return reply(mappingExample.info);
    return reply({});
  };
  const slow = { root: focusRoot, metadata, info: structuredClone(mappingExample.info), errors: [] };
  createSetupDraft(slow, "mapping");
  slow.draft.step = setupSteps.mapping.length;
  slow.busy = true;
  const pending = previewSetup(slow);
  drawSetup(slow);
  assert.match(focusRoot.innerHTML, /Building your preview.*data-setup="stop-preview"/);
  stopSetupPreview(slow);
  assert.equal(slow.busy, false);
  assert.equal(slow.draft.step, setupSteps.mapping.length - 1);
  assert.match(focusRoot.innerHTML, /Preview stopped/);
  assert.doesNotMatch(focusRoot.innerHTML, /stop-preview/);
  answer(reply({ token: "late" }));
  assert.equal(await pending, false);
  assert.equal(slow.preview, undefined, "a late preview is not shown");
  assert.ok(calls.some(call => call.method === "DELETE" && JSON.parse(call.body).token === "late"), "a late token is released");

  // Resuming a draft saved at Review draws the review step with progress and Stop before the preview answers.
  localStorage.setItem(setupDraftKey("mapping"), JSON.stringify({ ...slow.draft, step: setupSteps.mapping.length }));
  const resumed = { root: focusRoot, errors: [] };
  answer = null;
  const opening = openSetup(resumed, "mapping");
  while (!answer) await new Promise(resolve => setTimeout(resolve));
  assert.equal(resumed.busy, true);
  assert.match(focusRoot.innerHTML, /Review and apply/);
  assert.match(focusRoot.innerHTML, /Building your preview.*data-setup="stop-preview"/);
  stopSetupPreview(resumed);
  answer(reply({ token: "after-resume" }));
  await opening;
  assert.equal(resumed.busy, false);
  assert.match(focusRoot.innerHTML, /Preview stopped/, "a late answer does not redraw over the stopped wizard");
  assert.ok(calls.some(call => call.method === "DELETE" && JSON.parse(call.body).token === "after-resume"));
  globalThis.fetch = quick;

  // Base names merge case-insensitively, as loot_policy.migrate_settings does with str.casefold.
  const folded = migrateSetupShared({ chance_bases: { always_include: { "HEAVY BELT": "Other", "Straße": "A", "STRASSE": "B" } } });
  assert.equal(JSON.stringify(folded.chance_bases.always_include), JSON.stringify([
    { base: "Heavy Belt", unique: "Other" }, { base: "Utility Belt", unique: "Mageblood" }, { base: "Straße", unique: "B" }]));

  // Old drafts with price floors convert like the server's settings migration.
  const ex = value => ({ value, unit: "exalted" });
  const priced = migrateSetupShared({ confidence: {}, campaign: { currency: { ladder: [], hide_below: ex(0) } },
    mapping: { currency: { hide: { bases: ["Scroll of Wisdom"] }, below_floor: "hide" }, uniques: {},
               bands: [{ from: 5, overrides: { currency: { hide_below: ex(0.05) } } },
                       { from: 15, overrides: { currency: { hide_below: ex(2) }, fragments: {} } }] },
    gems: { lineage_wanted_at: ex(1), min_gem_level: 19 } });
  assert.equal(JSON.stringify(priced), JSON.stringify({ campaign: {},
    mapping: { currency: { hide: { bases: ["Scroll of Wisdom"] } },
               bands: [{ from: 5, overrides: { hide_below: "quiet" } }, { from: 15, overrides: { hide_below: "detour" } }] },
    gems: { min_gem_level: 19 } }));
  // A band's hide level falls back to the shared mapping level, then to hiding nothing extra.
  const levels = { mapping: { hide_below: "notable" } };
  assert.equal(mappingSetupSettings(levels, { overrides: { hide_below: "detour" } }).hide_below, "detour");
  assert.equal(mappingSetupSettings(levels, { overrides: {} }).hide_below, "notable");
  assert.equal(mappingSetupSettings({ mapping: {} }, { overrides: {} }).hide_below, "quiet");
})()
`, sandbox);
console.log("Setup draft error handling, merge and legacy exact floors passed.");
