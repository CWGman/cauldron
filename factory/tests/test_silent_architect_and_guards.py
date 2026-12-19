"""Unit tests for Silent Architect mode, patch salvage, spec/merge guards, and crash cleanup."""

from __future__ import annotations

import json
import subprocess
from http import HTTPStatus
from pathlib import Path

import pytest

from factory import blueprint as bp_mod
from factory import notebooks as nb_store
from factory import projects as projects_mod
from factory import scroll as scroll_mod
from factory import scroll_api
from factory.board import list_orders, move_order
from factory.lead_dev import save_drafts
from factory.model_runtime import get_active_worker, reset_runtime_model_state
from factory.projects import ensure_project_dir, update_living_spec
from factory.runner import run_work_order
from factory.schemas import ReviewResult, WorkOrder, WorkOrderSlice
from factory.scroll_stamp import stamp_to_cauldron
from factory.ui_routes import dispatch_post
from factory.ui_state import build_state_payload, resolve_active_worker


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def test_update_living_spec_skips_on_work_order_branch(tmp_path: Path) -> None:
    pdir = ensure_project_dir("branch-guard", projects_root=tmp_path)
    spec_path, _ = update_living_spec(pdir, "# Original Spec\n- Keep me intact\n")
    head_before = _git(pdir, "rev-parse", "HEAD")

    _git(pdir, "checkout", "-b", "wo/WO-20261212-001-branch-guard")
    out_path, diff = update_living_spec(pdir, "# Clobber Attempt\n- Pollute branch\n")

    assert out_path == spec_path and diff == ""
    assert spec_path.read_text(encoding="utf-8") == "# Original Spec\n- Keep me intact\n"
    assert _git(pdir, "rev-parse", "HEAD") == head_before
    assert _git(pdir, "status", "--porcelain") == ""


def test_quick_fix_stamp_leaves_project_spec_untouched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    projects, board = tmp_path / "projects", tmp_path / "board"
    pdir = ensure_project_dir("qf-app", projects_root=projects)
    spec_path, _ = update_living_spec(pdir, "# Full App Spec\n- Auth\n- Dashboard\n")
    monkeypatch.setattr("factory.scroll_stamp.ensure_project_dir", lambda slug: ensure_project_dir(slug, projects_root=projects))

    res_direct = stamp_to_cauldron(
        "Button spacing tweak", "### Goal\nAdd 4px gap",
        project="qf-app", board_root=board, use_lead_dev=False, is_quick_fix=True,
    )
    assert res_direct["order_id"] and spec_path.read_text(encoding="utf-8") == "# Full App Spec\n- Auth\n- Dashboard\n"

    api_res = scroll_api.handle_scroll_post(
        "/api/scroll/stamp",
        {"title": "Tweak color", "spec": "Make button blue", "notebook": "qf-app", "slice": False, "is_quick_fix": True},
        notebooks_root=tmp_path / "nb", board_root=board,
    )
    assert api_res is not None and api_res[1] == HTTPStatus.OK
    assert spec_path.read_text(encoding="utf-8") == "# Full App Spec\n- Auth\n- Dashboard\n"


def test_extract_blueprint_patch_strips_unclosed_and_salvages_complete_fields() -> None:
    truncated = (
        "Here is your 3-phase roadmap!\n"
        '<!--BLUEPRINT_PATCH {"core_goal":"Build a shared pantry tracker","stack_profile":"web-app",'
        '"libraries":["fastapi","sqlite3"],"upcoming_phases":[{"title":"Phase 2","summary":"Expiry alerts"},'
        '{"title":"Phase 3","summary":"Barcode scan'
    )
    clean, patch = bp_mod.extract_blueprint_patch(truncated)
    assert clean == "Here is your 3-phase roadmap!" and "BLUEPRINT_PATCH" not in clean and "{" not in clean
    assert patch is not None
    assert patch["slots"] == {"core_goal": "Build a shared pantry tracker", "stack_profile": "web-app"}
    assert patch["libraries"] == ["fastapi", "sqlite3"]
    assert len(patch["upcoming_phases"]) == 1 and patch["upcoming_phases"][0]["title"] == "Phase 2"

    unrecoverable = 'Let us clarify first.\n<!--BLUEPRINT_PATCH {"core_goal":"Half written'
    clean_none, patch_none = bp_mod.extract_blueprint_patch(unrecoverable)
    assert clean_none == "Let us clarify first." and "BLUEPRINT_PATCH" not in clean_none
    assert patch_none is None


def test_silent_architect_tail_only_in_projects_not_chats_or_notebooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nb_root, proj_root = tmp_path / "notebooks", tmp_path / "projects"
    orig_res = projects_mod.resolve_project_dir
    monkeypatch.setattr("factory.projects.DEFAULT_PROJECTS_ROOT", proj_root)
    for mod in ("factory.projects", "factory.scroll", "factory.scroll_context"):
        monkeypatch.setattr(f"{mod}.resolve_project_dir", lambda s, projects_root=proj_root: orig_res(s, projects_root=projects_root))

    nb_store.ensure_bucket(nb_root, "sa-proj", instructions="Be concise", kind="project", projects_root=proj_root)
    ensure_project_dir("sa-proj", projects_root=proj_root)
    nb_store.ensure_bucket(nb_root, "plain-nb", kind="notebook", projects_root=proj_root)

    captured: list[list[dict[str, str]]] = []
    monkeypatch.setattr(
        scroll_mod, "call_llm",
        lambda msgs, **_kw: (captured.append(msgs), {"content": "OK", "prompt_tokens": 10, "completion_tokens": 5, "latency_s": 0.1, "tps": 50.0})[1],
    )

    scroll_mod.run_research_turn(notebook="_chats", chat_id="c1", user_text="Hello", root=nb_root)
    scroll_mod.run_research_turn(notebook="plain-nb", chat_id="c1", user_text="Notes", root=nb_root)
    scroll_mod.run_research_turn(notebook="sa-proj", chat_id="c1", user_text="Build a habit tracker", root=nb_root)

    for non_proj in (captured[0], captured[1]):
        joined = "\n".join(m["content"] for m in non_proj)
        assert "Silent Architect Mode" not in joined and "BLUEPRINT_PATCH" not in joined

    sys_msg, user_msg = captured[2][0]["content"], captured[2][-1]["content"]
    assert "Silent Architect Mode" not in sys_msg
    assert sys_msg.index("Project Preferences") < sys_msg.index("Current Project State")
    for token in (
        "Silent Architect Mode", "Plain-English Discovery Rule", "web-static", "web-app",
        "python-cli", "Optional Roadmap Seeding", "<=600 chars", "-->",
    ):
        assert token in user_msg


def test_merge_and_checkpoint_return_409_when_same_project_order_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    projects, board = tmp_path / "projects", tmp_path / "board"
    pdir = ensure_project_dir("demo-p", projects_root=projects)
    monkeypatch.setattr("factory.ui_state.ensure_project_dir", lambda slug: ensure_project_dir(slug, projects_root=projects))

    done_wo = WorkOrder(id="WO-DONE", title="Done", project="demo-p", goal="Ship", status="complete")
    active_wo = WorkOrder(id="WO-RUN", title="Running", project="demo-p", goal="Next", status="in_progress")
    (board / "complete").mkdir(parents=True, exist_ok=True)
    (board / "in_progress").mkdir(parents=True, exist_ok=True)
    (board / "complete" / "WO-DONE.json").write_text(done_wo.model_dump_json(indent=2), encoding="utf-8")
    (board / "in_progress" / "WO-RUN.json").write_text(active_wo.model_dump_json(indent=2), encoding="utf-8")

    for endpoint in ("/api/merge-order", "/api/save-checkpoint"):
        payload, status = dispatch_post(endpoint, {"order_id": "WO-DONE"}, pdir, board)
        assert status == HTTPStatus.CONFLICT
        assert "Cannot merge while WO-RUN is running on demo-p" in payload["error"]

    # Active order in review/ also blocks, while an active order on a DIFFERENT project does NOT block
    move_order(board, "WO-RUN", "in_progress", "review")
    payload_rev, status_rev = dispatch_post("/api/merge-order", {"order_id": "WO-DONE"}, pdir, board)
    assert status_rev == HTTPStatus.CONFLICT and "WO-RUN" in payload_rev["error"]

    (board / "review" / "WO-RUN.json").unlink()
    other_wo = WorkOrder(id="WO-OTHER", title="Other", project="other-p", goal="Other", status="review")
    (board / "review" / "WO-OTHER.json").write_text(other_wo.model_dump_json(indent=2), encoding="utf-8")
    ok_payload, ok_status = dispatch_post("/api/save-checkpoint", {"order_id": "WO-DONE"}, pdir, board)
    assert ok_status == HTTPStatus.OK and ok_payload["status"] == "saved"


def test_runner_crash_clears_worker_hud_and_moves_order_from_review_to_failed(tmp_path: Path) -> None:
    reset_runtime_model_state()
    repo = ensure_project_dir("crash-app", projects_root=tmp_path / "projects")
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "-c", "user.name=T", "-c", "user.email=t@t", "commit", "-m", "init app")
    board, ds = tmp_path / "board", tmp_path / "datasets" / "wo.jsonl"

    wo = WorkOrder(
        id="WO-CRASH-1", title="Crash Test", project="crash-app", goal="Update app.py",
        slices=[WorkOrderSlice(id="S1", title="Edit", goal="Edit app.py", target_files=["app.py"])],
    )
    save_drafts([wo], board / "drafts")
    queued = move_order(board, "WO-CRASH-1", "draft", "queue")

    def _coder(_prompt: str, root: Path) -> tuple[int, str]:
        (root / "app.py").write_text("x = 2\n", encoding="utf-8")
        return 0, "edited"

    def _crashing_review(_o: WorkOrder, _d: str, _g: str) -> ReviewResult:
        assert get_active_worker() == "Reviewer"
        raise RuntimeError("simulated reviewer transport crash")

    tel = run_work_order(
        queued, repo, board, dataset_path=ds, wake_body_box=False,
        coder_fn=_coder, gate_fn=lambda _r: (True, False, False, "ok"), review_fn=_crashing_review,
    )

    assert tel.order_id == "WO-CRASH-1"
    assert get_active_worker() is None
    assert list_orders(board, "review") == [] and list_orders(board, "in_progress") == []
    failed = list_orders(board, "failed")
    assert len(failed) == 1 and failed[0].id == "WO-CRASH-1" and failed[0].active_since is None
    state = build_state_payload(repo, board)
    assert state["active_worker"] == "N/A"
    assert resolve_active_worker(state["orders"], paused=False) == "N/A"
    log_entries = [json.loads(ln) for ln in (board / "meta" / "WO-CRASH-1_log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(e.get("action") == "error" and "simulated reviewer transport crash" in e.get("summary", "") for e in log_entries)
