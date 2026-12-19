"""On-demand third-party library API doc snippets via local SearXNG (bounded & cached)."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from factory.notebooks import DEFAULT_ROOT
from factory.redact import redact_text
from factory.web_search import SearchTelemetry, search_searxng

LIB_DOCS_HEADER = "## Library Reference Notes (Current APIs)"
MAX_LIBRARIES = 4
MAX_CACHE_ENTRIES = 64
DEFAULT_MAX_CHARS = 2400
_PER_LIB_CHARS = 520

_VERSION_SPLIT_RE = re.compile(r"[<>=!~;\[\s(]")
_STDLIB_LOWER = frozenset(name.lower() for name in sys.stdlib_module_names)
_BUILTIN_SKIP = frozenset({
    "builtin", "builtins", "built-in", "canvas", "css", "css3", "dom", "es modules", "esm",
    "fetch", "html", "html5", "javascript", "js", "localstorage", "n/a", "node", "node.js",
    "nodejs", "none", "python", "python3", "sessionstorage", "sql", "sqlite", "sqlite3",
    "stdlib", "svg", "vanilla", "vanilla html/css/js", "vanilla javascript", "vanilla js",
    "web audio", "web audio api", "webgl",
})
_DOC_CACHE: dict[str, str] = {}


def clear_doc_cache() -> None:
    """Clear the process-lifetime library docs cache."""
    _DOC_CACHE.clear()


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 3)].rstrip() + "..." if limit >= 4 else text[:limit]


def _normalize_library(raw: str) -> tuple[str, str] | None:
    display = " ".join(str(raw or "").split()).strip()
    if not display:
        return None
    low = display.lower()
    if low in _BUILTIN_SKIP or low.startswith(("python ", "vanilla ", "stdlib ")):
        return None
    base = _VERSION_SPLIT_RE.split(low, maxsplit=1)[0].strip()
    if not base or base in _STDLIB_LOWER or base in _BUILTIN_SKIP:
        return None
    return base, display[:80]


def _select_third_party(libraries: list[str], limit: int = MAX_LIBRARIES) -> list[tuple[str, str]]:
    chosen: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw in libraries:
        parsed = _normalize_library(raw)
        if parsed is None or parsed[0] in seen:
            continue
        seen.add(parsed[0])
        chosen.append(parsed)
        if len(chosen) >= limit:
            break
    return chosen


def _cache_put(key: str, snippet: str) -> None:
    if key not in _DOC_CACHE and len(_DOC_CACHE) >= MAX_CACHE_ENTRIES:
        _DOC_CACHE.pop(next(iter(_DOC_CACHE)), None)
    _DOC_CACHE[key] = snippet


def _format_hits(display: str, hits: list[dict[str, str]]) -> str:
    parts: list[str] = []
    for hit in hits[:2]:
        title = " ".join(redact_text(str(hit.get("title") or "")).split()).strip()
        snippet = " ".join(redact_text(str(hit.get("snippet") or "")).split()).strip()
        chunk = f"{title}: {snippet}" if (title and snippet) else (snippet or title)
        if chunk:
            parts.append(chunk)
    return _clip(f"- **{display}**: {' | '.join(parts)}", _PER_LIB_CHARS) if parts else ""


def _assemble_block(lines: list[str], max_chars: int) -> str:
    if not lines or max_chars <= len(LIB_DOCS_HEADER) + 2:
        return ""
    out_lines = [LIB_DOCS_HEADER]
    used = len(LIB_DOCS_HEADER)
    for line in lines:
        rem = max_chars - used - 1
        if rem < 12:
            break
        fitted = _clip(line, rem)
        out_lines.append(fitted)
        used += 1 + len(fitted)
    return "\n".join(out_lines) if len(out_lines) > 1 else ""


def fetch_library_docs(
    libraries: list[str], *, max_chars: int = DEFAULT_MAX_CHARS, timeout_s: float = 4.0
) -> str:
    """Fetch concise API notes for up to 4 third-party libraries via local SearXNG."""
    searxng_url = os.environ.get("SEARXNG_URL", "").strip()
    if not searxng_url or not libraries or max_chars <= len(LIB_DOCS_HEADER) + 2:
        return ""
    selected = _select_third_party(libraries)
    if not selected:
        return ""
    lines: list[str] = []
    telemetry = SearchTelemetry()
    for key, display in selected:
        if key in _DOC_CACHE:
            lines.append(_DOC_CACHE[key])
            continue
        before_fail = telemetry.failures
        hits = search_searxng(
            f"{display} official API documentation", role="lead_dev",
            max_results=2, timeout_s=timeout_s, base_url=searxng_url, telemetry=telemetry,
        )
        note = _format_hits(display, hits)
        if note:
            _cache_put(key, note)
            lines.append(note)
        if telemetry.failures > before_fail:
            break
    return _assemble_block(lines, max_chars)


def load_blueprint_libraries(project: str, notebooks_root: Path | None = None) -> list[str]:
    """Read structured `libraries` list from notebooks/<project>/blueprint.json if present."""
    slug = (project or "").strip()
    if not slug or slug == "general":
        return []
    bp_path = (DEFAULT_ROOT if notebooks_root is None else notebooks_root) / slug / "blueprint.json"
    if not bp_path.is_file():
        return []
    try:
        data = json.loads(bp_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    raw = data.get("libraries") if isinstance(data, dict) else None
    return [str(x).strip() for x in raw if str(x).strip()] if isinstance(raw, list) else []
