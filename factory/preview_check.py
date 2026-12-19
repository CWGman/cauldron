"""Playwright blank-page check with structured HTTP asset failure classification."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlsplit

_HARD_RESOURCE_TYPES = frozenset({"document", "script", "stylesheet", "font", "module", "image"})
_SOFT_API_TYPES = frozenset({"fetch", "xhr"})


def _is_favicon_url(url: str) -> bool:
    path = urlsplit(url).path.lower()
    return path == "/favicon.ico" or path.endswith("/favicon.ico")


def _is_api_url(url: str) -> bool:
    path = urlsplit(url).path
    return path == "/api" or path.startswith("/api/")


def classify_http_failure(
    status: int, resource_type: str, url: str
) -> Literal["ignore", "hard", "other"]:
    """Classify an HTTP response for static-only preview checks."""
    if status < 400:
        return "ignore"
    if status == 404 and _is_favicon_url(url):
        return "ignore"
    if status == 404 and resource_type in _SOFT_API_TYPES and _is_api_url(url):
        return "ignore"
    if resource_type in _HARD_RESOURCE_TYPES and not _is_favicon_url(url):
        return "hard"
    return "other"


def format_http_error(status: int, resource_type: str, url: str) -> str:
    """Format a hard static-asset failure with exact status, type, and URL."""
    return f"[{status}] [{resource_type}] {url}"


@dataclass
class PreviewEventCollector:
    """Collect and classify Playwright pageerror, response, requestfailed, and console events."""

    page_errors: list[str] = field(default_factory=list)
    hard_errors: list[str] = field(default_factory=list)
    ignored_urls: set[str] = field(default_factory=set)
    hard_http_urls: set[str] = field(default_factory=set)
    _raw_console_errors: list[tuple[str, str]] = field(default_factory=list)

    def on_pageerror(self, err: object) -> None:
        self.page_errors.append(f"pageerror: {err}")

    def on_response(self, resp: Any) -> None:
        status = int(resp.status)
        if status < 400:
            return
        url, rtype = str(resp.url), str(resp.request.resource_type)
        kind = classify_http_failure(status, rtype, url)
        if kind == "ignore":
            self.ignored_urls.add(url)
            return
        if kind == "hard":
            self.hard_http_urls.add(url)
            self.hard_errors.append(format_http_error(status, rtype, url))

    def on_requestfailed(self, req: Any) -> None:
        url = str(req.url)
        if url in self.ignored_urls or url in self.hard_http_urls:
            return
        rtype = str(req.resource_type)
        if _is_favicon_url(url) or (rtype in _SOFT_API_TYPES and _is_api_url(url)):
            self.ignored_urls.add(url)
            return
        if rtype in _HARD_RESOURCE_TYPES:
            failure = str(req.failure or "requestfailed")
            self.hard_errors.append(f"[failed:{failure}] [{rtype}] {url}")

    def on_console(self, msg: Any) -> None:
        if msg.type != "error":
            return
        loc = msg.location or {}
        loc_url = str(loc.get("url") or "") if isinstance(loc, dict) else ""
        self._raw_console_errors.append((str(msg.text), loc_url))

    def _should_filter_console(self, text: str, loc_url: str) -> bool:
        if "Failed to load resource" not in text:
            return False
        if loc_url and (loc_url in self.ignored_urls or loc_url in self.hard_http_urls):
            return True
        return not loc_url and "404" in text and bool(self.ignored_urls) and not self.hard_http_urls

    def collect_errors(self) -> list[str]:
        console_errs = [
            f"console.error: {text}"
            for text, loc_url in self._raw_console_errors
            if not self._should_filter_console(text, loc_url)
        ]
        return [*self.page_errors, *self.hard_errors, *console_errs]


def check_page_not_blank(url: str, timeout_ms: int = 8000) -> tuple[bool, str]:
    """Verify via headless Chromium that a preview URL renders non-empty DOM without hard errors."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return True, "playwright not installed; skipped"

    collector = PreviewEventCollector()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.on("pageerror", collector.on_pageerror)
            page.on("response", collector.on_response)
            page.on("requestfailed", collector.on_requestfailed)
            page.on("console", collector.on_console)
            page.goto(url, wait_until="networkidle", timeout=timeout_ms)
            body_text = (page.inner_text("body") or "").strip()
            dom_nodes = page.evaluate("document.querySelectorAll('body *').length")
            browser.close()
    except Exception as exc:  # noqa: BLE001
        return False, f"playwright check failed: {exc}"

    errors = collector.collect_errors()
    if errors:
        return False, f"browser errors: {'; '.join(errors[:5])}"
    if not body_text and dom_nodes < 2:
        return False, "rendered page appears blank (empty body text and minimal DOM)"
    return True, f"ok (chars={len(body_text)}, nodes={dom_nodes})"
