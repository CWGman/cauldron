/** File Preview & Unified Diff modal with Diff | Full File toggle for Scroll. */

import { scrollState, wireBackdropClose } from "./state.js";

let previewState = null;

function classifyDiffLine(line) {
  if (line.startsWith("@@")) return "diff-line diff-hunk";
  if (
    line.startsWith("+++")
    || line.startsWith("---")
    || line.startsWith("diff --git ")
    || line.startsWith("index ")
  ) {
    return "diff-line diff-meta";
  }
  if (line.startsWith("+")) return "diff-line diff-add";
  if (line.startsWith("-")) return "diff-line diff-del";
  return "diff-line diff-ctx";
}

function renderDiffBody(bodyEl, diffText) {
  bodyEl.textContent = "";
  bodyEl.classList.add("diff-view");
  if (!diffText || !diffText.trim()) {
    const empty = document.createElement("div");
    empty.className = "muted diff-line";
    empty.textContent = "No uncommitted or recent diff for this file.";
    bodyEl.appendChild(empty);
    return;
  }
  const frag = document.createDocumentFragment();
  for (const line of diffText.split("\n")) {
    const row = document.createElement("div");
    row.className = classifyDiffLine(line);
    row.textContent = line || " ";
    frag.appendChild(row);
  }
  bodyEl.appendChild(frag);
}

function renderFullBody(bodyEl, content) {
  bodyEl.classList.remove("diff-view");
  bodyEl.textContent = content || "";
}

function syncModeTabs(mode) {
  const diffBtn = document.getElementById("preview-mode-diff");
  const fullBtn = document.getElementById("preview-mode-full");
  if (diffBtn) {
    diffBtn.classList.toggle("active", mode === "diff");
    diffBtn.setAttribute("aria-pressed", String(mode === "diff"));
  }
  if (fullBtn) {
    fullBtn.classList.toggle("active", mode !== "diff");
    fullBtn.setAttribute("aria-pressed", String(mode !== "diff"));
  }
}

async function ensureModeLoaded(state, mode) {
  const qs = `project=${encodeURIComponent(state.bucket)}&path=${encodeURIComponent(state.path)}`;
  if (mode === "diff" && !state.diffLoaded) {
    const r = await fetch(`/api/scroll/diff?${qs}`);
    state.diffText = r.ok ? ((await r.json()).diff || "") : "";
    state.diffLoaded = true;
    return r.ok;
  }
  if (mode === "file" && !state.fileLoaded) {
    const r = await fetch(`/api/scroll/file?${qs}`);
    state.fileContent = r.ok ? ((await r.json()).content || "") : "";
    state.fileLoaded = true;
    return r.ok;
  }
  return true;
}

async function setPreviewMode(mode) {
  const state = previewState;
  if (!state) return false;
  state.mode = mode;
  syncModeTabs(mode);
  const ok = await ensureModeLoaded(state, mode);
  if (previewState !== state) return false;
  const bodyEl = document.getElementById("preview-body");
  if (!bodyEl) return ok;
  if (mode === "diff") renderDiffBody(bodyEl, state.diffText);
  else renderFullBody(bodyEl, state.fileContent);
  return ok;
}

export async function openProjectFilePreview(itemPath, initialMode = "file") {
  const bucket = scrollState.activeBucket;
  previewState = {
    bucket,
    path: itemPath,
    mode: initialMode,
    fileLoaded: false,
    fileContent: "",
    diffLoaded: false,
    diffText: "",
  };
  const ok = await setPreviewMode(initialMode);
  if (!ok) return;
  const titleEl = document.getElementById("preview-title");
  if (titleEl) titleEl.textContent = `${bucket}:${itemPath}`;
  const dlg = document.getElementById("file-preview-dialog");
  if (dlg && !dlg.open) dlg.showModal();
}

export function wirePreviewModal() {
  const previewDlg = document.getElementById("file-preview-dialog");
  const closeBtn = document.getElementById("close-preview-btn");
  if (closeBtn) closeBtn.onclick = () => previewDlg?.close();
  wireBackdropClose(previewDlg);
  const diffBtn = document.getElementById("preview-mode-diff");
  const fullBtn = document.getElementById("preview-mode-full");
  if (diffBtn) diffBtn.onclick = () => setPreviewMode("diff");
  if (fullBtn) fullBtn.onclick = () => setPreviewMode("file");
  const attachBtn = document.getElementById("preview-attach-btn");
  if (!attachBtn) return;
  attachBtn.onclick = () => {
    if (!previewState) return;
    const isDiff = previewState.mode === "diff";
    const text = (isDiff ? previewState.diffText : previewState.fileContent).slice(0, 4000);
    const label = isDiff ? `Diff: ${previewState.path}` : `File: ${previewState.path}`;
    const inp = document.getElementById("prompt-input");
    if (inp) {
      const fence = isDiff ? "diff" : "";
      inp.value = `${inp.value}\n\n[${label}]\n\`\`\`${fence}\n${text}\n\`\`\`\n`.trim();
      inp.focus();
    }
    previewDlg?.close();
  };
}
