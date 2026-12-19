"""Unit tests for 3-section workspace kinds, auto-migration, promote, sync, and archive."""

from __future__ import annotations

import json
from http import HTTPStatus
from pathlib import Path

import pytest

from factory.board import list_orders
from factory.lead_dev import save_drafts
from factory.notebooks import (
    ARCHIVE_BUCKET,
    CHATS_BUCKET,
    ensure_bucket,
    get_bucket_kind,
    list_workspace,
    save_chat,
)
from factory.projects import ensure_project_repo, resolve_project_dir
from factory.schemas import WorkOrder
from factory.scroll_api import handle_scroll_get, handle_scroll_post


def _patch_projects(monkeypatch: pytest.MonkeyPatch, projects_root: Path) -> None:
    monkeypatch.setattr("factory.projects.DEFAULT_PROJECTS_ROOT", projects_root)
    monkeypatch.setattr(
        "factory.scroll_api.ensure_project_dir",
        lambda slug: ensure_project_repo(slug, projects_root=projects_root),
    )
    monkeypatch.setattr(
        "factory.scroll_api.resolve_project_dir",
        lambda slug: resolve_project_dir(slug, projects_root=projects_root),
    )


def test_auto_classification_notebook_vs_project_without_meta(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nb_root, proj_root = tmp_path / "notebooks", tmp_path / "projects"
    _patch_projects(monkeypatch, proj_root)

    ensure_bucket(nb_root, "research-notes")
    ensure_bucket(nb_root, "legacy-app")
    ensure_project_repo("legacy-app", projects_root=proj_root)

    assert not (nb_root / "research-notes" / "meta.json").exists()
    assert not (nb_root / "legacy-app" / "meta.json").exists()
    assert get_bucket_kind(nb_root, "research-notes") == "notebook"
    assert get_bucket_kind(nb_root, "legacy-app") == "project"

    ws = list_workspace(nb_root)
    by_slug = {b["slug"]: b for b in ws["notebooks"]}
    assert by_slug["research-notes"]["kind"] == "notebook"
    assert by_slug["legacy-app"]["kind"] == "project"
    assert [p["slug"] for p in ws["projects"]] == ["legacy-app"]


def test_create_notebook_does_not_init_project_repo_and_promote_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nb_root, proj_root, board_root = tmp_path / "nb", tmp_path / "projects", tmp_path / "board"
    _patch_projects(monkeypatch, proj_root)

    res = handle_scroll_post(
        "/api/scroll/notebooks",
        {"name": "Idea Pad", "kind": "notebook", "instructions": "Be brief."},
        notebooks_root=nb_root,
        board_root=board_root,
    )
    assert res is not None
    nb, status = res
    assert status == HTTPStatus.OK
    assert nb["slug"] == "idea-pad" and nb["kind"] == "notebook"
    assert json.loads((nb_root / "idea-pad" / "meta.json").read_text())["kind"] == "notebook"
    assert not (proj_root / "idea-pad").exists()

    # Tree endpoint refuses to auto-init a repo for an explicit notebook
    tree_res = handle_scroll_get("/api/scroll/tree", "project=idea-pad", notebooks_root=nb_root)
    assert tree_res is not None and tree_res[1] == HTTPStatus.BAD_REQUEST
    assert not (proj_root / "idea-pad").exists()

    # Promote to project updates meta.json and initializes git repo
    prom_res = handle_scroll_post(
        "/api/scroll/promote",
        {"notebook": "idea-pad"},
        notebooks_root=nb_root,
        board_root=board_root,
    )
    assert prom_res is not None
    promoted, prom_status = prom_res
    assert prom_status == HTTPStatus.OK
    assert promoted["kind"] == "project"
    assert json.loads((nb_root / "idea-pad" / "meta.json").read_text())["kind"] == "project"
    assert (proj_root / "idea-pad" / ".git").is_dir()


def test_create_project_inits_repo_and_preserves_sync_and_safe_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nb_root, proj_root, board_root = tmp_path / "nb", tmp_path / "projects", tmp_path / "board"
    _patch_projects(monkeypatch, proj_root)

    res = handle_scroll_post(
        "/api/scroll/notebooks",
        {"name": "Alpha App", "kind": "project"},
        notebooks_root=nb_root,
        board_root=board_root,
    )
    assert res is not None and res[1] == HTTPStatus.OK
    assert res[0]["kind"] == "project"
    assert (proj_root / "alpha-app" / ".git").is_dir()

    save_chat(nb_root, CHATS_BUCKET, {"id": "c-sync", "title": "Init", "messages": []})
    save_drafts(
        [WorkOrder(id="WO-SYNC-1", title="Init", project="general", goal="G", source_chat_id="c-sync")],
        board_root / "drafts",
    )

    move_res = handle_scroll_post(
        "/api/scroll/move",
        {"from_bucket": CHATS_BUCKET, "to_bucket": "alpha-app", "chat_id": "c-sync"},
        notebooks_root=nb_root,
        board_root=board_root,
    )
    assert move_res is not None and move_res[1] == HTTPStatus.OK
    assert list_orders(board_root, "draft")[0].project == "alpha-app"

    ren_res = handle_scroll_post(
        "/api/scroll/rename",
        {"kind": "project", "notebook": "alpha-app", "title": "alpha-v2"},
        notebooks_root=nb_root,
        board_root=board_root,
    )
    assert ren_res is not None and ren_res[1] == HTTPStatus.OK
    assert list_orders(board_root, "draft")[0].project == "alpha-v2"
    assert json.loads((nb_root / "alpha-v2" / "meta.json").read_text())["kind"] == "project"

    # Archiving deletes only metadata into _archive, never touching ~/projects/<slug>
    del_res = handle_scroll_post(
        "/api/scroll/delete",
        {"kind": "project", "notebook": "alpha-v2"},
        notebooks_root=nb_root,
        board_root=board_root,
    )
    assert del_res is not None and del_res[1] == HTTPStatus.OK
    assert (nb_root / ARCHIVE_BUCKET / "notebooks" / del_res[0]["archived"]).is_dir()
    assert (proj_root / "alpha-app" / ".git").is_dir()
