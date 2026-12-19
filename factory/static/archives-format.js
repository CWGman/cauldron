/** Formatting and filtering helpers shared across Archives cockpit modules. */

export function escHtml(val) {
  return String(val ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

export function fmtTokens(n) {
  const num = Number(n || 0);
  if (num >= 1_000_000) return `${(num / 1_000_000).toFixed(2)}M`;
  if (num >= 1_000) return `${(num / 1_000).toFixed(1)}k`;
  return String(Math.round(num));
}

export function fmtDuration(sec) {
  const s = Number(sec || 0);
  if (!s) return "—";
  if (s >= 3600) return `${Math.floor(s / 3600)}h ${Math.round((s % 3600) / 60)}m`;
  if (s >= 60) return `${Math.floor(s / 60)}m ${Math.round(s % 60)}s`;
  return `${s.toFixed(1)}s`;
}

export function fmtCost(kwh, rate) {
  const cost = Math.max(0, Number(kwh || 0)) * Math.max(0, Number(rate || 0));
  if (cost <= 0) return "$0.00";
  if (cost < 0.01) return `$${cost.toFixed(4)}`;
  return `$${cost.toFixed(2)}`;
}

export function fmtDate(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso).slice(0, 16);
  return d.toISOString().slice(0, 16).replace("T", " ");
}

export function scoreClass(score) {
  if (score === null || score === undefined) return "";
  if (score >= 85) return "score-high";
  if (score >= 70) return "score-mid";
  return "score-low";
}

export function isLightTheme() {
  return document.documentElement.dataset.theme === "light";
}

export function filterProjectGroups(rawProjects, { project, model, search }) {
  const q = (search || "").trim().toLowerCase();
  if (!project && !model && !q) return rawProjects;
  const out = [];
  for (const proj of rawProjects) {
    const orders = (proj.orders || []).filter((row) => {
      if (project && row.project !== project) return false;
      if (model && row.model !== model) return false;
      if (!q) return true;
      const hay = `${row.order_id} ${row.title} ${row.project} ${row.model} ${row.reviewer_model} ${row.checkpoint_commit}`.toLowerCase();
      return hay.includes(q);
    });
    if (!orders.length) continue;
    const woCount = orders.length;
    const clean = orders.filter((o) => Boolean(o.first_pass_clean)).length;
    const scores = orders.map((o) => o.score).filter((s) => typeof s === "number");
    out.push({
      project: proj.project,
      wo_count: woCount,
      slice_count: orders.reduce((acc, o) => acc + Number(o.slice_count || 0), 0),
      first_pass_pct: Number(((100 * clean) / woCount).toFixed(1)),
      avg_score: scores.length ? Number((scores.reduce((a, b) => a + b, 0) / scores.length).toFixed(1)) : null,
      total_tokens: orders.reduce((acc, o) => acc + Number(o.tokens || 0), 0),
      total_duration_s: Number(orders.reduce((acc, o) => acc + Number(o.duration_s || 0), 0).toFixed(2)),
      est_kwh: Number(orders.reduce((acc, o) => acc + Number(o.est_kwh || 0), 0).toFixed(6)),
      orders,
    });
  }
  return out;
}
