"""Lightweight LLM web query rewriter and multi-query SearXNG hit deduplicator."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from typing import Any

from factory.redact import redact_text

logger = logging.getLogger(__name__)
_THINK_RE = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
_REWRITE_SYSTEM = (
    "Convert the user request into 1-2 concise web search queries for SearXNG. "
    "Return ONLY a JSON array of 1-2 short query strings with no explanation."
)


def _dedupe_queries(raw_items: list[str], max_queries: int) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        q = redact_text(str(item)).strip().strip("-\u2022*\"' ")
        q = re.sub(r"^\d+[.)]\s*", "", q).strip().strip("\"'")[:180]
        key = q.lower()
        if q and key not in seen:
            seen.add(key)
            out.append(q)
            if len(out) >= max_queries:
                break
    return out


def parse_rewritten_queries(raw_text: str, fallback: str, max_queries: int = 2) -> list[str]:
    """Parse 1-2 clean search queries from JSON array or line output, falling back safely."""
    cleaned = _THINK_RE.sub("", raw_text or "").strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE).strip()
    items: list[str] = []
    if cleaned.startswith("["):
        try:
            parsed = json.loads(cleaned)
            if isinstance(parsed, list):
                items = [str(x) for x in parsed if str(x).strip()]
        except json.JSONDecodeError:
            items = []
    if not items and cleaned:
        items = [ln for ln in cleaned.splitlines() if ln.strip()]
    queries = _dedupe_queries(items, max_queries)
    if queries:
        return queries
    fb = redact_text(fallback).strip()[:240]
    return [fb] if fb else []


def rewrite_search_queries(
    user_query: str, *, last_turn_context: str = "",
    llm_fn: Callable[..., dict[str, Any]] | None = None, max_queries: int = 2,
) -> list[str]:
    """Rewrite a user prompt (+ brief context) into 1-2 targeted SearXNG queries with safe fallback."""
    clean = redact_text(user_query).strip()[:240]
    if not clean:
        return []
    if llm_fn is None:
        return [clean]
    ctx = redact_text(last_turn_context).strip()[:400]
    prompt = f"Context: {ctx}\nRequest: {clean}" if ctx else f"Request: {clean}"
    msgs = [{"role": "system", "content": _REWRITE_SYSTEM}, {"role": "user", "content": prompt}]
    try:
        resp = llm_fn(msgs, max_tokens=80, temperature=0.1, thinking_level="off", timeout_s=15.0)
        return parse_rewritten_queries(str((resp or {}).get("content") or ""), clean, max_queries=max_queries)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Web query rewrite failed, using raw query: %s", exc)
        return [clean]


def search_searxng_multi(
    queries: list[str], *, web_fn: Callable[..., list[dict[str, Any]]],
    role: str = "lead_dev", max_results_per_query: int = 3, max_total: int = 5,
) -> list[dict[str, Any]]:
    """Run SearXNG across 1-2 queries and return deduplicated hits."""
    hits: list[dict[str, Any]] = []
    seen: set[str] = set()
    for q in queries[:2]:
        for hit in web_fn(q[:240], role=role, max_results=max_results_per_query):
            url = str(hit.get("url") or "").strip().lower()
            key = url or f"{str(hit.get('title') or '').lower()}|{str(hit.get('snippet') or '')[:80].lower()}"
            if key in seen:
                continue
            seen.add(key)
            hits.append(hit)
            if len(hits) >= max_total:
                return hits
    return hits
