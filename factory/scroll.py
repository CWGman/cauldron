"""Scroll backend: Research chat, LLM transport, grounding, and Cauldron stamp."""

from __future__ import annotations

import os
import time
import urllib.request
from pathlib import Path
from typing import Any

from factory import models as _models
from factory import notebooks as _nb
from factory import (
    scroll_budget,
    scroll_context,
    scroll_media,
    scroll_stamp,
    scroll_turn,
)
from factory.model_compat import split_inline_think
from factory.notebooks import CHATS_BUCKET, DEFAULT_ROOT
from factory.pause_ctrl import ensure_not_paused
from factory.projects import build_repo_state_packet, resolve_project_dir
from factory.provider_routing import resolve_model_endpoint
from factory.scroll_errors import UpstreamHTTPError, parse_http_error
from factory.scroll_modifiers import build_llm_payloads, post_chat_with_fallback
from factory.web_search import rewrite_search_queries, search_searxng

LITELLM_URL = os.getenv("LITELLM_URL", "http://127.0.0.1:4000/v1/chat/completions")
DEFAULT_MODEL = "local-qwen36-moe-abliterated"
CONTEXT_LIMIT, SPEC_HARNESS, SKILLS = scroll_context.CONTEXT_LIMIT, scroll_context.SPEC_HARNESS, scroll_context.SKILLS
estimate_tokens, retrieve_rag, _apply_skill = scroll_context.estimate_tokens, scroll_context.retrieve_rag, scroll_context.apply_skill
estimate_chat_budget, stamp_to_cauldron, _ORIG_SEARCH = scroll_context.estimate_chat_budget, scroll_stamp.stamp_to_cauldron, search_searxng

__all__ = [
    "CONTEXT_LIMIT", "DEFAULT_MODEL", "LITELLM_URL", "SKILLS", "SPEC_HARNESS", "UpstreamHTTPError",
    "_apply_skill", "call_llm", "estimate_chat_budget", "estimate_tokens", "parse_http_error",
    "retrieve_rag", "rewrite_web_queries", "run_research_turn", "search_searxng", "stamp_to_cauldron",
]


def _load_litellm_key() -> str:
    key = _models.resolve_api_key()
    if key:
        return key
    for env_path in (Path(".env"), Path("gateway/.env")):
        if not env_path.is_file():
            continue
        for line in env_path.read_text(encoding="utf-8").splitlines():
            if line.startswith(("LITELLM_MASTER_KEY=", "OPENAI_API_KEY=")):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""

def _resolve_chat_endpoint(model: str, board_root: Path | None) -> tuple[str, str]:
    default_url = os.getenv("LITELLM_URL", "").strip() or (
        f"{_models.resolve_api_base()}/chat/completions" if (os.getenv("LITELLM_BASE_URL") or os.getenv("OPENAI_BASE_URL")) else LITELLM_URL
    )
    base, key, _ = resolve_model_endpoint(
        model, board_root, default_base_url=default_url.removesuffix("/chat/completions"), default_api_key=_load_litellm_key()
    )
    return f"{base}/chat/completions", key


def call_llm(
    messages: list[dict[str, Any]], *, model: str | None = None, temperature: float = 0.7,
    max_tokens: int = 8192, top_p: float = 0.95, thinking_level: str = "default",
    repeat_penalty: float = 1.0, timeout_s: float = 300.0, board_root: Path | None = None,
    context_budget: int | None = None,
) -> dict[str, Any]:
    ensure_not_paused(board_root)
    active_model = model or _models.resolve_local_model(board_root, fallback=DEFAULT_MODEL)
    limit = scroll_budget.clamp_context_budget(context_budget)
    safe_messages = scroll_budget.guard_messages_budget(messages, context_limit=limit, max_tokens=max_tokens)
    est_prompt = scroll_budget.estimate_messages_tokens(safe_messages)
    safe_max_tokens = max_tokens if est_prompt + max_tokens <= limit else max(256, limit - est_prompt)
    mods = {"temperature": temperature, "max_tokens": safe_max_tokens, "top_p": top_p, "thinking_level": thinking_level, "repeat_penalty": repeat_penalty}
    full_payload, core_payload = build_llm_payloads(safe_messages, model=active_model, modifiers=mods)
    chat_url, api_key = _resolve_chat_endpoint(active_model, board_root)
    headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {api_key}"} if api_key else {})}
    t0 = time.perf_counter()
    with _models.track_model_call(active_model):
        data, modifier_note = post_chat_with_fallback(
            chat_url, headers, full_payload, core_payload,
            timeout_s=timeout_s, urlopen_fn=urllib.request.urlopen, secret=api_key, board_root=board_root,
        )
    elapsed = max(0.01, time.perf_counter() - t0)
    msg = ((data.get("choices") or [{}])[0]).get("message") or {}
    content, reasoning = split_inline_think(str(msg.get("content") or ""), str(msg.get("reasoning_content") or ""))
    reasoning = reasoning[: scroll_turn.MAX_REASONING_CHARS].rstrip()
    if not content and reasoning:
        content = "(Model hit reasoning budget before final answer — try increasing max_tokens or simplifying.)"
    usage = data.get("usage") or {}
    comp_tok, served = int(usage.get("completion_tokens") or estimate_tokens(content)), str(data.get("model") or "").strip()
    return {
        "content": content, "prompt_tokens": int(usage.get("prompt_tokens") or 0),
        "completion_tokens": comp_tok, "latency_s": round(elapsed, 2), "tps": round(comp_tok / elapsed, 1),
        **({"served_model": served} if served else {}), **({"reasoning": reasoning} if reasoning else {}),
        **({"modifier_note": modifier_note} if modifier_note else {}),
    }


def rewrite_web_queries(
    raw_query: str, history: list[dict[str, Any]], *, model: str, board_root: Path | None = None
) -> list[str]:
    """Use a fast non-thinking LLM call to produce 1-2 targeted SearXNG queries."""
    last_ctx = " | ".join(str(m.get("content", ""))[:200] for m in history[-2:])
    return rewrite_search_queries(
        raw_query, last_turn_context=last_ctx,
        llm_fn=lambda msgs, **kw: _ORIG_CALL_LLM(msgs, model=model, board_root=board_root, **kw),
    )


_ORIG_CALL_LLM = call_llm
_ORIG_REWRITE = rewrite_web_queries


def _resolve_web_queries(
    raw_query: str, history: list[dict[str, Any]], *, use_web: bool, model: str, board_root: Path | None
) -> list[str]:
    if not use_web:
        return []
    if search_searxng is _ORIG_SEARCH and not scroll_context.searxng_configured():
        return []
    if rewrite_web_queries is not _ORIG_REWRITE or call_llm is _ORIG_CALL_LLM:
        return rewrite_web_queries(raw_query, history, model=model, board_root=board_root)
    return [raw_query[:240]] if raw_query else []


def _active_project_dir(nb: dict[str, Any], notebook: str) -> Path | None:
    pdir = resolve_project_dir(notebook) if nb.get("kind") == "project" else None
    return pdir if (pdir is not None and pdir.is_dir()) else None


def run_research_turn(
    *, notebook: str = CHATS_BUCKET, chat_id: str = "default", user_text: str, model: str | None = None,
    temperature: float = 0.7, max_tokens: int = 8192, top_p: float = 0.95, thinking_level: str = "default",
    repeat_penalty: float = 1.0, context_budget: int | None = None, use_web: bool = False, use_rag: bool = False,
    media: list[dict[str, Any]] | None = None, media_note: str = "", root: Path = DEFAULT_ROOT, board_root: Path | None = None,
) -> dict[str, Any]:
    ensure_not_paused(board_root)
    active_model = model or _models.resolve_role_model("scroll", board_root, fallback=DEFAULT_MODEL)
    limit = scroll_context.clamp_context_budget(context_budget)
    nb = _nb.ensure_bucket(root, notebook)
    is_project, project_dir = nb.get("kind") == "project", _active_project_dir(nb, notebook)
    turn_dir, staged_media = scroll_media.stage_ephemeral_media(media, root / scroll_media.EPHEMERAL_DIR_NAME)
    try:
        skill, prompt_body, raw_query, read_paths, read_notes = scroll_turn.prepare_turn_prompt(
            notebook, user_text, is_project=is_project, project_dir=project_dir, root=root
        )
        chat = _nb.load_chat(root, notebook, chat_id)
        history = list(chat.get("messages") or [])
        web_queries = _resolve_web_queries(raw_query, history, use_web=use_web, model=active_model, board_root=board_root)
        grounding_errors: list[str] = []
        retrieval, grounding_text = scroll_context.gather_grounding(
            raw_query, use_rag=use_rag, use_web=use_web, rag_fn=retrieve_rag, web_fn=search_searxng,
            errors=grounding_errors, web_queries=web_queries or None, notebooks_root=root,
        )
        base_inst = scroll_context.base_instructions_for(notebook, is_project=is_project)
        repo_state = build_repo_state_packet(project_dir) if project_dir is not None else ""
        fitted = scroll_context.fit_turn_to_budget(
            base_inst=base_inst, user_prefs=nb["instructions"].strip()[:1200], repo_state=repo_state,
            sources_text=_nb.load_sources_text(root, notebook), grounding_text=grounding_text,
            history=history, prompt_body=prompt_body, context_limit=limit, max_tokens=max_tokens,
        )
        active_msgs = scroll_media.attach_media_to_messages(fitted["messages"], staged_media)
        llm_kw = {"model": active_model, "temperature": temperature, "max_tokens": max_tokens, "top_p": top_p,
                  "thinking_level": thinking_level, "repeat_penalty": repeat_penalty, "board_root": board_root, "context_budget": limit}
        result = scroll_turn.run_llm_with_optional_hop(call_llm, active_msgs, project_dir, read_paths, read_notes, llm_kw)
    finally:
        scroll_media.delete_ephemeral_media(turn_dir)
    result["content"], reasoning = scroll_turn.extract_reasoning(result["content"], result.get("reasoning") or result.get("reasoning_content"))
    result["content"], bp_state = scroll_turn.apply_turn_blueprint(root, notebook, result["content"], is_project=is_project, skill=skill, board_root=board_root)
    pinned = scroll_turn.maybe_pin_turn(skill, result["content"], raw_query, notebook=notebook, chat_title=str(chat.get("title") or ""), root=root)
    trace = scroll_turn.build_turn_trace(
        model=active_model, skill=skill, result=result, hits_count=len(retrieval),
        grounding_errors=grounding_errors, read_paths=read_paths, read_notes=read_notes, pinned_memory=pinned,
    )
    if not history:
        title_client = (lambda msgs, **kw: _ORIG_CALL_LLM(msgs, board_root=board_root, **kw)) if call_llm is _ORIG_CALL_LLM else None
        chat["title"] = scroll_turn.resolve_first_turn_title(user_text, result["content"], model=active_model, client=title_client)
    durable_note = scroll_media.build_media_note(staged_media, explicit_note=media_note)
    user_msg: dict[str, Any] = {"role": "user", "content": user_text, **({"media_note": durable_note} if durable_note else {})}
    assistant_msg: dict[str, Any] = {
        "role": "assistant", "content": result["content"], "trace": trace, **({"reasoning": reasoning} if reasoning else {}),
        **({"retrieval": {"queries": web_queries, "hits": retrieval}} if (retrieval or web_queries) else {}),
    }
    history.extend([user_msg, assistant_msg])
    chat["messages"] = history
    saved = _nb.save_chat(root, notebook, chat)
    budget = scroll_context.build_turn_budget(base_inst, fitted["sources_text"], fitted["grounding_text"], history, limit=limit)
    return {
        "reply": result["content"], "trace": trace, "budget": budget, "retrieval": retrieval, "web_queries": web_queries,
        "read_paths": read_paths, "chat": saved, **({"media_note": durable_note} if durable_note else {}),
        **({"reasoning": reasoning} if reasoning else {}), **({"pinned_memory": pinned} if pinned else {}),
        **({"blueprint": bp_state} if bp_state is not None else {}),
    }
