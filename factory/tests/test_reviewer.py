"""Offline unit tests for the stateless Reviewer harness."""

import json
from unittest.mock import MagicMock, patch

import pytest

from factory.reviewer import SYSTEM_PROMPT, build_review_packet, review_work_order
from factory.schemas import WorkOrder


def test_build_review_packet_redacts_secrets_and_includes_context() -> None:
    order = WorkOrder(
        id="WO-010",
        title="Test Packet",
        goal="Ensure scrubbing",
        steering_notes=["Keep functions small"],
    )
    fake_key = "AIza" + "Z" * 24
    diff = f"+KEY='{fake_key}'\n+PATH='/home/cole/ai-datacenter'\n"
    packet = build_review_packet(order, diff, "1 passed", rag_lessons=["Avoid global state"])

    assert fake_key not in packet
    assert "/home/cole" not in packet
    assert "[REDACTED_API_KEY]" in packet
    assert "/home/[USER]" in packet
    assert "Keep functions small" in packet
    assert "Avoid global state" in packet


def test_review_work_order_requires_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LITELLM_MASTER_KEY", raising=False)
    order = WorkOrder(id="WO-011", title="No Key", goal="Fail fast")
    with pytest.raises(RuntimeError, match="LITELLM_MASTER_KEY"):
        review_work_order(order, "+x = 1", "1 passed")


def test_review_work_order_parses_fenced_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LITELLM_MASTER_KEY", "test-dummy-key")
    inner = json.dumps(
        {
            "verdict": "REJECT",
            "score": 60,
            "summary": "Missing type hints.",
            "issues": ["Add return type to foo()"],
            "lesson_learned": ["Always type public helpers"],
        }
    )
    fence = "`" * 3
    fake_api_body = json.dumps({"choices": [{"message": {"content": f"{fence}json\n{inner}\n{fence}"}}]})

    mock_resp = MagicMock()
    mock_resp.read.return_value = fake_api_body.encode("utf-8")
    mock_resp.__enter__.return_value = mock_resp

    order = WorkOrder(id="WO-012", title="Fence Test", goal="Parse fenced JSON")
    with patch("factory.reviewer.urllib.request.urlopen", return_value=mock_resp):
        result = review_work_order(order, "+def foo(): pass", "1 passed")

    assert result.verdict == "REJECT"
    assert result.score == 60
    assert result.issues == ["Add return type to foo()"]


def test_review_work_order_retries_on_timeout_with_75s_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LITELLM_MASTER_KEY", "test-dummy-key")
    inner = json.dumps(
        {
            "verdict": "APPROVE",
            "score": 95,
            "summary": "Clean retry.",
            "issues": [],
            "lesson_learned": [],
        }
    )
    fake_api_body = json.dumps({"choices": [{"message": {"content": inner}}]})
    mock_resp = MagicMock()
    mock_resp.read.return_value = fake_api_body.encode("utf-8")
    mock_resp.__enter__.return_value = mock_resp

    seen_timeouts: list[int] = []

    def fake_urlopen(_req: object, timeout: int) -> MagicMock:
        seen_timeouts.append(timeout)
        if len(seen_timeouts) == 1:
            raise TimeoutError("timed out")
        return mock_resp

    order = WorkOrder(id="WO-013", title="Retry Test", goal="Retry transient timeout")
    with patch("factory.reviewer.urllib.request.urlopen", side_effect=fake_urlopen):
        result = review_work_order(order, "+x = 1", "1 passed")

    assert result.verdict == "APPROVE"
    assert seen_timeouts == [75, 75]


def test_review_work_order_extracts_usage_tokens_and_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LITELLM_MASTER_KEY", "test-dummy-key")
    inner = json.dumps(
        {"verdict": "APPROVE", "score": 92, "summary": "Good.", "issues": [], "lesson_learned": []}
    )
    order = WorkOrder(id="WO-014", title="Tok Test", goal="Measure tokens")

    resp_usage = MagicMock()
    resp_usage.read.return_value = json.dumps(
        {"choices": [{"message": {"content": inner}}], "usage": {"total_tokens": 1357}}
    ).encode("utf-8")
    resp_usage.__enter__.return_value = resp_usage
    with patch("factory.reviewer.urllib.request.urlopen", return_value=resp_usage):
        r1 = review_work_order(order, "+x = 1", "1 passed")
    assert r1.tokens_used == 1357

    resp_fallback = MagicMock()
    resp_fallback.read.return_value = json.dumps(
        {"choices": [{"message": {"content": inner}}]}
    ).encode("utf-8")
    resp_fallback.__enter__.return_value = resp_fallback
    with patch("factory.reviewer.urllib.request.urlopen", return_value=resp_fallback):
        r2 = review_work_order(order, "+x = 1", "1 passed")
    assert r2.tokens_used > 0


def test_reviewer_system_prompt_forbids_reject_solely_on_line_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert "MUST NOT return REJECT solely" in SYSTEM_PROMPT
    assert "soft line-count target" in SYSTEM_PROMPT
    assert "line headroom" in SYSTEM_PROMPT
    assert "non-blocking" in SYSTEM_PROMPT
    assert "APPROVE" in SYSTEM_PROMPT
    assert "future slice" in SYSTEM_PROMPT

    monkeypatch.setenv("LITELLM_MASTER_KEY", "test-dummy-key")
    inner = json.dumps({"verdict": "APPROVE", "score": 94, "summary": "OK; consider splitting later.", "issues": [], "lesson_learned": []})
    resp = MagicMock()
    resp.read.return_value = json.dumps({"choices": [{"message": {"content": inner}}]}).encode("utf-8")
    resp.__enter__.return_value = resp
    captured: list[dict[str, object]] = []

    def _capture(req: MagicMock, timeout: int = 0) -> MagicMock:
        captured.append(json.loads((req.data or b"{}").decode("utf-8")))
        return resp

    order = WorkOrder(id="WO-015", title="Web UI", goal="Render board", target_files=["app.js"])
    with patch("factory.reviewer.urllib.request.urlopen", side_effect=_capture):
        res = review_work_order(order, "+const a = 1;", "ok")

    assert res.verdict == "APPROVE"
    messages = captured[0]["messages"]
    assert isinstance(messages, list)
    assert "MUST NOT return REJECT solely" in str(messages[0]["content"])
