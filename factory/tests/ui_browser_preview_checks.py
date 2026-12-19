"""Browser assertions for Scroll PREVIEW ↗ visibility and adapter-driven Live Preview UI."""

from __future__ import annotations

from playwright.sync_api import expect

from factory.board import save_telemetry
from factory.notebooks import ensure_bucket
from factory.projects import ensure_project_dir
from factory.schemas import OrderTelemetry, ReviewerStats, WorkOrder
from factory.telemetry import append_turn_log
from factory.tests.ui_browser_harness import UiSession


def verify_preview_adapters_ui(ui_session: UiSession) -> None:
    """Assert Scroll PREVIEW ↗ visibility for python-cli and all Preview UI adapter views."""
    page = ui_session.page
    scroll = page.frame_locator("#frame-scroll")

    # 1) Seed a completed Work Order for python-cli project 'demo-app'
    board = ui_session.board_root
    complete_dir = board / "complete"
    complete_dir.mkdir(parents=True, exist_ok=True)
    wo = WorkOrder(id="WO-CLI-1", title="Add CLI Verbose Flag", project="demo-app", goal="CLI", status="complete")
    (complete_dir / "WO-CLI-1.json").write_text(wo.model_dump_json(indent=2), encoding="utf-8")
    save_telemetry(
        board,
        OrderTelemetry(
            order_id="WO-CLI-1", model="local", score=96,
            reviewer=ReviewerStats(verdict="APPROVE", score=96),
            extra={"gate_out": "=== PYTEST (0) ===\n3 passed in 0.12s"},
        ),
    )
    append_turn_log(board, "WO-CLI-1", "reviewer", "approve", "Clean CLI implementation")

    # 2) Seed compiled web-app and unbuilt Vite projects
    built_dir = ensure_project_dir("web-built", projects_root=ui_session.projects_root)
    (built_dir / "dist" / "assets").mkdir(parents=True)
    (built_dir / "dist" / "index.html").write_text(
        '<html><body><h1 id="app"></h1><script src="./assets/app.js"></script></body></html>',
        encoding="utf-8",
    )
    (built_dir / "dist" / "assets" / "app.js").write_text(
        "document.getElementById('app').textContent = 'Built Bundle Live';\n",
        encoding="utf-8",
    )
    unbuilt_dir = ensure_project_dir("web-unbuilt", projects_root=ui_session.projects_root)
    (unbuilt_dir / "index.html").write_text(
        '<script type="module" src="/src/main.tsx"></script>', encoding="utf-8",
    )
    empty_py = ensure_project_dir("empty-cli", projects_root=ui_session.projects_root)
    (empty_py / "tool.py").write_text("print('ready')\n", encoding="utf-8")
    ensure_bucket(ui_session.board_root.parent / "notebooks", "web-built")

    # 3) Scroll shows PREVIEW ↗ button for python-cli project demo-app
    demo_row = scroll.locator("#projects-list .list-row", has_text="demo-app")
    demo_row.hover()
    demo_row.locator('button[title="New chat in demo-app"]').click()
    expect(scroll.locator("#scroll-preview-link")).to_be_visible()
    expect(scroll.locator("#scroll-preview-link")).to_have_attribute("href", "/preview?project=demo-app")

    # 4) Open /preview for python-cli (Execution Preview Card + working Reload & Comment)
    page.goto(f"{ui_session.url}/preview?project=demo-app", wait_until="networkidle")
    expect(page.locator("#preview-frame")).to_be_hidden()
    expect(page.locator("#execution-preview-card")).to_be_visible()
    expect(page.locator("#exec-adapter-badge")).to_have_text("python-cli")
    expect(page.locator("#exec-title")).to_have_text("Add CLI Verbose Flag")
    expect(page.locator("#exec-order-id")).to_have_text("WO-CLI-1")
    expect(page.locator("#exec-status-pill")).to_have_text("PASS")
    expect(page.locator("#exec-verdict-score")).to_contain_text("APPROVE")
    expect(page.locator("#exec-output")).to_contain_text("3 passed in 0.12s")
    page.locator("#reload-btn").click()
    expect(page.locator("#exec-output")).to_contain_text("3 passed in 0.12s")
    page.locator("#general-comment-btn").click()
    expect(page.locator("#comment-popover")).to_be_visible()
    page.locator("#close-pop-btn").click()
    expect(page.locator("#comment-popover")).to_be_hidden()

    # 5) Empty python-cli shows friendly empty state
    page.goto(f"{ui_session.url}/preview?project=empty-cli", wait_until="networkidle")
    expect(page.locator("#execution-preview-card")).to_be_visible()
    expect(page.locator("#exec-empty")).to_be_visible()

    # 6) Uncompiled Vite project hides iframe and shows diagnostic panel
    page.goto(f"{ui_session.url}/preview?project=web-unbuilt", wait_until="networkidle")
    expect(page.locator("#preview-frame")).to_be_hidden()
    expect(page.locator("#preview-diagnostic")).to_be_visible()
    expect(page.locator("#diagnostic-error")).to_contain_text("dist/index.html")

    # 7) Compiled web-app shows live iframe with permissions policy and loads ./assets/app.js
    page.goto(f"{ui_session.url}/preview?project=web-built", wait_until="networkidle")
    frame = page.locator("#preview-frame")
    expect(frame).to_be_visible()
    expect(frame).to_have_attribute("allow", "microphone; midi; autoplay; clipboard-read; clipboard-write")
    expect(page.frame_locator("#preview-frame").locator("#app")).to_have_text("Built Bundle Live")
    ui_session.check()
