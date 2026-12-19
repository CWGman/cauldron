/** Scroll Modifiers popover & clickable 1M Context Budget slider state/bindings. */

const CONTEXT_STOPS = [8192, 16384, 32768, 65536, 131072, 262144, 524288, 1000000];
const BUDGET_STORAGE_KEY = "scroll_context_budget";
const MODIFIERS_STORAGE_KEY = "scroll_modifiers";

const DEFAULT_MODIFIERS = {
  temperature: 0.7,
  thinking_level: "default",
  max_tokens: 8192,
  top_p: 0.95,
  repeat_penalty: 1.0,
};

const VALID_THINKING = new Set(["default", "off", "low", "high", "xhigh"]);

export function formatLimit(limit) {
  const n = Number(limit) || 65536;
  if (n >= 1000000) return "1M";
  return `${Math.round(n / 1024)}k`;
}

export function formatTokCount(total) {
  const n = Number(total) || 0;
  if (n >= 1000000) return `${(n / 1000000).toFixed(1)}M`;
  if (n >= 1000) return `${(Math.round(n / 100) / 10)}k`;
  return `${n}`;
}

function nearestStopIndex(raw) {
  const val = Number(raw);
  if (!Number.isFinite(val)) return 3;
  let best = 0;
  for (let i = 1; i < CONTEXT_STOPS.length; i += 1) {
    if (Math.abs(CONTEXT_STOPS[i] - val) < Math.abs(CONTEXT_STOPS[best] - val)) best = i;
  }
  return best;
}

export function loadContextBudget() {
  try {
    const raw = localStorage.getItem(BUDGET_STORAGE_KEY);
    return raw ? CONTEXT_STOPS[nearestStopIndex(raw)] : 65536;
  } catch {
    return 65536;
  }
}

function saveContextBudget(val) {
  const snapped = CONTEXT_STOPS[nearestStopIndex(val)];
  try { localStorage.setItem(BUDGET_STORAGE_KEY, String(snapped)); } catch { /* ignore */ }
  return snapped;
}

function clamp(val, fallback, lo, hi) {
  const n = Number(val);
  if (!Number.isFinite(n)) return fallback;
  return Math.max(lo, Math.min(hi, n));
}

function normalizeModifiers(raw = {}) {
  const think = VALID_THINKING.has(raw.thinking_level) ? raw.thinking_level : "default";
  return {
    temperature: Number(clamp(raw.temperature, 0.7, 0.0, 2.0).toFixed(2)),
    thinking_level: think,
    max_tokens: Math.round(clamp(raw.max_tokens, 8192, 256, 32768)),
    top_p: Number(clamp(raw.top_p, 0.95, 0.1, 1.0).toFixed(2)),
    repeat_penalty: Number(clamp(raw.repeat_penalty, 1.0, 1.0, 1.5).toFixed(2)),
  };
}

function loadModifiers() {
  try {
    const raw = localStorage.getItem(MODIFIERS_STORAGE_KEY);
    return raw ? normalizeModifiers(JSON.parse(raw)) : { ...DEFAULT_MODIFIERS };
  } catch {
    return { ...DEFAULT_MODIFIERS };
  }
}

function saveModifiers(mods) {
  const clean = normalizeModifiers(mods);
  try { localStorage.setItem(MODIFIERS_STORAGE_KEY, JSON.stringify(clean)); } catch { /* ignore */ }
  return clean;
}

function syncModifierInputs(mods) {
  document.getElementById("mod-temp").value = String(mods.temperature);
  document.getElementById("mod-temp-val").textContent = String(mods.temperature);
  document.getElementById("mod-thinking").value = mods.thinking_level;
  document.getElementById("mod-max-tokens").value = String(mods.max_tokens);
  document.getElementById("mod-top-p").value = String(mods.top_p);
  document.getElementById("mod-top-p-val").textContent = String(mods.top_p);
  document.getElementById("mod-repeat-penalty").value = String(mods.repeat_penalty);
  document.getElementById("mod-repeat-penalty-val").textContent = String(mods.repeat_penalty);
}

export function readModifierInputs() {
  return normalizeModifiers({
    temperature: document.getElementById("mod-temp")?.value,
    thinking_level: document.getElementById("mod-thinking")?.value,
    max_tokens: document.getElementById("mod-max-tokens")?.value,
    top_p: document.getElementById("mod-top-p")?.value,
    repeat_penalty: document.getElementById("mod-repeat-penalty")?.value,
  });
}

function positionPopover(btn, pop) {
  const rect = btn.getBoundingClientRect();
  pop.style.top = `${Math.round(rect.bottom + 6)}px`;
  const width = pop.offsetWidth || 240;
  const left = Math.max(12, Math.min(rect.right - width, window.innerWidth - width - 12));
  pop.style.left = `${Math.round(left)}px`;
  pop.style.right = "auto";
}

function wireBudgetPopover(onBudgetChange) {
  const btn = document.getElementById("budget-btn");
  const pop = document.getElementById("budget-popover");
  const slider = document.getElementById("budget-slider");
  const stopVal = document.getElementById("budget-stop-val");
  const idx = nearestStopIndex(loadContextBudget());
  slider.value = String(idx);
  stopVal.textContent = formatLimit(CONTEXT_STOPS[idx]);

  btn.onclick = (e) => {
    e.stopPropagation();
    document.getElementById("modifiers-popover")?.classList.add("hidden");
    const open = !pop.classList.toggle("hidden");
    if (open) positionPopover(btn, pop);
  };
  slider.oninput = () => {
    const chosen = saveContextBudget(CONTEXT_STOPS[Number(slider.value)] || 65536);
    stopVal.textContent = formatLimit(chosen);
    onBudgetChange(chosen);
  };
}

export function wireModifiersAndBudget({ onBudgetChange }) {
  syncModifierInputs(loadModifiers());
  wireBudgetPopover(onBudgetChange);

  const modBtn = document.getElementById("modifiers-btn");
  const modPop = document.getElementById("modifiers-popover");
  modBtn.onclick = (e) => {
    e.stopPropagation();
    document.getElementById("budget-popover")?.classList.add("hidden");
    const open = !modPop.classList.toggle("hidden");
    if (open) positionPopover(modBtn, modPop);
  };

  const persist = () => {
    const clean = saveModifiers(readModifierInputs());
    syncModifierInputs(clean);
  };
  ["mod-temp", "mod-top-p", "mod-repeat-penalty", "mod-max-tokens"].forEach((id) => {
    document.getElementById(id).oninput = persist;
  });
  document.getElementById("mod-thinking").onchange = persist;
  document.getElementById("mod-reset-btn").onclick = () => {
    const reset = saveModifiers({ ...DEFAULT_MODIFIERS });
    syncModifierInputs(reset);
  };

  document.addEventListener("click", (e) => {
    const bPop = document.getElementById("budget-popover");
    if (bPop && !bPop.classList.contains("hidden") && !bPop.contains(e.target)) bPop.classList.add("hidden");
    if (modPop && !modPop.classList.contains("hidden") && !modPop.contains(e.target)) modPop.classList.add("hidden");
  });
}
