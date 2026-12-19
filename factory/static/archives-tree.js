/** 3-level Project -> WO -> Slice tree renderer and Inspect details modal for Archives. */

import { escHtml, fmtCost, fmtDate, fmtDuration, fmtTokens, scoreClass } from "./archives-format.js";
import { projectColor } from "./shared/project-colors.js";

function renderSliceRows(slices) {
  if (!slices.length) return "";
  return `<div class="wo-slices-list">${slices.map((sl) => {
    const pct = Math.max(0, Math.min(100, Number(sl.pct_of_wo || 0)));
    const verdict = String(sl.verdict || "—");
    const vCls = verdict.toUpperCase() === "APPROVE" ? "verdict-approve" : (verdict.toUpperCase() === "REJECT" ? "verdict-reject" : "");
    return `<div class="tree-slice" data-slice-id="${escHtml(sl.id)}">
      <div><strong>${escHtml(sl.title || sl.id)}</strong></div>
      <div>${sl.target_file ? `<span class="mono-chip">${escHtml(sl.target_file)}</span>` : '<span class="wo-sub">—</span>'}</div>
      <div class="slice-tok-wrap">
        <div class="pct-bar" title="${pct}% of WO tokens"><div class="pct-fill" style="width:${pct}%"></div></div>
        <span class="slice-tok-text">${escHtml(fmtTokens(sl.tokens))} (${pct}%)</span>
      </div>
      <div class="num">${escHtml(fmtDuration(sl.duration_s))}</div>
      <div class="num">${Number(sl.retries || 0)} ret</div>
      <div><span class="badge ${vCls}">${escHtml(verdict)}</span></div>
    </div>`;
  }).join("")}</div>`;
}

function renderOrderNode(wo, pColor, { expandedOrders, kwhRate }) {
  const slices = Array.isArray(wo.slices) ? wo.slices : [];
  const isOpen = expandedOrders.has(wo.order_id);
  const sha = wo.checkpoint_commit ? String(wo.checkpoint_commit).slice(0, 8) : "—";
  const sc = typeof wo.score === "number" ? `<span class="badge ${scoreClass(wo.score)}">${wo.score}</span>` : "—";
  const toggleBtn = slices.length
    ? `<button class="tree-slice-toggle" type="button" data-order-id="${escHtml(wo.order_id)}" aria-expanded="${isOpen}" title="Expand slices">${isOpen ? "▾" : "▸"}</button>`
    : '<span class="tree-toggle-placeholder"></span>';
  const sub = [wo.order_id, wo.status, slices.length ? `${slices.length} slices` : ""].filter(Boolean).join(" · ");
  return `<div class="wo-group" data-order-id="${escHtml(wo.order_id)}">
    <div class="tree-wo" data-order-id="${escHtml(wo.order_id)}" data-project-slug="${escHtml(wo.project)}" style="border-left-color:${pColor.accent}">
      <div>${toggleBtn}</div>
      <div>${escHtml(fmtDate(wo.saved_at))}</div>
      <div><span class="wo-title">${escHtml(wo.title || wo.order_id)}</span><span class="wo-sub">${escHtml(sub)}</span></div>
      <div>${escHtml(wo.model || "—")}</div>
      <div class="num">${sc}</div>
      <div class="num">${Number(wo.review_loops || 0)}</div>
      <div class="num" title="${Number(wo.tokens || 0).toLocaleString()} tokens">${escHtml(fmtTokens(wo.tokens))}</div>
      <div class="num">${escHtml(fmtDuration(wo.duration_s))}</div>
      <div class="num cost-cell" data-kwh="${Number(wo.est_kwh || 0)}">${escHtml(fmtCost(wo.est_kwh, kwhRate))}</div>
      <div><span class="sha" title="${escHtml(wo.checkpoint_commit || "")}">${escHtml(sha)}</span></div>
      <div><button class="btn btn-sm inspect-wo-btn" type="button" data-order-id="${escHtml(wo.order_id)}">Inspect</button></div>
    </div>
    ${isOpen ? renderSliceRows(slices) : ""}
  </div>`;
}

export function renderArchivesTree(projects, { expandedProjects, expandedOrders, kwhRate, forceExpand, hasAnyItems, onToggleProject, onToggleOrder, onInspect }) {
  const host = document.getElementById("archives-tree");
  if (!host) return;
  if (!projects.length) {
    const msg = hasAnyItems
      ? "No archived Work Orders match the active filters."
      : "No shipped or completed Work Orders archived yet.";
    host.innerHTML = `<div class="empty-cell">${escHtml(msg)}</div>`;
    return;
  }
  host.innerHTML = projects.map((proj) => {
    const slug = proj.project || "general";
    const pc = projectColor(slug);
    const isOpen = forceExpand || expandedProjects.has(slug);
    const scoreBadge = typeof proj.avg_score === "number"
      ? `<span class="badge ${scoreClass(proj.avg_score)}">${proj.avg_score.toFixed(1)}</span>`
      : "—";
    const ordersHtml = isOpen
      ? `<div class="project-orders">
          <div class="tree-wo tree-wo-head">
            <div></div><div>Date</div><div>Title</div><div>Model</div><div class="num">Score</div>
            <div class="num">Loops</div><div class="num">Tokens</div><div class="num">Duration</div>
            <div class="num">Est. Cost</div><div>Commit</div><div>Action</div>
          </div>
          ${proj.orders.map((wo) => renderOrderNode(wo, pc, { expandedOrders, kwhRate })).join("")}
        </div>`
      : "";
    return `<section class="tree-project" data-project-slug="${escHtml(slug)}">
      <div class="project-row" data-project-slug="${escHtml(slug)}" style="border-left-color:${pc.accent}">
        <div class="project-left">
          <button class="tree-toggle" type="button" data-project-slug="${escHtml(slug)}" aria-expanded="${isOpen}" title="Expand project">${isOpen ? "▾" : "▸"}</button>
          <span class="project-slug-pill" style="color:${pc.text};border-color:${pc.border};background:${pc.bg}">${escHtml(slug)}</span>
        </div>
        <div class="project-stats">
          <span class="pstat"><b>${proj.wo_count}</b> WOs</span>
          <span class="pstat"><b>${proj.slice_count}</b> slices</span>
          <span class="pstat">1st-Pass <b>${proj.first_pass_pct}%</b></span>
          <span class="pstat">Score ${scoreBadge}</span>
          <span class="pstat"><b>${escHtml(fmtTokens(proj.total_tokens))}</b> tok</span>
          <span class="pstat"><b>${escHtml(fmtDuration(proj.total_duration_s))}</b></span>
          <span class="pstat">Est. <b class="cost-cell" data-kwh="${Number(proj.est_kwh || 0)}">${escHtml(fmtCost(proj.est_kwh, kwhRate))}</b></span>
        </div>
      </div>
      ${ordersHtml}
    </section>`;
  }).join("");

  host.querySelectorAll(".project-row").forEach((row) => {
    row.onclick = () => onToggleProject(row.dataset.projectSlug);
  });
  host.querySelectorAll(".tree-slice-toggle").forEach((btn) => {
    btn.onclick = (e) => { e.stopPropagation(); onToggleOrder(btn.dataset.orderId); };
  });
  host.querySelectorAll(".inspect-wo-btn").forEach((btn) => {
    btn.onclick = (e) => { e.stopPropagation(); onInspect(btn.dataset.orderId); };
  });
}

function setInspectTab(tab) {
  document.querySelectorAll("#archives-inspect-dialog .inspect-tabs .seg-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tab);
  });
  for (const name of ["overview", "slices", "logs", "raw"]) {
    document.getElementById(`inspect-pane-${name}`)?.classList.toggle("hidden", name !== tab);
  }
}

export async function openInspectModal(order, kwhRate) {
  const dlg = document.getElementById("archives-inspect-dialog");
  if (!dlg || !order) return;
  const pc = projectColor(order.project || "general");
  document.getElementById("inspect-title").textContent = `${order.order_id} — ${order.title || "Work Order"}`;
  const pill = document.getElementById("inspect-project-pill");
  pill.textContent = order.project || "general";
  pill.style.color = pc.text;
  pill.style.borderColor = pc.border;
  pill.style.background = pc.bg;

  const pills = [
    `Model: ${order.model || "—"}`,
    order.reviewer_model ? `Reviewer: ${order.reviewer_model}` : null,
    `Verdict: ${order.verdict || "—"}`,
    `Score: ${order.score ?? "—"}`,
    `Tokens: ${fmtTokens(order.tokens)}`,
    `Duration: ${fmtDuration(order.duration_s)}`,
    `Est. Cost: ${fmtCost(order.est_kwh, kwhRate)} (${Number(order.est_kwh || 0).toFixed(4)} kWh)`,
    order.checkpoint_commit ? `Commit: ${order.checkpoint_commit.slice(0, 8)}` : null,
  ].filter(Boolean);
  document.getElementById("inspect-meta-pills").innerHTML = pills.map((p) => `<span class="pill">${escHtml(p)}</span>`).join("");

  document.getElementById("inspect-pane-overview").innerHTML = `
    <div class="inspect-section"><h4>Goal / Spec</h4><p class="inspect-text">${escHtml(order.goal || "(No spec recorded)")}</p></div>
    <div class="inspect-section"><h4>Summary</h4><p class="inspect-text">${escHtml(order.action_summary || "(No summary recorded)")}</p></div>`;
  document.getElementById("inspect-pane-slices").innerHTML = order.slices?.length
    ? renderSliceRows(order.slices)
    : '<div class="empty-cell">No slices recorded for this Work Order.</div>';
  document.getElementById("inspect-pane-logs").innerHTML = '<div class="empty-cell">Loading turn log...</div>';
  document.getElementById("inspect-pane-raw").textContent = JSON.stringify(order, null, 2);

  setInspectTab("overview");
  if (!dlg.open) dlg.showModal();

  try {
    const res = await fetch(`/api/order/${encodeURIComponent(order.order_id)}`);
    if (!res.ok) return;
    const details = await res.json();
    const logs = Array.isArray(details.logs) ? details.logs : [];
    document.getElementById("inspect-pane-logs").innerHTML = logs.length
      ? logs.map((l) => {
        const mod = l.model || l.metrics?.served_model || "";
        return `<div class="turn-row"><div class="turn-meta">[${escHtml(l.role || "system")}] ${escHtml(l.action || "")} · ${escHtml(fmtDate(l.timestamp))} · ${escHtml(fmtTokens(l.tokens || 0))} tok${mod ? ` · ${escHtml(mod)}` : ""}</div><div>${escHtml(l.summary || "")}</div></div>`;
      }).join("")
      : '<div class="empty-cell">No turn log entries recorded.</div>';
    if (details.telemetry) {
      document.getElementById("inspect-pane-raw").textContent = JSON.stringify(details.telemetry, null, 2);
    }
  } catch { /* offline fallback keeps order metadata visible */ }
}

export function wireInspectModal() {
  const dlg = document.getElementById("archives-inspect-dialog");
  if (!dlg) return;
  document.getElementById("inspect-close-btn").onclick = () => dlg.close();
  dlg.querySelectorAll(".inspect-tabs .seg-btn").forEach((btn) => {
    btn.onclick = () => setInspectTab(btn.dataset.tab);
  });
  dlg.addEventListener("click", (e) => {
    if (e.target !== dlg) return;
    const r = dlg.getBoundingClientRect();
    if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) dlg.close();
  });
}
