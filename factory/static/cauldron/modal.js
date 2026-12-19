/** Work Order Result / Diff / Telemetry / Spec modal dialog for Cauldron. */

import { findOrderById, mergeOrderApi, store, wireBackdropClose } from "./api.js";
import { renderLogEntries } from "./logs.js";

function setDialogTab(mode) {
  document.getElementById("tab-review-btn")?.classList.toggle("active", mode === "review");
  document.getElementById("tab-reasoning-btn")?.classList.toggle("active", mode === "reasoning");
  document.getElementById("tab-raw-btn")?.classList.toggle("active", mode === "raw");
  document.getElementById("tab-spec-btn")?.classList.toggle("active", mode === "spec");
  document.getElementById("dialog-review-pane")?.classList.toggle("hidden", mode !== "review");
  document.getElementById("dialog-reasoning-body")?.classList.toggle("hidden", mode !== "reasoning");
  document.getElementById("dialog-body")?.classList.toggle("hidden", mode !== "raw");
  document.getElementById("dialog-spec-body")?.classList.toggle("hidden", mode !== "spec");
}

function diffLineClass(line) {
  if (line.startsWith("+++") || line.startsWith("---") || line.startsWith("diff --git") || line.startsWith("index ")) {
    return "diff-line diff-meta";
  }
  if (line.startsWith("@@")) return "diff-line diff-hunk";
  if (line.startsWith("+")) return "diff-line diff-add";
  if (line.startsWith("-")) return "diff-line diff-del";
  return "diff-line";
}

function renderSummaryPills(tel, rev, wo = {}) {
  const metaEl = document.getElementById("review-meta");
  metaEl.innerHTML = "";
  const pills = [
    `Verdict: ${tel.final_verdict || tel.verdict || tel.reviewer?.verdict || "Pending"}`,
    `Score: ${tel.score ?? "—"}`,
    wo.checkpoint_commit ? `Commit: ${wo.checkpoint_commit}` : `Branch: ${rev.exists ? rev.branch : "none"}`,
    (rev.merged || wo.status === "saved") ? "Status: Merged" : null,
    `Ruff Retries: ${tel.ruff_retries ?? 0}`,
    `Pytest Retries: ${tel.pytest_retries ?? 0}`,
  ].filter(Boolean);
  for (const text of pills) {
    const sp = document.createElement("span");
    sp.className = "pill";
    sp.textContent = text;
    metaEl.appendChild(sp);
  }
}

function renderChangedFiles(files) {
  const filesEl = document.getElementById("review-files");
  filesEl.innerHTML = "";
  if (!files.length) {
    filesEl.innerHTML = '<span class="muted">No committed branch changes found for this Work Order.</span>';
    return;
  }
  for (const f of files) {
    const chip = document.createElement("span");
    chip.className = "file-pill";
    chip.textContent = f.path;
    const add = document.createElement("span");
    add.className = "file-add";
    add.textContent = `+${f.added}`;
    const del = document.createElement("span");
    del.className = "file-del";
    del.textContent = `-${f.removed}`;
    chip.append(add, del);
    filesEl.appendChild(chip);
  }
}

function renderDiffBox(diffText) {
  const diffEl = document.getElementById("review-diff");
  diffEl.innerHTML = "";
  const trimmed = (diffText || "").trim();
  if (!trimmed) {
    diffEl.innerHTML = '<span class="muted">No diff available (branch not created yet or already clean).</span>';
    return;
  }
  for (const line of trimmed.split("\n")) {
    const span = document.createElement("span");
    span.className = diffLineClass(line);
    span.textContent = line;
    diffEl.appendChild(span);
  }
}

export function renderOrderDialog(orderId, data) {
  store.dialogOrderId = orderId;
  const dlg = document.getElementById("stats-dialog");
  const tel = data.telemetry || {};
  const rev = data.review || {};
  const wo = data.order || findOrderById(store.lastState, orderId) || {};

  const specBody = document.getElementById("dialog-spec-body");
  if (specBody) specBody.textContent = wo.goal || "(No spec text recorded)";
  document.getElementById("dialog-title").textContent = `${orderId} — Result & Telemetry`;
  document.getElementById("dialog-body").textContent = JSON.stringify(
    data.telemetry || { status: "No telemetry saved yet" },
    null,
    2,
  );

  const mergeBtn = document.getElementById("merge-order-btn");
  if (wo.status === "complete") {
    mergeBtn.classList.remove("hidden");
    mergeBtn.disabled = false;
    mergeBtn.textContent = "Merge to main";
  } else {
    mergeBtn.classList.add("hidden");
  }

  const dBtn = document.getElementById("dialog-preview-btn");
  if (dBtn) {
    if (store.latestPreviewEntry) {
      const proj = wo.project || "general";
      dBtn.href = `/preview?project=${encodeURIComponent(proj)}&entry=${encodeURIComponent(store.latestPreviewEntry)}`;
      dBtn.classList.remove("hidden");
    } else {
      dBtn.classList.add("hidden");
    }
  }

  renderSummaryPills(tel, rev, wo);
  renderChangedFiles(rev.files || []);
  renderDiffBox(rev.diff || "");
  renderLogEntries(
    document.getElementById("dialog-reasoning-body"),
    data.logs || [],
    "No reasoning logs recorded for this Work Order.",
  );
  setDialogTab(rev.exists ? "review" : "raw");
  if (!dlg.open) dlg.showModal();
}

export function wireDialogControls({ onRefreshOrder, onRefreshBoard }) {
  document.getElementById("tab-review-btn").onclick = () => setDialogTab("review");
  const reasoningBtn = document.getElementById("tab-reasoning-btn");
  if (reasoningBtn) reasoningBtn.onclick = () => setDialogTab("reasoning");
  document.getElementById("tab-raw-btn").onclick = () => setDialogTab("raw");
  const specBtn = document.getElementById("tab-spec-btn");
  if (specBtn) specBtn.onclick = () => setDialogTab("spec");
  const dlg = document.getElementById("stats-dialog");
  document.getElementById("close-dialog-btn").onclick = () => dlg?.close();
  wireBackdropClose(dlg);

  document.getElementById("merge-order-btn").onclick = async () => {
    if (!store.dialogOrderId || !confirm(`Merge ${store.dialogOrderId} into main and archive to Merged History?`)) return;
    const btn = document.getElementById("merge-order-btn");
    btn.disabled = true;
    btn.textContent = "Merging...";
    try {
      const { ok, statusText, data: out } = await mergeOrderApi(store.dialogOrderId);
      if (!ok || out.error) {
        alert(out.error || `Merge failed: ${statusText}`);
        btn.disabled = false;
        btn.textContent = "Merge to main";
        return;
      }
      const shaSuffix = out.commit ? ` (${out.commit})` : "";
      alert(`Merged ${out.order_id || store.dialogOrderId} into ${out.base_branch || "main"}${shaSuffix}`);
      await onRefreshBoard();
      onRefreshOrder(store.dialogOrderId, true);
    } catch (err) {
      alert(`Merge error: ${err}`);
      btn.disabled = false;
      btn.textContent = "Merge to main";
    }
  };
}
