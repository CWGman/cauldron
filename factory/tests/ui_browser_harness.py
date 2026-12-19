"""Offline server and Playwright browser harness for Scroll & Cauldron UI tests."""

from __future__ import annotations

import json
import subprocess
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Page, sync_playwright

import factory.projects as projects_mod
import factory.scroll_api as scroll_api_mod
from factory.board import save_telemetry
from factory.lead_dev import save_drafts
from factory.model_runtime import reset_runtime_model_state
from factory.notebooks import ensure_bucket
from factory.schemas import OrderTelemetry, ReviewerStats, WorkOrder
from factory.telemetry import append_turn_log
from factory.ui import make_handler

TEST_MODELS = ["local-qwen36-moe-abliterated", "local-qwen-27b", "cloud-reviewer", "cloud-reviewer-alt"]


@dataclass
class UiSession:
    """Live Playwright page bound to an ephemeral offline factory.ui server."""

    page: Page
    url: str
    board_root: Path
    projects_root: Path
    errors: list[str]
    failed: bool = False

    def check(self) -> None:
        if self.errors:
            self.failed = True
            pytest.fail(f"Unexpected browser error(s): {self.errors}")


def init_git_repo(repo: Path) -> None:
    """Create a minimal git repo on main inside tmp_path."""
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "README.md").write_text("# Test Repo\n", encoding="utf-8")
    for cmd in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.email", "test@example.com"],
        ["git", "config", "user.name", "Test"],
        ["git", "add", "."],
        ["git", "commit", "-m", "init"],
    ):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)


def seed_workspace(board: Path, notebooks: Path, projects: Path) -> None:
    """Seed deterministic Draft + Complete orders, telemetry, logs, and a notebook."""
    save_drafts(
        [WorkOrder(id="WO-001", title="Draft Feature", project="alpha", goal="Build alpha draft")],
        board / "drafts",
    )
    complete_dir = board / "complete"
    complete_dir.mkdir(parents=True, exist_ok=True)
    wo2 = WorkOrder(
        id="WO-002", title="Done Feature", project="beta", goal="Ship beta spec", status="complete"
    )
    (complete_dir / "WO-002.json").write_text(wo2.model_dump_json(indent=2), encoding="utf-8")
    save_telemetry(
        board,
        OrderTelemetry(
            order_id="WO-002", model="local-qwen36-moe-abliterated", turns=2, prompt_tokens=120,
            completion_tokens=80, duration_s=3.4, score=94, first_pass_clean=True,
            reviewer=ReviewerStats(verdict="APPROVE", score=94, issue_count=0, latency_s=1.2),
        ),
    )
    log_path = append_turn_log(
        board, "WO-002", "coder", "run", "Implemented beta feature", slice_label="2/6 · runner.js", tokens=3800,
    )
    append_turn_log(
        board, "WO-002", "reviewer", "approve", "Clean diff on beta slice", slice_label="2/6 · runner.js", tokens=450,
    )
    legacy_row = {
        "timestamp": "2026-12-10T20:36:47+00:00", "order_id": "WO-002", "role": "system",
        "action": "legacy", "summary": "Older log entry without slice or tokens",
    }
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(legacy_row) + "\n")
    ensure_bucket(notebooks, "demo-app")
    demo_dir = projects_mod.ensure_project_dir("demo-app", projects_root=projects)
    (demo_dir / "hello.py").write_text("print('hello from demo-app')\n", encoding="utf-8")
    subprocess.run(["git", "add", "hello.py"], cwd=demo_dir, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=t@t", "commit", "-m", "init hello"],
        cwd=demo_dir, check=True, capture_output=True,
    )


def patch_offline(
    monkeypatch: pytest.MonkeyPatch, board: Path, notebooks: Path, projects: Path
) -> None:
    """Isolate notebooks/projects to tmp_path and stub network/GPU/LLM calls offline."""
    for var in ("WOL_MAC", "BODY_BOX_MAC", "BODY_BOX_HEALTH_URL", "INFERENCE_HEALTH_URL", "CAULDRON_NODE_NAME", "DCGM_URLS"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("SEARXNG_URL", "http://127.0.0.1:8888")
    monkeypatch.setattr("factory.scroll_context.rag_available", lambda: True)
    monkeypatch.setattr("factory.ui_state.rag_available", lambda: True)
    monkeypatch.setattr("factory.models.fetch_litellm_models", lambda *_a, **_k: list(TEST_MODELS))
    monkeypatch.setattr("factory.models.fetch_litellm_model_info", lambda *_a, **_k: {})
    monkeypatch.setattr(
        "factory.scroll.call_llm",
        lambda *_a, **_k: {
            "content": "Offline spec reply.", "prompt_tokens": 12, "completion_tokens": 8,
            "latency_s": 0.05, "tps": 160.0,
        },
    )
    monkeypatch.setattr("factory.scroll.search_searxng", lambda *_a, **_k: [])
    monkeypatch.setattr("factory.scroll.retrieve_rag", lambda *_a, **_k: [])
    reset_runtime_model_state()

    orig_get, orig_post = scroll_api_mod.handle_scroll_get, scroll_api_mod.handle_scroll_post
    monkeypatch.setattr(
        "factory.ui_routes.handle_scroll_get",
        lambda p, q, repo_root=None, board_root=board: orig_get(
            p, q, notebooks_root=notebooks, repo_root=repo_root, board_root=board_root
        ),
    )
    monkeypatch.setattr(
        "factory.ui_state._orig_handle_scroll_post",
        lambda p, b, board_root=board: orig_post(p, b, notebooks_root=notebooks, board_root=board),
    )

    orig_res, orig_ens = projects_mod.resolve_project_dir, projects_mod.ensure_project_dir

    def _resolve(slug: str | None, _root: Path = projects) -> Path | None:
        return orig_res(slug, projects_root=projects)

    def _ensure(slug: str, _root: Path = projects) -> Path:
        return orig_ens(slug, projects_root=projects)

    monkeypatch.setattr("factory.notebooks.DEFAULT_ROOT", notebooks)
    monkeypatch.setattr("factory.projects.DEFAULT_PROJECTS_ROOT", projects)
    for mod in ("factory.projects", "factory.scroll_api", "factory.scroll_context", "factory.ui_routes", "factory.blueprint_handoff"):
        monkeypatch.setattr(f"{mod}.resolve_project_dir", _resolve)
    for mod in ("factory.projects", "factory.scroll_api", "factory.scroll_stamp", "factory.ui_state"):
        monkeypatch.setattr(f"{mod}.ensure_project_dir", _ensure)


@contextmanager
def launch_browser() -> Iterator[Browser]:
    """Context manager for a shared headless Chromium browser instance."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            yield browser
        finally:
            browser.close()


@contextmanager
def start_ui_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, browser: Browser
) -> Iterator[UiSession]:
    """Start factory.ui on 127.0.0.1:0, open shell page, and fail on console/page errors."""
    repo, board = tmp_path / "repo", tmp_path / "board"
    notebooks, projects = tmp_path / "notebooks", tmp_path / "projects"
    init_git_repo(repo)
    seed_workspace(board, notebooks, projects)
    patch_offline(monkeypatch, board, notebooks, projects)

    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(repo, board))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    context = browser.new_context(viewport={"width": 1400, "height": 900})
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda err: errors.append(f"pageerror: {err}"))
    page.on(
        "console",
        lambda msg: errors.append(f"console.error: {msg.text}") if msg.type == "error" else None,
    )
    session = UiSession(
        page=page, url=f"http://127.0.0.1:{port}", board_root=board, projects_root=projects, errors=errors
    )
    try:
        page.goto(f"{session.url}/", wait_until="networkidle")
        session.check()
        yield session
        if not session.failed:
            session.check()
    finally:
        context.close()
        server.shutdown()
        server.server_close()
