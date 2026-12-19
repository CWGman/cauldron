"""Model efficiency, canonicalization, electricity/cloud cost, and API parity rollups."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory.api_pricing import compute_api_parity, get_median_api_rates
from factory.archives_models import (
    canonicalize_model_id,
    is_local_model_id,
    resolve_model_watts,
)
from factory.archives_reviewer_logs import (  # noqa: F401 (re-export)
    extract_reviewer_turn_records,
    read_reviewer_turns_from_log,
    resolve_order_reviewer_turns,
)
from factory.cost_estimator import DEFAULT_KWH_RATE, estimate_turn_cost


def _num(val: Any) -> float | None:
    return None if isinstance(val, bool) or not isinstance(val, (int, float)) else max(0.0, float(val))


def _kwh(watts: float, duration_s: float) -> float:
    return round((watts / 1000.0) * (duration_s / 3600.0), 6) if watts > 0 and duration_s > 0 else 0.0


def _cloud_usd_for(raw_model: str, canon_model: str, tokens: int, explicit_usd: Any = None) -> float:
    if (val := _num(explicit_usd)) is not None:
        return val
    if not canon_model or is_local_model_id(raw_model, canon_model) or tokens <= 0:
        return 0.0
    est = estimate_turn_cost(canon_model, total_tokens=tokens)
    return float(est.get("cloud_usd") or 0.0)


def _coder_resolutions(order: dict[str, Any]) -> int:
    slices = [s for s in (order.get("slices") or []) if isinstance(s, dict)]
    if slices:
        return sum(
            1 for s in slices
            if str(s.get("status") or "").lower() == "complete" or str(s.get("verdict") or "").upper() == "APPROVE"
        )
    status = str(order.get("status") or "").lower()
    verdict = str(order.get("verdict") or "").upper()
    return 1 if (status in ("saved", "complete") or verdict == "APPROVE") else 0


def _make_record(
    *, order_id: str, raw_model: str, role: str, runs: int, resolutions: int, tokens: int,
    duration_s: float, watts: float, watts_measured: bool, cloud_usd: float, first_pass_clean: bool,
) -> dict[str, Any]:
    canon = canonicalize_model_id(raw_model)
    return {
        "order_id": order_id, "model": canon, "raw_model": raw_model.strip(), "role": role,
        "runs": runs, "resolutions": resolutions, "tokens": tokens, "duration_s": duration_s,
        "watts": watts, "watts_measured": watts_measured, "kwh": _kwh(watts, duration_s),
        "cloud_usd": cloud_usd, "first_pass_clean": first_pass_clean,
    }


def _extract_reviewer_records(
    order: dict[str, Any], rt: dict[str, Any], board_root: Path | None, *, oid: str, clean: bool
) -> list[dict[str, Any]]:
    rev_turns = resolve_order_reviewer_turns(order, board_root)
    if rev_turns:
        rt_tok = max(0, int(rt.get("reviewer") or 0))
        all_zero = all(t["tokens"] <= 0 for t in rev_turns)
        split_tok = round(rt_tok / len(rev_turns)) if (all_zero and rt_tok > 0) else 0
        recs: list[dict[str, Any]] = []
        for turn in rev_turns:
            raw_m = str(turn.get("raw_model") or turn["model"]).strip()
            canon_m = canonicalize_model_id(turn["model"])
            tok, dur = turn["tokens"] or split_tok, turn["duration_s"]
            watts, measured = resolve_model_watts(raw_m, canon_m, _num(turn.get("avg_watts")), turn.get("watts_measured"))
            recs.append(_make_record(
                order_id=oid, raw_model=raw_m, role="reviewer", runs=1, resolutions=1, tokens=tok, duration_s=dur,
                watts=watts, watts_measured=measured, cloud_usd=_cloud_usd_for(raw_m, canon_m, tok), first_pass_clean=clean,
            ))
        return recs
    if rev_m := str(order.get("reviewer_model") or "").strip():
        canon_m = canonicalize_model_id(rev_m)
        tok = max(0, int(rt.get("reviewer") or 0))
        loops = max(1, int(order.get("review_loops") or 1))
        dur = max(0.0, float(order.get("reviewer_latency_s") or 0.0)) * loops
        watts, measured = resolve_model_watts(rev_m, canon_m, _num(order.get("reviewer_avg_watts")), order.get("reviewer_watts_measured"))
        return [_make_record(
            order_id=oid, raw_model=rev_m, role="reviewer", runs=loops, resolutions=loops, tokens=tok, duration_s=dur,
            watts=watts, watts_measured=measured, cloud_usd=_cloud_usd_for(rev_m, canon_m, tok, order.get("reviewer_cloud_cost_usd")),
            first_pass_clean=clean,
        )]
    return []


def _extract_order_records(order: dict[str, Any], idx: int, board_root: Path | None = None) -> list[dict[str, Any]]:
    rt = order.get("role_tokens") if isinstance(order.get("role_tokens"), dict) else {}
    oid = str(order.get("order_id") or f"__wo_{idx}").strip()
    clean = bool(order.get("first_pass_clean"))
    recs: list[dict[str, Any]] = []

    if coder_m := str(order.get("model") or "").strip():
        canon_c = canonicalize_model_id(coder_m)
        tok = max(0, int(rt.get("coder") or order.get("tokens") or 0))
        dur = max(0.0, float(order.get("duration_s") or 0.0))
        watts, measured = resolve_model_watts(coder_m, canon_c, _num(order.get("avg_watts")), order.get("watts_measured"))
        recs.append(_make_record(
            order_id=oid, raw_model=coder_m, role="coder", runs=1, resolutions=_coder_resolutions(order),
            tokens=tok, duration_s=dur, watts=watts, watts_measured=measured,
            cloud_usd=_cloud_usd_for(coder_m, canon_c, tok, order.get("coder_cloud_cost_usd")), first_pass_clean=clean,
        ))

    if lead_m := str(order.get("lead_dev_model") or "").strip():
        canon_l = canonicalize_model_id(lead_m)
        tok = max(0, int(rt.get("lead_dev") or 0))
        dur = max(0.0, float(order.get("lead_dev_duration_s") or 0.0))
        watts, measured = resolve_model_watts(lead_m, canon_l, _num(order.get("lead_dev_avg_watts")), order.get("lead_dev_watts_measured"))
        has_plan = int(order.get("slice_count") or 0) > 0 or str(order.get("status") or "").lower() in ("saved", "complete")
        recs.append(_make_record(
            order_id=oid, raw_model=lead_m, role="lead_dev", runs=1, resolutions=1 if has_plan else 0,
            tokens=tok, duration_s=dur, watts=watts, watts_measured=measured,
            cloud_usd=_cloud_usd_for(lead_m, canon_l, tok, order.get("lead_dev_cloud_cost_usd")), first_pass_clean=clean,
        ))

    recs.extend(_extract_reviewer_records(order, rt, board_root, oid=oid, clean=clean))
    return recs


def _finalize_bucket(
    model: str, role: str, items: list[dict[str, Any]], rate_per_kwh: float,
    pricing_overrides: dict[str, tuple[float, float]] | None = None,
) -> dict[str, Any]:
    runs, slices = sum(int(i["runs"]) for i in items), sum(int(i["resolutions"]) for i in items)
    total_tokens, total_dur = sum(int(i["tokens"]) for i in items), sum(float(i["duration_s"]) for i in items)
    wo_clean: dict[str, bool] = {}
    for item in items:
        oid = str(item["order_id"])
        wo_clean[oid] = wo_clean.get(oid, False) or bool(item.get("first_pass_clean"))
    unique_wos = len(wo_clean)
    avg_tok_per_wo = round(total_tokens / unique_wos) if unique_wos > 0 else 0
    first_pass_pct = round(100.0 * sum(1 for v in wo_clean.values() if v) / unique_wos, 1) if unique_wos > 0 else 0.0
    weighted_w = sum(float(i["watts"]) * float(i["duration_s"]) for i in items)
    avg_watts = (weighted_w / total_dur) if total_dur > 0 else (sum(float(i["watts"]) for i in items) / max(1, len(items)))
    local_items = [i for i in items if float(i["watts"]) > 0]
    watts_measured = bool(local_items) and all(bool(i.get("watts_measured")) for i in local_items)
    total_kwh = round(sum(float(i["kwh"]) for i in items), 6)
    power_cost, cloud_cost = round(total_kwh * max(0.0, float(rate_per_kwh)), 6), round(sum(float(i["cloud_usd"]) for i in items), 6)
    total_cost = round(power_cost + cloud_cost, 6)
    parity = compute_api_parity(model, total_tokens=total_tokens, actual_cost_usd=total_cost, pricing_overrides=pricing_overrides)
    implied_api_usd = float(parity["implied_api_cost_usd"])
    raw_models = sorted({str(i.get("raw_model") or i["model"]).strip() for i in items if str(i.get("raw_model") or i["model"]).strip()})
    return {
        "model": model, "raw_models": raw_models, "role": role, "runs": runs, "unique_wo_count": unique_wos,
        "slices": slices, "resolutions": slices, "total_tokens": total_tokens,
        "avg_tokens_per_wo": avg_tok_per_wo, "avg_tokens_per_run": avg_tok_per_wo,
        "avg_watts": round(avg_watts, 1), "watts_measured": watts_measured, "total_kwh": total_kwh,
        "est_power_cost": power_cost, "cloud_cost_usd": cloud_cost, "est_total_cost": total_cost,
        "implied_api_cost_usd": implied_api_usd,
        "implied_api_cost_per_slice": round(implied_api_usd / slices, 6) if slices > 0 else None,
        "api_savings_ratio": parity["api_savings_ratio"], "api_pricing_source": parity["api_pricing_source"],
        "cost_per_1k_tokens": round((total_cost / total_tokens) * 1000.0, 6) if total_tokens > 0 else 0.0,
        "tok_per_wh": round(total_tokens / (total_kwh * 1000.0), 1) if total_kwh > 0 else None,
        "slices_per_kwh": round(slices / total_kwh, 2) if total_kwh > 0 else None,
        "cost_per_slice": round(total_cost / slices, 6) if slices > 0 else None,
        "first_pass_clean_pct": first_pass_pct,
        "resolutions_per_1k_tokens": round((slices / total_tokens) * 1000.0, 4) if total_tokens > 0 else 0.0,
        "tokens_per_resolution": round(total_tokens / slices, 1) if slices > 0 else 0.0,
    }


def _aggregate(
    records: list[dict[str, Any]], *, by_role: bool, rate_per_kwh: float,
    pricing_overrides: dict[str, tuple[float, float]] | None = None,
) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for rec in records:
        key = (rec["model"], rec["role"]) if by_role else (rec["model"], "all")
        grouped.setdefault(key, []).append(rec)
    rows = [_finalize_bucket(m, r, items, rate_per_kwh, pricing_overrides) for (m, r), items in grouped.items()]
    rows.sort(key=lambda x: (x["cost_per_slice"] is None, x["cost_per_slice"] or 0.0, -x["slices"], x["model"]))
    return rows


def build_model_efficiency_report(
    orders: list[dict[str, Any]], *, rate_per_kwh: float = DEFAULT_KWH_RATE, board_root: Path | None = None,
    pricing_overrides: dict[str, tuple[float, float]] | None = None,
) -> dict[str, Any]:
    """Compute canonicalized per-(model, role) and per-model efficiency, kWh, and API parity metrics."""
    rate = max(0.0, float(rate_per_kwh))
    records = [rec for idx, order in enumerate(orders) for rec in _extract_order_records(order, idx, board_root)]
    med_in, med_out = get_median_api_rates()
    return {
        "rate_per_kwh": rate,
        "median_api_rates": {"input_per_1m": med_in, "output_per_1m": med_out},
        "by_model_role": _aggregate(records, by_role=True, rate_per_kwh=rate, pricing_overrides=pricing_overrides),
        "by_model": _aggregate(records, by_role=False, rate_per_kwh=rate, pricing_overrides=pricing_overrides),
    }
