"""HTTP API dispatcher for Scroll (/api/scroll/*) used by factory/ui.py."""

from __future__ import annotations

import urllib.error
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from factory import blueprint_api as bp_api
from factory import build_reply_api, fs_tree, scroll_voice
from factory import notebooks as nb_store
from factory import scroll_errors as err_mod
from factory import scroll_workspace_api as ws_api
from factory.cost_attach import enrich_scroll_chat_costs
from factory.model_runtime import track_worker_slot
from factory.notebooks import CHATS_BUCKET, DEFAULT_ROOT
from factory.pause_ctrl import SystemPausedError, ensure_not_paused
from factory.preview_adapters import resolve_preview_target
from factory.projects import ensure_project_dir, resolve_project_dir
from factory.scroll import estimate_chat_budget, run_research_turn, stamp_to_cauldron
from factory.scroll_context import clamp_context_budget
from factory.scroll_modifiers import normalize_modifiers


def _fs_error_response(exc: Exception) -> tuple[dict[str, Any], HTTPStatus]:
    if isinstance(exc, PermissionError):
        return {"error": str(exc)}, HTTPStatus.FORBIDDEN
    if isinstance(exc, FileNotFoundError):
        return {"error": str(exc)}, HTTPStatus.NOT_FOUND
    return {"error": str(exc)}, HTTPStatus.BAD_REQUEST


def _check_project_tree_allowed(nb_root: Path, proj: str) -> tuple[dict[str, Any], HTTPStatus] | None:
    try:
        nb_dir = nb_root / nb_store.slugify(proj)
    except ValueError as exc:
        return _fs_error_response(exc)
    if nb_dir.is_dir() and nb_store.get_bucket_kind(nb_root, proj) != "project":
        return {"error": f"Not a project: {proj}"}, HTTPStatus.BAD_REQUEST
    return None


def _get_tree(params: dict[str, list[str]], nb_root: Path, repo_root: Path | None) -> tuple[dict[str, Any], HTTPStatus]:
    proj, rel = (params.get("project") or [""])[0].strip(), (params.get("path") or [""])[0]
    if proj:
        err = _check_project_tree_allowed(nb_root, proj)
        if err is not None:
            return err
        pdir = ensure_project_dir(proj)
        out = fs_tree.list_tree_dir({"workspace": pdir}, "workspace", rel)
        target = resolve_preview_target(pdir)
        out["project"] = proj
        out["preview_entry"] = target["rel_entry"] if target else None
        out["preview_adapter"] = target["adapter"] if target else None
        return out, HTTPStatus.OK
    roots = fs_tree.build_allowed_roots(repo_root or Path.cwd(), nb_root)
    return fs_tree.list_tree_dir(roots, (params.get("root") or ["workspace"])[0], rel), HTTPStatus.OK


def _get_file(params: dict[str, list[str]], nb_root: Path, repo_root: Path | None) -> tuple[dict[str, Any], HTTPStatus]:
    proj, rel = (params.get("project") or [""])[0].strip(), (params.get("path") or [""])[0]
    try:
        if proj:
            pdir = resolve_project_dir(proj)
            if pdir is None or not pdir.is_dir():
                return {"error": f"Project not found: {proj}"}, HTTPStatus.NOT_FOUND
            return fs_tree.read_tree_file({"workspace": pdir}, "workspace", rel), HTTPStatus.OK
        roots = fs_tree.build_allowed_roots(repo_root or Path.cwd(), nb_root)
        return fs_tree.read_tree_file(roots, (params.get("root") or ["workspace"])[0], rel), HTTPStatus.OK
    except (PermissionError, FileNotFoundError, ValueError) as exc:
        return _fs_error_response(exc)


def _get_diff(params: dict[str, list[str]], _nb_root: Path, _repo_root: Path | None) -> tuple[dict[str, Any], HTTPStatus]:
    proj, rel = (params.get("project") or [""])[0].strip(), (params.get("path") or [""])[0]
    if not proj:
        return {"error": "Project is required"}, HTTPStatus.BAD_REQUEST
    try:
        pdir = resolve_project_dir(proj)
        if pdir is None or not pdir.is_dir():
            return {"error": f"Project not found: {proj}"}, HTTPStatus.NOT_FOUND
        return fs_tree.read_tree_diff({"workspace": pdir}, "workspace", rel), HTTPStatus.OK
    except (PermissionError, FileNotFoundError, ValueError) as exc:
        return _fs_error_response(exc)


def handle_scroll_get(
    path: str, query: str, notebooks_root: Path = DEFAULT_ROOT, repo_root: Path | None = None,
    board_root: Path = Path("work_orders"),
) -> tuple[dict[str, Any], HTTPStatus] | None:
    """Handle GET /api/scroll/* routes; return None if path does not match."""
    if path == "/api/scroll/notebooks":
        return nb_store.list_workspace(notebooks_root), HTTPStatus.OK
    params = parse_qs(query)
    if path == "/api/scroll/chat":
        nb = (params.get("notebook") or [CHATS_BUCKET])[0]
        cid = (params.get("id") or ["default"])[0]
        chat = enrich_scroll_chat_costs(nb_store.load_chat(notebooks_root, nb, cid))
        limit = clamp_context_budget((params.get("context_budget") or [None])[0])
        chat["budget"] = estimate_chat_budget(notebooks_root, nb, chat, limit=limit)
        return chat, HTTPStatus.OK
    if path == "/api/scroll/blueprint":
        return bp_api.get_blueprint(params, notebooks_root, repo_root, board_root=board_root)
    handlers = {
        "/api/scroll/tree": _get_tree,
        "/api/scroll/file": _get_file,
        "/api/scroll/diff": _get_diff,
        "/api/scroll/project-size": ws_api.get_project_size,
    }
    handler = handlers.get(path)
    return handler(params, notebooks_root, repo_root) if handler else None


def _post_notebooks(body: dict[str, Any], nb_root: Path, board_root: Path) -> tuple[dict[str, Any], HTTPStatus]:
    return ws_api.post_notebooks(body, nb_root, board_root, ensure_project_fn=ensure_project_dir)

def _post_promote(body: dict[str, Any], nb_root: Path, board_root: Path) -> tuple[dict[str, Any], HTTPStatus]:
    return ws_api.post_promote(body, nb_root, board_root, ensure_project_fn=ensure_project_dir)

def _chat_hud_target(body: dict[str, Any]) -> str:
    nb = str(body.get("notebook") or CHATS_BUCKET).strip()
    return nb if (nb and nb not in {CHATS_BUCKET, "_specs"}) else (str(body.get("chat_title") or "").strip() or "Chats")


def _post_chat(body: dict[str, Any], nb_root: Path, board_root: Path) -> tuple[dict[str, Any], HTTPStatus]:
    raw_model = str(body.get("model") or "").strip() or None
    mods = normalize_modifiers(body)
    try:
        ensure_not_paused(board_root)
        with track_worker_slot("scroll", "Scroll", _chat_hud_target(body)):
            out = run_research_turn(
                notebook=str(body.get("notebook", CHATS_BUCKET)), chat_id=str(body.get("chat_id", "default")),
                user_text=str(body.get("message") or ""), model=raw_model,
                temperature=mods["temperature"], max_tokens=mods["max_tokens"], top_p=mods["top_p"],
                thinking_level=mods["thinking_level"], repeat_penalty=mods["repeat_penalty"],
                context_budget=clamp_context_budget(body.get("context_budget")),
                use_web=bool(body.get("use_web", False)), use_rag=bool(body.get("use_rag", False)),
                media=body.get("media"), media_note=str(body.get("media_note") or "").strip(),
                root=nb_root, board_root=board_root,
            )
        return out, HTTPStatus.OK
    except SystemPausedError as exc:
        return {"error": str(exc)}, HTTPStatus.CONFLICT
    except err_mod.UpstreamHTTPError as exc:
        return {"error": exc.message, "status": exc.status_code}, err_mod.http_status_from_code(exc.status_code)
    except urllib.error.HTTPError as exc:
        code, msg = err_mod.parse_http_error(exc)
        return {"error": msg, "status": code}, err_mod.http_status_from_code(code)


def _post_stamp(body: dict[str, Any], _nb: Path, board_root: Path) -> tuple[dict[str, Any], HTTPStatus]:
    try:
        ensure_not_paused(board_root)
        is_quick_fix = bool(body.get("is_quick_fix", False))
        update_spec = bool(body.get("update_spec", True)) and not is_quick_fix
        proj = str(body.get("project") or body.get("notebook") or "general").strip() or "general"
        auto_start = bool(body["auto_start"]) if "auto_start" in body else (not bool(body.get("as_draft", True)))
        with track_worker_slot("lead_dev", "Lead Dev", f"Slicing {proj}"):
            res = stamp_to_cauldron(
                str(body.get("title", "Scroll Spec")), str(body["spec"]),
                project=proj, source_chat_id=str(body["chat_id"]) if body.get("chat_id") else None,
                board_root=board_root, use_lead_dev=bool(body.get("slice", True)),
                model=str(body["model"]) if body.get("model") else None,
                auto_start=auto_start, update_spec=update_spec, is_quick_fix=is_quick_fix,
                defer_if_busy=auto_start,
            )
        return res, HTTPStatus.OK
    except SystemPausedError as exc:
        return {"error": str(exc)}, HTTPStatus.CONFLICT


_SCROLL_POST_ROUTES = {
    "/api/scroll/rename": ws_api.post_rename, "/api/scroll/notebooks": _post_notebooks,
    "/api/scroll/promote": _post_promote, "/api/scroll/instructions": ws_api.post_instructions,
    "/api/scroll/sources": ws_api.post_sources, "/api/scroll/delete": ws_api.post_delete,
    "/api/scroll/notebook/delete": ws_api.post_delete, "/api/scroll/move": ws_api.post_move,
    "/api/scroll/chat": _post_chat, "/api/scroll/eval": ws_api.post_eval,
    "/api/scroll/pin": ws_api.post_pin, "/api/scroll/stamp": _post_stamp,
    "/api/scroll/build-reply": build_reply_api.post_build_reply,
    "/api/scroll/blueprint": bp_api.post_blueprint,
    "/api/scroll/blueprint/roadmap": bp_api.post_blueprint_roadmap,
    "/api/scroll/blueprint/build": bp_api.post_blueprint_build,
    "/api/scroll/voice/stt": scroll_voice.post_stt, "/api/scroll/voice/tts": scroll_voice.post_tts,
}


def handle_scroll_post(
    path: str, body: dict[str, Any], *, notebooks_root: Path = DEFAULT_ROOT, board_root: Path = Path("work_orders")
) -> tuple[dict[str, Any], HTTPStatus] | None:
    """Handle POST /api/scroll/* routes; return None if path does not match."""
    handler = _SCROLL_POST_ROUTES.get(path)
    return handler(body, notebooks_root, board_root) if handler else None
