"""Adapter-aware Playwright blank-page preview gate for Cauldron runner."""

from __future__ import annotations

import functools
import http.server
import socketserver
import threading
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from factory.preview_adapters import UNBUILT_WEB_ERROR, resolve_preview_target
from factory.preview_check import check_page_not_blank
from factory.telemetry import append_turn_log

PageCheckFn = Callable[[str], tuple[bool, str]]


class _QuietPreviewHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return

    def _serve_missing_favicon(self) -> bool:
        if urlsplit(self.path).path != "/favicon.ico":
            return False
        if (Path(self.directory) / "favicon.ico").is_file():
            return False
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()
        return True

    def do_GET(self) -> None:
        if self._serve_missing_favicon():
            return
        super().do_GET()

    def do_HEAD(self) -> None:
        if self._serve_missing_favicon():
            return
        super().do_HEAD()


def _serve_and_check(root_dir: Path, entry: str, checker: PageCheckFn) -> tuple[bool, str]:
    handler = functools.partial(_QuietPreviewHandler, directory=str(root_dir))
    with socketserver.TCPServer(("127.0.0.1", 0), handler) as httpd:
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            return checker(f"http://127.0.0.1:{port}/{entry}")
        finally:
            httpd.shutdown()


def run_preview_gate(
    repo_root: Path,
    order_id: str,
    board_root: Path,
    *,
    slice_label: str | None = None,
    check_fn: PageCheckFn | None = None,
) -> str | None:
    """Return failure feedback if a web preview fails or is unbuilt, else None."""
    target = resolve_preview_target(repo_root)
    if target is None or target["adapter"] == "python-cli":
        return None
    if target["adapter"] == "web-app-unbuilt":
        reason = target.get("error") or UNBUILT_WEB_ERROR
        append_turn_log(
            board_root, order_id, "system", "preview_gate",
            f"Unbuilt web-app caught: {reason}", slice_label=slice_label,
        )
        return (
            f"Playwright preview gate failed: {reason} "
            'Configure `base: "./"` in vite.config.* and run `npm run build` to emit `dist/index.html`.'
        )
    entry = str(target.get("entry") or "")
    root_dir = Path(target["root_dir"])
    if not entry or not (root_dir / entry).is_file():
        return None
    ok_page, page_reason = _serve_and_check(root_dir, entry, check_fn or check_page_not_blank)
    if ok_page:
        return None
    append_turn_log(
        board_root, order_id, "system", "preview_gate",
        f"Blank preview caught: {page_reason}", slice_label=slice_label,
    )
    return f"Playwright preview check failed: {page_reason}"
