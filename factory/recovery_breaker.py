"""Same-error recovery circuit breaker for inserted repair slices."""

from __future__ import annotations

from pathlib import Path

from factory.board import move_order
from factory.failure_digest import normalize_error_signature
from factory.recovery import is_recovery_slice
from factory.run_helpers import save_order_in_place
from factory.runner_telemetry import RunMetrics
from factory.schemas import WorkOrder
from factory.telemetry import append_turn_log

RECOVERY_ABORT_MSG = "Repair slice repeated the same root error — moved to Drafts for inspection"


def _matches_recovery_sig(expected_sig: str, metrics: RunMetrics) -> bool:
    for text in (metrics.feedback, metrics.gate_out):
        if text and normalize_error_signature(text) == expected_sig:
            return True
    return False


def maybe_trip_recovery_breaker(
    order: WorkOrder,
    board_root: Path,
    slice_idx: int | None,
    metrics: RunMetrics,
) -> tuple[WorkOrder, bool]:
    """Abort repair slice immediately to Drafts if it repeats the pre-recovery root error."""
    if slice_idx is None or not order.recovery_error_sig:
        return order, False
    if not is_recovery_slice(order.slices[slice_idx]):
        return order, False
    if not _matches_recovery_sig(order.recovery_error_sig, metrics):
        return order, False
    order.slices[slice_idx].status = "failed"
    order.parked_on_error = True
    order.parked_reason = RECOVERY_ABORT_MSG
    save_order_in_place(board_root, order)
    order = move_order(board_root, order.id, order.status, "draft")
    append_turn_log(
        board_root, order.id, "system", "recovery_abort", RECOVERY_ABORT_MSG,
        slice_label=metrics.active_slice,
    )
    return order, True
