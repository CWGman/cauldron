/** Non-blocking Roadmap popover: upcoming milestone checklist + collapsible Completed history. */

import { esc } from "./markdown.js";
import { isProjectBucket, postScroll, scrollState } from "./state.js";

export function buildRoadmapPopoverMarkup() {
  return (
    `<div class="rm-head">`
    + `<strong>Roadmap</strong>`
    + `<button id="rm-close-btn" class="link-btn" type="button" title="Close">×</button>`
    + `</div>`
    + `<div id="bp-roadmap-list" class="rm-list"></div>`
    + `<div class="rm-add-form">`
    + `<input id="bp-roadmap-title" type="text" placeholder="Add milestone title..." />`
    + `<div class="rm-add-row">`
    + `<input id="bp-roadmap-summary-input" type="text" placeholder="Short summary (optional)" />`
    + `<button id="bp-roadmap-add-btn" class="btn small primary" type="button">+ Add</button>`
    + `</div>`
    + `</div>`
    + `<details id="bp-completed-section" class="rm-completed">`
    + `<summary id="bp-completed-summary">Completed (0)</summary>`
    + `<div id="bp-completed-list" class="rm-completed-list"></div>`
    + `</details>`
  );
}

function renderCompletedHistory(bp) {
  const history = Array.isArray(bp?.phase_history) ? bp.phase_history : [];
  const sumEl = document.getElementById("bp-completed-summary");
  if (sumEl) sumEl.textContent = `Completed (${history.length})`;
  const listEl = document.getElementById("bp-completed-list");
  if (!listEl) return;
  if (!history.length) {
    listEl.innerHTML = '<div class="rm-empty">No saved checkpoints yet.</div>';
    return;
  }
  listEl.innerHTML = [...history].reverse().map((h) => {
    const label = h.order_id ? `Phase ${Number(h.phase) || 1} · ${h.order_id}` : `Phase ${Number(h.phase) || 1}`;
    const goal = String(h.slots?.core_goal || "").trim();
    return `<div class="rm-completed-item"><strong>${esc(label)}</strong>${goal ? ` — ${esc(goal)}` : ""}</div>`;
  }).join("");
}

export function renderRoadmapPopover(bp) {
  const items = Array.isArray(bp?.upcoming_phases) ? bp.upcoming_phases : [];
  const listEl = document.getElementById("bp-roadmap-list");
  if (listEl) {
    if (!items.length) {
      listEl.innerHTML = '<div class="rm-empty">No upcoming milestones yet. Add one below or chat freely.</div>';
    } else {
      listEl.innerHTML = items.map((item) => (
        `<div class="rm-item" data-id="${esc(item.id)}">`
        + `<button type="button" class="rm-select-btn" data-id="${esc(item.id)}" data-title="${esc(item.title)}" data-summary="${esc(item.summary || "")}">`
        + `<strong>${esc(item.title)}</strong>`
        + (item.summary ? `<span>${esc(item.summary)}</span>` : "")
        + `</button>`
        + `<button type="button" class="link-btn rm-remove-btn" data-id="${esc(item.id)}" title="Remove milestone">×</button>`
        + `</div>`
      )).join("");
    }
  }
  renderCompletedHistory(bp);
}

export function wireRoadmapControls({ onUpdated, onSelectMilestone, onClose, onError }) {
  const titleIn = document.getElementById("bp-roadmap-title");
  const sumIn = document.getElementById("bp-roadmap-summary-input");
  const addBtn = document.getElementById("bp-roadmap-add-btn");
  const listEl = document.getElementById("bp-roadmap-list");
  const closeBtn = document.getElementById("rm-close-btn");
  if (closeBtn) closeBtn.onclick = () => onClose?.();

  const runAdd = async () => {
    if (!isProjectBucket(scrollState.activeBucket)) return;
    const title = (titleIn?.value || "").trim();
    if (!title) { titleIn?.focus(); return; }
    const summary = (sumIn?.value || "").trim();
    if (addBtn) addBtn.disabled = true;
    try {
      const { ok, data } = await postScroll("/api/scroll/blueprint/roadmap", {
        project: scrollState.activeBucket, action: "add", title, summary,
      });
      if (!ok) { onError?.(data.error || "Could not add milestone"); return; }
      if (titleIn) titleIn.value = "";
      if (sumIn) sumIn.value = "";
      onUpdated?.(data);
    } finally {
      if (addBtn) addBtn.disabled = false;
    }
  };

  if (addBtn) addBtn.onclick = runAdd;
  const onEnter = (e) => { if (e.key === "Enter") { e.preventDefault(); runAdd(); } };
  titleIn?.addEventListener("keydown", onEnter);
  sumIn?.addEventListener("keydown", onEnter);

  listEl?.addEventListener("click", async (e) => {
    if (!isProjectBucket(scrollState.activeBucket)) return;
    const remBtn = e.target.closest(".rm-remove-btn");
    if (remBtn && remBtn.dataset.id) {
      e.stopPropagation();
      remBtn.disabled = true;
      try {
        const { ok, data } = await postScroll("/api/scroll/blueprint/roadmap", {
          project: scrollState.activeBucket, action: "remove", id: remBtn.dataset.id,
        });
        if (!ok) { onError?.(data.error || "Could not remove milestone"); return; }
        onUpdated?.(data);
      } finally {
        remBtn.disabled = false;
      }
      return;
    }
    const selBtn = e.target.closest(".rm-select-btn");
    if (selBtn) {
      onClose?.();
      onSelectMilestone?.({
        id: selBtn.dataset.id || "",
        title: selBtn.dataset.title || "",
        summary: selBtn.dataset.summary || "",
      });
    }
  });
}
