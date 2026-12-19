"""Offline unit tests for ongoing Work Order timer (started_at / completed_at) propagation."""

from __future__ import annotations

import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from factory.board import list_orders, move_order
from factory.lead_dev import LeadDevPlan
from factory.queue_lock import save_auto_checkpoint
from factory.runner import run_work_order
from factory.schemas import ReviewResult, WorkOrder
from factory.scroll_stamp import stamp_to_cauldron
from factory.ui_state import build_state_payload, get_slicing_jobs


def _init_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@local.test"], cwd=repo, check=True)
    (repo / "README.md").write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    return repo


def test_started_at_propagates_from_lead_dev_slicing_to_work_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slicing_started: list[str] = []

    def _fake_plan(*_: Any, **__: Any) -> LeadDevPlan:
        jobs = get_slicing_jobs()
        assert len(jobs) == 1
        slicing_started.append(jobs[0]["started_at"])
        return LeadDevPlan(
            status="ready", work_orders=[WorkOrder(id="WO-S1", title="Slice 1", goal="Implement", target_files=["app.py"])],
        )

    monkeypatch.setattr("factory.lead_dev.plan_spec", _fake_plan)
    res = stamp_to_cauldron("Timer Test", "## Goal\nBuild timer.", project="general", board_root=tmp_path, use_lead_dev=True)
    assert res["sliced"] is True
    stamped = WorkOrder.model_validate_json(Path(res["path"]).read_text(encoding="utf-8"))
    assert stamped.started_at is not None
    assert stamped.completed_at is None
    assert stamped.started_at == datetime.fromisoformat(slicing_started[0])


def test_started_at_carried_through_runner_and_completed_at_set_on_finish(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    board = tmp_path / "board"
    save_auto_checkpoint(board, False)
    res = stamp_to_cauldron("Run Timer", "Add app.py", project="general", board_root=board)
    draft = list_orders(board, "draft")[0]
    assert draft.started_at is not None
    orig_start = draft.started_at

    queued = move_order(board, draft.id, "draft", "queue")
    assert queued.started_at == orig_start
    assert queued.completed_at is None

    def _fake_coder(_prompt: str, cwd: Path) -> tuple[int, str]:
        (cwd / "app.py").write_text("x = 1\n", encoding="utf-8")
        return 0, "done"

    run_work_order(
        queued, repo, board, dataset_path=tmp_path / "ds.jsonl", wake_body_box=False,
        coder_fn=_fake_coder, gate_fn=lambda _: (True, False, False, "ok"),
        review_fn=lambda *_: ReviewResult(verdict="APPROVE", score=95, summary="Clean"),
    )

    completed = list_orders(board, "complete")[0]
    assert completed.id == res["order_id"]
    assert completed.started_at == orig_start
    assert completed.completed_at is not None
    assert completed.completed_at >= orig_start

    state = build_state_payload(repo, board)
    serialized = state["orders"]["complete"][0]
    assert serialized["started_at"] is not None
    assert serialized["completed_at"] is not None

    saved = move_order(board, completed.id, "complete", "saved")
    assert saved.started_at == orig_start
    assert saved.completed_at == completed.completed_at


def test_completed_at_set_on_failed_run(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    board = tmp_path / "board"
    stamp_to_cauldron("Fail Timer", "Break gates", project="general", board_root=board)
    draft = list_orders(board, "draft")[0]
    queued = move_order(board, draft.id, "draft", "queue")

    run_work_order(
        queued, repo, board, dataset_path=tmp_path / "ds.jsonl", max_loops=1, wake_body_box=False,
        coder_fn=lambda _p, _cwd: (0, "noop"), gate_fn=lambda _: (False, True, False, "ruff error"),
        review_fn=lambda *_: ReviewResult(verdict="REJECT", score=10, summary="No"),
    )

    failed = list_orders(board, "failed")[0]
    assert failed.started_at == draft.started_at
    assert failed.completed_at is not None
    assert failed.completed_at >= failed.started_at
    assert failed.active_since is None


def test_legacy_work_order_json_defaults_active_timer_fields() -> None:
    wo = WorkOrder.model_validate_json('{"id":"WO-OLD","title":"Legacy","goal":"Keep working"}')
    assert wo.active_seconds == 0.0
    assert wo.active_since is None


def test_active_seconds_accumulates_only_during_worker_turns_and_pauses_in_draft_queue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _init_repo(tmp_path / "repo")
    board = tmp_path / "board"
    clock = [1000.0]
    monkeypatch.setattr("time.time", lambda: clock[0])

    def _fake_plan(*_: Any, **__: Any) -> LeadDevPlan:
        clock[0] += 12.5  # Lead Dev slices for 12.5s
        return LeadDevPlan(
            status="ready", work_orders=[WorkOrder(id="WO-S1", title="Slice 1", goal="Code", target_files=["app.py"])],
        )

    monkeypatch.setattr("factory.lead_dev.plan_spec", _fake_plan)
    res = stamp_to_cauldron("Active Timer", "Build feature", project="general", board_root=board, use_lead_dev=True)
    draft = WorkOrder.model_validate_json(Path(res["path"]).read_text(encoding="utf-8"))
    assert draft.active_seconds == pytest.approx(12.5)
    assert draft.active_since is None

    clock[0] += 300.0  # Sits idle in Drafts for 5 minutes
    queued = move_order(board, draft.id, "draft", "queue")
    assert queued.active_seconds == pytest.approx(12.5)
    assert queued.active_since is None

    clock[0] += 600.0  # Sits idle in Queue for 10 minutes
    seen_active_since: list[float | None] = []

    def _fake_coder(_prompt: str, cwd: Path) -> tuple[int, str]:
        live = list_orders(board, "in_progress")[0]
        seen_active_since.append(live.active_since)
        clock[0] += 20.0  # Coder runs for 20s
        (cwd / "app.py").write_text("x = 2\n", encoding="utf-8")
        return 0, "coded"

    def _fake_review(*_: Any) -> ReviewResult:
        live = list_orders(board, "review")[0]
        seen_active_since.append(live.active_since)
        clock[0] += 7.5  # Reviewer runs for 7.5s
        return ReviewResult(verdict="APPROVE", score=95, summary="Great")

    run_work_order(
        queued, repo, board, dataset_path=tmp_path / "ds.jsonl", wake_body_box=False,
        coder_fn=_fake_coder, gate_fn=lambda _: (True, False, False, "ok"), review_fn=_fake_review,
    )

    assert all(ts is not None for ts in seen_active_since)
    done = list_orders(board, "saved")[0]
    assert done.active_since is None
    assert done.active_seconds == pytest.approx(40.0)  # 12.5 + 20.0 + 7.5 (idle 900s excluded)


def test_active_timer_pauses_on_hero_pause_and_revert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory.ui_checkpoints import post_revert_order
    from factory.ui_state import toggle_hero_in_the_loop

    repo = _init_repo(tmp_path / "repo")
    board = tmp_path / "board"
    clock = [2000.0]
    monkeypatch.setattr("time.time", lambda: clock[0])

    stamp_to_cauldron("Pause Revert", "Test pause", project="general", board_root=board)
    draft = list_orders(board, "draft")[0]
    queued = move_order(board, draft.id, "draft", "queue")
    active = move_order(board, queued.id, "queue", "in_progress").start_active_timer()
    (board / "in_progress" / f"{active.id}.json").write_text(active.model_dump_json(indent=2), encoding="utf-8")

    clock[0] += 15.0
    assert toggle_hero_in_the_loop(board) is True
    paused_wo = list_orders(board, "in_progress")[0]
    assert paused_wo.active_since is None
    assert paused_wo.active_seconds == pytest.approx(15.0)

    # Resume active timer, advance 5s, then revert to Drafts
    resumed = paused_wo.start_active_timer()
    (board / "in_progress" / f"{resumed.id}.json").write_text(resumed.model_dump_json(indent=2), encoding="utf-8")
    clock[0] += 5.0
    reverted = post_revert_order({"order_id": resumed.id}, repo, board)["order"]
    assert reverted["active_since"] is None
    assert reverted["active_seconds"] == pytest.approx(20.0)
