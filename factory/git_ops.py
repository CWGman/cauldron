"""Disposable Git branch management, noise-filtered diffs, and branch reviews."""

import subprocess
from pathlib import Path
from typing import Any

from factory.git_branch import (
    WORK_BRANCH_PREFIX,
    _branch_exists,
    _is_branch_merged,
    _run_git,
    create_work_branch,
    current_branch,
    delete_work_branch,
    is_clean_tree,
    merge_work_branch,
    reset_project_tree,
    restore_checkpoint,
    return_to_branch,
    time_travel_revert,
)
from factory.git_diff import (
    DIFF_EXCLUDES,
    NOISE_DIRS,
    _git_exclude_args,
    _is_noise,
    _is_review_noise,
    commit_slice,
    get_slice_diff,
    get_work_diff,
    head_commit,
)

__all__ = [
    "DIFF_EXCLUDES", "NOISE_DIRS", "WORK_BRANCH_PREFIX", "_is_noise", "_is_review_noise",
    "commit_slice", "create_work_branch", "current_branch", "delete_work_branch", "get_branch_review",
    "get_slice_diff", "get_work_diff", "head_commit", "is_clean_tree",
    "merge_work_branch", "reset_project_tree", "restore_checkpoint",
    "return_to_branch", "stash_dirty_tree", "time_travel_revert",
]


def stash_dirty_tree(repo_root: Path, label: str) -> bool:
    """Auto-stash tracked and untracked changes before branching; return True if stashed."""
    if not _run_git(repo_root, "status", "--porcelain"):
        return False
    _run_git(
        repo_root,
        "-c", "user.name=Cauldron",
        "-c", "user.email=cauldron@local",
        "stash", "push", "-u", "-m", f"cauldron-auto-stash: {label}",
    )
    return True


def _collect_numstat_files(repo_root: Path, base_branch: str, branch: str) -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = []
    try:
        numstat = _run_git(
            repo_root, "diff", "--numstat", f"{base_branch}...{branch}", "--", ".", *_git_exclude_args()
        )
    except (RuntimeError, subprocess.CalledProcessError):
        return files
    for line in numstat.splitlines():
        parts = line.split("\t")
        if len(parts) != 3 or _is_noise(parts[2]):
            continue
        added = int(parts[0]) if parts[0].isdigit() else 0
        removed = int(parts[1]) if parts[1].isdigit() else 0
        files.append({"path": parts[2], "added": added, "removed": removed})
    return files


def _append_dirty_files(repo_root: Path, files: list[dict[str, Any]]) -> None:
    seen = {f["path"] for f in files}
    try:
        status_out = _run_git(repo_root, "status", "--porcelain", "-uall")
    except (RuntimeError, subprocess.CalledProcessError):
        return
    for line in status_out.splitlines():
        if len(line) < 4:
            continue
        rel = line[3:].strip().split(" -> ")[-1].strip('"')
        if _is_noise(rel) or rel in seen:
            continue
        fp = repo_root / rel
        added = len(fp.read_text(encoding="utf-8", errors="replace").splitlines()) if fp.is_file() else 0
        files.append({"path": rel, "added": added, "removed": 0})
        seen.add(rel)


def get_branch_review(
    repo_root: Path, order_id: str, base_branch: str = "main"
) -> dict[str, Any]:
    """Return noise-filtered changed files (+/-) and unified diff for wo/<order_id>."""
    branch = f"wo/{order_id}"
    if not _branch_exists(repo_root, branch):
        return {
            "branch": branch, "base_branch": base_branch, "exists": False,
            "merged": False, "files": [], "diff": "",
        }

    merged = _is_branch_merged(repo_root, branch, base_branch)
    files = _collect_numstat_files(repo_root, base_branch, branch)
    try:
        diff_text = _run_git(
            repo_root, "diff", f"{base_branch}...{branch}", "--", ".", *_git_exclude_args()
        )
    except (RuntimeError, subprocess.CalledProcessError):
        diff_text = ""

    if current_branch(repo_root) == branch:
        if not is_clean_tree(repo_root):
            merged = False
            _append_dirty_files(repo_root, files)
        live = get_work_diff(repo_root, base_branch)
        if len(live) > len(diff_text):
            diff_text = live

    if diff_text:
        diff_text = "\n".join(
            ln for ln in diff_text.splitlines()
            if not (ln.startswith("# UNTRACKED: ") and _is_noise(ln[13:]))
        )

    truncated = len(diff_text) > 40000
    if truncated:
        diff_text = diff_text[:40000] + "\n... [diff truncated at 40k chars]"

    return {
        "branch": branch, "base_branch": base_branch, "exists": True,
        "merged": merged, "files": files, "diff": diff_text, "truncated": truncated,
    }
