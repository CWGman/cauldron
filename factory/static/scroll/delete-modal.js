/** Compact Project delete confirmation modal with optional disk code reclaim. */

import { postScroll, wireBackdropClose } from "./state.js";

let reqSeq = 0;

function formatDiskSize(bytes) {
  const n = Math.max(0, Number(bytes) || 0);
  if (n < 1024) return `${n} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let val = n / 1024;
  let idx = 0;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx += 1;
  }
  return `${val >= 100 ? Math.round(val) : val.toFixed(1)} ${units[idx]}`;
}

function ensureDeleteProjectModal() {
  let dlg = document.getElementById("delete-project-modal");
  if (dlg) return dlg;
  dlg = document.createElement("dialog");
  dlg.id = "delete-project-modal";
  dlg.className = "panel modal delete-project-modal";
  dlg.innerHTML = `
    <div class="sec-head" style="margin-bottom:8px;">
      <span id="delete-project-title">Delete Project</span>
      <button id="cancel-delete-project-x" class="btn small" type="button">Cancel</button>
    </div>
    <p id="delete-project-note" class="muted delete-project-note"></p>
    <label class="delete-opt-row">
      <input id="delete-project-files-cb" type="checkbox" />
      <span id="delete-project-files-label">Also remove project code files on disk (calculating...) — telemetry &amp; checkpoints are kept</span>
    </label>
    <div class="modal-actions">
      <button id="cancel-delete-project-btn" class="btn small" type="button">Cancel</button>
      <button id="confirm-delete-project-btn" class="btn small btn-danger" type="button">Delete Project</button>
    </div>
  `;
  document.body.appendChild(dlg);
  wireBackdropClose(dlg);
  return dlg;
}

export function openDeleteProjectModal(slug, { onDeleted }) {
  const dlg = ensureDeleteProjectModal();
  const titleEl = dlg.querySelector("#delete-project-title");
  const noteEl = dlg.querySelector("#delete-project-note");
  const cb = dlg.querySelector("#delete-project-files-cb");
  const labelEl = dlg.querySelector("#delete-project-files-label");
  const cancelBtn = dlg.querySelector("#cancel-delete-project-btn");
  const cancelX = dlg.querySelector("#cancel-delete-project-x");
  const confirmBtn = dlg.querySelector("#confirm-delete-project-btn");

  const seq = ++reqSeq;
  titleEl.textContent = `Delete Project: ${slug}`;
  noteEl.textContent = `Archive "${slug}" notebook & chats for 30 days. Work Orders, build telemetry, and Saved Checkpoints remain intact.`;
  cb.checked = false;
  labelEl.textContent = "Also remove project code files on disk (calculating...) — telemetry & checkpoints are kept";
  confirmBtn.disabled = false;

  const close = () => dlg.close();
  cancelBtn.onclick = close;
  cancelX.onclick = close;

  confirmBtn.onclick = async () => {
    confirmBtn.disabled = true;
    try {
      const { ok, data } = await postScroll("/api/scroll/delete", {
        kind: "project",
        notebook: slug,
        remove_files: Boolean(cb.checked),
      });
      if (!ok) {
        alert(data?.error || "Delete project failed");
        return;
      }
      dlg.close();
      await onDeleted(slug, data);
    } finally {
      confirmBtn.disabled = false;
    }
  };

  dlg.showModal();
  fetch(`/api/scroll/project-size?slug=${encodeURIComponent(slug)}`)
    .then((r) => (r.ok ? r.json() : null))
    .then((data) => {
      if (seq !== reqSeq) return;
      const sizeText = data ? formatDiskSize(data.bytes) : "0 B";
      labelEl.textContent = `Also remove project code files on disk (${sizeText}) — telemetry & checkpoints are kept`;
    })
    .catch(() => {
      if (seq !== reqSeq) return;
      labelEl.textContent = "Also remove project code files on disk (unknown size) — telemetry & checkpoints are kept";
    });
}
