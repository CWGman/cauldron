/** Row and action-button builders for Cauldron Merged History table. */

import {
  buildTimerBadge,
  deleteOrderApi,
  fmtTokens,
  loadCheckpointApi,
  reopenOrderApi,
  store,
} from "./api.js";
import { formatSavedTime, totalOrderTokens } from "./checkpoints-query.js";
import { projectColor } from "../shared/project-colors.js";

export function makeActionBtn(cls, text, title, onclick, disabled = false) {
  const btn = document.createElement("button");
  btn.className = cls;
  btn.type = "button";
  btn.textContent = text;
  btn.title = title;
  btn.disabled = disabled;
  if (!disabled && onclick) btn.onclick = onclick;
  return btn;
}

function buildSavedActions(wo, { onSelect, onRefresh, onRevert }) {
  const wrap = document.createElement("div");
  wrap.className = "saved-actions";
  wrap.appendChild(makeActionBtn("btn btn-sm", "Inspect", "View diff, telemetry, and original spec", () => {
    onSelect(wo.id, true);
  }));
  if (wo.checkpoint_commit) {
    const missing = wo.project_exists === false;
    wrap.appendChild(makeActionBtn(
      "btn btn-sm",
      "↺ Revert to Commit",
      missing ? "Project files removed from disk" : "Create a new commit on main restoring this commit's state (non-destructive)",
      async () => {
        const msg = `Revert ${wo.project || "project"} on main back to commit ${wo.checkpoint_commit} ("${wo.title || wo.id}")?\n\nThis is non-destructive: it creates a new commit on main restoring that commit's state while preserving full Git history.`;
        if (!confirm(msg)) return;
        const { ok, data } = await loadCheckpointApi(wo.id);
        if (!ok) return alert(data.error || "Revert to commit failed");
        alert(`Reverted main to commit ${data.restored_from} (new HEAD: ${data.head_commit}).`);
      },
      missing,
    ));
  }
  wrap.appendChild(makeActionBtn("btn btn-sm", "Re-open Draft", "Move this Work Order back into Drafts", async () => {
    const { ok } = await reopenOrderApi(wo.id);
    if (!ok) return alert("Re-open Draft failed");
    onRefresh();
  }));
  wrap.appendChild(makeActionBtn("btn btn-sm btn-danger history-dismiss-btn", "×", "Remove entry from history list (does not alter Git)", async () => {
    if (!confirm(`Move merged record ${wo.id} to Trash? (Your project Git history stays intact.)`)) return;
    const { ok } = await deleteOrderApi(wo.id);
    if (!ok) return alert("Delete failed");
    if (store.selectedOrderId === wo.id) onRevert?.(wo.id);
    onRefresh();
  }));
  return wrap;
}

export function appendSliceRows(tbody, slices) {
  slices.forEach((sl, idx) => {
    const tr = document.createElement("tr");
    tr.className = "saved-slice-row";
    const tdBlank = document.createElement("td");
    const tdLabel = document.createElement("td");
    tdLabel.colSpan = 3;
    tdLabel.textContent = `↳ ${idx + 1}/${slices.length} ${sl.title || sl.id}`;
    const tdTok = document.createElement("td");
    tdTok.textContent = `${fmtTokens(sl.tokens || 0)} tok`;
    const tdEnd = document.createElement("td");
    tr.append(tdBlank, tdLabel, tdTok, tdEnd);
    tbody.appendChild(tr);
  });
}

export function buildSavedRow(wo, { isExpanded, onToggleExpand, callbacks }) {
  const slices = wo.slices || [];
  const slug = wo.project || "general";
  const pColor = projectColor(slug);
  const tr = document.createElement("tr");
  tr.dataset.orderId = wo.id;
  tr.dataset.projectSlug = slug;
  tr.style.borderLeft = `3px solid ${pColor.accent}`;

  const tdExp = document.createElement("td");
  if (slices.length) {
    tdExp.appendChild(makeActionBtn("link-btn", isExpanded ? "▾" : "▸", "Expand or collapse slices", onToggleExpand));
  }

  const tdTitle = document.createElement("td");
  const strong = document.createElement("strong");
  strong.textContent = wo.title || wo.id;
  const sub = document.createElement("div");
  sub.className = "muted saved-sub";
  const idSpan = document.createElement("span");
  idSpan.textContent = wo.id;
  sub.append(idSpan, buildTimerBadge(wo.active_seconds, null, true));
  tdTitle.append(strong, sub);

  const tdProj = document.createElement("td");
  const pill = document.createElement("span");
  pill.className = "pill";
  pill.textContent = slug;
  pill.style.color = pColor.text;
  pill.style.borderColor = pColor.border;
  pill.style.background = pColor.bg;
  tdProj.appendChild(pill);

  const tdCommit = document.createElement("td");
  const savedTime = formatSavedTime(wo);
  const sha = (wo.checkpoint_commit || "").trim();
  if (sha) {
    const code = document.createElement("code");
    code.className = "commit-sha";
    code.textContent = sha;
    tdCommit.appendChild(code);
    if (savedTime) {
      const meta = document.createElement("div");
      meta.className = "muted saved-sub";
      meta.textContent = savedTime;
      tdCommit.appendChild(meta);
    }
  } else {
    tdCommit.textContent = "—";
    tdCommit.className = "muted";
  }
  tdCommit.title = savedTime ? `Merged ${savedTime}` : (wo.completed_at || "Git commit on main");

  const tdTok = document.createElement("td");
  tdTok.textContent = `${fmtTokens(totalOrderTokens(wo))} tok`;

  const tdAct = document.createElement("td");
  tdAct.appendChild(buildSavedActions(wo, callbacks));
  tr.append(tdExp, tdTitle, tdProj, tdCommit, tdTok, tdAct);
  return tr;
}
