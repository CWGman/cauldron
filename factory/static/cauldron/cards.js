/** Work Order card, header badges, and nested slice rendering for Cauldron. */

import {
  TERMINAL_STAGES,
  buildTimerBadge,
  fmtTokens,
  renameOrderApi,
  startOrderApi,
  store,
} from "./api.js";
import { buildRightHeader, makeBtn, makeEl } from "./card-actions.js";
import { formatCostTooltip, formatSliceCostTooltip } from "../shared/cost-tooltip.js";
import { projectColor } from "../shared/project-colors.js";

function buildTokenBadge(wo) {
  const wt = wo.worker_tokens;
  if (!wt) return null;
  const total = (Number(wt.scroll) || 0) + (Number(wt.lead_dev) || 0)
    + (Number(wt.coder) || 0) + (Number(wt.reviewer) || 0);
  const badge = makeEl("span", "wo-tok", `${fmtTokens(total)} tok`);
  const baseTip = `Attempt tokens — Scroll: ${fmtTokens(wt.scroll)} -> Lead Dev: ${fmtTokens(wt.lead_dev)} -> Coder: ${fmtTokens(wt.coder)} -> Reviewer: ${fmtTokens(wt.reviewer)}`;
  const costTip = formatCostTooltip(wo.cost);
  badge.title = costTip ? `${baseTip}\n${costTip}` : baseTip;
  return badge;
}

function toggleGatesPopover(anchorBtn) {
  const pop = document.getElementById("gates-popover");
  const rect = anchorBtn.getBoundingClientRect();
  pop.style.top = `${Math.round(rect.bottom + 6)}px`;
  pop.style.left = `${Math.round(Math.min(rect.left, window.innerWidth - 236))}px`;
  pop.style.right = "auto";
  pop.classList.toggle("hidden");
}

function buildLeftHeader(wo, elId, pColor, onRefresh) {
  const left = makeEl("div", "wo-left");
  left.appendChild(makeEl("span", "wo-id", wo.id));

  const projEl = makeEl("span", "wo-proj", wo.project || "general");
  projEl.style.color = pColor.text;
  projEl.style.borderColor = pColor.border;
  projEl.style.background = pColor.bg;
  left.appendChild(projEl);

  const tokEl = buildTokenBadge(wo);
  if (tokEl) left.appendChild(tokEl);
  const frozen = TERMINAL_STAGES.has(wo.status) || elId === "col-complete" || elId === "col-failed"
    || elId === "col-draft" || elId === "col-queue" || Boolean(store.lastState?.paused);
  left.appendChild(buildTimerBadge(wo.active_seconds, wo.active_since, frozen));

  left.appendChild(makeBtn("wo-act", "✎", "Rename Work Order", async (e) => {
    e.stopPropagation();
    const title = prompt(`Rename ${wo.id}:`, wo.title || "");
    if (!title || !title.trim()) return;
    const { ok, data } = await renameOrderApi(wo.id, title.trim());
    if (!ok) return alert(data.error || "Rename failed");
    onRefresh();
  }));

  const gatesBtn = makeBtn("wo-act", "Gates ▾", "Coder Safety Gates", (e) => {
    e.stopPropagation();
    toggleGatesPopover(gatesBtn);
  });
  left.appendChild(gatesBtn);

  if (elId === "col-draft") {
    left.appendChild(makeBtn("wo-act go", "▶ Start", "Queue this Work Order for Coder (max 10 queued)", async (e) => {
      e.stopPropagation();
      const { ok, data } = await startOrderApi(wo.id);
      if (!ok) return alert(data.error || "Could not start Work Order");
      onRefresh();
    }));
  }
  return left;
}

function buildSliceList(slices) {
  const list = makeEl("div", "wo-slices");
  slices.forEach((sl, idx) => {
    const st = sl.status || "pending";
    const step = `${idx + 1}/${slices.length}`;
    const title = (sl.title || sl.id || `Slice ${idx + 1}`).replace(/\s+/g, " ").trim();
    const files = sl.target_files?.length ? sl.target_files.join(", ") : "none";
    const tokLabel = `${fmtTokens(sl.tokens || 0)} tok`;
    const row = makeEl("div", `wo-slice status-${st}`);
    row.title = `${step} · ${title} | Files: ${files} | Status: ${st} (${tokLabel})`;
    const leftS = makeEl("span", "wo-slice-left");
    leftS.append(makeEl("span", `slice-dot status-${st}`), makeEl("span", "slice-step", step), makeEl("span", "slice-title", title));
    const tokS = makeEl("span", "slice-tok", tokLabel);
    const slCostTip = formatSliceCostTooltip(sl.cost, step);
    tokS.title = slCostTip || `Estimated tokens used by slice ${step}`;
    row.append(leftS, tokS);
    list.appendChild(row);
  });
  return list;
}

function buildQueueBadges(wo, elId) {
  if (elId !== "col-queue") return null;
  const blocker = wo.blocked_by;
  const isJit = Boolean(wo.pending_slice);
  if (!blocker && !isJit) return null;
  const row = makeEl("div", "wo-queue-badges");
  if (blocker) {
    const isFailed = blocker.stage === "failed";
    const isParked = blocker.reason === "blocked_by_parked" || blocker.stage === "draft";
    const label = isFailed
      ? `Paused · ${blocker.order_id} Failed`
      : isParked
        ? `Paused · ${blocker.order_id} Parked`
        : `Waiting on ${blocker.order_id}`;
    const pill = makeEl("span", `wo-queue-pill ${(isFailed || isParked) ? "blocked-failed" : "blocked-wait"}`, label);
    const parkDetail = blocker.parked_reason ? `: ${blocker.parked_reason}` : "";
    pill.title = isFailed
      ? `Project lane paused because ${blocker.order_id} failed. Fix, revert, or delete it to resume.`
      : isParked
        ? `Project lane paused because ${blocker.order_id} parked on error${parkDetail}. Resume & merge, revert, or delete it to continue.`
        : `Serial project lane — waiting on ${blocker.order_id} (${blocker.stage})`;
    row.appendChild(pill);
  }
  if (isJit) {
    const jit = makeEl("span", "wo-queue-pill jit-pending", "Pending Slice (JIT)");
    jit.title = "Lead Dev will slice this Work Order against fresh repo code right before Coder starts";
    row.appendChild(jit);
  }
  return row;
}

export function fillList(elId, items, { onSelect, onRefresh, onRevert }) {
  const el = document.getElementById(elId);
  el.innerHTML = "";
  if (!items || items.length === 0) {
    el.innerHTML = '<div class="empty-lane">No active orders</div>';
    return;
  }
  items.forEach((wo, idx) => {
    const slug = wo.project || "general";
    const pColor = projectColor(slug);
    const card = makeEl("div", "wo-card" + (wo.id === store.selectedOrderId ? " selected" : ""));
    card.dataset.orderId = wo.id;
    card.dataset.projectSlug = slug;
    card.style.borderLeft = `3px solid ${pColor.accent}`;
    const head = makeEl("div", "wo-head");
    head.append(
      buildLeftHeader(wo, elId, pColor, onRefresh),
      buildRightHeader(wo, elId, { idx, total: items.length, onRefresh, onRevert }),
    );
    card.append(head, makeEl("div", "wo-title", wo.title));
    const qBadges = buildQueueBadges(wo, elId);
    if (qBadges) card.appendChild(qBadges);

    if (wo.goal && wo.goal.trim() && wo.goal.trim() !== (wo.title || "").trim()) {
      card.appendChild(makeEl("div", "wo-goal", wo.goal.replace(/\s+/g, " ").trim()));
    }
    card.onclick = () => onSelect(wo.id, true);
    if (Array.isArray(wo.slices) && wo.slices.length > 0) card.appendChild(buildSliceList(wo.slices));
    el.appendChild(card);
  });
}
