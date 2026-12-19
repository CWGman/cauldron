"""Mandatory secret and PII redactor for outbound LLM calls and local logs."""

import re

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
            re.DOTALL,
        ),
        "[REDACTED_PRIVATE_KEY]",
    ),
    (re.compile(r"\b(AIza[0-9A-Za-z_-]{20,}|sk-[0-9A-Za-z_-]{16,}|gh[pousr]_[0-9A-Za-z]{20,})\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"(?i)(authorization\s*:\s*bearer\s+|bearer\s+)[A-Za-z0-9._~+/=-]{12,}"), r"\1[REDACTED_TOKEN]"),
    (
        re.compile(r"(?i)\b([A-Z0-9_]*(?:API_KEY|SECRET|PASSWORD|TOKEN|PASSWD)[A-Z0-9_]*\s*=\s*)([^\s'\"#]+)"),
        r"\1[REDACTED]",
    ),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
    (re.compile(r"/home/[A-Za-z0-9._-]+"), "/home/[USER]"),
]


def redact_text(text: str) -> str:
    """Scrub secrets, tokens, emails, and home paths from arbitrary text."""
    cleaned = text
    for pattern, replacement in _PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned
