"""Wave 5.1 unit tests: build-reply endpoint, What-vs-How architect prompt, and blueprint compat."""

from __future__ import annotations

import json
from http import HTTPStatus
from pathlib import Path
from typing import Any

import pytest

from factory import blueprint as bp_mod
from factory import notebooks as nb_store
from factory import projects as projects_mod
from factory import scroll as scroll_mod
from factory import scroll_api
from factory.board import list_orders
from factory.lead_dev import LeadDevPlan
from factory.pause_ctrl import set_paused
from factory.schemas import WorkOrder
from factory.ui_routes import dispatch_post


def _patch_roots(monkeypatch: pytest.MonkeyPatch, nb_root: Path, proj_root: Path) -> None:
    orig_res, orig_ens = projects_mod.resolve_project_dir, projects_mod.ensure_project_dir
    monkeypatch.setattr("factory.notebooks.DEFAULT_ROOT", nb_root)
    monkeypatch.setattr("factory.projects.DEFAULT_PROJECTS_ROOT", proj_root)
    for mod in ("factory.projects", "factory.scroll", "factory.scroll_api", "factory.scroll_context"):
        monkeypatch.setattr(f"{mod}.resolve_project_dir", lambda s, projects_root=proj_root: orig_res(s, projects_root=projects_root))
    for mod in ("factory.projects", "factory.scroll_api", "factory.scroll_stamp"):
        monkeypatch.setattr(f"{mod}.ensure_project_dir", lambda s, projects_root=proj_root: orig_ens(s, projects_root=projects_root))


def test_build_reply_queues_and_drafts_without_core_goal_or_building_lockout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nb_root, proj_root, board_root = tmp_path / "notebooks", tmp_path / "projects", tmp_path / "board"
    _patch_roots(monkeypatch, nb_root, proj_root)
    nb_store.ensure_bucket(nb_root, "notes-nb", kind="notebook", projects_root=proj_root)
    nb_store.ensure_bucket(nb_root, "free-app", kind="project", projects_root=proj_root)
    projects_mod.ensure_project_dir("free-app", projects_root=proj_root)

    # Save background context ONLY (core_goal stays empty!)
    bp_mod.save_blueprint(
        nb_root, "free-app",
        {
            "slots": {"stack_profile": "web-app", "libraries_boundaries": "FastAPI + sqlite3"},
            "libraries": ["fastapi", "sqlite3"],
        },
        user_edit=True, projects_root=proj_root,
    )

    seen_specs: list[str] = []
    seen_libs: list[list[str]] = []

    def _fake_plan(spec_md: str, _repo: Path, **kw: Any) -> LeadDevPlan:
        seen_specs.append(spec_md)
        seen_libs.append(list(kw.get("libraries") or []))
        return LeadDevPlan(status="ready", work_orders=[
            WorkOrder(id="WO-S1", title="API endpoint", goal="Add export API", target_files=["api.py"]),
            WorkOrder(id="WO-S2", title="Export button", goal="Wire button", target_files=["app.js"]),
        ])

    monkeypatch.setattr("factory.lead_dev.plan_spec", _fake_plan)

    # 1) Rejects non-project notebook and empty content
    bad_nb = scroll_api.handle_scroll_post(
        "/api/scroll/build-reply", {"notebook": "notes-nb", "content": "Add button"},
        notebooks_root=nb_root, board_root=board_root,
    )
    assert bad_nb is not None and bad_nb[1] == HTTPStatus.BAD_REQUEST

    bad_empty = scroll_api.handle_scroll_post(
        "/api/scroll/build-reply", {"notebook": "free-app", "content": "   "},
        notebooks_root=nb_root, board_root=board_root,
    )
    assert bad_empty is not None and bad_empty[1] == HTTPStatus.BAD_REQUEST

    # 2) as_draft=False -> queues directly into queue/ with empty core_goal
    q_res = scroll_api.handle_scroll_post(
        "/api/scroll/build-reply",
        {
            "notebook": "free-app",
            "chat_id": "chat-9",
            "content": "## CSV Export\nAdd a button that downloads all tasks as UTF-8 CSV.",
            "as_draft": False,
        },
        notebooks_root=nb_root, board_root=board_root,
    )
    assert q_res is not None and q_res[1] == HTTPStatus.OK
    q_body = q_res[0]
    assert q_body["queued"] is True and q_body["as_draft"] is False
    assert q_body["title"] == "CSV Export" and len(q_body["slices"]) == 2
    assert any(o.id == q_body["order_id"] for o in list_orders(board_root, "queue"))
    assert "web-app" in seen_specs[0] and "FastAPI + sqlite3" in seen_specs[0]
    assert "downloads all tasks as UTF-8 CSV" in seen_specs[0]
    assert seen_libs[0] == ["fastapi", "sqlite3"]

    # 3) While first WO is in queue (phase_stage == 'building'), a second build-reply as_draft=True STILL succeeds!
    d_res = scroll_api.handle_scroll_post(
        "/api/scroll/build-reply",
        {
            "notebook": "free-app",
            "chat_id": "chat-9",
            "content": "Add keyboard shortcut Ctrl+K to open search.",
            "as_draft": True,
        },
        notebooks_root=nb_root, board_root=board_root,
    )
    assert d_res is not None and d_res[1] == HTTPStatus.OK
    d_body = d_res[0]
    assert d_body["queued"] is False and d_body["as_draft"] is True
    assert any(o.id == d_body["order_id"] for o in list_orders(board_root, "draft"))

    # 4) Global pause blocks /api/scroll/build-reply with 409 via dispatch_post
    set_paused(board_root, True)
    paused_body, paused_status = dispatch_post(
        "/api/scroll/build-reply",
        {"notebook": "free-app", "content": "Paused edit", "as_draft": False},
        tmp_path, board_root,
    )
    assert paused_status == HTTPStatus.CONFLICT and "paused" in paused_body["error"].lower()


def test_what_vs_how_architect_tail_scoped_to_projects_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nb_root, proj_root = tmp_path / "notebooks", tmp_path / "projects"
    _patch_roots(monkeypatch, nb_root, proj_root)
    nb_store.ensure_bucket(nb_root, "arch-proj", kind="project", projects_root=proj_root)
    projects_mod.ensure_project_dir("arch-proj", projects_root=proj_root)
    nb_store.ensure_bucket(nb_root, "research-nb", kind="notebook", projects_root=proj_root)
    bp_mod.save_blueprint(
        nb_root, "arch-proj",
        {"upcoming_phases": [{"title": "Offline Sync", "summary": "Queue writes locally"}]},
        user_edit=True, projects_root=proj_root,
    )

    captured: list[list[dict[str, str]]] = []
    monkeypatch.setattr(
        scroll_mod, "call_llm",
        lambda msgs, **_kw: (captured.append(msgs), {"content": "Plan ready.", "prompt_tokens": 12, "completion_tokens": 8, "latency_s": 0.05, "tps": 120.0})[1],
    )

    scroll_mod.run_research_turn(notebook="_chats", chat_id="c1", user_text="hi", root=nb_root)
    scroll_mod.run_research_turn(notebook="research-nb", chat_id="c2", user_text="notes", root=nb_root)
    scroll_mod.run_research_turn(notebook="arch-proj", chat_id="c3", user_text="plan sync", root=nb_root)

    for non_proj in (captured[0], captured[1]):
        joined = "\n".join(m["content"] for m in non_proj)
        assert "Strict What vs. How" not in joined
        assert "Slice 1 / Slice 2" not in joined
        assert "⚡ Build This" not in joined

    sys_msg, user_msg = captured[2][0]["content"], captured[2][-1]["content"]
    assert "Strict What vs. How" not in sys_msg and "Offline Sync" not in sys_msg
    for token in (
        "[Project Context]", "Strict What vs. How", "⚡ Build This",
        "Slice 1 / Slice 2", "Touch:", "Lead Dev", "Offline Sync",
    ):
        assert token in user_msg
    assert "Approve & Build" not in user_msg
    assert "Always target the active Phase" not in user_msg


def test_backward_compatible_blueprint_upcoming_and_phase_history_loading(tmp_path: Path) -> None:
    nb_root, proj_root = tmp_path / "notebooks", tmp_path / "projects"
    nb_store.ensure_bucket(nb_root, "compat-proj", kind="project", projects_root=proj_root)
    projects_mod.ensure_project_dir("compat-proj", projects_root=proj_root)
    raw = {
        "phase": 3,
        "built_phases": [
            {"phase": 1, "order_id": "WO-1", "stamped_at": "2026-12-01T00:00:00Z", "slots": {"core_goal": "MVP"}},
            {"phase": 2, "order_id": "WO-2", "committed_at": "2026-12-02T00:00:00Z", "slots": {"core_goal": "Charts"}},
        ],
        "slots": {"stack_profile": "web-app", "libraries_boundaries": "FastAPI", "phase_cutline": "legacy"},
        "libraries": ["fastapi"],
        "upcoming_phases": [
            {"id": "up-1", "title": "Auth", "summary": "Magic link sign-in"},
            "Dark Theme",
        ],
    }
    (nb_root / "compat-proj" / "blueprint.json").write_text(json.dumps(raw), encoding="utf-8")

    bp = bp_mod.load_blueprint(nb_root, "compat-proj", projects_root=proj_root)
    assert bp["phase"] == 3 and bp["slots"]["stack_profile"] == "web-app"
    assert "phase_cutline" not in bp["slots"]
    assert len(bp["phase_history"]) == 2 and bp["phase_history"][0]["order_id"] == "WO-1"
    assert [i["title"] for i in bp["upcoming_phases"]] == ["Auth", "Dark Theme"]
    assert bp["upcoming_phases"][0]["summary"] == "Magic link sign-in"
