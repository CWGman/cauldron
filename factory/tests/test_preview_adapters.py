"""Unit tests for preview adapters, execution summaries, preview HTTP routes, and preview gate."""

from __future__ import annotations

import http.client
import json
import threading
import urllib.request
from datetime import UTC, datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import pytest

from factory.board import save_telemetry
from factory.preview_adapters import (
    MAX_EXECUTION_OUTPUT_CHARS,
    latest_project_execution,
    resolve_preview_target,
)
from factory.preview_gate import run_preview_gate
from factory.projects import ensure_project_dir, find_preview_entry
from factory.schemas import OrderTelemetry, ReviewerStats, WorkOrder
from factory.scroll_api import handle_scroll_get
from factory.telemetry import append_turn_log
from factory.ui import make_handler


def test_compiled_build_priority_and_find_preview_entry(tmp_path: Path) -> None:
    proj = tmp_path / "app"
    proj.mkdir()
    (proj / "index.html").write_text("<h1>Root</h1>", encoding="utf-8")
    (proj / "build").mkdir()
    (proj / "build" / "index.html").write_text("<h1>Build</h1>", encoding="utf-8")
    t_build = resolve_preview_target(proj)
    assert t_build and t_build["adapter"] == "web-app" and t_build["rel_entry"] == "build/index.html"
    assert find_preview_entry(proj) == "build/index.html"

    (proj / "dist-ui").mkdir()
    (proj / "dist-ui" / "index.html").write_text("<h1>DistUI</h1>", encoding="utf-8")
    assert resolve_preview_target(proj)["rel_entry"] == "dist-ui/index.html"  # type: ignore[index]
    assert find_preview_entry(proj) == "dist-ui/index.html"

    (proj / "dist").mkdir()
    (proj / "dist" / "index.html").write_text("<h1>Dist</h1>", encoding="utf-8")
    t_dist = resolve_preview_target(proj)
    assert t_dist and t_dist["root_dir"] == proj / "dist" and t_dist["rel_entry"] == "dist/index.html"
    assert find_preview_entry(proj) == "dist/index.html"


def test_uncompiled_vite_tsx_vs_static_html(tmp_path: Path) -> None:
    unbuilt = tmp_path / "vite-app"
    unbuilt.mkdir()
    (unbuilt / "index.html").write_text(
        '<html><body><div id="root"></div><script type="module" src="/src/main.tsx"></script></body></html>',
        encoding="utf-8",
    )
    target = resolve_preview_target(unbuilt)
    assert target and target["adapter"] == "web-app-unbuilt" and target["build_ready"] is False
    assert "dist/index.html" in target["error"] and "base: './'" in target["error"]

    vite_cfg = tmp_path / "vite-cfg"
    vite_cfg.mkdir()
    (vite_cfg / "vite.config.ts").write_text("export default { base: './' };\n", encoding="utf-8")
    (vite_cfg / "index.html").write_text('<script type="module" src="/src/main.js"></script>', encoding="utf-8")
    assert resolve_preview_target(vite_cfg)["adapter"] == "web-app-unbuilt"  # type: ignore[index]

    static = tmp_path / "static-site"
    static.mkdir()
    (static / "index.html").write_text('<h1>Static</h1><script src="./app.js"></script>', encoding="utf-8")
    t_static = resolve_preview_target(static)
    assert t_static and t_static["adapter"] == "web-static" and t_static["build_ready"] is True


def test_python_cli_adapter_and_latest_project_execution(tmp_path: Path) -> None:
    py_proj = tmp_path / "cli-tool"
    py_proj.mkdir()
    (py_proj / "cli.py").write_text("print('hi')\n", encoding="utf-8")
    target = resolve_preview_target(py_proj)
    assert target and target["adapter"] == "python-cli" and target["entry"] is None
    assert find_preview_entry(py_proj) is None

    board = tmp_path / "board"
    assert latest_project_execution(board, "cli-tool") is None
    t0 = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    old_wo = WorkOrder(id="WO-OLD", title="Older Run", project="cli-tool", goal="Init", status="failed", created_at=t0)
    new_wo = WorkOrder(
        id="WO-NEW", title="Latest CLI Run", project="cli-tool", goal="Add flags",
        status="complete", created_at=t0, completed_at=t0 + timedelta(minutes=5),
    )
    (board / "failed").mkdir(parents=True)
    (board / "complete").mkdir(parents=True)
    (board / "failed" / "WO-OLD.json").write_text(old_wo.model_dump_json(), encoding="utf-8")
    (board / "complete" / "WO-NEW.json").write_text(new_wo.model_dump_json(), encoding="utf-8")
    huge_out = "x" * (MAX_EXECUTION_OUTPUT_CHARS + 500) + "\nALL TESTS PASSED"
    save_telemetry(
        board,
        OrderTelemetry(
            order_id="WO-NEW", model="local", score=93,
            reviewer=ReviewerStats(verdict="APPROVE", score=93), extra={"gate_out": huge_out},
        ),
    )
    append_turn_log(board, "WO-NEW", "system", "gate_pass", "pytest 4 passed")

    summary = latest_project_execution(board, "cli-tool")
    assert summary is not None
    assert summary["order_id"] == "WO-NEW" and summary["title"] == "Latest CLI Run"
    assert summary["stage"] == "complete" and summary["exit_status"] == "PASS"
    assert summary["verdict"] == "APPROVE" and summary["score"] == 93
    assert len(summary["output"]) <= MAX_EXECUTION_OUTPUT_CHARS
    assert "pytest 4 passed" in summary["output"]


def test_http_preview_root_traversal_info_and_scroll_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, board, projects = tmp_path / "repo", tmp_path / "board", tmp_path / "projects"
    repo.mkdir()
    board.mkdir()
    pdir = ensure_project_dir("web-built", projects_root=projects)
    (pdir / "src").mkdir()
    (pdir / "src" / "App.tsx").write_text("export const App = () => null;\n", encoding="utf-8")
    (pdir / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (pdir / "dist" / "assets").mkdir(parents=True)
    (pdir / "dist" / "index.html").write_text('<script src="./assets/app.js"></script>', encoding="utf-8")
    (pdir / "dist" / "assets" / "app.js").write_text("console.log('compiled');\n", encoding="utf-8")
    (pdir / "dist" / "escape.txt").symlink_to(pdir / "src" / "App.tsx")

    py_dir = ensure_project_dir("py-tool", projects_root=projects)
    (py_dir / "main.py").write_text("print(1)\n", encoding="utf-8")

    monkeypatch.setattr("factory.projects.DEFAULT_PROJECTS_ROOT", projects)
    monkeypatch.setattr("factory.ui_routes.resolve_project_dir", lambda s: ensure_project_dir(s, projects_root=projects) if s in {"web-built", "py-tool"} else None)
    monkeypatch.setattr("factory.scroll_api.ensure_project_dir", lambda s: ensure_project_dir(s, projects_root=projects))

    tree_payload, tree_status = handle_scroll_get("/api/scroll/tree", "project=py-tool", notebooks_root=tmp_path / "nb", repo_root=repo) or ({}, 0)
    assert tree_status == 200 and tree_payload["preview_adapter"] == "python-cli" and tree_payload["preview_entry"] is None

    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(repo, board))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/preview-p/web-built/", timeout=3) as resp:
            assert "./assets/app.js" in resp.read().decode("utf-8")
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/preview-p/web-built/assets/app.js", timeout=3) as resp:
            assert "compiled" in resp.read().decode("utf-8")

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        for bad in (
            "/preview-p/web-built/../src/App.tsx",
            "/preview-p/web-built/%2e%2e/src/App.tsx",
            "/preview-p/web-built/../../etc/passwd",
            "/preview-p/web-built/escape.txt",
            "/preview-p/web-built/../.env",
            "/preview-p/py-tool/",
        ):
            conn.request("GET", bad)
            r = conn.getresponse()
            r.read()
            assert r.status == 404, f"Expected 404 for {bad}, got {r.status}"
        conn.close()

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/preview/info?project=web-built", timeout=3) as resp:
            info = json.loads(resp.read().decode("utf-8"))
        assert info["adapter"] == "web-app" and info["rel_entry"] == "dist/index.html" and info["build_ready"] is True

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/preview/info?project=py-tool", timeout=3) as resp:
            py_info = json.loads(resp.read().decode("utf-8"))
        assert py_info["adapter"] == "python-cli" and py_info["last_run"] is None
    finally:
        server.shutdown()
        server.server_close()


def test_preview_gate_handles_compiled_unbuilt_and_python_cli(tmp_path: Path) -> None:
    board = tmp_path / "board"
    py_repo = tmp_path / "py"
    py_repo.mkdir()
    (py_repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    with patch("factory.preview_gate.check_page_not_blank") as mock_check:
        assert run_preview_gate(py_repo, "WO-PY", board) is None
        mock_check.assert_not_called()

    unbuilt = tmp_path / "unbuilt"
    unbuilt.mkdir()
    (unbuilt / "index.html").write_text('<script type="module" src="/src/main.tsx"></script>', encoding="utf-8")
    err = run_preview_gate(unbuilt, "WO-UNBUILT", board)
    assert err is not None and "base:" in err and "npm run build" in err and "dist/index.html" in err

    built = tmp_path / "built"
    (built / "dist" / "assets").mkdir(parents=True)
    (built / "dist" / "index.html").write_text('<html><body><div id="root"></div><script src="./assets/app.js"></script></body></html>', encoding="utf-8")
    (built / "dist" / "assets" / "app.js").write_text("document.getElementById('root').textContent = 'Compiled OK';\n", encoding="utf-8")
    assert run_preview_gate(built, "WO-BUILT", board) is None
