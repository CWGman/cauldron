"""Browser assertions for 3-section sidebar, <select> Move modal, Promote, and Pin controls."""

from __future__ import annotations

import pytest
from playwright.sync_api import expect

from factory.tests.ui_browser_harness import UiSession

try:
    import sidecar.rag as sidecar_rag
except ModuleNotFoundError:
    sidecar_rag = None


def verify_three_section_workspace(ui_session: UiSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """Assert 3 collapsible sections, hidden Files in Notebooks, Promote, Move modal, and Pin."""
    page = ui_session.page
    scroll = page.frame_locator("#frame-scroll")
    if sidecar_rag is not None:
        monkeypatch.setattr(sidecar_rag, "rag_health", lambda: (False, "offline"))

    # 1) Three collapsible sidebar sections render and collapse/expand cleanly
    for btn_id, list_id in (
        ("#sec-toggle-chats", "#chats-list"),
        ("#sec-toggle-notebooks", "#nb-list"),
        ("#sec-toggle-projects", "#projects-list"),
    ):
        btn = scroll.locator(btn_id)
        expect(btn).to_have_attribute("aria-expanded", "true")
        btn.click()
        expect(btn).to_have_attribute("aria-expanded", "false")
        expect(scroll.locator(list_id)).to_be_hidden()
        btn.click()
        expect(btn).to_have_attribute("aria-expanded", "true")
        expect(scroll.locator(list_id)).to_be_visible()

    # Existing project demo-app is auto-classified into Projects; Files hidden in Chats
    expect(scroll.locator("#projects-list")).to_contain_text("demo-app")
    expect(scroll.locator("#files-section")).to_be_hidden()

    # 2) Creating a Notebook lands in #nb-list, does NOT create ~/projects/notes-only, hides Files
    page.once("dialog", lambda d: d.accept("notes-only"))
    scroll.locator("#new-nb-btn").click()
    expect(scroll.locator("#nb-list")).to_contain_text("notes-only")
    assert not (ui_session.projects_root / "notes-only").exists()

    nb_row = scroll.locator("#nb-list .list-row", has_text="notes-only")
    nb_row.hover()
    nb_row.locator('button[title="New chat in notes-only"]').click()
    expect(scroll.locator("#context-badge")).to_have_text("Notebook: notes-only · New chat")
    expect(scroll.locator("#nb-list .draft-chat-row")).to_have_text("New chat")
    expect(scroll.locator("#files-section")).to_be_hidden()
    expect(scroll.locator("#scroll-preview-link")).to_be_hidden()

    # 3) Move chat using grouped <select> modal (Chats / Notebooks / Projects)
    scroll.locator("#new-chat-btn").click()
    scroll.locator("#prompt-input").fill("Notebook research note")
    scroll.locator("#send-btn").click()
    expect(scroll.locator("#chats-list")).to_contain_text("Notebook research note")

    chat_row = scroll.locator("#chats-list .list-row", has_text="Notebook research note")
    chat_row.hover()
    chat_row.locator('button[title="Move chat"]').click()
    expect(scroll.locator("#move-chat-modal")).to_be_visible()
    labels = scroll.locator("#move-chat-select optgroup").evaluate_all("els => els.map(e => e.label)")
    assert labels == ["Chats", "Notebooks", "Projects"]
    scroll.locator("#move-chat-select").select_option("notes-only")
    scroll.locator("#confirm-move-btn").click()
    expect(scroll.locator("#move-chat-modal")).to_be_hidden()
    expect(scroll.locator("#context-badge")).to_have_text("Notebook: notes-only · Notebook research note")
    expect(scroll.locator("#nb-list")).to_contain_text("Notebook research note")
    expect(scroll.locator("#files-section")).to_be_hidden()

    # 4) Promote to Project inside Notebook Preferences modal
    nb_row = scroll.locator("#nb-list .list-row", has_text="notes-only")
    nb_row.hover()
    nb_row.locator('button[title="Preferences & Sources for notes-only"]').click()
    expect(scroll.locator("#nb-modal")).to_be_visible()
    expect(scroll.locator("#modal-promote-btn")).to_be_visible()
    scroll.locator("#modal-promote-btn").click()
    expect(scroll.locator("#nb-modal")).to_be_hidden()
    expect(scroll.locator("#projects-list")).to_contain_text("notes-only")
    expect(scroll.locator("#context-badge")).to_have_text("Project: notes-only · Notebook research note")
    expect(scroll.locator("#files-section")).to_be_visible()
    assert (ui_session.projects_root / "notes-only" / ".git").is_dir()

    # Promote button is hidden once already a Project
    proj_row = scroll.locator("#projects-list .list-row", has_text="notes-only")
    proj_row.hover()
    proj_row.locator('button[title="Preferences & Sources for notes-only"]').click()
    expect(scroll.locator("#modal-promote-wrap")).to_be_hidden()
    scroll.locator("#close-nb-modal").click()

    # 5) 3-tool Skills menu (/grill, /distill, /pin), /pin badge, and 1-click Pin button
    scroll.locator("#skills-btn").click()
    skills = scroll.locator("#skills-menu .skill-item").evaluate_all("els => els.map(e => e.dataset.skill)")
    assert skills == ["/grill", "/distill", "/pin"]
    scroll.locator('.skill-item[data-skill="/pin"]').click()
    expect(scroll.locator("#prompt-input")).to_have_value("/pin ")
    scroll.locator("#prompt-input").fill("/pin Keep files under 200 lines")
    scroll.locator("#send-btn").click()
    expect(scroll.locator("#chat-feed .pin-badge").last).to_contain_text("Pinned (local)")

    pin_btn = scroll.locator("#chat-feed button.pin-reply-btn").last
    expect(pin_btn).to_have_text("Pin")
    pin_btn.click()
    expect(pin_btn).to_contain_text("Pinned (local)")
    ui_session.check()
