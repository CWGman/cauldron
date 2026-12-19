"""Per-order turn-log inspection and reverted-attempt archiving helpers."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from factory.board import safe_order_id

__all__ = ["archive_attempt", "latest_reviewer_reason"]


def _reviewer_text_from_line(line: str) -> str:
    try:
        ev = json.loads(line)
    except json.JSONDecodeError:
        return ""
    return str(ev["text"]) if ev.get("role") == "reviewer" and ev.get("text") else ""


def latest_reviewer_reason(board_root: Path, order_id: str) -> str:
    """Return the most recent reviewer feedback message from meta/<id>_log.jsonl."""
    log_p = board_root / "meta" / f"{safe_order_id(order_id)}_log.jsonl"
    if not log_p.is_file():
        return ""
    lines = log_p.read_text(encoding="utf-8").splitlines()
    return next((t for ln in reversed(lines) if (t := _reviewer_text_from_line(ln))), "")


def _read_json_dict(path: Path) -> dict[str, Any] | None:
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _read_jsonl_logs(log_path: Path) -> list[dict[str, Any]]:
    if not log_path.is_file():
        return []
    entries: list[dict[str, Any]] = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        try:
            obj = json.loads(line) if line.strip() else None
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            entries.append(obj)
    return entries


def archive_attempt(board: Path, oid: str, sid: str, from_stage: str) -> str | None:
    """Archive meta/<id>.json + turn log into meta/attempts/<id>_<ts>.json."""
    meta_dir = board / "meta"
    tel_path, log_path = meta_dir / f"{sid}.json", meta_dir / f"{sid}_log.jsonl"
    if not tel_path.is_file() and not log_path.is_file():
        return None
    record = (_read_json_dict(tel_path) if tel_path.is_file() else None) or {"order_id": oid, "model": "unknown"}
    now = datetime.now(UTC)
    record.update({
        "order_id": record.get("order_id") or oid, "reverted": True, "from_stage": from_stage,
        "archived_at": now.isoformat(), "logs": _read_jsonl_logs(log_path),
    })
    attempts_dir = meta_dir / "attempts"
    attempts_dir.mkdir(parents=True, exist_ok=True)
    archive_path = attempts_dir / f"{sid}_{now.strftime('%Y%m%dT%H%M%S_%fZ')}.json"
    archive_path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    tel_path.unlink(missing_ok=True)
    log_path.unlink(missing_ok=True)
    return str(archive_path)
