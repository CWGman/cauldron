"""Unit tests for Wave 6.2: Model Compatibility Shim and Archives Telemetry API."""

from __future__ import annotations

import io
import json
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from factory.board import save_telemetry
from factory.model_compat import call_with_schema_fallback, split_inline_think
from factory.reviewer import review_work_order
from factory.schemas import OrderTelemetry, ReviewerStats, WorkOrder, WorkOrderSlice
from factory.scroll import call_llm
from factory.telemetry import append_turn_log
from factory.ui import make_handler


def test_split_inline_think_closed_unclosed_and_existing_reasoning() -> None:
    assert split_inline_think("<think>Step 1</think>\nFinal answer.") == ("Final answer.", "Step 1")
    assert split_inline_think("Intro.\n<THINK>Trailing thought") == ("Intro.", "Trailing thought")
    assert split_inline_think("<think>Budget hit mid-thought") == ("", "Budget hit mid-thought")
    assert split_inline_think("<think>Inline</think>\nVisible.", existing_reasoning="Backend") == (
        "Visible.", "Backend\n\nInline"
    )
    assert split_inline_think("<think>Same</think>Done", existing_reasoning="Same") == ("Done", "Same")


def _assert_schema_retry(payload: dict[str, Any], code: int, err_body: bytes) -> None:
    calls: list[dict[str, Any]] = []

    def flaky(p: dict[str, Any]) -> dict[str, str]:
        calls.append(p)
        if len(calls) == 1:
            raise urllib.error.HTTPError("http://127.0.0.1/v1", code, "Bad", {}, io.BytesIO(err_body))
        return {"recovered": "true"}

    assert call_with_schema_fallback(flaky, payload) == {"recovered": "true"}
    assert len(calls) == 2 and "response_format" not in calls[1]
    assert any("valid json" in str(m.get("content", "")).lower() for m in calls[1]["messages"])


def test_call_with_schema_fallback_passthrough_and_http_400_422_retry() -> None:
    seen: list[dict[str, Any]] = []
    payload = {
        "model": "local-test",
        "response_format": {"type": "json_schema", "json_schema": {"name": "demo", "schema": {}}},
        "messages": [{"role": "user", "content": "Return JSON"}],
    }
    assert call_with_schema_fallback(lambda p: (seen.append(p) or {"ok": "yes"}), payload) == {"ok": "yes"}
    assert len(seen) == 1 and "response_format" in seen[0]

    _assert_schema_retry(payload, 400, b'{"error":"json_schema unsupported"}')
    _assert_schema_retry(payload, 422, b'{"detail":"invalid response_format"}')

    auth_calls = 0

    def bad_auth(_p: dict[str, Any]) -> dict[str, str]:
        nonlocal auth_calls
        auth_calls += 1
        raise urllib.error.HTTPError("http://127.0.0.1/v1", 400, "Bad", {}, io.BytesIO(b'{"error":"invalid api key"}'))

    with pytest.raises(urllib.error.HTTPError):
        call_with_schema_fallback(bad_auth, payload)
    assert auth_calls == 1


def test_reviewer_and_scroll_wire_model_compat(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("LITELLM_MASTER_KEY", "dummy-key")
    review_json = json.dumps({"verdict": "APPROVE", "score": 93, "summary": "Solid.", "issues": [], "lesson_learned": []})
    resp = MagicMock()
    resp.read.return_value = json.dumps(
        {"choices": [{"message": {"content": f"<think>Check diff</think>\n{review_json}"}}]}
    ).encode("utf-8")
    resp.__enter__.return_value = resp
    sent: list[dict[str, Any]] = []

    def fake_rev_open(req: Any, timeout: int = 0) -> MagicMock:
        sent.append(json.loads((req.data or b"{}").decode("utf-8")))
        if len(sent) == 1:
            raise urllib.error.HTTPError(req.full_url, 400, "Bad", {}, io.BytesIO(b'{"error":"response_format unsupported"}'))
        return resp

    wo = WorkOrder(id="WO-COMPAT", title="Compat", goal="Check shim")
    with patch("factory.reviewer.urllib.request.urlopen", side_effect=fake_rev_open):
        result = review_work_order(wo, "+x = 1", "1 passed", board_root=tmp_path)
    assert result.verdict == "APPROVE" and result.score == 93
    assert len(sent) == 2 and "response_format" not in sent[1]

    scroll_resp = MagicMock()
    scroll_resp.read.return_value = json.dumps(
        {"choices": [{"message": {"content": "<think>Deep reasoning cut off"}}]}
    ).encode("utf-8")
    scroll_resp.__enter__.return_value = scroll_resp
    with patch("factory.scroll.urllib.request.urlopen", return_value=scroll_resp):
        out = call_llm([{"role": "user", "content": "Hi"}], model="local-test", board_root=tmp_path)
    assert out["reasoning"] == "Deep reasoning cut off" and "reasoning budget" in out["content"]


def _http_get(url: str) -> tuple[int, dict[str, str], bytes]:
    with urllib.request.urlopen(url, timeout=5) as resp:
        return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()


def _seed_archives_board(board: Path) -> None:
    (board / "saved").mkdir(parents=True)
    (board / "complete").mkdir(parents=True)
    ts1, ts2 = datetime(2026, 12, 13, 18, 0, tzinfo=UTC), datetime(2026, 12, 13, 19, 0, tzinfo=UTC)
    wo_saved = WorkOrder(
        id="WO-101", title="Ship Archives", project="cauldron", goal="Ship API with AIza" + "X" * 24,
        status="saved", checkpoint_commit="abc12345def", completed_at=ts2, active_seconds=42.5,
        slices=[WorkOrderSlice(id="S1", title="Backend", goal="Add API", tokens=500)],
    )
    wo_complete = WorkOrder(
        id="WO-100", title="Add Shim", project="alpha", goal="Compat shim",
        status="complete", completed_at=ts1, active_seconds=12.0,
    )
    (board / "saved" / "WO-101.json").write_text(wo_saved.model_dump_json(indent=2), encoding="utf-8")
    (board / "complete" / "WO-100.json").write_text(wo_complete.model_dump_json(indent=2), encoding="utf-8")
    save_telemetry(
        board,
        OrderTelemetry(
            order_id="WO-101", model="local-qwen-27b", prompt_tokens=1000, completion_tokens=500,
            duration_s=45.0, review_loops=1, first_pass_clean=True, score=96, outcome="good", outcome_weight=0.96,
            reviewer=ReviewerStats(model="cloud-reviewer", verdict="APPROVE", score=96),
        ),
    )
    append_turn_log(board, "WO-101", "coder", "edit", "Implemented archives_api.py", slice_label="S1", tokens=1200)
    (board / "meta" / "evals.jsonl").write_text(
        "\nnot-valid-json\n"
        + json.dumps({"order_id": "WO-100", "model": "local-qwen36", "reviewer_model": "cloud-rev", "verdict": "APPROVE", "score": 84, "tokens": 900, "review_loops": 2, "first_pass_clean": False}) + "\n"
        + json.dumps({"order_id": "WO-099", "title": "Legacy Eval", "project": "legacy", "model": "local-old", "score": 90, "tokens": 600, "saved_at": "2026-12-12T10:00:00+00:00"}) + "\n",
        encoding="utf-8",
    )


def test_archives_api_and_export_endpoints(tmp_path: Path) -> None:
    repo, board = tmp_path / "repo", tmp_path / "board"
    repo.mkdir()
    board.mkdir()
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(repo, board))
    base = f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        status, _, body = _http_get(f"{base}/api/archives")
        assert status == 200 and json.loads(body)["items"] == []

        _seed_archives_board(board)
        status, _, body = _http_get(f"{base}/api/archives")
        assert status == 200
        payload = json.loads(body)
        items = payload["items"]
        assert [i["order_id"] for i in items] == ["WO-101", "WO-100", "WO-099"]
        required = {
            "order_id", "title", "project", "status", "model", "reviewer_model", "verdict", "score",
            "tokens", "duration_s", "review_loops", "first_pass_clean", "checkpoint_commit", "saved_at", "slice_count",
        }
        assert all(required.issubset(row.keys()) for row in items)
        assert items[0]["slice_count"] == 1 and items[0]["checkpoint_commit"] == "abc12345def"
        assert items[0]["tokens"] == 1500 and items[0]["reviewer_model"] == "cloud-reviewer"
        assert items[1]["model"] == "local-qwen36" and items[1]["score"] == 84
        assert payload["summary"] == {"total_shipped": 3, "first_pass_clean_pct": 33.3, "avg_score": 90.0, "total_tokens": 3000}

        exp_status, headers, exp_body = _http_get(f"{base}/api/archives/export")
        assert exp_status == 200
        assert 'attachment; filename="cauldron-trajectories.jsonl"' in headers.get("content-disposition", "")
        assert "ndjson" in headers.get("content-type", "")
        rows = [json.loads(line) for line in exp_body.decode("utf-8").splitlines() if line.strip()]
        assert len(rows) == 3 and rows[0]["order_id"] == "WO-101" and rows[0]["turn_count"] == 1
        assert rows[0]["turns"][0]["summary"] == "Implemented archives_api.py"
        assert "[REDACTED_API_KEY]" in rows[0]["goal"]
    finally:
        server.shutdown()
        server.server_close()
