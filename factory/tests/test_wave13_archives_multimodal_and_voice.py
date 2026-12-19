"""Wave 13 unit tests: model canonicalization, API parity math, ephemeral media cleanup, and voice gating."""

from __future__ import annotations

import base64
import json
import os
import time
from http import HTTPStatus
from pathlib import Path
from typing import Any, Self
from unittest.mock import patch

import pytest

from factory import scroll, scroll_api, scroll_media, scroll_voice
from factory.api_pricing import compute_api_parity, lookup_api_credit_rates
from factory.archives_analytics import (
    build_model_efficiency_report,
    canonicalize_model_id,
)
from factory.archives_reviewer_logs import extract_reviewer_turn_records
from factory.ui_state import build_state_payload

_TINY_PNG_B64 = base64.b64encode(
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
).decode("ascii")
_TINY_DATA_URL = f"data:image/png;base64,{_TINY_PNG_B64}"


def test_archives_model_canonicalization_and_merging() -> None:
    assert canonicalize_model_id("models/gemini-3.8-flash") == "gemini-3.8-flash"
    assert canonicalize_model_id("openai/cloud-reviewer") == "gemini-3.8-flash"
    assert canonicalize_model_id("cloud-reviewer") == "gemini-3.8-flash"
    assert canonicalize_model_id("cloud-reviewer-fallback") == "gemini-3.6-flash"
    assert canonicalize_model_id("/models/UD-Q4_K_XL/Qwen4-35B-A3B-Instruct-UD-Q4_K_XL.gguf") == "qwen4-35b-a3b-q4"
    assert canonicalize_model_id("openai/qwen4-35b-a3b-q4_k_m") == "qwen4-35b-a3b-q4"

    turns = extract_reviewer_turn_records([
        {"role": "reviewer", "model": "models/gemini-3.8-flash", "tokens": 400, "duration_s": 1.2, "action": "APPROVE"},
        {"role": "reviewer", "model": "cloud-reviewer", "tokens": 600, "duration_s": 1.8, "action": "REJECT"},
    ])
    assert [t["model"] for t in turns] == ["gemini-3.8-flash", "gemini-3.8-flash"]
    assert [t["raw_model"] for t in turns] == ["models/gemini-3.8-flash", "cloud-reviewer"]

    orders = [
        {
            "order_id": "WO-1", "status": "saved", "first_pass_clean": True,
            "model": "/models/UD-Q4_K_XL/Qwen4-35B-A3B-Instruct-UD-Q4_K_XL.gguf",
            "duration_s": 1800.0, "tokens": 4000, "role_tokens": {"coder": 4000, "reviewer": 1000},
            "slices": [{"status": "complete"}, {"status": "complete"}],
            "reviewer_turns": turns,
        },
        {
            "order_id": "WO-2", "status": "saved", "first_pass_clean": True,
            "model": "openai/qwen4-35b-a3b-q4_k_m", "duration_s": 1800.0, "tokens": 2000,
            "role_tokens": {"coder": 2000}, "slices": [{"status": "complete"}],
            "reviewer_model": "cloud-reviewer-fallback", "reviewer_latency_s": 1.5, "review_loops": 1,
        },
    ]
    report = build_model_efficiency_report(orders, rate_per_kwh=0.15)
    by_mr = {(r["model"], r["role"]): r for r in report["by_model_role"]}
    by_m = {r["model"]: r for r in report["by_model"]}

    qwen = by_mr[("qwen4-35b-a3b-q4", "coder")]
    assert qwen["total_tokens"] == 6000 and qwen["slices"] == 3 and qwen["unique_wo_count"] == 2
    assert qwen["avg_watts"] == 280.0 and qwen["cloud_cost_usd"] == 0.0
    assert set(qwen["raw_models"]) == {
        "/models/UD-Q4_K_XL/Qwen4-35B-A3B-Instruct-UD-Q4_K_XL.gguf",
        "openai/qwen4-35b-a3b-q4_k_m",
    }
    assert by_m["qwen4-35b-a3b-q4"]["total_tokens"] == 6000
    assert set(by_mr[("gemini-3.8-flash", "reviewer")]["raw_models"]) == {"cloud-reviewer", "models/gemini-3.8-flash"}
    assert ("gemini-3.6-flash", "reviewer") in by_mr


def test_api_parity_cost_math_and_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    in_r, out_r, src = lookup_api_credit_rates("models/gemini-3.8-flash")
    assert (in_r, out_r, src) == (0.30, 2.50, "model")

    med_in, med_out, med_src = lookup_api_credit_rates("local-unknown-custom-7b")
    assert med_src == "median" and med_in > 0 and med_out > 0

    parity = compute_api_parity("local-unknown-custom-7b", total_tokens=1_000_000, actual_cost_usd=0.05)
    expected_implied = round((750_000 * med_in + 250_000 * med_out) / 1_000_000.0, 6)
    assert parity["implied_api_cost_usd"] == pytest.approx(expected_implied, abs=1e-6)
    assert parity["api_savings_ratio"] == pytest.approx(round(expected_implied / 0.05, 2), abs=1e-2)

    monkeypatch.setenv("CAULDRON_API_PRICING_JSON", json.dumps({"qwen4-35b-a3b-q4": [2.0, 8.0]}))
    ov = compute_api_parity("qwen4-35b-a3b-q4", total_tokens=1_000_000, actual_cost_usd=0.10)
    assert ov["api_pricing_source"] == "override"
    assert ov["implied_api_cost_usd"] == pytest.approx(3.5, abs=1e-6)
    assert ov["api_savings_ratio"] == pytest.approx(35.0, abs=1e-2)


def test_scroll_ephemeral_media_cleanup_ttl_and_durable_media_note(tmp_path: Path) -> None:
    nb_root = tmp_path / "notebooks"
    media_root = nb_root / scroll_media.EPHEMERAL_DIR_NAME
    stale_dir = media_root / "turn-stale"
    stale_dir.mkdir(parents=True)
    stale_file = stale_dir / "old.webp"
    stale_file.write_bytes(b"stale")
    old_ts = time.time() - 600
    os.utime(stale_file, (old_ts, old_ts))
    os.utime(stale_dir, (old_ts, old_ts))

    seen_calls: list[list[dict[str, Any]]] = []

    def fake_llm(messages: list[dict[str, Any]], **_kw: Any) -> dict[str, Any]:
        seen_calls.append(messages)
        # During the active turn, ephemeral staged media exists on disk
        if len(seen_calls) == 1:
            assert any(media_root.glob("turn-*/*"))
        return {"content": "Saw the red chart.", "prompt_tokens": 50, "completion_tokens": 12, "latency_s": 0.2, "tps": 60.0}

    with patch("factory.scroll.call_llm", side_effect=fake_llm):
        turn1 = scroll.run_research_turn(
            notebook="_chats", chat_id="mm-1", user_text="What is in this screenshot?",
            media=[{"kind": "image", "name": "chart.png", "width": 1280, "height": 720, "data_url": _TINY_DATA_URL}],
            root=nb_root,
        )
        # Immediately deleted after completion AND stale TTL entry cleaned up
        assert not stale_dir.exists()
        assert list(media_root.glob("turn-*")) == []
        assert "chart.png" in turn1["media_note"] and "1280x720" in turn1["media_note"]

        # Active turn sent multimodal content; persisted chat history stores durable media_note only (no base64)
        assert isinstance(seen_calls[0][-1]["content"], list)
        saved_user = turn1["chat"]["messages"][0]
        assert saved_user["media_note"] == turn1["media_note"]
        assert "base64" not in json.dumps(turn1["chat"])

        # Follow-up text-only turn includes media_note in history without resending image bytes
        scroll.run_research_turn(notebook="_chats", chat_id="mm-1", user_text="Summarize the trend.", root=nb_root)
        assert isinstance(seen_calls[1][-1]["content"], str)
        assert any("[Media note:" in str(m.get("content", "")) and "chart.png" in str(m.get("content", "")) for m in seen_calls[1])


def test_scroll_voice_capability_gating_and_proxy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CAULDRON_STT_URL", raising=False)
    monkeypatch.delenv("CAULDRON_TTS_URL", raising=False)
    state = build_state_payload(tmp_path, tmp_path / "board")
    assert state["capabilities"]["stt"] is False and state["capabilities"]["tts"] is False

    res_stt = scroll_api.handle_scroll_post("/api/scroll/voice/stt", {"audio_b64": "AQID"})
    res_tts = scroll_api.handle_scroll_post("/api/scroll/voice/tts", {"text": "Hello"})
    assert res_stt is not None and res_stt[1] == HTTPStatus.NOT_IMPLEMENTED
    assert res_tts is not None and res_tts[1] == HTTPStatus.NOT_IMPLEMENTED

    monkeypatch.setenv("CAULDRON_STT_URL", "http://127.0.0.1:9001/stt")
    monkeypatch.setenv("CAULDRON_TTS_URL", "http://127.0.0.1:9002/tts")
    state_on = build_state_payload(tmp_path, tmp_path / "board")
    assert state_on["capabilities"]["stt"] is True and state_on["capabilities"]["tts"] is True

    class _FakeResp:
        def __init__(self, body: bytes, ctype: str = "application/json") -> None:
            self._body = body
            self.headers = {"Content-Type": ctype}

        def read(self) -> bytes:
            return self._body

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

    stt_out, stt_code = scroll_voice.post_stt(
        {"audio_b64": "AQID", "mime": "audio/webm"},
        urlopen_fn=lambda _req, timeout=30.0: _FakeResp(json.dumps({"text": "hello world"}).encode()),
    )
    assert stt_code == HTTPStatus.OK and stt_out == {"text": "hello world"}

    tts_out, tts_code = scroll_voice.post_tts(
        {"text": "hello world"},
        urlopen_fn=lambda _req, timeout=30.0: _FakeResp(b"ID3audio", ctype="audio/mpeg"),
    )
    assert tts_code == HTTPStatus.OK and tts_out["mime"] == "audio/mpeg"
    assert base64.b64decode(tts_out["audio_b64"]) == b"ID3audio"
