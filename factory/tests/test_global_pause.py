"""Unit tests for global persistent Pause kill-switch, active abort hooks, and 409 gating."""

from __future__ import annotations

import http.client
import json
import subprocess
import threading
from http import HTTPStatus
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from factory.board import move_order
from factory.lead_dev import LeadDevPlan, plan_spec, save_drafts
from factory.pause_ctrl import (
    PAUSED_ERROR_MSG,
    SystemPausedError,
    is_paused,
    pause_file_path,
    register_connection,
    track_abort_hook,
    track_sandbox_container,
)
from factory.reviewer import review_work_order
from factory.runner import process_next_queued, run_work_order
from factory.schemas import ReviewResult, WorkOrder
from factory.scroll import call_llm, run_research_turn
from factory.scroll_api import handle_scroll_post
from factory.ui import make_handler
from factory.ui_state import (
    build_state_payload,
    resolve_active_worker,
    toggle_hero_in_the_loop,
    track_slicing_job,
)


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    for cmd in (
        ["git", "init", "-b", "main"], ["git", "config", "user.email", "t@local.test"],
        ["git", "config", "user.name", "Test"], ["git", "add", "."], ["git", "commit", "-m", "init"],
    ):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)


def test_pause_persists_aborts_sockets_sandboxes_and_resets_worker(tmp_path: Path) -> None:
    repo, board = tmp_path / "repo", tmp_path / "board"
    _init_repo(repo)
    assert is_paused(board) is False and not pause_file_path(board).exists()

    fake_sock = MagicMock()
    fake_conn = MagicMock(sock=fake_sock)
    register_connection(fake_conn)
    hook_calls: list[str] = []
    killed: list[list[str]] = []

    def _fake_run(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        killed.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    with (
        patch("factory.sandbox.subprocess.run", side_effect=_fake_run),
        track_sandbox_container("cauldron-run-deadbeef"),
        track_abort_hook(lambda: hook_calls.append("aborted")),
        track_slicing_job("Active Spec", "alpha"),
    ):
        assert resolve_active_worker({"in_progress": [{"id": "WO-1"}]}, paused=False) == "Lead Dev"
        assert toggle_hero_in_the_loop(board) is True
        assert pause_file_path(board).is_file() and is_paused(board) is True
        state = build_state_payload(repo, board)
        assert state["paused"] is True and state["active_worker"] == "N/A"
        assert resolve_active_worker({"review": [{"id": "WO-1"}]}, paused=True) == "N/A"

    fake_sock.shutdown.assert_called_once()
    fake_conn.close.assert_called_once()
    assert ["docker", "kill", "cauldron-run-deadbeef"] in killed
    assert hook_calls == ["aborted"]

    assert toggle_hero_in_the_loop(board) is False
    assert not pause_file_path(board).exists() and is_paused(board) is False


def test_pause_blocks_scroll_chat_and_stamp_with_409_then_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, board, nb = tmp_path / "repo", tmp_path / "board", tmp_path / "nb"
    _init_repo(repo)
    monkeypatch.setattr(
        "factory.scroll.call_llm",
        lambda *_a, **_k: {"content": "resumed reply", "prompt_tokens": 10, "completion_tokens": 5, "latency_s": 0.1, "tps": 50.0},
    )
    monkeypatch.setattr(
        "factory.lead_dev.plan_spec",
        lambda *_a, **_k: LeadDevPlan(
            status="ready",
            work_orders=[WorkOrder(id="WO-001", title="Core", goal="Build core", target_files=["app.py"])],
        ),
    )

    assert toggle_hero_in_the_loop(board) is True
    for route, payload in (
        ("/api/scroll/chat", {"notebook": "_chats", "chat_id": "c1", "message": "hi"}),
        ("/api/scroll/stamp", {"title": "Spec", "spec": "## Goal\nBuild", "project": "general", "slice": True}),
    ):
        res = handle_scroll_post(route, payload, notebooks_root=nb, board_root=board)
        assert res is not None and res[1] == HTTPStatus.CONFLICT
        assert res[0] == {"error": PAUSED_ERROR_MSG}

    # Verify live HTTP server returns 409 Conflict for /api/scroll/chat and /api/scroll/stamp
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(repo, board))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        for route, body in (
            ("/api/scroll/chat", {"notebook": "_chats", "chat_id": "http-p", "message": "blocked"}),
            ("/api/scroll/stamp", {"title": "S", "spec": "## Goal\nBlocked", "project": "general"}),
        ):
            conn.request("POST", route, body=json.dumps(body), headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            data = json.loads(resp.read().decode("utf-8"))
            assert resp.status == 409 and data == {"error": PAUSED_ERROR_MSG}
        conn.close()
    finally:
        server.shutdown()
        server.server_close()

    # Toggling Pause: OFF re-enables Scroll chat and Lead Dev stamp cleanly
    assert toggle_hero_in_the_loop(board) is False
    chat_res = handle_scroll_post(
        "/api/scroll/chat", {"notebook": "_chats", "chat_id": "c1", "message": "hi"},
        notebooks_root=nb, board_root=board,
    )
    assert chat_res is not None and chat_res[1] == HTTPStatus.OK and chat_res[0]["reply"] == "resumed reply"
    stamp_res = handle_scroll_post(
        "/api/scroll/stamp", {"title": "Spec", "spec": "## Goal\nBuild", "project": "general", "slice": True},
        notebooks_root=nb, board_root=board,
    )
    assert stamp_res is not None and stamp_res[1] == HTTPStatus.OK and stamp_res[0]["sliced"] is True


def test_pause_gates_workers_mid_run_and_resume_re_enables_runner(tmp_path: Path) -> None:
    repo, board = tmp_path / "repo", tmp_path / "board"
    _init_repo(repo)
    wo = WorkOrder(id="WO-001", title="Pause Test", goal="Edit app.py", target_files=["app.py"])
    save_drafts([wo], board / "drafts")
    move_order(board, "WO-001", "draft", "queue")

    assert toggle_hero_in_the_loop(board) is True
    assert process_next_queued(repo, board, wake_body_box=False) is None
    with pytest.raises(SystemPausedError):
        call_llm([{"role": "user", "content": "hi"}], board_root=board)
    with pytest.raises(SystemPausedError):
        run_research_turn(user_text="hi", root=tmp_path / "nb", board_root=board)
    with pytest.raises(SystemPausedError):
        plan_spec("Build app", repo, board_root=board)
    with pytest.raises(SystemPausedError):
        review_work_order(wo, "+x=2", "ok", board_root=board)

    # Toggle OFF -> runner executes and pauses cleanly if Pause: ON triggers mid-Coder turn
    assert toggle_hero_in_the_loop(board) is False
    gate_called: list[bool] = []

    def _pausing_coder(_prompt: str, _root: Path) -> tuple[int, str]:
        toggle_hero_in_the_loop(board)
        return 137, "killed"

    tel = process_next_queued(
        repo, board, wake_body_box=False, dataset_path=tmp_path / "ds.jsonl",
        coder_fn=_pausing_coder,
        gate_fn=lambda _r: (gate_called.append(True) or (True, False, False, "ok")),
        review_fn=lambda *_: ReviewResult(verdict="APPROVE", score=95, summary="ok"),
    )
    assert tel is not None and gate_called == [] and is_paused(board) is True

    # Toggle OFF again -> direct run_work_order succeeds completely
    assert toggle_hero_in_the_loop(board) is False
    wo2 = WorkOrder(id="WO-002", title="Resume Test", goal="Edit app.py", target_files=["app.py"])
    save_drafts([wo2], board / "drafts")
    queued2 = move_order(board, "WO-002", "draft", "queue")
    tel2 = run_work_order(
        queued2, repo, board, wake_body_box=False, dataset_path=tmp_path / "ds.jsonl",
        coder_fn=lambda _p, r: ((r / "app.py").write_text("x = 2\n", encoding="utf-8") and (0, "ok")),
        gate_fn=lambda _r: (True, False, False, "ok"),
        review_fn=lambda *_: ReviewResult(verdict="APPROVE", score=95, summary="good"),
    )
    assert tel2.reviewer is not None and tel2.reviewer.verdict == "APPROVE"
    assert (board / "saved" / "WO-002.json").is_file()
