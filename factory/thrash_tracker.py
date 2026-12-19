"""Per-run test failure thrash tracker for streaming Coder sessions."""

from __future__ import annotations

import re
from dataclasses import dataclass

from factory.coder_timeout import strip_ansi

_PYTEST_SUMMARY_FRAME_RE = re.compile(
    r"(?:^={2,}\s*.*\s*={2,}$|\bin\s+\d+(?:\.\d+)?s\s*(?:={2,})?$)",
    re.IGNORECASE,
)
_PYTEST_OUTCOME_RE = re.compile(r"\b(\d+)\s+(failed|error|errors|passed)\b", re.IGNORECASE)
_NODE_CASE_FAIL_RE = re.compile(r"^\s*(?:✖|×|not ok \d+\b)")
_NODE_FAIL_SUMMARY_RE = re.compile(r"^\s*(?:ℹ|#)\s*fail\s+(\d+)\b", re.IGNORECASE)


def parse_pytest_summary_failures(clean: str) -> int | None:
    """Return failing test count from a completed pytest summary line, or None if not a summary."""
    if not _PYTEST_SUMMARY_FRAME_RE.search(clean):
        return None
    matches = _PYTEST_OUTCOME_RE.findall(clean)
    if not matches:
        return None
    fail_count = sum(int(n) for n, kind in matches if kind.lower() in ("failed", "error", "errors"))
    pass_count = sum(int(n) for n, kind in matches if kind.lower() == "passed")
    if fail_count > 0 or pass_count > 0:
        return fail_count
    return None


@dataclass
class TestRunThrashTracker:
    """Track consecutive non-shrinking failed test runs within a single Coder session."""

    __test__ = False
    non_shrinking_runs: int = 0
    best_fail_count: int | None = None
    _in_node_run: bool = False

    def _parse_run_fail_count(self, line: str) -> int | None:
        clean = strip_ansi(line).strip()
        if not clean:
            return None
        if (pytest_fails := parse_pytest_summary_failures(clean)) is not None:
            self._in_node_run = False
            return pytest_fails
        if _NODE_CASE_FAIL_RE.match(clean):
            self._in_node_run = True
            return None
        if (node_summary := _NODE_FAIL_SUMMARY_RE.match(clean)) is not None:
            self._in_node_run = False
            return int(node_summary.group(1))
        if "ERR_TEST_FAILURE" in clean and not self._in_node_run:
            return 1
        return None

    def observe_line(self, line: str) -> int:
        """Observe one output line; return 1 if a failing run completed, else 0."""
        fail_count = self._parse_run_fail_count(line)
        if fail_count is None:
            return 0
        if fail_count == 0:
            self.non_shrinking_runs = 0
            self.best_fail_count = None
            return 0
        if self.best_fail_count is None or fail_count < self.best_fail_count:
            self.best_fail_count = fail_count
            self.non_shrinking_runs = 1
            return 1
        self.non_shrinking_runs += 1
        return 1
