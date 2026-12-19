"""Model identifier canonicalization and alias/quant grouping for Archives analytics."""

from __future__ import annotations

import re
from typing import Any

from factory.power_sampler import (
    FALLBACK_WATTS_HIGH,
    FALLBACK_WATTS_LOCAL,
    resolve_watts_for_model,
)

_STRIP_PREFIXES = ("models/", "openai/")
_MODEL_ALIASES: dict[str, str] = {
    "cloud-reviewer": "gemini-3.8-flash",
    "cloud-reviewer-fallback": "gemini-3.6-flash",
}
_QUANT_RE = re.compile(r"(?:^|[-_/])(?:ud[-_])?(?:i?q(\d)(?:[_-][a-z0-9]+)*|fp(8|16)|bf(16))(?=$|[-_/\.])", re.IGNORECASE)
_SHARD_RE = re.compile(r"-\d{5}-of-\d{5}$", re.IGNORECASE)
_GGUF_NOISE_RE = re.compile(r"(?:^|[-_])(instruct|gguf|ud)(?=$|[-_])", re.IGNORECASE)
_DETAIL_QUANT_SUFFIX_RE = re.compile(r"[-_](?:ud[-_])?(i?q\d)(?:[_-][a-z0-9]+)+$", re.IGNORECASE)
_LOCAL_QUANT_END_RE = re.compile(r"-(?:i?q\d|fp8|fp16|bf16)$", re.IGNORECASE)


def _strip_known_prefixes(value: str) -> str:
    cur = value.strip()
    changed = True
    while changed:
        changed = False
        low = cur.lower()
        for pref in _STRIP_PREFIXES:
            if low.startswith(pref):
                cur = cur[len(pref) :].strip()
                changed = True
    return cur


def _extract_short_quant(text: str) -> str:
    match = _QUANT_RE.search(text)
    if not match:
        return ""
    if match.group(1):
        return f"q{match.group(1)}"
    if match.group(2):
        return f"fp{match.group(2)}"
    return f"bf{match.group(3)}"


def _canonicalize_gguf_path(raw: str) -> str:
    no_ext = re.sub(r"\.gguf$", "", raw.strip(), flags=re.IGNORECASE)
    parts = [p for p in no_ext.replace("\\", "/").split("/") if p]
    stem = parts[-1] if parts else no_ext
    stem = _SHARD_RE.sub("", stem)
    quant = _extract_short_quant(stem) or _extract_short_quant("/".join(parts[:-1]))
    cleaned = _QUANT_RE.sub("-", stem)
    cleaned = _GGUF_NOISE_RE.sub("-", cleaned)
    cleaned = re.sub(r"[_\s]+", "-", cleaned).lower()
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-")
    if quant and not cleaned.endswith(f"-{quant}"):
        cleaned = f"{cleaned}-{quant}" if cleaned else quant
    return cleaned or raw.strip().lower()


def _normalize_quant_suffix(name: str) -> str:
    match = _DETAIL_QUANT_SUFFIX_RE.search(name)
    if not match:
        return name
    short_q = match.group(1).lower().lstrip("i")
    prefix = name[: match.start()].rstrip("-_")
    return f"{prefix}-{short_q}" if prefix else short_q


def canonicalize_model_id(raw_model: str | None) -> str:
    """Normalize prefixes, aliases, and GGUF/quant variants into a canonical Archives model ID."""
    raw = str(raw_model or "").strip()
    if not raw:
        return ""
    low_raw = raw.lower()
    if low_raw.endswith(".gguf") or low_raw.startswith("/models/"):
        return _canonicalize_gguf_path(raw)
    stripped = _strip_known_prefixes(raw)
    low = stripped.lower()
    if low in _MODEL_ALIASES:
        return _MODEL_ALIASES[low]
    normalized = _normalize_quant_suffix(low)
    return _MODEL_ALIASES.get(normalized, normalized)


def is_local_model_id(raw_model: str | None, canonical_model: str | None = None) -> bool:
    """Return True when raw or canonical model ID represents a local/GGUF inference model."""
    for candidate in (raw_model, canonical_model):
        low = str(candidate or "").strip().lower()
        if not low:
            continue
        if low.startswith(("local-", "/models/")) or low.endswith(".gguf"):
            return True
        if "ollama" in low or "llama" in low or _LOCAL_QUANT_END_RE.search(low):
            return True
    return False


def resolve_model_watts(
    raw_model: str, canon_model: str, measured: float | None, watts_measured: Any
) -> tuple[float, bool]:
    """Resolve (avg_watts, watts_measured) with local GGUF fallback support."""
    watts, is_meas = resolve_watts_for_model(raw_model, measured, watts_measured=watts_measured)
    if watts > 0 or not is_local_model_id(raw_model, canon_model):
        return watts, is_meas
    low = f"{raw_model} {canon_model}".lower()
    fallback = FALLBACK_WATTS_HIGH if ("q6" in low or "polystrata" in low) else FALLBACK_WATTS_LOCAL
    return fallback, False
