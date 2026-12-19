"""Global persistent pause state, active HTTP/container registry, and hard-abort controls."""

from __future__ import annotations

import http.client
import socket
import threading
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from factory.sandbox import kill_sandbox_container

PAUSED_ERROR_MSG = "System is paused. Toggle Pause: OFF in the top bar to resume."
PAUSE_FILENAME = "paused"
LEGACY_PAUSE_FILENAME = "PAUSE"

_REAL_URLOPEN = urllib.request.urlopen
_LOCK = threading.Lock()
_ACTIVE_CONNS: set[Any] = set()
_ACTIVE_CONTAINERS: set[str] = set()
_ABORT_HOOKS: set[Callable[[], Any]] = set()


class SystemPausedError(RuntimeError):
    """Raised when work is blocked or aborted because global Pause: ON is active."""

    status_code = 409


def pause_file_path(board_root: Path) -> Path:
    """Return the primary persistent pause sentinel file (work_orders/meta/paused)."""
    return board_root / "meta" / PAUSE_FILENAME


def is_paused(board_root: Path | None) -> bool:
    """Return True when the persistent pause sentinel exists on disk."""
    if board_root is None:
        return False
    meta = board_root / "meta"
    return (meta / PAUSE_FILENAME).exists() or (meta / LEGACY_PAUSE_FILENAME).exists()


def ensure_not_paused(board_root: Path | None) -> None:
    """Raise SystemPausedError (HTTP 409) if the board is currently paused."""
    if is_paused(board_root):
        raise SystemPausedError(PAUSED_ERROR_MSG)


def set_paused(board_root: Path, paused: bool) -> bool:
    """Persist global pause state; when turning ON, immediately abort all active work."""
    meta = board_root / "meta"
    meta.mkdir(parents=True, exist_ok=True)
    primary, legacy = meta / PAUSE_FILENAME, meta / LEGACY_PAUSE_FILENAME
    if paused:
        primary.write_text("paused\n", encoding="utf-8")
        legacy.touch()
        abort_all_active()
        return True
    for sentinel in (primary, legacy):
        if sentinel.exists():
            sentinel.unlink()
    return False


def register_connection(conn: Any) -> None:
    with _LOCK:
        _ACTIVE_CONNS.add(conn)


def unregister_connection(conn: Any) -> None:
    with _LOCK:
        _ACTIVE_CONNS.discard(conn)


@contextmanager
def track_sandbox_container(container_name: str | None) -> Iterator[None]:
    """Track an active Docker sandbox container so Pause: ON can kill it immediately."""
    if not container_name:
        yield
        return
    with _LOCK:
        _ACTIVE_CONTAINERS.add(container_name)
    try:
        yield
    finally:
        with _LOCK:
            _ACTIVE_CONTAINERS.discard(container_name)


@contextmanager
def track_abort_hook(hook: Callable[[], Any]) -> Iterator[None]:
    """Register a custom callback invoked immediately when Pause: ON triggers."""
    with _LOCK:
        _ABORT_HOOKS.add(hook)
    try:
        yield
    finally:
        with _LOCK:
            _ABORT_HOOKS.discard(hook)


def _close_connection(conn: Any) -> None:
    sock = getattr(conn, "sock", None)
    if sock is not None:
        with suppress(OSError):
            sock.shutdown(socket.SHUT_RDWR)
    with suppress(Exception):
        conn.close()


def kill_active_containers() -> int:
    """Kill and clear all currently tracked active Docker sandbox containers."""
    with _LOCK:
        containers = list(_ACTIVE_CONTAINERS)
        _ACTIVE_CONTAINERS.clear()
    for name in containers:
        kill_sandbox_container(name)
    return len(containers)


def abort_all_active() -> dict[str, int]:
    """Immediately close active LLM sockets, kill active sandbox containers, and run abort hooks."""
    with _LOCK:
        conns = list(_ACTIVE_CONNS)
        containers = list(_ACTIVE_CONTAINERS)
        hooks = list(_ABORT_HOOKS)
        _ACTIVE_CONNS.clear()
        _ACTIVE_CONTAINERS.clear()
    for conn in conns:
        _close_connection(conn)
    for name in containers:
        kill_sandbox_container(name)
    for hook in hooks:
        with suppress(Exception):
            hook()
    return {"connections": len(conns), "containers": len(containers), "hooks": len(hooks)}


class _AbortableHTTPConnection(http.client.HTTPConnection):
    def connect(self) -> None:
        super().connect()
        register_connection(self)

    def close(self) -> None:
        unregister_connection(self)
        super().close()


class _AbortableHTTPSConnection(http.client.HTTPSConnection):
    def connect(self) -> None:
        super().connect()
        register_connection(self)

    def close(self) -> None:
        unregister_connection(self)
        super().close()


class _AbortableHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req: urllib.request.Request) -> Any:
        return self.do_open(_AbortableHTTPConnection, req)


class _AbortableHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req: urllib.request.Request) -> Any:
        return self.do_open(_AbortableHTTPSConnection, req)


_ABORTABLE_OPENER = urllib.request.build_opener(_AbortableHTTPHandler(), _AbortableHTTPSHandler())


@contextmanager
def urlopen_abortable(
    req: urllib.request.Request,
    *,
    timeout: float = 300.0,
    urlopen_fn: Any = _REAL_URLOPEN,
    board_root: Path | None = None,
) -> Iterator[Any]:
    """Open an HTTP request tracked in the pause registry so Pause: ON aborts it immediately."""
    ensure_not_paused(board_root)
    try:
        ctx = _ABORTABLE_OPENER.open(req, timeout=timeout) if urlopen_fn is _REAL_URLOPEN else urlopen_fn(req, timeout=timeout)
    except (OSError, http.client.HTTPException) as exc:
        if is_paused(board_root):
            raise SystemPausedError(PAUSED_ERROR_MSG) from exc
        raise
    with ctx as resp:
        register_connection(resp)
        try:
            yield resp
        except (OSError, http.client.HTTPException) as exc:
            if is_paused(board_root):
                raise SystemPausedError(PAUSED_ERROR_MSG) from exc
            raise
        finally:
            unregister_connection(resp)
