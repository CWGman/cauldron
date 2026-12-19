"""Hidden recovery_architect sub-role for repairing failed Work Order slices."""

from __future__ import annotations

import json
import os
import re
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from factory.board import move_order, safe_order_id, stage_dir
from factory.failure_digest import format_failure_digest, normalize_error_signature
from factory.projects import build_repo_state_packet
from factory.run_helpers import format_slice_label
from factory.schemas import OrderStatus, WorkOrder, WorkOrderSlice
from factory.telemetry import append_turn_log

DEFAULT_MODEL = "local-qwen36-moe-abliterated"
RECOVERY_SLICE_PREFIX = "REC-"
SYSTEM_PROMPT = (
    "You are the Recovery Architect for Cauldron, a local software factory. "
    "A Work Order slice failed review or deterministic gates. "
    "Using ONLY the repo state packet, failed slice spec, isolated root-cause digest/snippet, and failure reason, "
    "output 1-2 minimal, surgical repair slices pinpointing the exact broken function/query without "
    "generic retries or re-doing already completed slices. "
    "Return strict JSON only: "
    '{"slices": [{"title": "...", "goal": "...", "target_files": ["..."], "acceptance_tests": ["..."]}]}'
)


def build_recovery_prompt(
    order: WorkOrder,
    failed_slice: WorkOrderSlice,
    failure_reason: str,
    repo_state: str,
    root_cause_digest: str = "",
) -> str:
    """Assemble the bounded context packet for the hidden recovery_architect."""
    done = [s.title for s in order.slices if s.status == "complete"]
    digest_sec = f"ISOLATED ROOT CAUSE & TARGET SNIPPET:\n{root_cause_digest[:1600]}\n\n" if root_cause_digest else ""
    return (
        f"WORK ORDER: {order.id} ({order.title})\n"
        f"COMPLETED SLICES (DO NOT RE-RUN): {done or ['None']}\n\n"
        f"FAILED SLICE: {failed_slice.title}\n"
        f"GOAL: {failed_slice.goal}\n"
        f"TARGET FILES: {failed_slice.target_files}\n"
        f"ACCEPTANCE TESTS: {failed_slice.acceptance_tests}\n\n"
        f"{digest_sec}"
        f"FAILURE / REVIEWER REASON:\n{(failure_reason or 'Unknown failure')[:2000]}\n\n"
        f"REPO STATE PACKET:\n{repo_state[:3000]}\n"
    )


def _call_llm(prompt: str, model: str = DEFAULT_MODEL) -> str:
    base_url = os.environ.get("LITELLM_BASE_URL", "http://127.0.0.1:4000/v1").rstrip("/")
    api_key = os.environ.get("LITELLM_MASTER_KEY", "")
    payload = json.dumps(
        {
            "model": model,
            "temperature": 0.1,
            "max_tokens": 1200,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return str(data["choices"][0]["message"].get("content") or "")


def _parse_slices(raw: str, prefix: str) -> list[WorkOrderSlice]:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.MULTILINE)
    match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if not match:
        return []
    parsed = json.loads(match.group(0))
    items = parsed.get("slices") if isinstance(parsed, dict) else None
    if not isinstance(items, list):
        return []
    out: list[WorkOrderSlice] = []
    for idx, item in enumerate(items[:2], start=1):
        if not isinstance(item, dict) or not item.get("title"):
            continue
        out.append(
            WorkOrderSlice(
                id=f"{prefix}-{idx}",
                title=str(item["title"])[:120],
                goal=str(item.get("goal") or item["title"])[:1000],
                target_files=[str(f) for f in (item.get("target_files") or [])[:5]],
                acceptance_tests=[str(t) for t in (item.get("acceptance_tests") or [])[:5]],
                status="pending",
            )
        )
    return out


def is_recovery_slice(sl: WorkOrderSlice) -> bool:
    """Return True if a slice was injected by the recovery architect."""
    return sl.id.startswith(RECOVERY_SLICE_PREFIX)


def reset_order_for_revert(order: WorkOrder) -> WorkOrder:
    """Prune REC-* recovery slices, reset original slices to pending/0, and zero recovery_attempts."""
    reset_slices = [
        sl.model_copy(update={"status": "pending", "tokens": 0})
        for sl in order.slices
        if not is_recovery_slice(sl)
    ]
    return order.model_copy(
        update={
            "slices": reset_slices, "recovery_attempts": 0, "recovery_error_sig": "",
            "parked_on_error": False, "parked_reason": "",
        }
    )


def draft_recovery_slices(
    order: WorkOrder,
    failed_slice: WorkOrderSlice,
    failure_reason: str,
    repo_root: Path,
    model: str = DEFAULT_MODEL,
    llm_fn: Callable[[str, str], str] | None = None,
) -> list[WorkOrderSlice]:
    """Generate 1-2 repair slices via recovery_architect with a safe fallback."""
    repo_state = build_repo_state_packet(repo_root)
    digest = format_failure_digest(failure_reason, repo_root=repo_root, max_chars=1600)
    root_sec = digest if digest.startswith("=== ROOT CAUSE") else ""
    prompt = build_recovery_prompt(order, failed_slice, failure_reason, repo_state, root_cause_digest=root_sec)
    prefix = f"{RECOVERY_SLICE_PREFIX}{order.recovery_attempts + 1}"
    try:
        raw = (llm_fn or _call_llm)(prompt, model)
        slices = _parse_slices(raw, prefix)
        if slices:
            return slices
    except (OSError, ValueError, KeyError, json.JSONDecodeError):
        slices = []
    return [
        WorkOrderSlice(
            id=f"{prefix}-1",
            title=f"Fix: {failed_slice.title}"[:120],
            goal=(
                f"Repair failed slice '{failed_slice.title}'. "
                f"Address root failure: {(root_sec or failure_reason or 'See logs')[:600]}"
            ),
            target_files=list(failed_slice.target_files),
            acceptance_tests=list(failed_slice.acceptance_tests),
            status="pending",
        )
    ]


def apply_recovery_to_order(
    board_root: Path, order_id: str, repo_root: Path, failure_reason: str,
    from_stage: str = "failed", model: str = DEFAULT_MODEL,
    llm_fn: Callable[[str, str], str] | None = None, *, auto_queue: bool = False,
) -> dict[str, Any]:
    """Mark failed slice superseded, insert repair slice(s) next, and move WO to draft or queue."""
    path = stage_dir(board_root, from_stage) / f"{safe_order_id(order_id)}.json"
    order = WorkOrder.model_validate_json(path.read_text(encoding="utf-8"))
    failed_idx = next((i for i, s in enumerate(order.slices) if s.status == "failed"), None)
    if failed_idx is None:
        raise ValueError(f"No failed slice found on {order_id}")

    failed_slice, failed_label = order.slices[failed_idx], format_slice_label(order, failed_idx)
    repair_slices = draft_recovery_slices(order, failed_slice, failure_reason, repo_root, model=model, llm_fn=llm_fn)
    should_queue = bool(auto_queue and order.recovery_attempts < 1)
    target_stage: OrderStatus = "queue" if should_queue else "draft"
    order.slices[failed_idx].status = "superseded"
    order.slices[failed_idx + 1 : failed_idx + 1] = repair_slices
    order.recovery_attempts += 1
    order.recovery_error_sig = normalize_error_signature(failure_reason)
    order.parked_on_error = not should_queue
    order.parked_reason = "" if should_queue else f"Recovery needed: {(failure_reason or 'Slice failed')[:160]}"
    path.write_text(order.model_dump_json(indent=2) + "\n", encoding="utf-8")
    order = move_order(board_root, order.id, from_stage, target_stage)
    action = "auto-queued WO" if should_queue else "moved WO to Drafts"
    append_turn_log(
        board_root, order.id, "system", "recovery",
        f"Recovery Architect inserted {len(repair_slices)} repair slice(s) and {action}.",
        slice_label=failed_label,
    )
    return {
        "order_id": order.id, "stage": target_stage,
        "recovery_attempts": order.recovery_attempts, "added_slices": [s.title for s in repair_slices],
    }
