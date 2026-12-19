"""Playwright browser assertions for Wave 6.4a: Park, Delete confirm, and Per-Worker Failover UI."""

from __future__ import annotations

import json
from typing import Any

from playwright.sync_api import Locator, expect

from factory.board import stage_dir
from factory.schemas import WorkOrder, WorkOrderSlice
from factory.tests.ui_browser_harness import UiSession


def _seed_board_cards(ui_session: UiSession) -> None:
    board = ui_session.board_root
    cards = [
        WorkOrder(
            id="WO-RUN-1", title="Active Run", project="alpha", goal="Slice 2 active", status="in_progress",
            slices=[
                WorkOrderSlice(id="WO-RUN-1-S1", title="Done Slice", goal="Done", status="complete", tokens=400),
                WorkOrderSlice(id="WO-RUN-1-S2", title="Live Slice", goal="Live", status="in_progress", tokens=150),
            ],
        ),
        WorkOrder(id="WO-REV-1", title="In Review", project="alpha", goal="Review me", status="review"),
        WorkOrder(id="WO-FAIL-1", title="Failed Card", project="alpha", goal="Fix me", status="failed"),
        WorkOrder(id="WO-Q-1", title="Queued Card", project="alpha", goal="Wait", status="queue"),
        WorkOrder(id="WO-SAV-1", title="Merged Card", project="alpha", goal="Shipped", status="saved", checkpoint_commit="abc1234"),
    ]
    for wo in cards:
        d = stage_dir(board, wo.status)
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{wo.id}.json").write_text(wo.model_dump_json(indent=2), encoding="utf-8")


def _assert_popover_readable(pop: Locator) -> None:
    box = pop.bounding_box()
    assert box is not None and box["width"] >= 220 and box["height"] >= 140, box
    styles = pop.evaluate(
        "el => { const s = getComputedStyle(el); return { bg: s.backgroundColor, color: s.color }; }"
    )
    assert styles["bg"] != styles["color"], styles


def verify_wave6_4a_park_delete_and_failover(ui_session: UiSession) -> None:
    """Verify Revert removal, ↩ Park preservation, Delete confirm, and ↳ failover popover (Dark & Light)."""
    _seed_board_cards(ui_session)
    page = ui_session.page
    page.locator('button.tab[data-tab="cauldron"]').click()
    cauldron = page.frame_locator("#frame-cauldron")

    # 34px sub-header parity preserved
    cauldron_h = cauldron.locator("header.hud").evaluate("el => Math.round(el.getBoundingClientRect().height)")
    assert cauldron_h == 34, cauldron_h

    # Verify zero red Revert buttons on ANY board card, while Merged History keeps ↺ Revert to Commit
    expect(cauldron.locator("#col-in-progress .wo-card", has_text="WO-RUN-1")).to_be_visible(timeout=6000)
    expect(cauldron.locator("#col-review .wo-card", has_text="WO-REV-1")).to_be_visible()
    expect(cauldron.locator("#col-failed .wo-card", has_text="WO-FAIL-1")).to_be_visible()
    expect(cauldron.locator("#col-queue .wo-card", has_text="WO-Q-1")).to_be_visible()
    for col in ("#col-draft", "#col-queue", "#col-in-progress", "#col-review", "#col-complete", "#col-failed"):
        expect(cauldron.locator(f'{col} button:has-text("Revert")')).to_have_count(0)
    expect(cauldron.locator('#saved-tbody tr[data-order-id="WO-SAV-1"] button:has-text("↺ Revert to Commit")')).to_be_visible()

    # ↩ Park visible on in_progress, review, failed; clicking it preserves completed slices
    for col, oid in (("#col-in-progress", "WO-RUN-1"), ("#col-review", "WO-REV-1"), ("#col-failed", "WO-FAIL-1")):
        expect(cauldron.locator(f"{col} .wo-card", has_text=oid).locator('button:has-text("↩ Park")')).to_be_visible()
    with page.expect_response(lambda r: r.url.endswith("/api/park-order") and r.request.method == "POST") as park_resp:
        cauldron.locator("#col-in-progress .wo-card", has_text="WO-RUN-1").locator('button:has-text("↩ Park")').click()
    assert park_resp.value.status == 200
    expect(cauldron.locator("#col-draft .wo-card", has_text="WO-RUN-1")).to_be_visible(timeout=6000)
    parked = WorkOrder.model_validate_json((stage_dir(ui_session.board_root, "draft") / "WO-RUN-1.json").read_text(encoding="utf-8"))
    assert [s.status for s in parked.slices] == ["complete", "pending"]

    # Delete on Draft requires confirmation dialog
    seen_dialogs: list[str] = []
    allow = {"ok": False}

    def _on_dialog(dialog: Any) -> None:
        seen_dialogs.append(dialog.message)
        dialog.accept() if allow["ok"] else dialog.dismiss()

    page.on("dialog", _on_dialog)
    try:
        cauldron.locator("#col-draft .wo-card", has_text="WO-RUN-1").locator('button:has-text("Delete")').click()
        assert len(seen_dialogs) == 1 and "Are you sure you want to delete WO-RUN-1?" in seen_dialogs[0]
        expect(cauldron.locator("#col-draft .wo-card", has_text="WO-RUN-1")).to_be_visible()
        allow["ok"] = True
        cauldron.locator("#col-draft .wo-card", has_text="WO-RUN-1").locator('button:has-text("Delete")').click()
        expect(cauldron.locator("#col-draft .wo-card", has_text="WO-RUN-1")).to_have_count(0, timeout=6000)
    finally:
        page.remove_listener("dialog", _on_dialog)

    # Per-worker ↳ failover popover: open, configure Fallback 1 + Fallback 2 + local checkbox, verify badge in Dark & Light
    for btn_id in ("#failover-btn-lead-dev", "#failover-btn-coder", "#failover-btn-reviewer"):
        expect(cauldron.locator(btn_id)).to_be_visible()
        expect(cauldron.locator(btn_id)).to_have_text("↳")

    rev_btn = cauldron.locator("#failover-btn-reviewer")
    rev_btn.click()
    pop = cauldron.locator("#failover-popover")
    expect(pop).to_be_visible()
    _assert_popover_readable(pop)

    with page.expect_response(lambda r: r.url.endswith("/api/failover") and r.request.method == "POST") as r1:
        pop.locator("#failover-fb-1").select_option("cloud-reviewer-alt")
    assert r1.value.status == 200
    expect(rev_btn).to_have_text("↳ 1")

    with page.expect_response(lambda r: r.url.endswith("/api/failover") and r.request.method == "POST") as r2:
        pop.locator("#failover-fb-2").select_option("local-qwen-27b")
    assert r2.value.status == 200
    expect(rev_btn).to_have_text("↳ 2")

    with page.expect_response(lambda r: r.url.endswith("/api/failover") and r.request.method == "POST") as r3:
        pop.locator("#failover-use-local").check()
    assert r3.value.status == 200
    expect(rev_btn).to_have_text("↳ 2+L")
    saved = json.loads((ui_session.board_root / "meta" / "failover.json").read_text(encoding="utf-8"))
    assert saved["reviewer"]["fallbacks"] == ["cloud-reviewer-alt", "local-qwen-27b"]
    assert saved["reviewer"]["use_local_fallback"] is True

    # Toggle global theme (Light <-> Dark) and verify popover stays readable in the other theme
    page.locator("#shell-theme-btn").click()
    expect(pop).to_be_visible()
    _assert_popover_readable(pop)
    cauldron.locator("#failover-close-btn").click()
    expect(pop).to_be_hidden()

    # Configure local-only on Coder -> badge displays ↳ L
    coder_btn = cauldron.locator("#failover-btn-coder")
    coder_btn.click()
    expect(pop).to_be_visible()
    with page.expect_response(lambda r: r.url.endswith("/api/failover") and r.request.method == "POST") as r4:
        pop.locator("#failover-use-local").check()
    assert r4.value.status == 200
    expect(coder_btn).to_have_text("↳ L")
    cauldron.locator("#failover-close-btn").click()
    expect(pop).to_be_hidden()
    ui_session.check()
