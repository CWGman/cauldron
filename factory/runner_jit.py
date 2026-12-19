"""Just-in-Time (JIT) Lead Dev slicing and auto-checkpoint helpers for Cauldron runner."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

from factory import blueprint as bp_store
from factory import lead_dev
from factory import notebooks as nb_store
from factory.blueprint_spec import compile_reply_spec
from factory.board import safe_order_id, stage_dir
from factory.failover import FailoverExhaustedError
from factory.lead_dev_meta import log_lead_dev_slicing
from factory.lib_docs import load_blueprint_libraries
from factory.model_runtime import track_slicing_job, track_worker_slot
from factory.models import resolve_role_model
from factory.pause_ctrl import SystemPausedError
from factory.queue_lock import find_project_blocker, load_auto_checkpoint
from factory.runner_coder import save_order_in_place
from factory.schemas import WorkOrder, WorkOrderSlice
from factory.scroll_stamp import DEFAULT_STAMP_MODEL
from factory.telemetry import append_turn_log
from factory.ui_checkpoints import merge_order_to_main


def _extend_unique(target: list[str], items: list[str]) -> None:
    for item in items:
        if item not in target:
            target.append(item)


def _build_jit_spec_and_libs(order: WorkOrder) -> tuple[str, list[str]]:
    raw = (order.raw_request or order.goal).strip()
    proj = str(order.project or "").strip()
    if not proj or proj == "general":
        return raw, []
    try:
        bp = bp_store.load_blueprint(nb_store.DEFAULT_ROOT, proj)
    except (FileNotFoundError, ValueError):
        return raw, load_blueprint_libraries(proj)
    libs = list(bp.get("libraries") or [])
    spec = raw if order.is_quick_fix else compile_reply_spec(bp, proj, raw)
    return spec, libs


def _plan_to_slices(order_id: str, raw_orders: list[WorkOrder]) -> tuple[list[WorkOrderSlice], list[str], list[str]]:
    slices: list[WorkOrderSlice] = []
    all_files: list[str] = []
    all_tests: list[str] = []
    for idx, raw in enumerate(raw_orders, start=1):
        slices.append(
            WorkOrderSlice(
                id=f"{order_id}-S{idx}",
                title=raw.title,
                goal=raw.goal,
                target_files=list(raw.target_files),
                acceptance_tests=list(raw.acceptance_tests),
            )
        )
        _extend_unique(all_files, raw.target_files)
        _extend_unique(all_tests, raw.acceptance_tests)
    return slices, all_files, all_tests


def resolve_pending_slice(order: WorkOrder, repo_root: Path, board_root: Path) -> WorkOrder:
    """Invoke Lead Dev JIT against live repo state when order.pending_slice is True."""
    if not order.pending_slice:
        return order
    blocker = find_project_blocker(board_root, order.project, exclude_id=order.id)
    if blocker is not None and blocker.get("reason") == "blocked_by_parked":
        msg = f"JIT slicing held: {blocker['order_id']} parked on error with unmerged branch"
        append_turn_log(board_root, order.id, "system", "blocked", msg)
        raise RuntimeError(msg)
    spec_for_lead, libs = _build_jit_spec_and_libs(order)
    model = resolve_role_model("lead_dev", board_root, fallback=DEFAULT_STAMP_MODEL)
    slicing_since = time.time()
    t0 = time.monotonic()
    try:
        with (
            track_worker_slot("lead_dev", "Lead Dev", f"Slicing {order.project}"),
            track_slicing_job(order.title, order.project, started_at=order.started_at, active_since=slicing_since),
        ):
            plan = lead_dev.plan_spec(
                spec_for_lead,
                repo_root,
                answers=["Proceed with sensible defaults and slice directly into Work Orders."],
                model=model,
                board_root=board_root,
                is_quick_fix=order.is_quick_fix,
                project=order.project,
                libraries=libs,
                order_id=order.id,
            )
    except (SystemPausedError, FailoverExhaustedError):
        raise
    except Exception as exc:
        append_turn_log(board_root, order.id, "lead_dev", "error", f"JIT slicing failed: {exc}", model=model)
        raise RuntimeError(f"JIT Lead Dev slicing failed: {exc}") from exc

    ld_model = plan.served_model or model
    if plan.status != "ready" or not plan.work_orders:
        reason = "Lead Dev requested clarification" if plan.status != "ready" else "Lead Dev returned 0 slices"
        append_turn_log(board_root, order.id, "lead_dev", "error", f"JIT slicing failed: {reason}", model=ld_model)
        raise RuntimeError(f"JIT Lead Dev slicing failed: {reason}")

    slices, all_files, all_tests = _plan_to_slices(order.id, plan.work_orders)
    updated = order.model_copy(
        update={
            "slices": slices,
            "target_files": all_files,
            "acceptance_tests": all_tests,
            "goal": spec_for_lead,
            "pending_slice": False,
        }
    )
    save_order_in_place(board_root, updated)
    log_lead_dev_slicing(
        board_root, order.id, plan, model=model, action="jit_slice",
        summary=f"JIT sliced into {len(slices)} slice(s) against live repo",
        fallback_tokens=(len(spec_for_lead) + len(updated.model_dump_json())) // 4,
        duration_s=time.monotonic() - t0, slices=len(slices),
    )
    return updated


def maybe_auto_checkpoint(order: WorkOrder, repo_root: Path, board_root: Path) -> WorkOrder:
    """Auto-merge and archive an approved complete order when auto_checkpoint is enabled."""
    if order.status != "complete" or not load_auto_checkpoint(board_root):
        return order
    try:
        res = merge_order_to_main(
            order.id,
            repo_root,
            board_root,
            check_active_conflict=False,
            target_repo_override=repo_root,
        )
    except (RuntimeError, OSError, ValueError, FileNotFoundError, subprocess.SubprocessError) as exc:
        append_turn_log(
            board_root,
            order.id,
            "system",
            "auto_checkpoint_error",
            f"Auto-merge skipped (left in complete): {exc}",
        )
        return order

    sha = str(res.get("commit") or "").strip()
    suffix = f" ({sha})" if sha else ""
    append_turn_log(
        board_root,
        order.id,
        "system",
        "auto_checkpoint",
        f"Auto-merged to main{suffix}",
    )
    saved_path = stage_dir(board_root, "saved") / f"{safe_order_id(order.id)}.json"
    if saved_path.is_file():
        return WorkOrder.model_validate_json(saved_path.read_text(encoding="utf-8"))
    return order.model_copy(update={"status": "saved", "checkpoint_commit": sha or None})
