import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from factory.board import list_orders, move_order, save_telemetry, stage_dir
from factory.lead_dev import save_drafts
from factory.queue_lock import save_auto_checkpoint
from factory.recovery import apply_recovery_to_order, build_recovery_prompt
from factory.runner import run_work_order
from factory.schemas import (
    OrderTelemetry,
    ReviewResult,
    SliceStatus,
    WorkOrder,
    WorkOrderSlice,
)
from factory.telemetry import append_turn_log
from factory.ui_checkpoints import post_revert_order


def _init_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "app.py").write_text("print('hi')\n", encoding="utf-8")
    for cmd in (
        ["git", "init", "-b", "main"], ["git", "config", "user.email", "test@example.com"],
        ["git", "config", "user.name", "Test"], ["git", "add", "."], ["git", "commit", "-m", "init"],
    ):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)
    return repo


def _write_order(board: Path, wo: WorkOrder) -> None:
    folder = stage_dir(board, wo.status)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{wo.id}.json").write_text(wo.model_dump_json(indent=2), encoding="utf-8")


def test_recovery_inserts_slice_next_and_moves_to_draft(tmp_path: Path) -> None:
    board, repo = tmp_path / "board", tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("print('hi')\n", encoding="utf-8")
    wo = WorkOrder(
        id="WO-20261209-001-demo", title="Demo", goal="Build demo", status="failed",
        slices=[
            WorkOrderSlice(id="S1", title="Core", goal="Build core", status="complete"),
            WorkOrderSlice(
                id="S2", title="Deps", goal="Update package.json",
                target_files=["package.json"], acceptance_tests=["jq . package.json"], status="failed",
            ),
            WorkOrderSlice(id="S3", title="Polish", goal="Polish UI", status="pending"),
        ],
    )
    _write_order(board, wo)

    prompt = build_recovery_prompt(wo, wo.slices[1], "jq test not run", "REPO TREE")
    assert "Core" in prompt and "jq test not run" in prompt

    fake_llm = lambda _p, _m: (
        '{"slices": [{"title": "Verify package.json with jq", "goal": "Run jq checks", '
        '"target_files": ["package.json"], "acceptance_tests": ["jq . package.json"]}]}'
    )
    res = apply_recovery_to_order(board, wo.id, repo, "jq test not run", llm_fn=fake_llm)
    assert res["stage"] == "draft" and res["recovery_attempts"] == 1
    assert res["added_slices"] == ["Verify package.json with jq"]

    draft_path = stage_dir(board, "draft") / f"{wo.id}.json"
    assert draft_path.is_file()
    updated = WorkOrder.model_validate_json(draft_path.read_text(encoding="utf-8"))
    assert [s.status for s in updated.slices] == ["complete", "superseded", "pending", "pending"]
    assert [s.title for s in updated.slices] == ["Core", "Deps", "Verify package.json with jq", "Polish"]


def test_run_work_order_halts_immediately_after_auto_recovery(tmp_path: Path) -> None:
    repo, board, ds = _init_repo(tmp_path / "repo"), tmp_path / "board", tmp_path / "datasets" / "work_orders.jsonl"
    order = WorkOrder(
        id="WO-20261210-001-halt", title="Halt On Recovery", goal="Stop before later slices",
        slices=[
            WorkOrderSlice(id="S1", title="Core", goal="Done", status="complete"),
            WorkOrderSlice(id="S2", title="Deps", goal="Install deps", status="pending"),
            WorkOrderSlice(id="S3", title="Polish", goal="Polish UI", status="pending"),
        ],
    )
    save_drafts([order], board / "drafts")
    queued = move_order(board, order.id, "draft", "queue")
    seen_prompts: list[str] = []

    def fake_coder(prompt: str, _root: Path) -> tuple[int, str]:
        seen_prompts.append(prompt)
        return 0, "attempted slice"

    fake_llm = lambda _p, _m: (
        '{"slices": [{"title": "Fix Deps", "goal": "Repair deps", '
        '"target_files": ["app.py"], "acceptance_tests": ["pytest"]}]}'
    )
    with patch("factory.recovery._call_llm", side_effect=fake_llm):
        tel = run_work_order(
            queued, repo, board, dataset_path=ds, max_loops=1, wake_body_box=False,
            coder_fn=fake_coder, gate_fn=lambda _r: (False, True, False, "ruff failed"),
        )

    assert tel.turns == 1 and len(seen_prompts) == 1 and "[2/3: Deps]" in seen_prompts[0]
    assert not any(list_orders(board, st) for st in ("in_progress", "review", "failed", "draft"))
    queued_orders = list_orders(board, "queue")
    assert len(queued_orders) == 1 and queued_orders[0].recovery_attempts == 1
    assert [s.status for s in queued_orders[0].slices] == ["complete", "superseded", "pending", "pending"]
    assert [s.title for s in queued_orders[0].slices] == ["Core", "Deps", "Fix Deps", "Polish"]


def test_run_work_order_halts_and_recovers_from_review_stage(tmp_path: Path) -> None:
    repo, board, ds = _init_repo(tmp_path / "repo"), tmp_path / "board", tmp_path / "datasets" / "work_orders.jsonl"
    order = WorkOrder(
        id="WO-20261210-002-rev", title="Review Fail Recovery", goal="Recover from review stage",
        slices=[
            WorkOrderSlice(id="S1", title="Core", goal="Done", status="complete"),
            WorkOrderSlice(id="S2", title="API", goal="Add API", status="pending"),
            WorkOrderSlice(id="S3", title="Docs", goal="Add docs", status="pending"),
        ],
    )
    save_auto_checkpoint(board, False)
    save_drafts([order], board / "drafts")
    queued = move_order(board, order.id, "draft", "queue")
    seen_prompts: list[str] = []

    def fake_coder(prompt: str, root: Path) -> tuple[int, str]:
        seen_prompts.append(prompt)
        (root / "app.py").write_text("print('v2')\n", encoding="utf-8")
        return 0, "edited"

    fake_llm = lambda _p, _m: (
        '{"slices": [{"title": "Fix API", "goal": "Address review", '
        '"target_files": ["app.py"], "acceptance_tests": ["pytest"]}]}'
    )
    with patch("factory.recovery._call_llm", side_effect=fake_llm):
        tel = run_work_order(
            queued, repo, board, dataset_path=ds, max_loops=1, wake_body_box=False,
            coder_fn=fake_coder, gate_fn=lambda _r: (True, False, False, "ok"),
            review_fn=lambda _o, _d, _g: ReviewResult(
                verdict="REJECT", score=40, summary="Missing validation", issues=["Add check"]
            ),
        )

    assert tel.turns == 1 and len(seen_prompts) == 1 and "[2/3: API]" in seen_prompts[0]
    assert not any(list_orders(board, st) for st in ("in_progress", "review", "failed"))
    drafts = list_orders(board, "draft")
    assert len(drafts) == 1
    assert [s.status for s in drafts[0].slices] == ["complete", "superseded", "pending", "pending"]
    assert [s.title for s in drafts[0].slices] == ["Core", "API", "Fix API", "Docs"]


@pytest.mark.parametrize("rec_status", ["pending", "complete"])
def test_revert_prunes_recovery_slices_and_resets_order(tmp_path: Path, rec_status: SliceStatus) -> None:
    repo, board = _init_repo(tmp_path / "repo"), tmp_path / "board"
    wo = WorkOrder(
        id="WO-20261212-001-rec", title="Recovered Order", goal="Revert cleanly",
        status="failed", recovery_attempts=2,
        slices=[
            WorkOrderSlice(id="S1", title="Core", goal="Core", status="complete", tokens=300),
            WorkOrderSlice(id="S2", title="API", goal="API", status="superseded", tokens=150),
            WorkOrderSlice(id="REC-1", title="Fix API", goal="Repair API", status=rec_status, tokens=120),
            WorkOrderSlice(id="REC-1-2", title="Verify API", goal="Check API", status="pending", tokens=40),
            WorkOrderSlice(id="S3", title="Docs", goal="Docs", status="pending", tokens=0),
        ],
    )
    _write_order(board, wo)
    save_telemetry(board, OrderTelemetry(order_id=wo.id, model="local-qwen36-moe-abliterated", score=55))
    append_turn_log(board, wo.id, "reviewer", "reject", "Needs clean retry")
    subprocess.run(["git", "checkout", "-b", f"wo/{wo.id}"], cwd=repo, check=True, capture_output=True)

    res = post_revert_order({"order_id": wo.id}, repo, board)
    assert res["to_stage"] == "draft" and res["git_reverted"] == f"wo/{wo.id}"
    assert Path(res["archived_attempt"]).is_file()
    assert Path(res["archived_attempt"]).parent == board / "meta" / "attempts"
    updated = WorkOrder.model_validate_json((stage_dir(board, "draft") / f"{wo.id}.json").read_text(encoding="utf-8"))
    assert updated.recovery_attempts == 0 and res["order"]["recovery_attempts"] == 0
    assert [s.id for s in updated.slices] == ["S1", "S2", "S3"]
    assert not any(s.id.startswith("REC-") for s in updated.slices)
    assert [(s.status, s.tokens) for s in updated.slices] == [("pending", 0), ("pending", 0), ("pending", 0)]


def test_revert_normal_order_without_recovery_slices(tmp_path: Path) -> None:
    repo, board = _init_repo(tmp_path / "repo"), tmp_path / "board"
    wo = WorkOrder(
        id="WO-20261212-002-norm", title="Normal Order", goal="Revert normally", status="review",
        slices=[
            WorkOrderSlice(id="S1", title="Core", goal="Core", status="complete", tokens=400),
            WorkOrderSlice(id="S2", title="API", goal="API", status="failed", tokens=180),
            WorkOrderSlice(id="S3", title="UI", goal="UI", status="in_progress", tokens=90),
            WorkOrderSlice(id="S4", title="Docs", goal="Docs", status="pending", tokens=0),
        ],
    )
    _write_order(board, wo)
    res = post_revert_order({"order_id": wo.id}, repo, board)
    assert res["to_stage"] == "draft"
    updated = WorkOrder.model_validate_json((stage_dir(board, "draft") / f"{wo.id}.json").read_text(encoding="utf-8"))
    assert updated.recovery_attempts == 0
    assert [s.id for s in updated.slices] == ["S1", "S2", "S3", "S4"]
    assert [(s.status, s.tokens) for s in updated.slices] == [("pending", 0)] * 4
