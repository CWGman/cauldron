"""Shared Kanban board state machine, atomic transitions, telemetry, and dataset logging."""

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from factory.redact import redact_text
from factory.schemas import OrderStatus, OrderTelemetry, ReviewResult, WorkOrder

STAGE_DIRS: dict[str, str] = {
    "draft": "drafts", "queue": "queue", "in_progress": "in_progress",
    "review": "review", "complete": "complete", "saved": "saved", "failed": "failed",
}


def safe_order_id(order_id: str) -> str:
    """Sanitize a Work Order ID so it can never escape its stage directory."""
    return re.sub(r"[^A-Za-z0-9._-]", "_", order_id).strip("._") or "WO_UNNAMED"

def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(path)

def stage_dir(board_root: Path, status: OrderStatus) -> Path:
    if status not in STAGE_DIRS:
        raise ValueError(f"Status '{status}' does not map to a board folder")
    return board_root / STAGE_DIRS[status]

def list_orders(board_root: Path, status: OrderStatus) -> list[WorkOrder]:
    folder = stage_dir(board_root, status)
    if not folder.is_dir():
        return []
    orders = [WorkOrder.model_validate_json(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))]
    return sorted(orders, key=lambda wo: (-wo.priority, wo.id)) if status == "queue" else orders


def _stage_timestamp_updates(order: WorkOrder, to_status: OrderStatus, now: datetime) -> dict[str, Any]:
    """Compute started_at / completed_at updates for a Kanban stage transition."""
    if to_status in ("complete", "failed", "saved"):
        updates: dict[str, Any] = {} if (to_status == "saved" and order.completed_at) else {"completed_at": now}
        return {**updates, "started_at": order.created_at} if order.started_at is None else updates
    if to_status in ("draft", "queue", "in_progress"):
        updates = {"completed_at": None}
        return {**updates, "started_at": order.created_at} if (to_status == "in_progress" and order.started_at is None) else updates
    return {}


def _resume_park_updates(board_root: Path, order: WorkOrder, to_status: OrderStatus) -> dict[str, Any]:
    if to_status == "draft" or not order.parked_on_error:
        return {}
    upd: dict[str, Any] = {"parked_on_error": False, "parked_reason": ""}
    if to_status == "queue":
        same = [w.priority for w in list_orders(board_root, "queue") if w.project == order.project]
        if same and max(same) >= order.priority:
            upd["priority"] = max(same) + 1
    return upd


def move_order(
    board_root: Path, order_id: str, from_status: OrderStatus, to_status: OrderStatus,
    *, steering_note: str | None = None,
) -> WorkOrder:
    """Atomically move a Work Order between stages and record a UI courier event."""
    fname = f"{safe_order_id(order_id)}.json"
    src = stage_dir(board_root, from_status) / fname
    if not src.is_file():
        raise FileNotFoundError(f"Order not found in {from_status}: {src}")
    order = WorkOrder.model_validate_json(src.read_text(encoding="utf-8"))
    if to_status in ("draft", "queue", "complete", "failed", "saved"):
        order = order.pause_active_timer()
    notes = [*order.steering_notes, redact_text(steering_note.strip())] if (steering_note and steering_note.strip()) else list(order.steering_notes)
    now = datetime.now(UTC)
    updates: dict[str, Any] = {
        "status": to_status, "steering_notes": notes,
        **_stage_timestamp_updates(order, to_status, now), **_resume_park_updates(board_root, order, to_status),
    }
    updated = order.model_copy(update=updates)
    dst = stage_dir(board_root, to_status) / fname
    _atomic_write(dst, updated.model_dump_json(indent=2) + "\n")
    if dst != src:
        src.unlink()
    event = {"order_id": updated.id, "from_stage": from_status, "to_stage": to_status, "timestamp": now.isoformat()}
    _atomic_write(board_root / "meta" / "last_event.json", json.dumps(event, indent=2) + "\n")
    return updated


def save_telemetry(board_root: Path, telemetry: OrderTelemetry) -> Path:
    out = board_root / "meta" / f"{safe_order_id(telemetry.order_id)}.json"
    _atomic_write(out, telemetry.model_dump_json(indent=2) + "\n")
    return out

def append_dataset_record(dataset_path: Path, order: WorkOrder, git_diff: str, review: ReviewResult) -> None:
    record = {
        "timestamp": datetime.now(UTC).isoformat(), "git_diff": redact_text(git_diff),
        "order": json.loads(redact_text(order.model_dump_json())), "review": json.loads(redact_text(review.model_dump_json())),
    }
    dataset_path.parent.mkdir(parents=True, exist_ok=True)
    with dataset_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")

def _find_order_file(board_root: Path, order_id: str) -> tuple[OrderStatus, Path]:
    safe_id = safe_order_id(order_id)
    for status in STAGE_DIRS:
        candidate = stage_dir(board_root, status) / f"{safe_id}.json"
        if candidate.is_file():
            return status, candidate  # type: ignore[return-value]
    raise FileNotFoundError(f"Work Order not found: {safe_id}")


def delete_order(board_root: Path, order_id: str) -> str:
    """Soft-delete a Work Order and its meta telemetry/turn logs into work_orders/_trash/."""
    status, candidate = _find_order_file(board_root, order_id)
    safe_id = safe_order_id(order_id)
    raw = candidate.read_text(encoding="utf-8")
    try:
        payload = WorkOrder.model_validate_json(raw).pause_active_timer().model_dump(mode="json")
    except ValueError:
        payload = json.loads(raw)
    payload["deleted_at"], payload["deleted_from"] = datetime.now(UTC).isoformat(), status
    trash_dir = board_root / "_trash"
    _atomic_write(trash_dir / f"{safe_id}.json", json.dumps(payload, indent=2) + "\n")
    candidate.unlink()
    trash_meta = trash_dir / "meta"
    for suffix in (".json", "_log.jsonl"):
        if (src_meta := board_root / "meta" / f"{safe_id}{suffix}").is_file():
            trash_meta.mkdir(parents=True, exist_ok=True)
            src_meta.replace(trash_meta / src_meta.name)
    return status


def rename_order(board_root: Path, order_id: str, new_title: str) -> WorkOrder:
    if not (title := new_title.strip()):
        raise ValueError("Title cannot be empty")
    _, candidate = _find_order_file(board_root, order_id)
    updated = WorkOrder.model_validate_json(candidate.read_text(encoding="utf-8")).model_copy(update={"title": title[:120]})
    _atomic_write(candidate, updated.model_dump_json(indent=2) + "\n")
    return updated

def slugify_project(project: str) -> str:
    raw = project.strip().lower()
    if not raw or raw.startswith("_"):
        return "general"
    return (re.sub(r"[^a-z0-9-]+", "-", raw).strip("-") or "general")[:24]

def next_order_id(board_root: Path, project: str = "general") -> str:
    proj, today = slugify_project(project), datetime.now(UTC).strftime("%Y%m%d")
    pat = re.compile(rf"^WO-{today}-(\d{{3}})(?:-|$)")
    dirs = [stage_dir(board_root, s) for s in STAGE_DIRS] + [board_root / "meta"]
    seqs = [int(m.group(1)) for d in dirs if d.is_dir() for f in d.glob(f"WO-{today}-*.json") if (m := pat.match(f.stem))]
    return f"WO-{today}-{max(seqs, default=0) + 1:03d}-{proj}"


def _iter_board_orders(board_root: Path) -> list[tuple[Path, WorkOrder]]:
    found: list[tuple[Path, WorkOrder]] = []
    for stage in STAGE_DIRS:
        folder = stage_dir(board_root, stage)
        for f in (folder.glob("*.json") if folder.is_dir() else ()):
            try:
                found.append((f, WorkOrder.model_validate_json(f.read_text(encoding="utf-8"))))
            except (OSError, ValueError):
                continue
    return found


def sync_orders_for_chat(
    board_root: Path, chat_id: str, *, title: str | None = None, project: str | None = None,
) -> int:
    """Propagate Scroll chat rename/move updates to linked Cauldron Work Orders."""
    updated = 0
    new_proj = slugify_project(project) if project is not None else None
    new_title = title.strip() if title and title.strip() else None
    for f, wo in _iter_board_orders(board_root):
        if wo.source_chat_id != chat_id:
            continue
        updates = {k: v for k, v in (("title", new_title), ("project", new_proj)) if v and getattr(wo, k) != v}
        if updates:
            _atomic_write(f, wo.model_copy(update=updates).model_dump_json(indent=2) + "\n")
            updated += 1
    return updated


def sync_orders_for_project(board_root: Path, old_project: str, new_project: str) -> int:
    """Update project tag on Work Orders when a Scroll notebook is renamed."""
    old_slug, new_slug = slugify_project(old_project), slugify_project(new_project)
    if old_slug == new_slug:
        return 0
    updated = 0
    for f, wo in _iter_board_orders(board_root):
        if wo.project == old_slug:
            _atomic_write(f, wo.model_copy(update={"project": new_slug}).model_dump_json(indent=2) + "\n")
            updated += 1
    return updated
