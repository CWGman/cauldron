"""Deterministic root-error signature normalization for recovery circuit breaking."""

from __future__ import annotations

import re

_ISO_TS_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b")
_CLOCK_TS_RE = re.compile(r"\b\d{2}:\d{2}:\d{2}(?:\.\d+)?\b")
_HEX_ADDR_RE = re.compile(r"\b0x[0-9a-fA-F]+\b")
_PAREN_DUR_RE = re.compile(r"\s*\(\s*\d+(?:\.\d+)?\s*(?:ms|s|sec|secs|seconds)\s*\)")
_DUR_RE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:ms|s|sec|secs|seconds)\b")
_LINE_WORD_RE = re.compile(r"\bline\s+\d+\b", re.IGNORECASE)
_FILE_LINE_RE = re.compile(r"(\.[a-zA-Z0-9_]+):\d+(?::\d+)?")
_WS_RE = re.compile(r"\s+")

_DIGEST_TEST_RE = re.compile(r"^Test:\s*(.+)$", re.MULTILINE)
_DIGEST_LOC_RE = re.compile(r"^Location:\s*([^\s:(]+)", re.MULTILINE)
_PYTEST_E_EXC_RE = re.compile(r"^E\s+([A-Z]\w*(?:Error|Exception|Warning|Exit|Fault)\b.*)$", re.MULTILINE)
_EXC_LINE_RE = re.compile(r"^\s*([A-Z]\w*(?:Error|Exception|Warning|Fault)(?:\s*\[[^\]]+\])?:\s*.*)$", re.MULTILINE)
_RUFF_LINE_RE = re.compile(r"^([^\s:]+\.py):\d+(?::\d+)?:\s+([A-Z]\d+\b.*)$", re.MULTILINE)
_SKIP_LINE_RE = re.compile(r"^(?:===|---|___|\d+\s+(?:failed|passed|error)|Found\s+\d+\s+error)")


def _scrub_volatile(text: str) -> str:
    """Strip timestamps, memory addresses, durations, and line/col numbers."""
    out = _ISO_TS_RE.sub("<ts>", text)
    out = _CLOCK_TS_RE.sub("<ts>", out)
    out = _HEX_ADDR_RE.sub("<addr>", out)
    out = _PAREN_DUR_RE.sub("", out)
    out = _DUR_RE.sub("<dur>", out)
    out = _LINE_WORD_RE.sub("line <n>", out)
    out = _FILE_LINE_RE.sub(r"\1", out)
    return _WS_RE.sub(" ", out).strip()


def _extract_exception_text(root_block: str, sig_err: str) -> str:
    if sig_err:
        return sig_err
    for pat in (_PYTEST_E_EXC_RE, _EXC_LINE_RE):
        if m := pat.search(root_block):
            return m.group(1).strip()
    if m := _RUFF_LINE_RE.search(root_block):
        return m.group(2).strip()
    for line in reversed(root_block.splitlines()):
        stripped = line.strip()
        if stripped and not _SKIP_LINE_RE.match(stripped):
            return stripped
    return ""


def _split_first_sig(first_sig: str) -> tuple[str, str]:
    cleaned = re.sub(r"^(?:FAILED|ERROR)\s+", "", first_sig.strip())
    if " - " in cleaned:
        left, right = cleaned.split(" - ", 1)
        return left.strip(), right.strip()
    return cleaned, ""


def _unwrap_digest_headers(first_signature: str, root_block: str, file_path: str) -> tuple[str, str, str]:
    """Recover Test/Location headers if a formatted ROOT CAUSE digest was passed back in."""
    if "=== ROOT CAUSE (" not in root_block:
        return first_signature, root_block, file_path
    test_m = _DIGEST_TEST_RE.search(root_block)
    loc_m = _DIGEST_LOC_RE.search(root_block)
    eff_sig = test_m.group(1).strip() if test_m else first_signature
    eff_file = file_path or (loc_m.group(1).strip() if loc_m else "")
    return eff_sig, root_block, eff_file


def normalize_digest_fields(runner: str, first_signature: str, root_block: str, file_path: str = "") -> str:
    """Build a deterministic root-error key from parsed failure digest fields."""
    _ = runner
    eff_sig, body, eff_file = _unwrap_digest_headers(first_signature, root_block, file_path)
    test_part, sig_err = _split_first_sig(eff_sig)
    if not eff_file and (ruff_m := _RUFF_LINE_RE.search(body)):
        eff_file = ruff_m.group(1).strip()
    loc = test_part
    if eff_file and eff_file not in loc:
        loc = f"{eff_file}::{loc}" if loc else eff_file
    err = _extract_exception_text(body, sig_err)
    norm_loc = _scrub_volatile(loc)
    norm_err = _scrub_volatile(err)
    if norm_loc and norm_err and norm_loc != norm_err:
        return f"{norm_loc}|{norm_err}"[:240]
    return (norm_loc or norm_err)[:240]
