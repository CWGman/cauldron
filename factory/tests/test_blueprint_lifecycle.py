"""Unit & API tests for Save-Checkpoint-gated Blueprint phase lifecycle & history guards."""

from __future__ import annotations

import json
import subprocess
from http import HTTPStatus
from pathlib import Path

import pytest

from factory import blueprint as bp_mod
from factory import notebooks as nb_store
from factory import projects as projects_mod
from factory import scroll_api
from factory.schemas import WorkOrder
from factory.ui_checkpoints import post_save_checkpoint


def _patch_roots(monkeypatch: pytest.MonkeyPatch, nb_root: Path, proj_root: Path) -> None:
    orig_res, orig_ens = projects_mod.resolve_project_dir, projects_mod.ensure_project_dir
    monkeypatch.setattr("factory.notebooks.DEFAULT_ROOT", nb_root)
    monkeypatch.setattr("factory.projects.DEFAULT_PROJECTS_ROOT", proj_root)
    for mod in ("factory.projects", "factory.scroll_api", "factory.ui_state"):
        if hasattr(__import__(mod, fromlist=["ensure_project_dir"]), "ensure_project_dir"):
            monkeypatch.setattr(f"{mod}.ensure_project_dir", lambda s, projects_root=proj_root: orig_ens(s, projects_root=projects_root))
    for mod in ("factory.projects", "factory.scroll_api"):
        monkeypatch.setattr(f"{mod}.resolve_project_dir", lambda s, projects_root=proj_root: orig_res(s, projects_root=projects_root))


def test_save_checkpoint_commits_phase_and_unlocks_phase_two(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nb_root, proj_root, board_root = tmp_path / "notebooks", tmp_path / "projects", tmp_path / "board"
    _patch_roots(monkeypatch, nb_root, proj_root)
    nb_store.ensure_bucket(nb_root, "vault-app", kind="project", projects_root=proj_root)
    pdir = projects_mod.ensure_project_dir("vault-app", projects_root=proj_root)

    bp_mod.save_blueprint(
        nb_root,
        "vault-app",
        {
            "slots": {
                "stack_profile": "python-cli",
                "core_goal": "Phase 1 CLI vault",
                "libraries_boundaries": "stdlib sqlite3 only",
            },
            "libraries": ["sqlite3", "pytest"],
        },
        user_edit=True,
        projects_root=proj_root,
    )
    bp_mod.record_active_order(nb_root, "vault-app", "WO-101", projects_root=proj_root)

    (pdir / "vault.py").write_text("print('vault')\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=pdir, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@t", "commit", "-m", "feat: phase 1 vault"],
        cwd=pdir, check=True, capture_output=True,
    )

    complete_dir = board_root / "complete"
    complete_dir.mkdir(parents=True, exist_ok=True)
    wo = WorkOrder(id="WO-101", title="vault-app — Phase 1", project="vault-app", goal="Build vault", status="complete")
    (complete_dir / "WO-101.json").write_text(wo.model_dump_json(indent=2), encoding="utf-8")

    res = post_save_checkpoint({"order_id": "WO-101"}, pdir, board_root)
    assert res["status"] == "saved" and res["order_id"] == "WO-101"
    bp2 = res["blueprint"]
    assert bp2["phase"] == 2
    assert bp2["active_order_id"] is None
    assert "core_goal" not in bp2["locked"]
    assert bp2["slots"]["core_goal"] == ""
    assert bp2["slots"]["stack_profile"] == "python-cli"
    assert bp2["slots"]["libraries_boundaries"] == "stdlib sqlite3 only"
    assert bp2["libraries"] == ["sqlite3", "pytest"]
    assert "vault.py" in bp2["slots"]["repo_state"]
    assert len(bp2["phase_history"]) == 1
    h1 = bp2["phase_history"][0]
    assert h1["phase"] == 1 and h1["order_id"] == "WO-101" and h1["status"] == "saved"
    assert h1["slots"]["core_goal"] == "Phase 1 CLI vault"
    assert h1["libraries"] == ["sqlite3", "pytest"]

    # Idempotent if commit_blueprint_phase is called again with the same order_id
    again = bp_mod.commit_blueprint_phase(nb_root, "vault-app", "WO-101", projects_root=proj_root)
    assert again["phase"] == 2 and len(again["phase_history"]) == 1


def test_post_blueprint_rejects_archived_phase_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nb_root, proj_root, board_root = tmp_path / "notebooks", tmp_path / "projects", tmp_path / "board"
    _patch_roots(monkeypatch, nb_root, proj_root)
    nb_store.ensure_bucket(nb_root, "hist-app", kind="project", projects_root=proj_root)
    projects_mod.ensure_project_dir("hist-app", projects_root=proj_root)

    bp_mod.save_blueprint(nb_root, "hist-app", {"core_goal": "Phase 1 goal"}, user_edit=True, projects_root=proj_root)
    bp_mod.commit_blueprint_phase(nb_root, "hist-app", "WO-201", projects_root=proj_root)

    bad_phase = scroll_api.handle_scroll_post(
        "/api/scroll/blueprint",
        {"project": "hist-app", "phase": 1, "slots": {"core_goal": "Tamper Phase 1"}},
        notebooks_root=nb_root,
        board_root=board_root,
    )
    assert bad_phase is not None and bad_phase[1] == HTTPStatus.BAD_REQUEST

    bad_hist = scroll_api.handle_scroll_post(
        "/api/scroll/blueprint",
        {"project": "hist-app", "phase_history": []},
        notebooks_root=nb_root,
        board_root=board_root,
    )
    assert bad_hist is not None and bad_hist[1] == HTTPStatus.BAD_REQUEST

    ok_active = scroll_api.handle_scroll_post(
        "/api/scroll/blueprint",
        {"project": "hist-app", "phase": 2, "slots": {"core_goal": "Phase 2 goal"}},
        notebooks_root=nb_root,
        board_root=board_root,
    )
    assert ok_active is not None and ok_active[1] == HTTPStatus.OK
    assert ok_active[0]["slots"]["core_goal"] == "Phase 2 goal"
    assert ok_active[0]["phase_history"][0]["slots"]["core_goal"] == "Phase 1 goal"


def test_backward_compat_for_legacy_phase_cutline_and_built_phases(tmp_path: Path) -> None:
    nb_root, proj_root = tmp_path / "notebooks", tmp_path / "projects"
    nb_store.ensure_bucket(nb_root, "legacy-app", kind="project", projects_root=proj_root)
    projects_mod.ensure_project_dir("legacy-app", projects_root=proj_root)
    legacy = {
        "phase": 2,
        "built_phases": [{"phase": 1, "order_id": "WO-010", "stamped_at": "2026-12-10T00:00:00Z"}],
        "slots": {
            "repo_state": "Old repo",
            "stack_profile": "web-static",
            "core_goal": "Legacy goal",
            "libraries_boundaries": "Vanilla JS",
            "phase_cutline": "Old cutline field",
        },
        "libraries": ["none"],
        "locked": ["core_goal", "phase_cutline"],
    }
    (nb_root / "legacy-app" / "blueprint.json").write_text(json.dumps(legacy), encoding="utf-8")

    loaded = bp_mod.load_blueprint(nb_root, "legacy-app", projects_root=proj_root)
    assert loaded["phase"] == 2
    assert "phase_cutline" not in loaded["slots"] and "phase_cutline" not in loaded["locked"]
    assert loaded["filled_count"] == 4
    assert len(loaded["phase_history"]) == 1
    assert loaded["phase_history"][0]["order_id"] == "WO-010"
    assert loaded["phase_history"][0]["status"] == "saved"


def test_extract_blueprint_patch_ignores_legacy_cutline() -> None:
    reply = (
        "Sounds great — let's build a Vite dashboard.\n"
        '<!--BLUEPRINT_PATCH {"core_goal": "Live metrics", "stack_profile": "web-app", "phase_cutline": "ignored", "libraries": ["three", "zustand"]} -->'
    )
    clean, patch = bp_mod.extract_blueprint_patch(reply)
    assert clean == "Sounds great — let's build a Vite dashboard."
    assert patch == {"slots": {"core_goal": "Live metrics", "stack_profile": "web-app"}, "libraries": ["three", "zustand"]}

    clean_bad, patch_bad = bp_mod.extract_blueprint_patch("Answer body.\n<!--BLUEPRINT_PATCH {broken json -->")
    assert clean_bad == "Answer body." and patch_bad is None
    plain, patch_plain = bp_mod.extract_blueprint_patch("Just a normal answer.")
    assert plain == "Just a normal answer." and patch_plain is None
