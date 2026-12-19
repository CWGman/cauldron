"""Structured upstream HTTP error parsing, redaction, and status mapping for Scroll."""

from __future__ import annotations

import json
import urllib.error
from http import HTTPStatus

from factory.redact import redact_text
from factory.scroll_budget import clip_text

MAX_ERROR_CHARS = 300


class UpstreamHTTPError(RuntimeError):
    """Structured error raised when an upstream LLM HTTP request fails."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def http_status_from_code(code: int) -> HTTPStatus:
    """Convert an integer HTTP status code into HTTPStatus, falling back to 502."""
    try:
        return HTTPStatus(code)
    except ValueError:
        return HTTPStatus.BAD_GATEWAY


def is_context_window_error(message: str) -> bool:
    """Return True when an upstream error indicates context window overflow."""
    low = message.lower()
    return "contextwindowexceeded" in low or "exceeds the available context" in low


def _extract_error_detail(raw: str) -> str:
    if not raw.strip():
        return ""
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return raw.strip()
    if not isinstance(parsed, dict):
        return raw.strip()
    err = parsed.get("error")
    if isinstance(err, dict):
        val = err.get("message") or err.get("detail") or err.get("type")
        if val:
            return str(val)
    elif isinstance(err, str) and err.strip():
        return err.strip()
    for key in ("detail", "message"):
        if parsed.get(key):
            return str(parsed[key])
    return raw.strip()


def parse_http_error(
    exc: urllib.error.HTTPError, *, secret: str = "", max_chars: int = MAX_ERROR_CHARS
) -> tuple[int, str]:
    """Read, redact, and truncate an upstream HTTPError into (status_code, message)."""
    raw = ""
    try:
        body = exc.read()
        raw = body.decode("utf-8", errors="replace") if body else ""
    except Exception:  # noqa: BLE001
        raw = ""
    detail = " ".join(_extract_error_detail(raw).split())
    if secret:
        detail = detail.replace(secret, "[REDACTED_API_KEY]")
    detail = redact_text(detail)
    code = int(getattr(exc, "code", 502) or 502)
    if is_context_window_error(detail):
        code = 400
    elif not (400 <= code <= 599):
        code = 502
    fallback = redact_text(str(getattr(exc, "reason", "") or "Upstream request failed"))
    return code, clip_text(f"LLM HTTP {code}: {detail or fallback}", max_chars)
