"""Regression tests for engine hardening, preview gate, slice commits, and hygiene audit."""

from __future__ import annotations

import functools
import http.client
import socketserver
import subprocess
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import sync_playwright

from factory.board import list_orders, move_order, save_telemetry
from factory.git_ops import get_branch_review, get_slice_diff
from factory.lead_dev import SYSTEM_PROMPT, LeadDevPlan, save_drafts
from factory.preview_gate import _QuietPreviewHandler, run_preview_gate
from factory.queue_lock import save_auto_checkpoint
from factory.runner import run_work_order
from factory.schemas import (
    OrderTelemetry,
    ReviewerStats,
    ReviewResult,
    WorkOrder,
    WorkOrderSlice,
)
from factory.telemetry import append_turn_log
from factory.ui import make_handler
from scripts.hygiene_audit import run_audit


def _init_repo(repo: Path, filename: str = "app.py", content: str = "x = 1\n") -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / filename).write_text(content, encoding="utf-8")
    cmds = (
        ["git", "init", "-b", "main"], ["git", "config", "user.email", "t@local.test"],
        ["git", "config", "user.name", "Test"], ["git", "add", "."], ["git", "commit", "-m", "init"],
    )
    for cmd in cmds:
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)
    return repo


def test_preview_gate_returns_204_for_missing_favicon(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("<h1>OK</h1>", encoding="utf-8")
    handler = functools.partial(_QuietPreviewHandler, directory=str(tmp_path))
    with socketserver.TCPServer(("127.0.0.1", 0), handler) as httpd:
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            for method in ("GET", "HEAD"):
                conn.request(method, "/favicon.ico")
                resp = conn.getresponse()
                resp.read()
                assert resp.status == 204
            (tmp_path / "favicon.ico").write_bytes(b"ICO")
            conn.request("GET", "/favicon.ico")
            resp2 = conn.getresponse()
            assert resp2.status == 200 and resp2.read() == b"ICO"
            conn.close()
        finally:
            httpd.shutdown()


def test_preview_gate_logs_exact_asset_url_and_soft_passes_api_404(tmp_path: Path) -> None:
    board = tmp_path / "board"
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "index.html").write_text(
        '<html><body><h1>App</h1><script src="./assets/missing-bundle.js"></script></body></html>',
        encoding="utf-8",
    )
    err = run_preview_gate(broken, "WO-404", board)
    assert err is not None
    assert "[404] [script]" in err and "/assets/missing-bundle.js" in err

    api_soft = tmp_path / "api_soft"
    api_soft.mkdir()
    (api_soft / "index.html").write_text(
        "<html><body><main><h1>Dashboard</h1><p>Loaded</p></main>"
        "<script>fetch('/api/items').catch(() => {});</script></body></html>",
        encoding="utf-8",
    )
    assert run_preview_gate(api_soft, "WO-API404", board) is None

    crash = tmp_path / "crash"
    crash.mkdir()
    (crash / "index.html").write_text(
        "<html><body><h1>Crash</h1><script>throw new Error('real-js-boom');</script></body></html>",
        encoding="utf-8",
    )
    crash_err = run_preview_gate(crash, "WO-CRASH", board)
    assert crash_err is not None and "pageerror:" in crash_err and "real-js-boom" in crash_err


def test_runner_short_circuits_two_identical_preview_gate_failures(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo", "index.html", "<html><body><h1>Hi</h1></body></html>\n")
    board = tmp_path / "board"
    order = WorkOrder(id="WO-PREV-LOOP", title="Preview Loop", goal="Render app", target_files=["index.html"])
    save_drafts([order], board / "drafts")
    queued = move_order(board, order.id, "draft", "queue")
    ports = iter([41001, 41002, 41003, 41004])

    def fake_preview(_url: str) -> tuple[bool, str]:
        return False, f"browser errors: [404] [script] http://127.0.0.1:{next(ports)}/missing.js"

    with patch("factory.runner_gates.check_page_not_blank", side_effect=fake_preview):
        tel = run_work_order(
            queued, repo, board, dataset_path=tmp_path / "ds.jsonl", max_loops=4,
            wake_body_box=False, coder_fn=lambda _p, _r: (0, "tried"),
            gate_fn=lambda _r: (True, False, False, "ok"),
        )
    assert tel.turns == 2
    assert len(list_orders(board, "failed")) == 1


def test_per_slice_commits_and_focused_slice_diff_for_reviewer(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    board = tmp_path / "board"
    save_auto_checkpoint(board, False)
    order = WorkOrder(
        id="WO-SLICE-DIFF", title="Multi Slice", goal="Two slices",
        slices=[
            WorkOrderSlice(id="S1", title="Big First", goal="Write huge file", target_files=["slice1.py"]),
            WorkOrderSlice(id="S2", title="Focused Second", goal="Write slice2", target_files=["slice2.py"]),
        ],
    )
    save_drafts([order], board / "drafts")
    queued = move_order(board, order.id, "draft", "queue")
    seen_diffs: list[str] = []

    def fake_coder(prompt: str, root: Path) -> tuple[int, str]:
        if "Big First" in prompt:
            (root / "slice1.py").write_text("S1 = '" + ("A" * 18000) + "'\n", encoding="utf-8")
        else:
            (root / "extra.py").write_text("EXTRA = 'side'\n", encoding="utf-8")
            (root / "slice2.py").write_text("S2 = 'focused'\n", encoding="utf-8")
        return 0, "ok"

    def fake_review(_o: WorkOrder, diff: str, _g: str) -> ReviewResult:
        seen_diffs.append(diff)
        return ReviewResult(verdict="APPROVE", score=92, summary="Clean")

    run_work_order(
        queued, repo, board, dataset_path=tmp_path / "ds.jsonl", wake_body_box=False,
        coder_fn=fake_coder, gate_fn=lambda _r: (True, False, False, "ok"), review_fn=fake_review,
    )
    log_out = subprocess.run(["git", "log", "--format=%s", "-n", "3"], cwd=repo, check=True, capture_output=True, text=True).stdout
    assert "wip(slice 1/2): Big First" in log_out and "wip(slice 2/2): Focused Second" in log_out
    assert "slice1.py" not in seen_diffs[1] and "slice2.py" in seen_diffs[1]
    assert seen_diffs[1].index("slice2.py") < seen_diffs[1].index("extra.py")
    full_review = get_branch_review(repo, order.id)
    paths = {f["path"] for f in full_review["files"]}
    assert {"slice1.py", "slice2.py", "extra.py"}.issubset(paths)
    assert get_slice_diff(repo, "HEAD", ["slice2.py"]) == ""


def test_lead_dev_always_slice_prompt_and_reviewer_header_on_failed_wo(tmp_path: Path) -> None:
    assert "clarifying questions" not in SYSTEM_PROMPT.lower()
    assert "ALWAYS slice" in SYSTEM_PROMPT and '"status": "ready"' in SYSTEM_PROMPT
    assert LeadDevPlan(status="clarifying", clarifying_questions=["Q?"]).status == "clarifying"

    repo, board = _init_repo(tmp_path / "repo"), tmp_path / "board"
    wo = WorkOrder(id="WO-STALE-FAIL", title="Failed After S1", project="alpha", goal="Test", status="failed")
    (board / "failed").mkdir(parents=True)
    (board / "failed" / f"{wo.id}.json").write_text(wo.model_dump_json(indent=2), encoding="utf-8")
    save_telemetry(board, OrderTelemetry(order_id=wo.id, model="local", score=86, reviewer=ReviewerStats(verdict="APPROVE", score=86)))
    append_turn_log(board, wo.id, "system", "preview_gate", "Blank preview caught")
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(repo, board))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{port}/cauldron", wait_until="networkidle")
            page.locator("#col-failed .wo-card", has_text="WO-STALE-FAIL").click()
            page.locator("#close-dialog-btn").click()
            verdict = (page.locator("#rv-verdict").text_content() or "").strip()
            score = (page.locator("#rv-score").text_content() or "").strip()
            assert verdict in {"FAILED", "GATE FAIL"} and verdict != "APPROVE" and score == "—"
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_hygiene_audit_smoke(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    report = run_audit(repo_root)
    assert all(not items for items in report.values()), report

    (tmp_path / "factory" / "static").mkdir(parents=True)
    (tmp_path / "factory" / "bad.py").write_text("# Send to Cauldron\n" + ("x = 1\n" * 205), encoding="utf-8")
    (tmp_path / "factory" / "static" / "orphan.js").write_text("export function deadHelper() {}\n", encoding="utf-8")
    bad = run_audit(tmp_path)
    assert bad["size_and_nesting"] and bad["stale_phrases"] and bad["unused_js_exports"]
