"""Hardened <!--BLUEPRINT_PATCH ... --> extraction and truncated-JSON field salvage."""

from __future__ import annotations

import json
import re
from typing import Any

from factory.blueprint_roadmap import normalize_upcoming_phases

SLOT_KEYS: tuple[str, ...] = ("repo_state", "stack_profile", "core_goal", "libraries_boundaries")
VALID_STACK_PROFILES: tuple[str, ...] = ("", "web-static", "web-app", "python-cli")

_PATCH_OPEN_RE = re.compile(r"\s*<!--\s*BLUEPRINT_PATCH\b(.*)$", re.DOTALL)
_SALVAGE_STRING_KEYS: tuple[str, ...] = ("core_goal", "stack_profile", "libraries_boundaries", "repo_state")
_SALVAGE_ARRAY_KEYS: tuple[str, ...] = ("libraries", "upcoming_phases")


def normalize_libraries(raw: Any) -> list[str]:
    """Normalize a list or comma-separated string of library names cleanly."""
    items = raw.split(",") if isinstance(raw, str) else (list(raw) if isinstance(raw, list) else [])
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        clean = str(item).strip()
        key = clean.lower()
        if clean and key not in seen:
            seen.add(key)
            out.append(clean)
    return out


def _sanitize_ai_patch(parsed: dict[str, Any]) -> dict[str, Any] | None:
    raw_slots = parsed.get("slots") if isinstance(parsed.get("slots"), dict) else parsed
    slots: dict[str, str] = {}
    for key in SLOT_KEYS:
        val = raw_slots.get(key)
        if not isinstance(val, str):
            continue
        cleaned = val.strip()
        if not cleaned or (key == "stack_profile" and cleaned not in VALID_STACK_PROFILES):
            continue
        slots[key] = cleaned

    patch: dict[str, Any] = {}
    if slots:
        patch["slots"] = slots
    if "libraries" in parsed:
        libs = normalize_libraries(parsed["libraries"])
        if libs:
            patch["libraries"] = libs
    if "upcoming_phases" in parsed:
        upcoming = normalize_upcoming_phases(parsed["upcoming_phases"])
        if upcoming:
            patch["upcoming_phases"] = upcoming
    return patch or None


def _salvage_partial_array(text: str, start: int, decoder: json.JSONDecoder) -> list[Any]:
    items: list[Any] = []
    pos = start + 1
    while pos < len(text):
        while pos < len(text) and text[pos] in " \t\r\n,":
            pos += 1
        if pos >= len(text) or text[pos] == "]":
            break
        try:
            val, pos = decoder.raw_decode(text, pos)
        except json.JSONDecodeError:
            break
        items.append(val)
    return items


def _decode_salvage_value(
    raw_body: str, pos: int, decoder: json.JSONDecoder, *, allow_partial_array: bool
) -> Any:
    try:
        val, _ = decoder.raw_decode(raw_body, pos)
        return val
    except json.JSONDecodeError:
        if allow_partial_array and pos < len(raw_body) and raw_body[pos] == "[":
            return _salvage_partial_array(raw_body, pos, decoder) or None
        return None


def _salvage_truncated_patch(raw_body: str) -> dict[str, Any]:
    """Best-effort extraction of complete string/array fields from truncated JSON."""
    decoder = json.JSONDecoder()
    salvaged: dict[str, Any] = {}
    for key in _SALVAGE_STRING_KEYS:
        match = re.search(rf'(?<!\\)"{key}"\s*:\s*', raw_body)
        if not match:
            continue
        val = _decode_salvage_value(raw_body, match.end(), decoder, allow_partial_array=False)
        if isinstance(val, str):
            salvaged[key] = val
    for key in _SALVAGE_ARRAY_KEYS:
        match = re.search(rf'(?<!\\)"{key}"\s*:\s*', raw_body)
        if not match:
            continue
        val = _decode_salvage_value(raw_body, match.end(), decoder, allow_partial_array=True)
        if isinstance(val, list) or (key == "libraries" and isinstance(val, str)):
            salvaged[key] = val
    return salvaged


def extract_blueprint_patch(reply_text: str) -> tuple[str, dict[str, Any] | None]:
    """Strip <!--BLUEPRINT_PATCH ... --> (even if truncated/unclosed) and parse JSON updates."""
    match = _PATCH_OPEN_RE.search(reply_text)
    if not match:
        return reply_text, None

    before = reply_text[: match.start()].rstrip()
    tail = match.group(1)
    close_idx = tail.find("-->")
    if close_idx != -1:
        raw_body = tail[:close_idx].strip()
        after = tail[close_idx + 3 :].strip()
        clean_text = f"{before}\n\n{after}".strip() if (before and after) else (before or after)
    else:
        raw_body = tail.strip()
        clean_text = before

    if not raw_body:
        return clean_text, None
    try:
        parsed = json.loads(raw_body)
    except json.JSONDecodeError:
        salvaged = _salvage_truncated_patch(raw_body)
        return clean_text, (_sanitize_ai_patch(salvaged) if salvaged else None)
    if not isinstance(parsed, dict):
        return clean_text, None
    return clean_text, _sanitize_ai_patch(parsed)
