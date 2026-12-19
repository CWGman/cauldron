/** Per-worker failover chain popover UI (Fallback 1 -> Fallback 2 -> Local Safety Net). */

import { saveFailoverApi } from "./api.js";

const ROLE_LABELS = { lead_dev: "Lead Dev", coder: "Coder", reviewer: "Reviewer" };
const DEFAULT_REVIEWER_LOCAL_FALLBACK = "local-qwen4-35b-a3b";
const EMPTY_CFG = { fallbacks: [], local_fallback: null, use_local_fallback: false };

let availableModels = [];
let failoverByRole = { lead_dev: { ...EMPTY_CFG }, coder: { ...EMPTY_CFG }, reviewer: { ...EMPTY_CFG } };
let openRole = null;

function escHtml(s) {
  return String(s).replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");
}

function normalizeCfg(raw) {
  const fbs = Array.isArray(raw?.fallbacks) ? raw.fallbacks.filter((m) => typeof m === "string" && m.trim()).slice(0, 2) : [];
  const localFb = typeof raw?.local_fallback === "string" && raw.local_fallback.trim() ? raw.local_fallback.trim() : null;
  return { fallbacks: fbs, local_fallback: localFb, use_local_fallback: Boolean(raw?.use_local_fallback) };
}

function formatBadge(cfg) {
  const n = cfg.fallbacks.length;
  const local = Boolean(cfg.use_local_fallback);
  if (n > 0 && local) return `↳ ${n}+L`;
  if (n > 0) return `↳ ${n}`;
  if (local) return "↳ L";
  return "↳";
}

function formatTooltip(role, cfg) {
  const label = ROLE_LABELS[role] || role;
  const steps = [...cfg.fallbacks];
  if (cfg.use_local_fallback) {
    steps.push(cfg.local_fallback || (role === "reviewer" ? DEFAULT_REVIEWER_LOCAL_FALLBACK : "local driver"));
  }
  return steps.length ? `${label} failover: ${steps.join(" → ")}` : `Configure ${label} failover chain`;
}

function updatePill(role) {
  const btn = document.querySelector(`button.failover-pill[data-role="${role}"]`);
  if (!btn) return;
  const cfg = normalizeCfg(failoverByRole[role]);
  const active = cfg.fallbacks.length > 0 || cfg.use_local_fallback;
  btn.textContent = formatBadge(cfg);
  btn.classList.toggle("configured", active);
  btn.title = formatTooltip(role, cfg);
}

function buildOptions(models, includeNone, selected) {
  const list = [...models];
  if (selected && !list.includes(selected)) list.push(selected);
  const base = includeNone ? '<option value="">None</option>' : "";
  return base + list.map((m) => `<option value="${escHtml(m)}">${escHtml(m)}</option>`).join("");
}

function orderedLocalModels(role) {
  const locals = availableModels.filter((m) => m.toLowerCase().includes("local"));
  const others = availableModels.filter((m) => !m.toLowerCase().includes("local"));
  const merged = [...locals, ...others];
  if (role !== "reviewer") return merged;
  return [DEFAULT_REVIEWER_LOCAL_FALLBACK, ...merged.filter((m) => m !== DEFAULT_REVIEWER_LOCAL_FALLBACK)];
}

function ensurePopover() {
  let pop = document.getElementById("failover-popover");
  if (pop) return pop;
  pop = document.createElement("div");
  pop.id = "failover-popover";
  pop.className = "popover failover-popover hidden";
  pop.innerHTML = [
    '<div class="failover-head"><span id="failover-title" class="sub-label">Failover Chain</span><button id="failover-close-btn" class="wo-act" type="button" title="Close">×</button></div>',
    '<label class="failover-field"><span>Fallback 1</span><select id="failover-fb-1" class="btn failover-select"></select></label>',
    '<label class="failover-field"><span>Fallback 2</span><select id="failover-fb-2" class="btn failover-select"></select></label>',
    '<label class="gate-row failover-check"><input id="failover-use-local" type="checkbox" /> Always fall back to local driver</label>',
    '<label class="failover-field"><span>Local safety net</span><select id="failover-local-model" class="btn failover-select"></select></label>',
    '<div id="failover-status" class="failover-status muted"></div>',
  ].join("");
  document.body.appendChild(pop);
  pop.querySelector("#failover-close-btn").onclick = closePopover;
  ["#failover-fb-1", "#failover-fb-2", "#failover-use-local", "#failover-local-model"].forEach((sel) => {
    pop.querySelector(sel).onchange = () => { persistActivePopover(); };
  });
  return pop;
}

function populatePopover(role) {
  const pop = ensurePopover();
  const cfg = normalizeCfg(failoverByRole[role]);
  pop.dataset.role = role;
  pop.querySelector("#failover-title").textContent = `${ROLE_LABELS[role] || role} Failover Chain`;
  const fb1 = pop.querySelector("#failover-fb-1");
  const fb2 = pop.querySelector("#failover-fb-2");
  const useLocal = pop.querySelector("#failover-use-local");
  const localSel = pop.querySelector("#failover-local-model");

  fb1.innerHTML = buildOptions(availableModels, true, cfg.fallbacks[0] || "");
  fb2.innerHTML = buildOptions(availableModels, true, cfg.fallbacks[1] || "");
  fb1.value = cfg.fallbacks[0] || "";
  fb2.value = cfg.fallbacks[1] || "";

  const localOpts = orderedLocalModels(role);
  const chosenLocal = cfg.local_fallback || (role === "reviewer" ? DEFAULT_REVIEWER_LOCAL_FALLBACK : localOpts[0] || "");
  localSel.innerHTML = buildOptions(localOpts, localOpts.length === 0, chosenLocal);
  localSel.value = chosenLocal;
  useLocal.checked = cfg.use_local_fallback;
  localSel.disabled = !cfg.use_local_fallback;
  pop.querySelector("#failover-status").textContent = "";
}

async function persistActivePopover() {
  if (!openRole) return;
  const pop = ensurePopover();
  const role = openRole;
  const fb1 = pop.querySelector("#failover-fb-1").value.trim();
  const fb2 = pop.querySelector("#failover-fb-2").value.trim();
  const useLocal = pop.querySelector("#failover-use-local").checked;
  const localSel = pop.querySelector("#failover-local-model");
  localSel.disabled = !useLocal;
  const localModel = localSel.value.trim() || null;
  const fallbacks = [...new Set([fb1, fb2].filter(Boolean))].slice(0, 2);
  const statusEl = pop.querySelector("#failover-status");
  statusEl.textContent = "Saving...";
  const { ok, data } = await saveFailoverApi(role, {
    fallbacks,
    local_fallback: localModel,
    use_local_fallback: useLocal,
  });
  if (!ok) {
    statusEl.textContent = data.error || "Save failed";
    return;
  }
  if (data.failover) syncFailoverState(data.failover);
  else { failoverByRole[role] = normalizeCfg(data.config || { fallbacks, local_fallback: localModel, use_local_fallback: useLocal }); updatePill(role); }
  if (openRole === role) populatePopover(role);
  statusEl.textContent = "Saved";
}

function closePopover() {
  const pop = document.getElementById("failover-popover");
  if (pop) pop.classList.add("hidden");
  openRole = null;
}

function openPopoverFor(role, anchorBtn) {
  const pop = ensurePopover();
  if (openRole === role && !pop.classList.contains("hidden")) {
    closePopover();
    return;
  }
  openRole = role;
  populatePopover(role);
  const rect = anchorBtn.getBoundingClientRect();
  pop.style.top = `${Math.round(rect.bottom + 6)}px`;
  pop.style.left = `${Math.round(Math.max(8, Math.min(rect.left - 80, window.innerWidth - 276)))}px`;
  pop.style.right = "auto";
  pop.classList.remove("hidden");
}

export function syncFailoverModels(models) {
  availableModels = Array.isArray(models) ? models.filter(Boolean) : [];
  if (openRole) populatePopover(openRole);
}

export function syncFailoverState(failoverMap) {
  if (!failoverMap || typeof failoverMap !== "object") return;
  for (const role of Object.keys(ROLE_LABELS)) {
    if (failoverMap[role]) failoverByRole[role] = normalizeCfg(failoverMap[role]);
    updatePill(role);
  }
}

export function wireFailoverControls() {
  document.querySelectorAll("button.failover-pill").forEach((btn) => {
    const role = btn.dataset.role;
    if (!role) return;
    updatePill(role);
    btn.onclick = (e) => {
      e.stopPropagation();
      openPopoverFor(role, btn);
    };
  });
  document.addEventListener("click", (e) => {
    const pop = document.getElementById("failover-popover");
    if (pop && !pop.classList.contains("hidden") && !pop.contains(e.target)) closePopover();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && openRole) closePopover();
  });
}
