"""Safe disk usage inspection, metadata snapshotting, and code removal for ~/projects/<slug>/."""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import Any

from factory.slugs import RESERVED_BUCKETS

_STRICT_SLUG_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
_PROTECTED_SLUGS = {*RESERVED_BUCKETS, "general"}


def _validate_strict_slug(slug: str) -> str:
    raw = str(slug or "").strip()
    if not raw or "/" in raw or "\\" in raw or ".." in raw or "\x00" in raw:
        raise ValueError(f"Invalid project slug: {slug!r}")
    if not _STRICT_SLUG_RE.match(raw):
        raise ValueError(f"Invalid project slug: {slug!r}")
    safe = raw.lower()
    if safe in _PROTECTED_SLUGS:
        raise ValueError(f"Refusing protected project slug: {safe!r}")
    return safe


def _protected_roots() -> tuple[Path, ...]:
    repo_root = Path(__file__).resolve().parent.parent
    home_dc = (Path.home() / "ai-datacenter").resolve()
    return (repo_root, home_dc) if repo_root != home_dc else (repo_root,)


def _assert_not_protected(target: Path) -> None:
    for protected in _protected_roots():
        if target == protected or protected in target.parents or target in protected.parents:
            raise ValueError(f"Refusing to touch protected path: {target}")


def _resolve_contained_project(slug: str, projects_root: Path) -> tuple[str, Path]:
    safe = _validate_strict_slug(slug)
    root = projects_root.resolve()
    if root in {Path("/"), Path.home().resolve()}:
        raise ValueError(f"Refusing unsafe projects root: {root}")
    _assert_not_protected(root)
    candidate = root / safe
    if candidate.is_symlink():
        raise ValueError(f"Refusing symlink project directory: {slug}")
    target = candidate.resolve()
    if target.parent != root or root not in target.parents:
        raise ValueError(f"Refusing path outside projects root: {slug}")
    _assert_not_protected(target)
    return safe, target


def _dir_files_bytes(base: Path, names: list[str]) -> int:
    total = 0
    for name in names:
        fpath = base / name
        try:
            if not fpath.is_symlink():
                total += fpath.lstat().st_size
        except OSError:
            continue
    return total


def get_project_disk_bytes(slug: str, *, projects_root: Path) -> int:
    """Return total on-disk bytes for ~/projects/<slug>/ (0 if missing)."""
    _, target = _resolve_contained_project(slug, projects_root)
    if not target.is_dir():
        return 0
    total = 0
    for dirpath, _dirs, filenames in os.walk(target, followlinks=False):
        total += _dir_files_bytes(Path(dirpath), filenames)
    return total


def _snapshot_project_metadata(
    safe_slug: str, project_dir: Path, notebooks_root: Path, meta_root: Path
) -> tuple[list[str], Path | None]:
    nb_dir = notebooks_root / safe_slug
    sources = (
        ("blueprint.json", nb_dir / "blueprint.json"),
        ("evals.jsonl", nb_dir / "evals.jsonl"),
        ("scars.md", project_dir / ".cauldron" / "scars.md"),
    )
    archive_dir = meta_root / "project_archives" / safe_slug
    copied: list[str] = []
    for dest_name, src in sources:
        if not src.is_file() or src.is_symlink():
            continue
        archive_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, archive_dir / dest_name)
        copied.append(dest_name)
    return copied, (archive_dir if copied else None)


def remove_project_code(
    slug: str, notebooks_root: Path, meta_root: Path, *, projects_root: Path
) -> dict[str, Any]:
    """Snapshot blueprint/evals/scars into project_archives/ then safely delete ~/projects/<slug>/."""
    safe_slug, target = _resolve_contained_project(slug, projects_root)
    reclaimed = get_project_disk_bytes(safe_slug, projects_root=projects_root)
    archived_files, archive_dir = _snapshot_project_metadata(safe_slug, target, notebooks_root, meta_root)
    existed = target.is_dir()
    if existed:
        shutil.rmtree(target)
    return {
        "slug": safe_slug,
        "removed": existed,
        "reclaimed_bytes": reclaimed,
        "archived_files": archived_files,
        "archive_dir": str(archive_dir) if archive_dir else None,
    }
