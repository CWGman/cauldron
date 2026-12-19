"""Modular helpers for A/B coder model selection, gated search, and trajectory metrics."""

import os
import random
from pathlib import Path

from factory.board import safe_order_id, stage_dir
from factory.schemas import SearchStats, WorkOrder
from factory.telemetry import append_turn_log
from factory.web_search import SearchTelemetry, search_searxng
from factory.wol import ensure_body_box_ready, is_wol_configured

LOCAL_CODER_MODEL = "local-qwen36-moe-abliterated"
CLOUD_CODER_MODEL = "cloud-reviewer"


def pick_coder_model(
    cloud_ratio: float = 0.0,
    *,
    local_model: str = LOCAL_CODER_MODEL,
    cloud_model: str = CLOUD_CODER_MODEL,
    rng: random.Random | None = None,
) -> tuple[str, bool]:
    """Return (model_alias, is_local) using a per-order A/B split (0.0=local, 0.5=50/50)."""
    ratio = max(0.0, min(1.0, cloud_ratio))
    draw = (rng or random).random()
    if draw < ratio:
        return cloud_model, False
    return local_model, True


def lookup_error_hints(
    gate_output: str,
    telemetry: SearchTelemetry,
    *,
    max_results: int = 2,
) -> str:
    """Run one redacted SearXNG lookup for the first failing error line (Coder role)."""
    err_line = next(
        (
            line.strip()
            for line in gate_output.splitlines()
            if any(tok in line for tok in ("Error:", "FAILED ", "E   ", "ruff"))
        ),
        "",
    )
    if not err_line:
        return ""
    hits = search_searxng(
        err_line[:160], role="coder", max_results=max_results, telemetry=telemetry
    )
    return "\n".join(f"- {h['title']}: {h['snippet']} ({h['url']})" for h in hits)


def to_search_stats(telemetry: SearchTelemetry) -> SearchStats:
    """Convert runtime SearchTelemetry counters into a Pydantic SearchStats model."""
    return SearchStats(
        calls=telemetry.calls,
        successes=telemetry.successes,
        failures=telemetry.failures,
        facts_promoted=telemetry.facts_promoted,
        latency_s=telemetry.latency_s,
    )


def compute_trajectory_metrics(
    *,
    status: str,
    turns: int,
    ruff_fails: int,
    pytest_fails: int,
    review_loops: int,
    planned_files: int,
    scope_drift_files: int,
) -> dict[str, float | bool]:
    """Compute first_pass_clean, step_efficiency, plan_adherence, and error_recovery_rate."""
    total_gate_fails = ruff_fails + pytest_fails
    succeeded = status in ("complete", "saved")
    first_pass_clean = (
        succeeded
        and turns == 1
        and total_gate_fails == 0
        and review_loops <= 1
    )
    step_efficiency = round(1.0 / max(1, turns), 3) if succeeded else 0.0
    denom = max(1, planned_files + scope_drift_files)
    plan_adherence = round(max(0.0, 1.0 - (scope_drift_files / denom)), 3)
    if total_gate_fails == 0:
        error_recovery_rate = 1.0
    else:
        recovered = 1.0 if succeeded else 0.0
        error_recovery_rate = round(recovered / total_gate_fails, 3)

    return {
        "first_pass_clean": first_pass_clean,
        "step_efficiency": step_efficiency,
        "plan_adherence": plan_adherence,
        "error_recovery_rate": error_recovery_rate,
    }


def format_slice_label(order: WorkOrder, slice_idx: int | None) -> str | None:
    """Format an active slice label like '2/6 · runner.js' or None for unsliced WOs."""
    if slice_idx is None or not order.slices or not (0 <= slice_idx < len(order.slices)):
        return None
    sl = order.slices[slice_idx]
    prefix = f"{slice_idx + 1}/{len(order.slices)}"
    hint = (sl.target_files[0].rsplit("/", 1)[-1] if sl.target_files else sl.title).strip()
    if not hint:
        return prefix
    if len(hint) > 28:
        hint = hint[:27].rstrip() + "…"
    return f"{prefix} · {hint}"


def ensure_coder_ready(board_root: Path, order_id: str, *, wake_body_box: bool, is_local: bool) -> None:
    """Wake the remote inference node when configured and needed, raising on warm-up timeout."""
    if not (wake_body_box and is_local and is_wol_configured()):
        return
    ready = ensure_body_box_ready(
        on_poll=lambda n: append_turn_log(board_root, order_id, "system", "warmup", f"Waiting for inference node #{n}")
    )
    if not ready:
        raise RuntimeError("inference node did not become healthy before timeout")


def load_gateway_env(env_path: Path = Path("gateway/.env")) -> None:
    """Load missing environment variables from gateway/.env for CLI execution."""
    if not env_path.is_file():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def save_order_in_place(board_root: Path, order: WorkOrder) -> None:
    """Persist updated slice statuses/tokens to the order's current stage file."""
    path = stage_dir(board_root, order.status) / f"{safe_order_id(order.id)}.json"
    path.write_text(order.model_dump_json(indent=2) + "\n", encoding="utf-8")


def is_final_slice(order: WorkOrder, slice_idx: int | None) -> bool:
    """Return True when order has no slices or slice_idx is the last active/pending slice."""
    return not order.slices or slice_idx is None or not any(
        s.status not in ("complete", "superseded") for s in order.slices[slice_idx + 1 :]
    )


def pending_slices(order: WorkOrder) -> tuple[list[tuple[int, int | None]], int]:
    """Return ([(slice_pos, slice_idx), ...], total_slices) for remaining work."""
    if not order.slices:
        return [(0, None)], 1
    return [(i, i) for i, s in enumerate(order.slices) if s.status not in ("complete", "superseded")], len(order.slices)


def ensure_timer_paused(board_root: Path, order: WorkOrder) -> WorkOrder:
    """Accumulate and clear active_since in place if order is still in an active stage."""
    if order.active_since is not None and order.status in ("in_progress", "review"):
        order = order.pause_active_timer()
        save_order_in_place(board_root, order)
    return order
