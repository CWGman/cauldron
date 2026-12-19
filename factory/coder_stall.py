"""Early-stall zero-edit read-only/missing-file loop detector for streaming Coder sessions."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from factory.coder_timeout import strip_ansi

DEFAULT_STALL_ABORT_S = 180
MIN_STALL_ABORT_S = 30
MAX_STALL_ABORT_S = 900
ZERO_EDIT_REPEAT_LIMIT = 3

_EDIT_SIGNAL_RE = re.compile(
    r"(?:\b(?:apply_patch|write_file|edit_file|replace_file|create_file|multi_edit)\b"
    r"|^\s*(?:wrote|created|updated|edited|patched|modifying|writing)\s+\S+)",
    re.IGNORECASE,
)
_MISSING_FILE_RE = re.compile(
    r"(?:\benoent\b|no such file or directory|filenotfounderror|cannot find module"
    r"|does not exist|file not found|path not found|cannot open\b)",
    re.IGNORECASE,
)
_READ_ONLY_RE = re.compile(
    r"(?:^\s*(?:read|view|glob|grep|ls|cat|find|rg|list_dir|read_file|view_file)\b"
    r"|\btool:\s*(?:read|glob|grep|list|view)\b)",
    re.IGNORECASE,
)
_WS_RE = re.compile(r"\s+")

__all__ = [
    "DEFAULT_STALL_ABORT_S",
    "MAX_STALL_ABORT_S",
    "MIN_STALL_ABORT_S",
    "ZERO_EDIT_REPEAT_LIMIT",
    "ZeroEditStallTracker",
    "resolve_stall_abort_s",
]


def resolve_stall_abort_s() -> int:
    """Resolve zero-edit stall abort threshold from CAULDRON_STALL_ABORT_S (0 disables; else 30..900)."""
    raw = os.environ.get("CAULDRON_STALL_ABORT_S", "").strip()
    if not raw:
        return DEFAULT_STALL_ABORT_S
    try:
        parsed = int(raw)
    except ValueError:
        return DEFAULT_STALL_ABORT_S
    if parsed == 0:
        return 0
    return max(MIN_STALL_ABORT_S, min(MAX_STALL_ABORT_S, parsed))


def _worktree_signature(cwd: Path | None) -> str | None:
    if cwd is None or not (cwd / ".git").exists():
        return None
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain", "-uall"],
            cwd=cwd, capture_output=True, text=True, timeout=2, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout if proc.returncode == 0 else None


def _extract_loop_key(line: str) -> str:
    clean = _WS_RE.sub(" ", strip_ansi(line)).strip()
    if not clean:
        return ""
    if _MISSING_FILE_RE.search(clean) or _READ_ONLY_RE.search(clean):
        return clean.lower()[:120]
    return ""


@dataclass
class ZeroEditStallTracker:
    """Track zero-edit sessions repeating read-only or missing-file loops past stall_abort_s."""

    start_ts: float
    cwd: Path | None = None
    repeat_limit: int = ZERO_EDIT_REPEAT_LIMIT
    has_edits: bool = False
    _initial_wt: str | None = field(default=None, init=False)
    _loop_counts: dict[str, int] = field(default_factory=dict, init=False)
    _top_key: str = field(default="", init=False)
    _max_repeat: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        self._initial_wt = _worktree_signature(self.cwd)

    def observe_line(self, line: str) -> None:
        """Inspect one output line for edit progress or repeated read-only/missing-file loops."""
        if self.has_edits:
            return
        clean = strip_ansi(line).strip()
        if not clean:
            return
        if _EDIT_SIGNAL_RE.search(clean):
            self.has_edits = True
            return
        if key := _extract_loop_key(clean):
            count = self._loop_counts.get(key, 0) + 1
            self._loop_counts[key] = count
            if count > self._max_repeat:
                self._max_repeat = count
                self._top_key = key

    def _worktree_changed(self) -> bool:
        if self._initial_wt is None:
            return False
        current = _worktree_signature(self.cwd)
        if current is not None and current != self._initial_wt:
            self.has_edits = True
            return True
        return False

    def remaining_wait(self, now: float, stall_abort_s: float) -> float | None:
        """Return seconds until zero-edit abort deadline if a loop is active, else None."""
        if stall_abort_s <= 0 or self.has_edits or self._max_repeat < self.repeat_limit:
            return None
        return max(0.0, (self.start_ts + stall_abort_s) - now)

    def check_abort_reason(self, now: float, stall_abort_s: float) -> str | None:
        """Return an early-abort reason when zero edits and a repeated loop exceed stall_abort_s."""
        if stall_abort_s <= 0 or self.has_edits or self._max_repeat < self.repeat_limit:
            return None
        elapsed = now - self.start_ts
        if elapsed < stall_abort_s or self._worktree_changed():
            return None
        return (
            f"zero-edit stall loop ({self._max_repeat}x repeated read-only/missing-file "
            f"output over {elapsed:.0f}s: {self._top_key[:80]})"
        )
