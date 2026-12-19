"""Reviewer turn execution and per-slice commit helper for the Cauldron runner."""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from factory.board import move_order
from factory.git_ops import commit_slice
from factory.models import resolve_role_model
from factory.rag_lessons import record_review_lessons
from factory.reviewer import DEFAULT_MODEL, SYSTEM_PROMPT, build_review_packet
from factory.runner_coder import save_order_in_place
from factory.runner_telemetry import RunMetrics
from factory.scars import record_scar
from factory.schemas import ReviewResult, WorkOrder
from factory.telemetry import append_turn_log


@dataclass(frozen=True)
class SliceCtx:
    """Immutable per-slice position, base git ref, and finality metadata."""

    idx: int | None
    pos: int
    total: int
    base_ref: str
    is_last: bool


def _review_tokens(review: ReviewResult, active_order: WorkOrder, diff_text: str, gate_out: str) -> int:
    if review.tokens_used > 0:
        return review.tokens_used
    packet = build_review_packet(active_order, diff_text, gate_out)
    return max(1, (len(SYSTEM_PROMPT) + len(packet) + len(review.model_dump_json())) // 4)


def _commit_approved_slice(
    repo_root: Path | None, board_root: Path, order: WorkOrder,
    slice_idx: int, slice_pos: int, total_slices: int, slice_label: str | None,
) -> None:
    if repo_root is None:
        return
    sha = commit_slice(repo_root, order.id, slice_pos, total_slices, order.slices[slice_idx].title)
    if sha:
        append_turn_log(
            board_root, order.id, "system", "git",
            f"Committed slice {slice_pos}/{total_slices} ({sha})", slice_label=slice_label,
        )


def _record_slice_lessons(order: WorkOrder, review: ReviewResult) -> None:
    if not review.lesson_learned:
        return
    try:
        record_review_lessons(
            review.lesson_learned,
            project=order.project,
            order_id=order.id,
            verdict=review.verdict,
            score=review.score,
        )
    except Exception as exc:  # noqa: BLE001
        logging.getLogger(__name__).debug("RAG lesson feed skipped: %s", exc)


def run_review_step(
    order: WorkOrder, active_order: WorkOrder, metrics: RunMetrics, *,
    repo_root: Path | None = None, board_root: Path,
    review_fn: Callable[[WorkOrder, str, str], ReviewResult],
    slice_idx: int | None, is_last_slice: bool, has_more_loops: bool,
    slice_pos: int = 1, total_slices: int = 1,
) -> tuple[WorkOrder, bool]:
    """Move order to review, invoke reviewer on slice diff, commit approved slices, and return (order, approved)."""
    order = move_order(board_root, order.id, "in_progress", "review")
    metrics.review_loops += 1
    review_diff = metrics.slice_diff or metrics.git_diff
    t0 = time.monotonic()
    review = review_fn(active_order, review_diff, metrics.gate_out)
    turn_tokens = _review_tokens(review, active_order, review_diff, metrics.gate_out)
    metrics.reviewer_tokens += turn_tokens
    metrics.review = review
    metrics.review_lat = round(time.monotonic() - t0, 2)
    rv_model = review.served_model or resolve_role_model("reviewer", board_root, fallback=DEFAULT_MODEL)
    rv_metrics: dict[str, int | float | str | bool] = {"duration_s": metrics.review_lat}
    if rv_model:
        rv_metrics["served_model"] = rv_model
    if review.prompt_tokens:
        rv_metrics["prompt_tokens"] = review.prompt_tokens
    if review.completion_tokens:
        rv_metrics["completion_tokens"] = review.completion_tokens
    if review.watts_measured and review.avg_watts is not None:
        rv_metrics.update({"avg_watts": review.avg_watts, "watts_measured": True})
    append_turn_log(
        board_root, order.id, "reviewer", review.verdict.lower(), review.summary,
        metrics=rv_metrics, slice_label=metrics.active_slice, tokens=turn_tokens, model=rv_model,
    )
    _record_slice_lessons(order, review)
    if review.verdict == "APPROVE":
        if slice_idx is not None:
            order.slices[slice_idx].status = "complete"
            save_order_in_place(board_root, order)
            _commit_approved_slice(repo_root, board_root, order, slice_idx, slice_pos, total_slices, metrics.active_slice)
        next_stage = "complete" if is_last_slice else "in_progress"
        return move_order(board_root, order.id, "review", next_stage), True
    record_scar(repo_root, review)
    metrics.feedback = "\n".join(review.issues) or review.summary
    if has_more_loops:
        order = move_order(board_root, order.id, "review", "in_progress")
    return order, False
