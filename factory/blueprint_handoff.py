"""Active phase micro-state (phase_stage) and Save-Checkpoint handoff card persistence."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from factory import notebooks as nb_store
from factory.blueprint_roadmap import (
    add_upcoming_phase,
    merge_upcoming_phases,
    normalize_upcoming_phases,
    promote_upcoming_phase,
    remove_upcoming_phase,
)
from factory.board import STAGE_DIRS, safe_order_id, stage_dir
from factory.preview_adapters import resolve_preview_target
from factory.projects import resolve_project_dir

_BUILDING_STAGES = {"draft", "queue", "in_progress", "review"}

__all__ = [
    "add_upcoming_phase",
    "append_checkpoint_handoff",
    "compute_phase_stage",
    "merge_upcoming_phases",
    "normalize_upcoming_phases",
    "promote_upcoming_phase",
    "remove_upcoming_phase",
]


def _find_order_stage(board_root: Path, order_id: str) -> str | None:
    sid = safe_order_id(order_id)
    for stage in STAGE_DIRS:
        if (stage_dir(board_root, stage) / f"{sid}.json").is_file():
            return stage
    return None


def compute_phase_stage(blueprint: dict[str, Any], board_root: Path | None) -> str:
    """Return active phase micro-state: 'planning' | 'building' | 'ready_to_save'."""
    oid = str(blueprint.get("active_order_id") or "").strip()
    if not oid or board_root is None:
        return "planning"
    stage = _find_order_stage(board_root, oid)
    if stage == "complete":
        return "ready_to_save"
    return "building" if stage in _BUILDING_STAGES else "planning"


def _chat_sort_key(path: Path) -> tuple[str, float]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        updated = str(data.get("updated_at") or "") if isinstance(data, dict) else ""
    except (OSError, json.JSONDecodeError):
        updated = ""
    return updated, path.stat().st_mtime


def _resolve_handoff_chat_id(nb_dir: Path, source_chat_id: str | None) -> str | None:
    chats_dir = nb_dir / "chats"
    if not chats_dir.is_dir():
        return None
    if source_chat_id and str(source_chat_id).strip():
        try:
            safe_cid = nb_store.slugify(str(source_chat_id).strip())
        except ValueError:
            safe_cid = ""
        if safe_cid and (chats_dir / f"{safe_cid}.json").is_file():
            return safe_cid
    candidates = [p for p in chats_dir.glob("*.json") if p.is_file()]
    return max(candidates, key=_chat_sort_key).stem if candidates else None


def _extract_shipped_slices(wo_data: dict[str, Any], limit: int = 4) -> list[str]:
    slices = wo_data.get("slices")
    if not isinstance(slices, list):
        return []
    out: list[str] = []
    for sl in slices:
        if not isinstance(sl, dict):
            continue
        label = str(sl.get("title") or sl.get("goal") or "").strip()
        if label:
            out.append(label[:140])
        if len(out) >= limit:
            break
    return out


def _completed_phase_number(bp: dict[str, Any], order_id: str) -> int:
    for entry in reversed(bp.get("phase_history") or []):
        if str(entry.get("order_id") or "").strip() == order_id:
            return int(entry.get("phase") or 1)
    return max(1, int(bp.get("phase") or 2) - 1)


def _resolve_project_bucket(nb_root: Path, proj: str) -> tuple[str, Path] | None:
    try:
        safe = nb_store.slugify(proj)
    except ValueError:
        return None
    nb_dir = (nb_root / safe).resolve()
    if not nb_dir.is_dir() or nb_root.resolve() not in nb_dir.parents:
        return None
    return safe, nb_dir


def append_checkpoint_handoff(
    project_slug: str, wo_data: dict[str, Any], bp: dict[str, Any], *,
    project_dir: Path | None = None, notebooks_root: Path | None = None, projects_root: Path | None = None,
) -> dict[str, Any] | None:
    """Append a structured Phase Complete handoff message to the project's linked chat."""
    proj = str(project_slug or "").strip()
    if not proj or proj == "general":
        return None
    nb_root = notebooks_root or nb_store.DEFAULT_ROOT
    resolved = _resolve_project_bucket(nb_root, proj)
    if resolved is None:
        return None
    safe, nb_dir = resolved
    chat_id = _resolve_handoff_chat_id(nb_dir, wo_data.get("source_chat_id"))
    if not chat_id:
        return None

    order_id = str(wo_data.get("id") or "").strip()
    chat = nb_store.load_chat(nb_root, safe, chat_id)
    messages = list(chat.get("messages") or [])
    if order_id and any(isinstance(m.get("handoff"), dict) and m["handoff"].get("order_id") == order_id for m in messages):
        return {"chat_id": chat_id, "appended": False}

    pdir = project_dir if project_dir is not None else (
        resolve_project_dir(safe, projects_root=projects_root) if projects_root is not None else resolve_project_dir(safe)
    )
    phase_completed = _completed_phase_number(bp, order_id)
    next_phase = int(bp.get("phase") or (phase_completed + 1))
    title = str(wo_data.get("title") or f"{safe} — Phase {phase_completed}").strip()
    upcoming = normalize_upcoming_phases(bp.get("upcoming_phases"))
    handoff: dict[str, Any] = {
        "phase_completed": phase_completed,
        "next_phase": next_phase,
        "order_id": order_id,
        "title": title,
        "shipped_slices": _extract_shipped_slices(wo_data),
        "previewable": bool(resolve_preview_target(pdir)),
        "next_upcoming": dict(upcoming[0]) if upcoming else None,
    }
    summary_text = f"Phase {phase_completed} Merged to main · {order_id} ({title}). Ready to plan Phase {next_phase}."
    messages.append({"role": "assistant", "content": summary_text, "handoff": handoff})
    chat["messages"] = messages
    nb_store.save_chat(nb_root, safe, chat)
    return {"chat_id": chat_id, "appended": True, "handoff": handoff}
