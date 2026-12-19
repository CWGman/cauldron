/** Sidebar section collapse/expand helpers and transient New chat row rendering. */

import { CHATS_BUCKET, getBucketKind, scrollState } from "./state.js";

const SIDEBAR_SECTIONS = {
  chats: ["sec-toggle-chats", "chats-list", "Chats"],
  notebooks: ["sec-toggle-notebooks", "nb-list", "Notebooks"],
  projects: ["sec-toggle-projects", "projects-list", "Projects"],
};

function setSectionCollapsed(key, collapsed) {
  const meta = SIDEBAR_SECTIONS[key];
  if (!meta) return;
  const [btnId, listId, label] = meta;
  scrollState.collapsedSections[key] = collapsed;
  const btn = document.getElementById(btnId);
  const list = document.getElementById(listId);
  if (list) list.classList.toggle("hidden", collapsed);
  if (btn) {
    btn.setAttribute("aria-expanded", String(!collapsed));
    btn.textContent = `${collapsed ? "▸" : "▾"} ${label}`;
  }
}

export function ensureBucketExpanded(bucket) {
  if (!bucket || bucket === CHATS_BUCKET) {
    setSectionCollapsed("chats", false);
    return;
  }
  setSectionCollapsed(getBucketKind(bucket) === "project" ? "projects" : "notebooks", false);
  scrollState.expandedNb = bucket;
}

export function wireSidebarToggles() {
  for (const [key, [btnId]] of Object.entries(SIDEBAR_SECTIONS)) {
    const btn = document.getElementById(btnId);
    if (!btn) continue;
    btn.onclick = () => setSectionCollapsed(key, !scrollState.collapsedSections[key]);
  }
}

export function shouldShowDraft(bucket, persistedChats) {
  const draft = scrollState.draftChat;
  if (!draft || draft.bucket !== bucket || draft.id !== scrollState.activeChatId) return false;
  return !(persistedChats || []).some((c) => c.id === draft.id);
}

export function makeDraftChatRow() {
  const row = document.createElement("div");
  row.className = "list-row active draft-chat-row";
  row.dataset.draft = "true";
  const title = document.createElement("span");
  title.className = "list-title";
  title.textContent = "New chat";
  row.appendChild(title);
  row.onclick = () => document.getElementById("prompt-input")?.focus();
  return row;
}
