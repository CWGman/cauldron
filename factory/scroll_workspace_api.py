"""Scroll workspace mutation endpoints (notebooks, projects, promote, move, pin)."""

from __future__ import annotations

from collections.abc import Callable
from http import HTTPStatus
from pathlib import Path
from typing import Any

from factory import notebooks as nb_store
from factory.board import sync_orders_for_chat, sync_orders_for_project
from factory.notebooks import CHATS_BUCKET, VALID_KINDS
from factory.projects import (
    get_project_disk_bytes,
    project_dir_exists,
    remove_project_code,
)
from factory.rag_bridge import pin_memory


def post_rename(body: dict[str, Any], nb_root: Path, board_root: Path) -> tuple[dict[str, Any], HTTPStatus]:
    kind = str(body.get("kind", ""))
    if kind == "chat":
        chat = nb_store.rename_chat(nb_root, str(body["notebook"]), str(body["chat_id"]), str(body["title"]))
        sync_orders_for_chat(board_root, str(body["chat_id"]), title=str(body["title"]))
        return {"chat": chat}, HTTPStatus.OK
    if kind in {"notebook", "project"}:
        res = nb_store.rename_notebook(nb_root, str(body["notebook"]), str(body["title"]))
        new_slug = str(res.get("slug") or res.get("new_slug") or body["title"])
        sync_orders_for_project(board_root, str(body["notebook"]), new_slug)
        return res, HTTPStatus.OK
    raise ValueError("kind must be 'chat', 'notebook', or 'project'")


def get_project_size(
    params: dict[str, list[str]], _nb_root: Path, _repo_root: Path | None
) -> tuple[dict[str, Any], HTTPStatus]:
    """Handle GET /api/scroll/project-size?slug=<slug>."""
    slug = (params.get("slug") or params.get("project") or params.get("notebook") or [""])[0].strip()
    if not slug:
        return {"error": "slug is required"}, HTTPStatus.BAD_REQUEST
    try:
        size_bytes = get_project_disk_bytes(slug)
        exists = project_dir_exists(slug)
    except ValueError as exc:
        return {"error": str(exc)}, HTTPStatus.BAD_REQUEST
    return {"slug": slug, "bytes": size_bytes, "exists": exists}, HTTPStatus.OK


def post_delete(body: dict[str, Any], nb_root: Path, board_root: Path) -> tuple[dict[str, Any], HTTPStatus]:
    kind = str(body.get("kind", "")).strip()
    if kind == "chat":
        return nb_store.archive_chat(nb_root, str(body["notebook"]), str(body["chat_id"])), HTTPStatus.OK
    if kind in {"notebook", "project"}:
        slug = str(body.get("notebook") or body.get("slug") or "").strip()
        remove_files = bool(body.get("remove_files", False)) and kind == "project"
        code_res = remove_project_code(slug, nb_root, board_root / "meta") if remove_files else None
        out: dict[str, Any] = dict(nb_store.archive_notebook(nb_root, slug))
        if code_res is not None:
            out["files_removed"] = code_res["removed"]
            out["reclaimed_bytes"] = code_res["reclaimed_bytes"]
            out["archived_files"] = code_res["archived_files"]
        return out, HTTPStatus.OK
    return {"error": "Invalid delete kind"}, HTTPStatus.BAD_REQUEST


def post_notebooks(
    body: dict[str, Any],
    nb_root: Path,
    _board: Path,
    *,
    ensure_project_fn: Callable[[str], Path],
) -> tuple[dict[str, Any], HTTPStatus]:
    raw_kind = str(body.get("kind") or "notebook").strip().lower()
    if raw_kind not in VALID_KINDS:
        return {"error": f"Invalid kind: {raw_kind!r}"}, HTTPStatus.BAD_REQUEST
    nb = nb_store.ensure_bucket(
        nb_root, str(body["name"]), str(body.get("instructions", "")), kind=raw_kind
    )
    if raw_kind == "project":
        ensure_project_fn(nb["slug"])
    return nb, HTTPStatus.OK


def post_promote(
    body: dict[str, Any],
    nb_root: Path,
    _board: Path,
    *,
    ensure_project_fn: Callable[[str], Path],
) -> tuple[dict[str, Any], HTTPStatus]:
    slug = str(body.get("notebook") or body.get("slug") or "").strip()
    if not slug:
        return {"error": "notebook is required"}, HTTPStatus.BAD_REQUEST
    try:
        promoted = nb_store.promote_notebook(nb_root, slug, ensure_project_fn=ensure_project_fn)
        return promoted, HTTPStatus.OK
    except FileNotFoundError as exc:
        return {"error": str(exc)}, HTTPStatus.NOT_FOUND
    except ValueError as exc:
        return {"error": str(exc)}, HTTPStatus.BAD_REQUEST


def post_instructions(body: dict[str, Any], nb_root: Path, _board: Path) -> tuple[dict[str, Any], HTTPStatus]:
    nb_store.save_instructions(nb_root, str(body["notebook"]), str(body.get("instructions", "")))
    return {"ok": True}, HTTPStatus.OK


def post_sources(body: dict[str, Any], nb_root: Path, _board: Path) -> tuple[dict[str, Any], HTTPStatus]:
    fname = nb_store.save_source(nb_root, str(body["notebook"]), str(body["filename"]), str(body["content"]))
    return {"filename": fname}, HTTPStatus.OK


def post_move(body: dict[str, Any], nb_root: Path, board_root: Path) -> tuple[dict[str, Any], HTTPStatus]:
    res = nb_store.move_chat(nb_root, str(body["from_bucket"]), str(body["to_bucket"]), str(body["chat_id"]))
    sync_orders_for_chat(board_root, str(body["chat_id"]), project=str(body["to_bucket"]))
    return res, HTTPStatus.OK


def post_eval(body: dict[str, Any], nb_root: Path, _board: Path) -> tuple[dict[str, Any], HTTPStatus]:
    eval_path = nb_store.append_eval_case(nb_root, str(body["notebook"]), dict(body["case"]))
    return {"path": str(eval_path)}, HTTPStatus.OK


def post_pin(body: dict[str, Any], nb_root: Path, _board: Path) -> tuple[dict[str, Any], HTTPStatus]:
    text = str(body.get("text") or "").strip()
    if not text:
        return {"error": "text is required"}, HTTPStatus.BAD_REQUEST
    bucket = str(body.get("notebook") or CHATS_BUCKET).strip()
    title = str(body.get("title") or "").strip()
    res = pin_memory(text, bucket=bucket, title=title, notebooks_root=nb_root)
    return res, HTTPStatus.OK
