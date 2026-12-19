"""Wave 6.6 unit tests: turn model provenance, cost estimator, 75s reviewer timeout, 400 surfacing, prompt rule."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from factory import lead_dev, reviewer, runner, runner_coder, scroll_stamp
from factory.board import move_order
from factory.cost_attach import enrich_scroll_chat_costs
from factory.cost_estimator import (
    DEFAULT_KWH_RATE,
    estimate_turn_cost,
    format_cost_tooltip,
    lookup_cloud_rates,
)
from factory.failover import classify_coder_provider_error, save_worker_failover
from factory.lead_dev import LeadDevPlan
from factory.runner_jit import resolve_pending_slice
from factory.schemas import ReviewResult, WorkOrder, WorkOrderSlice
from factory.scroll_turn import build_turn_trace
from factory.ui_metrics import load_order_details, order_with_tokens


def _init_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    for cmd in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.email", "t@local.test"],
        ["git", "config", "user.name", "Test"],
        ["git", "add", "."],
        ["git", "commit", "-m", "init"],
    ):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)
    return repo


def test_cost_estimator_local_cloud_unknown_and_tooltip_format() -> None:
    local = estimate_turn_cost("local-qwen4-35b-a3b", total_tokens=4000, duration_s=95.0, watts=280.0, kwh_rate=DEFAULT_KWH_RATE)
    assert local["cloud_usd"] == 0.0 and local["known"] is True
    assert local["local_usd"] == pytest.approx((280.0 / 1000.0) * (95.0 / 3600.0) * DEFAULT_KWH_RATE, rel=1e-3)
    assert "Cloud API: $0.00" in local["tooltip"]

    cloud = estimate_turn_cost("gemini/gemini-2.5-pro-05-06", prompt_tokens=1000, completion_tokens=455)
    assert cloud["local_usd"] == 0.0 and cloud["known"] is True
    assert cloud["cloud_usd"] == pytest.approx((1000 * 1.25 + 455 * 10.0) / 1_000_000.0, rel=1e-4)
    assert lookup_cloud_rates("gpt-4o-mini-2024-07-18") == (0.15, 0.60)

    unknown = estimate_turn_cost("mystery-cloud-model-9000", prompt_tokens=1000, completion_tokens=500)
    assert unknown["known"] is False and unknown["cloud_usd"] is None and unknown["total_usd"] is None
    assert "Est. Cost: N/A" in unknown["tooltip"] and "Cloud API: N/A" in unknown["tooltip"]

    assert format_cost_tooltip(0.0011, 0.0058) == "Est. Cost: $0.0069 (Local Power: $0.0011 · Cloud API: $0.0058)"


def test_turn_log_model_persistence_and_cost_enrichment_for_all_roles(tmp_path: Path) -> None:
    repo, board = _init_repo(tmp_path / "repo"), tmp_path / "board"
    wo = WorkOrder(
        id="WO-W66-1", title="Model Provenance", goal="Track model per turn",
        slices=[WorkOrderSlice(id="S1", title="Core", goal="Edit app", target_files=["app.py"])],
    )
    lead_dev.save_drafts([wo], board / "drafts")
    queued = move_order(board, wo.id, "draft", "queue")

    def fake_coder(_prompt: str, root: Path) -> tuple[int, str]:
        (root / "app.py").write_text("x = 2\n", encoding="utf-8")
        return 0, "edited app.py"

    fake_coder.last_model = "local-qwen4-35b-a3b"  # type: ignore[attr-defined]
    runner.run_work_order(
        queued, repo, board, dataset_path=tmp_path / "ds.jsonl", wake_body_box=False,
        coder_fn=fake_coder, gate_fn=lambda _r: (True, False, False, "ok"),
        review_fn=lambda *_: ReviewResult(
            verdict="APPROVE", score=94, summary="Clean", tokens_used=1200,
            prompt_tokens=900, completion_tokens=300, served_model="gemini-2.5-pro",
        ),
    )

    details = load_order_details(board, wo.id)
    by_role = {row["role"]: row for row in details["logs"] if row["role"] in ("coder", "reviewer")}
    assert by_role["coder"]["model"] == "local-qwen4-35b-a3b"
    assert by_role["reviewer"]["model"] == "gemini-2.5-pro"
    assert "Est. Cost:" in by_role["coder"]["cost"]["tooltip"]
    assert "Est. Cost:" in by_role["reviewer"]["cost"]["tooltip"]

    enriched_wo = order_with_tokens(board, wo)
    assert "Est. Cost:" in enriched_wo["cost"]["tooltip"]
    assert enriched_wo["cost"]["cloud_usd"] > 0

    # Lead Dev JIT + Stamp turn logs also persist model
    jit_wo = WorkOrder(id="WO-W66-JIT", title="JIT", goal="Slice it", status="in_progress", pending_slice=True)
    (board / "in_progress").mkdir(parents=True, exist_ok=True)
    (board / "in_progress" / f"{jit_wo.id}.json").write_text(jit_wo.model_dump_json(indent=2), encoding="utf-8")
    fake_plan = LeadDevPlan(
        status="ready", served_model="claude-sonnet-4-20250514", tokens_used=1500, prompt_tokens=1100, completion_tokens=400,
        work_orders=[WorkOrder(id="S1", title="Init", goal="Go", target_files=["app.py"])],
    )
    with patch("factory.lead_dev.plan_spec", return_value=fake_plan):
        resolve_pending_slice(jit_wo, repo, board)
        stamped = scroll_stamp.stamp_to_cauldron("Stamped", "Build app", board_root=board, repo_root=repo, use_lead_dev=True)

    jit_logs = load_order_details(board, jit_wo.id)["logs"]
    assert any(r["role"] == "lead_dev" and r["model"] == "claude-sonnet-4-20250514" for r in jit_logs)
    stamp_logs = load_order_details(board, stamped["order_id"])["logs"]
    assert any(r["role"] == "lead_dev" and r["model"] == "claude-sonnet-4-20250514" for r in stamp_logs)

    # Scroll trace + lazy chat loader attach cost breakdown
    trace = build_turn_trace(
        model="local-qwen4-35b-a3b", skill=None,
        result={"latency_s": 12.0, "tps": 40.0, "prompt_tokens": 500, "completion_tokens": 200, "served_model": "gemini-2.5-flash"},
        hits_count=0, grounding_errors=[], read_paths=[], read_notes=[], pinned_memory=None,
    )
    assert "Est. Cost:" in trace["cost"]["tooltip"] and trace["cost"]["cloud_usd"] > 0
    legacy_chat = {"messages": [{"role": "assistant", "content": "hi", "trace": {"model": "local-qwen4-35b-a3b", "latency_s": 30.0, "prompt_tokens": 100, "completion_tokens": 50}}]}
    enrich_scroll_chat_costs(legacy_chat)
    assert "Est. Cost:" in legacy_chat["messages"][0]["trace"]["cost"]["tooltip"]


def test_reviewer_75s_timeout_and_failover(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert reviewer.DEFAULT_REVIEWER_TIMEOUT_S == 75
    monkeypatch.setenv("LITELLM_MASTER_KEY", "dummy-key")
    board = tmp_path / "board"
    save_worker_failover(board, "reviewer", {"fallbacks": ["cloud-fb1"], "local_fallback": None, "use_local_fallback": False})
    seen: list[tuple[str, int]] = []
    ok_body = json.dumps({
        "model": "gemini-2.5-flash",
        "choices": [{"message": {"content": json.dumps({"verdict": "APPROVE", "score": 91, "summary": "Fast failover.", "issues": [], "lesson_learned": []})}}],
    }).encode("utf-8")
    resp = MagicMock()
    resp.read.return_value = ok_body
    resp.__enter__.return_value = resp

    def fake_open(req: Any, timeout: int = 0) -> MagicMock:
        model = json.loads((req.data or b"{}").decode("utf-8"))["model"]
        seen.append((model, timeout))
        if model == "cloud-hung":
            raise TimeoutError("timed out")
        return resp

    wo = WorkOrder(id="WO-W66-TO", title="Fast Timeout", goal="Fail over at 75s")
    with patch("factory.reviewer.urllib.request.urlopen", side_effect=fake_open):
        res = reviewer.review_work_order(wo, "+x = 1", "ok", model="cloud-hung", board_root=board, record_lessons=False)
    assert res.verdict == "APPROVE" and res.served_model == "gemini-2.5-flash"
    assert seen == [("cloud-hung", 75), ("cloud-fb1", 75)]


def test_coder_http_400_and_context_window_error_surfaces_in_park_log(tmp_path: Path) -> None:
    repo, board = _init_repo(tmp_path / "repo"), tmp_path / "board"
    err_out = "APIConnectionError: litellm.ContextWindowExceededError: HTTP 400 exceeds the available context size (65536)"
    reason = classify_coder_provider_error(1, err_out)
    assert reason is not None and "ContextWindowExceededError" in reason and "connection error" not in reason.lower()

    wo = WorkOrder(id="WO-W66-400", title="Ctx Overflow", goal="Surface 400", target_files=["app.py"])
    lead_dev.save_drafts([wo], board / "drafts")
    queued = move_order(board, wo.id, "draft", "queue")
    with (
        patch("factory.runner_coder.sandbox_available", return_value=False),
        patch("factory.runner_coder.run_cmd", return_value=(1, err_out)),
    ):
        runner.run_work_order(queued, repo, board, dataset_path=tmp_path / "ds.jsonl", wake_body_box=False)

    logs = load_order_details(board, wo.id)["logs"]
    park_logs = [r for r in logs if r["role"] == "system" and r["action"] == "park"]
    assert len(park_logs) == 1
    assert "ContextWindowExceededError" in park_logs[0]["summary"]
    assert "HTTP 400" in park_logs[0]["summary"]
    assert "connection error" not in park_logs[0]["summary"].lower()


def test_lead_dev_and_coder_prompts_forbid_line_count_unit_tests() -> None:
    ld_prompt = lead_dev.build_lead_dev_prompt("Build app", "=== REPO FILE TREE ===\napp.py")
    ld_qf_prompt = lead_dev.build_lead_dev_prompt("Fix bug", "=== REPO FILE TREE ===\napp.py", is_quick_fix=True)
    coder_prompt = runner_coder.build_coder_prompt(WorkOrder(id="WO-1", title="T", goal="G", target_files=["app.py"]))
    for text in (lead_dev.SYSTEM_PROMPT, ld_prompt, ld_qf_prompt, coder_prompt):
        assert "Never generate unit tests that assert file line counts" in text
        assert "wc -l" in text and "<= 200" in text and "<= 300" in text and "lines.length <=" in text
