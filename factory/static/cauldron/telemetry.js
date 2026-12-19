/** Cauldron dock actor, overall/per-order telemetry stats, gates, and turn logs. */

import { buildTimerBadge, fmtTokens, setText } from "./api.js";
import { renderLogEntries } from "./logs.js";
import { projectColor } from "../shared/project-colors.js";

function resolveCauldronPose(state) {
  const o = state.orders || {};
  const paused = Boolean(state.paused);
  const worker = paused ? "" : String(state.active_worker || "").trim();
  if ((o.review || []).length > 0) return { left: "83.33%", label: paused ? "Paused" : "Reviewing...", bubbling: !paused };
  if ((o.in_progress || []).length > 0) return { left: "50%", label: paused ? "Paused" : "Coding...", bubbling: !paused };
  if ((o.queue || []).length > 0) {
    const node = String(state.node_name || "node").trim() || "node";
    const healthy = state.node_healthy ?? state.body_box_healthy;
    const label = healthy ? "Brewing handoff..." : `Warming ${node}...`;
    return { left: "33.33%", label: paused ? "Paused" : label, bubbling: !paused };
  }
  if ((state.slicing || []).length > 0) return { left: "16.66%", label: paused ? "Paused" : "Slicing...", bubbling: !paused };
  if (worker === "Reviewer") return { left: "83.33%", label: "Reviewing...", bubbling: true };
  if (worker === "Coder") return { left: "50%", label: "Coding...", bubbling: true };
  if (worker === "Lead Dev") return { left: "16.66%", label: "Slicing...", bubbling: true };
  if ((o.complete || []).length > 0 && state.last_event?.to_stage === "complete") {
    return { left: "83.33%", label: "Complete", bubbling: false };
  }
  return { left: "16.66%", label: "Idle", bubbling: false };
}

export function updateCauldron(state, dropped = false) {
  const actor = document.getElementById("cauldron-actor");
  const statusEl = document.getElementById("cauldron-status");
  if (!actor || !statusEl) return;
  const img = actor.querySelector(".cauldron-dock-img");
  const svg = actor.querySelector(".cauldron-dock-fallback");
  if (img && svg && img.complete && img.naturalWidth === 0) {
    img.classList.add("hidden");
    svg.classList.remove("hidden");
  }
  const pose = resolveCauldronPose(state);
  actor.style.left = pose.left;
  actor.classList.toggle("bubbling", pose.bubbling);
  actor.classList.toggle("is-brewing", pose.bubbling);
  statusEl.textContent = pose.label;
  if (dropped) {
    actor.classList.remove("dropping");
    void actor.offsetWidth;
    actor.classList.add("dropping");
  }
}

export function renderOverall(ov) {
  if (!ov) return;
  const fields = {
    "ov-runs": ov.runs ?? 0,
    "ov-first-pass": `${ov.first_pass_pct ?? 0}%`,
    "ov-score": ov.avg_score ?? 0,
    "ov-adherence": `${ov.avg_plan_adherence ?? 0}%`,
    "ov-tokens": fmtTokens(ov.total_tokens ?? 0),
  };
  for (const [id, val] of Object.entries(fields)) setText(id, val);
}

export function renderGpuBadge(g) {
  const text = g && g.gpus > 0
    ? `GPU (${g.gpus}): ${g.vram_used_gb}/${g.vram_total_gb}G · ${g.max_util}% · ${g.watts}W · ${g.max_temp}°C`
    : "GPU: offline";
  setText("gpu-badge", text);
}

export function renderGates(g) {
  if (!g) return;
  document.getElementById("gate-writes").checked = Boolean(g.confirm_writes);
  document.getElementById("gate-shell").checked = Boolean(g.confirm_shell);
  document.getElementById("gate-scope").checked = Boolean(g.block_out_of_scope);
}

export function resetOrderStats() {
  const labelEl = document.getElementById("selected-order-label");
  if (labelEl) { labelEl.textContent = ""; labelEl.title = ""; labelEl.classList.add("hidden"); }
  document.getElementById("clear-inspect-btn")?.classList.add("hidden");
  const zeros = {
    "ld-planned": 0, "ld-drift": 0, "ld-clarify": 0, "ld-searches": 0,
    "stat-loops": 0, "stat-tokens": 0, "stat-searches": 0, "stat-retries": 0,
    "stat-time": "0s", "rv-verdict": "—", "rv-score": "—", "rv-issues": 0, "rv-latency": "0s",
  };
  for (const [id, val] of Object.entries(zeros)) setText(id, val);
  const logEl = document.getElementById("reasoning-log");
  if (logEl) logEl.textContent = "Waiting for active Work Order or card selection...";
}

function resolveReviewerDisplay(status, rv, logs) {
  const lastLog = Array.isArray(logs) && logs.length ? logs[logs.length - 1] : null;
  const gateFailed = Boolean(lastLog && ["gate_fail", "preview_gate", "abort"].includes(lastLog.event));
  if (status === "failed" && rv.verdict !== "REJECT") {
    const staleApprove = rv.verdict === "APPROVE";
    return {
      verdict: gateFailed ? "GATE FAIL" : "FAILED",
      score: "—",
      issues: staleApprove ? 0 : (rv.issue_count ?? 0),
      latency: staleApprove ? "0s" : `${rv.latency_s ?? 0}s`,
    };
  }
  if (gateFailed && (!rv.verdict || rv.verdict === "APPROVE")) {
    return { verdict: "GATE FAIL", score: "—", issues: 0, latency: "0s" };
  }
  return {
    verdict: rv.verdict ?? "—",
    score: rv.score ?? "—",
    issues: rv.issue_count ?? 0,
    latency: `${rv.latency_s ?? 0}s`,
  };
}

export function renderOrderStats(orderId, data, status = "", explicit = false) {
  const tel = data.telemetry || {};
  const ld = tel.lead_dev || {};
  const rv = tel.reviewer || {};

  const isInspecting = Boolean(explicit && orderId && status && status !== "in_progress" && status !== "draft");
  const labelEl = document.getElementById("selected-order-label");
  if (labelEl) {
    labelEl.textContent = isInspecting ? "Inspecting" : "";
    labelEl.title = isInspecting ? `Inspecting: ${orderId}` : "";
    labelEl.classList.toggle("hidden", !isInspecting);
  }
  document.getElementById("clear-inspect-btn")?.classList.toggle("hidden", !isInspecting);
  setText("ld-planned", ld.planned_files ?? 0);
  setText("ld-drift", ld.scope_drift_files ?? 0);
  setText("ld-clarify", ld.clarifying_rounds ?? 0);
  setText("ld-searches", ld.search?.calls ?? 0);

  setText("stat-loops", tel.turns ?? 0);
  setText("stat-tokens", (tel.prompt_tokens || 0) + (tel.completion_tokens || 0));
  setText("stat-searches", tel.search?.calls ?? 0);
  setText("stat-retries", (tel.ruff_retries || 0) + (tel.pytest_retries || 0));
  setText("stat-time", `${tel.duration_s ?? 0}s`);

  const rvView = resolveReviewerDisplay(status, rv, data.logs || []);
  setText("rv-verdict", rvView.verdict);
  setText("rv-score", rvView.score);
  setText("rv-issues", rvView.issues);
  setText("rv-latency", rvView.latency);

  renderLogEntries(document.getElementById("reasoning-log"), data.logs || [], "No turn logs yet.");
}

function makeSpan(cls, text = "") {
  const el = document.createElement("span");
  el.className = cls;
  if (text) el.textContent = text;
  return el;
}

export function renderSlicingList(items) {
  const label = document.getElementById("slicing-label");
  const el = document.getElementById("col-slicing");
  if (!el) return;
  const list = Array.isArray(items) ? items : [];
  const empty = list.length === 0;
  label?.classList.toggle("hidden", empty);
  el.classList.toggle("hidden", empty);
  el.innerHTML = "";
  for (const job of list) {
    const proj = job.project || "general";
    const pColor = projectColor(proj);
    const card = document.createElement("div");
    card.className = "wo-card slicing-card";
    card.dataset.projectSlug = proj;
    card.style.borderLeft = `3px solid ${pColor.accent}`;
    const head = document.createElement("div");
    head.className = "wo-head";
    const left = document.createElement("div");
    left.className = "wo-left";
    const projEl = makeSpan("wo-proj", proj);
    projEl.style.color = pColor.text;
    projEl.style.borderColor = pColor.border;
    projEl.style.background = pColor.bg;
    left.append(makeSpan("slicing-dot"), makeSpan("wo-id", "SLICING"), projEl);
    const sinceSec = job.active_since ?? (job.started_at ? Date.parse(job.started_at) / 1000 : null);
    head.append(left, buildTimerBadge(0, sinceSec, false));
    const title = document.createElement("div");
    title.className = "wo-title";
    title.textContent = job.title || "Scroll Spec";
    card.append(head, title);
    el.appendChild(card);
  }
}
