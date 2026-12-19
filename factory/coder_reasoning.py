"""Coder-only reasoning effort & token-budget cap helpers for OpenCode config."""

from __future__ import annotations

import os
from typing import Any

DEFAULT_CODER_REASONING_EFFORT = "low"
DEFAULT_CODER_REASONING_BUDGET = 2048
MIN_CODER_OUTPUT_LIMIT = 16384
OUTPUT_HEADROOM_OVER_BUDGET = 8192
VALID_REASONING_EFFORTS = frozenset({"minimal", "low", "medium", "high"})
_DISABLED_REASONING_EFFORTS = frozenset({"off", "none"})


def resolve_coder_reasoning_effort(explicit: str | None = None) -> str | None:
    """Resolve Coder reasoning effort (default 'low'; 'off'/'none' disables passing it)."""
    raw = explicit if explicit is not None else os.environ.get("CAULDRON_CODER_REASONING_EFFORT")
    if raw is None or not raw.strip():
        return DEFAULT_CODER_REASONING_EFFORT
    effort = raw.strip().lower()
    if effort in _DISABLED_REASONING_EFFORTS:
        return None
    return effort if effort in VALID_REASONING_EFFORTS else None


def resolve_coder_reasoning_budget(explicit: int | None = None) -> int:
    """Resolve Coder reasoning token budget (default 2048; 0 disables)."""
    if explicit is not None:
        return max(0, int(explicit))
    raw = os.environ.get("CAULDRON_CODER_REASONING_BUDGET", "").strip()
    if not raw:
        return DEFAULT_CODER_REASONING_BUDGET
    try:
        parsed = int(raw)
    except ValueError:
        return DEFAULT_CODER_REASONING_BUDGET
    return max(0, parsed)


def safe_output_limit(context_limit: int, reasoning_budget: int = 0) -> int:
    """Keep limit.output >= 16384 and safely above reasoning_budget so tool-call JSON never truncates."""
    base = max(MIN_CODER_OUTPUT_LIMIT, context_limit // 4)
    if reasoning_budget > 0:
        base = max(base, reasoning_budget + OUTPUT_HEADROOM_OVER_BUDGET)
    return base


def build_coder_model_options(effort: str | None, budget: int) -> dict[str, Any]:
    """Build OpenCode per-model options dict for Coder reasoning effort and token budget."""
    opts: dict[str, Any] = {}
    reasoning: dict[str, Any] = {}
    if effort:
        opts["reasoningEffort"] = effort
        reasoning["effort"] = effort
    if budget > 0:
        reasoning["max_tokens"] = int(budget)
        opts["thinking"] = {"type": "enabled", "budget_tokens": int(budget)}
    if reasoning:
        opts["reasoning"] = reasoning
    return opts
