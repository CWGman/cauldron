"""Unit tests ensuring Playwright preview gate runs only on the final active slice."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

from factory.board import move_order
from factory.guards import NoProgressGuard
from factory.lead_dev import save_drafts
from factory.runner import run_work_order
from factory.runner_gates import evaluate_gates_and_preview
from factory.runner_telemetry import RunMetrics
from factory.schemas import ReviewResult, WorkOrder, WorkOrderSlice


def _init_repo(repo: Path, filename: str, content: str) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / filename).write_text(content, encoding="utf-8")
    for cmd in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.email", "t@local.test"],
        ["git", "config", "user.name", "Test"],
        ["git", "add", "."],
        ["git", "commit", "-m", "init"],
    ):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)
    return repo


def _init_web_repo(repo: Path) -> Path:
    return _init_repo(repo, "index.html", "<html><body><h1>Init</h1></body></html>\n")


def test_evaluate_gates_skips_preview_when_not_final_slice(tmp_path: Path) -> None:
    repo = _init_web_repo(tmp_path / "repo")
    board = tmp_path / "board"
    metrics, guard = RunMetrics(), NoProgressGuard(max_stalls=2)

    with patch("factory.runner_gates.check_page_not_blank", return_value=(False, "404 app.js")) as mock_check:
        status = evaluate_gates_and_preview(
            "WO-PREV-1", metrics, guard, repo_root=repo, board_root=board,
            gate_fn=lambda _r: (True, False, False, "ok"), enable_error_search=False,
            is_final_slice=False,
        )

    assert status == "pass"
    mock_check.assert_not_called()


def test_evaluate_gates_runs_preview_only_when_final_previewable_with_html(tmp_path: Path) -> None:
    repo = _init_web_repo(tmp_path / "repo")
    board = tmp_path / "board"

    with patch("factory.runner_gates.check_page_not_blank", return_value=(False, "blank body")) as mock_check:
        metrics = RunMetrics()
        status = evaluate_gates_and_preview(
            "WO-PREV-2", metrics, NoProgressGuard(max_stalls=2), repo_root=repo, board_root=board,
            gate_fn=lambda _r: (True, False, False, "ok"), enable_error_search=False,
            is_final_slice=True,
        )
    assert status == "retry"
    assert "blank body" in metrics.feedback
    mock_check.assert_called_once()

    # Non-HTML Python repo should skip check_page_not_blank even on final slice
    py_repo = _init_repo(tmp_path / "py_repo", "app.py", "x = 1\n")
    with patch("factory.runner_gates.check_page_not_blank") as mock_py_check:
        py_status = evaluate_gates_and_preview(
            "WO-PREV-3", RunMetrics(), NoProgressGuard(max_stalls=2), repo_root=py_repo, board_root=board,
            gate_fn=lambda _r: (True, False, False, "ok"), enable_error_search=False,
            is_final_slice=True,
        )
    assert py_status == "pass"
    mock_py_check.assert_not_called()


def test_runner_skips_preview_on_intermediate_slice_and_runs_on_final_slice(tmp_path: Path) -> None:
    repo = _init_web_repo(tmp_path / "repo")
    board = tmp_path / "board"
    order = WorkOrder(
        id="WO-WEB-2SLICE",
        title="Two Slice Web App",
        goal="Build index.html then app.js",
        slices=[
            WorkOrderSlice(id="S1", title="Scaffold HTML", goal="Write index.html", target_files=["index.html"]),
            WorkOrderSlice(id="S2", title="Add JS", goal="Write app.js", target_files=["app.js"]),
        ],
    )
    save_drafts([order], board / "drafts")
    queued = move_order(board, order.id, "draft", "queue")
    turn_log: list[str] = []

    def fake_coder(prompt: str, root: Path) -> tuple[int, str]:
        if "Scaffold HTML" in prompt:
            turn_log.append("S1")
            (root / "index.html").write_text("<html><body><script src='app.js'></script></body></html>\n", encoding="utf-8")
        else:
            turn_log.append("S2")
            (root / "app.js").write_text("document.body.textContent = 'OK';\n", encoding="utf-8")
        return 0, "ok"

    checked_during: list[str] = []

    def fake_check(_url: str) -> tuple[bool, str]:
        checked_during.append(turn_log[-1])
        return True, "ok"

    with patch("factory.runner_gates.check_page_not_blank", side_effect=fake_check):
        tel = run_work_order(
            queued, repo, board, dataset_path=tmp_path / "ds.jsonl", wake_body_box=False,
            coder_fn=fake_coder, gate_fn=lambda _r: (True, False, False, "ok"),
            review_fn=lambda *_: ReviewResult(verdict="APPROVE", score=95, summary="Clean"),
        )

    assert tel.turns == 2
    assert turn_log == ["S1", "S2"]
    assert checked_during == ["S2"]


def test_runner_treats_last_pending_slice_before_completed_slice_as_final(tmp_path: Path) -> None:
    repo = _init_web_repo(tmp_path / "repo")
    board = tmp_path / "board"
    order = WorkOrder(
        id="WO-WEB-MID",
        title="Trailing Complete Slice",
        goal="Run S1 and S2 while S3 is already complete",
        slices=[
            WorkOrderSlice(id="S1", title="First", goal="First", status="pending"),
            WorkOrderSlice(id="S2", title="Last Pending", goal="Second", status="pending"),
            WorkOrderSlice(id="S3", title="Already Done", goal="Third", status="complete"),
        ],
    )
    save_drafts([order], board / "drafts")
    queued = move_order(board, order.id, "draft", "queue")
    turns: list[str] = []
    checked_at: list[str] = []

    def fake_coder(prompt: str, root: Path) -> tuple[int, str]:
        tag = "S1" if "First" in prompt else "S2"
        turns.append(tag)
        (root / "index.html").write_text(f"<html><body>{tag}</body></html>\n", encoding="utf-8")
        return 0, "ok"

    def fake_check(_url: str) -> tuple[bool, str]:
        checked_at.append(turns[-1])
        return True, "ok"

    with patch("factory.runner_gates.check_page_not_blank", side_effect=fake_check):
        run_work_order(
            queued, repo, board, dataset_path=tmp_path / "ds.jsonl", wake_body_box=False,
            coder_fn=fake_coder, gate_fn=lambda _r: (True, False, False, "ok"),
            review_fn=lambda *_: ReviewResult(verdict="APPROVE", score=94, summary="Good"),
        )

    assert turns == ["S1", "S2"]
    assert checked_at == ["S2"]


def test_runner_runs_preview_for_unsliced_web_order(tmp_path: Path) -> None:
    repo = _init_web_repo(tmp_path / "repo")
    board = tmp_path / "board"
    order = WorkOrder(id="WO-WEB-PLAIN", title="Unsliced Web", goal="Update page", target_files=["index.html"])
    save_drafts([order], board / "drafts")
    queued = move_order(board, order.id, "draft", "queue")

    with patch("factory.runner_gates.check_page_not_blank", return_value=(True, "ok")) as mock_check:
        run_work_order(
            queued, repo, board, dataset_path=tmp_path / "ds.jsonl", wake_body_box=False,
            coder_fn=lambda _p, root: ((root / "index.html").write_text("<html><body>Hi</body></html>\n", encoding="utf-8"), (0, "ok"))[1],
            gate_fn=lambda _r: (True, False, False, "ok"),
            review_fn=lambda *_: ReviewResult(verdict="APPROVE", score=95, summary="Good"),
        )

    mock_check.assert_called_once()
