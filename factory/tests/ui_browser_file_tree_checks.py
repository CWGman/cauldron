"""Browser assertions for Scroll File Tree polish: click-to-diff, count pill, collapsed dirs, @ mention."""

from __future__ import annotations

from playwright.sync_api import expect

from factory.tests.ui_browser_harness import UiSession


def verify_file_tree_polish(ui_session: UiSession) -> None:
    """Assert M-badge click-to-diff, file count pill, default-collapsed secondary dirs, and @ mention."""
    page = ui_session.page
    scroll = page.frame_locator("#frame-scroll")

    # File count pill is hidden in standalone Chats
    expect(scroll.locator("#file-count-pill")).to_be_hidden()

    # Seed project with modified tracked file, primary folder, secondary folders, and ignored noise
    demo_dir = ui_session.projects_root / "demo-app"
    (demo_dir / "hello.py").write_text("print('modified line')\n", encoding="utf-8")
    for rel, content in (
        ("src/app.js", "export const ok = true;\n"),
        ("tests/test_app.js", "console.assert(true);\n"),
        ("assets/logo.svg", "<svg></svg>\n"),
        ("dist/bundle.js", "/* built */\n"),
        ("node_modules/pkg/index.js", "module.exports = {};\n"),
        (".env", "SECRET=blocked\n"),
    ):
        target = demo_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    demo_row = scroll.locator("#projects-list .list-row", has_text="demo-app")
    demo_row.hover()
    demo_row.locator('button[title="New chat in demo-app"]').click()
    expect(scroll.locator("#context-badge")).to_have_text("Project: demo-app · New chat")

    # 1) File count pill excludes ignored noise dirs and .env (.gitignore + hello.py + 4 files = 6)
    expect(scroll.locator("#file-count-pill")).to_be_visible()
    expect(scroll.locator("#file-count-pill")).to_have_text("(6 files)")

    # 2) Primary folder src/ is auto-expanded; secondary folders tests/, assets/, dist/ stay collapsed with compact counts
    expect(scroll.locator('#file-tree .tree-dir-row[data-path="src"]')).to_have_attribute("aria-expanded", "true")
    expect(scroll.locator('#file-tree .tree-dir-row[data-path="src"] .tree-dir-count')).to_be_hidden()
    expect(scroll.locator('#file-tree .tree-file-row[data-path="src/app.js"]')).to_be_visible()
    for folder, child in (("tests", "tests/test_app.js"), ("assets", "assets/logo.svg"), ("dist", "dist/bundle.js")):
        dir_row = scroll.locator(f'#file-tree .tree-dir-row[data-path="{folder}"]')
        expect(dir_row).to_have_attribute("aria-expanded", "false")
        expect(dir_row.locator(".tree-dir-count")).to_be_visible()
        expect(dir_row.locator(".tree-dir-count")).to_have_text("1")
        expect(scroll.locator(f'#file-tree .tree-file-row[data-path="{child}"]')).to_have_count(0)

    scroll.locator('#file-tree .tree-dir-row[data-path="tests"]').click()
    expect(scroll.locator('#file-tree .tree-dir-row[data-path="tests"]')).to_have_attribute("aria-expanded", "true")
    expect(scroll.locator('#file-tree .tree-dir-row[data-path="tests"] .tree-dir-count')).to_be_hidden()
    expect(scroll.locator('#file-tree .tree-file-row[data-path="tests/test_app.js"]')).to_be_visible()

    # 3) Click-to-Diff on M badge opens modal directly in color-coded diff mode with Diff | Full File toggle
    hello_row = scroll.locator('#file-tree .tree-file-row[data-path="hello.py"]')
    m_badge = hello_row.locator("button.badge-M")
    expect(m_badge).to_be_visible()
    m_badge.click()

    expect(scroll.locator("#file-preview-dialog")).to_be_visible()
    expect(scroll.locator("#preview-mode-diff")).to_have_attribute("aria-pressed", "true")
    expect(scroll.locator("#preview-mode-full")).to_have_attribute("aria-pressed", "false")
    expect(scroll.locator("#preview-body")).to_have_class("log-box diff-view")
    expect(scroll.locator("#preview-body .diff-hunk").first).to_be_visible()
    expect(scroll.locator("#preview-body .diff-del", has_text="hello from demo-app")).to_be_visible()
    expect(scroll.locator("#preview-body .diff-add", has_text="modified line")).to_be_visible()

    # Switch to Full File and back to Diff
    scroll.locator("#preview-mode-full").click()
    expect(scroll.locator("#preview-mode-full")).to_have_attribute("aria-pressed", "true")
    expect(scroll.locator("#preview-body")).to_have_class("log-box")
    expect(scroll.locator("#preview-body")).to_contain_text("print('modified line')")
    scroll.locator("#preview-mode-diff").click()
    expect(scroll.locator("#preview-mode-diff")).to_have_attribute("aria-pressed", "true")
    expect(scroll.locator("#preview-body .diff-add", has_text="modified line")).to_be_visible()
    scroll.locator("#close-preview-btn").click()
    expect(scroll.locator("#file-preview-dialog")).to_be_hidden()

    # 4) Quick @ mention-in-chat hover action stops propagation, inserts at cursor, and focuses composer
    prompt = scroll.locator("#prompt-input")
    prompt.fill("Check  please")
    prompt.evaluate("el => { el.focus(); el.setSelectionRange(6, 6); }")
    app_row = scroll.locator('#file-tree .tree-file-row[data-path="src/app.js"]')
    app_row.hover()
    mention_btn = app_row.locator("button.tree-mention-btn")
    expect(mention_btn).to_have_attribute("title", "Mention @src/app.js in chat")
    mention_btn.click()

    expect(scroll.locator("#file-preview-dialog")).to_be_hidden()
    expect(prompt).to_have_value("Check @src/app.js  please")
    expect(prompt).to_be_focused()

    # 4b) Folder @ mention inserts @src/ without collapsing the folder
    prompt.fill("")
    src_row = scroll.locator('#file-tree .tree-dir-row[data-path="src"]')
    src_row.hover()
    folder_btn = src_row.locator("button.tree-mention-btn")
    expect(folder_btn).to_have_attribute("title", "Mention @src/ in chat")
    folder_btn.click()
    expect(prompt).to_have_value("@src/ ")
    expect(src_row).to_have_attribute("aria-expanded", "true")

    # 5) HTTP containment check on /api/scroll/diff
    assert page.request.get(f"{ui_session.url}/api/scroll/diff?project=demo-app&path=../etc/passwd").status == 403
    assert page.request.get(f"{ui_session.url}/api/scroll/diff?project=demo-app&path=.env").status == 403
    ui_session.check()
