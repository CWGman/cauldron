"""HTTP API handlers for Project Adaptive Blueprint read/write and Phase build handoff."""

from __future__ import annotations

import json
from http import HTTPStatus
from pathlib import Path
from typing import Any

from factory import blueprint as bp_store
from factory import scroll_stamp
from factory.blueprint_handoff import compute_phase_stage
from factory.model_runtime import track_worker_slot
from factory.pause_ctrl import SystemPausedError, ensure_not_paused


def with_stage(bp: dict[str, Any], board_root: Path | None) -> dict[str, Any]:
    return {**bp, "phase_stage": compute_phase_stage(bp, board_root)}


def error_response(exc: Exception) -> tuple[dict[str, Any], HTTPStatus]:
    status = HTTPStatus.NOT_FOUND if isinstance(exc, FileNotFoundError) else HTTPStatus.BAD_REQUEST
    return {"error": str(exc)}, status


def _read_order_slices(order_path: str | None) -> list[dict[str, Any]]:
    if not order_path or not (path := Path(order_path)).is_file():
        return []
    try:
        slices = json.loads(path.read_text(encoding="utf-8")).get("slices")
        return list(slices) if isinstance(slices, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def get_blueprint(
    params: dict[str, list[str]], nb_root: Path, _repo_root: Path | None = None, board_root: Path | None = None
) -> tuple[dict[str, Any], HTTPStatus]:
    """Handle GET /api/scroll/blueprint?project=<slug> (rejects non-project buckets with 400)."""
    slug = (params.get("project") or params.get("notebook") or [""])[0].strip()
    if not slug:
        return {"error": "Project is required"}, HTTPStatus.BAD_REQUEST
    try:
        return with_stage(bp_store.load_blueprint(nb_root, slug), board_root), HTTPStatus.OK
    except (FileNotFoundError, ValueError) as exc:
        return error_response(exc)


def post_blueprint(
    body: dict[str, Any], nb_root: Path, board_root: Path
) -> tuple[dict[str, Any], HTTPStatus]:
    """Handle POST /api/scroll/blueprint for manual active-phase slot/library/lock edits."""
    slug = str(body.get("project") or body.get("notebook") or "").strip()
    if not slug:
        return {"error": "Project is required"}, HTTPStatus.BAD_REQUEST
    patch = {k: v for k, v in body.items() if k not in {"project", "notebook"}}
    try:
        updated = bp_store.save_blueprint(nb_root, slug, patch, user_edit=True)
        return with_stage(updated, board_root), HTTPStatus.OK
    except (FileNotFoundError, ValueError) as exc:
        return error_response(exc)


def post_blueprint_roadmap(
    body: dict[str, Any], nb_root: Path, board_root: Path
) -> tuple[dict[str, Any], HTTPStatus]:
    """Handle POST /api/scroll/blueprint/roadmap (add | remove | promote upcoming_phases)."""
    slug = str(body.get("project") or body.get("notebook") or "").strip()
    if not slug:
        return {"error": "Project is required"}, HTTPStatus.BAD_REQUEST
    action = str(body.get("action") or "").strip().lower()
    try:
        updated, item = bp_store.mutate_upcoming_phases(
            nb_root, slug, action, item_id=str(body.get("id") or ""),
            title=str(body.get("title") or ""), summary=str(body.get("summary") or ""),
        )
        return {**with_stage(updated, board_root), "item": item}, HTTPStatus.OK
    except (FileNotFoundError, ValueError) as exc:
        return error_response(exc)


def _missing_build_slots(bp: dict[str, Any]) -> list[str]:
    return ["core_goal"] if not str((bp.get("slots") or {}).get("core_goal") or "").strip() else []


def format_build_result(
    stamped: dict[str, Any], title: str, updated_bp: dict[str, Any], extra: dict[str, Any]
) -> dict[str, Any]:
    slices = _read_order_slices(stamped.get("path"))
    out: dict[str, Any] = {
        "order_id": str(stamped["order_id"]), "title": title, "blueprint": updated_bp,
        "slices": slices, "count": int(stamped.get("count") or len(slices) or 1),
        "sliced": bool(stamped.get("sliced", False)), "queued": bool(stamped.get("queued", False)),
        "queue_full": bool(stamped.get("queue_full", False)), "spec_mode": str(stamped.get("spec_mode") or ""),
        **extra,
    }
    if stamped.get("fallback_reason"):
        out["fallback_reason"] = stamped["fallback_reason"]
    return out


def stamp_project_spec(
    *, slug: str, title: str, spec_md: str, body: dict[str, Any], board_root: Path,
    auto_start: bool, update_spec: bool, libraries: list[str],
) -> dict[str, Any]:
    chat_id = str(body["chat_id"]) if body.get("chat_id") else None
    model = str(body["model"]) if body.get("model") else None
    with track_worker_slot("lead_dev", "Lead Dev", f"Slicing {slug}"):
        return scroll_stamp.stamp_to_cauldron(
            title, spec_md, project=slug, source_chat_id=chat_id, board_root=board_root,
            use_lead_dev=True, model=model, auto_start=auto_start, update_spec=update_spec,
            libraries=libraries,
        )


def post_blueprint_build(
    body: dict[str, Any], nb_root: Path, board_root: Path
) -> tuple[dict[str, Any], HTTPStatus]:
    """Compile Blueprint spec, stamp via Lead Dev, and record active_order_id (no phase bump)."""
    slug = str(body.get("notebook") or body.get("project") or "").strip()
    if not slug:
        return {"error": "Project notebook is required"}, HTTPStatus.BAD_REQUEST
    phase_mode = str(body.get("phase_mode") or "active").strip()
    if phase_mode not in {"active", "next_prep"}:
        return {"error": f"Invalid phase_mode: {phase_mode}"}, HTTPStatus.BAD_REQUEST
    is_prep = phase_mode == "next_prep"
    try:
        ensure_not_paused(board_root)
        bp = bp_store.load_blueprint(nb_root, slug)
        target_bp = bp_store.build_next_prep_blueprint(bp) if is_prep else bp
    except SystemPausedError as exc:
        return {"error": str(exc)}, HTTPStatus.CONFLICT
    except (FileNotFoundError, ValueError) as exc:
        return error_response(exc)

    missing = _missing_build_slots(target_bp)
    if missing:
        return {"error": f"Fill required blueprint slots before building: {', '.join(missing)}"}, HTTPStatus.BAD_REQUEST

    phase = int(target_bp["phase"])
    title = str(body.get("title") or "").strip() or f"{slug} — Phase {phase}"
    try:
        stamped = stamp_project_spec(
            slug=slug, title=title, spec_md=bp_store.compile_blueprint_spec(target_bp, slug),
            body=body, board_root=board_root, auto_start=(False if is_prep else bool(body.get("auto_start", True))),
            update_spec=True, libraries=list(target_bp.get("libraries") or []),
        )
    except SystemPausedError as exc:
        return {"error": str(exc)}, HTTPStatus.CONFLICT

    order_id = str(stamped["order_id"])
    updated_bp = with_stage(bp if is_prep else bp_store.record_active_order(nb_root, slug, order_id), board_root)
    return format_build_result(stamped, title, updated_bp, {"phase": phase, "phase_mode": phase_mode}), HTTPStatus.OK
