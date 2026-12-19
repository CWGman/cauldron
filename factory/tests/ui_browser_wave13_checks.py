"""Wave 13 Playwright browser assertions: Archives Pareto vs API credit cost, Scroll media, and voice gating."""

from __future__ import annotations

import base64
import re
from datetime import UTC, datetime

import pytest
from playwright.sync_api import expect

from factory.board import save_telemetry
from factory.schemas import (
    LeadDevStats,
    OrderTelemetry,
    ReviewerStats,
    WorkOrder,
    WorkOrderSlice,
)
from factory.tests.ui_browser_harness import UiSession

_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _seed_wave13_orders(ui_session: UiSession) -> None:
    saved_dir = ui_session.board_root / "saved"
    saved_dir.mkdir(parents=True, exist_ok=True)
    for idx, raw_model in enumerate(
        ("/models/UD-Q4_K_XL/Qwen4-35B-A3B-Instruct-UD-Q4_K_XL.gguf", "openai/qwen4-35b-a3b-q4_k_m"),
        start=1,
    ):
        oid = f"WO-W13-{idx}"
        wo = WorkOrder(
            id=oid, title=f"Wave13 {idx}", project="beta", goal="Canonicalize and compare API parity",
            status="saved", completed_at=datetime(2026, 12, 17, 12, idx, tzinfo=UTC), active_seconds=600.0,
            slices=[WorkOrderSlice(id="S1", title="Slice 1", goal="G", status="complete", tokens=2000)],
        )
        (saved_dir / f"{oid}.json").write_text(wo.model_dump_json(indent=2), encoding="utf-8")
        save_telemetry(
            ui_session.board_root,
            OrderTelemetry(
                order_id=oid, model=raw_model, prompt_tokens=1500, completion_tokens=500, duration_s=600.0,
                first_pass_clean=True, score=94, lead_dev=LeadDevStats(model="local-lead-32b", planned_files=1),
                reviewer=ReviewerStats(model="cloud-reviewer" if idx == 1 else "models/gemini-3.8-flash", verdict="APPROVE", score=94, latency_s=1.2),
                extra={"worker_tokens": {"coder": 2000, "reviewer": 500}},
            ),
        )


def verify_wave13_archives_multimodal_and_voice(ui_session: UiSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify canonicalized Archives rows + Median API Pareto line, Scroll + Media, and hidden-by-default voice hooks."""
    _seed_wave13_orders(ui_session)
    monkeypatch.delenv("CAULDRON_STT_URL", raising=False)
    monkeypatch.delenv("CAULDRON_TTS_URL", raising=False)

    page = ui_session.page
    scroll = page.frame_locator("#frame-scroll")
    archives = page.frame_locator("#frame-archives")

    # Scroll: + Media button visible; STT & TTS stay hidden when unconfigured; 34px HUD preserved
    expect(scroll.locator("#attach-media-btn")).to_be_visible()
    expect(scroll.locator("#voice-stt-btn")).to_be_hidden()
    hud_h = scroll.locator("header.hud").evaluate("el => el.getBoundingClientRect().height")
    assert round(hud_h) == 34, hud_h

    # Attach an image via #local-media-input -> compressed chip appears -> Send -> durable media_note badge rendered
    scroll.locator("#local-media-input").set_input_files(
        {"name": "ui-shot.png", "mimeType": "image/png", "buffer": _TINY_PNG}
    )
    expect(scroll.locator("#pending-media .media-chip")).to_contain_text("ui-shot.png")
    scroll.locator("#prompt-input").fill("Inspect this frame")
    scroll.locator("#send-btn").click()
    expect(scroll.locator("#chat-feed .msg.user .media-note-badge")).to_contain_text("ui-shot.png")
    expect(scroll.locator("#chat-feed .msg.assistant .tts-play-btn")).to_be_hidden()

    # Enable STT & TTS capabilities via env and verify controls become visible on reload
    monkeypatch.setenv("CAULDRON_STT_URL", "http://127.0.0.1:9991/stt")
    monkeypatch.setenv("CAULDRON_TTS_URL", "http://127.0.0.1:9992/tts")
    page.reload()
    expect(scroll.locator("#voice-stt-btn")).to_be_visible(timeout=6000)

    # Archives: canonicalized rows merged with raw_models tooltip + Implied API & Median API scatter reference line
    page.locator('button.tab[data-tab="archives"]').click()
    expect(page.locator("#frame-archives")).to_be_visible()
    qwen_row = archives.locator('#efficiency-tbody tr[data-eff-model="qwen4-35b-a3b-q4"][data-eff-role="coder"]')
    expect(qwen_row).to_be_visible(timeout=6000)
    expect(qwen_row.locator(".eff-model-cell")).to_have_attribute("title", re.compile(r"Raw model IDs:.*Qwen4-35B-A3B.*"))
    expect(qwen_row.locator(".eff-api-cell")).to_contain_text("$")
    expect(qwen_row.locator(".eff-savings-cell")).to_contain_text("×")
    expect(archives.locator('#efficiency-tbody tr[data-eff-model="gemini-3.8-flash"][data-eff-role="reviewer"]')).to_be_visible()
    expect(archives.locator("#efficiency-frontier-svg .scatter-api-ref")).to_be_attached()
    expect(archives.locator("#efficiency-frontier-svg .scatter-api-label")).to_be_visible()

    # Theme toggle Dark <-> Light preserves scatter visibility
    page.locator("#shell-theme-btn").click()
    expect(archives.locator("html")).to_have_attribute("data-theme", "light")
    expect(archives.locator("#efficiency-frontier-svg .scatter-api-label")).to_be_visible()
    page.locator("#shell-theme-btn").click()
    expect(archives.locator("html")).to_have_attribute("data-theme", "dark")
    ui_session.check()
