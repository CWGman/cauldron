"""Read-only Lead Dev (Planner) harness that slices approved specs into draft Work Orders."""

import json
import re
import urllib.request
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from factory import lead_dev_prompts as _ldp
from factory import lead_dev_validate as _ldv
from factory.failover import build_failover_chain, run_with_failover
from factory.lib_docs import fetch_library_docs
from factory.model_compat import call_with_schema_fallback, split_inline_think
from factory.model_runtime import is_local_model
from factory.models import resolve_api_key, resolve_role_model
from factory.pause_ctrl import ensure_not_paused, urlopen_abortable
from factory.power_sampler import PowerSampler
from factory.profiles import PROFILES, StackProfile
from factory.projects import build_repo_state_packet
from factory.provider_routing import resolve_model_endpoint
from factory.rag_lessons import recall_lessons
from factory.redact import redact_text
from factory.sandbox import get_sandbox_tool_manifest
from factory.schemas import SearchStats, WorkOrder
from factory.web_search import SearchTelemetry, search_searxng

DEFAULT_BASE_URL, DEFAULT_MODEL = "http://127.0.0.1:4000/v1", "cloud-reviewer"
SYSTEM_PROMPT, format_lessons_tail = _ldp.SYSTEM_PROMPT, _ldp.format_lessons_tail
SLICING_RULES, QUICK_FIX_SLICING_RULES = _ldp.SLICING_RULES, _ldp.QUICK_FIX_SLICING_RULES
_SKIP_DIRS = {".git", ".venv", "__pycache__", "node_modules", "work_orders", ".pytest_cache"}
_WEB_APP_RE = re.compile(r"\b(vite|react|typescript|tsx|jsx|npm|pnpm|yarn|next\.?js|svelte|vue)\b|package\.json", re.IGNORECASE)
_WEB_STATIC_RE = re.compile(r"\b(html|css|js|javascript|canvas|static\s+site|browser\s+game)\b|index\.html|styles?\.css", re.IGNORECASE)
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.IGNORECASE | re.DOTALL)


class LeadDevPlan(BaseModel):
    status: Literal["clarifying", "ready"] = "ready"
    clarifying_questions: list[str] = Field(default_factory=list)
    work_orders: list[WorkOrder] = Field(default_factory=list)
    search: SearchStats = Field(default_factory=SearchStats)
    served_model: str = ""
    tokens_used: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    duration_s: float = 0.0
    avg_watts: float | None = None
    watts_measured: bool = False


def strip_code_fences(raw: str) -> str:
    """Strip <think> blocks and markdown code fences before JSON parsing."""
    cleaned, _ = split_inline_think(raw or "")
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    elif not cleaned.startswith(("{", "[")) and (match := _FENCE_RE.search(cleaned)):
        cleaned = match.group(1)
    return cleaned.strip()


def collect_repo_context(repo_root: Path, max_files: int = 80) -> str:
    parts = [f"=== {n} ===\n{(repo_root / n).read_text()[:4500]}" for n in ("AGENTS.md", "INVARIANTS.md") if (repo_root / n).is_file()]
    paths: list[str] = []
    for p in sorted(repo_root.rglob("*")):
        rel = p.relative_to(repo_root)
        if any(part in _SKIP_DIRS for part in rel.parts) or p.name.startswith(".env") or not p.is_file():
            continue
        paths.append(str(rel))
        if len(paths) >= max_files:
            break
    parts.append("=== REPO FILE TREE ===\n" + ("\n".join(paths) or "(empty)"))
    if state_packet := build_repo_state_packet(repo_root):
        parts.append(f"=== REPO STATE ===\n{state_packet}")
    return "\n\n".join(parts)


def infer_stack_profile(spec: str, repo_context: str) -> StackProfile:
    """Infer StackProfile from repo files first, falling back to spec keywords for empty repos."""
    if "package.json" in repo_context:
        return PROFILES["web-app"]
    if "index.html" in repo_context:
        return PROFILES["web-static"]
    if _WEB_APP_RE.search(spec):
        return PROFILES["web-app"]
    if _WEB_STATIC_RE.search(spec):
        return PROFILES["web-static"]
    return PROFILES["python-cli"]


def build_lead_dev_prompt(
    spec: str, repo_context: str, answers: list[str] | None = None,
    rag_lessons: list[str] | None = None, web_facts: list[str] | None = None,
    *, is_quick_fix: bool = False, lib_docs: str = "",
) -> str:
    """Assemble and scrub the Lead Dev planning prompt before any outbound call."""
    notes_section = ("ADDITIONAL NOTES:\n" + "\n".join(f"- {a}" for a in answers) + "\n\n") if answers else ""
    web_section = ("VERIFIED WEB FACTS (SEARXNG):\n" + "\n".join(f"- {f}" for f in web_facts) + "\n\n") if web_facts else ""
    profile_rules = infer_stack_profile(spec, repo_context).prompt_rules
    sandbox_manifest = get_sandbox_tool_manifest()
    slicing_rules = QUICK_FIX_SLICING_RULES if is_quick_fix else SLICING_RULES
    prefix = (
        f"{slicing_rules}{sandbox_manifest}\n\n{profile_rules}PROJECT SPEC:\n{spec[:16000]}\n\n"
        f"{notes_section}{web_section}{repo_context}"
    )
    tails = [t for t in (format_lessons_tail(rag_lessons), lib_docs.strip()) if t]
    raw = prefix + ("\n\n" + "\n\n".join(tails) if tails else "")
    return redact_text(raw)


def _post_chat_json(url: str, api_key: str, payload: dict[str, Any], timeout_s: int, board_root: Path | None = None) -> dict[str, Any]:
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), method="POST", headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"})
    with urlopen_abortable(req, timeout=timeout_s, urlopen_fn=urllib.request.urlopen, board_root=board_root) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _request_lead_dev(base_url: str, api_key: str, payload: dict[str, Any], timeout_s: int, board_root: Path | None = None) -> dict[str, Any]:
    return call_with_schema_fallback(lambda p: _post_chat_json(f"{base_url}/chat/completions", api_key, p, timeout_s, board_root), payload)


def _parse_plan_body(body: dict[str, Any]) -> tuple[LeadDevPlan, str]:
    msg = (body.get("choices") or [{}])[0].get("message") or {}
    content, reasoning = split_inline_think(str(msg.get("content") or ""), str(msg.get("reasoning_content") or ""))
    if not content.strip():
        hint = " (reasoning budget exhausted)" if reasoning else ""
        raise ValueError(f"Lead Dev returned empty content{hint}")
    plan = LeadDevPlan.model_validate(json.loads(strip_code_fences(content)))
    usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    p_tok, c_tok = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
    t_tok = int(usage.get("total_tokens") or (p_tok + c_tok) or 0)
    upd: dict[str, Any] = {"prompt_tokens": p_tok, "completion_tokens": c_tok, "tokens_used": t_tok}
    if served := str(body.get("model") or "").strip():
        upd["served_model"] = served
    return plan.model_copy(update=upd), content


def _call_plan_with_failover(
    payload: dict[str, Any], chain: list[str], default_key: str,
    timeout_s: int, board_root: Path | None, order_id: str | None,
) -> tuple[LeadDevPlan, str, str]:
    def _call(m: str) -> tuple[LeadDevPlan, str]:
        m_url, m_key, _ = resolve_model_endpoint(m, board_root, default_base_url=DEFAULT_BASE_URL, default_api_key=default_key)
        if not m_key:
            raise RuntimeError(f"No API key configured for Lead Dev model {m!r} (LITELLM_MASTER_KEY or provider api_key required)")
        return _parse_plan_body(_request_lead_dev(m_url, m_key, {**payload, "model": m}, timeout_s, board_root))
    with PowerSampler(enabled=any(is_local_model(m) for m in chain)) as sampler:
        (plan, content), used_model = run_with_failover("Lead Dev", chain, _call, board_root=board_root, order_id=order_id)
    upd: dict[str, Any] = {"duration_s": sampler.duration_s}
    if sampler.watts_measured and sampler.avg_watts is not None and is_local_model(used_model):
        upd.update({"avg_watts": sampler.avg_watts, "watts_measured": True})
    return plan.model_copy(update=upd), content, used_model


def plan_spec(
    spec: str, repo_root: Path, answers: list[str] | None = None,
    rag_lessons: list[str] | None = None, *, model: str | None = None,
    board_root: Path | None = None, timeout_s: int = 300,
    search_queries: list[str] | None = None, is_quick_fix: bool = False,
    project: str = "", libraries: list[str] | None = None,
    order_id: str | None = None,
) -> LeadDevPlan:
    ensure_not_paused(board_root)
    active_model = model or resolve_role_model("lead_dev", board_root, fallback=DEFAULT_MODEL)
    chain = build_failover_chain("lead_dev", active_model, board_root) or [active_model]
    default_key = resolve_api_key()
    if not any(resolve_model_endpoint(m, board_root, default_base_url=DEFAULT_BASE_URL, default_api_key=default_key)[1] for m in chain):
        raise RuntimeError("LITELLM_MASTER_KEY or OPENAI_API_KEY is not set in environment")
    st = SearchTelemetry()
    web_facts = [f"{h['title']}: {h['snippet']} ({h['url']})" for q in (search_queries or []) for h in search_searxng(q, role="lead_dev", max_results=3, telemetry=st)]
    lessons = recall_lessons(spec, project=project, limit=3) if rag_lessons is None else rag_lessons
    prompt = build_lead_dev_prompt(
        spec, collect_repo_context(repo_root), answers, lessons, web_facts,
        is_quick_fix=is_quick_fix, lib_docs=fetch_library_docs(libraries) if libraries else "",
    )
    schema_fmt = {"type": "json_schema", "json_schema": {"name": "lead_dev_plan", "strict": True, "schema": LeadDevPlan.model_json_schema()}}
    payload: dict[str, Any] = {
        "model": active_model, "response_format": schema_fmt, "temperature": 0.2, "max_tokens": 8192,
        "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": prompt}],
    }
    plan, content, used_model = _call_plan_with_failover(payload, chain, default_key, timeout_s, board_root, order_id)
    plan, val_errors = _ldv.validate_and_sanitize_plan(plan, is_quick_fix=is_quick_fix, repo_root=repo_root)
    if val_errors:
        retry_msgs = [*payload["messages"], {"role": "assistant", "content": content}, {"role": "user", "content": _ldv.build_validation_retry_message(val_errors)}]
        retry_chain = [used_model, *(m for m in chain if m != used_model)]
        retry_plan, _, used_model = _call_plan_with_failover({**payload, "messages": retry_msgs}, retry_chain, default_key, timeout_s, board_root, order_id)
        plan, _ = _ldv.validate_and_sanitize_plan(retry_plan, is_quick_fix=is_quick_fix, trim_excess=is_quick_fix, repo_root=repo_root)
    stats = SearchStats(calls=st.calls, successes=st.successes, failures=st.failures, facts_promoted=st.facts_promoted, latency_s=st.latency_s)
    return plan.model_copy(update={"search": stats, "served_model": plan.served_model or used_model})


def save_drafts(orders: list[WorkOrder], drafts_dir: Path) -> list[Path]:
    drafts_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for order in orders:
        out_path = drafts_dir / f"{re.sub(r'[^A-Za-z0-9._-]', '_', order.id.strip('.')) or 'WO_UNNAMED'}.json"
        out_path.write_text(order.model_copy(update={"status": "draft"}).model_dump_json(indent=2) + "\n")
        written.append(out_path)
    return written
