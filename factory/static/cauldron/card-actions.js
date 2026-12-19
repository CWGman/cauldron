/** Right-side Work Order card actions: Merge to main, Auto-Fix, Troubleshoot, Queue Reorder, Park, Delete. */

import {
  deleteOrderApi,
  fetchOrderDetails,
  mergeOrderApi,
  parkOrderApi,
  recoverOrderApi,
  reorderQueueApi,
  store,
} from "./api.js";

const PARKABLE_STAGES = new Set(["in_progress", "review", "failed"]);
const ERROR_EVENTS = new Set(["reject", "gate_fail", "preview_gate", "abort", "error"]);

export function makeEl(tag, cls, text = "") {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text) node.textContent = text;
  return node;
}

export function makeBtn(cls, text, title, onclick, disabled = false) {
  const btn = makeEl("button", cls, text);
  btn.type = "button";
  btn.title = title;
  btn.disabled = disabled;
  if (!disabled && onclick) btn.onclick = onclick;
  return btn;
}

function makeBusyBtn(cls, label, busyLabel, title, apiCall, failMsg, onDone) {
  return makeBtn(cls, label, title, async (e) => {
    e.stopPropagation();
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = busyLabel;
    const { ok, data } = await apiCall();
    if (!ok) { btn.disabled = false; btn.textContent = label; return alert(data.error || failMsg); }
    onDone(data);
  });
}

function extractFailureSummary(details) {
  const logs = Array.isArray(details?.logs) ? details.logs : [];
  for (let i = logs.length - 1; i >= 0; i -= 1) {
    const entry = logs[i] || {};
    const tag = String(entry.action || entry.event || "").toLowerCase();
    if (ERROR_EVENTS.has(tag) && entry.summary) return String(entry.summary).trim();
  }
  const lastLog = logs[logs.length - 1];
  if (lastLog?.summary) return String(lastLog.summary).trim();
  const rev = details?.telemetry?.reviewer;
  if (rev?.summary) return String(rev.summary).trim();
  return "See Cauldron turn logs for the latest gate or reviewer failure.";
}

function buildTroubleshootPrompt(wo, errorSummary) {
  const slices = Array.isArray(wo.slices) ? wo.slices : [];
  const failedSlice = slices.find((s) => s.status === "failed") || slices.find((s) => s.status === "in_progress");
  const focusLine = failedSlice
    ? `Failed slice: ${failedSlice.title || failedSlice.id}${failedSlice.goal ? ` — ${failedSlice.goal}` : ""}`
    : `Goal: ${(wo.goal || wo.title || "").replace(/\s+/g, " ").trim().slice(0, 300)}`;
  return [
    `Help me troubleshoot failed Work Order ${wo.id} ("${wo.title || wo.id}").`,
    focusLine,
    `Latest error summary: ${errorSummary.slice(0, 500)}`,
    "",
    "Please diagnose the root cause and suggest a clean fix or revised plan.",
  ].join("\n");
}

function buildTroubleshootBtn(wo) {
  return makeBtn("wo-act", "💬 Troubleshoot", "Open a fresh Scroll chat pre-filled with this failure context", async (e) => {
    e.stopPropagation();
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      const details = await fetchOrderDetails(wo.id);
      const summary = extractFailureSummary(details);
      const payload = {
        project: wo.project || "general",
        order_id: wo.id,
        prompt: buildTroubleshootPrompt(wo, summary),
      };
      localStorage.setItem("cauldron_troubleshoot_handoff", JSON.stringify(payload));
      if (window.parent !== window) window.parent.postMessage({ type: "switch-tab", tab: "scroll" }, "*");
    } finally {
      btn.disabled = false;
    }
  });
}

function appendQueueReorderBtns(right, wo, idx, total, onRefresh) {
  if (total <= 1) return;
  for (const [dir, glyph, tip, isEdge] of [
    ["up", "↑", "Move higher in queue", idx === 0],
    ["down", "↓", "Move lower in queue", idx >= total - 1],
  ]) {
    const btn = makeBtn("wo-act queue-move-btn", glyph, tip, async (e) => {
      e.stopPropagation();
      const { ok, data } = await reorderQueueApi(wo.id, dir);
      if (!ok) return alert(data.error || "Reorder failed");
      onRefresh();
    }, isEdge);
    btn.dataset.reorder = dir;
    right.appendChild(btn);
  }
}

export function buildRightHeader(wo, elId, { idx, total, onRefresh, onRevert }) {
  const right = makeEl("div", "wo-right");
  if (elId === "col-queue") appendQueueReorderBtns(right, wo, idx, total, onRefresh);

  if (elId !== "col-draft") {
    if (wo.status === "complete") {
      right.appendChild(makeBusyBtn(
        "btn btn-sm btn-save", "Merge to main", "Merging...",
        `Merge wo/${wo.id} into main and archive to Merged History`,
        () => mergeOrderApi(wo.id), "Merge to main failed",
        () => { if (store.selectedOrderId === wo.id) onRevert?.(wo.id); onRefresh(); },
      ));
    } else if (wo.status === "failed") {
      right.appendChild(buildTroubleshootBtn(wo));
      right.appendChild(makeBusyBtn(
        "wo-act", "🔧 Auto-Fix", "Fixing...",
        "Run Recovery Architect to append a repair slice and move to Drafts",
        () => recoverOrderApi(wo.id), "Auto-Fix failed", () => onRefresh(),
      ));
    }

    if (elId === "col-queue") {
      right.appendChild(makeBtn("wo-act", "Unqueue", "Move Work Order back to Drafts", async (e) => {
        e.stopPropagation();
        const { ok, data } = await parkOrderApi(wo.id);
        if (!ok) return alert(data.error || "Unqueue failed");
        onRefresh();
      }));
    } else if (PARKABLE_STAGES.has(wo.status)) {
      right.appendChild(makeBtn(
        "wo-act", "↩ Park",
        "Park in Drafts (preserves completed slices and wo/ branch)",
        async (e) => {
          e.stopPropagation();
          const { ok, data } = await parkOrderApi(wo.id);
          if (!ok) return alert(data.error || "Park failed");
          if (store.selectedOrderId === wo.id) store.selectedOrderId = null;
          onRevert?.(wo.id);
          onRefresh();
        },
      ));
    }
  }

  right.appendChild(makeBtn("wo-act warn", "Delete", "Delete Work Order", async (e) => {
    e.stopPropagation();
    const msg = `Are you sure you want to delete ${wo.id}? This permanently discards the card and any unmerged wo/ branch.`;
    if (!window.confirm(msg)) return;
    const { ok, data } = await deleteOrderApi(wo.id);
    if (!ok) return alert(data.error || "Delete failed");
    if (store.selectedOrderId === wo.id) { store.selectedOrderId = null; onRevert?.(wo.id); }
    onRefresh();
  }));
  return right;
}
