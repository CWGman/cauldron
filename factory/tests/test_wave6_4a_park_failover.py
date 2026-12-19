"""Unit tests for Wave 6.4a Safe Park-in-Drafts and Per-Worker Failover Chain."""

from __future__ import annotations

import io
import json
import subprocess
import urllib.error
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from factory.board import move_order, stage_dir
from factory.failover import (
    build_failover_chain,
    load_failover_config,
    save_worker_failover,
)
from factory.lead_dev import plan_spec, save_drafts
from factory.pause_ctrl import track_sandbox_container
from factory.reviewer import review_work_order
from factory.runner import run_work_order
from factory.runner_coder import default_coder
from factory.schemas import WorkOrder, WorkOrderSlice
from factory.ui_routes import dispatch_get, dispatch_post


def _init_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    for cmd in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.email", "t@example.com"],
        ["git", "config", "user.name", "Test"],
        ["git", "add", "."],
        ["git", "commit", "-m", "init"],
    ):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)
    return repo


def _mock_resp(content: str) -> MagicMock:
    resp = MagicMock()
    resp.read.return_value = json.dumps({"choices": [{"message": {"content": content}}]}).encode("utf-8")
    resp.__enter__.return_value = resp
    return resp


def test_post_park_order_preserves_complete_slices_branch_and_kills_container(tmp_path: Path) -> None:
    repo, board = _init_repo(tmp_path / "repo"), tmp_path / "board"
    wo = WorkOrder(
        id="WO-PARK-1", title="Multi Slice", goal="Ship safely", status="in_progress",
        slices=[
            WorkOrderSlice(id="S1", title="Done", goal="Done", status="complete", tokens=500),
            WorkOrderSlice(id="S2", title="Active", goal="Active", status="in_progress", tokens=200),
            WorkOrderSlice(id="S3", title="Broken", goal="Broken", status="failed", tokens=100),
            WorkOrderSlice(id="S4", title="Queued", goal="Queued", status="pending", tokens=0),
        ],
    )
    in_prog = stage_dir(board, "in_progress")
    in_prog.mkdir(parents=True, exist_ok=True)
    (in_prog / f"{wo.id}.json").write_text(wo.model_dump_json(indent=2), encoding="utf-8")
    subprocess.run(["git", "checkout", "-b", f"wo/{wo.id}"], cwd=repo, check=True, capture_output=True)

    killed: list[str] = []
    with (
        patch("factory.pause_ctrl.kill_sandbox_container", side_effect=killed.append),
        track_sandbox_container("cauldron-run-parktest"),
    ):
        payload, status = dispatch_post("/api/park-order", {"order_id": wo.id}, repo, board)

    assert status == 200 and payload["to_stage"] == "draft" and payload["killed_containers"] == 1
    assert killed == ["cauldron-run-parktest"]
    branch = subprocess.run(["git", "branch", "--show-current"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
    assert branch == f"wo/{wo.id}"
    draft = WorkOrder.model_validate_json((stage_dir(board, "draft") / f"{wo.id}.json").read_text(encoding="utf-8"))
    assert [s.status for s in draft.slices] == ["complete", "pending", "pending", "pending"]
    assert draft.slices[0].tokens == 500


def test_post_failover_caps_dedupes_and_exposes_in_state(tmp_path: Path) -> None:
    repo, board = _init_repo(tmp_path / "repo"), tmp_path / "board"
    body = {
        "worker": "reviewer",
        "fallbacks": ["cloud-b", "cloud-b", "cloud-c", "cloud-d"],
        "local_fallback": "local-qwen-27b",
        "use_local_fallback": True,
    }
    res, code = dispatch_post("/api/failover", body, repo, board)
    assert code == 200
    assert res["config"] == {"fallbacks": ["cloud-b", "cloud-c"], "local_fallback": "local-qwen-27b", "use_local_fallback": True}
    assert build_failover_chain("reviewer", "cloud-a", board) == ["cloud-a", "cloud-b", "cloud-c", "local-qwen-27b"]
    assert build_failover_chain("reviewer", "cloud-b", board) == ["cloud-b", "cloud-c", "local-qwen-27b"]

    kind, state, st_code = dispatch_get("/api/state", "", repo, board)
    assert kind == "json" and st_code == 200
    assert state["failover"]["reviewer"] == res["config"]
    assert load_failover_config(board)["reviewer"] == res["config"]


def test_reviewer_max_tokens_8192_and_failover_walk(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("LITELLM_MASTER_KEY", "dummy-key")
    board = tmp_path / "board"
    save_worker_failover(board, "reviewer", {"fallbacks": ["cloud-fb1", "cloud-fb2"], "local_fallback": "local-net", "use_local_fallback": True})
    seen: list[dict[str, Any]] = []
    ok_json = json.dumps({"verdict": "APPROVE", "score": 94, "summary": "Solid.", "issues": [], "lesson_learned": []})

    def fake_open(req: Any, timeout: int = 0) -> MagicMock:
        del timeout
        payload = json.loads((req.data or b"{}").decode("utf-8"))
        seen.append(payload)
        if payload["model"] == "cloud-primary":
            return _mock_resp("")
        if payload["model"] == "cloud-fb1":
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, io.BytesIO(b"rate limit"))
        return _mock_resp(ok_json)

    wo = WorkOrder(id="WO-REV-FO", title="Rev Failover", goal="Walk chain")
    with patch("factory.reviewer.urllib.request.urlopen", side_effect=fake_open):
        res = review_work_order(wo, "+x = 1", "ok", model="cloud-primary", board_root=board, record_lessons=False)

    assert res.verdict == "APPROVE"
    assert [p["model"] for p in seen] == ["cloud-primary", "cloud-fb1", "cloud-fb2"]
    assert all(p["max_tokens"] == 8192 for p in seen)
    logs = [json.loads(ln) for ln in (board / "meta" / "WO-REV-FO_log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(e["action"] == "failover" and "Reviewer: cloud-primary -> cloud-fb1 (empty content)" in e["summary"] for e in logs)
    assert any(e["action"] == "failover" and "Reviewer: cloud-fb1 -> cloud-fb2 (HTTP 429)" in e["summary"] for e in logs)


def test_lead_dev_and_coder_failover_and_exhausted_parks_cleanly(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("LITELLM_MASTER_KEY", "dummy-key")
    repo, board = _init_repo(tmp_path / "repo"), tmp_path / "board"
    save_worker_failover(board, "lead_dev", {"fallbacks": ["ld-fb1"], "local_fallback": "ld-local", "use_local_fallback": True})
    save_worker_failover(board, "coder", {"fallbacks": ["coder-fb1"], "local_fallback": None, "use_local_fallback": False})

    ld_models: list[str] = []
    good_plan = json.dumps({"status": "ready", "clarifying_questions": [], "work_orders": [{"id": "WO-1", "title": "S1", "goal": "Go", "target_files": ["app.py"]}]})

    def fake_ld_open(req: Any, timeout: int = 0) -> MagicMock:
        del timeout
        m = json.loads((req.data or b"{}").decode("utf-8"))["model"]
        ld_models.append(m)
        if m == "ld-primary":
            raise urllib.error.HTTPError(req.full_url, 503, "Unavailable", {}, io.BytesIO(b"down"))
        return _mock_resp(good_plan)

    with patch("factory.lead_dev.urllib.request.urlopen", side_effect=fake_ld_open):
        plan = plan_spec("Build app", repo, model="ld-primary", board_root=board, order_id="WO-LD-FO")
    assert plan.status == "ready" and ld_models == ["ld-primary", "ld-fb1"]
    ld_logs = [json.loads(ln) for ln in (board / "meta" / "WO-LD-FO_log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any("Lead Dev: ld-primary -> ld-fb1 (HTTP 503)" in e["summary"] for e in ld_logs)

    coder_models: list[str] = []

    def fake_coder_cmd(cmd: list[str], _cwd: Path, timeout_s: int = 300) -> tuple[int, str]:
        del timeout_s
        m = cmd[cmd.index("--model") + 1]
        coder_models.append(m)
        return (1, "Error: HTTP 429 rate limit exceeded") if "coder-p" in m else (0, "done")

    with (
        patch("factory.runner_coder.sandbox_available", return_value=False),
        patch("factory.runner_coder.run_cmd", side_effect=fake_coder_cmd),
    ):
        rc, out = default_coder("Fix app", repo, model="coder-p", board_root=board, order_id="WO-CD-FO")
    assert rc == 0 and out == "done" and coder_models == ["litellm/coder-p#low", "litellm/coder-fb1#low"]

    # When ALL reviewer models fail, run_work_order cleanly parks the order in draft preserving completed slices
    save_worker_failover(board, "reviewer", {"fallbacks": ["rev-fb1"], "local_fallback": None, "use_local_fallback": False})
    wo = WorkOrder(
        id="WO-EXH-1", title="Exhaust", goal="Park on exhaustion",
        slices=[
            WorkOrderSlice(id="S1", title="Done", goal="Done", status="complete", tokens=250),
            WorkOrderSlice(id="S2", title="Next", goal="Next", target_files=["app.py"], status="pending"),
        ],
    )
    save_drafts([wo], board / "drafts")
    queued = move_order(board, wo.id, "draft", "queue")

    def always_429(req: Any, timeout: int = 0) -> MagicMock:
        del timeout
        raise urllib.error.HTTPError(req.full_url, 429, "Rate limited", {}, io.BytesIO(b"429"))

    with (
        patch("factory.reviewer.urllib.request.urlopen", side_effect=always_429),
        patch("factory.runner_gates.run_preview_gate", return_value=None),
    ):
        run_work_order(
            queued, repo, board, dataset_path=tmp_path / "ds.jsonl", wake_body_box=False,
            coder_fn=lambda _p, _r: (0, "ok"), gate_fn=lambda _r: (True, False, False, "ok"),
        )

    draft_path = stage_dir(board, "draft") / f"{wo.id}.json"
    assert draft_path.is_file() and not (stage_dir(board, "failed") / f"{wo.id}.json").exists()
    parked = WorkOrder.model_validate_json(draft_path.read_text(encoding="utf-8"))
    assert [s.status for s in parked.slices] == ["complete", "pending"]
