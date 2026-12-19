"""Deterministic gates (ruff, pytest, Playwright preview) and recovery helpers."""

import sys
from collections.abc import Callable
from pathlib import Path

from factory.failure_digest import format_failure_digest
from factory.gate_helpers import (
    changed_python_files,
    check_target_test_files_touched,
    format_gate_sections,
    has_pytest_files,
    has_python_files,
    is_node_test_cmd,
    resolve_ty_binary,
    rewrite_node_test_cmd,
    strip_node_internal_frames,
    tail_lines,
)
from factory.git_ops import get_slice_diff, get_work_diff
from factory.guards import NoProgressGuard
from factory.preview_check import check_page_not_blank
from factory.preview_gate import run_preview_gate as _adapter_preview_gate
from factory.queue_lock import load_auto_checkpoint
from factory.recovery import apply_recovery_to_order
from factory.run_helpers import lookup_error_hints
from factory.runner_coder import run_cmd
from factory.runner_review import run_review_step
from factory.runner_telemetry import RunMetrics
from factory.sandbox import build_sandbox_cmd, sandbox_available
from factory.schemas import OrderStatus, WorkOrder
from factory.telemetry import append_turn_log
from factory.web_search import SearchTelemetry

DEFAULT_RUFF_CMD = [str(Path(sys.executable).parent / "ruff"), "check", "--isolated"]
DEFAULT_PYTEST_CMD = [str(Path(sys.executable).parent / "pytest"), "-q"]
GateFn = Callable[[Path], tuple[bool, bool, bool, str]]

__all__ = [
    "DEFAULT_PYTEST_CMD", "DEFAULT_RUFF_CMD", "GateFn", "build_gate_feedback",
    "default_gates", "evaluate_gates_and_preview", "maybe_auto_recover",
    "run_acceptance_tests", "run_preview_gate", "run_review_step",
]


def run_preview_gate(repo_root: Path, order_id: str, board_root: Path, *, slice_label: str | None = None) -> str | None:
    """Return failure feedback if a previewable web build renders blank or is unbuilt, else None."""
    return _adapter_preview_gate(repo_root, order_id, board_root, slice_label=slice_label, check_fn=check_page_not_blank)


def _run_acceptance_entries(repo_root: Path, commands: list[str], *, use_sandbox: bool) -> tuple[bool, list[tuple[str, bool, str]]]:
    entries: list[tuple[str, bool, str]] = []
    all_ok = True
    for raw in commands:
        cmd_str = raw.strip()
        if not cmd_str:
            continue
        inner = ["sh", "-c", rewrite_node_test_cmd(cmd_str)]
        rc, out = run_cmd(build_sandbox_cmd(inner, repo_root) if use_sandbox else inner, repo_root, timeout_s=60)
        if is_node_test_cmd(cmd_str):
            out = strip_node_internal_frames(out)
        entries.append((cmd_str, rc == 0, f"=== ACCEPTANCE ({rc}): {cmd_str} ===\n{tail_lines(out, 60)}"))
        all_ok = all_ok and rc == 0
    return all_ok, entries


def run_acceptance_tests(repo_root: Path, commands: list[str], *, use_sandbox: bool) -> tuple[bool, str]:
    """Run slice acceptance commands (60s cap each) and return (all_passed, log)."""
    all_ok, entries = _run_acceptance_entries(repo_root, commands, use_sandbox=use_sandbox)
    return all_ok, format_gate_sections(entries, all_ok)


def _auto_fix_ruff(repo_root: Path, since_ref: str | None, use_box: bool) -> None:
    """Best-effort pre-gate `ruff check --fix` on changed Python files (non-fatal)."""
    if not (py_files := changed_python_files(repo_root, since_ref)):
        return
    cmd = build_sandbox_cmd(["ruff", "check", "--isolated", "--fix", *py_files], repo_root) if use_box else [*DEFAULT_RUFF_CMD, "--fix", *py_files]
    try:
        run_cmd(cmd, repo_root, timeout_s=60)
    except OSError:
        pass


def _run_python_entries(repo_root: Path, use_box: bool, since_ref: str | None = None) -> tuple[bool, bool, list[tuple[str, bool, str]]]:
    _auto_fix_ruff(repo_root, since_ref, use_box)
    r_rc, r_out = run_cmd(build_sandbox_cmd(["ruff", "check", "--isolated", "."], repo_root) if use_box else DEFAULT_RUFF_CMD, repo_root, timeout_s=120)
    p_rc, p_out = run_cmd(build_sandbox_cmd(["pytest", "-q"], repo_root) if use_box else DEFAULT_PYTEST_CMD, repo_root, timeout_s=180)
    no_tests_ok = p_rc == 5 and not has_pytest_files(repo_root)
    p_fail = p_rc != 0 and not no_tests_ok
    note = "\n(No tests/ or test_*.py files yet — PYTEST exit 5 treated as pass.)" if no_tests_ok else ""
    return r_rc != 0, p_fail, [
        ("ruff check .", r_rc == 0, f"=== RUFF ({r_rc}) ===\n{r_out}"),
        ("pytest -q", not p_fail, f"=== PYTEST ({p_rc}) ===\n{p_out}{note}"),
    ]


def _run_ty_entry(repo_root: Path, since_ref: str | None) -> tuple[bool, tuple[str, bool, str] | None]:
    ty_bin = resolve_ty_binary(repo_root)
    if not ty_bin or not (py_files := changed_python_files(repo_root, since_ref)):
        return False, None
    rc, out = run_cmd([ty_bin, "check", *py_files], repo_root, timeout_s=60)
    return rc != 0, (f"ty check {' '.join(py_files)}", rc == 0, f"=== TY CHECK ({rc}) ===\n{tail_lines(out, 60)}")


def default_gates(
    repo_root: Path, acceptance_tests: list[str] | None = None, *,
    target_files: list[str] | None = None, since_ref: str | None = None,
) -> tuple[bool, bool, bool, str]:
    """Run ruff/pytest/ty when Python files exist, target-test diff check, and slice acceptance_tests."""
    tests = [c.strip() for c in (acceptance_tests or []) if c and c.strip()]
    has_py = has_python_files(repo_root)
    if not has_py and not tests:
        t_ok, t_label, t_sec = check_target_test_files_touched(repo_root, target_files, since_ref)
        if t_ok:
            return True, False, False, "=== GATES ===\nNo Python files detected — skipped ruff/pytest."
        return False, False, True, format_gate_sections([(t_label, t_ok, t_sec)], False)
    use_box, entries, r_fail, p_fail, acc_ok = sandbox_available(), [], False, False, True
    if has_py:
        r_fail, p_py_fail, py_entries = _run_python_entries(repo_root, use_box, since_ref)
        p_fail = p_fail or p_py_fail
        entries.extend(py_entries)
        ty_fail, ty_entry = _run_ty_entry(repo_root, since_ref)
        r_fail = r_fail or ty_fail
        if ty_entry is not None:
            entries.append(ty_entry)
    if tests:
        acc_ok, acc_entries = _run_acceptance_entries(repo_root, tests, use_sandbox=use_box)
        p_fail = p_fail or not acc_ok
        entries.extend(acc_entries)
    t_ok, t_label, t_sec = check_target_test_files_touched(repo_root, target_files, since_ref, tests_passed=not p_fail and acc_ok)
    if t_label:
        entries.insert(0, (t_label, t_ok, t_sec))
    p_fail = p_fail or not t_ok
    all_passed = not r_fail and not p_fail
    return all_passed, r_fail, p_fail, format_gate_sections(entries, all_passed)


def build_gate_feedback(
    gate_out: str, search_tel: SearchTelemetry, *, enable_error_search: bool, repo_root: Path | None = None,
) -> str:
    """Format isolated root-cause failure digest (or bounded tail) with optional SearXNG hints."""
    digest = format_failure_digest(gate_out, repo_root=repo_root, max_chars=2000)
    body = digest if digest.startswith("=== ROOT CAUSE") else gate_out[-2000:]
    hints = lookup_error_hints(gate_out, search_tel) if enable_error_search else ""
    return body + (f"\nSEARCH HINTS:\n{hints}" if hints else "")


def evaluate_gates_and_preview(
    order_id: str, metrics: RunMetrics, guard: NoProgressGuard, *,
    repo_root: Path, board_root: Path, gate_fn: GateFn, enable_error_search: bool,
    acceptance_tests: list[str] | None = None, is_final_slice: bool = True,
    since_ref: str | None = None, target_files: list[str] | None = None,
) -> str:
    """Run deterministic gates + Playwright preview; return 'pass', 'retry', or 'abort'."""
    passed, r_fail, p_fail, gate_out = (
        default_gates(repo_root, acceptance_tests, target_files=target_files, since_ref=since_ref)
        if gate_fn is default_gates else gate_fn(repo_root)
    )
    metrics.ruff_fails += int(r_fail)
    metrics.pytest_fails += int(p_fail)
    metrics.gate_out, metrics.git_diff = gate_out, get_work_diff(repo_root)
    metrics.slice_diff = get_slice_diff(repo_root, since_ref, target_files) if since_ref else metrics.git_diff
    if not passed:
        if guard.record_diff(metrics.git_diff):
            append_turn_log(board_root, order_id, "system", "abort", "No progress", slice_label=metrics.active_slice)
            return "abort"
        append_turn_log(board_root, order_id, "system", "gate_fail", gate_out[-600:], slice_label=metrics.active_slice)
        metrics.feedback = build_gate_feedback(gate_out, metrics.search_tel, enable_error_search=enable_error_search, repo_root=repo_root)
        return "retry"
    if is_final_slice and (preview_err := run_preview_gate(repo_root, order_id, board_root, slice_label=metrics.active_slice)):
        metrics.feedback = preview_err
        if guard.record_preview_error(preview_err):
            append_turn_log(board_root, order_id, "system", "abort", "No progress: repeated preview_gate failure", slice_label=metrics.active_slice)
            return "abort"
        return "retry"
    guard.reset_preview_error()
    return "pass"


def maybe_auto_recover(
    order: WorkOrder, board_root: Path, repo_root: Path, feedback: str, *, slice_label: str | None = None
) -> tuple[WorkOrder, bool]:
    """Trigger one automatic recovery slice on failed sliced Work Orders."""
    if not order.slices or order.recovery_attempts >= 1:
        return order, False
    try:
        auto_q = load_auto_checkpoint(board_root)
        res = apply_recovery_to_order(
            board_root, order.id, repo_root, feedback or "Slice failed review/gates",
            from_stage=order.status, auto_queue=auto_q,
        )
        stage = res.get("stage") if isinstance(res, dict) else None
        target: OrderStatus = "queue" if (stage == "queue" or (auto_q and stage is None)) else "draft"
        return order.pause_active_timer().model_copy(update={"status": target}), True
    except (OSError, ValueError, RuntimeError) as exc:
        append_turn_log(board_root, order.id, "system", "recovery", f"Auto-recovery skipped: {exc}", slice_label=slice_label)
        return order, False
