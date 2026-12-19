/** Shared Cauldron UI state, DOM utilities, and backend JSON API helpers. */

export const STAGES = ["draft", "queue", "in_progress", "review", "complete", "saved", "failed"];

export const store = {
  selectedOrderId: null,
  selectedOrderStatus: null,
  userInspecting: false,
  lastActiveOrderId: null,
  activeProject: "",
  lastState: null,
  lastEventStamp: null,
  latestPreviewEntry: null,
  dialogOrderId: null,
};

export function setText(id, val) {
  const el = document.getElementById(id);
  if (el) el.textContent = val;
}

export function fmtTokens(n) {
  return n >= 1000 ? `${(n / 1000).toFixed(1)}k` : `${n || 0}`;
}

export const TERMINAL_STAGES = new Set(["complete", "failed", "saved"]);

function fmtElapsed(totalSec) {
  const sec = Math.max(0, Math.floor(Number(totalSec) || 0));
  return `${String(Math.floor(sec / 60)).padStart(2, "0")}:${String(sec % 60).padStart(2, "0")}`;
}

export function buildTimerBadge(activeSeconds = 0, activeSince = null, frozen = false) {
  const badge = document.createElement("span");
  const baseSec = Math.max(0, Number(activeSeconds) || 0);
  const sinceSec = activeSince !== null && activeSince !== undefined ? Number(activeSince) : NaN;
  const isActive = !frozen && Number.isFinite(sinceSec);
  let sec = baseSec;
  if (isActive) {
    sec = baseSec + Math.max(0, Date.now() / 1000 - sinceSec);
    badge.dataset.activeSeconds = String(baseSec);
    badge.dataset.activeSince = String(sinceSec);
    badge.className = "wo-timer ticking";
    badge.title = "Active worker time (running)";
  } else {
    badge.className = "wo-timer frozen";
    badge.title = "Active worker time";
  }
  badge.textContent = `⏱ ${fmtElapsed(sec)}`;
  return badge;
}

export function tickTimers() {
  const nowSec = Date.now() / 1000;
  document.querySelectorAll(".wo-timer[data-active-since]").forEach((el) => {
    const baseSec = Math.max(0, Number(el.dataset.activeSeconds) || 0);
    const sinceSec = Number(el.dataset.activeSince);
    if (Number.isFinite(sinceSec)) el.textContent = `⏱ ${fmtElapsed(baseSec + Math.max(0, nowSec - sinceSec))}`;
  });
}

export function wireBackdropClose(dlg) {
  if (!dlg) return;
  dlg.addEventListener("click", (e) => {
    if (e.target !== dlg) return;
    const r = dlg.getBoundingClientRect();
    const out = e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    if (out || (!e.clientX && !e.clientY)) dlg.close();
  });
}

export function findOrderById(state, orderId) {
  const orders = state?.orders || {};
  for (const stage of STAGES) {
    const match = (orders[stage] || []).find((w) => w.id === orderId);
    if (match) return match;
  }
  return null;
}

export function syncInspectSelection(selWo, inProgress) {
  const liveId = inProgress[0]?.id || null;
  const newlyActive = Boolean(liveId && liveId !== store.lastActiveOrderId);
  store.lastActiveOrderId = liveId;
  const justSaved = Boolean(selWo && selWo.status === "saved" && store.selectedOrderStatus && store.selectedOrderStatus !== "saved");
  if (!selWo || selWo.status === "draft" || justSaved) {
    store.selectedOrderId = null;
    store.selectedOrderStatus = null;
    store.userInspecting = false;
  } else {
    store.selectedOrderStatus = selWo.status;
  }
  if (newlyActive && store.userInspecting && (!selWo || selWo.status !== "in_progress")) {
    store.userInspecting = false;
  }
  if (!store.userInspecting && liveId) return { mode: "follow", orderId: liveId };
  if (store.selectedOrderId) return { mode: "refresh", orderId: store.selectedOrderId };
  return { mode: "reset", orderId: null };
}

async function postJson(url, body = {}) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  return { ok: res.ok, statusText: res.statusText, data };
}

export async function fetchBoardState() {
  const res = await fetch("/api/state");
  return res.ok ? res.json() : null;
}

export async function fetchOrderDetails(orderId) {
  const res = await fetch(`/api/order/${encodeURIComponent(orderId)}`);
  return res.ok ? res.json() : null;
}

export async function fetchModelsApi() {
  const res = await fetch("/api/models");
  return res.ok ? res.json() : null;
}

export const saveRoleModelApi = (role, model) => postJson("/api/models", { [role]: model });
export const saveGatesApi = (gates) => postJson("/api/gates", gates);
export const renameOrderApi = (orderId, title) => postJson("/api/rename-order", { order_id: orderId, title });
export const startOrderApi = (orderId) => postJson("/api/start-order", { order_id: orderId });
export const parkOrderApi = (orderId) => postJson("/api/park-order", { order_id: orderId });
export const saveFailoverApi = (worker, cfg) => postJson("/api/failover", { worker, ...cfg });
export const loadCheckpointApi = (orderId) => postJson("/api/load-checkpoint", { order_id: orderId });
export const recoverOrderApi = (orderId) => postJson("/api/recover-order", { order_id: orderId });
export const reopenOrderApi = (orderId) => postJson("/api/reopen-order", { order_id: orderId });
export const deleteOrderApi = (orderId) => postJson("/api/delete-order", { order_id: orderId });
export const restoreOrderApi = (orderId) => postJson("/api/restore-order", { order_id: orderId });
export const purgeOrderApi = (orderId) => postJson("/api/purge-order", { order_id: orderId });
export const mergeOrderApi = (orderId) => postJson("/api/merge-order", { order_id: orderId });
export const reorderQueueApi = (orderId, direction) => postJson("/api/reorder-queue", { order_id: orderId, direction });
const saveAutoCheckpointApi = (enabled) => postJson("/api/auto-checkpoint", { enabled });

export function renderAutoSaveToggle(enabled) {
  const btn = document.getElementById("auto-save-btn");
  if (!btn) return;
  const on = enabled !== false;
  btn.textContent = `Auto-Merge: ${on ? "ON" : "OFF"}`;
  btn.classList.toggle("active", on);
  btn.dataset.enabled = String(on);
}

export function wireAutoSaveToggle() {
  const btn = document.getElementById("auto-save-btn");
  if (!btn) return;
  btn.onclick = async () => {
    btn.disabled = true;
    try {
      const nextVal = btn.dataset.enabled === "false";
      const { ok, data } = await saveAutoCheckpointApi(nextVal);
      if (ok) renderAutoSaveToggle(data.auto_checkpoint);
    } finally {
      btn.disabled = false;
    }
  };
}
