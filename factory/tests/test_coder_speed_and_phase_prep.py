"""Unit tests for Coder timeout/prompt speedups, Lead Dev pip gate, and Phase N+1 (Prep)."""

from __future__ import annotations

import json
import subprocess
from http import HTTPStatus
from pathlib import Path
from unittest.mock import patch

import pytest

from factory import blueprint as bp_mod
from factory import notebooks as nb_store
from factory import projects as projects_mod
from factory import scroll_api
from factory.board import list_orders
from factory.lead_dev import SYSTEM_PROMPT, LeadDevPlan, build_lead_dev_prompt
from factory.lead_dev_validate import validate_and_sanitize_plan
from factory.runner_coder import (
    DEFAULT_CODER_TIMEOUT_S,
    MAX_CODER_TIMEOUT_S,
    MIN_CODER_TIMEOUT_S,
    build_coder_prompt,
    default_coder,
    resolve_coder_timeout_s,
)
from factory.schemas import WorkOrder


def _patch_roots(monkeypatch: pytest.MonkeyPatch, nb_root: Path, proj_root: Path) -> None:
    orig_res, orig_ens = projects_mod.resolve_project_dir, projects_mod.ensure_project_dir
    monkeypatch.setattr("factory.notebooks.DEFAULT_ROOT", nb_root)
    monkeypatch.setattr("factory.projects.DEFAULT_PROJECTS_ROOT", proj_root)
    for mod in ("factory.projects", "factory.scroll_api", "factory.scroll_stamp"):
        monkeypatch.setattr(f"{mod}.ensure_project_dir", lambda s, projects_root=proj_root: orig_ens(s, projects_root=projects_root))
    for mod in ("factory.projects", "factory.scroll_api"):
        monkeypatch.setattr(f"{mod}.resolve_project_dir", lambda s, projects_root=proj_root: orig_res(s, projects_root=projects_root))


def test_coder_timeout_default_900s_and_env_override_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CAULDRON_CODER_TIMEOUT_S", raising=False)
    assert DEFAULT_CODER_TIMEOUT_S == 900
    assert resolve_coder_timeout_s() == 900

    monkeypatch.setenv("CAULDRON_CODER_TIMEOUT_S", "1200")
    assert resolve_coder_timeout_s() == 1200

    monkeypatch.setenv("CAULDRON_CODER_TIMEOUT_S", "not-an-int")
    assert resolve_coder_timeout_s() == 900

    monkeypatch.setenv("CAULDRON_CODER_TIMEOUT_S", "5")
    assert resolve_coder_timeout_s() == MIN_CODER_TIMEOUT_S

    monkeypatch.setenv("CAULDRON_CODER_TIMEOUT_S", "99999")
    assert resolve_coder_timeout_s() == MAX_CODER_TIMEOUT_S

    seen_timeouts: list[int] = []

    def fake_run_cmd(_cmd: list[str], _cwd: Path, timeout_s: int = 300) -> tuple[int, str]:
        seen_timeouts.append(timeout_s)
        return 0, "ok"

    monkeypatch.delenv("CAULDRON_CODER_TIMEOUT_S", raising=False)
    with (
        patch("factory.runner_coder.sandbox_available", return_value=False),
        patch("factory.runner_coder.run_cmd", side_effect=fake_run_cmd),
    ):
        default_coder("Do work", tmp_path, model="local-coder")
        monkeypatch.setenv("CAULDRON_CODER_TIMEOUT_S", "1050")
        default_coder("Do work", tmp_path, model="local-coder")

    assert seen_timeouts == [900, 1050]


def test_coder_prompt_prefixes_static_sandbox_environment_block(tmp_path: Path) -> None:
    order = WorkOrder(id="WO-42", title="API", goal="Build endpoint", target_files=["api.py"])
    prompt = build_coder_prompt(order, repo_root=tmp_path)

    assert prompt.startswith("## Sandbox Environment (Pre-Verified)\n")
    assert prompt.index("## Sandbox Environment (Pre-Verified)") < prompt.index("Work Order WO-42:")
    for token in (
        "Python 3.11", "Node.js", "npm", "git", "ruff check --isolated", "pytest",
        "fastapi", "uvicorn", "sqlalchemy", "pydantic", "httpx", "python-multipart",
        "find /workspace", "internal reasoning concise",
    ):
        assert token in prompt


def test_lead_dev_tighter_slices_and_pip_install_rejection() -> None:
    assert "1 core module + its unit test file" in SYSTEM_PROMPT
    assert "api.py + server.py" in SYSTEM_PROMPT
    prompt = build_lead_dev_prompt("Build API service", "=== REPO FILE TREE ===\napp.py")
    assert "1 core module + its unit test file" in prompt
    assert "4-7 minute" in prompt

    plan = LeadDevPlan(
        status="ready",
        work_orders=[
            WorkOrder(
                id="WO-1", title="Setup", goal="Install deps", target_files=["app.py"],
                acceptance_tests=["pip install fastapi && pytest -q", "pip3 install httpx"],
            ),
            WorkOrder(
                id="WO-2", title="CLI", goal="Run test", target_files=["cli.py"],
                acceptance_tests=["python -m pip install pydantic", "python3 -m pip install uvicorn"],
            ),
            WorkOrder(
                id="WO-3", title="Clean", goal="Valid test", target_files=["ok.py"],
                acceptance_tests=["pytest -q", "ruff check --isolated ok.py"],
            ),
        ],
    )
    _, errors = validate_and_sanitize_plan(plan)
    assert len(errors) == 4
    assert all("pip install" in e and "PEP 668" in e for e in errors)


def test_next_phase_draft_save_stage_and_promotion_on_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nb_root, proj_root, board_root = tmp_path / "notebooks", tmp_path / "projects", tmp_path / "board"
    _patch_roots(monkeypatch, nb_root, proj_root)
    nb_store.ensure_bucket(nb_root, "prep-app", kind="project", projects_root=proj_root)
    pdir = projects_mod.ensure_project_dir("prep-app", projects_root=proj_root)

    bp_mod.save_blueprint(
        nb_root, "prep-app",
        {
            "slots": {
                "stack_profile": "python-cli",
                "core_goal": "Phase 1 parser",
                "libraries_boundaries": "stdlib sqlite3 only",
            },
            "libraries": ["sqlite3", "pytest"],
        },
        user_edit=True, projects_root=proj_root,
    )

    # Without active_order_id, next_prep edits are rejected
    blocked = scroll_api.handle_scroll_post(
        "/api/scroll/blueprint",
        {"project": "prep-app", "phase_mode": "next_prep", "slots": {"core_goal": "Too early"}},
        notebooks_root=nb_root, board_root=board_root,
    )
    assert blocked is not None and blocked[1] == HTTPStatus.BAD_REQUEST

    bp_mod.record_active_order(nb_root, "prep-app", "WO-501", projects_root=proj_root)

    # Save next_phase_draft via POST /api/scroll/blueprint (phase_mode="next_prep")
    saved = scroll_api.handle_scroll_post(
        "/api/scroll/blueprint",
        {"project": "prep-app", "phase_mode": "next_prep", "slots": {"core_goal": "Phase 2 REST layer"}},
        notebooks_root=nb_root, board_root=board_root,
    )
    assert saved is not None and saved[1] == HTTPStatus.OK
    draft = saved[0]["next_phase_draft"]
    assert draft is not None
    assert draft["slots"]["core_goal"] == "Phase 2 REST layer"
    assert draft["slots"]["stack_profile"] == "python-cli"
    assert draft["slots"]["libraries_boundaries"] == "stdlib sqlite3 only"
    assert draft["libraries"] == ["sqlite3", "pytest"]
    assert saved[0]["slots"]["core_goal"] == "Phase 1 parser"

    # Staging next_prep via build forces Draft (auto_start=False) and keeps Phase 1 active_order_id
    monkeypatch.setattr(
        "factory.lead_dev.plan_spec",
        lambda *_a, **_k: LeadDevPlan(
            status="ready", work_orders=[WorkOrder(id="S1", title="REST", goal="REST", target_files=["api.py"])]
        ),
    )
    staged = scroll_api.handle_scroll_post(
        "/api/scroll/blueprint/build",
        {"notebook": "prep-app", "phase_mode": "next_prep", "auto_start": True},
        notebooks_root=nb_root, board_root=board_root,
    )
    assert staged is not None and staged[1] == HTTPStatus.OK
    assert staged[0]["phase"] == 2 and staged[0]["queued"] is False
    assert staged[0]["blueprint"]["active_order_id"] == "WO-501"
    assert len(list_orders(board_root, "draft")) == 1 and list_orders(board_root, "queue") == []

    # Merge Phase 1 code to disk and run commit_blueprint_phase -> promotes draft & refreshes repo_state
    (pdir / "parser.py").write_text("def parse(): return 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=pdir, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@t", "commit", "-m", "feat: phase 1 parser"],
        cwd=pdir, check=True, capture_output=True,
    )
    committed = bp_mod.commit_blueprint_phase(nb_root, "prep-app", "WO-501", projects_root=proj_root)
    assert committed["phase"] == 2 and committed["active_order_id"] is None
    assert committed["next_phase_draft"] is None
    assert committed["slots"]["core_goal"] == "Phase 2 REST layer"
    assert committed["slots"]["stack_profile"] == "python-cli"
    assert committed["slots"]["libraries_boundaries"] == "stdlib sqlite3 only"
    assert "parser.py" in committed["slots"]["repo_state"]
    assert committed["phase_history"][0]["slots"]["core_goal"] == "Phase 1 parser"
    persisted = json.loads((nb_root / "prep-app" / "blueprint.json").read_text(encoding="utf-8"))
    assert persisted["next_phase_draft"] is None and persisted["slots"]["core_goal"] == "Phase 2 REST layer"
