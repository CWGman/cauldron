"""Wave 6.2 Playwright assertions: ARCHIVES top-level tab, 34px parity, theme sync, KPIs, filtering, and export."""

from __future__ import annotations

from datetime import UTC, datetime

from playwright.sync_api import Page, expect

from factory.board import save_telemetry
from factory.schemas import OrderTelemetry, ReviewerStats, WorkOrder, WorkOrderSlice
from factory.tests.ui_browser_harness import UiSession


def _seed_extra_archived_order(ui_session: UiSession) -> None:
    saved_dir = ui_session.board_root / "saved"
    saved_dir.mkdir(parents=True, exist_ok=True)
    wo = WorkOrder(
        id="WO-ARCH-62",
        title="Archive Telemetry Dashboard",
        project="gamma",
        goal="Render archived Work Orders and KPIs",
        status="saved",
        checkpoint_commit="deadbeef99",
        completed_at=datetime(2026, 12, 13, 19, 30, tzinfo=UTC),
        active_seconds=27.5,
        slices=[WorkOrderSlice(id="S1", title="UI", goal="Build table", target_files=["archives.js"], tokens=600)],
    )
    (saved_dir / "WO-ARCH-62.json").write_text(wo.model_dump_json(indent=2), encoding="utf-8")
    save_telemetry(
        ui_session.board_root,
        OrderTelemetry(
            order_id="WO-ARCH-62",
            model="local-qwen-27b",
            prompt_tokens=1600,
            completion_tokens=400,
            duration_s=27.5,
            review_loops=2,
            first_pass_clean=False,
            score=86,
            reviewer=ReviewerStats(model="cloud-reviewer", verdict="APPROVE", score=86),
        ),
    )


def _assert_tab_geometry_and_subheader_parity(page: Page) -> None:
    cauldron_tab = page.locator('button.tab[data-tab="cauldron"]')
    archives_tab = page.locator('button.tab[data-tab="archives"]')
    expect(archives_tab).to_be_visible()
    expect(archives_tab).to_have_text("ARCHIVES")
    c_box = cauldron_tab.bounding_box()
    a_box = archives_tab.bounding_box()
    bar_box = page.locator("nav.tabbar").bounding_box()
    assert c_box and a_box and bar_box
    assert c_box["x"] + c_box["width"] <= a_box["x"] + 1, (c_box, a_box)
    assert bar_box["height"] <= 46, bar_box

    for tab_name, frame_id in (
        ("scroll", "#frame-scroll"),
        ("cauldron", "#frame-cauldron"),
        ("archives", "#frame-archives"),
    ):
        page.locator(f'button.tab[data-tab="{tab_name}"]').click()
        expect(page.locator(frame_id)).to_be_visible()
        assert page.url.endswith(f"#{tab_name}")
        h = page.frame_locator(frame_id).locator("header.hud").evaluate("el => el.getBoundingClientRect().height")
        assert round(h) == 34, (tab_name, h)


def _assert_theme_sync_across_all_three_tabs(page: Page) -> None:
    scroll = page.frame_locator("#frame-scroll")
    cauldron = page.frame_locator("#frame-cauldron")
    archives = page.frame_locator("#frame-archives")

    page.locator('button.tab[data-tab="archives"]').click()
    cur = archives.locator("html").get_attribute("data-theme")
    nxt = "light" if cur == "dark" else "dark"
    page.locator("#shell-theme-btn").click()
    for target in (page, scroll, cauldron, archives):
        expect(target.locator("html")).to_have_attribute("data-theme", nxt)

    back = "dark" if nxt == "light" else "light"
    page.locator("#shell-theme-btn").click()
    for target in (page, scroll, cauldron, archives):
        expect(target.locator("html")).to_have_attribute("data-theme", back)


def verify_wave6_2_archives_tab(ui_session: UiSession) -> None:
    """Verify ARCHIVES tab navigation, 34px parity, theme sync, KPIs, project tree filtering, and export."""
    _seed_extra_archived_order(ui_session)
    page = ui_session.page
    _assert_tab_geometry_and_subheader_parity(page)
    _assert_theme_sync_across_all_three_tabs(page)

    archives = page.frame_locator("#frame-archives")
    expect(archives.locator("#archives-tree .tree-project")).to_have_count(2, timeout=6000)
    expect(archives.locator("#archives-count-pill")).to_have_text("2 shipped")
    expect(archives.locator("#kpi-first-pass")).to_have_text("50%")

    # Filter by Project dropdown -> only gamma project visible
    archives.locator("#filter-project").select_option("gamma")
    expect(archives.locator("#archives-tree .tree-project")).to_have_count(1)
    expect(archives.locator("#archives-count-pill")).to_have_text("1 shipped")
    archives.locator('.project-row[data-project-slug="gamma"]').click()
    expect(archives.locator("#archives-tree")).to_contain_text("WO-ARCH-62")

    # Reset project filter & filter by Search input (auto-expands matching project)
    archives.locator("#filter-project").select_option("")
    archives.locator("#filter-search").fill("deadbeef")
    expect(archives.locator("#archives-tree .tree-project")).to_have_count(1)
    expect(archives.locator("#archives-tree")).to_contain_text("Archive Telemetry Dashboard")

    # Empty-state filter check
    archives.locator("#filter-search").fill("nonexistent-query-xyz")
    expect(archives.locator("#archives-tree .empty-cell")).to_contain_text("No archived Work Orders match")
    archives.locator("#filter-search").fill("")

    # Verify Export JSONL endpoint link works and returns attachment header
    href = archives.locator("#export-jsonl-btn").get_attribute("href")
    assert href == "/api/archives/export"
    resp = page.request.get(f"{ui_session.url}{href}")
    assert resp.ok
    assert 'filename="cauldron-trajectories.jsonl"' in resp.headers.get("content-disposition", "")
    assert "WO-ARCH-62" in resp.text()
    ui_session.check()
