/** Shared Scroll workspace state, bucket-kind helpers, token budget UI, and fetch helpers. */

import { formatLimit, formatTokCount, loadContextBudget } from "./modifiers.js";

export const CHATS_BUCKET = "_chats";
const SPECS_BUCKET = "_specs";

export function newChatId() {
  return `chat-${Date.now().toString(36)}`;
}

const initialLimit = loadContextBudget();

export const scrollState = {
  workspace: { chats: [], specs: [], notebooks: [], projects: [] },
  activeBucket: CHATS_BUCKET,
  activeChatId: newChatId(),
  activeChatTitle: "",
  draftChat: null,
  blueprintDirty: false,
  expandedNb: null,
  modalNbSlug: null,
  collapsedSections: { chats: false, notebooks: false, projects: false },
  currentMessages: [],
  lastRetrieval: [],
  contextBudget: initialLimit,
  lastBudget: { instructions: 0, sources: 0, grounding: 0, history: 0, total: 0, limit: initialLimit },
};

function findWorkspaceBucket(slug) {
  if (!slug || slug === CHATS_BUCKET || slug === SPECS_BUCKET) return null;
  const all = scrollState.workspace.notebooks || [];
  return all.find((n) => n.slug === slug) || null;
}

export function findChatSummary(bucket, chatId) {
  if (!chatId) return null;
  if (bucket === CHATS_BUCKET) {
    return (scrollState.workspace.chats || []).find((c) => c.id === chatId) || null;
  }
  const nb = findWorkspaceBucket(bucket);
  return (nb?.chats || []).find((c) => c.id === chatId) || null;
}

export function getBucketKind(bucket) {
  if (!bucket || bucket === CHATS_BUCKET) return "chat";
  if (bucket === SPECS_BUCKET) return "spec";
  const found = findWorkspaceBucket(bucket);
  if (found && found.kind) return found.kind;
  const projects = scrollState.workspace.projects || [];
  if (projects.some((p) => p.slug === bucket)) return "project";
  return "notebook";
}

export function formatBucketLabel(bucket) {
  if (!bucket || bucket === CHATS_BUCKET) return "Chats";
  return getBucketKind(bucket) === "project" ? `Project: ${bucket}` : `Notebook: ${bucket}`;
}

export function isProjectBucket(bucket) {
  return getBucketKind(bucket) === "project";
}

export function wireBackdropClose(dlg) {
  if (!dlg) return;
  dlg.addEventListener("click", (e) => {
    if (e.target !== dlg) return;
    const r = dlg.getBoundingClientRect();
    const out = e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    if (out || (!e.clientX && !e.clientY)) dlg.close();
  });
}

export async function postScroll(url, body = {}) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  return { ok: res.ok, data };
}

export function updateSessionStats(budget) {
  if (budget) {
    document.getElementById("st-inst").textContent = budget.instructions ?? 0;
    document.getElementById("st-src").textContent = budget.sources ?? 0;
    document.getElementById("st-ground").textContent = budget.grounding ?? 0;
    document.getElementById("st-hist").textContent = budget.history ?? 0;
  }
  const replies = scrollState.currentMessages.filter((m) => m.role === "assistant" && m.trace);
  const n = replies.length;
  const avgLat = n ? (replies.reduce((a, m) => a + (m.trace.latency_s || 0), 0) / n).toFixed(2) : 0;
  const avgTps = n ? (replies.reduce((a, m) => a + (m.trace.tps || 0), 0) / n).toFixed(1) : 0;
  const totTok = replies.reduce((a, m) => a + (m.trace.prompt_tokens || 0) + (m.trace.completion_tokens || 0), 0);
  const totHits = replies.reduce((a, m) => a + (m.trace.hits || 0), 0);
  document.getElementById("st-turns").textContent = n;
  document.getElementById("st-lat").textContent = `${avgLat}s`;
  document.getElementById("st-tps").textContent = `${avgTps} t/s`;
  document.getElementById("st-tok").textContent = totTok;
  document.getElementById("st-hits").textContent = totHits;
}

export function updateBudget(budget) {
  if (!budget) return;
  const limit = Number(budget.limit) || scrollState.contextBudget || 65536;
  const total = Number(budget.total) || 0;
  scrollState.lastBudget = { ...budget, limit, total };
  const pct = Math.min(100, Math.round((total / limit) * 100));
  document.getElementById("budget-label").textContent = `${formatTokCount(total)} / ${formatLimit(limit)} tok`;
  document.getElementById("budget-fill").style.width = `${pct}%`;
  updateSessionStats(scrollState.lastBudget);
}
