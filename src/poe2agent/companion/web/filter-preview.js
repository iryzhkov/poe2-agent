"use strict";

const filterIcons = {
  Circle: "circle(49%)", Star: "polygon(50% 0, 64% 34%, 100% 37%, 73% 62%, 81% 100%, 50% 81%, 19% 100%, 27% 62%, 0 37%, 36% 34%)",
  Triangle: "polygon(50% 0, 100% 96%, 0 96%)", Square: "inset(5%)",
  Diamond: "polygon(50% 0, 100% 50%, 50% 100%, 0 50%)",
  Hexagon: "polygon(25% 0, 75% 0, 100% 50%, 75% 100%, 25% 100%, 0 50%)",
  Kite: "polygon(50% 0, 95% 34%, 50% 100%, 5% 34%)",
  Pentagon: "polygon(50% 0, 100% 36%, 81% 100%, 19% 100%, 0 36%)",
  UpsideDownHouse: "polygon(0 0, 100% 0, 100% 55%, 50% 100%, 0 55%)",
  Moon: "polygon(74% 0, 45% 13%, 33% 40%, 49% 69%, 78% 77%, 100% 66%, 76% 99%, 34% 100%, 5% 71%, 0 36%, 25% 6%)",
  Raindrop: "polygon(50% 0, 87% 50%, 95% 72%, 83% 94%, 50% 100%, 17% 94%, 5% 72%, 13% 50%)",
  Cross: "polygon(37% 0, 63% 0, 63% 37%, 100% 37%, 100% 63%, 63% 63%, 63% 100%, 37% 100%, 37% 63%, 0 63%, 0 37%, 37% 37%)",
};
const filterColours = {
  White: "#fff", Yellow: "#ffff77", Purple: "#bf88ff", Red: "#ff6666",
  Blue: "#99aaff", Green: "#79dc8b", Brown: "#c99565", Cyan: "#6ceeee",
  Grey: "#aaa", Orange: "#ffa049", Pink: "#ff94d8",
};

function filterRgba(value, fallback) {
  const parts = String(value || "").split(" ").map(Number);
  if (parts.length < 3 || parts.length > 4 || !parts.every(n => Number.isInteger(n) && n >= 0 && n <= 255)) return fallback;
  return "rgb(" + parts.slice(0, 3).join(" ") + " / " + (parts[3] === undefined ? 1 : parts[3] / 255) + ")";
}

function filterDrop(item, result, signal, caption = true) {
  const style = result.style;
  if (result.visibility === "Hide") return "<p>Hidden</p>";
  const tier = signal.levels[result.tier];
  const [size, colour, shape] = (style.MinimapIcon || "").split(" ");
  const beam = (style.PlayEffect || "").split(" ")[0];
  const font = Math.min(45, Math.max(18, Number(style.SetFontSize) || tier?.font || 34));
  const appearance = [
    "--fm-drop-size:" + Math.round(font / 2) + "px",
    "color:" + filterRgba(style.SetTextColor, "var(--ink)"),
    "border-color:" + filterRgba(style.SetBorderColor, "transparent"),
    "background:" + filterRgba(style.SetBackgroundColor, "var(--bg)"),
    "--fm-beam:" + (filterColours[beam] || "transparent"),
  ].join(";");
  const icon = shape && Object.hasOwn(filterIcons, shape) ? '<span class="fm-icon" style="background:' +
    (filterColours[colour] || "currentColor") + ";clip-path:" + filterIcons[shape] +
    ";width:" + (size === "0" ? 16 : size === "1" ? 13 : 10) + 'px" role="img" title="' +
    esc(colour + " " + shape) + '" aria-label="' + esc(colour + " " + shape) + '"></span> ' : "";
  let label = tier?.label;
  label ||= result.visibility === "Minimal" ? "Barely shown" : "Shown";
  const sound = style.PlayAlertSound || style.PlayAlertSoundPositional || style.CustomAlertSound;
  const soundParts = /^(.+?)\s+(\d+)$/.exec(sound || "");
  const soundLabel = soundParts ? "Sound " + soundParts[1] + " · Volume " + soundParts[2] :
    sound && sound !== "None" ? "Sound " + sound : "";
  return '<span class="fm-drop" style="' + appearance + '">' + icon + esc(item) + "</span>" +
    (caption ? '<small class="fm-display-tier">' + esc(label) + "</small>" +
      (soundLabel ? '<small class="fm-display-tier">' + esc(soundLabel) + "</small>" : "") : "");
}

// What a sample label adds beyond its colours: the beam, the minimap icon and the alert sound.
function filterLegendCues(style) {
  const [beam, temp] = (style.PlayEffect || "").split(" ");
  const sound = /^(\d+)\s+(\d+)$/.exec(style.PlayAlertSound || "");
  return [beam ? (temp ? "Short beam" : "Beam") : "", style.MinimapIcon ? "Icon" : "",
    sound ? "Sound " + sound[1] : ""].filter(Boolean).join(" · ");
}

// The legend of the filter's visual language, drawn from the compiled styles (style_legend).
function filterLegendMarkup(signal) {
  const legend = signal?.legend;
  if (!legend) return "";
  const sample = (text, style, cues = false) => {
    const caption = cues ? filterLegendCues(style) : "";
    return "<li>" + filterDrop(text, { style, visibility: "Show" }, signal, false) +
      (caption ? '<small class="fm-display-tier">' + esc(caption) + "</small>" : "") + "</li>";
  };
  const row = (title, items, compact = false) => "<h5>" + esc(title) + '</h5><ul class="fm-legend-row' +
    (compact ? " fm-legend-compact" : "") + '">' + items.join("") + "</ul>";
  return '<section class="fm-quick-section fm-legend" aria-labelledby="fm-legend-title">' +
    '<h4 id="fm-legend-title">Label legend</h4><p class="fm-help">' + esc(legend.key) + "</p>" +
    row("Levels, shown as " + legend.typeLabel, legend.ladder.map(item => sample(item.name, item.style, true))) +
    row("Types at Wanted (A)", legend.types.map(item => sample(item.label, item.style)), true) +
    row("Gear", legend.gear.map(item => sample(item.label, item.style, true))) + "</section>";
}

function filterPreviewSummary(preview) {
  const bands = preview.profiles.flatMap(profile => profile.bands);
  const rows = bands.flatMap(band => band.rows);
  if (!rows.length) return "";
  const changed = rows.filter(row => row.changed).length;
  const bandCount = new Set(bands.map(band => band.label)).size;
  return '<p class="fm-preview-summary">' + changed + " of " + rows.length + " example drops changed · " +
    bandCount + (bandCount === 1 ? " band" : " bands") + "</p>";
}

function filterPreviewMarkup(preview, metadata, openBand) {
  if (!preview.profiles.length) return "<p>There are no saved profiles to compile with these shared settings.</p>";
  return preview.profiles.map(profile => {
    const coverage = profile.coverage;
    const consistency = profile.consistency;
    const defaultBand = profile.bands.findIndex(band => band.rows.some(row => row.changed));
    const counts = "<p>" +
      esc(consistency.samples) + " drops checked · " + esc(consistency.beforeDisagreements) + " → " +
      esc(consistency.afterDisagreements) + " disagreements · " + esc(consistency.withoutSearchOpinion) +
      " without a search opinion</p><p>" + (coverage.base ? "Base filter " + esc(coverage.base) : "No base filter") +
      " · " + esc(coverage.before.decidedByBase) + " → " + esc(coverage.after.decidedByBase) +
      " drops decided by base · " + esc(coverage.after.customOverride) +
      " decided by custom rules · " + esc(coverage.after.unmatched) + " unmatched</p>";
    return '<section class="fm-preview-profile"><h4>' + esc(profile.plan) + "</h4>" +
      profile.bands.map((band, index) => {
        const changes = band.rows.filter(row => row.changed);
        const rows = changes.length ? [...changes, ...band.rows.filter(row => !row.changed)] : band.rows;
        const key = profile.plan + ":" + index;
        const area = rows[0]?.areaLevel;
        const mixedAreas = rows.some(row => row.areaLevel !== area);
        return '<details class="fm-group fm-results" data-fm-open="' + esc(key) + '"' +
          ((openBand ? openBand.has(key) : index === Math.max(0, defaultBand)) ? " open" : "") + "><summary>" +
          esc(band.label) + (mixedAreas || !area ? "" : " · Area Level " + area) +
          " · " + changes.length + " changed</summary>" +
          rows.slice(0, 4).map(row => filterPreviewRow(row, metadata.signal, mixedAreas)).join("") +
          (rows.length > 4 ? '<details class="fm-more"><summary>Show ' + (rows.length - 4) + " more drops</summary>" +
            rows.slice(4).map(row => filterPreviewRow(row, metadata.signal, mixedAreas)).join("") + "</details>" : "") +
          "</details>";
      }).join("") + '<details class="fm-group"><summary>Compile notes and resolved modifiers</summary>' + counts +
      (profile.warnings.length ? "<ul>" + profile.warnings.map(w => "<li>" + esc(w) + "</li>").join("") + "</ul>" :
        "<p>No compile warnings.</p>") +
      profile.wantedMods.map(mod => "<p>" + esc(mod.name || mod.text) + " · " +
        esc((mod.resolved || []).join(", ") || "No matches") + "</p>").join("") +
      '</details><details class="fm-group"><summary>Raw filter diff</summary><pre>' +
      esc(profile.rawDiff || "No changes to filter text.") + "</pre></details></section>";
  }).join("");
}

function filterPreviewRow(row, signal, mixedAreas) {
  const issues = row.after.disagreements.length ? "Disagreement: " + row.after.disagreements.join(", ") : "";
  const title = row.before.visibility === "Hide" && row.after.visibility === "Hide" ? "<strong>" + esc(row.item) + "</strong> " : "";
  const area = mixedAreas ? '<small class="fm-sample-area">Area Level ' + row.areaLevel + "</small>" : "";
  return '<div class="fm-diff-row">' + title + area + '<div class="fm-diff-pair"><div><small>Before</small>' +
    filterDrop(row.item, row.before, signal) + "</div><div><small>After</small>" +
    filterDrop(row.item, row.after, signal) +
    (row.after.reason ? '<small class="fm-display-tier">' + esc(row.after.reason) + "</small>" : "") + "</div></div>" +
    (issues ? '<p class="fm-error">' + esc(issues) + "</p>" : "") + "</div>";
}
