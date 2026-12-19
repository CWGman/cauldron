"""Wave 6.5 unit tests: dynamic node_name, masked providers, model discovery, response.model."""

from __future__ import annotations

import json
import socket
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, Self
from unittest.mock import patch

import pytest

from factory import lead_dev, models, providers, reviewer, scroll, ui_state, wol
from factory.archives_api import build_archives_payload, build_trajectories_jsonl
from factory.runner_review import run_review_step
from factory.runner_telemetry import RunMetrics, build_and_save_telemetry
from factory.schemas import WorkOrder
from factory.ui import make_handler
from scripts.hygiene_audit import check_legacy_ui_terms, check_portability


class _FakeResp:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes: return self._raw
    def __enter__(self) -> Self: return self
    def __exit__(self, *_a: object) -> None: return None


def test_dynamic_node_name_resolution_and_aliases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("CAULDRON_NODE_NAME", "INFERENCE_HEALTH_URL", "BODY_BOX_HEALTH_URL", "WOL_MAC", "BODY_BOX_MAC"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(socket, "gethostname", lambda: "my-workstation")

    assert wol.resolve_node_name() == "my-workstation"
    monkeypatch.setenv("INFERENCE_HEALTH_URL", "http://127.0.0.1:8080/health")
    assert wol.resolve_node_name() == "my-workstation"
    monkeypatch.setenv("INFERENCE_HEALTH_URL", "http://gpu-rig.lan:8080/health")
    assert wol.resolve_node_name() == "gpu-rig.lan"
    monkeypatch.setenv("CAULDRON_NODE_NAME", "forge-alpha")
    assert wol.resolve_node_name() == "forge-alpha"

    monkeypatch.delenv("CAULDRON_NODE_NAME")
    monkeypatch.delenv("INFERENCE_HEALTH_URL")
    monkeypatch.setenv("BODY_BOX_HEALTH_URL", "http://legacy-gpu.lan:8080/health")
    assert wol.resolve_node_name() == "legacy-gpu.lan"

    repo, board = tmp_path / "repo", tmp_path / "board"
    repo.mkdir()
    with patch("factory.ui_state.is_llama_healthy", return_value=True):
        st = ui_state.build_state_payload(repo, board)
    assert st["node_name"] == "legacy-gpu.lan"
    assert st["node_healthy"] is True and st["body_box_healthy"] is True


def test_providers_masked_key_persistence_and_http_routes(tmp_path: Path) -> None:
    board, repo = tmp_path / "board", tmp_path / "repo"
    repo.mkdir()
    saved = providers.save_providers(
        board,
        {
            "local": {"base_url": "http://127.0.0.1:4000/v1", "api_key": "sk-local-secret-1234"},
            "cloud": [{"id": "groq", "label": "Groq", "base_url": "https://api.groq.com/openai/v1", "api_key": "gsk_supersecret9876", "enabled": True}],
        },
    )
    assert saved["local"]["api_key"] == "••••1234" and saved["local"]["has_key"] is True
    assert saved["cloud"][0]["api_key"] == "••••9876" and saved["cloud"][0]["has_key"] is True
    assert "secret" not in json.dumps(saved)

    resaved = providers.save_providers(
        board,
        {
            "local": {"base_url": "http://127.0.0.1:4000/v1", "api_key": "••••1234"},
            "cloud": [{"id": "groq", "label": "Groq", "base_url": "https://api.groq.com/openai/v1", "api_key": "", "enabled": True}],
        },
    )
    assert resaved["local"]["api_key"] == "••••1234"
    assert resaved["cloud"][0]["api_key"] == "••••9876"
    raw = providers.load_providers(board)
    assert raw["local"]["api_key"] == "sk-local-secret-1234"
    assert raw["cloud"][0]["api_key"] == "gsk_supersecret9876"

    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(repo, board))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/providers", timeout=3) as resp:
            pub = json.loads(resp.read().decode("utf-8"))
        assert pub["local"]["api_key"] == "••••1234" and "sk-local" not in json.dumps(pub)
        with patch("factory.models.fetch_endpoint_models", return_value=["local-fast"]), patch(
            "factory.models.fetch_litellm_model_info", return_value={}
        ), patch("factory.models.discover_cloud_entries", return_value=[]):
            req = urllib.request.Request(f"http://127.0.0.1:{port}/api/models/refresh", data=b"{}", method="POST")
            with urllib.request.urlopen(req, timeout=3) as resp:
                refreshed = json.loads(resp.read().decode("utf-8"))
        assert "local-fast" in refreshed["models"]
    finally:
        server.shutdown()
        server.server_close()


def test_live_models_and_litellm_model_info_resolution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    board, repo = tmp_path / "board", tmp_path / "repo"
    repo.mkdir()
    providers.save_providers(
        board,
        {
            "local": {"base_url": "http://127.0.0.1:4000/v1", "api_key": "local-key"},
            "cloud": [{"id": "groq", "label": "Groq", "base_url": "https://api.groq.com/openai/v1", "api_key": "gsk_test", "enabled": True}],
        },
    )

    def _fake_urlopen(req: urllib.request.Request, timeout: float = 1.5) -> _FakeResp:
        url = req.full_url
        if url == "http://127.0.0.1:4000/v1/models":
            return _FakeResp({"data": [{"id": "local-qwen"}, {"id": "cloud-reviewer"}]})
        if url == "http://127.0.0.1:4000/model/info":
            return _FakeResp(
                {"data": [{"model_name": "cloud-reviewer", "litellm_params": {"model": "gemini/gemini-2.5-pro"}}]}
            )
        if url == "https://api.groq.com/openai/v1/models":
            return _FakeResp({"data": [{"id": "llama-3.3-70b-versatile"}]})
        raise OSError(f"unexpected {url}")

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    payload = models.get_models_payload(repo, board)
    by_id = {e["id"]: e for e in payload["model_entries"]}
    assert by_id["local-qwen"]["label"] == "[Local] local-qwen"
    assert by_id["cloud-reviewer"]["id"] == "cloud-reviewer"
    assert by_id["cloud-reviewer"]["label"] == "[Cloud] gemini/gemini-2.5-pro (cloud-reviewer)"
    assert by_id["cloud-reviewer"]["upstream"] == "gemini/gemini-2.5-pro"
    assert by_id["llama-3.3-70b-versatile"]["label"] == "[Cloud] llama-3.3-70b-versatile"


def test_response_model_provenance_across_scroll_reviewer_lead_dev_and_archives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    board, repo, nb_root = tmp_path / "board", tmp_path / "repo", tmp_path / "nb"
    repo.mkdir()

    # 1) Scroll call_llm + run_research_turn capture response["model"]
    scroll_resp = {
        "model": "qwen3.6-35b-a3b-202604",
        "choices": [{"message": {"content": "Hello provenance"}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }
    monkeypatch.setattr(scroll.urllib.request, "urlopen", lambda *_a, **_k: _FakeResp(scroll_resp))
    turn = scroll.run_research_turn(user_text="hi", model="local-qwen", root=nb_root, board_root=board)
    assert turn["trace"]["served_model"] == "qwen3.6-35b-a3b-202604"

    # 2) Reviewer + runner_review + runner_telemetry + Archives JSONL
    rv_body = {
        "model": "gemini-2.5-pro-05-06",
        "choices": [{"message": {"content": json.dumps({"verdict": "APPROVE", "score": 93, "summary": "Good", "issues": [], "lesson_learned": []})}}],
        "usage": {"total_tokens": 120},
    }
    monkeypatch.setattr(reviewer.urllib.request, "urlopen", lambda *_a, **_k: _FakeResp(rv_body))
    wo = WorkOrder(id="WO-PROV-1", title="Provenance", project="alpha", goal="Track model", status="in_progress")
    (board / "in_progress").mkdir(parents=True, exist_ok=True)
    (board / "in_progress" / "WO-PROV-1.json").write_text(wo.model_dump_json(indent=2), encoding="utf-8")
    res = reviewer.review_work_order(wo, "+x=1", "ok", board_root=board, record_lessons=False)
    assert res.served_model == "gemini-2.5-pro-05-06"

    metrics = RunMetrics(turns=1)
    wo_done, ok = run_review_step(wo, wo, metrics, board_root=board, review_fn=lambda *_a: res, slice_idx=None, is_last_slice=True, has_more_loops=False)
    assert ok is True
    build_and_save_telemetry(wo_done, metrics, board_root=board, dataset_path=tmp_path / "ds.jsonl", coder_model="local-qwen", is_local=True, start_ts=0.0)
    arch = build_archives_payload(board)
    assert arch["items"][0]["served_models"]["reviewer"] == "gemini-2.5-pro-05-06"
    exported = [json.loads(ln) for ln in build_trajectories_jsonl(board).decode("utf-8").splitlines() if ln.strip()]
    assert exported[0]["served_models"]["reviewer"] == "gemini-2.5-pro-05-06"
    assert any(t.get("served_model") == "gemini-2.5-pro-05-06" for t in exported[0]["turns"])

    # 3) Lead Dev plan_spec captures response["model"]
    ld_body = {
        "model": "claude-sonnet-4-20250514",
        "choices": [{"message": {"content": json.dumps({"status": "ready", "work_orders": [{"id": "WO-1", "title": "Init", "goal": "Do it", "target_files": ["a.py"], "acceptance_tests": ["pytest"]}]})}}],
    }
    monkeypatch.setattr(lead_dev.urllib.request, "urlopen", lambda *_a, **_k: _FakeResp(ld_body))
    plan = lead_dev.plan_spec("Build a", repo, rag_lessons=[], board_root=board)
    assert plan.served_model == "claude-sonnet-4-20250514"


def test_hygiene_portability_and_legacy_ui_checks(tmp_path: Path) -> None:
    (tmp_path / "factory" / "static").mkdir(parents=True)
    (tmp_path / "factory" / "bad.py").write_text('URL = "http://192.168.1.13:8080"\nP = "/home/cole/x"\nD = "body-box"\n', encoding="utf-8")
    (tmp_path / "factory" / "static" / "bad.html").write_text("<button>Save Checkpoint</button><button>Auto-Save</button>", encoding="utf-8")
    p_hits = check_portability(tmp_path)
    l_hits = check_legacy_ui_terms(tmp_path)
    assert len(p_hits) == 3 and len(l_hits) == 2
