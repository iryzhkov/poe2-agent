"use strict";

const deskSections = [
  { id: "game", title: "Game", render: deskGame, live: true },
  { id: "filters", title: "Loot filter", render: deskFilters, refreshEveryMs: 15000 },
  { id: "setup", title: "Setup", render: () => "<p>Campaign and mapping wizards are coming.</p>" },
  { id: "runs", title: "Runs", render: deskRuns },
];

let deskOpen = false;

function renderDesk(open) {
  if (!open) {
    deskOpen = false;
    return;
  }
  if (!deskOpen) {
    deskOpen = true;
    $("desk").innerHTML = `<div class="desk-page"><h1 id="desk-title">Desk</h1><div class="desk-grid">${deskSections.map(({ id, title }) =>
      `<section class="desk-card" aria-labelledby="desk-${id}-title">
        <h2 id="desk-${id}-title">${esc(title)}</h2><div id="desk-${id}"></div>
      </section>`).join("")}</div></div>`;
    for (const section of deskSections) if (!section.live) renderDeskSection(section);
  }
  for (const section of deskSections) if (section.live) renderDeskSection(section);
}

function renderDeskSection(section) {
  const body = $(`desk-${section.id}`);
  const markup = section.render();
  if (typeof markup === "string") {
    if (body.deskMarkup !== markup) {
      body.innerHTML = markup;
      body.deskMarkup = markup;
    }
    return;
  }
  body.deskPending = true;
  if (!body.innerHTML) body.innerHTML = "<p>Loading…</p>";
  markup.then((html) => {
    if (body.innerHTML !== html) body.innerHTML = html;
  }).catch(() => {
    const retry = section.refreshEveryMs ? "Retrying automatically." : "Reopen Desk to retry.";
    body.innerHTML = `<p>Could not load ${esc(section.title.toLowerCase())}. ${retry}</p>`;
  }).finally(() => {
    body.deskPending = false;
    body.deskRefreshedAt = Date.now();
  });
}

async function deskData(url, examples) {
  if (fixture) return examples || [];
  const response = await fetch(url, { cache: "no-store" });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

async function deskFilters() {
  const plans = await deskData("/api/filter/plans", fixture?.filterPlans);
  if (!plans.length) return "<p>No saved filter plans.</p>";
  return `<ul class="desk-list">${plans.map((plan) => {
    const compiled = plan.compiledAt == null ? "Not compiled" : "Compiled";
    const loaded = plan.needsReload ? "Reload needed" : plan.selected ? "Last selected" : "";
    return `<li><strong>${esc(plan.name)}</strong>
      <span>Base: ${esc(plan.base || "None")} · Output: ${esc(plan.output)}</span>
      <span>${esc(plan.ruleCount)} rules · ${[compiled, loaded].filter(Boolean).join(" · ")}</span></li>`;
  }).join("")}</ul>`;
}

async function deskRuns() {
  const recent = await deskData("/api/runs", fixture?.runs);
  if (!recent.length) return "<p>No recorded runs.</p>";
  return `<ul class="desk-list">${recent.slice(0, 8).map((run) =>
    `<li><button type="button" class="desk-run" data-desk-run="${esc(run.id)}">
        <strong>${esc(run.label || `Run ${run.id}`)}</strong><span>${clock(run.seconds)} ›</span>
      </button></li>`).join("")}</ul>`;
}

function deskGame() {
  const game = state?.game;
  const process = game?.process === true ? "Running" : game?.process === false ? "Closed" : "Unknown";
  return `<dl class="desk-game">
    <div><dt>Game process</dt><dd>${process}</dd></div>
    <div><dt>Last log line</dt><dd id="desk-log-age"></dd></div>
    <div><dt>Log file</dt><dd>${esc(game?.logPath || "Unavailable")}</dd></div>
  </dl>`;
}

function deskLogAge(seconds) {
  if (seconds < 60) return "Less than a minute ago";
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h ago`;
  const days = Math.floor(seconds / 86400);
  return `${days} ${days === 1 ? "day" : "days"} ago`;
}

function tickDesk() {
  // Compiles can happen outside the companion, even while the game and SSE stream are quiet.
  if (!fixture) {
    for (const section of deskSections) {
      if (!section.refreshEveryMs) continue;
      const body = $(`desk-${section.id}`);
      if (!body.deskPending && Date.now() - body.deskRefreshedAt >= section.refreshEveryMs) {
        renderDeskSection(section);
      }
    }
  }
  const age = $("desk-log-age");
  if (!age) return;
  const last = state.game?.lastLine;
  const elapsed = (state.now || Date.now() / 1000) - last + (fixture ? 0 : (Date.now() - receivedAt) / 1000);
  const text = last == null ? "No log line seen" : deskLogAge(elapsed);
  if (age.textContent !== text) age.textContent = text;
}
