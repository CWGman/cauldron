"""Wave 6.5 Playwright assertions: global theme, Connections modal, Scroll & Cauldron polish."""

from __future__ import annotations

import json

import pytest
from playwright.sync_api import Page, expect

from factory.schemas import WorkOrder
from factory.tests.ui_browser_harness import UiSession


def _assert_global_theme_and_34px_parity(page: Page) -> None:
    scroll = page.frame_locator("#frame-scroll")
    cauldron = page.frame_locator("#frame-cauldron")
    archives = page.frame_locator("#frame-archives")
    for frame in (scroll, cauldron, archives):
        expect(frame.locator("#theme-btn")).to_have_count(0)

    theme_btn = page.locator("#shell-theme-btn")
    expect(theme_btn).to_be_visible()
    for target_theme in ("light", "dark"):
        if page.locator("html").get_attribute("data-theme") != target_theme:
            theme_btn.click()
        for target in (page, scroll, cauldron, archives):
            expect(target.locator("html")).to_have_attribute("data-theme", target_theme)
        for tab_name, frame_id in (("scroll", "#frame-scroll"), ("cauldron", "#frame-cauldron"), ("archives", "#frame-archives")):
            page.locator(f'button.tab[data-tab="{tab_name}"]').click()
            h = page.frame_locator(frame_id).locator("header.hud").evaluate("el => Math.round(el.getBoundingClientRect().height)")
            assert h == 34, (target_theme, tab_name, h)

    # Verify localStorage persistence across reload without theme desync
    theme_btn.click()
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    page.reload(wait_until="networkidle")
    for target in (page, scroll, cauldron, archives):
        expect(target.locator("html")).to_have_attribute("data-theme", "light")
    theme_btn.click()
    for target in (page, scroll, cauldron, archives):
        expect(target.locator("html")).to_have_attribute("data-theme", "dark")


def _assert_connections_modal(ui_session: UiSession, monkeypatch: pytest.MonkeyPatch) -> None:
    page = ui_session.page
    page.locator("#connections-btn").click()
    dlg = page.locator("#connections-dialog")
    expect(dlg).to_be_visible()

    dlg.locator('#conn-presets button[data-preset="gemini"]').click()
    row = dlg.locator("#conn-cloud-list .conn-cloud-row").first
    expect(row).to_be_visible()
    expect(row.locator(".conn-cloud-free-tier")).to_be_checked()
    row.locator(".conn-cloud-key").fill("AIzaSySecretKey9876")
    row.locator(".conn-cloud-free-tier").uncheck()

    monkeypatch.setattr(
        "factory.models.discover_cloud_entries",
        lambda *_a, **_k: [
            {"id": "gemini-2.5-pro", "label": "[Cloud] gemini-2.5-pro", "upstream": "", "scope": "cloud", "provider": "Google AI Studio (Gemini)"}
        ],
    )
    with page.expect_response(lambda r: r.url.endswith("/api/providers") and r.request.method == "POST") as save_resp:
        dlg.locator("#conn-save-btn").click()
    assert save_resp.value.status == 200
    resp_json = save_resp.value.json()
    assert resp_json["cloud"][0]["api_key"] == "••••9876"
    assert resp_json["cloud"][0]["free_tier_only"] is False
    assert "AIzaSySecretKey" not in json.dumps(resp_json)
    expect(row.locator(".conn-cloud-key")).to_have_value("••••9876")
    expect(row.locator(".conn-cloud-free-tier")).not_to_be_checked()

    # Re-save with masked placeholder & re-checked free_tier_only -> raw key stays intact on disk
    row.locator(".conn-cloud-free-tier").check()
    with page.expect_response(lambda r: r.url.endswith("/api/providers") and r.request.method == "POST") as resave_resp:
        dlg.locator("#conn-save-btn").click()
    assert resave_resp.value.status == 200
    stored = json.loads((ui_session.board_root / "meta" / "providers.json").read_text(encoding="utf-8"))
    assert stored["cloud"][0]["api_key"] == "AIzaSySecretKey9876"
    assert stored["cloud"][0]["free_tier_only"] is True

    with page.expect_response(lambda r: r.url.endswith("/api/models/refresh") and r.request.method == "POST") as ref_resp:
        dlg.locator("#conn-refresh-btn").click()
    assert ref_resp.value.status == 200
    expect(dlg.locator("#conn-status")).to_contain_text("Discovered")
    dlg.locator("#conn-close-btn").click()
    expect(dlg).to_be_hidden()

    scroll = page.frame_locator("#frame-scroll")
    expect(scroll.locator('#model-select option[value="gemini-2.5-pro"]')).to_be_attached(timeout=6000)


def _assert_scroll_polish(page: Page) -> None:
    page.locator('button.tab[data-tab="scroll"]').click()
    scroll = page.frame_locator("#frame-scroll")

    # Unified rounded composer card with pill toggles & bottom-right actions
    card = scroll.locator(".composer.composer-card")
    expect(card).to_be_visible()
    radius = card.evaluate("el => parseFloat(getComputedStyle(el).borderTopLeftRadius)")
    assert radius >= 10, radius
    expect(card.locator(".toggle-pill")).to_have_count(2)
    expect(card.locator(".composer-actions #attach-file-btn")).to_be_visible()
    expect(card.locator(".composer-actions #send-btn")).to_be_visible()

    # Deterministic project color dot on demo-app in Scroll sidebar
    demo_row = scroll.locator('#projects-list .list-row[data-project-slug="demo-app"]')
    expect(demo_row).to_be_visible()
    dot = demo_row.locator(".proj-dot")
    expect(dot).to_be_visible()
    dot_bg = dot.evaluate("el => getComputedStyle(el).backgroundColor")
    assert dot_bg not in ("", "rgba(0, 0, 0, 0)", "transparent"), dot_bg

    # Empty-state starter chips prefill & focus composer
    chips = scroll.locator("#chat-feed .starter-chip")
    assert chips.count() >= 3
    chips.first.click()
    expect(scroll.locator("#prompt-input")).not_to_have_value("")


def _assert_cauldron_polish(ui_session: UiSession) -> None:
    page = ui_session.page
    saved_dir = ui_session.board_root / "saved"
    saved_dir.mkdir(parents=True, exist_ok=True)
    wo = WorkOrder(id="WO-HIST-65", title="History Hover Check", project="alpha", goal="Check hover dismiss", status="saved", checkpoint_commit="1234abcd")
    (saved_dir / "WO-HIST-65.json").write_text(wo.model_dump_json(indent=2), encoding="utf-8")

    page.locator('button.tab[data-tab="cauldron"]').click()
    cauldron = page.frame_locator("#frame-cauldron")

    # Intentional dashed empty slots instead of raw "None"
    expect(cauldron.locator("#col-queue .empty-lane")).to_have_text("No active orders")
    expect(cauldron.locator("#col-review .empty-lane")).to_have_text("No active orders")
    expect(cauldron.locator("#col-failed .empty-lane")).to_have_text("No active orders")

    # Sleek single-line telemetry strip + Open Archives button switching tab
    strip = cauldron.locator(".overall-strip")
    expect(strip).to_be_visible()
    expect(cauldron.locator("#overall-toggle-btn")).to_have_count(0)
    strip_h = strip.evaluate("el => el.getBoundingClientRect().height")
    assert strip_h <= 64, strip_h

    # Hover-only dismiss button on Merged History row with exact tooltip
    hist_row = cauldron.locator('#saved-tbody tr[data-order-id="WO-HIST-65"]')
    expect(hist_row).to_be_visible(timeout=6000)
    dismiss = hist_row.locator(".history-dismiss-btn")
    expect(dismiss).to_have_attribute("title", "Remove entry from history list (does not alter Git)")
    page.mouse.move(0, 0)
    assert float(dismiss.evaluate("el => getComputedStyle(el).opacity")) == 0.0
    hist_row.hover()
    expect(dismiss).to_have_css("opacity", "1")

    cauldron.locator("#open-archives-btn").click()
    expect(page.locator("#frame-archives")).to_be_visible()
    assert page.url.endswith("#archives")


def verify_wave6_5_modularity_and_ui_polish(ui_session: UiSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Wave 6.5 global theme, dynamic node badge, Connections modal, Scroll & Cauldron polish."""
    page = ui_session.page
    monkeypatch.setenv("CAULDRON_NODE_NAME", "forge-node-7")
    monkeypatch.setenv("INFERENCE_HEALTH_URL", "http://127.0.0.1:8080/health")
    monkeypatch.setattr("factory.ui_state.is_llama_healthy", lambda *_a, **_k: True)
    expect(page.locator("#shell-bodybox-badge")).to_contain_text("forge-node-7: Online", timeout=6000)
    assert "body-box" not in (page.locator("#shell-bodybox-badge").text_content() or "").lower()

    _assert_global_theme_and_34px_parity(page)
    _assert_connections_modal(ui_session, monkeypatch)
    _assert_scroll_polish(page)
    _assert_cauldron_polish(ui_session)
    ui_session.check()
