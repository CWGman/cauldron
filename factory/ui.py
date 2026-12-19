"""Zero-dependency HTTP server and CLI entrypoint for the Cauldron 16-bit village UI."""

import argparse
import json
import mimetypes
import os
import threading
import time
import urllib.error
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from factory.merge_guard import ActiveOrderConflictError
from factory.pause_ctrl import SystemPausedError
from factory.redact import redact_text
from factory.scroll_errors import UpstreamHTTPError, parse_http_error
from factory.ui_metrics import (
    DCGM_URLS,
    compute_overall_stats,
    fetch_gpu_summary,
    load_order_details,
)
from factory.ui_routes import MAX_QUEUE_SIZE, STATIC_DIR, dispatch_get, dispatch_post
from factory.ui_state import (
    DEFAULT_GATES,
    PREVIEW_BLOCKED_NAMES,
    PREVIEW_BLOCKED_SUFFIXES,
    PREVIEW_CANDIDATES,
    STAGES,
    build_state_payload,
    handle_scroll_post,
    load_gates,
    resolve_active_worker,
    save_gates,
    toggle_hero_in_the_loop,
)

MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
}

__all__ = [
    "DCGM_URLS", "DEFAULT_GATES", "MAX_QUEUE_SIZE", "MIME_TYPES", "PREVIEW_BLOCKED_NAMES",
    "PREVIEW_BLOCKED_SUFFIXES", "PREVIEW_CANDIDATES", "STAGES", "STATIC_DIR",
    "build_state_payload", "compute_overall_stats", "fetch_gpu_summary", "handle_scroll_post",
    "load_gates", "load_order_details", "main", "make_handler", "resolve_active_worker",
    "save_gates", "toggle_hero_in_the_loop",
]


def _error_response(exc: Exception) -> tuple[dict[str, Any], int]:
    if isinstance(exc, (SystemPausedError, ActiveOrderConflictError)):
        return {"error": str(exc)}, HTTPStatus.CONFLICT
    if isinstance(exc, UpstreamHTTPError):
        return {"error": exc.message, "status": exc.status_code}, exc.status_code
    if isinstance(exc, urllib.error.HTTPError):
        code, msg = parse_http_error(exc)
        return {"error": msg, "status": code}, code
    if isinstance(exc, (ValueError, KeyError, RuntimeError, OSError)):
        return {"error": redact_text(str(exc))}, HTTPStatus.BAD_REQUEST
    return {"error": redact_text(str(exc)) or "Internal server error"}, HTTPStatus.INTERNAL_SERVER_ERROR


class _CauldronHandlerBase(BaseHTTPRequestHandler):
    repo_root: Path
    board_root: Path

    def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _send_file(self, file_path: Path) -> None:
        if not file_path.is_file():
            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
            return
        data = file_path.read_bytes()
        ctype = MIME_TYPES.get(file_path.suffix) or mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_download(self, payload: tuple[bytes, str, str], status: int = HTTPStatus.OK) -> None:
        data, ctype, filename = payload
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        kind, payload, status = dispatch_get(parsed.path, parsed.query, self.repo_root, self.board_root)
        if kind == "file":
            self._send_file(payload)
        elif kind == "download":
            self._send_download(payload, status)
        else:
            self._send_json(payload, status)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        try:
            payload, status = dispatch_post(path, self._read_json(), self.repo_root, self.board_root)
            self._send_json(payload, status)
        except Exception as exc:  # noqa: BLE001
            payload, status = _error_response(exc)
            self._send_json(payload, status)

    do_DELETE = do_POST

    def log_message(self, format: str, *args: object) -> None:
        return


def make_handler(repo_root: Path, board_root: Path) -> type[BaseHTTPRequestHandler]:
    """Create a request handler bound to repo_root and board_root."""

    class CauldronHandler(_CauldronHandlerBase):
        pass

    CauldronHandler.repo_root = repo_root
    CauldronHandler.board_root = board_root
    return CauldronHandler


def _load_gateway_env() -> None:
    for env_path in (Path(".env"), Path("gateway/.env")):
        if not env_path.is_file():
            continue
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _start_background_runner(repo_root: Path, board_root: Path, poll_s: float = 3.0) -> None:
    from factory.runner import process_next_queued

    def _loop() -> None:
        while True:
            try:
                tel = process_next_queued(repo_root.resolve(), board_root.resolve())
                if tel is not None:
                    verdict = tel.reviewer.verdict if tel.reviewer else "NONE"
                    print(
                        f"[runner] Finished {tel.order_id} | verdict={verdict} | {tel.duration_s}s",
                        flush=True,
                    )
            except Exception as exc:  # noqa: BLE001
                print(f"[runner] Error: {exc}", flush=True)
            time.sleep(poll_s)

    threading.Thread(target=_loop, name="cauldron-runner", daemon=True).start()


def main() -> None:
    _load_gateway_env()
    parser = argparse.ArgumentParser(description="Run the Cauldron UI server.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--board", type=Path, default=Path("work_orders"))
    parser.add_argument("--no-runner", action="store_true", help="Disable live background runner.")
    args = parser.parse_args()
    if not args.no_runner:
        _start_background_runner(args.repo, args.board)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(args.repo, args.board))
    print(f"Cauldron UI running at http://{args.host}:{args.port} (repo={args.repo})", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
