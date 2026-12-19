"""Queue priority reordering helpers for Cauldron queued Work Orders."""

from __future__ import annotations

from pathlib import Path

from factory.board import list_orders, safe_order_id, stage_dir
from factory.schemas import WorkOrder


def _write_queue_order(queue_dir: Path, order: WorkOrder) -> None:
    path = queue_dir / f"{safe_order_id(order.id)}.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(order.model_dump_json(indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def reorder_queue_order(board_root: Path, order_id: str, direction: str) -> list[WorkOrder]:
    """Move a queued Work Order up or down by reassigning strictly descending priorities."""
    clean_dir = str(direction or "").strip().lower()
    if clean_dir not in {"up", "down"}:
        raise ValueError("direction must be 'up' or 'down'")
    orders = list_orders(board_root, "queue")
    target_sid = safe_order_id(order_id)
    idx = next((i for i, wo in enumerate(orders) if safe_order_id(wo.id) == target_sid), -1)
    if idx < 0:
        raise FileNotFoundError(f"Queued Work Order not found: {target_sid}")
    swap_idx = idx - 1 if clean_dir == "up" else idx + 1
    if 0 <= swap_idx < len(orders):
        orders[idx], orders[swap_idx] = orders[swap_idx], orders[idx]
    queue_dir = stage_dir(board_root, "queue")
    total = len(orders)
    reordered: list[WorkOrder] = []
    for pos, wo in enumerate(orders):
        desired = total - pos
        updated = wo.model_copy(update={"priority": desired}) if wo.priority != desired else wo
        if updated is not wo:
            _write_queue_order(queue_dir, updated)
        reordered.append(updated)
    return reordered
