"""Unit & API tests for Invisible Rails handoff, glossary, roadmap queue, and phase_stage."""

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
from factory import scroll as scroll_mod
from factory import scroll_api
from factory.blueprint_handoff import append_checkpoint_handoff, compute_phase_stage
from factory.board import move_order
from factory.schemas import WorkOrder, WorkOrderSlice
from factory.ui_checkpoints import post_save_checkpoint


def _setup_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, slug: str) -> tuple[Path, Path, Path, Path]:
    nb_root, proj_root, board_root = tmp_path / "notebooks", tmp_path / "projects", tmp_path / "board"
    orig_res, orig_ens = projects_mod.resolve_project_dir, projects_mod.ensure_project_dir
    monkeypatch.setattr("factory.notebooks.DEFAULT_ROOT", nb_root)
    monkeypatch.setattr("factory.projects.DEFAULT_PROJECTS_ROOT", proj_root)
    for mod in ("factory.projects", "factory.scroll", "factory.scroll_api", "factory.scroll_context", "factory.blueprint_handoff"):
        monkeypatch.setattr(f"{mod}.resolve_project_dir", lambda s, projects_root=proj_root: orig_res(s, projects_root=projects_root))
    for mod in ("factory.projects", "factory.scroll_api", "factory.scroll_stamp", "factory.ui_state"):
        monkeypatch.setattr(f"{mod}.ensure_project_dir", lambda s, projects_root=proj_root: orig_ens(s, projects_root=projects_root))
    nb_store.ensure_bucket(nb_root, slug, kind="project", projects_root=proj_root)
    pdir = projects_mod.ensure_project_dir(slug, projects_root=proj_root)
    return nb_root, proj_root, board_root, pdir


def test_project_only_glossary_in_project_tail_and_absent_in_chats_and_notebooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nb_root, proj_root, board_root, _ = _setup_env(tmp_path, monkeypatch, "rail-proj")
    nb_store.ensure_bucket(nb_root, "study-nb", kind="notebook", projects_root=proj_root)
    seen: list[list[dict[str, str]]] = []

    def _fake_llm(messages: list[dict[str, str]], **_kw: Any) -> dict[str, Any]:
        seen.append(messages)
        return {"content": "Ok.", "prompt_tokens": 12, "completion_tokens": 6, "latency_s": 0.05, "tps": 120.0}

    monkeypatch.setattr(scroll_mod, "call_llm", _fake_llm)
    scroll_mod.run_research_turn(notebook="_chats", chat_id="c1", user_text="hi", root=nb_root, board_root=board_root)
    scroll_mod.run_research_turn(notebook="study-nb", chat_id="c2", user_text="notes", root=nb_root, board_root=board_root)
    proj_out = scroll_mod.run_research_turn(notebook="rail-proj", chat_id="c3", user_text="plan", root=nb_root, board_root=board_root)

    for non_proj in (seen[0], seen[1]):
        joined = "\n".join(m["content"] for m in non_proj)
        assert "Strict What vs. How" not in joined and "Role Boundary" not in joined and "⚡ Build This" not in joined

    sys_msg, user_msg = seen[2][0]["content"], seen[2][-1]["content"]
    assert "Strict What vs. How" not in sys_msg
    for token in ("Strict What vs. How", "Role Boundary", "⚡ Build This", "Slice 1 / Slice 2", "Lead Dev", "upcoming_phases"):
        assert token in user_msg
    assert "Approve & Build" not in user_msg and "Always target the active Phase" not in user_msg
    assert proj_out["blueprint"]["phase_stage"] == "planning"


def test_commit_guardrail_clears_goal_preserves_roadmap_and_blocks_duplicate_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nb_root, proj_root, board_root, _ = _setup_env(tmp_path, monkeypatch, "guard-app")
    bp_mod.save_blueprint(
        nb_root, "guard-app",
        {
            "slots": {"stack_profile": "web-static", "core_goal": "Phase 1 timer", "libraries_boundaries": "Vanilla JS"},
            "libraries": ["none"],
            "upcoming_phases": [{"title": "Themes & Sounds", "summary": "Add dark mode and chime"}],
        },
        user_edit=True, projects_root=proj_root,
    )
    bp_mod.record_active_order(nb_root, "guard-app", "WO-1", projects_root=proj_root)

    bp2 = bp_mod.commit_blueprint_phase(nb_root, "guard-app", "WO-1", projects_root=proj_root)
    assert bp2["phase"] == 2 and bp2["active_order_id"] is None
    assert bp2["slots"]["core_goal"] == "" and "core_goal" not in bp2["locked"]
    assert bp2["slots"]["stack_profile"] == "web-static" and bp2["slots"]["libraries_boundaries"] == "Vanilla JS"
    assert bp2["libraries"] == ["none"] and bp2["upcoming_phases"][0]["title"] == "Themes & Sounds"

    dup_build = scroll_api.handle_scroll_post(
        "/api/scroll/blueprint/build", {"notebook": "guard-app", "chat_id": "c1"},
        notebooks_root=nb_root, board_root=board_root,
    )
    assert dup_build is not None and dup_build[1] == HTTPStatus.BAD_REQUEST


def test_compute_phase_stage_transitions_and_api_payloads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    nb_root, proj_root, board_root, _ = _setup_env(tmp_path, monkeypatch, "stage-app")
    bp = bp_mod.load_blueprint(nb_root, "stage-app", projects_root=proj_root)
    assert compute_phase_stage(bp, board_root) == "planning"

    draft_dir = board_root / "drafts"
    draft_dir.mkdir(parents=True, exist_ok=True)
    wo = WorkOrder(id="WO-55", title="Stage test", project="stage-app", goal="Goal", status="draft")
    (draft_dir / "WO-55.json").write_text(wo.model_dump_json(indent=2), encoding="utf-8")
    bp = bp_mod.record_active_order(nb_root, "stage-app", "WO-55", projects_root=proj_root)

    for src, dst in (("draft", "queue"), ("queue", "in_progress"), ("in_progress", "review")):
        assert compute_phase_stage(bp, board_root) == "building"
        move_order(board_root, "WO-55", src, dst)  # type: ignore[arg-type]
    assert compute_phase_stage(bp, board_root) == "building"
    move_order(board_root, "WO-55", "review", "complete")
    assert compute_phase_stage(bp, board_root) == "ready_to_save"

    got = scroll_api.handle_scroll_get(
        "/api/scroll/blueprint", "project=stage-app", notebooks_root=nb_root, board_root=board_root
    )
    assert got is not None and got[1] == HTTPStatus.OK and got[0]["phase_stage"] == "ready_to_save"
    (board_root / "complete" / "WO-55.json").unlink()
    assert compute_phase_stage(bp, board_root) == "planning"


def test_upcoming_phases_roadmap_add_remove_promote_and_ai_patch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nb_root, proj_root, board_root, _ = _setup_env(tmp_path, monkeypatch, "road-app")
    add1 = scroll_api.handle_scroll_post(
        "/api/scroll/blueprint/roadmap",
        {"project": "road-app", "action": "add", "title": "Auth & Profiles", "summary": "Local user login"},
        notebooks_root=nb_root, board_root=board_root,
    )
    assert add1 is not None and add1[1] == HTTPStatus.OK and len(add1[0]["upcoming_phases"]) == 1
    up_id = add1[0]["item"]["id"]

    clean, patch = bp_mod.extract_blueprint_patch(
        'Planned.\n<!--BLUEPRINT_PATCH {"upcoming_phases":[{"title":"Export CSV","summary":"Download reports"}]} -->'
    )
    assert clean == "Planned." and patch is not None
    after_ai = bp_mod.save_blueprint(nb_root, "road-app", patch, user_edit=False, projects_root=proj_root)
    assert [i["title"] for i in after_ai["upcoming_phases"]] == ["Auth & Profiles", "Export CSV"]

    promoted = scroll_api.handle_scroll_post(
        "/api/scroll/blueprint/roadmap", {"project": "road-app", "action": "promote", "id": up_id},
        notebooks_root=nb_root, board_root=board_root,
    )
    assert promoted is not None and promoted[1] == HTTPStatus.OK
    assert promoted[0]["slots"]["core_goal"] == "Auth & Profiles: Local user login"
    assert "core_goal" not in promoted[0]["locked"]
    assert [i["title"] for i in promoted[0]["upcoming_phases"]] == ["Export CSV"]


def test_save_checkpoint_appends_handoff_to_linked_or_recent_chat_and_noops_when_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nb_root, proj_root, board_root, pdir = _setup_env(tmp_path, monkeypatch, "hand-app")
    (pdir / "index.html").write_text("<h1>Hello</h1>\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=pdir, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@t", "commit", "-m", "feat: index"],
        cwd=pdir, check=True, capture_output=True,
    )
    bp_mod.save_blueprint(
        nb_root, "hand-app",
        {"slots": {"core_goal": "Phase 1 landing"}, "upcoming_phases": [{"title": "Analytics", "summary": "Add charts"}]},
        user_edit=True, projects_root=proj_root,
    )
    nb_store.save_chat(nb_root, "hand-app", {"id": "chat-linked", "title": "Main", "messages": [{"role": "user", "content": "hi"}]})

    complete_dir = board_root / "complete"
    complete_dir.mkdir(parents=True, exist_ok=True)
    wo = WorkOrder(
        id="WO-300", title="hand-app — Phase 1", project="hand-app", source_chat_id="chat-linked",
        goal="Build landing", status="complete",
        slices=[WorkOrderSlice(id="S1", title="Hero section", goal="Hero"), WorkOrderSlice(id="S2", title="Styles", goal="CSS")],
    )
    (complete_dir / "WO-300.json").write_text(wo.model_dump_json(indent=2), encoding="utf-8")

    res = post_save_checkpoint({"order_id": "WO-300"}, pdir, board_root)
    assert res["blueprint"]["phase"] == 2 and res["blueprint"]["slots"]["core_goal"] == ""
    assert res["handoff"]["chat_id"] == "chat-linked" and res["handoff"]["appended"] is True
    h = nb_store.load_chat(nb_root, "hand-app", "chat-linked")["messages"][-1]["handoff"]
    assert h["phase_completed"] == 1 and h["next_phase"] == 2 and h["order_id"] == "WO-300"
    assert h["shipped_slices"] == ["Hero section", "Styles"] and h["previewable"] is True
    assert h["next_upcoming"]["title"] == "Analytics"

    nb_store.ensure_bucket(nb_root, "fallback-app", kind="project", projects_root=proj_root)
    fb_dir = projects_mod.ensure_project_dir("fallback-app", projects_root=proj_root)
    nb_store.save_chat(nb_root, "fallback-app", {"id": "chat-old", "title": "Old", "messages": []})
    nb_store.save_chat(nb_root, "fallback-app", {"id": "chat-new", "title": "New", "messages": []})
    fb_wo = {**json.loads(wo.model_dump_json()), "id": "WO-301", "project": "fallback-app", "source_chat_id": None}
    fb_res = append_checkpoint_handoff("fallback-app", fb_wo, res["blueprint"], project_dir=fb_dir, notebooks_root=nb_root)
    assert fb_res is not None and fb_res["chat_id"] == "chat-new" and fb_res["appended"] is True

    nb_store.ensure_bucket(nb_root, "empty-app", kind="project", projects_root=proj_root)
    empty_dir = projects_mod.ensure_project_dir("empty-app", projects_root=proj_root)
    assert append_checkpoint_handoff("empty-app", json.loads(wo.model_dump_json()), res["blueprint"], project_dir=empty_dir, notebooks_root=nb_root) is None
