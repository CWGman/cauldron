"""Per-notebook isolated Git project directory helpers (~/projects/<slug>/)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from factory import project_cleanup as _cleanup
from factory.preview_adapters import resolve_preview_target
from factory.repo_map import IGNORED_DIRS, build_symbol_skeleton, is_ignored_path
from factory.slugs import CHATS_BUCKET, SPECS_BUCKET, slugify
from factory.spec_diff import (
    FRESH_SPEC_DIFF_RATIO,
    detect_spec_mode,
    is_repo_state_only_diff,
)

__all__ = [
    "DEFAULT_GITIGNORE",
    "DEFAULT_PROJECTS_ROOT",
    "FRESH_SPEC_DIFF_RATIO",
    "IGNORED_DIRS",
    "PREVIEW_CANDIDATES",
    "build_repo_state_packet",
    "detect_spec_mode",
    "ensure_project_dir",
    "ensure_project_repo",
    "find_preview_entry",
    "get_project_disk_bytes",
    "is_repo_state_only_diff",
    "project_dir_exists",
    "remove_project_code",
    "resolve_project_dir",
    "update_living_spec",
]

DEFAULT_GITIGNORE = (
    "node_modules/\n"
    "__pycache__/\n"
    "*.pyc\n"
    ".pytest_cache/\n"
    ".ruff_cache/\n"
    ".venv/\n"
    ".cauldron/\n"
)

DEFAULT_PROJECTS_ROOT = Path.home() / "projects"
PREVIEW_CANDIDATES = (
    "dist/index.html",
    "dist-ui/index.html",
    "build/index.html",
    "index.html",
    "public/index.html",
)


def resolve_project_dir(
    slug: str | None, projects_root: Path | None = None
) -> Path | None:
    """Return ~/projects/<slug> for a real notebook slug, or None for _chats/_specs."""
    if not slug or slug in {CHATS_BUCKET, SPECS_BUCKET}:
        return None
    safe = slugify(slug)
    root = (projects_root if projects_root is not None else DEFAULT_PROJECTS_ROOT).resolve()
    target = (root / safe).resolve()
    if root not in target.parents:
        raise ValueError("Invalid project path")
    return target


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)


def _git_commit(cwd: Path, message: str, *, allow_empty: bool = False) -> None:
    cmd = ["-c", "user.name=Cauldron", "-c", "user.email=cauldron@local", "commit"]
    if allow_empty:
        cmd.append("--allow-empty")
    _git(cwd, *cmd, "-m", message)


def ensure_project_dir(
    slug: str, projects_root: Path | None = None
) -> Path:
    """Create ~/projects/<slug> and initialize a Git repo on main with default .gitignore."""
    target = resolve_project_dir(slug, projects_root)
    if target is None:
        raise ValueError(f"Not a project notebook: {slug}")
    target.mkdir(parents=True, exist_ok=True)
    if not (target / ".git").exists():
        _git(target, "init", "-b", "main")
    if _git(target, "rev-parse", "--verify", "HEAD").returncode != 0:
        gitignore = target / ".gitignore"
        if not gitignore.exists():
            gitignore.write_text(DEFAULT_GITIGNORE, encoding="utf-8")
        _git(target, "add", ".gitignore")
        _git_commit(target, "chore: init project", allow_empty=True)
    return target


ensure_project_repo = ensure_project_dir


def find_preview_entry(project_root: Path) -> str | None:
    """Return the first web entrypoint inside project_root, or None."""
    target = resolve_preview_target(project_root)
    return str(target["rel_entry"]) if target and target.get("rel_entry") else None

REPO_STATE_MAX_CHARS = 6000


def build_repo_state_packet(
    project_root: Path | None,
    max_files: int = 40,
    max_commits: int = 5,
    skeleton_max_chars: int = 3500,
    max_chars: int = REPO_STATE_MAX_CHARS,
) -> str:
    """Return a compact, cache-friendly snapshot of recent commits, files, and symbols."""
    if project_root is None or not project_root.is_dir():
        return ""
    lines: list[str] = []
    if (project_root / ".git").exists():
        proc = _git(project_root, "log", f"-n{max_commits}", "--oneline")
        commits = [ln.strip()[:160] for ln in proc.stdout.splitlines() if ln.strip()]
        if commits:
            lines.append("Recent commits:")
            lines.extend(f"- {c}" for c in commits)

    files: list[str] = []
    for item in sorted(project_root.rglob("*")):
        rel = item.relative_to(project_root)
        if is_ignored_path(rel) or not item.is_file():
            continue
        files.append(rel.as_posix())
        if len(files) >= max_files:
            break
    if files:
        lines.append("Project files:")
        lines.extend(f"- {f}" for f in files)
    skeleton = build_symbol_skeleton(project_root, max_chars=skeleton_max_chars)
    if skeleton:
        lines.append(skeleton)
    packet = "\n".join(lines)
    if max_chars > 0 and len(packet) > max_chars:
        marker = "\n... [repo state clipped]"
        keep = max(0, max_chars - len(marker))
        return (packet[:keep].rstrip() + marker) if keep else packet[:max_chars]
    return packet


def _current_branch(project_root: Path) -> str:
    proc = _git(project_root, "rev-parse", "--abbrev-ref", "HEAD")
    return proc.stdout.strip() if proc.returncode == 0 else ""


def update_living_spec(project_root: Path, spec_markdown: str) -> tuple[Path, str]:
    """Write & commit PROJECT_SPEC.md in project_root; return (path, unified_diff)."""
    spec_path = project_root / "PROJECT_SPEC.md"
    has_git = (project_root / ".git").exists()
    if has_git and _current_branch(project_root).startswith("wo/"):
        return spec_path, ""
    had_spec = spec_path.is_file()
    spec_path.write_text(spec_markdown.strip() + "\n", encoding="utf-8")

    diff_text = ""
    if has_git:
        if had_spec:
            diff_text = _git(project_root, "diff", "--", "PROJECT_SPEC.md").stdout.strip()
        _git(project_root, "add", "PROJECT_SPEC.md")
        _git_commit(project_root, "docs(spec): update PROJECT_SPEC.md")
    return spec_path, diff_text


def project_dir_exists(slug: str | None, *, projects_root: Path | None = None) -> bool:
    """Return True if ~/projects/<slug>/ currently exists on disk."""
    try:
        pdir = resolve_project_dir(slug) if projects_root is None else resolve_project_dir(slug, projects_root=projects_root)
    except ValueError:
        return False
    return bool(pdir is not None and pdir.is_dir())


def get_project_disk_bytes(slug: str, *, projects_root: Path | None = None) -> int:
    """Compute total disk usage in bytes for ~/projects/<slug>/."""
    root = DEFAULT_PROJECTS_ROOT if projects_root is None else projects_root
    return _cleanup.get_project_disk_bytes(slug, projects_root=root)


def remove_project_code(
    slug: str, notebooks_root: Path, meta_root: Path, *, projects_root: Path | None = None
) -> dict[str, Any]:
    """Snapshot lightweight metadata to project_archives/ then safely delete ~/projects/<slug>/."""
    root = DEFAULT_PROJECTS_ROOT if projects_root is None else projects_root
    return _cleanup.remove_project_code(slug, notebooks_root, meta_root, projects_root=root)
