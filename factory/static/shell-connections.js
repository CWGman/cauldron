/** Global Connections & Model Providers modal controller for shell.html. */

import { DEFAULT_PRESETS, renderCloudList, renderPresets } from "./shell-connections-ui.js";

let presets = DEFAULT_PRESETS;
let cloudRows = [];
let providersDirty = false;
let onRefreshedCb = () => {};

function setStatus(msg, isError = false) {
  const el = document.getElementById("conn-status");
  if (!el) return;
  el.textContent = msg;
  el.classList.toggle("error", isError);
}

function redrawCloudList() {
  const list = document.getElementById("conn-cloud-list");
  renderCloudList(list, cloudRows, {
    onRemove: (idx) => {
      cloudRows.splice(idx, 1);
      providersDirty = true;
      redrawCloudList();
    },
    onChange: () => { providersDirty = true; },
  });
}

function addPresetRow(preset) {
  const suffix = cloudRows.some((r) => r.id === preset.id) ? `-${cloudRows.length + 1}` : "";
  const displayName = preset.name || preset.label || preset.id;
  cloudRows.push({
    id: `${preset.id}${suffix}`,
    name: displayName,
    label: displayName,
    base_url: preset.base_url || "",
    default_model: preset.default_model || "",
    api_key: "",
    has_key: false,
    enabled: true,
    free_tier_only: Boolean(preset.free_tier_only),
  });
  providersDirty = true;
  redrawCloudList();
  const keyInputs = document.querySelectorAll("#conn-cloud-list .conn-cloud-key");
  keyInputs[keyInputs.length - 1]?.focus();
  setStatus(`Added ${displayName}. Paste your API key and click Save.`);
}

function populateDialog(data) {
  const local = data.local || {};
  const urlInp = document.getElementById("conn-local-url");
  const keyInp = document.getElementById("conn-local-key");
  if (urlInp) urlInp.value = local.base_url || "";
  if (keyInp) {
    keyInp.value = local.api_key || "";
    keyInp.placeholder = local.has_key ? local.api_key : "Optional API key (or env default)";
  }
  if (Array.isArray(data.presets) && data.presets.length) presets = data.presets;
  cloudRows = Array.isArray(data.cloud) ? data.cloud.map((r) => ({ ...r, name: r.name || r.label || r.id })) : [];
  providersDirty = false;
  renderPresets(document.getElementById("conn-presets"), presets, { onAddPreset: addPresetRow });
  redrawCloudList();
}

async function loadProvidersIntoModal() {
  setStatus("Loading providers...");
  try {
    const res = await fetch("/api/providers");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    populateDialog(await res.json());
    setStatus("");
  } catch (err) {
    setStatus(`Failed to load providers (${err.message})`, true);
  }
}

function buildProvidersPayload() {
  return {
    local: {
      base_url: document.getElementById("conn-local-url")?.value.trim() || "",
      api_key: document.getElementById("conn-local-key")?.value.trim() || "",
    },
    cloud: cloudRows.map(({ id, name, label, base_url, api_key, default_model, enabled, free_tier_only }) => {
      const display = (name || label || "").trim();
      return {
        id, name: display, label: display, base_url, api_key,
        default_model: (default_model || "").trim(), enabled: enabled !== false,
        free_tier_only: Boolean(free_tier_only),
      };
    }),
  };
}

async function refreshModelsNow(btn) {
  if (btn) btn.disabled = true;
  setStatus("Refreshing models...");
  try {
    if (providersDirty) {
      const saveRes = await fetch("/api/providers", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(buildProvidersPayload()),
      });
      if (saveRes.ok) populateDialog(await saveRes.json());
    }
    const res = await fetch("/api/models/refresh", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: "{}",
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    const n = Array.isArray(data.models) ? data.models.length : 0;
    setStatus(`Discovered ${n} model${n === 1 ? "" : "s"} (${data.source || "live"}).`);
    onRefreshedCb(data);
  } catch (err) { setStatus(`Model refresh failed (${err.message})`, true); }
  finally { if (btn) btn.disabled = false; }
}

async function saveProvidersFromModal(saveBtn) {
  saveBtn.disabled = true;
  setStatus("Saving...");
  try {
    const res = await fetch("/api/providers", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(buildProvidersPayload()),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    populateDialog(data);
    await refreshModelsNow(null);
  } catch (err) { setStatus(`Save failed (${err.message})`, true); }
  finally { saveBtn.disabled = false; }
}

export function initConnectionsModal({ onModelsRefreshed }) {
  onRefreshedCb = onModelsRefreshed || (() => {});
  const openBtn = document.getElementById("connections-btn");
  const dlg = document.getElementById("connections-dialog");
  const closeBtn = document.getElementById("conn-close-btn");
  const saveBtn = document.getElementById("conn-save-btn");
  const refreshBtn = document.getElementById("conn-refresh-btn");
  if (!openBtn || !dlg) return;

  openBtn.onclick = async () => {
    dlg.showModal();
    await loadProvidersIntoModal();
  };
  if (closeBtn) closeBtn.onclick = () => dlg.close();
  if (saveBtn) saveBtn.onclick = () => saveProvidersFromModal(saveBtn);
  if (refreshBtn) refreshBtn.onclick = () => refreshModelsNow(refreshBtn);
  dlg.addEventListener("click", (e) => {
    if (e.target !== dlg) return;
    const r = dlg.getBoundingClientRect();
    const out = e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    if (out || (!e.clientX && !e.clientY)) dlg.close();
  });
}
