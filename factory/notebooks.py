"""Filesystem store for Scroll Chats, Notebooks, Projects, sources, and evals."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from factory import notebooks_archive as _arch
from factory.notebooks_archive import ARCHIVE_BUCKET, META_FILENAME, VALID_KINDS
from factory.slugs import CHATS_BUCKET, SPECS_BUCKET, slugify
from factory.slugs import RESERVED_BUCKETS as _RESERVED

DEFAULT_ROOT = Path("notebooks")

__all__ = [
    "ARCHIVE_BUCKET", "CHATS_BUCKET", "DEFAULT_ROOT", "META_FILENAME", "SPECS_BUCKET",
    "VALID_KINDS", "append_eval_case", "archive_chat", "archive_notebook", "ensure_bucket",
    "ensure_notebook", "get_bucket_kind", "get_notebook", "list_workspace", "load_chat",
    "load_sources_text", "move_chat", "promote_notebook", "prune_archive", "rename_chat",
    "rename_notebook", "save_chat", "save_instructions", "save_source", "slugify",
]


def _bucket_dir(root: Path, bucket: str) -> Path:
    target = (root / slugify(bucket)).resolve()
    if root.resolve() not in target.parents:
        raise ValueError("Invalid notebook path")
    return target


def get_bucket_kind(root: Path, slug: str, *, projects_root: Path | None = None) -> str:
    """Return 'chat' | 'spec' | 'notebook' | 'project' for a bucket slug."""
    safe = slugify(slug)
    return _arch.read_bucket_kind(_bucket_dir(root, safe), safe, reserved=_RESERVED, projects_root=projects_root)


def ensure_bucket(
    root: Path, bucket: str, instructions: str = "", *, kind: str | None = None, projects_root: Path | None = None
) -> dict[str, Any]:
    """Create a notebook, project, or reserved bucket (_chats / _specs) if missing."""
    root.mkdir(parents=True, exist_ok=True)
    safe = slugify(bucket)
    nb = _bucket_dir(root, safe)
    (nb / "sources").mkdir(parents=True, exist_ok=True)
    (nb / "chats").mkdir(parents=True, exist_ok=True)
    inst_path = nb / "instructions.md"
    if not inst_path.exists():
        inst_path.write_text(instructions, encoding="utf-8")
    if kind is not None and safe not in _RESERVED:
        _arch.write_bucket_meta(nb, kind)
    return get_notebook(root, safe, projects_root=projects_root)


ensure_notebook = ensure_bucket


def list_workspace(root: Path = DEFAULT_ROOT, *, projects_root: Path | None = None) -> dict[str, Any]:
    """Return chats, specs, all user buckets with kind, and separated projects list."""
    prune_archive(root)
    chats = ensure_bucket(root, CHATS_BUCKET)["chats"]
    specs = ensure_bucket(root, SPECS_BUCKET)["chats"]
    children = sorted(root.iterdir()) if root.exists() else []
    buckets = [
        get_notebook(root, c.name, projects_root=projects_root)
        for c in children if c.is_dir() and not c.name.startswith((".", "_"))
    ]
    return {"chats": chats, "specs": specs, "notebooks": buckets, "projects": [b for b in buckets if b["kind"] == "project"]}


def get_notebook(root: Path, slug: str, *, projects_root: Path | None = None) -> dict[str, Any]:
    """Return kind, instructions, source filenames, and chat summaries for a bucket."""
    nb = _bucket_dir(root, slug)
    if not nb.is_dir():
        raise FileNotFoundError(f"Notebook not found: {slug}")
    inst_path = nb / "instructions.md"
    instructions = inst_path.read_text(encoding="utf-8") if inst_path.exists() else ""
    sources = sorted(p.name for p in (nb / "sources").glob("*") if p.is_file() and p.suffix in {".md", ".txt"})
    kind = _arch.read_bucket_kind(nb, nb.name, reserved=_RESERVED, projects_root=projects_root)
    return {"slug": nb.name, "kind": kind, "instructions": instructions, "sources": sources, "chats": _arch.list_chat_summaries(nb)}


def promote_notebook(
    root: Path, slug: str, *, projects_root: Path | None = None, ensure_project_fn: Callable[[str], Path] | None = None
) -> dict[str, Any]:
    """Promote an existing notebook to kind='project' and initialize ~/projects/<slug>/."""
    safe = slugify(slug)
    if safe in _RESERVED or safe == ARCHIVE_BUCKET:
        raise ValueError(f"Cannot promote reserved bucket: {safe}")
    nb = _bucket_dir(root, safe)
    if not nb.is_dir():
        raise FileNotFoundError(f"Notebook not found: {safe}")
    proj_dir = _arch.init_promoted_project(safe, nb, projects_root=projects_root, ensure_project_fn=ensure_project_fn)
    out = get_notebook(root, safe, projects_root=projects_root)
    out["project_dir"] = str(proj_dir)
    return out


def save_instructions(root: Path, slug: str, instructions: str) -> None:
    (_bucket_dir(root, slug) / "instructions.md").write_text(instructions, encoding="utf-8")


def save_source(root: Path, slug: str, filename: str, content: str) -> str:
    return _arch.write_source_file(_bucket_dir(root, slug), filename, content, slugify)


def load_sources_text(root: Path, slug: str, max_chars: int = 24000) -> str:
    return _arch.read_sources_text(_bucket_dir(root, slug), max_chars=max_chars)


def load_chat(root: Path, slug: str, chat_id: str) -> dict[str, Any]:
    ensure_bucket(root, slug)
    path = _bucket_dir(root, slug) / "chats" / f"{slugify(chat_id)}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"id": slugify(chat_id), "title": "New Chat", "messages": []}


def save_chat(root: Path, slug: str, chat: dict[str, Any]) -> dict[str, Any]:
    ensure_bucket(root, slug)
    chat_id = slugify(str(chat.get("id") or f"chat-{uuid.uuid4().hex[:8]}"))
    chat["id"], chat["updated_at"] = chat_id, datetime.now(UTC).isoformat()
    (_bucket_dir(root, slug) / "chats" / f"{chat_id}.json").write_text(json.dumps(chat, indent=2), encoding="utf-8")
    return chat


def move_chat(root: Path, from_bucket: str, to_bucket: str, chat_id: str) -> dict[str, Any]:
    src = _bucket_dir(root, from_bucket) / "chats" / f"{slugify(chat_id)}.json"
    if not src.exists():
        raise FileNotFoundError(f"Chat not found: {chat_id}")
    ensure_bucket(root, to_bucket)
    (_bucket_dir(root, to_bucket) / "chats" / src.name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    src.unlink()
    return {"chat_id": slugify(chat_id), "bucket": slugify(to_bucket)}


def append_eval_case(root: Path, slug: str, case: dict[str, Any]) -> Path:
    ensure_bucket(root, slug)
    return _arch.append_eval_record(_bucket_dir(root, slug), case)


def rename_chat(root: Path, bucket: str, chat_id: str, new_title: str) -> dict[str, Any]:
    title = new_title.strip()
    if not title:
        raise ValueError("Title cannot be empty")
    chat = load_chat(root, bucket, chat_id)
    chat["title"] = title[:80]
    return save_chat(root, bucket, chat)


def rename_notebook(root: Path, old_slug: str, new_name: str) -> dict[str, str]:
    if old_slug in _RESERVED:
        raise ValueError("Built-in buckets cannot be renamed")
    new_slug = slugify(new_name)
    src, dst = _bucket_dir(root, old_slug), _bucket_dir(root, new_slug)
    if not src.is_dir():
        raise FileNotFoundError(f"Notebook not found: {old_slug}")
    if dst.exists() and dst != src:
        raise ValueError(f"Notebook already exists: {new_slug}")
    if dst != src:
        src.rename(dst)
    return {"old_slug": old_slug, "slug": new_slug}


def prune_archive(root: Path = DEFAULT_ROOT, max_age_days: int = 30) -> int:
    return _arch.prune_archive(root, max_age_days=max_age_days)


def archive_chat(root: Path, bucket: str, chat_id: str) -> dict[str, str]:
    src = _bucket_dir(root, bucket) / "chats" / f"{slugify(chat_id)}.json"
    return _arch.archive_chat_file(root, slugify(bucket), slugify(chat_id), src)


def archive_notebook(root: Path, slug: str) -> dict[str, str]:
    safe = slugify(slug)
    if safe in _RESERVED or safe == ARCHIVE_BUCKET:
        raise ValueError(f"Cannot delete reserved bucket: {safe}")
    return _arch.archive_notebook_dir(root, safe, _bucket_dir(root, safe))
