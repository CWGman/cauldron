"""Noise-filtered work diffs, slice-scoped diffs, and per-slice Git commits."""

import subprocess
from pathlib import Path

from factory.git_branch import (
    WORK_BRANCH_PREFIX,
    _run_git,
    current_branch,
    is_clean_tree,
)

NOISE_DIRS = frozenset({
    "node_modules", ".venv", "venv", "dist", "build", ".cauldron",
    "__pycache__", ".pytest_cache", ".ruff_cache",
})

DIFF_EXCLUDES = (
    "package-lock.json", "Cargo.lock", "yarn.lock", "pnpm-lock.yaml", "uv.lock", "poetry.lock",
)
_NOISE_FILES = frozenset(DIFF_EXCLUDES)


def _norm_rel(path_str: str) -> str:
    norm = path_str.replace("\\", "/").strip().strip('"')
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _is_noise(path_str: str) -> bool:
    """Return True when path_str belongs to dependency, build, cache, or lockfile noise."""
    parts = [p for p in _norm_rel(path_str).split("/") if p]
    if not parts:
        return False
    if any(part in NOISE_DIRS for part in parts):
        return True
    name = parts[-1]
    return name in _NOISE_FILES or name.endswith(".pyc")


_is_review_noise = _is_noise


def _git_exclude_args() -> list[str]:
    args: list[str] = [":(exclude)*.pyc", ":(exclude,glob)**/*.pyc"]
    for dirname in sorted(NOISE_DIRS):
        args.append(f":(exclude){dirname}")
        args.append(f":(exclude,glob)**/{dirname}/**")
    for filename in DIFF_EXCLUDES:
        args.append(f":(exclude){filename}")
        args.append(f":(exclude,glob)**/{filename}")
    return args


def _format_untracked_file(repo_root: Path, rel: str) -> str:
    p = repo_root / rel
    lines: list[str] | None = None
    if p.is_file():
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            lines = None
    if lines is None:
        return f"# UNTRACKED: {rel}"
    body = "\n".join(f"+{ln}" for ln in lines[:400])
    return (
        f"# UNTRACKED: {rel}\n"
        f"diff --git a/{rel} b/{rel}\n"
        f"new file mode 100644\n"
        f"--- /dev/null\n"
        f"+++ b/{rel}\n"
        f"@@ -0,0 +1,{len(lines)} @@\n"
        f"{body}"
    )


def head_commit(repo_root: Path) -> str:
    """Return the full HEAD commit SHA for repo_root."""
    return _run_git(repo_root, "rev-parse", "HEAD")


def commit_slice(
    repo_root: Path,
    order_id: str,
    slice_pos: int,
    total_slices: int,
    slice_title: str,
) -> str | None:
    """Commit approved slice changes on wo/<order_id>; return short SHA or None if clean."""
    branch = current_branch(repo_root)
    if not branch.startswith(WORK_BRANCH_PREFIX):
        raise RuntimeError(
            f"Refusing slice commit outside '{WORK_BRANCH_PREFIX}*' branch (on '{branch}')"
        )
    if is_clean_tree(repo_root):
        return None
    _run_git(repo_root, "add", "-A")
    if not _run_git(repo_root, "diff", "--cached", "--name-only"):
        return None
    title = " ".join(slice_title.split())[:80] or f"slice {slice_pos}"
    _run_git(
        repo_root,
        "-c", "user.name=Cauldron",
        "-c", "user.email=cauldron@local",
        "commit", "-m", f"wip(slice {slice_pos}/{total_slices}): {title}",
    )
    return _run_git(repo_root, "rev-parse", "--short", "HEAD")


def _parse_diff_header_path(header_line: str) -> str:
    marker = " b/"
    idx = header_line.rfind(marker)
    if idx != -1:
        return _norm_rel(header_line[idx + len(marker):])
    parts = header_line.split()
    return _norm_rel(parts[-1].removeprefix("b/")) if parts else ""


def _split_diff_sections(diff_text: str) -> list[tuple[str, str]]:
    if not diff_text.strip():
        return []
    sections: list[tuple[str, str]] = []
    cur_path, cur_lines = "", []
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            if cur_lines:
                sections.append((cur_path, "\n".join(cur_lines)))
            cur_path, cur_lines = _parse_diff_header_path(line), [line]
        else:
            cur_lines.append(line)
    if cur_lines:
        sections.append((cur_path, "\n".join(cur_lines)))
    return sections


def _collect_untracked_sections(repo_root: Path) -> list[tuple[str, str]]:
    untracked = _run_git(repo_root, "ls-files", "--others", "--exclude-standard")
    if not untracked:
        return []
    return [
        (_norm_rel(rel), _format_untracked_file(repo_root, rel))
        for rel in untracked.splitlines()
        if not _is_noise(rel)
    ]


def get_work_diff(repo_root: Path, base_branch: str = "main") -> str:
    """Return noise-filtered tracked diff against base_branch plus untracked files."""
    diff = _run_git(repo_root, "diff", base_branch, "--", ".", *_git_exclude_args())
    untracked_parts = [text for _, text in _collect_untracked_sections(repo_root)]
    if not untracked_parts:
        return diff
    parts = [diff, *untracked_parts] if diff else untracked_parts
    return "\n".join(parts).strip()


def get_slice_diff(
    repo_root: Path,
    since_ref: str = "HEAD",
    target_files: list[str] | None = None,
) -> str:
    """Return noise-filtered diff since since_ref with target_files prioritized first."""
    ref = since_ref.strip() or "HEAD"
    try:
        tracked = _run_git(repo_root, "diff", ref, "--", ".", *_git_exclude_args())
    except (RuntimeError, subprocess.CalledProcessError):
        return get_work_diff(repo_root)
    sections = [*_split_diff_sections(tracked), *_collect_untracked_sections(repo_root)]
    targets = {_norm_rel(f) for f in (target_files or []) if f and str(f).strip()}
    if not targets:
        return "\n".join(text for _, text in sections).strip()
    primary = [text for path, text in sections if path in targets]
    secondary = [text for path, text in sections if path not in targets]
    return "\n".join([*primary, *secondary]).strip()
