"""Disposable Git branch lifecycle, revert, merge, and checkpoint restore helpers."""

import subprocess
from pathlib import Path

from factory.board import safe_order_id

WORK_BRANCH_PREFIX = "wo/"
_GIT_IDENTITY = ("-c", "user.name=Cauldron", "-c", "user.email=cauldron@local")


def _run_git(repo_root: Path, *args: str) -> str:
    """Run a git subcommand safely without shell expansion and return stdout."""
    proc = subprocess.run(["git", *args], cwd=repo_root, check=True, capture_output=True, text=True)
    return proc.stdout.strip()


def current_branch(repo_root: Path) -> str:
    """Return the active Git branch name."""
    return _run_git(repo_root, "rev-parse", "--abbrev-ref", "HEAD")


def is_clean_tree(repo_root: Path) -> bool:
    """Return True if the repo has no uncommitted or untracked changes."""
    return _run_git(repo_root, "status", "--porcelain") == ""


def _branch_exists(repo_root: Path, branch: str) -> bool:
    try:
        _run_git(repo_root, "rev-parse", "--verify", f"refs/heads/{branch}")
        return True
    except (RuntimeError, subprocess.CalledProcessError):
        return False


def _is_branch_merged(repo_root: Path, branch: str, base_branch: str) -> bool:
    try:
        merged_out = _run_git(repo_root, "branch", "--merged", base_branch)
        return any(line.strip().lstrip("* ") == branch for line in merged_out.splitlines())
    except (RuntimeError, subprocess.CalledProcessError):
        return False


def create_work_branch(
    repo_root: Path,
    order_id: str,
    base_branch: str = "main",
) -> str:
    """Create or reset a disposable wo/<id> branch from a clean base branch."""
    branch = f"{WORK_BRANCH_PREFIX}{safe_order_id(order_id)}"
    current = _run_git(repo_root, "branch", "--show-current").strip()
    if current == branch:
        if not is_clean_tree(repo_root):
            _run_git(repo_root, "add", "-A")
            _run_git(repo_root, *_GIT_IDENTITY, "commit", "-m", f"wip: auto-save before resuming {order_id}")
        return branch

    if not is_clean_tree(repo_root):
        raise RuntimeError("Working tree is dirty; commit or stash before starting a Work Order")

    _run_git(repo_root, "checkout", base_branch)
    _run_git(repo_root, "checkout", "-B", branch)
    return branch


def time_travel_revert(repo_root: Path) -> str:
    """Hard-reset working tree and remove untracked files — strictly on wo/* branches."""
    branch = current_branch(repo_root)
    if not branch.startswith(WORK_BRANCH_PREFIX):
        raise RuntimeError(
            f"Time Travel blocked: active branch '{branch}' is not a disposable '{WORK_BRANCH_PREFIX}*' branch"
        )
    _run_git(repo_root, "reset", "--hard", "HEAD")
    _run_git(repo_root, "clean", "-fd")
    return branch


def return_to_branch(repo_root: Path, branch: str = "main") -> None:
    """Switch back to the base branch after a run or revert."""
    _run_git(repo_root, "checkout", branch)


def merge_work_branch(
    repo_root: Path, order_id: str, base_branch: str = "main"
) -> dict[str, str]:
    """Safely merge wo/<order_id> into base_branch with --no-ff."""
    branch = f"wo/{order_id}"
    if not _branch_exists(repo_root, branch):
        raise RuntimeError(f"Branch not found: {branch}")

    if current_branch(repo_root) == branch and not is_clean_tree(repo_root):
        _run_git(repo_root, "add", "-A")
        _run_git(repo_root, *_GIT_IDENTITY, "commit", "-m", f"chore(cauldron): snapshot {branch} before merge")

    _run_git(repo_root, "checkout", base_branch)
    try:
        _run_git(repo_root, *_GIT_IDENTITY, "merge", "--no-ff", branch, "-m", f"feat(cauldron): merge {branch}")
    except (RuntimeError, subprocess.CalledProcessError) as exc:
        try:
            _run_git(repo_root, "merge", "--abort")
        except (RuntimeError, subprocess.CalledProcessError):
            pass
        raise RuntimeError(f"Merge conflict on {branch}: {exc}") from exc

    commit = _run_git(repo_root, "rev-parse", "--short", "HEAD")
    return {"merged_branch": branch, "base_branch": base_branch, "commit": commit}


def restore_checkpoint(
    repo_root: Path, commit_sha: str, base_branch: str = "main"
) -> dict[str, str]:
    """Non-destructively restore base_branch files to commit_sha and record a new commit."""
    sha = commit_sha.strip()
    if not sha:
        raise ValueError("Missing checkpoint commit")
    _run_git(repo_root, "checkout", base_branch)
    _run_git(repo_root, "checkout", sha, "--", ".")
    if not is_clean_tree(repo_root):
        _run_git(repo_root, "add", "-A")
        _run_git(repo_root, *_GIT_IDENTITY, "commit", "-m", f"chore(cauldron): restore checkpoint {sha}")
    new_sha = _run_git(repo_root, "rev-parse", "--short", "HEAD")
    return {"restored_from": sha, "head_commit": new_sha, "base_branch": base_branch}


def _validate_project_repo(repo_root: Path, projects_root: Path | None = None) -> Path:
    import factory.projects as projects_mod

    target = repo_root.resolve()
    allowed_root = (projects_root or projects_mod.DEFAULT_PROJECTS_ROOT).resolve()
    protected = {(Path.home() / "ai-datacenter").resolve(), Path(__file__).resolve().parent.parent}
    if any(target == p or p in target.parents for p in protected):
        raise RuntimeError(f"Refusing to reset protected repository: {target}")
    if target.parent != allowed_root:
        raise RuntimeError(f"Refusing to reset path outside projects root ({allowed_root}): {target}")
    if not target.is_dir() or not (target / ".git").exists():
        raise RuntimeError(f"Not a git project repository: {target}")
    top = Path(_run_git(target, "rev-parse", "--show-toplevel")).resolve()
    if top != target:
        raise RuntimeError(f"Refusing to reset nested path (git root is {top}): {target}")
    return target


def reset_project_tree(
    repo_root: Path, *, projects_root: Path | None = None
) -> dict[str, list[str]]:
    """Discard uncommitted tracked & untracked changes strictly inside ~/projects/<slug>/."""
    target = _validate_project_repo(repo_root, projects_root=projects_root)
    proc = subprocess.run(
        ["git", "status", "--porcelain", "-uall"],
        cwd=target,
        check=True,
        capture_output=True,
        text=True,
    )
    reset_files: list[str] = []
    removed_files: list[str] = []
    for line in proc.stdout.splitlines():
        if len(line) < 4:
            continue
        xy, rel = line[:2], line[3:].strip().split(" -> ")[-1].strip('"')
        (removed_files if xy == "??" or xy[0] == "A" else reset_files).append(rel)
    if reset_files or removed_files:
        _run_git(target, "reset", "-q", "HEAD")
        _run_git(target, "checkout", "--", ".")
        _run_git(target, "clean", "-fd")
    return {"reset_files": sorted(reset_files), "removed_files": sorted(removed_files)}


def delete_work_branch(
    repo_root: Path | None, order_id: str, base_branch: str = "main"
) -> bool:
    """Force-delete disposable wo/<id> branch if present; return True if deleted."""
    if repo_root is None or not (repo_root / ".git").exists():
        return False
    branch = f"{WORK_BRANCH_PREFIX}{safe_order_id(order_id)}"
    if not _branch_exists(repo_root, branch):
        return False
    try:
        if current_branch(repo_root) == branch:
            time_travel_revert(repo_root)
            target = base_branch if _branch_exists(repo_root, base_branch) else "master"
            _run_git(repo_root, "checkout", target)
        _run_git(repo_root, "branch", "-D", branch)
        return True
    except (RuntimeError, OSError, subprocess.CalledProcessError):
        return False
