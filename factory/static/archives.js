/** Archives Analytics Cockpit entrypoint: KPIs, charts, role leaderboard, tree, and theme sync. */

import { renderDailyTokensChart, renderRoleLeaderboard, renderSparkline } from "./archives-charts.js";
import { nextSortState, renderEfficiencyReport, wireEfficiencyViewButtons } from "./archives-efficiency.js";
import { escHtml, filterProjectGroups, fmtCost, fmtDuration } from "./archives-format.js";
import { openInspectModal, renderArchivesTree, wireInspectModal } from "./archives-tree.js";

const KWH_STORAGE_KEY = "cauldron_kwh_rate";
const DEFAULT_KWH_RATE = 0.149;

function loadSavedKwhRate() {
  try {
    const raw = localStorage.getItem(KWH_STORAGE_KEY);
    const num = raw !== null ? Number(raw) : NaN;
    return Number.isFinite(num) && num >= 0 ? num : DEFAULT_KWH_RATE;
  } catch { return DEFAULT_KWH_RATE; }
}

const state = {
  payload: null,
  items: [],
  project: "",
  model: "",
  search: "",
  stackBy: "model",
  leaderboardRole: "coder",
  efficiencyView: "by_model_role",
  efficiencySortKey: "cost_per_slice",
  efficiencySortDir: "asc",
  kwhRate: loadSavedKwhRate(),
  expandedProjects: new Set(),
  expandedOrders: new Set(),
};

function syncDropdown(id, label, values, current) {
  const sel = document.getElementById(id);
  if (!sel) return current;
  const unique = [...new Set(values.filter(Boolean))].sort();
  const next = current && unique.includes(current) ? current : "";
  sel.innerHTML = `<option value="">${escHtml(label)}</option>`
    + unique.map((v) => `<option value="${escHtml(v)}">${escHtml(v)}</option>`).join("");
  sel.value = next;
  return next;
}

function getFilteredProjects() {
  const rawProjects = Array.isArray(state.payload?.projects) ? state.payload.projects : [];
  return filterProjectGroups(rawProjects, state);
}

function renderKpis(projects) {
  const orders = projects.flatMap((p) => p.orders || []);
  const nWo = orders.length;
  const hasFilter = Boolean(state.project || state.model || state.search.trim());
  const timing = state.payload?.timing_avgs || {};
  const allSlices = orders.flatMap((o) => o.slices || []);
  const avgSlice = hasFilter
    ? (allSlices.length ? allSlices.reduce((a, s) => a + Number(s.duration_s || 0), 0) / allSlices.length : 0)
    : Number(timing.avg_slice_s || 0);
  const avgWo = hasFilter
    ? (nWo ? orders.reduce((a, o) => a + Number(o.duration_s || 0), 0) / nWo : 0)
    : Number(timing.avg_wo_s || 0);
  const avgProj = hasFilter
    ? (projects.length ? projects.reduce((a, p) => a + Number(p.total_duration_s || 0), 0) / projects.length : 0)
    : Number(timing.avg_project_s || 0);
  const cleanCount = orders.filter((o) => Boolean(o.first_pass_clean)).length;
  const firstPassPct = nWo ? `${((100 * cleanCount) / nWo).toFixed(1).replace(/\.0$/, "")}%` : "0%";
  const gateCatch = hasFilter
    ? (nWo ? (100 * orders.filter((o) => (o.ruff_retries || 0) + (o.pytest_retries || 0) > 0 || o.gate_caught).length) / nWo : 0)
    : Number(timing.gate_catch_rate_pct || 0);
  const totalKwh = orders.reduce((acc, o) => acc + Number(o.est_kwh || 0), 0);

  document.getElementById("archives-count-pill").textContent = `${nWo} shipped`;
  document.getElementById("kpi-avg-slice").textContent = fmtDuration(avgSlice);
  document.getElementById("kpi-avg-wo").textContent = fmtDuration(avgWo);
  document.getElementById("kpi-avg-project").textContent = fmtDuration(avgProj);
  document.getElementById("kpi-first-pass").textContent = firstPassPct;
  document.getElementById("kpi-gate-catch").textContent = `${Number(gateCatch).toFixed(1).replace(/\.0$/, "")}%`;
  const costEl = document.getElementById("kpi-est-cost");
  costEl.dataset.kwh = String(totalKwh);
  costEl.textContent = fmtCost(totalKwh, state.kwhRate);
  renderSparkline(document.getElementById("kpi-first-pass-spark"), state.payload?.first_pass_series || []);
}

function renderEfficiency() {
  renderEfficiencyReport(state.payload?.model_efficiency || {}, {
    view: state.efficiencyView, kwhRate: state.kwhRate,
    sortKey: state.efficiencySortKey, sortDir: state.efficiencySortDir,
    onSort: (key) => {
      const next = nextSortState(state.efficiencySortKey, state.efficiencySortDir, key);
      state.efficiencySortKey = next.sortKey;
      state.efficiencySortDir = next.sortDir;
      renderEfficiency();
    },
  });
}

function updateLiveCosts() {
  document.querySelectorAll("[data-kwh]").forEach((el) => {
    el.textContent = fmtCost(Number(el.dataset.kwh || 0), state.kwhRate);
  });
  renderEfficiency();
}

function render() {
  const projects = getFilteredProjects();
  renderKpis(projects);
  renderDailyTokensChart(state.payload?.daily_tokens || [], state.stackBy);
  renderRoleLeaderboard(state.payload?.role_leaderboard || {}, state.leaderboardRole);
  renderEfficiency();
  renderArchivesTree(projects, {
    expandedProjects: state.expandedProjects,
    expandedOrders: state.expandedOrders,
    kwhRate: state.kwhRate,
    forceExpand: Boolean(state.search.trim()),
    hasAnyItems: state.items.length > 0,
    onToggleProject: (slug) => {
      if (state.expandedProjects.has(slug)) state.expandedProjects.delete(slug);
      else state.expandedProjects.add(slug);
      render();
    },
    onToggleOrder: (oid) => {
      if (state.expandedOrders.has(oid)) state.expandedOrders.delete(oid);
      else state.expandedOrders.add(oid);
      render();
    },
    onInspect: (oid) => {
      const order = state.items.find((o) => o.order_id === oid);
      if (order) openInspectModal(order, state.kwhRate);
    },
  });
}

async function loadArchives() {
  try {
    const res = await fetch("/api/archives");
    if (!res.ok) return;
    const data = await res.json();
    state.payload = data;
    state.items = Array.isArray(data.items) ? data.items : [];
    state.project = syncDropdown("filter-project", "All Projects", state.items.map((i) => i.project), state.project);
    state.model = syncDropdown("filter-model", "All Models", state.items.map((i) => i.model), state.model);
    render();
  } catch { /* transient poll miss */ }
}

function applyTheme(t) {
  if (t !== "light" && t !== "dark") return;
  document.documentElement.dataset.theme = t;
  if (state.payload) render();
}

function wireControls() {
  const kwhInput = document.getElementById("kwh-rate-input");
  kwhInput.value = String(state.kwhRate);
  kwhInput.oninput = (e) => {
    const parsed = Number(e.target.value);
    state.kwhRate = Number.isFinite(parsed) && parsed >= 0 ? parsed : 0;
    try { localStorage.setItem(KWH_STORAGE_KEY, String(state.kwhRate)); } catch { /* ignore */ }
    updateLiveCosts();
  };

  document.querySelectorAll("[data-stack]").forEach((btn) => {
    btn.onclick = () => {
      state.stackBy = btn.dataset.stack;
      document.querySelectorAll("[data-stack]").forEach((b) => b.classList.toggle("active", b === btn));
      renderDailyTokensChart(state.payload?.daily_tokens || [], state.stackBy);
    };
  });
  document.querySelectorAll(".role-pill").forEach((btn) => {
    btn.onclick = () => {
      state.leaderboardRole = btn.dataset.role;
      document.querySelectorAll(".role-pill").forEach((b) => b.classList.toggle("active", b === btn));
      renderRoleLeaderboard(state.payload?.role_leaderboard || {}, state.leaderboardRole);
    };
  });

  wireEfficiencyViewButtons((view) => { state.efficiencyView = view; renderEfficiency(); });
  document.getElementById("filter-project").onchange = (e) => { state.project = e.target.value; render(); };
  document.getElementById("filter-model").onchange = (e) => { state.model = e.target.value; render(); };
  document.getElementById("filter-search").oninput = (e) => { state.search = e.target.value; render(); };
  document.getElementById("archives-refresh-btn").onclick = () => loadArchives();

  wireInspectModal();
  window.addEventListener("message", (e) => {
    if (e.data?.type === "theme" && (e.data.theme === "light" || e.data.theme === "dark")) applyTheme(e.data.theme);
    if (e.data?.type === "tab" && e.data.tab === "archives") loadArchives();
  });
  try {
    const pt = window.parent !== window ? window.parent.document?.documentElement?.dataset?.theme : "";
    const saved = pt || localStorage.getItem("cauldron_theme") || "dark";
    if (saved === "light" || saved === "dark") applyTheme(saved);
  } catch { /* cross-origin guard */ }
}

wireControls();
loadArchives();
