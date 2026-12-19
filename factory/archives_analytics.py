"""Archives analytics helpers: power/kWh estimation, slice enrichment, project rollups, and timing KPIs."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from factory.archives_efficiency import (  # noqa: F401 (re-export)
    build_model_efficiency_report,
    extract_reviewer_turn_records,
    read_reviewer_turns_from_log,
)
from factory.archives_models import canonicalize_model_id  # noqa: F401 (re-export)
from factory.archives_reviewer_logs import (  # noqa: F401 (re-export)
    extract_role_power,
    extract_turn_power_fields,
)
from factory.archives_timing import build_timing_and_sparkline, extract_date_key  # noqa: F401 (re-export)
from factory.power_sampler import fallback_watts_for_model

DEFAULT_LOCAL_WATTS = 280.0
_RETRY_ACTIONS = {"gate_fail", "preview_gate", "retry", "reject", "ruff_fail", "pytest_fail"}


def _numeric_or_none(val: Any) -> float | None:
    return None if isinstance(val, bool) or not isinstance(val, (int, float)) else max(0.0, float(val))


def resolve_avg_watts_info(order: dict[str, Any], meta: dict[str, Any], ev: dict[str, Any], coder_model: str) -> tuple[float, bool]:
    """Resolve (avg_watts, watts_measured) using recorded watts, else model-aware fallback (330W/280W/0W)."""
    extra = meta.get("extra") if isinstance(meta.get("extra"), dict) else {}
    for src in (order, meta, extra, ev):
        if (val := _numeric_or_none(src.get("avg_watts"))) is not None:
            flag = src.get("watts_measured")
            return round(val, 2), (True if flag is None else bool(flag))
    if extra.get("same_family_review") or ev.get("cloud_only"):
        return 0.0, False
    if coder_model:
        return fallback_watts_for_model(coder_model), False
    return DEFAULT_LOCAL_WATTS, False


def compute_est_kwh(avg_watts: float, duration_s: float) -> float:
    """Compute estimated energy consumption in kWh from watts and duration in seconds."""
    if avg_watts <= 0 or duration_s <= 0:
        return 0.0
    return round((avg_watts / 1000.0) * (duration_s / 3600.0), 6)


def _turn_tokens_by_role(turns: list[dict[str, Any]]) -> dict[str, int]:
    totals = {"lead_dev": 0, "coder": 0, "reviewer": 0}
    for row in turns:
        role = str(row.get("role") or "")
        if role in totals:
            totals[role] += max(0, int(row.get("tokens") or 0))
    return totals


def extract_role_tokens(
    meta: dict[str, Any], ev: dict[str, Any], turns: list[dict[str, Any]], total_tokens: int
) -> dict[str, int]:
    """Return per-role token breakdown {'lead_dev', 'coder', 'reviewer'} for an archived order."""
    extra = meta.get("extra") if isinstance(meta.get("extra"), dict) else {}
    wt = extra.get("worker_tokens") if isinstance(extra.get("worker_tokens"), dict) else {}
    turn_tok = _turn_tokens_by_role(turns)
    ld = meta.get("lead_dev") if isinstance(meta.get("lead_dev"), dict) else {}
    rv = meta.get("reviewer") if isinstance(meta.get("reviewer"), dict) else {}
    lead_tok = int(ld.get("tokens") or wt.get("lead_dev") or ev.get("lead_dev_tokens") or turn_tok["lead_dev"] or 0)
    rev_tok = int(wt.get("reviewer") or rv.get("tokens") or ev.get("reviewer_tokens") or turn_tok["reviewer"] or 0)
    raw_coder = int(wt.get("coder") or 0)
    if raw_coder <= 0:
        p_c = int(meta.get("prompt_tokens") or 0) + int(meta.get("completion_tokens") or 0)
        raw_coder = p_c or turn_tok["coder"] or max(0, total_tokens - lead_tok - rev_tok)
    return {"lead_dev": max(0, lead_tok), "coder": max(0, raw_coder), "reviewer": max(0, rev_tok)}


def _lead_dev_row_model(line: str) -> str:
    try:
        row = json.loads(line)
    except ValueError:
        return ""
    if not isinstance(row, dict) or str(row.get("role") or "").strip().strip("[]").lower() != "lead_dev":
        return ""
    metrics = row.get("metrics") if isinstance(row.get("metrics"), dict) else {}
    return str(row.get("model") or metrics.get("served_model") or "").strip()


def lead_dev_model_from_log(log_path: Path) -> str:
    """Return the `model` of the first [LEAD_DEV] entry in meta/<id>_log.jsonl that names one, else ''."""
    try:
        lines = log_path.read_text(encoding="utf-8").splitlines() if log_path.is_file() else []
    except OSError:
        return ""
    return next((model for line in lines if line.strip() and (model := _lead_dev_row_model(line))), "")


def backfill_lead_dev_model(meta: dict[str, Any], log_path: Path) -> dict[str, Any]:
    """Fill an empty historical `lead_dev.model` from the first [LEAD_DEV] turn-log entry (in memory only)."""
    ld = meta.get("lead_dev") if isinstance(meta.get("lead_dev"), dict) else {}
    if str(ld.get("model") or "").strip():
        return meta
    model = lead_dev_model_from_log(log_path)
    return {**meta, "lead_dev": {**ld, "model": model}} if model else meta


def _slice_turn_matches(sl: dict[str, Any], idx: int, total: int, turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    keys = {str(sl.get("id") or "").strip().lower(), str(sl.get("title") or "").strip().lower(), f"{idx + 1}/{total}"}
    keys.discard("")
    return [r for r in turns if (lbl := str(r.get("slice") or "").strip().lower()) and any(k in lbl for k in keys)]


def _slice_verdict(sl: dict[str, Any], order_verdict: str) -> str:
    if sl.get("verdict"):
        return str(sl["verdict"])
    status = str(sl.get("status") or "").lower()
    if status == "failed":
        return "REJECT"
    if status == "superseded":
        return "SUPERSEDED"
    if status == "complete":
        return order_verdict or "APPROVE"
    return order_verdict or (status.upper() if status else "—")


def _build_one_slice(
    sl: dict[str, Any], idx: int, ctx: dict[str, Any]
) -> dict[str, Any]:
    matched = _slice_turn_matches(sl, idx, ctx["n_slices"], ctx["turns"])
    tok = ctx["raw_toks"][idx] or sum(max(0, int(r.get("tokens") or 0)) for r in matched)
    pct = round(100.0 * tok / ctx["denom"], 1) if ctx["denom"] > 0 else 0.0
    sl_dur = _numeric_or_none(sl.get("duration_s"))
    if sl_dur is None:
        share = (tok / ctx["sum_slice_tok"]) if ctx["sum_slice_tok"] > 0 else (1.0 / ctx["n_slices"])
        sl_dur = round(ctx["duration_s"] * share, 2) if ctx["duration_s"] > 0 else 0.0
    retries = sl.get("retries")
    if retries is None:
        log_retries = sum(1 for r in matched if str(r.get("action") or "").lower() in _RETRY_ACTIONS)
        retries = log_retries or (ctx["order_retries"] if ctx["n_slices"] == 1 else 0)
    t_files = [str(f) for f in (sl.get("target_files") or []) if str(f).strip()]
    return {
        "id": str(sl.get("id") or f"S{idx + 1}"),
        "title": str(sl.get("title") or sl.get("id") or f"Slice {idx + 1}"),
        "target_file": str(sl.get("target_file") or (t_files[0] if t_files else "")),
        "target_files": t_files,
        "tokens": int(tok),
        "pct_of_wo": min(100.0, pct),
        "duration_s": round(float(sl_dur), 2),
        "retries": max(0, int(retries or 0)),
        "verdict": _slice_verdict(sl, ctx["verdict"]),
        "status": str(sl.get("status") or "complete"),
    }


def build_order_slices(
    order: dict[str, Any], meta: dict[str, Any], turns: list[dict[str, Any]],
    order_tokens: int, duration_s: float, verdict: str,
) -> list[dict[str, Any]]:
    """Build enriched per-slice records with target file, % of WO tokens, duration, retries, and verdict."""
    raw_slices = [s for s in (order.get("slices") or []) if isinstance(s, dict)]
    if not raw_slices:
        return []
    raw_toks = [max(0, int(sl.get("tokens") or 0)) for sl in raw_slices]
    sum_slice_tok = sum(raw_toks)
    ctx = {
        "n_slices": len(raw_slices), "turns": turns, "raw_toks": raw_toks, "sum_slice_tok": sum_slice_tok,
        "denom": max(order_tokens, sum_slice_tok), "duration_s": duration_s, "verdict": verdict,
        "order_retries": int(meta.get("ruff_retries") or 0) + int(meta.get("pytest_retries") or 0),
    }
    return [_build_one_slice(sl, idx, ctx) for idx, sl in enumerate(raw_slices)]


def build_projects_tree(orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group enriched orders by project slug with rolled-up counts, scores, duration, and est_kwh."""
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in orders:
        grouped[str(row.get("project") or "general")].append(row)
    projects: list[dict[str, Any]] = []
    for slug, proj_orders in grouped.items():
        wo_count = len(proj_orders)
        clean = sum(1 for o in proj_orders if o.get("first_pass_clean"))
        scores = [float(o["score"]) for o in proj_orders if isinstance(o.get("score"), (int, float))]
        projects.append({
            "project": slug, "wo_count": wo_count,
            "slice_count": sum(int(o.get("slice_count") or 0) for o in proj_orders),
            "first_pass_pct": round(100.0 * clean / wo_count, 1) if wo_count else 0.0,
            "avg_score": round(sum(scores) / len(scores), 1) if scores else None,
            "total_tokens": sum(int(o.get("tokens") or 0) for o in proj_orders),
            "total_duration_s": round(sum(float(o.get("duration_s") or 0.0) for o in proj_orders), 2),
            "est_kwh": round(sum(float(o.get("est_kwh") or 0.0) for o in proj_orders), 6),
            "orders": proj_orders,
        })
    projects.sort(key=lambda p: (p["orders"][0]["saved_at"] if p["orders"] else "", p["project"]), reverse=True)
    return projects
