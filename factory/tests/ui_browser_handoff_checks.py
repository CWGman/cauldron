"""Playwright browser assertions for unified Roadmap Completed history and Save Checkpoint Handoff Cards."""

from __future__ import annotations

import pytest
from playwright.sync_api import expect

from factory.board import list_orders, move_order
from factory.lead_dev import LeadDevPlan
from factory.schemas import WorkOrder
from factory.tests.ui_browser_harness import UiSession


def _llm_reply(content: str):
    return lambda *_a, **_k: {"content": content, "prompt_tokens": 16, "completion_tokens": 10, "latency_s": 0.05, "tps": 160.0}


def verify_invisible_rails_handoff_ui(ui_session: UiSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Checkpoint Save -> Handoff Card chips and Roadmap Completed (M) read-only history."""
    page = ui_session.page
    scroll = page.frame_locator("#frame-scroll")
    cauldron = page.frame_locator("#frame-cauldron")

    # 1) Create a fresh project & chat, add a future milestone to Roadmap popover
    page.once("dialog", lambda d: d.accept("rails-app"))
    scroll.locator("#new-proj-btn").click()
    proj_row = scroll.locator("#projects-list .list-row", has_text="rails-app")
    proj_row.hover()
    proj_row.locator('button[title="New chat in rails-app"]').click()

    scroll.locator("#roadmap-btn").click()
    scroll.locator("#bp-roadmap-title").fill("Analytics Dashboard")
    scroll.locator("#bp-roadmap-summary-input").fill("Charts and CSV export")
    scroll.locator("#bp-roadmap-add-btn").click()
    expect(scroll.locator("#roadmap-btn")).to_have_text("Roadmap (1) ▴")
    expect(scroll.locator("#bp-completed-summary")).to_have_text("Completed (0)")
    scroll.locator("#rm-close-btn").click()
    expect(scroll.locator("#roadmap-popover")).to_be_hidden()

    # 2) Chat in Scroll and click ⚡ Build This directly on the assistant reply
    monkeypatch.setattr("factory.scroll.call_llm", _llm_reply("Core tracker design ready to build."))
    scroll.locator("#prompt-input").fill("Design the core tracker")
    scroll.locator("#send-btn").click()
    reply = scroll.locator("#chat-feed .msg.assistant").last
    expect(reply).to_contain_text("Core tracker design ready to build.")

    fake_plan = LeadDevPlan(status="ready", work_orders=[
        WorkOrder(id="WO-R1", title="Core model", goal="Model", target_files=["model.py"]),
        WorkOrder(id="WO-R2", title="CLI runner", goal="Runner", target_files=["cli.py"]),
    ])
    monkeypatch.setattr("factory.lead_dev.plan_spec", lambda *_a, **_k: fake_plan)
    with page.expect_response(lambda r: r.url.endswith("/api/scroll/build-reply") and r.request.method == "POST") as b_resp:
        reply.locator(".reply-build-btn").click()
    assert b_resp.value.status == 200
    oid = b_resp.value.json()["order_id"]
    assert any(o.id == oid for o in list_orders(ui_session.board_root, "queue"))

    # 3) Move WO to complete and Merge to main in Cauldron
    move_order(ui_session.board_root, oid, "queue", "complete")
    (ui_session.projects_root / "rails-app" / "index.html").write_text("<h1>Rails</h1>\n", encoding="utf-8")
    page.locator('button.tab[data-tab="cauldron"]').click()
    card = cauldron.locator("#col-complete .wo-card", has_text=oid)
    expect(card).to_be_visible()
    with page.expect_response(lambda r: r.url.endswith("/api/merge-order") and r.request.method == "POST") as cp_resp:
        card.locator('button:has-text("Merge to main")').click()
    assert cp_resp.value.status == 200

    # 4) Return to Scroll -> Handoff Card renders updated Roadmap chips + Completed (1) in Roadmap popover
    page.locator('button.tab[data-tab="scroll"]').click()
    handoff = scroll.locator("#chat-feed .handoff-card").last
    expect(handoff).to_be_visible()
    expect(handoff).to_contain_text(f"Phase 1 Merged to main · {oid}")
    expect(handoff).to_contain_text("Core model")
    expect(handoff.locator(".handoff-preview-btn")).to_be_visible()
    expect(handoff.locator('[data-action="plan-upcoming"]')).to_have_text("Plan Next: Analytics Dashboard")
    expect(handoff.locator('[data-action="quick-tweak"]')).to_have_text("Quick Tweak")

    scroll.locator("#roadmap-btn").click()
    expect(scroll.locator("#bp-completed-summary")).to_have_text("Completed (1)")
    scroll.locator("#bp-completed-summary").click()
    expect(scroll.locator("#bp-completed-list")).to_contain_text(oid)
    scroll.locator("#rm-close-btn").click()

    # 5) Test Quick Tweak and Plan Next chips
    handoff.locator('[data-action="quick-tweak"]').click()
    expect(scroll.locator("#prompt-input")).to_have_value("Quick tweak: ")
    expect(scroll.locator("#prompt-input")).to_be_focused()

    monkeypatch.setattr("factory.scroll.call_llm", _llm_reply("Planned Analytics Dashboard behavior."))
    handoff.locator('[data-action="plan-upcoming"]').click()
    expect(scroll.locator("#chat-feed .msg.assistant").last).to_contain_text("Planned Analytics Dashboard behavior.")
    ui_session.check()
