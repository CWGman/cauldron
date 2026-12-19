"""Fast semantic first-turn chat title generator with clean offline fallback."""

from __future__ import annotations

import logging
import re
from typing import Any

from factory.redact import redact_text

logger = logging.getLogger(__name__)

TITLE_MAX_TOKENS = 24
TITLE_TIMEOUT_S = 8.0
TITLE_MAX_CHARS = 48
_MAX_TITLE_WORDS = 8

_THINK_RE = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
_SLASH_PREFIX_RE = re.compile(r"^(?:/[a-z0-9_-]+\s*)+", re.IGNORECASE)
_TITLE_LABEL_RE = re.compile(r"^(?:chat\s+)?title\s*:\s*", re.IGNORECASE)
_MD_STRIP_RE = re.compile(r"[`*_#>\[\]]+")
_QUOTES = "\"'“”‘’"
_TRAILING_PUNCT = ".,:;!?-–—"

_TITLE_SYSTEM = (
    "Generate a concise 3 to 6 word title for this chat based on the first exchange. "
    "Return ONLY plain title text with no quotes, no markdown, no slash commands, "
    "and no trailing punctuation."
)


def strip_leading_commands(text: str) -> str:
    """Remove leading slash-command prefixes such as /grill, /spec, /distill, or /pin."""
    return _SLASH_PREFIX_RE.sub("", (text or "").strip()).strip()


def _clip_words(text: str, max_chars: int = TITLE_MAX_CHARS) -> str:
    flat = " ".join(text.split())
    if len(flat) <= max_chars:
        return flat
    clipped = flat[:max_chars].rstrip()
    if " " in clipped:
        clipped = clipped.rsplit(" ", 1)[0].rstrip()
    return clipped or flat[:max_chars].rstrip()


def fallback_chat_title(user_text: str, max_chars: int = TITLE_MAX_CHARS) -> str:
    """Build a clean trimmed title from user_text with /command prefixes and markdown removed."""
    stripped = strip_leading_commands(user_text)
    first_line = next((ln.strip() for ln in stripped.splitlines() if ln.strip()), "")
    cleaned = _MD_STRIP_RE.sub("", first_line).strip(_QUOTES + " ").rstrip(_TRAILING_PUNCT)
    return _clip_words(cleaned, max_chars) or "New Chat"


def clean_generated_title(raw: str, max_chars: int = TITLE_MAX_CHARS) -> str:
    """Sanitize raw LLM title output by removing think tags, quotes, markdown, and /commands."""
    cleaned = _THINK_RE.sub("", raw or "").strip()
    if "</think>" in cleaned.lower():
        cleaned = re.split(r"</think>", cleaned, flags=re.IGNORECASE)[-1].strip()
    if not cleaned or cleaned.startswith("(Model hit reasoning budget"):
        return ""
    line = next((ln.strip() for ln in cleaned.splitlines() if ln.strip()), "")
    line = _TITLE_LABEL_RE.sub("", line).strip()
    line = _MD_STRIP_RE.sub("", line).strip(_QUOTES + " ")
    line = strip_leading_commands(line).strip(_QUOTES + " ").rstrip(_TRAILING_PUNCT)
    words = line.split()
    if len(words) > _MAX_TITLE_WORDS:
        line = " ".join(words[:_MAX_TITLE_WORDS]).rstrip(_TRAILING_PUNCT)
    return _clip_words(line, max_chars)


def _invoke_title_client(client: Any, messages: list[dict[str, str]], model: str | None) -> str:
    if callable(client):
        resp = client(
            messages,
            model=model,
            temperature=0.2,
            max_tokens=TITLE_MAX_TOKENS,
            thinking_level="off",
            timeout_s=TITLE_TIMEOUT_S,
        )
        if isinstance(resp, dict):
            return str(resp.get("content") or "")
        return str(resp or "")
    completions = getattr(getattr(client, "chat", None), "completions", None)
    if completions is None:
        return ""
    resp = completions.create(
        model=model,
        messages=messages,
        max_tokens=TITLE_MAX_TOKENS,
        temperature=0.2,
        timeout=TITLE_TIMEOUT_S,
    )
    choices = getattr(resp, "choices", None) or []
    msg = getattr(choices[0], "message", None) if choices else None
    return str(getattr(msg, "content", "") or "")


def generate_chat_title(
    user_text: str,
    assistant_text: str,
    model: str | None = None,
    client: Any = None,
) -> str:
    """Produce a 3-6 word semantic chat title on turn 1, falling back cleanly on error/offline."""
    fallback = fallback_chat_title(user_text)
    clean_user = redact_text(strip_leading_commands(user_text)).strip()[:400]
    if client is None or not clean_user:
        return fallback
    clean_asst = redact_text(assistant_text or "").strip()[:400]
    prompt = f"User: {clean_user}\nAssistant: {clean_asst}" if clean_asst else f"User: {clean_user}"
    messages = [{"role": "system", "content": _TITLE_SYSTEM}, {"role": "user", "content": prompt}]
    try:
        raw = _invoke_title_client(client, messages, model)
        return clean_generated_title(raw) or fallback
    except Exception as exc:  # noqa: BLE001
        logger.warning("Chat title generation failed, using fallback: %s", exc)
        return fallback
