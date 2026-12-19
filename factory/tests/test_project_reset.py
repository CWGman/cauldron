"""Offline unit tests for reset_project_tree safety guards and POST /api/project/reset."""

from __future__ import annotations

import http.client
import json
import subprocess
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from factory.git_ops import is_clean_tree, reset_project_tree
from factory.projects import ensure_project_dir, resolve_project_dir
from factory.ui import make_handler


def _commit_file(repo: Path, rel: str, content: str, msg: str = "add file") -> None:
    fp = repo / rel
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", rel], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=t@t", "commit", "-m", msg],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def test_reset_project_tree_refuses_ai_datacenter_and_unsafe_paths(tmp_path: Path) -> None:
    projects_root = tmp_path / "projects"
    projects_root.mkdir()

    # 1) Refuse ~/ai-datacenter and current factory repo root
    repo_root = Path(__file__).resolve().parents[2]
    with pytest.raises(RuntimeError, match="protected repository"):
        reset_project_tree(repo_root, projects_root=projects_root)
    ai_dc = Path.home() / "ai-datacenter"
    if ai_dc.exists():
        with pytest.raises(RuntimeError, match="protected repository"):
            reset_project_tree(ai_dc, projects_root=projects_root)

    # 2) Refuse git repo outside projects_root
    outside = tmp_path / "outside-repo"
    outside.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=outside, check=True, capture_output=True)
    with pytest.raises(RuntimeError, match="outside projects root"):
        reset_project_tree(outside, projects_root=projects_root)

    # 3) Refuse projects_root itself and non-git directories inside it
    with pytest.raises(RuntimeError, match="outside projects root"):
        reset_project_tree(projects_root, projects_root=projects_root)

    non_git = projects_root / "plain-dir"
    non_git.mkdir()
    with pytest.raises(RuntimeError, match="Not a git project repository"):
        reset_project_tree(non_git, projects_root=projects_root)

    # 4) Refuse symlink inside projects_root pointing at protected repo
    evil_link = projects_root / "evil-link"
    evil_link.symlink_to(repo_root)
    with pytest.raises(RuntimeError, match="protected repository"):
        reset_project_tree(evil_link, projects_root=projects_root)


def test_reset_project_tree_discards_changes_and_preserves_ignored(tmp_path: Path) -> None:
    projects_root = tmp_path / "projects"
    pdir = ensure_project_dir("demo-reset", projects_root=projects_root)
    _commit_file(pdir, "app.py", "print('v1')\n", "init app")

    # Dirty tracked file, staged new file, untracked file & directory, plus ignored node_modules
    (pdir / "app.py").write_text("print('broken')\n", encoding="utf-8")
    (pdir / "staged_new.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "staged_new.py"], cwd=pdir, check=True, capture_output=True)
    (pdir / "scratch.txt").write_text("temp\n", encoding="utf-8")
    (pdir / "junk_dir").mkdir()
    (pdir / "junk_dir" / "a.txt").write_text("junk\n", encoding="utf-8")
    (pdir / "node_modules" / "pkg").mkdir(parents=True)
    (pdir / "node_modules" / "pkg" / "index.js").write_text("module.exports = 1;\n", encoding="utf-8")

    summary = reset_project_tree(pdir, projects_root=projects_root)
    assert summary["reset_files"] == ["app.py"]
    assert summary["removed_files"] == ["junk_dir/a.txt", "scratch.txt", "staged_new.py"]
    assert is_clean_tree(pdir) is True
    assert (pdir / "app.py").read_text(encoding="utf-8") == "print('v1')\n"
    assert not (pdir / "scratch.txt").exists()
    assert not (pdir / "staged_new.py").exists()
    assert not (pdir / "junk_dir").exists()
    assert (pdir / "node_modules" / "pkg" / "index.js").is_file()

    # Clean tree returns empty summary
    assert reset_project_tree(pdir, projects_root=projects_root) == {
        "reset_files": [],
        "removed_files": [],
    }


def _post_json(port: int, path: str, body: dict[str, object]) -> tuple[int, dict[str, object]]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    raw = json.dumps(body).encode("utf-8")
    conn.request("POST", path, body=raw, headers={"Content-Type": "application/json"})
    resp = conn.getresponse()
    data = json.loads(resp.read().decode("utf-8"))
    conn.close()
    return resp.status, data


def test_http_post_project_reset_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, board, projects = tmp_path / "repo", tmp_path / "board", tmp_path / "projects"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    pdir = ensure_project_dir("alpha-proj", projects_root=projects)
    _commit_file(pdir, "main.py", "v = 1\n")
    (pdir / "main.py").write_text("v = 2\n", encoding="utf-8")
    (pdir / "extra.txt").write_text("remove me\n", encoding="utf-8")

    monkeypatch.setattr("factory.projects.DEFAULT_PROJECTS_ROOT", projects)
    monkeypatch.setattr(
        "factory.ui_routes.resolve_project_dir",
        lambda slug: resolve_project_dir(slug, projects_root=projects),
    )

    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(repo, board))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        status, payload = _post_json(port, "/api/project/reset", {"project": "alpha-proj"})
        assert status == 200
        assert payload == {"ok": True, "reset_files": ["main.py"], "removed_files": ["extra.txt"]}
        assert is_clean_tree(pdir) is True

        for bad_proj in ("", "_chats", "_specs", "does-not-exist"):
            err_status, err_body = _post_json(port, "/api/project/reset", {"project": bad_proj})
            assert err_status == 400
            assert "error" in err_body
    finally:
        server.shutdown()
        server.server_close()
