/** Pure inline SVG charts (sparkline + stacked daily bar chart) and role-aware leaderboard. */

import { escHtml, fmtDuration, fmtTokens, isLightTheme, scoreClass } from "./archives-format.js";

const MODEL_COLORS_DARK = ["#38bdf8", "#a78bfa", "#34d399", "#fbbf24", "#f472b6", "#fb923c", "#2dd4bf", "#818cf8"];
const MODEL_COLORS_LIGHT = ["#0284c7", "#7c3aed", "#059669", "#b45309", "#db2777", "#c2410c", "#0d9488", "#4f46e5"];
const ROLE_META = {
  lead_dev: { label: "Lead Dev", dark: "#fbbf24", light: "#b45309" },
  coder: { label: "Coder", dark: "#38bdf8", light: "#0284c7" },
  reviewer: { label: "Reviewer", dark: "#a78bfa", light: "#7c3aed" },
};

export function renderSparkline(host, series) {
  if (!host) return;
  if (!Array.isArray(series) || !series.length) {
    host.innerHTML = "";
    return;
  }
  const w = 64;
  const h = 22;
  const pad = 3;
  const pts = series.map((pt, idx) => {
    const x = series.length === 1 ? w / 2 : pad + (idx / (series.length - 1)) * (w - pad * 2);
    const y = h - pad - (Math.max(0, Math.min(100, Number(pt.first_pass_pct || 0))) / 100) * (h - pad * 2);
    return { x: Number(x.toFixed(1)), y: Number(y.toFixed(1)), pt };
  });
  const poly = pts.map((p) => `${p.x},${p.y}`).join(" ");
  const stroke = isLightTheme() ? "#15803d" : "#22c55e";
  const dots = pts.map((p) => (
    `<circle cx="${p.x}" cy="${p.y}" r="2.2" fill="${stroke}"><title>${escHtml(p.pt.date)}: ${p.pt.first_pass_pct}%</title></circle>`
  )).join("");
  host.innerHTML = `<svg class="sparkline-svg" viewBox="0 0 ${w} ${h}" width="${w}" height="${h}" role="img" aria-label="First-pass clean sparkline">
    <line x1="${pad}" y1="${h - pad}" x2="${w - pad}" y2="${h - pad}" stroke="currentColor" stroke-opacity="0.2" stroke-width="1" />
    ${pts.length > 1 ? `<polyline fill="none" stroke="${stroke}" stroke-width="1.8" points="${poly}" />` : ""}
    ${dots}
  </svg>`;
}

function resolveSeriesKeys(dailyTokens, stackBy) {
  if (stackBy === "role") return ["lead_dev", "coder", "reviewer"];
  const keys = new Set();
  for (const d of dailyTokens) {
    for (const k of Object.keys(d.by_model || {})) keys.add(k);
  }
  return [...keys].sort();
}

function seriesColor(key, idx, stackBy, light) {
  if (stackBy === "role") {
    const rm = ROLE_META[key];
    return rm ? (light ? rm.light : rm.dark) : (light ? "#475569" : "#94a3b8");
  }
  const pal = light ? MODEL_COLORS_LIGHT : MODEL_COLORS_DARK;
  return pal[idx % pal.length];
}

function wireChartTooltips(svgHost, wrapEl) {
  const tip = document.getElementById("chart-tooltip");
  if (!tip || !wrapEl) return;
  svgHost.querySelectorAll(".bar-seg").forEach((rect) => {
    rect.addEventListener("mouseenter", (e) => {
      const { date, label, tokens, dayTotal } = rect.dataset;
      tip.innerHTML = `<strong>${escHtml(date)}</strong><br>${escHtml(label)}: ${Number(tokens).toLocaleString()} tok<br>Day total: ${Number(dayTotal).toLocaleString()} tok`;
      tip.classList.remove("hidden");
      const r = wrapEl.getBoundingClientRect();
      tip.style.left = `${Math.min(Math.max(8, e.clientX - r.left + 10), Math.max(8, r.width - 170))}px`;
      tip.style.top = `${Math.max(4, e.clientY - r.top - 48)}px`;
    });
    rect.addEventListener("mouseleave", () => tip.classList.add("hidden"));
  });
}

export function renderDailyTokensChart(dailyTokens, stackBy) {
  const host = document.getElementById("daily-tokens-chart");
  const legend = document.getElementById("daily-chart-legend");
  if (!host || !legend) return;
  if (!Array.isArray(dailyTokens) || !dailyTokens.length) {
    host.innerHTML = '<div class="empty-cell">No daily token telemetry yet.</div>';
    legend.innerHTML = "";
    return;
  }
  const light = isLightTheme();
  const keys = resolveSeriesKeys(dailyTokens, stackBy);
  const totals = dailyTokens.map((d) => {
    const src = stackBy === "role" ? (d.by_role || {}) : (d.by_model || {});
    return keys.reduce((acc, k) => acc + Number(src[k] || 0), 0);
  });
  const maxVal = Math.max(1, ...totals);
  const w = 440;
  const h = 142;
  const padL = 38;
  const padR = 8;
  const padT = 8;
  const padB = 22;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const step = plotW / dailyTokens.length;
  const barW = Math.max(12, Math.min(36, step * 0.62));
  const axisColor = light ? "#5c5349" : "#9eb0db";
  const gridColor = light ? "rgba(30,27,24,0.14)" : "rgba(158,176,219,0.18)";

  const grid = [0, 0.5, 1].map((frac) => {
    const y = (padT + plotH * (1 - frac)).toFixed(1);
    return `<line x1="${padL}" y1="${y}" x2="${w - padR}" y2="${y}" stroke="${gridColor}" stroke-width="1" />
      <text x="${padL - 5}" y="${Number(y) + 3}" text-anchor="end" font-size="9" fill="${axisColor}">${escHtml(fmtTokens(maxVal * frac))}</text>`;
  }).join("");

  const bars = dailyTokens.map((d, dIdx) => {
    const src = stackBy === "role" ? (d.by_role || {}) : (d.by_model || {});
    const x = padL + dIdx * step + (step - barW) / 2;
    let curY = padT + plotH;
    const segs = keys.map((k, kIdx) => {
      const val = Number(src[k] || 0);
      if (val <= 0) return "";
      const segH = Math.max(2, (val / maxVal) * plotH);
      curY -= segH;
      const lbl = stackBy === "role" ? (ROLE_META[k]?.label || k) : k;
      const color = seriesColor(k, kIdx, stackBy, light);
      return `<rect class="bar-seg" x="${x.toFixed(1)}" y="${curY.toFixed(1)}" width="${barW.toFixed(1)}" height="${segH.toFixed(1)}" fill="${color}" rx="1.5"
        data-date="${escHtml(d.date)}" data-series="${escHtml(k)}" data-label="${escHtml(lbl)}" data-tokens="${val}" data-day-total="${totals[dIdx]}">
        <title>${escHtml(d.date)} · ${escHtml(lbl)}: ${val.toLocaleString()} tokens</title></rect>`;
    }).join("");
    const xLbl = `<text x="${(x + barW / 2).toFixed(1)}" y="${h - 6}" text-anchor="middle" font-size="9" fill="${axisColor}">${escHtml(d.date.slice(5))}</text>`;
    return segs + xLbl;
  }).join("");

  host.innerHTML = `<svg id="daily-tokens-svg" data-stack-mode="${escHtml(stackBy)}" viewBox="0 0 ${w} ${h}" role="img" aria-label="Daily token spend stacked bar chart">${grid}${bars}</svg>`;
  legend.innerHTML = keys.map((k, idx) => {
    const lbl = stackBy === "role" ? (ROLE_META[k]?.label || k) : k;
    return `<span class="legend-item"><span class="legend-swatch" style="background:${seriesColor(k, idx, stackBy, light)}"></span>${escHtml(lbl)}</span>`;
  }).join("");
  wireChartTooltips(host, document.getElementById("daily-chart-wrap"));
}

const ROLE_COLUMNS = {
  coder: [
    ["Model", ""], ["Runs/Slices", "num"], ["1st-Pass", "num"],
    ["Avg Score", "num"], ["Avg Slice", "num"], ["Tok/Slice", "num"], ["Retries", "num"],
  ],
  lead_dev: [
    ["Model", ""], ["Orders", "num"], ["Slices/WO", "num"], ["Plan Adh.", "num"], ["Plan Tok", "num"],
  ],
  reviewer: [
    ["Model", ""], ["Reviews", "num"], ["Approve %", "num"], ["Avg Score", "num"], ["Avg Lat.", "num"], ["Tok/Rev", "num"],
  ],
};

function renderLeaderRow(role, r) {
  if (role === "lead_dev") {
    return `<tr><td>${escHtml(r.model)}</td><td class="num">${r.orders}</td><td class="num">${r.avg_slices_per_wo}</td><td class="num">${r.plan_adherence_pct}%</td><td class="num">${escHtml(fmtTokens(r.planning_tokens))}</td></tr>`;
  }
  if (role === "reviewer") {
    const sc = typeof r.avg_score_given === "number" ? r.avg_score_given.toFixed(1) : "—";
    return `<tr><td>${escHtml(r.model)}</td><td class="num">${r.reviews}</td><td class="num">${r.approve_pct}%</td><td class="num">${sc}</td><td class="num">${escHtml(fmtDuration(r.avg_latency_s))}</td><td class="num">${escHtml(fmtTokens(r.tokens_per_review))}</td></tr>`;
  }
  const sc = typeof r.avg_score === "number" ? `<span class="badge ${scoreClass(r.avg_score)}">${r.avg_score.toFixed(1)}</span>` : "—";
  return `<tr><td>${escHtml(r.model)}</td><td class="num">${r.runs} / ${r.slices}</td><td class="num">${r.first_pass_pct}%</td><td class="num">${sc}</td><td class="num">${escHtml(fmtDuration(r.avg_slice_s))}</td><td class="num">${escHtml(fmtTokens(r.tokens_per_slice))}</td><td class="num">${r.gate_retries}</td></tr>`;
}

export function renderRoleLeaderboard(leaderboard, role) {
  const thead = document.getElementById("leaderboard-thead");
  const tbody = document.getElementById("leaderboard-tbody");
  if (!thead || !tbody) return;
  const cols = ROLE_COLUMNS[role] || ROLE_COLUMNS.coder;
  thead.innerHTML = `<tr>${cols.map(([lbl, cls]) => `<th class="${cls}">${escHtml(lbl)}</th>`).join("")}</tr>`;
  const rows = Array.isArray(leaderboard?.[role]) ? leaderboard[role] : [];
  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="${cols.length}" class="empty-cell">No ${escHtml(role.replace("_", " "))} records yet.</td></tr>`;
    return;
  }
  tbody.innerHTML = rows.map((r) => renderLeaderRow(role, r)).join("");
}
