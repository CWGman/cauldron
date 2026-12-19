"""Attach dynamic cost estimates to Work Orders, slices, turn logs, and Scroll chats."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from factory.board import safe_order_id
from factory.cost_estimator import (
    DEFAULT_KWH_RATE,
    DEFAULT_LOCAL_WATTS,
    build_cost_payload,
    estimate_turn_cost,
    sum_costs,
)
from factory.model_runtime import is_local_model
from factory.provider_routing import find_cloud_provider_for_model


def _resolve_watts(meta: dict[str, Any] | None, watts: float | None) -> float:
    if watts is not None and watts > 0:
        return float(watts)
    if isinstance(meta, dict):
        extra = meta.get("extra") if isinstance(meta.get("extra"), dict) else {}
        for cand in (meta.get("avg_watts"), extra.get("avg_watts")):
            if isinstance(cand, (int, float)) and not isinstance(cand, bool) and cand > 0:
                return float(cand)
    return DEFAULT_LOCAL_WATTS


def _role_fallback_model(role: str, meta: dict[str, Any] | None) -> str:
    if not isinstance(meta, dict):
        return ""
    if role in ("reviewer", "lead_dev"):
        sub = meta.get(role) if isinstance(meta.get(role), dict) else {}
        return str(sub.get("served_model") or sub.get("model") or "").strip()
    return str(meta.get("model") or "").strip() if role == "coder" else ""


def estimate_log_entry_cost(
    entry: dict[str, Any], *, meta: dict[str, Any] | None = None, watts: float | None = None,
    kwh_rate: float = DEFAULT_KWH_RATE, board_root: Path | None = None,
) -> dict[str, Any] | None:
    """Compute cost breakdown for a single turn-log row, or None for zero-token system logs."""
    metrics = entry.get("metrics") if isinstance(entry.get("metrics"), dict) else {}
    p_tok, c_tok = int(metrics.get("prompt_tokens") or 0), int(metrics.get("completion_tokens") or 0)
    tot = int(entry.get("tokens") or metrics.get("tokens") or (p_tok + c_tok) or 0)
    if tot <= 0 and p_tok <= 0 and c_tok <= 0:
        return None
    role = str(entry.get("role") or "").strip().lower()
    model = str(entry.get("model") or metrics.get("served_model") or metrics.get("model") or "").strip()
    model = model or _role_fallback_model(role, meta)
    provider = find_cloud_provider_for_model(model, board_root) if board_root is not None else None
    return estimate_turn_cost(
        model, prompt_tokens=p_tok, completion_tokens=c_tok, total_tokens=tot,
        duration_s=float(metrics.get("duration_s") or 0.0), watts=_resolve_watts(meta, watts),
        kwh_rate=kwh_rate, provider=provider,
    )


def _read_recent_logs(log_path: Path) -> list[dict[str, Any]]:
    if not log_path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for ln in log_path.read_text(encoding="utf-8").splitlines()[-200:]:
        if not ln.strip():
            continue
        try:
            item = json.loads(ln)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            rows.append(item)
    return rows


def estimate_order_cost(
    order_data: dict[str, Any], meta: dict[str, Any] | None, logs: list[dict[str, Any]], *,
    watts: float | None = None, kwh_rate: float = DEFAULT_KWH_RATE, board_root: Path | None = None,
) -> dict[str, Any]:
    """Compute aggregate Local Power + Cloud API cost for a parent Work Order."""
    eff_watts = _resolve_watts(meta, watts)
    dur = float((meta or {}).get("duration_s") or order_data.get("duration_s") or order_data.get("active_seconds") or 0.0)
    coder_model = str((meta or {}).get("model") or "")
    turn_costs = [
        c for row in logs
        if (c := estimate_log_entry_cost(row, meta=meta, watts=eff_watts, kwh_rate=kwh_rate, board_root=board_root)) is not None
    ]
    if turn_costs:
        agg = sum_costs(turn_costs, kwh_rate)
        if agg["local_kwh"] == 0.0 and dur > 0 and is_local_model(coder_model):
            return build_cost_payload(
                (eff_watts / 1000.0) * (dur / 3600.0), agg["cloud_usd"], kwh_rate,
                free=bool(agg.get("free")), local_duration_s=dur, local_watts=eff_watts,
            )
        return agg
    if not coder_model:
        return build_cost_payload(0.0, 0.0, kwh_rate)
    p_tok, c_tok = int((meta or {}).get("prompt_tokens") or 0), int((meta or {}).get("completion_tokens") or 0)
    tot = p_tok + c_tok or int((order_data.get("worker_tokens") or {}).get("coder") or 0)
    provider = find_cloud_provider_for_model(coder_model, board_root) if board_root is not None else None
    return estimate_turn_cost(
        coder_model, prompt_tokens=p_tok, completion_tokens=c_tok, total_tokens=tot,
        duration_s=dur, watts=eff_watts, kwh_rate=kwh_rate, provider=provider,
    )


def _estimate_slice_cost(
    sl: dict[str, Any], idx: int, total_slices: int, logs: list[dict[str, Any]],
    *, meta: dict[str, Any] | None, coder_model: str, dur: float, total_tok: int, watts: float,
    board_root: Path | None = None,
) -> dict[str, Any] | None:
    prefix = f"{idx + 1}/{total_slices}"
    sl_logs = [r for r in logs if str(r.get("slice") or "").startswith(prefix)]
    costs = [c for r in sl_logs if (c := estimate_log_entry_cost(r, meta=meta, watts=watts, board_root=board_root)) is not None]
    if costs:
        return sum_costs(costs, DEFAULT_KWH_RATE)
    sl_tok = max(0, int(sl.get("tokens") or 0))
    if not coder_model or sl_tok <= 0:
        return None
    sl_dur = float(sl.get("duration_s") or 0.0) or ((dur * sl_tok / total_tok) if (dur > 0 and total_tok > 0) else 0.0)
    provider = find_cloud_provider_for_model(coder_model, board_root) if board_root is not None else None
    return estimate_turn_cost(coder_model, total_tokens=sl_tok, duration_s=sl_dur, watts=watts, provider=provider)


def attach_order_costs(
    board_root: Path, order_data: dict[str, Any], meta: dict[str, Any] | None, *, watts: float | None = None
) -> None:
    """Attach computed `cost` to an order payload (and per-slice `cost` when slices exist)."""
    logs = _read_recent_logs(board_root / "meta" / f"{safe_order_id(str(order_data.get('id') or ''))}_log.jsonl")
    order_data["cost"] = estimate_order_cost(order_data, meta, logs, watts=watts, board_root=board_root)
    slices = order_data.get("slices")
    if not isinstance(slices, list) or not slices:
        return
    eff_watts = _resolve_watts(meta, watts)
    total_tok = sum(max(0, int(s.get("tokens") or 0)) for s in slices if isinstance(s, dict))
    dur = float((meta or {}).get("duration_s") or order_data.get("duration_s") or order_data.get("active_seconds") or 0.0)
    coder_model = str((meta or {}).get("model") or "")
    for idx, sl in enumerate(slices):
        if isinstance(sl, dict):
            sl["cost"] = _estimate_slice_cost(
                sl, idx, len(slices), logs, meta=meta, coder_model=coder_model,
                dur=dur, total_tok=total_tok, watts=eff_watts, board_root=board_root,
            )


def enrich_log_costs(
    logs: list[dict[str, Any]], telemetry: dict[str, Any] | None, *,
    watts: float | None = None, board_root: Path | None = None,
) -> list[dict[str, Any]]:
    """Return turn log dicts enriched with dynamic `cost` estimates."""
    return [
        {**row, "cost": c} if (c := estimate_log_entry_cost(row, meta=telemetry, watts=watts, board_root=board_root)) is not None else dict(row)
        for row in logs
    ]


def enrich_scroll_chat_costs(chat: dict[str, Any]) -> dict[str, Any]:
    """Lazily attach `trace.cost` to assistant messages loaded from disk if missing."""
    for msg in chat.get("messages") or ():
        trace = msg.get("trace") if isinstance(msg, dict) else None
        if not isinstance(trace, dict) or trace.get("cost"):
            continue
        model = str(trace.get("served_model") or trace.get("model") or "").strip()
        if model:
            trace["cost"] = estimate_turn_cost(
                model,
                prompt_tokens=int(trace.get("prompt_tokens") or 0),
                completion_tokens=int(trace.get("completion_tokens") or 0),
                duration_s=float(trace.get("latency_s") or 0.0),
            )
    return chat
