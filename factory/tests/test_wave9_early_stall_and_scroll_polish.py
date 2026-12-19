"""Unit tests for Wave 9: immediate first-stall [SYSTEM] directives, zero-edit abort, and Scroll/Preview polish."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from factory.coder_stall import (
    DEFAULT_STALL_ABORT_S,
    MAX_STALL_ABORT_S,
    MIN_STALL_ABORT_S,
    resolve_stall_abort_s,
)
from factory.coder_timeout import TIMEOUT_RC
from factory.failure_digest import build_timeout_retry_diagnosis
from factory.fs_tree import list_tree_dir
from factory.runner_coder import run_cmd, run_coder_turn
from factory.runner_telemetry import RunMetrics
from factory.schemas import WorkOrder
from factory.stall_directive import build_first_stall_directive


def _init_git_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    for cmd in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.email", "t@local.test"],
        ["git", "config", "user.name", "Test"],
        ["git", "add", "."],
        ["git", "commit", "-m", "init"],
    ):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True,
    ).stdout.strip()


def _docker_script_popen(script: str):
    real_popen = subprocess.Popen

    def _spawn(_cmd: list[str], **kwargs: object) -> subprocess.Popen[bytes]:
        return real_popen([sys.executable, "-u", "-c", script], **kwargs)

    return _spawn


def test_first_timeout_injects_system_directive_immediately(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    base_sha = _init_git_repo(repo)
    board = tmp_path / "board"
    wo = WorkOrder(
        id="WO-W9-1",
        title="Create Synth",
        goal="Create synth module",
        target_files=["src/synth.js"],
        acceptance_tests=["node --test tests/synth.test.js"],
    )
    metrics = RunMetrics()
    diag = run_coder_turn(
        wo, wo, metrics, repo_root=repo, board_root=board, slice_idx=None,
        coder_fn=lambda _p, _r: (TIMEOUT_RC, "Command timed out after 900s\nstill reading files"),
        since_ref=base_sha,
    )
    assert "[SYSTEM]" in diag
    assert "src/synth.js" in diag
    assert "Create/edit src/synth.js immediately — do NOT spend turns re-reading unrelated files." in diag
    assert "Verify with: node --test tests/synth.test.js" in diag
    assert "[SYSTEM]" in metrics.feedback
    assert diag.splitlines()[0].startswith("[SYSTEM]")

    direct = build_timeout_retry_diagnosis(
        "Command timed out after 900s\ntail", repo,
        target_files=["src/synth.js"], acceptance_tests=["node --test tests/synth.test.js"], since_ref=base_sha,
    )
    assert direct.startswith("[SYSTEM]") and "src/synth.js" in direct


def test_first_empty_diff_stall_injects_directive_and_clears_when_edited(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    base_sha = _init_git_repo(repo)
    board = tmp_path / "board"
    wo = WorkOrder(
        id="WO-W9-2",
        title="Update App",
        goal="Update app",
        target_files=["src/app.py"],
        acceptance_tests=["pytest -q tests/test_app.py"],
    )
    metrics = RunMetrics()
    diag = run_coder_turn(
        wo, wo, metrics, repo_root=repo, board_root=board, slice_idx=None,
        coder_fn=lambda _p, _r: (0, "inspected repo without editing"),
        since_ref=base_sha,
    )
    assert "[SYSTEM]" in diag and "empty diff" in diag
    assert "src/app.py" in diag and "pytest -q tests/test_app.py" in diag
    assert "[SYSTEM]" in metrics.feedback

    # Once target file is actually edited, no stall directive is emitted on rc == 0
    (repo / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    clean = build_first_stall_directive(
        repo, wo.target_files, wo.acceptance_tests, timed_out=False, since_ref=base_sha,
    )
    assert clean == ""


def test_resolve_stall_abort_s_bounds_and_disable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CAULDRON_STALL_ABORT_S", raising=False)
    assert resolve_stall_abort_s() == DEFAULT_STALL_ABORT_S == 180
    monkeypatch.setenv("CAULDRON_STALL_ABORT_S", "0")
    assert resolve_stall_abort_s() == 0
    monkeypatch.setenv("CAULDRON_STALL_ABORT_S", "5")
    assert resolve_stall_abort_s() == MIN_STALL_ABORT_S == 30
    monkeypatch.setenv("CAULDRON_STALL_ABORT_S", "5000")
    assert resolve_stall_abort_s() == MAX_STALL_ABORT_S == 900
    monkeypatch.setenv("CAULDRON_STALL_ABORT_S", "240")
    assert resolve_stall_abort_s() == 240
    monkeypatch.setenv("CAULDRON_STALL_ABORT_S", "bad")
    assert resolve_stall_abort_s() == DEFAULT_STALL_ABORT_S


def test_streaming_zero_edit_stall_aborts_loop_but_allows_active_edits(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    loop_script = (
        "import time\n"
        "for _ in range(10):\n"
        "    print('ENOENT: no such file or directory, open src/missing.js', flush=True)\n"
        "    time.sleep(0.08)\n"
        "time.sleep(10)\n"
    )
    killed: list[str | None] = []
    docker_cmd = ["docker", "run", "--rm", "--name", "cauldron-run-w9loop", "sandbox", "opencode"]
    t0 = time.monotonic()
    with (
        patch("factory.runner_coder.subprocess.Popen", side_effect=_docker_script_popen(loop_script)),
        patch("factory.runner_coder.kill_sandbox_container", side_effect=killed.append),
    ):
        rc, out = run_cmd(docker_cmd, repo, timeout_s=20, stall_s=10, stall_abort_s=0.25)
    assert rc == TIMEOUT_RC
    assert time.monotonic() - t0 < 4.0
    assert killed == ["cauldron-run-w9loop"]
    assert "Early abort:" in out and "zero-edit stall loop" in out

    # Active build that writes a file does NOT abort even if missing-file lines appeared earlier
    active_script = (
        "import time\n"
        "print('ENOENT: no such file or directory, open src/missing.js', flush=True)\n"
        "print('ENOENT: no such file or directory, open src/missing.js', flush=True)\n"
        "print('wrote src/missing.js', flush=True)\n"
        "time.sleep(0.35)\n"
        "print('build complete', flush=True)\n"
    )
    with (
        patch("factory.runner_coder.subprocess.Popen", side_effect=_docker_script_popen(active_script)),
        patch("factory.runner_coder.kill_sandbox_container"),
    ):
        rc_ok, out_ok = run_cmd(docker_cmd, repo, timeout_s=10, stall_s=5, stall_abort_s=0.2)
    assert rc_ok == 0 and "build complete" in out_ok


def test_preview_allow_attr_and_scroll_dir_counts_and_collapsed_defaults(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    preview_html = (repo_root / "factory" / "static" / "preview.html").read_text(encoding="utf-8")
    assert 'id="preview-frame"' in preview_html
    assert 'allow="microphone; midi' in preview_html

    files_js = (repo_root / "factory" / "static" / "scroll" / "files.js").read_text(encoding="utf-8")
    for folder in ('"dist"', '"node_modules"', '"__pycache__"'):
        assert folder in files_js
    assert "tree-dir-count" in files_js

    proj = tmp_path / "proj"
    for rel in ("src/a.js", "src/b.js", "dist/bundle.js"):
        p = proj / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("ok\n", encoding="utf-8")
    listing = list_tree_dir({"workspace": proj}, "workspace", "")
    by_name = {e["name"]: e for e in listing["entries"]}
    assert by_name["src"]["file_count"] == 2
    assert by_name["dist"]["file_count"] == 1
