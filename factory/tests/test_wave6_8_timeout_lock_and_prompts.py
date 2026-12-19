"""Wave 6.8 unit tests: timeout classification, same-host local dedup, parked-WO lock, prompt rules."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from factory import blueprint_spec, coder_prompt, lead_dev, lead_dev_prompts, reviewer
from factory.board import delete_order, list_orders, move_order, stage_dir
from factory.coder_timeout import TIMEOUT_DIAGNOSIS_HEADER, TIMEOUT_RC
from factory.failover import (
    FailoverExhaustedError,
    classify_coder_provider_error,
    save_worker_failover,
)
from factory.providers import save_providers
from factory.queue_lock import find_project_blocker
from factory.runner import process_next_queued, run_work_order
from factory.runner_coder import default_coder
from factory.runner_jit import resolve_pending_slice
from factory.schemas import ReviewResult, WorkOrder, WorkOrderSlice
from factory.ui_state import build_state_payload


def _init_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    for cmd in (
        ["git", "init", "-b", "main"], ["git", "config", "user.email", "t@local.test"],
        ["git", "config", "user.name", "Test"], ["git", "add", "."], ["git", "commit", "-m", "init"],
    ):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)
    return repo


def test_timeout_rc_classified_strictly_as_timeout_and_skips_coder_failover(tmp_path: Path) -> None:
    noisy = "Command timed out after 900s (killed container c1)\nconnection error\nHTTP 429 rate limit\nDIAG: split slice"
    assert classify_coder_provider_error(TIMEOUT_RC, noisy) == "timeout"
    assert classify_coder_provider_error(1, noisy) == "timeout"
    assert classify_coder_provider_error(TIMEOUT_RC, "Early abort: idle stall\nHTTP 503 service unavailable") == "timeout"

    repo, board = _init_repo(tmp_path / "repo"), tmp_path / "board"
    save_worker_failover(board, "coder", {"fallbacks": ["cloud-fb1", "cloud-fb2"], "local_fallback": "local-net", "use_local_fallback": True})
    called: list[str] = []

    def fake_cmd(cmd: list[str], _cwd: Path, timeout_s: int = 300) -> tuple[int, str]:
        del timeout_s
        called.append(cmd[cmd.index("--model") + 1])
        return TIMEOUT_RC, noisy

    with patch("factory.runner_coder.sandbox_available", return_value=False), patch("factory.runner_coder.run_cmd", side_effect=fake_cmd):
        rc, out = default_coder("Build module", repo, model="local-qwen36-moe-abliterated", board_root=board, order_id="WO-TO-NOFO")

    assert rc == TIMEOUT_RC and "DIAG: split slice" in out and called == ["litellm/local-qwen36-moe-abliterated#low"]
    log_path = board / "meta" / "WO-TO-NOFO_log.jsonl"
    assert not log_path.exists() or "failover" not in log_path.read_text(encoding="utf-8")

    # End-to-end runner preserves timeout diagnosis on retry without failover loop
    wo = WorkOrder(id="WO-TO-RETRY", title="Timeout Retry", goal="Retry cleanly", target_files=["app.py"])
    lead_dev.save_drafts([wo], board / "drafts")
    queued = move_order(board, wo.id, "draft", "queue")
    prompts: list[str] = []

    def fake_retry(cmd: list[str], cwd: Path, timeout_s: int = 300) -> tuple[int, str]:
        del timeout_s
        prompts.append(cmd[-1])
        if len(prompts) == 1:
            return TIMEOUT_RC, noisy
        (cwd / "app.py").write_text("x = 2\n", encoding="utf-8")
        return 0, "done"

    gates = iter([(False, False, True, "pytest failed"), (True, False, False, "ok")])
    with patch("factory.runner_coder.sandbox_available", return_value=False), patch("factory.runner_coder.run_cmd", side_effect=fake_retry):
        tel = run_work_order(
            queued, repo, board, dataset_path=tmp_path / "ds.jsonl", wake_body_box=False,
            gate_fn=lambda _r: next(gates), review_fn=lambda *_: ReviewResult(verdict="APPROVE", score=95, summary="Fixed"),
        )
    assert tel.turns == 2 and TIMEOUT_DIAGNOSIS_HEADER in prompts[1] and "DIAG: split slice" in prompts[1]


def test_coder_failover_deduplicates_same_host_local_fallbacks(tmp_path: Path) -> None:
    repo, board = _init_repo(tmp_path / "repo"), tmp_path / "board"
    save_providers(board, {
        "local": {"base_url": "http://127.0.0.1:4000/v1", "api_key": "local-k"},
        "cloud": [{"id": "groq", "name": "Groq", "base_url": "https://api.groq.com/openai/v1", "api_key": "gk", "default_model": "openai/gpt-oss-120b", "enabled": True}],
    })
    save_worker_failover(board, "coder", {"fallbacks": ["local-qwen4-35b-a3b", "openai/gpt-oss-120b"], "local_fallback": None, "use_local_fallback": False})
    tried: list[str] = []

    def fake_cmd(cmd: list[str], _cwd: Path, timeout_s: int = 300) -> tuple[int, str]:
        del timeout_s
        arg = cmd[cmd.index("--model") + 1]
        tried.append(arg)
        return (1, "APIConnectionError: connection refused") if arg.startswith("litellm/") else (0, "ok")

    with patch("factory.runner_coder.sandbox_available", return_value=False), patch("factory.runner_coder.run_cmd", side_effect=fake_cmd):
        rc, out = default_coder("Fix", repo, model="local-qwen36-moe-abliterated", board_root=board, order_id="WO-DEDUP-1")

    assert rc == 0 and out == "ok" and tried == ["litellm/local-qwen36-moe-abliterated#low", "groq/openai/gpt-oss-120b#low"]
    logs = [json.loads(ln) for ln in (board / "meta" / "WO-DEDUP-1_log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any("local-qwen36-moe-abliterated -> openai/gpt-oss-120b" in e["summary"] for e in logs)

    # All-local same-host chain exhausts without calling redundant local alias
    save_worker_failover(board, "coder", {"fallbacks": ["local-qwen4-35b-a3b"], "local_fallback": None, "use_local_fallback": False})
    local_tried: list[str] = []
    with (
        patch.dict("os.environ", {"CAULDRON_STANDBY_MAX_RETRIES": "0"}),
        patch("factory.runner_coder.sandbox_available", return_value=False),
        patch("factory.runner_coder.run_cmd", side_effect=lambda cmd, _c, timeout_s=300: (local_tried.append(cmd[cmd.index("--model") + 1]), (1, "connection refused"))[1]),
        pytest.raises(FailoverExhaustedError) as exc_info,
    ):
        default_coder("Fix", repo, model="local-qwen36-moe-abliterated", board_root=board, order_id="WO-DEDUP-2")
    assert local_tried == ["litellm/local-qwen36-moe-abliterated#low"] and exc_info.value.models_tried == ["local-qwen36-moe-abliterated"]


def test_queued_same_project_wo_stays_blocked_when_active_wo_parks_on_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj_root, board = tmp_path / "projects", tmp_path / "board"
    repo_a = _init_repo(proj_root / "proj-a")
    _init_repo(proj_root / "proj-b")
    monkeypatch.setattr("factory.runner.ensure_project_dir", lambda slug: proj_root / slug)

    wo1 = WorkOrder(id="WO-A1", title="First", project="proj-a", goal="Edit A", slices=[WorkOrderSlice(id="S1", title="Core", goal="Edit", target_files=["app.py"])])
    wo2 = WorkOrder(id="WO-A2", title="Second JIT", project="proj-a", goal="Follow-up", raw_request="Follow-up", pending_slice=True, priority=10)
    wo_b = WorkOrder(id="WO-B1", title="Other Proj", project="proj-b", goal="Edit B", target_files=["app.py"])
    lead_dev.save_drafts([wo1, wo2, wo_b], board / "drafts")
    for oid in ("WO-A1", "WO-A2", "WO-B1"):
        move_order(board, oid, "draft", "queue")

    monkeypatch.setenv("CAULDRON_STANDBY_MAX_RETRIES", "0")
    with (
        patch("factory.runner_coder.sandbox_available", return_value=False),
        patch("factory.runner_coder.run_cmd", return_value=(1, "APIConnectionError: connection refused")),
    ):
        run_work_order(next(w for w in list_orders(board, "queue") if w.id == "WO-A1"), repo_a, board, dataset_path=tmp_path / "ds.jsonl", wake_body_box=False)

    parked = WorkOrder.model_validate_json((stage_dir(board, "draft") / "WO-A1.json").read_text(encoding="utf-8"))
    assert parked.parked_on_error is True and "exhausted" in parked.parked_reason.lower()
    blocker = find_project_blocker(board, "proj-a", exclude_id="WO-A2")
    assert blocker is not None and blocker["order_id"] == "WO-A1" and blocker["reason"] == "blocked_by_parked"

    state_q = {w["id"]: w for w in build_state_payload(repo_a, board)["orders"]["queue"]}
    assert state_q["WO-A2"]["blocked_by"]["reason"] == "blocked_by_parked" and state_q["WO-A2"]["waiting_on"] == "WO-A1"
    assert state_q["WO-B1"]["blocked_by"] is None and state_q["WO-B1"]["waiting_on"] is None

    ok_kw: dict[str, Any] = {
        "dataset_path": tmp_path / "ds.jsonl", "wake_body_box": False,
        "coder_fn": lambda _p, r: ((r / "app.py").write_text("x = 9\n", encoding="utf-8") and (0, "ok")),
        "gate_fn": lambda _r: (True, False, False, "ok"),
        "review_fn": lambda *_: ReviewResult(verdict="APPROVE", score=95, summary="ok"),
    }
    assert process_next_queued(repo_a, board, **ok_kw).order_id == "WO-B1"  # type: ignore[union-attr]
    assert process_next_queued(repo_a, board, **ok_kw) is None
    assert [w.id for w in list_orders(board, "queue")] == ["WO-A2"]
    with pytest.raises(RuntimeError, match="WO-A1"):
        resolve_pending_slice(list_orders(board, "queue")[0], repo_a, board)

    # Resuming WO-A1 prioritizes it ahead of WO-A2, merges it, then WO-A2 unblocks
    move_order(board, "WO-A1", "draft", "queue")
    assert process_next_queued(repo_a, board, **ok_kw).order_id == "WO-A1"  # type: ignore[union-attr]
    assert find_project_blocker(board, "proj-a") is None

    # Deleting a parked-on-error WO also releases the lane immediately
    lead_dev.save_drafts([WorkOrder(id="WO-A3", title="Parked", project="proj-a", goal="G", parked_on_error=True, parked_reason="err")], board / "drafts")
    assert (b := find_project_blocker(board, "proj-a", exclude_id="WO-A2")) is not None and b["order_id"] == "WO-A3"
    delete_order(board, "WO-A3")
    assert find_project_blocker(board, "proj-a", exclude_id="WO-A2") is None


def test_lead_dev_integration_fan_in_rule_and_role_prompt_contracts(tmp_path: Path) -> None:
    prompt = lead_dev.build_lead_dev_prompt("Wire modules", "=== REPO FILE TREE ===\napp.py")
    assert "1-2 newly created modules" in lead_dev_prompts.SYSTEM_PROMPT
    assert "Integration fan-in cap" in prompt and "at most 1-2 newly created modules per slice" in prompt
    assert "sequential slices" in prompt and "900s timeout" in prompt

    bp_tail = blueprint_spec.build_blueprint_tail({"phase": 1, "slots": {}, "locked": [], "libraries": [], "upcoming_phases": []})
    assert "Strict What vs. How" in bp_tail and "BLUEPRINT_PATCH" in bp_tail
    c_prompt = coder_prompt.build_coder_prompt(WorkOrder(id="WO-1", title="T", goal="G", target_files=["a.py"]), repo_root=tmp_path)
    assert c_prompt.startswith("## Sandbox Environment (Pre-Verified)\n")
    assert '"verdict": "APPROVE" | "REJECT"' in reviewer.SYSTEM_PROMPT
