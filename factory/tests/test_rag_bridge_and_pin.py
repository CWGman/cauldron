"""Unit tests for factory.rag_bridge, /pin persistence, and POST /api/scroll/pin."""

from __future__ import annotations

import json
from http import HTTPStatus
from pathlib import Path
from typing import Any

import pytest

from factory.notebooks import CHATS_BUCKET
from factory.rag_bridge import (
    is_rag_available,
    local_pins_path,
    pin_memory,
    query_memory,
)
from factory.scroll import run_research_turn
from factory.scroll_api import handle_scroll_post
from factory.scroll_context import rag_available, retrieve_rag

try:
    import sidecar.rag as sidecar_rag
except ModuleNotFoundError:
    sidecar_rag = None


@pytest.mark.skipif(sidecar_rag is None, reason="sidecar.rag not installed")
def test_rag_bridge_pgvector_pin_and_query(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    inserted: list[dict[str, str]] = []
    monkeypatch.setattr(sidecar_rag, "rag_health", lambda: (True, ""))
    monkeypatch.setattr(sidecar_rag, "embed", lambda _t: "[0.1,0.2]")

    def _fake_psql(sql: str, variables: dict[str, str] | None = None, *, raw: bool = False) -> str:
        if "INSERT INTO knowledge_chunks" in sql:
            inserted.append(dict(variables or {}))
            return "INSERT 0 1"
        rows = [{"source": "pin://_chats/1", "title": "Pin", "chunk_index": 0, "score": 0.95, "content": "RTX 5090 runs at 32GB"}]
        return json.dumps(rows)

    monkeypatch.setattr(sidecar_rag, "run_psql", _fake_psql)
    avail = is_rag_available(notebooks_root=tmp_path)
    assert avail["available"] is True and avail["backend"] == "pgvector"
    assert rag_available(notebooks_root=tmp_path) is True

    pinned = pin_memory("RTX 5090 runs at 32GB", bucket=CHATS_BUCKET, title="GPU", notebooks_root=tmp_path)
    assert pinned["backend"] == "pgvector" and pinned["stored"] is True
    assert len(inserted) == 1 and inserted[0]["content"] == "RTX 5090 runs at 32GB"
    assert not local_pins_path(tmp_path).exists()

    hits = query_memory("RTX 5090", top_k=3, notebooks_root=tmp_path)
    assert len(hits) == 1 and "RTX 5090" in hits[0]["content"]


def test_rag_bridge_local_fallback_when_postgres_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if sidecar_rag is not None:
        monkeypatch.setattr(sidecar_rag, "rag_health", lambda: (False, "RAG embed service offline"))
    before = is_rag_available(notebooks_root=tmp_path)
    assert before["available"] is False and before["backend"] == "none"

    pinned = pin_memory("Postgres pgvector uses HNSW cosine index", bucket="ai-eng", title="RAG", notebooks_root=tmp_path)
    assert pinned["backend"] == "local" and pinned["stored"] is True
    assert local_pins_path(tmp_path).is_file()

    after = is_rag_available(notebooks_root=tmp_path)
    assert after["available"] is True and after["backend"] == "local" and after["local_fallback"] is True
    assert rag_available(notebooks_root=tmp_path) is True

    hits = retrieve_rag("HNSW cosine", top_k=3, notebooks_root=tmp_path)
    assert len(hits) == 1
    assert hits[0]["source"] == "_memory/pins.md"
    assert "HNSW cosine" in hits[0]["content"]


def test_pin_skill_and_post_pin_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if sidecar_rag is not None:
        monkeypatch.setattr(sidecar_rag, "rag_health", lambda: (False, "offline"))
    monkeypatch.setattr(
        "factory.scroll.call_llm",
        lambda *_a, **_k: {
            "content": "- Always keep files under 200 lines.",
            "prompt_tokens": 20, "completion_tokens": 12, "latency_s": 0.1, "tps": 120.0,
        },
    )

    out = run_research_turn(
        notebook=CHATS_BUCKET,
        chat_id="pin-chat",
        user_text="/pin Remember our 200-line modularity cap",
        root=tmp_path,
    )
    assert out["trace"]["skill"] == "/pin"
    assert out["pinned_memory"]["stored"] is True
    assert out["pinned_memory"]["backend"] == "local"
    assert out["trace"]["pinned_memory"]["backend"] == "local"
    assert "200 lines" in local_pins_path(tmp_path).read_text(encoding="utf-8")

    # POST /api/scroll/pin endpoint (1-click Pin button backend)
    res = handle_scroll_post(
        "/api/scroll/pin",
        {"notebook": CHATS_BUCKET, "text": "Use pgvector for durable notes", "title": "Note"},
        notebooks_root=tmp_path,
        board_root=tmp_path / "board",
    )
    assert res is not None and res[1] == HTTPStatus.OK
    assert res[0]["stored"] is True and res[0]["backend"] == "local"

    bad = handle_scroll_post(
        "/api/scroll/pin",
        {"notebook": CHATS_BUCKET, "text": "   "},
        notebooks_root=tmp_path,
        board_root=tmp_path / "board",
    )
    assert bad is not None and bad[1] == HTTPStatus.BAD_REQUEST

    # Retrieved by local fallback on subsequent RAG turn
    def _capture_llm(msgs: list[dict[str, str]], **_: Any) -> dict[str, Any]:
        return {"content": msgs[0]["content"], "prompt_tokens": 10, "completion_tokens": 10, "latency_s": 0.05, "tps": 100.0}

    monkeypatch.setattr("factory.scroll.call_llm", _capture_llm)
    rag_turn = run_research_turn(
        notebook=CHATS_BUCKET,
        chat_id="rag-recall",
        user_text="What is our modularity cap?",
        use_rag=True,
        root=tmp_path,
    )
    assert rag_turn["trace"]["hits"] >= 1
    assert "200 lines" in rag_turn["reply"]
