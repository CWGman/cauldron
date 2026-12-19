"""Offline unit tests for attempt archiving, /api/models, and local_model threading."""

from __future__ import annotations

import http.client
import json
import subprocess
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from factory.board import save_telemetry
from factory.lead_dev import plan_spec
from factory.models import save_active_models
from factory.reviewer import review_work_order
from factory.runner_coder import default_coder
from factory.schemas import OrderTelemetry, WorkOrder, WorkOrderSlice
from factory.scroll import call_llm
from factory.telemetry import append_turn_log
from factory.ui import compute_overall_stats, load_order_details, make_handler


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "README.md").write_text("# Test\n", encoding="utf-8")
    cmds = (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.email", "test@example.com"],
        ["git", "config", "user.name", "Test"],
        ["git", "add", "."],
        ["git", "commit", "-m", "init"],
    )
    for cmd in cmds:
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)


def _mock_urlopen_json(payload: dict[str, Any]) -> MagicMock:
    resp = MagicMock()
    resp.read.return_value = json.dumps(payload).encode("utf-8")
    resp.__enter__.return_value = resp
    return resp


def test_revert_archives_attempt_resets_slices_and_counts_in_overall(tmp_path: Path) -> None:
    repo, board = tmp_path / "repo", tmp_path / "board"
    _init_git_repo(repo)
    order = WorkOrder(
        id="WO-010",
        title="Sliced Order",
        goal="Ship feature",
        status="review",
        slices=[
            WorkOrderSlice(id="WO-010-S1", title="Step 1", goal="First", status="complete", tokens=420),
            WorkOrderSlice(id="WO-010-S2", title="Step 2", goal="Second", status="in_progress", tokens=180),
        ],
    )
    (board / "review").mkdir(parents=True, exist_ok=True)
    (board / "review" / "WO-010.json").write_text(order.model_dump_json(indent=2), encoding="utf-8")
    save_telemetry(
        board,
        OrderTelemetry(
            order_id="WO-010", model="local-qwen36-moe-abliterated",
            prompt_tokens=300, completion_tokens=200, score=72, first_pass_clean=False,
        ),
    )
    append_turn_log(board, "WO-010", "coder", "run", "Attempt 1 run")
    append_turn_log(board, "WO-010", "reviewer", "reject", "Needs retry")

    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(repo, board))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        res = _http_json(port, "POST", "/api/revert-order", {"order_id": "WO-010"})
    finally:
        server.shutdown()
        server.server_close()

    assert res["to_stage"] == "draft"
    archive = Path(res["archived_attempt"])
    assert archive.is_file() and archive.parent == board / "meta" / "attempts"
    archived = json.loads(archive.read_text(encoding="utf-8"))
    assert archived["reverted"] is True and len(archived["logs"]) == 2
    assert archived["prompt_tokens"] == 300 and archived["completion_tokens"] == 200

    details = load_order_details(board, "WO-010")
    assert details["telemetry"] is None and details["logs"] == []
    draft_order = WorkOrder.model_validate_json((board / "drafts" / "WO-010.json").read_text(encoding="utf-8"))
    assert [(sl.status, sl.tokens) for sl in draft_order.slices] == [("pending", 0), ("pending", 0)]

    stats_after_revert = compute_overall_stats(board)
    assert (stats_after_revert["runs"], stats_after_revert["reverted_runs"], stats_after_revert["total_tokens"]) == (1, 1, 500)

    save_telemetry(
        board,
        OrderTelemetry(
            order_id="WO-010", model="local-qwen36-moe-abliterated",
            prompt_tokens=100, completion_tokens=50, score=95, first_pass_clean=True,
        ),
    )
    stats_combined = compute_overall_stats(board)
    assert (stats_combined["runs"], stats_combined["reverted_runs"], stats_combined["total_tokens"], stats_combined["clean_streak"]) == (2, 1, 650, 1)


def _http_json(port: int, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    raw = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if raw is not None else {}
    conn.request(method, path, body=raw, headers=headers)
    resp = conn.getresponse()
    data = json.loads(resp.read().decode("utf-8"))
    conn.close()
    assert resp.status == 200
    return data


def test_api_models_litellm_yaml_fallback_and_post(tmp_path: Path) -> None:
    repo, board = tmp_path / "repo", tmp_path / "board"
    _init_git_repo(repo)
    gw = repo / "gateway"
    gw.mkdir(parents=True, exist_ok=True)
    (gw / "config.yaml").write_text(
        "model_list:\n- model_name: local-qwen-27b\n- model_name: local-qwen36-moe\n",
        encoding="utf-8",
    )

    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(repo, board))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with patch("factory.models.urllib.request.urlopen", side_effect=OSError("offline")):
            fallback = _http_json(port, "GET", "/api/models")
        assert fallback["source"] == "config"
        assert "local-qwen-27b" in fallback["models"] and "local-qwen36-moe" in fallback["models"]

        saved = _http_json(
            port, "POST", "/api/models", {"local_model": "local-qwen-27b", "reviewer_model": "cloud-reviewer-fallback"}
        )
        assert saved["lead_dev"] == "local-qwen-27b" and saved["coder"] == "local-qwen-27b"
        assert saved["reviewer"] == "cloud-reviewer-fallback"

        role_saved = _http_json(port, "POST", "/api/models", {"lead_dev": "local-qwen36-moe"})
        assert role_saved["lead_dev"] == "local-qwen36-moe"
        assert role_saved["coder"] == "local-qwen-27b"
        assert role_saved["reviewer"] == "cloud-reviewer-fallback"
        assert json.loads((board / "meta" / "models.json").read_text(encoding="utf-8")) == role_saved

        live_resp = _mock_urlopen_json({"data": [{"id": "local-qwen-27b"}, {"id": "local-qwen36-moe"}]})
        with patch("factory.models.urllib.request.urlopen", return_value=live_resp):
            live = _http_json(port, "GET", "/api/models")
        assert live["source"] == "litellm" and live["lead_dev"] == "local-qwen36-moe"
        assert live["coder"] == "local-qwen-27b" and live["reviewer"] == "cloud-reviewer-fallback"
        assert "local-qwen-27b" in live["models"] and "local-qwen36-moe" in live["models"]
    finally:
        server.shutdown()
        server.server_close()


def test_per_role_model_overrides_thread_into_workers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, board = tmp_path / "repo", tmp_path / "board"
    repo.mkdir(parents=True, exist_ok=True)
    save_active_models(board, {"lead_dev": "model-ld", "coder": "model-cd", "reviewer": "model-rv"})
    monkeypatch.setenv("LITELLM_MASTER_KEY", "test-key")

    def _cap(out: list[dict[str, Any]], body: dict[str, Any]) -> Any:
        return lambda req, timeout=0: (out.append(json.loads((req.data or b"{}").decode())), _mock_urlopen_json(body))[1]

    scroll_sent: list[dict[str, Any]] = []
    with patch("factory.scroll.urllib.request.urlopen", side_effect=_cap(scroll_sent, {"choices": [{"message": {"content": "ok"}}], "usage": {}})):
        call_llm([{"role": "user", "content": "hi"}], board_root=board)
    assert scroll_sent[0]["model"] == "model-cd"

    lead_sent: list[dict[str, Any]] = []
    lead_inner = json.dumps({"status": "clarifying", "clarifying_questions": ["Q?"], "work_orders": []})
    with patch("factory.lead_dev.urllib.request.urlopen", side_effect=_cap(lead_sent, {"choices": [{"message": {"content": lead_inner}}]})):
        plan_spec("Build app", repo, board_root=board)
    assert lead_sent[0]["model"] == "model-ld"

    rev_sent: list[dict[str, Any]] = []
    rev_inner = json.dumps({"verdict": "APPROVE", "score": 95, "summary": "LGTM", "issues": [], "lesson_learned": []})
    with patch("factory.reviewer.urllib.request.urlopen", side_effect=_cap(rev_sent, {"choices": [{"message": {"content": rev_inner}}]})):
        review_work_order(WorkOrder(id="WO-1", title="T", goal="G"), "+x=1", "ok", board_root=board)
    assert rev_sent[0]["model"] == "model-rv"

    seen_cmds: list[list[str]] = []
    with (
        patch("factory.runner_coder.sandbox_available", return_value=False),
        patch("factory.runner_coder.run_cmd", side_effect=lambda cmd, cwd, timeout_s=300: (seen_cmds.append(cmd), (0, "ok"))[1]),
    ):
        default_coder("Implement task", repo, board_root=board)
    assert seen_cmds[0] == ["opencode", "run", "--auto", "--model", "litellm/model-cd#low", "Implement task"]
