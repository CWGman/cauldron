"""Scroll token estimation, grounding/source clipping, and pre-flight budget guard."""

from __future__ import annotations

from typing import Any

from factory.scroll_media import format_history_content

MIN_CONTEXT_BUDGET = 8192
MAX_CONTEXT_BUDGET = 1_000_000
CONTEXT_LIMIT = 65536
DEFAULT_PROMPT_RATIO = 0.79  # <= 52,000 estimated prompt tokens for a 65,536 context limit
MIN_PROMPT_CEILING = 2048
MAX_GROUNDING_SNIPPET_CHARS = 1200
MAX_GROUNDING_TOTAL_CHARS = 8000
MSG_OVERHEAD_TOKENS = 6
_TRIM_MARKER = "\n... [trimmed to fit context budget]"


def estimate_tokens(text: str) -> int:
    """Fast 4-chars-per-token estimate for live context budgeting."""
    return max(1, len(text) // 4) if text else 0


def _content_tokens(content: Any) -> int:
    if isinstance(content, list):
        return sum(estimate_tokens(str(p.get("text") or "")) if p.get("type") == "text" else 256 for p in content if isinstance(p, dict))
    return estimate_tokens(str(content or ""))


def estimate_messages_tokens(messages: list[dict[str, Any]]) -> int:
    """Estimate total prompt tokens across chat messages including framing overhead."""
    return sum(_content_tokens(m.get("content", "")) + MSG_OVERHEAD_TOKENS for m in messages)


def clamp_context_budget(raw: Any) -> int:
    """Clamp requested context budget into [8192, 1000000], defaulting to 65536."""
    try:
        val = int(raw) if raw is not None else CONTEXT_LIMIT
    except (TypeError, ValueError):
        return CONTEXT_LIMIT
    return max(MIN_CONTEXT_BUDGET, min(MAX_CONTEXT_BUDGET, val))


def compute_prompt_ceiling(context_limit: int, max_tokens: int = 8192) -> int:
    """Return max estimated prompt tokens, reserving room for max_tokens and BPE margin."""
    limit = clamp_context_budget(context_limit)
    gen_reserve = min(max(0, int(max_tokens)), limit // 2)
    by_reserve = limit - gen_reserve - max(512, limit // 16)
    by_ratio = int(limit * DEFAULT_PROMPT_RATIO)
    return max(MIN_PROMPT_CEILING, min(by_reserve, by_ratio))


def clip_text(text: str, max_chars: int, suffix: str = "...") -> str:
    """Hard-clip text to max_chars, appending suffix cleanly when truncated."""
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    if max_chars <= len(suffix):
        return text[:max_chars]
    keep = max_chars - len(suffix)
    return text[:keep].rstrip() + suffix


def _shrink_to_remove_tokens(text: str, excess_tokens: int, marker: str = _TRIM_MARKER) -> str:
    if not text or excess_tokens <= 0:
        return text
    target_tokens = estimate_tokens(text) - excess_tokens - 4
    if target_tokens <= 0:
        return ""
    return clip_text(text, target_tokens * 4, suffix=marker)


def trim_context_to_budget(
    sources_text: str, history: list[dict[str, Any]], *, budget: int, reserved_tokens: int
) -> tuple[str, list[dict[str, Any]]]:
    """Trim sources and oldest chat history cleanly so prompt stays within budget."""
    avail = max(0, clamp_context_budget(budget) - max(0, reserved_tokens))
    max_src_tok = max(0, int(avail * 0.6))
    if estimate_tokens(sources_text) > max_src_tok:
        keep = max(0, max_src_tok * 4 - len(_TRIM_MARKER))
        sources_text = (sources_text[:keep].rstrip() + _TRIM_MARKER) if keep else ""
    hist_avail, kept_rev, used = max(0, avail - estimate_tokens(sources_text)), [], 0
    for msg in reversed(history):
        toks = estimate_tokens(str(msg.get("content", "")))
        if used + toks > hist_avail:
            break
        kept_rev.append(msg)
        used += toks
    kept_rev.reverse()
    return sources_text, kept_rev


def assemble_system_prompt(
    base_inst: str, user_prefs: str, sources_text: str, repo_state: str, grounding_text: str
) -> str:
    """Build the full Scroll system prompt from bounded sections."""
    parts = [base_inst]
    if user_prefs:
        parts.append(f"## Project Preferences (additive style/domain notes)\n{user_prefs}")
    if sources_text:
        parts.append(f"## Notebook Sources\n{sources_text}")
    if repo_state:
        parts.append(f"## Current Project State (on disk)\n{repo_state}")
    if grounding_text:
        parts.append("## Retrieved Context (cite any facts used from below in *italics*)\n" + grounding_text)
    return "\n\n".join(parts)


def _build_messages(system_prompt: str, history: list[dict[str, Any]], prompt_body: str) -> list[dict[str, Any]]:
    msgs: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    msgs.extend({"role": str(m["role"]), "content": format_history_content(m)} for m in history)
    msgs.append({"role": "user", "content": prompt_body})
    return msgs


def _drop_oldest_history(history: list[dict[str, Any]], fixed_tokens: int, ceiling: int) -> list[dict[str, Any]]:
    budget = max(0, ceiling - fixed_tokens)
    kept_rev: list[dict[str, Any]] = []
    used = 0
    for msg in reversed(history):
        toks = estimate_tokens(str(msg.get("content", ""))) + MSG_OVERHEAD_TOKENS
        if used + toks > budget:
            break
        kept_rev.append(msg)
        used += toks
    kept_rev.reverse()
    return kept_rev


def fit_turn_to_budget(
    *,
    base_inst: str,
    user_prefs: str,
    repo_state: str,
    sources_text: str,
    grounding_text: str,
    history: list[dict[str, Any]],
    prompt_body: str,
    context_limit: int = CONTEXT_LIMIT,
    max_tokens: int = 8192,
) -> dict[str, Any]:
    """Fit a turn under prompt ceiling by trimming (a) oldest history, (b) grounding, (c) sources."""
    ceiling = compute_prompt_ceiling(context_limit, max_tokens)
    sys_prompt = assemble_system_prompt(base_inst, user_prefs, sources_text, repo_state, grounding_text)
    fixed = estimate_tokens(sys_prompt) + estimate_tokens(prompt_body) + (2 * MSG_OVERHEAD_TOKENS)
    trimmed_hist = _drop_oldest_history(history, fixed, ceiling)
    messages = _build_messages(sys_prompt, trimmed_hist, prompt_body)

    if estimate_messages_tokens(messages) > ceiling and grounding_text:
        grounding_text = _shrink_to_remove_tokens(grounding_text, estimate_messages_tokens(messages) - ceiling)
        sys_prompt = assemble_system_prompt(base_inst, user_prefs, sources_text, repo_state, grounding_text)
        messages = _build_messages(sys_prompt, trimmed_hist, prompt_body)

    if estimate_messages_tokens(messages) > ceiling and sources_text:
        sources_text = _shrink_to_remove_tokens(sources_text, estimate_messages_tokens(messages) - ceiling)
        sys_prompt = assemble_system_prompt(base_inst, user_prefs, sources_text, repo_state, grounding_text)
        messages = _build_messages(sys_prompt, trimmed_hist, prompt_body)

    if estimate_messages_tokens(messages) > ceiling and repo_state:
        repo_state = _shrink_to_remove_tokens(repo_state, estimate_messages_tokens(messages) - ceiling)
        sys_prompt = assemble_system_prompt(base_inst, user_prefs, sources_text, repo_state, grounding_text)
        messages = _build_messages(sys_prompt, trimmed_hist, prompt_body)

    if estimate_messages_tokens(messages) > ceiling:
        prompt_body = _shrink_to_remove_tokens(prompt_body, estimate_messages_tokens(messages) - ceiling)
        messages = _build_messages(sys_prompt, trimmed_hist, prompt_body)

    return {
        "system_prompt": sys_prompt,
        "sources_text": sources_text,
        "grounding_text": grounding_text,
        "history": trimmed_hist,
        "prompt_body": prompt_body,
        "messages": messages,
        "ceiling": ceiling,
        "estimated_tokens": estimate_messages_tokens(messages),
    }


def guard_messages_budget(
    messages: list[dict[str, Any]], *, context_limit: int = CONTEXT_LIMIT, max_tokens: int = 8192
) -> list[dict[str, Any]]:
    """Hard pre-flight backstop ensuring any outbound message list stays under prompt ceiling."""
    ceiling = compute_prompt_ceiling(context_limit, max_tokens)
    if estimate_messages_tokens(messages) <= ceiling:
        return messages
    out = [{"role": str(m.get("role", "user")), "content": m.get("content", "")} for m in messages]
    has_sys = bool(out) and out[0]["role"] == "system"
    head, tail = ([out[0]] if has_sys else []), ([out[-1]] if len(out) > (1 if has_sys else 0) else [])
    middle = out[len(head) : len(out) - len(tail)]
    out = head + _drop_oldest_history(middle, estimate_messages_tokens(head + tail), ceiling) + tail
    if estimate_messages_tokens(out) > ceiling and head and isinstance(head[0]["content"], str):
        head[0]["content"] = _shrink_to_remove_tokens(head[0]["content"], estimate_messages_tokens(out) - ceiling)
    if estimate_messages_tokens(out) > ceiling and tail and isinstance(tail[0]["content"], str):
        tail[0]["content"] = _shrink_to_remove_tokens(tail[0]["content"], estimate_messages_tokens(out) - ceiling)
    return out
