/** DOM builders and render/read helpers for the Project Settings modal and header pills. */

import { bpState } from "./blueprint-state.js";
import { esc } from "./markdown.js";

export const SETTINGS_SLOTS = [
  { key: "repo_state", label: "1. Context & Repo State", kind: "textarea", placeholder: "Optional: greenfield repo or notes on existing codebase..." },
  { key: "stack_profile", label: "2. Stack Profile", kind: "select" },
  { key: "libraries_boundaries", label: "3. Data, Libraries & Boundaries", kind: "textarea", placeholder: "Storage/data model, sandbox-safe libraries, and constraints..." },
];

function renderFieldControl(slot) {
  if (slot.kind === "select") {
    return (
      `<select id="bp-slot-${slot.key}" data-slot="${slot.key}">`
      + `<option value="">Auto / Unset</option>`
      + `<option value="web-static">web-static</option>`
      + `<option value="web-app">web-app</option>`
      + `<option value="python-cli">python-cli</option>`
      + `</select>`
    );
  }
  return (
    `<textarea id="bp-slot-${slot.key}" data-slot="${slot.key}" rows="2" `
    + `placeholder="${esc(slot.placeholder || "")}"></textarea>`
  );
}

export function buildProjectSettingsMarkup() {
  const fieldsHtml = SETTINGS_SLOTS.map((slot) => (
    `<div class="bp-field">`
    + `<div class="bp-field-head">`
    + `<label for="bp-slot-${slot.key}">${esc(slot.label)}</label>`
    + `<button id="bp-lock-${slot.key}" class="bp-lock-btn" type="button" data-slot="${slot.key}" aria-pressed="false" title="Lock field against AI auto-updates">🔓</button>`
    + `</div>`
    + renderFieldControl(slot)
    + `</div>`
  )).join("");

  return (
    `<div class="bp-modal-head">`
    + `<strong>Project Settings</strong>`
    + `<button id="bp-close-settings-top" class="btn small" type="button">Close</button>`
    + `</div>`
    + `<p class="bp-modal-hint">Background project context injected into Scroll and Lead Dev. These fields never block building.</p>`
    + `<div class="bp-grid">`
    + fieldsHtml
    + `<div class="bp-field">`
    + `<div class="bp-field-head"><label for="bp-libraries-input">Libraries (comma-separated)</label></div>`
    + `<input id="bp-libraries-input" type="text" placeholder="Optional: e.g. fastapi, sqlite3, pytest" />`
    + `</div>`
    + `</div>`
    + `<div class="bp-modal-foot">`
    + `<span id="bp-save-status" class="muted"></span>`
    + `<div class="bp-modal-foot-actions">`
    + `<button id="bp-close-settings-btn" class="btn small" type="button">Close</button>`
    + `<button id="bp-save-btn" class="btn small primary" type="button">Save</button>`
    + `</div>`
    + `</div>`
  );
}

export function setLockButtonState(btn, locked) {
  if (!btn) return;
  btn.classList.toggle("locked", Boolean(locked));
  btn.setAttribute("aria-pressed", String(Boolean(locked)));
  btn.textContent = locked ? "🔒" : "🔓";
  btn.title = locked ? "Locked (AI will not overwrite)" : "Unlocked (AI can refine)";
}

export function renderProjectHeader(bp) {
  const stack = String(bp?.slots?.stack_profile || "").trim();
  const settingsBtn = document.getElementById("project-settings-btn");
  if (settingsBtn) {
    settingsBtn.textContent = stack ? `Project Settings ⚙ · ${stack}` : "Project Settings ⚙";
  }
  const upcoming = Array.isArray(bp?.upcoming_phases) ? bp.upcoming_phases : [];
  const rmBtn = document.getElementById("roadmap-btn");
  if (rmBtn) {
    rmBtn.textContent = `Roadmap (${upcoming.length}) ${bpState.roadmapOpen ? "▴" : "▾"}`;
  }
}

export function renderProjectSettingsForm(bp) {
  if (!bp) return;
  const slots = bp.slots || {};
  const locked = new Set(bp.locked || []);
  const libs = Array.isArray(bp.libraries) ? bp.libraries : [];
  const activeEl = document.activeElement;

  for (const slot of SETTINGS_SLOTS) {
    const input = document.getElementById(`bp-slot-${slot.key}`);
    if (input && input !== activeEl) input.value = slots[slot.key] || "";
    const lockBtn = document.getElementById(`bp-lock-${slot.key}`);
    if (lockBtn) setLockButtonState(lockBtn, locked.has(slot.key));
  }
  const libInput = document.getElementById("bp-libraries-input");
  if (libInput && libInput !== activeEl) libInput.value = libs.join(", ");
}

export function collectSettingsPayload(projectSlug, existingBp) {
  const slots = {};
  const locked = [];
  for (const slot of SETTINGS_SLOTS) {
    const input = document.getElementById(`bp-slot-${slot.key}`);
    slots[slot.key] = input ? input.value.trim() : "";
    const lockBtn = document.getElementById(`bp-lock-${slot.key}`);
    if (lockBtn?.getAttribute("aria-pressed") === "true") locked.push(slot.key);
  }
  if (Array.isArray(existingBp?.locked) && existingBp.locked.includes("core_goal")) {
    locked.push("core_goal");
  }
  const rawLibs = document.getElementById("bp-libraries-input")?.value || "";
  const libraries = rawLibs.split(",").map((s) => s.trim()).filter(Boolean);
  return { project: projectSlug, slots, libraries, locked };
}
