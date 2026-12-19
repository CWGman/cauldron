"""Work Order soft-delete Trash Bin: list, auto-prune, restore, and purge helpers."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from factory.board import _atomic_write, safe_order_id, stage_dir
from factory.git_branch import delete_work_branch
from factory.projects import resolve_project_dir
from factory.schemas import WorkOrder

TRASH_DIR_NAME = "_trash"
TRASH_MAX_ITEMS = 50
TRASH_MAX_AGE_DAYS = 30

__all__ = [
    "TRASH_DIR_NAME",
    "TRASH_MAX_AGE_DAYS",
    "TRASH_MAX_ITEMS",
    "list_trash",
    "prune_trash",
    "purge_order",
    "restore_order",
]


def _trash_dir(board_root: Path) -> Path:
    return board_root / TRASH_DIR_NAME


def _read_trash_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _parse_deleted_at(data: dict[str, Any], path: Path) -> datetime:
    raw = str(data.get("deleted_at") or "").strip()
    if raw:
        try:
            dt = datetime.fromisoformat(raw)
            return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
        except ValueError:
            pass
    return datetime.fromtimestamp(path.stat().st_mtime, UTC)


def _resolve_trash_repo(project: str, fallback: Path | None) -> Path | None:
    proj = str(project or "").strip()
    if proj and proj != "general":
        try:
            pdir = resolve_project_dir(proj)
        except ValueError:
            return None
        return pdir if pdir is not None and (pdir / ".git").exists() else None
    return fallback if fallback is not None and (fallback / ".git").exists() else None


def _remove_trash_files(
    trash_dir: Path, sid: str, project: str, repo_root: Path | None
) -> bool:
    (trash_dir / f"{sid}.json").unlink(missing_ok=True)
    trash_meta = trash_dir / "meta"
    for suffix in (".json", "_log.jsonl"):
        (trash_meta / f"{sid}{suffix}").unlink(missing_ok=True)
    return delete_work_branch(_resolve_trash_repo(project, repo_root), sid)


def prune_trash(
    board_root: Path,
    *,
    max_items: int = TRASH_MAX_ITEMS,
    max_age_days: int = TRASH_MAX_AGE_DAYS,
    repo_root: Path | None = None,
    now: datetime | None = None,
) -> list[str]:
    """Auto-prune _trash/ to <=max_items and <=max_age_days, deleting pruned wo/<id> branches."""
    tdir = _trash_dir(board_root)
    if not tdir.is_dir():
        return []
    cutoff = (now or datetime.now(UTC)) - timedelta(days=max_age_days)
    expired: list[tuple[datetime, str, str]] = []
    fresh: list[tuple[datetime, str, str]] = []
    for path in sorted(tdir.glob("*.json")):
        data = _read_trash_json(path)
        dt = _parse_deleted_at(data, path)
        entry = (dt, path.stem, str(data.get("project") or ""))
        (expired if dt < cutoff else fresh).append(entry)

    fresh.sort(key=lambda item: (item[0], item[1]), reverse=True)
    to_prune = [*expired, *fresh[max(0, max_items):]]
    pruned: list[str] = []
    for _, sid, proj in to_prune:
        _remove_trash_files(tdir, sid, proj, repo_root)
        pruned.append(sid)
    return pruned


def list_trash(
    board_root: Path,
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Auto-prune and return trashed Work Orders sorted newest-deleted first."""
    prune_trash(board_root, repo_root=repo_root, now=now)
    tdir = _trash_dir(board_root)
    if not tdir.is_dir():
        return []
    entries: list[tuple[datetime, dict[str, Any]]] = []
    for path in sorted(tdir.glob("*.json")):
        data = _read_trash_json(path)
        if not data:
            continue
        dt = _parse_deleted_at(data, path)
        data.setdefault("id", path.stem)
        data["deleted_at"] = dt.isoformat()
        entries.append((dt, data))
    entries.sort(key=lambda item: (item[0], str(item[1].get("id") or "")), reverse=True)
    return [item[1] for item in entries]


def restore_order(board_root: Path, order_id: str) -> WorkOrder:
    """Move a trashed Work Order back to draft/ with status='draft' and restore its meta/log files."""
    sid = safe_order_id(order_id)
    tdir = _trash_dir(board_root)
    src = tdir / f"{sid}.json"
    if not src.is_file():
        raise FileNotFoundError(f"Trashed Work Order not found: {sid}")
    raw = _read_trash_json(src)
    raw.pop("deleted_at", None)
    raw.pop("deleted_from", None)
    order = WorkOrder.model_validate(raw).model_copy(
        update={
            "status": "draft", "completed_at": None, "active_since": None,
            "parked_on_error": False, "parked_reason": "",
        }
    )
    dst = stage_dir(board_root, "draft") / f"{sid}.json"
    _atomic_write(dst, order.model_dump_json(indent=2) + "\n")
    src.unlink()
    trash_meta, meta_dir = tdir / "meta", board_root / "meta"
    for suffix in (".json", "_log.jsonl"):
        src_meta = trash_meta / f"{sid}{suffix}"
        if src_meta.is_file():
            meta_dir.mkdir(parents=True, exist_ok=True)
            src_meta.replace(meta_dir / src_meta.name)
    return order


def purge_order(
    board_root: Path, order_id: str, *, repo_root: Path | None = None
) -> dict[str, Any]:
    """Permanently delete a Work Order from _trash/ and remove its wo/<id> branch if present."""
    sid = safe_order_id(order_id)
    tdir = _trash_dir(board_root)
    src = tdir / f"{sid}.json"
    if not src.is_file():
        raise FileNotFoundError(f"Trashed Work Order not found: {sid}")
    data = _read_trash_json(src)
    branch_deleted = _remove_trash_files(tdir, sid, str(data.get("project") or ""), repo_root)
    return {"purged": order_id, "branch_deleted": branch_deleted}
