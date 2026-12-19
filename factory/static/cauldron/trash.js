/** Collapsed-by-default Trash Bin drawer rendering and Restore / Purge actions. */

import { purgeOrderApi, restoreOrderApi } from "./api.js";

function formatDeletedDate(iso) {
  if (!iso) return "—";
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return String(iso).slice(0, 10);
  return dt.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

function makeTrashBtn(cls, text, title, onclick) {
  const btn = document.createElement("button");
  btn.className = cls;
  btn.type = "button";
  btn.textContent = text;
  btn.title = title;
  btn.onclick = onclick;
  return btn;
}

function buildTrashRow(wo, { onRefresh }) {
  const tr = document.createElement("tr");
  tr.dataset.orderId = wo.id;

  const tdTitle = document.createElement("td");
  const strong = document.createElement("strong");
  strong.textContent = wo.title || wo.id;
  const sub = document.createElement("div");
  sub.className = "muted trash-sub";
  sub.textContent = wo.deleted_from ? `${wo.id} · from ${wo.deleted_from}` : wo.id;
  tdTitle.append(strong, sub);

  const tdProj = document.createElement("td");
  const pill = document.createElement("span");
  pill.className = "pill";
  pill.textContent = wo.project || "general";
  tdProj.appendChild(pill);

  const tdDate = document.createElement("td");
  tdDate.className = "muted";
  tdDate.textContent = formatDeletedDate(wo.deleted_at);
  if (wo.deleted_at) tdDate.title = wo.deleted_at;

  const tdAct = document.createElement("td");
  const actions = document.createElement("div");
  actions.className = "trash-actions";
  actions.appendChild(makeTrashBtn("btn btn-sm", "↺ Restore", "Restore Work Order back to Drafts", async () => {
    const { ok, data } = await restoreOrderApi(wo.id);
    if (!ok) return alert(data.error || "Restore failed");
    onRefresh();
  }));
  actions.appendChild(makeTrashBtn("btn btn-sm warn", "Purge", "Permanently delete Work Order and its wo/<id> branch", async () => {
    if (!window.confirm(`Permanently purge ${wo.id} and delete its git branch? This cannot be undone.`)) return;
    const { ok, data } = await purgeOrderApi(wo.id);
    if (!ok) return alert(data.error || "Purge failed");
    onRefresh();
  }));
  tdAct.appendChild(actions);

  tr.append(tdTitle, tdProj, tdDate, tdAct);
  return tr;
}

export function renderTrashBin(state, callbacks) {
  const summary = document.getElementById("trash-summary");
  const tbody = document.getElementById("trash-tbody");
  if (!tbody) return;
  const projFilter = document.getElementById("project-filter")?.value || "";
  const allTrash = Array.isArray(state.trash) ? state.trash : [];
  const rows = projFilter ? allTrash.filter((w) => (w.project || "general") === projFilter) : allTrash;
  if (summary) summary.textContent = `Trash (${rows.length})`;
  tbody.innerHTML = "";
  if (!rows.length) {
    tbody.innerHTML = '<tr><td colspan="4" class="muted">Trash is empty.</td></tr>';
    return;
  }
  for (const wo of rows) tbody.appendChild(buildTrashRow(wo, callbacks));
}
