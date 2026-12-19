"""Unit tests for Wave 7: failure digest, thrash guard, target-test gate, and model efficiency."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from factory.archives_analytics import build_model_efficiency_report
from factory.archives_api import build_archives_payload
from factory.board import save_telemetry
from factory.failure_digest import (
    count_unique_thrash_hit,
    extract_failure_digest,
    format_failure_digest,
)
from factory.gate_helpers import check_target_test_files_touched
from factory.recovery import draft_recovery_slices
from factory.runner_coder import run_cmd
from factory.runner_gates import build_gate_feedback, default_gates
from factory.schemas import (
    LeadDevStats,
    OrderTelemetry,
    ReviewerStats,
    WorkOrder,
    WorkOrderSlice,
)
from factory.web_search import SearchTelemetry


def _init_git_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    for cmd in (
        ["git", "init", "-b", "main"], ["git", "config", "user.email", "t@local.test"],
        ["git", "config", "user.name", "Test"], ["git", "add", "."], ["git", "commit", "-m", "init"],
    ):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)
    return repo


def test_failure_digest_pytest_and_node_and_timeout(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    pytest_out = (
        "=== FAILURES ===\n"
        "____ test_add_basic ____\n"
        "src/calc.py:2: in add\n"
        "E   AssertionError: assert 1 == 5\n"
        "____ test_add_cascade ____\n"
        "src/calc.py:2: in add\n"
        "E   AssertionError: assert 1 == 5\n"
        "=== short test summary info ===\n"
        "FAILED tests/test_calc.py::test_add_basic - AssertionError: assert 1 == 5\n"
        "FAILED tests/test_calc.py::test_add_cascade - AssertionError: assert 1 == 5\n"
    )
    digest = extract_failure_digest(pytest_out, repo_root=tmp_path)
    assert digest.runner == "pytest" and "test_add_basic" in digest.first_signature
    assert digest.file_path == "src/calc.py" and digest.line_no == 2 and digest.symbol == "add"
    assert "return a - b" in digest.snippet and digest.downstream_count == 1
    formatted = format_failure_digest(pytest_out, repo_root=tmp_path)
    assert "=== ROOT CAUSE (PYTEST FIRST FAILURE) ===" in formatted and "Target Snippet (src/calc.py:2)" in formatted
    assert "Downstream / Cascading Failures (1 additional" in formatted

    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "api.test.js").write_text("import assert from 'node:assert';\nassert.equal(1, 2);\n", encoding="utf-8")
    node_out = (
        "✖ creates item (4.1ms)\n"
        "  AssertionError [ERR_ASSERTION]: 1 == 2\n"
        "    at TestContext (node:internal/test_runner/test:80:10)\n"
        "    at runApi (tests/api.test.js:2:1)\n"
        "✖ deletes item (1.2ms)\n"
        "  AssertionError [ERR_ASSERTION]: 1 == 2\n"
    )
    nd = extract_failure_digest(node_out, repo_root=tmp_path)
    assert nd.runner == "node" and "creates item" in nd.first_signature
    assert "node:internal/" not in nd.root_block and nd.downstream_count == 1
    assert nd.file_path == "tests/api.test.js" and nd.line_no == 2 and "assert.equal(1, 2)" in nd.snippet

    to_out = "Command timed out after 60s\n" + ("noise\n" * 40) + "FINAL_TAIL_LINE"
    td = extract_failure_digest(to_out)
    assert td.runner == "timeout" and "FINAL_TAIL_LINE" in td.root_block


def test_shared_root_thrash_guard_and_recovery_digest(tmp_path: Path) -> None:
    seen: set[str] = set()
    flags: dict[str, bool | str] = {}
    lines = [
        "FAILED tests/t.py::test_1 - AssertionError: bad status 500",
        "FAILED tests/t.py::test_2 - AssertionError: bad status 500",
        "FAILED tests/t.py::test_3 - AssertionError: bad status 500",
        "FAILED tests/t.py::test_4 - AssertionError: bad status 500",
        "=== 4 failed in 0.20s ===",
    ]
    assert sum(count_unique_thrash_hit(ln, seen, flags) for ln in lines) == 1

    # End-to-end streaming subprocess does not prematurely abort on 4 shared-root failures
    script = "\n".join(f"print({ln!r}, flush=True)" for ln in lines)
    real_popen = subprocess.Popen
    docker_cmd = ["docker", "run", "--rm", "--name", "cauldron-run-w7", "sandbox", "opencode"]
    with (
        patch("factory.runner_coder.subprocess.Popen", side_effect=lambda _c, **kw: real_popen([sys.executable, "-u", "-c", script], **kw)),
        patch("factory.runner_coder.kill_sandbox_container"),
    ):
        rc, out = run_cmd(docker_cmd, tmp_path, timeout_s=10, stall_s=5)
    assert rc == 0 and "Early abort" not in out

    # Recovery Architect receives isolated root-cause digest + target snippet
    (tmp_path / "app.py").write_text("def query():\n    return 0\n", encoding="utf-8")
    wo = WorkOrder(id="WO-REC7", title="Fix Query", goal="Fix query", slices=[WorkOrderSlice(id="S1", title="Query", goal="G", target_files=["app.py"], status="failed")])
    captured: list[str] = []
    fail_log = "____ test_query ____\napp.py:2: in query\nE   AssertionError: 0 != 1\nFAILED tests/test_app.py::test_query - AssertionError: 0 != 1"
    draft_recovery_slices(wo, wo.slices[0], fail_log, tmp_path, llm_fn=lambda p, _m: (captured.append(p), '{"slices":[]}')[1])
    assert captured and "ISOLATED ROOT CAUSE & TARGET SNIPPET:" in captured[0] and "return 0" in captured[0]
    fb = build_gate_feedback(fail_log, SearchTelemetry(), enable_error_search=False, repo_root=tmp_path)
    assert "=== ROOT CAUSE (PYTEST FIRST FAILURE) ===" in fb and "return 0" in fb


def test_target_test_file_gate_allows_existing_passing_test_file(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    (repo / "src").mkdir()
    (repo / "tests").mkdir()
    (repo / "src" / "app.py").write_text("def val():\n    return 1\n", encoding="utf-8")
    (repo / "tests" / "test_app.py").write_text("from src.app import val\ndef test_val():\n    assert val() == 2\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=repo, check=True, capture_output=True)
    base_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

    # Slice only updates implementation; existing test file now passes
    (repo / "src" / "app.py").write_text("def val():\n    return 2\n", encoding="utf-8")
    ok_pass, _, sec_pass = check_target_test_files_touched(repo, ["src/app.py", "tests/test_app.py"], base_sha, tests_passed=True)
    assert ok_pass is True and sec_pass == ""

    # Missing test file is still rejected even if tests_passed=True
    ok_miss, _, sec_miss = check_target_test_files_touched(repo, ["src/app.py", "tests/test_missing.py"], base_sha, tests_passed=True)
    assert ok_miss is False and "test_missing.py" in sec_miss

    # default_gates passes when existing test file passes pytest without being modified
    with (
        patch("factory.runner_gates.sandbox_available", return_value=False),
        patch("factory.runner_gates.resolve_ty_binary", return_value=None),
        patch("factory.runner_gates.run_cmd", return_value=(0, "1 passed")),
    ):
        passed, r_fail, p_fail, _ = default_gates(repo, target_files=["src/app.py", "tests/test_app.py"], since_ref=base_sha)
    assert (passed, r_fail, p_fail) == (True, False, False)


def test_archives_model_efficiency_math_across_roles(tmp_path: Path) -> None:
    orders = [
        {
            "order_id": "WO-1", "status": "saved", "model": "local-qwen-27b", "lead_dev_model": "local-lead-32b",
            "reviewer_model": "gemini-2.5-pro", "tokens": 2000, "duration_s": 1800.0, "avg_watts": 360.0,
            "role_tokens": {"coder": 2000, "lead_dev": 500, "reviewer": 1000},
            "slice_count": 2, "slices": [{"status": "complete"}, {"status": "complete"}],
            "review_loops": 2, "reviewer_latency_s": 1.5, "verdict": "APPROVE",
        },
        {
            "order_id": "WO-2", "status": "saved", "model": "local-qwen-27b", "lead_dev_model": "groq/llama-3.3-70b",
            "reviewer_model": "openrouter/free", "tokens": 1000, "duration_s": 3600.0,
            "role_tokens": {"coder": 1000, "lead_dev": 250, "reviewer": 400},
            "slice_count": 1, "slices": [{"status": "complete"}],
            "review_loops": 1, "reviewer_latency_s": 1.0, "verdict": "APPROVE",
        },
    ]
    report = build_model_efficiency_report(orders, rate_per_kwh=0.20)
    by_mr = {(r["model"], r["role"]): r for r in report["by_model_role"]}

    # Local coder: WO-1 (360W*0.5h=0.18 kWh) + WO-2 (280W fallback*1h=0.28 kWh) = 0.46 kWh -> $0.092 @ $0.20/kWh
    qwen = by_mr[("local-qwen-27b", "coder")]
    assert qwen["resolutions"] == 3 and qwen["total_tokens"] == 3000 and qwen["avg_tokens_per_run"] == 1500
    assert qwen["total_kwh"] == pytest.approx(0.46, abs=1e-6)
    assert qwen["est_total_cost"] == pytest.approx(0.092, abs=1e-6)
    assert qwen["cost_per_1k_tokens"] == pytest.approx((0.092 / 3000) * 1000, abs=1e-6)
    assert qwen["resolutions_per_1k_tokens"] == pytest.approx(1.0, abs=1e-4)
    assert qwen["tokens_per_resolution"] == pytest.approx(1000.0, abs=1e-1)

    # Cloud paid reviewer: 0W, 0 kWh, paid cloud cost > 0, 2 resolutions / 1000 tok = 2.0 res/1k tok
    gem = by_mr[("gemini-2.5-pro", "reviewer")]
    assert gem["avg_watts"] == 0.0 and gem["total_kwh"] == 0.0 and gem["cloud_cost_usd"] > 0.0
    assert gem["resolutions_per_1k_tokens"] == pytest.approx(2.0, abs=1e-4)

    # Free-tier cloud models: $0.00 cost, 0W
    assert by_mr[("groq/llama-3.3-70b", "lead_dev")]["est_total_cost"] == 0.0
    assert by_mr[("openrouter/free", "reviewer")]["est_total_cost"] == 0.0

    # Verify build_archives_payload exposes model_efficiency
    (tmp_path / "saved").mkdir(parents=True)
    wo = WorkOrder(id="WO-EFF", title="Eff", project="p", goal="G", status="saved", active_seconds=3600.0, slices=[WorkOrderSlice(id="S1", title="S1", goal="G", status="complete", tokens=1000)])
    (tmp_path / "saved" / "WO-EFF.json").write_text(wo.model_dump_json(), encoding="utf-8")
    save_telemetry(tmp_path, OrderTelemetry(order_id="WO-EFF", model="local-qwen-27b", prompt_tokens=600, completion_tokens=400, duration_s=3600.0, lead_dev=LeadDevStats(model="local-lead"), reviewer=ReviewerStats(model="openrouter/free", verdict="APPROVE", score=95, latency_s=1.0)))
    payload = build_archives_payload(tmp_path)
    assert "model_efficiency" in payload and len(payload["model_efficiency"]["by_model_role"]) >= 1
