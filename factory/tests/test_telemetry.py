"""Offline unit tests for 3-worker telemetry, outcome scoring, and pause control."""

import json
import subprocess
from pathlib import Path

from factory.board import move_order
from factory.lead_dev import save_drafts
from factory.run_helpers import format_slice_label
from factory.runner import run_work_order
from factory.schemas import ReviewResult, WorkOrder, WorkOrderSlice
from factory.telemetry import (
    append_turn_log,
    classify_outcome,
    compute_scope_drift,
    format_lesson_chunks,
    is_paused,
)


def test_classify_outcome_good_bad_and_ambiguous() -> None:
    assert classify_outcome("APPROVE", 95) == ("good", 0.95)
    assert classify_outcome("APPROVE", 90, review_loops=2)[0] == "ambiguous"
    assert classify_outcome("APPROVE", 90, steering_count=1)[0] == "ambiguous"
    assert classify_outcome("REJECT", 60)[0] == "bad"
    assert classify_outcome("APPROVE", 95, reverted=True)[0] == "bad"


def test_compute_scope_drift_normalizes_paths() -> None:
    planned = ["./factory/runner.py", "factory/tests/test_runner.py"]
    touched = ["factory/runner.py", "factory/extra.py", "README.md"]
    assert compute_scope_drift(planned, touched) == 2
    assert compute_scope_drift([], touched) == 0


def test_pause_flag_turn_log_and_lesson_chunks(tmp_path: Path) -> None:
    assert is_paused(tmp_path) is False
    pause_file = tmp_path / "meta" / "PAUSE"
    pause_file.parent.mkdir(parents=True, exist_ok=True)
    pause_file.touch()
    assert is_paused(tmp_path) is True

    fake_key = "AIza" + "D" * 24
    log_path = append_turn_log(
        tmp_path,
        "WO-010",
        "coder",
        "edit",
        f"Updated config without {fake_key}",
        {"turns": 1},
    )
    row = json.loads(log_path.read_text(encoding="utf-8").strip())
    assert row["role"] == "coder"
    assert fake_key not in row["summary"]
    assert "[REDACTED_API_KEY]" in row["summary"]

    order = WorkOrder(id="WO-010", title="Test", goal="Verify chunks")
    review = ReviewResult(
        verdict="APPROVE",
        score=92,
        summary="Clean",
        lesson_learned=[f"Never hardcode {fake_key} in tests."],
    )
    chunks = format_lesson_chunks(order, review, "good", 0.92, model="huihui-35b")
    assert len(chunks) == 1
    assert "[GOOD | weight=0.92 | order=WO-010 | score=92 | model=huihui-35b]" in chunks[0]
    assert fake_key not in chunks[0]


def test_append_turn_log_persists_slice_and_tokens_and_slice_formatter(tmp_path: Path) -> None:
    wo = WorkOrder(
        id="WO-SLICE",
        title="Multi-slice",
        goal="Build web app",
        slices=[
            WorkOrderSlice(id="S1", title="HTML", goal="g1", target_files=["src/index.html"]),
            WorkOrderSlice(id="S2", title="Runner", goal="g2", target_files=["src/runner.js"]),
            WorkOrderSlice(id="S3", title="Docs Only", goal="g3", target_files=[]),
        ],
    )
    assert format_slice_label(wo, None) is None
    assert format_slice_label(wo, 1) == "2/3 · runner.js"
    assert format_slice_label(wo, 2) == "3/3 · Docs Only"

    p1 = append_turn_log(
        tmp_path, "WO-SLICE", "coder", "run", "Built runner",
        {"turns": 1}, slice_label="2/3 · runner.js", tokens=3800,
    )
    append_turn_log(tmp_path, "WO-SLICE", "system", "warmup", "Waiting")
    rows = [json.loads(line) for line in p1.read_text(encoding="utf-8").splitlines()]
    assert rows[0]["timestamp"] and rows[0]["slice"] == "2/3 · runner.js" and rows[0]["tokens"] == 3800
    assert rows[1]["timestamp"] and rows[1]["slice"] is None and rows[1]["tokens"] == 0


def test_runner_threads_slice_and_tokens_into_turn_logs(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    for cmd in (
        ["git", "init", "-b", "main"], ["git", "config", "user.email", "t@local.test"],
        ["git", "config", "user.name", "Test"], ["git", "add", "."], ["git", "commit", "-m", "init"],
    ):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)

    board = tmp_path / "board"
    order = WorkOrder(
        id="WO-LOG-META",
        title="Sliced Logging",
        goal="Log slice and tokens",
        slices=[
            WorkOrderSlice(id="S1", title="Core", goal="Edit app", target_files=["app.py"]),
            WorkOrderSlice(id="S2", title="Polish", goal="Polish app", target_files=["app.py"]),
        ],
    )
    save_drafts([order], board / "drafts")
    queued = move_order(board, order.id, "draft", "queue")
    gates = iter([(False, False, True, "pytest failed"), (True, False, False, "ok"), (True, False, False, "ok")])

    def fake_coder(_prompt: str, root: Path) -> tuple[int, str]:
        with (root / "app.py").open("a", encoding="utf-8") as fh:
            fh.write("# step\n")
        return 0, "edited app.py"

    run_work_order(
        queued, repo, board, dataset_path=tmp_path / "ds.jsonl", wake_body_box=False,
        coder_fn=fake_coder, gate_fn=lambda _r: next(gates),
        review_fn=lambda *_: ReviewResult(
            verdict="APPROVE", score=95, summary="Looks clean",
            lesson_learned=["Keep logs attributed"], tokens_used=450,
        ),
    )
    log_path = board / "meta" / "WO-LOG-META_log.jsonl"
    rows = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    by_action = {(r["role"], r["action"], r["slice"]): r for r in rows}

    assert by_action[("system", "slice", "1/2 · app.py")]["tokens"] == 0
    assert by_action[("system", "gate_fail", "1/2 · app.py")]["tokens"] == 0
    assert by_action[("coder", "run", "1/2 · app.py")]["tokens"] > 0
    assert by_action[("reviewer", "approve", "1/2 · app.py")]["tokens"] == 450
    assert by_action[("reviewer", "approve", "2/2 · app.py")]["tokens"] == 450
    assert by_action[("system", "lessons", None)]["tokens"] == 0
