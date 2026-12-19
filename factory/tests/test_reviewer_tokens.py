"""Unit tests for incremental Reviewer token accumulation and mid-run persistence."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from factory.board import move_order
from factory.lead_dev import save_drafts
from factory.runner import run_work_order
from factory.schemas import ReviewResult, WorkOrder, WorkOrderSlice
from factory.ui_metrics import compute_overall_stats
from factory.ui_state import build_state_payload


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


def test_reviewer_tokens_accumulate_across_reject_and_slices_and_persist_mid_run(
    tmp_path: Path,
) -> None:
    repo = _init_repo(tmp_path / "repo")
    board = tmp_path / "board"
    ds = tmp_path / "datasets" / "work_orders.jsonl"
    order = WorkOrder(
        id="WO-TOK-1",
        title="Multi Slice Tokens",
        goal="Track live coder and reviewer tokens",
        slices=[
            WorkOrderSlice(id="S1", title="Slice 1", goal="Step 1", target_files=["app.py"]),
            WorkOrderSlice(id="S2", title="Slice 2", goal="Step 2", target_files=["app.py"]),
        ],
    )
    save_drafts([order], board / "drafts")
    queued = move_order(board, "WO-TOK-1", "draft", "queue")

    reviews = iter(
        [
            ReviewResult(
                verdict="REJECT", score=60, summary="Fix S1", issues=["Try again"], tokens_used=400
            ),
            ReviewResult(verdict="APPROVE", score=91, summary="S1 ok", tokens_used=350),
            ReviewResult(verdict="APPROVE", score=95, summary="S2 ok", tokens_used=0),
        ]
    )
    mid_run_states: list[dict[str, object]] = []
    mid_run_overall_runs: list[int] = []
    step = 0

    def fake_coder(_prompt: str, root: Path) -> tuple[int, str]:
        nonlocal step
        step += 1
        if step > 1:
            mid_run_states.append(build_state_payload(repo, board))
            mid_run_overall_runs.append(compute_overall_stats(board)["runs"])
        with (root / "app.py").open("a", encoding="utf-8") as fh:
            fh.write(f"# turn {step}\n")
        return 0, f"edited turn {step}"

    tel = run_work_order(
        queued,
        repo,
        board,
        dataset_path=ds,
        wake_body_box=False,
        coder_fn=fake_coder,
        gate_fn=lambda _r: (True, False, False, "1 passed"),
        review_fn=lambda _o, _d, _g: next(reviews),
    )

    assert len(mid_run_states) == 2
    assert mid_run_overall_runs == [0, 0]

    after_reject = mid_run_states[0]["orders"]["in_progress"][0]["worker_tokens"]  # type: ignore[index]
    assert after_reject["reviewer"] == 400
    assert after_reject["coder"] > 0

    after_s1 = mid_run_states[1]["orders"]["in_progress"][0]["worker_tokens"]  # type: ignore[index]
    assert after_s1["reviewer"] == 750
    assert after_s1["coder"] >= after_reject["coder"]

    final_meta = json.loads((board / "meta" / "WO-TOK-1.json").read_text(encoding="utf-8"))
    final_wt = final_meta["extra"]["worker_tokens"]
    assert final_wt["reviewer"] > 750
    assert tel.extra["worker_tokens"]["reviewer"] == final_wt["reviewer"]
    assert compute_overall_stats(board)["runs"] == 1
