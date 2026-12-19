"""Browser assertions for Saved Checkpoints search/sort/pagination and Project delete modal."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from playwright.sync_api import expect

from factory.board import save_telemetry
from factory.schemas import OrderTelemetry, WorkOrder, WorkOrderSlice
from factory.tests.ui_browser_harness import UiSession


def _seed_saved_checkpoints(ui_session: UiSession) -> None:
    saved_dir = ui_session.board_root / "saved"
    saved_dir.mkdir(parents=True, exist_ok=True)
    base = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    specs = [
        ("WO-SAVE-01", "Alpha Init", "alpha", None, 1000, 1, []),
        ("WO-SAVE-02", "Beta Core", "beta", "bb2202", 9500, 2, []),
        ("WO-SAVE-03", "Gamma Shell", "alpha", "cc3303", 2000, 3, []),
        ("WO-SAVE-04", "Delta API", "beta", "dd4404", 3000, 4, []),
        ("WO-SAVE-05", "Epsilon UI", "alpha", "ee5505", 4000, 5, []),
        ("WO-SAVE-06", "Zeta Store", "beta", "ff6606", 5000, 6, []),
        ("WO-SAVE-07", "Eta Cache", "alpha", "117707", 6000, 7, []),
        ("WO-SAVE-08", "Theta Logs", "beta", "228808", 7000, 8, []),
        ("WO-SAVE-09", "Iota Auth", "alpha", "339909", 8000, 9, []),
        ("WO-SAVE-10", "Kappa Theme", "beta", "44aa10", 1500, 10, []),
        ("WO-SAVE-11", "Lambda Search", "alpha", "55bb11", 2500, 11, []),
        ("WO-SAVE-12", "Mu Metrics", "beta", "66cc12", 12000, 12, []),
        (
            "WO-SAVE-DEMO",
            "Zulu Demo Release",
            "demo-app",
            "99cafe",
            4200,
            13,
            [WorkOrderSlice(id="WO-SAVE-DEMO-S1", title="Ship hello.py", goal="Add hello", tokens=4200)],
        ),
    ]
    for oid, title, proj, sha, tok, hrs, slices in specs:
        ts = base + timedelta(hours=hrs)
        wo = WorkOrder(
            id=oid, title=title, project=proj, goal=f"Spec for {title}",
            status="saved", checkpoint_commit=sha, completed_at=ts, started_at=ts,
            slices=slices, active_seconds=30.0,
        )
        (saved_dir / f"{oid}.json").write_text(wo.model_dump_json(indent=2), encoding="utf-8")
        save_telemetry(
            ui_session.board_root,
            OrderTelemetry(
                order_id=oid, model="local-test", score=95,
                extra={"worker_tokens": {"scroll": 0, "lead_dev": 0, "coder": tok, "reviewer": 0}},
            ),
        )


def _assert_subheader_height_parity(ui_session: UiSession) -> None:
    page = ui_session.page
    page.locator('button.tab[data-tab="scroll"]').click()
    scroll_h = page.frame_locator("#frame-scroll").locator("header.hud").evaluate("el => el.getBoundingClientRect().height")
    page.locator('button.tab[data-tab="cauldron"]').click()
    cauldron_h = page.frame_locator("#frame-cauldron").locator("header.hud").evaluate("el => el.getBoundingClientRect().height")
    assert round(scroll_h) == 34 and round(cauldron_h) == 34, (scroll_h, cauldron_h)


def _verify_saved_table_interactions(ui_session: UiSession) -> None:
    page = ui_session.page
    cauldron = page.frame_locator("#frame-cauldron")
    page.locator('button.tab[data-tab="cauldron"]').click()

    expect(cauldron.locator("#saved-panel h3")).to_have_text("Merged History")
    expect(cauldron.locator('#saved-panel th.saved-sort[data-sort="saved"]')).to_contain_text("Commit")
    main_rows = cauldron.locator("#saved-tbody tr[data-order-id]")
    expect(main_rows).to_have_count(10, timeout=6000)
    expect(main_rows.first).to_have_attribute("data-order-id", "WO-SAVE-DEMO")
    expect(main_rows.first.locator("code.commit-sha")).to_have_text("99cafe")
    expect(main_rows.first.locator('button:has-text("Re-open Draft")')).to_be_visible()
    expect(cauldron.locator("#saved-show-more-btn")).to_have_text("Show 10 more (3 remaining)")
    expect(cauldron.locator("#saved-collapse-btn")).to_have_count(0)

    # Expand slices on WO-SAVE-DEMO and confirm slice toggle persists across search/sort
    main_rows.first.locator('button[title="Expand or collapse slices"]').click()
    expect(cauldron.locator("#saved-tbody tr.saved-slice-row")).to_have_count(1)

    cauldron.locator("#saved-show-more-btn").click()
    expect(main_rows).to_have_count(13)
    expect(cauldron.locator("#saved-collapse-btn")).to_have_text("Collapse to 10")
    cauldron.locator("#saved-collapse-btn").click()
    expect(main_rows).to_have_count(10)

    # Sort by Tokens descending then ascending
    tok_th = cauldron.locator('#saved-panel th.saved-sort[data-sort="tokens"]')
    tok_th.click()
    expect(tok_th.locator(".sort-ind")).to_have_text("▼")
    expect(main_rows.first).to_have_attribute("data-order-id", "WO-SAVE-12")
    tok_th.click()
    expect(tok_th.locator(".sort-ind")).to_have_text("▲")
    expect(main_rows.first).to_have_attribute("data-order-id", "WO-SAVE-01")
    expect(main_rows.first.locator("td").nth(3)).to_have_text("—")

    # Sort by Work Order title A-Z
    title_th = cauldron.locator('#saved-panel th.saved-sort[data-sort="title"]')
    title_th.click()
    expect(title_th.locator(".sort-ind")).to_have_text("▲")
    expect(main_rows.first).to_have_attribute("data-order-id", "WO-SAVE-01")
    expect(main_rows.first.locator("td").nth(3)).to_have_text("—")

    # Live search by commit SHA preserves expanded slices and resets pagination cleanly
    search = cauldron.locator("#saved-search")
    search.fill("99cafe")
    expect(main_rows).to_have_count(1)
    expect(main_rows.first).to_have_attribute("data-order-id", "WO-SAVE-DEMO")
    expect(cauldron.locator("#saved-tbody tr.saved-slice-row")).to_have_count(1)
    expect(cauldron.locator("#saved-count")).to_have_text("1 of 13 merges")
    search.fill("")
    expect(main_rows).to_have_count(10)


def _verify_project_delete_modal_and_checkpoint_disable(ui_session: UiSession) -> None:
    page = ui_session.page
    scroll = page.frame_locator("#frame-scroll")
    cauldron = page.frame_locator("#frame-cauldron")

    # Create a second project to test unchecked-by-default delete keeps files on disk
    resp = page.request.post(
        f"{ui_session.url}/api/scroll/notebooks",
        data={"name": "keep-code-app", "instructions": "", "kind": "project"},
    )
    assert resp.ok
    page.locator('button.tab[data-tab="scroll"]').click()
    page.reload(wait_until="networkidle")
    scroll = page.frame_locator("#frame-scroll")

    keep_row = scroll.locator("#projects-list .list-row", has_text="keep-code-app")
    expect(keep_row).to_be_visible()
    keep_row.hover()
    keep_row.locator('button[title*="Delete project keep-code-app"]').click()
    modal = scroll.locator("#delete-project-modal")
    expect(modal).to_be_visible()
    cb = scroll.locator("#delete-project-files-cb")
    expect(cb).not_to_be_checked()
    expect(scroll.locator("#delete-project-files-label")).to_contain_text("Also remove project code files on disk (")
    expect(scroll.locator("#delete-project-files-label")).to_contain_text("telemetry & checkpoints are kept")
    scroll.locator("#confirm-delete-project-btn").click()
    expect(modal).to_be_hidden()
    expect(scroll.locator("#projects-list")).not_to_contain_text("keep-code-app")
    assert (ui_session.projects_root / "keep-code-app").is_dir()

    # Delete demo-app WITH disk reclaim checked
    demo_row = scroll.locator("#projects-list .list-row", has_text="demo-app")
    demo_row.hover()
    demo_row.locator('button[title*="Delete project demo-app"]').click()
    expect(modal).to_be_visible()
    expect(cb).not_to_be_checked()
    cb.check()
    scroll.locator("#confirm-delete-project-btn").click()
    expect(modal).to_be_hidden()
    assert not (ui_session.projects_root / "demo-app").exists()

    # Back in Cauldron: WO-SAVE-DEMO disables Revert to Commit with tooltip, keeps Inspect working
    page.locator('button.tab[data-tab="cauldron"]').click()
    cauldron = page.frame_locator("#frame-cauldron")
    cauldron.locator("#saved-search").fill("WO-SAVE-DEMO")
    demo_save_row = cauldron.locator('#saved-tbody tr[data-order-id="WO-SAVE-DEMO"]')
    expect(demo_save_row).to_be_visible(timeout=6000)
    load_btn = demo_save_row.locator('button:has-text("↺ Revert to Commit")')
    expect(load_btn).to_be_disabled(timeout=6000)
    expect(load_btn).to_have_attribute("title", "Project files removed from disk")

    demo_save_row.locator('button:has-text("Inspect")').click()
    expect(cauldron.locator("#stats-dialog")).to_be_visible()
    cauldron.locator("#tab-spec-btn").click()
    expect(cauldron.locator("#dialog-spec-body")).to_contain_text("Spec for Zulu Demo Release")
    cauldron.locator("#close-dialog-btn").click()
    assert not (ui_session.projects_root / "demo-app").exists()


def verify_checkpoints_and_project_cleanup(ui_session: UiSession) -> None:
    """Verify 34px sub-header parity, Saved Checkpoints table UX, and Project delete modal."""
    _seed_saved_checkpoints(ui_session)
    _assert_subheader_height_parity(ui_session)
    _verify_saved_table_interactions(ui_session)
    _verify_project_delete_modal_and_checkpoint_disable(ui_session)
    ui_session.check()
