/** Pure filter, sort, token, and timestamp helpers for Cauldron Merged History. */

export const PAGE_SIZE = 10;

export function totalOrderTokens(wo) {
  return Object.values(wo.worker_tokens || {}).reduce((sum, val) => sum + (Number(val) || 0), 0);
}

function savedTimestampMs(wo) {
  const raw = wo.completed_at || wo.started_at || wo.created_at || "";
  const ms = Date.parse(raw);
  return Number.isFinite(ms) ? ms : 0;
}

export function formatSavedTime(wo) {
  const ms = savedTimestampMs(wo);
  if (!ms) return "";
  const d = new Date(ms);
  return d.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

export function filterCheckpoints(allSaved, projFilter, query) {
  const byProj = !projFilter || projFilter === "all"
    ? allSaved
    : allSaved.filter((w) => (w.project || "general") === projFilter);
  const needle = (query || "").trim().toLowerCase();
  if (!needle) return byProj;
  return byProj.filter((w) => {
    const hay = `${w.title || ""} ${w.id || ""} ${w.project || "general"} ${w.checkpoint_commit || ""}`.toLowerCase();
    return hay.includes(needle);
  });
}

export function sortCheckpoints(rows, sortKey, sortDir) {
  const dir = sortDir === "asc" ? 1 : -1;
  return [...rows].sort((a, b) => {
    let cmp = 0;
    if (sortKey === "title") {
      cmp = (a.title || a.id || "").localeCompare(b.title || b.id || "", undefined, { sensitivity: "base" });
    } else if (sortKey === "project") {
      cmp = (a.project || "general").localeCompare(b.project || "general", undefined, { sensitivity: "base" });
    } else if (sortKey === "tokens") {
      cmp = totalOrderTokens(a) - totalOrderTokens(b);
    } else {
      cmp = savedTimestampMs(a) - savedTimestampMs(b);
    }
    if (cmp === 0) cmp = (a.id || "").localeCompare(b.id || "");
    return cmp * dir;
  });
}
