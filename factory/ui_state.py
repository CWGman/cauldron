"""Board state assembly, gates, preview resolution, and active worker tracking."""

import json
import subprocess
from pathlib import Path
from typing import Any

from factory import projects as projects_mod
from factory import wol as wol_mod
from factory.board import STAGE_DIRS, list_orders, safe_order_id, stage_dir
from factory.failover import load_failover_config
from factory.git_ops import current_branch
from factory.model_runtime import (
    clear_all_worker_slots,
    get_active_worker_slot,
    get_runtime_model_state,
    get_slicing_jobs,
    track_slicing_job,
)
from factory.models import (
    DEFAULT_MODELS,
    get_models_payload,
    load_active_models,
    save_active_models,
)
from factory.pause_ctrl import set_paused
from factory.preview_adapters import (
    PREVIEW_BLOCKED_NAMES,
    PREVIEW_BLOCKED_SUFFIXES,
    resolve_preview_file,
)
from factory.projects import PREVIEW_CANDIDATES, ensure_project_dir, find_preview_entry
from factory.queue_lock import annotate_queue_blockers, load_auto_checkpoint
from factory.scroll_api import handle_scroll_post as _orig_handle_scroll_post
from factory.scroll_context import get_rag_reason, rag_available, searxng_configured
from factory.scroll_voice import voice_capabilities
from factory.telemetry import is_paused
from factory.trash import list_trash
from factory.ui_metrics import (
    compute_overall_stats,
    fetch_gpu_summary,
    order_with_tokens,
)
from factory.wol import is_llama_healthy

STAGES = ("draft", "queue", "in_progress", "review", "complete", "saved", "failed")
DEFAULT_GATES: dict[str, bool] = {"confirm_writes": True, "confirm_shell": True, "block_out_of_scope": True}

def handle_scroll_post(*args: Any, **kwargs: Any) -> Any:
    """Delegate POST /api/scroll/* requests to scroll_api (slots tracked atomically there)."""
    return _orig_handle_scroll_post(*args, **kwargs)


def resolve_active_worker_state(orders: dict[str, list[dict[str, Any]]], paused: bool) -> dict[str, str]:
    """Return atomic {'worker', 'target'} for the active rig slot, or N/A when paused/idle."""
    if paused:
        return {"worker": "N/A", "target": ""}
    if (slot := get_active_worker_slot()) is not None:
        return slot
    if (jobs := get_slicing_jobs()):
        proj = str(jobs[-1].get("project") or "general").strip() or "general"
        return {"worker": "Lead Dev", "target": f"Slicing {proj}"}
    if orders.get("review"):
        return {"worker": "Reviewer", "target": str(orders["review"][0].get("id") or "")}
    if orders.get("in_progress"):
        return {"worker": "Coder", "target": str(orders["in_progress"][0].get("id") or "")}
    return {"worker": "N/A", "target": ""}


def resolve_active_worker(orders: dict[str, list[dict[str, Any]]], paused: bool) -> str:
    """Return the worker currently using the rig, or N/A when paused or idle."""
    return resolve_active_worker_state(orders, paused)["worker"]


def load_gates(board_root: Path) -> dict[str, bool]:
    """Load toggleable Coder gate settings from work_orders/meta/gates.json."""
    path = board_root / "meta" / "gates.json"
    if not path.is_file():
        return dict(DEFAULT_GATES)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {k: bool(data.get(k, v)) for k, v in DEFAULT_GATES.items()}
    except (OSError, json.JSONDecodeError):
        return dict(DEFAULT_GATES)


def save_gates(board_root: Path, updates: dict[str, Any]) -> dict[str, bool]:
    """Persist updated Coder gate toggles to work_orders/meta/gates.json."""
    current = load_gates(board_root)
    for k in DEFAULT_GATES:
        if k in updates:
            current[k] = bool(updates[k])
    meta_dir = board_root / "meta"
    meta_dir.mkdir(parents=True, exist_ok=True)
    (meta_dir / "gates.json").write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")
    return current


def _read_order_project(path: Path) -> str:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return str(data.get("project") or "").strip()
    except (OSError, ValueError):
        return ""


def _find_order_project(board_root: Path, order_id: str) -> str:
    sid = safe_order_id(order_id)
    for st in STAGE_DIRS:
        p = stage_dir(board_root, st) / f"{sid}.json"
        if p.is_file():
            return _read_order_project(p)
    return ""


def order_repo(board_root: Path, order_id: str, fallback: Path) -> Path:
    """Resolve ~/projects/<wo.project> for an order, or fall back to --repo."""
    proj = _find_order_project(board_root, order_id)
    return ensure_project_dir(proj) if (proj and proj != "general") else fallback


def resolve_existing_order_repo(board_root: Path, order_id: str, fallback: Path) -> Path | None:
    """Resolve ~/projects/<wo.project> without creating it; return None if removed from disk."""
    proj = _find_order_project(board_root, order_id)
    if not proj or proj == "general":
        return fallback if fallback.is_dir() else None
    try:
        pdir = projects_mod.resolve_project_dir(proj)
    except ValueError:
        return None
    return pdir if (pdir is not None and pdir.is_dir()) else None


def build_state_payload(repo_root: Path, board_root: Path) -> dict[str, Any]:
    """Assemble live board, courier event, Hero-in-the-Loop, and warm-up state."""
    health_url, wol_on, gpu = wol_mod.resolve_health_url(), bool(wol_mod.resolve_wol_mac()), fetch_gpu_summary()
    obs_watts = float(gpu["watts"]) if (gpu.get("enabled") and float(gpu.get("watts") or 0) > 0) else None
    orders = {s: [order_with_tokens(board_root, o, observed_watts=obs_watts) for o in list_orders(board_root, s)] for s in STAGES}
    annotate_queue_blockers(board_root, orders["queue"])
    for wo in orders["saved"]:
        proj = str(wo.get("project") or "").strip()
        wo["project_exists"] = repo_root.is_dir() if (not proj or proj == "general") else projects_mod.project_dir_exists(proj)
    event_path = board_root / "meta" / "last_event.json"
    last_event = json.loads(event_path.read_text(encoding="utf-8")) if event_path.is_file() else None
    try:
        branch = current_branch(repo_root)
    except (RuntimeError, OSError, subprocess.CalledProcessError):
        branch = "unknown"
    paused = is_paused(board_root)
    node_name = wol_mod.resolve_node_name(health_url)
    node_healthy = is_llama_healthy(health_url, timeout_s=0.35) if health_url else None
    rag_ok, rt_model = rag_available(), get_runtime_model_state()
    worker_state = resolve_active_worker_state(orders, paused)
    return {
        "orders": orders, "trash": list_trash(board_root, repo_root=repo_root),
        "slicing": get_slicing_jobs(), "paused": paused, "last_event": last_event, "branch": branch,
        "preview_entry": find_preview_entry(repo_root),
        "node_name": node_name, "node_healthy": node_healthy, "body_box_healthy": node_healthy,
        "overall": compute_overall_stats(board_root), "gates": load_gates(board_root),
        "models": load_active_models(board_root), "failover": load_failover_config(board_root),
        "gpu": gpu,
        "active_model": rt_model["active_model"], "switching_model": rt_model["switching_model"],
        "capabilities": {
            "wol": wol_on, "node_health": bool(health_url), "body_box_health": bool(health_url),
            "dcgm": bool(gpu.get("enabled")), "searxng": searxng_configured(),
            "rag": rag_ok, "rag_reason": "" if rag_ok else get_rag_reason(),
            **voice_capabilities(),
        },
        "active_worker": worker_state["worker"],
        "active_target": worker_state["target"],
        "auto_checkpoint": load_auto_checkpoint(board_root),
    }


def _pause_active_orders(board_root: Path) -> None:
    """Accumulate active_seconds and clear active_since for orders in active worker stages."""
    for stage in ("in_progress", "review"):
        for order in list_orders(board_root, stage):
            if order.active_since is not None:
                path = stage_dir(board_root, stage) / f"{safe_order_id(order.id)}.json"
                path.write_text(order.pause_active_timer().model_dump_json(indent=2) + "\n", encoding="utf-8")


def toggle_hero_in_the_loop(board_root: Path) -> bool:
    """Toggle global persistent pause; when ON, abort active LLM/sandbox work immediately."""
    if is_paused(board_root):
        return set_paused(board_root, False)
    clear_all_worker_slots()
    _pause_active_orders(board_root)
    return set_paused(board_root, True)


__all__ = [
    "DEFAULT_GATES", "DEFAULT_MODELS", "PREVIEW_BLOCKED_NAMES", "PREVIEW_BLOCKED_SUFFIXES",
    "PREVIEW_CANDIDATES", "STAGES", "build_state_payload", "find_preview_entry",
    "get_models_payload", "get_slicing_jobs", "handle_scroll_post", "load_active_models", "load_gates",
    "order_repo", "resolve_active_worker", "resolve_active_worker_state",
    "resolve_existing_order_repo", "resolve_preview_file",
    "save_active_models", "save_gates", "toggle_hero_in_the_loop", "track_slicing_job",
]
