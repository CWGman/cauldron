"""Offline unit tests for runtime active/switching model HUD and RAG end-to-end."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from factory.lead_dev import plan_spec
from factory.model_runtime import get_runtime_model_state, reset_runtime_model_state
from factory.models import save_active_models
from factory.reviewer import review_work_order
from factory.runner_coder import default_coder
from factory.schemas import WorkOrder
from factory.scroll import call_llm, run_research_turn
from factory.ui_state import build_state_payload

try:
    import sidecar.rag as sidecar_rag
except ModuleNotFoundError:
    sidecar_rag = None


def _mock_resp(payload: dict[str, Any]) -> MagicMock:
    resp = MagicMock()
    resp.read.return_value = json.dumps(payload).encode("utf-8")
    resp.__enter__.return_value = resp
    return resp


def test_runtime_active_and_switching_model_transitions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reset_runtime_model_state()
    repo, board = tmp_path / "repo", tmp_path / "board"
    repo.mkdir()
    monkeypatch.setenv("LITELLM_MASTER_KEY", "test-key")
    assert get_runtime_model_state() == {"active_model": None, "switching_model": False}

    save_active_models(board, {"scroll": "local-qwen36-moe-abliterated"})
    assert get_runtime_model_state() == {
        "active_model": "local-qwen36-moe-abliterated",
        "switching_model": False,
    }

    in_flight: list[dict[str, Any]] = []

    def _capture_open(body: dict[str, Any]) -> Any:
        def _open(req: Any, timeout: float = 0) -> MagicMock:
            in_flight.append(get_runtime_model_state())
            return _mock_resp(body)

        return _open

    ok_llm = {"choices": [{"message": {"content": "ok"}}], "usage": {}}
    with patch("factory.scroll.urllib.request.urlopen", side_effect=_capture_open(ok_llm)):
        call_llm([{"role": "user", "content": "hi"}], model="local-qwen36-moe-abliterated")
    assert in_flight[-1]["switching_model"] is False
    assert get_runtime_model_state()["active_model"] == "local-qwen36-moe-abliterated"

    lead_inner = json.dumps({"status": "clarifying", "clarifying_questions": ["Q?"], "work_orders": []})
    lead_body = {"choices": [{"message": {"content": lead_inner}}]}
    with patch("factory.lead_dev.urllib.request.urlopen", side_effect=_capture_open(lead_body)):
        plan_spec("Build app", repo, model="local-qwen4-35b-a3b")
    assert in_flight[-1]["switching_model"] is True
    assert get_runtime_model_state() == {"active_model": "local-qwen4-35b-a3b", "switching_model": False}

    rev_inner = json.dumps({"verdict": "APPROVE", "score": 96, "summary": "LGTM", "issues": [], "lesson_learned": []})
    rev_body = {"choices": [{"message": {"content": rev_inner}}]}
    with patch("factory.reviewer.urllib.request.urlopen", side_effect=_capture_open(rev_body)):
        review_work_order(WorkOrder(id="WO-1", title="T", goal="G"), "+x=1", "ok", model="cloud-reviewer")
    assert in_flight[-1]["switching_model"] is False
    assert get_runtime_model_state() == {"active_model": "cloud-reviewer", "switching_model": False}

    coder_states: list[dict[str, Any]] = []
    with (
        patch("factory.runner_coder.sandbox_available", return_value=False),
        patch(
            "factory.runner_coder.run_cmd",
            side_effect=lambda cmd, cwd, timeout_s=300: (coder_states.append(get_runtime_model_state()), (0, "ok"))[1],
        ),
    ):
        default_coder("Implement", repo, model="local-qwen-27b")
    assert coder_states[0]["switching_model"] is True
    assert get_runtime_model_state() == {"active_model": "local-qwen-27b", "switching_model": False}


def test_state_payload_exposes_active_model_and_rag_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reset_runtime_model_state()
    repo, board = tmp_path / "repo", tmp_path / "board"
    repo.mkdir()
    save_active_models(board, {"scroll": "local-qwen4-35b-a3b"})
    expected_reason = "sidecar.rag unavailable"
    if sidecar_rag is not None:
        expected_reason = "RAG embed service offline"
        monkeypatch.setattr(sidecar_rag, "rag_health", lambda: (False, expected_reason))
    payload = build_state_payload(repo, board)
    assert payload["active_model"] == "local-qwen4-35b-a3b"
    assert payload["switching_model"] is False
    assert payload["capabilities"]["rag"] is False
    assert payload["capabilities"]["rag_reason"] == expected_reason


@pytest.mark.skipif(sidecar_rag is None, reason="sidecar.rag not installed")
def test_sidecar_search_chunks_and_scroll_budget_grounding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_rows = [{"source": "docs/rag.md", "title": "rag.md", "chunk_index": 0, "score": 0.91, "content": "HNSW vector search"}]
    monkeypatch.setattr(sidecar_rag, "embed", lambda _t: "[0.1,0.2]")
    monkeypatch.setattr(sidecar_rag, "run_psql", lambda sql, variables=None, raw=False: json.dumps(fake_rows))
    hits = sidecar_rag.search_chunks("vector search", top_k=2)
    assert len(hits) == 1 and hits[0]["source"] == "docs/rag.md"

    monkeypatch.setattr(
        "factory.scroll.call_llm",
        lambda *_a, **_k: {"content": "ok", "prompt_tokens": 12, "completion_tokens": 6, "latency_s": 0.1, "tps": 60.0},
    )
    out = run_research_turn(
        notebook="_chats", chat_id="rag-ground", user_text="vector search", use_rag=True, root=tmp_path
    )
    assert out["trace"]["hits"] == 1
    assert out["budget"]["grounding"] > 0
    assert "rag_error" not in out["trace"]
