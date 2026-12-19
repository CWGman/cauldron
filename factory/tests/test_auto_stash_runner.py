"""Unit tests verifying runner auto-stash before branching and turn-log notes."""

import json
import subprocess
from pathlib import Path

from factory.board import list_orders, move_order
from factory.git_ops import current_branch
from factory.lead_dev import save_drafts
from factory.runner import run_work_order
from factory.schemas import ReviewResult, WorkOrder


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


def _read_turn_logs(board: Path, order_id: str) -> list[dict[str, object]]:
    log_path = board / "meta" / f"{order_id}_log.jsonl"
    if not log_path.is_file():
        return []
    return [json.loads(ln) for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def test_runner_auto_stashes_dirty_and_untracked_files_and_logs_system_git_note(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    board = tmp_path / "board"
    ds = tmp_path / "datasets" / "work_orders.jsonl"
    order = _queue_order(board, "WO-STASH")

    (repo / "app.py").write_text("x = 999  # dirty tracked\n", encoding="utf-8")
    (repo / "stray.txt").write_text("untracked scratch\n", encoding="utf-8")

    def fake_coder(_prompt: str, root: Path) -> tuple[int, str]:
        assert not (root / "stray.txt").exists()
        assert (root / "app.py").read_text(encoding="utf-8") == "x = 1\n"
        (root / "app.py").write_text("x = 2\n", encoding="utf-8")
        return 0, "updated"

    tel = run_work_order(
        order,
        repo,
        board,
        dataset_path=ds,
        wake_body_box=False,
        coder_fn=fake_coder,
        gate_fn=lambda _r: (True, False, False, "1 passed"),
        review_fn=lambda _o, _d, _g: ReviewResult(verdict="APPROVE", score=95, summary="Clean"),
    )

    assert tel.outcome == "good"
    assert current_branch(repo) == "main"
    assert len(list_orders(board, "saved")) == 1

    stash_list = subprocess.run(["git", "stash", "list"], cwd=repo, check=True, capture_output=True, text=True).stdout
    assert "cauldron-auto-stash: WO-STASH" in stash_list

    git_entries = [e for e in _read_turn_logs(board, "WO-STASH") if e["role"] == "system" and e["action"] == "git"]
    assert len(git_entries) == 1
    assert "cauldron-auto-stash: WO-STASH" in str(git_entries[0]["summary"])
    assert "\n" not in str(git_entries[0]["summary"])


def test_runner_does_not_stash_or_log_git_note_on_clean_repo(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    board = tmp_path / "board"
    ds = tmp_path / "datasets" / "work_orders.jsonl"
    order = _queue_order(board, "WO-CLEAN-RUN")

    run_work_order(
        order,
        repo,
        board,
        dataset_path=ds,
        wake_body_box=False,
        coder_fn=lambda _p, root: ((root / "app.py").write_text("x = 2\n", encoding="utf-8"), (0, "ok"))[1],
        gate_fn=lambda _r: (True, False, False, "1 passed"),
        review_fn=lambda _o, _d, _g: ReviewResult(verdict="APPROVE", score=95, summary="Clean"),
    )

    stash_list = subprocess.run(["git", "stash", "list"], cwd=repo, check=True, capture_output=True, text=True).stdout
    assert stash_list.strip() == ""
    git_entries = [e for e in _read_turn_logs(board, "WO-CLEAN-RUN") if e["role"] == "system" and e["action"] == "git"]
    assert git_entries == []
