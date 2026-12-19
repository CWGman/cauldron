"""Scroll prompt assembly, skills, Web/RAG grounding, and token budget helpers."""

from __future__ import annotations

import logging
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from factory import rag_bridge
from factory import scroll_budget as _sb
from factory import scroll_skills as _sk
from factory import web_search as _ws
from factory.notebooks import DEFAULT_ROOT, SPECS_BUCKET
from factory.projects import resolve_project_dir
from factory.scroll_reader import PROJECT_READ_INSTRUCTION

logger = logging.getLogger(__name__)
CONTEXT_LIMIT = _sb.CONTEXT_LIMIT
MAX_CONTEXT_BUDGET = _sb.MAX_CONTEXT_BUDGET
MAX_GROUNDING_SNIPPET_CHARS = _sb.MAX_GROUNDING_SNIPPET_CHARS
MAX_GROUNDING_TOTAL_CHARS = _sb.MAX_GROUNDING_TOTAL_CHARS
MIN_CONTEXT_BUDGET = _sb.MIN_CONTEXT_BUDGET
clamp_context_budget = _sb.clamp_context_budget
estimate_tokens = _sb.estimate_tokens
fit_turn_to_budget = _sb.fit_turn_to_budget
trim_context_to_budget = _sb.trim_context_to_budget
SKILLS, SPEC_HARNESS = _sk.SKILLS, _sk.SPEC_HARNESS
apply_skill, load_project_spec_excerpt = _sk.apply_skill, _sk.load_project_spec_excerpt
MAX_TITLE_CHARS, MAX_URL_CHARS = _ws.MAX_TITLE_CHARS, _ws.MAX_URL_CHARS
search_searxng, search_searxng_multi = _ws.search_searxng, _ws.search_searxng_multi
__all__ = [
    "CONTEXT_LIMIT", "MAX_CONTEXT_BUDGET", "MAX_GROUNDING_SNIPPET_CHARS",
    "MAX_GROUNDING_TOTAL_CHARS", "MIN_CONTEXT_BUDGET", "SKILLS", "SPEC_HARNESS",
    "apply_skill", "clamp_context_budget", "estimate_tokens", "fit_turn_to_budget",
    "load_project_spec_excerpt", "resolve_project_dir", "trim_context_to_budget",
]


def searxng_configured() -> bool:
    return bool(os.environ.get("SEARXNG_URL", "").strip() or os.environ.get("BODY_BOX_MAC", "").strip())


def rag_status(notebooks_root: Path = DEFAULT_ROOT) -> tuple[bool, str]:
    info = rag_bridge.is_rag_available(notebooks_root=notebooks_root)
    return bool(info["available"]), str(info.get("reason") or "")


def rag_available(notebooks_root: Path = DEFAULT_ROOT) -> bool:
    return rag_status(notebooks_root=notebooks_root)[0]


def get_rag_reason(notebooks_root: Path = DEFAULT_ROOT) -> str:
    ok, reason = rag_status(notebooks_root=notebooks_root)
    return "" if ok else (reason or "Configure local pgvector RAG to enable")


def retrieve_rag(
    query: str,
    top_k: int = 3,
    *,
    raise_on_error: bool = False,
    notebooks_root: Path = DEFAULT_ROOT,
) -> list[dict[str, Any]]:
    return rag_bridge.query_memory(
        query, top_k=top_k, notebooks_root=notebooks_root, raise_on_error=raise_on_error
    )


def _collect_rag_hits(
    raw_query: str,
    rag_fn: Callable[..., list[dict[str, Any]]],
    errors: list[str] | None,
    notebooks_root: Path = DEFAULT_ROOT,
) -> list[dict[str, Any]]:
    try:
        if rag_fn is retrieve_rag:
            hits = retrieve_rag(raw_query, top_k=3, raise_on_error=True, notebooks_root=notebooks_root)
        else:
            hits = rag_fn(raw_query, top_k=3)
        return list(hits)
    except (ImportError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        if errors is not None:
            errors.append(f"RAG error: {exc}")
        return []


def _collect_web_hits(
    queries: list[str], web_fn: Callable[..., list[dict[str, Any]]], errors: list[str] | None
) -> list[dict[str, Any]]:
    try:
        return list(search_searxng_multi(queries, web_fn=web_fn, role="lead_dev", max_results_per_query=3, max_total=5))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Web search failed, continuing without web hits: %s", exc)
        if errors is not None:
            errors.append(f"Web search warning: {_sb.clip_text(str(exc), 160)}")
        return []


def _append_grounding_block(blocks: list[str], block: str, used: int, max_total: int) -> tuple[int, bool]:
    sep = 1 if blocks else 0
    rem = max_total - used - sep
    if rem <= 0 or (len(block) > rem and rem < 40):
        return max_total, False
    entry = block if len(block) <= rem else _sb.clip_text(block, rem)
    blocks.append(entry)
    return min(max_total, used + sep + len(entry)), True


def _format_grounding_hit(kind: str, hit: dict[str, Any], max_snippet: int) -> tuple[str, dict[str, Any]]:
    if kind == "RAG":
        src = _sb.clip_text(str(hit.get("source", "kb")), 200)
        body = _sb.clip_text(str(hit.get("content", "")), max_snippet)
        return f"[RAG] {src}: {body}", {"kind": "RAG", **hit, "source": src, "content": body}
    title = _sb.clip_text(str(hit.get("title", "")), MAX_TITLE_CHARS)
    snippet = _sb.clip_text(str(hit.get("snippet", "")), max_snippet)
    url = _sb.clip_text(str(hit.get("url", "")), MAX_URL_CHARS)
    return f"[Web] {title}: {snippet} ({url})", {"kind": "Web", **hit, "title": title, "snippet": snippet, "url": url}


def gather_grounding(
    raw_query: str, *, use_rag: bool, use_web: bool,
    rag_fn: Callable[..., list[dict[str, Any]]], web_fn: Callable[..., list[dict[str, Any]]],
    errors: list[str] | None = None, web_queries: list[str] | None = None,
    max_snippet_chars: int = MAX_GROUNDING_SNIPPET_CHARS,
    max_total_chars: int = MAX_GROUNDING_TOTAL_CHARS,
    notebooks_root: Path = DEFAULT_ROOT,
) -> tuple[list[dict[str, Any]], str]:
    retrieval: list[dict[str, Any]] = []
    blocks: list[str] = []
    used = 0
    raw_hits: list[tuple[str, dict[str, Any]]] = []
    if use_rag:
        raw_hits.extend(("RAG", h) for h in _collect_rag_hits(raw_query, rag_fn, errors, notebooks_root))
    if use_web and (web_fn is not search_searxng or searxng_configured()):
        q_list = [q for q in (web_queries or [raw_query[:240]]) if q.strip()]
        raw_hits.extend(("Web", h) for h in _collect_web_hits(q_list, web_fn, errors))
    for kind, hit in raw_hits:
        block, entry = _format_grounding_hit(kind, hit, max_snippet_chars)
        used, added = _append_grounding_block(blocks, block, used, max_total_chars)
        if added:
            retrieval.append(entry)
    return retrieval, "\n".join(blocks)


def base_instructions_for(notebook: str, *, is_project: bool = False) -> str:
    base = SPEC_HARNESS if notebook == SPECS_BUCKET else "You are a helpful, direct AI assistant. If you aren't sure, say so."
    return f"{base}\n\n{PROJECT_READ_INSTRUCTION}" if is_project else base


def build_turn_budget(
    base_inst: str, sources_text: str, grounding_text: str, history: list[dict[str, Any]], *, limit: int = CONTEXT_LIMIT
) -> dict[str, int]:
    clamped = clamp_context_budget(limit)
    inst_tok, ground_tok = estimate_tokens(base_inst), estimate_tokens(grounding_text)
    trimmed_src, trimmed_hist = trim_context_to_budget(sources_text, history, budget=clamped, reserved_tokens=inst_tok + ground_tok)
    if history and not trimmed_hist:
        trimmed_hist = [history[-1]]
    hist_tok, src_tok = estimate_tokens(" ".join(str(m.get("content", "")) for m in trimmed_hist)), estimate_tokens(trimmed_src)
    return {
        "instructions": inst_tok, "sources": src_tok, "grounding": ground_tok,
        "history": hist_tok, "limit": clamped, "total": inst_tok + src_tok + ground_tok + hist_tok,
    }


def _read_notebook_texts(notebooks_root: Path, notebook: str) -> tuple[str, str]:
    root, nb_dir = notebooks_root.resolve(), (notebooks_root.resolve() / notebook).resolve()
    if not (nb_dir.is_relative_to(root) and nb_dir.is_dir()):
        return "", ""
    inst_path, src_dir = nb_dir / "instructions.md", nb_dir / "sources"
    inst = inst_path.read_text(encoding="utf-8") if inst_path.is_file() else ""
    parts = [f.read_text(encoding="utf-8", errors="ignore") for f in sorted(src_dir.iterdir()) if f.is_file() and f.suffix in {".md", ".txt"}] if src_dir.is_dir() else []
    return inst, "\n\n".join(parts)


def estimate_chat_budget(
    notebooks_root: Path, notebook: str, chat: dict[str, Any], *, limit: int = CONTEXT_LIMIT
) -> dict[str, int]:
    inst_text, sources_text = _read_notebook_texts(notebooks_root, notebook)
    return build_turn_budget(inst_text, sources_text, "", list(chat.get("messages", [])), limit=limit)
