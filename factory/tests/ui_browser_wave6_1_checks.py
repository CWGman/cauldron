"""Wave 6.1 browser assertions: pixel cauldron logo, dock actor steam/fire, HUD, and disk-reclaim."""

from __future__ import annotations

from datetime import UTC, datetime

from playwright.sync_api import FrameLocator, Locator, Page, expect

from factory.board import save_telemetry
from factory.model_runtime import (
    set_active_worker,
    track_slicing_job,
    track_worker_slot,
)
from factory.schemas import OrderTelemetry, WorkOrder
from factory.tests.ui_browser_harness import UiSession

_IMG_JS = "el => ({ src: el.getAttribute('src') || '', w: el.naturalWidth, ir: getComputedStyle(el).imageRendering, fit: getComputedStyle(el).objectFit })"


def _assert_logo_geometry_and_heights(page: Page) -> float:
    mark = page.locator("#cauldron-brand-mark")
    scroll_tab = page.locator('button.tab[data-tab="scroll"]')
    cauldron_tab = page.locator('button.tab[data-tab="cauldron"]')
    archives_tab = page.locator('button.tab[data-tab="archives"]')
    expect(mark).to_be_visible()

    mb, sb, cb, ab, bar = (loc.bounding_box() for loc in (mark, scroll_tab, cauldron_tab, archives_tab, page.locator("nav.tabbar")))
    assert mb and sb and cb and ab and bar
    assert round(mb["width"]) == 28 and round(mb["height"]) == 28, mb
    assert sb["x"] + sb["width"] <= cb["x"] + 1, (sb, cb)
    assert cb["x"] + cb["width"] <= mb["x"] + 1 and mb["x"] - (cb["x"] + cb["width"]) <= 6, (cb, mb)
    assert mb["x"] + mb["width"] <= ab["x"] + 1 and bar["height"] <= 46, (mb, ab, bar)

    img = mark.locator(".cauldron-logo-img")
    expect(img).to_be_visible()
    info = img.evaluate(_IMG_JS)
    assert info["w"] > 0 and info["ir"] == "pixelated" and info["fit"] == "contain", info

    for tab_name, frame_id in (("scroll", "#frame-scroll"), ("cauldron", "#frame-cauldron"), ("archives", "#frame-archives")):
        page.locator(f'button.tab[data-tab="{tab_name}"]').click()
        h = page.frame_locator(frame_id).locator("header.hud").evaluate("el => el.getBoundingClientRect().height")
        assert round(h) == 34, (tab_name, h)
    return float(bar["height"])


def _assert_brewing_css(mark: Locator, *, active: bool) -> None:
    st = mark.evaluate(
        "el => { const sp = getComputedStyle(el.querySelector('.spark.s1'));"
        " const sm = getComputedStyle(el.querySelector('.wisp.w1'));"
        " const gl = getComputedStyle(el.querySelector('.cauldron-glow'));"
        " return { cls: el.classList.contains('is-brewing'), spAnim: sp.animationName,"
        " smAnim: sm.animationName, glAnim: gl.animationName, spOp: sp.opacity, glOp: gl.opacity }; }"
    )
    assert st["cls"] is active, st
    if active:
        assert st["spAnim"] != "none" and st["smAnim"] == "cauldron-smoke-left" and st["glAnim"] != "none", st
    else:
        assert st["spAnim"] == "none" and st["spOp"] == "0" and st["glAnim"] == "none" and st["glOp"] == "0", st
        assert st["smAnim"] == "cauldron-idle-steam-a", st


def _assert_dock_actor_logo(cauldron: FrameLocator) -> Locator:
    actor = cauldron.locator("#cauldron-actor")
    expect(actor).to_be_visible()
    expect(actor.locator(".pot-rim, .pot-body")).to_have_count(0)
    img = actor.locator(".cauldron-dock-img")
    expect(img).to_be_visible()
    info, box = img.evaluate(_IMG_JS), img.bounding_box()
    assert box and round(box["width"]) == 42 and round(box["height"]) == 42, box
    assert info["src"].endswith("/static/cauldron-logo.png") and info["w"] > 0, info
    assert info["ir"] == "pixelated" and info["fit"] == "contain", info
    return actor


def _assert_dock_actor_state(actor: Locator, *, working: bool) -> None:
    expected_cls = "cauldron-actor bubbling is-brewing" if working else "cauldron-actor"
    expect(actor).to_have_class(expected_cls, timeout=6000)
    st = actor.evaluate(
        "el => { const fl = getComputedStyle(el.querySelector('.flame.f1'));"
        " const sm = getComputedStyle(el.querySelector('.steam.st1'));"
        " const gl = getComputedStyle(el.querySelector('.cauldron-dock-glow'));"
        " return { flAnim: fl.animationName, flOp: fl.opacity, smAnim: sm.animationName, glAnim: gl.animationName, glOp: gl.opacity }; }"
    )
    if working:
        assert st["flAnim"] != "none" and st["glAnim"] != "none" and st["smAnim"] == "dock-steam-hot-a", st
    else:
        assert st["flAnim"] == "none" and st["flOp"] == "0" and st["glAnim"] == "none" and st["glOp"] == "0", st
        assert st["smAnim"] == "dock-steam-idle-a", st


def _assert_pair(mark: Locator, actor: Locator, *, active: bool) -> None:
    _assert_brewing_css(mark, active=active)
    _assert_dock_actor_state(actor, working=active)


def _assert_reduced_motion_and_fallback(page: Page, mark: Locator, actor: Locator) -> None:
    page.emulate_media(reduced_motion="reduce")
    for el, p_sel, s_sel, g_sel in ((mark, ".spark.s1", ".wisp.w1", ".cauldron-glow"), (actor, ".flame.f1", ".steam.st1", ".cauldron-dock-glow")):
        rm = el.evaluate(
            "(el, [p, s, g]) => ({ p: getComputedStyle(el.querySelector(p)).animationName, pOp: getComputedStyle(el.querySelector(p)).opacity,"
            " s: getComputedStyle(el.querySelector(s)).animationName, sOp: getComputedStyle(el.querySelector(s)).opacity,"
            " gOp: parseFloat(getComputedStyle(el.querySelector(g)).opacity) })",
            [p_sel, s_sel, g_sel],
        )
        assert rm["p"] == "none" and rm["pOp"] == "0" and rm["s"] == "none" and rm["sOp"] == "0" and rm["gOp"] > 0.4, rm
    page.emulate_media(reduced_motion="no-preference")

    for container, img_sel, svg_sel in ((mark, ".cauldron-logo-img", ".cauldron-logo-fallback"), (actor, ".cauldron-dock-img", ".cauldron-dock-fallback")):
        img, svg = container.locator(img_sel), container.locator(svg_sel)
        img.evaluate("el => el.dispatchEvent(new Event('error'))")
        expect(img).to_be_hidden()
        expect(svg).to_be_visible()
        img.evaluate("el => { el.classList.remove('hidden'); el.nextElementSibling.classList.add('hidden'); }")
        expect(img).to_be_visible()


def _assert_worker_hud_and_brewing_transitions(page: Page, mark: Locator, idle_bar_h: float) -> None:
    badge = page.locator("#shell-worker-badge")
    page.locator('button.tab[data-tab="cauldron"]').click()
    cauldron = page.frame_locator("#frame-cauldron")
    actor = _assert_dock_actor_logo(cauldron)
    expect(badge).to_have_text("Worker: N/A", timeout=6000)
    _assert_pair(mark, actor, active=False)

    try:
        set_active_worker("Coder", "WO-901-beta")
        expect(badge).to_have_text("Worker: Coder · WO-901-beta", timeout=6000)
        _assert_pair(mark, actor, active=True)
        bar_box = page.locator("nav.tabbar").bounding_box()
        assert bar_box and abs(bar_box["height"] - idle_bar_h) <= 0.5, (bar_box, idle_bar_h)

        with track_worker_slot("scroll", "Scroll", "alpha-proj"):
            expect(badge).to_have_text("Worker: Scroll · alpha-proj", timeout=6000)
            _assert_brewing_css(mark, active=True)

        with track_slicing_job("Phase 2", "alpha-proj"):
            expect(badge).to_have_text("Worker: Lead Dev · Slicing alpha-proj", timeout=6000)
            _assert_pair(mark, actor, active=True)

        set_active_worker("Reviewer", "WO-901-beta")
        expect(badge).to_have_text("Worker: Reviewer · WO-901-beta", timeout=6000)
        _assert_pair(mark, actor, active=True)

        for _ in range(2):
            nxt = "dark" if cauldron.locator("html").get_attribute("data-theme") == "light" else "light"
            page.locator("#shell-theme-btn").click()
            expect(page.locator("html")).to_have_attribute("data-theme", nxt)
            _assert_pair(mark, actor, active=True)
        _assert_reduced_motion_and_fallback(page, mark, actor)

        page.locator("#hero-loop-btn").click()
        expect(page.locator("#hero-loop-btn")).to_have_text("Pause: ON")
        expect(badge).to_have_text("Worker: N/A", timeout=6000)
        _assert_pair(mark, actor, active=False)
        page.locator("#hero-loop-btn").click()
        expect(page.locator("#hero-loop-btn")).to_have_text("Pause: OFF")
    finally:
        set_active_worker(None)

    expect(badge).to_have_text("Worker: N/A", timeout=6000)
    _assert_pair(mark, actor, active=False)


def _assert_removed_project_revert_disabled(ui_session: UiSession) -> None:
    saved_dir = ui_session.board_root / "saved"
    saved_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime(2026, 12, 13, 18, 0, tzinfo=UTC)
    wo = WorkOrder(
        id="WO-GONE-61", title="Reclaimed Release", project="reclaimed-app",
        goal="Archived spec for reclaimed-app", status="saved",
        checkpoint_commit="a1b2c3d", completed_at=ts, started_at=ts, active_seconds=18.0,
    )
    (saved_dir / "WO-GONE-61.json").write_text(wo.model_dump_json(indent=2), encoding="utf-8")
    save_telemetry(ui_session.board_root, OrderTelemetry(order_id="WO-GONE-61", model="local-test", score=96))

    page = ui_session.page
    page.locator('button.tab[data-tab="cauldron"]').click()
    cauldron = page.frame_locator("#frame-cauldron")
    row = cauldron.locator('#saved-tbody tr[data-order-id="WO-GONE-61"]')
    expect(row).to_be_visible(timeout=6000)
    revert_btn = row.locator('button:has-text("↺ Revert to Commit")')
    expect(revert_btn).to_be_disabled(timeout=6000)
    expect(revert_btn).to_have_attribute("title", "Project files removed from disk")

    row.locator('button:has-text("Inspect")').click()
    expect(cauldron.locator("#stats-dialog")).to_be_visible()
    cauldron.locator("#tab-spec-btn").click()
    expect(cauldron.locator("#dialog-spec-body")).to_contain_text("Archived spec for reclaimed-app")
    cauldron.locator("#close-dialog-btn").click()
    assert not (ui_session.projects_root / "reclaimed-app").exists()


def verify_wave6_1_pixel_cauldron_polish(ui_session: UiSession) -> None:
    """Verify Wave 6.1 logo, bottom dock actor steam/fire, atomic HUD, and disk-reclaim UI."""
    page = ui_session.page
    idle_bar_h = _assert_logo_geometry_and_heights(page)
    _assert_worker_hud_and_brewing_transitions(page, page.locator("#cauldron-brand-mark"), idle_bar_h)
    _assert_removed_project_revert_disabled(ui_session)
    ui_session.check()
