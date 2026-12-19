"""Thread-safe runtime tracker for active model and local model auto-swap state."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

_LOCK = threading.Lock()
_ACTIVE_MODEL: str | None = None
_LAST_LOCAL_MODEL: str | None = None
_SWITCHING_COUNT: int = 0
_SLICING_JOBS: dict[str, dict[str, Any]] = {}
_SLOT_PRIORITY = ("scroll", "lead_dev", "runner")
_WORKER_SLOTS: dict[str, list[tuple[str, dict[str, str]]]] = {}


def _clean_slot_entry(worker: str, target: str = "") -> dict[str, str]:
    return {"worker": worker.strip(), "target": target.strip()}


def is_local_model(model: str | None) -> bool:
    """Return True when a model alias targets a local inference endpoint."""
    low = (model or "").strip().lower()
    return bool(low) and (low.startswith("local-") or "ollama" in low or "llama" in low)


def set_active_model(model: str | None) -> None:
    """Record the most recently selected model without mutating loaded local GPU state."""
    clean = (model or "").strip()
    if not clean:
        return
    with _LOCK:
        global _ACTIVE_MODEL
        _ACTIVE_MODEL = clean


def get_runtime_model_state() -> dict[str, Any]:
    """Return {'active_model': str | None, 'switching_model': bool} for GET /api/state."""
    with _LOCK:
        return {"active_model": _ACTIVE_MODEL, "switching_model": _SWITCHING_COUNT > 0}


def set_active_worker(worker: str | None, target: str = "") -> None:
    """Set or clear the live runner worker slot ({'worker', 'target'}) atomically."""
    clean = (worker or "").strip() or None
    with _LOCK:
        if clean is None:
            _WORKER_SLOTS.pop("runner", None)
        else:
            _WORKER_SLOTS["runner"] = [("direct", _clean_slot_entry(clean, target))]


def get_active_worker() -> str | None:
    """Return the live runner worker HUD label, or None if idle."""
    with _LOCK:
        stack = _WORKER_SLOTS.get("runner")
        return stack[-1][1]["worker"] if stack else None


def get_active_worker_slot() -> dict[str, str] | None:
    """Return highest-priority active {worker, target} slot (scroll > lead_dev > runner)."""
    with _LOCK:
        for slot in _SLOT_PRIORITY:
            stack = _WORKER_SLOTS.get(slot)
            if stack:
                return dict(stack[-1][1])
    return None


def clear_all_worker_slots() -> None:
    """Clear all active worker slots (used by global pause kill-switch)."""
    with _LOCK:
        _WORKER_SLOTS.clear()


def _pop_worker_slot(slot: str, tok: str) -> None:
    with _LOCK:
        remaining = [item for item in _WORKER_SLOTS.get(slot, ()) if item[0] != tok]
        if remaining:
            _WORKER_SLOTS[slot] = remaining
        else:
            _WORKER_SLOTS.pop(slot, None)


@contextmanager
def track_worker_slot(slot: str, worker: str, target: str = "") -> Iterator[None]:
    """Bind an atomic {worker, target} entry to a named slot and always clear it on exit."""
    tok = uuid.uuid4().hex[:8]
    with _LOCK:
        _WORKER_SLOTS.setdefault(slot, []).append((tok, _clean_slot_entry(worker, target)))
    try:
        yield
    finally:
        _pop_worker_slot(slot, tok)


def reset_runtime_model_state() -> None:
    """Reset runtime active/switching state (for deterministic tests)."""
    with _LOCK:
        global _ACTIVE_MODEL, _LAST_LOCAL_MODEL, _SWITCHING_COUNT
        _ACTIVE_MODEL = None
        _LAST_LOCAL_MODEL = None
        _SWITCHING_COUNT = 0
        _SLICING_JOBS.clear()
        _WORKER_SLOTS.clear()


def get_slicing_jobs() -> list[dict[str, Any]]:
    """Return a snapshot of in-flight Lead Dev slicing jobs for GET /api/state."""
    with _LOCK:
        return [dict(job) for job in _SLICING_JOBS.values()]


@contextmanager
def track_slicing_job(
    title: str, project: str, started_at: datetime | None = None, active_since: float | None = None
) -> Iterator[dict[str, Any]]:
    """Register an in-flight Lead Dev slicing job and always clear it on exit."""
    job_id = uuid.uuid4().hex[:8]
    ts = started_at or datetime.now(UTC)
    proj = (project or "general").strip() or "general"
    entry: dict[str, Any] = {
        "id": job_id,
        "title": title.strip() or "Scroll Spec",
        "project": proj,
        "started_at": ts.isoformat(),
        "active_since": ts.timestamp() if active_since is None else active_since,
    }
    with _LOCK:
        _SLICING_JOBS[job_id] = entry
        _WORKER_SLOTS.setdefault("lead_dev", []).append((job_id, _clean_slot_entry("Lead Dev", f"Slicing {proj}")))
    try:
        yield entry
    finally:
        with _LOCK:
            _SLICING_JOBS.pop(job_id, None)
        _pop_worker_slot("lead_dev", job_id)


@contextmanager
def track_model_call(model: str | None) -> Iterator[None]:
    """Track a worker/Scroll inference call; set switching_model when local model changes."""
    clean = (model or "").strip()
    if not clean:
        yield
        return
    local = is_local_model(clean)
    switched = False
    with _LOCK:
        global _ACTIVE_MODEL, _LAST_LOCAL_MODEL, _SWITCHING_COUNT
        if local and _LAST_LOCAL_MODEL is not None and clean != _LAST_LOCAL_MODEL:
            _SWITCHING_COUNT += 1
            switched = True
        else:
            _ACTIVE_MODEL = clean
    try:
        yield
    finally:
        with _LOCK:
            if switched:
                _SWITCHING_COUNT = max(0, _SWITCHING_COUNT - 1)
            _ACTIVE_MODEL = clean
            if local:
                _LAST_LOCAL_MODEL = clean
