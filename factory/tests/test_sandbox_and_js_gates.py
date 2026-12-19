"""Unit tests for sandbox timeout container cleanup, JS acceptance gates, and no-Playwright rules."""

import re
import subprocess
from pathlib import Path
from unittest.mock import patch

from factory.board import move_order
from factory.lead_dev import build_lead_dev_prompt, save_drafts
from factory.profiles import PROFILES
from factory.runner import run_work_order
from factory.runner_coder import default_coder
from factory.runner_gates import default_gates, run_acceptance_tests
from factory.sandbox import build_sandbox_cmd
from factory.schemas import ReviewResult, WorkOrder, WorkOrderSlice


def test_build_sandbox_cmd_adds_unique_cauldron_run_name(tmp_path: Path) -> None:
    cmd1 = build_sandbox_cmd(["echo", "hi"], tmp_path)
    cmd2 = build_sandbox_cmd(["echo", "hi"], tmp_path)
    name1 = cmd1[cmd1.index("--name") + 1]
    name2 = cmd2[cmd2.index("--name") + 1]
    assert re.fullmatch(r"cauldron-run-[0-9a-f]{8}", name1)
    assert re.fullmatch(r"cauldron-run-[0-9a-f]{8}", name2)
    assert name1 != name2


def test_default_coder_timeout_kills_named_container(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def fake_popen(cmd: list[str], **_kwargs: object) -> object:
        calls.append(cmd)
        raise subprocess.TimeoutExpired(cmd, timeout=600, output="partial coder log")

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 1, "", "No such container")

    with (
        patch("factory.runner_coder.sandbox_available", return_value=True),
        patch("factory.runner_coder.subprocess.Popen", side_effect=fake_popen),
        patch("factory.runner_coder.subprocess.run", side_effect=fake_run),
    ):
        rc, out = default_coder("Build app", tmp_path, model="local-coder")

    assert rc == 124
    assert len(calls) == 2
    run_call, kill_call = calls
    assert "--name" in run_call
    container_name = run_call[run_call.index("--name") + 1]
    assert re.fullmatch(r"cauldron-run-[0-9a-f]{8}", container_name)
    assert kill_call == ["docker", "kill", container_name]
    assert "timed out" in out.lower()
    assert container_name in out
    assert "partial coder log" in out


def test_default_coder_kills_container_when_run_cmd_raises_timeout(tmp_path: Path) -> None:
    kill_calls: list[list[str]] = []

    def fake_kill(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        kill_calls.append(cmd)
        raise OSError("docker daemon unavailable")

    with (
        patch("factory.runner_coder.sandbox_available", return_value=True),
        patch("factory.runner_coder.run_cmd", side_effect=subprocess.TimeoutExpired(["docker"], 600)),
        patch("factory.runner_coder.subprocess.run", side_effect=fake_kill),
    ):
        rc, out = default_coder("Build app", tmp_path, model="local-coder")

    assert rc == 124
    assert len(kill_calls) == 1
    assert kill_calls[0][:2] == ["docker", "kill"]
    assert re.fullmatch(r"cauldron-run-[0-9a-f]{8}", kill_calls[0][2])
    assert "timed out" in out.lower()


def test_default_gates_runs_acceptance_tests_and_tails_stdout(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("<html><body><h1>Arena</h1></body></html>", encoding="utf-8")
    many_lines = "i=1; while [ $i -le 80 ]; do echo line-$i; i=$((i+1)); done"

    with patch("factory.runner_gates.sandbox_available", return_value=False):
        passed, r_fail, p_fail, log = default_gates(
            tmp_path, acceptance_tests=["grep -q 'Arena' index.html", many_lines],
        )

    assert (passed, r_fail, p_fail) == (True, False, False)
    assert "No Python files detected" not in log
    assert "=== ACCEPTANCE (0): grep -q 'Arena' index.html ===" in log
    assert f"=== ACCEPTANCE (0): {many_lines} ===" in log
    assert "line-80" in log
    assert "line-21" in log
    assert "line-20\n" not in log


def test_default_gates_fails_on_nonzero_acceptance_test(tmp_path: Path) -> None:
    (tmp_path / "app.js").write_text("const x = 1;\n", encoding="utf-8")
    failing_cmd = "echo 'missing export' >&2; exit 2"

    with patch("factory.runner_gates.sandbox_available", return_value=False):
        passed, r_fail, p_fail, log = default_gates(tmp_path, acceptance_tests=[failing_cmd])

    assert (passed, r_fail, p_fail) == (False, False, True)
    assert f"=== ACCEPTANCE (2): {failing_cmd} ===" in log
    assert "missing export" in log


def test_run_acceptance_tests_uses_sandbox_and_60s_cap(tmp_path: Path) -> None:
    seen: list[tuple[list[str], int]] = []

    def fake_run_cmd(cmd: list[str], _cwd: Path, timeout_s: int = 300) -> tuple[int, str]:
        seen.append((cmd, timeout_s))
        return 0, "syntax ok"

    with patch("factory.runner_gates.run_cmd", side_effect=fake_run_cmd):
        ok, log = run_acceptance_tests(tmp_path, ["node --check runner.js"], use_sandbox=True)

    assert ok is True
    assert len(seen) == 1
    cmd, timeout_s = seen[0]
    assert timeout_s == 60
    assert cmd[:3] == ["docker", "run", "--rm"]
    assert cmd[-3:] == ["sh", "-c", "node --check runner.js"]
    assert "syntax ok" in log


def test_runner_retries_coder_on_failed_slice_acceptance_then_passes_log_to_reviewer(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "index.html").write_text("<html><body><h1>Init</h1></body></html>", encoding="utf-8")
    for git_cmd in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.email", "t@example.com"],
        ["git", "config", "user.name", "Test"],
        ["git", "add", "."],
        ["git", "commit", "-m", "init"],
    ):
        subprocess.run(git_cmd, cwd=repo, check=True, capture_output=True)
    board = tmp_path / "board"
    order = WorkOrder(
        id="WO-JS-1", title="JS slice", goal="Build runner.js",
        slices=[WorkOrderSlice(
            id="S1", title="Runner check", goal="Add READY marker",
            target_files=["runner.js"], acceptance_tests=["grep -n 'READY' runner.js"],
        )],
    )
    save_drafts([order], board / "drafts")
    queued = move_order(board, "WO-JS-1", "draft", "queue")
    prompts: list[str] = []
    reviewer_gates: list[str] = []

    def fake_coder(prompt: str, root: Path) -> tuple[int, str]:
        prompts.append(prompt)
        content = "// READY\n" if len(prompts) == 2 else "// TODO\n"
        (root / "runner.js").write_text(content, encoding="utf-8")
        return 0, "wrote runner.js"

    def fake_review(_o: WorkOrder, _diff: str, gate_out: str) -> ReviewResult:
        reviewer_gates.append(gate_out)
        return ReviewResult(verdict="APPROVE", score=92, summary="Passed JS gate")

    with (
        patch("factory.runner_gates.sandbox_available", return_value=False),
        patch("factory.runner_gates.run_preview_gate", return_value=None),
    ):
        tel = run_work_order(
            queued, repo, board, dataset_path=tmp_path / "ds.jsonl",
            wake_body_box=False, coder_fn=fake_coder, review_fn=fake_review,
        )

    assert tel.turns == 2
    assert tel.pytest_retries == 1
    assert "ACCEPTANCE (1): grep -n 'READY' runner.js" in prompts[1]
    assert len(reviewer_gates) == 1
    assert "=== ACCEPTANCE (0): grep -n 'READY' runner.js ===" in reviewer_gates[0]
    assert "1:// READY" in reviewer_gates[0]


def test_web_profiles_and_lead_dev_forbid_playwright_in_sandbox() -> None:
    for profile_name in ("web-static", "web-app"):
        rules = PROFILES[profile_name].prompt_rules
        assert "npm install playwright" in rules
        assert "npx playwright test" in rules
        assert "NEVER" in rules
        assert "node --check" in rules
        assert "node -e" in rules
        assert "grep" in rules

    prompt = build_lead_dev_prompt("Build a browser game with HTML and JS", "=== REPO FILE TREE ===\n(empty)")
    for token in ("npm install playwright", "npx playwright test", "node --check", "node -e", "grep"):
        assert token in prompt
