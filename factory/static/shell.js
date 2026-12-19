/** Global top-bar tab switcher, unified theme toggle, Connections modal, and cluster HUD. */

import { initConnectionsModal } from "./shell-connections.js";

const VALID_TABS = new Set(["scroll", "cauldron", "archives"]);
const THEME_KEY = "cauldron_theme";

function loadStoredTheme() {
  try {
    const saved = localStorage.getItem(THEME_KEY);
    return saved === "light" || saved === "dark" ? saved : "dark";
  } catch { return "dark"; }
}

function pushThemeToFrame(frame, theme) {
  try { frame.contentWindow?.postMessage({ type: "theme", theme }, "*"); } catch { /* not ready */ }
}

function applyShellTheme(theme, persist = true) {
  const target = theme === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = target;
  if (persist) { try { localStorage.setItem(THEME_KEY, target); } catch { /* ignore */ } }
  const btn = document.getElementById("shell-theme-btn");
  if (btn) {
    btn.textContent = target === "dark" ? "☀" : "☾";
    btn.title = target === "dark" ? "Switch to Light theme" : "Switch to Dark theme";
  }
  broadcastToFrames({ type: "theme", theme: target });
}

function setTab(name) {
  const target = VALID_TABS.has(name) ? name : "scroll";
  document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === target));
  document.querySelectorAll("iframe").forEach((f) => f.classList.toggle("active", f.id === `frame-${target}`));
  if (location.hash !== `#${target}`) history.replaceState(null, "", `#${target}`);
  broadcastToFrames({ type: "tab", tab: target });
  broadcastToFrames({ type: "theme", theme: document.documentElement.dataset.theme || "dark" });
}

function broadcastToFrames(data, skipSource = null) {
  document.querySelectorAll("iframe").forEach((f) => {
    if (f.contentWindow && f.contentWindow !== skipSource) {
      f.contentWindow.postMessage(data, "*");
    }
  });
}

function renderPauseButton(paused) {
  const btn = document.getElementById("hero-loop-btn");
  if (!btn) return;
  const isPaused = Boolean(paused);
  btn.textContent = `Pause: ${isPaused ? "ON" : "OFF"}`;
  btn.classList.toggle("active", isPaused);
  btn.classList.toggle("is-paused", isPaused);
}

function resolveActiveWorker(data) {
  const raw = String(data?.active_worker || "").trim();
  if (data?.paused || !raw || raw === "N/A" || raw.toLowerCase() === "idle") {
    return "";
  }
  return raw;
}

function renderBrandMark(activeWorker) {
  const mark = document.getElementById("cauldron-brand-mark");
  if (!mark) return;
  const brewing = Boolean(activeWorker);
  mark.classList.toggle("is-brewing", brewing);
  mark.title = brewing ? `Cauldron brewing (${activeWorker})` : "Cauldron (idle)";
}

function syncBrandLogoFallback() {
  const img = document.querySelector("#cauldron-brand-mark .cauldron-logo-img");
  const svg = document.querySelector("#cauldron-brand-mark .cauldron-logo-fallback");
  if (img && svg && img.complete && img.naturalWidth === 0) {
    img.classList.add("hidden");
    svg.classList.remove("hidden");
  }
}

function renderWorkerBadge(data) {
  const wEl = document.getElementById("shell-worker-badge");
  const active = resolveActiveWorker(data);
  renderBrandMark(active);
  if (!wEl) return;
  const w = active || "N/A";
  const target = active ? String(data?.active_target || "").trim() : "";
  wEl.textContent = target ? `Worker: ${w} · ${target}` : `Worker: ${w}`;
  wEl.classList.toggle("worker-active", Boolean(active));
}

function renderNodeBadge(data) {
  const bbEl = document.getElementById("shell-bodybox-badge");
  if (!bbEl) return;
  const healthy = data.node_healthy ?? data.body_box_healthy;
  const showHealth = healthy !== null && healthy !== undefined;
  bbEl.style.display = showHealth ? "" : "none";
  if (!showHealth) return;
  const nodeName = String(data.node_name || "node").trim() || "node";
  const working = !data.paused && ((data.orders?.in_progress || []).length + (data.orders?.review || []).length) > 0;
  const statusCls = !healthy ? "status-offline" : working ? "status-working" : "status-online";
  const statusTxt = !healthy ? "Offline" : working ? "Working" : "Online";
  bbEl.title = `${nodeName} inference node status`;
  bbEl.textContent = `${nodeName}: `;
  const span = document.createElement("span");
  span.className = statusCls;
  span.textContent = statusTxt;
  bbEl.appendChild(span);
}

function renderSwitchingPill(switching) {
  const mEl = document.getElementById("active-model-pill");
  if (!mEl) return;
  const sw = Boolean(switching);
  mEl.classList.toggle("hidden", !sw);
  mEl.classList.toggle("model-switching", sw);
  if (sw) mEl.textContent = "Model: Switching models...";
}

function renderModelAndGpu(data) {
  renderSwitchingPill(data.switching_model);
  const caps = data.capabilities || {};
  const g = data.gpu || {};
  const gEl = document.getElementById("shell-gpu-badge");
  if (!gEl) return;
  const showGpu = caps.dcgm !== false && g.enabled !== false;
  gEl.style.display = showGpu ? "" : "none";
  if (showGpu) {
    gEl.textContent = g.gpus > 0
      ? `GPU: ${g.vram_used_gb}/${g.vram_total_gb}GB · ${g.max_util}% · ${g.watts}W · ${g.max_temp}°C`
      : "GPU: offline";
  }
}

async function pollShellHud() {
  try {
    const res = await fetch("/api/state");
    if (!res.ok) return;
    const data = await res.json();
    renderPauseButton(data.paused);
    renderNodeBadge(data);
    renderWorkerBadge(data);
    renderModelAndGpu(data);
  } catch { /* transient poll miss */ }
}

document.querySelectorAll(".tab").forEach((b) => { b.onclick = () => setTab(b.dataset.tab); });
document.querySelectorAll("iframe").forEach((f) => {
  f.addEventListener("load", () => pushThemeToFrame(f, document.documentElement.dataset.theme || "dark"));
});
const themeBtn = document.getElementById("shell-theme-btn");
if (themeBtn) {
  themeBtn.onclick = () => applyShellTheme(document.documentElement.dataset.theme === "light" ? "dark" : "light");
}
applyShellTheme(loadStoredTheme(), false);
setTab(location.hash.replace("#", "") || "scroll");
initConnectionsModal({ onModelsRefreshed: () => broadcastToFrames({ type: "models", refreshed: true }) });

const pauseBtn = document.getElementById("hero-loop-btn");
if (pauseBtn) {
  pauseBtn.onclick = async () => {
    pauseBtn.disabled = true;
    try {
      const res = await fetch("/api/hero-pause", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      if (res.ok) {
        const data = await res.json();
        const isPaused = Boolean(data.paused);
        renderPauseButton(isPaused);
        if (isPaused) renderWorkerBadge({ paused: true, active_worker: "N/A", active_target: "" });
        broadcastToFrames({ type: "pause", paused: isPaused });
      }
    } finally {
      pauseBtn.disabled = false;
      pollShellHud();
    }
  };
}

window.addEventListener("message", (e) => {
  if (e.data?.type === "switch-tab" && VALID_TABS.has(e.data.tab)) {
    setTab(e.data.tab);
  }
  if (e.data?.type === "theme" && (e.data.theme === "light" || e.data.theme === "dark")) {
    applyShellTheme(e.data.theme);
  }
  if (e.data?.type === "models") {
    if ("switching_model" in e.data) renderSwitchingPill(e.data.switching_model);
    broadcastToFrames(e.data, e.source);
  }
});

syncBrandLogoFallback();
pollShellHud();
setInterval(pollShellHud, 2500);
