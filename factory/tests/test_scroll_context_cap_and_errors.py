"""Tests for Scroll grounding caps, pre-flight token budget guard, and HTTP error surfacing."""

from __future__ import annotations

import http.client
import io
import json
import logging
import threading
import urllib.error
from http import HTTPStatus
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from factory.notebooks import ensure_notebook, save_chat, save_source
from factory.projects import build_repo_state_packet
from factory.scroll import CONTEXT_LIMIT, UpstreamHTTPError, call_llm, run_research_turn
from factory.scroll_api import handle_scroll_post
from factory.scroll_budget import (
    MAX_GROUNDING_SNIPPET_CHARS,
    MAX_GROUNDING_TOTAL_CHARS,
    compute_prompt_ceiling,
    estimate_messages_tokens,
    fit_turn_to_budget,
)
from factory.scroll_context import gather_grounding
from factory.ui import make_handler
from factory.web_search import MAX_SNIPPET_CHARS, search_searxng


def _mock_resp(payload: dict[str, Any]) -> MagicMock:
    resp = MagicMock()
    resp.read.return_value = json.dumps(payload).encode("utf-8")
    resp.__enter__.return_value = resp
    return resp


def test_web_and_rag_grounding_strictly_clipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    huge = {
        "results": [
            {"title": "T" * 500, "content": "W" * 50_000, "url": "https://example.com/" + ("u" * 900)}
            for _ in range(5)
        ]
    }
    monkeypatch.setattr("urllib.request.urlopen", lambda _req, timeout=10.0: _mock_resp(huge))
    web_hits = search_searxng("test query", role="lead_dev", max_results=5)
    assert len(web_hits) == 5 and all(len(h["snippet"]) <= MAX_SNIPPET_CHARS for h in web_hits)

    rag_hits = [{"source": "doc.md", "content": "R" * 30_000} for _ in range(6)]
    raw_web = [{"title": "Doc", "snippet": "W" * 30_000, "url": "https://example.com"} for _ in range(6)]
    retrieval, grounding = gather_grounding(
        "huge", use_rag=True, use_web=True,
        rag_fn=lambda _q, top_k=3: rag_hits, web_fn=lambda _q, **_: raw_web,
    )
    assert len(grounding) <= MAX_GROUNDING_TOTAL_CHARS
    for item in retrieval:
        assert len(item["content"] if item["kind"] == "RAG" else item["snippet"]) <= MAX_GROUNDING_SNIPPET_CHARS

    for idx in range(25):
        (tmp_path / f"mod_{idx}.py").write_text(f"def fn_{idx}(a, b):\n    return a + b\n", encoding="utf-8")
    assert len(build_repo_state_packet(tmp_path, max_chars=400)) <= 400


def test_web_search_failure_degrades_gracefully(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("factory.scroll.search_searxng", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("SearXNG down")))
    monkeypatch.setattr(
        "factory.scroll.call_llm",
        lambda *_a, **_k: {"content": "No web reply.", "prompt_tokens": 20, "completion_tokens": 5, "latency_s": 0.1, "tps": 50.0},
    )
    with caplog.at_level(logging.WARNING):
        out = run_research_turn(notebook="_chats", chat_id="web-down", user_text="news", use_web=True, root=tmp_path)
    assert out["reply"] == "No web reply." and out["trace"]["hits"] == 0
    assert "SearXNG down" in out["trace"].get("rag_error", "")
    assert any("Web search failed" in rec.message for rec in caplog.records)


def test_preflight_budget_priority_trimming_and_hard_ceiling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    history = [{"role": "user", "content": f"t-{i} " + ("H" * 10_000)} for i in range(6)]
    # (a) drops oldest history first while preserving grounding and sources
    fit_a = fit_turn_to_budget(
        base_inst="Sys", user_prefs="", repo_state="", sources_text="SRC " * 400, grounding_text="GRD " * 400,
        history=history, prompt_body="Question", context_limit=8192, max_tokens=2048,
    )
    assert fit_a["estimated_tokens"] <= fit_a["ceiling"] and len(fit_a["history"]) < len(history)
    assert "GRD" in fit_a["grounding_text"] and "SRC" in fit_a["sources_text"]

    # (b) trims grounding before sources when history is empty
    fit_b = fit_turn_to_budget(
        base_inst="Sys", user_prefs="", repo_state="", sources_text="SRC " * 1000, grounding_text="GRD " * 8000,
        history=[], prompt_body="Question", context_limit=8192, max_tokens=2048,
    )
    assert fit_b["estimated_tokens"] <= fit_b["ceiling"]
    assert len(fit_b["grounding_text"]) < len("GRD " * 8000) and fit_b["sources_text"] == "SRC " * 1000

    # (c) trims sources when grounding is already empty
    fit_c = fit_turn_to_budget(
        base_inst="Sys", user_prefs="", repo_state="", sources_text="SRC " * 12_000, grounding_text="",
        history=[], prompt_body="Question", context_limit=8192, max_tokens=2048,
    )
    assert fit_c["estimated_tokens"] <= fit_c["ceiling"] and len(fit_c["sources_text"]) < len("SRC " * 12_000)

    # End-to-end Turn 2 with huge history + sources + web hits stays <= 52,000 est tokens
    ensure_notebook(tmp_path, "big-proj")
    save_source(tmp_path, "big-proj", "spec.md", "S" * 20_000)
    save_chat(tmp_path, "big-proj", {"id": "t2", "title": "T2", "messages": [
        {"role": "user", "content": "U" * 180_000}, {"role": "assistant", "content": "A" * 180_000},
    ]})
    captured: list[list[dict[str, str]]] = []
    monkeypatch.setattr(
        "factory.scroll.call_llm",
        lambda msgs, **_: captured.append(msgs) or {"content": "ok", "prompt_tokens": 100, "completion_tokens": 10, "latency_s": 0.1, "tps": 100.0},
    )
    monkeypatch.setattr("factory.scroll.search_searxng", lambda _q, **_: [{"title": "Big", "snippet": "W" * 100_000, "url": "https://ex.com"}] * 5)
    run_research_turn(notebook="big-proj", chat_id="t2", user_text="Follow up", use_web=True, root=tmp_path)
    ceiling = compute_prompt_ceiling(CONTEXT_LIMIT, 8192)
    assert ceiling <= 52_000 and estimate_messages_tokens(captured[0]) <= ceiling < CONTEXT_LIMIT

    # Direct call_llm guard clips raw oversized messages before hitting LiteLLM
    sent: list[dict[str, Any]] = []
    monkeypatch.setenv("LITELLM_MASTER_KEY", "sk-testkey1234567890abcdef")  # gitleaks:allow

    def _fake_open(req: Any, timeout: float = 0) -> MagicMock:
        sent.append(json.loads((req.data or b"{}").decode("utf-8")))
        return _mock_resp({"choices": [{"message": {"content": "guarded"}}], "usage": {}})

    with patch("factory.scroll.urllib.request.urlopen", side_effect=_fake_open):
        call_llm([{"role": "system", "content": "S" * 10_000}, {"role": "user", "content": "X" * 350_000}])
    assert estimate_messages_tokens(sent[0]["messages"]) <= ceiling < CONTEXT_LIMIT


def test_upstream_http_400_context_error_surfaces_readable_json_and_redacts_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret_key = "sk-liveSecretKey1234567890ABCDEF"  # gitleaks:allow
    monkeypatch.setenv("LITELLM_MASTER_KEY", secret_key)
    err_body = json.dumps({
        "error": {
            "message": (
                "litellm.ContextWindowExceededError: request (65579 tokens) exceeds "
                f"the available context size (65536 tokens) auth={secret_key} " + ("x" * 400)
            )
        }
    }).encode("utf-8")

    def _raise_400(req: Any, timeout: float = 0) -> Any:
        raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {}, io.BytesIO(err_body))

    with patch("factory.scroll.urllib.request.urlopen", side_effect=_raise_400), pytest.raises(UpstreamHTTPError) as exc:
        call_llm([{"role": "user", "content": "hello"}])
    assert exc.value.status_code == 400 and "ContextWindowExceededError" in exc.value.message
    assert secret_key not in exc.value.message and len(exc.value.message) <= 300

    with patch("factory.scroll.urllib.request.urlopen", side_effect=_raise_400):
        res = handle_scroll_post(
            "/api/scroll/chat", {"notebook": "_chats", "chat_id": "err-1", "message": "hello"},
            notebooks_root=tmp_path / "nb", board_root=tmp_path / "board",
        )
    assert res is not None and res[1] == HTTPStatus.BAD_REQUEST
    assert "ContextWindowExceededError" in res[0]["error"] and secret_key not in res[0]["error"]

    def _raise_500_wrapped(req: Any, timeout: float = 0) -> Any:
        raise urllib.error.HTTPError(req.full_url, 500, "Internal Server Error", {}, io.BytesIO(err_body))

    repo, board = tmp_path / "repo", tmp_path / "board"
    repo.mkdir()
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(repo, board))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with patch("factory.scroll.urllib.request.urlopen", side_effect=_raise_500_wrapped):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request(
                "POST", "/api/scroll/chat",
                body=json.dumps({"notebook": "_chats", "chat_id": "http-err", "message": "hi"}),
                headers={"Content-Type": "application/json"},
            )
            resp = conn.getresponse()
            data = json.loads(resp.read().decode("utf-8"))
            conn.close()
        assert resp.status == 400 and "ContextWindowExceededError" in data["error"]
        assert "65579" in data["error"] and secret_key not in data["error"]
    finally:
        server.shutdown()
        server.server_close()
