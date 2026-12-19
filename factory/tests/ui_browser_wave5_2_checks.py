"""Playwright browser assertions for Wave 5.2/5.3 Auto-Merge toggle, Merge to main + 409 lock, and queue badges."""

from __future__ import annotations

import json

import pytest
from playwright.sync_api import expect

from factory.board import list_orders
from factory.lead_dev import LeadDevPlan
from factory.schemas import WorkOrder
from factory.tests.ui_browser_harness import UiSession


def verify_wave5_2_ui(ui_session: UiSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Auto-Merge: ON/OFF (34px parity), Merge to main + 409 lock, queue badges, and Preview Queue Change."""
    page = ui_session.page
    scroll = page.frame_locator("#frame-scroll")
    cauldron = page.frame_locator("#frame-cauldron")
    board = ui_session.board_root

    # Seed blocked + JIT queued orders + a complete order on busy alpha project
    for stage in ("in_progress", "failed", "queue", "complete"):
        (board / stage).mkdir(parents=True, exist_ok=True)
    (board / "complete" / "WO-ALPHA-DONE.json").write_text(
        WorkOrder(id="WO-ALPHA-DONE", title="Alpha Complete", project="alpha", goal="Ship", status="complete").model_dump_json(indent=2),
        encoding="utf-8",
    )
    (board / "in_progress" / "WO-RUN-A.json").write_text(
        WorkOrder(id="WO-RUN-A", title="Alpha Active", project="alpha", goal="Run", status="in_progress").model_dump_json(indent=2),
        encoding="utf-8",
    )
    (board / "queue" / "WO-WAIT-A.json").write_text(
        WorkOrder(
            id="WO-WAIT-A", title="Alpha Queued JIT", project="alpha", goal="Next",
            raw_request="Next", pending_slice=True, status="queue",
        ).model_dump_json(indent=2),
        encoding="utf-8",
    )
    (board / "failed" / "WO-FAIL-B.json").write_text(
        WorkOrder(id="WO-FAIL-B", title="Beta Failed", project="beta", goal="Broken", status="failed").model_dump_json(indent=2),
        encoding="utf-8",
    )
    (board / "queue" / "WO-PARK-B.json").write_text(
        WorkOrder(id="WO-PARK-B", title="Beta Parked", project="beta", goal="Wait", status="queue").model_dump_json(indent=2),
        encoding="utf-8",
    )

    # 1) Cauldron Auto-Merge toggle & 34px sub-header height parity with Scroll
    scroll_hud_h = scroll.locator("header.hud").evaluate("el => Math.round(el.getBoundingClientRect().height)")
    page.locator('button.tab[data-tab="cauldron"]').click()
    cauldron_hud_h = cauldron.locator("header.hud").evaluate("el => Math.round(el.getBoundingClientRect().height)")
    assert scroll_hud_h == cauldron_hud_h == 34

    auto_btn = cauldron.locator("#auto-save-btn")
    expect(auto_btn).to_be_visible()
    expect(auto_btn).to_have_text("Auto-Merge: ON")
    with page.expect_response(lambda r: r.url.endswith("/api/auto-checkpoint") and r.request.method == "POST") as off_resp:
        auto_btn.click()
    assert off_resp.value.status == 200
    expect(auto_btn).to_have_text("Auto-Merge: OFF")
    assert json.loads((board / "meta" / "auto_checkpoint.json").read_text(encoding="utf-8"))["enabled"] is False

    with page.expect_response(lambda r: r.url.endswith("/api/auto-checkpoint") and r.request.method == "POST") as on_resp:
        auto_btn.click()
    assert on_resp.value.status == 200
    expect(auto_btn).to_have_text("Auto-Merge: ON")
    assert json.loads((board / "meta" / "auto_checkpoint.json").read_text(encoding="utf-8"))["enabled"] is True

    # 1b) COMPLETE card & modal show "Merge to main" and surface 409 Conflict cleanly when same project is active
    alpha_done = cauldron.locator('#col-complete .wo-card[data-order-id="WO-ALPHA-DONE"]')
    expect(alpha_done).to_be_visible(timeout=6000)
    merge_card_btn = alpha_done.locator('button:has-text("Merge to main")')
    expect(merge_card_btn).to_be_visible()
    dialogs: list[str] = []
    page.once("dialog", lambda d: (dialogs.append(d.message), d.accept()))
    with (
        page.expect_event("dialog"),
        page.expect_response(lambda r: r.url.endswith("/api/merge-order") and r.request.method == "POST") as conflict_resp,
    ):
        merge_card_btn.click()
    assert conflict_resp.value.status == 409
    assert dialogs and "WO-RUN-A" in dialogs[0]
    ui_session.errors[:] = [e for e in ui_session.errors if "409 (Conflict)" not in e]
    expect(alpha_done).to_be_visible()
    expect(merge_card_btn).to_have_text("Merge to main")

    alpha_done.click()
    expect(cauldron.locator("#stats-dialog")).to_be_visible()
    expect(cauldron.locator("#merge-order-btn")).to_be_visible()
    expect(cauldron.locator("#merge-order-btn")).to_have_text("Merge to main")
    cauldron.locator("#close-dialog-btn").click()
    expect(cauldron.locator("#stats-dialog")).to_be_hidden()

    # 2) Queued card pills: Waiting on WO-..., Paused · WO-... Failed, and Pending Slice (JIT)
    wait_card = cauldron.locator('#col-queue .wo-card[data-order-id="WO-WAIT-A"]')
    expect(wait_card).to_be_visible(timeout=6000)
    expect(wait_card.locator(".wo-queue-pill.blocked-wait")).to_have_text("Waiting on WO-RUN-A")
    expect(wait_card.locator(".wo-queue-pill.jit-pending")).to_have_text("Pending Slice (JIT)")

    park_card = cauldron.locator('#col-queue .wo-card[data-order-id="WO-PARK-B"]')
    expect(park_card).to_be_visible(timeout=6000)
    expect(park_card.locator(".wo-queue-pill.blocked-failed")).to_have_text("Paused · WO-FAIL-B Failed")

    # 3) Live Preview: ⚡ Queue Change button routes straight to queue/ (and JIT-queues when busy)
    monkeypatch.setattr(
        "factory.lead_dev.plan_spec",
        lambda *_a, **_k: LeadDevPlan(
            status="ready",
            work_orders=[WorkOrder(id="WO-P1", title="Tweak", goal="Tweak", target_files=["hello.py"])],
        ),
    )
    page.goto(f"{ui_session.url}/preview?project=demo-app", wait_until="networkidle")
    page.locator("#general-comment-btn").click()
    expect(page.locator("#comment-popover")).to_be_visible()
    q_btn = page.locator("#quick-fix-btn")
    expect(q_btn).to_have_text("⚡ Queue Change")

    page.locator("#comment-text").fill("Add colorized output")
    with page.expect_response(lambda r: r.url.endswith("/api/scroll/stamp") and r.request.method == "POST") as p1:
        q_btn.click()
    assert p1.value.status == 200 and p1.value.json()["queued"] is True
    first_id = p1.value.json()["order_id"]
    expect(page.locator("#pop-status")).to_contain_text("Cauldron Queue")
    assert any(o.id == first_id for o in list_orders(board, "queue"))

    # Second quick tweak on same project queues as Pending Slice (JIT) immediately
    page.locator("#general-comment-btn").click()
    page.locator("#comment-text").fill("Add quiet flag")
    with page.expect_response(lambda r: r.url.endswith("/api/scroll/stamp") and r.request.method == "POST") as p2:
        q_btn.click()
    assert p2.value.status == 200 and p2.value.json()["pending_slice"] is True and p2.value.json()["queued"] is True
    expect(page.locator("#pop-status")).to_contain_text("(JIT)")
    ui_session.check()
