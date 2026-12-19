/** Assistant message Pin button and trace badges (pinned_memory + read_paths). */

import { esc } from "./markdown.js";
import { postScroll, scrollState } from "./state.js";

export function renderTraceBadges(trace) {
  let html = "";
  const pin = trace?.pinned_memory;
  if (pin && pin.stored) {
    const backend = esc(pin.backend || "local");
    const tip = esc(pin.detail || `Saved to ${backend}`);
    html += ` · <span class="pin-badge" data-tip="${tip}">📌 Pinned (${backend})</span>`;
  }
  const paths = Array.isArray(trace?.read_paths) ? trace.read_paths : [];
  if (paths.length) {
    const tip = esc(`Read: ${paths.join(", ")}`);
    const label = paths.length === 1 ? "1 file" : `${paths.length} files`;
    html += ` · <span class="read-badge" data-tip="${tip}">📖 Read ${label}</span>`;
  }
  return html;
}

export function makePinButton(content, onAfterPin) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "link-btn pin-reply-btn";
  btn.textContent = "Pin";
  btn.title = "Pin this reply to long-term RAG memory";
  btn.onclick = async () => {
    btn.disabled = true;
    btn.textContent = "Pinning...";
    try {
      const { ok, data } = await postScroll("/api/scroll/pin", {
        notebook: scrollState.activeBucket,
        text: content || "",
        title: scrollState.activeChatTitle || "",
      });
      if (!ok) {
        btn.textContent = "Pin failed";
        btn.disabled = false;
        return;
      }
      const backend = data.backend || "local";
      btn.textContent = `Pinned (${backend}) ✓`;
      btn.title = data.detail || `Saved to ${backend}`;
      if (typeof onAfterPin === "function") onAfterPin(data);
    } catch {
      btn.textContent = "Pin failed";
      btn.disabled = false;
    }
  };
  return btn;
}
