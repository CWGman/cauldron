"""Unit tests for Wave 6.4b Archives Analytics API: tree grouping, leaderboards, daily tokens, and kWh math."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from factory.archives_api import build_archives_payload
from factory.board import save_telemetry
from factory.schemas import (
    LeadDevStats,
    OrderTelemetry,
    ReviewerStats,
    WorkOrder,
    WorkOrderSlice,
)
from factory.telemetry import append_turn_log


def _seed_analytics_board(board: Path) -> None:
    (board / "saved").mkdir(parents=True)
    (board / "complete").mkdir(parents=True)

    # WO-A1: local model with explicit avg_watts=360W, 1800s -> 0.18 kWh, 2 slices, day 1
    wo_a1 = WorkOrder(
        id="WO-A1", title="Build Parser", project="alpha", goal="Parse telemetry logs",
        status="saved", checkpoint_commit="1111aaaa",
        completed_at=datetime(2026, 12, 11, 12, 0, tzinfo=UTC), active_seconds=1800.0,
        slices=[
            WorkOrderSlice(id="S1", title="Tokenizer", goal="Tokenize", target_files=["parser.py"], status="complete", tokens=1200),
            WorkOrderSlice(id="S2", title="AST", goal="Build AST", target_files=["ast_node.py"], status="complete", tokens=800),
        ],
    )
    (board / "saved" / "WO-A1.json").write_text(wo_a1.model_dump_json(indent=2), encoding="utf-8")
    save_telemetry(
        board,
        OrderTelemetry(
            order_id="WO-A1", model="local-qwen-27b", prompt_tokens=1500, completion_tokens=500,
            duration_s=1800.0, review_loops=1, ruff_retries=1, pytest_retries=0,
            first_pass_clean=True, plan_adherence=0.95, score=92,
            lead_dev=LeadDevStats(model="local-lead-32b", planned_files=2, scope_drift_files=0),
            reviewer=ReviewerStats(model="cloud-reviewer", verdict="APPROVE", score=92, latency_s=1.5),
            extra={"avg_watts": 360.0, "worker_tokens": {"lead_dev": 400, "coder": 2000, "reviewer": 300}},
        ),
    )
    append_turn_log(board, "WO-A1", "coder", "ruff_fail", "Fixed ruff import", slice_label="S1", tokens=200)

    # WO-A2: historical local WO with NO avg_watts -> fallback 280W, 3600s -> 0.28 kWh, day 2
    wo_a2 = WorkOrder(
        id="WO-A2", title="Add Caching", project="alpha", goal="Cache parsed results",
        status="saved", checkpoint_commit="2222bbbb",
        completed_at=datetime(2026, 12, 12, 14, 0, tzinfo=UTC), active_seconds=3600.0,
        slices=[WorkOrderSlice(id="S1", title="LRU", goal="Add LRU", target_files=["cache.py"], status="complete", tokens=1000)],
    )
    (board / "saved" / "WO-A2.json").write_text(wo_a2.model_dump_json(indent=2), encoding="utf-8")
    save_telemetry(
        board,
        OrderTelemetry(
            order_id="WO-A2", model="local-qwen-27b", prompt_tokens=600, completion_tokens=400,
            duration_s=3600.0, review_loops=2, ruff_retries=0, pytest_retries=2,
            first_pass_clean=False, plan_adherence=0.85, score=80,
            lead_dev=LeadDevStats(model="local-lead-32b", planned_files=1),
            reviewer=ReviewerStats(model="cloud-reviewer", verdict="REJECT", score=80, latency_s=2.5),
            extra={"worker_tokens": {"lead_dev": 200, "coder": 1000, "reviewer": 500}},
        ),
    )

    # WO-B1: pure cloud-only WO -> 0W, est_kwh=0.0, day 2, different project & models
    wo_b1 = WorkOrder(
        id="WO-B1", title="Cloud Synthesis", project="beta", goal="Draft docs via cloud",
        status="complete", checkpoint_commit="3333cccc",
        completed_at=datetime(2026, 12, 12, 16, 0, tzinfo=UTC), active_seconds=600.0,
        slices=[WorkOrderSlice(id="S1", title="Docs", goal="Write docs", target_files=["docs.md"], status="complete", tokens=500)],
    )
    (board / "complete" / "WO-B1.json").write_text(wo_b1.model_dump_json(indent=2), encoding="utf-8")
    save_telemetry(
        board,
        OrderTelemetry(
            order_id="WO-B1", model="cloud-reviewer", prompt_tokens=300, completion_tokens=200,
            duration_s=600.0, review_loops=1, first_pass_clean=True, plan_adherence=1.0, score=96,
            lead_dev=LeadDevStats(model="cloud-planner", planned_files=1),
            reviewer=ReviewerStats(model="cloud-reviewer-alt", verdict="APPROVE", score=96, latency_s=1.0),
            extra={"same_family_review": True, "worker_tokens": {"lead_dev": 100, "coder": 500, "reviewer": 250}},
        ),
    )


def test_projects_tree_and_slice_enrichment(tmp_path: Path) -> None:
    _seed_analytics_board(tmp_path)
    payload = build_archives_payload(tmp_path)
    by_proj = {p["project"]: p for p in payload["projects"]}
    assert set(by_proj.keys()) == {"alpha", "beta"}

    alpha = by_proj["alpha"]
    assert alpha["wo_count"] == 2 and alpha["slice_count"] == 3
    assert alpha["first_pass_pct"] == 50.0 and alpha["avg_score"] == 86.0
    assert alpha["total_tokens"] == 3000 and alpha["total_duration_s"] == 5400.0
    assert alpha["est_kwh"] == pytest.approx(0.46, abs=1e-6)

    wo_a1 = next(o for o in alpha["orders"] if o["order_id"] == "WO-A1")
    assert len(wo_a1["slices"]) == 2
    s1, s2 = wo_a1["slices"]
    assert s1["title"] == "Tokenizer" and s1["target_file"] == "parser.py"
    assert s1["tokens"] == 1200 and s1["pct_of_wo"] == 60.0 and s1["retries"] == 1 and s1["verdict"] == "APPROVE"
    assert s2["tokens"] == 800 and s2["pct_of_wo"] == 40.0 and s2["duration_s"] == 720.0


def test_role_leaderboard_strict_separation(tmp_path: Path) -> None:
    _seed_analytics_board(tmp_path)
    lb = build_archives_payload(tmp_path)["role_leaderboard"]

    # Coder models strictly separated from lead_dev/reviewer
    coders = {r["model"]: r for r in lb["coder"]}
    assert set(coders.keys()) == {"local-qwen-27b", "cloud-reviewer"}
    assert "local-lead-32b" not in coders and "cloud-reviewer-alt" not in coders
    qwen = coders["local-qwen-27b"]
    assert qwen["runs"] == 2 and qwen["slices"] == 3 and qwen["first_pass_pct"] == 50.0
    assert qwen["avg_score"] == 86.0 and qwen["gate_retries"] == 3 and qwen["tokens_per_slice"] == 1000

    # Lead Dev leaderboard only contains lead_dev models with lead_dev metrics
    leads = {r["model"]: r for r in lb["lead_dev"]}
    assert set(leads.keys()) == {"local-lead-32b", "cloud-planner"}
    assert leads["local-lead-32b"]["orders"] == 2
    assert leads["local-lead-32b"]["avg_slices_per_wo"] == 1.5
    assert leads["local-lead-32b"]["plan_adherence_pct"] == 90.0
    assert leads["local-lead-32b"]["planning_tokens"] == 600

    # Reviewer leaderboard only contains reviewer models with reviewer metrics
    revs = {r["model"]: r for r in lb["reviewer"]}
    assert set(revs.keys()) == {"cloud-reviewer", "cloud-reviewer-alt"}
    assert revs["cloud-reviewer"]["reviews"] == 2 and revs["cloud-reviewer"]["approve_pct"] == 50.0
    assert revs["cloud-reviewer"]["avg_score_given"] == 86.0 and revs["cloud-reviewer"]["avg_latency_s"] == 2.0
    assert revs["cloud-reviewer"]["tokens_per_review"] == 400


def test_daily_tokens_timing_and_kwh_estimation(tmp_path: Path) -> None:
    _seed_analytics_board(tmp_path)
    payload = build_archives_payload(tmp_path)

    daily = payload["daily_tokens"]
    assert [d["date"] for d in daily] == ["2026-12-11", "2026-12-12"]
    assert daily[0]["by_role"] == {"lead_dev": 400, "coder": 2000, "reviewer": 300}
    assert daily[0]["by_model"] == {"local-qwen-27b": 2000, "local-lead-32b": 400, "cloud-reviewer": 300}
    assert daily[1]["by_role"] == {"lead_dev": 300, "coder": 1500, "reviewer": 750}
    assert daily[1]["by_model"]["cloud-reviewer"] == 1000  # 500 coder on WO-B1 + 500 reviewer on WO-A2

    by_id = {o["order_id"]: o for o in payload["items"]}
    assert by_id["WO-A1"]["avg_watts"] == 360.0 and by_id["WO-A1"]["est_kwh"] == pytest.approx(0.18, abs=1e-6)
    assert by_id["WO-A2"]["avg_watts"] == 280.0 and by_id["WO-A2"]["est_kwh"] == pytest.approx(0.28, abs=1e-6)
    assert by_id["WO-B1"]["avg_watts"] == 0.0 and by_id["WO-B1"]["est_kwh"] == 0.0

    timing = payload["timing_avgs"]
    assert timing["avg_wo_s"] == 2000.0
    assert timing["avg_slice_s"] == 1500.0
    assert timing["avg_project_s"] == 3000.0
    assert timing["gate_catch_rate_pct"] == 66.7
    assert timing["tokens_per_slice"] == 875

    series = payload["first_pass_series"]
    assert [(s["date"], s["first_pass_pct"]) for s in series] == [("2026-12-11", 100.0), ("2026-12-12", 50.0)]

    # Pure cloud-only eval record without meta falls back to 0W
    (tmp_path / "meta" / "evals.jsonl").write_text(
        json.dumps({"order_id": "WO-C1", "model": "gemini-2.5-pro", "duration_s": 100.0, "saved_at": "2026-12-13T00:00:00Z"}) + "\n",
        encoding="utf-8",
    )
    by_id2 = {o["order_id"]: o for o in build_archives_payload(tmp_path)["items"]}
    assert by_id2["WO-C1"]["avg_watts"] == 0.0 and by_id2["WO-C1"]["est_kwh"] == 0.0
