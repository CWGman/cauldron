/** Shared UI state, modal/popover toggles, and auto-dismissing toast for Project controls. */

export const bpState = {
  project: null,
  data: null,
  roadmapOpen: false,
  fetchSeq: 0,
  savePromise: null,
  toastTimer: null,
  onSendPrompt: null,
};

export function setSaveStatus(text) {
  const el = document.getElementById("bp-save-status");
  if (el) el.textContent = text;
}

export function hideScrollToast() {
  if (bpState.toastTimer) {
    clearTimeout(bpState.toastTimer);
    bpState.toastTimer = null;
  }
  const toast = document.getElementById("scroll-toast");
  if (!toast) return;
  toast.classList.add("hidden");
  toast.classList.remove("error");
  const text = document.getElementById("scroll-toast-text");
  if (text) text.textContent = "";
}

export function showScrollToast(message, isError = false, durationMs = 3500) {
  const toast = document.getElementById("scroll-toast");
  const text = document.getElementById("scroll-toast-text");
  if (!toast || !text) return;
  if (bpState.toastTimer) clearTimeout(bpState.toastTimer);
  text.textContent = message;
  toast.classList.toggle("error", Boolean(isError));
  toast.classList.remove("hidden");
  if (durationMs > 0) {
    bpState.toastTimer = setTimeout(() => hideScrollToast(), durationMs);
  }
}

export function formatBuildReplyToast(data) {
  if (data.queued && data.pending_slice) {
    return `Queued ${data.order_id} (Pending Slice JIT → Cauldron Queue)`;
  }
  const slices = data.sliced ? `${data.count} slice(s)` : "1 order";
  if (data.queued) {
    return `Queued ${data.order_id} (${slices} → Cauldron Queue)`;
  }
  const dest = data.queue_full ? "Cauldron Drafts (queue full)" : "Cauldron Drafts";
  return `Drafted ${data.order_id} (${slices} → ${dest})`;
}

export function setSettingsModalOpen(open) {
  const modal = document.getElementById("project-settings-modal");
  if (!modal) return;
  if (open) {
    setRoadmapPopoverOpen(false);
    setSaveStatus("");
    if (!modal.open) modal.showModal();
  } else if (modal.open) {
    modal.close();
  }
}

export function setRoadmapPopoverOpen(open) {
  const pop = document.getElementById("roadmap-popover");
  const btn = document.getElementById("roadmap-btn");
  if (!pop || !btn) return;
  bpState.roadmapOpen = Boolean(open);
  pop.classList.toggle("hidden", !bpState.roadmapOpen);
  btn.setAttribute("aria-expanded", String(bpState.roadmapOpen));
  const count = Array.isArray(bpState.data?.upcoming_phases) ? bpState.data.upcoming_phases.length : 0;
  btn.textContent = `Roadmap (${count}) ${bpState.roadmapOpen ? "▴" : "▾"}`;
  if (bpState.roadmapOpen) {
    const rect = btn.getBoundingClientRect();
    const left = Math.max(12, Math.min(rect.left, window.innerWidth - 356));
    pop.style.left = `${left}px`;
    pop.style.top = `${Math.round(rect.bottom + 6)}px`;
  }
}
