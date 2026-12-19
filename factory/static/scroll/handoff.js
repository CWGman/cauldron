/** Render deterministic "Merged to main" Handoff Cards inside Scroll's chat feed. */

import { esc } from "./markdown.js";
import { scrollState } from "./state.js";

function buildBulletsHtml(handoff) {
  const slices = Array.isArray(handoff.shipped_slices) ? handoff.shipped_slices.slice(0, 4) : [];
  const items = slices.length ? slices : [handoff.title || `Phase ${handoff.phase_completed} completed`];
  return items.map((item) => `<li>${esc(item)}</li>`).join("");
}

function focusComposerWithText(text) {
  const input = document.getElementById("prompt-input");
  if (!input) return;
  input.value = text;
  input.dispatchEvent(new Event("input", { bubbles: true }));
  input.focus();
  input.setSelectionRange(input.value.length, input.value.length);
}

export function renderHandoffCard(msg, handlers = {}) {
  const h = msg.handoff || {};
  const phaseDone = Number(h.phase_completed) || 1;
  const orderId = String(h.order_id || "").trim();
  const nextUp = h.next_upcoming && h.next_upcoming.title ? h.next_upcoming : null;
  const previewUrl = `/preview?project=${encodeURIComponent(scrollState.activeBucket)}`;

  const card = document.createElement("div");
  card.className = "msg assistant handoff-card";
  card.dataset.orderId = orderId;

  const previewBtnHtml = h.previewable
    ? `<a class="btn small primary handoff-preview-btn" href="${esc(previewUrl)}" target="_blank" rel="noopener">Open Live Preview ↗</a>`
    : "";
  const primaryChipLabel = nextUp
    ? `Plan Next: ${nextUp.title}`
    : "Plan Next Milestone";
  const primaryAction = nextUp ? "plan-upcoming" : "plan-next";

  card.innerHTML = (
    `<div class="handoff-head">`
    + `<span class="handoff-badge">✓</span>`
    + `<strong>Phase ${phaseDone} Merged to main${orderId ? ` · ${esc(orderId)}` : ""}</strong>`
    + previewBtnHtml
    + `</div>`
    + `<ul class="handoff-bullets">${buildBulletsHtml(h)}</ul>`
    + `<div class="handoff-chips">`
    + `<button type="button" class="chip handoff-chip primary" data-action="${primaryAction}">${esc(primaryChipLabel)}</button>`
    + `<button type="button" class="chip handoff-chip" data-action="quick-tweak">Quick Tweak</button>`
    + `</div>`
  );

  card.querySelector(`[data-action="${primaryAction}"]`)?.addEventListener("click", () => {
    if (nextUp) {
      const detail = nextUp.summary ? ` — ${nextUp.summary}` : "";
      handlers.onSendPrompt?.(`Let's plan this milestone: ${nextUp.title}${detail}`);
      return;
    }
    handlers.onSendPrompt?.("Inspect the live repo and propose our next milestone.");
  });

  card.querySelector('[data-action="quick-tweak"]')?.addEventListener("click", () => {
    focusComposerWithText("Quick tweak: ");
  });

  return card;
}
