"""Stateless, zero-tool Reviewer harness routed via LiteLLM cloud-reviewer."""

import json
import logging
import re
import urllib.request
from pathlib import Path
from typing import Any

from factory.failover import build_failover_chain, run_with_failover
from factory.model_compat import call_with_schema_fallback, split_inline_think
from factory.model_runtime import is_local_model
from factory.models import resolve_api_key, resolve_role_model
from factory.pause_ctrl import ensure_not_paused, urlopen_abortable
from factory.power_sampler import PowerSampler
from factory.provider_routing import resolve_model_endpoint
from factory.rag_lessons import record_review_lessons
from factory.redact import redact_text
from factory.scars import record_scar
from factory.schemas import ReviewResult, WorkOrder

DEFAULT_BASE_URL = "http://127.0.0.1:4000/v1"
DEFAULT_MODEL = "cloud-reviewer"
DEFAULT_REVIEWER_TIMEOUT_S = 75
SYSTEM_PROMPT = (
    "You are a strict senior code reviewer with NO tools. "
    "Evaluate the Work Order, git diff, and test output against project rules.\n"
    "Line-count rule: You MUST NOT return REJECT solely because a file is near/above a soft line-count target "
    "(or lacks line headroom) when tests pass and behavior is correct. Return APPROVE with a non-blocking note "
    "in summary/lesson_learned to split in a future slice (leave issues empty). "
    "Allow ~200-line soft / ~300-line hard caps (.py and .js/.ts/.html/.css); prefer readable code over dense one-liners.\n"
    "Respond ONLY with valid JSON:\n"
    '{"verdict": "APPROVE" | "REJECT", "score": 0-100, "summary": "1-2 sentences", '
    '"issues": ["actionable fix"], "lesson_learned": ["reusable rule for future runs"]}'
)


def _strip_code_fences(raw: str) -> str:
    """Remove accidental markdown code fences around JSON responses."""
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def build_review_packet(
    order: WorkOrder,
    git_diff: str,
    test_output: str,
    rag_lessons: list[str] | None = None,
) -> str:
    """Assemble and scrub the compact Review Packet before any outbound call."""
    lessons_block = "\n".join(f"- {item}" for item in (rag_lessons or [])) or "None"
    steering_block = "\n".join(f"- {n}" for n in order.steering_notes) or "None"
    raw_packet = (
        f"WORK ORDER: {order.id} — {order.title}\n"
        f"GOAL: {order.goal}\n"
        f"TARGET FILES: {', '.join(order.target_files) or 'None'}\n"
        f"ACCEPTANCE TESTS: {', '.join(order.acceptance_tests) or 'None'}\n"
        f"STEERING NOTES:\n{steering_block}\n\n"
        f"RELEVANT PAST LESSONS:\n{lessons_block}\n\n"
        f"SLICE GIT DIFF (target_files prioritized, truncated to 16k chars):\n{git_diff[:16000]}\n\n"
        f"TEST & LINT OUTPUT (truncated to 4k chars):\n{test_output[:4000]}"
    )
    return redact_text(raw_packet)


def _extract_token_usage(body: dict[str, Any], prompt_text: str, response_text: str) -> tuple[int, int, int]:
    """Return (prompt_tokens, completion_tokens, total_tokens) with char//4 fallback."""
    usage = body.get("usage")
    if isinstance(usage, dict):
        p_raw, c_raw, t_raw = usage.get("prompt_tokens"), usage.get("completion_tokens"), usage.get("total_tokens")
        p_tok = int(p_raw) if isinstance(p_raw, (int, float)) and p_raw > 0 else 0
        c_tok = int(c_raw) if isinstance(c_raw, (int, float)) and c_raw > 0 else 0
        t_tok = int(t_raw) if isinstance(t_raw, (int, float)) and t_raw > 0 else (p_tok + c_tok)
        if t_tok > 0:
            return p_tok, c_tok, t_tok
    est_p, est_c = max(1, len(prompt_text) // 4), max(1, len(response_text) // 4)
    return est_p, est_c, max(1, (len(prompt_text) + len(response_text)) // 4)


def _post_review_payload(
    base_url: str, api_key: str, payload: dict[str, Any], timeout_s: int, board_root: Path | None
) -> dict[str, Any]:
    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    with urlopen_abortable(req, timeout=timeout_s, urlopen_fn=urllib.request.urlopen, board_root=board_root) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _call_reviewer_once(
    base_url: str, api_key: str, payload: dict[str, Any], timeout_s: int, prompt_text: str,
    board_root: Path | None = None,
) -> ReviewResult:
    body = call_with_schema_fallback(
        lambda p: _post_review_payload(base_url, api_key, p, timeout_s, board_root),
        payload,
    )
    msg = body["choices"][0].get("message") or {}
    content, _ = split_inline_think(str(msg.get("content") or ""), str(msg.get("reasoning_content") or ""))
    if not content:
        raise ValueError("Reviewer returned empty content")
    p_tok, c_tok, tokens = _extract_token_usage(body, prompt_text, content)
    served_model = str(body.get("model") or "").strip()
    parsed = ReviewResult.model_validate_json(_strip_code_fences(content))
    update: dict[str, Any] = {"tokens_used": tokens, "prompt_tokens": p_tok, "completion_tokens": c_tok}
    if served_model:
        update["served_model"] = served_model
    return parsed.model_copy(update=update)


def _record_lessons_safe(order: WorkOrder, review: ReviewResult, *, enabled: bool) -> None:
    if not enabled or not review.lesson_learned:
        return
    try:
        record_review_lessons(
            review.lesson_learned,
            project=order.project,
            order_id=order.id,
            verdict=review.verdict,
            score=review.score,
        )
    except Exception as exc:  # noqa: BLE001
        logging.getLogger(__name__).debug("RAG lesson feed skipped: %s", exc)


def review_work_order(
    order: WorkOrder,
    git_diff: str,
    test_output: str,
    rag_lessons: list[str] | None = None,
    *,
    model: str | None = None,
    board_root: Path | None = None,
    repo_root: Path | None = None,
    timeout_s: int = DEFAULT_REVIEWER_TIMEOUT_S,
    record_lessons: bool = True,
) -> ReviewResult:
    """Send a scrubbed Review Packet to LiteLLM and return a validated ReviewResult."""
    ensure_not_paused(board_root)
    active_model = model or resolve_role_model("reviewer", board_root, fallback=DEFAULT_MODEL)
    chain = build_failover_chain("reviewer", active_model, board_root) or [active_model]
    default_key = resolve_api_key()
    if not any(
        resolve_model_endpoint(m, board_root, default_base_url=DEFAULT_BASE_URL, default_api_key=default_key)[1]
        for m in chain
    ):
        raise RuntimeError("LITELLM_MASTER_KEY or OPENAI_API_KEY is not set in environment")

    packet = build_review_packet(order, git_diff, test_output, rag_lessons)
    prompt_text = f"{SYSTEM_PROMPT}\n{packet}"
    payload: dict[str, Any] = {
        "model": active_model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": packet},
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0.2,
        "max_tokens": 8192,
    }

    def _call_for_model(m: str) -> ReviewResult:
        m_url, m_key, _ = resolve_model_endpoint(
            m, board_root, default_base_url=DEFAULT_BASE_URL, default_api_key=default_key
        )
        if not m_key:
            raise RuntimeError(f"No API key configured for reviewer model {m!r} (LITELLM_MASTER_KEY or provider api_key required)")
        return _call_reviewer_once(m_url, m_key, {**payload, "model": m}, timeout_s, prompt_text, board_root)

    with PowerSampler(enabled=any(is_local_model(m) for m in chain)) as sampler:
        result, used_model = run_with_failover(
            "Reviewer", chain, _call_for_model, board_root=board_root,
            order_id=order.id, single_model_attempts=2,
        )
    upd: dict[str, Any] = {"duration_s": sampler.duration_s}
    if not result.served_model and used_model:
        upd["served_model"] = used_model
    if sampler.watts_measured and sampler.avg_watts is not None and is_local_model(used_model):
        upd.update({"avg_watts": sampler.avg_watts, "watts_measured": True})
    result = result.model_copy(update=upd)
    record_scar(repo_root, result)
    _record_lessons_safe(order, result, enabled=record_lessons)
    return result
