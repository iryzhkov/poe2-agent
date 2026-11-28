"use strict";

const sellKinds = {"waystones": "Waystones", "tablets": "Tablets", "jewels": "Jewels", "rings": "Rings", "amulets": "Amulets"};
const sell = { kind: "waystones", target: null, result: null, plan: null, status: "", timer: null,
  busy: false, revision: 0, bulkCeiling: "10" };

async function sellRequest(action, body) {
  if (itemSearch.sample?.sell && !body) return itemSearch.sample.sell[sell.kind];
  const response = await fetch("/api/sell" + action, body ? {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  } : undefined);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Sell request failed");
  return data;
}

function price(value, exaltedRate, alchemyRate) {
  if (alchemyRate > 0 && value >= alchemyRate && (exaltedRate > 0 ? value < exaltedRate : value < 0.1)) {
    return Math.floor(value / alchemyRate) + " alch";
  }
  if (value < 0.1 && exaltedRate > 0 && value >= exaltedRate) {
    return Math.floor(value / exaltedRate) + " ex";
  }
  return value.toLocaleString(undefined, {maximumSignificantDigits: 2}) + " div";
}

function studyDate(value) {
  if (!value) return "No study";
  const minutes = Math.max(0, Math.floor((Date.now() - Date.parse(value)) / 60000));
  if (minutes < 1) return "Just now";
  if (minutes < 60) return minutes + " min ago";
  if (minutes < 1440) return Math.floor(minutes / 60) + " h ago";
  return Math.floor(minutes / 1440) + " d ago";
}

function shownTarget(rows) {
  return rows.find(row => row.id === sell.target) ?? rows.find(row => row.study) ?? rows[0];
}

function queueEta(seconds) {
  const minutes = Math.max(1, Math.ceil(seconds / 60));
  return "Ready in ~" + minutes + " min";
}

function drawSell() {
  const panel = $("sell-panel");
  if (!panel) return;
  const openDetails = new Set([...panel.querySelectorAll("details[open]")].map(el => el.dataset.detail));
  const rows = (sell.result?.targets ?? []).filter(row => row.kind === sell.kind);
  const target = shownTarget(rows);
  const study = target?.study;
  const progress = sell.result?.progress;
  const active = sell.result?.activeProgress ?? (["queued", "running"].includes(progress?.status) ? progress : null);
  const paused = progress?.status === "paused" && progress.kind === sell.kind && !progress.queueId;
  const queue = sell.result?.queue ?? [];
  const queuedByTarget = new Map(queue.map(entry => [entry.target, entry]));
  const planned = sell.plan?.planned;
  const sent = target?.sentProgress?.sent ?? {};
  const latest = target?.sentProgress?.latest;
  const filters = (study?.tiers ?? []).map((tier, index) => ({tier, index})).filter(({tier}) => tier.regex);
  const next = filters.find(({index}) => !sent[index]);
  const empty = (study?.priceSteps ?? []).filter(step => !filters.some(({tier}) => tier.step === step.name));
  const unverified = [...new Set(filters.flatMap(({tier}) => tier.unverifiedCandidates ?? []))]
    .filter(label => !(sell.result?.verifiedLabels ?? []).includes(label));
  const run = `<button class="btn search-primary" data-sell-action="run"
    ${!planned || active || sell.busy ? "disabled" : ""}>${paused ? "Resume whole-kind study" : "Study whole kind"}</button>
    <span>${planned == null ? (sell.status ? "Plan unavailable" : "Checking plan…") : `Up to ${planned} searches`}</span>`;
  const studying = active ? `<span role="status">Studying ${esc(sellKinds[active.kind] ?? active.kind)} · ${active.done} of up to ${active.planned} searches</span>` : run;
  const canCopy = target && !sell.busy;
  const icon = name => `<img class="sell-icon" src="/static/icons/sell/${name}.svg" alt="">`;
  const setupKey = "settings";
  panel.innerHTML = `
    <div class="sell-kinds" role="group" aria-label="Item kind">
      ${Object.entries(sellKinds).map(([kind, name]) => `<button class="btn sell-kind" data-sell-action="kind"
        data-id="${kind}" aria-pressed="${kind === sell.kind}" ${sell.busy ? "disabled" : ""}>${icon(kind)}${esc(name)}</button>`).join("")}
    </div>
    <div class="sell-targets" role="group" aria-label="Sell target">
      ${rows.map(row => {
        const entry = queuedByTarget.get(row.id);
        const date = row.study?.date;
        const stale = date && Date.now() - Date.parse(date) >= 86400000;
        return `<div class="sell-target-group">
          <button class="btn sell-target" data-sell-action="select" data-id="${esc(row.id)}"
            aria-pressed="${row.id === target?.id}" ${sell.busy ? "disabled" : ""}>
            <strong>${esc(row.name)}</strong>
            <span>${date ? "Ready · " + studyDate(date) : entry ? "Queued #" + entry.position : "No study"}</span>
          </button>
          ${entry ? `<span class="sell-queued">#${entry.position} · ${queueEta(entry.etaSeconds)}</span>` :
            `<button class="btn" data-sell-action="add" data-id="${esc(row.id)}"
              aria-label="${stale ? "Refresh" : "Queue study for"} ${esc(row.name)}"
              ${sell.busy ? "disabled" : ""}>${stale ? "Refresh" : "Queue study"}</button>`}
        </div>`;
      }).join("")}
    </div>
    ${queue.length ? `<section class="sell-queue" aria-label="Study queue">
      <h2>Study queue</h2>
      <ol>${queue.map(entry => `<li>
        <div><strong>#${entry.position} · ${esc(entry.name)}</strong>
          <span>${queueEta(entry.etaSeconds)} · ${entry.done}/${entry.planned} searches
            ${entry.status === "paused" ? " · Paused" : entry.status === "running" ? " · Studying" : ""}</span>
          ${entry.error ? `<span>${esc(entry.error)}</span>` : ""}</div>
        ${entry.status === "running" ? "" : `<div class="sell-queue-actions">
          ${entry.position > (queue[0].status === "queued" ? 1 : 2) ? `<button class="btn" data-sell-action="front"
            data-id="${esc(entry.target)}" ${sell.busy ? "disabled" : ""}>Move to front</button>` : ""}
          <button class="btn" data-sell-action="remove" data-id="${esc(entry.target)}"
            ${sell.busy ? "disabled" : ""}>Remove</button>
        </div>`}
      </li>`).join("")}</ol>
    </section>` : ""}
    <details class="sell-settings" data-detail="${setupKey}" ${openDetails.has(setupKey) ? "open" : ""}>
      <summary>Study settings</summary>
      <div class="sell-controls">
        <label>Bulk ceiling (div) <input id="sell-ceiling" type="number" min="0.01" step="any"
          value="${esc(sell.bulkCeiling)}" ${active || sell.busy ? "disabled" : ""}></label>
        ${studying}
      </div>
    </details>
    ${unverified.length ? `<p class="sell-warning">To verify ${esc(unverified.join(", "))}, copy a matching item in game with Ctrl+C and run <code>poe2 search learn-item</code>.</p>` : ""}
    ${target?.jackpots?.length || study?.tiers.some(tier => tier.manualProbes?.length) ? `
      <details class="sell-jackpots" data-detail="${esc(target.id)}-jackpots" ${openDetails.has(target.id + "-jackpots") ? "open" : ""}>
        <summary>Jackpot · price individually</summary>
        ${target.jackpots.map(jackpot => `<button class="btn" data-sell-action="jackpot"
          data-jackpot="${esc(jackpot.id)}" ${sell.busy ? "disabled" : ""}>${esc(jackpot.name)}
          ${jackpot.sampledPriceDivine == null ? "" : ` · Sampled at ${price(jackpot.sampledPriceDivine, study?.exaltedRate)}`}</button>`).join("")}
        ${(study?.tiers ?? []).flatMap(tier => tier.manualProbes ?? []).map(name => `<p>${esc(name)}</p>`).join("")}
      </details>` : ""}
    ${filters.length ? `<ol class="sell-ladder">${filters.map(drawFilter).join("")}</ol>` : ""}
    ${empty.length ? `<p class="sell-muted">No filters · ${esc(empty.map(step => step.name).join(" · "))}</p>` : ""}
    <p class="search-status" role="status">${esc(sell.status || (paused && !active ? progress.error : ""))}</p>
    ${filters.length || latest ? `<footer class="sell-footer">
      ${latest ? `<div class="sell-receipt"><span role="status">Sent to PC · ${esc(target.name)} · ${esc(latest.tier)}</span>
        <button class="btn" data-sell-action="${latest.jackpot ? "jackpot" : "copy"}"
          data-index="${latest.index ?? ""}" data-jackpot="${esc(latest.jackpot ?? "")}"
          ${sell.busy || (!latest.jackpot && !canCopy) ? "disabled" : ""}>Send again</button></div>` : ""}
      <div class="sell-next-label"><strong>${next ? `Next: ${esc(next.tier.name)}` : "All filters sent"}</strong>
        ${filters.length ? `<span>${filters.filter(({index}) => sent[index]).length} of ${filters.length} done</span>` : ""}</div>
      ${latest ? `<button class="btn" data-sell-action="reset" ${sell.busy ? "disabled" : ""}>Reset</button>` : ""}
      <button class="btn search-primary sell-copy" data-sell-action="copy" data-index="${next?.index ?? ""}"
        ${!next || !canCopy ? "disabled" : ""}>Copy</button>
    </footer>` : ""}`;

  function drawFilter({tier, index}, position) {
    const receipt = sent[index];
    const current = next?.index === index;
    const listPrice = price(tier.priceDivine, study.exaltedRate, study.alchemyRate);
    const currency = listPrice.endsWith(" alch") ? "alchemy" : listPrice.endsWith(" ex") ? "exalted" : "divine";
    const detail = `${target.id}-${study.date}-${index}`;
    const evidence = [
      `${tier.samples} samples`,
      tier.depth == null ? null : `Depth ${tier.depth.toLocaleString()}`,
      tier.competitionDepth == null ? null : `${tier.competitionDepth.toLocaleString()} listed at or under this price`,
      tier.turnoverPerDay == null ? null : `Turnover ${tier.turnoverPerDay.toLocaleString(undefined, {style: "percent", maximumFractionDigits: 1})}/day`,
      tier.fetchedCount ? `${tier.freshCount}/${tier.fetchedCount} fresh` : null,
      studyDate(study.date),
      tier.estimatedSellDays == null ? null : `Estimated time to sell ${tier.estimatedSellDays < 1
        ? `${Math.max(1, Math.ceil(tier.estimatedSellDays * 24))} h`
        : `${tier.estimatedSellDays.toLocaleString(undefined, {maximumFractionDigits: 1})} d`}`,
      tier.lossDivine == null ? null : `Estimated loss per item ${price(tier.lossDivine)}`,
    ].filter(Boolean);
    const time = receipt?.sentAt && new Date(receipt.sentAt).toLocaleTimeString([], {hour: "numeric", minute: "2-digit"});
    return `<li class="sell-filter ${receipt ? "sell-done" : current ? "sell-current" : ""}" ${current ? 'aria-current="step"' : ""}>
      <div class="sell-number">${receipt ? "✓ " : ""}${position + 1}</div>
      <div class="sell-condition">
        <strong>${esc(tier.name)}</strong>
        <span class="sell-muted">${esc(tier.step ?? "")}${receipt ? ` · Sent ${esc(time || "")}` : current ? " · Current" : " · Upcoming"}</span>
        ${tier.predicate ? `<span>${esc(tier.predicate)}</span>` : ""}
      </div>
      <div class="sell-price" aria-label="List at ${esc(listPrice)}">${icon(currency)}${esc(listPrice)}</div>
      <div class="sell-evidence">
        <span class="sell-confidence ${tier.samples < 10 ? "sell-warning" : ""}">${tier.samples < 10 ? "Thin · " : ""}${tier.samples} samples</span>
        <details data-detail="${esc(detail)}" ${openDetails.has(detail) ? "open" : ""}><summary>Price details</summary>
          <p>${esc(evidence.join(" · "))}</p></details>
      </div>
      ${latest?.index === index ? `<code class="sell-regex">${esc(latest.regex)}</code>` : ""}
    </li>`;
  }
}

function panelHasFocus() {
  return document.activeElement?.id === "sell-ceiling";
}

async function refreshSell(replan = false) {
  clearTimeout(sell.timer);
  const revision = ++sell.revision;
  const query = new URLSearchParams({kind: sell.kind, plan: replan});
  try {
    const result = await sellRequest("?" + query);
    if (revision !== sell.revision) return;
    const {plan, ...view} = result;
    const changed = JSON.stringify(sell.result) !== JSON.stringify(view);
    sell.result = view;
    if (plan) sell.plan = plan;
    if ((changed || plan) && !panelHasFocus()) drawSell();
  } catch (error) {
    if (revision !== sell.revision) return;
    sell.status = error.message;
    drawSell();
  }
  if (itemSearch.mode === "sell" && !itemSearch.sample) sell.timer = setTimeout(() => refreshSell(), 3000);
}

document.addEventListener("input", event => {
  if (event.target.id === "sell-ceiling") sell.bulkCeiling = event.target.value;
});

document.addEventListener("click", async event => {
  const button = event.target.closest?.("[data-sell-action]");
  if (!button || sell.busy) return;
  const {sellAction: action, id, index} = button.dataset;
  const rows = sell.result?.targets ?? [];
  const target = id ? rows.find(row => row.id === id) : shownTarget(rows.filter(row => row.kind === sell.kind));
  if (action === "kind") {
    if (sell.kind === id) return;
    sell.kind = id;
    sell.target = null;
    sell.plan = null;
    sell.status = "";
    drawSell();
    refreshSell(true);
    return;
  }
  if (action === "select") {
    sell.target = id;
    drawSell();
    return;
  }
  if (action === "run" && !window.confirm(
    `Run the ${sellKinds[sell.kind]} study? It will use up to ${sell.plan.planned} searches.`
  )) return;
  clearTimeout(sell.timer);
  ++sell.revision;
  sell.busy = true;
  sell.status = "";
  drawSell();
  try {
    if (action === "run") {
      sell.result.progress = await sellRequest("/run", {kind: sell.kind, bulkCeilingDivine: Number(sell.bulkCeiling)});
    } else if (["add", "front", "remove"].includes(action)) {
      sell.result.queue = await sellRequest("/queue", {
        operation: action, target: id, bulkCeilingDivine: Number(sell.bulkCeiling),
      });
    } else if (action === "reset") {
      await sellRequest("/reset", {target: target.id, date: target.study?.date ?? null});
      target.sentProgress = null;
    } else {
      const selection = action === "jackpot" ? {jackpot: button.dataset.jackpot} :
        {index: Number(index), date: target.study.date};
      const result = await sellRequest("/copy", {target: target.id, ...selection});
      target.sentProgress = result.sentProgress;
    }
  } catch (error) {
    sell.status = error.message;
  } finally {
    sell.busy = false;
    drawSell();
  }
  await refreshSell();
});
