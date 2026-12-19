/** Scroll 3-section collapsible sidebar: Chats, Notebooks, and Projects. */

import { openDeleteProjectModal } from "./delete-modal.js";
import { updateContextBadge } from "./hud.js";
import { openMoveModal, openNbModal, wireMoveModal, wireNbModal } from "./modals.js";
import {
  ensureBucketExpanded,
  makeDraftChatRow,
  shouldShowDraft,
  wireSidebarToggles,
} from "./sidebar-sections.js";
import { CHATS_BUCKET, newChatId, postScroll, scrollState } from "./state.js";
import { projectColor } from "../shared/project-colors.js";

export { ensureBucketExpanded, openNbModal, wireMoveModal, wireNbModal, wireSidebarToggles };

function makeRowBtn(text, title, onclick) {
  const btn = document.createElement("button");
  btn.className = "row-act";
  btn.type = "button";
  btn.textContent = text;
  btn.title = title;
  btn.onclick = onclick;
  return btn;
}

function makeChatRow(bucket, c, cbs) {
  const row = document.createElement("div");
  const isActive = bucket === scrollState.activeBucket && c.id === scrollState.activeChatId;
  row.className = "list-row" + (isActive ? " active" : "");
  const title = document.createElement("span");
  title.className = "list-title";
  title.textContent = c.title || c.id;
  row.appendChild(title);
  row.onclick = () => cbs.onSelectChat(bucket, c.id);

  row.appendChild(makeRowBtn("✎", "Rename chat", async (e) => {
    e.stopPropagation();
    const next = prompt("Rename chat:", c.title || c.id);
    if (!next || !next.trim()) return;
    const { ok } = await postScroll("/api/scroll/rename", {
      kind: "chat", notebook: bucket, chat_id: c.id, title: next.trim(),
    });
    if (!ok) return alert("Rename failed");
    if (bucket === scrollState.activeBucket && c.id === scrollState.activeChatId) {
      scrollState.activeChatTitle = next.trim();
      updateContextBadge();
    }
    cbs.onRefresh(false);
  }));

  row.appendChild(makeRowBtn("↪", "Move chat", (e) => {
    e.stopPropagation();
    openMoveModal({ fromBucket: bucket, chatId: c.id, chatTitle: c.title || c.id });
  }));

  row.appendChild(makeRowBtn("×", "Delete chat (archived 30 days)", async (e) => {
    e.stopPropagation();
    const label = c.title || c.id;
    if (!confirm(`Are you sure you want to delete "${label}"?\n(It will be archived for 30 days before permanent removal.)`)) return;
    await postScroll("/api/scroll/delete", { kind: "chat", notebook: bucket, chat_id: c.id });
    if (bucket === scrollState.activeBucket && c.id === scrollState.activeChatId) {
      scrollState.activeChatId = newChatId();
      scrollState.activeChatTitle = "";
      scrollState.draftChat = null;
      scrollState.currentMessages = [];
      scrollState.lastRetrieval = [];
      updateContextBadge();
      cbs.onRenderFeed();
    }
    cbs.onRefresh(false);
  }));
  return row;
}

function finishDeletedBucket(slug, cbs) {
  if (scrollState.activeBucket === slug) {
    scrollState.activeBucket = CHATS_BUCKET;
    scrollState.activeChatId = newChatId();
    scrollState.activeChatTitle = "";
    scrollState.draftChat = null;
    scrollState.currentMessages = [];
    scrollState.lastRetrieval = [];
    updateContextBadge();
    cbs.onRenderFeed();
  }
  if (scrollState.expandedNb === slug) scrollState.expandedNb = null;
  cbs.onRefresh(false);
}

function makeBucketRow(nb, cbs) {
  const isProj = nb.kind === "project";
  const label = isProj ? "project" : "notebook";
  const row = document.createElement("div");
  row.className = "list-row" + (scrollState.activeBucket === nb.slug ? " active" : "");
  const title = document.createElement("span");
  title.className = "list-title";
  const expanded = scrollState.expandedNb === nb.slug;
  if (isProj) {
    const pColor = projectColor(nb.slug);
    row.dataset.projectSlug = nb.slug;
    const dot = document.createElement("span");
    dot.className = "proj-dot";
    dot.style.background = pColor.accent;
    title.append(document.createTextNode(expanded ? "▾" : "▸"), dot, document.createTextNode(nb.slug));
  } else {
    title.textContent = `${expanded ? "▾" : "▸"} ${nb.slug}`;
  }
  row.appendChild(title);

  row.appendChild(makeRowBtn("+", `New chat in ${nb.slug}`, (e) => {
    e.stopPropagation();
    scrollState.expandedNb = nb.slug;
    cbs.onResetChat(nb.slug);
  }));
  row.appendChild(makeRowBtn("✎", `Rename ${nb.slug}`, async (e) => {
    e.stopPropagation();
    const next = prompt(`Rename ${label}:`, nb.slug);
    if (!next || !next.trim()) return;
    const { ok, data } = await postScroll("/api/scroll/rename", {
      kind: label, notebook: nb.slug, title: next.trim(),
    });
    if (!ok) return alert(data.error || "Rename failed");
    const newSlug = data.slug || data.new_slug || nb.slug;
    if (scrollState.activeBucket === nb.slug) scrollState.activeBucket = newSlug;
    if (scrollState.expandedNb === nb.slug) scrollState.expandedNb = newSlug;
    cbs.onRefresh(false);
  }));
  row.appendChild(makeRowBtn("⚙", `Preferences & Sources for ${nb.slug}`, (e) => {
    e.stopPropagation();
    openNbModal(nb);
  }));
  row.appendChild(makeRowBtn("×", `Delete ${label} ${nb.slug} (archived 30 days)`, async (e) => {
    e.stopPropagation();
    if (isProj) {
      openDeleteProjectModal(nb.slug, { onDeleted: () => finishDeletedBucket(nb.slug, cbs) });
      return;
    }
    if (!confirm(`Are you sure you want to delete "${nb.slug}"?\n(It will be archived for 30 days.)`)) return;
    await postScroll("/api/scroll/delete", { kind: label, notebook: nb.slug });
    finishDeletedBucket(nb.slug, cbs);
  }));

  row.onclick = () => {
    scrollState.expandedNb = expanded ? null : nb.slug;
    renderSidebar(cbs);
  };
  return row;
}

function renderBucketSection(containerEl, buckets, emptyText, cbs) {
  if (!containerEl) return;
  containerEl.innerHTML = "";
  for (const nb of buckets) {
    containerEl.appendChild(makeBucketRow(nb, cbs));
    if (scrollState.expandedNb === nb.slug) {
      const sub = document.createElement("div");
      sub.className = "nb-children";
      if (shouldShowDraft(nb.slug, nb.chats)) sub.appendChild(makeDraftChatRow());
      (nb.chats || []).forEach((c) => sub.appendChild(makeChatRow(nb.slug, c, cbs)));
      if (!sub.children.length) {
        const emptyKind = nb.kind === "project" ? "Empty project" : "Empty notebook";
        sub.innerHTML = `<div class="muted" style="padding:2px 8px;">${emptyKind}</div>`;
      }
      containerEl.appendChild(sub);
    }
  }
  if (!containerEl.children.length) {
    containerEl.innerHTML = `<div class="muted" style="padding:4px 8px;">${emptyText}</div>`;
  }
}

export function renderSidebar(cbs) {
  const chatsEl = document.getElementById("chats-list");
  chatsEl.innerHTML = "";
  const persistedChats = scrollState.workspace.chats || [];
  if (shouldShowDraft(CHATS_BUCKET, persistedChats)) chatsEl.appendChild(makeDraftChatRow());
  persistedChats.forEach((c) => chatsEl.appendChild(makeChatRow(CHATS_BUCKET, c, cbs)));
  if (!chatsEl.children.length) chatsEl.innerHTML = '<div class="muted" style="padding:4px 8px;">No chats yet</div>';

  const allBuckets = scrollState.workspace.notebooks || [];
  const notebooks = allBuckets.filter((b) => b.kind !== "project");
  const projects = allBuckets.filter((b) => b.kind === "project");
  renderBucketSection(document.getElementById("nb-list"), notebooks, "No notebooks yet", cbs);
  renderBucketSection(document.getElementById("projects-list"), projects, "No projects yet", cbs);
}
