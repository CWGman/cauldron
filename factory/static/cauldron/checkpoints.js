/** Merged History table search, sorting, pagination, and state coordination. */

import { PAGE_SIZE, filterCheckpoints, sortCheckpoints } from "./checkpoints-query.js";
import { appendSliceRows, buildSavedRow, makeActionBtn } from "./checkpoints-rows.js";

const expandedSaved = new Set();
const tableState = {
  query: "",
  sortKey: "saved",
  sortDir: "desc",
  visibleLimit: PAGE_SIZE,
  lastState: null,
  lastCallbacks: null,
};

function rerenderCurrent() {
  if (tableState.lastState && tableState.lastCallbacks) {
    renderSavedCheckpoints(tableState.lastState, tableState.lastCallbacks);
  }
}

function updateSortHeaders() {
  document.querySelectorAll("#saved-panel th.saved-sort").forEach((th) => {
    const key = th.dataset.sort;
    const active = key === tableState.sortKey;
    th.classList.toggle("active-sort", active);
    th.setAttribute("aria-sort", active ? (tableState.sortDir === "asc" ? "ascending" : "descending") : "none");
    const ind = th.querySelector(".sort-ind");
    if (ind) ind.textContent = active ? (tableState.sortDir === "asc" ? "▲" : "▼") : "";
  });
}

export function wireSavedToggle() {
  const toggleBtn = document.getElementById("saved-toggle-btn");
  const bodyEl = document.getElementById("saved-body");
  if (toggleBtn && bodyEl) {
    toggleBtn.onclick = () => {
      const hide = !bodyEl.classList.contains("hidden");
      bodyEl.classList.toggle("hidden", hide);
      toggleBtn.textContent = hide ? "Show ▾" : "Hide ▴";
    };
  }
  const searchEl = document.getElementById("saved-search");
  if (searchEl) {
    searchEl.oninput = (e) => {
      tableState.query = e.target.value || "";
      tableState.visibleLimit = PAGE_SIZE;
      rerenderCurrent();
    };
  }
  document.querySelectorAll("#saved-panel th.saved-sort").forEach((th) => {
    const toggle = () => {
      const key = th.dataset.sort || "saved";
      if (tableState.sortKey === key) {
        tableState.sortDir = tableState.sortDir === "asc" ? "desc" : "asc";
      } else {
        tableState.sortKey = key;
        tableState.sortDir = (key === "saved" || key === "tokens") ? "desc" : "asc";
      }
      rerenderCurrent();
    };
    th.onclick = toggle;
    th.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(); } };
  });
  updateSortHeaders();
}

function renderPager(totalRows) {
  const pager = document.getElementById("saved-pager");
  if (!pager) return;
  pager.innerHTML = "";
  const remaining = Math.max(0, totalRows - tableState.visibleLimit);
  const canCollapse = tableState.visibleLimit > PAGE_SIZE && totalRows > PAGE_SIZE;
  if (!remaining && !canCollapse) {
    pager.classList.add("hidden");
    return;
  }
  pager.classList.remove("hidden");
  if (remaining > 0) {
    const moreBtn = makeActionBtn("btn btn-sm", `Show 10 more (${remaining} remaining)`, "Show next 10 merged Work Orders", () => {
      tableState.visibleLimit += PAGE_SIZE;
      rerenderCurrent();
    });
    moreBtn.id = "saved-show-more-btn";
    pager.appendChild(moreBtn);
  }
  if (canCollapse) {
    const colBtn = makeActionBtn("link-btn", "Collapse to 10", "Reset table back to 10 rows", () => {
      tableState.visibleLimit = PAGE_SIZE;
      rerenderCurrent();
    });
    colBtn.id = "saved-collapse-btn";
    pager.appendChild(colBtn);
  }
}

export function renderSavedCheckpoints(state, callbacks) {
  tableState.lastState = state;
  tableState.lastCallbacks = callbacks;
  const tbody = document.getElementById("saved-tbody");
  const countEl = document.getElementById("saved-count");
  if (!tbody) return;
  updateSortHeaders();
  const projFilter = document.getElementById("project-filter")?.value || "all";
  const allSaved = (state.orders && state.orders.saved) || [];
  const filtered = filterCheckpoints(allSaved, projFilter, tableState.query);
  const rows = sortCheckpoints(filtered, tableState.sortKey, tableState.sortDir);
  if (countEl) {
    countEl.textContent = tableState.query.trim()
      ? `${rows.length} of ${allSaved.length} merges`
      : `${rows.length} merge${rows.length === 1 ? "" : "s"}`;
  }
  tbody.innerHTML = "";
  if (!rows.length) {
    const emptyMsg = tableState.query.trim()
      ? "No merged Work Orders match your search."
      : 'No merged Work Orders yet. Click "Merge to main" on a Complete card to merge it here.';
    tbody.innerHTML = `<tr><td colspan="6" class="muted">${emptyMsg}</td></tr>`;
    renderPager(0);
    return;
  }
  for (const wo of rows.slice(0, tableState.visibleLimit)) {
    const isExpanded = expandedSaved.has(wo.id);
    tbody.appendChild(buildSavedRow(wo, {
      isExpanded,
      callbacks,
      onToggleExpand: () => {
        if (expandedSaved.has(wo.id)) expandedSaved.delete(wo.id);
        else expandedSaved.add(wo.id);
        renderSavedCheckpoints(state, callbacks);
      },
    }));
    if (isExpanded) appendSliceRows(tbody, wo.slices || []);
  }
  renderPager(rows.length);
}
