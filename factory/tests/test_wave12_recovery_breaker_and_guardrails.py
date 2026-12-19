"""Unit tests for Wave 12: same-error recovery circuit breaker and sandbox/gate guardrails."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

from factory.board import list_orders, move_order
from factory.coder_prompt import build_coder_prompt
from factory.failure_digest import (
    extract_failure_digest,
    format_failure_digest,
    normalize_error_signature,
)
from factory.lead_dev import LeadDevPlan, save_drafts
from factory.lead_dev_validate import validate_and_sanitize_plan
from factory.queue_lock import save_auto_checkpoint
from factory.runner import run_work_order
from factory.runner_gates import DEFAULT_RUFF_CMD, default_gates
from factory.schemas import ReviewResult, WorkOrder, WorkOrderSlice


def _init_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "app.py").write_text("def ok() -> int:\n    return 1\n", encoding="utf-8")
    for cmd in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.email", "test@example.com"],
        ["git", "config", "user.name", "Test"],
        ["git", "add", "."],
        ["git", "commit", "-m", "init"],
    ):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)
    return repo


def test_normalize_error_signature_strips_volatile_details_and_distinguishes_errors() -> None:
    raw_a = (
        "___ test_create_user ___\n"
        "E   AssertionError: User <Obj at 0x7f8b1c2d3e40> failed at 2026-12-17T22:10:05.123Z\n"
        "tests/test_users.py:42: AssertionError\n"
        "FAILED tests/test_users.py::test_create_user - AssertionError: User <Obj at 0x7f8b1c2d3e40> failed at 2026-12-17T22:10:05.123Z\n"
    )
    raw_b = (
        "___ test_create_user ___\n"
        "E   AssertionError: User <Obj at 0x7f99deadbeef> failed at 2026-12-17T22:14:59.999Z\n"
        "tests/test_users.py:98: AssertionError\n"
        "FAILED tests/test_users.py::test_create_user - AssertionError: User <Obj at 0x7f99deadbeef> failed at 2026-12-17T22:14:59.999Z\n"
    )
    raw_other = "FAILED tests/test_users.py::test_create_user - ValueError: invalid email\n"

    sig_a = normalize_error_signature(extract_failure_digest(raw_a))
    sig_b = normalize_error_signature(raw_b)
    sig_formatted = normalize_error_signature(format_failure_digest(raw_a))
    sig_other = normalize_error_signature(raw_other)

    assert sig_a and sig_a == sig_b == sig_formatted
    assert "0x7f" not in sig_a and "2026-12-17" not in sig_a and ":42" not in sig_a
    assert sig_other != sig_a


def test_repair_slice_aborts_immediately_to_draft_on_same_root_error(tmp_path: Path) -> None:
    repo, board, ds = _init_repo(tmp_path / "repo"), tmp_path / "board", tmp_path / "ds.jsonl"
    save_auto_checkpoint(board, True)
    wo = WorkOrder(
        id="WO-W12-SAME", title="Same Error Breaker", goal="Test breaker",
        slices=[WorkOrderSlice(id="S1", title="Core", goal="Build core", status="pending")],
    )
    save_drafts([wo], board / "drafts")
    queued = move_order(board, wo.id, "draft", "queue")
    err_run1 = "FAILED tests/test_app.py::test_x - AssertionError: bad <Obj 0x1111> at 2026-12-17T10:00:00Z"
    err_run2 = "FAILED tests/test_app.py::test_x - AssertionError: bad <Obj 0x2222> at 2026-12-17T10:05:00Z"
    fake_llm = lambda _p, _m: '{"slices": [{"title": "Repair Core", "goal": "Fix x", "target_files": ["app.py"], "acceptance_tests": ["pytest"]}]}'

    with patch("factory.recovery._call_llm", side_effect=fake_llm):
        run_work_order(
            queued, repo, board, dataset_path=ds, max_loops=1, wake_body_box=False,
            coder_fn=lambda _p, _r: (0, "try 1"), gate_fn=lambda _r: (False, False, True, err_run1),
        )
    q_orders = list_orders(board, "queue")
    assert len(q_orders) == 1
    assert q_orders[0].recovery_error_sig == normalize_error_signature(err_run1)

    repair_calls = 0

    def repair_coder(_p: str, root: Path) -> tuple[int, str]:
        nonlocal repair_calls
        repair_calls += 1
        (root / "app.py").write_text(f"def ok() -> int:\n    return {repair_calls + 1}\n", encoding="utf-8")
        return 0, f"repair attempt {repair_calls}"

    tel = run_work_order(
        q_orders[0], repo, board, dataset_path=ds, max_loops=3, wake_body_box=False,
        coder_fn=repair_coder, gate_fn=lambda _r: (False, False, True, err_run2),
    )
    assert repair_calls == 1 and tel.turns == 1
    drafts = list_orders(board, "draft")
    assert len(drafts) == 1 and drafts[0].id == wo.id and drafts[0].parked_on_error is True
    assert not list_orders(board, "failed") and not list_orders(board, "queue")
    entries = [json.loads(ln) for ln in (board / "meta" / f"{wo.id}_log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(
        e["role"] == "system"
        and e["action"] == "recovery_abort"
        and "Repair slice repeated the same root error — moved to Drafts for inspection" in e["summary"]
        for e in entries
    )


def test_repair_slice_continues_retries_when_error_signature_changes(tmp_path: Path) -> None:
    repo, board, ds = _init_repo(tmp_path / "repo"), tmp_path / "board", tmp_path / "ds.jsonl"
    save_auto_checkpoint(board, False)
    prior_err = "FAILED tests/test_app.py::test_x - ImportError: missing helper"
    wo = WorkOrder(
        id="WO-W12-DIFF", title="Progress Retry", goal="Allow retries on new error",
        recovery_attempts=1, recovery_error_sig=normalize_error_signature(prior_err),
        slices=[
            WorkOrderSlice(id="S1", title="Core", goal="Core", status="superseded"),
            WorkOrderSlice(id="REC-1-1", title="Repair Core", goal="Fix helper", status="pending"),
        ],
    )
    save_drafts([wo], board / "drafts")
    queued = move_order(board, wo.id, "draft", "queue")
    attempts = 0

    def repair_coder(_p: str, root: Path) -> tuple[int, str]:
        nonlocal attempts
        attempts += 1
        (root / "app.py").write_text(f"def ok() -> int:\n    return {attempts + 10}\n", encoding="utf-8")
        return 0, f"turn {attempts}"

    def changing_gate(_r: Path) -> tuple[bool, bool, bool, str]:
        if attempts == 1:
            return False, False, True, "FAILED tests/test_app.py::test_x - ValueError: different error"
        return True, False, False, "ok"

    tel = run_work_order(
        queued, repo, board, dataset_path=ds, max_loops=3, wake_body_box=False,
        coder_fn=repair_coder, gate_fn=changing_gate,
        review_fn=lambda _o, _d, _g: ReviewResult(verdict="APPROVE", score=92, summary="Fixed"),
    )
    assert attempts == 2 and tel.turns == 2
    assert len(list_orders(board, "complete")) == 1


def test_pip_install_blocked_and_sandbox_dockerfile_sets_break_system_packages() -> None:
    plan = LeadDevPlan(
        status="ready",
        work_orders=[
            WorkOrder(
                id="WO-PIP-1", title="Install", goal="Install pkg", target_files=["app.py"],
                acceptance_tests=["pip install requests", "pip3.11 install httpx", "python3 -m pip install pydantic"],
            )
        ],
    )
    _, errors = validate_and_sanitize_plan(plan)
    assert len(errors) == 3 and all("pip install" in e for e in errors)

    dockerfile = (Path(__file__).resolve().parents[1] / "sandbox" / "Dockerfile").read_text(encoding="utf-8")
    assert "ENV PIP_BREAK_SYSTEM_PACKAGES=1" in dockerfile


def test_runner_gates_passes_isolated_to_ruff_and_coder_prompt_forbids_intermediate_builds(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    (repo / "app.py").write_text("import os\n\n\ndef ok() -> int:\n    return 1\n", encoding="utf-8")
    seen_cmds: list[list[str]] = []

    def fake_run_cmd(cmd: list[str], _cwd: Path, timeout_s: float = 300) -> tuple[int, str]:
        _ = timeout_s
        seen_cmds.append(list(cmd))
        return 0, "ok"

    assert "--isolated" in DEFAULT_RUFF_CMD
    with (
        patch("factory.runner_gates.sandbox_available", return_value=False),
        patch("factory.runner_gates.resolve_ty_binary", return_value=None),
        patch("factory.runner_gates.run_cmd", side_effect=fake_run_cmd),
    ):
        default_gates(repo)
    ruff_host = [c for c in seen_cmds if any("ruff" in part for part in c)]
    assert len(ruff_host) == 2 and all("--isolated" in c for c in ruff_host)
    assert any("--fix" in c for c in ruff_host)

    seen_cmds.clear()
    with (
        patch("factory.runner_gates.sandbox_available", return_value=True),
        patch("factory.runner_gates.build_sandbox_cmd", side_effect=lambda inner, _r: ["docker", *inner]),
        patch("factory.runner_gates.resolve_ty_binary", return_value=None),
        patch("factory.runner_gates.run_cmd", side_effect=fake_run_cmd),
    ):
        default_gates(repo)
    ruff_box = [c for c in seen_cmds if "ruff" in c]
    assert len(ruff_box) == 2 and all("--isolated" in c for c in ruff_box)
    assert any("--fix" in c for c in ruff_box)

    prompt = build_coder_prompt(WorkOrder(id="WO-P", title="UI", goal="Build component", target_files=["src/app.js"]))
    assert "npm run build" in prompt and "vite build" in prompt and "acceptance_tests" in prompt
