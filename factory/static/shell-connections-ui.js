/** DOM rendering and preset helpers for the global Connections modal. */

export const DEFAULT_PRESETS = [
  { id: "groq", name: "Groq (Free)", label: "Groq (Free)", base_url: "https://api.groq.com/openai/v1", default_model: "openai/gpt-oss-120b" },
  { id: "openrouter", name: "OpenRouter (Free Router)", label: "OpenRouter (Free Router)", base_url: "https://openrouter.ai/api/v1", default_model: "openrouter/free" },
  { id: "github-models", name: "GitHub Models (Free)", label: "GitHub Models (Free)", base_url: "https://models.inference.ai.azure.com", default_model: "gpt-4o" },
  { id: "mistral", name: "Mistral (Experiment)", label: "Mistral (Experiment)", base_url: "https://api.mistral.ai/v1", default_model: "codestral-latest" },
  { id: "gemini", name: "Google AI Studio (Gemini)", label: "Google AI Studio (Gemini)", base_url: "https://generativelanguage.googleapis.com/v1beta/openai", default_model: "", free_tier_only: true },
  { id: "custom", name: "Custom OpenAI-Compatible", label: "Custom OpenAI-Compatible", base_url: "", default_model: "" },
];

function makeInput(cls, placeholder, value) {
  const inp = document.createElement("input");
  inp.type = "text";
  inp.className = cls;
  inp.placeholder = placeholder;
  inp.value = value || "";
  return inp;
}

function presetButtonLabel(preset) {
  if (preset.id === "gemini") return "+ Gemini";
  if (preset.id === "custom") return "+ Custom";
  return `+ ${preset.name || preset.label || preset.id}`;
}

function isGoogleRow(row) {
  const pid = String(row?.id || "").trim().toLowerCase();
  const url = String(row?.base_url || "").toLowerCase();
  return pid.startsWith("gemini") || pid.startsWith("google") || url.includes("generativelanguage.googleapis.com");
}

function buildFreeTierToggle(row, onChange) {
  if (!isGoogleRow(row)) return null;
  const wrap = document.createElement("label");
  wrap.className = "conn-enable conn-free-tier";
  wrap.title = "Restrict discovered Google models to free-tier chat/coding models";
  const box = document.createElement("input");
  box.type = "checkbox";
  box.className = "conn-cloud-free-tier";
  box.checked = row.free_tier_only !== false;
  row.free_tier_only = box.checked;
  box.onchange = () => {
    row.free_tier_only = box.checked;
    onChange?.();
  };
  wrap.append(box, document.createTextNode("Free-tier only"));
  return wrap;
}

function buildCloudRow(row, idx, { onRemove, onChange }) {
  const card = document.createElement("div");
  card.className = "conn-cloud-row";
  card.dataset.providerId = row.id || "";
  const top = document.createElement("div");
  top.className = "conn-cloud-top";

  const enLbl = document.createElement("label");
  enLbl.className = "conn-enable";
  const enBox = document.createElement("input");
  enBox.type = "checkbox";
  enBox.className = "conn-cloud-enabled";
  enBox.checked = row.enabled !== false;
  enBox.onchange = () => { row.enabled = enBox.checked; };
  enLbl.append(enBox, document.createTextNode("On"));

  const nameVal = row.name || row.label || "";
  const nameInp = makeInput("conn-input conn-cloud-label conn-cloud-name", "Provider name", nameVal);
  nameInp.oninput = () => { row.name = nameInp.value; row.label = nameInp.value; };

  const rmBtn = document.createElement("button");
  rmBtn.type = "button";
  rmBtn.className = "conn-rm-btn";
  rmBtn.textContent = "×";
  rmBtn.title = "Remove provider";
  rmBtn.onclick = () => onRemove(idx);
  const ftLbl = buildFreeTierToggle(row, onChange);
  if (ftLbl) top.append(enLbl, nameInp, ftLbl, rmBtn);
  else top.append(enLbl, nameInp, rmBtn);

  const grid = document.createElement("div");
  grid.className = "conn-cloud-grid";
  const urlInp = makeInput("conn-input conn-cloud-url", "https://api.example.com/v1", row.base_url);
  urlInp.oninput = () => { row.base_url = urlInp.value; };
  const modelInp = makeInput("conn-input conn-cloud-model", "Suggested model ID (optional)", row.default_model);
  modelInp.oninput = () => { row.default_model = modelInp.value; };
  const keyInp = makeInput("conn-input conn-cloud-key", row.has_key ? row.api_key : "API key / PAT", row.api_key || "");
  keyInp.autocomplete = "off";
  keyInp.oninput = () => { row.api_key = keyInp.value; };

  grid.append(urlInp, modelInp, keyInp);
  card.append(top, grid);
  return card;
}

export function renderCloudList(listEl, cloudRows, { onRemove, onChange }) {
  if (!listEl) return;
  listEl.innerHTML = "";
  if (!cloudRows.length) {
    listEl.innerHTML = '<div class="conn-status">No cloud providers added. Click a preset above to add one.</div>';
    return;
  }
  cloudRows.forEach((row, idx) => listEl.appendChild(buildCloudRow(row, idx, { onRemove, onChange })));
}

export function renderPresets(wrapEl, presets, { onAddPreset }) {
  if (!wrapEl) return;
  wrapEl.innerHTML = "";
  presets.forEach((p) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn";
    btn.dataset.preset = p.id;
    btn.textContent = presetButtonLabel(p);
    btn.title = p.base_url ? `${p.base_url}${p.default_model ? ` · ${p.default_model}` : ""}` : "Custom OpenAI-compatible endpoint";
    btn.onclick = () => onAddPreset(p);
    wrapEl.appendChild(btn);
  });
}
