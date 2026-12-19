"""Offline unit tests for factory.web_search role gating, redaction, and TTL facts."""

import io
import json
import urllib.error
from typing import Self

import pytest

from factory.web_search import SearchTelemetry, gate_fact_retention, search_searxng


class _FakeResponse(io.BytesIO):
    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


def test_reviewer_role_is_blocked() -> None:
    with pytest.raises(PermissionError):
        search_searxng("pytest fixture docs", role="reviewer")


def test_search_redacts_query_and_tracks_telemetry(monkeypatch: pytest.MonkeyPatch) -> None:
    captured_urls: list[str] = []

    def _fake_urlopen(req: object, timeout: float = 10.0) -> _FakeResponse:
        del timeout
        captured_urls.append(getattr(req, "full_url", ""))
        body = json.dumps(
            {
                "results": [
                    {
                        "title": "Python 3.14 Docs",
                        "content": "Release notes for Python 3.14.",
                        "url": "https://docs.python.org/3.14/",
                    }
                ]
            }
        ).encode("utf-8")
        return _FakeResponse(body)

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)
    stats = SearchTelemetry()
    hits = search_searxng(
        "python 3.14 api key sk-secret1234567890abcdef",
        role="coder",
        telemetry=stats,
    )

    assert len(hits) == 1
    assert "sk-secret" not in captured_urls[0]
    assert stats.calls == 1
    assert stats.successes == 1
    assert stats.failures == 0


def test_search_failure_increments_failure_counter(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(_req: object, timeout: float = 10.0) -> _FakeResponse:
        del timeout
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr("urllib.request.urlopen", _boom)
    stats = SearchTelemetry()
    hits = search_searxng("ruff rules", role="lead_dev", telemetry=stats)

    assert hits == []
    assert stats.calls == 1
    assert stats.successes == 0
    assert stats.failures == 1


def test_gate_fact_retention_requires_corroboration_and_sets_ttl() -> None:
    stats = SearchTelemetry()
    single = [{"url": "https://a.example/doc", "snippet": "Fact A"}]
    assert gate_fact_retention("Python 3.14 uses new parser.", single, telemetry=stats) is None

    corroborated = [
        {"url": "https://a.example/doc", "snippet": "Fact A"},
        {"url": "https://b.example/doc", "snippet": "Fact B"},
    ]
    fact = gate_fact_retention(
        "Python 3.14 uses new parser.", corroborated, ttl_days=7, telemetry=stats
    )
    assert fact is not None
    assert fact.expires_at > fact.fetched_at
    assert stats.facts_promoted == 1
