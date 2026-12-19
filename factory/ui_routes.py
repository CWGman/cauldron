"""HTTP GET and POST route dispatch tables for the Cauldron UI."""

from collections.abc import Callable
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from factory import ui_checkpoints as cp
from factory import ui_state as st
from factory.archives_api import handle_archives_get
from factory.board import delete_order, list_orders, move_order, rename_order
from factory.failover import save_worker_failover
from factory.git_ops import get_branch_review, reset_project_tree
from factory.merge_guard import ActiveOrderConflictError
from factory.opencode_config import write_opencode_config
from factory.order_park import post_park_order
from factory.pause_ctrl import PAUSED_ERROR_MSG
from factory.preview_adapters import build_preview_info
from factory.projects import resolve_project_dir
from factory.providers import get_providers_public, save_providers
from factory.queue_lock import load_auto_checkpoint, save_auto_checkpoint
from factory.queue_order import reorder_queue_order
from factory.scroll_api import handle_scroll_get
from factory.telemetry import is_paused
from factory.ui_metrics import load_order_details

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_QUEUE_SIZE = 10
STATIC_PAGE_ROUTES: dict[str, str] = {
    "/": "shell.html", "/cauldron": "index.html", "/index.html": "index.html",
    "/scroll": "scroll.html", "/archives": "archives.html", "/preview": "preview.html",
}

PostHandler = Callable[[dict[str, Any], Path, Path], dict[str, Any]]


def _post_hero_pause(_body: dict[str, Any], _repo: Path, board: Path) -> dict[str, Any]: return {"paused": st.toggle_hero_in_the_loop(board)}
def _post_gates(body: dict[str, Any], _repo: Path, board: Path) -> dict[str, Any]: return {"gates": st.save_gates(board, body)}
def _post_models(body: dict[str, Any], _repo: Path, board: Path) -> dict[str, Any]: return st.save_active_models(board, body)
def _post_providers(body: dict[str, Any], _repo: Path, board: Path) -> dict[str, Any]:
    pub = save_providers(board, body)
    write_opencode_config(board)
    return pub

def _post_models_refresh(_body: dict[str, Any], repo: Path, board: Path) -> dict[str, Any]:
    payload = st.get_models_payload(repo, board)
    write_opencode_config(board, discovered_models=payload.get("model_entries"))
    return payload


def _post_auto_checkpoint(body: dict[str, Any], _repo: Path, board: Path) -> dict[str, Any]:
    enabled = bool(body["enabled"]) if "enabled" in body else (not load_auto_checkpoint(board))
    return {"auto_checkpoint": save_auto_checkpoint(board, enabled)}


def _post_move(body: dict[str, Any], _repo: Path, board: Path) -> dict[str, Any]:
    return move_order(board, body["order_id"], body["from_stage"], body["to_stage"], steering_note=body.get("steering_note")).model_dump(mode="json")

def _post_delete_order(body: dict[str, Any], _repo: Path, board: Path) -> dict[str, Any]:
    oid = str(body["order_id"])
    return {"deleted": oid, "from_stage": delete_order(board, oid), "trashed": True}

def _post_failover(body: dict[str, Any], _repo: Path, board: Path) -> dict[str, Any]:
    worker = str(body.get("worker") or body.get("role") or "").strip()
    updated = save_worker_failover(board, worker, body)
    return {"worker": worker, "config": updated[worker], "failover": updated}

def _post_start_order(body: dict[str, Any], _repo: Path, board: Path) -> dict[str, Any]:
    if len(list_orders(board, "queue")) >= MAX_QUEUE_SIZE:
        raise ValueError(f"Queue limit reached ({MAX_QUEUE_SIZE} max)")
    return move_order(board, str(body["order_id"]), "draft", "queue").model_dump(mode="json")

def _post_rename_order(body: dict[str, Any], _repo: Path, board: Path) -> dict[str, Any]:
    return rename_order(board, str(body["order_id"]), str(body["title"])).model_dump(mode="json")

def _post_reorder_queue(body: dict[str, Any], _repo: Path, board: Path) -> dict[str, Any]:
    ordered = reorder_queue_order(board, str(body["order_id"]), str(body["direction"]))
    return {"queue": [o.id for o in ordered], "orders": [o.model_dump(mode="json") for o in ordered]}


def _post_project_reset(body: dict[str, Any], _repo: Path, _board: Path) -> dict[str, Any]:
    slug = str(body.get("project") or "").strip()
    pdir = resolve_project_dir(slug)
    if pdir is None or not pdir.is_dir():
        raise ValueError(f"Invalid or missing project workspace: {slug or '(empty)'}")
    summary = reset_project_tree(pdir)
    return {"ok": True, "reset_files": summary["reset_files"], "removed_files": summary["removed_files"]}


POST_ROUTES: dict[str, PostHandler] = {
    "/api/hero-pause": _post_hero_pause, "/api/auto-checkpoint": _post_auto_checkpoint,
    "/api/move": _post_move, "/api/delete-order": _post_delete_order,
    "/api/gates": _post_gates, "/api/models": _post_models, "/api/failover": _post_failover,
    "/api/providers": _post_providers, "/api/models/refresh": _post_models_refresh,
    "/api/start-order": _post_start_order, "/api/rename-order": _post_rename_order,
    "/api/reorder-queue": _post_reorder_queue, "/api/project/reset": _post_project_reset,
    "/api/park-order": post_park_order, "/api/revert-order": cp.post_revert_order,
    "/api/save-checkpoint": cp.post_save_checkpoint, "/api/load-checkpoint": cp.post_load_checkpoint,
    "/api/recover-order": cp.post_recover_order, "/api/reopen-order": cp.post_reopen_order,
    "/api/restore-order": cp.post_restore_order, "/api/purge-order": cp.post_purge_order,
    "/api/merge-order": cp.post_merge_order, "/api/time-travel": cp.post_time_travel,
}


_PAUSED_BLOCKED_POSTS = {
    "/api/scroll/chat", "/api/scroll/stamp", "/api/scroll/blueprint/build", "/api/scroll/build-reply"
}


def dispatch_post(path: str, body: dict[str, Any], repo_root: Path, board_root: Path) -> tuple[Any, int]:
    """Dispatch an HTTP POST route and return (json_payload, status_code)."""
    if path in _PAUSED_BLOCKED_POSTS and is_paused(board_root):
        return {"error": PAUSED_ERROR_MSG}, HTTPStatus.CONFLICT
    if path.startswith("/api/scroll/"):
        res = st.handle_scroll_post(path, body, board_root=board_root)
        return (res[0], res[1]) if res is not None else ({"error": "Not found"}, HTTPStatus.NOT_FOUND)
    handler = POST_ROUTES.get(path)
    if handler is None:
        return {"error": "Not found"}, HTTPStatus.NOT_FOUND
    try:
        return handler(body, repo_root, board_root), HTTPStatus.OK
    except ActiveOrderConflictError as exc:
        return {"error": str(exc)}, HTTPStatus.CONFLICT


def _resolve_static_file(path: str) -> Path | None:
    base = STATIC_DIR.resolve()
    rel = path.removeprefix("/static/").lstrip("/")
    if not rel:
        return None
    target = (base / rel).resolve()
    if not target.is_relative_to(base) or not target.is_file():
        return None
    return target


def _get_preview_result(target: Path | None) -> tuple[str, Any, int]:
    if target is None:
        return "json", {"error": "Preview file not found"}, HTTPStatus.NOT_FOUND
    return "file", target, HTTPStatus.OK


def _safe_project_dir(slug: str) -> Path | None:
    try:
        return resolve_project_dir(slug)
    except ValueError:
        return None


def _dispatch_preview_get(path: str, query: str, repo_root: Path, board_root: Path) -> tuple[str, Any, int] | None:
    if path == "/api/preview/info":
        slug = (parse_qs(query).get("project") or [""])[0].strip()
        if not slug or slug == "general":
            return "json", build_preview_info(slug or "general", repo_root, board_root), HTTPStatus.OK
        pdir = _safe_project_dir(slug)
        status = HTTPStatus.OK if (pdir and pdir.is_dir()) else HTTPStatus.NOT_FOUND
        return "json", build_preview_info(slug, pdir, board_root), status
    if path.startswith("/preview-p/"):
        slug, _, rel = path.removeprefix("/preview-p/").partition("/")
        pdir = _safe_project_dir(slug)
        return _get_preview_result(st.resolve_preview_file(pdir, rel) if pdir and pdir.is_dir() else None)
    if path == "/preview-raw" or path.startswith("/preview-raw/"):
        return _get_preview_result(st.resolve_preview_file(repo_root, path.removeprefix("/preview-raw").lstrip("/")))
    return None


def _dispatch_order_get(path: str, repo_root: Path, board_root: Path) -> tuple[str, Any, int]:
    oid = path.removeprefix("/api/order/").strip("/")
    details = load_order_details(board_root, oid)
    target_repo = st.resolve_existing_order_repo(board_root, oid, repo_root)
    fallback_rev = {"branch": f"wo/{oid}", "base_branch": "main", "exists": False, "merged": False, "files": [], "diff": ""}
    details["review"] = get_branch_review(target_repo, oid) if target_repo is not None else fallback_rev
    return "json", details, HTTPStatus.OK


def dispatch_get(path: str, query: str, repo_root: Path, board_root: Path) -> tuple[str, Any, int]:
    """Dispatch an HTTP GET route and return ('file'|'json'|'download', payload_or_path, status_code)."""
    if path in STATIC_PAGE_ROUTES:
        return "file", STATIC_DIR / STATIC_PAGE_ROUTES[path], HTTPStatus.OK
    json_routes = {
        "/api/state": lambda: st.build_state_payload(repo_root, board_root),
        "/api/models": lambda: st.get_models_payload(repo_root, board_root),
        "/api/providers": lambda: get_providers_public(board_root),
    }
    if path in json_routes:
        return "json", json_routes[path](), HTTPStatus.OK
    if path.startswith("/api/archives"):
        return handle_archives_get(path, board_root)
    if path.startswith("/static/"):
        target = _resolve_static_file(path)
        return ("file", target, HTTPStatus.OK) if target else ("json", {"error": "Not found"}, HTTPStatus.NOT_FOUND)
    if (preview := _dispatch_preview_get(path, query, repo_root, board_root)) is not None:
        return preview
    if path.startswith("/api/scroll/"):
        res = handle_scroll_get(path, query, repo_root=repo_root, board_root=board_root)
        return ("json", res[0], res[1]) if res is not None else ("json", {"error": "Not found"}, HTTPStatus.NOT_FOUND)
    if path.startswith("/api/order/"):
        return _dispatch_order_get(path, repo_root, board_root)
    return "json", {"error": "Not found"}, HTTPStatus.NOT_FOUND
