"""Unit tests for factory schemas and mandatory secret/PII redaction."""

import pytest
from pydantic import ValidationError

from factory.redact import redact_text
from factory.schemas import OrderTelemetry, ReviewResult, WorkOrder


def test_work_order_defaults_and_validation() -> None:
    order = WorkOrder(id="WO-001", title="Init", goal="Verify defaults")
    assert order.status == "draft"
    assert order.clarifying_questions == []
    assert order.steering_notes == []

    with pytest.raises(ValidationError):
        WorkOrder(id="WO-002", title="Bad", goal="Invalid status", status="unknown")  # type: ignore[arg-type]


def test_review_result_score_bounds() -> None:
    ok = ReviewResult(verdict="APPROVE", score=92, summary="Clean diff")
    assert ok.verdict == "APPROVE"

    with pytest.raises(ValidationError):
        ReviewResult(verdict="REJECT", score=150, summary="Out of range")


def test_telemetry_defaults() -> None:
    tel = OrderTelemetry(order_id="WO-001", model="local-qwen36-moe-abliterated")
    assert tel.turns == 0
    assert tel.score is None


def test_redact_text_scrubs_secrets_and_pii() -> None:
    fake_google = "AIza" + "X" * 25
    fake_bearer = "Authorization: Bearer " + "t" * 20
    fake_pem = "-----BEGIN " + "PRIVATE KEY-----\nSECRET_BODY\n-----END " + "PRIVATE KEY-----"
    sample = (
        f"k={fake_google} {fake_bearer} DB_PASSWORD=supersecret "
        f"email=dev@example.com path=/home/cole/ai-datacenter\n{fake_pem}"
    )
    cleaned = redact_text(sample)
    assert fake_google not in cleaned
    assert "supersecret" not in cleaned
    assert "dev@example.com" not in cleaned
    assert "/home/cole" not in cleaned
    assert "SECRET_BODY" not in cleaned
    assert "[REDACTED_API_KEY]" in cleaned
    assert "[REDACTED_TOKEN]" in cleaned
    assert "[REDACTED_PRIVATE_KEY]" in cleaned
    assert "[REDACTED_EMAIL]" in cleaned
    assert "/home/[USER]" in cleaned
