"""Offline unit tests for factory.run_helpers."""

import random

import pytest

from factory.run_helpers import (
    CLOUD_CODER_MODEL,
    LOCAL_CODER_MODEL,
    compute_trajectory_metrics,
    lookup_error_hints,
    pick_coder_model,
    to_search_stats,
)
from factory.web_search import SearchTelemetry


def test_pick_coder_model_defaults_local_and_supports_split() -> None:
    assert pick_coder_model(0.0) == (LOCAL_CODER_MODEL, True)
    assert pick_coder_model(1.0) == (CLOUD_CODER_MODEL, False)

    rng = random.Random(42)
    picks = [pick_coder_model(0.5, rng=rng)[1] for _ in range(20)]
    assert True in picks and False in picks


def test_lookup_error_hints_extracts_error_and_records_stats(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, str]] = []

    def _fake_search(
        query: str,
        *,
        role: str = "coder",
        max_results: int = 2,
        telemetry: SearchTelemetry | None = None,
    ) -> list[dict[str, str]]:
        del max_results
        seen.append((query, role))
        if telemetry is not None:
            telemetry.calls += 1
            telemetry.successes += 1
        return [
            {
                "title": "Pytest Docs",
                "snippet": "Check import path.",
                "url": "https://docs.pytest.org",
            }
        ]

    monkeypatch.setattr("factory.run_helpers.search_searxng", _fake_search)
    tel = SearchTelemetry()
    hints = lookup_error_hints("ok line\nModuleNotFoundError: No module named 'foo'", tel)

    assert "Pytest Docs" in hints
    assert seen == [("ModuleNotFoundError: No module named 'foo'", "coder")]
    stats = to_search_stats(tel)
    assert stats.calls == 1 and stats.successes == 1

    assert lookup_error_hints("all quiet here", tel) == ""


def test_compute_trajectory_metrics_clean_vs_recovered() -> None:
    clean = compute_trajectory_metrics(
        status="complete",
        turns=1,
        ruff_fails=0,
        pytest_fails=0,
        review_loops=1,
        planned_files=2,
        scope_drift_files=0,
    )
    assert clean == {
        "first_pass_clean": True,
        "step_efficiency": 1.0,
        "plan_adherence": 1.0,
        "error_recovery_rate": 1.0,
    }

    recovered = compute_trajectory_metrics(
        status="complete",
        turns=2,
        ruff_fails=1,
        pytest_fails=1,
        review_loops=2,
        planned_files=2,
        scope_drift_files=2,
    )
    assert recovered == {
        "first_pass_clean": False,
        "step_efficiency": 0.5,
        "plan_adherence": 0.5,
        "error_recovery_rate": 0.5,
    }
