"""Wave 5.2 unit tests: per-project serial lock, JIT Lead Dev slicing, and auto-checkpoint."""

from __future__ import annotations

import json
import subprocess
from http import HTTPStatus
from pathlib import Path
from typing import Any

import pytest

from factory import blueprint as bp_mod
from factory import notebooks as nb_store
from factory import projects as projects_mod
from factory import queue_lock, scroll_api
from factory.board import list_orders, move_order
from factory.lead_dev import LeadDevPlan, save_drafts
from factory.runner import process_next_queued, run_work_order
from factory.schemas import ReviewResult, WorkOrder
from factory.ui_routes import dispatch_post
from factory.ui_state import build_state_payload


def _init_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    for cmd in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.email", "t@local.test"],
        ["git", "config", "user.name", "Test"],
        ["git", "add", "."],
        ["git", "commit", "-m", "init"],
    ):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)
    return repo


def _patch_roots(monkeypatch: pytest.MonkeyPatch, nb_root: Path, proj_root: Path) -> None:
    orig_res, orig_ens = projects_mod.resolve_project_dir, projects_mod.ensure_project_dir
    monkeypatch.setattr("factory.notebooks.DEFAULT_ROOT", nb_root)
    monkeypatch.setattr("factory.projects.DEFAULT_PROJECTS_ROOT", proj_root)
    for mod in ("factory.projects", "factory.scroll_api", "factory.scroll_stamp", "factory.runner", "factory.ui_state"):
        if hasattr(__import__(mod, fromlist=["ensure_project_dir"]), "ensure_project_dir"):
            monkeypatch.setattr(f"{mod}.ensure_project_dir", lambda s, projects_root=proj_root: orig_ens(s, projects_root=projects_root))
    for mod in ("factory.projects", "factory.scroll_api", "factory.blueprint_handoff"):
        if hasattr(__import__(mod, fromlist=["resolve_project_dir"]), "resolve_project_dir"):
            monkeypatch.setattr(f"{mod}.resolve_project_dir", lambda s, projects_root=proj_root: orig_res(s, projects_root=projects_root))


def _approved_kwargs(ds: Path, val: int) -> dict[str, Any]:
    return {
        "dataset_path": ds,
        "wake_body_box": False,
        "coder_fn": lambda _p, r: ((r / "app.py").write_text(f"x = {val}\n", encoding="utf-8") and (0, "ok")),
        "gate_fn": lambda _r: (True, False, False, "ok"),
        "review_fn": lambda *_: ReviewResult(verdict="APPROVE", score=95, summary="ok"),
    }


def test_serial_queue_lock_skips_blocked_project_and_parks_on_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nb_root, proj_root, board = tmp_path / "nb", tmp_path / "projects", tmp_path / "board"
    _patch_roots(monkeypatch, nb_root, proj_root)
    _init_repo(proj_root / "proj-a")
    _init_repo(proj_root / "proj-b")

    wo_a1 = WorkOrder(id="WO-A1", title="A1 running", project="proj-a", goal="Edit A", status="in_progress")
    wo_a2 = WorkOrder(id="WO-A2", title="A2 queued", project="proj-a", goal="Edit A2", priority=10, status="draft")
    wo_b1 = WorkOrder(id="WO-B1", title="B1 queued", project="proj-b", goal="Edit B1", priority=1, status="draft")
    (board / "in_progress").mkdir(parents=True, exist_ok=True)
    (board / "in_progress" / "WO-A1.json").write_text(wo_a1.model_dump_json(indent=2), encoding="utf-8")
    save_drafts([wo_a2, wo_b1], board / "drafts")
    move_order(board, "WO-A2", "draft", "queue")
    move_order(board, "WO-B1", "draft", "queue")

    assert queue_lock.find_project_blocker(board, "proj-a") == {"order_id": "WO-A1", "stage": "in_progress"}
    assert queue_lock.find_project_blocker(board, "proj-b") is None

    by_id = {w["id"]: w for w in build_state_payload(tmp_path / "repo", board)["orders"]["queue"]}
    assert by_id["WO-A2"]["blocked_by"] == {"order_id": "WO-A1", "stage": "in_progress"}
    assert by_id["WO-B1"]["blocked_by"] is None

    tel = process_next_queued(tmp_path / "repo", board, **_approved_kwargs(tmp_path / "ds.jsonl", 2))
    assert tel is not None and tel.order_id == "WO-B1"
    assert [w.id for w in list_orders(board, "queue")] == ["WO-A2"]

    move_order(board, "WO-A1", "in_progress", "failed")
    assert build_state_payload(tmp_path / "repo", board)["orders"]["queue"][0]["blocked_by"] == {
        "order_id": "WO-A1", "stage": "failed",
    }
    assert process_next_queued(tmp_path / "repo", board, wake_body_box=False) is None


def test_jit_pending_slice_enqueue_resolution_and_failure_logging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nb_root, proj_root, board = tmp_path / "nb", tmp_path / "projects", tmp_path / "board"
    _patch_roots(monkeypatch, nb_root, proj_root)
    nb_store.ensure_bucket(nb_root, "jit-app", kind="project", projects_root=proj_root)
    pdir = _init_repo(proj_root / "jit-app")
    bp_mod.save_blueprint(nb_root, "jit-app", {"slots": {"stack_profile": "python-cli"}, "libraries": ["pytest"]}, user_edit=True, projects_root=proj_root)

    plan_calls: list[tuple[str, Path, list[str]]] = []

    def _fake_plan(spec_md: str, repo: Path, **kw: Any) -> LeadDevPlan:
        plan_calls.append((spec_md, repo, list(kw.get("libraries") or [])))
        return LeadDevPlan(status="ready", work_orders=[
            WorkOrder(id="WO-S1", title="Fresh JIT Slice", goal="Update app.py", target_files=["app.py"]),
        ])

    monkeypatch.setattr("factory.lead_dev.plan_spec", _fake_plan)

    r1 = scroll_api.handle_scroll_post(
        "/api/scroll/build-reply", {"notebook": "jit-app", "content": "Add greeting helper", "as_draft": False},
        notebooks_root=nb_root, board_root=board,
    )
    assert r1 is not None and r1[1] == HTTPStatus.OK and r1[0]["pending_slice"] is False and len(plan_calls) == 1

    r2 = scroll_api.handle_scroll_post(
        "/api/scroll/build-reply", {"notebook": "jit-app", "content": "Add farewell helper", "as_draft": False},
        notebooks_root=nb_root, board_root=board,
    )
    assert r2 is not None and r2[1] == HTTPStatus.OK and r2[0]["pending_slice"] is True and r2[0]["queued"] is True
    assert len(plan_calls) == 1
    jit_id = r2[0]["order_id"]
    jit_wo = next(w for w in list_orders(board, "queue") if w.id == jit_id)
    assert jit_wo.pending_slice is True and jit_wo.slices == [] and "Add farewell helper" in jit_wo.raw_request

    r3 = scroll_api.handle_scroll_post(
        "/api/scroll/stamp",
        {"title": "Tweak spacing", "spec": "Add 8px padding", "notebook": "jit-app", "is_quick_fix": True, "auto_start": True},
        notebooks_root=nb_root, board_root=board,
    )
    assert r3 is not None and r3[1] == HTTPStatus.OK and r3[0]["pending_slice"] is True and len(plan_calls) == 1

    (pdir / "fresh_from_prev.py").write_text("PREV = 1\n", encoding="utf-8")
    tel = run_work_order(jit_wo, pdir, board, **_approved_kwargs(tmp_path / "ds.jsonl", 9))
    assert tel.outcome == "good" and len(plan_calls) == 2
    assert "fresh_from_prev.py" in plan_calls[1][0] and plan_calls[1][2] == ["pytest"]
    saved_jit = next(w for w in list_orders(board, "saved") if w.id == jit_id)
    assert saved_jit.pending_slice is False and len(saved_jit.slices) == 1 and saved_jit.slices[0].title == "Fresh JIT Slice"

    bad_wo = WorkOrder(id="WO-JIT-BAD", title="Bad JIT", project="jit-app", goal="Fail", raw_request="Fail", pending_slice=True, status="draft")
    save_drafts([bad_wo], board / "drafts")
    bad_q = move_order(board, "WO-JIT-BAD", "draft", "queue")
    monkeypatch.setattr("factory.lead_dev.plan_spec", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("planner offline")))
    run_work_order(bad_q, pdir, board, dataset_path=tmp_path / "ds.jsonl", wake_body_box=False)
    assert any(w.id == "WO-JIT-BAD" for w in list_orders(board, "failed"))
    logs = [json.loads(ln) for ln in (board / "meta" / "WO-JIT-BAD_log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(e["role"] == "lead_dev" and "planner offline" in e["summary"] for e in logs)


def test_auto_checkpoint_toggle_api_and_wakes_next_queued_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nb_root, proj_root, board = tmp_path / "nb", tmp_path / "projects", tmp_path / "board"
    _patch_roots(monkeypatch, nb_root, proj_root)
    nb_store.ensure_bucket(nb_root, "auto-app", kind="project", projects_root=proj_root)
    pdir = _init_repo(proj_root / "auto-app")
    bp_mod.save_blueprint(
        nb_root, "auto-app", {"upcoming_phases": [{"title": "Export CSV", "summary": "Download rows"}]},
        user_edit=True, projects_root=proj_root,
    )

    assert queue_lock.load_auto_checkpoint(board) is True
    off_res, off_st = dispatch_post("/api/auto-checkpoint", {"enabled": False}, pdir, board)
    assert off_st == HTTPStatus.OK and off_res == {"auto_checkpoint": False} and queue_lock.load_auto_checkpoint(board) is False

    save_drafts([WorkOrder(id="WO-M1", title="Manual Save", project="auto-app", goal="Edit", target_files=["app.py"])], board / "drafts")
    run_work_order(move_order(board, "WO-M1", "draft", "queue"), pdir, board, **_approved_kwargs(tmp_path / "ds.jsonl", 2))
    assert [w.id for w in list_orders(board, "complete")] == ["WO-M1"]

    on_res, on_st = dispatch_post("/api/auto-checkpoint", {"enabled": True}, pdir, board)
    assert on_st == HTTPStatus.OK and on_res == {"auto_checkpoint": True}
    move_order(board, "WO-M1", "complete", "saved")
    subprocess.run(["git", "checkout", "main"], cwd=pdir, check=True, capture_output=True)

    save_drafts([
        WorkOrder(id="WO-A1", title="Export CSV", project="auto-app", goal="CSV", target_files=["app.py"]),
        WorkOrder(id="WO-A2", title="Follow-up", project="auto-app", goal="More", target_files=["app.py"]),
    ], board / "drafts")
    move_order(board, "WO-A1", "draft", "queue")
    move_order(board, "WO-A2", "draft", "queue")

    t1 = process_next_queued(pdir, board, **_approved_kwargs(tmp_path / "ds.jsonl", 3))
    assert t1 is not None and t1.order_id == "WO-A1" and queue_lock.find_project_blocker(board, "auto-app") is None
    assert bp_mod.load_blueprint(nb_root, "auto-app", projects_root=proj_root)["upcoming_phases"] == []
    logs = [json.loads(ln) for ln in (board / "meta" / "WO-A1_log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(e["role"] == "system" and e["action"] == "auto_checkpoint" for e in logs)

    t2 = process_next_queued(pdir, board, **_approved_kwargs(tmp_path / "ds.jsonl", 4))
    assert t2 is not None and t2.order_id == "WO-A2"
    assert queue_lock.save_auto_checkpoint(board, True) is True
