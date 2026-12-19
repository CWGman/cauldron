"""Unit tests for Wave 11: per-run test thrash tracking, auto-queued recovery, and pre-gate ruff --fix."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from factory.board import list_orders, move_order, stage_dir
from factory.coder_timeout import TIMEOUT_RC
from factory.lead_dev import save_drafts
from factory.queue_lock import save_auto_checkpoint
from factory.recovery import apply_recovery_to_order
from factory.runner import run_work_order
from factory.runner_coder import run_cmd
from factory.runner_gates import default_gates
from factory.schemas import WorkOrder, WorkOrderSlice
from factory.thrash_tracker import TestRunThrashTracker


def _init_git_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "app.py").write_text("import os\n\n\ndef ok() -> str:\n    return os.getcwd()\n", encoding="utf-8")
    for cmd in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.email", "test@example.com"],
        ["git", "config", "user.name", "Test"],
        ["git", "add", "."],
        ["git", "commit", "-m", "init"],
    ):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)
    return repo


def _stream_lines(tmp_path: Path, lines: list[str], *, sleep_after: bool = False) -> tuple[int, str]:
    body = [f"print({ln!r}, flush=True)" for ln in lines]
    if sleep_after:
        body.insert(0, "import time")
        body.append("time.sleep(20)")
    script = "\n".join(body)
    real_popen = subprocess.Popen
    docker_cmd = ["docker", "run", "--rm", "--name", "cauldron-run-w11", "sandbox", "opencode"]
    with (
        patch("factory.runner_coder.subprocess.Popen", side_effect=lambda _c, **kw: real_popen([sys.executable, "-u", "-c", script], **kw)),
        patch("factory.runner_coder.kill_sandbox_container"),
    ):
        return run_cmd(docker_cmd, tmp_path, timeout_s=10, stall_s=5)


def test_single_pytest_run_with_12_failures_does_not_abort(tmp_path: Path) -> None:
    lines = [f"FAILED tests/test_mod.py::test_case_{i} - AssertionError: case {i} != {i + 1}" for i in range(12)]
    lines.append("=== 12 failed, 3 passed in 0.42s ===")
    tracker = TestRunThrashTracker()
    for ln in lines:
        tracker.observe_line(ln)
    assert tracker.non_shrinking_runs == 1 and tracker.best_fail_count == 12

    rc, out = _stream_lines(tmp_path, lines)
    assert rc == 0 and "Early abort" not in out


def test_four_non_shrinking_pytest_runs_trigger_thrash_abort(tmp_path: Path) -> None:
    lines = [
        "FAILED tests/t.py::test_a - AssertionError: 1",
        "=== 5 failed, 2 passed in 0.15s ===",
        "FAILED tests/t.py::test_a - AssertionError: 2",
        "=== 5 failed, 2 passed in 0.16s ===",
        "FAILED tests/t.py::test_b - AssertionError: 3",
        "=== 6 failed, 1 passed in 0.18s ===",
        "FAILED tests/t.py::test_a - AssertionError: 4",
        "=== 5 failed, 2 passed in 0.14s ===",
    ]
    rc, out = _stream_lines(tmp_path, lines, sleep_after=True)
    assert rc == TIMEOUT_RC and "in-session test failure thrash" in out.lower()


def test_shrinking_failures_and_node_test_summaries_avoid_premature_abort(tmp_path: Path) -> None:
    lines = [
        "=== 10 failed, 1 passed in 0.20s ===",
        "=== 7 failed, 4 passed in 0.21s ===",
        "=== 4 failed, 7 passed in 0.22s ===",
        "=== 2 failed, 9 passed in 0.23s ===",
        "=== 1 failed, 10 passed in 0.24s ===",
        "=== 11 passed in 0.25s ===",
        "✖ first test (1.2ms)",
        "  code: 'ERR_TEST_FAILURE'",
        "✖ second test (1.0ms)",
        "  code: 'ERR_TEST_FAILURE'",
        "ℹ fail 2",
    ]
    tracker = TestRunThrashTracker()
    for ln in lines:
        tracker.observe_line(ln)
    assert tracker.non_shrinking_runs == 1 and tracker.best_fail_count == 2

    rc, out = _stream_lines(tmp_path, lines)
    assert rc == 0 and "Early abort" not in out


def test_auto_recovery_queues_when_autosave_on_and_drafts_when_off(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    fake_llm = lambda _p, _m: '{"slices": [{"title": "Repair App", "goal": "Fix app", "target_files": ["app.py"], "acceptance_tests": ["pytest"]}]}'

    # Auto-Save ON -> auto-queued directly to queue/
    board_on = tmp_path / "board_on"
    save_auto_checkpoint(board_on, True)
    wo_on = WorkOrder(id="WO-W11-ON", title="AutoQ", goal="G", slices=[WorkOrderSlice(id="S1", title="Core", goal="G", status="pending")])
    save_drafts([wo_on], board_on / "drafts")
    queued_on = move_order(board_on, wo_on.id, "draft", "queue")
    with patch("factory.recovery._call_llm", side_effect=fake_llm):
        run_work_order(
            queued_on, repo, board_on, dataset_path=tmp_path / "ds_on.jsonl", max_loops=1, wake_body_box=False,
            coder_fn=lambda _p, _r: (0, "tried"), gate_fn=lambda _r: (False, True, False, "ruff failed"),
        )
    q_orders = list_orders(board_on, "queue")
    assert len(q_orders) == 1 and q_orders[0].recovery_attempts == 1 and not q_orders[0].parked_on_error
    logs = [json.loads(ln)["summary"] for ln in (board_on / "meta" / f"{wo_on.id}_log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any("Recovery Architect inserted 1 repair slice(s) and auto-queued WO." in s for s in logs)

    # Hard cap: second failure with recovery_attempts == 1 must NOT loop or re-queue
    with patch("factory.recovery._call_llm", side_effect=fake_llm):
        run_work_order(
            q_orders[0], repo, board_on, dataset_path=tmp_path / "ds_on.jsonl", max_loops=1, wake_body_box=False,
            coder_fn=lambda _p, _r: (0, "tried again"), gate_fn=lambda _r: (False, True, False, "still failing"),
        )
    assert len(list_orders(board_on, "queue")) == 0 and len(list_orders(board_on, "failed")) == 1

    # Auto-Save OFF -> moved to draft/
    board_off = tmp_path / "board_off"
    save_auto_checkpoint(board_off, False)
    wo_off = WorkOrder(id="WO-W11-OFF", title="DraftQ", goal="G", slices=[WorkOrderSlice(id="S1", title="Core", goal="G", status="pending")])
    save_drafts([wo_off], board_off / "drafts")
    queued_off = move_order(board_off, wo_off.id, "draft", "queue")
    with patch("factory.recovery._call_llm", side_effect=fake_llm):
        run_work_order(
            queued_off, repo, board_off, dataset_path=tmp_path / "ds_off.jsonl", max_loops=1, wake_body_box=False,
            coder_fn=lambda _p, _r: (0, "tried"), gate_fn=lambda _r: (False, True, False, "ruff failed"),
        )
    d_orders = list_orders(board_off, "draft")
    assert len(d_orders) == 1 and d_orders[0].parked_on_error is True

    # Manual Auto-Fix (default auto_queue=False) stays in draft even when Auto-Save is ON
    board_man = tmp_path / "board_man"
    save_auto_checkpoint(board_man, True)
    wo_man = WorkOrder(id="WO-W11-MAN", title="Man", goal="G", status="failed", slices=[WorkOrderSlice(id="S1", title="Core", goal="G", status="failed")])
    (stage_dir(board_man, "failed")).mkdir(parents=True, exist_ok=True)
    (stage_dir(board_man, "failed") / f"{wo_man.id}.json").write_text(wo_man.model_dump_json(indent=2), encoding="utf-8")
    res = apply_recovery_to_order(board_man, wo_man.id, repo, "failed", llm_fn=fake_llm)
    assert res["stage"] == "draft" and len(list_orders(board_man, "draft")) == 1


def test_pre_gate_ruff_fix_resolves_import_sorting(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    (repo / "pyproject.toml").write_text('[tool.ruff.lint]\nselect = ["E", "F", "I"]\n', encoding="utf-8")
    # Unsorted imports (I001): sys before os
    (repo / "app.py").write_text("import sys\nimport os\n\n\ndef info() -> str:\n    return f'{os.name}:{sys.platform}'\n", encoding="utf-8")

    with (
        patch("factory.runner_gates.sandbox_available", return_value=False),
        patch("factory.runner_gates.resolve_ty_binary", return_value=None),
    ):
        passed, r_fail, p_fail, log = default_gates(repo)

    assert passed is True and r_fail is False and p_fail is False, log
    fixed = (repo / "app.py").read_text(encoding="utf-8")
    assert fixed.splitlines()[:2] == ["import os", "import sys"]
