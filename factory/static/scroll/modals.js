/** Scroll modals: Notebook/Project Preferences (+ Promote) and grouped <select> Move Chat modal. */

import { esc } from "./markdown.js";
import { CHATS_BUCKET, postScroll, scrollState, wireBackdropClose } from "./state.js";

let pendingMove = null;

export function openNbModal(nb) {
  scrollState.modalNbSlug = nb.slug;
  const isProj = nb.kind === "project";
  document.getElementById("nb-modal-title").textContent = `${isProj ? "Project" : "Notebook"}: ${nb.slug}`;
  document.getElementById("modal-inst").value = nb.instructions || "";
  const srcEl = document.getElementById("modal-src-list");
  srcEl.innerHTML = (nb.sources || []).length
    ? nb.sources.map((s) => `<div>• ${esc(s)}</div>`).join("")
    : "<div>No sources yet</div>";
  const promoteWrap = document.getElementById("modal-promote-wrap");
  if (promoteWrap) promoteWrap.classList.toggle("hidden", isProj);
  document.getElementById("nb-modal").showModal();
}

export function wireNbModal({ onRefresh }) {
  const nbModal = document.getElementById("nb-modal");
  document.getElementById("close-nb-modal").onclick = () => nbModal?.close();
  wireBackdropClose(nbModal);
  document.getElementById("modal-save-inst").onclick = async () => {
    await postScroll("/api/scroll/instructions", {
      notebook: scrollState.modalNbSlug,
      instructions: document.getElementById("modal-inst").value,
    });
    await onRefresh(false);
    alert("Preferences saved.");
  };
  const promoteBtn = document.getElementById("modal-promote-btn");
  if (promoteBtn) {
    promoteBtn.onclick = async () => {
      const slug = scrollState.modalNbSlug;
      if (!slug) return;
      promoteBtn.disabled = true;
      try {
        const { ok, data } = await postScroll("/api/scroll/promote", { notebook: slug });
        if (!ok) return alert(data.error || "Promote failed");
        nbModal?.close();
        scrollState.expandedNb = slug;
        await onRefresh(false);
      } finally {
        promoteBtn.disabled = false;
      }
    };
  }
  document.getElementById("modal-add-src").onclick = () => {
    const inp = document.getElementById("modal-src-file");
    if (inp) { inp.value = ""; inp.click(); }
  };
  const modalSrcFile = document.getElementById("modal-src-file");
  if (!modalSrcFile) return;
  modalSrcFile.onchange = async (e) => {
    const files = Array.from(e.target.files || []);
    if (!files.length || !scrollState.modalNbSlug) return;
    for (const f of files) {
      await postScroll("/api/scroll/sources", {
        notebook: scrollState.modalNbSlug,
        filename: f.name,
        content: await f.text(),
      });
    }
    await onRefresh(false);
    const updated = (scrollState.workspace.notebooks || []).find((n) => n.slug === scrollState.modalNbSlug);
    if (updated) openNbModal(updated);
  };
}

function appendOptGroup(selectEl, label, items, currentBucket) {
  if (!items.length) return;
  const grp = document.createElement("optgroup");
  grp.label = label;
  for (const item of items) {
    const opt = document.createElement("option");
    opt.value = item.value;
    opt.textContent = item.label;
    if (item.value === currentBucket) opt.disabled = true;
    grp.appendChild(opt);
  }
  selectEl.appendChild(grp);
}

export function openMoveModal({ fromBucket, chatId, chatTitle }) {
  const modal = document.getElementById("move-chat-modal");
  const selectEl = document.getElementById("move-chat-select");
  if (!modal || !selectEl) return;
  pendingMove = { fromBucket, chatId };
  const titleEl = document.getElementById("move-modal-title");
  if (titleEl) titleEl.textContent = `Move: ${chatTitle || chatId}`;
  selectEl.innerHTML = "";

  const allBuckets = scrollState.workspace.notebooks || [];
  const notebooks = allBuckets.filter((b) => b.kind !== "project").map((b) => ({ value: b.slug, label: b.slug }));
  const projects = allBuckets.filter((b) => b.kind === "project").map((b) => ({ value: b.slug, label: b.slug }));
  appendOptGroup(selectEl, "Chats", [{ value: CHATS_BUCKET, label: "Chats" }], fromBucket);
  appendOptGroup(selectEl, "Notebooks", notebooks, fromBucket);
  appendOptGroup(selectEl, "Projects", projects, fromBucket);

  const firstEnabled = Array.from(selectEl.options).find((o) => !o.disabled);
  if (firstEnabled) selectEl.value = firstEnabled.value;
  modal.showModal();
}

export function wireMoveModal({ onMoved }) {
  const modal = document.getElementById("move-chat-modal");
  const cancelBtn = document.getElementById("cancel-move-btn");
  const confirmBtn = document.getElementById("confirm-move-btn");
  if (!modal || !confirmBtn) return;
  wireBackdropClose(modal);
  if (cancelBtn) cancelBtn.onclick = () => modal.close();
  confirmBtn.onclick = async () => {
    const selectEl = document.getElementById("move-chat-select");
    const dest = selectEl?.value;
    if (!pendingMove || !dest || dest === pendingMove.fromBucket) return;
    confirmBtn.disabled = true;
    try {
      const { ok, data } = await postScroll("/api/scroll/move", {
        from_bucket: pendingMove.fromBucket,
        to_bucket: dest,
        chat_id: pendingMove.chatId,
      });
      if (!ok) return alert(data.error || "Move failed");
      modal.close();
      const movedChatId = pendingMove.chatId;
      pendingMove = null;
      await onMoved(dest, movedChatId);
    } finally {
      confirmBtn.disabled = false;
    }
  };
}
