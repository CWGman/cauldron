"""Chat/coding model-ID filters for /models refresh, including Google AI Studio free-tier allowlist."""

from __future__ import annotations

from typing import Any

NON_CHAT_SUBSTRINGS: tuple[str, ...] = (
    "image", "nano-banana", "lyria", "tts", "transcribe", "live", "native-audio",
    "embedding", "aqa", "robotics", "computer-use", "deep-research", "omni", "antigravity",
)
GOOGLE_FREE_TIER_PREFIXES: tuple[str, ...] = (
    "gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3-flash",
    "gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-2.5-flash", "gemma-4-",
)
GOOGLE_BASE_HOST = "generativelanguage.googleapis.com"


def strip_models_prefix(model_id: str) -> str:
    """Drop a leading `models/` (Google API style) prefix for matching and display."""
    clean = str(model_id or "").strip()
    return clean[len("models/"):] if clean.lower().startswith("models/") else clean


def is_chat_model(model_id: str) -> bool:
    """Return False for image/audio/embedding/agentic non-chat modalities (case-insensitive substring)."""
    low = str(model_id or "").strip().lower()
    return bool(low) and not any(token in low for token in NON_CHAT_SUBSTRINGS)


def is_google_free_tier_model(model_id: str) -> bool:
    """Return True when a (possibly `models/`- or `gemini/`-prefixed) ID is a Google free-tier chat model."""
    low = strip_models_prefix(model_id).lower()
    low = low.removeprefix("gemini/")
    return is_chat_model(low) and low.startswith(GOOGLE_FREE_TIER_PREFIXES)


def is_google_provider(row: dict[str, Any] | None) -> bool:
    """Return True for Google AI Studio (Gemini) provider connection rows."""
    if not isinstance(row, dict):
        return False
    pid = str(row.get("id") or "").strip().lower()
    return pid.startswith(("gemini", "google")) or GOOGLE_BASE_HOST in str(row.get("base_url") or "").lower()


def filter_provider_models(model_ids: list[str], row: dict[str, Any] | None = None) -> list[str]:
    """Keep chat-capable IDs; for Google rows with `free_tier_only`, keep only free-tier models."""
    chat_ids = [mid for mid in model_ids if is_chat_model(mid)]
    if is_google_provider(row) and bool((row or {}).get("free_tier_only")):
        return [mid for mid in chat_ids if is_google_free_tier_model(mid)]
    return chat_ids
