"""Unit tests for repeat-phase spec diff fallback, Quick Fix phase safety, and WO Trash Bin."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from pathlib import Path
from typing import Any

import pytest

from factory import blueprint as bp_mod
from factory import git_ops
from factory import notebooks as nb_store
from factory import projects as projects_mod
from factory.board import delete_order, save_telemetry
from factory.lead_dev import LeadDevPlan, save_drafts
from factory.projects import ensure_project_dir, is_repo_state_only_diff
from factory.schemas import OrderTelemetry, WorkOrder
from factory.scroll_stamp import stamp_to_cauldron
from factory.telemetry import append_turn_log
from factory.trash import list_trash, prune_trash, purge_order, restore_order
from factory.ui_checkpoints import post_save_checkpoint
from factory.ui_routes import dispatch_get, dispatch_post


def _patch_project_roots(monkeypatch: pytest.MonkeyPatch, nb_root: Path, proj_root: Path) -> None:
    orig_res, orig_ens = projects_mod.resolve_project_dir, projects_mod.ensure_project_dir
    monkeypatch.setattr("factory.notebooks.DEFAULT_ROOT", nb_root)
    monkeypatch.setattr("factory.projects.DEFAULT_PROJECTS_ROOT", proj_root)
    for mod in ("factory.projects", "factory.blueprint_handoff", "factory.trash"):
        monkeypatch.setattr(f"{mod}.resolve_project_dir", lambda s, projects_root=proj_root: orig_res(s, projects_root=projects_root))
    for mod in ("factory.projects", "factory.scroll_stamp", "factory.ui_state"):
        monkeypatch.setattr(f"{mod}.ensure_project_dir", lambda s, projects_root=proj_root: orig_ens(s, projects_root=projects_root))


def _make_blueprint_spec(repo_state: str, core_goal: str = "Build Phase 1 dashboard") -> str:
    return (
        "# demo — Phase 1 Blueprint Specification\n\n"
        f"## 1. Context & Repo State\n{repo_state}\n\n"
        "## 2. Stack Profile\n- Profile: `web-static`\n\n"
        f"## 3. Core Goal & Interactions\n{core_goal}\n\n"
        "## 4. Data, Libraries & Boundaries\nVanilla JS.\n"
    )


def test_repo_state_only_diff_falls_back_to_full_spec(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert is_repo_state_only_diff("") is True and is_repo_state_only_diff("   \n") is True
    header_diff = (
        "@@ -1,6 +1,6 @@\n # demo — Phase 1 Blueprint Specification\n \n ## 1. Context & Repo State\n"
        "-Recent commits: - aaa111 init\n+Recent commits: - bbb222 quickfix\n \n ## 2. Stack Profile\n"
    )
    assert is_repo_state_only_diff(header_diff) is True
    goal_diff = "@@ -6,4 +6,5 @@\n ## 2. Stack Profile\n - Profile: `web-static`\n \n ## 3. Core Goal & Interactions\n+Add export CSV button\n"
    assert is_repo_state_only_diff(goal_diff) is False

    board, projects = tmp_path / "board", tmp_path / "projects"
    captured: list[str] = []

    def _fake_plan(spec_text: str, *_a: Any, **_k: Any) -> LeadDevPlan:
        captured.append(spec_text)
        return LeadDevPlan(status="ready", work_orders=[WorkOrder(id="WO-1", title="S1", goal="Build", target_files=["app.js"])])

    monkeypatch.setattr("factory.lead_dev.plan_spec", _fake_plan)
    monkeypatch.setattr("factory.scroll_stamp.ensure_project_dir", lambda slug: ensure_project_dir(slug, projects_root=projects))

    long_state_v1 = "\n".join(f"- file_{i}.js" for i in range(12)) + "\n- commit aaa111"
    long_state_v2 = "\n".join(f"- file_{i}.js" for i in range(12)) + "\n- commit bbb222"
    res1 = stamp_to_cauldron("Phase 1", _make_blueprint_spec(long_state_v1), project="demo", board_root=board, use_lead_dev=True)
    assert res1["spec_mode"] == "fresh"

    res2 = stamp_to_cauldron("Phase 1 Retry", _make_blueprint_spec(long_state_v2), project="demo", board_root=board, use_lead_dev=True)
    assert res2["spec_mode"] == "fresh"
    assert "## 3. Core Goal & Interactions\nBuild Phase 1 dashboard" in captured[-1]
    assert "git diff of PROJECT_SPEC.md" not in captured[-1]

    res3 = stamp_to_cauldron("Phase 1 Edit", _make_blueprint_spec(long_state_v2, "Build Phase 1 dashboard + dark mode"), project="demo", board_root=board, use_lead_dev=True)
    assert res3["spec_mode"] == "incremental"
    assert "## Spec Changes (git diff of PROJECT_SPEC.md)" in captured[-1]


def test_quick_fix_checkpoint_preserves_phase_and_core_goal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    nb_root, proj_root, board = tmp_path / "notebooks", tmp_path / "projects", tmp_path / "board"
    _patch_project_roots(monkeypatch, nb_root, proj_root)
    nb_store.ensure_bucket(nb_root, "qf-app", kind="project", projects_root=proj_root)
    pdir = ensure_project_dir("qf-app", projects_root=proj_root)
    nb_store.save_chat(nb_root, "qf-app", {"id": "c1", "title": "Main", "messages": [{"role": "user", "content": "hi"}]})

    bp_mod.save_blueprint(
        nb_root, "qf-app",
        {"slots": {"stack_profile": "web-static", "core_goal": "Keep active Phase 1 goal", "libraries_boundaries": "Vanilla JS"}},
        user_edit=True, projects_root=proj_root,
    )
    assert WorkOrder(id="WO-OLD", title="Legacy", goal="x").is_quick_fix is False

    stamped = stamp_to_cauldron("Fix button", "Adjust button color", project="qf-app", board_root=board, use_lead_dev=False, is_quick_fix=True)
    oid = stamped["order_id"]
    wo_path = board / "drafts" / f"{oid}.json"
    wo = WorkOrder.model_validate_json(wo_path.read_text(encoding="utf-8"))
    assert wo.is_quick_fix is True

    git_ops.create_work_branch(pdir, oid)
    (pdir / "index.html").write_text("<h1>Quick Fixed</h1>\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=pdir, check=True, capture_output=True)
    subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@t", "commit", "-m", "fix: button"], cwd=pdir, check=True, capture_output=True)
    (board / "complete").mkdir(parents=True, exist_ok=True)
    wo_path.replace(board / "complete" / f"{oid}.json")

    res = post_save_checkpoint({"order_id": oid}, pdir, board)
    assert res["status"] == "saved" and res["commit"] and "handoff" not in res
    bp_after = json.loads((nb_root / "qf-app" / "blueprint.json").read_text(encoding="utf-8"))
    assert bp_after["phase"] == 1 and bp_after["phase_history"] == []
    assert bp_after["slots"]["core_goal"] == "Keep active Phase 1 goal" and "index.html" in bp_after["slots"]["repo_state"]

    # Locked repo_state must stay untouched on Quick Fix save
    bp_mod.save_blueprint(nb_root, "qf-app", {"slots": {"repo_state": "Pinned custom state"}}, user_edit=True, projects_root=proj_root)
    wo2 = WorkOrder(id="WO-QF-2", title="QF 2", project="qf-app", goal="Tweak", status="complete", is_quick_fix=True)
    (board / "complete" / "WO-QF-2.json").write_text(wo2.model_dump_json(indent=2), encoding="utf-8")
    post_save_checkpoint({"order_id": "WO-QF-2"}, pdir, board)
    bp_locked = json.loads((nb_root / "qf-app" / "blueprint.json").read_text(encoding="utf-8"))
    assert bp_locked["phase"] == 1 and bp_locked["slots"]["repo_state"] == "Pinned custom state"


def test_trash_soft_delete_restore_purge_and_auto_prune(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    nb_root, proj_root, board = tmp_path / "notebooks", tmp_path / "projects", tmp_path / "board"
    _patch_project_roots(monkeypatch, nb_root, proj_root)
    pdir = ensure_project_dir("trash-app", projects_root=proj_root)

    wo = WorkOrder(id="WO-T1", title="Trashable", project="trash-app", goal="Check trash", status="review")
    (board / "review").mkdir(parents=True, exist_ok=True)
    (board / "review" / "WO-T1.json").write_text(wo.model_dump_json(indent=2), encoding="utf-8")
    save_telemetry(board, OrderTelemetry(order_id="WO-T1", model="local-coder", turns=1))
    append_turn_log(board, "WO-T1", "coder", "run", "Saved log line")
    git_ops.create_work_branch(pdir, "WO-T1")
    (pdir / "work.txt").write_text("unmerged work\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=pdir, check=True, capture_output=True)
    subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@t", "commit", "-m", "wip"], cwd=pdir, check=True, capture_output=True)
    git_ops.return_to_branch(pdir, "main")

    del_payload, del_code = dispatch_post("/api/delete-order", {"order_id": "WO-T1"}, pdir, board)
    assert del_code == HTTPStatus.OK and del_payload["from_stage"] == "review" and del_payload["trashed"] is True
    assert (board / "_trash" / "WO-T1.json").is_file()
    assert (board / "_trash" / "meta" / "WO-T1.json").is_file()
    assert (board / "_trash" / "meta" / "WO-T1_log.jsonl").is_file()
    assert git_ops.get_branch_review(pdir, "WO-T1")["exists"] is True

    _, state, state_code = dispatch_get("/api/state", "", pdir, board)
    assert state_code == HTTPStatus.OK and len(state["trash"]) == 1 and state["trash"][0]["deleted_from"] == "review"

    rest_payload, rest_code = dispatch_post("/api/restore-order", {"order_id": "WO-T1"}, pdir, board)
    assert rest_code == HTTPStatus.OK and rest_payload["status"] == "draft"
    assert (board / "drafts" / "WO-T1.json").is_file()
    assert (board / "meta" / "WO-T1.json").is_file() and (board / "meta" / "WO-T1_log.jsonl").is_file()
    assert git_ops.get_branch_review(pdir, "WO-T1")["exists"] is True

    delete_order(board, "WO-T1")
    purge_payload, purge_code = dispatch_post("/api/purge-order", {"order_id": "WO-T1"}, pdir, board)
    assert purge_code == HTTPStatus.OK and purge_payload["branch_deleted"] is True
    assert not (board / "_trash" / "WO-T1.json").exists()
    assert git_ops.get_branch_review(pdir, "WO-T1")["exists"] is False

    # Auto-prune: 31-day expired + 55 fresh items -> cap at 50 newest, deleting pruned wo/* branches
    now = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
    git_ops.create_work_branch(pdir, "WO-EXPIRED")
    git_ops.return_to_branch(pdir, "main")
    git_ops.create_work_branch(pdir, "WO-OVERFLOW-000")
    git_ops.return_to_branch(pdir, "main")
    tdir = board / "_trash"
    tdir.mkdir(parents=True, exist_ok=True)
    expired_wo = {"id": "WO-EXPIRED", "title": "Old", "project": "trash-app", "goal": "x", "deleted_at": (now - timedelta(days=31)).isoformat(), "deleted_from": "draft"}
    (tdir / "WO-EXPIRED.json").write_text(json.dumps(expired_wo), encoding="utf-8")
    for idx in range(55):
        oid = f"WO-OVERFLOW-{idx:03d}"
        item = {"id": oid, "title": oid, "project": "trash-app", "goal": "x", "deleted_at": (now - timedelta(hours=55 - idx)).isoformat(), "deleted_from": "draft"}
        (tdir / f"{oid}.json").write_text(json.dumps(item), encoding="utf-8")

    remaining = list_trash(board, repo_root=pdir, now=now)
    assert len(remaining) == 50
    remaining_ids = {item["id"] for item in remaining}
    assert "WO-EXPIRED" not in remaining_ids and "WO-OVERFLOW-000" not in remaining_ids
    assert "WO-OVERFLOW-054" in remaining_ids
    assert git_ops.get_branch_review(pdir, "WO-EXPIRED")["exists"] is False
    assert git_ops.get_branch_review(pdir, "WO-OVERFLOW-000")["exists"] is False
    assert prune_trash(board, repo_root=pdir, now=now) == []
    save_drafts([WorkOrder(id="WO-KEEP", title="Keep", goal="x")], board / "drafts")
    delete_order(board, "WO-KEEP")
    assert restore_order(board, "WO-KEEP").status == "draft"
    delete_order(board, "WO-KEEP")
    assert purge_order(board, "WO-KEEP", repo_root=pdir)["purged"] == "WO-KEEP"
