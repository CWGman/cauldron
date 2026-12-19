/** Cauldron UI ES module entrypoint: board polling, rendering, and HUD bindings. */

import {
  STAGES, fetchBoardState, fetchModelsApi, fetchOrderDetails, findOrderById,
  renderAutoSaveToggle, saveGatesApi, saveRoleModelApi, setText, store,
  syncInspectSelection, tickTimers, wireAutoSaveToggle,
} from "./cauldron/api.js";
import { fillList } from "./cauldron/cards.js";
import { renderSavedCheckpoints, wireSavedToggle } from "./cauldron/checkpoints.js";
import { syncFailoverModels, syncFailoverState, wireFailoverControls } from "./cauldron/failover.js";
import { renderOrderDialog, wireDialogControls } from "./cauldron/modal.js";
import { renderTrashBin } from "./cauldron/trash.js";
import {
  renderGates, renderGpuBadge, renderOrderStats, renderOverall,
  renderSlicingList, resetOrderStats, updateCauldron,
} from "./cauldron/telemetry.js";

// Keep drawVillage alias for existing static-asset unit test compatibility
const drawVillage = updateCauldron;

function updatePreviewButton(state) {
  store.latestPreviewEntry = state.preview_entry || null;
  const pBtn = document.getElementById("preview-app-btn");
  if (!pBtn) return;
  if (!store.latestPreviewEntry) {
    pBtn.classList.add("hidden");
    return;
  }
  const filt = document.getElementById("project-filter")?.value || "";
  const proj = filt || state.orders?.complete?.[0]?.project || state.orders?.review?.[0]?.project
    || state.orders?.draft?.[0]?.project || "general";
  pBtn.href = `/preview?project=${encodeURIComponent(proj)}&entry=${encodeURIComponent(store.latestPreviewEntry)}`;
  pBtn.classList.remove("hidden");
}

function escAttr(s) { return String(s).replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;"); }

async function syncModelsDropdown() {
  const selects = [...document.querySelectorAll("select.role-model")];
  if (!selects.length) return;
  const data = await fetchModelsApi();
  if (!data || !Array.isArray(data.models)) return;
  const entries = Array.isArray(data.model_entries) && data.model_entries.length
    ? data.model_entries : data.models.map((m) => ({ id: m, label: m }));
  const opts = entries.map((e) => `<option value="${escAttr(e.id)}">${escAttr(e.label || e.id)}</option>`).join("");
  for (const sel of selects) {
    sel.innerHTML = opts;
    const active = data[sel.dataset.role] || data.local_model || "";
    if (active) sel.value = active;
  }
  syncFailoverModels(data.models);
}

function syncProjectFilter(rawOrders) {
  const projects = [...new Set(
    STAGES.flatMap((s) => (rawOrders[s] || []).map((w) => w.project || "general")),
  )].sort();
  const sel = document.getElementById("project-filter");
  if (!sel) return;
  if (store.activeProject && !projects.includes(store.activeProject)) store.activeProject = "";
  sel.innerHTML = '<option value="">All Projects</option>'
    + projects.map((p) => `<option value="${p}">${p}</option>`).join("");
  sel.value = store.activeProject;
}

async function refreshOrderPanel(orderId, openModal) {
  const data = await fetchOrderDetails(orderId);
  if (!data) return;
  const wo = findOrderById(store.lastState, orderId);
  if (wo && wo.status !== "draft") renderOrderStats(orderId, data, wo.status, store.userInspecting);
  if (openModal) renderOrderDialog(orderId, data);
}

function selectOrder(orderId, openModal, explicit = true) {
  const wo = findOrderById(store.lastState, orderId);
  if (wo && wo.status !== "draft") {
    store.selectedOrderId = orderId;
    store.selectedOrderStatus = wo.status;
    store.userInspecting = Boolean(explicit && wo.status !== "in_progress");
  }
  refreshOrderPanel(orderId, openModal);
}

function clearActivePanels() {
  store.selectedOrderId = null;
  store.selectedOrderStatus = null;
  store.userInspecting = false;
  resetOrderStats();
}

function renderBoard(state) {
  store.lastState = state;
  renderAutoSaveToggle(state.auto_checkpoint);
  updatePreviewButton(state);
  setText("branch-badge", `branch: ${state.branch}`);

  const raw = state.orders || {};
  syncProjectFilter(raw);
  const byProj = (arr) => (arr || []).filter(
    (w) => !store.activeProject || (w.project || "general") === store.activeProject,
  );
  const o = Object.fromEntries(STAGES.map((s) => [s, byProj(raw[s])]));
  const cbs = { onSelect: selectOrder, onRefresh: pollState, onRevert: clearActivePanels };

  renderSlicingList(byProj(state.slicing));
  fillList("col-draft", o.draft, cbs);
  fillList("col-queue", o.queue, cbs);
  fillList("col-in-progress", o.in_progress, cbs);
  fillList("col-review", o.review, cbs);
  renderSavedCheckpoints(state, cbs);
  renderTrashBin(state, cbs);
  fillList("col-complete", o.complete, cbs);
  fillList("col-failed", o.failed, cbs);

  setText("lead-count", `${o.draft.length + o.queue.length} orders`);
  setText("rev-count", `${o.review.length + o.complete.length + o.failed.length} orders`);
  renderOverall(state.overall);
  renderGpuBadge(state.gpu);
  renderGates(state.gates);
  syncFailoverState(state.failover);

  const dropped = Boolean(state.last_event && state.last_event.timestamp !== store.lastEventStamp);
  if (dropped) store.lastEventStamp = state.last_event.timestamp;
  drawVillage(state, dropped);
  const selWo = store.selectedOrderId ? findOrderById(state, store.selectedOrderId) : null;
  const action = syncInspectSelection(selWo, o.in_progress);
  if (action.mode === "follow") selectOrder(action.orderId, false, false);
  else if (action.mode === "refresh") refreshOrderPanel(action.orderId, false);
  else resetOrderStats();
}

async function pollState() {
  try { const state = await fetchBoardState(); if (state) renderBoard(state); } catch { /* transient poll miss */ }
}

function applyTheme(t) {
  if (t !== "light" && t !== "dark") return;
  document.documentElement.dataset.theme = t;
  if (store.lastState) renderBoard(store.lastState);
}

function wireControls() {
  try {
    const pt = window.parent !== window ? window.parent.document?.documentElement?.dataset?.theme : "";
    const saved = pt || localStorage.getItem("cauldron_theme") || "dark";
    if (saved === "light" || saved === "dark") document.documentElement.dataset.theme = saved;
  } catch { /* ignore */ }
  window.addEventListener("message", (e) => {
    if (e.data?.type === "theme") applyTheme(e.data.theme);
    if (e.data?.type === "models") syncModelsDropdown();
    if (e.data?.type === "pause") pollState();
  });

  const openArchivesBtn = document.getElementById("open-archives-btn");
  if (openArchivesBtn) {
    openArchivesBtn.onclick = () => (window.parent !== window
      ? window.parent.postMessage({ type: "switch-tab", tab: "archives" }, "*")
      : (window.location.href = "/archives"));
  }
  document.addEventListener("click", (e) => {
    const pop = document.getElementById("gates-popover");
    if (pop && !pop.classList.contains("hidden") && !pop.contains(e.target)) pop.classList.add("hidden");
  });
  const saveGates = () => saveGatesApi({
    confirm_writes: document.getElementById("gate-writes").checked,
    confirm_shell: document.getElementById("gate-shell").checked,
    block_out_of_scope: document.getElementById("gate-scope").checked,
  });
  ["gate-writes", "gate-shell", "gate-scope"].forEach((id) => { document.getElementById(id).onchange = saveGates; });

  const projSel = document.getElementById("project-filter");
  if (projSel) projSel.onchange = (e) => { store.activeProject = e.target.value; if (store.lastState) renderBoard(store.lastState); };
  const clearBtn = document.getElementById("clear-inspect-btn");
  if (clearBtn) clearBtn.onclick = () => clearActivePanels();
  document.querySelectorAll("select.role-model").forEach((sel) => {
    sel.onchange = async (e) => {
      const role = sel.dataset.role;
      const val = e.target.value;
      if (!role || !val) return;
      const { ok, data } = await saveRoleModelApi(role, val);
      if (!ok) return alert(data.error || `Failed to update ${role} model`);
      if (window.parent !== window) window.parent.postMessage({ type: "models", active_model: val, ...(role === "coder" ? { local_model: val } : {}) }, "*");
    };
  });

  wireAutoSaveToggle();
  wireSavedToggle();
  wireFailoverControls();
  wireDialogControls({ onRefreshOrder: refreshOrderPanel, onRefreshBoard: pollState });
}

wireControls();
syncModelsDropdown();
pollState();
setInterval(pollState, 2500);
setInterval(tickTimers, 1000);
