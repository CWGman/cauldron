"""Cauldron Work Order runner: WoL warm-up, Coder loop, gates, review, telemetry."""

import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from factory import git_ops, runner_coder, runner_gates, runner_jit, runner_telemetry
from factory.board import move_order
from factory.failover import FailoverExhaustedError
from factory.guards import NoProgressGuard
from factory.model_runtime import set_active_worker
from factory.models import load_active_models
from factory.order_park import park_order
from factory.pause_ctrl import SystemPausedError
from factory.projects import ensure_project_dir
from factory.queue_lock import pick_next_unblocked_order
from factory.recovery_breaker import maybe_trip_recovery_breaker
from factory.reviewer import review_work_order
from factory.run_helpers import LOCAL_CODER_MODEL, format_slice_label, pick_coder_model
from factory.runner_cli import run_cli
from factory.runner_review import SliceCtx
from factory.schemas import OrderTelemetry, ReviewResult, WorkOrder
from factory.telemetry import append_turn_log, is_paused

DEFAULT_CODER_MODEL, DEFAULT_DATASET_PATH = LOCAL_CODER_MODEL, Path("/mnt/data/datasets/work_orders.jsonl")
DEFAULT_RUFF_CMD, DEFAULT_PYTEST_CMD = runner_gates.DEFAULT_RUFF_CMD, runner_gates.DEFAULT_PYTEST_CMD
RunnerFn, GateFn = runner_coder.RunnerFn, runner_gates.GateFn
_run_cmd, _run_preview_gate = runner_coder.run_cmd, runner_gates.run_preview_gate
_default_coder, _default_gates = runner_coder.default_coder, runner_gates.default_gates
_build_coder_prompt, _diff_stats = runner_coder.build_coder_prompt, runner_telemetry.diff_stats
_strip_ansi, _save_order_in_place = runner_coder.strip_ansi, runner_coder.save_order_in_place

__all__ = [
    "DEFAULT_CODER_MODEL", "DEFAULT_DATASET_PATH", "DEFAULT_PYTEST_CMD", "DEFAULT_RUFF_CMD",
    "GateFn", "RunnerFn", "_build_coder_prompt", "_default_coder", "_default_gates",
    "_diff_stats", "_run_cmd", "_run_preview_gate", "_save_order_in_place", "_strip_ansi",
    "main", "process_next_queued", "run_work_order",
]


@dataclass(frozen=True)
class _RunCtx:
    repo_root: Path
    board_root: Path
    max_loops: int
    enable_error_search: bool
    coder_fn: RunnerFn
    gate_fn: GateFn
    review_fn: Callable[[WorkOrder, str, str], ReviewResult]
    coder_model: str
    is_local: bool
    start_ts: float


def _persist_live(order: WorkOrder, metrics: runner_telemetry.RunMetrics, ctx: _RunCtx) -> None:
    runner_telemetry.save_live_telemetry(order, metrics, board_root=ctx.board_root, coder_model=ctx.coder_model, is_local=ctx.is_local, start_ts=ctx.start_ts)


def _mark_paused(order: WorkOrder, metrics: runner_telemetry.RunMetrics, ctx: _RunCtx) -> tuple[WorkOrder, str]:
    metrics.paused = True
    order = runner_coder.ensure_timer_paused(ctx.board_root, order)
    append_turn_log(ctx.board_root, order.id, "system", "paused", "Hero pause", slice_label=metrics.active_slice)
    return order, "paused"


def _finish_turn(order: WorkOrder, metrics: runner_telemetry.RunMetrics, ctx: _RunCtx, status: str, timeout_diag: str) -> tuple[WorkOrder, str]:
    if status != "approved":
        metrics.feedback = runner_coder.append_timeout_diagnosis(metrics.feedback, timeout_diag)
    _persist_live(order, metrics, ctx)
    return order, status


def _execute_turn(
    order: WorkOrder, active_order: WorkOrder, metrics: runner_telemetry.RunMetrics,
    guard: NoProgressGuard, ctx: _RunCtx, sctx: SliceCtx, *, has_more_loops: bool,
) -> tuple[WorkOrder, str]:
    if is_paused(ctx.board_root):
        return _mark_paused(order, metrics, ctx)
    if order.active_since is None:
        order = order.start_active_timer()
        _save_order_in_place(ctx.board_root, order)
    set_active_worker("Coder", order.id)
    timeout_diag = runner_coder.run_coder_turn(
        order, active_order, metrics, repo_root=ctx.repo_root, board_root=ctx.board_root,
        slice_idx=sctx.idx, coder_fn=ctx.coder_fn, coder_model=ctx.coder_model, since_ref=sctx.base_ref,
    )
    _persist_live(order, metrics, ctx)
    if is_paused(ctx.board_root):
        return _mark_paused(order, metrics, ctx)
    gate_status = runner_gates.evaluate_gates_and_preview(
        order.id, metrics, guard, repo_root=ctx.repo_root, board_root=ctx.board_root,
        gate_fn=ctx.gate_fn, enable_error_search=ctx.enable_error_search,
        acceptance_tests=active_order.acceptance_tests, is_final_slice=sctx.is_last,
        since_ref=sctx.base_ref, target_files=active_order.target_files,
    )
    if is_paused(ctx.board_root):
        return _mark_paused(order, metrics, ctx)
    if gate_status != "pass":
        return _finish_turn(order, metrics, ctx, gate_status, timeout_diag)
    set_active_worker("Reviewer", order.id)
    try:
        order, approved = runner_gates.run_review_step(
            order, active_order, metrics, repo_root=ctx.repo_root, board_root=ctx.board_root,
            review_fn=ctx.review_fn, slice_idx=sctx.idx, is_last_slice=sctx.is_last,
            has_more_loops=has_more_loops, slice_pos=sctx.pos + 1, total_slices=sctx.total,
        )
    except SystemPausedError:
        return _mark_paused(order, metrics, ctx)
    return _finish_turn(order, metrics, ctx, "approved" if approved else "retry", timeout_diag)


def _run_slice(
    order: WorkOrder, metrics: runner_telemetry.RunMetrics, ctx: _RunCtx, *, slice_idx: int | None, slice_pos: int, total_slices: int,
) -> tuple[WorkOrder, bool]:
    metrics.active_slice = format_slice_label(order, slice_idx)
    metrics.feedback, metrics.slice_diff, metrics.review, metrics.review_lat = "", "", None, 0.0
    active_order = runner_coder.prepare_slice_order(order, ctx.board_root, slice_idx, slice_pos, total_slices)
    sctx = SliceCtx(slice_idx, slice_pos, total_slices, git_ops.head_commit(ctx.repo_root), runner_coder.is_final_slice(order, slice_idx))
    guard = NoProgressGuard(max_stalls=2)
    for loop_i in range(ctx.max_loops):
        order, status = _execute_turn(order, active_order, metrics, guard, ctx, sctx, has_more_loops=loop_i + 1 < ctx.max_loops)
        if status == "approved":
            return order, True
        if status == "paused":
            break
        order, tripped = maybe_trip_recovery_breaker(order, ctx.board_root, slice_idx, metrics)
        if tripped:
            return order, False
        if status == "abort":
            break
    if not metrics.paused and slice_idx is not None:
        order.slices[slice_idx].status = "failed"
        _save_order_in_place(ctx.board_root, order)
    return order, False


def _run_all_slices(order: WorkOrder, metrics: runner_telemetry.RunMetrics, ctx: _RunCtx) -> WorkOrder:
    pending, total = runner_coder.pending_slices(order)
    for s_pos, s_idx in pending:
        order, approved = _run_slice(order, metrics, ctx, slice_idx=s_idx, slice_pos=s_pos, total_slices=total)
        if metrics.paused:
            break
        if not approved:
            if order.status != "draft":
                order, _ = runner_gates.maybe_auto_recover(order, ctx.board_root, ctx.repo_root, metrics.feedback, slice_label=metrics.active_slice)
            break
    if not metrics.paused and order.status not in ("complete", "saved", "failed", "draft", "queue"):
        order = move_order(ctx.board_root, order.id, order.status, "failed")
    return order


def run_work_order(
    order: WorkOrder, repo_root: Path, board_root: Path, *,
    dataset_path: Path = DEFAULT_DATASET_PATH, max_loops: int = 3,
    wake_body_box: bool = True, cloud_ratio: float = 0.0,
    enable_error_search: bool = False, coder_fn: RunnerFn = _default_coder,
    gate_fn: GateFn = _default_gates,
    review_fn: Callable[[WorkOrder, str, str], ReviewResult] = review_work_order,
) -> OrderTelemetry:
    start_ts, models = time.monotonic(), load_active_models(board_root)
    coder_model, is_local = pick_coder_model(cloud_ratio, local_model=models["coder"], cloud_model=models["reviewer"])
    eff_coder = runner_coder.make_coder_fn(coder_model, board_root=board_root, order_id=order.id) if coder_fn is _default_coder else coder_fn
    eff_review = (lambda o, d, g: review_work_order(o, d, g, model=models["reviewer"], board_root=board_root, record_lessons=False)) if review_fn is review_work_order else review_fn
    runner_coder.ensure_coder_ready(board_root, order.id, wake_body_box=wake_body_box, is_local=is_local)
    order = move_order(board_root, order.id, "queue", "in_progress")
    metrics = runner_telemetry.RunMetrics()
    ctx = _RunCtx(repo_root, board_root, max_loops, enable_error_search, eff_coder, gate_fn, eff_review, coder_model, is_local, start_ts)
    set_active_worker("Coder", order.id)
    try:
        order = runner_jit.resolve_pending_slice(order, repo_root, board_root)
        runner_coder.prepare_work_branch(repo_root, board_root, order.id)
        order = _run_all_slices(order, metrics, ctx)
        order = runner_jit.maybe_auto_checkpoint(order, repo_root, board_root)
    except FailoverExhaustedError as exc:
        parked = park_order(board_root, order.id, reason=f"All failover models exhausted: {exc}", on_error=True)
        order = WorkOrder.model_validate(parked["order"])
    except Exception as exc:  # noqa: BLE001
        order = runner_telemetry.fail_crashed_order(board_root, order, metrics, exc)
    finally:
        set_active_worker(None)
        order = runner_coder.ensure_timer_paused(board_root, order)
    return runner_telemetry.build_and_save_telemetry(order, metrics, board_root=board_root, dataset_path=dataset_path, coder_model=coder_model, is_local=is_local, start_ts=start_ts)


def process_next_queued(repo_root: Path, board_root: Path, **kwargs: object) -> OrderTelemetry | None:
    if is_paused(board_root) or (wo := pick_next_unblocked_order(board_root)) is None:
        return None
    target_repo = ensure_project_dir(wo.project) if (wo.project and wo.project != "general") else repo_root
    return run_work_order(wo, target_repo, board_root, **kwargs)  # type: ignore[arg-type]


def main() -> None:
    runner_coder.load_gateway_env()
    run_cli(process_next_queued)


if __name__ == "__main__":
    main()
