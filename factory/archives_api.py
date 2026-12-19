"""Archives telemetry aggregation and JSONL trajectory export for Cauldron UI."""

from __future__ import annotations

import json
from http import HTTPStatus
from pathlib import Path
from typing import Any

from factory import archives_analytics as aa
from factory.archives_leaderboard import build_daily_tokens, build_role_leaderboard
from factory.board import safe_order_id
from factory.redact import redact_text

EXPORT_FILENAME = "cauldron-trajectories.jsonl"
_NDJSON_MIME = "application/x-ndjson; charset=utf-8"
_ArchiveEntry = tuple[dict[str, Any], dict[str, Any], dict[str, Any], list[dict[str, Any]]]


def _read_json_dict(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None

def _read_jsonl_dicts(path: Path, *, tail: int | None = None) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows: list[dict[str, Any]] = []
    for raw in (line.strip() for line in (lines[-tail:] if tail is not None else lines)):
        if not raw:
            continue
        try:
            item = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            rows.append(item)
    return rows


def _extract_tokens(order: dict[str, Any], meta: dict[str, Any], ev: dict[str, Any]) -> int:
    p_tok, c_tok = int(meta.get("prompt_tokens") or 0), int(meta.get("completion_tokens") or 0)
    if p_tok + c_tok > 0:
        return p_tok + c_tok
    wt = (meta.get("extra") or {}).get("worker_tokens")
    if isinstance(wt, dict) and (wt_sum := sum(int(v or 0) for v in wt.values())) > 0:
        return wt_sum
    slice_tok = sum(int(sl.get("tokens") or 0) for sl in (order.get("slices") or []) if isinstance(sl, dict))
    return slice_tok if slice_tok > 0 else int(ev.get("tokens") or ev.get("total_tokens") or 0)


def _pick_score(meta: dict[str, Any], rev: dict[str, Any], ev: dict[str, Any]) -> int | float | None:
    for val in (meta.get("score"), rev.get("score"), ev.get("score")):
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return val
    return None


def _load_meta_and_turns(board_root: Path, oid: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    sid = safe_order_id(oid)
    meta = aa.backfill_lead_dev_model(_read_json_dict(board_root / "meta" / f"{sid}.json") or {}, board_root / "meta" / f"{sid}_log.jsonl")
    raw_turns = _read_jsonl_dicts(board_root / "meta" / f"{sid}_log.jsonl", tail=200)
    turns = [
        {"timestamp": str(r.get("timestamp") or ""), "role": str(r.get("role") or ""), "action": str(r.get("action") or ""),
         "summary": redact_text(str(r.get("summary") or "")[:400]), "slice": r.get("slice"), "tokens": int(r.get("tokens") or 0), **aa.extract_turn_power_fields(r)}
        for r in raw_turns
    ]
    return meta, turns


def _turn_served_model(turns: list[dict[str, Any]], role: str) -> str:
    return next((str(t["served_model"]) for t in turns if t.get("role") == role and t.get("served_model")), "")


def _normalize_order(
    order: dict[str, Any], stage_status: str, meta: dict[str, Any],
    ev: dict[str, Any], turns: list[dict[str, Any]],
) -> dict[str, Any]:
    rev = meta.get("reviewer") if isinstance(meta.get("reviewer"), dict) else {}
    ld = meta.get("lead_dev") if isinstance(meta.get("lead_dev"), dict) else {}
    extra = meta.get("extra") if isinstance(meta.get("extra"), dict) else {}
    verdict = str(rev.get("verdict") or ev.get("verdict") or "")
    dur = round(float(meta.get("duration_s") or order.get("active_seconds") or ev.get("duration_s") or 0.0), 2)
    saved_at = str(
        order.get("completed_at") or order.get("started_at") or order.get("created_at")
        or ev.get("saved_at") or ev.get("timestamp") or ""
    )
    coder_model = str(meta.get("model") or ev.get("model") or "")
    tokens = _extract_tokens(order, meta, ev)
    slices = aa.build_order_slices(order, meta, turns, tokens, dur, verdict)
    avg_watts, watts_measured = aa.resolve_avg_watts_info(order, meta, ev, coder_model)
    ld_dur, ld_watts, ld_meas = aa.extract_role_power(meta, turns, "lead_dev")
    _, rev_watts, rev_meas = aa.extract_role_power(meta, turns, "reviewer")
    plan_adh = meta.get("plan_adherence") if isinstance(meta.get("plan_adherence"), (int, float)) else 1.0
    first_pass = bool(meta["first_pass_clean"]) if "first_pass_clean" in meta else bool(ev.get("first_pass_clean", False))
    rev_lat = round(float(rev.get("latency_s") or ev.get("reviewer_latency_s") or 0.0), 2)
    rev_model = str(rev.get("model") or ev.get("reviewer_model") or "")
    rev_turns = aa.extract_reviewer_turn_records(turns, fallback_model=rev_model, fallback_latency_s=rev_lat)
    served = {k: v for k, v in (("lead_dev", str(ld.get("served_model") or _turn_served_model(turns, "lead_dev"))), ("reviewer", str(rev.get("served_model") or _turn_served_model(turns, "reviewer")))) if v}
    return {
        "order_id": str(order.get("id") or ev.get("order_id") or ""), "title": str(order.get("title") or ev.get("title") or ""),
        "project": str(order.get("project") or ev.get("project") or "general"), "status": str(order.get("status") or stage_status),
        "model": coder_model, "lead_dev_model": str(ld.get("model") or ev.get("lead_dev_model") or ""),
        "reviewer_model": rev_model or (rev_turns[-1]["model"] if rev_turns else ""), "reviewer_turns": rev_turns,
        "served_models": served, "verdict": verdict, "score": _pick_score(meta, rev, ev),
        "tokens": tokens, "role_tokens": aa.extract_role_tokens(meta, ev, turns, tokens),
        "duration_s": dur, "avg_watts": avg_watts, "watts_measured": watts_measured, "est_kwh": aa.compute_est_kwh(avg_watts, dur),
        "lead_dev_duration_s": ld_dur or round(float(ev.get("lead_dev_duration_s") or 0.0), 2),
        **({"lead_dev_avg_watts": ld_watts, "lead_dev_watts_measured": ld_meas} if ld_watts is not None else {}),
        **({"reviewer_avg_watts": rev_watts, "reviewer_watts_measured": rev_meas} if rev_watts is not None else {}),
        "review_loops": max(len(rev_turns), int(meta.get("review_loops") or ev.get("review_loops") or (1 if verdict else 0))),
        "ruff_retries": int(meta.get("ruff_retries") or ev.get("ruff_retries") or 0),
        "pytest_retries": int(meta.get("pytest_retries") or ev.get("pytest_retries") or 0),
        "gate_caught": bool(extra.get("gate_out")), "plan_adherence": float(plan_adh),
        "reviewer_latency_s": rev_lat, "first_pass_clean": first_pass,
        "checkpoint_commit": str(order.get("checkpoint_commit") or ev.get("checkpoint_commit") or ""),
        "saved_at": saved_at, "slice_count": len(slices) if slices else int(ev.get("slice_count") or 0),
        "slices": slices, "goal": redact_text(str(order.get("goal") or ev.get("goal") or "")[:1200]),
        "action_summary": redact_text(str(meta.get("action_summary") or ev.get("action_summary") or "")[:600]),
    }


def _collect_archive_entries(board_root: Path) -> list[_ArchiveEntry]:
    eval_by_id = {str(r["order_id"]): r for r in _read_jsonl_dicts(board_root / "meta" / "evals.jsonl") if str(r.get("order_id") or "").strip()}
    seen, entries = set(), []
    for stage in ("saved", "complete"):
        folder = board_root / stage
        for path in (sorted(folder.glob("*.json")) if folder.is_dir() else ()):
            order = _read_json_dict(path)
            oid = str(order.get("id") or "").strip() if order else ""
            if not order or not oid or oid in seen:
                continue
            seen.add(oid)
            meta, turns = _load_meta_and_turns(board_root, oid)
            entries.append((_normalize_order(order, stage, meta, eval_by_id.get(oid, {}), turns), order, meta, turns))
    for oid, ev in eval_by_id.items():
        if oid not in seen:
            meta, turns = _load_meta_and_turns(board_root, oid)
            entries.append((_normalize_order({"id": oid}, str(ev.get("status") or "saved"), meta, ev, turns), {}, meta, turns))
    entries.sort(key=lambda tup: (tup[0]["saved_at"], tup[0]["order_id"]), reverse=True)
    return entries


def _compute_summary(items: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(items)
    if total == 0:
        return {"total_shipped": 0, "first_pass_clean_pct": 0.0, "avg_score": None, "total_tokens": 0}
    scores = [float(i["score"]) for i in items if isinstance(i.get("score"), (int, float))]
    clean = sum(1 for i in items if i.get("first_pass_clean"))
    return {
        "total_shipped": total, "first_pass_clean_pct": round(100.0 * clean / total, 1),
        "avg_score": round(sum(scores) / len(scores), 1) if scores else None,
        "total_tokens": sum(int(i.get("tokens") or 0) for i in items),
    }

def build_archives_payload(board_root: Path) -> dict[str, Any]:
    """Return normalized archive rows plus project tree, daily tokens, timing KPIs, and role leaderboard."""
    items = [norm for norm, _order, _meta, _turns in _collect_archive_entries(board_root)]
    projects = aa.build_projects_tree(items)
    timing_avgs, first_pass_series = aa.build_timing_and_sparkline(items, projects)
    return {
        "items": items, "summary": _compute_summary(items), "projects": projects,
        "daily_tokens": build_daily_tokens(items), "timing_avgs": timing_avgs, "first_pass_series": first_pass_series,
        "role_leaderboard": build_role_leaderboard(items), "model_efficiency": aa.build_model_efficiency_report(items, board_root=board_root),
    }


def build_trajectories_jsonl(board_root: Path) -> bytes:
    """Build a redacted JSONL byte stream of verified archive metadata + turn summaries."""
    lines: list[str] = []
    for norm, order, meta, turns in _collect_archive_entries(board_root):
        row = {
            **norm, "title": redact_text(norm["title"]),
            "goal": redact_text(str(order.get("goal") or "")[:1200]),
            "target_files": list(order.get("target_files") or []),
            "outcome": meta.get("outcome"), "outcome_weight": float(meta.get("outcome_weight") or 0.0),
            "turn_count": len(turns), "turns": turns,
        }
        lines.append(json.dumps(row, ensure_ascii=False))
    return ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")

def handle_archives_get(path: str, board_root: Path) -> tuple[str, Any, int]:
    """Handle GET /api/archives and GET /api/archives/export."""
    if path == "/api/archives":
        return "json", build_archives_payload(board_root), HTTPStatus.OK
    if path == "/api/archives/export":
        return "download", (build_trajectories_jsonl(board_root), _NDJSON_MIME, EXPORT_FILENAME), HTTPStatus.OK
    return "json", {"error": "Not found"}, HTTPStatus.NOT_FOUND
