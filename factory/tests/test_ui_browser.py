"""Deterministic offline Playwright browser smoke tests for Scroll & Cauldron UI."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Browser, expect

from factory.tests import ui_browser_checkpoints_cleanup_checks as cp_cleanup
from factory.tests import ui_browser_reset_and_spec_checks as reset_spec_checks
from factory.tests import ui_browser_scroll_checks as scroll_checks
from factory.tests import ui_browser_wave3_checks as wave3_checks
from factory.tests import ui_browser_wave6_4a_checks as wave6_4a
from factory.tests import ui_browser_wave6_4b_checks as wave6_4b
from factory.tests import ui_browser_wave6_5_checks as wave6_5
from factory.tests import ui_browser_wave6_7_checks as wave6_7
from factory.tests.ui_browser_blueprint_checks import verify_blueprint_ui
from factory.tests.ui_browser_cauldron_checks import verify_cauldron_polish
from factory.tests.ui_browser_file_tree_checks import verify_file_tree_polish
from factory.tests.ui_browser_harness import UiSession, launch_browser, start_ui_session
from factory.tests.ui_browser_preview_checks import verify_preview_adapters_ui
from factory.tests.ui_browser_stamp_checks import verify_send_and_start
from factory.tests.ui_browser_trash_checks import verify_cauldron_trash_drawer
from factory.tests.ui_browser_wave5_2_checks import verify_wave5_2_ui
from factory.tests.ui_browser_wave6_1_checks import verify_wave6_1_pixel_cauldron_polish
from factory.tests.ui_browser_wave6_2_checks import verify_wave6_2_archives_tab
from factory.tests.ui_browser_wave13_checks import (
    verify_wave13_archives_multimodal_and_voice,
)
from factory.tests.ui_browser_workspace_checks import verify_three_section_workspace


@pytest.fixture(scope="module")
def chromium_browser() -> Iterator[Browser]:
    with launch_browser() as browser:
        yield browser

@pytest.fixture()
def ui_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chromium_browser: Browser) -> Iterator[UiSession]:
    with start_ui_session(tmp_path, monkeypatch, chromium_browser) as session:
        yield session

def test_shell_tabs_and_synced_theme(ui_session: UiSession) -> None:
    page = ui_session.page
    scroll = page.frame_locator("#frame-scroll")
    cauldron = page.frame_locator("#frame-cauldron")
    expect(page.locator("#frame-scroll")).to_be_visible()
    expect(page.locator("#frame-cauldron")).to_be_hidden()
    page.locator('button.tab[data-tab="cauldron"]').click()
    expect(page.locator("#frame-cauldron")).to_be_visible()
    expect(page.locator("#frame-scroll")).to_be_hidden()
    assert page.url.endswith("#cauldron")
    page.locator('button.tab[data-tab="scroll"]').click()
    expect(page.locator("#frame-scroll")).to_be_visible()
    assert page.url.endswith("#scroll")

    archives = page.frame_locator("#frame-archives")
    page.locator("#shell-theme-btn").click()
    for target in (page, scroll, cauldron, archives): expect(target.locator("html")).to_have_attribute("data-theme", "light")
    page.locator("#shell-theme-btn").click()
    for target in (page, scroll, cauldron, archives): expect(target.locator("html")).to_have_attribute("data-theme", "dark")
    ui_session.check()


def test_scroll_controls_skills_new_chat_and_file_tree(ui_session: UiSession) -> None:
    page = ui_session.page
    scroll = page.frame_locator("#frame-scroll")

    for cb in (scroll.locator("#web-toggle"), scroll.locator("#rag-toggle")):
        expect(cb).to_be_enabled(); cb.check(); expect(cb).to_be_checked(); cb.uncheck()
    scroll.locator("#skills-btn").click()
    expect(scroll.locator("#skills-menu")).to_be_visible()
    scroll.locator('.skill-item[data-skill="/grill"]').click()
    expect(scroll.locator("#skills-menu")).to_be_hidden()
    expect(scroll.locator("#prompt-input")).to_have_value("/grill ")
    scroll.locator("#prompt-input").fill("/spec build smoke test")
    scroll.locator("#send-btn").click()
    expect(scroll.locator("#chat-feed .msg.assistant")).to_contain_text("Offline spec reply.")
    scroll.locator("#new-chat-btn").click()
    expect(scroll.locator("#chat-feed .empty-hint")).to_be_visible()
    expect(scroll.locator("#context-badge")).to_have_text("Chats · New chat")
    expect(scroll.locator("#chats-list .draft-chat-row")).to_have_text("New chat")
    page.once("dialog", lambda d: d.accept("fresh-notes"))
    scroll.locator("#new-nb-btn").click()
    expect(scroll.locator("#nb-list")).to_contain_text("fresh-notes")
    for btn_id, panel_id in (("#stats-toggle-btn", "#stats-drawer"), ("#modifiers-btn", "#modifiers-popover")):
        scroll.locator(btn_id).click()
        expect(scroll.locator(panel_id)).to_be_visible()
        scroll.locator(btn_id).click()
        expect(scroll.locator(panel_id)).to_be_hidden()

    demo_row = scroll.locator("#projects-list .list-row", has_text="demo-app")
    demo_row.hover()
    demo_row.locator('button[title="New chat in demo-app"]').click()
    expect(scroll.locator("#context-badge")).to_have_text("Project: demo-app · New chat")
    expect(scroll.locator("#projects-list .draft-chat-row")).to_have_text("New chat")
    expect(scroll.locator("#file-tree")).to_contain_text("hello.py")
    scroll.locator("#file-tree .tree-row", has_text="hello.py").click()
    expect(scroll.locator("#preview-body")).to_contain_text("hello from demo-app")
    scroll.locator("#close-preview-btn").click()

    for root_key, expected_name in (("workspace", "README.md"), ("notebooks", "demo-app")):
        resp = page.request.get(f"{ui_session.url}/api/scroll/tree?root={root_key}")
        assert resp.ok and resp.json()["root"] == root_key
        assert any(e["name"] == expected_name for e in resp.json()["entries"])
    ui_session.check()


def test_scroll_header_budget_and_modifiers(ui_session: UiSession, monkeypatch: pytest.MonkeyPatch) -> None: scroll_checks.verify_scroll_header_budget_and_modifiers(ui_session, monkeypatch)
def test_scroll_stamp_fresh_chat_nudge(ui_session: UiSession, monkeypatch: pytest.MonkeyPatch) -> None: scroll_checks.verify_stamp_fresh_chat_nudge(ui_session, monkeypatch)
def test_scroll_send_and_start(ui_session: UiSession, monkeypatch: pytest.MonkeyPatch) -> None: verify_send_and_start(ui_session, monkeypatch)
def test_scroll_project_reset_and_spec_mode_badge(ui_session: UiSession, monkeypatch: pytest.MonkeyPatch) -> None:
    reset_spec_checks.verify_project_reset_button(ui_session); reset_spec_checks.verify_stamp_spec_mode_badge(ui_session, monkeypatch)
def test_scroll_file_tree_polish(ui_session: UiSession) -> None: verify_file_tree_polish(ui_session)
def test_scroll_three_section_workspace(ui_session: UiSession, monkeypatch: pytest.MonkeyPatch) -> None: verify_three_section_workspace(ui_session, monkeypatch)
def test_scroll_adaptive_blueprint(ui_session: UiSession, monkeypatch: pytest.MonkeyPatch) -> None: verify_blueprint_ui(ui_session, monkeypatch)
def test_preview_adapters_ui(ui_session: UiSession) -> None: verify_preview_adapters_ui(ui_session)
def test_cauldron_pause_highlight_and_tooltips(ui_session: UiSession) -> None: verify_cauldron_polish(ui_session)
def test_cauldron_trash_drawer(ui_session: UiSession) -> None: verify_cauldron_trash_drawer(ui_session)
def test_checkpoints_and_project_cleanup(ui_session: UiSession) -> None: cp_cleanup.verify_checkpoints_and_project_cleanup(ui_session)
def test_wave3_workflow_ux(ui_session: UiSession, monkeypatch: pytest.MonkeyPatch) -> None: wave3_checks.verify_wave3_workflow_ux(ui_session, monkeypatch)
def test_wave5_2_serial_jit_autocheckpoint(ui_session: UiSession, monkeypatch: pytest.MonkeyPatch) -> None: verify_wave5_2_ui(ui_session, monkeypatch)
def test_wave6_1_pixel_cauldron_polish(ui_session: UiSession) -> None: verify_wave6_1_pixel_cauldron_polish(ui_session)
def test_wave6_2_archives_tab(ui_session: UiSession) -> None: verify_wave6_2_archives_tab(ui_session)
def test_wave6_4a_park_delete_and_failover(ui_session: UiSession) -> None: wave6_4a.verify_wave6_4a_park_delete_and_failover(ui_session)
def test_wave6_4b_archives_analytics(ui_session: UiSession) -> None: wave6_4b.verify_wave6_4b_archives_analytics(ui_session)
def test_wave6_5_modularity_and_ui_polish(ui_session: UiSession, monkeypatch: pytest.MonkeyPatch) -> None: wave6_5.verify_wave6_5_modularity_and_ui_polish(ui_session, monkeypatch)
def test_wave6_7_presets_and_reviewer_safety_net(ui_session: UiSession, monkeypatch: pytest.MonkeyPatch) -> None: wave6_7.verify_wave6_7_presets_and_reviewer_safety_net(ui_session, monkeypatch)
def test_wave13_archives_multimodal_and_voice(ui_session: UiSession, monkeypatch: pytest.MonkeyPatch) -> None: verify_wave13_archives_multimodal_and_voice(ui_session, monkeypatch)
def test_cauldron_controls_models_gates_start_inspect_and_clear(ui_session: UiSession) -> None:
    page = ui_session.page
    page.locator('button.tab[data-tab="cauldron"]').click()
    cauldron = page.frame_locator("#frame-cauldron")
    expect(cauldron.locator("#col-draft")).to_contain_text("WO-001")
    expect(cauldron.locator("#col-complete")).to_contain_text("WO-002")
    proj_filter = cauldron.locator("#project-filter")
    proj_filter.select_option("alpha")
    expect(cauldron.locator("#col-draft")).to_contain_text("WO-001")
    expect(cauldron.locator("#col-complete")).to_contain_text("No active orders")
    proj_filter.select_option("")
    expect(cauldron.locator("#col-complete")).to_contain_text("WO-002")
    pause_btn = page.locator("#hero-loop-btn")
    expect(cauldron.locator("#hero-loop-btn")).to_have_count(0)
    expect(pause_btn).to_be_visible()
    expect(pause_btn).to_have_text("Pause: OFF")
    pause_btn.click()
    expect(pause_btn).to_have_text("Pause: ON")
    assert (ui_session.board_root / "meta" / "paused").is_file()
    page.locator('button.tab[data-tab="scroll"]').click()
    expect(pause_btn).to_have_text("Pause: ON")
    page.locator('button.tab[data-tab="cauldron"]').click()
    pause_btn.click()
    expect(pause_btn).to_have_text("Pause: OFF")
    assert not (ui_session.board_root / "meta" / "paused").exists()
    expect(cauldron.locator('#model-lead-dev option[value="local-qwen-27b"]')).to_be_attached()
    model_updates = (("#model-lead-dev", "local-qwen-27b"), ("#model-coder", "local-qwen-27b"), ("#model-reviewer", "cloud-reviewer-alt"))
    for sel_id, model_val in model_updates:
        with page.expect_response(lambda r: r.url.endswith("/api/models") and r.request.method == "POST") as resp_info:
            cauldron.locator(sel_id).select_option(model_val)
        assert resp_info.value.status == 200
    saved = json.loads((ui_session.board_root / "meta" / "models.json").read_text(encoding="utf-8"))
    assert (saved["lead_dev"], saved["coder"], saved["reviewer"]) == ("local-qwen-27b", "local-qwen-27b", "cloud-reviewer-alt")
    draft_card = cauldron.locator("#col-draft .wo-card", has_text="WO-001")
    draft_card.locator('button:has-text("Gates")').click()
    expect(cauldron.locator("#gates-popover")).to_be_visible()
    with page.expect_response(lambda r: r.url.endswith("/api/gates") and r.request.method == "POST") as gate_resp:
        cauldron.locator("#gate-writes").uncheck()
    assert gate_resp.value.status == 200
    assert json.loads((ui_session.board_root / "meta" / "gates.json").read_text())["confirm_writes"] is False
    draft_card.locator('button:has-text("Gates")').click()
    expect(cauldron.locator("#gates-popover")).to_be_hidden()
    draft_card.locator('button:has-text("Start")').click()
    expect(cauldron.locator("#col-queue")).to_contain_text("WO-001")
    expect(cauldron.locator("#col-draft")).to_contain_text("No active orders")
    assert (ui_session.board_root / "queue" / "WO-001.json").is_file()
    cauldron.locator("#col-complete .wo-card", has_text="WO-002").click()
    expect(cauldron.locator("#stats-dialog")).to_be_visible()
    cauldron.locator("#tab-review-btn").click()
    expect(cauldron.locator("#dialog-review-pane")).to_be_visible()
    cauldron.locator("#tab-reasoning-btn").click()
    expect(cauldron.locator("#dialog-reasoning-body")).to_contain_text("Slice 2/6 · runner.js")
    cauldron.locator("#tab-raw-btn").click()
    expect(cauldron.locator("#dialog-body")).to_contain_text("WO-002")
    cauldron.locator("#tab-spec-btn").click()
    expect(cauldron.locator("#dialog-spec-body")).to_contain_text("Ship beta spec")
    expect(cauldron.locator("#close-dialog-btn")).to_be_visible()
    cauldron.locator("#close-dialog-btn").click()
    expect(cauldron.locator("#stats-dialog")).to_be_hidden()
    expect(cauldron.locator("#selected-order-label")).to_have_attribute("title", "Inspecting: WO-002")
    expect(cauldron.locator("#rv-verdict")).to_have_text("APPROVE")
    expect(cauldron.locator("#rv-score")).to_have_text("94")
    cauldron.locator("#clear-inspect-btn").click()
    for loc, txt in (("#selected-order-label", ""), ("#rv-verdict", "—"), ("#rv-score", "—")):
        expect(cauldron.locator(loc)).to_have_text(txt)
    expect(cauldron.locator("#clear-inspect-btn")).to_be_hidden()
    ui_session.check()
