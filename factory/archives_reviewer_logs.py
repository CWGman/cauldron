"""Per-turn Reviewer log extraction helpers for Archives efficiency analytics."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from factory.archives_models import canonicalize_model_id
from factory.board import safe_order_id


def _num(val: Any) -> float | None:
    return None if isinstance(val, bool) or not isinstance(val, (int, float)) else max(0.0, float(val))


def extract_turn_power_fields(r: dict[str, Any]) -> dict[str, Any]:
    """Extract duration_s, avg_watts, watts_measured, and served_model from a raw turn-log entry."""
    m = r.get("metrics") if isinstance(r.get("metrics"), dict) else {}
    out: dict[str, Any] = {}
    if isinstance((d := m.get("duration_s")), (int, float)) and not isinstance(d, bool):
        out["duration_s"] = float(d)
    if isinstance((w := m.get("avg_watts")), (int, float)) and not isinstance(w, bool):
        out["avg_watts"] = float(w)
        out["watts_measured"] = bool(m.get("watts_measured", True))
    if sm := str(r.get("model") or m.get("served_model") or r.get("served_model") or "").strip():
        out["served_model"] = sm
    return out


def _extract_watts(row: dict[str, Any], metrics: dict[str, Any]) -> tuple[float | None, bool]:
    raw_w = _num(row.get("avg_watts"))
    if raw_w is None:
        raw_w = _num(metrics.get("avg_watts"))
    if raw_w is None:
        return None, False
    flag = row.get("watts_measured") if "watts_measured" in row else metrics.get("watts_measured")
    return round(raw_w, 1), (True if flag is None else bool(flag))


def extract_role_power(meta: dict[str, Any], turns: list[dict[str, Any]], role: str) -> tuple[float, float | None, bool]:
    """Return (duration_s, avg_watts, watts_measured) for lead_dev or reviewer from meta + turns."""
    block = meta.get(role) if isinstance(meta.get(role), dict) else {}
    role_turns = [t for t in turns if str(t.get("role") or "").strip().strip("[]").lower() == role]
    dur = _num(block.get("latency_s")) or 0.0
    if dur <= 0 and role_turns:
        dur = round(sum(float(_num(t.get("duration_s")) or 0.0) for t in role_turns), 2)
    raw_w, measured = _extract_watts(block, {})
    if raw_w is not None:
        return round(dur, 2), raw_w, measured
    measured_turns = [(w, float(_num(t.get("duration_s")) or 1.0)) for t in role_turns for w, m in [_extract_watts(t, {})] if w is not None and m]
    if measured_turns:
        tot_d = sum(d for _, d in measured_turns)
        avg_w = round(sum(w * d for w, d in measured_turns) / tot_d, 1) if tot_d > 0 else measured_turns[-1][0]
        return round(dur, 2), avg_w, True
    return round(dur, 2), None, False


def extract_reviewer_turn_records(
    turns: list[dict[str, Any]], *, fallback_model: str = "", fallback_latency_s: float = 0.0
) -> list[dict[str, Any]]:
    """Extract per-turn reviewer records (including REJECT and fallback/local models) from turn logs."""
    out: list[dict[str, Any]] = []
    fb_model = str(fallback_model or "").strip()
    fb_lat = max(0.0, float(fallback_latency_s or 0.0))
    for row in turns:
        if not isinstance(row, dict):
            continue
        if str(row.get("role") or "").strip().strip("[]").lower() != "reviewer":
            continue
        metrics = row.get("metrics") if isinstance(row.get("metrics"), dict) else {}
        raw_model = str(row.get("served_model") or row.get("model") or metrics.get("served_model") or fb_model).strip()
        model = canonicalize_model_id(raw_model)
        if not model:
            continue
        dur_raw = _num(row.get("duration_s"))
        if dur_raw is None:
            dur_raw = _num(metrics.get("duration_s"))
        avg_w, w_meas = _extract_watts(row, metrics)
        rec: dict[str, Any] = {
            "model": model,
            "raw_model": raw_model,
            "verdict": str(row.get("action") or row.get("verdict") or "REVIEW").strip().upper(),
            "tokens": max(0, int(row.get("tokens") or 0)),
            "duration_s": dur_raw if dur_raw is not None else fb_lat,
        }
        if avg_w is not None:
            rec.update({"avg_watts": avg_w, "watts_measured": w_meas})
        out.append(rec)
    return out


def read_reviewer_turns_from_log(
    log_path: Path, *, fallback_model: str = "", fallback_latency_s: float = 0.0
) -> list[dict[str, Any]]:
    """Read `*_log.jsonl` and return structured per-turn reviewer records."""
    if not log_path.is_file():
        return []
    try:
        lines = log_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    turns: list[dict[str, Any]] = []
    for raw in lines:
        if not raw.strip():
            continue
        try:
            item = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            turns.append(item)
    return extract_reviewer_turn_records(turns, fallback_model=fallback_model, fallback_latency_s=fallback_latency_s)


def resolve_order_reviewer_turns(order: dict[str, Any], board_root: Path | None) -> list[dict[str, Any]]:
    """Resolve per-turn reviewer entries from inline order fields, turns, or `meta/<id>_log.jsonl`."""
    fb_model = str(order.get("reviewer_model") or "").strip()
    fb_lat = max(0.0, float(order.get("reviewer_latency_s") or 0.0))
    raw = order.get("reviewer_turns")
    if isinstance(raw, list) and raw:
        out_inline: list[dict[str, Any]] = []
        for t in raw:
            raw_m = str(t.get("raw_model") or t.get("model") or fb_model).strip() if isinstance(t, dict) else ""
            canon_m = canonicalize_model_id(str(t.get("model") or raw_m)) if raw_m else ""
            if not canon_m:
                continue
            avg_w, w_meas = _extract_watts(t, {})
            entry: dict[str, Any] = {
                "model": canon_m,
                "raw_model": raw_m,
                "verdict": str(t.get("verdict") or t.get("action") or "REVIEW").strip().upper(),
                "tokens": max(0, int(t.get("tokens") or 0)),
                "duration_s": max(0.0, float(t.get("duration_s") or fb_lat)),
            }
            if avg_w is not None:
                entry.update({"avg_watts": avg_w, "watts_measured": w_meas})
            out_inline.append(entry)
        return out_inline
    if isinstance(order.get("turns"), list):
        return extract_reviewer_turn_records(order["turns"], fallback_model=fb_model, fallback_latency_s=fb_lat)
    oid = str(order.get("order_id") or "").strip()
    if board_root is not None and oid:
        return read_reviewer_turns_from_log(
            board_root / "meta" / f"{safe_order_id(oid)}_log.jsonl", fallback_model=fb_model, fallback_latency_s=fb_lat
        )
    return []
