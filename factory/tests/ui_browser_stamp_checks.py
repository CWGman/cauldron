"""Browser assertions for direct reply ⚡ Build This / Save as Draft and queue-cap fallback."""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import expect

from factory.board import list_orders, stage_dir
from factory.lead_dev import LeadDevPlan
from factory.schemas import WorkOrder
from factory.scroll_stamp import MAX_QUEUE_SIZE
from factory.tests.ui_browser_harness import UiSession


def _fill_queue_to_cap(board_root: Path) -> None:
    qdir = stage_dir(board_root, "queue")
    qdir.mkdir(parents=True, exist_ok=True)
    existing = len(list_orders(board_root, "queue"))
    for idx in range(existing + 1, MAX_QUEUE_SIZE + 1):
        wo = WorkOrder(id=f"WO-CAP-{idx:03d}", title=f"Cap {idx}", goal="Fill", status="queue")
        (qdir / f"{wo.id}.json").write_text(wo.model_dump_json(indent=2) + "\n", encoding="utf-8")


def verify_send_and_start(ui_session: UiSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """Assert Chats hide build buttons while Project replies support Queue, Draft, and cap fallback."""
    page = ui_session.page
    scroll = page.frame_locator("#frame-scroll")

    monkeypatch.setattr(
        "factory.lead_dev.plan_spec",
        lambda *_a, **_k: LeadDevPlan(
            status="ready",
            work_orders=[
                WorkOrder(id="WO-S1", title="Core", goal="Core", target_files=["app.py"]),
                WorkOrder(id="WO-S2", title="CLI", goal="CLI", target_files=["cli.py"]),
            ],
        ),
    )

    # 1) Regular Chats hide Build This / Save as Draft and only show utility buttons
    scroll.locator("#prompt-input").fill("Explain clean architecture")
    scroll.locator("#send-btn").click()
    expect(scroll.locator("#chat-feed .msg.assistant")).to_contain_text("Offline spec reply.")
    assert scroll.locator("#chat-feed .reply-build-btn").count() == 0
    assert scroll.locator("#chat-feed .reply-draft-btn").count() == 0
    expect(scroll.locator('#chat-feed button:has-text("Save Eval")')).to_be_visible()
    expect(scroll.locator("#chat-feed button.pin-reply-btn")).to_be_visible()
    expect(scroll.locator('#chat-feed button:has-text("Copy")')).to_be_visible()

    # 2) Project replies expose ⚡ Build This (queues) and Save as Draft (drafts) without any Blueprint gate
    demo_row = scroll.locator("#projects-list .list-row", has_text="demo-app")
    demo_row.hover()
    demo_row.locator('button[title="New chat in demo-app"]').click()
    scroll.locator("#prompt-input").fill("Add verbose flag to CLI")
    scroll.locator("#send-btn").click()
    reply = scroll.locator("#chat-feed .msg.assistant").last
    expect(reply).to_contain_text("Offline spec reply.")
    expect(reply.locator(".reply-build-btn")).to_be_visible()
    expect(reply.locator(".reply-draft-btn")).to_be_visible()

    with page.expect_request(
        lambda r: r.url.endswith("/api/scroll/build-reply") and r.method == "POST"
    ) as build_req:
        reply.locator(".reply-build-btn").click()
    assert build_req.value.post_data_json["as_draft"] is False
    expect(scroll.locator("#scroll-toast")).to_contain_text("Cauldron Queue")
    assert len(list_orders(ui_session.board_root, "queue")) == 1

    # 3) Save as Draft routes straight to Drafts
    drafts_before = len(list_orders(ui_session.board_root, "draft"))
    with page.expect_request(
        lambda r: r.url.endswith("/api/scroll/build-reply") and r.method == "POST"
    ) as draft_req:
        reply.locator(".reply-draft-btn").click()
    assert draft_req.value.post_data_json["as_draft"] is True
    expect(scroll.locator("#scroll-toast")).to_contain_text("Cauldron Drafts")
    assert len(list_orders(ui_session.board_root, "draft")) == drafts_before + 1

    # 4) Queue at cap -> ⚡ Build This falls back cleanly to Drafts (queue full)
    _fill_queue_to_cap(ui_session.board_root)
    reply.locator(".reply-build-btn").click()
    expect(scroll.locator("#scroll-toast")).to_contain_text("Cauldron Drafts (queue full)")
    assert len(list_orders(ui_session.board_root, "queue")) == MAX_QUEUE_SIZE
    assert len(list_orders(ui_session.board_root, "draft")) == drafts_before + 2
    ui_session.check()
