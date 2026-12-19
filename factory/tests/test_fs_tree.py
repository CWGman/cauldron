from __future__ import annotations

import subprocess
from http import HTTPStatus
from pathlib import Path

import pytest

from factory.fs_tree import (
    build_allowed_roots,
    list_tree_dir,
    read_tree_diff,
    read_tree_file,
)
from factory.scroll_api import handle_scroll_get


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    for cmd in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.name", "Test"],
        ["git", "config", "user.email", "test@example.com"],
    ):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)


def _git_commit(repo: Path, msg: str) -> None:
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", msg], cwd=repo, check=True, capture_output=True)


def test_list_and_read_file(tmp_path: Path) -> None:
    repo = tmp_path / "sandbox"
    nb = tmp_path / "notebooks"
    repo.mkdir()
    nb.mkdir()
    (repo / "hello.py").write_text("print('hi')\n", encoding="utf-8")
    (repo / ".env").write_text("SECRET=123\n", encoding="utf-8")
    (repo / "__pycache__").mkdir()

    roots = build_allowed_roots(repo, nb)
    listing = list_tree_dir(roots, "workspace", "")
    names = [e["name"] for e in listing["entries"]]
    assert "hello.py" in names
    assert ".env" not in names
    assert "__pycache__" not in names
    assert listing["file_count"] == 1

    preview = read_tree_file(roots, "workspace", "hello.py")
    assert "print('hi')" in preview["content"]
    assert preview["truncated"] is False


def test_list_tree_counts_nested_files_excluding_noise_dirs(tmp_path: Path) -> None:
    repo = tmp_path / "proj"
    repo.mkdir()
    for rel in (
        "hello.py",
        "src/app.py",
        "tests/test_app.py",
        "dist/bundle.js",
        ".env",
        "node_modules/pkg/index.js",
        "__pycache__/app.cpython-314.pyc",
        ".cauldron/meta.json",
    ):
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x\n", encoding="utf-8")

    listing = list_tree_dir({"workspace": repo}, "workspace", "")
    assert listing["file_count"] == 4
    sub = list_tree_dir({"workspace": repo}, "workspace", "src")
    assert [e["name"] for e in sub["entries"]] == ["app.py"]
    assert "file_count" not in sub


def test_blocks_traversal_and_env(tmp_path: Path) -> None:
    repo = tmp_path / "sandbox"
    nb = tmp_path / "notebooks"
    repo.mkdir()
    nb.mkdir()
    (repo / ".env").write_text("SECRET=123\n", encoding="utf-8")
    roots = build_allowed_roots(repo, nb)

    with pytest.raises(PermissionError):
        read_tree_file(roots, "workspace", "../etc/passwd")
    with pytest.raises(PermissionError):
        read_tree_file(roots, "workspace", ".env")


def test_read_tree_diff_uncommitted_head_fallback_and_truncation(tmp_path: Path) -> None:
    repo = tmp_path / "proj"
    _init_repo(repo)
    (repo / "hello.py").write_text("line1 = 'v1'\nline2 = 'keep'\n", encoding="utf-8")
    _git_commit(repo, "init")

    (repo / "hello.py").write_text("line1 = 'v2'\nline2 = 'keep'\n", encoding="utf-8")
    roots = {"workspace": repo}
    res = read_tree_diff(roots, "workspace", "hello.py")
    assert res["path"] == "hello.py"
    assert res["truncated"] is False
    assert "@@" in res["diff"]
    assert "-line1 = 'v1'" in res["diff"]
    assert "+line1 = 'v2'" in res["diff"]

    clipped = read_tree_diff(roots, "workspace", "hello.py", max_chars=40)
    assert clipped["truncated"] is True
    assert clipped["diff"].endswith("... [truncated]")

    _git_commit(repo, "update hello")
    committed = read_tree_diff(roots, "workspace", "hello.py")
    assert "-line1 = 'v1'" in committed["diff"]
    assert "+line1 = 'v2'" in committed["diff"]


def test_read_tree_diff_blocks_traversal_symlinks_and_secrets(tmp_path: Path) -> None:
    repo = tmp_path / "proj"
    _init_repo(repo)
    outside = tmp_path / "outside.txt"
    outside.write_text("top-secret\n", encoding="utf-8")
    for rel in (".env", ".env.local", "sub/.env.prod", "priv.key", "cert.pem", "id_rsa"):
        f = repo / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("SECRET=1\n", encoding="utf-8")
    (repo / "escape.txt").symlink_to(outside)

    roots = {"workspace": repo}
    for bad in ("../outside.txt", "/etc/passwd", "escape.txt", ".env", ".env.local", "sub/.env.prod", "priv.key", "cert.pem", "id_rsa"):
        with pytest.raises(PermissionError):
            read_tree_diff(roots, "workspace", bad)


def test_scroll_diff_api_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    projects_root = tmp_path / "projects"
    demo = projects_root / "demo-app"
    _init_repo(demo)
    (demo / "hello.py").write_text("x = 1\n", encoding="utf-8")
    _git_commit(demo, "init")
    (demo / "hello.py").write_text("x = 2\n", encoding="utf-8")
    (demo / ".env").write_text("API_KEY=secret\n", encoding="utf-8")

    from factory.projects import resolve_project_dir as orig_resolve

    monkeypatch.setattr(
        "factory.scroll_api.resolve_project_dir",
        lambda slug, _r=projects_root: orig_resolve(slug, projects_root=projects_root),
    )

    ok_body, ok_status = handle_scroll_get("/api/scroll/diff", "project=demo-app&path=hello.py") or ({}, HTTPStatus.NOT_FOUND)
    assert ok_status == HTTPStatus.OK
    assert "-x = 1" in ok_body["diff"]
    assert "+x = 2" in ok_body["diff"]

    _, trav_status = handle_scroll_get("/api/scroll/diff", "project=demo-app&path=../secret.txt") or ({}, HTTPStatus.OK)
    assert trav_status == HTTPStatus.FORBIDDEN

    _, env_status = handle_scroll_get("/api/scroll/diff", "project=demo-app&path=.env") or ({}, HTTPStatus.OK)
    assert env_status == HTTPStatus.FORBIDDEN

    _, missing_file_status = handle_scroll_get("/api/scroll/diff", "project=demo-app&path=nope.py") or ({}, HTTPStatus.OK)
    assert missing_file_status == HTTPStatus.NOT_FOUND

    _, missing_proj_status = handle_scroll_get("/api/scroll/diff", "project=ghost&path=hello.py") or ({}, HTTPStatus.OK)
    assert missing_proj_status == HTTPStatus.NOT_FOUND

    _, no_proj_status = handle_scroll_get("/api/scroll/diff", "path=hello.py") or ({}, HTTPStatus.OK)
    assert no_proj_status == HTTPStatus.BAD_REQUEST
