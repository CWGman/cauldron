"""Scroll turn helpers: project @mention tail, 1-hop read, pin persistence, trace."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from factory import blueprint, rag_bridge, scroll_context, scroll_reader, scroll_titles
from factory.cost_estimator import estimate_turn_cost
from factory.model_compat import split_inline_think

MAX_REASONING_CHARS = 4000


def extract_reasoning(
    raw_content: str, raw_reasoning: Any = None, *, max_chars: int = MAX_REASONING_CHARS
) -> tuple[str, str]:
    """Strip inline <think> blocks from content and return (clean_content, bounded_reasoning)."""
    explicit = raw_reasoning if isinstance(raw_reasoning, str) else ""
    clean_content, reasoning = split_inline_think(str(raw_content or ""), explicit)
    if len(reasoning) > max_chars:
        reasoning = reasoning[:max_chars].rstrip()
    return clean_content, reasoning


def _inject_blueprint_tail(root: Path, notebook: str, prompt_body: str) -> str:
    try:
        bp = blueprint.load_blueprint(root, notebook)
    except (FileNotFoundError, ValueError):
        return prompt_body
    return f"{blueprint.build_blueprint_tail(bp)}\n\n{prompt_body}"


def prepare_turn_prompt(
    notebook: str, user_text: str, *, is_project: bool, project_dir: Path | None, root: Path | None = None
) -> tuple[str | None, str, str, list[str], list[str]]:
    """Apply slash skill and (for Projects only) resolve @file/@folder excerpts and Blueprint tail."""
    skill, prompt_body = scroll_context.apply_skill(user_text)
    if is_project and skill == "/execute":
        spec = scroll_context.load_project_spec_excerpt(notebook)
        if spec:
            prompt_body = f"{prompt_body}\n\n## Current PROJECT_SPEC.md (on disk)\n{spec}"
    if is_project and root is not None:
        prompt_body = _inject_blueprint_tail(root, notebook, prompt_body)
    read_paths: list[str] = []
    read_notes: list[str] = []
    if project_dir is not None:
        at_block, read_paths, read_notes = scroll_reader.resolve_at_mentions(project_dir, user_text)
        if at_block:
            prompt_body = f"{at_block}\n\n{prompt_body}"
    raw_query = user_text.strip()[len(skill) :].strip() if skill else user_text.strip()
    return skill, prompt_body, raw_query, read_paths, read_notes


def apply_turn_blueprint(
    root: Path, notebook: str, reply_text: str, *, is_project: bool, skill: str | None, board_root: Path | None = None
) -> tuple[str, dict[str, Any] | None]:
    """Strip trailing BLUEPRINT_PATCH on Project turns and merge non-locked fields when skill is None."""
    if not is_project:
        return reply_text, None
    clean_text, patch = blueprint.extract_blueprint_patch(reply_text)
    try:
        if skill is None and patch:
            bp = blueprint.save_blueprint(root, notebook, patch, user_edit=False)
        else:
            bp = blueprint.load_blueprint(root, notebook)
        bp["phase_stage"] = blueprint.compute_phase_stage(bp, board_root)
        return clean_text, bp
    except (FileNotFoundError, ValueError):
        return clean_text, None


def run_llm_with_optional_hop(
    call_llm_fn: Callable[..., dict[str, Any]],
    messages: list[dict[str, str]],
    project_dir: Path | None,
    read_paths: list[str],
    read_notes: list[str],
    llm_kwargs: dict[str, Any],
) -> dict[str, Any]:
    """Execute primary LLM turn and at most one [[READ: ...]] autonomous file-read hop."""
    result = call_llm_fn(messages, **llm_kwargs)
    if project_dir is None:
        return result
    hop_paths = scroll_reader.parse_read_hop(result["content"])
    if not hop_paths:
        return result
    hop_block, hop_read, hop_notes = scroll_reader.read_hop_files(project_dir, hop_paths)
    read_paths.extend(p for p in hop_read if p not in read_paths)
    read_notes.extend(hop_notes)
    hop_msgs = [
        *messages,
        {"role": "assistant", "content": result["content"]},
        {"role": "user", "content": scroll_reader.build_hop_followup(hop_block, hop_notes)},
    ]
    final = call_llm_fn(hop_msgs, **llm_kwargs)
    final["latency_s"] = round(result["latency_s"] + final["latency_s"], 2)
    final["prompt_tokens"] = result["prompt_tokens"] + final["prompt_tokens"]
    final["completion_tokens"] = result["completion_tokens"] + final["completion_tokens"]
    if not final.get("served_model") and result.get("served_model"):
        final["served_model"] = result["served_model"]
    if not (final.get("reasoning") or final.get("reasoning_content")):
        prev = result.get("reasoning") or result.get("reasoning_content")
        if prev:
            final["reasoning"] = prev
    return final


def maybe_pin_turn(
    skill: str | None,
    reply_text: str,
    raw_query: str,
    *,
    notebook: str,
    chat_title: str,
    root: Path,
) -> dict[str, Any] | None:
    """Persist durable memory via rag_bridge when the turn used /pin."""
    if skill != "/pin":
        return None
    pin_text = reply_text.strip() or raw_query.strip()
    if not pin_text:
        return None
    clean_title = chat_title.strip()
    title = clean_title if (clean_title and clean_title != "New Chat") else raw_query[:48]
    return rag_bridge.pin_memory(pin_text, bucket=notebook, title=title, notebooks_root=root)


def build_turn_trace(
    *,
    model: str,
    skill: str | None,
    result: dict[str, Any],
    hits_count: int,
    grounding_errors: list[str],
    read_paths: list[str],
    read_notes: list[str],
    pinned_memory: dict[str, Any] | None,
) -> dict[str, Any]:
    """Assemble assistant message trace metadata for UI and eval persistence."""
    trace: dict[str, Any] = {
        "model": model,
        "skill": skill,
        "latency_s": result["latency_s"],
        "tps": result["tps"],
        "prompt_tokens": result["prompt_tokens"],
        "completion_tokens": result["completion_tokens"],
        "hits": hits_count,
    }
    if result.get("served_model"):
        trace["served_model"] = str(result["served_model"])
    eff_model = str(result.get("served_model") or model or "").strip()
    if eff_model:
        trace["cost"] = estimate_turn_cost(
            eff_model,
            prompt_tokens=int(result["prompt_tokens"] or 0),
            completion_tokens=int(result["completion_tokens"] or 0),
            duration_s=float(result["latency_s"] or 0.0),
        )
    if result.get("modifier_note"):
        trace["modifier_note"] = result["modifier_note"]
    if grounding_errors:
        trace["rag_error"] = "; ".join(grounding_errors)
    if read_paths:
        trace["read_paths"] = read_paths
    if read_notes:
        trace["read_notes"] = read_notes
    if pinned_memory:
        trace["pinned_memory"] = pinned_memory
    return trace


def resolve_first_turn_title(
    user_text: str,
    assistant_text: str,
    *,
    model: str,
    client: Any = None,
) -> str:
    """Generate a concise semantic title on the first turn of a Scroll chat."""
    return scroll_titles.generate_chat_title(user_text, assistant_text, model, client)
