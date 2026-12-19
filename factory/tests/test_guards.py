"""Unit tests for Coder doom-loop and no-progress circuit breakers."""

from factory.guards import NoProgressGuard, ToolLoopGuard


def test_tool_loop_guard_nudges_once_then_aborts() -> None:
    guard = ToolLoopGuard(max_repeats=3)
    assert guard.record("read_file", "app.py", "1-50") == "ok"
    assert guard.record("read_file", "app.py", "1-50") == "ok"
    assert guard.record("read_file", "app.py", "1-50") == "nudge"
    assert guard.record("read_file", "app.py", "1-50") == "abort"


def test_tool_loop_guard_resets_streak_on_new_call() -> None:
    guard = ToolLoopGuard(max_repeats=3)
    assert guard.record("read_file", "a.py", "") == "ok"
    assert guard.record("read_file", "a.py", "") == "ok"
    assert guard.record("edit_file", "a.py", "fix") == "ok"
    assert guard.record("read_file", "a.py", "") == "ok"


def test_no_progress_guard_triggers_on_repeated_diff() -> None:
    guard = NoProgressGuard(max_stalls=2)
    assert guard.record_diff("+x = 1\n") is False
    assert guard.record_diff("+x = 1\n") is False
    assert guard.record_diff("+x = 1\n") is True


def test_no_progress_guard_resets_when_diff_changes() -> None:
    guard = NoProgressGuard(max_stalls=2)
    assert guard.record_diff("+x = 1\n") is False
    assert guard.record_diff("+x = 1\n") is False
    assert guard.record_diff("+x = 2\n") is False
    assert guard.record_diff("+x = 2\n") is False
    assert guard.record_diff("+x = 2\n") is True
