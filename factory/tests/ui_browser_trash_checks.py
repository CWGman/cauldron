"""Playwright browser checks for the Cauldron collapsed Trash drawer and delete confirmations."""

from __future__ import annotations

from typing import Any

from playwright.sync_api import expect

from factory.tests.ui_browser_harness import UiSession


def verify_cauldron_trash_drawer(ui_session: UiSession) -> None:
    """Assert collapsed Trash (N) drawer, confirm on active/complete delete, Restore, and Purge."""
    page = ui_session.page
    scroll = page.frame_locator("#frame-scroll")
    cauldron = page.frame_locator("#frame-cauldron")

    # Verify 34px sub-header height parity between SCROLL and CAULDRON
    scroll_h = scroll.locator("header.hud").evaluate("el => Math.round(el.getBoundingClientRect().height)")
    page.locator('button.tab[data-tab="cauldron"]').click()
    cauldron_h = cauldron.locator("header.hud").evaluate("el => Math.round(el.getBoundingClientRect().height)")
    assert scroll_h == 34 and cauldron_h == 34, (scroll_h, cauldron_h)

    trash_panel = cauldron.locator("#trash-panel")
    trash_summary = cauldron.locator("#trash-summary")
    expect(trash_panel).to_be_visible()
    assert trash_panel.get_attribute("open") is None
    expect(trash_summary).to_have_text("Trash (0)")

    # Verify Trash panel sits directly below Saved Checkpoints
    saved_box = cauldron.locator("#saved-panel").bounding_box()
    trash_box = trash_panel.bounding_box()
    assert saved_box and trash_box and trash_box["y"] >= saved_box["y"] + saved_box["height"] - 1

    dialogs_seen: list[str] = []
    accept_dialog = {"allow": False}

    def _on_dialog(dialog: Any) -> None:
        dialogs_seen.append(dialog.message)
        if accept_dialog["allow"]:
            dialog.accept()
        else:
            dialog.dismiss()

    page.on("dialog", _on_dialog)
    try:
        # Draft soft-delete requires explicit confirmation (dismiss keeps card; accept moves to Trash)
        cauldron.locator("#col-draft .wo-card", has_text="WO-001").locator('button:has-text("Delete")').click()
        assert len(dialogs_seen) == 1 and "WO-001" in dialogs_seen[0] and "permanently discards" in dialogs_seen[0]
        expect(cauldron.locator("#col-draft")).to_contain_text("WO-001")
        expect(trash_summary).to_have_text("Trash (0)")

        accept_dialog["allow"] = True
        cauldron.locator("#col-draft .wo-card", has_text="WO-001").locator('button:has-text("Delete")').click()
        expect(trash_summary).to_have_text("Trash (1)")
        expect(cauldron.locator("#col-draft")).to_contain_text("No active orders")

        # Complete soft-delete also requires window.confirm (dismiss keeps card; accept moves to Trash)
        accept_dialog["allow"] = False
        cauldron.locator("#col-complete .wo-card", has_text="WO-002").locator('button:has-text("Delete")').click()
        assert len(dialogs_seen) == 3 and "WO-002" in dialogs_seen[2]
        expect(cauldron.locator("#col-complete")).to_contain_text("WO-002")
        expect(trash_summary).to_have_text("Trash (1)")

        accept_dialog["allow"] = True
        cauldron.locator("#col-complete .wo-card", has_text="WO-002").locator('button:has-text("Delete")').click()
        expect(trash_summary).to_have_text("Trash (2)")
        expect(cauldron.locator("#col-complete")).to_contain_text("No active orders")

        # Expand Trash drawer and verify rows + Restore + Purge controls
        trash_summary.click()
        assert trash_panel.get_attribute("open") is not None
        row1 = cauldron.locator('#trash-tbody tr[data-order-id="WO-001"]')
        row2 = cauldron.locator('#trash-tbody tr[data-order-id="WO-002"]')
        expect(row1).to_contain_text("alpha")
        expect(row2).to_contain_text("beta")

        row1.locator('button:has-text("↺ Restore")').click()
        expect(trash_summary).to_have_text("Trash (1)")
        expect(cauldron.locator("#col-draft")).to_contain_text("WO-001")
        assert (ui_session.board_root / "drafts" / "WO-001.json").is_file()

        row2.locator('button:has-text("Purge")').click()
        expect(trash_summary).to_have_text("Trash (0)")
        expect(cauldron.locator("#trash-tbody")).to_contain_text("Trash is empty.")
        assert not (ui_session.board_root / "_trash" / "WO-002.json").exists()
    finally:
        page.remove_listener("dialog", _on_dialog)
    ui_session.check()
