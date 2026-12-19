"""Wave 6.7 unit tests: multi-provider CRUD/masking, presets, and provider-aware worker routing."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Self
from unittest.mock import patch

import pytest

from factory import failover, lead_dev, models, providers, reviewer, scroll
from factory.schemas import WorkOrder


class _FakeResp:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes: return self._raw
    def __enter__(self) -> Self: return self
    def __exit__(self, *_a: object) -> None: return None


def test_multi_provider_crud_masking_and_presets(tmp_path: Path) -> None:
    board = tmp_path / "board"
    pub = providers.get_providers_public(board)
    presets = {p["id"]: p for p in pub["presets"]}
    assert presets["groq"]["base_url"] == "https://api.groq.com/openai/v1"
    assert presets["groq"]["default_model"] == "openai/gpt-oss-120b"
    assert presets["openrouter"]["base_url"] == "https://openrouter.ai/api/v1"
    assert presets["openrouter"]["default_model"] == "openrouter/free"
    assert presets["github-models"]["base_url"] == "https://models.inference.ai.azure.com"
    assert presets["github-models"]["default_model"] == "gpt-4o"
    assert presets["mistral"]["base_url"] == "https://api.mistral.ai/v1"
    assert presets["mistral"]["default_model"] == "codestral-latest"

    saved = providers.save_providers(
        board,
        {
            "cloud": [
                {
                    "id": "groq", "name": "Groq (Free)", "base_url": "https://api.groq.com/openai/v1",
                    "api_key": "gsk_alpha1111", "default_model": "openai/gpt-oss-120b", "enabled": True,
                },
                {
                    "id": "openrouter", "name": "OpenRouter (Free Router)", "base_url": "https://openrouter.ai/api/v1",
                    "api_key": "sk-or-beta2222", "default_model": "openrouter/free", "enabled": True,
                },
            ]
        },
    )
    assert len(saved["cloud"]) == 2
    assert saved["cloud"][0]["api_key"] == "••••1111" and saved["cloud"][1]["api_key"] == "••••2222"

    # Re-save with masked & blank keys preserves raw keys on disk
    providers.save_providers(
        board,
        {
            "cloud": [
                {
                    "id": "groq", "name": "Groq (Free)", "base_url": "https://api.groq.com/openai/v1",
                    "api_key": "••••1111", "default_model": "openai/gpt-oss-120b", "enabled": True,
                },
                {
                    "id": "openrouter", "name": "OpenRouter (Free Router)", "base_url": "https://openrouter.ai/api/v1",
                    "api_key": "", "default_model": "openrouter/free", "enabled": True,
                },
            ]
        },
    )
    raw = providers.load_providers(board)["cloud"]
    assert raw[0]["api_key"] == "gsk_alpha1111" and raw[1]["api_key"] == "sk-or-beta2222"


def test_provider_aware_routing_in_reviewer_lead_dev_scroll_and_failover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, board = tmp_path / "repo", tmp_path / "board"
    repo.mkdir()
    monkeypatch.delenv("LITELLM_MASTER_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    providers.save_providers(
        board,
        {
            "local": {"base_url": "http://127.0.0.1:4000/v1", "api_key": "local-gw-key"},
            "cloud": [
                {
                    "id": "groq", "name": "Groq (Free)", "base_url": "https://api.groq.com/openai/v1",
                    "api_key": "gsk_live_key", "default_model": "openai/gpt-oss-120b", "enabled": True,
                },
                {
                    "id": "openrouter", "name": "OpenRouter (Free Router)", "base_url": "https://openrouter.ai/api/v1",
                    "api_key": "sk-or-live-key", "default_model": "openrouter/free", "enabled": True,
                },
            ],
        },
    )
    failover.save_worker_failover(board, "reviewer", {"fallbacks": ["openrouter/free"], "use_local_fallback": True})
    assert failover.build_failover_chain("reviewer", "openai/gpt-oss-120b", board) == [
        "openai/gpt-oss-120b", "openrouter/free", "local-qwen4-35b-a3b",
    ]

    # Reviewer routes primary -> Groq, hops on 429 -> OpenRouter, and routes legacy alias -> local gateway
    seen_calls: list[tuple[str, str, str]] = []
    ok_review = json.dumps({"verdict": "APPROVE", "score": 95, "summary": "Good", "issues": [], "lesson_learned": []})

    def _fake_rev(req: urllib.request.Request, timeout: int = 0) -> _FakeResp:
        body = json.loads((req.data or b"{}").decode("utf-8"))
        seen_calls.append((req.full_url, req.get_header("Authorization") or "", body["model"]))
        if body["model"] == "openai/gpt-oss-120b":
            raise urllib.error.HTTPError(req.full_url, 429, "Rate limit", {}, io.BytesIO(b"429"))
        return _FakeResp({"model": body["model"], "choices": [{"message": {"content": ok_review}}]})

    wo = WorkOrder(id="WO-ROUTE-1", title="Route", goal="Check routing")
    with patch("factory.reviewer.urllib.request.urlopen", side_effect=_fake_rev):
        res = reviewer.review_work_order(wo, "+x=1", "ok", model="openai/gpt-oss-120b", board_root=board, record_lessons=False)
        res_legacy = reviewer.review_work_order(wo, "+x=1", "ok", model="cloud-reviewer", board_root=board, record_lessons=False)
    assert res.verdict == "APPROVE" and res_legacy.verdict == "APPROVE"
    assert seen_calls[0] == ("https://api.groq.com/openai/v1/chat/completions", "Bearer gsk_live_key", "openai/gpt-oss-120b")
    assert seen_calls[1] == ("https://openrouter.ai/api/v1/chat/completions", "Bearer sk-or-live-key", "openrouter/free")
    assert seen_calls[2] == ("http://127.0.0.1:4000/v1/chat/completions", "Bearer local-gw-key", "cloud-reviewer")

    # Lead Dev & Scroll resolve discovered cloud models to their owning provider
    with patch("factory.model_discovery.fetch_endpoint_models", side_effect=[["groq-extra-model"], []]):
        models.discover_cloud_entries(board)
    ld_seen: list[tuple[str, str]] = []
    good_plan = json.dumps({"status": "ready", "work_orders": [{"id": "WO-1", "title": "Init", "goal": "Go", "target_files": ["a.py"]}]})

    def _fake_ld(req: urllib.request.Request, timeout: int = 0) -> _FakeResp:
        ld_seen.append((req.full_url, req.get_header("Authorization") or ""))
        return _FakeResp({"choices": [{"message": {"content": good_plan}}]})

    with patch("factory.lead_dev.urllib.request.urlopen", side_effect=_fake_ld):
        lead_dev.plan_spec("Build a", repo, model="groq-extra-model", board_root=board, rag_lessons=[])
    assert ld_seen == [("https://api.groq.com/openai/v1/chat/completions", "Bearer gsk_live_key")]

    sc_seen: list[tuple[str, str]] = []

    def _fake_sc(req: urllib.request.Request, timeout: float = 0) -> _FakeResp:
        sc_seen.append((req.full_url, req.get_header("Authorization") or ""))
        return _FakeResp({"choices": [{"message": {"content": "Hi"}}]})

    with patch("factory.scroll.urllib.request.urlopen", side_effect=_fake_sc):
        scroll.call_llm([{"role": "user", "content": "hi"}], model="openrouter/free", board_root=board)
    assert sc_seen == [("https://openrouter.ai/api/v1/chat/completions", "Bearer sk-or-live-key")]
