"""Browser assertions for Cauldron Pause: ON highlight and concise slice tooltips."""

from __future__ import annotations

import re
import time

from playwright.sync_api import Locator, expect

from factory.schemas import WorkOrder, WorkOrderSlice
from factory.tests.ui_browser_harness import UiSession
from factory.ui_state import track_slicing_job

_GIANT_WO_GOAL = "GIANT_PARENT_PROMPT " + ("detailed requirements " * 25)
_GIANT_SLICE_GOAL = "GIANT_SLICE_PROMPT " + ("verbose slice prompt " * 25)


def _assert_paused_neon_style(btn: Locator) -> None:
    style = btn.evaluate(
        "el => { const s = getComputedStyle(el); return {"
        " bg: s.backgroundColor, border: s.borderTopColor, color: s.color,"
        " weight: s.fontWeight, shadow: s.boxShadow, anim: s.animationName }; }"
    )
    assert style["bg"] == "rgb(255, 77, 0)", style
    assert style["border"] == "rgb(255, 77, 0)", style
    assert style["color"] == "rgb(255, 255, 255)", style
    assert style["weight"] in ("700", "bold"), style
    assert style["shadow"] != "none" and "255, 77, 0" in style["shadow"], style
    assert style["anim"] == "cauldron-pause-pulse", style


def verify_cauldron_polish(ui_session: UiSession) -> None:
    """Assert neon .is-paused styling in Light/Dark modes and concise slice tooltips."""
    wo3 = WorkOrder(
        id="WO-003", title="Sliced Polish Check", project="alpha", goal=_GIANT_WO_GOAL,
        slices=[
            WorkOrderSlice(id="WO-003-S1", title="Setup Core", goal=_GIANT_SLICE_GOAL, target_files=["app.py", "utils.py"], status="complete", tokens=1500),
            WorkOrderSlice(id="WO-003-S2", title="Add Docs", goal=_GIANT_SLICE_GOAL, target_files=[], status="pending", tokens=0),
        ],
        active_seconds=12.0,
    )
    (ui_session.board_root / "drafts" / "WO-003.json").write_text(wo3.model_dump_json(indent=2), encoding="utf-8")

    page = ui_session.page
    page.locator('button.tab[data-tab="cauldron"]').click()
    cauldron = page.frame_locator("#frame-cauldron")

    pause_btn = page.locator("#hero-loop-btn")
    expect(cauldron.locator("#hero-loop-btn")).to_have_count(0)
    expect(pause_btn).to_have_text("Pause: OFF")
    expect(pause_btn).not_to_have_class("is-paused")

    pause_btn.click()
    expect(pause_btn).to_have_text("Pause: ON")
    expect(pause_btn).to_have_class("btn active is-paused")
    page.mouse.move(0, 0)
    initial_theme = cauldron.locator("html").get_attribute("data-theme")
    _assert_paused_neon_style(pause_btn)

    other_theme = "dark" if initial_theme == "light" else "light"
    page.locator("#shell-theme-btn").click()
    expect(cauldron.locator("html")).to_have_attribute("data-theme", other_theme)
    expect(page.locator("html")).to_have_attribute("data-theme", other_theme)
    _assert_paused_neon_style(pause_btn)

    # Persists across tab switch and full page reload
    page.reload()
    expect(page.locator("#hero-loop-btn")).to_have_text("Pause: ON")
    expect(page.locator("#hero-loop-btn")).to_have_class("btn active is-paused")
    expect(page.locator("#shell-worker-badge")).to_have_text("Worker: N/A")
    page.locator('button.tab[data-tab="cauldron"]').click()
    cauldron = page.frame_locator("#frame-cauldron")

    page.locator("#hero-loop-btn").click()
    expect(page.locator("#hero-loop-btn")).to_have_text("Pause: OFF")
    assert "is-paused" not in (page.locator("#hero-loop-btn").get_attribute("class") or "")

    card = cauldron.locator("#col-draft .wo-card", has_text="WO-003")
    expect(card).to_be_visible()
    assert card.get_attribute("title") is None
    assert card.locator(".wo-goal").get_attribute("title") is None

    slices = card.locator(".wo-slice")
    expect(slices).to_have_count(2)
    tip0 = "1/2 · Setup Core | Files: app.py, utils.py | Status: complete (1.5k tok)"
    tip1 = "2/2 · Add Docs | Files: none | Status: pending (0 tok)"
    expect(slices.nth(0)).to_have_attribute("title", tip0)
    expect(slices.nth(1)).to_have_attribute("title", tip1)
    for idx in (0, 1):
        tip = slices.nth(idx).get_attribute("title") or ""
        assert "\n" not in tip and "GIANT_SLICE_PROMPT" not in tip

    card.click()
    expect(cauldron.locator("#stats-dialog")).to_be_visible()
    cauldron.locator("#tab-spec-btn").click()
    expect(cauldron.locator("#dialog-spec-body")).to_contain_text("GIANT_PARENT_PROMPT")
    # Click outside on backdrop to close stats-dialog
    cauldron.locator("#stats-dialog").evaluate(
        "dlg => dlg.dispatchEvent(new MouseEvent('click', { bubbles: true, clientX: 2, clientY: 2 }))"
    )
    expect(cauldron.locator("#stats-dialog")).to_be_hidden()

    # Verify paused/frozen timer pills on draft and complete cards
    draft_timer = card.locator(".wo-timer.frozen")
    expect(draft_timer).to_have_text("⏱ 00:12")
    assert draft_timer.get_attribute("data-active-since") is None
    complete_timer = cauldron.locator("#col-complete .wo-card", has_text="WO-002").locator(".wo-timer.frozen")
    expect(complete_timer).to_contain_text("⏱ ")
    assert complete_timer.get_attribute("data-active-since") is None

    _verify_no_active_stamp_and_slicing_queue(ui_session)
    _verify_modal_reasoning_tab_and_metadata(ui_session)
    ui_session.check()


def _verify_no_active_stamp_and_slicing_queue(ui_session: UiSession) -> None:
    cauldron = ui_session.page.frame_locator("#frame-cauldron")
    wo4 = WorkOrder(
        id="WO-004", title="Live Active WO", project="alpha", goal="Code feature",
        status="in_progress", active_seconds=15.0, active_since=time.time() - 5.0,
    )
    in_prog = ui_session.board_root / "in_progress"
    in_prog.mkdir(parents=True, exist_ok=True)
    (in_prog / "WO-004.json").write_text(wo4.model_dump_json(indent=2), encoding="utf-8")

    active_card = cauldron.locator("#col-in-progress .wo-card", has_text="WO-004")
    expect(active_card).to_be_visible(timeout=6000)
    expect(active_card.locator(".wo-timer.ticking")).to_contain_text("⏱ ")
    assert active_card.locator(".wo-timer.ticking").get_attribute("data-active-since") is not None
    expect(cauldron.locator("#selected-order-label")).to_be_hidden()
    expect(cauldron.locator("#selected-order-label")).to_have_text("")
    expect(cauldron.locator("#clear-inspect-btn")).to_be_hidden()

    expect(cauldron.locator("#slicing-label")).to_be_hidden()
    expect(cauldron.locator("#col-slicing")).to_be_hidden()
    with track_slicing_job("Live Spec Slicing", "alpha"):
        expect(ui_session.page.locator("#shell-worker-badge")).to_have_text("Worker: Lead Dev · Slicing alpha", timeout=6000)
        expect(cauldron.locator("#slicing-label")).to_be_visible(timeout=6000)
        expect(cauldron.locator("#slicing-label")).to_have_text("Actively Slicing")
        slicing_card = cauldron.locator("#col-slicing .slicing-card")
        expect(slicing_card).to_be_visible(timeout=6000)
        expect(slicing_card).to_contain_text("SLICING")
        expect(slicing_card).to_contain_text("Live Spec Slicing")
        expect(slicing_card).to_contain_text("alpha")
        expect(slicing_card.locator(".wo-timer.ticking")).to_contain_text("⏱ ")
        anim = slicing_card.evaluate("el => getComputedStyle(el).animationName")
        assert anim == "cauldron-slicing-pulse", anim

    expect(ui_session.page.locator("#shell-worker-badge")).to_have_text("Worker: Coder · WO-004", timeout=6000)
    expect(cauldron.locator("#slicing-label")).to_be_hidden(timeout=6000)
    expect(cauldron.locator("#col-slicing")).to_be_hidden(timeout=6000)


def _verify_modal_reasoning_tab_and_metadata(ui_session: UiSession) -> None:
    cauldron = ui_session.page.frame_locator("#frame-cauldron")
    cauldron.locator("#col-complete .wo-card", has_text="WO-002").click()
    expect(cauldron.locator("#stats-dialog")).to_be_visible()
    cauldron.locator("#tab-reasoning-btn").click()

    pane = cauldron.locator("#dialog-reasoning-body")
    expect(pane).to_be_visible()
    for hidden_id in ("#dialog-review-pane", "#dialog-body", "#dialog-spec-body"):
        expect(cauldron.locator(hidden_id)).to_be_hidden()

    entries = pane.locator(".log-entry")
    expect(entries).to_have_count(3)
    ts_re = re.compile(r"^[A-Z][a-z]{2} \d{1,2}, \d{2}:\d{2}:\d{2}$")

    for idx, tok_text in ((0, "3.8k tok"), (1, "450 tok")):
        row = entries.nth(idx)
        expect(row.locator(".log-slice")).to_have_text("Slice 2/6 · runner.js")
        expect(row.locator(".log-tokens")).to_have_text(tok_text)
        expect(row.locator(".log-time")).to_have_text(ts_re)
    expect(entries.nth(0)).to_contain_text("Implemented beta feature")

    legacy_row = entries.nth(2)
    expect(legacy_row.locator(".log-time")).to_have_text(ts_re)
    expect(legacy_row.locator(".log-slice")).to_have_count(0)
    expect(legacy_row.locator(".log-tokens")).to_have_count(0)
    expect(legacy_row).to_contain_text("Older log entry without slice or tokens")

    cauldron.locator("#close-dialog-btn").click()
    expect(cauldron.locator("#stats-dialog")).to_be_hidden()
    live_row = cauldron.locator("#reasoning-log .log-entry").nth(0)
    expect(live_row.locator(".log-slice")).to_have_text("Slice 2/6 · runner.js")
    expect(live_row.locator(".log-tokens")).to_have_text("3.8k tok")
    expect(live_row.locator(".log-time")).to_have_text(ts_re)
