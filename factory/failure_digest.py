"""Root-cause-first failure parser for pytest, node --test, and command timeouts."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from factory.coder_timeout import (
    extract_timeout_diagnosis,
    strip_ansi,
)
from factory.error_signature import normalize_digest_fields
from factory.stall_directive import build_first_stall_directive
from factory.thrash_tracker import TestRunThrashTracker

_PYTEST_BLOCK_RE = re.compile(r"^_{3,}\s+(.+?)\s+_{3,}$", re.MULTILINE)
_PYTEST_FAIL_LINE_RE = re.compile(r"^(?:FAILED|ERROR)\s+([^\s]+)(?:\s+-\s+(.*))?$", re.MULTILINE)
_PYTEST_LOC_RE = re.compile(r'^(?:File "([^"]+)", line (\d+), in ([^\s]+)|([^\s:][^:\n]*\.py):(\d+):(?:\s+in\s+([^\s]+))?)', re.MULTILINE)
_NODE_FAIL_HEAD_RE = re.compile(r"^\s*(?:✖|×|not ok \d+\s*-)\s+(.+?)\s*$", re.MULTILINE)
_NODE_LOC_RE = re.compile(r"(?:at\s+(?:async\s+)?([^\s(]+)\s+\(|at\s+|test at\s+)(?:file://)?([^\s():]+\.(?:[cm]?js|[cm]?ts|jsx|tsx)):(\d+)(?::\d+)?")
_SKIP_LOC_PARTS = ("node:internal/", "node_modules/", ".venv/", "site-packages/", "/pytest/")


@dataclass(frozen=True)
class FailureDigest:
    """Structured first-failure root cause separated from downstream cascading failures."""
    runner: str
    first_signature: str
    root_block: str
    downstream_count: int = 0
    downstream_signatures: list[str] = field(default_factory=list)
    file_path: str = ""
    line_no: int | None = None
    symbol: str = ""
    snippet: str = ""


def strip_node_internal_frames(text: str) -> str:
    """Remove noisy `node:internal/` stack-frame lines from captured test output."""
    return text if "node:internal/" not in text else "\n".join(ln for ln in text.splitlines() if "node:internal/" not in ln)


def _resolve_repo_file(raw_path: str, repo_root: Path | None) -> tuple[str, Path | None]:
    norm = raw_path.strip().replace("\\", "/")
    if not norm or any(skip in norm for skip in _SKIP_LOC_PARTS):
        return "", None
    if repo_root is None:
        return norm, None
    cand = Path(norm)
    full = cand if cand.is_absolute() else (repo_root / cand)
    try:
        rel = full.resolve().relative_to(repo_root.resolve()).as_posix()
    except (OSError, ValueError):
        return (norm, None) if not cand.is_absolute() else ("", None)
    return rel, (full if full.is_file() else None)


def _read_code_snippet(path: Path | None, line_no: int | None, radius: int = 5) -> str:
    if path is None or line_no is None or line_no < 1:
        return ""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    start, end = max(1, line_no - radius), min(len(lines), line_no + radius)
    return "\n".join(f"{'>' if n == line_no else ' '} {n:4d} | {lines[n - 1]}" for n in range(start, end + 1))


def _iter_locations(block: str, runner: str) -> list[tuple[str, int | None, str]]:
    if runner == "pytest":
        return [(m.group(1) or m.group(4) or "", int(m.group(2) or m.group(5) or 0) or None, (m.group(3) or m.group(6) or "").strip()) for m in _PYTEST_LOC_RE.finditer(block)]
    return [(m.group(2), int(m.group(3)), (m.group(1) or "").strip()) for m in _NODE_LOC_RE.finditer(block)]


def _locate_failure(block: str, runner: str, repo_root: Path | None) -> tuple[str, int | None, str, str]:
    for raw_path, line_no, symbol in _iter_locations(block, runner):
        rel, full = _resolve_repo_file(raw_path, repo_root)
        if rel:
            return rel, line_no, symbol, _read_code_snippet(full, line_no)
    return "", None, "", ""


def _parse_pytest(text: str, repo_root: Path | None) -> FailureDigest | None:
    blocks = list(_PYTEST_BLOCK_RE.finditer(text))
    fail_lines = list(_PYTEST_FAIL_LINE_RE.finditer(text))
    if not blocks and not fail_lines:
        return None
    first_sig = fail_lines[0].group(0).strip() if fail_lines else blocks[0].group(1).strip()
    if blocks:
        start = blocks[0].start()
        end = blocks[1].start() if len(blocks) > 1 else text.find("\n===", blocks[0].end())
        root_block = (text[start:end] if end > start else text[start:]).strip()
    else:
        root_block = "\n".join(text.splitlines()[-35:]).strip()
    downstream = [m.group(0).strip() for m in fail_lines[1:]] or [m.group(1).strip() for m in blocks[1:]]
    rel, line_no, symbol, snippet = _locate_failure(root_block, "pytest", repo_root)
    if not symbol and "::" in first_sig:
        symbol = first_sig.split("::", 1)[1].split(" ", 1)[0].strip()
    return FailureDigest(
        runner="pytest", first_signature=first_sig, root_block=root_block[:1200],
        downstream_count=len(downstream), downstream_signatures=downstream[:5],
        file_path=rel, line_no=line_no, symbol=symbol, snippet=snippet,
    )


def _parse_node_test(text: str, repo_root: Path | None) -> FailureDigest | None:
    cleaned = strip_node_internal_frames(text)
    heads = list(_NODE_FAIL_HEAD_RE.finditer(cleaned))
    if not heads and "ERR_TEST_FAILURE" not in cleaned:
        return None
    if heads:
        first_sig = heads[0].group(1).strip()
        end = heads[1].start() if len(heads) > 1 else len(cleaned)
        root_block = cleaned[heads[0].start():end].strip()
        downstream = [m.group(1).strip() for m in heads[1:]]
    else:
        first_sig, root_block, downstream = "ERR_TEST_FAILURE", "\n".join(cleaned.splitlines()[-35:]).strip(), []
    rel, line_no, symbol, snippet = _locate_failure(root_block, "node", repo_root)
    return FailureDigest(
        runner="node", first_signature=first_sig, root_block=root_block[:1200],
        downstream_count=len(downstream), downstream_signatures=downstream[:5],
        file_path=rel, line_no=line_no, symbol=symbol, snippet=snippet,
    )


def extract_failure_digest(output: str, repo_root: Path | None = None) -> FailureDigest:
    """Parse pytest, node --test, or timeout output into an isolated first-failure digest."""
    clean = strip_node_internal_frames(strip_ansi(output or "")).strip()
    parsed = _parse_pytest(clean, repo_root) or _parse_node_test(clean, repo_root)
    if parsed is not None:
        return parsed
    if clean.startswith(("Command timed out after ", "Early abort:")):
        header, _, rest = clean.partition("\n")
        return FailureDigest(runner="timeout", first_signature=header.strip(), root_block=(rest[-1000:].strip() or header.strip()))
    return FailureDigest(runner="generic", first_signature="", root_block=clean[-1200:])


def format_failure_digest(output: str, repo_root: Path | None = None, *, max_chars: int = 1800) -> str:
    """Format a compact root-cause-first failure digest with optional target snippet."""
    digest = extract_failure_digest(output, repo_root=repo_root)
    if digest.runner == "generic":
        return digest.root_block[-max_chars:]
    parts = [f"=== ROOT CAUSE ({digest.runner.upper()} FIRST FAILURE) ==="]
    if digest.first_signature:
        parts.append(f"Test: {digest.first_signature}")
    if digest.file_path:
        loc = f"{digest.file_path}:{digest.line_no}" if digest.line_no else digest.file_path
        parts.append(f"Location: {loc}" + (f" ({digest.symbol})" if digest.symbol else ""))
    if digest.root_block:
        parts.append(digest.root_block)
    if digest.snippet:
        parts.append(f"--- Target Snippet ({digest.file_path}:{digest.line_no}) ---\n{digest.snippet}")
    if digest.downstream_count > 0:
        extra = "\n".join(f"- {sig}" for sig in digest.downstream_signatures)
        parts.append(f"--- Downstream / Cascading Failures ({digest.downstream_count} additional; fix root cause first) ---\n{extra}")
    return "\n".join(parts)[:max_chars]


def build_timeout_retry_diagnosis(
    raw_out: str, repo_root: Path | None = None, *,
    target_files: list[str] | None = None, acceptance_tests: list[str] | None = None, since_ref: str | None = None,
) -> str:
    """Combine immediate [SYSTEM] missing-file directive with timeout + root-cause digest."""
    base = extract_timeout_diagnosis(raw_out)
    digest = format_failure_digest(raw_out, repo_root=repo_root, max_chars=1200)
    body = f"{base}\n\n{digest}" if (digest.startswith("=== ROOT CAUSE") and digest not in base and base) else (digest if digest.startswith("=== ROOT CAUSE") else base)
    directive = build_first_stall_directive(repo_root, target_files, acceptance_tests, timed_out=True, since_ref=since_ref)
    return (f"{directive}\n\n{body}" if body else directive) if directive else body


def normalize_error_signature(digest: FailureDigest | str) -> str:
    """Extract a stable root-error key (test/file + exception), stripping volatile details."""
    parsed = extract_failure_digest(digest) if isinstance(digest, str) else digest
    return normalize_digest_fields(parsed.runner, parsed.first_signature, parsed.root_block, parsed.file_path)


def count_unique_thrash_hit(line: str, seen_errors: set[str], state_flags: dict[str, object]) -> int:
    """Count completed failing test runs (not per-test FAILED lines) via TestRunThrashTracker."""
    _ = seen_errors
    tracker = state_flags.get("_tracker")
    if not isinstance(tracker, TestRunThrashTracker):
        tracker = TestRunThrashTracker()
        state_flags["_tracker"] = tracker
    return tracker.observe_line(line)
