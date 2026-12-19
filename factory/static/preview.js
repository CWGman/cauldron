/** Adapter-aware Live Preview controller for web-app, web-static, web-app-unbuilt, and python-cli. */

import { createPreviewFeedback } from "./preview_feedback.js";

const params = new URLSearchParams(location.search);
let activeProject = (params.get("project") || "general").trim() || "general";
let currentInfo = null;

const $ = (id) => document.getElementById(id);
const frame = $("preview-frame");
const projSel = $("project-select");
const pickBtn = $("pick-btn");
const feedback = createPreviewFeedback(frame, () => ({ project: activeProject, info: currentInfo }));

function showIframeView(info) {
  $("preview-diagnostic").classList.add("hidden");
  $("execution-preview-card").classList.add("hidden");
  frame.classList.remove("hidden");
  pickBtn.disabled = false;
  frame.onload = feedback.attachPicker;
  const base = activeProject && activeProject !== "general"
    ? `/preview-p/${encodeURIComponent(activeProject)}/`
    : "/preview-raw/";
  frame.src = `${base}?t=${Date.now()}`;
  $("entry-pill").textContent = `${activeProject} · ${info.rel_entry || info.entry || "index.html"}`;
}

function showDiagnosticView(adapterLabel, heading, errorText) {
  feedback.setPickMode(false);
  pickBtn.disabled = true;
  frame.classList.add("hidden");
  frame.src = "about:blank";
  $("execution-preview-card").classList.add("hidden");
  $("diag-adapter-badge").textContent = adapterLabel || "unavailable";
  $("diag-heading").textContent = heading;
  $("diagnostic-error").textContent = errorText || "Preview is not available for this project.";
  $("preview-diagnostic").classList.remove("hidden");
  $("entry-pill").textContent = `${activeProject} · ${adapterLabel || "unavailable"}`;
}

function applyStatusPill(statusText) {
  const pill = $("exec-status-pill");
  const norm = String(statusText || "PENDING").toUpperCase();
  pill.textContent = norm;
  const cls = norm === "PASS" ? "status-pass"
    : norm === "FAIL" ? "status-fail"
      : norm === "RUNNING" ? "status-running" : "status-pending";
  pill.className = `status-pill ${cls}`;
}

function showPythonExecutionView(info) {
  feedback.setPickMode(false);
  pickBtn.disabled = true;
  frame.classList.add("hidden");
  frame.src = "about:blank";
  $("preview-diagnostic").classList.add("hidden");
  $("execution-preview-card").classList.remove("hidden");
  $("exec-adapter-badge").textContent = "python-cli";
  $("entry-pill").textContent = `${activeProject} · python-cli`;
  const run = info.last_run;
  if (!run) {
    $("exec-title").textContent = `${activeProject} — Execution Preview`;
    applyStatusPill("PENDING");
    $("exec-details").classList.add("hidden");
    $("exec-empty").classList.remove("hidden");
    return;
  }
  $("exec-empty").classList.add("hidden");
  $("exec-details").classList.remove("hidden");
  $("exec-title").textContent = run.title || run.order_id || "Latest Work Order";
  applyStatusPill(run.exit_status);
  $("exec-order-id").textContent = run.order_id || "—";
  $("exec-stage").textContent = `stage: ${run.stage || "unknown"}`;
  const verdict = run.verdict || "N/A";
  const score = typeof run.score === "number" ? `${run.score}/100` : "—";
  $("exec-verdict-score").textContent = `verdict: ${verdict} · score: ${score}`;
  $("exec-updated-at").textContent = run.updated_at ? `updated: ${run.updated_at}` : "";
  $("exec-output").textContent = run.output || "(No gate or test output recorded yet.)";
}

async function loadPreview() {
  const badge = $("adapter-badge");
  try {
    const res = await fetch(`/api/preview/info?project=${encodeURIComponent(activeProject)}`);
    const info = await res.json();
    currentInfo = info;
    badge.textContent = info.adapter || "none";
    badge.classList.toggle("hidden", !info.adapter);
    if (info.adapter === "web-app" || info.adapter === "web-static") return showIframeView(info);
    if (info.adapter === "web-app-unbuilt") {
      return showDiagnosticView("web-app-unbuilt", "Compiled Bundle Missing", info.error);
    }
    if (info.adapter === "python-cli") return showPythonExecutionView(info);
    showDiagnosticView(info.adapter || "unavailable", "Preview Unavailable", info.error);
  } catch (err) {
    badge.classList.add("hidden");
    showDiagnosticView("error", "Preview Request Failed", String(err));
  }
}

async function init() {
  const nbRes = await fetch("/api/scroll/notebooks").catch(() => null);
  const slugs = new Set(["general"]);
  if (activeProject) slugs.add(activeProject);
  if (nbRes && nbRes.ok) {
    const nbData = await nbRes.json();
    for (const n of nbData.notebooks || []) slugs.add(n.slug);
  }
  projSel.innerHTML = "";
  for (const s of slugs) {
    const opt = document.createElement("option");
    opt.value = s;
    opt.textContent = s;
    if (s === activeProject) opt.selected = true;
    projSel.appendChild(opt);
  }
  await loadPreview();
}

projSel.onchange = () => {
  activeProject = projSel.value || "general";
  history.replaceState(null, "", `${location.pathname}?project=${encodeURIComponent(activeProject)}`);
  loadPreview();
};
$("reload-btn").onclick = () => loadPreview();

init();
