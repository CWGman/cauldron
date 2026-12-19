"""Project-level merge/revert concurrency guard and atomic branch merge cleanup."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from factory import git_ops
from factory.board import STAGE_DIRS, list_orders, safe_order_id, stage_dir


class ActiveOrderConflictError(RuntimeError):
    """Raised when mutating Git branches for a project that has another active Work Order."""


def _normalize_project(raw: object) -> str:
    return str(raw or "").strip() or "general"


def resolve_order_project(board_root: Path, order_id: str) -> str:
    """Resolve the normalized project slug for a Work Order across all Kanban stages."""
    sid = safe_order_id(order_id)
    for st in STAGE_DIRS:
        path = stage_dir(board_root, st) / f"{sid}.json"
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return "general"
        return _normalize_project(data.get("project") if isinstance(data, dict) else None)
    return "general"


def ensure_project_idle(
    board_root: Path,
    project: str,
    *,
    exclude_id: str | None = None,
    action: str = "merge",
) -> None:
    """Raise ActiveOrderConflictError if project has an active in_progress/review Work Order."""
    target_sid = safe_order_id(exclude_id) if exclude_id else None
    target_project = _normalize_project(project)
    for stage in ("in_progress", "review"):
        for active in list_orders(board_root, stage):
            if target_sid and safe_order_id(active.id) == target_sid:
                continue
            if _normalize_project(active.project) == target_project:
                raise ActiveOrderConflictError(
                    f"Cannot {action} while {active.id} is running on {target_project}. "
                    "Wait for it to finish or pause first."
                )


def ensure_no_active_project_order(
    board_root: Path, order_id: str, *, action: str = "merge"
) -> None:
    """Raise ActiveOrderConflictError if another WO for the same project is in_progress or review."""
    ensure_project_idle(
        board_root,
        resolve_order_project(board_root, order_id),
        exclude_id=order_id,
        action=action,
    )


def infer_repo_project(repo_root: Path, board_root: Path) -> str:
    """Infer project slug for a repo from its active wo/* branch or folder name."""
    proc = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    branch = proc.stdout.strip()
    if branch.startswith("wo/"):
        return resolve_order_project(board_root, branch.removeprefix("wo/"))
    folder = _normalize_project(repo_root.name)
    for stage in ("in_progress", "review"):
        if any(_normalize_project(o.project) == folder for o in list_orders(board_root, stage)):
            return folder
    return "general"


def _head_short_sha(repo_root: Path) -> str:
    proc = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], cwd=repo_root, capture_output=True, text=True, check=False
    )
    return proc.stdout.strip()


def merge_and_cleanup_branch(target_repo: Path, order_id: str) -> tuple[str, str, str, bool]:
    """Merge wo/<id> into main if unmerged, delete wo/<id>, and return (sha, branch, base, deleted)."""
    rev = git_ops.get_branch_review(target_repo, order_id)
    branch = str(rev.get("branch") or f"wo/{safe_order_id(order_id)}")
    base_branch = str(rev.get("base_branch") or "main")
    if rev.get("exists") and not rev.get("merged"):
        res = git_ops.merge_work_branch(target_repo, order_id, base_branch=base_branch)
        deleted = git_ops.delete_work_branch(target_repo, order_id, base_branch=base_branch)
        return res.get("commit", ""), res.get("merged_branch", branch), res.get("base_branch", base_branch), deleted
    if rev.get("exists"):
        if git_ops.current_branch(target_repo) == branch:
            git_ops.return_to_branch(target_repo, base_branch)
        sha = _head_short_sha(target_repo)
        return sha, branch, base_branch, git_ops.delete_work_branch(target_repo, order_id, base_branch=base_branch)
    return _head_short_sha(target_repo), branch, base_branch, False
