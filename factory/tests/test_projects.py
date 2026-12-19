from factory.projects import update_living_spec

"""Offline unit tests for factory.projects."""

import subprocess
from pathlib import Path

from factory.projects import (
    build_repo_state_packet,
    ensure_project_dir,
    find_preview_entry,
)


def test_ensure_project_preview_and_state_packet(tmp_path: Path) -> None:
    pdir = ensure_project_dir("demo-app", projects_root=tmp_path)
    assert (pdir / ".git").is_dir()
    assert find_preview_entry(pdir) is None

    (pdir / "dist-ui").mkdir()
    (pdir / "dist-ui" / "index.html").write_text("<h1>Hi</h1>", encoding="utf-8")
    (pdir / "app.py").write_text("print('ok')\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=pdir, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=t@t", "commit", "-m", "init app"],
        cwd=pdir,
        check=True,
        capture_output=True,
    )

    assert find_preview_entry(pdir) == "dist-ui/index.html"
    packet = build_repo_state_packet(pdir)
    assert "init app" in packet
    assert "- app.py" in packet
    assert "dist-ui/index.html" not in packet


def test_update_living_spec_returns_git_diff(tmp_path: Path) -> None:
    pdir = ensure_project_dir("spec-demo", projects_root=tmp_path)
    spec_path, first_diff = update_living_spec(pdir, "# Spec\n- Add login\n")
    assert spec_path.is_file()
    assert first_diff == ""

    _, second_diff = update_living_spec(pdir, "# Spec\n- Add login\n- Add dark mode\n")
    assert "+- Add dark mode" in second_diff


def test_ensure_project_dir_writes_and_commits_default_gitignore(tmp_path: Path) -> None:
    pdir = ensure_project_dir("fresh-app", projects_root=tmp_path)
    gitignore = pdir / ".gitignore"
    assert gitignore.is_file()
    content = gitignore.read_text(encoding="utf-8").splitlines()
    for entry in (
        "node_modules/",
        "__pycache__/",
        "*.pyc",
        ".pytest_cache/",
        ".ruff_cache/",
        ".venv/",
        ".cauldron/",
    ):
        assert entry in content

    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=pdir, check=True, capture_output=True, text=True
    ).stdout.strip()
    assert status == ""

    tracked = subprocess.run(
        ["git", "ls-files", ".gitignore"], cwd=pdir, check=True, capture_output=True, text=True
    ).stdout.strip()
    assert tracked == ".gitignore"

    (pdir / "node_modules" / "pkg").mkdir(parents=True)
    (pdir / "node_modules" / "pkg" / "index.js").write_text("module.exports = 1;\n", encoding="utf-8")
    after_nm = subprocess.run(
        ["git", "status", "--porcelain"], cwd=pdir, check=True, capture_output=True, text=True
    ).stdout.strip()
    assert after_nm == ""
