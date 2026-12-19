"""Wave 6.7 unit tests: ephemeral opencode.generated.json, /props n_ctx, 0600 perms, sandbox mount."""

from __future__ import annotations

import json
import stat
import urllib.request
from pathlib import Path
from typing import Any, Self
from unittest.mock import patch

import pytest

from factory import opencode_config, providers, runner_coder, sandbox
from factory.ui_routes import dispatch_post


class _FakeResp:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes: return self._raw
    def __enter__(self) -> Self: return self
    def __exit__(self, *_a: object) -> None: return None


def test_opencode_config_generation_props_n_ctx_fallback_and_0600_perms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    board = tmp_path / "board"
    monkeypatch.delenv("INFERENCE_HEALTH_URL", raising=False)
    monkeypatch.delenv("BODY_BOX_HEALTH_URL", raising=False)
    providers.save_providers(
        board,
        {
            "local": {"base_url": "http://127.0.0.1:8080/v1", "api_key": "local-secret"},
            "cloud": [
                {
                    "id": "groq", "name": "Groq (Free)", "base_url": "https://api.groq.com/openai/v1",
                    "api_key": "gsk_12345678", "default_model": "openai/gpt-oss-120b", "enabled": True,  # gitleaks:allow
                }
            ],
        },
    )

    def _props_ok(req: urllib.request.Request, timeout: float = 1.0) -> _FakeResp:
        assert timeout <= 1.5
        if req.full_url == "http://127.0.0.1:8080/props":
            return _FakeResp({"default_generation_settings": {"n_ctx": 32768}})
        if req.full_url == "http://127.0.0.1:8080/v1/models":
            return _FakeResp({"data": [{"id": "local-qwen4-35b-a3b"}]})
        raise OSError(f"unexpected {req.full_url}")

    out_path = opencode_config.write_opencode_config(board, urlopen_fn=_props_ok)
    assert out_path == board / "meta" / "opencode.generated.json"
    assert stat.S_IMODE(out_path.stat().st_mode) == 0o600
    data = json.loads(out_path.read_text(encoding="utf-8"))
    assert data["providers"]["litellm"]["models"]["local-qwen4-35b-a3b"]["limit"]["context"] == 32768
    assert data["providers"]["groq"]["settings"]["baseURL"] == "https://api.groq.com/openai/v1"
    assert data["providers"]["groq"]["settings"]["apiKey"] == "gsk_12345678"
    assert "openai/gpt-oss-120b" in data["providers"]["groq"]["models"]

    # When /props fails or providers.json is absent, safely default to 65536 (never 262144)
    def _props_fail(_req: urllib.request.Request, timeout: float = 1.0) -> _FakeResp:
        raise OSError("connection refused")

    fallback_cfg = opencode_config.build_opencode_config(tmp_path / "empty-board", urlopen_fn=_props_fail)
    local_models = fallback_cfg["providers"]["litellm"]["models"]
    assert all(m["limit"]["context"] == 65536 for m in local_models.values())
    assert "262144" not in json.dumps(fallback_cfg)


def test_sandbox_mounts_generated_opencode_config_and_never_host_config(tmp_path: Path) -> None:
    repo, board = tmp_path / "repo", tmp_path / "board"
    repo.mkdir()
    gen_cfg = opencode_config.write_opencode_config(board, probe_live=False)
    cmd = sandbox.build_sandbox_cmd(
        ["opencode", "run", "--auto", "hi"], repo, with_network=True, opencode_config=gen_cfg
    )
    assert f"OPENCODE_CONFIG={sandbox.CONTAINER_OPENCODE_CONFIG}" in cmd
    assert f"{gen_cfg.resolve()}:{sandbox.CONTAINER_OPENCODE_CONFIG}:ro" in cmd
    assert all(str(Path.home() / ".config" / "opencode") not in arg for arg in cmd)
    assert all(".opencode/bin/opencode" not in arg for arg in cmd)
    assert not hasattr(sandbox, "OPENCODE_CFG")
    assert not hasattr(sandbox, "OPENCODE_BIN")

    # Offline gates (with_network=False, no explicit opencode_config) do not leak API-key config
    gate_cmd = sandbox.build_sandbox_cmd(["pytest", "-q"], repo, with_network=False)
    assert all("OPENCODE_CONFIG=" not in arg for arg in gate_cmd)


def test_regeneration_on_api_routes_and_coder_launch(tmp_path: Path) -> None:
    repo, board = tmp_path / "repo", tmp_path / "board"
    repo.mkdir()
    gen_path = board / "meta" / "opencode.generated.json"
    assert not gen_path.exists()

    with patch("factory.opencode_config.probe_local_context_limit", return_value=65536):
        _, code = dispatch_post(
            "/api/providers",
            {
                "local": {"base_url": "http://127.0.0.1:4000/v1", "api_key": ""},
                "cloud": [
                    {
                        "id": "mistral", "name": "Mistral (Experiment)",
                        "base_url": "https://api.mistral.ai/v1", "api_key": "ms_secret_4455",
                        "default_model": "codestral-latest", "enabled": True,
                    }
                ],
            },
            repo,
            board,
        )
        assert code == 200 and gen_path.is_file()
        assert "mistral" in json.loads(gen_path.read_text(encoding="utf-8"))["providers"]

        gen_path.unlink()
        refreshed_payload = {
            "models": ["local-qwen4-35b-a3b"],
            "model_entries": [{"id": "local-qwen4-35b-a3b", "scope": "local", "provider": "Local", "provider_id": "local"}],
        }
        with patch("factory.ui_state.get_models_payload", return_value=refreshed_payload):
            _, ref_code = dispatch_post("/api/models/refresh", {}, repo, board)
        assert ref_code == 200 and gen_path.is_file()

        gen_path.unlink()
        seen_cmds: list[list[str]] = []
        with (
            patch("factory.runner_coder.sandbox_available", return_value=True),
            patch("factory.runner_coder.run_cmd", side_effect=lambda c, *_a, **_k: (seen_cmds.append(c) or (0, "ok"))),
        ):
            rc, _ = runner_coder.default_coder("Implement x", repo, model="local-qwen4-35b-a3b", board_root=board)
        assert rc == 0 and gen_path.is_file()
        assert f"{gen_path.resolve()}:{sandbox.CONTAINER_OPENCODE_CONFIG}:ro" in seen_cmds[0]
