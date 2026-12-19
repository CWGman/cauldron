"""Wave 10 unit tests: Coder reasoning cap, DCGM power sampler, model-aware fallback, efficiency math."""

from __future__ import annotations

import json
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from factory import opencode_config
from factory.archives_api import build_archives_payload
from factory.archives_efficiency import build_model_efficiency_report
from factory.coder_reasoning import (
    resolve_coder_reasoning_budget,
    resolve_coder_reasoning_effort,
)
from factory.lead_dev import LeadDevPlan
from factory.lead_dev_meta import log_lead_dev_slicing
from factory.power_sampler import (
    PowerSampler,
    fallback_watts_for_model,
    resolve_watts_for_model,
)
from factory.runner_coder import run_coder_turn
from factory.runner_telemetry import RunMetrics, build_and_save_telemetry
from factory.schemas import ReviewResult, WorkOrder, WorkOrderSlice


def test_opencode_config_coder_reasoning_budget_and_output_floor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CAULDRON_CODER_REASONING_EFFORT", raising=False)
    monkeypatch.delenv("CAULDRON_CODER_REASONING_BUDGET", raising=False)
    assert resolve_coder_reasoning_effort() == "low"
    assert resolve_coder_reasoning_budget() == 2048

    cfg = opencode_config.build_opencode_config(tmp_path / "b1", probe_live=False, active_model="local-qwen-27b")
    model_cfg = cfg["providers"]["litellm"]["models"]["local-qwen-27b"]
    assert model_cfg["limit"]["output"] >= 16384
    assert model_cfg["options"]["reasoningEffort"] == "low"
    assert model_cfg["options"]["reasoning"] == {"effort": "low", "max_tokens": 2048}
    assert model_cfg["options"]["thinking"] == {"type": "enabled", "budget_tokens": 2048}

    # Large budget keeps limit.output safely above budget (>= 16384 and > budget)
    monkeypatch.setenv("CAULDRON_CODER_REASONING_EFFORT", "medium")
    monkeypatch.setenv("CAULDRON_CODER_REASONING_BUDGET", "12288")
    cfg_big = opencode_config.build_opencode_config(tmp_path / "b2", probe_live=False, active_model="local-qwen-27b")
    m_big = cfg_big["providers"]["litellm"]["models"]["local-qwen-27b"]
    assert m_big["limit"]["output"] >= 12288 + 8192 and m_big["limit"]["output"] >= 16384
    assert m_big["options"]["reasoningEffort"] == "medium"
    assert m_big["options"]["reasoning"]["max_tokens"] == 12288

    # 'off' / 'none' disables effort, 0 disables budget -> options omitted completely
    monkeypatch.setenv("CAULDRON_CODER_REASONING_EFFORT", "off")
    monkeypatch.setenv("CAULDRON_CODER_REASONING_BUDGET", "0")
    assert resolve_coder_reasoning_effort() is None
    assert resolve_coder_reasoning_budget() == 0
    cfg_off = opencode_config.build_opencode_config(tmp_path / "b3", probe_live=False, active_model="local-qwen-27b")
    assert "options" not in cfg_off["providers"]["litellm"]["models"]["local-qwen-27b"]

    monkeypatch.setenv("CAULDRON_CODER_REASONING_EFFORT", "none")
    assert resolve_coder_reasoning_effort() is None


def test_power_sampler_dcgm_sampling_and_graceful_noop() -> None:
    readings = iter([
        {"enabled": True, "gpus": 2, "watts": 320.0},
        {"enabled": True, "gpus": 2, "watts": 344.0},
    ])
    with PowerSampler(enabled=True, interval_s=0.05, fetch_fn=lambda: next(readings, {"enabled": True, "gpus": 2, "watts": 344.0})) as s:
        time.sleep(0.08)
    assert s.watts_measured is True and s.avg_watts is not None
    assert 320.0 <= s.avg_watts <= 344.0 and s.duration_s >= 0.05

    # Graceful no-op when DCGM disabled, unavailable, or raising OSError
    with PowerSampler(enabled=True, fetch_fn=lambda: {"enabled": False, "gpus": 0, "watts": 0}) as s_off:
        pass
    assert s_off.watts_measured is False and s_off.avg_watts is None

    with PowerSampler(enabled=True, fetch_fn=lambda: (_ for _ in ()).throw(OSError("dcgm down"))) as s_err:
        pass
    assert s_err.watts_measured is False and s_err.avg_watts is None

    # Disabled for cloud models
    called = {"n": 0}
    with PowerSampler(enabled=False, fetch_fn=lambda: (called.__setitem__("n", called["n"] + 1), {"enabled": True, "gpus": 1, "watts": 300})[1]) as s_cloud:
        pass
    assert called["n"] == 0 and s_cloud.watts_measured is False and s_cloud.avg_watts is None


def test_model_aware_fallback_watts_and_measured_flag() -> None:
    assert fallback_watts_for_model("local-qwen36-polystrata-35b") == 330.0
    assert fallback_watts_for_model("local-qwen3-32b-q6_k") == 330.0
    assert fallback_watts_for_model("local-qwen-27b") == 280.0
    assert fallback_watts_for_model("gemini-2.5-pro") == 0.0

    assert resolve_watts_for_model("local-polystrata-35b", None) == (330.0, False)
    assert resolve_watts_for_model("local-qwen-27b", None) == (280.0, False)
    assert resolve_watts_for_model("local-qwen-27b", 332.4) == (332.4, True)
    assert resolve_watts_for_model("gemini-2.5-pro", None) == (0.0, False)


def test_live_power_recorded_across_coder_and_lead_dev_archives(tmp_path: Path) -> None:
    board, repo = tmp_path / "board", tmp_path / "repo"
    repo.mkdir()
    (board / "saved").mkdir(parents=True)
    wo = WorkOrder(
        id="WO-PWR-1", title="Power Test", project="demo", goal="Test power capture",
        status="saved", slices=[WorkOrderSlice(id="S1", title="S1", goal="G", status="complete", tokens=1000)],
    )
    (board / "saved" / "WO-PWR-1.json").write_text(wo.model_dump_json(), encoding="utf-8")

    # Lead Dev slicing with measured DCGM watts + duration persists into meta & log
    plan = LeadDevPlan(served_model="local-polystrata-lead", tokens_used=600, duration_s=120.0, avg_watts=336.0, watts_measured=True)
    log_lead_dev_slicing(board, "WO-PWR-1", plan, model="local-polystrata-lead", action="slice", summary="Sliced", fallback_tokens=500, duration_s=120.0, slices=1)

    metrics = RunMetrics(review=ReviewResult(verdict="APPROVE", score=95, summary="Great", served_model="local-qwen-27b", avg_watts=295.0, watts_measured=True), review_lat=60.0)
    with patch("factory.power_sampler.fetch_gpu_summary", return_value={"enabled": True, "gpus": 2, "watts": 332.0}):
        run_coder_turn(wo, wo, metrics, repo_root=repo, board_root=board, slice_idx=0, coder_fn=lambda _p, _r: (0, "done"), coder_model="local-polystrata-q6")
    build_and_save_telemetry(wo, metrics, board_root=board, dataset_path=tmp_path / "ds.jsonl", coder_model="local-polystrata-q6", is_local=True, start_ts=time.monotonic() - 180.0)

    log_rows = [json.loads(ln) for ln in (board / "meta" / "WO-PWR-1_log.jsonl").read_text(encoding="utf-8").splitlines()]
    coder_log = next(r for r in log_rows if r["role"] == "coder")
    lead_log = next(r for r in log_rows if r["role"] == "lead_dev")
    assert coder_log["metrics"]["avg_watts"] == 332.0 and coder_log["metrics"]["watts_measured"] is True
    assert lead_log["metrics"]["avg_watts"] == 336.0 and lead_log["metrics"]["watts_measured"] is True

    payload = build_archives_payload(board)
    by_mr = {(r["model"], r["role"]): r for r in payload["model_efficiency"]["by_model_role"]}
    ld_row = by_mr[("local-polystrata-lead", "lead_dev")]
    assert ld_row["total_kwh"] > 0.0 and ld_row["avg_watts"] == 336.0 and ld_row["watts_measured"] is True
    cd_row = by_mr[("local-polystrata-q6", "coder")]
    assert cd_row["total_kwh"] > 0.0 and cd_row["avg_watts"] == 332.0 and cd_row["watts_measured"] is True


def test_archives_efficiency_wave10_metrics_and_default_sort() -> None:
    orders = [
        {
            "order_id": "WO-1", "status": "saved", "first_pass_clean": True,
            "model": "local-qwen36-polystrata-q6", "duration_s": 3600.0, "tokens": 6600,
            "role_tokens": {"coder": 6600, "reviewer": 1000},
            "slices": [{"status": "complete"}, {"status": "complete"}, {"status": "complete"}],
            "reviewer_turns": [
                {"model": "gemini-2.5-pro", "tokens": 600, "duration_s": 2.0, "verdict": "REJECT"},
                {"model": "gemini-2.5-pro", "tokens": 400, "duration_s": 1.5, "verdict": "APPROVE"},
            ],
        },
        {
            "order_id": "WO-2", "status": "saved", "first_pass_clean": False,
            "model": "local-qwen-27b", "duration_s": 1800.0, "avg_watts": 300.0, "watts_measured": True,
            "tokens": 3000, "role_tokens": {"coder": 3000},
            "slices": [{"status": "complete"}],
        },
    ]
    report = build_model_efficiency_report(orders, rate_per_kwh=0.20)
    rows = report["by_model_role"]
    by_mr = {(r["model"], r["role"]): r for r in rows}

    # Polystrata q6 fallback: 330W * 1h = 0.33 kWh, watts_measured=False, $0.066 / 3 slices = $0.022/slice
    poly = by_mr[("local-qwen36-polystrata-q6", "coder")]
    assert poly["avg_watts"] == 330.0 and poly["watts_measured"] is False
    assert poly["unique_wo_count"] == 1 and poly["avg_tokens_per_wo"] == 6600
    assert poly["tok_per_wh"] == pytest.approx(6600 / 330.0, abs=0.1)
    assert poly["slices_per_kwh"] == pytest.approx(3 / 0.33, abs=0.01)
    assert poly["cost_per_slice"] == pytest.approx(0.066 / 3, abs=1e-6)
    assert poly["first_pass_clean_pct"] == 100.0

    # Measured local model: 300W * 0.5h = 0.15 kWh, watts_measured=True, $0.03 / 1 slice = $0.03/slice
    qwen = by_mr[("local-qwen-27b", "coder")]
    assert qwen["avg_watts"] == 300.0 and qwen["watts_measured"] is True
    assert qwen["cost_per_slice"] == pytest.approx(0.03, abs=1e-6)

    # Cloud reviewer: 2 turns on 1 unique WO -> avg_tokens_per_wo = 1000 / 1 = 1000; 0 kWh -> None for Tok/Wh & Slices/kWh
    gem = by_mr[("gemini-2.5-pro", "reviewer")]
    assert gem["unique_wo_count"] == 1 and gem["avg_tokens_per_wo"] == 1000 and gem["slices"] == 2
    assert gem["tok_per_wh"] is None and gem["slices_per_kwh"] is None and gem["avg_watts"] == 0.0

    # Default sort is ascending by cost_per_slice
    costs = [r["cost_per_slice"] for r in rows if r["cost_per_slice"] is not None]
    assert costs == sorted(costs)
