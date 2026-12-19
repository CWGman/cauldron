/** Shared turn-log entry renderer for live Coder Reasoning Output and WO modal. */

import { fmtTokens } from "./api.js";
import { formatCostTooltip } from "../shared/cost-tooltip.js";

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function formatLogTimestamp(raw) {
  if (!raw) return "";
  const dt = new Date(raw);
  if (Number.isNaN(dt.getTime())) return String(raw);
  const mon = MONTHS[dt.getMonth()];
  const day = dt.getDate();
  const hh = String(dt.getHours()).padStart(2, "0");
  const mm = String(dt.getMinutes()).padStart(2, "0");
  const ss = String(dt.getSeconds()).padStart(2, "0");
  return `${mon} ${day}, ${hh}:${mm}:${ss}`;
}

function makeSpan(cls, text, title = "") {
  const el = document.createElement("span");
  el.className = cls;
  el.textContent = text;
  if (title) el.title = title;
  return el;
}

function buildLogRow(entry) {
  const row = document.createElement("span");
  row.className = "log-entry";
  const role = String(entry?.role || "system").toLowerCase();
  const act = String(entry?.action || "").toLowerCase();

  const head = document.createElement("span");
  head.className = "log-head";

  const left = document.createElement("span");
  left.className = "log-head-left";
  left.appendChild(makeSpan(`log-badge role-${role} act-${act}`, `[${role.toUpperCase()}]`));
  if (act) left.appendChild(makeSpan("log-action", `(${act})`));

  const meta = document.createElement("span");
  meta.className = "log-meta";

  const sliceRaw = entry?.slice ?? entry?.metrics?.slice ?? null;
  if (sliceRaw) {
    const sliceText = String(sliceRaw).trim();
    const label = /^slice\b/i.test(sliceText) ? sliceText : `Slice ${sliceText}`;
    meta.appendChild(makeSpan("log-meta-pill log-slice", label, `Slice: ${sliceText}`));
  }

  const tokRaw = Number(entry?.tokens ?? entry?.metrics?.tokens ?? 0);
  if (Number.isFinite(tokRaw) && tokRaw > 0) {
    const costTip = formatCostTooltip(entry?.cost);
    const tokTitle = costTip ? `${tokRaw} tokens · ${costTip}` : `${tokRaw} tokens`;
    meta.appendChild(makeSpan("log-meta-pill log-tokens", `${fmtTokens(tokRaw)} tok`, tokTitle));
  }

  const modelRaw = entry?.model ?? entry?.served_model ?? entry?.metrics?.served_model ?? entry?.metrics?.model ?? "";
  const modelText = String(modelRaw || "").trim();
  if (modelText) {
    meta.appendChild(makeSpan("log-meta-pill log-model", modelText, `Model: ${modelText}`));
  }

  const tsText = formatLogTimestamp(entry?.timestamp);
  if (tsText) {
    meta.appendChild(makeSpan("log-time", tsText, String(entry.timestamp)));
  }

  head.append(left, meta);

  const body = makeSpan("log-body", entry?.summary || "");
  row.append(head, body);
  return row;
}

export function renderLogEntries(container, logs, emptyText = "No turn logs yet.") {
  if (!container) return;
  container.textContent = "";
  const list = Array.isArray(logs) ? logs : [];
  if (list.length === 0) {
    container.textContent = emptyText;
    return;
  }
  for (const entry of list) container.appendChild(buildLogRow(entry));
}
