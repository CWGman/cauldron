"""Browser assertions for Project Settings modal, Roadmap popover, Build This, and HUD parity."""

from __future__ import annotations

import pytest
from playwright.sync_api import expect

from factory.board import list_orders
from factory.lead_dev import LeadDevPlan
from factory.schemas import WorkOrder
from factory.tests.ui_browser_handoff_checks import verify_invisible_rails_handoff_ui
from factory.tests.ui_browser_harness import UiSession


def _llm_reply(content: str):
    return lambda *_a, **_k: {"content": content, "prompt_tokens": 16, "completion_tokens": 10, "latency_s": 0.05, "tps": 160.0}


def verify_blueprint_ui(ui_session: UiSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Project Settings modal, Roadmap popover, Build This/Draft on replies, and 34px HUD."""
    page = ui_session.page
    scroll = page.frame_locator("#frame-scroll")
    cauldron = page.frame_locator("#frame-cauldron")

    # 1) Legacy inline Blueprint dock is removed; Project controls hidden in Chats & Notebooks
    expect(scroll.locator("#blueprint-dock")).to_have_count(0)
    expect(scroll.locator("#context-badge")).to_have_text("Chats · New chat")
    expect(scroll.locator("#project-header-controls")).to_be_hidden()

    page.once("dialog", lambda d: d.accept("notes-bp"))
    scroll.locator("#new-nb-btn").click()
    nb_row = scroll.locator("#nb-list .list-row", has_text="notes-bp")
    nb_row.hover()
    nb_row.locator('button[title="New chat in notes-bp"]').click()
    expect(scroll.locator("#project-header-controls")).to_be_hidden()
    scroll.locator("#prompt-input").fill("Summarize notebook")
    scroll.locator("#send-btn").click()
    expect(scroll.locator("#chat-feed .msg.assistant")).to_contain_text("Offline spec reply.")
    expect(scroll.locator("#chat-feed .reply-build-btn")).to_have_count(0)
    expect(scroll.locator("#chat-feed .reply-draft-btn")).to_have_count(0)

    # 2) Greenfield project shows Project Settings ⚙ (no stack) and Roadmap (0) ▾
    page.once("dialog", lambda d: d.accept("fresh-bp"))
    scroll.locator("#new-proj-btn").click()
    fresh_row = scroll.locator("#projects-list .list-row", has_text="fresh-bp")
    fresh_row.hover()
    fresh_row.locator('button[title="New chat in fresh-bp"]').click()
    expect(scroll.locator("#project-header-controls")).to_be_visible()
    expect(scroll.locator("#project-settings-btn")).to_have_text("Project Settings ⚙")
    expect(scroll.locator("#roadmap-btn")).to_have_text("Roadmap (0) ▾")

    # 3) Populated project auto-detects stack in pill; 34px sub-header height parity holds
    demo_row = scroll.locator("#projects-list .list-row", has_text="demo-app")
    demo_row.hover()
    demo_row.locator('button[title="New chat in demo-app"]').click()
    expect(scroll.locator("#project-settings-btn")).to_have_text("Project Settings ⚙ · python-cli")
    expect(scroll.locator("#roadmap-btn")).to_have_text("Roadmap (0) ▾")

    scroll_hud_h = scroll.locator("header.hud").evaluate("el => Math.round(el.getBoundingClientRect().height)")
    page.locator('button.tab[data-tab="cauldron"]').click()
    cauldron_hud_h = cauldron.locator("header.hud").evaluate("el => Math.round(el.getBoundingClientRect().height)")
    assert scroll_hud_h == cauldron_hud_h == 34
    page.locator('button.tab[data-tab="scroll"]').click()

    # 4) Open Project Settings modal, edit stack/boundaries/libraries, Save & Close
    scroll.locator("#project-settings-btn").click()
    modal = scroll.locator("#project-settings-modal")
    expect(modal).to_be_visible()
    expect(scroll.locator("#bp-slot-stack_profile")).to_have_value("python-cli")
    scroll.locator("#bp-slot-stack_profile").select_option("web-app")
    scroll.locator("#bp-slot-libraries_boundaries").fill("FastAPI + sqlite3, zero build step")
    scroll.locator("#bp-libraries-input").fill("fastapi, sqlite3")
    with page.expect_response(lambda r: r.url.endswith("/api/scroll/blueprint") and r.request.method == "POST") as save_resp:
        scroll.locator("#bp-save-btn").click()
    assert save_resp.value.status == 200
    expect(scroll.locator("#bp-save-status")).to_have_text("Saved ✓")
    expect(scroll.locator("#project-settings-btn")).to_have_text("Project Settings ⚙ · web-app")
    scroll.locator("#bp-close-settings-btn").click()
    expect(modal).to_be_hidden()

    # 5) Roadmap popover: add, remove, and select milestone -> closes popover & sends prompt
    scroll.locator("#roadmap-btn").click()
    pop = scroll.locator("#roadmap-popover")
    expect(pop).to_be_visible()
    scroll.locator("#bp-roadmap-title").fill("Temp Idea")
    scroll.locator("#bp-roadmap-add-btn").click()
    expect(scroll.locator("#roadmap-btn")).to_have_text("Roadmap (1) ▴")
    scroll.locator("#bp-roadmap-list .rm-remove-btn").first.click()
    expect(scroll.locator("#roadmap-btn")).to_have_text("Roadmap (0) ▴")

    scroll.locator("#bp-roadmap-title").fill("CSV Export")
    scroll.locator("#bp-roadmap-summary-input").fill("Download filtered rows as CSV")
    scroll.locator("#bp-roadmap-add-btn").click()
    expect(scroll.locator("#roadmap-btn")).to_have_text("Roadmap (1) ▴")

    captured_prompts: list[str] = []
    monkeypatch.setattr(
        "factory.scroll.call_llm",
        lambda msgs, **_k: (
            captured_prompts.append(msgs[-1]["content"]),
            {"content": "Plain-English spec for CSV export button and UTF-8 download.", "prompt_tokens": 16, "completion_tokens": 12, "latency_s": 0.05, "tps": 160.0},
        )[1],
    )
    scroll.locator("#bp-roadmap-list .rm-select-btn").first.click()
    expect(pop).to_be_hidden()
    expect(scroll.locator("#chat-feed .msg.assistant").last).to_contain_text("Plain-English spec for CSV export")
    assert "Let's plan this milestone: CSV Export — Download filtered rows as CSV" in captured_prompts[-1]

    # 6) Direct ⚡ Build This & Save as Draft on Project assistant reply (no core_goal gate!)
    msg = scroll.locator("#chat-feed .msg.assistant").last
    expect(msg.locator(".reply-build-btn")).to_have_text("⚡ Build This")
    expect(msg.locator(".reply-draft-btn")).to_have_text("Save as Draft")

    fake_plan = LeadDevPlan(status="ready", work_orders=[
        WorkOrder(id="WO-S1", title="CSV API", goal="Export endpoint", target_files=["api.py"]),
        WorkOrder(id="WO-S2", title="CSV UI", goal="Export button", target_files=["app.js"]),
    ])
    monkeypatch.setattr("factory.lead_dev.plan_spec", lambda *_a, **_k: fake_plan)

    with page.expect_response(lambda r: r.url.endswith("/api/scroll/build-reply") and r.request.method == "POST") as q_resp:
        msg.locator(".reply-build-btn").click()
    assert q_resp.value.status == 200
    queued_id = q_resp.value.json()["order_id"]
    expect(msg.locator(".reply-build-pill")).to_have_text(f"Queued {queued_id}")
    expect(scroll.locator("#scroll-toast")).to_contain_text(queued_id)
    assert any(o.id == queued_id for o in list_orders(ui_session.board_root, "queue"))

    with page.expect_response(lambda r: r.url.endswith("/api/scroll/build-reply") and r.request.method == "POST") as d_resp:
        msg.locator(".reply-draft-btn").click()
    assert d_resp.value.status == 200
    draft_id = d_resp.value.json()["order_id"]
    expect(msg.locator(".reply-build-pill")).to_have_text(f"Drafted {draft_id}")
    assert any(o.id == draft_id for o in list_orders(ui_session.board_root, "draft"))

    verify_invisible_rails_handoff_ui(ui_session, monkeypatch)
    ui_session.check()
