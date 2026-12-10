"use strict";

let SETUP_PROFILE_WAYSTONE_OVERRIDES = false;
const setupProfileOverrides = draft => SETUP_PROFILE_WAYSTONE_OVERRIDES && draft?.flow === "mapping" && Boolean(draft.profile);
const setupProfileEdits = draft => setupProfileOverrides(draft) || Boolean(draft?.legacyProfileChanges);
const setupDraftKey = flow => "companion.filterSetup.v1." + flow;
const setupTitle = flow => flow === "campaign" ? "Campaign setup" : "Mapping setup";
const setupActStart = act => act.start || "act:" + (act.number ?? act);
const setupActLabel = act => act.label || "Act " + (act.number ?? act);
const setupEntryIcons = { campaign: "armour", mapping: "maps" };
// What each setup does, for a new start and for a saved draft.
const setupEntryHelp = {
  campaign: ["A filter for one character: weapons and armour to show in each act.",
    "Continue the campaign profile you started."],
  mapping: ["Endgame settings every profile shares: hidden tiers, highlights and stash searches.",
    "Continue the mapping changes you started."],
};
// Wait this long after the last change before asking for the keep search preview again.
const SETUP_SEARCH_DELAY_MS = 350;

function readSetupDraft(flow) {
  try {
    const draft = JSON.parse(localStorage.getItem(setupDraftKey(flow)));
    if (draft?.flow !== flow || !Number.isInteger(draft.step) || draft.step < 0) return null;
    if (flow === "campaign" && !draft.quickSetup) {
      draft.step = draft.step === 7 ? 1 : 0;
    }
    if (flow === "mapping") {
      if (!draft.quickMapping) draft.step = 0;
      migrateSetupMappingDraft(draft);
    }
    return draft.step <= setupSteps[flow].length ? draft : null;
  } catch (_) { return null; }
}

function saveSetupDraft(wizard) {
  if (fixture || !wizard.draft) return;
  try { localStorage.setItem(setupDraftKey(wizard.draft.flow), JSON.stringify(wizard.draft)); }
  catch (_) { wizard.storageError = true; }
}

function removeSetupDraft(flow) {
  try { localStorage.removeItem(setupDraftKey(flow)); } catch (_) { /* Storage may be disabled. */ }
}

function setupCampaignDocument(wizard, active) {
  const { info, draft } = wizard;
  const document = structuredClone(active || {});
  const previous = document.campaign || {};
  const acts = info.acts;
  const defence = (draft.buildMode === "loaded" && draft.build.defences.length > 0) ? draft.build.defences : null;
  const recommended = { action: "minimal" };
  const windows = acts.map((act, index) => {
    const start = setupActStart(act);
    return {
      ...(index ? { from: start } : {}),
      to: acts[index + 1] ? setupActStart(acts[index + 1]) : "maps",
      allow: [...((active ? info.defenceByAct?.[index] : defence) || [])],
    };
  });
  document.campaign = { ...info.defaults, rares: recommended, ...previous, defence: windows };
  setQuickCampaignDefaults(document.campaign);
  document.wanted ??= [];
  const gear = !active && draft.buildMode === "loaded" ? draft.build : previous;
  document.campaign.weapons = structuredClone(gear.weapons || []);
  document.campaign.offhand = structuredClone(gear.offhand || []);
  return document;
}

function setQuickCampaignDefaults(campaign) {
  campaign.gear_rarities = ["Magic", "Rare"];
  campaign.hide_other_armour = true;
  setSetupSalvage(campaign, campaign.crafting?.action !== "hide");
  campaign.rares = { ...setupRaresKept(campaign.rares), action: campaign.rares?.action === "hide" ? "hide" : "minimal" };
}

// Quick setup sets only the action of Rares for gold; a chosen end for the early all-gear window stays.
function setupRaresKept(rares) {
  return rares?.all_gear_until === undefined ? {} : { all_gear_until: rares.all_gear_until };
}

function setSetupSalvage(campaign, enabled) {
  campaign.crafting = { action: enabled ? "show" : "hide", to: "maps",
    rarities: enabled ? ["Normal", "Magic", "Rare"] : ["Normal", "Magic"] };
}

function setupMappingDocument(shared) {
  const document = structuredClone(shared);
  const mapping = document.mapping;
  mapping.waystones ??= { relative_to_current: -1 };
  mapping.tablets ??= { rarities: ["Magic", "Rare", "Unique"] };
  mapping.keep_search = { exact_floors: false, ...mapping.keep_search };
  return document;
}

// Before the list form, saved settings merged a base-to-Unique object over these defaults
// (LEGACY_CHANCE_BASES in loot_policy.py). Drafts saved by that wizard still hold the object.
const legacySetupChanceBases = { "Heavy Belt": "Headhunter", "Utility Belt": "Mageblood" };

// The old Exalted Orb cutoffs by the level they started, as in loot_policy.LEGACY_CUTOFFS.
const setupLegacyCutoffs = [[40, "wanted"], [6, "valuable"], [1.5, "detour"], [0.2, "notable"]];

function setupLevelForFloor(floor) {
  if (!floor || typeof floor !== "object" || (floor.unit ?? "exalted") !== "exalted" || typeof floor.value !== "number") return null;
  return setupLegacyCutoffs.find(([cutoff]) => floor.value >= cutoff)?.[1] ?? null;
}

function migrateSetupPrices(shared) {
  // Mirrors the price part of loot_policy.migrate_settings: band floors become hide levels and
  // the other price settings are dropped, so an old draft still previews.
  if (!shared || typeof shared !== "object") return;
  delete shared.confidence;
  delete shared.price_refresh;
  const strip = (section, band) => {
    const currency = section.currency;
    if (currency && typeof currency === "object") {
      if ("hide_below" in currency) {
        const level = setupLevelForFloor(currency.hide_below);
        if (level || band) section.hide_below = level || "quiet";
      }
      for (const key of ["ladder", "hide_below", "quality_never_hide", "below_floor"]) delete currency[key];
      if (!Object.keys(currency).length) delete section.currency;
    }
    delete section.fragments;
    delete section.uniques;
  };
  if (shared.campaign?.currency) strip(shared.campaign, false);
  delete shared.campaign?.hide_below;
  if (shared.mapping && typeof shared.mapping === "object") {
    strip(shared.mapping, false);
    for (const band of Array.isArray(shared.mapping.bands) ? shared.mapping.bands : []) {
      if (band?.overrides && typeof band.overrides === "object") strip(band.overrides, true);
    }
  }
  delete shared.relics?.unique_detour_at;
  delete shared.chance_bases?.detour_at;
  delete shared.chance_bases?.on_the_way_at;
  delete shared.gems?.lineage_wanted_at;
}

function migrateSetupShared(shared) {
  // Mirrors loot_policy.migrate_settings, so a draft compares equal to the settings the server reads.
  migrateSetupPrices(shared);
  const section = shared?.chance_bases;
  const pairs = section?.always_include;
  if (!pairs || typeof pairs !== "object" || Array.isArray(pairs)) return shared;
  const merged = new Map();
  for (const [base, unique] of [...Object.entries(legacySetupChanceBases), ...Object.entries(pairs)]) {
    // Upper then lower case matches Python's str.casefold for base names (ß, final sigma, ligatures).
    const key = base.toUpperCase().toLowerCase();
    if (!merged.has(key)) merged.set(key, { base });
    merged.get(key).unique = unique;
  }
  section.always_include = [...merged.values()];
  return shared;
}

function migrateSetupMappingDraft(draft) {
  for (const key of ["baseShared", "document", "initialDocument"]) {
    if (draft[key] && typeof draft[key] === "object") migrateSetupShared(draft[key]);
  }
  // Fill the quick-setup fields a draft from an older wizard may lack, as a new draft would have them.
  for (const key of ["document", "initialDocument"]) {
    if (draft[key]?.mapping && typeof draft[key].mapping === "object") draft[key] = setupMappingDocument(draft[key]);
  }
}

function createSetupDraft(wizard, flow) {
  const { info } = wizard;
  const active = info.policy;
  const draft = { flow, step: 0, profile: info.profile, baseProfile: active, baseFilter: info.baseFilter || "" };
  wizard.draft = draft;
  if (flow === "campaign") {
    draft.target = "new";
    draft.newName = info.newName || "Campaign";
    draft.quickSetup = true;
    draft.gearDefaultsVersion = 2;
    draft.baseFilter = info.baseFilter || "";
    draft.build = info.build;
    draft.buildMode = info.build?.weapons.length || info.build?.offhand.length || info.build?.defences.length ?
      "loaded" : "manual";
    draft.document = setupCampaignDocument(wizard, null);
    draft.playStyles = setupStylesForWeapons(draft.document.campaign.weapons, wizard.info);
    draft.armourMixVersion = 1;
  } else {
    draft.baseShared = info.shared;
    draft.quickMapping = true;
    draft.document = setupMappingDocument(info.shared);
    if (setupProfileOverrides(draft)) draft.profileDocument = structuredClone(active);
  }
  draft.initialDocument = flow === "campaign" && draft.buildMode === "loaded" ?
    setupCampaignDocument({ info, draft: { ...draft, buildMode: "manual" } }, null) :
    structuredClone(draft.document);
}

const legacyMappingFields = [
  [["mapping", "tablets", "rarities"], "Tablet rarities"],
  [["mapping", "hide_below"], "Hidden levels"],
  [["early_league"], "Early league"],
  [["signals_from"], "Sound, beam and minimap icon"],
  [["chance_bases"], "Chance bases"],
  [["crafting_bases"], "Crafting bases"],
  [["reroll_bases"], "Reroll bases"],
  [["jewellery", "bases"], "Jewellery bases"],
  [["jewellery", "wanted_mods"], "Jewellery wanted modifiers"],
  [["jewels"], "Jewels"],
  [["unidentified"], "Unidentified gear"],
  [["relics"], "Relics"],
];

function legacyMappingBaseChanged(saved, info) {
  return saved.baseFilter !== undefined &&
    (saved.baseFilter || "") !== (saved.initialBaseFilter ?? info.baseFilter ?? "");
}

function legacyMappingChanges(saved, info = {}) {
  const labels = legacyMappingFields.filter(([path]) =>
    !setupEqual(filterGet(saved.baseShared, path), filterGet(saved.document, path))).map(([, label]) => label);
  const bandValues = (document, path) => (document.mapping?.bands ?? [])
    .flatMap(band => {
      const value = filterGet(band.overrides, path);
      return value === undefined ? [] : [[band.from, band.to, value]];
    });
  for (const [path, label] of [[["hide_below"], "Hidden levels"]]) {
    if (!labels.includes(label) && !setupEqual(bandValues(saved.baseShared, path), bandValues(saved.document, path))) {
      labels.push(label);
    }
  }
  if (saved.profileDocument !== undefined && !setupEqual(saved.baseProfile, saved.profileDocument)) {
    labels.push("Profile overrides");
  }
  if (legacyMappingBaseChanged(saved, info)) labels.push("Base filter");
  return labels;
}

function resolveLegacyMapping(wizard, keep) {
  const saved = wizard.legacyMapping;
  wizard.legacyMapping = null;
  if (keep) {
    saved.legacyProfileChanges = Boolean(saved.profile) && legacyMappingChanges(saved, wizard.info)
      .some(label => label === "Profile overrides" || label === "Base filter");
    saved.legacyBaseFilterChanged = saved.legacyProfileChanges && legacyMappingBaseChanged(saved, wizard.info);
    restoreSetupDraft(wizard, saved);
    wizard.mappingNotice = "Kept the old mapping draft, including its advanced edits.";
  } else {
    removeSetupDraft("mapping");
    createSetupDraft(wizard, "mapping");
    wizard.mappingNotice = "Discarded the old mapping draft and started from saved settings.";
  }
}

function restoreSetupDraft(wizard, saved) {
  const section = saved.flow === "campaign" ? "campaign" : "mapping";
  if (!saved.document?.[section] || typeof saved.document[section] !== "object") {
    throw new Error("The draft has no " + section + " settings.");
  }
  wizard.draft = saved;
  if (saved.flow === "mapping" && !saved.quickMapping) {
    saved.step = 0;
    saved.quickMapping = true;
  }
  if (setupProfileEdits(saved)) saved.profileDocument ??= structuredClone(saved.baseProfile);
  if (saved.flow === "campaign" && !saved.quickSetup) {
    const campaign = saved.document.campaign;
    setQuickCampaignDefaults(campaign);
    saved.quickSetup = true;
  }
  if (saved.flow === "campaign") {
    const campaign = saved.document.campaign;
    saved.playStyles ??= setupStylesForWeapons(campaign.weapons, wizard.info);
    if (!saved.armourMixVersion) {
      for (const document of [saved.document, saved.initialDocument]) {
        if (!document?.campaign) continue;
        setQuickCampaignDefaults(document.campaign);
        for (const row of document.campaign.defence || []) row.allow = migrateSetupDefence(row.allow);
      }
      // Older drafts recorded the selections but did not record how they were made.
      saved.armourEdited = saved.target === "active" || campaign.defence.some(row => row.allow.length > 0);
      saved.armourMixVersion = 1;
    }
  }
  if (saved.initialDocument && (saved.flow !== "campaign" || saved.gearDefaultsVersion === 2)) return;
  if (saved.flow === "mapping") {
    saved.initialDocument = setupMappingDocument(saved.baseShared);
  } else {
    const active = saved.target === "active" ? saved.baseProfile : null;
    const info = { ...wizard.info, acts: saved.acts ?? wizard.info.acts };
    if (active && !setupEqual(active.campaign?.defence, info.policy?.campaign?.defence)) {
      const starts = info.acts.map(setupActStart);
      const position = (value, fallback) => value == null ? fallback :
        value === "maps" ? starts.length : starts.indexOf(String(value));
      info.defenceByAct = starts.map((_, index) =>
        active.campaign?.defence?.find(row =>
          position(row.from, 0) <= index && index < position(row.to, starts.length))?.allow ??
        (active.campaign?.defence?.length ? [] : null));
    }
    saved.initialDocument = setupCampaignDocument({ info, draft: { ...saved, buildMode: "manual" } }, active);
    saved.gearDefaultsVersion = 2;
    if (!saved.build?.weapons.length && !saved.build?.offhand.length && !saved.build?.defences.length) {
      saved.buildMode = "manual";
    }
  }
}

function setupEqual(left, right) {
  if (left === right) return true;
  if (!left || !right || typeof left !== "object" || typeof right !== "object" ||
      Array.isArray(left) !== Array.isArray(right)) return false;
  const keys = Object.keys(left);
  return keys.length === Object.keys(right).length && keys.every(key =>
    Object.hasOwn(right, key) && setupEqual(left[key], right[key]));
}

function setupRebaseChanges(base, draft, current, path = []) {
  if (setupEqual(base, draft) || setupEqual(draft, current)) return [];
  const record = value => value && typeof value === "object" && !Array.isArray(value);
  const objectEdits = record(draft) && [base, current].every(value => value === undefined || record(value)) &&
    (current !== undefined || base === undefined);
  const sameWaystoneMode = path.slice(-2).join(".") !== "mapping.waystones" ||
    [draft, current].every(value => (value?.min_tier !== undefined) === (base?.min_tier !== undefined));
  const records = objectEdits && sameWaystoneMode;
  const fields = path.join(".") === "reroll_bases" ? ["class"] : ["from", "to"];
  const alignedRows = ["campaign.defence", "mapping.bands", "reroll_bases"].includes(path.join(".")) &&
    [base, draft, current].every(value => Array.isArray(value) && value.length === base.length) &&
    base.every((row, index) => [draft[index], current[index]].every(other => fields.every(key => row[key] === other[key])));
  if (records || alignedRows) {
    return [...new Set([...Object.keys(base || {}), ...Object.keys(draft)])].flatMap(key =>
      setupRebaseChanges(base?.[key], draft[key], current?.[key], [...path, key]));
  }
  return [{ path, draft, current, conflict: !setupEqual(base, current) }];
}

function setupOptionsPath(flow, draft) {
  return "setup/" + flow + ((draft?.target === "active" || setupProfileEdits(draft) || (flow === "mapping" && draft && !draft.quickMapping && draft.profile)) ?
    "?profile=" + encodeURIComponent(draft.profile) : "");
}

async function startSetupRebase(wizard) {
  const { draft } = wizard;
  wizard.busy = true;
  drawSetup(wizard);
  try {
    const info = await filterRequest(setupOptionsPath(draft.flow, draft));
    const document = draft.flow === "mapping" ? setupMappingDocument(info.shared) :
      setupCampaignDocument({ info, draft: { ...draft, buildMode: "manual" } },
        draft.target === "active" ? info.policy : null);
    const changes = setupRebaseChanges(draft.initialDocument, draft.document, document);
    const profileDocument = setupProfileEdits(draft) ? structuredClone(info.policy) : null;
    if (profileDocument) {
      changes.push(...setupRebaseChanges(draft.baseProfile, draft.profileDocument, profileDocument)
        .map(change => ({ ...change, profile: true })));
    }
    wizard.rebase = { info, document, profileDocument, changes };
    wizard.message = "";
    if (!changes.some(change => change.conflict)) finishSetupRebase(wizard);
  } catch (error) { setupError(wizard, error); }
  finally {
    wizard.busy = false;
    drawSetup(wizard, true);
  }
}

function finishSetupRebase(wizard) {
  const { info, document, profileDocument, changes } = wizard.rebase;
  const { draft } = wizard;
  draft.initialDocument = structuredClone(document);
  changes.forEach(({ path, draft: value, conflict, profile }, index) => {
    if (conflict && !wizard.root.querySelector('[data-setup-conflict="' + index + '"]').checked) return;
    const parent = path.slice(0, -1).reduce((node, key) => node[key] ??= {}, profile ? profileDocument : document);
    const key = path.at(-1);
    if (value === undefined) delete parent[key];
    else parent[key] = structuredClone(value);
  });
  wizard.info = info;
  draft.profile = info.profile;
  draft.baseProfile = info.policy;
  draft.baseShared = info.shared;
  draft.acts = info.acts;
  draft.document = document;
  // Rebased rows are no longer the ones a preset added in this draft.
  draft.presetRows = [];
  draft.presetActive = [];
  if (profileDocument) draft.profileDocument = profileDocument;
  wizard.search = null;
  wizard.rebase = null;
  wizard.stale = false;
  saveSetupDraft(wizard);
  if (draft.flow === "mapping" && draft.step === 1) updateSetupSearch(wizard);
}

function setupRebaseMarkup(wizard) {
  const show = value => esc(value === undefined ? "Unset" : typeof value === "boolean" ?
    (value ? "On" : "Off") : typeof value === "object" ? JSON.stringify(value) : value);
  return '<div class="fm-stack"><h4>Conflicting changes</h4><p>Uncheck any edit you want to drop.</p>' +
    wizard.rebase.changes.map((change, index) => change.conflict ?
      '<div class="fm-setup-conflict"><div class="fm-choices"><label><input type="checkbox" checked data-setup-conflict="' +
      index + '"> Keep my change to ' +
      (change.profile ? "Profile / " : "") + esc(change.path.map(part => /^\d+$/.test(part) ? "Entry " + (Number(part) + 1) : filterLabel(part)).join(" / ")) +
      "</label></div><p>Draft " + show(change.draft) + "</p><p>Saved " + show(change.current) + "</p></div>" : "").join("") +
    '<button type="button" data-setup="finish-rebase">Update draft</button></div>';
}

function mountFilterSetup(root) {
  const wizard = { root, errors: [] };
  root.onclick = event => setupClick(wizard, event);
  root.onchange = event => setupInput(wizard, event);
  root.oninput = event => {
    if (!event.target.matches("input:not([type=checkbox]), textarea")) return;
    setupInput(wizard, event);
  };
  root.onsubmit = event => {
    event.preventDefault();
    const pin = new FormData(event.target).get("pin");
    if (wizard.pin && pin) applySetup(wizard, pin);
  };
  const example = fixture?.filterSetup;
  if (example) {
    wizard.metadata = example.metadata;
    wizard.info = example.info;
    createSetupDraft(wizard, example.flow);
    wizard.draft.step = example.flow === "campaign" ? Number(Boolean(example.preview)) : example.step;
    if (example.keepSearch) wizard.draft.document.mapping.keep_search = structuredClone(example.keepSearch);
    wizard.preview = example.preview;
    wizard.search = example.search;
    if (example.error) setupError(wizard, example.error);
  }
  drawSetup(wizard, Boolean(example));
}

function applySetupBuild(wizard, draft, build) {
  if (wizard.draft !== draft || wizard.busy || draft.step !== 0 || draft.target !== "new" ||
      draft.armourEdited || draft.weaponsEdited || !build ||
      !(build.weapons.length || build.offhand.length || build.defences.length)) return false;
  draft.build = build;
  draft.buildMode = "loaded";
  const campaign = draft.document.campaign;
  campaign.weapons = [...build.weapons];
  campaign.offhand = [...build.offhand];
  if (build.defences.length) campaign.defence.forEach(row => { row.allow = [...build.defences]; });
  if (!draft.playStyles.length) draft.playStyles = setupStylesForWeapons(build.weapons, wizard.info);
  return true;
}

async function fetchSetupBuild(wizard, draft) {
  try {
    const { build } = await filterRequest("setup/campaign/build");
    if (!applySetupBuild(wizard, draft, build)) return;
    saveSetupDraft(wizard);
    const focused = wizard.root.contains(document.activeElement) ? document.activeElement : null;
    const selection = focused?.matches('input[type="text"]') ?
      [focused.selectionStart, focused.selectionEnd] : null;
    const control = focused && ["INPUT", "BUTTON", "SELECT", "SUMMARY"].includes(focused.tagName);
    drawSetup(wizard);
    if (control) {
      const replacement = [...wizard.root.querySelectorAll(focused.tagName)].find(candidate =>
        setupEqual({ ...candidate.dataset }, { ...focused.dataset }) &&
        candidate.getAttribute("name") === focused.getAttribute("name"));
      replacement?.focus({ preventScroll: true });
      if (selection && replacement) replacement.setSelectionRange(...selection);
    }
  } catch (_) { /* Manual setup is available without the saved build. */ }
}

async function openSetup(wizard, flow) {
  let prefillDraft;
  let abandoned = false;
  wizard.busy = true;
  wizard.message = "";
  wizard.mappingNotice = "";
  wizard.errors = [];
  wizard.search = null;
  wizard.searchError = "";
  wizard.stale = false;
  wizard.rebase = null;
  wizard.notice = "";
  wizard.draftFailure = null;
  drawSetup(wizard);
  try {
    const saved = readSetupDraft(flow);
    [wizard.metadata, wizard.info] = await Promise.all([filterRequest("schema"), filterRequest(setupOptionsPath(flow, saved))]);
    SETUP_PROFILE_WAYSTONE_OVERRIDES = Boolean(wizard.metadata.profileWaystoneOverrides);
    try {
      if (saved?.flow === "mapping" && !saved.quickMapping) {
        wizard.legacyMapping = saved;
        if (legacyMappingChanges(saved, wizard.info).length) return;
        resolveLegacyMapping(wizard, false);
      } else if (saved) {
        restoreSetupDraft(wizard, saved);
        if (setupProfileEdits(saved) && saved.profile !== wizard.info.profile) wizard.stale = true;
      } else {
        createSetupDraft(wizard, flow);
        if (flow === "campaign" && wizard.info.buildPending) prefillDraft = wizard.draft;
      }
    } catch (error) {
      if (!saved) throw error;
      // A saved draft this version cannot restore offers Discard instead of a stuck panel.
      wizard.legacyMapping = null;
      wizard.draft = saved;
      wizard.draftFailure = error;
      return;
    }
    wizard.info.acts = wizard.draft.flow === "campaign" ?
      (wizard.draft.acts ?? wizard.info.acts) : undefined;
    wizard.draft.acts = wizard.info.acts;
    saveSetupDraft(wizard);
    if (wizard.draft.step === setupSteps[flow].length && !wizard.stale) {
      // Show the review step with its progress and Stop while the preview builds.
      drawSetup(wizard, true);
      abandoned = !await previewSetup(wizard);
    } else if (wizard.draft.flow === "mapping" && wizard.draft.step === 1) {
      void loadSetupUniques(wizard);
      await updateSetupSearch(wizard);
    }
  } catch (error) { setupError(wizard, error); }
  finally {
    // A stopped preview already returned the wizard to the last step; a late answer changes nothing.
    if (!abandoned) {
      wizard.busy = false;
      drawSetup(wizard, true);
      if (prefillDraft) void fetchSetupBuild(wizard, prefillDraft);
    }
  }
}

function setupEditor(wizard, profile = false) {
  const { draft, root, metadata, errors } = wizard;
  const campaign = draft.flow === "campaign";
  const shared = !campaign && !profile;
  const document = profile ? draft.profileDocument : draft.document;
  const defaults = shared ? setupMappingDefaults(wizard, document) :
    { overrides: campaign ? wizard.info.shared : {} };
  const editor = { root, metadata, document, defaults, errors, profile: shared ? null : draft.profile || "",
    render: () => drawSetup(wizard) };
  const issues = errors.filter(issue => (issue.path[0] === "profile") === profile)
    .map(issue => profile ? { ...issue, path: issue.path.slice(1) } : issue);
  editor.context = { ...filterFormContext(filterEditorSchema(editor), document, metadata, issues, shared),
    guided: true, labels: {}, milestones: campaign ? [...wizard.info.acts.map(setupActStart), "maps"] : undefined };
  return editor;
}

function drawSetup(wizard, focus = false) {
  if (wizard.draftFailure) return drawSetupFailure(wizard);
  try {
    renderSetup(wizard, focus);
  } catch (error) {
    if (!wizard.draft && !wizard.legacyMapping) throw error;
    // A draft the wizard cannot draw, such as one saved by an older version, must not leave setup stuck.
    console.error(error);
    wizard.busy = false;
    wizard.draftFailure = error;
    drawSetupFailure(wizard);
  }
}

function drawSetupFailure(wizard) {
  const { root } = wizard;
  const flow = wizard.draft?.flow ?? "mapping";
  root.dataset.setupOpen = "yes";
  delete root.dataset.setupStep;
  root.innerHTML = '<div class="fm-stack"><h3>' + esc(setupTitle(flow)) + "</h3>" +
    '<p class="fm-error" role="alert">This saved draft could not be opened: ' + esc(wizard.draftFailure.message) + "</p>" +
    "<p>It was probably saved by an older version of setup. Discard it to start again from your saved settings, " +
    "or close setup and keep the draft for now.</p>" +
    '<div class="fm-controls"><button type="button" class="fm-primary" data-setup="discard-draft">Discard draft</button>' +
    '<button type="button" data-setup="close-draft">Close</button></div></div>';
}

function setupElapsed(wizard) {
  return Math.round((Date.now() - wizard.previewRequest.started) / 1000) + " s";
}

function renderSetup(wizard, focus) {
  const { root, draft } = wizard;
  root.dataset.setupOpen = draft ? "yes" : "no";
  if (wizard.legacyMapping) {
    root.innerHTML = '<div class="fm-stack"><h3>Old mapping draft</h3>' +
      '<p>These edits are outside quick setup. Keep them and resume, or discard the draft and start from saved settings.</p><ul>' +
      legacyMappingChanges(wizard.legacyMapping, wizard.info).map(label => "<li>" + esc(label) + "</li>").join("") +
      '</ul><div class="fm-controls"><button type="button" data-setup="legacy-keep">Keep</button>' +
      '<button type="button" data-setup="legacy-discard">Discard</button></div></div>';
    return;
  }
  if (!draft) {
    delete root.dataset.setupStep;
    root.innerHTML = '<div class="fm-stack">' +
      (wizard.message ? '<p role="status" class="' + (wizard.failed ? "fm-error" : "fm-notice") + '">' +
        esc(wizard.message) + "</p>" : "") +
      '<div class="fm-setup-start">' + Object.keys(setupSteps).map(flow => {
        const resume = Boolean(readSetupDraft(flow));
        const label = resume ? "Resume " + setupTitle(flow).toLowerCase() :
          flow === "campaign" ? "New campaign profile" : setupTitle(flow);
        // The button is named by its label alone; the line under it describes the flow.
        return '<button type="button" class="fm-setup-entry' + (resume ? " fm-setup-resume" : "") +
          '" data-setup="' + flow + '" aria-label="' + esc(label) + '" aria-describedby="setup-entry-' + flow + '"' +
          (wizard.busy ? " disabled" : "") + ">" + deskIcon(setupEntryIcons[flow]) + "<span><strong>" + esc(label) +
          '</strong><small id="setup-entry-' + flow + '">' + esc(setupEntryHelp[flow][resume ? 1 : 0]) +
          "</small></span></button>";
      }).join("") + "</div></div>";
    return;
  }
  const open = [...root.querySelectorAll("details[open][data-fm-open]")].map(node => node.dataset.fmOpen);
  wizard.openSetupGroups = root.dataset.setupStep === String(draft.step) && root.dataset.setupFlow === draft.flow &&
    root.querySelector("[data-setup-group]") ? new Set([...root.querySelectorAll("details[open][data-setup-group]")]
      .map(node => node.dataset.setupGroup)) : undefined;
  const previousStep = Number(root.dataset.setupStep ?? draft.step);
  const transitioned = root.dataset.setupFlow === draft.flow && previousStep !== draft.step;
  const previousMore = root.querySelector("[data-quick-more]");
  if (previousMore) wizard.moreOptions = previousMore.open;
  root.dataset.setupStep = draft.step;
  root.dataset.setupFlow = draft.flow;
  const total = setupSteps[draft.flow].length + 1;
  const review = draft.step === total - 1;
  const quick = draft.flow === "campaign";
  const [title, reason] = review ? ["Review and apply", ""] : setupSteps[draft.flow][draft.step];
  const icon = review ? "ready" : quick ? "armour" : draft.step === 0 ? "waystones" : "maps";
  wizard.editor = setupEditor(wizard);
  if (setupProfileOverrides(draft)) wizard.profileEditor = setupEditor(wizard, true);
  const preview = wizard.preview;
  let content;
  if (wizard.rebase) {
    content = setupRebaseMarkup(wizard);
  } else if (!review) {
    content = quick ? setupCampaignMarkup(wizard, wizard.editor) : setupMappingMarkup(wizard, wizard.editor);
  } else if (quick) {
    content = setupCampaignReview(wizard);
    if (preview) {
      content += '<details class="fm-group" data-fm-open="campaign-ground"' +
        (open.includes("campaign-ground") ? " open" : "") + '><summary>Compare ground labels</summary>' +
        filterPreviewMarkup(preview, wizard.metadata, new Set(open)) + "</details>";
    }
  } else {
    content = setupMappingReview(wizard);
    if (preview) {
      content += '<details class="fm-group" data-fm-open="mapping-ground"' +
        (open.includes("mapping-ground") ? " open" : "") + '><summary>Compare ground labels</summary>' +
        filterPreviewMarkup(preview, wizard.metadata, new Set(open)) + "</details>";
    }
  }
  const startProgress = ((transitioned ? previousStep : draft.step) + 1) / total * 100;
  const endProgress = (draft.step + 1) / total * 100;
  root.innerHTML = '<div class="fm-stack fm-setup' + (transitioned ? ' fm-setup-transition' : '') +
    '"><div class="fm-setup-head"><h3>' + esc(setupTitle(draft.flow)) + "</h3><p>" +
    (draft.step + 1) + " / " + total + '</p></div><div class="fm-setup-progress" role="progressbar" aria-label="Setup progress"' +
    ' aria-valuemin="0" aria-valuemax="' + total + '" aria-valuenow="' + (draft.step + 1) +
    '" style="--progress-from:' + startProgress + '%;--progress-to:' + endProgress + '%"><span></span></div>' +
    '<h4 tabindex="-1" data-setup-heading>' + deskIcon(icon) + esc(title) + '</h4>' +
    (reason ? '<p class="fm-help">' + esc(reason) + "</p>" : "") +
    (wizard.mappingNotice && draft.flow === "mapping" ? '<p class="fm-notice" role="status">' + esc(wizard.mappingNotice) + "</p>" : "") +
    (wizard.notice ? '<p class="fm-notice" role="status">' + esc(wizard.notice) + "</p>" : "") +
    (wizard.message && !wizard.errors.some(issue => issue.path[0] === "newName") ?
      '<p class="fm-error" role="alert">' + esc(wizard.message) + "</p>" : "") +
    (wizard.storageError ? '<p class="fm-error">This browser could not save the draft for later.</p>' : "") +
    (wizard.busy ? '<p class="fm-setup-busy" role="status">' +
      (review ? (preview ? "Compiling and saving your filter…" : "Building your preview… <span data-setup-elapsed>" +
        (wizard.previewRequest ? setupElapsed(wizard) : "") + '</span> <button type="button" data-setup="stop-preview">Stop</button>') :
        "Working…") + "</p>" : "") +
    (wizard.stale && !wizard.rebase ? '<button type="button" data-setup="rebase"' +
      (wizard.busy ? ' disabled' : '') + '>Update draft to current settings</button>' : "") +
    (wizard.pin ? filterDialogMarkup({ dialog: "pin" }) : "") +
    '<fieldset class="fm-surface"' + (wizard.busy || wizard.pin ? " disabled" : "") + ">" + content +
    '<div class="fm-controls fm-setup-nav">' +
    (draft.step ? '<button type="button" data-setup="back">Back</button>' : "") +
    '<button type="button" data-setup="cancel">Cancel</button>' +
    '<button type="button" data-setup="later">Finish later</button>' +
    (wizard.rebase || wizard.stale ? "" :
      '<button type="button" class="fm-primary" data-setup="' + (review ? (preview ? "apply" : "preview") : "next") + '">' +
      (review ? (preview ? (quick && draft.target === "new" ? "Create and compile" : "Apply and compile") : "Preview changes") :
        (draft.step === total - 2 ? "Review changes" : "Next")) +
      "</button>") + "</div></fieldset></div>";
  if (focus) {
    const heading = root.querySelector("[data-setup-heading]");
    heading.focus({ preventScroll: true });
    const desk = $("desk");
    const scroller = getComputedStyle(desk).overflowY === "visible" ? desk.closest(".scr") : desk;
    scroller.scrollTop += root.closest(".desk-card").getBoundingClientRect().top - scroller.getBoundingClientRect().top - 14;
  }
  if (wizard.pin) root.querySelector('input[name="pin"]').focus();
}

function updateSetupDefenceButtons(wizard) {
  const { draft } = wizard;
  const defence = draft.document.campaign.defence;
  const note = wizard.root.querySelector("[data-armour-combination-note]");
  if (note) note.textContent = setupArmourCombinationNote(draft);
  for (const hint of wizard.root.querySelectorAll("[data-combination-armour]:not([hidden])")) {
    hint.hidden = true;
    const button = hint.closest("[data-combination]");
    button.setAttribute("aria-label", setupGearCombinations[button.dataset.combination][0]);
  }
  for (const button of wizard.root.querySelectorAll("[data-defence-column]")) {
    button.setAttribute("aria-pressed", setupDefenceColumn(defence, button.dataset.defenceColumn));
  }
  for (const button of wizard.root.querySelectorAll("[data-setup-defence]")) {
    const { setupDefence, defenceType } = button.dataset;
    button.setAttribute("aria-pressed", defence[Number(setupDefence)].allow.includes(defenceType));
  }
}

function updateMappingBand(wizard, action, index, value) {
  const document = wizard.draft.document;
  const rows = mappingSetupBands(document.mapping, mappingSetupMax(wizard));
  const band = rows[index];
  switch (action) {
    case "edge":
      rows[index + 1].from = band.to = value;
      break;
    case "split": {
      const next = structuredClone(band);
      next.from = band.to = value;
      rows.splice(index + 1, 0, next);
      break;
    }
    case "waystone":
      band.overrides.waystones = value ? { min_tier: value } :
        { relative_to_current: document.mapping.waystones?.relative_to_current ?? -1 };
      break;
    case "hide":
      band.overrides.hide_below = value;
      break;
  }
  document.mapping.bands = rows;
}

const mappingCardActions = ["mapping-switch", "mapping-list", "mod-preset", "mod-add", "mod-remove",
  "chance-add", "chance-remove", "chance-reset", "chance-fill"];

async function loadSetupUniques(wizard) {
  // The unique names for the chance-base picker load once, after the wizard is drawn.
  if (fixture || wizard.uniques || wizard.uniquesLoading) return;
  wizard.uniquesLoading = true;
  try {
    const result = await filterRequest("setup/uniques");
    wizard.uniques = result.uniques;
    wizard.uniquesReady = result.ready !== false;
  } catch (_) {
    wizard.uniques = [];
  } finally {
    wizard.uniquesLoading = false;
  }
  const list = wizard.root.querySelector("#setup-chance-uniques");
  if (list) list.innerHTML = mappingChanceOptions(wizard);
  // A unique typed before the list arrived still gets its base, without redrawing under the cursor.
  const rows = wizard.draft?.flow === "mapping" ? filterGet(wizard.draft.document, ["chance_bases", "always_include"]) ?? [] : [];
  (Array.isArray(rows) ? rows : []).forEach((row, index) => {
    if (row.base?.trim() || !fillChanceBase(wizard, index)) return;
    const base = wizard.root.querySelector('[data-chance-field="base"][data-chance-index="' + index + '"]');
    if (base) base.value = row.base;
    const title = wizard.root.querySelector('[data-chance-title="' + index + '"]');
    if (title) title.textContent = mappingChanceTitle(row);
    saveSetupDraft(wizard);
  });
  const status = wizard.root.querySelector("[data-chance-status]");
  if (status) status.textContent = mappingChanceStatus(wizard);
}

function fillChanceBase(wizard, index) {
  const row = mappingEditableList(wizard, ["chance_bases", "always_include"])[index];
  const match = mappingChanceUnique(wizard, row?.unique);
  if (!match?.chanceable) return false;
  row.unique = match.name;
  row.base = match.base;
  return true;
}

function mappingEditableList(wizard, path) {
  // Copy the effective list into the draft before the first edit, so later edits stay in place.
  const parent = path.slice(0, -1).reduce((node, key) => node[key] ??= {}, wizard.draft.document);
  parent[path.at(-1)] ??= structuredClone(mappingValue(wizard, path, []));
  return parent[path.at(-1)];
}

function changeMappingCard(wizard, action, button, path) {
  const attribute = (name, value) => "[" + name + '="' + CSS.escape(value) + '"]';
  const modsPath = ["jewellery", "wanted_mods"];
  const chancePath = ["chance_bases", "always_include"];
  switch (action) {
    case "mapping-switch":
      mappingSetValue(wizard, path, button.getAttribute("aria-checked") !== "true", button.dataset.fallback !== "false");
      return '[data-setup="mapping-switch"]' + attribute("data-path", button.dataset.path);
    case "mapping-list":
      mappingToggleList(wizard, path, JSON.parse(button.dataset.value));
      return attribute("data-path", button.dataset.path) + attribute("data-value", button.dataset.value);
    case "mod-preset":
      mappingApplyPreset(wizard, button.dataset.preset);
      return attribute("data-preset", button.dataset.preset);
    case "mod-add": {
      const mods = mappingEditableList(wizard, modsPath);
      mods.push({ class: button.dataset.modClass, text: "", min_tier: 1 });
      mappingPresetRows(wizard);
      return '[data-mod-field="text"]' + attribute("data-mod-index", String(mods.length - 1));
    }
    case "mod-remove": {
      const mods = mappingEditableList(wizard, modsPath);
      const index = Number(button.dataset.modIndex);
      const name = mods[index].class;
      mappingPresetRows(wizard).splice(index, 1);
      mods.splice(index, 1);
      return '[data-setup="mod-add"]' + attribute("data-mod-class", name);
    }
    case "chance-add": {
      const rows = mappingEditableList(wizard, chancePath);
      rows.push({ base: "", unique: "" });
      return '[data-chance-field="base"]' + attribute("data-chance-index", String(rows.length - 1));
    }
    case "chance-remove":
      mappingEditableList(wizard, chancePath).splice(Number(button.dataset.chanceIndex), 1);
      return '[data-setup="chance-add"]';
    case "chance-fill":
      fillChanceBase(wizard, Number(button.dataset.chanceIndex));
      return '[data-chance-field="note"]' + attribute("data-chance-index", button.dataset.chanceIndex);
    case "chance-reset":
      mappingSetValue(wizard, chancePath, structuredClone(filterGet(wizard.metadata.defaults, chancePath) ?? []));
      return '[data-setup="chance-reset"]';
  }
  return null;
}

function setupMappingCardInput(wizard, input, event) {
  const { modIndex, modField, chanceIndex, chanceField, mappingSet, mappingNames } = input.dataset;
  const number = input.type === "number";
  if (number && (!input.value || !input.validity.valid)) return;
  // Modifier text wraps in a textarea, but a modifier is one line.
  const value = number ? input.valueAsNumber : input.value.replace(/[\r\n]+/g, " ");
  if (mappingNames) {
    // A comma-separated list of base names, saved once the field is left.
    if (event.type !== "change") return;
    mappingSetValue(wizard, JSON.parse(mappingNames), [...new Set(value.split(",").map(name => name.trim()).filter(Boolean))]);
  } else if (mappingSet) {
    mappingSetValue(wizard, JSON.parse(mappingSet), value);
  } else if (modField) {
    const mod = mappingEditableList(wizard, ["jewellery", "wanted_mods"])[Number(modIndex)];
    mappingDisownMod(wizard, Number(modIndex));
    if (modField === "chase") {
      if (input.checked) mod.chase = true;
      else delete mod.chase;
    } else if (modField === "breach") {
      if (input.checked) mod.source = "breach";
      else delete mod.source;
    } else {
      mod[modField] = value;
    }
  } else {
    const row = mappingEditableList(wizard, ["chance_bases", "always_include"])[Number(chanceIndex)];
    if (chanceField === "note" && !value) delete row.note;
    else row[chanceField] = value;
    const match = chanceField === "unique" ? mappingChanceUnique(wizard, value) : undefined;
    // Picking a known unique fills its base; a boss-only unique stays as typed and gets a warning.
    if (match && (match.chanceable ? row.base !== match.base || row.unique !== match.name : event.type === "change")) {
      fillChanceBase(wizard, Number(chanceIndex));
      saveSetupDraft(wizard);
      drawSetup(wizard);
      wizard.root.querySelector('[data-chance-field="' + (match.chanceable ? "note" : "unique") + '"][data-chance-index="' +
        CSS.escape(chanceIndex) + '"]')?.focus({ preventScroll: true });
      return;
    }
    const title = wizard.root.querySelector('[data-chance-title="' + CSS.escape(chanceIndex) + '"]');
    if (title) title.textContent = mappingChanceTitle(row);
    const note = wizard.root.querySelector('[data-chance-note="' + CSS.escape(chanceIndex) + '"]');
    if (note) note.innerHTML = mappingChanceNote(wizard, row, Number(chanceIndex));
  }
  saveSetupDraft(wizard);
  if (input.tagName === "SELECT" && event.type === "change") {
    drawSetup(wizard);
    wizard.root.querySelector('select[data-mapping-set="' + CSS.escape(mappingSet) + '"]')?.focus({ preventScroll: true });
  } else {
    mappingRefreshSummaries(wizard);
  }
}

function setupInput(wizard, event) {
  const input = event.target;
  if (!wizard.draft || wizard.busy || wizard.rebase) return;
  if (input.dataset.mappingSet || input.dataset.mappingNames || input.dataset.modField || input.dataset.chanceField) {
    setupMappingCardInput(wizard, input, event);
    return;
  }
  const editor = input.closest("[data-setup-profile-override]") ? wizard.profileEditor : wizard.editor;
  if (input.dataset.mapping) {
    const action = input.dataset.mapping;
    if (event.type !== "change" || !input.validity.valid) return;
    if (action === "signals") {
      wizard.draft.document.signals_from = input.value;
      saveSetupDraft(wizard);
      return;
    }
    if (action === "spell") {
      wizard.draft.document.mapping.spell_levels = Number(input.value);
      saveSetupDraft(wizard);
      mappingRefreshSummaries(wizard);
      return;
    }
    if (action === "split" && !input.value) return;
    const band = Number(input.dataset.band);
    updateMappingBand(wizard, action, band, action === "hide" ? input.value : Number(input.value));
    saveSetupDraft(wizard);
    drawSetup(wizard);
    wizard.root.querySelector('[data-mapping="' + action + '"][data-band="' + band + '"]')?.focus({ preventScroll: true });
    return;
  }
  const control = input.closest("[data-setup-choice]");
  if (control) {
    const value = input.tagName === "SELECT" ? JSON.parse(input.value) : input.value;
    changeSetupChoice(wizard, control.dataset.setupChoice, value);
    saveSetupDraft(wizard);
    if (input.tagName === "SELECT") drawSetup(wizard);
    return;
  }
  if (input.dataset.fmChoice) {
    const path = JSON.parse(input.dataset.fmChoice);
    const option = JSON.parse(input.value);
    if (path[0] === "modifierGroups") {
      const jewellery = editor.document.jewellery;
      jewellery.wanted_mods = [
        ...jewellery.wanted_mods.filter(mod => mod.archetype !== option),
        ...(input.checked ? setupModifierGroup(wizard, option) : []),
      ];
      drawSetup(wizard);
    } else {
      const parent = filterDraftParent(editor, path);
      const key = path.at(-1);
      const values = parent[key] ?? filterGet(editor.defaults, path) ?? [];
      parent[key] = input.checked ? [...new Set([...values, option])] : values.filter(value => value !== option);
    }
  } else {
    filterDeskInput(editor, event);
  }
  const override = input.closest("[data-setup-profile-override]");
  const waystoneExample = (override || wizard.root).querySelector("[data-setup-waystone-example]");
  const floor = override ? editor.document.overrides?.mapping?.waystones : editor.document.mapping?.waystones;
  if (waystoneExample) waystoneExample.textContent = setupWaystoneExample(wizard, floor);
  saveSetupDraft(wizard);
  if (wizard.draft.flow === "mapping" && wizard.draft.step === 1 && event.type === "change") scheduleSetupSearch(wizard);
}

function changeSetupChoice(wizard, key, value) {
  const { draft } = wizard;
  const campaign = draft.document.campaign;
  switch (key) {
    case "target":
      wizard.stale = false;
      draft.target = value;
      const active = value === "active" ? draft.baseProfile : null;
      draft.initialDocument = setupCampaignDocument({ ...wizard, draft: { ...draft, buildMode: "manual" } }, active);
      draft.document = setupCampaignDocument(wizard, active);
      draft.armourEdited = value === "active";
      draft.playStyles = setupStylesForWeapons(draft.document.campaign.weapons, wizard.info);
      break;
    case "baseFilter":
      draft.baseFilter = value;
      break;
    case "newName":
      draft.newName = value;
      if (wizard.errors.some(issue => issue.path[0] === "newName")) {
        wizard.errors = wizard.errors.filter(issue => issue.path[0] !== "newName");
        wizard.message = "";
        wizard.root.querySelector("[data-setup-name-errors]")?.remove();
      }
      break;
    case "buildMode":
      draft.buildMode = value;
      if (value === "loaded") {
        campaign.weapons = structuredClone(draft.build.weapons);
        campaign.offhand = structuredClone(draft.build.offhand);
        if (draft.build.defences.length) {
          campaign.defence.forEach(window => { window.allow = structuredClone(draft.build.defences); });
        }
      }
      break;
    case "waystoneMode":
      draft.document.mapping.waystones = value === "min_tier" ? { min_tier: 1 } : { relative_to_current: -1 };
      break;
    case "profileWaystoneMode":
    case "profileTabletMode": {
      const field = key === "profileWaystoneMode" ? "waystones" : "tablets";
      const overrides = draft.profileDocument.overrides ??= {};
      const mapping = overrides.mapping ??= {};
      if (value === "inherit") delete mapping[field];
      else if (field === "tablets") mapping.tablets = structuredClone(draft.document.mapping.tablets);
      else mapping.waystones = value === "min_tier" ? { min_tier: 1 } : { relative_to_current: -1 };
      break;
    }
  }
}

function scheduleSetupSearch(wizard) {
  // Typing in a floor or switching several cards in a row asks once, after the last change.
  clearTimeout(wizard.searchTimer);
  wizard.searchTimer = setTimeout(() => { void updateSetupSearch(wizard); }, SETUP_SEARCH_DELAY_MS);
}

async function updateSetupSearch(wizard) {
  const { draft } = wizard;
  clearTimeout(wizard.searchTimer);
  if (!draft) return;
  // The same settings give the same searches, so an unchanged draft keeps the answer it has.
  const key = JSON.stringify(draft.document);
  if (key === wizard.searchKey && wizard.search && !wizard.searchError) return;
  const revision = wizard.searchRevision = (wizard.searchRevision ?? 0) + 1;
  wizard.searchError = "";
  wizard.root.querySelector("[data-setup-search]")?.setAttribute("aria-busy", "true");
  try {
    const result = await filterRequest("keep-preview", { document: draft.document }, "POST");
    if (revision === wizard.searchRevision) {
      wizard.search = result;
      wizard.searchKey = key;
    }
  } catch (error) {
    if (revision === wizard.searchRevision) wizard.searchError = error.message;
  }
  if (revision === wizard.searchRevision) wizard.root.querySelector("[data-setup-search]")?.removeAttribute("aria-busy");
  const view = wizard.root.querySelector("[data-setup-search]");
  if (view && revision === wizard.searchRevision) view.innerHTML = setupSearchMarkup(wizard);
}

function setupBody(wizard) {
  const { draft } = wizard;
  const campaign = draft.flow === "campaign";
  if (!campaign) mappingPruneBlankRows(draft.document, draft);
  return campaign ? {
    mode: "campaign-setup", document: draft.document,
    ...(draft.target === "active" ? { profile: draft.profile, baseDocument: draft.baseProfile } : { newName: draft.newName }),
  } : {
    mode: "mapping-setup", document: draft.document, baseDocument: draft.baseShared,
    ...(setupProfileEdits(draft) &&
      (draft.legacyBaseFilterChanged || !setupEqual(draft.baseProfile, draft.profileDocument)) ? {
        profile: draft.profile, baseProfile: draft.baseProfile,
        ...(!setupEqual(draft.baseProfile, draft.profileDocument) ? { profileDocument: draft.profileDocument } : {}),
        ...(draft.legacyBaseFilterChanged ? { baseFilter: draft.baseFilter } : {}),
      } : {}),
  };
}

function setupError(wizard, error) {
  wizard.message = error.message;
  if (error.code === "stale-base") wizard.stale = true;
  wizard.failed = true;
  wizard.errors = error.fields || [];
  const path = wizard.errors[0]?.path;
  if (!path?.length || !wizard.draft) return;
  const [root, key] = path;
  if (wizard.draft.flow === "campaign") {
    wizard.draft.step = 0;
  } else {
    wizard.draft.step = root === "mapping" && ["bands", "currency", "waystones"].includes(key) ? 0 : 1;
  }
  saveSetupDraft(wizard);
}

async function previewSetup(wizard) {
  // Resolves true with wizard.preview set, or false when Stop abandoned this request first.
  wizard.previewBody = setupBody(wizard);
  const request = wizard.previewRequest = { started: Date.now() };
  // A slow preview shows how long it has run; Stop returns to the last step with the draft kept.
  const timer = setInterval(() => {
    const elapsed = wizard.previewRequest === request && wizard.root.querySelector("[data-setup-elapsed]");
    if (elapsed) elapsed.textContent = setupElapsed(wizard);
  }, 1000);
  try {
    const preview = await filterRequest("preview", wizard.previewBody, "POST");
    if (wizard.previewRequest !== request) {
      // The request is not aborted, so the server may still hand out a token; release it.
      if (preview?.token) filterRequest("preview", { token: preview.token }, "DELETE").catch(() => {});
      return false;
    }
    wizard.preview = preview;
    return true;
  } catch (error) {
    if (wizard.previewRequest !== request) return false;
    throw error;
  } finally {
    clearInterval(timer);
    if (wizard.previewRequest === request) wizard.previewRequest = null;
  }
}

function stopSetupPreview(wizard) {
  const { draft } = wizard;
  if (!wizard.previewRequest || !draft) return;
  wizard.previewRequest = null;
  wizard.busy = false;
  draft.step = Math.max(0, draft.step - 1);
  wizard.notice = "Preview stopped. Your draft is kept; review again when you are ready.";
  saveSetupDraft(wizard);
  drawSetup(wizard, true);
  if (draft.flow === "mapping" && draft.step === 1) {
    void loadSetupUniques(wizard);
    void updateSetupSearch(wizard);
  }
}

function releaseSetupPreview(wizard) {
  if (!wizard.preview) return;
  filterRequest("preview", { token: wizard.preview.token }, "DELETE").catch(() => {});
  wizard.preview = null;
}

async function applySetup(wizard, pin = filterSavedPin()) {
  if (wizard.busy) return;
  if (pin === null) {
    wizard.pin = true;
    drawSetup(wizard);
    return;
  }
  wizard.pin = false;
  wizard.busy = true;
  wizard.message = "";
  drawSetup(wizard);
  try {
    const result = await filterRequest("apply", { ...wizard.previewBody, token: wizard.preview.token }, "POST", pin);
    rememberFilterPin(pin);
    removeSetupDraft(wizard.draft.flow);
    wizard.draft = wizard.preview = null;
    wizard.failed = false;
    wizard.errors = [];
    wizard.message = result.inGame;
    if (filterDesk) void refreshFilterDesk(filterDesk, result.createdProfile);
  } catch (error) {
    if (error.status === 401) {
      rememberFilterPin(null);
      wizard.pin = true;
    } else {
      releaseSetupPreview(wizard);
    }
    setupError(wizard, error);
  } finally {
    wizard.busy = false;
    drawSetup(wizard, true);
  }
}

async function setupClick(wizard, event) {
  const editorLink = event.target.closest("[data-setup-profile-editor]");
  if (editorLink && !wizard.busy && !fixture && filterDesk) {
    event.preventDefault();
    releaseSetupPreview(wizard);
    wizard.draft = null;
    drawSetup(wizard);
    await openFilterEditor(filterDesk, editorLink.dataset.setupProfileEditor);
    filterDesk.root.scrollIntoView({ block: "start" });
    return;
  }
  const button = event.target.closest("button");
  if (button?.dataset.setup === "stop-preview") return stopSetupPreview(wizard);
  if (!button || wizard.busy || fixture) return;
  const action = button.dataset.setup;
  if (action === "campaign" || action === "mapping") return openSetup(wizard, action);
  if (wizard.draftFailure) {
    if (action !== "discard-draft" && action !== "close-draft") return;
    const flow = wizard.draft?.flow ?? "mapping";
    releaseSetupPreview(wizard);
    wizard.draftFailure = null;
    wizard.draft = wizard.legacyMapping = null;
    if (action === "close-draft") return drawSetup(wizard);
    removeSetupDraft(flow);
    return openSetup(wizard, flow);
  }
  if (wizard.legacyMapping && ["legacy-keep", "legacy-discard"].includes(action)) {
    resolveLegacyMapping(wizard, action === "legacy-keep");
    saveSetupDraft(wizard);
    drawSetup(wizard, true);
    return;
  }
  if (!wizard.draft) return;
  if (button.dataset.fmAction === "cancel-dialog") {
    wizard.pin = false;
    drawSetup(wizard);
    return;
  }
  if (button.dataset.fmField) {
    changeFilterField(wizard.editor, button);
    saveSetupDraft(wizard);
    return;
  }
  const { draft, root } = wizard;
  if (action === "apply") return applySetup(wizard);
  if (action === "play-style" || action === "show-all-weapons") {
    const style = button.dataset.playStyle;
    if (action === "show-all-weapons") draft.showAllWeapons = !draft.showAllWeapons;
    else draft.playStyles = draft.playStyles.includes(style) ?
      draft.playStyles.filter(name => name !== style) : [...draft.playStyles, style];
    saveSetupDraft(wizard);
    drawSetup(wizard);
    root.querySelector(style ? '[data-play-style="' + style + '"]' : '[data-setup="show-all-weapons"]')
      .focus({ preventScroll: true });
    return;
  }
  if (mappingCardActions.includes(action)) {
    const path = button.dataset.path ? JSON.parse(button.dataset.path) : null;
    const selector = changeMappingCard(wizard, action, button, path);
    saveSetupDraft(wizard);
    drawSetup(wizard);
    root.querySelector(selector)?.focus({ preventScroll: true });
    if (path && ["atlas", "tablets"].includes(path[path.length === 3 && path[1] === "collectables" ? 2 : 1])) {
      scheduleSetupSearch(wizard);
    }
    return;
  }
  if (action === "mapping-suggestion") {
    updateMappingBand(wizard, "split", Number(button.dataset.band), 14);
    saveSetupDraft(wizard);
    drawSetup(wizard);
    root.querySelector('[data-band="' + button.dataset.band + '"][data-mapping="split"]')?.focus();
    return;
  }
  if (action === "gear-class") {
    draft.weaponsEdited = true;
    const { gearGroup, gearClass } = button.dataset;
    const campaign = draft.document.campaign;
    const picked = campaign[gearGroup];
    campaign[gearGroup] = picked.includes(gearClass) ?
      picked.filter(name => name !== gearClass) : [...picked, gearClass];
    saveSetupDraft(wizard);
    drawSetup(wizard);
    const replacement = root.querySelector('[data-gear-class="' + CSS.escape(gearClass) + '"]');
    (replacement || root.querySelector('[data-setup="show-all-weapons"]')).focus({ preventScroll: true });
    return;
  }
  if (action === "gear-combination") {
    draft.weaponsEdited = true;
    const index = Number(button.dataset.combination);
    const [, weapon, offhand, types] = setupGearCombinations[index];
    const campaign = draft.document.campaign;
    campaign.weapons = [weapon];
    campaign.offhand = offhand ? [offhand] : [];
    setupCombinationArmour(draft, types);
    saveSetupDraft(wizard);
    drawSetup(wizard);
    root.querySelector('[data-combination="' + index + '"]').focus({ preventScroll: true });
    return;
  }
  if (action === "salvage" || action === "gold-rares") {
    const on = button.getAttribute("aria-pressed") !== "true";
    const campaign = draft.document.campaign;
    if (action === "salvage") setSetupSalvage(campaign, on);
    else campaign.rares = { ...setupRaresKept(campaign.rares), action: on ? "minimal" : "hide" };
    button.setAttribute("aria-pressed", on);
    const note = button.closest(".fm-salvage-section")?.querySelector("[data-early-gold]");
    if (note) note.textContent = setupEarlyGoldNote(campaign);
    saveSetupDraft(wizard);
    return;
  }
  if (action === "act-defence" || action === "all-act-defence") {
    const { defenceType, setupDefence } = button.dataset;
    const defence = draft.document.campaign.defence;
    const rows = action === "all-act-defence" ? defence : [defence[Number(setupDefence)]];
    const clear = button.getAttribute("aria-pressed") === "true";
    for (const row of rows) {
      const picked = new Set(row.allow);
      if (clear) picked.delete(defenceType);
      else picked.add(defenceType);
      row.allow = setupDefenceMixes(picked);
    }
    draft.armourEdited = true;
    updateSetupDefenceButtons(wizard);
    saveSetupDraft(wizard);
    return;
  }
  if (action === "copy-defence") {
    const index = Number(button.dataset.act);
    const defence = draft.document.campaign.defence;
    defence[index].allow = [...defence[index - 1].allow];
    draft.armourEdited = true;
    updateSetupDefenceButtons(wizard);
    saveSetupDraft(wizard);
    return;
  }
  if (action === "rebase") return startSetupRebase(wizard);
  if (action === "finish-rebase") {
    finishSetupRebase(wizard);
    drawSetup(wizard, true);
    return;
  }
  if (wizard.rebase && !["cancel", "later"].includes(action)) return;
  if (!action) return;
  wizard.message = "";
  wizard.notice = "";
  wizard.errors = [];
  if (action === "cancel" || action === "later") {
    releaseSetupPreview(wizard);
    if (action === "cancel") removeSetupDraft(draft.flow);
    wizard.draft = null;
    drawSetup(wizard);
    return;
  }
  if (action === "next") {
    const invalid = root.querySelector("input:invalid, select:invalid");
    if (invalid) return invalid.reportValidity();
    if (draft.flow === "campaign" && draft.step === 0 && draft.target === "new" && !draft.newName.trim()) {
      setupError(wizard, { message: "Enter a profile name.", fields: [{ path: ["newName"], message: "A profile name is required." }] });
      drawSetup(wizard);
      return;
    }
    draft.step++;
  } else if (action === "back") {
    releaseSetupPreview(wizard);
    draft.step--;
  }
  saveSetupDraft(wizard);
  const review = draft.step === setupSteps[draft.flow].length;
  wizard.busy = review;
  drawSetup(wizard, true);
  let abandoned = false;
  try {
    if (review) abandoned = !await previewSetup(wizard);
    else if (draft.flow === "mapping" && draft.step === 1) {
      void loadSetupUniques(wizard);
      await updateSetupSearch(wizard);
    }
  } catch (error) { setupError(wizard, error); }
  finally {
    // A stopped preview already redrew the last step; a late answer changes nothing.
    if (abandoned) { /* stopSetupPreview owns the wizard state now. */ }
    else if (review) {
      wizard.busy = false;
      drawSetup(wizard, true);
    }
  }
}
