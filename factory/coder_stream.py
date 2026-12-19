"""Streaming Popen subprocess runner with malformed tool-call and idle-stall early aborts."""

from __future__ import annotations

import codecs
import os
import selectors
import subprocess
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from factory.coder_stall import ZeroEditStallTracker
from factory.coder_timeout import (
    TIMEOUT_RC,
    format_early_abort_output,
    format_stream_timeout_output,
    is_malformed_tool_call_line,
)
from factory.thrash_tracker import TestRunThrashTracker

__all__ = ["extract_container_name", "stream_subprocess"]


@dataclass
class _StreamState:
    last_activity: float
    zero_edit: ZeroEditStallTracker
    chunks: list[str] = field(default_factory=list)
    pending: str = ""
    malformed_hits: int = 0
    thrash: TestRunThrashTracker = field(default_factory=TestRunThrashTracker)
    decoder: codecs.IncrementalDecoder = field(default_factory=lambda: codecs.getincrementaldecoder("utf-8")(errors="replace"))


def extract_container_name(cmd: list[str]) -> str | None:
    """Extract the `--name <container>` value from a `docker run` command."""
    if len(cmd) >= 2 and cmd[0] == "docker" and cmd[1] == "run" and "--name" in cmd:
        idx = cmd.index("--name")
        return cmd[idx + 1] if idx + 1 < len(cmd) else None
    return None


def _consume_bytes(state: _StreamState, data: bytes, now: float) -> None:
    state.last_activity = now
    text = state.decoder.decode(data)
    if not text:
        return
    state.chunks.append(text)
    combined = state.pending + text
    if "\n" not in combined and "\r" not in combined:
        state.pending = combined
        return
    lines = combined.splitlines(keepends=True)
    state.pending = "" if lines[-1].endswith(("\n", "\r")) else lines.pop()
    state.malformed_hits += sum(1 for ln in lines if is_malformed_tool_call_line(ln))
    for ln in lines:
        state.thrash.observe_line(ln)
        state.zero_edit.observe_line(ln)


def _flush_eof(state: _StreamState) -> None:
    tail = state.decoder.decode(b"", final=True)
    if tail:
        state.chunks.append(tail)
        state.pending += tail
    if state.pending and is_malformed_tool_call_line(state.pending):
        state.malformed_hits += 1
    if state.pending:
        state.thrash.observe_line(state.pending)
        state.zero_edit.observe_line(state.pending)
    state.pending = ""


def _early_abort_msg(
    state: _StreamState, malformed_limit: int, thrash_limit: int, container: str | None,
    *, now: float = 0.0, stall_abort_s: float = 0.0,
) -> str | None:
    if malformed_limit > 0 and state.malformed_hits >= malformed_limit:
        reason = f"repeated malformed tool-call loop ({state.malformed_hits} occurrences) — reissue smaller, complete tool calls"
        return format_early_abort_output(reason, "".join(state.chunks), container)
    if thrash_limit > 0 and state.thrash.non_shrinking_runs >= thrash_limit:
        reason = f"in-session test failure thrash ({state.thrash.non_shrinking_runs} non-shrinking test runs) — aborting early to retry with fresh context"
        return format_early_abort_output(reason, "".join(state.chunks), container)
    if (stall_reason := state.zero_edit.check_abort_reason(now, stall_abort_s)) is not None:
        return format_early_abort_output(stall_reason, "".join(state.chunks), container)
    return None


def _check_deadlines(
    now: float, deadline: float, state: _StreamState,
    timeout_s: float, stall_s: float, stall_abort_s: float, container: str | None,
) -> tuple[str | None, float]:
    remaining_total = deadline - now
    if remaining_total <= 0:
        return format_stream_timeout_output(timeout_s, "".join(state.chunks), container), 0.0
    if (stall_reason := state.zero_edit.check_abort_reason(now, stall_abort_s)) is not None:
        return format_early_abort_output(stall_reason, "".join(state.chunks), container), 0.0
    wait_s = remaining_total
    if stall_s > 0:
        remaining_stall = (state.last_activity + stall_s) - now
        if remaining_stall <= 0:
            return format_early_abort_output(f"idle stall detected (no output for {stall_s:g}s)", "".join(state.chunks), container), 0.0
        wait_s = min(wait_s, remaining_stall)
    if (ze_wait := state.zero_edit.remaining_wait(now, stall_abort_s)) is not None:
        wait_s = min(wait_s, ze_wait)
    return None, wait_s


def _terminate_proc(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    with suppress(OSError):
        proc.terminate()
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        with suppress(OSError):
            proc.kill()
        with suppress(OSError, subprocess.TimeoutExpired):
            proc.wait(timeout=2)


def _abort_run(
    proc: subprocess.Popen[bytes], container: str | None,
    kill_fn: Callable[[str | None], None], message: str,
) -> tuple[int, str]:
    kill_fn(container)
    _terminate_proc(proc)
    return TIMEOUT_RC, message


def _finish_proc(
    proc: subprocess.Popen[bytes], deadline: float, timeout_s: float,
    captured: str, container: str | None, kill_fn: Callable[[str | None], None],
) -> tuple[int, str]:
    try:
        rc = proc.wait(timeout=max(0.1, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        msg = format_stream_timeout_output(timeout_s, captured, container)
        return _abort_run(proc, container, kill_fn, msg)
    return rc, captured.strip()


def _stream_loop(
    proc: subprocess.Popen[bytes], *, cwd: Path, timeout_s: float, stall_s: float, stall_abort_s: float,
    malformed_limit: int, thrash_limit: int, container: str | None,
    kill_fn: Callable[[str | None], None],
) -> tuple[int, str]:
    now = time.monotonic()
    deadline = now + timeout_s
    if proc.stdout is None:
        return _finish_proc(proc, deadline, timeout_s, "", container, kill_fn)
    state, fd = _StreamState(last_activity=now, zero_edit=ZeroEditStallTracker(start_ts=now, cwd=cwd)), proc.stdout.fileno()
    with selectors.DefaultSelector() as sel:
        sel.register(fd, selectors.EVENT_READ)
        while True:
            cur = time.monotonic()
            abort_msg, wait_s = _check_deadlines(cur, deadline, state, timeout_s, stall_s, stall_abort_s, container)
            if abort_msg is not None:
                return _abort_run(proc, container, kill_fn, abort_msg)
            if not sel.select(timeout=wait_s):
                continue
            data = os.read(fd, 4096)
            if not data:
                break
            now_read = time.monotonic()
            _consume_bytes(state, data, now_read)
            if (early_msg := _early_abort_msg(state, malformed_limit, thrash_limit, container, now=now_read, stall_abort_s=stall_abort_s)) is not None:
                return _abort_run(proc, container, kill_fn, early_msg)
    _flush_eof(state)
    if (early_msg := _early_abort_msg(state, malformed_limit, thrash_limit, container, now=time.monotonic(), stall_abort_s=stall_abort_s)) is not None:
        return _abort_run(proc, container, kill_fn, early_msg)
    return _finish_proc(proc, deadline, timeout_s, "".join(state.chunks), container, kill_fn)


def stream_subprocess(
    cmd: list[str], cwd: Path, *, timeout_s: float, stall_s: float, malformed_limit: int, container: str | None,
    kill_fn: Callable[[str | None], None], thrash_limit: int = 0, stall_abort_s: float = 0.0,
    popen_cls: Callable[..., subprocess.Popen[bytes]] = subprocess.Popen,
) -> tuple[int, str]:
    """Run cmd via streaming Popen with hard timeout, idle stall, malformed-call, thrash, and zero-edit guards."""
    proc = popen_cls(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        return _stream_loop(
            proc, cwd=cwd, timeout_s=timeout_s, stall_s=stall_s, stall_abort_s=stall_abort_s,
            malformed_limit=malformed_limit, thrash_limit=thrash_limit, container=container, kill_fn=kill_fn,
        )
    finally:
        if proc.stdout is not None:
            with suppress(OSError):
                proc.stdout.close()
        if proc.poll() is None:
            _terminate_proc(proc)
