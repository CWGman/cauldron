"""Per-worker failover chain config persistence, error classification, and execution helpers."""

from __future__ import annotations

import http.client
import json
import socket
import urllib.error
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from factory.coder_timeout import TIMEOUT_RC
from factory.model_runtime import track_model_call
from factory.models import DEFAULT_LOCAL_MODEL
from factory.pause_ctrl import SystemPausedError
from factory.redact import redact_text
from factory.telemetry import append_turn_log
from factory.worker_standby import is_transient_local_error, retry_local_standby

FAILOVER_WORKERS = ("lead_dev", "coder", "reviewer")
DEFAULT_REVIEWER_LOCAL_FALLBACK = "local-qwen4-35b-a3b"
MAX_FALLBACKS = 2
_T = TypeVar("_T")

_CODER_CTX_HINTS = ("contextwindowexceeded", "context_length_exceeded", "exceeds the available context", "maximum context length", "context window exceeded", "prompt is too long")
_CODER_400_HINTS = ("http 400", "status 400", "400 bad request", "badrequesterror", "invalid_request_error")
_CODER_SIMPLE_HINTS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("429", "rate limit", "too many requests"), "HTTP 429"),
    (("status 500", "status 502", "status 503", "status 504", "502 bad gateway", "503 service unavailable", "504 gateway timeout", "internal server error", "overloaded_error", "service overloaded"), "HTTP 5xx"),
    (("econnrefused", "econnreset", "etimedout", "enotfound", "fetch failed", "connection refused", "connection reset", "connecterror", "apiconnectionerror", "socket hang up", "network error"), "connection error"),
    (("empty content", "empty response from provider"), "empty content"),
)

__all__ = [
    "FAILOVER_WORKERS", "MAX_FALLBACKS", "FailoverExhaustedError", "build_failover_chain",
    "classify_coder_provider_error", "classify_failover_reason", "load_failover_config",
    "log_failover_hop", "normalize_worker_failover", "run_with_failover", "save_worker_failover",
]


class FailoverExhaustedError(RuntimeError):
    """Raised when every model in a worker's failover chain fails with transient/provider errors."""

    def __init__(self, worker: str, models_tried: list[str], last_error: Exception | None = None) -> None:
        self.worker, self.models_tried, self.last_error = worker, list(models_tried), last_error
        detail = f": {last_error}" if last_error is not None else ""
        super().__init__(f"{worker} failed across all failover models ({' -> '.join(models_tried) or '(none)'}){detail}")


def _clean_str(val: Any) -> str: return val.strip() if isinstance(val, str) and val.strip() else ""
def _dedupe_strs(items: list[Any]) -> list[str]:
    seen: set[str] = set()
    return [c for raw in items if (c := _clean_str(raw)) and c not in seen and not seen.add(c)]  # type: ignore[func-returns-value]


def normalize_worker_failover(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize a worker's failover entry (max 2 deduplicated fallbacks + optional local net)."""
    data = raw if isinstance(raw, dict) else {}
    raw_fbs = data.get("fallbacks") if isinstance(data.get("fallbacks"), list) else []
    fallbacks = _dedupe_strs(raw_fbs)[:MAX_FALLBACKS]
    local_fb = _clean_str(data.get("local_fallback")) or None
    use_local = bool(data.get("use_local_fallback", False))
    return {"fallbacks": fallbacks, "local_fallback": local_fb, "use_local_fallback": use_local}


def _failover_path(board_root: Path | None) -> Path: return (board_root or Path("work_orders")) / "meta" / "failover.json"


def _read_failover_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return loaded if isinstance(loaded, dict) else {}

def load_failover_config(board_root: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load persisted failover config for lead_dev, coder, and reviewer."""
    saved = _read_failover_json(_failover_path(board_root))
    return {w: normalize_worker_failover(saved.get(w)) for w in FAILOVER_WORKERS}

def save_worker_failover(board_root: Path, worker: str, updates: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Validate and persist a single worker's failover chain into work_orders/meta/failover.json."""
    if worker not in FAILOVER_WORKERS:
        raise ValueError(f"Invalid failover worker: {worker!r} (expected one of {FAILOVER_WORKERS})")
    current = load_failover_config(board_root)
    merged = {**current[worker], **{k: updates[k] for k in ("fallbacks", "local_fallback", "use_local_fallback") if k in updates}}
    current[worker] = normalize_worker_failover(merged)
    path = _failover_path(board_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")
    return current


def build_failover_chain(worker: str, primary: str, board_root: Path | None) -> list[str]:
    """Return deduplicated [primary, *fallbacks[:2], local_fallback] execution order for worker."""
    base = [primary] if _clean_str(primary) else []
    if board_root is None or worker not in FAILOVER_WORKERS:
        return base
    cfg = load_failover_config(board_root).get(worker) or normalize_worker_failover(None)
    ordered: list[str] = [*base, *cfg["fallbacks"][:MAX_FALLBACKS]]
    if cfg["use_local_fallback"]:
        default_net = DEFAULT_REVIEWER_LOCAL_FALLBACK if worker == "reviewer" else DEFAULT_LOCAL_MODEL
        ordered.append(cfg["local_fallback"] or default_net)
    return _dedupe_strs(ordered)


def classify_failover_reason(exc: Exception) -> str | None:
    """Return failover reason on empty content, HTTP 429/5xx, timeout, or connection error; else None."""
    if isinstance(exc, urllib.error.HTTPError):
        return "HTTP 429" if exc.code == 429 else (f"HTTP {exc.code}" if 500 <= exc.code <= 599 else None)
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "timeout"
    if isinstance(exc, urllib.error.URLError):
        return "timeout" if isinstance(exc.reason, (TimeoutError, socket.timeout)) else "connection error"
    if isinstance(exc, (ConnectionError, http.client.HTTPException, OSError)):
        return "connection error"
    return "empty content" if isinstance(exc, ValueError) and "empty content" in str(exc).lower() else None


def _extract_coder_snippet(output: str, hints: tuple[str, ...], max_chars: int = 160) -> str:
    for raw in (output or "").splitlines():
        clean = " ".join(raw.split()).strip()
        if clean and any(h in clean.lower() for h in hints):
            redacted = redact_text(clean)
            return redacted[: max_chars - 3].rstrip() + "..." if len(redacted) > max_chars else redacted
    return ""


def classify_coder_provider_error(rc: int, output: str) -> str | None:
    """Classify Coder container timeouts first, then provider/connect/HTTP-400 errors."""
    if rc == 0:
        return None
    low = (output or "").lower()
    if rc == TIMEOUT_RC or "command timed out after" in low:
        return "timeout"
    if any(h in low for h in _CODER_CTX_HINTS):
        snip = _extract_coder_snippet(output, _CODER_CTX_HINTS)
        return f"HTTP 400 / ContextWindowExceededError: {snip}" if snip else "HTTP 400 / ContextWindowExceededError"
    if any(h in low for h in _CODER_400_HINTS):
        snip = _extract_coder_snippet(output, _CODER_400_HINTS)
        return f"HTTP 400: {snip}" if snip else "HTTP 400"
    for hints, label in _CODER_SIMPLE_HINTS:
        if any(h in low for h in hints):
            return label
    return None


def log_failover_hop(
    board_root: Path | None, order_id: str | None, worker_label: str,
    from_model: str, to_model: str, reason: str, *, slice_label: str | None = None,
) -> None:
    """Emit `[SYSTEM] (failover) <Worker>: <from> -> <to> (<reason>)` to the order turn log."""
    if board_root is not None and order_id:
        append_turn_log(board_root, order_id, "system", "failover", f"{worker_label}: {from_model} -> {to_model} ({reason})", slice_label=slice_label)


def _try_model_attempts(model: str, attempts: int, call_fn: Callable[[str], _T]) -> tuple[bool, _T | None, Exception | None, str | None]:
    last_err, last_reason = None, None
    for _ in range(attempts):
        try:
            with track_model_call(model):
                return True, call_fn(model), None, None
        except SystemPausedError:
            raise
        except Exception as exc:  # noqa: BLE001
            last_err, last_reason = exc, classify_failover_reason(exc)
    return False, None, last_err, last_reason


def run_with_failover(
    worker_label: str, chain: list[str], call_fn: Callable[[str], _T],
    *, board_root: Path | None = None, order_id: str | None = None,
    single_model_attempts: int = 1, slice_label: str | None = None,
) -> tuple[_T, str]:
    """Walk chain on failover-eligible errors, retry local standby on transient busy/503, else raise."""
    last_err, standby_model = None, None
    attempts = single_model_attempts if len(chain) == 1 else 1
    for idx, model in enumerate(chain):
        ok, res, err, reason = _try_model_attempts(model, attempts, call_fn)
        if ok:
            return res, model  # type: ignore[return-value]
        last_err = err
        if reason is None and err is not None:
            raise err
        if is_transient_local_error(err or reason, model=model, board_root=board_root):
            standby_model = model
        if idx + 1 < len(chain):
            log_failover_hop(board_root, order_id, worker_label, model, chain[idx + 1], reason or "error", slice_label=slice_label)
    if standby_model is not None:
        ok, res, sb_err = retry_local_standby(
            standby_model, lambda m: _try_model_attempts(m, 1, call_fn),
            board_root=board_root, order_id=order_id, slice_label=slice_label,
        )
        if ok:
            return res, standby_model  # type: ignore[return-value]
        last_err = sb_err or last_err
    raise FailoverExhaustedError(worker_label, chain, last_err) from last_err
