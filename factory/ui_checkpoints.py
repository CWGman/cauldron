"""Checkpoint, revert, recovery, and git-action POST handlers for the Cauldron UI."""

import json
from pathlib import Path
from typing import Any

from factory import git_ops
from factory.attempt_archive import archive_attempt, latest_reviewer_reason
from factory.blueprint import (
    maybe_commit_checkpoint_phase,
    maybe_refresh_blueprint_repo_state,
)
from factory.blueprint_handoff import append_checkpoint_handoff, compute_phase_stage
from factory.board import STAGE_DIRS, move_order, safe_order_id, stage_dir
from factory.merge_guard import (
    ActiveOrderConflictError,
    ensure_no_active_project_order,
    ensure_project_idle,
    infer_repo_project,
    merge_and_cleanup_branch,
)
from factory.recovery import apply_recovery_to_order, reset_order_for_revert
from factory.schemas import WorkOrder
from factory.trash import purge_order, restore_order
from factory.ui_state import order_repo, resolve_existing_order_repo

__all__ = [
    "ActiveOrderConflictError", "merge_order_to_main", "post_load_checkpoint", "post_merge_order",
    "post_purge_order", "post_recover_order", "post_reopen_order",
    "post_restore_order", "post_revert_order", "post_save_checkpoint", "post_time_travel",
    "save_order_checkpoint",
]


def _find_order_stage(board_root: Path, sid: str) -> str | None:
    for st in STAGE_DIRS:
        if (stage_dir(board_root, st) / f"{sid}.json").is_file():
            return st
    return None


def _revert_branch_if_active(repo_root: Path, sid: str) -> str | None:
    try:
        if git_ops.current_branch(repo_root) == f"wo/{sid}":
            return git_ops.time_travel_revert(repo_root)
    except RuntimeError:
        return None
    return None


def _reset_order_slices(board: Path, order: WorkOrder) -> WorkOrder:
    """Prune recovery slices, reset original slices, and zero recovery_attempts in draft storage."""
    if not order.slices and order.recovery_attempts == 0:
        return order
    updated = reset_order_for_revert(order)
    draft_path = stage_dir(board, "draft") / f"{safe_order_id(order.id)}.json"
    draft_path.write_text(updated.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return updated


def post_revert_order(body: dict[str, Any], repo: Path, board: Path) -> dict[str, Any]:
    """Revert a Work Order back to draft, archive prior attempt, and reset slices."""
    oid, sid = str(body["order_id"]), safe_order_id(str(body["order_id"]))
    found_stage = _find_order_stage(board, sid)
    if found_stage is None:
        raise FileNotFoundError(f"Work Order not found: {sid}")
    if found_stage == "draft":
        raise ValueError("Work Order is already in Drafts")
    git_reverted = None if found_stage == "queue" else _revert_branch_if_active(order_repo(board, oid, repo), sid)
    archived_attempt = archive_attempt(board, oid, sid, found_stage)
    moved = _reset_order_slices(board, move_order(board, oid, found_stage, "draft"))
    return {
        "order": moved.model_dump(mode="json"), "from_stage": found_stage, "to_stage": "draft",
        "git_reverted": git_reverted, "archived_attempt": archived_attempt,
    }


def _attach_checkpoint_blueprint(
    out: dict[str, Any], proj: str, oid: str, wo_data: dict[str, Any], target_repo: Path, board: Path
) -> None:
    is_qf = bool(wo_data.get("is_quick_fix", False))
    shipped = str(wo_data.get("title") or "")
    bp = (
        maybe_refresh_blueprint_repo_state(proj)
        if is_qf
        else maybe_commit_checkpoint_phase(proj, oid, shipped_text=shipped)
    )
    if bp is None:
        return
    bp["phase_stage"] = compute_phase_stage(bp, board)
    out["blueprint"] = bp
    if not is_qf and (handoff := append_checkpoint_handoff(proj, wo_data, bp, project_dir=target_repo)) is not None:
        out["handoff"] = handoff


def merge_order_to_main(
    order_id: str,
    repo: Path,
    board: Path,
    *,
    check_active_conflict: bool = True,
    target_repo_override: Path | None = None,
) -> dict[str, Any]:
    """Atomically merge wo/<id> into main, clean branch, archive complete -> saved, and update Blueprint."""
    if check_active_conflict:
        ensure_no_active_project_order(board, order_id)
    sid = safe_order_id(order_id)
    if not (stage_dir(board, "complete") / f"{sid}.json").is_file():
        raise FileNotFoundError(f"Complete Work Order not found: {sid}")
    target_repo = target_repo_override if target_repo_override is not None else order_repo(board, order_id, repo)
    commit_sha, merged_branch, base_branch, branch_deleted = merge_and_cleanup_branch(target_repo, order_id)
    move_order(board, order_id, "complete", "saved")
    saved_path = stage_dir(board, "saved") / f"{sid}.json"
    wo_data = json.loads(saved_path.read_text(encoding="utf-8"))
    wo_data["checkpoint_commit"] = commit_sha or None
    saved_path.write_text(json.dumps(wo_data, indent=2), encoding="utf-8")
    out: dict[str, Any] = {
        "order_id": order_id, "status": "saved", "commit": commit_sha,
        "merged_branch": merged_branch, "base_branch": base_branch, "branch_deleted": branch_deleted,
    }
    _attach_checkpoint_blueprint(out, str(wo_data.get("project") or ""), order_id, wo_data, target_repo, board)
    return out


save_order_checkpoint = merge_order_to_main


def post_save_checkpoint(body: dict[str, Any], repo: Path, board: Path) -> dict[str, Any]:
    """Backward-compatible alias for atomic merge-to-main and archive."""
    return merge_order_to_main(str(body["order_id"]), repo, board)


def post_load_checkpoint(body: dict[str, Any], repo: Path, board: Path) -> dict[str, Any]:
    """Non-destructively revert main to a merged Work Order's recorded commit."""
    oid = str(body["order_id"])
    sid = safe_order_id(oid)
    p = stage_dir(board, "saved") / f"{sid}.json"
    if not p.is_file():
        raise FileNotFoundError(f"Merged record not found: {sid}")
    ensure_no_active_project_order(board, oid, action="revert")
    wo_data = json.loads(p.read_text(encoding="utf-8"))
    sha = str(wo_data.get("checkpoint_commit") or "").strip()
    if not sha:
        raise ValueError("No git commit recorded for this merged Work Order")
    target_repo = resolve_existing_order_repo(board, oid, repo)
    if target_repo is None:
        raise FileNotFoundError("Project files removed from disk")
    return git_ops.restore_checkpoint(target_repo, sha)


def post_recover_order(body: dict[str, Any], repo: Path, board: Path) -> dict[str, Any]:
    """Generate and attach a recovery slice for a failed Work Order."""
    oid = str(body["order_id"])
    reason = str(body.get("reason") or "").strip() or latest_reviewer_reason(board, oid)
    return apply_recovery_to_order(board, oid, order_repo(board, oid, repo), reason or "Slice failed review/gates")


def post_reopen_order(body: dict[str, Any], _repo: Path, board: Path) -> dict[str, Any]:
    """Move a merged Work Order back to draft."""
    oid = str(body["order_id"])
    move_order(board, oid, "saved", "draft")
    return {"order_id": oid, "status": "draft"}


def post_merge_order(body: dict[str, Any], repo: Path, board: Path) -> dict[str, Any]:
    """Atomically merge wo/<id> into main, clean up branch, archive to saved/, and refresh Blueprint."""
    return merge_order_to_main(str(body["order_id"]), repo, board)


def post_time_travel(body: dict[str, Any], repo: Path, board: Path) -> dict[str, Any]:
    """Revert the active wo/* branch via rollback, blocked if another WO is active in the project."""
    oid = str(body.get("order_id") or "").strip()
    if oid:
        ensure_no_active_project_order(board, oid, action="revert")
    else:
        proj = str(body.get("project") or "").strip() or infer_repo_project(repo, board)
        ensure_project_idle(board, proj, action="revert")
    return {"reverted_branch": git_ops.time_travel_revert(repo)}


def post_restore_order(body: dict[str, Any], _repo: Path, board: Path) -> dict[str, Any]:
    """Restore a soft-deleted Work Order from _trash/ back into draft/."""
    restored = restore_order(board, str(body["order_id"]))
    return {"order_id": restored.id, "status": restored.status, "order": restored.model_dump(mode="json")}


def post_purge_order(body: dict[str, Any], repo: Path, board: Path) -> dict[str, Any]:
    """Permanently purge a Work Order from _trash/ and delete its wo/<id> branch."""
    return purge_order(board, str(body["order_id"]), repo_root=repo)
