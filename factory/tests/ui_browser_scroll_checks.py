"""Browser assertions for Scroll header parity, model persistence, 1M budget, and Modifiers."""

from __future__ import annotations

import json

import pytest
from playwright.sync_api import expect

from factory.tests.ui_browser_harness import UiSession


def verify_scroll_header_budget_and_modifiers(
    ui_session: UiSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Assert header parity, active-model HUD, 1M slider, Modifiers popover, and RAG drawer."""
    page = ui_session.page
    scroll = page.frame_locator("#frame-scroll")
    cauldron = page.frame_locator("#frame-cauldron")

    expect(page.locator("#active-model-pill")).to_be_hidden()
    scroll_hud_h = scroll.locator("header.hud").evaluate("el => Math.round(el.getBoundingClientRect().height)")
    page.locator('button.tab[data-tab="cauldron"]').click()
    cauldron_hud_h = cauldron.locator("header.hud").evaluate("el => Math.round(el.getBoundingClientRect().height)")
    assert scroll_hud_h == cauldron_hud_h == 34
    page.locator('button.tab[data-tab="scroll"]').click()

    order = scroll.locator("header.hud .controls > *").evaluate_all("els => els.map(e => e.id)")
    assert order == ["model-select", "budget-btn", "modifiers-btn", "stats-toggle-btn"]

    expect(scroll.locator('#model-select option[value="local-qwen-27b"]')).to_be_attached()
    with page.expect_response(
        lambda r: r.url.endswith("/api/models") and r.request.method == "POST"
    ) as model_resp:
        scroll.locator("#model-select").select_option("local-qwen-27b")
    assert model_resp.value.status == 200
    expect(page.locator("#active-model-pill")).to_be_hidden()
    state_resp = page.request.get(f"{ui_session.url}/api/state").json()
    assert state_resp["active_model"] == "local-qwen-27b" and state_resp["switching_model"] is False
    saved = json.loads((ui_session.board_root / "meta" / "models.json").read_text(encoding="utf-8"))
    assert saved["scroll"] == "local-qwen-27b"

    # Top-bar #active-model-pill appears ONLY while switching_model === true
    with monkeypatch.context() as mp:
        mp.setattr("factory.ui_state.get_runtime_model_state", lambda: {"active_model": "local-qwen-27b", "switching_model": True})
        expect(page.locator("#active-model-pill")).to_be_visible(timeout=6000)
        expect(page.locator("#active-model-pill")).to_have_text("Model: Switching models...")
    expect(page.locator("#active-model-pill")).to_be_hidden(timeout=6000)

    scroll.locator("#budget-btn").click()
    expect(scroll.locator("#budget-popover")).to_be_visible()
    scroll.locator("#budget-slider").fill("7")
    scroll.locator("#budget-slider").dispatch_event("input")
    expect(scroll.locator("#budget-stop-val")).to_have_text("1M")
    expect(scroll.locator("#budget-label")).to_contain_text("/ 1M tok")
    assert scroll.locator("body").evaluate("() => localStorage.getItem('scroll_context_budget')") == "1000000"
    scroll.locator("#budget-btn").click()
    expect(scroll.locator("#budget-popover")).to_be_hidden()

    scroll.locator("#modifiers-btn").click()
    expect(scroll.locator("#modifiers-popover")).to_be_visible()
    assert scroll.locator("#modifiers-popover #budget-slider").count() == 0
    thinking_opts = scroll.locator("#mod-thinking option").evaluate_all("els => els.map(e => e.value)")
    assert thinking_opts == ["default", "off", "low", "high", "xhigh"]
    think_bg = scroll.locator("#mod-thinking").evaluate(
        "el => { const s = getComputedStyle(el); return [s.backgroundRepeat, s.backgroundSize, s.backgroundPosition, s.backgroundImage]; }"
    )
    assert think_bg[0] == "no-repeat", think_bg
    assert think_bg[1].startswith("12px"), think_bg
    assert "svg+xml" in think_bg[3], think_bg
    scroll.locator("#mod-temp").fill("1.1")
    scroll.locator("#mod-temp").dispatch_event("input")
    scroll.locator("#mod-thinking").select_option("xhigh")
    scroll.locator("#mod-max-tokens").fill("4096")
    scroll.locator("#mod-top-p").fill("0.8")
    scroll.locator("#mod-top-p").dispatch_event("input")
    scroll.locator("#mod-repeat-penalty").fill("1.2")
    scroll.locator("#mod-repeat-penalty").dispatch_event("input")

    monkeypatch.setattr(
        "factory.scroll.retrieve_rag",
        lambda q, top_k=3: [{"source": "kb.md", "content": "pgvector HNSW enabled"}],
    )
    scroll.locator("#rag-toggle").check()
    with page.expect_request(
        lambda r: r.url.endswith("/api/scroll/chat") and r.method == "POST"
    ) as chat_req:
        scroll.locator("#prompt-input").fill("ping modifiers with rag")
        scroll.locator("#send-btn").click()
    sent = chat_req.value.post_data_json
    assert sent["model"] == "local-qwen-27b" and sent["use_rag"] is True
    assert sent["context_budget"] == 1000000
    assert (sent["temperature"], sent["thinking_level"], sent["max_tokens"]) == (1.1, "xhigh", 4096)
    assert (sent["top_p"], sent["repeat_penalty"]) == (0.8, 1.2)
    expect(scroll.locator("#chat-feed .msg.assistant")).to_contain_text("1 hits")
    scroll.locator('button:has-text("Inspect 1 Hits")').click()
    expect(scroll.locator("#chat-feed .retrieval-box")).to_contain_text("pgvector HNSW enabled")

    def _rag_fail(q: str, top_k: int = 3) -> list[dict[str, str]]:
        raise RuntimeError("pgvector offline")

    monkeypatch.setattr("factory.scroll.retrieve_rag", _rag_fail)
    scroll.locator("#prompt-input").fill("trigger rag err")
    scroll.locator("#send-btn").click()
    expect(scroll.locator("#chat-feed .retrieval-box .rag-error")).to_contain_text("pgvector offline")

    scroll.locator("#modifiers-btn").click()
    scroll.locator("#mod-reset-btn").click()
    expect(scroll.locator("#mod-temp-val")).to_have_text("0.7")
    expect(scroll.locator("#mod-thinking")).to_have_value("default")
    expect(scroll.locator("#mod-max-tokens")).to_have_value("8192")
    expect(scroll.locator("#mod-top-p-val")).to_have_text("0.95")
    expect(scroll.locator("#mod-repeat-penalty-val")).to_have_text("1")
    scroll.locator("#modifiers-btn").click()
    expect(scroll.locator("#modifiers-popover")).to_be_hidden()

    # Click-outside closes #skills-menu, #nb-modal, and #file-preview-dialog
    scroll.locator("#skills-btn").click()
    expect(scroll.locator("#skills-menu")).to_be_visible()
    scroll.locator("#context-badge").click()
    expect(scroll.locator("#skills-menu")).to_be_hidden()

    demo_row = scroll.locator("#projects-list .list-row", has_text="demo-app")
    demo_row.hover()
    demo_row.locator('button[title="Preferences & Sources for demo-app"]').click()
    expect(scroll.locator("#nb-modal")).to_be_visible()
    scroll.locator("#nb-modal").evaluate(
        "dlg => dlg.dispatchEvent(new MouseEvent('click', { bubbles: true, clientX: 2, clientY: 2 }))"
    )
    expect(scroll.locator("#nb-modal")).to_be_hidden()

    demo_row.locator('button[title="New chat in demo-app"]').click()
    expect(scroll.locator("#file-tree")).to_contain_text("hello.py")
    scroll.locator("#file-tree .tree-row", has_text="hello.py").click()
    expect(scroll.locator("#file-preview-dialog")).to_be_visible()
    scroll.locator("#file-preview-dialog").evaluate(
        "dlg => dlg.dispatchEvent(new MouseEvent('click', { bubbles: true, clientX: 2, clientY: 2 }))"
    )
    expect(scroll.locator("#file-preview-dialog")).to_be_hidden()
    ui_session.check()


def verify_stamp_fresh_chat_nudge(ui_session: UiSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """Assert context badge pill + abridgement, instant New chat rows, welcome cards, and titles."""
    page = ui_session.page
    scroll = page.frame_locator("#frame-scroll")

    # 1) Chats welcome card & prominent #context-badge styling (13px, bold)
    expect(scroll.locator("#context-badge")).to_have_text("Chats · New chat")
    expect(scroll.locator("#context-badge")).to_have_attribute("title", "Chats · New chat")
    badge_style = scroll.locator("#context-badge").evaluate(
        "el => { const s = getComputedStyle(el); return [s.fontSize, Number(s.fontWeight)]; }"
    )
    assert badge_style[0] == "13px" and badge_style[1] >= 700, badge_style
    expect(scroll.locator("#chat-feed .welcome-title")).to_have_text("New Chat")
    expect(scroll.locator("#chat-feed .welcome-card")).to_contain_text("/grill")

    # 2) Collapse Chats, click + -> auto-expands Chats and shows transient active New chat row
    scroll.locator("#sec-toggle-chats").click()
    expect(scroll.locator("#chats-list")).to_be_hidden()
    scroll.locator("#new-chat-btn").click()
    expect(scroll.locator("#chats-list")).to_be_visible()
    expect(scroll.locator("#chats-list .draft-chat-row")).to_have_text("New chat")

    # 3) Semantic title updates both sidebar and abridged #context-badge (<=34 chars + full title attr)
    long_title = "Job Search Vault Architecture and SQLite Planning"
    monkeypatch.setattr("factory.scroll_titles.generate_chat_title", lambda *_a, **_k: long_title)
    scroll.locator("#prompt-input").fill("Help me design a job search vault")
    scroll.locator("#send-btn").click()
    expect(scroll.locator("#chat-feed .msg.assistant")).to_contain_text("Offline spec reply.")
    expect(scroll.locator("#chats-list .draft-chat-row")).to_have_count(0)
    expect(scroll.locator("#chats-list")).to_contain_text(long_title)
    badge_text = scroll.locator("#context-badge").inner_text()
    assert badge_text.startswith("Chats · ") and badge_text.endswith("…")
    assert len(badge_text.split(" · ", 1)[1]) <= 34
    expect(scroll.locator("#context-badge")).to_have_attribute("title", f"Chats · {long_title}")

    # 4) Notebook + Project welcome cards + instant transient New chat rows (no disk clutter if abandoned)
    page.once("dialog", lambda d: d.accept("research-nb"))
    scroll.locator("#new-nb-btn").click()
    nb_row = scroll.locator("#nb-list .list-row", has_text="research-nb")
    nb_row.hover()
    nb_row.locator('button[title="New chat in research-nb"]').click()
    expect(scroll.locator("#context-badge")).to_have_text("Notebook: research-nb · New chat")
    expect(scroll.locator("#nb-list .draft-chat-row")).to_have_text("New chat")
    expect(scroll.locator("#chat-feed .welcome-title")).to_have_text("New Chat in Notebook: research-nb")

    demo_row = scroll.locator("#projects-list .list-row", has_text="demo-app")
    demo_row.hover()
    demo_row.locator('button[title="New chat in demo-app"]').click()
    expect(scroll.locator("#context-badge")).to_have_text("Project: demo-app · New chat")
    expect(scroll.locator("#projects-list .draft-chat-row")).to_have_text("New chat")
    expect(scroll.locator("#nb-list .draft-chat-row")).to_have_count(0)
    expect(scroll.locator("#chat-feed .welcome-title")).to_have_text("New Chat in Project: demo-app")
    expect(scroll.locator("#chat-feed .welcome-card")).to_contain_text("@file")
    ui_session.check()
