"""Ephemeral multimodal media staging, immediate/TTL cleanup, and durable media_note helpers."""

from __future__ import annotations

import base64
import binascii
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

EPHEMERAL_DIR_NAME = "_ephemeral_media"
DEFAULT_MEDIA_TTL_S = 300.0
MAX_MEDIA_ITEMS = 6
MAX_MEDIA_BYTES = 2 * 1024 * 1024
ALLOWED_MEDIA_MIMES = {"image/webp", "image/jpeg", "image/png"}
_MIME_EXT = {"image/webp": ".webp", "image/jpeg": ".jpg", "image/png": ".png"}


def _parse_data_url(item: dict[str, Any]) -> tuple[str, bytes]:
    raw_url = str(item.get("data_url") or "").strip()
    mime = str(item.get("mime") or "").strip().lower()
    b64_part = str(item.get("data") or "").strip()
    if raw_url.startswith("data:") and ";base64," in raw_url:
        header, b64_part = raw_url.split(";base64,", 1)
        mime = header[5:].strip().lower()
    if mime not in ALLOWED_MEDIA_MIMES:
        raise ValueError(f"Unsupported media MIME type: {mime or 'unknown'}")
    if not b64_part:
        raise ValueError("Empty media payload")
    try:
        raw_bytes = base64.b64decode(b64_part, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Invalid base64 media payload") from exc
    if not raw_bytes or len(raw_bytes) > MAX_MEDIA_BYTES:
        raise ValueError(f"Media item exceeds {MAX_MEDIA_BYTES} bytes limit")
    return mime, raw_bytes


def cleanup_expired_media(
    media_dir: Path, *, ttl_s: float = DEFAULT_MEDIA_TTL_S, now: float | None = None
) -> int:
    """Delete ephemeral media entries older than ttl_s and return the number removed."""
    if not media_dir.is_dir():
        return 0
    cutoff = (time.time() if now is None else float(now)) - max(0.0, float(ttl_s))
    removed = 0
    for entry in media_dir.iterdir():
        try:
            mtime = entry.stat().st_mtime
        except OSError:
            continue
        if mtime >= cutoff:
            continue
        if entry.is_dir():
            shutil.rmtree(entry, ignore_errors=True)
        else:
            entry.unlink(missing_ok=True)
        removed += 1
    return removed


def _normalize_media_item(item: dict[str, Any], idx: int, turn_dir: Path) -> dict[str, Any]:
    mime, raw_bytes = _parse_data_url(item)
    ext = _MIME_EXT.get(mime, ".bin")
    file_path = turn_dir / f"item_{idx}{ext}"
    file_path.write_bytes(raw_bytes)
    b64_clean = base64.b64encode(raw_bytes).decode("ascii")
    kind = "video_frame" if str(item.get("kind") or "").lower() == "video_frame" else "image"
    name = str(item.get("name") or f"{kind}-{idx + 1}{ext}").strip()[:80]
    width = max(0, int(item.get("width") or 0))
    height = max(0, int(item.get("height") or 0))
    ts_raw = item.get("timestamp_s")
    ts = round(max(0.0, float(ts_raw)), 2) if isinstance(ts_raw, (int, float)) and not isinstance(ts_raw, bool) else None
    return {
        "kind": kind,
        "name": name,
        "mime": mime,
        "width": width,
        "height": height,
        "bytes": len(raw_bytes),
        "path": str(file_path),
        "data_url": f"data:{mime};base64,{b64_clean}",
        **({"timestamp_s": ts} if ts is not None else {}),
    }


def stage_ephemeral_media(
    raw_items: Any, media_dir: Path, *, ttl_s: float = DEFAULT_MEDIA_TTL_S
) -> tuple[Path | None, list[dict[str, Any]]]:
    """Run TTL cleanup, validate, and stage ephemeral media for the active turn only."""
    cleanup_expired_media(media_dir, ttl_s=ttl_s)
    if not isinstance(raw_items, list) or not raw_items:
        return None, []
    dict_items = [it for it in raw_items if isinstance(it, dict)][:MAX_MEDIA_ITEMS]
    if not dict_items:
        return None, []
    turn_dir = media_dir / f"turn-{uuid.uuid4().hex[:12]}"
    turn_dir.mkdir(parents=True, exist_ok=True)
    try:
        staged = [_normalize_media_item(it, idx, turn_dir) for idx, it in enumerate(dict_items)]
    except Exception:
        shutil.rmtree(turn_dir, ignore_errors=True)
        raise
    return turn_dir, staged


def delete_ephemeral_media(turn_dir: Path | None) -> None:
    """Immediately delete the staged ephemeral media directory for a completed turn."""
    if turn_dir is not None:
        shutil.rmtree(turn_dir, ignore_errors=True)


def build_multimodal_user_content(
    prompt_body: str, media_items: list[dict[str, Any]]
) -> str | list[dict[str, Any]]:
    """Return plain text when no media is attached, else an OpenAI-compatible multimodal content array."""
    if not media_items:
        return prompt_body
    parts: list[dict[str, Any]] = [{"type": "text", "text": prompt_body}]
    parts.extend({"type": "image_url", "image_url": {"url": item["data_url"]}} for item in media_items)
    return parts


def _summarize_item(item: dict[str, Any]) -> str:
    dims = f"{item['width']}x{item['height']}" if item.get("width") and item.get("height") else ""
    ts = f"@{item['timestamp_s']}s" if "timestamp_s" in item else ""
    detail = ", ".join(p for p in (dims, ts) if p)
    return f"{item['name']} ({detail})" if detail else str(item["name"])


def build_media_note(
    media_items: list[dict[str, Any]], *, explicit_note: str = "", max_chars: int = 360
) -> str:
    """Build a compact durable text summary persisted in chat history for follow-up turns."""
    clean_explicit = str(explicit_note or "").strip()
    if not media_items and not clean_explicit:
        return ""
    parts: list[str] = []
    frames = [m for m in media_items if m.get("kind") == "video_frame"]
    images = [m for m in media_items if m.get("kind") != "video_frame"]
    if images:
        parts.append(f"{len(images)} image(s): " + ", ".join(_summarize_item(m) for m in images[:3]))
    if frames:
        stamps = ", ".join(f"{m['timestamp_s']}s" for m in frames if "timestamp_s" in m)
        label = f"{len(frames)} video keyframe(s) from {frames[0]['name']}"
        parts.append(f"{label} ({stamps})" if stamps else label)
    if clean_explicit:
        parts.append(clean_explicit)
    summary = " · ".join(parts)
    return summary if len(summary) <= max_chars else summary[: max_chars - 3].rstrip() + "..."


def format_history_content(msg: dict[str, Any]) -> str:
    """Render a persisted history message's text content plus any durable media_note."""
    base = str(msg.get("content") or "")
    note = str(msg.get("media_note") or "").strip()
    return f"{base}\n[Media note: {note}]" if note else base


def attach_media_to_messages(
    messages: list[dict[str, Any]], media_items: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Attach ephemeral multimodal parts to the final user message for the active turn only."""
    if not media_items or not messages:
        return messages
    out = [dict(m) for m in messages]
    last = out[-1]
    if last.get("role") == "user":
        last["content"] = build_multimodal_user_content(str(last.get("content") or ""), media_items)
    return out
