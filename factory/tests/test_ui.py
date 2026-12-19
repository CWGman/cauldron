"""Offline unit tests for the Cauldron UI backend helpers and HTTP routes."""

import http.client
import json
import subprocess
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import pytest

from factory.board import save_telemetry
from factory.lead_dev import save_drafts
from factory.schemas import OrderTelemetry, WorkOrder
from factory.telemetry import append_turn_log
from factory.ui import (
    build_state_payload,
    load_order_details,
    make_handler,
    toggle_hero_in_the_loop,
)


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "README.md").write_text("# Test\n", encoding="utf-8")
    for cmd in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.email", "test@example.com"],
        ["git", "config", "user.name", "Test"],
        ["git", "add", "."],
        ["git", "commit", "-m", "init"],
    ):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)


def test_state_details_and_hero_toggle(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    board = tmp_path / "board"
    _init_git_repo(repo)
    save_drafts(
        [WorkOrder(id="WO-001", title="UI Test", goal="Check state")],
        board / "drafts",
    )
    save_telemetry(
        board, OrderTelemetry(order_id="WO-001", model="local-qwen36-moe-abliterated", score=91)
    )
    append_turn_log(board, "WO-001", "coder", "run", "Checked state")

    state = build_state_payload(repo, board)
    assert state["branch"] == "main"
    assert len(state["orders"]["draft"]) == 1
    assert state["paused"] is False

    assert toggle_hero_in_the_loop(board) is True
    assert toggle_hero_in_the_loop(board) is False

    details = load_order_details(board, "WO-001")
    assert details["telemetry"]["score"] == 91
    assert len(details["logs"]) == 1


def test_http_state_and_hero_pause_endpoint(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    board = tmp_path / "board"
    _init_git_repo(repo)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(repo, board))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=3) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        assert payload["branch"] == "main"

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/hero-pause", data=b"{}", method="POST"
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            toggled = json.loads(resp.read().decode("utf-8"))
        assert toggled["paused"] is True
    finally:
        server.shutdown()
        server.server_close()


def test_http_serves_static_assets(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    board = tmp_path / "board"
    _init_git_repo(repo)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(repo, board))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=3) as resp:
            html = resp.read().decode("utf-8")
        assert "CAULDRON" in html
        assert "SCROLL" in html

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/static/app.js", timeout=3) as resp:
            assert "javascript" in (resp.headers.get("Content-Type") or "")
            js = resp.read().decode("utf-8")
        assert "drawVillage" in js

        for sub in ("/static/cauldron/api.js", "/static/scroll/markdown.js"):
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{sub}", timeout=3) as resp:
                assert resp.status == 200
                assert "javascript" in (resp.headers.get("Content-Type") or "")

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        for bad in ("/static/../ui.py", "/static/cauldron/../../ui.py"):
            conn.request("GET", bad)
            r = conn.getresponse()
            r.read()
            assert r.status == 404
        conn.close()
    finally:
        server.shutdown()
        server.server_close()


def test_http_save_checkpoint_moves_order_and_records_commit(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    board = tmp_path / "board"
    _init_git_repo(repo)
    complete_dir = board / "complete"
    complete_dir.mkdir(parents=True, exist_ok=True)
    order = WorkOrder(id="WO-002", title="Checkpoint Test", goal="Save commit", status="complete")
    (complete_dir / "WO-002.json").write_text(order.model_dump_json(indent=2), encoding="utf-8")

    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(repo, board))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/save-checkpoint",
            data=json.dumps({"order_id": "WO-002"}).encode("utf-8"),
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            res = json.loads(resp.read().decode("utf-8"))
        assert res["order_id"] == "WO-002"
        assert res["status"] == "saved"
        assert res["commit"]

        saved_file = board / "saved" / "WO-002.json"
        assert saved_file.is_file()
        assert not (complete_dir / "WO-002.json").exists()
        saved_data = json.loads(saved_file.read_text(encoding="utf-8"))
        assert saved_data["checkpoint_commit"] == res["commit"]
    finally:
        server.shutdown()
        server.server_close()


def test_http_state_degrades_cleanly_without_optional_env_vars(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for var in ("WOL_MAC", "BODY_BOX_MAC", "BODY_BOX_HEALTH_URL", "INFERENCE_HEALTH_URL", "CAULDRON_NODE_NAME", "DCGM_URLS", "SEARXNG_URL"):
        monkeypatch.delenv(var, raising=False)
    repo, board = tmp_path / "repo", tmp_path / "board"
    _init_git_repo(repo)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(repo, board))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with (
            patch("factory.wol.urllib.request.urlopen", side_effect=AssertionError("should not probe WoL")),
            patch("factory.ui_metrics.urllib.request.urlopen", side_effect=AssertionError("should not probe DCGM")),
            patch("factory.scroll_context.rag_status", return_value=(False, "")),
        ):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            conn.request("GET", "/api/state")
            resp = conn.getresponse()
            payload = json.loads(resp.read().decode("utf-8"))
            conn.close()
        assert resp.status == 200
        assert payload["body_box_healthy"] is None
        assert payload["gpu"]["enabled"] is False and payload["gpu"]["gpus"] == 0
        assert payload["capabilities"]["wol"] is False and payload["capabilities"]["body_box_health"] is False
        assert payload["capabilities"]["dcgm"] is False and payload["capabilities"]["searxng"] is False

        monkeypatch.setenv("BODY_BOX_HEALTH_URL", "http://127.0.0.1:8080/health")
        with patch("factory.ui_state.is_llama_healthy", return_value=True):
            state_with_health = build_state_payload(repo, board)
        assert state_with_health["body_box_healthy"] is True
        assert state_with_health["capabilities"]["body_box_health"] is True
        assert state_with_health["capabilities"]["wol"] is False
    finally:
        server.shutdown()
        server.server_close()
