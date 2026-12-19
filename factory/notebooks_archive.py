"""Bucket metadata, auto-migration, promotion, sources, and 30-day archive helpers."""

from __future__ import annotations

import json
import shutil
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ARCHIVE_BUCKET = "_archive"
META_FILENAME = "meta.json"
VALID_KINDS = ("notebook", "project")


def _project_dir_exists(slug: str, projects_root: Path | None = None) -> bool:
    """Return True if ~/projects/<slug>/ already exists on disk."""
    from factory import projects as projects_mod

    try:
        pdir = (
            projects_mod.resolve_project_dir(slug, projects_root=projects_root)
            if projects_root is not None
            else projects_mod.resolve_project_dir(slug)
        )
    except ValueError:
        return False
    return bool(pdir is not None and pdir.is_dir())


def _load_meta_dict(meta_path: Path) -> dict[str, Any]:
    if not meta_path.is_file():
        return {}
    try:
        loaded = json.loads(meta_path.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def read_bucket_kind(
    nb_dir: Path, slug: str, *, reserved: set[str], projects_root: Path | None = None
) -> str:
    """Read kind from meta.json, or auto-migrate based on ~/projects/<slug>/ existence."""
    if slug in reserved:
        return "chat" if slug == "_chats" else "spec"
    raw = _load_meta_dict(nb_dir / META_FILENAME)
    kind = str(raw.get("kind") or "").strip().lower()
    if kind in VALID_KINDS:
        return kind
    return "project" if _project_dir_exists(slug, projects_root=projects_root) else "notebook"


def write_bucket_meta(nb_dir: Path, kind: str) -> dict[str, Any]:
    """Persist bucket kind ('notebook' | 'project') in notebooks/<slug>/meta.json."""
    clean = kind.strip().lower()
    if clean not in VALID_KINDS:
        raise ValueError(f"Invalid bucket kind: {kind!r} (expected 'notebook' or 'project')")
    meta_path = nb_dir / META_FILENAME
    data = _load_meta_dict(meta_path)
    data["kind"] = clean
    meta_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return data


def read_sources_text(nb_dir: Path, max_chars: int = 24000) -> str:
    """Concatenate .md/.txt source files under nb_dir/sources up to max_chars."""
    chunks: list[str] = []
    total = 0
    for p in sorted((nb_dir / "sources").glob("*")):
        if not p.is_file() or p.suffix not in {".md", ".txt"}:
            continue
        block = f"### Source: {p.name}\n{p.read_text(encoding='utf-8')}\n"
        if total + len(block) > max_chars:
            break
        chunks.append(block)
        total += len(block)
    return "\n".join(chunks)


def list_chat_summaries(nb_dir: Path) -> list[dict[str, str]]:
    """Return [{id, title}] sorted reverse-lexicographically for a bucket's chats."""
    chats: list[dict[str, str]] = []
    for p in sorted((nb_dir / "chats").glob("*.json"), reverse=True):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            chats.append({"id": p.stem, "title": str(data.get("title", p.stem))})
        except (OSError, json.JSONDecodeError):
            continue
    return chats


def _remove_stale_item(item: Path, cutoff: float) -> bool:
    try:
        if item.stat().st_mtime >= cutoff:
            return False
        if item.is_dir():
            shutil.rmtree(item)
        else:
            item.unlink()
        return True
    except OSError:
        return False


def prune_archive(root: Path, max_age_days: int = 30) -> int:
    """Permanently delete archived chats/notebooks older than max_age_days."""
    arch = root / ARCHIVE_BUCKET
    if not arch.is_dir():
        return 0
    cutoff = time.time() - (max_age_days * 86400)
    removed = 0
    for sub in ("chats", "notebooks"):
        d = arch / sub
        if d.is_dir():
            removed += sum(1 for item in list(d.iterdir()) if _remove_stale_item(item, cutoff))
    return removed


def archive_chat_file(root: Path, bucket_slug: str, chat_slug: str, src: Path) -> dict[str, str]:
    """Move a chat JSON into notebooks/_archive/chats/ (auto-pruned after 30 days)."""
    if not src.exists():
        raise FileNotFoundError(f"Chat not found: {chat_slug}")
    dst_dir = root / ARCHIVE_BUCKET / "chats"
    dst_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    dst = dst_dir / f"{bucket_slug}__{chat_slug}__{stamp}.json"
    shutil.move(str(src), str(dst))
    dst.touch()
    return {"archived": str(dst.name)}


def archive_notebook_dir(root: Path, safe_slug: str, src: Path) -> dict[str, str]:
    """Move a notebook/project metadata folder into notebooks/_archive/notebooks/."""
    if not src.is_dir():
        raise FileNotFoundError(f"Notebook not found: {safe_slug}")
    dst_dir = root / ARCHIVE_BUCKET / "notebooks"
    dst_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    dst = dst_dir / f"{safe_slug}__{stamp}"
    shutil.move(str(src), str(dst))
    dst.touch()
    return {"archived": str(dst.name)}


def init_promoted_project(
    safe_slug: str,
    nb_dir: Path,
    *,
    projects_root: Path | None = None,
    ensure_project_fn: Callable[[str], Path] | None = None,
) -> Path:
    """Mark meta.json as 'project' and initialize ~/projects/<slug>/ via ensure_project_repo."""
    from factory import projects as projects_mod

    write_bucket_meta(nb_dir, "project")
    if ensure_project_fn is not None:
        return ensure_project_fn(safe_slug)
    if projects_root is not None:
        return projects_mod.ensure_project_repo(safe_slug, projects_root=projects_root)
    return projects_mod.ensure_project_repo(safe_slug)


def write_source_file(nb_dir: Path, filename: str, content: str, slugify_fn: Callable[[str], str]) -> str:
    """Save a .md/.txt source file under nb_dir/sources/ and return the clean filename."""
    clean = Path(filename).name
    if not clean.endswith((".md", ".txt")):
        clean = f"{slugify_fn(clean)}.md"
    (nb_dir / "sources" / clean).write_text(content, encoding="utf-8")
    return clean


def append_eval_record(nb_dir: Path, case: dict[str, Any]) -> Path:
    """Append a timestamped eval case record to nb_dir/evals.jsonl."""
    path = nb_dir / "evals.jsonl"
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"saved_at": datetime.now(UTC).isoformat(), **case}) + "\n")
    return path

