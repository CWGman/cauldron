"""Wave 5.3 unit tests: unified atomic merge-to-main lifecycle and active-project 409 locks."""

from __future__ import annotations

import json
import subprocess
from http import HTTPStatus
from pathlib import Path

import pytest

from factory import blueprint as bp_mod
from factory import git_ops
from factory import notebooks as nb_store
from factory import projects as projects_mod
from factory.board import list_orders, move_order
from factory.runner_jit import maybe_auto_checkpoint
from factory.schemas import WorkOrder
from factory.ui_routes import dispatch_post


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _patch_roots(monkeypatch: pytest.MonkeyPatch, nb_root: Path, proj_root: Path) -> None:
    orig_res, orig_ens = projects_mod.resolve_project_dir, projects_mod.ensure_project_dir
    monkeypatch.setattr("factory.notebooks.DEFAULT_ROOT", nb_root)
    monkeypatch.setattr("factory.projects.DEFAULT_PROJECTS_ROOT", proj_root)
    for mod in ("factory.projects", "factory.blueprint_handoff", "factory.ui_state"):
        if hasattr(__import__(mod, fromlist=["resolve_project_dir"]), "resolve_project_dir"):
            monkeypatch.setattr(
                f"{mod}.resolve_project_dir", lambda s, projects_root=proj_root: orig_res(s, projects_root=projects_root)
            )
    for mod in ("factory.projects", "factory.ui_state"):
        monkeypatch.setattr(
            f"{mod}.ensure_project_dir", lambda s, projects_root=proj_root: orig_ens(s, projects_root=projects_root)
        )


def _seed_branch_change(repo: Path, order_id: str, filename: str, body: str) -> None:
    git_ops.create_work_branch(repo, order_id)
    (repo / filename).write_text(body, encoding="utf-8")
    _git(repo, "add", filename)
    _git(repo, "-c", "user.name=T", "-c", "user.email=t@t", "commit", "-m", f"feat: {order_id}")


def test_merge_order_atomically_merges_cleans_branch_archives_and_refreshes_blueprint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nb_root, proj_root, board = tmp_path / "nb", tmp_path / "projects", tmp_path / "board"
    _patch_roots(monkeypatch, nb_root, proj_root)
    nb_store.ensure_bucket(nb_root, "git-app", kind="project", projects_root=proj_root)
    pdir = projects_mod.ensure_project_dir("git-app", projects_root=proj_root)
    bp_mod.save_blueprint(
        nb_root, "git-app",
        {"slots": {"core_goal": "Export CSV reports"}, "upcoming_phases": [{"title": "Export CSV", "summary": "CSV"}]},
        user_edit=True, projects_root=proj_root,
    )

    wo = WorkOrder(id="WO-M53", title="Export CSV", project="git-app", goal="Add csv_export.py", status="complete")
    (board / "complete").mkdir(parents=True, exist_ok=True)
    (board / "complete" / "WO-M53.json").write_text(wo.model_dump_json(indent=2), encoding="utf-8")
    _seed_branch_change(pdir, "WO-M53", "csv_export.py", "EXPORT = True\n")

    res, status = dispatch_post("/api/merge-order", {"order_id": "WO-M53"}, pdir, board)
    assert status == HTTPStatus.OK
    assert res["status"] == "saved" and res["order_id"] == "WO-M53"
    assert res["branch_deleted"] is True and res["base_branch"] == "main"

    main_head = _git(pdir, "rev-parse", "--short", "HEAD")
    assert res["commit"] == main_head
    assert git_ops.current_branch(pdir) == "main"
    assert git_ops.get_branch_review(pdir, "WO-M53")["exists"] is False
    assert (pdir / "csv_export.py").read_text(encoding="utf-8") == "EXPORT = True\n"

    saved_file = board / "saved" / "WO-M53.json"
    assert saved_file.is_file() and not (board / "complete" / "WO-M53.json").exists()
    saved_data = json.loads(saved_file.read_text(encoding="utf-8"))
    assert saved_data["checkpoint_commit"] == main_head

    bp_after = bp_mod.load_blueprint(nb_root, "git-app", projects_root=proj_root)
    assert bp_after["upcoming_phases"] == []
    assert "csv_export.py" in bp_after["slots"]["repo_state"]


def test_active_project_409_blocks_merge_save_load_and_time_travel_without_mutating_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nb_root, proj_root, board = tmp_path / "nb", tmp_path / "projects", tmp_path / "board"
    _patch_roots(monkeypatch, nb_root, proj_root)
    p_alpha = projects_mod.ensure_project_dir("alpha-p", projects_root=proj_root)
    p_beta = projects_mod.ensure_project_dir("beta-p", projects_root=proj_root)

    # Seed an archived alpha commit, a complete alpha WO, and an active alpha WO on its branch
    (p_alpha / "v1.txt").write_text("v1\n", encoding="utf-8")
    _git(p_alpha, "add", "v1.txt")
    _git(p_alpha, "-c", "user.name=T", "-c", "user.email=t@t", "commit", "-m", "v1")
    v1_sha = _git(p_alpha, "rev-parse", "--short", "HEAD")

    _seed_branch_change(p_alpha, "WO-A-DONE", "done.txt", "done\n")
    _git(p_alpha, "checkout", "main")
    _seed_branch_change(p_alpha, "WO-A-RUN", "wip.txt", "wip\n")
    active_head_before = _git(p_alpha, "rev-parse", "HEAD")

    for st in ("saved", "complete", "in_progress"):
        (board / st).mkdir(parents=True, exist_ok=True)
    (board / "saved" / "WO-A-OLD.json").write_text(
        WorkOrder(id="WO-A-OLD", title="Old", project="alpha-p", goal="v1", status="saved", checkpoint_commit=v1_sha).model_dump_json(indent=2),
        encoding="utf-8",
    )
    (board / "complete" / "WO-A-DONE.json").write_text(
        WorkOrder(id="WO-A-DONE", title="Done", project="alpha-p", goal="done", status="complete").model_dump_json(indent=2),
        encoding="utf-8",
    )
    (board / "in_progress" / "WO-A-RUN.json").write_text(
        WorkOrder(id="WO-A-RUN", title="Run", project="alpha-p", goal="wip", status="in_progress").model_dump_json(indent=2),
        encoding="utf-8",
    )

    for stage in ("in_progress", "review"):
        if stage == "review":
            move_order(board, "WO-A-RUN", "in_progress", "review")
        for endpoint, oid in (
            ("/api/merge-order", "WO-A-DONE"),
            ("/api/save-checkpoint", "WO-A-DONE"),
            ("/api/load-checkpoint", "WO-A-OLD"),
            ("/api/time-travel", ""),
        ):
            body = {"order_id": oid} if oid else {}
            payload, code = dispatch_post(endpoint, body, p_alpha, board)
            assert code == HTTPStatus.CONFLICT, (stage, endpoint, code, payload)
            assert "WO-A-RUN" in payload["error"] and "alpha-p" in payload["error"]
            assert git_ops.current_branch(p_alpha) == "wo/WO-A-RUN"
            assert _git(p_alpha, "rev-parse", "HEAD") == active_head_before

    # Different project (beta-p) merges cleanly while alpha-p is still active in review!
    _seed_branch_change(p_beta, "WO-B-DONE", "beta.txt", "beta\n")
    (board / "complete" / "WO-B-DONE.json").write_text(
        WorkOrder(id="WO-B-DONE", title="Beta Done", project="beta-p", goal="beta", status="complete").model_dump_json(indent=2),
        encoding="utf-8",
    )
    beta_res, beta_code = dispatch_post("/api/merge-order", {"order_id": "WO-B-DONE"}, p_beta, board)
    assert beta_code == HTTPStatus.OK and beta_res["status"] == "saved"
    assert git_ops.current_branch(p_beta) == "main" and (p_beta / "beta.txt").is_file()
    assert git_ops.current_branch(p_alpha) == "wo/WO-A-RUN"


def test_auto_merge_logs_clean_git_message_and_cleans_branch(tmp_path: Path) -> None:
    proj_root, board = tmp_path / "projects", tmp_path / "board"
    pdir = projects_mod.ensure_project_dir("auto-git", projects_root=proj_root)
    _seed_branch_change(pdir, "WO-AUTO-1", "auto.py", "OK = 1\n")

    wo = WorkOrder(id="WO-AUTO-1", title="Auto Git", project="auto-git", goal="Add auto.py", status="complete")
    (board / "complete").mkdir(parents=True, exist_ok=True)
    (board / "complete" / "WO-AUTO-1.json").write_text(wo.model_dump_json(indent=2), encoding="utf-8")

    updated = maybe_auto_checkpoint(wo, pdir, board)
    assert updated.status == "saved" and updated.checkpoint_commit
    assert any(o.id == "WO-AUTO-1" for o in list_orders(board, "saved"))
    assert git_ops.get_branch_review(pdir, "WO-AUTO-1")["exists"] is False

    logs = [json.loads(ln) for ln in (board / "meta" / "WO-AUTO-1_log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(
        e["action"] == "auto_checkpoint" and f"Auto-merged to main ({updated.checkpoint_commit})" in e["summary"]
        for e in logs
    )
