"""Shared bucket constants and path-safe slug normalization."""

from __future__ import annotations

import re

CHATS_BUCKET = "_chats"
SPECS_BUCKET = "_specs"
RESERVED_BUCKETS = {CHATS_BUCKET, SPECS_BUCKET}
_SLUG_RE = re.compile(r"[^a-z0-9_-]+")


def slugify(name: str) -> str:
    """Return a filesystem-safe lowercase slug (prevents path traversal)."""
    raw = name.strip().lower()
    if raw in RESERVED_BUCKETS:
        return raw
    slug = _SLUG_RE.sub("-", raw).strip("-_")
    if not slug:
        raise ValueError("Name must contain letters or numbers")
    return slug[:64]
