"""Unit tests for symbol skeleton maps, Lead Dev JSON schema, and project scars."""

from __future__ import annotations

import io
import json
import os
import subprocess
import urllib.error
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from factory.board import move_order
from factory.git_ops import is_clean_tree
from factory.lead_dev import LeadDevPlan, collect_repo_context, plan_spec, save_drafts
from factory.projects import build_repo_state_packet
from factory.repo_map import build_symbol_skeleton
from factory.reviewer import review_work_order
from factory.runner import run_work_order
from factory.runner_coder import build_coder_prompt
from factory.scars import load_recent_scars, record_scar, scars_path
from factory.schemas import ReviewResult, WorkOrder


def _mock_resp(payload: dict[str, Any]) -> MagicMock:
    resp = MagicMock()
    resp.read.return_value = json.dumps(payload).encode("utf-8")
    resp.__enter__.return_value = resp
    return resp


def test_symbol_skeleton_extracts_py_js_html_skips_noise_and_ranks_recent(tmp_path: Path) -> None:
    (tmp_path / "old.py").write_text("class Old:\n    pass\ndef legacy(a):\n    return a\n")
    (tmp_path / "app.py").write_text(
        "class Engine:\n    def tick(self, dt):\n        pass\nasync def run_all(cfg, *args):\n    pass\n"
    )
    (tmp_path / "ui.js").write_text(
        "export function renderGrid(ctx) {}\nfunction helper() {}\nexport class HudPanel {}\n"
    )
    (tmp_path / "types.ts").write_text("export function parseScore(raw: string): number { return 0; }\n")
    (tmp_path / "index.html").write_text(
        '<button id="run-btn">Run</button><canvas id="stage"></canvas><div id="run-btn">dup</div>'
    )
    for noise_rel in ("node_modules/pkg.js", "dist/bundle.js", "__pycache__/x.py", "package-lock.json"):
        p = tmp_path / noise_rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("function shouldNotAppear() {}\ndef nope(): pass\n")

    os.utime(tmp_path / "old.py", (1_700_000_000, 1_700_000_000))
    os.utime(tmp_path / "app.py", (1_800_000_000, 1_800_000_000))

    skeleton = build_symbol_skeleton(tmp_path)
    assert skeleton.startswith("## Symbol Skeleton\n")
    assert "class Engine [def tick(self, dt)]" in skeleton
    assert "async def run_all(cfg, *args)" in skeleton
    assert "export function renderGrid" in skeleton and "function helper" in skeleton
    assert "export class HudPanel" in skeleton and "export function parseScore" in skeleton
    assert "#run-btn" in skeleton and "#stage" in skeleton
    assert skeleton.count("#run-btn") == 1
    assert "shouldNotAppear" not in skeleton and "nope" not in skeleton
    assert skeleton.index("app.py") < skeleton.index("old.py")

    capped = build_symbol_skeleton(tmp_path, max_chars=140)
    assert len(capped) <= 140
    assert capped.startswith("## Symbol Skeleton\n")

    packet = build_repo_state_packet(tmp_path)
    assert "## Symbol Skeleton" in packet and "#run-btn" in packet
    lead_ctx = collect_repo_context(tmp_path)
    assert "## Symbol Skeleton" in lead_ctx and "export function renderGrid" in lead_ctx


def test_lead_dev_uses_json_schema_and_falls_back_on_http_400(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("LITELLM_MASTER_KEY", "test-key")
    sent_payloads: list[dict[str, Any]] = []
    fenced_reply = (
        "<think>Reasoning about schema fallback...</think>\n```json\n"
        + json.dumps({
            "status": "ready", "clarifying_questions": [],
            "work_orders": [{"id": "WO-001", "title": "Init", "goal": "Build core", "target_files": ["core.py"]}],
        })
        + "\n```"
    )

    def _fake_open(req: Any, timeout: int = 0) -> MagicMock:
        body = json.loads((req.data or b"{}").decode("utf-8"))
        sent_payloads.append(body)
        if len(sent_payloads) == 1:
            raise urllib.error.HTTPError(
                req.full_url, 400, "Bad Request", {}, io.BytesIO(b'{"error":"json_schema unsupported"}')
            )
        return _mock_resp({"choices": [{"message": {"content": fenced_reply}}]})

    with patch("factory.lead_dev.urllib.request.urlopen", side_effect=_fake_open):
        plan = plan_spec("Build core", tmp_path)

    assert len(sent_payloads) == 2
    rf = sent_payloads[0]["response_format"]
    assert rf["type"] == "json_schema"
    assert rf["json_schema"]["name"] == "lead_dev_plan"
    assert rf["json_schema"]["strict"] is True
    assert rf["json_schema"]["schema"] == LeadDevPlan.model_json_schema()
    assert "response_format" not in sent_payloads[1]
    assert plan.status == "ready" and len(plan.work_orders) == 1


def test_scars_append_dedupe_cap_and_prompt_tail_injection(tmp_path: Path) -> None:
    approve = ReviewResult(verdict="APPROVE", score=95, summary="Great", lesson_learned=["Keep it up"])
    assert record_scar(tmp_path, approve) is None
    assert not scars_path(tmp_path).exists()

    for i in range(25):
        record_scar(
            tmp_path,
            ReviewResult(
                verdict="REJECT", score=50, summary=f"Failed {i}",
                issues=[f"Avoid bug #{i}"], lesson_learned=[f"Always check #{i}"],
            ),
        )
    # Duplicate of #24 should not add a 21st line or duplicate entry
    record_scar(
        tmp_path,
        ReviewResult(
            verdict="REJECT", score=45, summary="Dup",
            issues=["Avoid bug #24"], lesson_learned=["Always check #24"],
        ),
    )

    lines = scars_path(tmp_path).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 20
    assert lines[0].startswith("- Avoid bug #5")
    assert lines[-1] == "- Avoid bug #24 — Always check #24"

    recent = load_recent_scars(tmp_path)
    assert len(recent) == 5
    assert recent[0].startswith("Avoid bug #20") and recent[-1].startswith("Avoid bug #24")

    order = WorkOrder(id="WO-009", title="Feature", goal="Implement feature", target_files=["app.py"])
    prompt = build_coder_prompt(order, feedback="Fix lint", repo_root=tmp_path)
    marker = "## Project Anti-Patterns (Avoid Repeating)"
    assert marker in prompt
    assert prompt.index("FIX THESE ISSUES:") < prompt.index(marker)
    assert "Avoid bug #24" in prompt and "Avoid bug #19" not in prompt


def test_runner_and_reviewer_record_scars_without_dirtying_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    for cmd in (
        ["git", "init", "-b", "main"], ["git", "config", "user.email", "t@example.com"],
        ["git", "config", "user.name", "Test"], ["git", "add", "."], ["git", "commit", "-m", "init"],
    ):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)

    board = tmp_path / "board"
    order = WorkOrder(id="WO-010", title="Fix", goal="Update app.py", target_files=["app.py"])
    save_drafts([order], board / "drafts")
    queued = move_order(board, "WO-010", "draft", "queue")
    prompts: list[str] = []
    verdicts = iter([
        ReviewResult(verdict="REJECT", score=55, summary="Bad", issues=["Never leave TODOs"]),
        ReviewResult(verdict="APPROVE", score=92, summary="Good"),
    ])

    def _fake_coder(prompt: str, root: Path) -> tuple[int, str]:
        prompts.append(prompt)
        (root / "app.py").write_text(f"x = {len(prompts) + 1}\n", encoding="utf-8")
        return 0, "ok"

    run_work_order(
        queued, repo, board, dataset_path=tmp_path / "ds.jsonl", wake_body_box=False,
        coder_fn=_fake_coder, gate_fn=lambda _r: (True, False, False, "ok"),
        review_fn=lambda _o, _d, _g: next(verdicts),
    )

    assert "Never leave TODOs" not in prompts[0]
    assert "## Project Anti-Patterns (Avoid Repeating)" in prompts[1]
    assert "Never leave TODOs" in prompts[1]

    # Direct review_work_order(..., repo_root=repo) also records scars without dirtying clean repo
    monkeypatch.setenv("LITELLM_MASTER_KEY", "k")
    rej_body = {"choices": [{"message": {"content": json.dumps({
        "verdict": "REJECT", "score": 40, "summary": "Missing guard",
        "issues": ["Guard null DOM element"], "lesson_learned": [],
    })}}]}
    with patch("factory.reviewer.urllib.request.urlopen", return_value=_mock_resp(rej_body)):
        review_work_order(order, "+x=3", "ok", repo_root=repo)
    assert "Guard null DOM element" in load_recent_scars(repo)
    subprocess.run(["git", "checkout", "--", "app.py"], cwd=repo, check=True, capture_output=True)
    assert is_clean_tree(repo)
