"""Coder subprocess runner, prompt builder, ANSI cleaner, and slice helpers."""

import subprocess
import uuid
from collections.abc import Callable
from pathlib import Path

from factory import coder_timeout as _ct
from factory import failover as _fo
from factory import git_ops
from factory import provider_routing as _pr
from factory import run_helpers as _rh
from factory.board import safe_order_id
from factory.coder_prompt import SANDBOX_ENV_BLOCK, build_coder_prompt
from factory.coder_stall import resolve_stall_abort_s
from factory.coder_stream import extract_container_name, stream_subprocess
from factory.failure_digest import build_timeout_retry_diagnosis
from factory.model_runtime import is_local_model
from factory.models import resolve_role_model, track_model_call
from factory.opencode_config import write_opencode_config
from factory.pause_ctrl import track_sandbox_container
from factory.power_sampler import PowerSampler
from factory.runner_telemetry import RunMetrics
from factory.sandbox import build_sandbox_cmd, sandbox_available
from factory.schemas import WorkOrder
from factory.stall_directive import build_first_stall_directive
from factory.telemetry import append_turn_log
from factory.worker_standby import is_transient_local_error, retry_coder_standby

FailoverExhaustedError, ensure_coder_ready, ensure_timer_paused = _fo.FailoverExhaustedError, _rh.ensure_coder_ready, _rh.ensure_timer_paused
format_slice_label, is_final_slice = _rh.format_slice_label, _rh.is_final_slice
load_gateway_env, pending_slices, save_order_in_place = _rh.load_gateway_env, _rh.pending_slices, _rh.save_order_in_place
RunnerFn = Callable[[str, Path], tuple[int, str]]
DEFAULT_CODER_TIMEOUT_S, MIN_CODER_TIMEOUT_S, MAX_CODER_TIMEOUT_S = _ct.DEFAULT_CODER_TIMEOUT_S, _ct.MIN_CODER_TIMEOUT_S, _ct.MAX_CODER_TIMEOUT_S
TIMEOUT_RC, TIMEOUT_DIAGNOSIS_HEADER, TIMEOUT_DIAGNOSIS_MAX_CHARS = _ct.TIMEOUT_RC, _ct.TIMEOUT_DIAGNOSIS_HEADER, _ct.TIMEOUT_DIAGNOSIS_MAX_CHARS
VALID_REASONING_EFFORTS, append_timeout_diagnosis = _ct.VALID_REASONING_EFFORTS, _ct.append_timeout_diagnosis
strip_ansi, resolve_coder_timeout_s = _ct.strip_ansi, _ct.resolve_coder_timeout_s
resolve_coder_reasoning_effort, extract_timeout_diagnosis = _ct.resolve_coder_reasoning_effort, _ct.extract_timeout_diagnosis

__all__ = [
    "DEFAULT_CODER_TIMEOUT_S", "MAX_CODER_TIMEOUT_S", "MIN_CODER_TIMEOUT_S", "SANDBOX_ENV_BLOCK", "TIMEOUT_DIAGNOSIS_HEADER",
    "TIMEOUT_DIAGNOSIS_MAX_CHARS", "TIMEOUT_RC", "VALID_REASONING_EFFORTS", "RunnerFn", "append_timeout_diagnosis",
    "build_coder_prompt", "default_coder", "ensure_coder_ready", "ensure_timer_paused", "extract_timeout_diagnosis",
    "is_final_slice", "kill_sandbox_container", "load_gateway_env", "make_coder_fn", "pending_slices", "prepare_slice_order",
    "prepare_work_branch", "resolve_coder_reasoning_effort", "resolve_coder_timeout_s", "run_cmd", "run_coder_turn", "save_order_in_place", "strip_ansi",
]


def kill_sandbox_container(container_name: str | None) -> None:
    """Best-effort `docker kill <name>` for a timed-out sandbox container."""
    if not container_name:
        return
    try:
        subprocess.run(["docker", "kill", container_name], check=False, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return


def run_cmd(
    cmd: list[str], cwd: Path, timeout_s: float = 300, *, stall_s: float | None = None,
    malformed_limit: int = _ct.MALFORMED_CALL_LIMIT, thrash_limit: int | None = None, stall_abort_s: float | None = None,
) -> tuple[int, str]:
    container, is_oc = extract_container_name(cmd), "opencode" in cmd
    eff_stall = _ct.resolve_coder_stall_s() if stall_s is None else stall_s
    eff_thrash = (_ct.THRASH_FAIL_LIMIT if is_oc else 0) if thrash_limit is None else thrash_limit
    eff_abort = (resolve_stall_abort_s() if is_oc else 0) if stall_abort_s is None else stall_abort_s
    try:
        with track_sandbox_container(container):
            return stream_subprocess(
                cmd, cwd, timeout_s=timeout_s, stall_s=eff_stall, malformed_limit=malformed_limit,
                thrash_limit=eff_thrash, stall_abort_s=eff_abort, container=container, kill_fn=kill_sandbox_container, popen_cls=subprocess.Popen,
            )
    except subprocess.TimeoutExpired as exc:
        kill_sandbox_container(container)
        return TIMEOUT_RC, _ct.format_timeout_output(exc, int(timeout_s), container)


def _run_coder_once(
    prompt: str, repo_root: Path, active_model: str, reasoning_effort: str | None, board_root: Path | None = None
) -> tuple[int, str]:
    inner = ["opencode", "run", "--auto"]
    if active_model:
        cli_model = _pr.resolve_opencode_model_arg(active_model, board_root)
        effort = resolve_coder_reasoning_effort(reasoning_effort)
        inner.extend(["--model", f"{cli_model}#{effort}" if (effort and "#" not in cli_model) else cli_model])
    inner.append(prompt)
    use_box = sandbox_available()
    cfg_path = write_opencode_config(board_root, active_model=active_model, reasoning_effort=reasoning_effort) if (use_box or board_root is not None) else None
    container_name = f"cauldron-run-{uuid.uuid4().hex[:8]}" if use_box else None
    cmd = build_sandbox_cmd(inner, repo_root, with_network=True, container_name=container_name, opencode_config=cfg_path) if use_box else inner
    with track_model_call(active_model):
        try:
            return run_cmd(cmd, repo_root, timeout_s=resolve_coder_timeout_s())
        except subprocess.TimeoutExpired as exc:
            kill_sandbox_container(container_name)
            return TIMEOUT_RC, _ct.format_timeout_output(exc, resolve_coder_timeout_s(), container_name)


def default_coder(
    prompt: str, repo_root: Path, *, model: str | None = None,
    board_root: Path | None = None, reasoning_effort: str | None = None,
    order_id: str | None = None, on_model_used: Callable[[str], None] | None = None,
) -> tuple[int, str]:
    """Invoke OpenCode in sandbox; fail over on provider errors and standby-retry busy local models."""
    active_model = model or resolve_role_model("coder", board_root, fallback="")
    chain = _fo.build_failover_chain("coder", active_model, board_root) or [active_model]
    failed_local_urls, tried, idx, standby_model, last_reason = set(), [], 0, None, "provider error"
    while idx is not None and idx < len(chain):
        cand = chain[idx]
        tried.append(cand)
        rc, out = _run_coder_once(prompt, repo_root, cand, reasoning_effort, board_root=board_root)
        clean = strip_ansi(out)
        reason = _fo.classify_coder_provider_error(rc, clean)
        if reason is None or reason == "timeout" or (len(chain) == 1 and board_root is None):
            if on_model_used is not None:
                on_model_used(cand)
            return rc, out
        last_reason = reason
        if is_transient_local_error(clean or reason, model=cand, board_root=board_root):
            standby_model = cand
        if (local_url := _pr.resolve_local_endpoint_key(cand, board_root)) is not None:
            failed_local_urls.add(local_url)
        idx, nxt = _pr.next_distinct_local_model(chain, idx + 1, failed_local_urls, board_root)
        if nxt is not None:
            _fo.log_failover_hop(board_root, order_id, "Coder", cand, nxt, reason)
    if standby_model is not None:
        ok, res, sb_err = retry_coder_standby(
            standby_model, lambda m: _run_coder_once(prompt, repo_root, m, reasoning_effort, board_root=board_root),
            lambda r, o: _fo.classify_coder_provider_error(r, strip_ansi(o)), board_root=board_root, order_id=order_id,
        )
        if ok and res is not None:
            if on_model_used is not None:
                on_model_used(standby_model)
            return res
        raise FailoverExhaustedError("Coder", tried, sb_err or RuntimeError(last_reason))
    raise FailoverExhaustedError("Coder", tried, RuntimeError(last_reason))


def make_coder_fn(model: str | None, *, board_root: Path | None = None, order_id: str | None = None) -> RunnerFn:
    """Return a default_coder callable bound to a specific LiteLLM model alias and board failover."""
    def _wrapped(prompt: str, repo_root: Path) -> tuple[int, str]:
        _wrapped.last_model = model or ""  # type: ignore[attr-defined]
        return default_coder(prompt, repo_root, model=model, board_root=board_root, order_id=order_id, on_model_used=lambda m: setattr(_wrapped, "last_model", m))
    _wrapped.last_model = model or ""  # type: ignore[attr-defined]
    return _wrapped


def prepare_slice_order(order: WorkOrder, board_root: Path, slice_idx: int | None, slice_pos: int, total_slices: int) -> WorkOrder:
    """Mark a slice in_progress, log its start, and return the slice-scoped WorkOrder."""
    if slice_idx is None:
        return order
    sl = order.slices[slice_idx]
    sl.status = "in_progress"
    save_order_in_place(board_root, order)
    append_turn_log(board_root, order.id, "system", "slice", f"Starting slice {slice_pos + 1}/{total_slices}: {sl.title}", slice_label=format_slice_label(order, slice_idx))
    return order.model_copy(update={"title": f"{order.title} [{slice_pos + 1}/{total_slices}: {sl.title}]", "goal": sl.goal, "target_files": sl.target_files, "acceptance_tests": sl.acceptance_tests})


def prepare_work_branch(repo_root: Path, board_root: Path, order_id: str) -> None:
    """Auto-stash any dirty tree on non-WO branches and checkout the order's work branch."""
    work_branch = f"{git_ops.WORK_BRANCH_PREFIX}{safe_order_id(order_id)}"
    if git_ops.current_branch(repo_root) != work_branch and git_ops.stash_dirty_tree(repo_root, order_id):
        append_turn_log(board_root, order_id, "system", "git", f"Auto-stashed dirty working tree (cauldron-auto-stash: {order_id})")
    git_ops.create_work_branch(repo_root, order_id)


def _turn_stall_diagnosis(rc: int, out: str, active_order: WorkOrder, repo_root: Path, since_ref: str | None) -> str:
    if rc == TIMEOUT_RC:
        return build_timeout_retry_diagnosis(out, repo_root, target_files=active_order.target_files, acceptance_tests=active_order.acceptance_tests, since_ref=since_ref)
    return build_first_stall_directive(repo_root, active_order.target_files, active_order.acceptance_tests, timed_out=False, since_ref=since_ref)


def run_coder_turn(
    order: WorkOrder, active_order: WorkOrder, metrics: RunMetrics, *, repo_root: Path, board_root: Path,
    slice_idx: int | None, coder_fn: RunnerFn, coder_model: str = "", since_ref: str | None = None,
) -> str:
    """Run one Coder turn, update token/turn counters, log output, and return stall/timeout feedback."""
    metrics.turns += 1
    coder_prompt = build_coder_prompt(active_order, metrics.feedback, repo_root)
    planned_m = coder_model or resolve_role_model("coder", board_root, fallback="")
    with PowerSampler(enabled=(not planned_m or is_local_model(planned_m))) as sampler:
        rc, raw_out = coder_fn(coder_prompt, repo_root)
    turn_dur, out = sampler.duration_s, strip_ansi(raw_out)
    metrics.coder_prompt_chars, metrics.coder_out_chars = metrics.coder_prompt_chars + len(coder_prompt), metrics.coder_out_chars + len(out)
    prompt_tok, comp_tok = max(1, len(coder_prompt) // 4), max(1, len(out) // 4) if out else 0
    turn_tokens = max(1, (len(coder_prompt) + len(out)) // 4)
    if slice_idx is not None:
        order.slices[slice_idx].tokens += turn_tokens
        save_order_in_place(board_root, order)
    used_model = str(getattr(coder_fn, "last_model", "") or planned_m).strip()
    metrics.last_coder_model = used_model or metrics.last_coder_model
    is_loc = not used_model or is_local_model(used_model)
    if is_loc and sampler.watts_measured and sampler.avg_watts is not None:
        metrics.power_samples.append((sampler.avg_watts, max(turn_dur, 0.01)))
    turn_metrics: dict[str, int | float | str | bool] = {"turns": metrics.turns, "prompt_tokens": prompt_tok, "completion_tokens": comp_tok, "duration_s": turn_dur}
    sampler.record_into(turn_metrics, is_local=is_loc)
    append_turn_log(board_root, order.id, "coder", "run", _ct.format_timeout_log_summary(out) if rc == TIMEOUT_RC else out, turn_metrics, slice_label=metrics.active_slice or format_slice_label(order, slice_idx), tokens=turn_tokens, model=used_model)
    if diagnosis := _turn_stall_diagnosis(rc, out, active_order, repo_root, since_ref):
        metrics.feedback = append_timeout_diagnosis(metrics.feedback, diagnosis)
    return diagnosis
