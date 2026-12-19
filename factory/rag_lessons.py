"""Reviewer lesson_learned auto-feed and bounded Lead Dev recall over factory.rag_bridge."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from factory import rag_bridge
from factory.redact import redact_text

MAX_LESSON_CHARS = 360
DEFAULT_RECALL_LIMIT = 3
DEFAULT_RECALL_MAX_CHARS = 800


def record_reviewer_lesson(
    lesson: str,
    *,
    project: str = "general",
    order_id: str = "",
    verdict: str = "",
    score: int = 0,
    notebooks_root: Path | None = None,
) -> dict[str, Any] | None:
    """Write one non-empty, deduplicated Reviewer lesson into RAG; swallow RAG outages."""
    clean = " ".join(redact_text(str(lesson or "")).split()).strip()[:MAX_LESSON_CHARS]
    if not clean:
        return None
    proj = (project or "general").strip() or "general"
    digest = hashlib.sha256(clean.lower().encode("utf-8")).hexdigest()[:16]
    title_parts = [p for p in (proj, order_id.strip(), verdict.strip()) if p]
    title = f"Lesson ({' | '.join(title_parts)} | {int(score)})"
    meta = {
        "project": proj,
        "order_id": order_id.strip(),
        "verdict": verdict.strip(),
        "score": int(score),
    }
    try:
        return rag_bridge.upsert_memory(
            clean,
            source_key=f"lesson://{proj}/{digest}",
            bucket=proj,
            title=title,
            metadata=meta,
            notebooks_root=notebooks_root,
        )
    except Exception:  # noqa: BLE001
        return None


def record_review_lessons(
    lessons: list[str],
    *,
    project: str = "general",
    order_id: str = "",
    verdict: str = "",
    score: int = 0,
    notebooks_root: Path | None = None,
) -> int:
    """Deduplicate and persist a Reviewer lesson_learned list into RAG safely."""
    seen: set[str] = set()
    recorded = 0
    for raw in lessons:
        norm = " ".join(str(raw or "").split()).strip()
        key = norm.lower()
        if not norm or key in seen:
            continue
        seen.add(key)
        res = record_reviewer_lesson(
            norm,
            project=project,
            order_id=order_id,
            verdict=verdict,
            score=score,
            notebooks_root=notebooks_root,
        )
        if isinstance(res, dict) and res.get("stored"):
            recorded += 1
    return recorded


def _rank_lesson_hit(hit: dict[str, Any], project: str, idx: int) -> tuple[int, int, int]:
    source = str(hit.get("source") or "").lower()
    title = str(hit.get("title") or "").lower()
    is_lesson = 0 if source.startswith("lesson://") else 1
    proj_match = 0 if (project and (project in source or project in title)) else 1
    return (is_lesson, proj_match, idx)


def recall_lessons(
    query: str,
    *,
    project: str = "",
    limit: int = DEFAULT_RECALL_LIMIT,
    max_chars: int = DEFAULT_RECALL_MAX_CHARS,
    notebooks_root: Path | None = None,
) -> list[str]:
    """Recall up to `limit` relevant past lessons bounded to `max_chars` total."""
    cap = max(0, int(limit))
    clean_q = " ".join(str(query or "").split())[:500].strip()
    if cap <= 0 or not clean_q or max_chars <= 0:
        return []
    try:
        hits = rag_bridge.query_memory(clean_q, top_k=max(cap * 2, 6), notebooks_root=notebooks_root)
    except Exception:  # noqa: BLE001
        return []
    proj_l = (project or "").strip().lower()
    ranked = [
        h for _, h in sorted(enumerate(hits), key=lambda pair: _rank_lesson_hit(pair[1], proj_l, pair[0]))
    ]
    selected: list[str] = []
    seen: set[str] = set()
    used = 0
    for hit in ranked:
        if len(selected) >= cap:
            break
        text = " ".join(redact_text(str(hit.get("content") or "")).split()).strip()
        if not text or text.lower() in seen:
            continue
        overhead = 2 + (1 if selected else 0)
        rem = max_chars - used - overhead
        if rem < 12:
            break
        clipped = text if len(text) <= rem else (text[: max(1, rem - 3)].rstrip() + "...")
        seen.add(text.lower())
        selected.append(clipped)
        used += len(clipped) + overhead
    return selected
