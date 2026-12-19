"""Pydantic v2 schemas for Work Orders, Reviews, and 3-Worker Telemetry."""

import time
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

OrderStatus = Literal[
    "clarifying",
    "draft",
    "queue",
    "in_progress",
    "review",
    "complete",
    "saved",
    "failed",
]
OutcomeLabel = Literal["good", "bad", "ambiguous"]


SliceStatus = Literal["pending", "in_progress", "complete", "failed", "superseded"]


class WorkOrderSlice(BaseModel):
    """Immutable ordered sub-step inside a parent WorkOrder."""

    id: str
    title: str
    goal: str
    target_files: list[str] = Field(default_factory=list)
    acceptance_tests: list[str] = Field(default_factory=list)
    status: SliceStatus = "pending"
    tokens: int = 0


class WorkOrder(BaseModel):
    """Structured task dispatched from Lead Dev to the local Coder."""

    id: str
    title: str
    project: str = "general"
    source_chat_id: str | None = None
    goal: str
    status: OrderStatus = "draft"
    target_files: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    acceptance_tests: list[str] = Field(default_factory=list)
    clarifying_questions: list[str] = Field(default_factory=list)
    steering_notes: list[str] = Field(default_factory=list)
    slices: list[WorkOrderSlice] = Field(default_factory=list)
    recovery_attempts: int = 0
    recovery_error_sig: str = ""
    priority: int = 0
    is_quick_fix: bool = False
    pending_slice: bool = False
    raw_request: str = ""
    parked_on_error: bool = False
    parked_reason: str = ""
    checkpoint_commit: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    started_at: datetime | None = None
    completed_at: datetime | None = None
    active_seconds: float = 0.0
    active_since: float | None = None

    def start_active_timer(self, now: float | None = None) -> "WorkOrder":
        """Start active worker timer if not already running and return updated WorkOrder."""
        if self.active_since is not None:
            return self
        return self.model_copy(update={"active_since": time.time() if now is None else now})

    def pause_active_timer(self, now: float | None = None) -> "WorkOrder":
        """Accumulate elapsed active worker time into active_seconds and clear active_since."""
        if self.active_since is None:
            return self
        ts = time.time() if now is None else now
        elapsed = round(self.active_seconds + max(0.0, ts - self.active_since), 3)
        return self.model_copy(update={"active_seconds": elapsed, "active_since": None})


class ReviewResult(BaseModel):
    """Stateless Reviewer verdict returned for a completed diff."""

    verdict: Literal["APPROVE", "REJECT"]
    score: int = Field(ge=0, le=100)
    summary: str
    issues: list[str] = Field(default_factory=list)
    lesson_learned: list[str] = Field(default_factory=list)
    tokens_used: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    served_model: str = ""
    duration_s: float = 0.0
    avg_watts: float | None = None
    watts_measured: bool = False


class SearchStats(BaseModel):
    """Per-role private SearXNG usage, latency, and fact-promotion counters."""

    calls: int = 0
    successes: int = 0
    failures: int = 0
    facts_promoted: int = 0
    latency_s: float = 0.0


class LeadDevStats(BaseModel):
    """Per-order planning quality and scope-drift metrics for the Lead Dev."""

    model: str = ""
    served_model: str = ""
    prompt_version: str = "v1"
    clarifying_rounds: int = 0
    draft_edited_by_human: bool = False
    planned_files: int = 0
    scope_drift_files: int = 0
    first_pass_success: bool = False
    latency_s: float = 0.0
    avg_watts: float | None = None
    watts_measured: bool = False
    tokens: int = 0
    slices: int = 0
    search: SearchStats = Field(default_factory=SearchStats)


class ReviewerStats(BaseModel):
    """Per-order calibration and false-flag metrics for the Reviewer."""

    model: str = ""
    served_model: str = ""
    prompt_version: str = "v1"
    verdict: Literal["APPROVE", "REJECT"] | None = None
    score: int | None = None
    issue_count: int = 0
    json_clean: bool = True
    human_override: bool = False
    latency_s: float = 0.0
    avg_watts: float | None = None
    watts_measured: bool = False


class OrderTelemetry(BaseModel):
    """Per-order execution, trajectory, and 3-worker attribution metrics."""

    schema_version: int = 1
    order_id: str
    model: str
    prompt_version: str = "v1"
    duration_s: float = 0.0
    ttft_s: float = 0.0
    turns: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    prefill_tps: float = 0.0
    decode_tps: float = 0.0
    ruff_retries: int = 0
    pytest_retries: int = 0
    review_loops: int = 0
    files_touched: int = 0
    lines_added: int = 0
    lines_removed: int = 0
    first_pass_clean: bool = False
    step_efficiency: float = Field(default=1.0, ge=0.0, le=1.0)
    plan_adherence: float = Field(default=1.0, ge=0.0, le=1.0)
    error_recovery_rate: float = Field(default=1.0, ge=0.0, le=1.0)
    result_utilization: float = Field(default=1.0, ge=0.0, le=1.0)
    score: int | None = None
    human_rating: int | None = Field(default=None, ge=1, le=5)
    outcome: OutcomeLabel | None = None
    outcome_weight: float = 0.0
    reverted: bool = False
    rag_chunk_ids: list[str] = Field(default_factory=list)
    rag_chunk_utilities: dict[str, float] = Field(default_factory=dict)
    search: SearchStats = Field(default_factory=SearchStats)
    lead_dev: LeadDevStats | None = None
    reviewer: ReviewerStats | None = None
    action_summary: str = ""
    extra: dict[str, Any] = Field(default_factory=dict)
