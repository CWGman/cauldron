"""Offline unit tests for disposable Git branches and Time Travel revert."""

import subprocess
from pathlib import Path

import pytest

from factory.git_ops import (
    _is_noise,
    create_work_branch,
    current_branch,
    get_branch_review,
    get_work_diff,
    is_clean_tree,
    return_to_branch,
    stash_dirty_tree,
    time_travel_revert,
)


def _init_repo(repo: Path) -> Path:
    """Create a minimal committed Git repo on 'main' inside tmp_path."""
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test Bot"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "bot@local.test"], cwd=repo, check=True)
    (repo / "README.md").write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    return repo


def test_create_work_branch_and_diff(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    branch = create_work_branch(repo, "WO-001")
    assert branch == "wo/WO-001"
    assert current_branch(repo) == "wo/WO-001"

    (repo / "README.md").write_text("v2\n", encoding="utf-8")
    (repo / "new_file.py").write_text("x = 1\n", encoding="utf-8")
    diff = get_work_diff(repo)
    assert "+v2" in diff
    assert "# UNTRACKED: new_file.py" in diff


def test_create_work_branch_blocks_dirty_tree(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / "README.md").write_text("uncommitted\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="dirty"):
        create_work_branch(repo, "WO-002")


def test_time_travel_blocks_main_and_reverts_wo_branch(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    with pytest.raises(RuntimeError, match="Time Travel blocked"):
        time_travel_revert(repo)

    create_work_branch(repo, "WO-003")
    (repo / "README.md").write_text("broken edit\n", encoding="utf-8")
    (repo / "junk.txt").write_text("temp\n", encoding="utf-8")
    assert is_clean_tree(repo) is False

    reverted = time_travel_revert(repo)
    assert reverted == "wo/WO-003"
    assert is_clean_tree(repo) is True
    assert (repo / "README.md").read_text(encoding="utf-8") == "v1\n"
    assert not (repo / "junk.txt").exists()

    return_to_branch(repo, "main")
    assert current_branch(repo) == "main"


def test_is_noise_filters_dependencies_builds_and_lockfiles() -> None:
    noisy = (
        "node_modules/lodash/index.js",
        "web/node_modules/react/index.js",
        ".venv/lib/python/site.py",
        "venv/bin/python",
        "dist/bundle.js",
        "web/dist/app.js",
        "build/output.js",
        ".cauldron/scars.json",
        "package-lock.json",
        "web/package-lock.json",
        "pkg/__pycache__/mod.cpython-314.pyc",
        ".pytest_cache/v/cache/nodeids",
        ".ruff_cache/0.1.0/x",
        "src/foo.pyc",
    )
    for path in noisy:
        assert _is_noise(path) is True, path
    for clean in ("README.md", "src/app.js", "factory/git_ops.py", "package.json"):
        assert _is_noise(clean) is False, clean


def test_diff_and_branch_review_exclude_node_modules_and_noise(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    create_work_branch(repo, "WO-NOISE")

    (repo / "src").mkdir()
    (repo / "src" / "app.js").write_text("export const ok = true;\n", encoding="utf-8")
    for rel in (
        "node_modules/pkg/index.js",
        "web/node_modules/dep/a.js",
        ".venv/lib/mod.py",
        "venv/lib/mod.py",
        "dist/bundle.js",
        "build/out.js",
        ".cauldron/state.json",
        "package-lock.json",
    ):
        fp = repo / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text("noise content\n", encoding="utf-8")

    # Verify untracked noise is excluded from get_work_diff and get_branch_review
    live_diff = get_work_diff(repo)
    assert "src/app.js" in live_diff
    for bad in ("node_modules", ".venv", "venv/", "dist/", "build/", ".cauldron", "package-lock.json"):
        assert bad not in live_diff

    live_review = get_branch_review(repo, "WO-NOISE")
    assert [f["path"] for f in live_review["files"]] == ["src/app.js"]
    assert "node_modules" not in live_review["diff"]
    assert "package-lock.json" not in live_review["diff"]

    # Commit everything on wo/WO-NOISE and verify tracked noise is ALSO excluded
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "feat: add app and deps"], cwd=repo, check=True, capture_output=True)
    committed_diff = get_work_diff(repo)
    assert "src/app.js" in committed_diff
    for bad in ("node_modules", ".venv", "venv/", "dist/", "build/", ".cauldron", "package-lock.json"):
        assert bad not in committed_diff

    committed_review = get_branch_review(repo, "WO-NOISE")
    assert [f["path"] for f in committed_review["files"]] == ["src/app.js"]
    assert "src/app.js" in committed_review["diff"]
    for bad in ("node_modules", ".venv", "venv/", "dist/", "build/", ".cauldron", "package-lock.json"):
        assert bad not in committed_review["diff"]


def test_stash_dirty_tree_handles_clean_and_dirty_untracked_repos(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    assert stash_dirty_tree(repo, "WO-CLEAN") is False
    stash_list = subprocess.run(["git", "stash", "list"], cwd=repo, check=True, capture_output=True, text=True).stdout
    assert stash_list.strip() == ""

    (repo / "README.md").write_text("dirty tracked edit\n", encoding="utf-8")
    (repo / "untracked.txt").write_text("temp scratch\n", encoding="utf-8")
    assert is_clean_tree(repo) is False

    assert stash_dirty_tree(repo, "WO-DIRTY") is True
    assert is_clean_tree(repo) is True
    assert (repo / "README.md").read_text(encoding="utf-8") == "v1\n"
    assert not (repo / "untracked.txt").exists()

    stash_list = subprocess.run(["git", "stash", "list"], cwd=repo, check=True, capture_output=True, text=True).stdout
    assert "cauldron-auto-stash: WO-DIRTY" in stash_list

    branch = create_work_branch(repo, "WO-DIRTY")
    assert branch == "wo/WO-DIRTY"
    assert current_branch(repo) == "wo/WO-DIRTY"
