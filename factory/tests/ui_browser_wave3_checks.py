"""Browser assertions for Wave 3 UX: thinking blocks, queue reorder, troubleshoot, and auto-inspect."""

from __future__ import annotations

import time

import pytest
from playwright.sync_api import expect

from factory.board import save_telemetry
from factory.schemas import OrderTelemetry, ReviewerStats, WorkOrder, WorkOrderSlice
from factory.telemetry import append_turn_log
from factory.tests.ui_browser_harness import UiSession


def _verify_thinking_blocks_in_scroll(ui_session: UiSession, monkeypatch: pytest.MonkeyPatch) -> None:
    page = ui_session.page
    scroll = page.frame_locator("#frame-scroll")
    replies = iter([
        "<think>Check parser edge cases before answering.</think>\nStructured reply ready.",
        "Plain reply without thinking.",
    ])
    monkeypatch.setattr(
        "factory.scroll.call_llm",
        lambda *_a, **_k: {
            "content": next(replies), "prompt_tokens": 14, "completion_tokens": 10,
            "latency_s": 0.05, "tps": 180.0,
        },
    )
    scroll.locator("#prompt-input").fill("Analyze parser")
    scroll.locator("#send-btn").click()
    first_msg = scroll.locator("#chat-feed .msg.assistant").first
    expect(first_msg).to_contain_text("Structured reply ready.")
    think = first_msg.locator("details.thinking-block")
    expect(think).to_be_visible()
    assert think.get_attribute("open") is None
    expect(think.locator("summary")).to_have_text("Thought process")
    think.locator("summary").click()
    expect(think).to_have_attribute("open", "")
    expect(think.locator("pre")).to_contain_text("Check parser edge cases")

    scroll.locator("#prompt-input").fill("Second turn")
    scroll.locator("#send-btn").click()
    second_msg = scroll.locator("#chat-feed .msg.assistant").nth(1)
    expect(second_msg).to_contain_text("Plain reply without thinking.")
    expect(second_msg.locator("details.thinking-block")).to_have_count(0)


def _verify_queue_reordering(ui_session: UiSession) -> None:
    page = ui_session.page
    cauldron = page.frame_locator("#frame-cauldron")
    qdir = ui_session.board_root / "queue"
    qdir.mkdir(parents=True, exist_ok=True)
    wo_q1 = WorkOrder(id="WO-Q1", title="First Queued", project="alpha", goal="Task 1", status="queue")
    (qdir / "WO-Q1.json").write_text(wo_q1.model_dump_json(indent=2), encoding="utf-8")

    page.locator('button.tab[data-tab="cauldron"]').click()
    expect(cauldron.locator('#col-queue .wo-card[data-order-id="WO-Q1"]')).to_be_visible(timeout=6000)
    expect(cauldron.locator("#col-queue .queue-move-btn")).to_have_count(0)

    for oid, title in (("WO-Q2", "Second Queued"), ("WO-Q3", "Urgent Quick Fix")):
        wo = WorkOrder(id=oid, title=title, project="alpha", goal=title, status="queue")
        (qdir / f"{oid}.json").write_text(wo.model_dump_json(indent=2), encoding="utf-8")

    cards = cauldron.locator("#col-queue .wo-card")
    expect(cards).to_have_count(3, timeout=6000)
    assert cards.evaluate_all("els => els.map(e => e.dataset.orderId)") == ["WO-Q1", "WO-Q2", "WO-Q3"]
    expect(cards.first.locator('button[data-reorder="up"]')).to_be_disabled()
    expect(cards.last.locator('button[data-reorder="down"]')).to_be_disabled()

    cauldron.locator('#col-queue .wo-card[data-order-id="WO-Q3"] button[data-reorder="up"]').click()
    expect(cards.nth(1)).to_have_attribute("data-order-id", "WO-Q3", timeout=6000)
    assert cards.evaluate_all("els => els.map(e => e.dataset.orderId)") == ["WO-Q1", "WO-Q3", "WO-Q2"]

    cauldron.locator('#col-queue .wo-card[data-order-id="WO-Q3"] button[data-reorder="up"]').click()
    expect(cards.first).to_have_attribute("data-order-id", "WO-Q3", timeout=6000)
    assert cards.evaluate_all("els => els.map(e => e.dataset.orderId)") == ["WO-Q3", "WO-Q1", "WO-Q2"]

    cauldron.locator('#col-queue .wo-card[data-order-id="WO-Q3"] button[data-reorder="down"]').click()
    expect(cards.nth(1)).to_have_attribute("data-order-id", "WO-Q3", timeout=6000)


def _verify_auto_clear_and_follow_inspecting(ui_session: UiSession) -> None:
    cauldron = ui_session.page.frame_locator("#frame-cauldron")
    wo2_card = cauldron.locator('#col-complete .wo-card[data-order-id="WO-002"]')
    wo2_card.click()
    expect(cauldron.locator("#stats-dialog")).to_be_visible()
    cauldron.locator("#close-dialog-btn").click()
    expect(cauldron.locator("#selected-order-label")).to_have_attribute("title", "Inspecting: WO-002")
    expect(cauldron.locator("#rv-verdict")).to_have_text("APPROVE")

    wo2_card.locator('button:has-text("Merge to main")').click()
    expect(cauldron.locator("#selected-order-label")).to_be_hidden(timeout=6000)
    expect(cauldron.locator("#rv-verdict")).to_have_text("—", timeout=6000)

    # Pin Inspecting to a completed order, then drop a new in_progress order -> Coder follows live WO
    comp_dir, prog_dir = ui_session.board_root / "complete", ui_session.board_root / "in_progress"
    prog_dir.mkdir(parents=True, exist_ok=True)
    wo_done = WorkOrder(id="WO-DONE-2", title="Done Two", project="beta", goal="Ship 2", status="complete")
    (comp_dir / "WO-DONE-2.json").write_text(wo_done.model_dump_json(indent=2), encoding="utf-8")
    save_telemetry(
        ui_session.board_root,
        OrderTelemetry(
            order_id="WO-DONE-2", model="local-test", score=91,
            reviewer=ReviewerStats(verdict="APPROVE", score=91, issue_count=0, latency_s=1.0),
        ),
    )
    done_card = cauldron.locator('#col-complete .wo-card[data-order-id="WO-DONE-2"]')
    expect(done_card).to_be_visible(timeout=6000)
    done_card.click()
    cauldron.locator("#close-dialog-btn").click()
    expect(cauldron.locator("#selected-order-label")).to_have_attribute("title", "Inspecting: WO-DONE-2")

    wo_live = WorkOrder(
        id="WO-LIVE-9", title="Live Coder Task", project="alpha", goal="Code live",
        status="in_progress", active_seconds=4.0, active_since=time.time() - 2.0,
    )
    (prog_dir / "WO-LIVE-9.json").write_text(wo_live.model_dump_json(indent=2), encoding="utf-8")
    append_turn_log(ui_session.board_root, "WO-LIVE-9", "coder", "run", "Active live coder output")
    expect(cauldron.locator("#selected-order-label")).to_be_hidden(timeout=6000)
    expect(cauldron.locator("#reasoning-log")).to_contain_text("Active live coder output", timeout=6000)


def _verify_failed_troubleshoot_handoff(ui_session: UiSession) -> None:
    page = ui_session.page
    cauldron = page.frame_locator("#frame-cauldron")
    scroll = page.frame_locator("#frame-scroll")
    fail_dir = ui_session.board_root / "failed"
    fail_dir.mkdir(parents=True, exist_ok=True)
    wo_fail = WorkOrder(
        id="WO-FAIL-1", title="Broken Parser", project="demo-app", goal="Parse config files",
        status="failed",
        slices=[
            WorkOrderSlice(id="WO-FAIL-1-S1", title="Build parser", goal="Parse TOML safely", status="failed"),
        ],
    )
    (fail_dir / "WO-FAIL-1.json").write_text(wo_fail.model_dump_json(indent=2), encoding="utf-8")
    append_turn_log(ui_session.board_root, "WO-FAIL-1", "system", "gate_fail", "pytest failed: AssertionError in parser.py")

    fail_card = cauldron.locator('#col-failed .wo-card[data-order-id="WO-FAIL-1"]')
    expect(fail_card).to_be_visible(timeout=6000)
    btn = fail_card.locator('button:has-text("💬 Troubleshoot")')
    expect(btn).to_be_visible()
    btn.click()

    expect(page.locator("#frame-scroll")).to_be_visible(timeout=6000)
    expect(scroll.locator("#context-badge")).to_have_text("Project: demo-app · New chat", timeout=6000)
    composer_val = scroll.locator("#prompt-input").input_value()
    assert "WO-FAIL-1" in composer_val and "Build parser" in composer_val
    assert "AssertionError in parser.py" in composer_val


def verify_wave3_workflow_ux(ui_session: UiSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Wave 3 Scroll thinking blocks, queue reorder, auto-inspect, and Troubleshoot handoff."""
    _verify_thinking_blocks_in_scroll(ui_session, monkeypatch)
    _verify_queue_reordering(ui_session)
    _verify_auto_clear_and_follow_inspecting(ui_session)
    _verify_failed_troubleshoot_handoff(ui_session)
    ui_session.check()
