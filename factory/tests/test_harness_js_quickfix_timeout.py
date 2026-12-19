"""Unit tests for native JS node --test rules, Quick Fix slice cap, and timeout diagnosis."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from factory.board import move_order
from factory.lead_dev import (
    SYSTEM_PROMPT,
    LeadDevPlan,
    build_lead_dev_prompt,
    plan_spec,
    save_drafts,
)
from factory.lead_dev_validate import MAX_QUICK_FIX_SLICES, validate_and_sanitize_plan
from factory.projects import ensure_project_dir
from factory.runner import run_work_order
from factory.runner_coder import (
    TIMEOUT_DIAGNOSIS_HEADER,
    TIMEOUT_DIAGNOSIS_MAX_CHARS,
    build_coder_prompt,
    default_coder,
    extract_timeout_diagnosis,
    resolve_coder_reasoning_effort,
)
from factory.schemas import ReviewResult, WorkOrder
from factory.scroll_stamp import stamp_to_cauldron


def _make_orders(count: int) -> list[WorkOrder]:
    return [
        WorkOrder(id=f"WO-{i}", title=f"Slice {i}", goal=f"Goal {i}", target_files=[f"src/m{i}.js"])
        for i in range(1, count + 1)
    ]


def _init_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    for cmd in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.email", "t@example.com"],
        ["git", "config", "user.name", "Test"],
        ["git", "add", "."],
        ["git", "commit", "-m", "init"],
    ):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)
    return repo


def _mock_chat_resp(plan_dict: dict[str, Any]) -> MagicMock:
    resp = MagicMock()
    resp.read.return_value = json.dumps({"choices": [{"message": {"content": json.dumps(plan_dict)}}]}).encode("utf-8")
    resp.__enter__.return_value = resp
    return resp


def test_native_node_test_guidance_in_lead_dev_and_coder_prompts(tmp_path: Path) -> None:
    lead_prompt = build_lead_dev_prompt("Build frontend", "=== REPO FILE TREE ===\nsrc/app.js")
    qf_prompt = build_lead_dev_prompt("Tweak button", "=== REPO FILE TREE ===\nsrc/app.js", is_quick_fix=True)
    coder_prompt = build_coder_prompt(
        WorkOrder(id="WO-JS", title="UI", goal="Wire UI", target_files=["src/ui.js"]),
        repo_root=tmp_path,
    )
    required_tokens = ("src/*.js", "*.mjs", "node --test", "node --check", "{{...}}", "backend/*.py")
    for text in (SYSTEM_PROMPT, lead_prompt, qf_prompt, coder_prompt):
        for token in required_tokens:
            assert token in text
    assert "low/medium effort" in coder_prompt


def test_quick_fix_prompt_validation_retry_and_stamp_threading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    normal_prompt = build_lead_dev_prompt("Build full app", "=== REPO FILE TREE ===\nsrc/app.js")
    qf_prompt = build_lead_dev_prompt("Fix button margin", "=== REPO FILE TREE ===\nsrc/app.js", is_quick_fix=True)
    assert "Target 2-5 atomic slices (max 6)" in normal_prompt
    assert "1-2 compact slices max" in qf_prompt and "NEVER 4-6 slices" in qf_prompt

    four_slice_plan = LeadDevPlan(status="ready", work_orders=_make_orders(4))
    two_slice_plan = LeadDevPlan(status="ready", work_orders=_make_orders(2))
    assert validate_and_sanitize_plan(four_slice_plan, is_quick_fix=False)[1] == []
    assert validate_and_sanitize_plan(two_slice_plan, is_quick_fix=True)[1] == []
    _, qf_errors = validate_and_sanitize_plan(four_slice_plan, is_quick_fix=True)
    assert len(qf_errors) == 1 and f"max {MAX_QUICK_FIX_SLICES}" in qf_errors[0]
    trimmed, trim_errors = validate_and_sanitize_plan(four_slice_plan, is_quick_fix=True, trim_excess=True)
    assert len(trimmed.work_orders) == 2 and trim_errors == []

    monkeypatch.setenv("LITELLM_MASTER_KEY", "test-key")
    four_raw = {"status": "ready", "clarifying_questions": [], "work_orders": [o.model_dump(mode="json") for o in _make_orders(4)]}
    three_raw = {"status": "ready", "clarifying_questions": [], "work_orders": [o.model_dump(mode="json") for o in _make_orders(3)]}
    seen_payloads: list[dict[str, Any]] = []
    responses = iter([_mock_chat_resp(four_raw), _mock_chat_resp(three_raw)])

    def _fake_open(req: MagicMock, timeout: int = 0) -> MagicMock:
        del timeout
        seen_payloads.append(json.loads((req.data or b"{}").decode("utf-8")))
        return next(responses)

    with patch("factory.lead_dev.urllib.request.urlopen", side_effect=_fake_open):
        plan = plan_spec("Fix header color", tmp_path, is_quick_fix=True)
    assert len(seen_payloads) == 2
    assert "1-2 compact slices max" in seen_payloads[0]["messages"][1]["content"]
    assert "max 2" in seen_payloads[1]["messages"][-1]["content"]
    assert len(plan.work_orders) == 2

    captured_kw: dict[str, Any] = {}
    projects, board = tmp_path / "projects", tmp_path / "board"
    ensure_project_dir("qf-cap", projects_root=projects)
    monkeypatch.setattr("factory.scroll_stamp.ensure_project_dir", lambda slug: ensure_project_dir(slug, projects_root=projects))
    monkeypatch.setattr(
        "factory.lead_dev.plan_spec",
        lambda *_a, **kw: (captured_kw.update(kw), two_slice_plan)[1],
    )
    stamped = stamp_to_cauldron(
        "Tweak gap", "Adjust gap", project="qf-cap", board_root=board, use_lead_dev=True, is_quick_fix=True,
    )
    assert stamped["sliced"] is True and captured_kw["is_quick_fix"] is True


def test_timeout_partial_stdout_preserved_in_retry_feedback(tmp_path: Path) -> None:
    empty_diag = extract_timeout_diagnosis("Command timed out after 900s (killed container c1)\n")
    assert empty_diag == ""

    huge_raw = "Command timed out after 900s (killed container c1)\n\x1b[32m" + ("A" * 2000) + "\nDIAG: fix export in src/app.js\x1b[0m"
    diag = extract_timeout_diagnosis(huge_raw)
    assert diag.startswith(f"{TIMEOUT_DIAGNOSIS_HEADER}\n")
    body = diag.removeprefix(f"{TIMEOUT_DIAGNOSIS_HEADER}\n")
    assert "\x1b[" not in body and "DIAG: fix export in src/app.js" in body
    assert len(body) <= TIMEOUT_DIAGNOSIS_MAX_CHARS

    repo, board = _init_repo(tmp_path / "repo"), tmp_path / "board"
    order = WorkOrder(id="WO-TO-1", title="Timeout retry", goal="Fix app.py", target_files=["app.py"])
    save_drafts([order], board / "drafts")
    queued = move_order(board, order.id, "draft", "queue")
    prompts: list[str] = []

    def fake_coder(prompt: str, root: Path) -> tuple[int, str]:
        prompts.append(prompt)
        if len(prompts) == 1:
            return 124, huge_raw
        (root / "app.py").write_text("x = 2\n", encoding="utf-8")
        return 0, "applied fix"

    gate_results = iter([(False, False, True, "pytest failed on missing export"), (True, False, False, "1 passed")])
    tel = run_work_order(
        queued, repo, board, dataset_path=tmp_path / "ds.jsonl", wake_body_box=False,
        coder_fn=fake_coder, gate_fn=lambda _r: next(gate_results),
        review_fn=lambda _o, _d, _g: ReviewResult(verdict="APPROVE", score=94, summary="Fixed"),
    )
    assert tel.turns == 2
    assert "pytest failed on missing export" in prompts[1]
    assert TIMEOUT_DIAGNOSIS_HEADER in prompts[1]
    assert "DIAG: fix export in src/app.js" in prompts[1]
    assert "\x1b[" not in prompts[1]


def test_default_coder_reasoning_effort_config_and_timeout_ansi_strip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CAULDRON_CODER_REASONING_EFFORT", raising=False)
    assert resolve_coder_reasoning_effort() == "low"
    monkeypatch.setenv("CAULDRON_CODER_REASONING_EFFORT", "medium")
    assert resolve_coder_reasoning_effort() == "medium"
    monkeypatch.setenv("CAULDRON_CODER_REASONING_EFFORT", "off")
    assert resolve_coder_reasoning_effort() is None
    monkeypatch.setenv("CAULDRON_CODER_REASONING_EFFORT", "invalid")
    assert resolve_coder_reasoning_effort() is None

    seen_cmds: list[list[str]] = []
    with (
        patch("factory.runner_coder.sandbox_available", return_value=False),
        patch("factory.runner_coder.run_cmd", side_effect=lambda cmd, _cwd, timeout_s=300: (seen_cmds.append(cmd), (0, "ok"))[1]),
    ):
        monkeypatch.setenv("CAULDRON_CODER_REASONING_EFFORT", "low")
        default_coder("Edit file", tmp_path, model="local-coder")
        default_coder("Edit file", tmp_path, model="litellm/local-coder#high")
        monkeypatch.setenv("CAULDRON_CODER_REASONING_EFFORT", "none")
        default_coder("Edit file", tmp_path, model="local-coder")

    assert seen_cmds[0][4] == "litellm/local-coder#low"
    assert seen_cmds[1][4] == "litellm/local-coder#high"
    assert seen_cmds[2][4] == "litellm/local-coder"

    def fake_popen(cmd: list[str], **_kw: object) -> object:
        raise subprocess.TimeoutExpired(cmd, timeout=900, output=b"\x1b[31mFound root cause in util.js\x1b[0m")

    with (
        patch("factory.runner_coder.sandbox_available", return_value=True),
        patch("factory.runner_coder.subprocess.Popen", side_effect=fake_popen),
        patch("factory.runner_coder.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")),
    ):
        rc, out = default_coder("Fix util.js", tmp_path, model="local-coder")
    assert rc == 124 and "Found root cause in util.js" in out and "\x1b[" not in out
