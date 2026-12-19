/** Project-scoped File Tree, count pill, file/folder @ mentions, diff hooks, and reset controls. */

import {
  consumePendingAttachments, insertMentionInComposer, queueAttachment,
  renderAttachmentsBar, wireLocalAttachments,
} from "./attachments.js";
import { openProjectFilePreview, wirePreviewModal } from "./preview.js";
import { isProjectBucket, postScroll, scrollState } from "./state.js";

export { consumePendingAttachments, insertMentionInComposer, queueAttachment, renderAttachmentsBar };

const COLLAPSED_BY_DEFAULT_DIRS = new Set([
  "tests", "test", "__tests__", "assets", "dist", "dist-ui",
  "build", "out", "coverage", "docs", "vendor", "node_modules", "__pycache__",
]);
const MAX_AUTO_EXPAND_DIRS = 5;

let resetToastTimer = null;
let treeLoadSeq = 0;

function showResetToast(message, isError = false) {
  const toast = document.getElementById("file-reset-toast");
  if (!toast) return;
  toast.textContent = message;
  toast.classList.toggle("error", isError);
  toast.classList.remove("hidden");
  clearTimeout(resetToastTimer);
  resetToastTimer = setTimeout(() => toast.classList.add("hidden"), 4200);
}

export function syncScrollPreviewLink() {
  const link = document.getElementById("scroll-preview-link");
  if (!link) return;
  if (!isProjectBucket(scrollState.activeBucket)) {
    link.classList.add("hidden");
    return;
  }
  link.href = `/preview?project=${encodeURIComponent(scrollState.activeBucket)}`;
}

function updateFileCountPill(count) {
  const pill = document.getElementById("file-count-pill");
  if (!pill) return;
  const valid = typeof count === "number";
  pill.textContent = valid ? (count === 1 ? "(1 file)" : `(${count} files)`) : "";
  pill.classList.toggle("hidden", !valid);
}

function makeMentionBtn(mentionPath) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "tree-mention-btn";
  btn.textContent = "@";
  btn.title = `Mention @${mentionPath} in chat`;
  btn.setAttribute("aria-label", btn.title);
  btn.onclick = (e) => { e.stopPropagation(); insertMentionInComposer(mentionPath); };
  return btn;
}

function makeBadgeElement(item) {
  if (!item.badge) return null;
  const isMod = item.badge === "M";
  const el = document.createElement(isMod ? "button" : "span");
  if (isMod) el.type = "button";
  el.className = `tree-badge badge-${item.badge}`;
  el.textContent = item.badge;
  el.title = isMod ? `View diff for ${item.path}` : (item.badge === "A" ? "Added" : item.badge);
  if (isMod) {
    el.setAttribute("aria-label", el.title);
    el.onclick = (e) => { e.stopPropagation(); openProjectFilePreview(item.path, "diff"); };
  }
  return el;
}

function makeDirCountEl(count) {
  if (typeof count !== "number") return null;
  const el = document.createElement("span");
  el.className = "tree-dir-count";
  el.textContent = String(count);
  el.title = count === 1 ? "1 file" : `${count} files`;
  return el;
}

function appendDirRow(container, item, depth, autoExpand) {
  const row = document.createElement("div");
  row.className = "tree-row tree-dir-row";
  row.dataset.path = item.path;
  row.setAttribute("aria-expanded", "false");
  const nameEl = Object.assign(document.createElement("span"), { className: "tree-name", textContent: `▸ ${item.name}` });
  const end = Object.assign(document.createElement("span"), { className: "tree-row-end" });
  end.appendChild(makeMentionBtn(`${item.path}/`));
  const countEl = makeDirCountEl(item.file_count);
  if (countEl) end.appendChild(countEl);
  row.append(nameEl, end);
  const sub = Object.assign(document.createElement("div"), { className: "tree-children hidden" });
  let loaded = false;
  const setExpanded = async (open) => {
    sub.classList.toggle("hidden", !open);
    row.setAttribute("aria-expanded", String(open));
    nameEl.textContent = `${open ? "▾ " : "▸ "}${item.name}`;
    if (countEl) countEl.classList.toggle("hidden", open);
    if (!open || loaded) return;
    loaded = true;
    const url = `/api/scroll/tree?project=${encodeURIComponent(scrollState.activeBucket)}&path=${encodeURIComponent(item.path)}`;
    const r = await fetch(url);
    if (r.ok) renderProjectEntries(sub, (await r.json()).entries || [], depth + 1);
  };
  row.onclick = () => setExpanded(sub.classList.contains("hidden"));
  container.append(row, sub);
  if (autoExpand) setExpanded(true);
}

function appendFileRow(container, item) {
  const row = Object.assign(document.createElement("div"), { className: "tree-row tree-file-row" });
  row.dataset.path = item.path;
  const nameEl = Object.assign(document.createElement("span"), { className: "tree-name", textContent: item.name });
  const end = Object.assign(document.createElement("span"), { className: "tree-row-end" });
  end.appendChild(makeMentionBtn(item.path));
  const badge = makeBadgeElement(item);
  if (badge) end.appendChild(badge);
  row.onclick = () => openProjectFilePreview(item.path, "file");
  row.append(nameEl, end);
  container.appendChild(row);
}

function renderProjectEntries(container, entries, depth = 0) {
  if (!entries.length) {
    container.innerHTML = '<div class="muted" style="padding:4px 8px;">No files yet</div>';
    return;
  }
  let autoExpanded = 0;
  for (const item of entries) {
    if (item.is_dir) {
      const secondary = COLLAPSED_BY_DEFAULT_DIRS.has(String(item.name || "").toLowerCase());
      const expand = depth === 0 && !secondary && autoExpanded < MAX_AUTO_EXPAND_DIRS;
      if (expand) autoExpanded += 1;
      appendDirRow(container, item, depth, expand);
    } else {
      appendFileRow(container, item);
    }
  }
}

export async function refreshProjectTree() {
  const sectionEl = document.getElementById("files-section");
  const treeEl = document.getElementById("file-tree");
  const prevLink = document.getElementById("scroll-preview-link");
  const resetBtn = document.getElementById("project-reset-btn");
  if (!treeEl) return;
  const seq = ++treeLoadSeq;
  const isProj = isProjectBucket(scrollState.activeBucket);
  if (sectionEl) sectionEl.classList.toggle("hidden", !isProj);
  if (resetBtn) { resetBtn.classList.toggle("hidden", !isProj); resetBtn.disabled = !isProj; }
  if (!isProj) {
    updateFileCountPill(null);
    treeEl.innerHTML = "";
    prevLink?.classList.add("hidden");
    return;
  }
  const res = await fetch(`/api/scroll/tree?project=${encodeURIComponent(scrollState.activeBucket)}`);
  if (!res.ok || seq !== treeLoadSeq) return;
  const data = await res.json();
  if (seq !== treeLoadSeq) return;
  const fallback = (data.entries || []).filter((e) => !e.is_dir).length;
  updateFileCountPill(typeof data.file_count === "number" ? data.file_count : fallback);
  if (prevLink) {
    const canPreview = Boolean(data.preview_adapter || data.preview_entry);
    prevLink.classList.toggle("hidden", !canPreview);
    if (canPreview) prevLink.href = `/preview?project=${encodeURIComponent(scrollState.activeBucket)}`;
  }
  treeEl.innerHTML = "";
  renderProjectEntries(treeEl, data.entries || [], 0);
}

async function handleProjectReset() {
  if (!isProjectBucket(scrollState.activeBucket)) return;
  const project = scrollState.activeBucket;
  if (!confirm(`Reset uncommitted changes in ${project}?`)) return;
  const resetBtn = document.getElementById("project-reset-btn");
  if (resetBtn) resetBtn.disabled = true;
  try {
    const { ok, data } = await postScroll("/api/project/reset", { project });
    if (!ok) { showResetToast(data.error || "Reset failed", true); return; }
    await refreshProjectTree();
    const nReset = (data.reset_files || []).length;
    const nRemoved = (data.removed_files || []).length;
    const msg = nReset + nRemoved === 0 ? "Working tree already clean" : `Reset ${nReset} file(s), removed ${nRemoved} untracked`;
    showResetToast(msg, false);
  } finally {
    if (resetBtn) resetBtn.disabled = !isProjectBucket(scrollState.activeBucket);
  }
}

export function wireFileControls() {
  wirePreviewModal();
  const resetBtn = document.getElementById("project-reset-btn");
  if (resetBtn) resetBtn.onclick = handleProjectReset;
  wireLocalAttachments();
}
