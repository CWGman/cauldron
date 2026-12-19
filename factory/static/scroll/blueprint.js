/** Project Settings modal, Roadmap popover, and direct reply-to-Cauldron Build controller. */

import {
  SETTINGS_SLOTS,
  buildProjectSettingsMarkup,
  collectSettingsPayload,
  renderProjectHeader,
  renderProjectSettingsForm,
  setLockButtonState,
} from "./blueprint-dom.js";
import {
  buildRoadmapPopoverMarkup,
  renderRoadmapPopover,
  wireRoadmapControls,
} from "./blueprint-roadmap.js";
import {
  bpState,
  formatBuildReplyToast,
  hideScrollToast,
  setRoadmapPopoverOpen,
  setSaveStatus,
  setSettingsModalOpen,
  showScrollToast,
} from "./blueprint-state.js";
import { isProjectBucket, postScroll, scrollState, wireBackdropClose } from "./state.js";

function renderAll() {
  if (!bpState.data) return;
  renderProjectHeader(bpState.data);
  renderProjectSettingsForm(bpState.data);
  renderRoadmapPopover(bpState.data);
}

async function handleSaveSettings() {
  const project = scrollState.activeBucket;
  if (!isProjectBucket(project)) return false;
  if (bpState.savePromise) await bpState.savePromise;
  const saveBtn = document.getElementById("bp-save-btn");
  if (saveBtn) saveBtn.disabled = true;
  setSaveStatus("Saving...");
  const run = (async () => {
    try {
      const payload = collectSettingsPayload(project, bpState.data);
      const { ok, data } = await postScroll("/api/scroll/blueprint", payload);
      if (!ok) { setSaveStatus(data.error || "Save failed"); return false; }
      if (scrollState.activeBucket !== project) return true;
      bpState.data = data;
      renderAll();
      setSaveStatus("Saved ✓");
      return true;
    } finally {
      if (saveBtn) saveBtn.disabled = false;
    }
  })();
  bpState.savePromise = run;
  try { return await run; } finally { if (bpState.savePromise === run) bpState.savePromise = null; }
}

function wireSettingsModal() {
  const modal = document.getElementById("project-settings-modal");
  if (!modal) return;
  modal.innerHTML = buildProjectSettingsMarkup();
  wireBackdropClose(modal);
  document.getElementById("bp-close-settings-top").onclick = () => setSettingsModalOpen(false);
  document.getElementById("bp-close-settings-btn").onclick = () => setSettingsModalOpen(false);
  document.getElementById("bp-save-btn").onclick = handleSaveSettings;

  for (const slot of SETTINGS_SLOTS) {
    const lockBtn = document.getElementById(`bp-lock-${slot.key}`);
    lockBtn.onclick = () => {
      setLockButtonState(lockBtn, lockBtn.getAttribute("aria-pressed") !== "true");
      setSaveStatus("Unsaved changes");
    };
    const input = document.getElementById(`bp-slot-${slot.key}`);
    input.addEventListener(slot.kind === "select" ? "change" : "input", () => {
      setLockButtonState(lockBtn, true);
      setSaveStatus("Unsaved changes");
    });
  }
  document.getElementById("bp-libraries-input")?.addEventListener("input", () => setSaveStatus("Unsaved changes"));
}

function handleSelectMilestone(item) {
  const title = String(item?.title || "").trim();
  if (!title) return;
  const summary = String(item?.summary || "").trim();
  const prompt = summary
    ? `Let's plan this milestone: ${title} — ${summary}`
    : `Let's plan this milestone: ${title}`;
  bpState.onSendPrompt?.(prompt);
}

export function initProjectControls({ onSendPrompt } = {}) {
  bpState.onSendPrompt = onSendPrompt || null;
  const controls = document.getElementById("project-header-controls");
  if (!controls || controls.dataset.wired === "1") return;
  controls.dataset.wired = "1";

  wireSettingsModal();
  const pop = document.getElementById("roadmap-popover");
  if (pop) pop.innerHTML = buildRoadmapPopoverMarkup();
  wireRoadmapControls({
    onUpdated: (data) => { bpState.data = data; renderAll(); },
    onSelectMilestone: handleSelectMilestone,
    onClose: () => setRoadmapPopoverOpen(false),
    onError: (msg) => showScrollToast(msg, true),
  });

  document.getElementById("project-settings-btn").onclick = () => {
    renderProjectSettingsForm(bpState.data);
    setSettingsModalOpen(true);
  };
  document.getElementById("roadmap-btn").onclick = (e) => {
    e.stopPropagation();
    setRoadmapPopoverOpen(!bpState.roadmapOpen);
  };
  document.getElementById("scroll-toast-close")?.addEventListener("click", hideScrollToast);
  document.addEventListener("click", (e) => {
    if (!bpState.roadmapOpen) return;
    const popEl = document.getElementById("roadmap-popover");
    const btnEl = document.getElementById("roadmap-btn");
    if (popEl && !popEl.contains(e.target) && !btnEl?.contains(e.target)) {
      setRoadmapPopoverOpen(false);
    }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && bpState.roadmapOpen) setRoadmapPopoverOpen(false);
  });
}

export function applyBlueprintState(bp) {
  if (!bp || !isProjectBucket(scrollState.activeBucket)) return;
  bpState.project = scrollState.activeBucket;
  bpState.data = bp;
  document.getElementById("project-header-controls")?.classList.remove("hidden");
  renderAll();
}

export async function syncProjectControls() {
  const controls = document.getElementById("project-header-controls");
  if (!controls) return;
  const bucket = scrollState.activeBucket;
  if (!isProjectBucket(bucket)) {
    bpState.project = bpState.data = null;
    setRoadmapPopoverOpen(false);
    setSettingsModalOpen(false);
    controls.classList.add("hidden");
    return;
  }
  if (bpState.project !== bucket) {
    setRoadmapPopoverOpen(false);
    setSettingsModalOpen(false);
  }
  controls.classList.remove("hidden");
  const seq = ++bpState.fetchSeq;
  try {
    const res = await fetch(`/api/scroll/blueprint?project=${encodeURIComponent(bucket)}`);
    if (!res.ok || seq !== bpState.fetchSeq || scrollState.activeBucket !== bucket) return;
    bpState.project = bucket;
    bpState.data = await res.json();
    renderAll();
  } catch { /* ignore transient fetch errors during rapid bucket switching */ }
}

export async function buildReplyToCauldron({ content, asDraft, triggerBtn, siblingBtn, statusPill }) {
  const bucket = scrollState.activeBucket;
  if (!isProjectBucket(bucket) || !String(content || "").trim()) return;
  const origLabel = triggerBtn.textContent;
  triggerBtn.disabled = true;
  if (siblingBtn) siblingBtn.disabled = true;
  triggerBtn.textContent = "Slicing...";
  try {
    const { ok, data } = await postScroll("/api/scroll/build-reply", {
      notebook: bucket,
      chat_id: scrollState.activeChatId,
      content,
      as_draft: Boolean(asDraft),
      model: document.getElementById("model-select")?.value || "",
    });
    if (!ok) {
      showScrollToast(data.error || "Build failed", true);
      return;
    }
    if (data.blueprint) applyBlueprintState(data.blueprint);
    const pillText = data.queued ? `Queued ${data.order_id}` : `Drafted ${data.order_id}`;
    if (statusPill) {
      statusPill.textContent = pillText;
      statusPill.classList.remove("hidden");
    }
    showScrollToast(formatBuildReplyToast(data), false);
  } catch (err) {
    showScrollToast(`Build error: ${err.message || "network failure"}`, true);
  } finally {
    triggerBtn.textContent = origLabel;
    triggerBtn.disabled = false;
    if (siblingBtn) siblingBtn.disabled = false;
  }
}
