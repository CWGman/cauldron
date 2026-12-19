"""Extensible preview adapter resolution for Cauldron projects."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from factory.preview_execution import (
    MAX_EXECUTION_OUTPUT_CHARS,
    latest_project_execution,
)
from factory.profiles import detect_stack_profile
from factory.repo_map import is_ignored_path

COMPILED_BUILD_DIRS: tuple[str, ...] = ("dist", "dist-ui", "build")
PREVIEW_BLOCKED_NAMES = {".env", ".env.local", ".git", "id_rsa", "id_ed25519"}
PREVIEW_BLOCKED_SUFFIXES = {".pem", ".key", ".p12", ".sqlite", ".db"}
UNBUILT_WEB_ERROR = (
    "Compiled bundle not found (dist/index.html). "
    "Ensure vite.config sets base: './' and run npm run build."
)
_UNCOMPILED_SCRIPT_RE = re.compile(
    r"""<script\b[^>]*\bsrc\s*=\s*["'][^"']*\.(?:ts|tsx|jsx)(?:[?#][^"']*)?["']""",
    re.IGNORECASE,
)

AdapterResolver = Callable[[Path], dict[str, Any] | None]

__all__ = [
    "ADAPTER_RESOLVERS", "COMPILED_BUILD_DIRS", "MAX_EXECUTION_OUTPUT_CHARS",
    "PREVIEW_BLOCKED_NAMES", "PREVIEW_BLOCKED_SUFFIXES", "UNBUILT_WEB_ERROR",
    "AdapterResolver", "build_preview_info", "latest_project_execution",
    "resolve_preview_file", "resolve_preview_target",
]


def _is_uncompiled_vite_entry(project_root: Path, index_html: Path) -> bool:
    if any(project_root.glob("vite.config.*")) or (project_root / "tsconfig.json").is_file():
        return True
    try:
        html = index_html.read_text(encoding="utf-8", errors="ignore")[:65536]
    except OSError:
        return False
    return bool(_UNCOMPILED_SCRIPT_RE.search(html))


def _has_python_files(project_root: Path) -> bool:
    return any(
        p.is_file() and not is_ignored_path(p.relative_to(project_root))
        for p in project_root.rglob("*.py")
    )


def _detect_compiled_web(project_root: Path) -> dict[str, Any] | None:
    for build_dir in COMPILED_BUILD_DIRS:
        if (project_root / build_dir / "index.html").is_file():
            return {
                "adapter": "web-app",
                "root_dir": project_root / build_dir,
                "entry": "index.html",
                "rel_entry": f"{build_dir}/index.html",
                "build_ready": True,
                "error": "",
            }
    return None


def _detect_root_html(project_root: Path) -> dict[str, Any] | None:
    index_html = project_root / "index.html"
    if index_html.is_file():
        unbuilt = _is_uncompiled_vite_entry(project_root, index_html)
        return {
            "adapter": "web-app-unbuilt" if unbuilt else "web-static",
            "root_dir": project_root,
            "entry": "index.html",
            "rel_entry": "index.html",
            "build_ready": not unbuilt,
            "error": UNBUILT_WEB_ERROR if unbuilt else "",
        }
    public_html = project_root / "public" / "index.html"
    if public_html.is_file():
        return {
            "adapter": "web-static",
            "root_dir": project_root / "public",
            "entry": "index.html",
            "rel_entry": "public/index.html",
            "build_ready": True,
            "error": "",
        }
    return None


def _detect_python_cli(project_root: Path) -> dict[str, Any] | None:
    if detect_stack_profile(project_root).name == "python-cli" or _has_python_files(project_root):
        return {
            "adapter": "python-cli",
            "root_dir": project_root,
            "entry": None,
            "rel_entry": None,
            "build_ready": True,
            "error": "",
        }
    return None


ADAPTER_RESOLVERS: list[AdapterResolver] = [
    _detect_compiled_web,
    _detect_root_html,
    _detect_python_cli,
]


def resolve_preview_target(project_root: Path | None) -> dict[str, Any] | None:
    """Resolve the active preview adapter target for project_root, or None."""
    if project_root is None or not project_root.is_dir():
        return None
    for resolver in ADAPTER_RESOLVERS:
        if (target := resolver(project_root)) is not None:
            return target
    return None


def build_preview_info(
    project_slug: str, project_root: Path | None, board_root: Path
) -> dict[str, Any]:
    """Assemble the /api/preview/info JSON payload for a resolved project root."""
    last_run = latest_project_execution(board_root, project_slug)
    if project_root is None or not project_root.is_dir():
        return {
            "project": project_slug,
            "adapter": None,
            "entry": None,
            "rel_entry": None,
            "build_ready": False,
            "error": f"Project workspace not found: {project_slug}",
            "last_run": last_run,
        }
    target = resolve_preview_target(project_root)
    if target is None:
        return {
            "project": project_slug,
            "adapter": None,
            "entry": None,
            "rel_entry": None,
            "build_ready": False,
            "error": "No previewable entrypoint detected for this project.",
            "last_run": last_run,
        }
    return {
        "project": project_slug,
        "adapter": target["adapter"],
        "entry": target["entry"],
        "rel_entry": target["rel_entry"],
        "build_ready": bool(target["build_ready"]),
        "error": str(target["error"]),
        "last_run": last_run,
    }


def _has_blocked_part(target: Path, base: Path) -> bool:
    for part in (target, *target.parents):
        if part == base:
            return False
        if part.name in PREVIEW_BLOCKED_NAMES or part.name.startswith(".env."):
            return True
    return False


def _is_safe_preview_path(target: Path, serve_root: Path, project_base: Path) -> bool:
    if not target.is_relative_to(serve_root) or not target.is_relative_to(project_base):
        return False
    return not _has_blocked_part(target, project_base) and target.suffix.lower() not in PREVIEW_BLOCKED_SUFFIXES


def resolve_preview_file(repo_root: Path, rel_path: str) -> Path | None:
    """Resolve a preview file inside target root_dir & repo_root, blocking traversal and secrets."""
    adapter = resolve_preview_target(repo_root)
    if adapter is None or not adapter.get("entry"):
        return None
    project_base, serve_root = repo_root.resolve(), Path(adapter["root_dir"]).resolve()
    if not serve_root.is_relative_to(project_base):
        return None
    clean = unquote(rel_path).strip().lstrip("/") or str(adapter["entry"])
    target = (serve_root / clean).resolve()
    if not _is_safe_preview_path(target, serve_root, project_base):
        return None
    if target.is_dir():
        target = (target / "index.html").resolve()
        if not _is_safe_preview_path(target, serve_root, project_base):
            return None
    return target if target.is_file() else None
