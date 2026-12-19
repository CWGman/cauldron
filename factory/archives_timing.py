"""Archives timing KPI averages, gate catch rate, and daily first-pass sparkline helpers."""

from __future__ import annotations

from collections import defaultdict
from typing import Any


def extract_date_key(saved_at: str) -> str:
    """Return YYYY-MM-DD date prefix for chronological grouping, or 'unknown'."""
    raw = (saved_at or "").strip()
    return raw[:10] if len(raw) >= 10 and raw[4] == "-" and raw[7] == "-" else "unknown"


def build_timing_and_sparkline(
    orders: list[dict[str, Any]], projects: list[dict[str, Any]]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Compute timing KPI averages, gate catch rate, tokens/slice, and daily first-pass sparkline."""
    n_wo = len(orders)
    all_slices = [sl for o in orders for sl in (o.get("slices") or [])]
    total_slices = len(all_slices) or sum(int(o.get("slice_count") or 0) for o in orders)
    slice_dur_sum = sum(float(sl.get("duration_s") or 0.0) for sl in all_slices)
    wo_dur_sum = sum(float(o.get("duration_s") or 0.0) for o in orders)
    total_tok = sum(int(o.get("tokens") or 0) for o in orders)
    gate_caught = sum(
        1 for o in orders
        if (int(o.get("ruff_retries") or 0) + int(o.get("pytest_retries") or 0) > 0) or bool(o.get("gate_caught"))
    )
    timing_avgs = {
        "avg_slice_s": round(slice_dur_sum / len(all_slices), 1) if all_slices else 0.0,
        "avg_wo_s": round(wo_dur_sum / n_wo, 1) if n_wo else 0.0,
        "avg_project_s": round(sum(p["total_duration_s"] for p in projects) / len(projects), 1) if projects else 0.0,
        "gate_catch_rate_pct": round(100.0 * gate_caught / n_wo, 1) if n_wo else 0.0,
        "tokens_per_slice": round(total_tok / total_slices) if total_slices else 0,
    }
    by_day: dict[str, list[bool]] = defaultdict(list)
    for o in orders:
        if (day := extract_date_key(str(o.get("saved_at") or ""))) != "unknown":
            by_day[day].append(bool(o.get("first_pass_clean")))
    series = [
        {"date": d, "first_pass_pct": round(100.0 * sum(v) / len(v), 1), "clean": sum(v), "total": len(v)}
        for d, v in sorted(by_day.items())
    ]
    return timing_avgs, series
