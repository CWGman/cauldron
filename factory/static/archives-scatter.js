/** Pure inline SVG Efficiency Frontier Scatter Plot (Local Cost/Slice vs Median API Credit Cost). */

import { escHtml } from "./archives-format.js";

const ROLE_LABELS = { coder: "Coder", lead_dev: "Lead Dev", reviewer: "Reviewer", all: "All Roles" };
const ROLE_COLORS = {
  coder: "var(--accent)",
  reviewer: "var(--ok)",
  lead_dev: "var(--warn)",
  all: "var(--accent)",
};

function fmtCostAxis(val) {
  const n = Math.max(0, Number(val || 0));
  if (n === 0) return "$0";
  if (n < 0.01) return `$${n.toFixed(4)}`;
  return `$${n.toFixed(2)}`;
}

function fmtOpt(val, digits) {
  return val === null || val === undefined || !Number.isFinite(Number(val)) ? "—" : Number(val).toFixed(digits);
}

function medianOf(values) {
  const sorted = values.filter((v) => Number.isFinite(v) && v > 0).sort((a, b) => a - b);
  if (!sorted.length) return 0;
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

function computeParetoFrontier(positioned) {
  const sorted = [...positioned].sort((a, b) => a.cost - b.cost || b.clean - a.clean);
  const frontier = [];
  let bestClean = -1;
  for (const pt of sorted) {
    if (pt.clean > bestClean) {
      frontier.push(pt);
      bestClean = pt.clean;
    }
  }
  return frontier;
}

function showTip(tip, wrap, ev, html) {
  tip.innerHTML = html;
  tip.classList.remove("hidden");
  const rect = wrap.getBoundingClientRect();
  const x = Math.min(rect.width - tip.offsetWidth - 8, Math.max(8, ev.clientX - rect.left + 12));
  const y = Math.max(8, ev.clientY - rect.top - tip.offsetHeight - 10);
  tip.style.left = `${x}px`;
  tip.style.top = `${y}px`;
}

function buildTooltipHtml(p) {
  const roleLbl = ROLE_LABELS[p.role] || p.role;
  const rawList = Array.isArray(p.raw_models) ? p.raw_models.filter((m) => m && m !== p.model) : [];
  const rawLine = rawList.length ? `<br/><span class="scatter-tip-raw">Raw: ${escHtml(rawList.join(", "))}</span>` : "";
  const apiPerSlice = p.implied_api_cost_per_slice;
  const ratio = p.api_savings_ratio;
  const savingsTxt = ratio && Number.isFinite(Number(ratio))
    ? ` (${Number(ratio) >= 100 ? Math.round(Number(ratio)) : Number(ratio).toFixed(1)}× cheaper)`
    : (Number(p.implied_api_cost_usd || 0) > 0 && Number(p.est_total_cost || 0) === 0 ? " (Free vs API)" : "");
  const apiLine = apiPerSlice !== null && apiPerSlice !== undefined
    ? `<br/>API Credit / Slice: <b>${escHtml(fmtCostAxis(apiPerSlice))}</b>${escHtml(savingsTxt)}`
    : "";
  return `<strong>${escHtml(p.model)}</strong> · ${escHtml(roleLbl)}${rawLine}<br/>`
    + `Local Cost / Slice: <b>${escHtml(fmtCostAxis(p.cost_per_slice))}</b> · Clean: <b>${Number(p.first_pass_clean_pct || 0).toFixed(0)}%</b>${apiLine}<br/>`
    + `Slices: <b>${Number(p.slices || 0)}</b> · Slices / kWh: <b>${escHtml(fmtOpt(p.slices_per_kwh, 2))}</b> · Tok / Wh: <b>${escHtml(fmtOpt(p.tok_per_wh, 1))}</b>`;
}

export function renderEfficiencyScatter(rows, medianApiRates = null) {
  const host = document.getElementById("efficiency-scatter-chart");
  const wrap = document.getElementById("efficiency-scatter-wrap");
  const tip = document.getElementById("efficiency-scatter-tooltip");
  if (!host || !wrap) return;

  const pts = (Array.isArray(rows) ? rows : []).filter(
    (r) => Number(r.slices || 0) > 0 && r.cost_per_slice !== null && r.cost_per_slice !== undefined,
  );
  if (!pts.length) {
    host.innerHTML = '<div class="empty-cell eff-scatter-empty">No efficiency frontier points yet.</div>';
    return;
  }

  const W = 680;
  const H = 186;
  const pad = { l: 48, r: 24, t: 22, b: 30 };
  const plotW = W - pad.l - pad.r;
  const plotH = H - pad.t - pad.b;
  const medianApiPerSlice = medianOf(pts.map((p) => Number(p.implied_api_cost_per_slice || 0)));
  const maxCost = Math.max(0.001, medianApiPerSlice, ...pts.map((p) => Number(p.cost_per_slice || 0))) * 1.15;
  const maxSlices = Math.max(1, ...pts.map((p) => Number(p.slices || 1)));

  const xOf = (cost) => pad.l + (Math.max(0, Number(cost || 0)) / maxCost) * plotW;
  const yOf = (pct) => pad.t + plotH - (Math.max(0, Math.min(100, Number(pct || 0))) / 100) * plotH;
  const rOf = (slices) => 5 + 6 * Math.sqrt(Math.max(1, Number(slices || 1)) / maxSlices);

  const gridY = [0, 50, 100].map((v) => {
    const y = yOf(v);
    return `<line x1="${pad.l}" y1="${y}" x2="${W - pad.r}" y2="${y}" stroke="var(--border)" stroke-opacity="0.45" stroke-dasharray="2 3" />`
      + `<text x="${pad.l - 6}" y="${y + 3}" text-anchor="end" fill="var(--muted)" font-size="9">${v}%</text>`;
  }).join("");

  const xTicks = [0, 0.5, 1].map((frac) => {
    const x = pad.l + frac * plotW;
    return `<text x="${x}" y="${H - 12}" text-anchor="middle" fill="var(--muted)" font-size="9">${escHtml(fmtCostAxis(maxCost * frac))}</text>`;
  }).join("");

  const positioned = pts.map((p, idx) => ({
    p, idx, cost: Number(p.cost_per_slice || 0), clean: Number(p.first_pass_clean_pct || 0),
    cx: xOf(p.cost_per_slice), cy: yOf(p.first_pass_clean_pct), r: rOf(p.slices),
  }));

  const frontier = computeParetoFrontier(positioned);
  const paretoSvg = frontier.length >= 2
    ? `<polyline class="scatter-pareto-line" fill="none" points="${frontier.map((f) => `${f.cx.toFixed(1)},${f.cy.toFixed(1)}`).join(" ")}" />`
    : "";

  const apiRefX = medianApiPerSlice > 0 ? xOf(medianApiPerSlice) : null;
  const apiRefSvg = apiRefX !== null
    ? `<line class="scatter-api-ref" x1="${apiRefX.toFixed(1)}" y1="${pad.t}" x2="${apiRefX.toFixed(1)}" y2="${pad.t + plotH}" />`
      + `<text class="scatter-api-label" x="${Math.min(W - pad.r - 4, apiRefX - 4).toFixed(1)}" y="${pad.t - 6}" text-anchor="end">Median API ${escHtml(fmtCostAxis(medianApiPerSlice))}/slice</text>`
    : "";

  const gapsSvg = apiRefX !== null
    ? positioned.filter((pt) => pt.cost < medianApiPerSlice).map((pt) => (
      `<line class="scatter-api-gap" x1="${pt.cx.toFixed(1)}" y1="${pt.cy.toFixed(1)}" x2="${apiRefX.toFixed(1)}" y2="${pt.cy.toFixed(1)}" />`
    )).join("")
    : "";

  const circles = [...positioned].sort((a, b) => b.r - a.r).map(({ p, idx, cx, cy, r }) => {
    const roleKey = String(p.role || "all");
    const fill = ROLE_COLORS[roleKey] || "var(--accent)";
    return `<circle class="scatter-dot" data-idx="${idx}" data-model="${escHtml(p.model)}" data-role="${escHtml(roleKey)}" `
      + `cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${r.toFixed(1)}" fill="${fill}" fill-opacity="0.82" stroke="var(--bg)" stroke-width="1.4" />`;
  }).join("");

  const rolesUsed = [...new Set(pts.map((p) => String(p.role || "all")))];
  const legend = rolesUsed.map((rk) => (
    `<span class="scatter-leg-item"><i class="scatter-swatch" style="background:${ROLE_COLORS[rk] || "var(--accent)"}"></i>${escHtml(ROLE_LABELS[rk] || rk)}</span>`
  )).join("") + (apiRefX !== null ? '<span class="scatter-leg-item"><i class="scatter-line-swatch"></i>Median API Credit Cost</span>' : "");
  const rateHint = medianApiRates
    ? ` · Median API ref: $${Number(medianApiRates.input_per_1m || 0).toFixed(2)}/$${Number(medianApiRates.output_per_1m || 0).toFixed(2)} per 1M`
    : "";

  host.innerHTML = `<div class="scatter-head">
      <span class="scatter-title">Efficiency Frontier · Local Cost / Slice ($) vs Median API Credit Cost</span>
      <span class="scatter-hint">↖ Ideal (Lower Cost · Higher Clean %) · Bubble size = Slices${escHtml(rateHint)}</span>
    </div>
    <svg id="efficiency-frontier-svg" viewBox="0 0 ${W} ${H}" width="100%" height="${H}" role="img" aria-label="Efficiency Frontier Scatter Plot">
      ${gridY}
      <line x1="${pad.l}" y1="${pad.t}" x2="${pad.l}" y2="${pad.t + plotH}" stroke="var(--border)" stroke-width="1" />
      <line x1="${pad.l}" y1="${pad.t + plotH}" x2="${W - pad.r}" y2="${pad.t + plotH}" stroke="var(--border)" stroke-width="1" />
      ${xTicks}
      <text x="${pad.l + plotW / 2}" y="${H - 1}" text-anchor="middle" fill="var(--muted)" font-size="9">Cost / Slice ($) — Local/Actual vs Median API Credit Benchmark</text>
      ${gapsSvg}
      ${apiRefSvg}
      ${paretoSvg}
      ${circles}
    </svg>
    <div class="scatter-legend">${legend}</div>`;

  if (!tip) return;
  host.querySelectorAll(".scatter-dot").forEach((dot) => {
    const html = buildTooltipHtml(pts[Number(dot.dataset.idx)]);
    dot.addEventListener("mouseenter", (ev) => showTip(tip, wrap, ev, html));
    dot.addEventListener("mousemove", (ev) => showTip(tip, wrap, ev, html));
    dot.addEventListener("mouseleave", () => tip.classList.add("hidden"));
  });
}
