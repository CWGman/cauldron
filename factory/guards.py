"""Behavioral circuit breakers for the local Coder harness."""

import hashlib
import re
from dataclasses import dataclass, field
from typing import Literal

GuardAction = Literal["ok", "nudge", "abort"]
_EPHEMERAL_PORT_RE = re.compile(r"(https?://(?:127\.0\.0\.1|localhost)):\d+")


def _digest(text: str) -> str:
    """Return a compact SHA-256 hex fingerprint for normalized comparison."""
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def _normalize_preview_error(error_msg: str) -> str:
    """Normalize ephemeral localhost ports so repeated preview failures match."""
    return _EPHEMERAL_PORT_RE.sub(r"\1:<PORT>", error_msg).strip()


@dataclass
class ToolLoopGuard:
    """Detect repeated identical tool calls; nudge once, then hard-abort."""

    max_repeats: int = 3
    _last_sig: tuple[str, str, str] | None = field(default=None, init=False)
    _streak: int = field(default=0, init=False)
    _nudged: bool = field(default=False, init=False)

    def record(self, tool_name: str, target_path: str, args: str = "") -> GuardAction:
        """Record a tool call and return 'ok', 'nudge', or 'abort'."""
        sig = (tool_name.strip(), target_path.strip(), _digest(args))
        if sig == self._last_sig:
            self._streak += 1
        else:
            self._last_sig = sig
            self._streak = 1

        if self._streak < self.max_repeats:
            return "ok"
        if not self._nudged:
            self._nudged = True
            return "nudge"
        return "abort"


@dataclass
class NoProgressGuard:
    """Detect stalled gate retries (identical diffs) and repeated preview_gate failures."""

    max_stalls: int = 2
    max_preview_repeats: int = 2
    _last_diff_hash: str | None = field(default=None, init=False)
    _stalls: int = field(default=0, init=False)
    _last_preview_hash: str | None = field(default=None, init=False)
    _preview_repeats: int = field(default=0, init=False)

    def record_diff(self, git_diff: str) -> bool:
        """Record current git diff; return True if stalled past max_stalls."""
        diff_hash = _digest(git_diff)
        if diff_hash == self._last_diff_hash:
            self._stalls += 1
        else:
            self._last_diff_hash = diff_hash
            self._stalls = 0
        return self._stalls >= self.max_stalls

    def record_preview_error(self, error_msg: str) -> bool:
        """Record a preview_gate failure; return True after max_preview_repeats identical errors."""
        err_hash = _digest(_normalize_preview_error(error_msg))
        if err_hash == self._last_preview_hash:
            self._preview_repeats += 1
        else:
            self._last_preview_hash = err_hash
            self._preview_repeats = 1
        return self._preview_repeats >= self.max_preview_repeats

    def reset_preview_error(self) -> None:
        """Clear consecutive preview_gate failure streak after a pass."""
        self._last_preview_hash = None
        self._preview_repeats = 0
