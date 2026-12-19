"""Unit tests for Wave 6.4a deterministic harness & gate fixes."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

from factory.board import move_order
from factory.coder_timeout import TIMEOUT_RC
from factory.gate_helpers import (
    extract_acceptance_test_paths,
    rewrite_node_test_cmd,
    strip_node_internal_frames,
)
from factory.lead_dev import LeadDevPlan, save_drafts
from factory.lead_dev_validate import validate_and_sanitize_plan
from factory.runner import run_work_order
from factory.runner_coder import run_cmd, run_coder_turn
from factory.runner_gates import default_gates, run_acceptance_tests
from factory.runner_telemetry import RunMetrics
from factory.schemas import ReviewResult, WorkOrder, WorkOrderSlice


def _init_git_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    for cmd in (["git", "init", "-b", "main"], ["git", "config", "user.email", "t@example.com"], ["git", "config", "user.name", "Test"], ["git", "add", "."], ["git", "commit", "-m", "init"]):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)
    return repo


def test_failing_command_only_gate_fail_output(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    huge_pass = "PASSED_NOISE " * 120

    def fake_run(cmd: list[str], _cwd: Path, timeout_s: int = 300) -> tuple[int, str]:
        del timeout_s
        return (1, "app.py:1:1: F401 unused import") if "ruff" in " ".join(cmd) else (0, huge_pass)

    with (
        patch("factory.runner_gates.sandbox_available", return_value=False),
        patch("factory.runner_gates.resolve_ty_binary", return_value=None),
        patch("factory.runner_gates.run_cmd", side_effect=fake_run),
    ):
        passed, r_fail, p_fail, log = default_gates(tmp_path, acceptance_tests=["echo ok"])

    assert (passed, r_fail, p_fail) == (False, True, False)
    assert "PASS: pytest -q" in log and "PASS: echo ok" in log and "PASSED_NOISE" not in log
    assert "=== RUFF (1) ===" in log and "F401 unused import" in log


def test_node_test_spec_reporter_and_internal_frame_stripping(tmp_path: Path) -> None:
    assert rewrite_node_test_cmd("node --test tests/math.test.js") == "node --test --test-reporter=spec tests/math.test.js"
    assert rewrite_node_test_cmd("node --test --test-reporter=tap tests/math.test.js") == "node --test --test-reporter=tap tests/math.test.js"
    raw_trace = "✖ adds\n  AssertionError: 1 !== 2\n    at TestContext (node:internal/test_runner/test:80:10)\n    at tests/math.test.js:4:5\n    at async node:internal/test_runner/test:100:5"
    cleaned = strip_node_internal_frames(raw_trace)
    assert "node:internal/" not in cleaned and "AssertionError: 1 !== 2" in cleaned and "tests/math.test.js:4:5" in cleaned

    seen_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], _cwd: Path, timeout_s: int = 300) -> tuple[int, str]:
        del timeout_s
        seen_cmds.append(cmd)
        return (0, "VERBOSE_PASS_LINES " * 80) if "pass.test.js" in cmd[-1] else (1, raw_trace)

    with patch("factory.runner_gates.run_cmd", side_effect=fake_run):
        ok, log = run_acceptance_tests(tmp_path, ["node --test tests/pass.test.js", "node --test tests/fail.test.js"], use_sandbox=False)
    assert ok is False
    assert seen_cmds[0][-1] == "node --test --test-reporter=spec tests/pass.test.js"
    assert seen_cmds[1][-1] == "node --test --test-reporter=spec tests/fail.test.js"
    assert "PASS: node --test tests/pass.test.js" in log and "VERBOSE_PASS_LINES" not in log
    assert "node:internal/" not in log and "tests/math.test.js:4:5" in log


def test_acceptance_test_to_target_files_auto_sync(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_existing.py").write_text("def test_ok(): pass\n", encoding="utf-8")
    assert extract_acceptance_test_paths([
        "pytest -q -k foo tests/test_new.py::test_bar",
        "node --test --test-reporter=spec tests/ui.test.mjs",
        "pytest tests/*.py",
    ]) == ["tests/test_new.py", "tests/ui.test.mjs"]

    wo = WorkOrder(
        id="WO-SYNC", title="Sync", goal="Add logic", target_files=["src/core.py"],
        acceptance_tests=["pytest tests/test_existing.py tests/test_new.py", "node --test tests/ui.test.mjs"],
    )
    plan, errs = validate_and_sanitize_plan(LeadDevPlan(status="ready", work_orders=[wo]), repo_root=tmp_path)
    assert errs == []
    targets = plan.work_orders[0].target_files
    assert "tests/test_new.py" in targets and "tests/ui.test.mjs" in targets and "tests/test_existing.py" not in targets


def test_untouched_target_test_file_bounces_before_reviewer(tmp_path: Path) -> None:
    repo, board = _init_git_repo(tmp_path / "repo"), tmp_path / "board"
    wo = WorkOrder(
        id="WO-TG-1", title="Test Gate", goal="Add app + test",
        slices=[WorkOrderSlice(id="S1", title="Core", goal="Write app and test", target_files=["src/app.js", "tests/app.test.js"], acceptance_tests=["test -f src/app.js"])],
    )
    save_drafts([wo], board / "drafts")
    queued = move_order(board, wo.id, "draft", "queue")
    turns, review_calls = 0, 0

    def fake_coder(_prompt: str, root: Path) -> tuple[int, str]:
        nonlocal turns
        turns += 1
        (root / "src").mkdir(exist_ok=True)
        (root / "src" / "app.js").write_text(f"export const v = {turns};\n", encoding="utf-8")
        if turns == 2:
            (root / "tests").mkdir(exist_ok=True)
            (root / "tests" / "app.test.js").write_text("// test\n", encoding="utf-8")
        return 0, "edited"

    def fake_review(_o: WorkOrder, _diff: str, _gates: str) -> ReviewResult:
        nonlocal review_calls
        review_calls += 1
        return ReviewResult(verdict="APPROVE", score=95, summary="Good")

    with (
        patch("factory.runner_gates.sandbox_available", return_value=False),
        patch("factory.runner_gates.run_preview_gate", return_value=None),
    ):
        tel = run_work_order(queued, repo, board, dataset_path=tmp_path / "ds.jsonl", wake_body_box=False, coder_fn=fake_coder, review_fn=fake_review)

    assert turns == 2 and review_calls == 1 and tel.pytest_retries == 1


def test_ty_check_optional_gate_runs_and_degrades_gracefully(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    (repo / "mod.py").write_text("x: int = 'bad'\n", encoding="utf-8")
    seen_ty: list[list[str]] = []

    def fake_run(cmd: list[str], _cwd: Path, timeout_s: int = 300) -> tuple[int, str]:
        del timeout_s
        if cmd[0].endswith("/ty"):
            seen_ty.append(cmd)
            return 1, "mod.py:1: error[invalid-assignment]"
        return 0, "ok"

    with (
        patch("factory.runner_gates.sandbox_available", return_value=False),
        patch("factory.runner_gates.resolve_ty_binary", return_value="/fake/bin/ty"),
        patch("factory.runner_gates.run_cmd", side_effect=fake_run),
    ):
        passed, r_fail, p_fail, log = default_gates(repo)
    assert (passed, r_fail, p_fail) == (False, True, False) and seen_ty == [["/fake/bin/ty", "check", "mod.py"]]
    assert "PASS: ruff check ." in log and "PASS: pytest -q" in log and "=== TY CHECK (1) ===" in log

    with (
        patch("factory.runner_gates.sandbox_available", return_value=False),
        patch("factory.runner_gates.resolve_ty_binary", return_value=None),
        patch("factory.runner_gates.run_cmd", return_value=(0, "ok")),
    ):
        assert default_gates(repo)[:3] == (True, False, False)


def test_thrash_abort_and_tail_first_timeout_log(tmp_path: Path) -> None:
    thrash_script = "import time\nfor i in range(4):\n    print(f'code: ERR_TEST_FAILURE attempt {i}', flush=True)\ntime.sleep(20)\n"
    real_popen, killed = subprocess.Popen, []
    docker_cmd = ["docker", "run", "--rm", "--name", "cauldron-run-abcd1234", "sandbox", "opencode"]
    t0 = time.monotonic()
    with (
        patch("factory.runner_coder.subprocess.Popen", side_effect=lambda _c, **kw: real_popen([sys.executable, "-u", "-c", thrash_script], **kw)),
        patch("factory.runner_coder.kill_sandbox_container", side_effect=killed.append),
    ):
        rc, out = run_cmd(docker_cmd, tmp_path, timeout_s=20, stall_s=10)
    assert rc == TIMEOUT_RC and (time.monotonic() - t0) < 5.0
    assert killed == ["cauldron-run-abcd1234"] and "thrash" in out.lower()

    board = tmp_path / "board"
    wo = WorkOrder(id="WO-TAIL", title="Tail", goal="Check tail log", status="in_progress")
    (board / "in_progress").mkdir(parents=True)
    (board / "in_progress" / "WO-TAIL.json").write_text(wo.model_dump_json(), encoding="utf-8")
    long_timeout = "Command timed out after 900s (killed container c1)\n" + ("HEAD_NOISE " * 100) + "\nTAIL_STUCK_MARKER"
    run_coder_turn(wo, wo, RunMetrics(), repo_root=tmp_path, board_root=board, slice_idx=None, coder_fn=lambda _p, _r: (TIMEOUT_RC, long_timeout))
    entries = [json.loads(ln) for ln in (board / "meta" / "WO-TAIL_log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert "TAIL_STUCK_MARKER" in entries[-1]["summary"] and "Command timed out after 900s" in entries[-1]["summary"]
