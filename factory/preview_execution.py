"""Compact Work Order execution summary reader for preview adapters."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from factory.board import STAGE_DIRS, safe_order_id, slugify_project, stage_dir
from factory.schemas import WorkOrder

MAX_EXECUTION_OUTPUT_CHARS = 8000
_EXECUTED_STAGES = frozenset({"in_progress", "review", "complete", "saved", "failed"})
_FAIL_LOG_ACTIONS = frozenset({"gate_fail", "preview_gate", "abort", "reject"})


def _read_json_dict(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _parse_jsonl_row(line: str) -> dict[str, Any] | None:
    if not line.strip():
        return None
    try:
        row = json.loads(line)
    except ValueError:
        return None
    return row if isinstance(row, dict) else None


def _read_turn_logs(board_root: Path, order_id: str) -> list[dict[str, Any]]:
    log_path = board_root / "meta" / f"{safe_order_id(order_id)}_log.jsonl"
    if not log_path.is_file():
        return []
    lines = log_path.read_text(encoding="utf-8", errors="ignore").splitlines()[-100:]
    return [row for line in lines if (row := _parse_jsonl_row(line)) is not None]


def _parse_iso_dt(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw)
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def _order_timestamp(wo: WorkOrder, order_path: Path, logs: list[dict[str, Any]]) -> tuple[float, str]:
    candidates = [dt for dt in (wo.completed_at, wo.started_at, wo.created_at) if dt is not None]
    if logs and (log_dt := _parse_iso_dt(logs[-1].get("timestamp"))):
        candidates.append(log_dt)
    if candidates:
        latest = max(dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC) for dt in candidates)
        return latest.timestamp(), latest.isoformat()
    mtime = order_path.stat().st_mtime if order_path.exists() else 0.0
    return mtime, datetime.fromtimestamp(mtime, tz=UTC).isoformat()


def _extract_output(telemetry: dict[str, Any] | None, logs: list[dict[str, Any]]) -> str:
    sections: list[str] = []
    extra = (telemetry or {}).get("extra") if isinstance((telemetry or {}).get("extra"), dict) else {}
    gate_out = extra.get("gate_out") or (telemetry or {}).get("gate_output")
    if isinstance(gate_out, str) and gate_out.strip():
        sections.append(gate_out.strip())
    log_lines = [
        f"[{row.get('role', 'system')}/{row.get('action', 'log')}] {row.get('summary', '')}".strip()
        for row in logs
        if str(row.get("summary") or "").strip()
    ]
    if log_lines:
        sections.append("\n".join(log_lines))
    if not sections and telemetry and str(telemetry.get("action_summary") or "").strip():
        sections.append(str(telemetry["action_summary"]).strip())
    combined = "\n\n".join(sections)
    return combined[-MAX_EXECUTION_OUTPUT_CHARS:] if len(combined) > MAX_EXECUTION_OUTPUT_CHARS else combined


def _derive_exit_status(stage: str, verdict: str | None, logs: list[dict[str, Any]]) -> str:
    if verdict == "APPROVE" or stage in ("complete", "saved"):
        return "PASS"
    if verdict == "REJECT" or stage == "failed":
        return "FAIL"
    if stage in ("in_progress", "review"):
        return "RUNNING"
    if any(str(row.get("action") or "").lower() in _FAIL_LOG_ACTIONS for row in logs):
        return "FAIL"
    return "PENDING"


def _load_order(path: Path) -> WorkOrder | None:
    try:
        return WorkOrder.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _matching_orders(board_root: Path, project_slug: str) -> list[tuple[str, Path, WorkOrder]]:
    target_slug = slugify_project(project_slug)
    matched: list[tuple[str, Path, WorkOrder]] = []
    for stage in STAGE_DIRS:
        folder = stage_dir(board_root, stage)
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.json")):
            wo = _load_order(path)
            if wo and (wo.project == project_slug or slugify_project(wo.project) == target_slug):
                matched.append((stage, path, wo))
    return matched


def _summarize_order(board_root: Path, stage: str, path: Path, wo: WorkOrder) -> tuple[tuple[int, float, float], dict[str, Any]]:
    telemetry = _read_json_dict(board_root / "meta" / f"{safe_order_id(wo.id)}.json")
    logs = _read_turn_logs(board_root, wo.id)
    ts, updated_at = _order_timestamp(wo, path, logs)
    executed = int(stage in _EXECUTED_STAGES or telemetry is not None or bool(logs))
    reviewer = (telemetry or {}).get("reviewer") if isinstance((telemetry or {}).get("reviewer"), dict) else {}
    verdict = reviewer.get("verdict")
    raw_score = (telemetry or {}).get("score")
    score = raw_score if isinstance(raw_score, int) else reviewer.get("score")
    rank_key = (executed, ts, path.stat().st_mtime if path.exists() else 0.0)
    summary = {
        "order_id": wo.id,
        "title": wo.title,
        "stage": stage,
        "verdict": verdict,
        "score": score,
        "exit_status": _derive_exit_status(stage, verdict, logs),
        "output": _extract_output(telemetry, logs),
        "updated_at": updated_at,
    }
    return rank_key, summary


def latest_project_execution(board_root: Path, project_slug: str) -> dict[str, Any] | None:
    """Return a compact execution summary for the most recent Work Order of project_slug."""
    slug = project_slug.strip()
    if not slug or not board_root.is_dir():
        return None
    ranked = [_summarize_order(board_root, stage, path, wo) for stage, path, wo in _matching_orders(board_root, slug)]
    return max(ranked, key=lambda item: item[0])[1] if ranked else None
