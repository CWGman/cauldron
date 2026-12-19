/** Assistant message footer: telemetry trace, Save Eval, Pin, Inspect Hits, and Copy. */

import { esc } from "./markdown.js";
import { makePinButton, renderTraceBadges } from "./pin.js";
import { postScroll, scrollState } from "./state.js";
import { makeTtsButton } from "./voice.js";
import { formatCostTooltip } from "../shared/cost-tooltip.js";

const stampCallbacks = { onAfterPin: null };

export function wireStampActions({ onAfterPin } = {}) {
  stampCallbacks.onAfterPin = onAfterPin || null;
}

function extractRetrieval(msg, isLatest) {
  const rec = msg.retrieval;
  if (Array.isArray(rec)) return { queries: [], hits: rec };
  if (rec && typeof rec === "object") {
    return {
      queries: Array.isArray(rec.queries) ? rec.queries : [],
      hits: Array.isArray(rec.hits) ? rec.hits : [],
    };
  }
  return { queries: [], hits: isLatest ? (scrollState.lastRetrieval || []) : [] };
}

function buildRetrievalDrawer(hits, ragError = "", queries = []) {
  const drawer = document.createElement("div");
  drawer.className = ragError ? "retrieval-box" : "retrieval-box hidden";
  const queryHtml = queries.length
    ? `<div class="hit-item hit-queries"><strong>[Search Queries]</strong> <span>${queries.map(esc).join(" · ")}</span></div>`
    : "";
  const errHtml = ragError
    ? `<div class="hit-item rag-error"><strong>[RAG Error]</strong><div>${esc(ragError)}</div></div>`
    : "";
  const hitsHtml = hits.map((h) => {
    const label = esc(h.title || h.source || "Source");
    const head = h.url
      ? `<a href="${esc(h.url)}" target="_blank" rel="noopener noreferrer">[${esc(h.kind)}] ${label} ↗</a>`
      : `<strong>[${esc(h.kind)}] ${label}</strong>`;
    return `<div class="hit-item">${head}<div>${esc(h.snippet || h.content || "")}</div></div>`;
  }).join("");
  drawer.innerHTML = queryHtml + errHtml + hitsHtml;
  return drawer;
}

function makeEvalButton(m, idx, trace) {
  const evalBtn = document.createElement("button");
  evalBtn.className = "link-btn";
  evalBtn.type = "button";
  evalBtn.textContent = "Save Eval";
  evalBtn.onclick = async () => {
    const prevUser = scrollState.currentMessages[idx - 1]?.content || "";
    await postScroll("/api/scroll/eval", {
      notebook: scrollState.activeBucket,
      case: { prompt: prevUser, response: m.content, trace },
    });
    evalBtn.textContent = "Saved ✓";
  };
  return evalBtn;
}

function makeCopyButton(content) {
  const copyBtn = document.createElement("button");
  copyBtn.className = "link-btn";
  copyBtn.type = "button";
  copyBtn.style.marginLeft = "auto";
  copyBtn.style.order = "99";
  copyBtn.title = "Copy full reply";
  copyBtn.textContent = "⧉ Copy";
  copyBtn.onclick = async () => {
    try {
      await navigator.clipboard.writeText(content || "");
      copyBtn.textContent = "Copied ✓";
      setTimeout(() => { copyBtn.textContent = "⧉ Copy"; }, 1400);
    } catch {
      copyBtn.textContent = "Failed";
    }
  };
  return copyBtn;
}

function makeBuildReplyControls(content, onBuildReply) {
  const wrap = document.createElement("span");
  wrap.className = "reply-build-actions";

  const buildBtn = document.createElement("button");
  buildBtn.className = "btn small primary reply-build-btn";
  buildBtn.type = "button";
  buildBtn.textContent = "⚡ Build This";
  buildBtn.title = "Slice this reply with Lead Dev and queue directly in Cauldron";

  const draftBtn = document.createElement("button");
  draftBtn.className = "btn small reply-draft-btn";
  draftBtn.type = "button";
  draftBtn.textContent = "Save as Draft";
  draftBtn.title = "Slice this reply and save to Cauldron Drafts";

  const statusPill = document.createElement("span");
  statusPill.className = "reply-build-pill hidden";

  buildBtn.onclick = () => onBuildReply({
    content, asDraft: false, triggerBtn: buildBtn, siblingBtn: draftBtn, statusPill,
  });
  draftBtn.onclick = () => onBuildReply({
    content, asDraft: true, triggerBtn: draftBtn, siblingBtn: buildBtn, statusPill,
  });

  wrap.append(buildBtn, draftBtn, statusPill);
  return wrap;
}

export function appendAssistantFooter(box, m, idx, { onBuildReply = null } = {}) {
  const meta = document.createElement("div");
  meta.className = "msg-meta";
  const t = m.trace || {};
  const costTip = formatCostTooltip(t.cost);
  const tokParts = [`Prompt: ${t.prompt_tokens ?? 0} · Completion: ${t.completion_tokens ?? 0}`];
  if (costTip) tokParts.push(costTip);
  const tokTitle = tokParts.join(" · ");
  meta.innerHTML =
    `<span data-tip="Wall-clock response latency">${esc(t.latency_s ?? 0)}s</span> · `
    + `<span data-tip="Local decode speed (tokens/sec)">${esc(t.tps ?? 0)} t/s</span> · `
    + `<span class="scroll-tok-badge" title="${esc(tokTitle)}">${esc(t.completion_tokens ?? 0)} tok</span> · `
    + `<span data-tip="RAG + Web chunks injected">${esc(t.hits ?? 0)} hits</span>`
    + renderTraceBadges(t)
    + (t.rag_error ? ` · <span class="trace-note">${esc(t.rag_error)}</span>` : "")
    + (t.modifier_note ? ` · <span class="trace-note">${esc(t.modifier_note)}</span>` : "");

  if (onBuildReply) meta.appendChild(makeBuildReplyControls(m.content, onBuildReply));
  meta.append(
    makeTtsButton(m.content),
    makeEvalButton(m, idx, t),
    makePinButton(m.content, stampCallbacks.onAfterPin),
    makeCopyButton(m.content),
  );

  const isLatest = idx === scrollState.currentMessages.length - 1;
  const { queries, hits: activeHits } = extractRetrieval(m, isLatest);
  const ragError = t.rag_error || "";
  if (!activeHits.length && !queries.length && !ragError) {
    box.appendChild(meta);
    return;
  }
  const drawer = buildRetrievalDrawer(activeHits, ragError, queries);
  const retBtn = document.createElement("button");
  retBtn.className = "link-btn";
  retBtn.type = "button";
  retBtn.textContent = activeHits.length
    ? (ragError ? `Inspect ${activeHits.length} Hits · RAG Error` : `Inspect ${activeHits.length} Hits`)
    : (queries.length ? "Inspect Search" : "RAG Error");
  retBtn.onclick = () => drawer.classList.toggle("hidden");
  meta.appendChild(retBtn);
  box.append(meta, drawer);
}
