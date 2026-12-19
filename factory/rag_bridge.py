"""RAG bridge: pgvector via sidecar.rag with portable local pins/lessons fallback."""

from __future__ import annotations

import hashlib
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from factory.notebooks import DEFAULT_ROOT
from factory.rag_local import (
    LOCAL_LESSONS_REL,
    LOCAL_PINS_REL,
    append_local_pin,
    has_local_memory,
    local_lessons_path,
    local_pins_path,
    search_local_memory,
    upsert_local_jsonl,
)
from factory.redact import redact_text

_RAG_ERRORS = (ImportError, OSError, RuntimeError, ValueError, subprocess.SubprocessError)

__all__ = [
    "LOCAL_LESSONS_REL",
    "LOCAL_PINS_REL",
    "is_rag_available",
    "local_lessons_path",
    "local_pins_path",
    "pin_memory",
    "query_memory",
    "upsert_memory",
]


def _resolve_root(notebooks_root: Path | None) -> Path:
    return DEFAULT_ROOT if notebooks_root is None else notebooks_root


def _load_sidecar_rag() -> Any | None:
    try:
        import sidecar.rag as rag_mod  # type: ignore[import-not-found]
        return rag_mod
    except ImportError:
        return None


def _pgvector_ready(rag_mod: Any) -> tuple[bool, str]:
    if rag_mod is None:
        return False, "sidecar.rag unavailable"
    if not callable(getattr(rag_mod, "search_chunks", None)):
        return False, "sidecar.rag.search_chunks is missing"
    health_fn = getattr(rag_mod, "rag_health", None)
    if callable(health_fn):
        ok, reason = health_fn()
        return bool(ok), str(reason or "")
    return True, ""


def _can_call_pgvector(rag_mod: Any) -> bool:
    if rag_mod is None:
        return False
    for attr in ("search_chunks", "embed"):
        fn = getattr(rag_mod, attr, None)
        if callable(fn) and getattr(fn, "__module__", "") != "sidecar.rag":
            return True
    return _pgvector_ready(rag_mod)[0]


def _can_write_pgvector(rag_mod: Any) -> bool:
    return (
        rag_mod is not None
        and _can_call_pgvector(rag_mod)
        and callable(getattr(rag_mod, "embed", None))
        and callable(getattr(rag_mod, "run_psql", None))
    )


def is_rag_available(notebooks_root: Path | None = None) -> dict[str, Any]:
    """Check pgvector + ai-embed health and whether local fallback memory is active."""
    root = _resolve_root(notebooks_root)
    rag_mod = _load_sidecar_rag()
    pg_ok, reason = _pgvector_ready(rag_mod)
    local_active = has_local_memory(root)
    if pg_ok:
        return {"available": True, "backend": "pgvector", "reason": "", "pgvector": True, "local_fallback": local_active}
    if local_active:
        return {"available": True, "backend": "local", "reason": reason, "pgvector": False, "local_fallback": True}
    return {
        "available": False, "backend": "none",
        "reason": reason or "Configure local pgvector RAG to enable",
        "pgvector": False, "local_fallback": False,
    }


def _write_pgvector_chunks(rag_mod: Any, source_key: str, text: str, title: str, *, replace: bool) -> dict[str, Any]:
    if replace:
        rag_mod.run_psql("DELETE FROM knowledge_chunks WHERE source_key = :'source_key';", {"source_key": source_key})
    chunk_fn = getattr(rag_mod, "chunk_markdown", None)
    chunks = list(chunk_fn(text)) if callable(chunk_fn) else [text]
    sql = (
        "INSERT INTO knowledge_chunks (source_key, title, chunk_index, content, embedding) "
        "VALUES (:'source_key', :'title', :chunk_index, :'content', :'vec'::vector);"
    )
    for idx, chunk in enumerate(chunks):
        rag_mod.run_psql(
            sql,
            {"source_key": source_key, "title": title, "chunk_index": str(idx), "content": chunk, "vec": rag_mod.embed(chunk)},
        )
    return {"backend": "pgvector", "stored": True, "source_key": source_key, "detail": f"Stored {len(chunks)} chunk(s) in pgvector ({source_key})"}


def pin_memory(
    text: str, bucket: str, title: str = "", *, notebooks_root: Path | None = None
) -> dict[str, Any]:
    """Persist durable pinned facts to pgvector when healthy, else notebooks/_memory/pins.md."""
    clean = text.strip()
    if not clean:
        raise ValueError("Cannot pin empty memory")
    root = _resolve_root(notebooks_root)
    clean_bucket = bucket.strip() or "_chats"
    clean_title = (title.strip() or f"Pin ({clean_bucket})")[:120]
    rag_mod = _load_sidecar_rag()
    if _can_write_pgvector(rag_mod):
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        try:
            return _write_pgvector_chunks(rag_mod, f"pin://{clean_bucket}/{stamp}", clean, clean_title, replace=False)
        except _RAG_ERRORS:
            pass
    return append_local_pin(clean, clean_bucket, clean_title, root)


def upsert_memory(
    text: str, *, source_key: str = "", bucket: str = "lessons", title: str = "",
    metadata: dict[str, Any] | None = None, notebooks_root: Path | None = None,
) -> dict[str, Any]:
    """Upsert deduplicated memory into pgvector when healthy, else local JSONL fallback."""
    clean = redact_text(str(text or "")).strip()
    if not clean:
        return {"backend": "none", "stored": False, "source_key": "", "detail": "Empty memory"}
    root = _resolve_root(notebooks_root)
    clean_bucket = bucket.strip() or "lessons"
    clean_title = (title.strip() or f"Lesson ({clean_bucket})")[:120]
    digest = hashlib.sha256(" ".join(clean.lower().split()).encode("utf-8")).hexdigest()[:16]
    key = (source_key.strip() or f"lesson://{clean_bucket}/{digest}")[:200]
    rag_mod = _load_sidecar_rag()
    if _can_write_pgvector(rag_mod):
        try:
            return _write_pgvector_chunks(rag_mod, key, clean, clean_title, replace=True)
        except _RAG_ERRORS:
            pass
    return upsert_local_jsonl(
        clean, source_key=key, bucket=clean_bucket, title=clean_title, metadata=metadata, notebooks_root=root
    )


def _merge_hits(pg_hits: list[dict[str, Any]], local_hits: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    seen = {str(h.get("content", "")).strip() for h in pg_hits}
    merged = list(pg_hits)
    for hit in local_hits:
        if len(merged) >= limit:
            break
        if str(hit.get("content", "")).strip() not in seen:
            merged.append(hit)
    return merged[:limit]


def query_memory(
    query: str, top_k: int = 3, *, notebooks_root: Path | None = None, raise_on_error: bool = False
) -> list[dict[str, Any]]:
    """Query pgvector via sidecar.rag when healthy, merging/falling back to local memory."""
    limit, root = max(1, int(top_k)), _resolve_root(notebooks_root)
    rag_mod = _load_sidecar_rag()
    pg_hits: list[dict[str, Any]] = []
    pg_err: Exception | None = None
    if rag_mod is not None and _can_call_pgvector(rag_mod):
        try:
            pg_hits = list(rag_mod.search_chunks(query, top_k=limit))
        except _RAG_ERRORS as exc:
            pg_err = exc
    local_hits = search_local_memory(query, limit, root)
    if pg_hits:
        return _merge_hits(pg_hits, local_hits, limit)
    if local_hits:
        return local_hits[:limit]
    if pg_err is not None and raise_on_error:
        raise pg_err
    return []
