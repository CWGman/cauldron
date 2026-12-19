"""Unit tests for Wave 8: local standby retries, Node 22 sandbox, Archives reviewer logs, spec fallback, ty gate."""

from __future__ import annotations

import io
import json
import subprocess
import urllib.error
from pathlib import Path
from unittest.mock import patch

import pytest

from factory.archives_analytics import build_model_efficiency_report
from factory.archives_api import build_archives_payload
from factory.board import save_telemetry
from factory.failover import run_with_failover
from factory.pause_ctrl import SystemPausedError, set_paused
from factory.runner_coder import default_coder
from factory.runner_gates import default_gates
from factory.schemas import (
    LeadDevStats,
    OrderTelemetry,
    ReviewerStats,
    WorkOrder,
    WorkOrderSlice,
)
from factory.scroll_stamp import _prepare_lead_spec
from factory.telemetry import append_turn_log
from factory.worker_standby import is_transient_local_error, sleep_with_pause_check


def _init_git_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    for cmd in (
        ["git", "init", "-b", "main"], ["git", "config", "user.email", "t@local.test"],
        ["git", "config", "user.name", "Test"], ["git", "add", "."], ["git", "commit", "-m", "init"],
    ):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)
    return repo


def test_worker_standby_503_retries_and_succeeds_without_parking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    board = tmp_path / "board"
    monkeypatch.setenv("CAULDRON_STANDBY_WAIT_S", "60")
    monkeypatch.setenv("CAULDRON_STANDBY_MAX_RETRIES", "5")
    slept: list[float] = []
    calls = {"n": 0}

    def fake_call(model: str) -> str:
        calls["n"] += 1
        if calls["n"] <= 2:
            raise urllib.error.HTTPError("http://127.0.0.1:4000/v1", 503, "Service Unavailable", {}, io.BytesIO(b"loading"))
        return f"ok:{model}"

    with patch("factory.worker_standby.time.sleep", side_effect=lambda s: slept.append(s)):
        res, used = run_with_failover("Reviewer", ["local-qwen4-35b-a3b"], fake_call, board_root=board, order_id="WO-SB-1")

    assert res == "ok:local-qwen4-35b-a3b" and used == "local-qwen4-35b-a3b"
    assert calls["n"] == 3 and sum(slept) == pytest.approx(120.0) and all(s <= 1.0 for s in slept)
    logs = [json.loads(ln) for ln in (board / "meta" / "WO-SB-1_log.jsonl").read_text(encoding="utf-8").splitlines()]
    standby = [e for e in logs if e["role"] == "system" and e["action"] == "standby"]
    assert len(standby) == 2
    assert "Waiting 60s for local model local-qwen4-35b-a3b (attempt 1/5)" in standby[0]["summary"]
    assert "Waiting 60s for local model local-qwen4-35b-a3b (attempt 2/5)" in standby[1]["summary"]


def test_worker_standby_coder_503_recovers_after_wait(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, board = _init_git_repo(tmp_path / "repo"), tmp_path / "board"
    monkeypatch.setenv("CAULDRON_STANDBY_WAIT_S", "5")
    monkeypatch.setenv("CAULDRON_STANDBY_MAX_RETRIES", "3")
    attempts = {"n": 0}

    def fake_cmd(_cmd: list[str], _cwd: Path, timeout_s: int = 300) -> tuple[int, str]:
        del timeout_s
        attempts["n"] += 1
        return (1, "HTTP 503 Service Unavailable: slot unavailable") if attempts["n"] == 1 else (0, "patched")

    with (
        patch("factory.runner_coder.sandbox_available", return_value=False),
        patch("factory.runner_coder.run_cmd", side_effect=fake_cmd),
        patch("factory.worker_standby.time.sleep", return_value=None),
    ):
        rc, out = default_coder("Fix bug", repo, model="local-qwen36-moe-abliterated", board_root=board, order_id="WO-SB-CODER")

    assert rc == 0 and out == "patched" and attempts["n"] == 2
    logs = [json.loads(ln) for ln in (board / "meta" / "WO-SB-CODER_log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(e["action"] == "standby" and "local-qwen36-moe-abliterated (attempt 1/3)" in e["summary"] for e in logs)


def test_worker_standby_instant_abort_when_paused(tmp_path: Path) -> None:
    board = tmp_path / "board"
    ticks: list[float] = []

    def fake_sleep(step: float) -> None:
        ticks.append(step)
        if len(ticks) == 2:
            set_paused(board, True)

    with pytest.raises(SystemPausedError):
        sleep_with_pause_check(60.0, board_root=board, sleep_fn=fake_sleep, poll_interval_s=0.5)
    assert len(ticks) == 2 and sum(ticks) == pytest.approx(1.0)
    assert is_transient_local_error("slot unavailable", model="local-qwen4-35b-a3b") is True
    assert is_transient_local_error("slot unavailable", model="cloud-reviewer") is False


def test_archives_aggregates_reviewer_turn_logs_and_total_tokens(tmp_path: Path) -> None:
    board = tmp_path / "board"
    (board / "saved").mkdir(parents=True)
    wo = WorkOrder(
        id="WO-REVLOG", title="Reviewer Logs", project="demo", goal="G", status="saved",
        active_seconds=600.0, slices=[WorkOrderSlice(id="S1", title="S1", goal="G", status="complete", tokens=1200)],
    )
    (board / "saved" / "WO-REVLOG.json").write_text(wo.model_dump_json(), encoding="utf-8")
    save_telemetry(
        board,
        OrderTelemetry(
            order_id="WO-REVLOG", model="local-qwen-27b", prompt_tokens=800, completion_tokens=400,
            duration_s=600.0, lead_dev=LeadDevStats(model="local-lead"),
            reviewer=ReviewerStats(model="gemini-2.5-pro", verdict="APPROVE", score=94, latency_s=2.0),
        ),
    )
    # Turn 1: REJECT on cloud reviewer; Turn 2: APPROVE on local fallback reviewer
    append_turn_log(board, "WO-REVLOG", "reviewer", "reject", "Fix edge case", metrics={"duration_s": 2.5, "served_model": "gemini-2.5-pro"}, tokens=500, model="gemini-2.5-pro")
    append_turn_log(board, "WO-REVLOG", "reviewer", "approve", "Looks good", metrics={"duration_s": 180.0, "served_model": "local-qwen4-35b-a3b"}, tokens=700, model="local-qwen4-35b-a3b")

    payload = build_archives_payload(board)
    eff = payload["model_efficiency"]
    by_mr = {(r["model"], r["role"]): r for r in eff["by_model_role"]}
    assert ("gemini-2.5-pro", "reviewer") in by_mr and ("local-qwen4-35b-a3b", "reviewer") in by_mr
    assert by_mr[("gemini-2.5-pro", "reviewer")]["total_tokens"] == 500
    assert by_mr[("gemini-2.5-pro", "reviewer")]["est_total_cost"] > 0.0
    local_rev = by_mr[("local-qwen4-35b-a3b", "reviewer")]
    assert local_rev["total_tokens"] == 700 and local_rev["runs"] == 1
    assert local_rev["est_power_cost"] > 0.0 and local_rev["est_total_cost"] == pytest.approx(local_rev["est_power_cost"])

    # Direct call with board_root also reads *_log.jsonl when reviewer_turns omitted
    direct = build_model_efficiency_report([{"order_id": "WO-REVLOG", "model": "local-qwen-27b", "tokens": 1200}], board_root=board)
    direct_keys = {(r["model"], r["role"]) for r in direct["by_model_role"]}
    assert ("gemini-2.5-pro", "reviewer") in direct_keys and ("local-qwen4-35b-a3b", "reviewer") in direct_keys


def test_context_only_spec_diff_falls_back_to_full_spec(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "proj")
    spec_v1 = (
        "# App Spec\n\n## 1. Context & Repo State\n- Branch: main\n- Commit: aaa111\n\n"
        "## 2. Requirements\n- Build feature X\n"
    )
    spec_v2 = (
        "\n\n# App Spec\n\n## 1. Context & Repo State\n- Branch: main\n- Commit: bbb222\n\n"
        "## 2. Requirements\n- Build feature X\n"
    )
    first_spec, first_mode = _prepare_lead_spec("demo", repo, spec_v1)
    assert first_mode == "fresh" and "## 2. Requirements" in first_spec
    second_spec, second_mode = _prepare_lead_spec("demo", repo, spec_v2)
    assert second_mode == "fresh" and second_spec == spec_v2.strip() and "## 2. Requirements" in second_spec
    same_spec, same_mode = _prepare_lead_spec("demo", repo, spec_v2)
    assert same_mode == "fresh" and same_spec == spec_v2.strip()


def test_optional_ty_gate_runs_when_installed_and_skips_when_missing(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "ty-repo")
    (repo / "app.py").write_text("x: int = 1\n", encoding="utf-8")
    seen_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], _cwd: Path, timeout_s: int = 60) -> tuple[int, str]:
        del timeout_s
        seen_cmds.append(cmd)
        return (1, "error[invalid-assignment]") if cmd[0].endswith("ty") else (0, "ok")

    with (
        patch("factory.runner_gates.sandbox_available", return_value=False),
        patch("factory.runner_gates.resolve_ty_binary", return_value="/usr/local/bin/ty"),
        patch("factory.runner_gates.run_cmd", side_effect=fake_run),
    ):
        passed, r_fail, p_fail, out = default_gates(repo)
    assert (passed, r_fail, p_fail) == (False, True, False) and "TY CHECK" in out
    assert any(c[:2] == ["/usr/local/bin/ty", "check"] and "app.py" in c for c in seen_cmds)

    seen_cmds.clear()
    with (
        patch("factory.runner_gates.sandbox_available", return_value=False),
        patch("factory.runner_gates.resolve_ty_binary", return_value=None),
        patch("factory.runner_gates.run_cmd", side_effect=fake_run),
    ):
        passed2, r_fail2, p_fail2, _ = default_gates(repo)
    assert (passed2, r_fail2, p_fail2) == (True, False, False) and not any("ty" in c[0] for c in seen_cmds)


def test_sandbox_dockerfile_uses_node22() -> None:
    text = (Path(__file__).resolve().parents[1] / "sandbox" / "Dockerfile").read_text(encoding="utf-8")
    assert "setup_22.x" in text and "nodejs" in text and "ruff pytest" in text
