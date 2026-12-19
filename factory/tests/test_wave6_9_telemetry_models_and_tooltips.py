"""Wave 6.9 unit tests: Lead Dev meta/leaderboard, model filters, and free-tier/GPU cost tooltips."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from factory import (
    archives_analytics,
    archives_api,
    model_discovery,
    runner,
    scroll_stamp,
)
from factory.board import move_order
from factory.cost_attach import attach_order_costs
from factory.cost_estimator import (
    DEFAULT_KWH_RATE,
    build_cost_payload,
    estimate_turn_cost,
    format_cost_tooltip,
    format_slice_cost_tooltip,
    sum_costs,
)
from factory.lead_dev import LeadDevPlan
from factory.model_filters import (
    filter_provider_models,
    is_chat_model,
    is_google_free_tier_model,
)
from factory.providers import get_providers_public, load_providers, save_providers
from factory.runner_jit import resolve_pending_slice
from factory.schemas import ReviewResult, WorkOrder, WorkOrderSlice
from factory.telemetry import append_turn_log


def _init_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    for cmd in (["git", "init", "-b", "main"], ["git", "config", "user.email", "t@local"], ["git", "config", "user.name", "T"], ["git", "add", "."], ["git", "commit", "-m", "init"]):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)
    return repo


def test_lead_dev_model_persists_across_stamp_jit_and_runner_writes(tmp_path: Path) -> None:
    repo, board = _init_repo(tmp_path / "repo"), tmp_path / "board"
    fake_plan = LeadDevPlan(
        status="ready", served_model="models/gemini-2.5-flash", tokens_used=1420,
        prompt_tokens=1000, completion_tokens=420,
        work_orders=[
            WorkOrder(id="S1", title="Core", goal="Edit app", target_files=["app.py"]),
            WorkOrder(id="S2", title="Polish", goal="Verify app", target_files=["app.py"]),
        ],
    )
    with patch("factory.lead_dev.plan_spec", return_value=fake_plan):
        stamped = scroll_stamp.stamp_to_cauldron("Stamped App", "Build app", board_root=board, repo_root=repo, use_lead_dev=True)

    oid = stamped["order_id"]
    meta_file = board / "meta" / f"{oid}.json"
    initial = json.loads(meta_file.read_text(encoding="utf-8"))
    assert initial["lead_dev"]["model"] == "models/gemini-2.5-flash"
    assert initial["lead_dev"]["tokens"] == 1420
    assert initial["lead_dev"]["slices"] == 2

    queued = move_order(board, oid, "draft", "queue")

    def fake_coder(_prompt: str, root: Path) -> tuple[int, str]:
        (root / "app.py").write_text("x = 2\n", encoding="utf-8")
        return 0, "updated"

    runner.run_work_order(
        queued, repo, board, dataset_path=tmp_path / "ds.jsonl", wake_body_box=False,
        coder_fn=fake_coder, gate_fn=lambda _r: (True, False, False, "ok"),
        review_fn=lambda *_: ReviewResult(verdict="APPROVE", score=92, summary="Good", tokens_used=800),
    )
    final = json.loads(meta_file.read_text(encoding="utf-8"))
    assert final["lead_dev"]["model"] == "models/gemini-2.5-flash"
    assert final["lead_dev"]["tokens"] == 1420
    assert final["lead_dev"]["slices"] == 2

    # JIT slicing also persists lead_dev.model/tokens/slices
    jit_wo = WorkOrder(id="WO-W69-JIT", title="JIT", goal="Slice it", status="in_progress", pending_slice=True)
    (board / "in_progress").mkdir(parents=True, exist_ok=True)
    (board / "in_progress" / f"{jit_wo.id}.json").write_text(jit_wo.model_dump_json(indent=2), encoding="utf-8")
    with patch("factory.lead_dev.plan_spec", return_value=fake_plan):
        resolve_pending_slice(jit_wo, repo, board)
    jit_meta = json.loads((board / "meta" / f"{jit_wo.id}.json").read_text(encoding="utf-8"))
    assert jit_meta["lead_dev"]["model"] == "models/gemini-2.5-flash"
    assert jit_meta["lead_dev"]["slices"] == 2


def test_archives_backfills_historical_lead_dev_model_from_log(tmp_path: Path) -> None:
    board = tmp_path / "board"
    wo = WorkOrder(
        id="WO-HIST-1", title="Legacy Order", goal="Ship", status="saved",
        slices=[WorkOrderSlice(id="S1", title="One", goal="Do", target_files=["app.py"], status="complete")],
    )
    (board / "saved").mkdir(parents=True, exist_ok=True)
    (board / "saved" / f"{wo.id}.json").write_text(wo.model_dump_json(indent=2), encoding="utf-8")
    (board / "meta").mkdir(parents=True, exist_ok=True)
    (board / "meta" / f"{wo.id}.json").write_text(
        json.dumps({"order_id": wo.id, "model": "local-qwen4-35b-a3b", "lead_dev": {"model": "", "planned_files": 1}}),
        encoding="utf-8",
    )
    append_turn_log(board, wo.id, "lead_dev", "slice", "Sliced", tokens=900, model="gemini-3-flash")
    backfilled = archives_analytics.backfill_lead_dev_model(
        {"lead_dev": {"model": ""}}, board / "meta" / f"{wo.id}_log.jsonl",
    )
    assert backfilled["lead_dev"]["model"] == "gemini-3-flash"

    payload = archives_api.build_archives_payload(board)
    assert payload["items"][0]["lead_dev_model"] == "gemini-3-flash"
    ld_rows = payload["role_leaderboard"]["lead_dev"]
    assert len(ld_rows) == 1 and ld_rows[0]["model"] == "gemini-3-flash"


def test_non_chat_and_google_free_tier_model_filtering(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    raw_google = [
        "models/gemini-4-hydrogen", "models/gemini-3.8-flash", "models/gemini-3-flash",
        "models/gemini-2.5-flash", "models/gemini-2.5-pro", "models/gemma-4-31b-it",
        "models/imagen-3.0-generate-002", "models/nano-banana-v1", "models/lyria-realtime",
        "models/gemini-2.5-flash-tts", "models/whisper-transcribe", "models/gemini-2.0-flash-live",
        "models/gemini-native-audio", "models/text-embedding-004", "models/aqa",
        "models/gemini-robotics-er", "models/computer-use-preview", "models/deep-research-pro",
        "models/gpt-4o-omni", "models/antigravity-internal",
    ]
    assert is_chat_model("models/gemini-2.5-pro") and not is_chat_model("models/text-embedding-004")
    assert is_google_free_tier_model("models/gemini-3.8-flash") and not is_google_free_tier_model("models/gemini-2.5-pro")

    google_row = {"id": "gemini", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai", "free_tier_only": True}
    free_only = filter_provider_models(raw_google, google_row)
    assert free_only == [
        "models/gemini-4-hydrogen", "models/gemini-3.8-flash", "models/gemini-3-flash",
        "models/gemini-2.5-flash", "models/gemma-4-31b-it",
    ]
    all_chat = filter_provider_models(raw_google, {**google_row, "free_tier_only": False})
    assert "models/gemini-2.5-pro" in all_chat and len(all_chat) == 6

    # Persisting providers defaults Google free_tier_only=True and cleans labels without models/
    board = tmp_path / "board"
    save_providers(board, {"cloud": [{"id": "gemini", "name": "Google AI Studio", "base_url": google_row["base_url"], "api_key": "AIza1234", "enabled": True}]})
    assert load_providers(board)["cloud"][0]["free_tier_only"] is True
    assert get_providers_public(board)["cloud"][0]["free_tier_only"] is True

    monkeypatch.setattr(model_discovery, "fetch_endpoint_models", lambda *_a, **_k: raw_google)
    entries = model_discovery.discover_cloud_entries(board)
    assert [e["id"] for e in entries] == free_only
    assert entries[0]["label"] == "[Cloud] gemini-4-hydrogen"

    # Unchecking free_tier_only restores paid chat models like gemini-2.5-pro
    save_providers(board, {"cloud": [{**google_row, "name": "Google AI Studio", "api_key": "••••1234", "enabled": True, "free_tier_only": False}]})
    entries_all = model_discovery.discover_cloud_entries(board)
    assert "models/gemini-2.5-pro" in [e["id"] for e in entries_all]


def test_free_tier_cloud_costs_and_gpu_duration_watt_tooltips(tmp_path: Path) -> None:
    for model, provider in (
        ("models/gemini-2.5-flash", None), ("gemini-3.8-flash", None), ("openrouter/free", None),
        ("meta-llama/llama-3.3-70b-instruct:free", None), ("groq/llama-3.3-70b-versatile", None),
        ("openai/gpt-oss-120b", {"id": "groq", "base_url": "https://api.groq.com/openai/v1"}),
        ("gpt-4o", {"id": "github-models", "base_url": "https://models.inference.ai.azure.com"}),
    ):
        res = estimate_turn_cost(model, prompt_tokens=1000, completion_tokens=500, provider=provider)
        assert res["cloud_usd"] == 0.0 and res["free"] is True and res["known"] is True and "Cloud API: $0.00 Free" in res["tooltip"]

    unknown = estimate_turn_cost("acme-paid-unknown-9b", prompt_tokens=1000, completion_tokens=500)
    assert unknown["cloud_usd"] is None and unknown["free"] is False and "Cloud API: N/A" in unknown["tooltip"]

    assert format_cost_tooltip(0.0192, 0.0, free=True, duration_s=1620, watts=280) == (
        "Est. Cost: $0.0192 (Local Power: $0.0192 [27m @ ~280W] · Cloud API: $0.00 Free)"
    )
    sl_payload = build_cost_payload((280.0 / 1000.0) * (154.0 / 3600.0), 0.0, DEFAULT_KWH_RATE, free=True, local_duration_s=154.0, local_watts=280.0)
    assert format_slice_cost_tooltip(sl_payload, "4/6") == (
        "Slice 4/6 · Local Power: $0.0018 (154s @ ~280W; time-based incl. thinking/retries) · Cloud API: $0.00 Free"
    )

    agg = sum_costs([
        estimate_turn_cost("local-qwen4-35b-a3b", total_tokens=5000, duration_s=1620.0, watts=280.0),
        estimate_turn_cost("models/gemini-2.5-flash", prompt_tokens=900, completion_tokens=300),
    ])
    assert agg["known"] is True and agg["free"] is True and agg["total_usd"] > 0
    assert "[27m @ ~280W]" in agg["tooltip"] and "Cloud API: $0.00 Free" in agg["tooltip"]

    # End-to-end attach_order_costs resolves provider free-tier status from board_root
    board = tmp_path / "board"
    save_providers(board, {"cloud": [{"id": "groq", "name": "Groq", "base_url": "https://api.groq.com/openai/v1", "default_model": "openai/gpt-oss-120b", "api_key": "gsk_1234", "enabled": True}]})
    append_turn_log(board, "WO-COST-1", "coder", "run", "code", tokens=3000, model="local-qwen4-35b-a3b", metrics={"duration_s": 154.0, "slice": "1/1"})
    append_turn_log(board, "WO-COST-1", "reviewer", "review", "ok", tokens=800, model="openai/gpt-oss-120b", metrics={"duration_s": 2.0})
    order_data = {"id": "WO-COST-1", "duration_s": 154.0, "slices": [{"id": "S1", "tokens": 3000}]}
    attach_order_costs(board, order_data, {"model": "local-qwen4-35b-a3b", "duration_s": 154.0}, watts=280.0)
    assert order_data["cost"]["known"] is True and order_data["cost"]["free"] is True
    assert "Cloud API: $0.00 Free" in order_data["cost"]["tooltip"]
    assert order_data["slices"][0]["cost"]["local_duration_s"] == 154.0
