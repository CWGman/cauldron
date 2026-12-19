"""Unit & API tests for the Project-only 4-Slot Adaptive Blueprint Engine."""

from __future__ import annotations

import json
import subprocess
from http import HTTPStatus
from pathlib import Path
from typing import Any

import pytest

from factory import blueprint as bp_mod
from factory import fs_tree, scroll_api
from factory import notebooks as nb_store
from factory import projects as projects_mod
from factory import scroll as scroll_mod
from factory.board import list_orders
from factory.lead_dev import LeadDevPlan
from factory.schemas import WorkOrder


def _patch_projects_root(monkeypatch: pytest.MonkeyPatch, projects_root: Path) -> None:
    orig_res, orig_ens = projects_mod.resolve_project_dir, projects_mod.ensure_project_dir
    monkeypatch.setattr("factory.projects.DEFAULT_PROJECTS_ROOT", projects_root)
    for mod in ("factory.projects", "factory.scroll", "factory.scroll_api", "factory.scroll_context"):
        monkeypatch.setattr(f"{mod}.resolve_project_dir", lambda s, projects_root=projects_root: orig_res(s, projects_root=projects_root))
    for mod in ("factory.projects", "factory.scroll_api", "factory.scroll_stamp"):
        monkeypatch.setattr(f"{mod}.ensure_project_dir", lambda s, projects_root=projects_root: orig_ens(s, projects_root=projects_root))


def test_deterministic_repo_audit_empty_populated_and_noise_filter(tmp_path: Path) -> None:
    nb_root, proj_root = tmp_path / "notebooks", tmp_path / "projects"
    nb_store.ensure_bucket(nb_root, "green-app", kind="project", projects_root=proj_root)
    gdir = projects_mod.ensure_project_dir("green-app", projects_root=proj_root)
    for noise in ("demo.egg-info/PKG-INFO", ".pytest_cache/v/cache", ".ruff_cache/0.1/hash"):
        p = gdir / noise
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("noise\n", encoding="utf-8")

    empty_bp = bp_mod.load_blueprint(nb_root, "green-app", projects_root=proj_root)
    assert empty_bp["phase"] == 1 and empty_bp["filled_count"] == 0
    assert len(bp_mod.SLOT_KEYS) == 4 and "phase_cutline" not in empty_bp["slots"]
    assert empty_bp["slots"]["repo_state"] == "" and empty_bp["slots"]["stack_profile"] == ""
    tree = fs_tree.list_tree_dir({"workspace": gdir}, "workspace", "")
    assert [e["name"] for e in tree["entries"]] == [".gitignore"] and tree["file_count"] == 1

    nb_store.ensure_bucket(nb_root, "vite-app", kind="project", projects_root=proj_root)
    pdir = projects_mod.ensure_project_dir("vite-app", projects_root=proj_root)
    (pdir / "package.json").write_text('{"name":"vite-app"}\n', encoding="utf-8")
    (pdir / "main.js").write_text("console.log('hi');\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=pdir, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@t", "commit", "-m", "feat: bootstrap vite"],
        cwd=pdir, check=True, capture_output=True,
    )
    pop_bp = bp_mod.load_blueprint(nb_root, "vite-app", projects_root=proj_root)
    assert "package.json" in pop_bp["slots"]["repo_state"] and "bootstrap vite" in pop_bp["slots"]["repo_state"]
    assert pop_bp["slots"]["stack_profile"] == "web-app" and pop_bp["filled_count"] == 2

    nb_store.ensure_bucket(nb_root, "plain-notes", kind="notebook", projects_root=proj_root)
    with pytest.raises(ValueError, match="only available for projects"):
        bp_mod.load_blueprint(nb_root, "plain-notes", projects_root=proj_root)


def test_user_lock_protection_unlock_and_compile_spec(tmp_path: Path) -> None:
    nb_root, proj_root = tmp_path / "notebooks", tmp_path / "projects"
    nb_store.ensure_bucket(nb_root, "orb-app", kind="project", projects_root=proj_root)
    projects_mod.ensure_project_dir("orb-app", projects_root=proj_root)

    saved = bp_mod.save_blueprint(
        nb_root, "orb-app",
        {"core_goal": "Interactive 3D orb", "stack_profile": "web-app", "libraries": ["three", "zustand"]},
        user_edit=True, projects_root=proj_root,
    )
    assert set(saved["locked"]) == {"core_goal", "stack_profile"}
    after_ai = bp_mod.save_blueprint(
        nb_root, "orb-app",
        {"core_goal": "AI overwrite attempt", "libraries_boundaries": "Client-only WebGL", "libraries": ["vitest"]},
        user_edit=False, projects_root=proj_root,
    )
    assert after_ai["slots"]["core_goal"] == "Interactive 3D orb"
    assert after_ai["slots"]["libraries_boundaries"] == "Client-only WebGL"
    assert after_ai["libraries"] == ["three", "zustand", "vitest"]
    unlocked = bp_mod.save_blueprint(nb_root, "orb-app", {"unlock": ["core_goal"]}, user_edit=True, projects_root=proj_root)
    assert "core_goal" not in unlocked["locked"]
    ai_ok = bp_mod.save_blueprint(nb_root, "orb-app", {"core_goal": "Updated goal"}, user_edit=False, projects_root=proj_root)
    assert ai_ok["slots"]["core_goal"] == "Updated goal"

    spec = bp_mod.compile_blueprint_spec(ai_ok, "orb-app")
    assert "# orb-app — Phase 1 Blueprint Specification" in spec and "Updated goal" in spec
    assert "## 5. Background Phase Execution Contract" in spec
    assert "3-5 atomic slices" in spec and "1-2 files per slice" in spec and "npm run build" in spec
    assert "### Libraries\n- three\n- zustand\n- vitest" in spec

    static_spec = bp_mod.compile_blueprint_spec(
        {"phase": 2, "slots": {"stack_profile": "web-static", "repo_state": "Existing repo", "core_goal": "HUD"}}, "hud"
    )
    assert "Incremental Phase 2" in static_spec and "node --check" in static_spec
    cli_spec = bp_mod.compile_blueprint_spec(
        {"phase": 1, "slots": {"stack_profile": "python-cli", "core_goal": "CLI"}}, "cli-tool"
    )
    assert "ruff check ." in cli_spec and "pytest -q" in cli_spec


def test_turn_qa_non_mutation_kv_tail_and_project_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    nb_root, proj_root = tmp_path / "notebooks", tmp_path / "projects"
    _patch_projects_root(monkeypatch, proj_root)
    nb_store.ensure_bucket(nb_root, "qa-proj", instructions="Keep it crisp", kind="project", projects_root=proj_root)
    projects_mod.ensure_project_dir("qa-proj", projects_root=proj_root)
    nb_store.ensure_bucket(nb_root, "notes-only", kind="notebook", projects_root=proj_root)

    seen_messages: list[list[dict[str, str]]] = []
    replies = iter([
        "Notes answer without blueprint.",
        "Just explaining how git rebase works.",
        'Great! Let us build it.\n<!--BLUEPRINT_PATCH {"core_goal":"CLI habit tracker","stack_profile":"python-cli"} -->',
        'Grill risks.\n<!--BLUEPRINT_PATCH {"core_goal":"Should not overwrite on /grill"} -->',
    ])

    def _fake_llm(messages: list[dict[str, str]], **_kw: Any) -> dict[str, Any]:
        seen_messages.append(messages)
        return {"content": next(replies), "prompt_tokens": 20, "completion_tokens": 10, "latency_s": 0.1, "tps": 100.0}

    monkeypatch.setattr(scroll_mod, "call_llm", _fake_llm)

    nb_out = scroll_mod.run_research_turn(notebook="notes-only", chat_id="c1", user_text="hi", root=nb_root)
    assert "blueprint" not in nb_out and "BLUEPRINT_PATCH" not in seen_messages[0][-1]["content"]

    qa_out = scroll_mod.run_research_turn(notebook="qa-proj", chat_id="c1", user_text="How does git rebase work?", root=nb_root)
    sys_msg, user_msg = seen_messages[1][0]["content"], seen_messages[1][-1]["content"]
    assert "Project Context" not in sys_msg
    assert sys_msg.index("Project Preferences") < sys_msg.index("Current Project State")
    assert "[Project Context]" in user_msg
    assert "phase_cutline" not in user_msg
    assert not (nb_root / "qa-proj" / "blueprint.json").exists() and qa_out["blueprint"]["filled_count"] == 0

    ref_out = scroll_mod.run_research_turn(notebook="qa-proj", chat_id="c1", user_text="Build a Python CLI habit tracker", root=nb_root)
    assert "BLUEPRINT_PATCH" not in ref_out["reply"]
    assert ref_out["blueprint"]["slots"]["core_goal"] == "CLI habit tracker"
    assert ref_out["blueprint"]["slots"]["stack_profile"] == "python-cli"

    grill_out = scroll_mod.run_research_turn(notebook="qa-proj", chat_id="c1", user_text="/grill check risks", root=nb_root)
    assert "BLUEPRINT_PATCH" not in grill_out["reply"]
    assert grill_out["blueprint"]["slots"]["core_goal"] == "CLI habit tracker"


def test_blueprint_build_keeps_phase_and_records_active_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    nb_root, proj_root, board_root = tmp_path / "notebooks", tmp_path / "projects", tmp_path / "board"
    _patch_projects_root(monkeypatch, proj_root)
    nb_store.ensure_bucket(nb_root, "plain-nb", kind="notebook", projects_root=proj_root)
    nb_store.ensure_bucket(nb_root, "ship-app", kind="project", projects_root=proj_root)
    pdir = projects_mod.ensure_project_dir("ship-app", projects_root=proj_root)

    res_err = scroll_api.handle_scroll_get("/api/scroll/blueprint", "project=plain-nb", notebooks_root=nb_root)
    assert res_err is not None and res_err[1] == HTTPStatus.BAD_REQUEST

    bad_build = scroll_api.handle_scroll_post(
        "/api/scroll/blueprint/build", {"notebook": "ship-app", "chat_id": "chat-1", "auto_start": True},
        notebooks_root=nb_root, board_root=board_root,
    )
    assert bad_build is not None and bad_build[1] == HTTPStatus.BAD_REQUEST

    saved_res = scroll_api.handle_scroll_post(
        "/api/scroll/blueprint",
        {
            "project": "ship-app", "libraries": ["none"],
            "slots": {
                "stack_profile": "web-static", "core_goal": "Single-page Pomodoro timer",
                "libraries_boundaries": "Vanilla JS + localStorage only",
            },
        },
        notebooks_root=nb_root, board_root=board_root,
    )
    assert saved_res is not None and saved_res[1] == HTTPStatus.OK and saved_res[0]["filled_count"] == 3

    monkeypatch.setattr(
        "factory.lead_dev.plan_spec",
        lambda *_a, **_k: LeadDevPlan(status="ready", work_orders=[
            WorkOrder(id="WO-S1", title="Timer engine", goal="Build timer", target_files=["timer.js"]),
            WorkOrder(id="WO-S2", title="Timer UI", goal="Build HTML/CSS", target_files=["index.html"]),
        ]),
    )
    build_res = scroll_api.handle_scroll_post(
        "/api/scroll/blueprint/build", {"notebook": "ship-app", "chat_id": "chat-42", "auto_start": True},
        notebooks_root=nb_root, board_root=board_root,
    )
    assert build_res is not None and build_res[1] == HTTPStatus.OK
    payload = build_res[0]
    assert payload["phase"] == 1 and payload["blueprint"]["phase"] == 1
    assert payload["blueprint"]["active_order_id"] == payload["order_id"]
    assert payload["blueprint"]["phase_history"] == []
    assert payload["blueprint"]["slots"]["core_goal"] == "Single-page Pomodoro timer"
    assert payload["queued"] is True and len(payload["slices"]) == 2
    assert "Background Phase Execution Contract" in (pdir / "PROJECT_SPEC.md").read_text(encoding="utf-8")

    queued = list_orders(board_root, "queue")
    assert len(queued) == 1 and queued[0].id == payload["order_id"] and queued[0].source_chat_id == "chat-42"
    persisted = json.loads((nb_root / "ship-app" / "blueprint.json").read_text(encoding="utf-8"))
    assert persisted["phase"] == 1 and persisted["active_order_id"] == payload["order_id"]
