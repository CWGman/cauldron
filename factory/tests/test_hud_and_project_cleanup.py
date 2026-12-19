"""Unit tests for atomic worker/target HUD state, project disk cleanup, and checkpoint status."""

from __future__ import annotations

import json
import subprocess
from http import HTTPStatus
from pathlib import Path

import pytest

from factory import notebooks as nb_store
from factory import projects as projects_mod
from factory import scroll_api
from factory.board import save_telemetry
from factory.model_runtime import (
    reset_runtime_model_state,
    set_active_worker,
    track_slicing_job,
)
from factory.projects import (
    ensure_project_dir,
    get_project_disk_bytes,
    remove_project_code,
)
from factory.schemas import OrderTelemetry, WorkOrder
from factory.ui_checkpoints import post_load_checkpoint
from factory.ui_routes import dispatch_get
from factory.ui_state import build_state_payload


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "README.md").write_text("# Repo\n", encoding="utf-8")
    for cmd in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.email", "t@local.test"],
        ["git", "config", "user.name", "Test"],
        ["git", "add", "."],
        ["git", "commit", "-m", "init"],
    ):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)


def test_atomic_worker_target_hud_isolation_and_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reset_runtime_model_state()
    repo, board, nb_root = tmp_path / "repo", tmp_path / "board", tmp_path / "notebooks"
    _init_repo(repo)
    in_prog = board / "in_progress"
    in_prog.mkdir(parents=True, exist_ok=True)
    wo_b = WorkOrder(id="WO-20261212-001-project-b", title="Proj B", project="project-b", goal="Work B", status="in_progress")
    (in_prog / f"{wo_b.id}.json").write_text(wo_b.model_dump_json(indent=2), encoding="utf-8")
    nb_store.ensure_bucket(nb_root, "project-a", kind="project")

    set_active_worker("Coder", wo_b.id)
    base = build_state_payload(repo, board)
    assert base["active_worker"] == "Coder" and base["active_target"] == wo_b.id

    observed: list[tuple[str, str]] = []

    def _fake_llm(*_a: object, **_k: object) -> dict[str, object]:
        st = build_state_payload(repo, board)
        observed.append((st["active_worker"], st["active_target"]))
        return {"content": "hi", "prompt_tokens": 5, "completion_tokens": 5, "latency_s": 0.01, "tps": 100.0}

    monkeypatch.setattr("factory.scroll.call_llm", _fake_llm)
    res = scroll_api.handle_scroll_post(
        "/api/scroll/chat",
        {"notebook": "project-a", "chat_id": "c1", "message": "Design project A"},
        notebooks_root=nb_root,
        board_root=board,
    )
    assert res is not None and res[1] == HTTPStatus.OK
    assert observed == [("Scroll", "project-a")]

    after_scroll = build_state_payload(repo, board)
    assert after_scroll["active_worker"] == "Coder" and after_scroll["active_target"] == wo_b.id

    with track_slicing_job("Phase 1", "project-a"):
        during_slice = build_state_payload(repo, board)
        assert during_slice["active_worker"] == "Lead Dev"
        assert during_slice["active_target"] == "Slicing project-a"

    after_slice = build_state_payload(repo, board)
    assert after_slice["active_worker"] == "Coder" and after_slice["active_target"] == wo_b.id

    set_active_worker(None)
    (in_prog / f"{wo_b.id}.json").unlink()
    idle = build_state_payload(repo, board)
    assert idle["active_worker"] == "N/A" and idle["active_target"] == ""


def test_remove_project_code_snapshots_metadata_and_blocks_escape(tmp_path: Path) -> None:
    proj_root, nb_root, meta_root = tmp_path / "projects", tmp_path / "notebooks", tmp_path / "board" / "meta"
    pdir = ensure_project_dir("cleanup-demo", projects_root=proj_root)
    (pdir / "app.py").write_text("print('cleanup')\n" * 40, encoding="utf-8")
    (pdir / ".cauldron").mkdir(parents=True, exist_ok=True)
    (pdir / ".cauldron" / "scars.md").write_text("- Do not mutate global state\n", encoding="utf-8")

    nb_dir = nb_root / "cleanup-demo"
    nb_dir.mkdir(parents=True, exist_ok=True)
    (nb_dir / "blueprint.json").write_text(json.dumps({"phase": 2, "slots": {"core_goal": "Keep"}}), encoding="utf-8")
    (nb_dir / "evals.jsonl").write_text('{"score": 98}\n', encoding="utf-8")

    size_before = get_project_disk_bytes("cleanup-demo", projects_root=proj_root)
    assert size_before > 500

    res = remove_project_code("cleanup-demo", nb_root, meta_root, projects_root=proj_root)
    assert res["removed"] is True and res["reclaimed_bytes"] == size_before
    assert set(res["archived_files"]) == {"blueprint.json", "evals.jsonl", "scars.md"}
    assert not pdir.exists()
    assert get_project_disk_bytes("cleanup-demo", projects_root=proj_root) == 0

    arch = meta_root / "project_archives" / "cleanup-demo"
    assert json.loads((arch / "blueprint.json").read_text(encoding="utf-8"))["phase"] == 2
    assert '"score": 98' in (arch / "evals.jsonl").read_text(encoding="utf-8")
    assert "Do not mutate global state" in (arch / "scars.md").read_text(encoding="utf-8")

    outside = tmp_path / "outside-secret"
    outside.mkdir()
    (outside / "keep.txt").write_text("safe", encoding="utf-8")
    sym = proj_root / "symlink-escape"
    sym.symlink_to(outside)

    for bad_slug in ("../outside-secret", "/etc/passwd", "a/b", "_chats", "general", "symlink-escape"):
        with pytest.raises(ValueError):
            remove_project_code(bad_slug, nb_root, meta_root, projects_root=proj_root)
    assert (outside / "keep.txt").read_text(encoding="utf-8") == "safe"


def test_saved_checkpoint_project_exists_and_inspect_after_code_removal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, board = tmp_path / "repo", tmp_path / "board"
    nb_root, proj_root = tmp_path / "notebooks", tmp_path / "projects"
    _init_repo(repo)
    monkeypatch.setattr("factory.projects.DEFAULT_PROJECTS_ROOT", proj_root)

    nb_store.ensure_bucket(nb_root, "gone-app", kind="project", projects_root=proj_root)
    pdir = ensure_project_dir("gone-app", projects_root=proj_root)
    (pdir / "index.html").write_text("<h1>Gone</h1>\n", encoding="utf-8")
    (nb_root / "gone-app" / "blueprint.json").write_text('{"phase": 1}\n', encoding="utf-8")

    saved_dir = board / "saved"
    saved_dir.mkdir(parents=True, exist_ok=True)
    wo = WorkOrder(
        id="WO-GONE", title="Gone Checkpoint", project="gone-app",
        goal="Ship gone app", status="saved", checkpoint_commit="abc1234",
    )
    (saved_dir / "WO-GONE.json").write_text(wo.model_dump_json(indent=2), encoding="utf-8")
    save_telemetry(board, OrderTelemetry(order_id="WO-GONE", model="local-test", score=92))

    size_res = scroll_api.handle_scroll_get(
        "/api/scroll/project-size", "slug=gone-app", notebooks_root=nb_root, repo_root=repo, board_root=board
    )
    assert size_res is not None and size_res[1] == HTTPStatus.OK
    assert size_res[0]["exists"] is True and size_res[0]["bytes"] > 0

    before = build_state_payload(repo, board)
    assert before["orders"]["saved"][0]["project_exists"] is True

    del_res = scroll_api.handle_scroll_post(
        "/api/scroll/notebook/delete",
        {"kind": "project", "notebook": "gone-app", "remove_files": True},
        notebooks_root=nb_root,
        board_root=board,
    )
    assert del_res is not None and del_res[1] == HTTPStatus.OK
    assert del_res[0]["files_removed"] is True and not pdir.exists()
    assert (board / "meta" / "project_archives" / "gone-app" / "blueprint.json").is_file()

    after = build_state_payload(repo, board)
    assert after["orders"]["saved"][0]["project_exists"] is False

    kind, order_payload, status = dispatch_get("/api/order/WO-GONE", "", repo, board)
    assert kind == "json" and status == HTTPStatus.OK
    assert order_payload["telemetry"]["score"] == 92
    assert order_payload["review"]["exists"] is False
    assert not pdir.exists() and not projects_mod.project_dir_exists("gone-app", projects_root=proj_root)

    with pytest.raises(FileNotFoundError, match="Project files removed from disk"):
        post_load_checkpoint({"order_id": "WO-GONE"}, repo, board)
    assert not pdir.exists()
