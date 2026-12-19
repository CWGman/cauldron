"""Scroll generation modifiers normalization, payload assembly, and HTTP 400 fallback."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from factory.pause_ctrl import urlopen_abortable
from factory.scroll_errors import (
    UpstreamHTTPError,
    is_context_window_error,
    parse_http_error,
)
from factory.scroll_skills import SKILLS, SPEC_HARNESS

__all__ = [
    "DEFAULT_MODIFIERS",
    "SKILLS",
    "SPEC_HARNESS",
    "THINKING_MAP",
    "UpstreamHTTPError",
    "build_llm_payloads",
    "is_local_model",
    "normalize_modifiers",
    "parse_http_error",
    "post_chat_with_fallback",
]

DEFAULT_MODIFIERS: dict[str, Any] = {
    "temperature": 0.7,
    "thinking_level": "default",
    "max_tokens": 8192,
    "top_p": 0.95,
    "repeat_penalty": 1.0,
}

THINKING_MAP: dict[str, tuple[str, int]] = {
    "off": ("off", 0),
    "low": ("low", 512),
    "high": ("high", 2048),
    "xhigh": ("xhigh", 8192),
}


def _clamp_float(raw: Any, default: float, lo: float, hi: float) -> float:
    try:
        val = float(raw) if raw is not None else default
    except (TypeError, ValueError):
        return default
    return round(max(lo, min(hi, val)), 4)


def _clamp_int(raw: Any, default: int, lo: int, hi: int) -> int:
    try:
        val = int(raw) if raw is not None else default
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, val))


def normalize_modifiers(raw: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate and clamp Scroll generation modifiers to safe bounds."""
    src = raw or {}
    raw_think = str(src.get("thinking_level") or "default").strip().lower()
    thinking = raw_think if raw_think in THINKING_MAP else "default"
    return {
        "temperature": _clamp_float(src.get("temperature"), 0.7, 0.0, 2.0),
        "thinking_level": thinking,
        "max_tokens": _clamp_int(src.get("max_tokens"), 8192, 256, 32768),
        "top_p": _clamp_float(src.get("top_p"), 0.95, 0.1, 1.0),
        "repeat_penalty": _clamp_float(src.get("repeat_penalty"), 1.0, 1.0, 1.5),
    }


def is_local_model(model: str) -> bool:
    """Return True when the model alias targets a local inference endpoint."""
    low = model.strip().lower()
    return low.startswith("local-") or "ollama" in low or "llama" in low


def build_llm_payloads(
    messages: list[dict[str, str]],
    *,
    model: str,
    modifiers: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build (full_payload, core_payload) with safe cross-backend optional modifiers."""
    mods = normalize_modifiers(modifiers)
    core: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": mods["temperature"],
        "max_tokens": mods["max_tokens"],
        "top_p": mods["top_p"],
    }
    full = dict(core)
    local = is_local_model(model)
    extra_body: dict[str, Any] = {}

    if mods["thinking_level"] != "default":
        effort, budget = THINKING_MAP[mods["thinking_level"]]
        full["reasoning_effort"] = effort
        if local:
            extra_body["reasoning_budget"] = budget

    rp = mods["repeat_penalty"]
    if abs(rp - 1.0) > 1e-6:
        if local:
            extra_body["repeat_penalty"] = rp
        else:
            full["frequency_penalty"] = round(min(2.0, (rp - 1.0) * 2.0), 2)

    if extra_body:
        full["extra_body"] = extra_body
    return full, core


def post_chat_with_fallback(
    url: str,
    headers: dict[str, str],
    full_payload: dict[str, Any],
    core_payload: dict[str, Any],
    *,
    timeout_s: float,
    urlopen_fn: Any = urllib.request.urlopen,
    secret: str = "",
    board_root: Path | None = None,
) -> tuple[dict[str, Any], str | None]:
    """POST chat completions; on HTTP 400 with optional modifiers, retry once with core params."""
    req = urllib.request.Request(
        url, data=json.dumps(full_payload).encode("utf-8"), headers=headers, method="POST"
    )
    try:
        with urlopen_abortable(req, timeout=timeout_s, urlopen_fn=urlopen_fn, board_root=board_root) as resp:
            return json.loads(resp.read().decode("utf-8")), None
    except urllib.error.HTTPError as exc:
        code, msg = parse_http_error(exc, secret=secret)
        if exc.code != 400 or full_payload == core_payload or is_context_window_error(msg):
            raise UpstreamHTTPError(code, msg) from exc
        retry_req = urllib.request.Request(
            url, data=json.dumps(core_payload).encode("utf-8"), headers=headers, method="POST"
        )
        try:
            with urlopen_abortable(retry_req, timeout=timeout_s, urlopen_fn=urlopen_fn, board_root=board_root) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return data, "Retried with core OpenAI params after HTTP 400 on optional modifiers."
        except urllib.error.HTTPError as retry_exc:
            r_code, r_msg = parse_http_error(retry_exc, secret=secret)
            raise UpstreamHTTPError(r_code, r_msg) from retry_exc
