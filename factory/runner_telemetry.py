"""Run metrics container, diff stats, and telemetry/dataset persistence."""

import time
from dataclasses import dataclass, field
from pathlib import Path

from factory.board import append_dataset_record, move_order, safe_order_id, stage_dir
from factory.lead_dev_meta import save_telemetry_preserving_lead_dev as save_telemetry
from factory.redact import redact_text
from factory.reviewer import DEFAULT_MODEL
from factory.run_helpers import compute_trajectory_metrics, to_search_stats
from factory.schemas import (
    LeadDevStats,
    OrderTelemetry,
    ReviewerStats,
    ReviewResult,
    WorkOrder,
)
from factory.telemetry import (
    append_turn_log,
    classify_outcome,
    compute_scope_drift,
    format_lesson_chunks,
)
from factory.web_search import SearchTelemetry


@dataclass
class RunMetrics:
    """Mutable counters and artifacts accumulated across a Work Order run."""

    turns: int = 0
    ruff_fails: int = 0
    pytest_fails: int = 0
    review_loops: int = 0
    coder_prompt_chars: int = 0
    coder_out_chars: int = 0
    reviewer_tokens: int = 0
    feedback: str = ""
    git_diff: str = ""
    slice_diff: str = ""
    gate_out: str = ""
    review: ReviewResult | None = None
    review_lat: float = 0.0
    paused: bool = False
    active_slice: str | None = None
    last_coder_model: str = ""
    power_samples: list[tuple[float, float]] = field(default_factory=list)
    search_tel: SearchTelemetry = field(default_factory=SearchTelemetry)


def _classify_diff_line(line: str, files: list[str]) -> tuple[int, int]:
    if line.startswith("+++ b/"):
        files.append(line[6:].strip())
        return 0, 0
    if line.startswith("# UNTRACKED: "):
        files.append(line[13:].strip())
        return 0, 0
    if line.startswith("+") and not line.startswith("+++"):
        return 1, 0
    if line.startswith("-") and not line.startswith("---"):
        return 0, 1
    return 0, 0


def diff_stats(git_diff: str) -> tuple[list[str], int, int]:
    """Extract touched file paths, added lines, and removed lines from a unified diff."""
    files: list[str] = []
    added = removed = 0
    for line in git_diff.splitlines():
        d_add, d_rem = _classify_diff_line(line, files)
        added += d_add
        removed += d_rem
    return files, added, removed


def _coder_tokens(metrics: RunMetrics) -> tuple[int, int]:
    prompt_tok = max(1, metrics.coder_prompt_chars // 4) if metrics.coder_prompt_chars else 0
    comp_chars = metrics.coder_out_chars + len(metrics.git_diff)
    comp_tok = max(1, comp_chars // 4) if comp_chars else 0
    return prompt_tok, comp_tok


def compute_worker_tokens(order: WorkOrder, metrics: RunMetrics) -> dict[str, int]:
    """Compute live per-worker token totals for mid-run and final telemetry."""
    prompt_tok, comp_tok = _coder_tokens(metrics)
    slice_tok = sum(int(sl.tokens or 0) for sl in order.slices)
    return {
        "scroll": max(1, len(order.goal) // 4) if order.goal else 0,
        "lead_dev": max(1, len(order.model_dump_json()) // 4),
        "coder": max(prompt_tok + comp_tok, slice_tok),
        "reviewer": metrics.reviewer_tokens,
    }


def _measured_watts(metrics: RunMetrics) -> float | None:
    if not metrics.power_samples:
        return None
    total_d = sum(d for _, d in metrics.power_samples)
    return round(sum(w * d for w, d in metrics.power_samples) / total_d, 1) if total_d > 0 else round(metrics.power_samples[-1][0], 1)


def _reviewer_stats(metrics: RunMetrics) -> ReviewerStats:
    rv = metrics.review
    return ReviewerStats(
        model=DEFAULT_MODEL, served_model=rv.served_model if rv else "",
        verdict=rv.verdict if rv else None, score=rv.score if rv else None,
        issue_count=len(rv.issues) if rv else 0, latency_s=metrics.review_lat,
        avg_watts=rv.avg_watts if rv else None, watts_measured=bool(rv.watts_measured) if rv else False,
    )


def save_live_telemetry(
    order: WorkOrder, metrics: RunMetrics, *,
    board_root: Path, coder_model: str, is_local: bool, start_ts: float,
) -> Path:
    """Persist running worker_tokens and mid-run stats to work_orders/meta/<id>.json."""
    prompt_tok, comp_tok = _coder_tokens(metrics)
    extra = {"in_progress": True, "worker_tokens": compute_worker_tokens(order, metrics)}
    if (avg_w := _measured_watts(metrics)) is not None:
        extra.update({"avg_watts": avg_w, "watts_measured": True})
    if metrics.gate_out:
        extra["gate_out"] = redact_text(metrics.gate_out[-8000:])
    if not is_local:
        extra["same_family_review"] = True
    eff_model = metrics.last_coder_model or coder_model
    tel = OrderTelemetry(
        order_id=order.id, model=eff_model, duration_s=round(time.monotonic() - start_ts, 2),
        turns=metrics.turns, ruff_retries=metrics.ruff_fails, pytest_retries=metrics.pytest_fails,
        review_loops=metrics.review_loops, prompt_tokens=prompt_tok, completion_tokens=comp_tok,
        search=to_search_stats(metrics.search_tel),
        lead_dev=LeadDevStats(planned_files=len(order.target_files)),
        reviewer=_reviewer_stats(metrics),
        action_summary=metrics.review.summary if metrics.review else "Running...",
        extra=extra,
    )
    return save_telemetry(board_root, tel)


def fail_crashed_order(board_root: Path, order: WorkOrder, metrics: RunMetrics, exc: Exception) -> WorkOrder:
    """Log an unexpected runner crash to meta trace and move any stranded active WO to failed/."""
    msg = f"Runner crashed ({type(exc).__name__}): {redact_text(str(exc))}"
    metrics.feedback = msg
    append_turn_log(board_root, order.id, "system", "error", msg, slice_label=metrics.active_slice)
    sid = safe_order_id(order.id)
    for stage in ("review", "in_progress", "queue"):
        if (stage_dir(board_root, stage) / f"{sid}.json").is_file():
            return move_order(board_root, order.id, stage, "failed")
    return order


def build_and_save_telemetry(
    order: WorkOrder, metrics: RunMetrics, *,
    board_root: Path, dataset_path: Path, coder_model: str, is_local: bool, start_ts: float,
) -> OrderTelemetry:
    """Compute final OrderTelemetry, save it, and append dataset/lesson records."""
    coder_prompt_tok, coder_comp_tok = _coder_tokens(metrics)
    touched, added, removed = diff_stats(metrics.git_diff)
    drift = compute_scope_drift(order.target_files, touched)
    traj = compute_trajectory_metrics(
        status=order.status, turns=metrics.turns, ruff_fails=metrics.ruff_fails,
        pytest_fails=metrics.pytest_fails, review_loops=metrics.review_loops,
        planned_files=len(order.target_files), scope_drift_files=drift,
    )
    review = metrics.review
    verdict, score = (review.verdict, review.score) if review else ("REJECT", 0)
    outcome, weight = classify_outcome(
        verdict, score, review_loops=max(1, metrics.review_loops), steering_count=len(order.steering_notes),
    )
    extra = {"worker_tokens": compute_worker_tokens(order, metrics)}
    if (avg_w := _measured_watts(metrics)) is not None:
        extra.update({"avg_watts": avg_w, "watts_measured": True})
    if metrics.gate_out:
        extra["gate_out"] = redact_text(metrics.gate_out[-8000:])
    if not is_local:
        extra["same_family_review"] = True
    eff_model = metrics.last_coder_model or coder_model
    tel = OrderTelemetry(
        order_id=order.id, model=eff_model, duration_s=round(time.monotonic() - start_ts, 2),
        turns=metrics.turns, ruff_retries=metrics.ruff_fails, pytest_retries=metrics.pytest_fails,
        review_loops=metrics.review_loops, files_touched=len(touched), lines_added=added,
        lines_removed=removed, first_pass_clean=bool(traj["first_pass_clean"]),
        step_efficiency=float(traj["step_efficiency"]), plan_adherence=float(traj["plan_adherence"]),
        error_recovery_rate=float(traj["error_recovery_rate"]), score=score, outcome=outcome,
        outcome_weight=weight, search=to_search_stats(metrics.search_tel),
        lead_dev=LeadDevStats(
            planned_files=len(order.target_files), scope_drift_files=drift,
            first_pass_success=bool(traj["first_pass_clean"]),
        ),
        reviewer=_reviewer_stats(metrics), prompt_tokens=coder_prompt_tok,
        completion_tokens=coder_comp_tok,
        action_summary=review.summary if review else (metrics.feedback or "Paused or failed gates."), extra=extra,
    )
    save_telemetry(board_root, tel)
    if review is not None:
        append_dataset_record(dataset_path, order, metrics.git_diff, review)
        lessons = format_lesson_chunks(order, review, outcome, weight, model=tel.model)
        if lessons:
            append_turn_log(board_root, order.id, "system", "lessons", "\n".join(lessons), slice_label=None, tokens=0)
    return tel
