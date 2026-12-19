"""Safe non-destructive Park-in-Drafts helper for active, review, queued, and failed Work Orders."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory.board import STAGE_DIRS, move_order, safe_order_id, stage_dir
from factory.pause_ctrl import kill_active_containers
from factory.schemas import WorkOrder
from factory.telemetry import append_turn_log

PARKABLE_STAGES = frozenset({"in_progress", "review", "failed", "queue"})

__all__ = ["PARKABLE_STAGES", "park_order", "post_park_order"]


def _find_order_stage(board_root: Path, sid: str) -> str | None:
    for st in STAGE_DIRS:
        if (stage_dir(board_root, st) / f"{sid}.json").is_file():
            return st
    return None


def _reset_incomplete_slices(order: WorkOrder) -> WorkOrder:
    """Preserve all complete/superseded slices untouched; reset only in_progress/failed to pending."""
    if not order.slices:
        return order
    updated_slices = [
        sl.model_copy(update={"status": "pending"}) if sl.status in ("in_progress", "failed") else sl
        for sl in order.slices
    ]
    return order.model_copy(update={"slices": updated_slices})


def park_order(
    board_root: Path,
    order_id: str,
    *,
    reason: str = "",
    kill_containers: bool = True,
    on_error: bool | None = None,
) -> dict[str, Any]:
    """Safely move an order to drafts, keeping complete slices and wo/<id> branch intact."""
    sid = safe_order_id(order_id)
    found_stage = _find_order_stage(board_root, sid)
    if found_stage is None:
        raise FileNotFoundError(f"Work Order not found: {sid}")
    if found_stage not in PARKABLE_STAGES:
        raise ValueError(f"Cannot park Work Order from stage '{found_stage}'")

    hold_lane = (found_stage == "failed") if on_error is None else bool(on_error)
    killed = kill_active_containers() if (kill_containers and found_stage in ("in_progress", "review")) else 0
    moved = move_order(board_root, order_id, found_stage, "draft").pause_active_timer()
    summary = reason.strip() or f"Parked from {found_stage} to drafts (completed slices preserved)"
    updated = _reset_incomplete_slices(moved).model_copy(
        update={"parked_on_error": hold_lane, "parked_reason": summary if hold_lane else ""}
    )
    draft_path = stage_dir(board_root, "draft") / f"{sid}.json"
    draft_path.write_text(updated.model_dump_json(indent=2) + "\n", encoding="utf-8")

    append_turn_log(board_root, updated.id, "system", "park", summary)
    return {
        "order": updated.model_dump(mode="json"),
        "from_stage": found_stage,
        "to_stage": "draft",
        "killed_containers": killed,
    }


def post_park_order(body: dict[str, Any], _repo: Path, board: Path) -> dict[str, Any]:
    """HTTP POST /api/park-order handler."""
    oid = str(body["order_id"])
    reason = str(body.get("reason") or "").strip()
    return park_order(board, oid, reason=reason)
