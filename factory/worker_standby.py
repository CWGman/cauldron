"""Graceful local-model standby wait & retry helper for Cauldron workers."""

from __future__ import annotations

import http.client
import os
import socket
import time
import urllib.error
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from factory.pause_ctrl import PAUSED_ERROR_MSG, SystemPausedError, is_paused
from factory.provider_routing import resolve_local_endpoint_key
from factory.telemetry import append_turn_log

DEFAULT_STANDBY_WAIT_S = 60
DEFAULT_STANDBY_MAX_RETRIES = 5
DEFAULT_POLL_INTERVAL_S = 0.5
_T = TypeVar("_T")

_TRANSIENT_HTTP_CODES = frozenset({502, 503, 504})
_HTTP_BODY_BUSY_HINTS = ("loading", "busy", "slot unavailable")
_NON_TRANSIENT_HINTS = (
    "http 400", "status 400", "badrequesterror", "invalid_request_error",
    "contextwindowexceeded", "context_length_exceeded", "exceeds the available context",
    "maximum context length", "prompt is too long", "401 unauthorized", "403 forbidden",
)
_TRANSIENT_LOCAL_HINTS = (
    "503", "502", "504", "service unavailable", "bad gateway", "gateway timeout",
    "loading", "busy", "slot unavailable", "connection error", "connection refused",
    "connection reset", "econnrefused", "econnreset", "connecterror",
    "apiconnectionerror", "fetch failed", "socket hang up",
)

__all__ = [
    "DEFAULT_POLL_INTERVAL_S",
    "DEFAULT_STANDBY_MAX_RETRIES",
    "DEFAULT_STANDBY_WAIT_S",
    "is_local_standby_model",
    "is_transient_local_error",
    "log_standby_wait",
    "resolve_standby_max_retries",
    "resolve_standby_wait_s",
    "retry_coder_standby",
    "retry_local_standby",
    "sleep_with_pause_check",
]


def resolve_standby_wait_s(override: float | None = None) -> float:
    """Resolve standby wait seconds (default 60, env CAULDRON_STANDBY_WAIT_S)."""
    if override is not None:
        return max(0.0, float(override))
    raw = os.environ.get("CAULDRON_STANDBY_WAIT_S", "").strip()
    if not raw:
        return float(DEFAULT_STANDBY_WAIT_S)
    try:
        return max(0.0, float(raw))
    except ValueError:
        return float(DEFAULT_STANDBY_WAIT_S)


def resolve_standby_max_retries(override: int | None = None) -> int:
    """Resolve standby max retries (default 5, env CAULDRON_STANDBY_MAX_RETRIES)."""
    if override is not None:
        return max(0, int(override))
    raw = os.environ.get("CAULDRON_STANDBY_MAX_RETRIES", "").strip()
    if not raw:
        return DEFAULT_STANDBY_MAX_RETRIES
    try:
        return max(0, int(raw))
    except ValueError:
        return DEFAULT_STANDBY_MAX_RETRIES


def is_local_standby_model(model: str, board_root: Path | None = None) -> bool:
    """Return True when model routes to a local endpoint eligible for standby retries."""
    return resolve_local_endpoint_key(model, board_root) is not None


def is_transient_local_error(
    error: Exception | str | None, *, model: str, board_root: Path | None = None
) -> bool:
    """Return True when error indicates transient local-model unavailability (502/503/504, busy/loading, connect)."""
    if error is None or not is_local_standby_model(model, board_root):
        return False
    if isinstance(error, urllib.error.HTTPError):
        if error.code in _TRANSIENT_HTTP_CODES:
            return True
        return any(h in str(error).lower() for h in _HTTP_BODY_BUSY_HINTS)
    if isinstance(error, (TimeoutError, socket.timeout)):
        return False
    if isinstance(error, urllib.error.URLError):
        return not isinstance(error.reason, (TimeoutError, socket.timeout))
    if isinstance(error, (ConnectionError, http.client.HTTPException, OSError)):
        return True
    low = str(error).lower()
    if any(h in low for h in _NON_TRANSIENT_HINTS):
        return False
    return any(h in low for h in _TRANSIENT_LOCAL_HINTS)


def _format_wait_s(wait_s: float) -> str:
    return str(int(wait_s)) if wait_s == int(wait_s) else f"{wait_s:g}"


def log_standby_wait(
    board_root: Path | None, order_id: str | None, model: str,
    attempt: int, max_retries: int, wait_s: float, *, slice_label: str | None = None,
) -> None:
    """Emit `[SYSTEM] (standby) Waiting <N>s for local model <model> (attempt X/Y)` to turn log."""
    if board_root is None or not order_id:
        return
    msg = f"Waiting {_format_wait_s(wait_s)}s for local model {model} (attempt {attempt}/{max_retries})"
    append_turn_log(board_root, order_id, "system", "standby", msg, slice_label=slice_label)


def _ensure_not_aborted(board_root: Path | None, abort_check: Callable[[], bool] | None) -> None:
    if is_paused(board_root) or (abort_check is not None and abort_check()):
        raise SystemPausedError(PAUSED_ERROR_MSG)


def sleep_with_pause_check(
    wait_s: float, *, board_root: Path | None = None,
    abort_check: Callable[[], bool] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
) -> None:
    """Sleep for wait_s in <=1s chunks, raising SystemPausedError immediately if paused/aborted."""
    do_sleep = sleep_fn or time.sleep
    remaining = max(0.0, float(wait_s))
    step_cap = max(0.01, min(float(poll_interval_s), 1.0))
    _ensure_not_aborted(board_root, abort_check)
    while remaining > 0:
        step = min(step_cap, remaining)
        do_sleep(step)
        remaining = max(0.0, remaining - step)
        _ensure_not_aborted(board_root, abort_check)


def retry_local_standby(
    model: str,
    attempt_fn: Callable[[str], tuple[bool, _T | None, Exception | None, str | None]],
    *,
    board_root: Path | None = None,
    order_id: str | None = None,
    slice_label: str | None = None,
    wait_s: float | None = None,
    max_retries: int | None = None,
    abort_check: Callable[[], bool] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> tuple[bool, _T | None, Exception | None]:
    """Wait and retry a local model up to max_retries times while transient unavailability persists."""
    eff_wait = resolve_standby_wait_s(wait_s)
    eff_retries = resolve_standby_max_retries(max_retries)
    last_err: Exception | None = None
    for attempt in range(1, eff_retries + 1):
        log_standby_wait(board_root, order_id, model, attempt, eff_retries, eff_wait, slice_label=slice_label)
        sleep_with_pause_check(eff_wait, board_root=board_root, abort_check=abort_check, sleep_fn=sleep_fn)
        ok, res, err, reason = attempt_fn(model)
        if ok:
            return True, res, None
        last_err = err
        if reason is None and err is not None:
            raise err
        if not is_transient_local_error(err or reason, model=model, board_root=board_root):
            return False, None, last_err
    return False, None, last_err


def retry_coder_standby(
    model: str,
    run_once_fn: Callable[[str], tuple[int, str]],
    classify_fn: Callable[[int, str], str | None],
    *,
    board_root: Path | None = None,
    order_id: str | None = None,
    slice_label: str | None = None,
) -> tuple[bool, tuple[int, str] | None, Exception | None]:
    """Standby-retry a Coder subprocess call on transient local unavailability."""
    def _attempt(cand: str) -> tuple[bool, tuple[int, str] | None, Exception | None, str | None]:
        rc, out = run_once_fn(cand)
        reason = classify_fn(rc, out)
        if reason is None or reason == "timeout":
            return True, (rc, out), None, None
        return False, None, RuntimeError(f"{reason}: {out[:240]}" if out else reason), reason

    return retry_local_standby(model, _attempt, board_root=board_root, order_id=order_id, slice_label=slice_label)
