"""3-worker outcome scoring, scope-drift metrics, live turn logs, and pause control."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from factory.board import safe_order_id
from factory.pause_ctrl import is_paused as _ctrl_is_paused
from factory.redact import redact_text
from factory.schemas import OutcomeLabel, ReviewResult, WorkOrder

WorkerRole = Literal["lead_dev", "coder", "reviewer", "system"]


def classify_outcome(
    verdict: str,
    score: int,
    *,
    reverted: bool = False,
    review_loops: int = 1,
    steering_count: int = 0,
) -> tuple[OutcomeLabel, float]:
    """Classify a run as good/bad/ambiguous and return a training/RAG weight (0.3-1.0)."""
    if reverted or verdict != "APPROVE" or score < 70:
        penalty = min(1.0, round(0.6 + (70 - min(score, 70)) / 100.0, 2))
        return "bad", penalty
    if score >= 85 and review_loops == 1 and steering_count == 0:
        return "good", round(min(1.0, score / 100.0), 2)
    return "ambiguous", round(max(0.3, (score / 100.0) * 0.7), 2)


def compute_scope_drift(planned_files: list[str], touched_files: list[str]) -> int:
    """Count files modified outside the Lead Dev's planned target_files list."""
    if not planned_files:
        return 0
    planned = {p.strip().removeprefix("./") for p in planned_files if p.strip()}
    touched = {t.strip().removeprefix("./") for t in touched_files if t.strip()}
    return len(touched - planned)


def is_paused(board_root: Path) -> bool:
    """Return True when the persistent pause sentinel file exists."""
    return _ctrl_is_paused(board_root)


def append_turn_log(
    board_root: Path,
    order_id: str,
    role: WorkerRole,
    action: str,
    summary: str,
    metrics: dict[str, int | float | str | bool] | None = None,
    *,
    slice_label: str | None = None,
    tokens: int = 0,
    model: str | None = None,
) -> Path:
    """Append a redacted per-turn reasoning/telemetry event for live UI tailing."""
    log_path = board_root / "meta" / f"{safe_order_id(order_id)}_log.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    clean_metrics = dict(metrics) if metrics else {}
    resolved_slice = slice_label if slice_label is not None else clean_metrics.get("slice")
    raw_tokens = tokens if tokens else clean_metrics.get("tokens", 0)
    resolved_tokens = max(0, int(raw_tokens or 0))
    raw_model = model or clean_metrics.get("served_model") or clean_metrics.get("model") or ""
    resolved_model = str(raw_model).strip() or None
    entry = {
        "timestamp": datetime.now(UTC).isoformat(),
        "order_id": order_id,
        "role": role,
        "action": action,
        "summary": redact_text(summary[:600]),
        "slice": str(resolved_slice).strip() if resolved_slice else None,
        "tokens": resolved_tokens,
        "model": resolved_model,
        "metrics": clean_metrics,
    }
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")
    return log_path


def format_lesson_chunks(
    order: WorkOrder,
    review: ReviewResult,
    outcome: OutcomeLabel,
    weight: float,
    *,
    model: str = "",
) -> list[str]:
    """Build clean, atomic, redacted lesson chunks tagged for weighted RAG retrieval."""
    chunks: list[str] = []
    model_tag = f" | model={model}" if model else ""
    for raw_lesson in review.lesson_learned:
        cleaned = redact_text(raw_lesson.strip())
        if not cleaned:
            continue
        chunk = (
            f"[{outcome.upper()} | weight={weight:.2f} | order={order.id} | "
            f"score={review.score}{model_tag}] {cleaned}"
        )
        chunks.append(chunk)
    return chunks
