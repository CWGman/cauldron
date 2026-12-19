"""Browser assertions for Scroll project Reset button and Fresh/Incremental spec badge."""

from __future__ import annotations

import pytest
from playwright.sync_api import expect

from factory.lead_dev import LeadDevPlan
from factory.schemas import WorkOrder
from factory.tests.ui_browser_harness import UiSession


def verify_project_reset_button(ui_session: UiSession) -> None:
    """Assert ↺ Reset visibility, confirmation prompt, API reset, tree refresh, and toast."""
    page = ui_session.page
    scroll = page.frame_locator("#frame-scroll")
    reset_btn = scroll.locator("#project-reset-btn")

    # Hidden and disabled in standalone Chats
    expect(reset_btn).to_be_hidden()
    expect(reset_btn).to_be_disabled()

    # Select demo-app notebook -> visible & enabled
    demo_row = scroll.locator("#projects-list .list-row", has_text="demo-app")
    demo_row.hover()
    demo_row.locator('button[title="New chat in demo-app"]').click()
    expect(scroll.locator("#context-badge")).to_have_text("Project: demo-app · New chat")
    expect(reset_btn).to_be_visible()
    expect(reset_btn).to_be_enabled()
    expect(reset_btn).to_have_text("↺ Reset")

    # Dirty the demo-app project repo on disk and reload tree
    demo_dir = ui_session.projects_root / "demo-app"
    (demo_dir / "hello.py").write_text("print('dirty edit')\n", encoding="utf-8")
    (demo_dir / "scratch_temp.py").write_text("tmp = 1\n", encoding="utf-8")
    demo_row.hover()
    demo_row.locator('button[title="New chat in demo-app"]').click()
    expect(scroll.locator("#file-tree")).to_contain_text("scratch_temp.py")

    seen_confirms: list[str] = []

    def _on_confirm(dialog: object) -> None:
        seen_confirms.append(str(getattr(dialog, "message", "")))
        dialog.accept()  # type: ignore[attr-defined]

    page.on("dialog", _on_confirm)
    try:
        with page.expect_response(
            lambda r: r.url.endswith("/api/project/reset") and r.request.method == "POST"
        ) as reset_resp:
            reset_btn.click()
        assert reset_resp.value.status == 200
        body = reset_resp.value.json()
        assert body["ok"] is True
        assert "hello.py" in body["reset_files"]
        assert "scratch_temp.py" in body["removed_files"]
    finally:
        page.remove_listener("dialog", _on_confirm)

    assert seen_confirms == ["Reset uncommitted changes in demo-app?"]
    expect(scroll.locator("#file-reset-toast")).to_be_visible()
    expect(scroll.locator("#file-reset-toast")).to_contain_text("Reset 1 file(s), removed 1 untracked")
    expect(scroll.locator("#file-tree")).not_to_contain_text("scratch_temp.py")
    expect(scroll.locator("#file-tree")).to_contain_text("hello.py")
    assert (demo_dir / "hello.py").read_text(encoding="utf-8") == "print('hello from demo-app')\n"
    assert not (demo_dir / "scratch_temp.py").exists()
    ui_session.check()


def verify_stamp_spec_mode_badge(ui_session: UiSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """Assert Fresh Spec vs. Incremental Diff modes via /api/scroll/stamp and Blueprint build."""
    page = ui_session.page
    spec_v1 = (
        "# Demo App\n"
        "## Goal\n"
        "Build demo app.\n"
        "## Features\n"
        "- Canvas view\n"
        "- Controls\n"
    )
    monkeypatch.setattr(
        "factory.lead_dev.plan_spec",
        lambda *_a, **_k: LeadDevPlan(
            status="ready",
            work_orders=[WorkOrder(id="WO-S1", title="Core", goal="Core", target_files=["app.py"])],
        ),
    )

    for expected_mode, spec_body in (
        ("fresh", spec_v1),
        ("incremental", spec_v1 + "- Dark theme\n"),
        ("fresh", "# Brand New Game\n## Goal\nNew game.\n"),
    ):
        resp = page.request.post(
            f"{ui_session.url}/api/scroll/stamp",
            data={"title": "Mode Spec", "spec": spec_body, "project": "demo-app", "slice": True},
        )
        assert resp.ok
        assert resp.json()["spec_mode"] == expected_mode
    ui_session.check()
