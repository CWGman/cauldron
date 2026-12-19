"""Immediate [SYSTEM] action directive generation for first timeout or empty-diff stalls."""

from __future__ import annotations

import subprocess
from pathlib import Path

__all__ = [
    "build_first_stall_directive",
    "find_missing_or_untouched_targets",
]


def _norm_target(path_str: str) -> str:
    norm = str(path_str or "").replace("\\", "/").strip().strip('"').strip("'")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _is_concrete_path(norm: str) -> bool:
    return bool(norm) and not any(ch in norm for ch in "*?[]")


def _run_git_lines(repo_root: Path, *args: str) -> list[str] | None:
    try:
        proc = subprocess.run(["git", *args], cwd=repo_root, capture_output=True, text=True, check=False)
    except OSError:
        return None
    return [ln for ln in proc.stdout.splitlines() if ln.strip()] if proc.returncode == 0 else None


def _changed_files(repo_root: Path, since_ref: str | None) -> set[str] | None:
    if _run_git_lines(repo_root, "rev-parse", "--is-inside-work-tree") is None:
        return None
    ref = (since_ref or "HEAD").strip() or "HEAD"
    diff_lines = _run_git_lines(repo_root, "diff", "--name-only", ref)
    if diff_lines is None:
        diff_lines = _run_git_lines(repo_root, "diff", "--name-only") or []
    changed = {_norm_target(ln) for ln in diff_lines if ln.strip()}
    for st_line in _run_git_lines(repo_root, "status", "--porcelain", "-uall") or []:
        raw = st_line[3:].strip() if len(st_line) > 3 else ""
        if " -> " in raw:
            raw = raw.split(" -> ", 1)[1].strip()
        if parsed := _norm_target(raw):
            changed.add(parsed)
    return changed


def find_missing_or_untouched_targets(
    repo_root: Path | None,
    target_files: list[str] | None,
    *,
    since_ref: str | None = None,
) -> tuple[list[str], list[str], bool]:
    """Return (missing_on_disk, untouched_in_diff, is_empty_diff) for concrete target_files."""
    if repo_root is None or not target_files:
        return [], [], False
    concrete = [n for raw in target_files if _is_concrete_path(n := _norm_target(raw))]
    if not concrete:
        return [], [], False
    changed = _changed_files(repo_root, since_ref)
    missing: list[str] = []
    untouched: list[str] = []
    for rel in concrete:
        if not (repo_root / rel).exists():
            missing.append(rel)
        elif changed is not None and rel not in changed:
            untouched.append(rel)
    return missing, untouched, (changed is not None and len(changed) == 0)


def _first_verify_command(acceptance_tests: list[str] | None) -> str:
    for cmd in acceptance_tests or []:
        cleaned = str(cmd or "").strip()
        if cleaned:
            return cleaned
    return ""


def build_first_stall_directive(
    repo_root: Path | None,
    target_files: list[str] | None,
    acceptance_tests: list[str] | None,
    *,
    timed_out: bool,
    since_ref: str | None = None,
) -> str:
    """Build a concise 2-3 line [SYSTEM] directive on first timeout or empty-diff stall."""
    missing, untouched, is_empty_diff = find_missing_or_untouched_targets(
        repo_root, target_files, since_ref=since_ref,
    )
    if not (timed_out or is_empty_diff):
        return ""
    targets = [*missing, *untouched]
    if not targets:
        return ""
    shown = ", ".join(targets[:4]) + (f" (+{len(targets) - 4} more)" if len(targets) > 4 else "")
    primary = targets[0] if len(targets) == 1 else shown
    cause = "timed out" if timed_out else "produced an empty diff"
    lines = [
        f"[SYSTEM] Previous turn {cause} with missing/untouched target file(s): {shown}.",
        f"Create/edit {primary} immediately — do NOT spend turns re-reading unrelated files.",
    ]
    if verify_cmd := _first_verify_command(acceptance_tests):
        lines.append(f"Verify with: {verify_cmd}")
    return "\n".join(lines)
