"""Persist and preserve Lead Dev planning stats (model/tokens/slices) in work_orders/meta/<id>.json."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from factory.board import safe_order_id, save_telemetry
from factory.schemas import LeadDevStats, OrderTelemetry
from factory.telemetry import append_turn_log

if TYPE_CHECKING:
    from factory.lead_dev import LeadDevPlan

_PRESERVED_FIELDS = ("model", "served_model", "tokens", "slices", "latency_s", "avg_watts", "watts_measured")


def meta_path(board_root: Path, order_id: str) -> Path:
    """Return the work_orders/meta/<id>.json telemetry path for an order."""
    return board_root / "meta" / f"{safe_order_id(order_id)}.json"


def _read_meta(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load_lead_dev_meta(board_root: Path, order_id: str) -> dict[str, Any]:
    """Return the persisted `lead_dev` dict for an order (empty when absent)."""
    ld = _read_meta(meta_path(board_root, order_id)).get("lead_dev")
    return ld if isinstance(ld, dict) else {}


def record_lead_dev_meta(
    board_root: Path, order_id: str, *, model: str, tokens: int, slices: int,
    served_model: str = "", latency_s: float = 0.0,
    avg_watts: float | None = None, watts_measured: bool = False,
) -> Path:
    """Merge Lead Dev model/tokens/slices into meta/<id>.json, creating an in-progress stub if needed."""
    path = meta_path(board_root, order_id)
    data = _read_meta(path)
    if not data:
        data = {"order_id": order_id, "extra": {"in_progress": True}}
    prev = data.get("lead_dev") if isinstance(data.get("lead_dev"), dict) else {}
    ld_payload: dict[str, Any] = {
        **prev, "model": str(model or "").strip(), "served_model": str(served_model or model or "").strip(),
        "tokens": max(0, int(tokens or 0)), "slices": max(0, int(slices or 0)),
        "latency_s": round(max(0.0, float(latency_s or 0.0)), 2),
    }
    if watts_measured and avg_watts is not None:
        ld_payload.update({"avg_watts": round(max(0.0, float(avg_watts)), 1), "watts_measured": True})
    data["lead_dev"] = ld_payload
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def log_lead_dev_slicing(
    board_root: Path, order_id: str, plan: LeadDevPlan, *, model: str, action: str, summary: str,
    fallback_tokens: int, duration_s: float, slices: int,
) -> None:
    """Append the Lead Dev slice turn log and persist lead_dev {model, tokens, slices} into meta."""
    ld_model = plan.served_model or model
    tokens = plan.tokens_used or max(1, int(fallback_tokens))
    eff_dur = round(max(0.0, float(duration_s or getattr(plan, "duration_s", 0.0) or 0.0)), 2)
    metrics: dict[str, int | float | str | bool] = {"served_model": ld_model, "duration_s": eff_dur}
    if plan.prompt_tokens:
        metrics["prompt_tokens"] = plan.prompt_tokens
    if plan.completion_tokens:
        metrics["completion_tokens"] = plan.completion_tokens
    plan_watts = getattr(plan, "avg_watts", None)
    plan_measured = bool(getattr(plan, "watts_measured", False))
    if plan_measured and plan_watts is not None:
        metrics.update({"avg_watts": round(max(0.0, float(plan_watts)), 1), "watts_measured": True})
    append_turn_log(board_root, order_id, "lead_dev", action, summary, metrics=metrics, tokens=tokens, model=ld_model)
    record_lead_dev_meta(
        board_root, order_id, model=ld_model, tokens=tokens, slices=slices,
        served_model=plan.served_model, latency_s=eff_dur,
        avg_watts=plan_watts, watts_measured=plan_measured,
    )


def merge_lead_dev_stats(board_root: Path, order_id: str, stats: LeadDevStats | None) -> LeadDevStats:
    """Fill empty model/served_model/tokens/slices/latency on `stats` from the persisted meta."""
    out = stats.model_copy() if stats is not None else LeadDevStats()
    prev = load_lead_dev_meta(board_root, order_id)
    updates = {k: prev[k] for k in _PRESERVED_FIELDS if prev.get(k) and not getattr(out, k)}
    return out.model_copy(update=updates) if updates else out


def save_telemetry_preserving_lead_dev(board_root: Path, telemetry: OrderTelemetry) -> Path:
    """Save OrderTelemetry while preserving any previously recorded Lead Dev stats."""
    merged = merge_lead_dev_stats(board_root, telemetry.order_id, telemetry.lead_dev)
    return save_telemetry(board_root, telemetry.model_copy(update={"lead_dev": merged}))
