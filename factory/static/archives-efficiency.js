/** Sortable Model Efficiency, Electricity Cost & API Credit Parity table. */

import { escHtml, fmtTokens } from "./archives-format.js";
import { renderEfficiencyScatter } from "./archives-scatter.js";

const ROLE_LABELS = { coder: "Coder", lead_dev: "Lead Dev", reviewer: "Reviewer", all: "All Roles" };
const SLICES_TIP = "Slices for Coder, Plans for Lead Dev, Reviews for Reviewer";
const ASC_DEFAULT_KEYS = new Set(["model", "role", "cost_per_slice", "cost_per_1k_tokens", "est_total_cost", "est_power_cost"]);

const COLUMNS = [
  { key: "model", label: "Model", num: false, tip: "Canonicalized model ID (hover row for raw IDs)" },
  { key: "role", label: "Role", num: false },
  { key: "slices", label: "Slices", num: true, tip: SLICES_TIP },
  { key: "total_tokens", label: "Total Tokens", num: true },
  { key: "avg_tokens_per_wo", label: "Avg Tokens / WO", num: true, tip: "Total tokens divided by unique Work Orders" },
  { key: "avg_watts", label: "Avg Watts", num: true, tip: "Measured DCGM average watts (no prefix) vs model-aware fallback (~prefix)" },
  { key: "total_kwh", label: "Total kWh", num: true },
  { key: "est_power_cost", label: "Est. Power Cost ($)", num: true },
  { key: "est_total_cost", label: "Est. Total Cost ($)", num: true },
  { key: "implied_api_cost_usd", label: "Implied API ($)", num: true, tip: "Estimated API credit cost for the same token count (model rate or median API fallback)" },
  { key: "api_savings_ratio", label: "vs API", num: true, tip: "Implied API credit cost divided by actual local/cloud cost (higher = more savings)" },
  { key: "cost_per_1k_tokens", label: "Cost / 1k Tok", num: true },
  { key: "tok_per_wh", label: "Tok / Wh", num: true, tip: "Inference engine efficiency: Total Tokens / (Total kWh * 1000)" },
  { key: "slices_per_kwh", label: "Slices / kWh", num: true, tip: "Hardware delivery efficiency: Slices / Total kWh" },
  { key: "cost_per_slice", label: "Cost / Slice ($)", num: true, tip: "Universal efficiency metric: Est. Total Cost / Slices" },
];

function fmtUsd(val) {
  const n = Math.max(0, Number(val || 0));
  if (n === 0) return "$0.00";
  if (n < 0.01) return `$${n.toFixed(4)}`;
  return `$${n.toFixed(2)}`;
}

function fmtUsdPer1k(val) {
  const n = Math.max(0, Number(val || 0));
  if (n === 0) return "$0.0000";
  if (n < 0.01) return `$${n.toFixed(5)}`;
  return `$${n.toFixed(4)}`;
}

function fmtWattsCell(row) {
  const w = Math.max(0, Number(row.avg_watts || 0));
  if (w === 0) return "0W";
  if (row.watts_measured) return `${w.toFixed(0)}W`;
  return `<span class="watts-est" title="Estimated model fallback wattage">~${w.toFixed(0)}W</span>`;
}

function fmtOptional(val, digits) {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return "—";
  return Number(val).toFixed(digits);
}

function fmtSavingsRatio(row) {
  const ratio = row.api_savings_ratio;
  if (ratio !== null && ratio !== undefined && Number.isFinite(Number(ratio))) {
    const n = Number(ratio);
    return n >= 100 ? `${Math.round(n)}×` : `${n.toFixed(1)}×`;
  }
  if (Number(row.implied_api_cost_usd || 0) > 0 && Number(row.est_total_cost || 0) === 0) return "Free";
  return "—";
}

function enrichRow(row, kwhRate) {
  const rate = Math.max(0, Number(kwhRate || 0));
  const totalKwh = Math.max(0, Number(row.total_kwh || 0));
  const cloudUsd = Math.max(0, Number(row.cloud_cost_usd || 0));
  const powerUsd = totalKwh * rate;
  const totalUsd = powerUsd + cloudUsd;
  const totalTok = Math.max(0, Number(row.total_tokens || 0));
  const slices = Math.max(0, Number(row.slices ?? row.resolutions ?? 0));
  const impliedApiUsd = Math.max(0, Number(row.implied_api_cost_usd || 0));
  const savingsRatio = impliedApiUsd > 0 && totalUsd > 0 ? impliedApiUsd / totalUsd : null;
  return {
    ...row,
    slices,
    avg_tokens_per_wo: Number(row.avg_tokens_per_wo ?? row.avg_tokens_per_run ?? 0),
    est_power_cost: powerUsd,
    est_total_cost: totalUsd,
    implied_api_cost_usd: impliedApiUsd,
    implied_api_cost_per_slice: slices > 0 ? impliedApiUsd / slices : null,
    api_savings_ratio: savingsRatio,
    cost_per_1k_tokens: totalTok > 0 ? (totalUsd / totalTok) * 1000 : 0,
    tok_per_wh: totalKwh > 0 ? totalTok / (totalKwh * 1000) : null,
    slices_per_kwh: totalKwh > 0 ? slices / totalKwh : null,
    cost_per_slice: slices > 0 ? totalUsd / slices : null,
  };
}

function compareRows(a, b, sortKey, sortDir) {
  const dir = sortDir === "asc" ? 1 : -1;
  const col = COLUMNS.find((c) => c.key === sortKey);
  if (col && !col.num) return String(a[sortKey] || "").localeCompare(String(b[sortKey] || "")) * dir;
  const va = a[sortKey];
  const vb = b[sortKey];
  const aNil = va === null || va === undefined;
  const bNil = vb === null || vb === undefined;
  if (aNil && bNil) return String(a.model || "").localeCompare(String(b.model || ""));
  if (aNil) return 1;
  if (bNil) return -1;
  const diff = Number(va) - Number(vb);
  return diff !== 0 ? diff * dir : String(a.model || "").localeCompare(String(b.model || ""));
}

function renderRow(r) {
  const roleKey = String(r.role || "all");
  const roleLbl = ROLE_LABELS[roleKey] || roleKey;
  const rawList = Array.isArray(r.raw_models) ? r.raw_models.filter(Boolean) : [];
  const rawTip = rawList.length ? `Raw model IDs: ${rawList.join(", ")}` : r.model;
  const mergedBadge = rawList.length > 1 ? ` <span class="raw-model-badge" title="${escHtml(rawTip)}">+${rawList.length}</span>` : "";
  const tokExact = `${Number(r.total_tokens || 0).toLocaleString()} tokens`;
  const costTip = `Power: ${fmtUsd(r.est_power_cost)} · Cloud API: ${fmtUsd(r.cloud_cost_usd)}`;
  const apiTip = `Implied API credit cost (${r.api_pricing_source || "median"} pricing)`;
  const cpsText = r.cost_per_slice === null ? "—" : fmtUsd(r.cost_per_slice);
  return `<tr data-eff-model="${escHtml(r.model)}" data-eff-role="${escHtml(roleKey)}">
    <td class="eff-model-cell" title="${escHtml(rawTip)}">${escHtml(r.model)}${mergedBadge}</td>
    <td><span class="role-chip role-${escHtml(roleKey)}">${escHtml(roleLbl)}</span></td>
    <td class="num" title="${escHtml(SLICES_TIP)}">${Number(r.slices || 0)}</td>
    <td class="num eff-tokens-cell" title="${escHtml(tokExact)}">${escHtml(fmtTokens(r.total_tokens))}</td>
    <td class="num">${escHtml(fmtTokens(r.avg_tokens_per_wo))}</td>
    <td class="num eff-watts-cell">${fmtWattsCell(r)}</td>
    <td class="num">${Number(r.total_kwh || 0).toFixed(4)}</td>
    <td class="num eff-power-cell">${escHtml(fmtUsd(r.est_power_cost))}</td>
    <td class="num eff-cost-cell" title="${escHtml(costTip)}">${escHtml(fmtUsd(r.est_total_cost))}</td>
    <td class="num eff-api-cell" title="${escHtml(apiTip)}">${escHtml(fmtUsd(r.implied_api_cost_usd))}</td>
    <td class="num eff-savings-cell">${escHtml(fmtSavingsRatio(r))}</td>
    <td class="num eff-cost1k-cell">${escHtml(fmtUsdPer1k(r.cost_per_1k_tokens))}</td>
    <td class="num eff-tokwh-cell">${escHtml(fmtOptional(r.tok_per_wh, 1))}</td>
    <td class="num eff-slkwh-cell">${escHtml(fmtOptional(r.slices_per_kwh, 2))}</td>
    <td class="num eff-cps-cell">${escHtml(cpsText)}</td>
  </tr>`;
}

export function renderEfficiencyReport(report, { view, kwhRate, sortKey, sortDir, onSort }) {
  const thead = document.getElementById("efficiency-thead");
  const tbody = document.getElementById("efficiency-tbody");
  const ratePill = document.getElementById("eff-rate-pill");
  if (!thead || !tbody) return;
  if (ratePill) ratePill.textContent = `$${Number(kwhRate || 0).toFixed(3)}/kWh`;

  thead.innerHTML = `<tr>${COLUMNS.map((c) => {
    const active = c.key === sortKey;
    const arrow = active ? (sortDir === "asc" ? "▲" : "▼") : "";
    const ariaSort = active ? (sortDir === "asc" ? "ascending" : "descending") : "none";
    const cls = `${c.num ? "num " : ""}sortable${active ? " sort-active" : ""}`;
    const tipAttr = c.tip ? ` title="${escHtml(c.tip)}"` : "";
    return `<th class="${cls}" data-sort="${escHtml(c.key)}" aria-sort="${ariaSort}"${tipAttr}>${escHtml(c.label)}<span class="sort-arrow">${arrow}</span></th>`;
  }).join("")}</tr>`;

  thead.querySelectorAll("th[data-sort]").forEach((th) => {
    th.onclick = () => onSort(th.dataset.sort);
  });

  const rawRows = Array.isArray(report?.[view]) ? report[view] : [];
  if (!rawRows.length) {
    renderEfficiencyScatter([], report?.median_api_rates);
    tbody.innerHTML = `<tr><td colspan="${COLUMNS.length}" class="empty-cell">No model efficiency telemetry yet.</td></tr>`;
    return;
  }
  const rows = rawRows.map((r) => enrichRow(r, kwhRate)).sort((a, b) => compareRows(a, b, sortKey, sortDir));
  renderEfficiencyScatter(rows, report?.median_api_rates);
  tbody.innerHTML = rows.map(renderRow).join("");
}

export function wireEfficiencyViewButtons(onViewChange) {
  document.querySelectorAll(".eff-view-btn").forEach((btn) => {
    btn.onclick = () => {
      document.querySelectorAll(".eff-view-btn").forEach((b) => b.classList.toggle("active", b === btn));
      onViewChange(btn.dataset.effView);
    };
  });
}

export function nextSortState(curKey, curDir, clickedKey) {
  if (curKey === clickedKey) return { sortKey: clickedKey, sortDir: curDir === "desc" ? "asc" : "desc" };
  return { sortKey: clickedKey, sortDir: ASC_DEFAULT_KEYS.has(clickedKey) ? "asc" : "desc" };
}
