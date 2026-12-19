"""Spec change classification helpers (fresh vs. incremental & repo-state-only diffs)."""

from __future__ import annotations

import re
from difflib import SequenceMatcher

FRESH_SPEC_DIFF_RATIO = 0.55
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")

__all__ = [
    "FRESH_SPEC_DIFF_RATIO",
    "detect_spec_mode",
    "is_repo_state_only_diff",
]


def _top_level_title(markdown: str) -> str | None:
    for line in markdown.splitlines():
        stripped = line.strip()
        if stripped.startswith("# ") and not stripped.startswith("##"):
            return " ".join(stripped[2:].lower().split())
    return None


def detect_spec_mode(existing_spec: str | None, incoming_spec: str) -> str:
    """Return 'fresh' for a new or rewritten spec, else 'incremental'."""
    if not existing_spec or not existing_spec.strip():
        return "fresh"
    old_title, new_title = _top_level_title(existing_spec), _top_level_title(incoming_spec)
    if old_title and new_title and old_title != new_title:
        return "fresh"
    old_lines = [" ".join(ln.split()) for ln in existing_spec.splitlines() if ln.strip()]
    new_lines = [" ".join(ln.split()) for ln in incoming_spec.splitlines() if ln.strip()]
    if not old_lines or not new_lines:
        return "fresh"
    change_ratio = 1.0 - SequenceMatcher(None, old_lines, new_lines).ratio()
    return "fresh" if change_ratio >= FRESH_SPEC_DIFF_RATIO else "incremental"


def _is_context_heading(stripped: str) -> bool:
    return stripped.lower().startswith(("## 1.", "## context & repo state"))


def _section_one_bounds(markdown: str) -> tuple[int, int] | None:
    """Return 1-based (sec1_line, sec2_line) for '## 1.' / '## Context & Repo State' up to next '## '."""
    sec1 = 0
    lines = markdown.splitlines()
    for idx, ln in enumerate(lines, start=1):
        stripped = ln.strip()
        if not sec1 and _is_context_heading(stripped):
            sec1 = idx
        elif sec1 and stripped.startswith("## "):
            return sec1, idx
    return (sec1, len(lines) + 1) if sec1 else None


def _step_bounded_line(line: str, new_line: int, sec1: int, sec2: int) -> tuple[bool, int]:
    if line.startswith(("diff ", "index ", "--- ", "+++ ", "\\")):
        return True, new_line
    if line.startswith("+"):
        body = line[1:].strip()
        return (sec1 < new_line < sec2 and not body.startswith(("# ", "## "))), new_line + 1
    if line.startswith("-"):
        body = line[1:].strip()
        return (sec1 < new_line <= sec2 and not body.startswith(("# ", "## "))), new_line
    return True, (new_line + 1 if line.startswith(" ") else new_line)


def _is_diff_within_bounds(diff_text: str, sec1: int, sec2: int) -> bool:
    new_line = 0
    for line in diff_text.splitlines():
        if (m := _HUNK_RE.match(line)) is not None:
            new_line = int(m.group(1))
            continue
        ok, new_line = _step_bounded_line(line, new_line, sec1, sec2)
        if not ok:
            return False
    return True


def _next_heading_state(line: str, in_sec1: bool) -> bool:
    body = line[1:].strip()
    if _is_context_heading(body):
        return True
    if body.startswith("## "):
        return False
    return in_sec1


def _is_diff_repo_state_by_headings(diff_text: str) -> bool:
    in_sec1 = False
    for line in diff_text.splitlines():
        if line.startswith("@@"):
            in_sec1 = _is_context_heading(line.split("@@", 2)[-1].strip())
        elif line.startswith(("diff ", "index ", "--- ", "+++ ", "\\")):
            continue
        elif line.startswith(" "):
            in_sec1 = _next_heading_state(line, in_sec1)
        elif line.startswith(("+", "-")):
            body = line[1:].strip()
            if not in_sec1 or body.startswith(("# ", "## ")):
                return False
    return True


def is_repo_state_only_diff(diff_text: str, spec_markdown: str | None = None) -> bool:
    """Return True if diff_text is empty or every changed hunk falls strictly inside '## 1.'."""
    if not diff_text or not diff_text.strip():
        return True
    if spec_markdown is not None:
        bounds = _section_one_bounds(spec_markdown)
        if bounds is None:
            return False
        return _is_diff_within_bounds(diff_text, bounds[0], bounds[1])
    return _is_diff_repo_state_by_headings(diff_text)
