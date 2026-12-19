"""Local filesystem fallback storage for RAG pins (pins.md) and lessons (lessons.jsonl)."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from factory.notebooks import DEFAULT_ROOT

LOCAL_PINS_REL = Path("_memory") / "pins.md"
LOCAL_LESSONS_REL = Path("_memory") / "lessons.jsonl"
_TOKEN_RE = re.compile(r"[a-z0-9_]{2,}")


def local_pins_path(notebooks_root: Path = DEFAULT_ROOT) -> Path:
    """Return path to the portable local fallback pins file."""
    return notebooks_root / LOCAL_PINS_REL


def local_lessons_path(notebooks_root: Path = DEFAULT_ROOT) -> Path:
    """Return path to the portable local fallback lessons JSONL file."""
    return notebooks_root / LOCAL_LESSONS_REL


def _file_has_content(path: Path) -> bool:
    try:
        return path.is_file() and bool(path.read_text(encoding="utf-8", errors="ignore").strip())
    except OSError:
        return False


def has_local_memory(notebooks_root: Path) -> bool:
    """Return True if either local pins.md or local lessons.jsonl has stored content."""
    return _file_has_content(local_pins_path(notebooks_root)) or _file_has_content(
        local_lessons_path(notebooks_root)
    )


def append_local_pin(text: str, bucket: str, title: str, notebooks_root: Path) -> dict[str, Any]:
    """Append a pinned note to notebooks/_memory/pins.md."""
    pins_path = local_pins_path(notebooks_root)
    pins_path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    with pins_path.open("a", encoding="utf-8") as fh:
        fh.write(f"\n## {stamp} | {bucket} | {title}\n{text.strip()}\n")
    return {"backend": "local", "stored": True, "detail": f"Saved to {pins_path.as_posix()}"}


def _read_jsonl_records(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return []
    records: list[dict[str, Any]] = []
    for line in lines:
        raw = line.strip()
        if not raw:
            continue
        try:
            item = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict) and str(item.get("content") or "").strip():
            records.append(item)
    return records


def upsert_local_jsonl(
    text: str,
    *,
    source_key: str,
    bucket: str,
    title: str,
    metadata: dict[str, Any] | None,
    notebooks_root: Path,
) -> dict[str, Any]:
    """Upsert a deduplicated memory record into notebooks/_memory/lessons.jsonl."""
    path = local_lessons_path(notebooks_root)
    norm_text = " ".join(text.lower().split())
    entry: dict[str, Any] = {
        "source_key": source_key,
        "bucket": bucket,
        "title": title,
        "content": text,
        "metadata": dict(metadata) if metadata else {},
        "updated_at": datetime.now(UTC).isoformat(),
    }
    try:
        existing = _read_jsonl_records(path)
        kept = [
            row for row in existing
            if str(row.get("source_key") or "") != source_key
            and " ".join(str(row.get("content") or "").lower().split()) != norm_text
        ]
        kept.append(entry)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = "\n".join(json.dumps(row, ensure_ascii=False) for row in kept) + "\n"
        path.write_text(payload, encoding="utf-8")
        return {
            "backend": "local",
            "stored": True,
            "source_key": source_key,
            "detail": f"Saved to {path.as_posix()}",
        }
    except OSError as exc:
        return {"backend": "local", "stored": False, "source_key": source_key, "detail": str(exc)}


def _parse_local_pin_entries(raw_text: str) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    for block in re.split(r"(?m)^##\s+", raw_text):
        stripped = block.strip()
        if not stripped:
            continue
        heading, _, body = stripped.partition("\n")
        if body.strip():
            entries.append((heading.strip(), body.strip()))
    return entries


def _score_entry(
    q_tokens: set[str], hay: str, *, source: str, title: str, content: str, idx: int
) -> tuple[float, int, dict[str, Any]] | None:
    if not q_tokens:
        score = 0.5
    else:
        overlap = len(q_tokens & set(_TOKEN_RE.findall(hay.lower())))
        if overlap <= 0:
            return None
        score = round(overlap / len(q_tokens), 4)
    return (
        score,
        idx,
        {"source": source, "title": title, "chunk_index": idx, "score": score, "content": content},
    )


def search_local_memory(query: str, top_k: int, notebooks_root: Path) -> list[dict[str, Any]]:
    """Search both local pins.md and lessons.jsonl by token overlap and recency."""
    q_tokens = set(_TOKEN_RE.findall(query.lower()))
    scored: list[tuple[float, int, dict[str, Any]]] = []
    pins_path = local_pins_path(notebooks_root)
    if pins_path.is_file():
        try:
            pin_entries = _parse_local_pin_entries(pins_path.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            pin_entries = []
        for idx, (heading, body) in enumerate(pin_entries):
            hit = _score_entry(
                q_tokens, f"{heading} {body}",
                source=LOCAL_PINS_REL.as_posix(), title=heading, content=body, idx=idx,
            )
            if hit is not None:
                scored.append(hit)
    offset = len(scored)
    for idx, row in enumerate(_read_jsonl_records(local_lessons_path(notebooks_root))):
        title = str(row.get("title") or "")
        content = str(row.get("content") or "").strip()
        source = str(row.get("source_key") or LOCAL_LESSONS_REL.as_posix())
        hit = _score_entry(
            q_tokens, f"{title} {content}", source=source, title=title, content=content, idx=offset + idx
        )
        if hit is not None:
            scored.append(hit)
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in scored[:top_k]]
