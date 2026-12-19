"""Compatibility shim for reasoning tags and structured-JSON fallbacks across LLM backends."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, TypeVar

T = TypeVar("T")

_CLOSED_THINK_RE = re.compile(r"<think>(.*?)</think>", re.IGNORECASE | re.DOTALL)
_OPEN_THINK_RE = re.compile(r"<think>(.*)$", re.IGNORECASE | re.DOTALL)
_CLOSE_THINK_RE = re.compile(r"</think>", re.IGNORECASE)
_SCHEMA_ERR_MARKERS = ("response_format", "json_schema", "json_object", "structured", "schema")
_JSON_REMINDER = "Respond ONLY with valid JSON matching the requested schema."


def _append_unique(parts: list[str], chunk: str) -> None:
    cleaned = chunk.strip()
    if cleaned and cleaned not in parts:
        parts.append(cleaned)


def split_inline_think(text: str, existing_reasoning: str = "") -> tuple[str, str]:
    """Extract inline <think> blocks (closed or unclosed) and merge with existing reasoning."""
    parts: list[str] = []
    _append_unique(parts, str(existing_reasoning or ""))
    raw = str(text or "")
    for block in _CLOSED_THINK_RE.findall(raw):
        _append_unique(parts, block)
    clean = _CLOSED_THINK_RE.sub("", raw)
    if (unclosed := _OPEN_THINK_RE.search(clean)) is not None:
        _append_unique(parts, unclosed.group(1))
        clean = clean[: unclosed.start()]
    if _CLOSE_THINK_RE.search(clean):
        segments = _CLOSE_THINK_RE.split(clean)
        for seg in segments[:-1]:
            _append_unique(parts, seg)
        clean = segments[-1]
    return clean.strip(), "\n\n".join(parts).strip()


def _read_exc_body(exc: Exception) -> str:
    if not hasattr(exc, "read"):
        return ""
    try:
        raw = exc.read()
        fp = getattr(exc, "fp", None)
        if fp is not None and hasattr(fp, "seek"):
            fp.seek(0)
    except Exception:  # noqa: BLE001
        return ""
    return raw.decode("utf-8", errors="ignore") if isinstance(raw, bytes) else str(raw or "")


def _error_status_and_body(exc: Exception) -> tuple[int | None, str]:
    status = getattr(exc, "code", None)
    if not isinstance(status, int):
        status = getattr(exc, "status_code", None)
    if status not in (400, 422):
        return status if isinstance(status, int) else None, ""
    chunks = [_read_exc_body(exc), str(getattr(exc, "message", "") or ""), str(getattr(exc, "reason", "") or ""), str(exc)]
    return status, " ".join(c for c in chunks if c)


def _is_schema_rejection(exc: Exception) -> bool:
    status, detail = _error_status_and_body(exc)
    if status not in (400, 422):
        return False
    low = detail.lower()
    if any(marker in low for marker in _SCHEMA_ERR_MARKERS):
        return True
    # Also tolerate bare HTTP 400 stubs with no diagnostic body.
    return status == 400 and not detail.replace("http error 400:", "").replace("bad request", "").strip()


def _with_json_reminder(messages: Any) -> Any:
    if not isinstance(messages, list) or not messages:
        return messages
    already = any("valid json" in str(m.get("content", "")).lower() for m in messages if isinstance(m, dict))
    if already:
        return messages
    copied = [dict(m) if isinstance(m, dict) else m for m in messages]
    if isinstance(copied[0], dict) and copied[0].get("role") == "system":
        copied[0]["content"] = f"{copied[0].get('content', '')}\n{_JSON_REMINDER}".strip()
        return copied
    return [{"role": "system", "content": _JSON_REMINDER}, *copied]


def _downgrade_payload(payload: dict[str, Any]) -> dict[str, Any]:
    fallback = {k: v for k, v in payload.items() if k != "response_format"}
    if "messages" in fallback:
        fallback["messages"] = _with_json_reminder(fallback["messages"])
    return fallback


def call_with_schema_fallback(call_fn: Callable[[dict[str, Any]], T], payload: dict[str, Any]) -> T:
    """Invoke call_fn(payload), retrying once without response_format on 400/422 schema errors."""
    try:
        return call_fn(payload)
    except Exception as exc:
        if "response_format" not in payload or not _is_schema_rejection(exc):
            raise
        return call_fn(_downgrade_payload(payload))
