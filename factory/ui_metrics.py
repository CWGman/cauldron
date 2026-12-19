"""GPU DCGM metrics and per-order/overall telemetry aggregation for the Cauldron UI."""

import json
import os
import urllib.request
from pathlib import Path
from typing import Any

from factory.board import safe_order_id
from factory.cost_attach import attach_order_costs, enrich_log_costs

DCGM_URLS = ("http://127.0.0.1:9400/metrics",)


def configured_dcgm_urls() -> tuple[str, ...]:
    """Resolve DCGM_URLS env var; fall back to homelab tuple only when BODY_BOX_MAC is set."""
    raw = os.environ.get("DCGM_URLS")
    if raw is not None:
        return tuple(u.strip() for u in raw.split(",") if u.strip())
    return DCGM_URLS if os.environ.get("BODY_BOX_MAC", "").strip() else ()


def _scrape_dcgm_text(url: str) -> str:
    """Fetch Prometheus metrics text from a single DCGM exporter endpoint."""
    try:
        with urllib.request.urlopen(url, timeout=1.2) as resp:
            return resp.read().decode("utf-8", errors="ignore")
    except OSError:
        return ""


def _parse_dcgm_line(line: str) -> tuple[str, float] | None:
    """Parse one non-comment DCGM metric line into (metric_prefix, float_value)."""
    if not line or line.startswith("#"):
        return None
    parts = line.rsplit(" ", 1)
    if len(parts) != 2:
        return None
    try:
        return parts[0], float(parts[1])
    except ValueError:
        return None


_DCGM_SUM_KEYS = {"DCGM_FI_DEV_FB_USED": "used_mib", "DCGM_FI_DEV_FB_FREE": "free_mib", "DCGM_FI_DEV_POWER_USAGE": "watts"}
_DCGM_MAX_KEYS = {"DCGM_FI_DEV_GPU_UTIL": "max_util", "DCGM_FI_DEV_GPU_TEMP": "max_temp"}


def _apply_dcgm_metric(name: str, val: float, acc: dict[str, float]) -> None:
    if name in _DCGM_SUM_KEYS:
        acc[_DCGM_SUM_KEYS[name]] += val
        if name == "DCGM_FI_DEV_FB_USED":
            acc["gpus"] += 1
        return
    if name in _DCGM_MAX_KEYS:
        key = _DCGM_MAX_KEYS[name]
        acc[key] = max(acc[key], val)


def _accumulate_dcgm(text: str, acc: dict[str, float]) -> None:
    """Fold parsed DCGM lines from one node into the cluster summary accumulator."""
    for line in text.splitlines():
        parsed = _parse_dcgm_line(line)
        if parsed is None:
            continue
        metric, val = parsed
        name, sep, _ = metric.partition("{")
        if sep:
            _apply_dcgm_metric(name, val, acc)


def fetch_gpu_summary() -> dict[str, Any]:
    """Scrape top-line VRAM, util, watts, and temp from configured DCGM exporters."""
    urls = configured_dcgm_urls()
    acc = {"used_mib": 0.0, "free_mib": 0.0, "watts": 0.0, "max_util": 0.0, "max_temp": 0.0, "gpus": 0.0}
    for url in urls:
        _accumulate_dcgm(_scrape_dcgm_text(url), acc)
    return {
        "enabled": bool(urls), "gpus": int(acc["gpus"]),
        "vram_used_gb": round(acc["used_mib"] / 1024, 1),
        "vram_total_gb": round((acc["used_mib"] + acc["free_mib"]) / 1024, 1),
        "max_util": round(acc["max_util"]), "watts": round(acc["watts"]), "max_temp": round(acc["max_temp"]),
    }


def _read_meta_record(path: Path) -> dict[str, Any] | None:
    """Read a completed OrderTelemetry JSON file, skipping partial/non-order records."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not (isinstance(data, dict) and "order_id" in data):
        return None
    return None if (data.get("extra") or {}).get("in_progress") else data


def _load_meta_records(board_root: Path) -> list[dict[str, Any]]:
    """Load OrderTelemetry dicts from meta/attempts/*.json and meta/*.json."""
    meta_dir = board_root / "meta"
    if not meta_dir.is_dir():
        return []
    attempts_dir = meta_dir / "attempts"
    paths = sorted(attempts_dir.glob("*.json")) if attempts_dir.is_dir() else []
    paths.extend(p for p in sorted(meta_dir.glob("*.json")) if p.name != "last_event.json")
    return [rec for p in paths if (rec := _read_meta_record(p)) is not None]


def _clean_streak(records: list[dict[str, Any]]) -> int:
    """Count trailing consecutive runs with first_pass_clean=True."""
    streak = 0
    for rec in reversed(records):
        if not rec.get("first_pass_clean"):
            break
        streak += 1
    return streak


def compute_overall_stats(board_root: Path) -> dict[str, Any]:
    """Aggregate saved meta/*.json OrderTelemetry files into overall run metrics."""
    records = _load_meta_records(board_root)
    n = len(records)
    if n == 0:
        return {
            "runs": 0, "first_pass_pct": 0.0, "avg_score": 0.0, "avg_plan_adherence": 0.0,
            "avg_step_efficiency": 0.0, "clean_streak": 0, "avg_error_recovery": 0.0,
            "avg_duration_s": 0.0, "avg_turns": 0.0, "total_tokens": 0, "reasoning_tokens": 0,
            "avg_ttft_s": 0.0, "avg_decode_tps": 0.0, "ruff_retries": 0, "pytest_retries": 0,
            "search_calls": 0, "search_success_pct": 0.0, "facts_promoted": 0, "reverted_runs": 0,
        }

    scores = [r["score"] for r in records if isinstance(r.get("score"), (int, float))]
    s_calls = sum((r.get("search") or {}).get("calls", 0) for r in records)
    s_ok = sum((r.get("search") or {}).get("successes", 0) for r in records)
    s_facts = sum((r.get("search") or {}).get("facts_promoted", 0) for r in records)
    ttfts = [r["ttft_s"] for r in records if r.get("ttft_s", 0) > 0]
    tps = [r["decode_tps"] for r in records if r.get("decode_tps", 0) > 0]
    return {
        "runs": n, "first_pass_pct": round(100.0 * sum(bool(r.get("first_pass_clean")) for r in records) / n, 1),
        "avg_score": round(sum(scores) / len(scores), 1) if scores else 0.0,
        "avg_plan_adherence": round(100.0 * sum(r.get("plan_adherence", 1.0) for r in records) / n, 1),
        "avg_step_efficiency": round(100.0 * sum(r.get("step_efficiency", 1.0) for r in records) / n, 1),
        "clean_streak": _clean_streak(records),
        "avg_error_recovery": round(100.0 * sum(r.get("error_recovery_rate", 1.0) for r in records) / n, 1),
        "avg_duration_s": round(sum(r.get("duration_s", 0.0) for r in records) / n, 1),
        "avg_turns": round(sum(r.get("turns", 0) for r in records) / n, 2),
        "total_tokens": sum(r.get("prompt_tokens", 0) + r.get("completion_tokens", 0) for r in records),
        "reasoning_tokens": sum(r.get("reasoning_tokens", 0) for r in records),
        "avg_ttft_s": round(sum(ttfts) / len(ttfts), 2) if ttfts else 0.0,
        "avg_decode_tps": round(sum(tps) / len(tps), 1) if tps else 0.0,
        "ruff_retries": sum(r.get("ruff_retries", 0) for r in records),
        "pytest_retries": sum(r.get("pytest_retries", 0) for r in records),
        "search_calls": s_calls, "search_success_pct": round(100.0 * s_ok / s_calls, 1) if s_calls else 0.0,
        "facts_promoted": s_facts, "reverted_runs": sum(bool(r.get("reverted")) for r in records),
    }


def _load_meta_summary(board_root: Path, order_id: str) -> tuple[dict[str, int] | None, float | None, dict[str, Any] | None]:
    """Load saved per-worker token counts, duration_s, and raw meta JSON, if present."""
    meta_path = board_root / "meta" / f"{safe_order_id(order_id)}.json"
    if not meta_path.is_file():
        return None, None, None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        wt = (meta.get("extra") or {}).get("worker_tokens")
        dur = meta.get("duration_s")
        return (wt if isinstance(wt, dict) else None), (float(dur) if isinstance(dur, (int, float)) else None), (meta if isinstance(meta, dict) else None)
    except (OSError, ValueError):
        return None, None, None


def order_with_tokens(board_root: Path, order: Any, *, observed_watts: float | None = None) -> dict[str, Any]:
    """Serialize a WorkOrder and attach per-worker token counts, cost, and timer metadata."""
    data = order.model_dump(mode="json")
    data["started_at"] = data.get("started_at") or data.get("created_at")
    slice_tok = sum(int(getattr(sl, "tokens", 0) or 0) for sl in (getattr(order, "slices", None) or []))
    wt = {
        "scroll": max(1, len(order.goal) // 4) if order.goal else 0,
        "lead_dev": max(1, len(order.model_dump_json()) // 4), "coder": slice_tok, "reviewer": 0,
    }
    saved, dur, meta = _load_meta_summary(board_root, order.id)
    if saved is not None:
        wt.update({k: int(saved.get(k, wt[k]) or 0) for k in wt})
        wt["coder"] = max(wt["coder"], slice_tok)
    if data.get("completed_at") is None and dur is not None:
        data["duration_s"] = dur
    data["worker_tokens"] = wt
    attach_order_costs(board_root, data, meta, watts=observed_watts)
    return data


def load_order_details(board_root: Path, order_id: str) -> dict[str, Any]:
    """Load per-order 3-worker telemetry and recent redacted turn logs with cost tooltips."""
    sid = safe_order_id(order_id)
    tel_path, log_path = board_root / "meta" / f"{sid}.json", board_root / "meta" / f"{sid}_log.jsonl"
    telemetry = json.loads(tel_path.read_text(encoding="utf-8")) if tel_path.is_file() else None
    lines = log_path.read_text(encoding="utf-8").splitlines()[-200:] if log_path.is_file() else []
    logs = enrich_log_costs([json.loads(line) for line in lines if line.strip()], telemetry, board_root=board_root)
    return {"order_id": order_id, "telemetry": telemetry, "logs": logs}
