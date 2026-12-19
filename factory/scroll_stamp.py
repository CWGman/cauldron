"""Scroll-to-Cauldron stamping and optional Lead Dev slicing helpers."""

from __future__ import annotations

import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from factory import board as _board
from factory import projects as _proj
from factory import queue_lock
from factory.lead_dev_meta import log_lead_dev_slicing
from factory.lib_docs import load_blueprint_libraries
from factory.model_runtime import track_slicing_job
from factory.models import resolve_role_model
from factory.pause_ctrl import SystemPausedError, ensure_not_paused
from factory.projects import ensure_project_dir
from factory.schemas import WorkOrder, WorkOrderSlice

DEFAULT_STAMP_MODEL = "local-qwen36-moe-abliterated"
MAX_QUEUE_SIZE = 10


def _extend_unique(target: list[str], items: list[str]) -> None:
    for item in items:
        if item not in target:
            target.append(item)


def _prepare_lead_spec(
    proj: str, target_repo: Path, spec_markdown: str, *, update_spec: bool = True
) -> tuple[str, str]:
    spec_for_lead = spec_markdown.strip()
    if not update_spec or not (proj and proj != "general"):
        return spec_for_lead, "fresh"
    spec_path = target_repo / "PROJECT_SPEC.md"
    prior_spec = spec_path.read_text(encoding="utf-8") if spec_path.is_file() else None
    mode = _proj.detect_spec_mode(prior_spec, spec_markdown)
    _, spec_diff = _proj.update_living_spec(target_repo, spec_markdown)
    if mode == "fresh" or not spec_diff or _proj.is_repo_state_only_diff(spec_diff, spec_for_lead):
        return spec_for_lead, "fresh"
    return (
        "## Spec Changes (git diff of PROJECT_SPEC.md)\n"
        f"{spec_diff}\n\n"
        "Slice ONLY the newly added or modified requirements above into atomic Work Orders."
    ), "incremental"


def _build_sliced_parent(
    parent_id: str, title: str, proj: str, source_chat_id: str | None,
    spec_markdown: str, raw_orders: list[WorkOrder], *,
    started_at: datetime, active_since: float | None = None, is_quick_fix: bool = False,
) -> WorkOrder:
    slices: list[WorkOrderSlice] = []
    all_files: list[str] = []
    all_tests: list[str] = []
    for idx, raw in enumerate(raw_orders, start=1):
        slices.append(
            WorkOrderSlice(
                id=f"{parent_id}-S{idx}", title=raw.title, goal=raw.goal,
                target_files=list(raw.target_files), acceptance_tests=list(raw.acceptance_tests),
            )
        )
        _extend_unique(all_files, raw.target_files)
        _extend_unique(all_tests, raw.acceptance_tests)
    return WorkOrder(
        id=parent_id, title=title.strip() or "Scroll Spec", project=proj,
        source_chat_id=source_chat_id, goal=spec_markdown.strip(),
        target_files=all_files, acceptance_tests=all_tests, slices=slices,
        status="draft", is_quick_fix=is_quick_fix, started_at=started_at, active_since=active_since,
    )


def _format_fallback_reason(exc: Exception) -> str:
    detail = " ".join(str(exc).split())
    label = f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__
    return label[:157] + "..." if len(label) > 160 else label


def _try_lead_dev_stamp(
    *, title: str, proj: str, source_chat_id: str | None, spec_markdown: str,
    spec_for_lead: str, target_repo: Path, board_root: Path, draft_dir: Path,
    model: str, started_at: datetime, active_since: float, is_quick_fix: bool = False,
    libraries: list[str] | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    from factory.lead_dev import plan_spec

    with track_slicing_job(title, proj, started_at=started_at, active_since=active_since):
        try:
            plan = plan_spec(
                spec_for_lead, target_repo,
                answers=["Proceed with sensible defaults and slice directly into Work Orders."],
                model=model, board_root=board_root, is_quick_fix=is_quick_fix,
                project=proj, libraries=libraries,
            )
        except SystemPausedError:
            raise
        except (RuntimeError, ValueError, OSError, KeyError, TypeError) as exc:
            print(f"[scroll_stamp] Lead Dev fallback ({type(exc).__name__}): {exc}", file=sys.stderr, flush=True)
            return None, _format_fallback_reason(exc)

        if plan.status != "ready" or not plan.work_orders:
            reason = "Lead Dev requested clarification" if plan.status != "ready" else "Lead Dev returned 0 work orders"
            print(f"[scroll_stamp] Lead Dev fallback: {reason}", file=sys.stderr, flush=True)
            return None, reason

        parent_id = _board.next_order_id(board_root, proj)
        parent = _build_sliced_parent(
            parent_id, title, proj, source_chat_id, spec_markdown, plan.work_orders,
            started_at=started_at, active_since=active_since, is_quick_fix=is_quick_fix,
        ).pause_active_timer()
        out = draft_dir / f"{parent_id}.json"
        out.write_text(parent.model_dump_json(indent=2) + "\n", encoding="utf-8")
        log_lead_dev_slicing(
            board_root, parent_id, plan, model=model, action="slice",
            summary=f"Sliced spec into {len(parent.slices)} slice(s)",
            fallback_tokens=(len(spec_for_lead) + len(parent.model_dump_json())) // 4,
            duration_s=time.time() - active_since, slices=len(parent.slices),
        )
        return {
            "order_id": parent_id, "order_ids": [parent_id],
            "count": len(parent.slices), "sliced": True, "path": str(out),
        }, None


def _maybe_auto_start(
    board_root: Path, res: dict[str, Any], *, auto_start: bool
) -> dict[str, Any]:
    if not auto_start:
        return res
    if len(_board.list_orders(board_root, "queue")) >= MAX_QUEUE_SIZE:
        return {**res, "queued": False, "queue_full": True}
    moved = _board.move_order(board_root, str(res["order_id"]), "draft", "queue")
    q_path = _board.stage_dir(board_root, "queue") / f"{_board.safe_order_id(moved.id)}.json"
    return {**res, "path": str(q_path), "queued": True}


def stamp_to_cauldron(
    title: str, spec_markdown: str, *, project: str = "general",
    source_chat_id: str | None = None, board_root: Path = Path("work_orders"),
    use_lead_dev: bool = False, model: str | None = None, repo_root: Path = Path("."),
    auto_start: bool = False, update_spec: bool = True, is_quick_fix: bool = False,
    libraries: list[str] | None = None, defer_if_busy: bool = False,
) -> dict[str, Any]:
    """Slice a Scroll spec with Lead Dev (optional) and write Draft (or Queue) WorkOrder JSON."""
    ensure_not_paused(board_root)
    proj = _board.slugify_project(project)
    if defer_if_busy and auto_start and use_lead_dev and queue_lock.project_has_pending_or_blocker(board_root, proj):
        return queue_lock.enqueue_pending_slice_order(
            title=title, raw_request=spec_markdown, project=proj,
            source_chat_id=source_chat_id, board_root=board_root, is_quick_fix=is_quick_fix,
        )
    draft_dir = _board.stage_dir(board_root, "draft")
    draft_dir.mkdir(parents=True, exist_ok=True)
    fallback_reason: str | None = None
    fallback_active_s = 0.0
    started_at = datetime.now(UTC)
    target_repo = ensure_project_dir(proj) if (proj and proj != "general") else repo_root
    spec_for_lead, spec_mode = _prepare_lead_spec(
        proj, target_repo, spec_markdown, update_spec=(update_spec and not is_quick_fix),
    )

    if use_lead_dev:
        slicing_since = time.time()
        libs = list(libraries) if libraries is not None else load_blueprint_libraries(proj)
        stamped, fallback_reason = _try_lead_dev_stamp(
            title=title, proj=proj, source_chat_id=source_chat_id,
            spec_markdown=spec_markdown, spec_for_lead=spec_for_lead,
            target_repo=target_repo, board_root=board_root, draft_dir=draft_dir,
            model=model or resolve_role_model("lead_dev", board_root, fallback=DEFAULT_STAMP_MODEL),
            started_at=started_at, active_since=slicing_since, is_quick_fix=is_quick_fix,
            libraries=libs,
        )
        if stamped is not None:
            return _maybe_auto_start(board_root, {**stamped, "spec_mode": spec_mode}, auto_start=auto_start)
        fallback_active_s = round(max(0.0, time.time() - slicing_since), 3)

    order_id = _board.next_order_id(board_root, proj)
    order = WorkOrder(
        id=order_id, title=title.strip() or "Scroll Spec", project=proj,
        source_chat_id=source_chat_id, goal=spec_markdown.strip(),
        status="draft", is_quick_fix=is_quick_fix, started_at=started_at, active_seconds=fallback_active_s,
    )
    path = draft_dir / f"{order_id}.json"
    path.write_text(order.model_dump_json(indent=2) + "\n", encoding="utf-8")
    res: dict[str, Any] = {
        "order_id": order_id, "order_ids": [order_id], "count": 1,
        "sliced": False, "path": str(path), "spec_mode": spec_mode,
    }
    if fallback_reason:
        res["fallback_reason"] = fallback_reason
    return _maybe_auto_start(board_root, res, auto_start=auto_start)
