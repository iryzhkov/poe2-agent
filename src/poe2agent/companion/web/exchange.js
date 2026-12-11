"use strict";

// The Exchange page: /api/exchange (exchange_trades.build) drawn as three tables, refreshed every
// five minutes. Every value comes from the last arbitrage scan; nothing here asks a market.

const REFRESH_MS = 5 * 60 * 1000;

function esc(text) {
  return String(text ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

function num(value, digits = 2) {
  if (value == null) return "–";
  const abs = Math.abs(value);
  if (abs >= 100) return Math.round(value).toLocaleString();
  if (abs >= 1) return value.toFixed(digits).replace(/\.?0+$/, "");
  return value.toPrecision(2);
}

function pct(value) {
  return value == null ? "–" : `${value > 0 ? "+" : ""}${value.toFixed(1)}%`;
}

function ago(stamp) {
  if (!stamp) return "";
  const minutes = Math.max(0, Math.round((Date.now() - Date.parse(stamp)) / 60000));
  if (minutes < 60) return `${minutes} min ago`;
  return `${Math.round(minutes / 60)} h ago`;
}

function table(head, rows) {
  return `<table><thead><tr>${head.map((h) => `<th>${esc(h)}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table>`;
}

function cell(label, html, cls = "") {
  return `<td data-label="${esc(label)}"${cls ? ` class="${cls}"` : ""}>${html}</td>`;
}

function threeWayRows(rows, paying) {
  return rows.map((row) => {
    const ratio = row.chaosRatio;
    const ratioWords = ratio ? `${esc(ratio.words)}${row.nearRound ? '<span class="tag">near round</span>' : ""}<small>${ratio.offPct}% off</small>` : "–";
    return `<tr>${cell("Item", `${esc(row.item)}<small>${esc(row.way)}</small>`)}${
      cell("Exalted price", num(row.exaltedPrice))}${
      cell("Chaos price", `${num(row.chaosPrice, 3)}<small>${num(row.chaosInExalted)} ex</small>`)}${
      cell("Items : Chaos", ratioWords)}${
      cell("Gap", pct(row.gainPct), paying ? "" : "check")}${
      cell("After fee", pct(row.edgePct), paying ? "good" : "")}${
      cell("Volume / day", `${num(row.volumeDivine, 1)} div`)}</tr>`;
  });
}

const THREE_HEAD = ["Item", "Exalted price", "Chaos price", "Items : Chaos", "Gap", "After fee", "Volume / day"];

function draw(data) {
  const suspect = data.suspectCount ? ` · ${data.suspectCount} gap${data.suspectCount === 1 ? "" : "s"} over 50% left out as stale listings` : "";
  const when = data.scannedAt ? `Scan ${ago(data.scannedAt)} · ${esc(data.league)} · 1 Chaos = ${num(data.exaltedPerChaos)} Exalted${suspect}` : "";
  document.getElementById("meta").innerHTML = data.reason ? `${when ? when + " · " : ""}${esc(data.reason)}` : when;
  document.getElementById("three").innerHTML = data.threeWay.length
    ? table(THREE_HEAD, threeWayRows(data.threeWay, true))
    : `<p class="empty">No gap beats the ${num(data.feeAllowancePct)}% fee allowance in the last scan.</p>`;
  document.getElementById("watch").innerHTML = data.watch.length
    ? table(THREE_HEAD, threeWayRows(data.watch, false))
    : `<p class="empty">No busy item sits within ${num(data.nearRoundPct)}% of a small Chaos ratio.</p>`;
  document.getElementById("dis-lead").textContent =
    `One Greater or Perfect orb breaks into ${data.disenchantYield} orbs of the tier below. When it costs less than those ${data.disenchantYield}, buy it, break it and sell the lower orbs.`;
  document.getElementById("dis").innerHTML = data.disenchant.length
    ? table(["Orb", "Price", `${data.disenchantYield} x lower`, "Gain", "After fee", "Volume / day"], data.disenchant.map((row) =>
      `<tr>${cell("Orb", `${esc(row.item)}<small>into ${row.yield} x ${esc(row.lower)}</small>`)}${
        cell("Price", `${num(row.priceExalted)} ex`)}${
        cell(`${row.yield} x lower`, `${num(row.lowerExalted * row.yield)} ex<small>${num(row.lowerExalted)} ex each</small>`)}${
        cell("Gain", pct(row.gainPct), row.pays ? "" : "check")}${
        cell("After fee", pct(row.edgePct), row.pays ? "good" : "")}${
        cell("Volume / day", `${num(row.volumeDivine, 1)} div<small>lower: ${num(row.lowerVolumeDivine, 1)} div</small>`)}</tr>`))
    : '<p class="empty">No Greater or Perfect orb with a priced lower tier in the last scan.</p>';
  document.getElementById("caveat").textContent = data.caveat;
}

async function load() {
  try {
    const response = await fetch("/api/exchange", { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    draw(await response.json());
  } catch (error) {
    document.getElementById("meta").textContent = `Could not load the exchange data (${error.message}). Retrying.`;
  }
}

load();
setInterval(load, REFRESH_MS);
