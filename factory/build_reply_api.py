"""HTTP POST handler for direct reply-to-Cauldron builds (with JIT queueing when project busy)."""

from __future__ import annotations

import re
from http import HTTPStatus
from pathlib import Path
from typing import Any

from factory import blueprint as bp_store
from factory import blueprint_api as bp_api
from factory import queue_lock
from factory.blueprint_spec import compile_reply_spec
from factory.pause_ctrl import SystemPausedError, ensure_not_paused


def _derive_reply_title(content: str, slug: str) -> str:
    for line in content.splitlines():
        clean = re.sub(r"^[#>*\-\s`]+", "", line).strip().strip("*_`")
        if clean:
            return clean[:61].rstrip() + "..." if len(clean) > 64 else clean
    return f"{slug} — Build Request"


def post_build_reply(
    body: dict[str, Any], nb_root: Path, board_root: Path
) -> tuple[dict[str, Any], HTTPStatus]:
    """Build or draft a Work Order directly from an assistant reply + live blueprint.json context."""
    slug = str(body.get("notebook") or body.get("project") or "").strip()
    content = str(body.get("content") or "").strip()
    if not slug or not content:
        return {"error": "Project notebook and reply content are required"}, HTTPStatus.BAD_REQUEST
    try:
        ensure_not_paused(board_root)
        bp = bp_store.load_blueprint(nb_root, slug)
    except SystemPausedError as exc:
        return {"error": str(exc)}, HTTPStatus.CONFLICT
    except (FileNotFoundError, ValueError) as exc:
        return bp_api.error_response(exc)

    as_draft = bool(body.get("as_draft", False))
    title = str(body.get("title") or "").strip() or _derive_reply_title(content, slug)
    chat_id = str(body["chat_id"]) if body.get("chat_id") else None
    if not as_draft and queue_lock.project_has_pending_or_blocker(board_root, slug):
        stamped = queue_lock.enqueue_pending_slice_order(
            title=title, raw_request=content, project=slug, source_chat_id=chat_id, board_root=board_root,
        )
        extra = {"as_draft": False, "pending_slice": True, "phase": int(bp.get("phase") or 1)}
        return bp_api.format_build_result(stamped, title, bp_api.with_stage(bp, board_root), extra), HTTPStatus.OK

    try:
        stamped = bp_api.stamp_project_spec(
            slug=slug, title=title, spec_md=compile_reply_spec(bp, slug, content),
            body=body, board_root=board_root, auto_start=(not as_draft), update_spec=False,
            libraries=list(bp.get("libraries") or []),
        )
    except SystemPausedError as exc:
        return {"error": str(exc)}, HTTPStatus.CONFLICT

    order_id = str(stamped["order_id"])
    has_blocker = queue_lock.find_project_blocker(board_root, slug, exclude_id=order_id) is not None
    updated_bp = bp if (as_draft or has_blocker) else bp_store.record_active_order(nb_root, slug, order_id)
    extra = {"as_draft": as_draft, "pending_slice": False, "phase": int(updated_bp.get("phase") or 1)}
    return bp_api.format_build_result(stamped, title, bp_api.with_stage(updated_bp, board_root), extra), HTTPStatus.OK
