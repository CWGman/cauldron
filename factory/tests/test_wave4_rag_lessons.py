"""Unit tests for Wave 4: Reviewer RAG lesson auto-feed and Lead Dev dynamic-tail recall."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from factory import rag_bridge
from factory.board import move_order
from factory.lead_dev import build_lead_dev_prompt, plan_spec, save_drafts
from factory.rag_lessons import (
    recall_lessons,
    record_review_lessons,
    record_reviewer_lesson,
)
from factory.reviewer import review_work_order
from factory.runner_review import run_review_step
from factory.runner_telemetry import RunMetrics
from factory.schemas import ReviewResult, WorkOrder

try:
    import sidecar.rag as sidecar_rag
except ModuleNotFoundError:
    sidecar_rag = None


def _mock_resp(payload: dict[str, Any]) -> MagicMock:
    resp = MagicMock()
    resp.read.return_value = json.dumps(payload).encode("utf-8")
    resp.__enter__.return_value = resp
    return resp


@pytest.mark.skipif(sidecar_rag is None, reason="sidecar.rag not installed")
def test_upsert_memory_pgvector(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sql_calls: list[tuple[str, dict[str, str]]] = []
    monkeypatch.setattr(sidecar_rag, "rag_health", lambda: (True, ""))
    monkeypatch.setattr(sidecar_rag, "embed", lambda _t: "[0.1,0.2]")

    def _fake_psql(sql: str, variables: dict[str, str] | None = None, *, raw: bool = False) -> str:
        sql_calls.append((sql, dict(variables or {})))
        return "OK"

    monkeypatch.setattr(sidecar_rag, "run_psql", _fake_psql)
    res_pg = rag_bridge.upsert_memory(
        "Always close sqlite connections", bucket="demo", title="Lesson", notebooks_root=tmp_path
    )
    assert res_pg["backend"] == "pgvector" and res_pg["stored"] is True
    assert any("DELETE FROM knowledge_chunks" in sql for sql, _ in sql_calls)
    assert any("INSERT INTO knowledge_chunks" in sql for sql, _ in sql_calls)


def test_upsert_memory_local_jsonl_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Offline fallback writes deduplicated local JSONL with zero errors and is searchable
    monkeypatch.setattr(rag_bridge, "_can_call_pgvector", lambda _m: False)
    r1 = record_reviewer_lesson(
        "Never run pip install inside sandbox", project="demo", order_id="WO-1",
        verdict="REJECT", score=60, notebooks_root=tmp_path,
    )
    r2 = record_reviewer_lesson(
        "  Never run pip install inside sandbox  ", project="demo", order_id="WO-2",
        verdict="APPROVE", score=95, notebooks_root=tmp_path,
    )
    assert r1 is not None and r1["backend"] == "local" and r2 is not None
    lines = rag_bridge.local_lessons_path(tmp_path).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert record_reviewer_lesson("   ", project="demo", notebooks_root=tmp_path) is None
    recalled = recall_lessons("pip install sandbox", project="demo", limit=3, notebooks_root=tmp_path)
    assert recalled == ["Never run pip install inside sandbox"]


def test_reviewer_and_runner_feed_lessons_and_swallow_rag_outages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        rag_bridge, "upsert_memory",
        lambda text, **kw: (calls.append({"text": text, **kw}), {"backend": "pgvector", "stored": True})[1],
    )
    assert record_review_lessons(["", "Keep helpers tiny", "keep helpers tiny"], project="app", order_id="WO-3") == 1
    assert len(calls) == 1 and calls[0]["text"] == "Keep helpers tiny"

    # Direct review_work_order records lesson_learned
    monkeypatch.setenv("LITELLM_MASTER_KEY", "test-key")
    inner = json.dumps({
        "verdict": "APPROVE", "score": 93, "summary": "Good",
        "issues": [], "lesson_learned": ["Pin FastAPI response models"],
    })
    order = WorkOrder(id="WO-10", project="tracker", title="API", goal="Add routes")
    with patch("factory.reviewer.urllib.request.urlopen", return_value=_mock_resp({"choices": [{"message": {"content": inner}}]})):
        res = review_work_order(order, "+x=1", "ok")
    assert res.verdict == "APPROVE"
    assert any("Pin FastAPI response models" in c["text"] for c in calls)

    # RAG outage never fails review_work_order or run_review_step
    def _boom(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise RuntimeError("pgvector connection refused")

    monkeypatch.setattr(rag_bridge, "upsert_memory", _boom)
    with patch("factory.reviewer.urllib.request.urlopen", return_value=_mock_resp({"choices": [{"message": {"content": inner}}]})):
        assert review_work_order(order, "+x=1", "ok").verdict == "APPROVE"

    board = tmp_path / "board"
    save_drafts([order], board / "drafts")
    move_order(board, "WO-10", "draft", "queue")
    in_prog = move_order(board, "WO-10", "queue", "in_progress")
    done_order, approved = run_review_step(
        in_prog, in_prog, RunMetrics(), board_root=board,
        review_fn=lambda _o, _d, _g: ReviewResult(
            verdict="APPROVE", score=91, summary="OK", lesson_learned=["Always validate JSON payloads"]
        ),
        slice_idx=None, is_last_slice=True, has_more_loops=False,
    )
    assert approved is True and done_order.status == "complete"


def test_recall_lessons_bounds_and_preserves_lead_dev_static_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_hits = [
        {"source": "lesson://other/1", "title": "Lesson", "content": "A" * 320},
        {"source": "lesson://demo/2", "title": "Lesson", "content": "B" * 320},
        {"source": "lesson://other/3", "title": "Lesson", "content": "C" * 320},
        {"source": "lesson://other/4", "title": "Lesson", "content": "D" * 320},
    ]
    monkeypatch.setattr(rag_bridge, "query_memory", lambda *_a, **_k: fake_hits)
    lessons = recall_lessons("build api", project="demo", limit=3, max_chars=800)
    assert len(lessons) <= 3 and lessons[0].startswith("B")
    assert len("\n".join(f"- {item}" for item in lessons)) <= 800

    base_prompt = build_lead_dev_prompt("Build API", "=== REPO FILE TREE ===\napp.py")
    tail_prompt = build_lead_dev_prompt("Build API", "=== REPO FILE TREE ===\napp.py", rag_lessons=lessons)
    assert tail_prompt.startswith(base_prompt)
    assert "## Past Order Lessons (RAG)" in tail_prompt
    assert tail_prompt.index("=== REPO FILE TREE ===") < tail_prompt.index("## Past Order Lessons (RAG)")

    # Auto-recall inside plan_spec injects tail without mutating static prefix
    monkeypatch.setenv("LITELLM_MASTER_KEY", "test-key")
    sent: list[dict[str, Any]] = []
    plan_json = json.dumps({
        "status": "ready", "clarifying_questions": [],
        "work_orders": [{"id": "WO-1", "title": "API", "goal": "Build", "target_files": ["api.py"]}],
    })
    with patch(
        "factory.lead_dev.urllib.request.urlopen",
        side_effect=lambda req, timeout=0: (
            sent.append(json.loads((req.data or b"{}").decode("utf-8"))),
            _mock_resp({"choices": [{"message": {"content": plan_json}}]}),
        )[1],
    ):
        plan_spec("Build API", tmp_path, project="demo")
    assert "## Past Order Lessons (RAG)" in sent[0]["messages"][1]["content"]

    monkeypatch.setattr(rag_bridge, "query_memory", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("down")))
    assert recall_lessons("build api", project="demo") == []
