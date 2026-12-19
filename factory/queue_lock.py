"""Per-project serial queue lock, JIT pending-slice queueing, and auto-checkpoint config."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from factory import board as _board
from factory.schemas import OrderStatus, WorkOrder

BLOCKER_STAGES: tuple[OrderStatus, ...] = ("in_progress", "review", "failed", "complete")
MAX_QUEUE_SIZE = 10


def normalize_project(raw: object) -> str:
    """Return normalized project slug, defaulting to 'general'."""
    return str(raw or "").strip() or "general"


def _find_parked_blocker(board_root: Path, target_proj: str, skip_sid: str | None) -> dict[str, str] | None:
    for wo in _board.list_orders(board_root, "draft"):
        if skip_sid and _board.safe_order_id(wo.id) == skip_sid:
            continue
        if wo.parked_on_error and normalize_project(wo.project) == target_proj:
            info = {"order_id": wo.id, "stage": "draft", "reason": "blocked_by_parked", "waiting_on": wo.id}
            return {**info, "parked_reason": wo.parked_reason} if wo.parked_reason else info
    return None


def find_project_blocker(
    board_root: Path, project: str, *, exclude_id: str | None = None
) -> dict[str, str] | None:
    """Return blocker info if project has an active/failed/complete or error-parked draft WO."""
    target_proj = normalize_project(project)
    skip_sid = _board.safe_order_id(exclude_id) if exclude_id else None
    for stage in BLOCKER_STAGES:
        for wo in _board.list_orders(board_root, stage):
            if skip_sid and _board.safe_order_id(wo.id) == skip_sid:
                continue
            if normalize_project(wo.project) == target_proj:
                return {"order_id": wo.id, "stage": stage}
    return _find_parked_blocker(board_root, target_proj, skip_sid)


def annotate_queue_blockers(board_root: Path, queue_orders: list[dict[str, Any]]) -> None:
    """Attach blocked_by and waiting_on fields to serialized queued Work Orders."""
    for wo in queue_orders:
        blocker = find_project_blocker(
            board_root, str(wo.get("project") or "general"), exclude_id=str(wo.get("id") or "")
        )
        wo["blocked_by"] = blocker
        wo["waiting_on"] = blocker["order_id"] if blocker else None


def project_has_pending_or_blocker(
    board_root: Path, project: str, *, exclude_id: str | None = None
) -> bool:
    """Return True if project has an active blocker or another order already waiting in queue/."""
    if find_project_blocker(board_root, project, exclude_id=exclude_id) is not None:
        return True
    target_proj = normalize_project(project)
    skip_sid = _board.safe_order_id(exclude_id) if exclude_id else None
    for wo in _board.list_orders(board_root, "queue"):
        if skip_sid and _board.safe_order_id(wo.id) == skip_sid:
            continue
        if normalize_project(wo.project) == target_proj:
            return True
    return False


def pick_next_unblocked_order(board_root: Path) -> WorkOrder | None:
    """Return highest-priority queued WO whose project has no active blocker, or None."""
    for wo in _board.list_orders(board_root, "queue"):
        if find_project_blocker(board_root, wo.project, exclude_id=wo.id) is None:
            return wo
    return None


def enqueue_pending_slice_order(
    *,
    title: str,
    raw_request: str,
    project: str,
    source_chat_id: str | None,
    board_root: Path,
    is_quick_fix: bool = False,
) -> dict[str, Any]:
    """Queue (or draft if queue is full) an unsliced JIT WorkOrder for Lead Dev to slice at run time."""
    proj = _board.slugify_project(project)
    order_id = _board.next_order_id(board_root, proj)
    queue_full = len(_board.list_orders(board_root, "queue")) >= MAX_QUEUE_SIZE
    target_stage: OrderStatus = "draft" if queue_full else "queue"
    target_dir = _board.stage_dir(board_root, target_stage)
    target_dir.mkdir(parents=True, exist_ok=True)
    clean_req = raw_request.strip()
    order = WorkOrder(
        id=order_id,
        title=title.strip() or "Scroll Spec",
        project=proj,
        source_chat_id=source_chat_id,
        goal=clean_req,
        raw_request=clean_req,
        pending_slice=True,
        slices=[],
        status=target_stage,
        is_quick_fix=is_quick_fix,
        started_at=datetime.now(UTC),
    )
    out = target_dir / f"{order_id}.json"
    out.write_text(order.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return {
        "order_id": order_id,
        "order_ids": [order_id],
        "count": 0,
        "sliced": False,
        "pending_slice": True,
        "queued": not queue_full,
        "queue_full": queue_full,
        "path": str(out),
        "spec_mode": "jit",
    }


def load_auto_checkpoint(board_root: Path) -> bool:
    """Load persistent auto_checkpoint toggle from work_orders/meta/auto_checkpoint.json (default True)."""
    path = board_root / "meta" / "auto_checkpoint.json"
    if not path.is_file():
        return True
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return bool(data.get("enabled", True)) if isinstance(data, dict) else True
    except (OSError, json.JSONDecodeError):
        return True


def save_auto_checkpoint(board_root: Path, enabled: bool) -> bool:
    """Persist auto_checkpoint toggle to work_orders/meta/auto_checkpoint.json."""
    flag = bool(enabled)
    meta_dir = board_root / "meta"
    meta_dir.mkdir(parents=True, exist_ok=True)
    path = meta_dir / "auto_checkpoint.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"enabled": flag}, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return flag
