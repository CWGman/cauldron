"""Coder timeout bounds, ANSI cleanup, partial-stdout diagnosis, and reasoning-effort config."""

from __future__ import annotations

import os
import re
import subprocess

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
TIMEOUT_RC = 124
DEFAULT_CODER_TIMEOUT_S = 900
MIN_CODER_TIMEOUT_S = 60
MAX_CODER_TIMEOUT_S = 3600
DEFAULT_CODER_STALL_S = 300
MIN_CODER_STALL_S = 60
MAX_CODER_STALL_S = 900
MALFORMED_CALL_LIMIT = 3
THRASH_FAIL_LIMIT = 4
_FAILED_SUMMARY_RE = re.compile(r"(?:^FAILED(?:\s|$|\()|={2,}\s*\d+\s+failed\b)")
MALFORMED_TOOL_CALL_PATTERNS = (
    "reissue the call with complete arguments",
    "invalid tool call",
)
TIMEOUT_DIAGNOSIS_MAX_CHARS = 1500
TIMEOUT_DIAGNOSIS_HEADER = "## Previous Attempt Diagnosis (Timed Out Before Finishing)"
from factory.coder_reasoning import (
    VALID_REASONING_EFFORTS,
    resolve_coder_reasoning_budget,
    resolve_coder_reasoning_effort,
)

__all__ = [
    "DEFAULT_CODER_STALL_S",
    "DEFAULT_CODER_TIMEOUT_S",
    "MALFORMED_CALL_LIMIT",
    "MALFORMED_TOOL_CALL_PATTERNS",
    "MAX_CODER_STALL_S",
    "MAX_CODER_TIMEOUT_S",
    "MIN_CODER_STALL_S",
    "MIN_CODER_TIMEOUT_S",
    "THRASH_FAIL_LIMIT",
    "TIMEOUT_DIAGNOSIS_HEADER",
    "TIMEOUT_DIAGNOSIS_MAX_CHARS",
    "TIMEOUT_RC",
    "VALID_REASONING_EFFORTS",
    "append_timeout_diagnosis",
    "extract_timeout_diagnosis",
    "format_early_abort_output",
    "format_stream_timeout_output",
    "format_timeout_log_summary",
    "format_timeout_output",
    "is_malformed_tool_call_line",
    "is_test_failure_line",
    "resolve_coder_reasoning_budget",
    "resolve_coder_reasoning_effort",
    "resolve_coder_stall_s",
    "resolve_coder_timeout_s",
    "strip_ansi",
]


def strip_ansi(text: str) -> str:
    """Remove ANSI terminal escape sequences from captured subprocess output."""
    return _ANSI_RE.sub("", text)


def resolve_coder_timeout_s() -> int:
    """Resolve Coder timeout from CAULDRON_CODER_TIMEOUT_S with safe int parsing and bounds."""
    raw = os.environ.get("CAULDRON_CODER_TIMEOUT_S", "").strip()
    if not raw:
        return DEFAULT_CODER_TIMEOUT_S
    try:
        parsed = int(raw)
    except ValueError:
        return DEFAULT_CODER_TIMEOUT_S
    return max(MIN_CODER_TIMEOUT_S, min(MAX_CODER_TIMEOUT_S, parsed))


def resolve_coder_stall_s() -> int:
    """Resolve idle stall limit from CAULDRON_CODER_STALL_S (0 disables; else 60..900)."""
    raw = os.environ.get("CAULDRON_CODER_STALL_S", "").strip()
    if not raw:
        return DEFAULT_CODER_STALL_S
    try:
        parsed = int(raw)
    except ValueError:
        return DEFAULT_CODER_STALL_S
    if parsed == 0:
        return 0
    return max(MIN_CODER_STALL_S, min(MAX_CODER_STALL_S, parsed))


def is_malformed_tool_call_line(line: str) -> bool:
    """Return True if a live output line matches OpenCode malformed tool-call rejections."""
    lowered = strip_ansi(line).lower()
    return any(pattern in lowered for pattern in MALFORMED_TOOL_CALL_PATTERNS)


def is_test_failure_line(line: str) -> bool:
    """Return True when a live output line matches failing test signatures (ERR_TEST_FAILURE / FAILED)."""
    clean = strip_ansi(line).strip()
    if not clean:
        return False
    return "ERR_TEST_FAILURE" in clean or bool(_FAILED_SUMMARY_RE.search(clean))


def format_timeout_log_summary(out: str, max_chars: int = 600) -> str:
    """Return a tail-first timeout/abort summary preserving the header line within max_chars."""
    clean = strip_ansi(out).strip()
    if len(clean) <= max_chars:
        return clean
    first, sep, rest = clean.partition("\n")
    if sep and first.startswith(("Command timed out after ", "Early abort:")):
        prefix = f"{first}\n...\n"
        budget = max_chars - len(prefix)
        if budget > 40:
            return prefix + rest[-budget:]
    return clean[-max_chars:]


def _decode_stream(stream: str | bytes | None) -> str:
    if isinstance(stream, bytes):
        return stream.decode("utf-8", errors="replace").strip()
    return (stream or "").strip()


def format_timeout_output(
    exc: subprocess.TimeoutExpired, timeout_s: int, container_name: str | None
) -> str:
    """Capture ANSI-stripped partial stdout (plus stderr fallback) emitted before container kill."""
    suffix = f" (killed container {container_name})" if container_name else ""
    parts = [f"Command timed out after {timeout_s}s{suffix}"]
    stdout_text = strip_ansi(_decode_stream(exc.stdout)).strip()
    stderr_text = strip_ansi(_decode_stream(exc.stderr)).strip()
    if stderr_text and not stdout_text:
        parts.append(stderr_text)
    elif stdout_text:
        if stderr_text:
            parts.append(stderr_text[-400:])
        parts.append(stdout_text)
    return "\n".join(parts)


def format_stream_timeout_output(
    timeout_s: float, captured: str, container_name: str | None
) -> str:
    """Format a hard-timeout result with ANSI-stripped partial output from streaming capture."""
    suffix = f" (killed container {container_name})" if container_name else ""
    header = f"Command timed out after {timeout_s:g}s{suffix}"
    body = strip_ansi(captured).strip()
    return f"{header}\n{body}" if body else header


def format_early_abort_output(
    reason: str, captured: str, container_name: str | None
) -> str:
    """Format an early-abort diagnosis header plus ANSI-stripped tail excerpt."""
    suffix = f" (killed container {container_name})" if container_name else ""
    header = f"Early abort: {reason}{suffix}"
    body = strip_ansi(captured).strip()
    return f"{header}\n{body[-TIMEOUT_DIAGNOSIS_MAX_CHARS:]}" if body else header


def extract_timeout_diagnosis(raw_out: str, max_chars: int = TIMEOUT_DIAGNOSIS_MAX_CHARS) -> str:
    """Extract the last ~1500 ANSI-stripped chars of partial stdout as a retry diagnosis section."""
    clean = strip_ansi(raw_out).strip()
    if clean.startswith("Command timed out after "):
        _, _, clean = clean.partition("\n")
        clean = clean.strip()
    if not clean:
        return ""
    snippet = clean[-max_chars:].strip()
    return f"{TIMEOUT_DIAGNOSIS_HEADER}\n{snippet}"


def append_timeout_diagnosis(feedback: str, diagnosis: str) -> str:
    """Append a timeout diagnosis block to next-turn retry feedback without duplicating it."""
    if not diagnosis:
        return feedback
    if not feedback:
        return diagnosis
    if diagnosis in feedback:
        return feedback
    return f"{feedback}\n\n{diagnosis}"
