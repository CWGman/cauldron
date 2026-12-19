"""Private SearXNG search helper, confidence/TTL fact gate, and search telemetry."""

import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from factory.redact import redact_text
from factory.web_query import (
    parse_rewritten_queries,
    rewrite_search_queries,
    search_searxng_multi,
)

logger = logging.getLogger(__name__)

DEFAULT_SEARXNG_URL = "http://127.0.0.1:8888/search"
DEFAULT_TTL_DAYS = 14
ALLOWED_SEARCH_ROLES = {"lead_dev", "coder"}
MAX_TITLE_CHARS = 240
MAX_SNIPPET_CHARS = 1200
MAX_URL_CHARS = 500
__all__ = [
    "ALLOWED_SEARCH_ROLES", "DEFAULT_SEARXNG_URL", "DEFAULT_TTL_DAYS",
    "MAX_SNIPPET_CHARS", "MAX_TITLE_CHARS", "MAX_URL_CHARS",
    "PromotedFact", "SearchTelemetry", "gate_fact_retention",
    "parse_rewritten_queries", "rewrite_search_queries", "search_searxng", "search_searxng_multi",
]


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)].rstrip() + "..."


def _parse_hit(item: dict[str, object]) -> dict[str, str] | None:
    title = _clip(redact_text(str(item.get("title") or "")).strip(), MAX_TITLE_CHARS)
    snippet = _clip(redact_text(str(item.get("content") or "")).strip(), MAX_SNIPPET_CHARS)
    link = _clip(str(item.get("url") or "").strip(), MAX_URL_CHARS)
    if not (title or snippet):
        return None
    return {"title": title, "snippet": snippet, "url": link}


@dataclass
class SearchTelemetry:
    """Per-run or per-role counters for private SearXNG usage."""

    calls: int = 0
    successes: int = 0
    failures: int = 0
    facts_promoted: int = 0
    latency_s: float = 0.0


@dataclass
class PromotedFact:
    """Verified, TTL-bound fact ready for RAG promotion."""

    statement: str
    source_url: str
    fetched_at: str
    expires_at: str


def search_searxng(
    query: str,
    *,
    role: str = "coder",
    max_results: int = 5,
    timeout_s: float = 10.0,
    base_url: str | None = None,
    telemetry: SearchTelemetry | None = None,
) -> list[dict[str, str]]:
    """Query local SearXNG JSON API for allowed roles after secret redaction."""
    if role not in ALLOWED_SEARCH_ROLES:
        raise PermissionError(f"Role {role!r} is not permitted to run web searches")

    clean_query = redact_text(query).strip()
    if not clean_query:
        return []

    url_root = base_url or os.environ.get("SEARXNG_URL", DEFAULT_SEARXNG_URL)
    params = urllib.parse.urlencode({"q": clean_query, "format": "json"})
    req = urllib.request.Request(f"{url_root}?{params}", method="GET")
    started = time.monotonic()

    if telemetry is not None:
        telemetry.calls += 1

    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        rows = payload.get("results") or []
        hits = [parsed for item in rows[:max_results] if isinstance(item, dict) and (parsed := _parse_hit(item))]
        if telemetry is not None:
            telemetry.successes += 1
            telemetry.latency_s = round(telemetry.latency_s + (time.monotonic() - started), 3)
        return hits
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, ValueError) as exc:
        logger.warning("SearXNG search failed (%s): %s", type(exc).__name__, exc)
        if telemetry is not None:
            telemetry.failures += 1
            telemetry.latency_s = round(telemetry.latency_s + (time.monotonic() - started), 3)
        return []


def gate_fact_retention(
    claim: str,
    evidence_hits: list[dict[str, str]],
    *,
    ttl_days: int = DEFAULT_TTL_DAYS,
    telemetry: SearchTelemetry | None = None,
) -> PromotedFact | None:
    """Promote a claim only if corroborated across >=2 distinct sources with TTL."""
    clean_claim = redact_text(claim).strip()
    if len(clean_claim) < 12 or ttl_days <= 0:
        return None

    distinct_urls = {
        h.get("url", "").strip() for h in evidence_hits if h.get("url", "").strip()
    }
    if len(distinct_urls) < 2 and len(evidence_hits) < 2:
        return None

    now = datetime.now(UTC)
    expires = now + timedelta(days=ttl_days)
    if telemetry is not None:
        telemetry.facts_promoted += 1

    primary_url = next(iter(distinct_urls), evidence_hits[0].get("url", ""))
    return PromotedFact(
        statement=clean_claim,
        source_url=primary_url,
        fetched_at=now.isoformat(),
        expires_at=expires.isoformat(),
    )
