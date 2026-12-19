"""Sandboxed, read-only file tree, preview, and git diff helpers for Scroll's sidebar."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

SKIP_DIRS = {
    ".git", "__pycache__", ".venv", "venv", "node_modules",
    ".pytest_cache", ".ruff_cache", ".mypy_cache", ".cauldron",
}
BLOCKED_NAMES = {".env", ".env.local", "id_rsa", "id_ed25519"}
BLOCKED_SUFFIXES = {".pyc", ".pyo", ".pem", ".key", ".p12", ".sqlite", ".db"}
MAX_PREVIEW_CHARS = 24000


def build_allowed_roots(repo_root: Path, notebooks_root: Path) -> dict[str, Path]:
    """Return the explicit allowlist of browsable roots."""
    roots: dict[str, Path] = {"workspace": repo_root.resolve()}
    ai_dc = Path.cwd().resolve()
    if ai_dc != roots["workspace"]:
        roots["ai-datacenter"] = ai_dc
    if notebooks_root.resolve().is_dir():
        roots["notebooks"] = notebooks_root.resolve()
    return roots


def _is_blocked(path: Path) -> bool:
    name = path.name
    if name in SKIP_DIRS or name in BLOCKED_NAMES or name.endswith(".egg-info"):
        return True
    return bool(name.startswith(".env.") or path.suffix.lower() in BLOCKED_SUFFIXES)


def _resolve_safe(roots: dict[str, Path], root_key: str, rel_path: str) -> tuple[Path, Path]:
    if root_key not in roots:
        raise ValueError(f"Unknown root: {root_key}")
    base = roots[root_key].resolve()
    stripped = rel_path.strip()
    if "\x00" in stripped or (stripped.startswith("/") and stripped != "/"):
        raise PermissionError("Path traversal blocked")
    clean_rel = stripped.lstrip("/")
    target = (base / clean_rel).resolve() if clean_rel else base
    if not target.is_relative_to(base):
        raise PermissionError("Path traversal blocked")
    ancestors = [p for p in [target, *target.parents] if p != base and p.is_relative_to(base)]
    if target != base and any(_is_blocked(p) for p in ancestors):
        raise PermissionError("Access to restricted path blocked")
    return base, target


def _git_stdout(repo_root: Path, cmd: list[str], timeout: int = 3) -> str | None:
    try:
        proc = subprocess.run(
            cmd, cwd=repo_root, capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout if proc.returncode == 0 else None


def _parse_git_badge_line(line: str, is_diff: bool) -> tuple[str, str] | None:
    if not line.strip():
        return None
    if is_diff:
        parts = line.split("\t")
        if len(parts) < 2:
            return None
        return parts[-1], "A" if parts[0][:1] == "A" else "M"
    code = line[:2].strip()
    rel = line[3:].strip().split(" -> ")[-1]
    return rel, "A" if "?" in code or "A" in code else "M"


def _git_recent_badges(repo_root: Path) -> dict[str, str]:
    """Return {rel_path: 'A'|'M'} for uncommitted or latest-commit files."""
    badges: dict[str, str] = {}
    if not (repo_root / ".git").exists():
        return badges
    cmds = (
        (["git", "diff", "--name-status", "HEAD~1", "HEAD"], True),
        (["git", "status", "--porcelain", "-uall"], False),
    )
    for cmd, is_diff in cmds:
        stdout = _git_stdout(repo_root, cmd, timeout=2)
        if not stdout:
            continue
        for line in stdout.splitlines():
            parsed = _parse_git_badge_line(line, is_diff)
            if parsed:
                badges[parsed[0]] = parsed[1]
    return badges


def _count_tree_files(root_dir: Path) -> int:
    """Count non-blocked files recursively, pruning ignored noise directories."""
    total = 0
    for dirpath, dirnames, filenames in os.walk(root_dir):
        dirnames[:] = [d for d in dirnames if not _is_blocked(Path(d))]
        base = Path(dirpath)
        total += sum(1 for name in filenames if not _is_blocked(base / name))
    return total


def _run_git_diff(repo_root: Path, rel: str) -> str:
    """Return unified git diff for rel (working tree vs HEAD, fallback HEAD~1..HEAD)."""
    if not (repo_root / ".git").exists():
        return ""
    cmds = (
        ["git", "diff", "--no-color", "HEAD", "--", rel],
        ["git", "diff", "--no-color", "--", rel],
        ["git", "diff", "--no-color", "HEAD~1", "HEAD", "--", rel],
    )
    for cmd in cmds:
        stdout = _git_stdout(repo_root, cmd)
        if stdout and stdout.strip():
            return stdout
    return ""


def _build_entry(base: Path, child: Path, badges: dict[str, str]) -> dict[str, Any]:
    rel = child.relative_to(base).as_posix()
    is_dir = child.is_dir()
    entry: dict[str, Any] = {"name": child.name, "path": rel, "is_dir": is_dir}
    if is_dir:
        entry["file_count"] = _count_tree_files(child)
        return entry
    if not child.is_file():
        return entry
    try:
        entry["size"] = child.stat().st_size
    except OSError:
        entry["size"] = 0
    if rel in badges:
        entry["badge"] = badges[rel]
    return entry


def _clip_text(text: str, max_chars: int) -> tuple[str, bool]:
    if len(text) <= max_chars:
        return text, False
    return text[:max_chars] + "\n... [truncated]", True


def list_tree_dir(roots: dict[str, Path], root_key: str, rel_path: str = "") -> dict[str, Any]:
    """List one directory level under an allowlisted root (lazy-loaded)."""
    base, target = _resolve_safe(roots, root_key, rel_path)
    if not target.is_dir():
        raise FileNotFoundError(f"Directory not found: {rel_path or '/'}")
    badges = _git_recent_badges(base) if root_key == "workspace" else {}
    children = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    entries = [_build_entry(base, child, badges) for child in children if not _is_blocked(child)]
    result: dict[str, Any] = {
        "roots": list(roots.keys()),
        "root": root_key,
        "path": target.relative_to(base).as_posix() if target != base else "",
        "entries": entries,
    }
    if target == base:
        result["file_count"] = _count_tree_files(base)
    return result


def read_tree_file(
    roots: dict[str, Path], root_key: str, rel_path: str, max_chars: int = MAX_PREVIEW_CHARS
) -> dict[str, Any]:
    """Read a UTF-8 text file preview safely within an allowlisted root."""
    base, target = _resolve_safe(roots, root_key, rel_path)
    if not target.is_file():
        raise FileNotFoundError(f"File not found: {rel_path}")
    raw = target.read_bytes()
    if b"\x00" in raw[:2048]:
        raise ValueError("Binary file preview not supported")
    text, truncated = _clip_text(raw.decode("utf-8", errors="replace"), max_chars)
    return {
        "root": root_key, "path": target.relative_to(base).as_posix(),
        "name": target.name, "size": len(raw), "truncated": truncated, "content": text,
    }


def read_tree_diff(
    roots: dict[str, Path], root_key: str, rel_path: str, max_chars: int = MAX_PREVIEW_CHARS
) -> dict[str, Any]:
    """Return unified git diff for a safe file within an allowlisted root."""
    if not rel_path or not rel_path.strip():
        raise ValueError("File path is required")
    base, target = _resolve_safe(roots, root_key, rel_path)
    if target == base or not target.is_file():
        raise FileNotFoundError(f"File not found: {rel_path}")
    rel = target.relative_to(base).as_posix()
    diff_text, truncated = _clip_text(_run_git_diff(base, rel), max_chars)
    return {"root": root_key, "path": rel, "name": target.name, "diff": diff_text, "truncated": truncated}
