/** Scroll chat feed rendering, composer send flow, and skills menu. */

import { applyBlueprintState, buildReplyToCauldron } from "./blueprint.js";
import { consumePendingAttachments } from "./files.js";
import { renderHandoffCard } from "./handoff.js";
import { updateContextBadge } from "./hud.js";
import { esc, renderMarkdownLite, wireCodeCopy } from "./markdown.js";
import { consumePendingMedia, peekPendingMediaCount, restorePendingMedia } from "./media.js";
import { readModifierInputs } from "./modifiers.js";
import { appendAssistantFooter } from "./stamp.js";
import { isProjectBucket, postScroll, scrollState, updateBudget, updateSessionStats } from "./state.js";
import { buildWelcomeMarkup } from "./welcome.js";

let composerAfterSend = () => {};

function autoSizeInput(el) {
  el.style.height = "auto";
  el.style.height = `${Math.min(220, Math.max(68, el.scrollHeight))}px`;
}

export async function sendPromptText(text) {
  const input = document.getElementById("prompt-input");
  if (!input || !String(text || "").trim()) return;
  input.value = String(text).trim();
  autoSizeInput(input);
  await sendMessage({ onAfterSend: composerAfterSend });
}

function buildThinkingBlock(reasoning) {
  const text = String(reasoning || "").trim();
  if (!text) return null;
  const det = document.createElement("details");
  det.className = "thinking-block";
  det.innerHTML = "<summary>Thought process</summary>";
  const pre = document.createElement("pre");
  pre.textContent = text;
  det.appendChild(pre);
  return det;
}

export function renderFeed() {
  const feed = document.getElementById("chat-feed");
  if (!scrollState.currentMessages.length) {
    feed.innerHTML = buildWelcomeMarkup(scrollState.activeBucket);
    updateSessionStats(null);
    return;
  }
  feed.innerHTML = "";
  const handoffHandlers = { onSendPrompt: sendPromptText };
  const onBuildReply = isProjectBucket(scrollState.activeBucket) ? buildReplyToCauldron : null;
  scrollState.currentMessages.forEach((m, idx) => {
    if (m.handoff) {
      feed.appendChild(renderHandoffCard(m, handoffHandlers));
      return;
    }
    const box = document.createElement("div");
    box.className = `msg ${m.role}`;
    const thinkEl = m.role === "assistant" ? buildThinkingBlock(m.reasoning) : null;
    if (thinkEl) box.appendChild(thinkEl);
    const body = document.createElement("div");
    body.innerHTML = renderMarkdownLite(m.content);
    box.appendChild(body);
    if (m.media_note) {
      const note = document.createElement("div");
      note.className = "media-note-badge";
      note.textContent = `Media: ${m.media_note}`;
      box.appendChild(note);
    }
    if (m.role === "assistant") appendAssistantFooter(box, m, idx, { onBuildReply });
    feed.appendChild(box);
  });
  feed.scrollTop = feed.scrollHeight;
  updateSessionStats(null);
}

export async function loadChat(bucket, chatId) {
  const url = `/api/scroll/chat?notebook=${encodeURIComponent(bucket)}&id=${encodeURIComponent(chatId)}&context_budget=${encodeURIComponent(scrollState.contextBudget)}`;
  const res = await fetch(url);
  if (!res.ok) return;
  const data = await res.json();
  scrollState.activeChatId = data.id || chatId;
  scrollState.activeChatTitle = data.title || "";
  scrollState.currentMessages = data.messages || [];
  document.getElementById("stamp-status").textContent = "";
  updateContextBadge();
  renderFeed();
  if (data.budget) updateBudget(data.budget);
}

function appendThinkingBubbles(feed, text, useWeb, useRag) {
  feed.querySelector(".welcome-wrap, .empty-hint")?.remove();
  const tempUser = document.createElement("div");
  tempUser.className = "msg user";
  tempUser.textContent = text;
  const tempThink = document.createElement("div");
  tempThink.className = "msg assistant thinking-msg";
  const stage = useWeb && useRag ? "Searching Web & RAG, then thinking"
    : useWeb ? "Searching Web & thinking"
      : useRag ? "Querying RAG & thinking" : "Prefilling & thinking";
  tempThink.innerHTML = `${esc(stage)}<span class="thinking-dots"></span>`;
  feed.append(tempUser, tempThink);
  feed.scrollTop = feed.scrollHeight;
  return { tempUser, tempThink };
}

async function sendMessage({ onAfterSend }) {
  const input = document.getElementById("prompt-input");
  const baseText = input.value.trim();
  if (!baseText && !peekPendingMediaCount()) return;
  const mediaItems = consumePendingMedia();
  const text = (baseText || "Describe the attached media.") + consumePendingAttachments();
  const useWeb = document.getElementById("web-toggle").checked;
  const useRag = document.getElementById("rag-toggle").checked;
  const btn = document.getElementById("send-btn");
  btn.disabled = true;
  btn.textContent = "...";

  const feed = document.getElementById("chat-feed");
  const { tempUser, tempThink } = appendThinkingBubbles(feed, text, useWeb, useRag);
  const mods = readModifierInputs();
  try {
    const payload = {
      notebook: scrollState.activeBucket, chat_id: scrollState.activeChatId, message: text,
      model: document.getElementById("model-select").value, temperature: mods.temperature,
      thinking_level: mods.thinking_level, max_tokens: mods.max_tokens, top_p: mods.top_p,
      repeat_penalty: mods.repeat_penalty, context_budget: scrollState.contextBudget,
      use_web: useWeb, use_rag: useRag, ...(mediaItems.length ? { media: mediaItems } : {}),
    };
    const { ok, data } = await postScroll("/api/scroll/chat", payload);
    if (!ok) {
      tempUser.remove();
      tempThink.remove();
      restorePendingMedia(mediaItems);
      return alert(data.error || "Request failed — your prompt was preserved.");
    }
    input.value = "";
    localStorage.removeItem("scroll_draft");
    autoSizeInput(input);
    scrollState.lastRetrieval = data.retrieval || [];
    scrollState.currentMessages = data.chat?.messages || [];
    scrollState.draftChat = null;
    if (data.chat?.title) scrollState.activeChatTitle = data.chat.title;
    updateContextBadge();
    updateBudget(data.budget);
    if (data.blueprint) applyBlueprintState(data.blueprint);
    renderFeed();
    onAfterSend(data);
  } catch (err) {
    tempUser.remove();
    tempThink.remove();
    restorePendingMedia(mediaItems);
    alert(`Connection error (${err.message || "timeout"}) — your prompt was preserved.`);
  } finally {
    btn.disabled = false;
    btn.textContent = "Send";
  }
}

export function wireComposer({ onAfterSend }) {
  composerAfterSend = onAfterSend || (() => {});
  const send = () => sendMessage({ onAfterSend: composerAfterSend });
  document.getElementById("send-btn").onclick = send;
  const input = document.getElementById("prompt-input");
  input.onkeydown = (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } };

  const savedDraft = localStorage.getItem("scroll_draft");
  if (savedDraft) { input.value = savedDraft; autoSizeInput(input); }
  input.addEventListener("input", () => { localStorage.setItem("scroll_draft", input.value); autoSizeInput(input); });

  const closeSkills = () => {
    document.getElementById("skills-menu")?.classList.add("hidden");
    const sb = document.getElementById("skills-btn");
    if (sb) sb.textContent = "Skills ▾";
  };
  document.getElementById("skills-btn").onclick = (e) => {
    e.stopPropagation();
    const open = !document.getElementById("skills-menu").classList.toggle("hidden");
    e.target.textContent = open ? "Skills ▴" : "Skills ▾";
  };
  document.addEventListener("click", (e) => {
    const menu = document.getElementById("skills-menu");
    const btn = document.getElementById("skills-btn");
    if (menu && !menu.classList.contains("hidden") && !menu.contains(e.target) && !btn?.contains(e.target)) closeSkills();
  });
  document.querySelectorAll(".skill-item").forEach((item) => {
    item.onclick = () => { input.value = `${item.dataset.skill} ${input.value}`.trim() + " "; closeSkills(); input.focus(); };
  });
  const feed = document.getElementById("chat-feed");
  feed?.addEventListener("click", (e) => {
    const chip = e.target.closest?.(".starter-chip[data-starter-prompt]");
    if (!chip) return;
    input.value = chip.dataset.starterPrompt || "";
    localStorage.setItem("scroll_draft", input.value);
    autoSizeInput(input);
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
  });
  wireCodeCopy(feed);
}
