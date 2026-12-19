"""Unit tests for semantic chat titles, pytest exit-5 safety, and sandbox stdlib guardrails."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from factory import blueprint_spec, lead_dev, scroll_titles
from factory import scroll as scroll_mod
from factory.runner_gates import default_gates


def test_generate_chat_title_uses_fast_non_thinking_call_and_cleans_output() -> None:
    calls: list[dict[str, Any]] = []

    def _fake_client(messages: list[dict[str, str]], **kwargs: Any) -> dict[str, str]:
        calls.append({"messages": messages, **kwargs})
        return {"content": '<think>internal</think>\nTitle: "**Job Search Vault**"\nExtra line'}

    title = scroll_titles.generate_chat_title(
        "/spec Build a job search vault app",
        "Here is a plan for your SQLite-backed job search vault.",
        "local-qwen36-moe-abliterated",
        _fake_client,
    )
    assert title == "Job Search Vault"
    assert len(calls) == 1
    assert calls[0]["max_tokens"] == 24
    assert calls[0]["thinking_level"] == "off"
    assert calls[0]["timeout_s"] <= 10.0
    assert calls[0]["model"] == "local-qwen36-moe-abliterated"


def test_generate_chat_title_strips_slash_commands_and_falls_back_offline() -> None:
    assert scroll_titles.generate_chat_title("/grill   **Edge Cases** for SQLite?", "reply", "m", None) == (
        "Edge Cases for SQLite"
    )
    assert scroll_titles.generate_chat_title("/pin /distill", "reply", "m", None) == "New Chat"

    def _failing_client(*_a: Any, **_kw: Any) -> dict[str, str]:
        raise RuntimeError("upstream offline")

    assert scroll_titles.generate_chat_title(
        "/spec Track daily habits cleanly", "ok", "m", _failing_client
    ) == "Track daily habits cleanly"

    def _slash_reply(*_a: Any, **_kw: Any) -> dict[str, str]:
        return {"content": '`/spec Daily Habit Tracker.`'}

    assert scroll_titles.generate_chat_title("Build habit tracker", "ok", "m", _slash_reply) == (
        "Daily Habit Tracker"
    )


def test_run_research_turn_generates_title_only_on_first_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    title_calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        scroll_mod,
        "call_llm",
        lambda *_a, **_k: {
            "content": "Helpful answer", "prompt_tokens": 10, "completion_tokens": 5, "latency_s": 0.05, "tps": 100.0,
        },
    )

    def _fake_title(user_text: str, assistant_text: str, _model: str | None = None, _client: Any = None) -> str:
        title_calls.append((user_text, assistant_text))
        return "SQLite Cache Strategy"

    monkeypatch.setattr("factory.scroll_titles.generate_chat_title", _fake_title)

    turn1 = scroll_mod.run_research_turn(notebook="_chats", chat_id="t1", user_text="How should I cache SQLite?", root=tmp_path)
    assert turn1["chat"]["title"] == "SQLite Cache Strategy"
    assert len(title_calls) == 1

    turn2 = scroll_mod.run_research_turn(notebook="_chats", chat_id="t1", user_text="Follow up question", root=tmp_path)
    assert turn2["chat"]["title"] == "SQLite Cache Strategy"
    assert len(title_calls) == 1


def test_default_gates_allows_pytest_exit_5_when_no_test_files_exist(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("VALUE = 1\n", encoding="utf-8")

    def _fake_run(cmd: list[str], _cwd: Path, timeout_s: int = 120) -> tuple[int, str]:
        if "ruff" in " ".join(cmd):
            return 0, "All checks passed!"
        return 5, "no tests ran in 0.01s"

    with (
        patch("factory.runner_gates.sandbox_available", return_value=False),
        patch("factory.runner_gates.run_cmd", side_effect=_fake_run),
    ):
        passed, r_fail, p_fail, log = default_gates(tmp_path)

    assert (passed, r_fail, p_fail) == (True, False, False)
    assert "PYTEST (5)" in log
    assert "treated as pass" in log


def test_default_gates_fails_pytest_exit_5_when_test_file_exists(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_app.py").write_text("# empty test file\n", encoding="utf-8")

    def _fake_run(cmd: list[str], _cwd: Path, timeout_s: int = 120) -> tuple[int, str]:
        if "ruff" in " ".join(cmd):
            return 0, "All checks passed!"
        return 5, "no tests ran in 0.01s"

    with (
        patch("factory.runner_gates.sandbox_available", return_value=False),
        patch("factory.runner_gates.run_cmd", side_effect=_fake_run),
    ):
        passed, r_fail, p_fail, _log = default_gates(tmp_path)

    assert (passed, r_fail, p_fail) == (False, False, True)


def test_lead_dev_and_blueprint_spec_enforce_python_stdlib_sandbox_guard() -> None:
    required = ("sqlite3", "http.server", "json", "pathlib", "dataclasses", "unittest", "pytest")
    prompt = lead_dev.build_lead_dev_prompt("Build a Python API tracker", "=== REPO FILE TREE ===\n(empty)")
    bp_tail = blueprint_spec.build_blueprint_tail({"phase": 1, "slots": {}, "filled_count": 0, "missing_slots": []})
    bp_spec = blueprint_spec.compile_blueprint_spec({"phase": 1, "slots": {"core_goal": "Tracker"}}, "tracker")

    for text in (lead_dev.SYSTEM_PROMPT, prompt, bp_tail, bp_spec):
        for token in required:
            assert token in text
    for text in (prompt, bp_tail, bp_spec):
        assert "sqlalchemy" in text and "fastapi" in text
