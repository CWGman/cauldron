"""Wave 6.4b Playwright assertions: 3-level tree, Inspect modal, SVG chart toggle, live $/kWh, and project color parity."""

from __future__ import annotations

import re
from datetime import UTC, datetime

from playwright.sync_api import expect

from factory.board import save_telemetry
from factory.schemas import (
    LeadDevStats,
    OrderTelemetry,
    ReviewerStats,
    WorkOrder,
    WorkOrderSlice,
)
from factory.telemetry import append_turn_log
from factory.tests.ui_browser_harness import UiSession


def _seed_wave6_4b_orders(ui_session: UiSession) -> None:
    saved_dir = ui_session.board_root / "saved"
    saved_dir.mkdir(parents=True, exist_ok=True)
    # Seed a saved order in project 'beta' (same project as WO-002 on Cauldron board) so color parity is verified everywhere
    wo = WorkOrder(
        id="WO-ARCH-64B",
        title="Archives Analytics Cockpit",
        project="beta",
        goal="Render 3-level project tree and role-aware analytics",
        status="saved",
        checkpoint_commit="cafe1234dead",
        completed_at=datetime(2026, 12, 13, 20, 0, tzinfo=UTC),
        active_seconds=360.0,
        slices=[
            WorkOrderSlice(id="S1", title="API Rollups", goal="Add rollups", target_files=["archives_api.py"], status="complete", tokens=1200),
            WorkOrderSlice(id="S2", title="SVG Charts", goal="Add SVG charts", target_files=["archives-charts.js"], status="complete", tokens=800),
        ],
    )
    (saved_dir / "WO-ARCH-64B.json").write_text(wo.model_dump_json(indent=2), encoding="utf-8")
    save_telemetry(
        ui_session.board_root,
        OrderTelemetry(
            order_id="WO-ARCH-64B",
            model="local-qwen-27b",
            prompt_tokens=1400,
            completion_tokens=600,
            duration_s=360.0,
            review_loops=1,
            ruff_retries=1,
            first_pass_clean=True,
            plan_adherence=0.95,
            score=95,
            lead_dev=LeadDevStats(model="local-lead-32b", planned_files=2),
            reviewer=ReviewerStats(model="cloud-reviewer", verdict="APPROVE", score=95, latency_s=1.4),
            action_summary="Clean analytics rollout.",
            extra={"avg_watts": 300.0, "worker_tokens": {"lead_dev": 300, "coder": 2000, "reviewer": 250}},
        ),
    )
    append_turn_log(
        ui_session.board_root, "WO-ARCH-64B", "coder", "edit", "Implemented SVG stacked chart", slice_label="S2", tokens=800
    )


def _border_left_color(locator) -> str:
    return str(locator.evaluate("el => getComputedStyle(el).borderLeftColor"))


def verify_wave6_4b_archives_analytics(ui_session: UiSession) -> None:
    """Verify 3-level tree, Inspect modal, SVG Model/Role toggle, leaderboard pills, live $/kWh, and color parity."""
    _seed_wave6_4b_orders(ui_session)
    page = ui_session.page
    cauldron = page.frame_locator("#frame-cauldron")
    archives = page.frame_locator("#frame-archives")

    # Open Archives tab and verify 3-level expansion: Project -> WO -> Slice
    page.locator('button.tab[data-tab="archives"]').click()
    expect(page.locator("#frame-archives")).to_be_visible()
    beta_proj = archives.locator('.project-row[data-project-slug="beta"]')
    expect(beta_proj).to_be_visible(timeout=6000)

    # Level 1 -> Level 2
    expect(archives.locator('.tree-wo[data-order-id="WO-ARCH-64B"]')).to_have_count(0)
    beta_proj.locator(".tree-toggle").click()
    wo_row = archives.locator('.tree-wo[data-order-id="WO-ARCH-64B"]')
    expect(wo_row).to_be_visible()
    expect(wo_row).to_contain_text("Archives Analytics Cockpit")
    expect(wo_row).to_contain_text("cafe1234")

    # Level 2 -> Level 3
    expect(archives.locator('.tree-slice[data-slice-id="S1"]')).to_have_count(0)
    wo_row.locator(".tree-slice-toggle").click()
    s1 = archives.locator('.tree-slice[data-slice-id="S1"]')
    s2 = archives.locator('.tree-slice[data-slice-id="S2"]')
    expect(s1).to_be_visible()
    expect(s1).to_contain_text("API Rollups")
    expect(s1).to_contain_text("archives_api.py")
    expect(s1).to_contain_text("60%")
    expect(s2).to_contain_text("SVG Charts")

    # Open Inspect modal and verify spec, slices, turn log, and close
    wo_row.locator(".inspect-wo-btn").click()
    dlg = archives.locator("#archives-inspect-dialog")
    expect(dlg).to_be_visible()
    expect(archives.locator("#inspect-pane-overview")).to_contain_text("Render 3-level project tree")
    dlg.locator('button[data-tab="slices"]').click()
    expect(archives.locator("#inspect-pane-slices")).to_contain_text("archives-charts.js")
    dlg.locator('button[data-tab="logs"]').click()
    expect(archives.locator("#inspect-pane-logs")).to_contain_text("Implemented SVG stacked chart")
    archives.locator("#inspect-close-btn").click()
    expect(dlg).to_be_hidden()

    # Toggle Stack by: Model | Role on pure SVG chart + hover tooltip
    svg = archives.locator("#daily-tokens-svg")
    expect(svg).to_have_attribute("data-stack-mode", "model")
    expect(svg.locator(".bar-seg").first).to_be_visible()
    archives.locator("#stack-by-role").click()
    expect(svg).to_have_attribute("data-stack-mode", "role")
    expect(archives.locator("#daily-chart-legend")).to_contain_text("Lead Dev")
    expect(archives.locator("#daily-chart-legend")).to_contain_text("Coder")
    expect(archives.locator("#daily-chart-legend")).to_contain_text("Reviewer")
    svg.locator(".bar-seg").first.hover()
    expect(archives.locator("#chart-tooltip")).to_be_visible()
    archives.locator("#stack-by-model").click()
    expect(svg).to_have_attribute("data-stack-mode", "model")

    # Role-Aware Model Leaderboard pills
    archives.locator('.role-pill[data-role="lead_dev"]').click()
    expect(archives.locator("#leaderboard-thead")).to_contain_text("Plan Adh.")
    expect(archives.locator("#leaderboard-tbody")).to_contain_text("local-lead-32b")
    archives.locator('.role-pill[data-role="reviewer"]').click()
    expect(archives.locator("#leaderboard-thead")).to_contain_text("Approve %")
    expect(archives.locator("#leaderboard-tbody")).to_contain_text("cloud-reviewer")
    archives.locator('.role-pill[data-role="coder"]').click()
    expect(archives.locator("#leaderboard-thead")).to_contain_text("Tok/Slice")
    expect(archives.locator("#leaderboard-tbody")).to_contain_text("local-qwen-27b")

    # Live $/kWh recalculation without reload + localStorage persistence
    kwh_input = archives.locator("#kwh-rate-input")
    expect(kwh_input).to_have_value("0.149")
    initial_cost = archives.locator("#kpi-est-cost").text_content()
    kwh_input.fill("2.000")
    updated_cost = archives.locator("#kpi-est-cost").text_content()
    assert updated_cost != initial_cost and updated_cost and updated_cost.startswith("$"), (initial_cost, updated_cost)
    expect(wo_row.locator(".cost-cell")).to_have_text("$0.06")
    saved_rate = archives.locator("#kwh-rate-input").evaluate("() => localStorage.getItem('cauldron_kwh_rate')")
    assert saved_rate == "2"

    # Wave 7 + Wave 10 Model Efficiency & Power Cost table + Efficiency Frontier Scatter Plot
    eff_panel = archives.locator("#efficiency-report-panel")
    expect(eff_panel).to_be_visible()
    expect(archives.locator("#eff-rate-pill")).to_have_text("$2.000/kWh")
    expect(archives.locator("#efficiency-frontier-svg .scatter-dot").last).to_be_visible()
    archives.locator("#efficiency-frontier-svg .scatter-dot").last.hover()
    expect(archives.locator("#efficiency-scatter-tooltip")).to_be_visible()
    expect(archives.locator("#efficiency-thead")).to_contain_text("Cost / Slice ($)")
    expect(archives.locator('#efficiency-thead th[data-sort="cost_per_slice"]')).to_have_attribute("aria-sort", "ascending")
    qwen_eff = archives.locator('#efficiency-tbody tr[data-eff-model="local-qwen-27b"][data-eff-role="coder"]')
    expect(qwen_eff).to_be_visible()
    expect(qwen_eff.locator(".eff-cost-cell")).to_have_text("$0.06")
    expect(qwen_eff.locator(".eff-cps-cell")).to_have_text("$0.03")
    tok_hdr = archives.locator('#efficiency-thead th[data-sort="total_tokens"]')
    tok_hdr.click()
    expect(tok_hdr).to_have_attribute("aria-sort", "descending")
    tok_hdr.click()
    expect(tok_hdr).to_have_attribute("aria-sort", "ascending")
    archives.locator("#eff-view-model").click()
    expect(archives.locator('#efficiency-tbody tr[data-eff-role="all"]').first).to_be_visible()
    archives.locator("#eff-view-role").click()
    expect(qwen_eff).to_be_visible()

    # Project color parity across Cauldron (board card + Merged History) and Archives in BOTH Dark & Light modes
    c_card_loc = cauldron.locator('#col-complete .wo-card[data-project-slug="beta"]').first
    c_hist_loc = cauldron.locator('#saved-tbody tr[data-project-slug="beta"]').first
    a_proj_loc = archives.locator('.project-row[data-project-slug="beta"]').first
    page.locator('button.tab[data-tab="cauldron"]').click()
    expect(c_card_loc).to_be_visible(timeout=6000)
    if cauldron.locator("#saved-body").is_hidden():
        cauldron.locator("#saved-toggle-btn").click()
    expect(c_hist_loc).to_be_visible(timeout=6000)
    seen_colors: dict[str, str] = {}
    for target_theme in ("dark", "light"):
        expect(c_card_loc).to_be_visible(timeout=6000)
        if cauldron.locator("html").get_attribute("data-theme") != target_theme:
            page.locator("#shell-theme-btn").click()
            expect(cauldron.locator("html")).to_have_attribute("data-theme", target_theme)
            expect(archives.locator("html")).to_have_attribute("data-theme", target_theme)
        expect(c_card_loc).to_have_css("border-left-color", re.compile(r"^rgb\("), timeout=6000)
        if "dark" in seen_colors:
            expect(c_card_loc).not_to_have_css("border-left-color", seen_colors["dark"], timeout=6000)
        c_card = _border_left_color(c_card_loc)
        expect(c_hist_loc).to_have_css("border-left-color", c_card, timeout=6000)
        page.locator('button.tab[data-tab="archives"]').click()
        expect(a_proj_loc).to_be_visible(timeout=6000)
        expect(a_proj_loc).to_have_css("border-left-color", c_card, timeout=6000)
        seen_colors[target_theme] = c_card
        page.locator('button.tab[data-tab="cauldron"]').click()
    assert seen_colors["dark"] != seen_colors["light"], seen_colors
    ui_session.check()
