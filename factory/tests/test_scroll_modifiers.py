"""Offline unit tests for Scroll modifiers, 1M context budget, scroll model role, and RAG."""

from __future__ import annotations

import io
import json
import urllib.error
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from factory.models import get_models_payload, load_active_models, save_active_models
from factory.notebooks import ensure_notebook, save_chat, save_source
from factory.scroll import call_llm, run_research_turn
from factory.scroll_context import (
    MAX_CONTEXT_BUDGET,
    MIN_CONTEXT_BUDGET,
    clamp_context_budget,
    estimate_chat_budget,
    trim_context_to_budget,
)
from factory.scroll_modifiers import build_llm_payloads, normalize_modifiers


def _mock_resp(payload: dict[str, Any]) -> MagicMock:
    resp = MagicMock()
    resp.read.return_value = json.dumps(payload).encode("utf-8")
    resp.__enter__.return_value = resp
    return resp


def test_modifiers_normalization_and_local_vs_cloud_payloads() -> None:
    clamped = normalize_modifiers(
        {"temperature": 5.0, "thinking_level": "medium", "max_tokens": 999999, "top_p": 0.01, "repeat_penalty": 9.0}
    )
    assert clamped == {
        "temperature": 2.0,
        "thinking_level": "default",
        "max_tokens": 32768,
        "top_p": 0.1,
        "repeat_penalty": 1.5,
    }

    msgs = [{"role": "user", "content": "hi"}]
    full_def, core_def = build_llm_payloads(msgs, model="local-qwen36-moe-abliterated")
    assert full_def == core_def
    assert "reasoning_effort" not in full_def and "extra_body" not in full_def

    for level, expected_effort, expected_budget in (
        ("off", "off", 0),
        ("low", "low", 512),
        ("high", "high", 2048),
        ("xhigh", "xhigh", 8192),
    ):
        full_local, _ = build_llm_payloads(
            msgs,
            model="local-qwen4-35b-a3b",
            modifiers={"thinking_level": level, "repeat_penalty": 1.15, "temperature": 0.8},
        )
        assert full_local["reasoning_effort"] == expected_effort
        assert full_local["extra_body"] == {"reasoning_budget": expected_budget, "repeat_penalty": 1.15}

    full_cloud, _ = build_llm_payloads(
        msgs,
        model="cloud-reviewer",
        modifiers={"thinking_level": "off", "repeat_penalty": 1.25},
    )
    assert full_cloud["reasoning_effort"] == "off"
    assert full_cloud["frequency_penalty"] == 0.5
    assert "extra_body" not in full_cloud


def test_call_llm_retries_core_params_on_http_400_and_records_note(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LITELLM_MASTER_KEY", "k")
    sent_bodies: list[dict[str, Any]] = []
    seen_timeouts: list[float] = []

    def _fake_open(req: Any, timeout: float = 0) -> Any:
        seen_timeouts.append(timeout)
        body = json.loads((req.data or b"{}").decode("utf-8"))
        sent_bodies.append(body)
        if len(sent_bodies) == 1:
            raise urllib.error.HTTPError(
                req.full_url, 400, "Bad Request", {}, io.BytesIO(b'{"error":"unsupported"}')
            )
        return _mock_resp({"choices": [{"message": {"content": "ok after retry"}}], "usage": {}})

    with patch("factory.scroll.urllib.request.urlopen", side_effect=_fake_open):
        out = call_llm(
            [{"role": "user", "content": "hi"}],
            model="local-qwen4-35b-a3b",
            thinking_level="xhigh",
            repeat_penalty=1.2,
        )

    assert len(sent_bodies) == 2
    assert seen_timeouts == [300.0, 300.0]
    assert sent_bodies[0]["reasoning_effort"] == "xhigh"
    assert sent_bodies[0]["extra_body"] == {"reasoning_budget": 8192, "repeat_penalty": 1.2}
    assert "extra_body" not in sent_bodies[1] and "reasoning_effort" not in sent_bodies[1]
    assert out["content"] == "ok after retry"
    assert "HTTP 400" in str(out.get("modifier_note", ""))


def test_context_budget_clamping_and_history_source_trimming(tmp_path: Path) -> None:
    assert clamp_context_budget(100) == MIN_CONTEXT_BUDGET
    assert clamp_context_budget(5_000_000) == MAX_CONTEXT_BUDGET
    assert clamp_context_budget(1_000_000) == 1_000_000
    assert clamp_context_budget("bad") == 65536

    long_src = "S" * 40000
    history = [{"role": "user", "content": f"msg-{i} " + ("X" * 16000)} for i in range(6)]
    trimmed_src, trimmed_hist = trim_context_to_budget(
        long_src, history, budget=8192, reserved_tokens=1000
    )
    assert "[trimmed to fit context budget]" in trimmed_src
    assert len(trimmed_hist) < len(history)
    if trimmed_hist:
        assert trimmed_hist[-1] == history[-1]

    ensure_notebook(tmp_path, "big-nb")
    save_source(tmp_path, "big-nb", "doc.md", "hello world " * 100)
    chat = save_chat(tmp_path, "big-nb", {"id": "c1", "title": "C", "messages": [{"role": "user", "content": "hi"}]})
    est = estimate_chat_budget(tmp_path, "big-nb", chat, limit=1_000_000)
    assert est["limit"] == 1_000_000


def test_scroll_model_role_persistence_and_switching(tmp_path: Path) -> None:
    repo, board = tmp_path / "repo", tmp_path / "board"
    repo.mkdir()
    saved = save_active_models(board, {"scroll": "local-qwen4-35b-a3b"})
    assert saved["scroll"] == "local-qwen4-35b-a3b"
    assert load_active_models(board)["scroll"] == "local-qwen4-35b-a3b"

    with patch("factory.models.fetch_litellm_models", return_value=["local-qwen4-35b-a3b", "cloud-reviewer"]):
        payload = get_models_payload(repo, board)
    assert payload["scroll"] == "local-qwen4-35b-a3b"

    save_active_models(board, {"coder": "local-qwen-27b"})
    active = load_active_models(board)
    assert active["scroll"] == "local-qwen4-35b-a3b" and active["coder"] == "local-qwen-27b"


def test_use_rag_injection_and_error_surfacing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[list[dict[str, str]]] = []

    def _fake_llm(messages: list[dict[str, str]], **_: Any) -> dict[str, Any]:
        captured.append(messages)
        return {"content": "answer", "prompt_tokens": 10, "completion_tokens": 5, "latency_s": 0.1, "tps": 50.0}

    monkeypatch.setattr("factory.scroll.call_llm", _fake_llm)
    monkeypatch.setattr(
        "factory.scroll.retrieve_rag",
        lambda q, top_k=3: [{"source": "arch.md", "content": "Use HNSW index."}],
    )
    ok_out = run_research_turn(
        notebook="_chats", chat_id="rag-ok", user_text="How is RAG indexed?", use_rag=True, root=tmp_path
    )
    assert "[RAG] arch.md: Use HNSW index." in captured[0][0]["content"]
    assert ok_out["trace"]["hits"] == 1
    assert "rag_error" not in ok_out["trace"]

    def _broken_rag(q: str, top_k: int = 3) -> list[dict[str, Any]]:
        raise RuntimeError("pgvector container offline")

    monkeypatch.setattr("factory.scroll.retrieve_rag", _broken_rag)
    err_out = run_research_turn(
        notebook="_chats", chat_id="rag-err", user_text="Check RAG", use_rag=True, root=tmp_path
    )
    assert err_out["reply"] == "answer"
    assert "pgvector container offline" in err_out["trace"].get("rag_error", "")
