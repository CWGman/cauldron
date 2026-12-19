/** Scroll HUD synchronization: context pill, models dropdown, capabilities, theme, and handoff. */

import {
  CHATS_BUCKET,
  findChatSummary,
  formatBucketLabel,
  newChatId,
  scrollState,
} from "./state.js";
import { applyVoiceCapabilities } from "./voice.js";

const MAX_TITLE_CHARS = 34;

function abridgeTitle(title, maxLen = MAX_TITLE_CHARS) {
  const clean = String(title || "").trim() || "New chat";
  if (clean.length <= maxLen) return clean;
  return `${clean.slice(0, maxLen - 1).trimEnd()}…`;
}

export function updateContextBadge() {
  const badge = document.getElementById("context-badge");
  if (!badge) return;
  const bucketLabel = formatBucketLabel(scrollState.activeBucket);
  const stored = findChatSummary(scrollState.activeBucket, scrollState.activeChatId);
  const rawTitle = String(scrollState.activeChatTitle || stored?.title || "").trim();
  const fullTitle = rawTitle && rawTitle.toLowerCase() !== "new chat" ? rawTitle : "New chat";
  badge.textContent = `${bucketLabel} · ${abridgeTitle(fullTitle, MAX_TITLE_CHARS)}`;
  badge.title = `${bucketLabel} · ${fullTitle}`;
}

export function applyTheme(t) {
  if (t === "light" || t === "dark") document.documentElement.dataset.theme = t;
}

function escAttr(s) {
  return String(s).replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");
}

export async function syncScrollModels(preferred = "") {
  const sel = document.getElementById("model-select");
  if (!sel) return;
  try {
    const res = await fetch("/api/models");
    if (!res.ok) return;
    const data = await res.json();
    const entries = Array.isArray(data.model_entries) && data.model_entries.length
      ? data.model_entries
      : (Array.isArray(data.models) ? data.models.map((m) => ({ id: m, label: m })) : []);
    if (!entries.length) return;
    sel.innerHTML = entries
      .map((e) => `<option value="${escAttr(e.id)}">${escAttr(e.label || e.id)}</option>`)
      .join("");
    sel.value = preferred || data.scroll || data.local_model || entries[0].id;
  } catch { /* fallback to static options */ }
}

export async function syncScrollCapabilities() {
  try {
    const res = await fetch("/api/state");
    if (!res.ok) return;
    const caps = (await res.json()).capabilities || {};
    const applyCap = (id, enabled, tip) => {
      const el = document.getElementById(id);
      if (!el) return;
      el.disabled = !enabled;
      if (!enabled) el.checked = false;
      if (el.parentElement) el.parentElement.title = enabled ? "" : tip;
    };
    applyCap("web-toggle", caps.searxng !== false, "Set SEARXNG_URL in .env to enable Web search");
    applyCap("rag-toggle", caps.rag !== false, caps.rag_reason || "Configure local pgvector RAG to enable");
    applyVoiceCapabilities(caps);
  } catch { /* ignore transient state miss */ }
}

function startHandoffChat(project, promptText, onReady) {
  const hasNb = (scrollState.workspace.notebooks || []).some((n) => n.slug === project);
  scrollState.activeBucket = hasNb ? project : CHATS_BUCKET;
  if (hasNb) scrollState.expandedNb = project;
  scrollState.activeChatId = newChatId();
  scrollState.activeChatTitle = "";
  scrollState.draftChat = { bucket: scrollState.activeBucket, id: scrollState.activeChatId };
  scrollState.currentMessages = [];
  scrollState.lastRetrieval = [];
  onReady();
  const inp = document.getElementById("prompt-input");
  if (inp) {
    inp.value = promptText;
    inp.style.height = "auto";
    inp.style.height = `${Math.min(220, Math.max(68, inp.scrollHeight))}px`;
    inp.focus();
  }
}

export function consumePreviewHandoff({ onReady }) {
  const raw = localStorage.getItem("cauldron_preview_handoff");
  if (!raw) return false;
  localStorage.removeItem("cauldron_preview_handoff");
  try {
    const h = JSON.parse(raw);
    const elLine = h.element
      ? `Element: ${h.element.selector}${h.element.text ? ` ("${h.element.text}")` : ""}\n`
      : "";
    startHandoffChat(h.project, `[Live Preview: ${h.entry || "index.html"}]\n${elLine}Feedback: ${h.comment}`, onReady);
    return true;
  } catch { /* ignore malformed handoff */ }
  return false;
}

export function consumeTroubleshootHandoff({ onReady }) {
  const raw = localStorage.getItem("cauldron_troubleshoot_handoff");
  if (!raw) return false;
  localStorage.removeItem("cauldron_troubleshoot_handoff");
  try {
    const h = JSON.parse(raw);
    if (!h?.prompt) return false;
    startHandoffChat(h.project, String(h.prompt), onReady);
    return true;
  } catch { /* ignore malformed handoff */ }
  return false;
}
