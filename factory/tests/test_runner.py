"""Offline end-to-end unit tests for factory/runner.py."""

import subprocess
from pathlib import Path
from unittest.mock import patch

from factory.board import list_orders, move_order
from factory.lead_dev import save_drafts
from factory.runner import _default_gates, process_next_queued, run_work_order
from factory.schemas import ReviewResult, WorkOrder, WorkOrderSlice


def _init_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    for cmd in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.email", "test@example.com"],
        ["git", "config", "user.name", "Test"],
        ["git", "add", "."],
        ["git", "commit", "-m", "init"],
    ):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)
    return repo


def _queue_order(board: Path, order_id: str) -> WorkOrder:
    order = WorkOrder(
        id=order_id,
        title=f"Task {order_id}",
        goal="Update app.py",
        target_files=["app.py"],
        acceptance_tests=["pytest"],
    )
    save_drafts([order], board / "drafts")
    return move_order(board, order_id, "draft", "queue")


def test_runner_happy_path(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    board = tmp_path / "board"
    ds = tmp_path / "datasets" / "work_orders.jsonl"
    _queue_order(board, "WO-001")

    def fake_coder(_prompt: str, root: Path) -> tuple[int, str]:
        (root / "app.py").write_text("x = 2\n", encoding="utf-8")
        return 0, "updated x"

    tel = process_next_queued(
        repo,
        board,
        dataset_path=ds,
        wake_body_box=False,
        coder_fn=fake_coder,
        gate_fn=lambda _r: (True, False, False, "1 passed"),
        review_fn=lambda _o, _d, _g: ReviewResult(
            verdict="APPROVE",
            score=94,
            summary="Clean change.",
            lesson_learned=["Keep diffs minimal."],
        ),
    )

    assert tel is not None
    assert tel.outcome == "good"
    assert tel.turns == 1
    assert tel.lead_dev is not None
    assert tel.lead_dev.first_pass_success is True
    assert tel.lead_dev.scope_drift_files == 0
    assert len(list_orders(board, "saved")) == 1
    assert ds.is_file()


def test_runner_reject_then_approve_loop(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    board = tmp_path / "board"
    ds = tmp_path / "datasets" / "work_orders.jsonl"
    order = _queue_order(board, "WO-002")
    verdicts = iter(
        [
            ReviewResult(
                verdict="REJECT", score=65, summary="Needs tweak", issues=["Use x = 3"]
            ),
            ReviewResult(verdict="APPROVE", score=90, summary="Looks good"),
        ]
    )

    def fake_coder(_prompt: str, root: Path) -> tuple[int, str]:
        with (root / "app.py").open("a", encoding="utf-8") as fh:
            fh.write("# step\n")
        return 0, "edited"

    tel = run_work_order(
        order,
        repo,
        board,
        dataset_path=ds,
        wake_body_box=False,
        coder_fn=fake_coder,
        gate_fn=lambda _r: (True, False, False, "ok"),
        review_fn=lambda _o, _d, _g: next(verdicts),
    )

    assert tel.turns == 2
    assert tel.review_loops == 2
    assert tel.outcome == "ambiguous"
    assert len(list_orders(board, "saved")) == 1


def test_runner_aborts_on_no_progress(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    board = tmp_path / "board"
    ds = tmp_path / "datasets" / "work_orders.jsonl"
    order = _queue_order(board, "WO-003")

    tel = run_work_order(
        order,
        repo,
        board,
        dataset_path=ds,
        wake_body_box=False,
        coder_fn=lambda _p, _r: (0, "no edits"),
        gate_fn=lambda _r: (False, True, False, "ruff failed"),
    )

    assert tel.outcome == "bad"
    assert tel.ruff_retries == 3
    assert len(list_orders(board, "failed")) == 1


def test_runner_respects_hero_pause(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    board = tmp_path / "board"
    order = _queue_order(board, "WO-004")
    pause_file = board / "meta" / "PAUSE"
    pause_file.parent.mkdir(parents=True, exist_ok=True)
    pause_file.touch()

    assert process_next_queued(repo, board, wake_body_box=False) is None
    assert len(list_orders(board, "queue")) == 1

    tel = run_work_order(order, repo, board, wake_body_box=False)
    assert tel.turns == 0
    assert len(list_orders(board, "in_progress")) == 1


def test_runner_skips_done_slices_and_triggers_auto_recovery(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    board = tmp_path / "board"
    ds = tmp_path / "datasets" / "work_orders.jsonl"
    order = WorkOrder(
        id="WO-005",
        title="Sliced Resume",
        goal="Resume pending slice",
        slices=[
            WorkOrderSlice(id="S1", title="Done", goal="Done", status="complete"),
            WorkOrderSlice(id="S2", title="Old", goal="Old", status="superseded"),
            WorkOrderSlice(id="S3", title="Active", goal="Active", status="pending"),
        ],
    )
    save_drafts([order], board / "drafts")
    queued = move_order(board, "WO-005", "draft", "queue")
    seen_prompts: list[str] = []

    def fake_coder(prompt: str, _root: Path) -> tuple[int, str]:
        seen_prompts.append(prompt)
        return 0, "no edits"

    with patch("factory.runner_gates.apply_recovery_to_order") as mock_recover:
        tel = run_work_order(
            queued, repo, board, dataset_path=ds, max_loops=1, wake_body_box=False,
            coder_fn=fake_coder, gate_fn=lambda _r: (False, True, False, "gate boom"),
        )

    assert tel.turns == 1
    assert "[3/3: Active]" in seen_prompts[0]
    mock_recover.assert_called_once()


def test_default_gates_skips_when_no_python_files(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("<h1>Hi</h1>", encoding="utf-8")
    passed, r_fail, p_fail, log = _default_gates(tmp_path)
    assert (passed, r_fail, p_fail) == (True, False, False)
    assert "No Python files detected" in log
