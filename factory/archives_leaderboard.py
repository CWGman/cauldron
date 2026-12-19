"""Archives daily token time-series and strictly role-separated model leaderboards."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from factory.archives_timing import extract_date_key


def build_daily_tokens(orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Aggregate chronological daily tokens split by model and by worker role."""
    buckets: dict[str, dict[str, Any]] = {}
    for o in orders:
        day = extract_date_key(str(o.get("saved_at") or ""))
        if day == "unknown":
            continue
        bucket = buckets.setdefault(
            day,
            {"date": day, "by_model": defaultdict(int), "by_role": {"lead_dev": 0, "coder": 0, "reviewer": 0}},
        )
        rt = o.get("role_tokens") or {}
        ld_tok = max(0, int(rt.get("lead_dev") or 0))
        cd_tok = max(0, int(rt.get("coder") or 0))
        rv_tok = max(0, int(rt.get("reviewer") or 0))
        if ld_tok + cd_tok + rv_tok == 0:
            cd_tok = max(0, int(o.get("tokens") or 0))
        bucket["by_role"]["lead_dev"] += ld_tok
        bucket["by_role"]["coder"] += cd_tok
        bucket["by_role"]["reviewer"] += rv_tok

        coder_m = str(o.get("model") or "unknown").strip() or "unknown"
        ld_m = str(o.get("lead_dev_model") or "").strip() or coder_m
        rv_m = str(o.get("reviewer_model") or "").strip() or coder_m
        if cd_tok:
            bucket["by_model"][coder_m] += cd_tok
        if ld_tok:
            bucket["by_model"][ld_m] += ld_tok
        if rv_tok:
            bucket["by_model"][rv_m] += rv_tok

    return [
        {"date": day, "by_model": dict(sorted(b["by_model"].items())), "by_role": b["by_role"]}
        for day, b in sorted(buckets.items())
    ]


def _coder_leaderboard(orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for o in orders:
        model = str(o.get("model") or "").strip()
        if model:
            grouped[model].append(o)
    rows: list[dict[str, Any]] = []
    for model, items in grouped.items():
        runs = len(items)
        slices = sum(int(o.get("slice_count") or 0) for o in items)
        clean = sum(1 for o in items if o.get("first_pass_clean"))
        scores = [float(o["score"]) for o in items if isinstance(o.get("score"), (int, float))]
        dur_sum = sum(float(o.get("duration_s") or 0.0) for o in items)
        tok_sum = sum(int((o.get("role_tokens") or {}).get("coder") or o.get("tokens") or 0) for o in items)
        retries = sum(int(o.get("ruff_retries") or 0) + int(o.get("pytest_retries") or 0) for o in items)
        denom = slices if slices > 0 else runs
        rows.append({
            "model": model,
            "role": "coder",
            "runs": runs,
            "slices": slices,
            "first_pass_pct": round(100.0 * clean / runs, 1),
            "avg_score": round(sum(scores) / len(scores), 1) if scores else None,
            "avg_slice_s": round(dur_sum / denom, 1) if denom else 0.0,
            "tokens_per_slice": round(tok_sum / denom) if denom else 0,
            "gate_retries": retries,
        })
    rows.sort(key=lambda r: (r["avg_score"] is not None, r["avg_score"] or -1.0, r["runs"], r["model"]), reverse=True)
    return rows


def _lead_dev_leaderboard(orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for o in orders:
        model = str(o.get("lead_dev_model") or "").strip()
        if model:
            grouped[model].append(o)
    rows: list[dict[str, Any]] = []
    for model, items in grouped.items():
        count = len(items)
        slices = sum(int(o.get("slice_count") or 0) for o in items)
        adh = [float(o["plan_adherence"]) * 100.0 for o in items if isinstance(o.get("plan_adherence"), (int, float))]
        plan_tok = sum(int((o.get("role_tokens") or {}).get("lead_dev") or 0) for o in items)
        rows.append({
            "model": model,
            "role": "lead_dev",
            "orders": count,
            "avg_slices_per_wo": round(slices / count, 2),
            "plan_adherence_pct": round(sum(adh) / len(adh), 1) if adh else 100.0,
            "planning_tokens": plan_tok,
        })
    rows.sort(key=lambda r: (r["plan_adherence_pct"], r["orders"], r["model"]), reverse=True)
    return rows


def _reviewer_leaderboard(orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for o in orders:
        model = str(o.get("reviewer_model") or "").strip()
        if model:
            grouped[model].append(o)
    rows: list[dict[str, Any]] = []
    for model, items in grouped.items():
        count = len(items)
        approved = sum(1 for o in items if str(o.get("verdict") or "").upper() == "APPROVE")
        scores = [float(o["score"]) for o in items if isinstance(o.get("score"), (int, float))]
        latencies = [float(o.get("reviewer_latency_s") or 0.0) for o in items]
        rev_tok = sum(int((o.get("role_tokens") or {}).get("reviewer") or 0) for o in items)
        rows.append({
            "model": model,
            "role": "reviewer",
            "reviews": count,
            "approve_pct": round(100.0 * approved / count, 1),
            "avg_score_given": round(sum(scores) / len(scores), 1) if scores else None,
            "avg_latency_s": round(sum(latencies) / count, 2),
            "tokens_per_review": round(rev_tok / count),
        })
    rows.sort(key=lambda r: (r["reviews"], r["approve_pct"], r["model"]), reverse=True)
    return rows


def build_role_leaderboard(orders: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Return leaderboards strictly separated by (model, role) for coder, lead_dev, and reviewer."""
    return {
        "coder": _coder_leaderboard(orders),
        "lead_dev": _lead_dev_leaderboard(orders),
        "reviewer": _reviewer_leaderboard(orders),
    }
