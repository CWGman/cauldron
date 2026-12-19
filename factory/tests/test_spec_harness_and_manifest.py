"""Unit tests for Cauldron-native /spec harness, sandbox tool manifest, and Lead Dev injection."""

from __future__ import annotations

import subprocess
from unittest.mock import patch

from factory.lead_dev import build_lead_dev_prompt
from factory.sandbox import get_sandbox_tool_manifest
from factory.scroll import SKILLS, SPEC_HARNESS
from factory.scroll_skills import SKILLS as SKILL_DEFS
from factory.scroll_skills import SPEC_HARNESS as HARNESS_DEF


def test_spec_harness_and_skill_enforce_cauldron_native_rules() -> None:
    assert SKILLS is SKILL_DEFS
    assert SPEC_HARNESS == HARNESS_DEF

    for text in (SKILLS["/spec"], SPEC_HARNESS):
        assert "3-5 slice" in text
        assert "defer" in text.lower()
        assert "10+ slices" in text
        assert "File-Ownership Table" in text
        assert "module-boundary" in text
        assert "~200-line soft" in text
        assert "~300-line hard" in text
        assert "~200-line soft target" in text
        assert "~300-line hard cap" in text
        assert ".py" in text
        assert "dense one-liners" in text
        assert "<=150" not in text
        assert "zero overlap" in text
        assert "web-static" in text and "web-app" in text
        assert "node --check" in text and "node -e" in text and "grep" in text
        assert "npm install playwright" in text
        assert "npx playwright test" in text
        assert "NEVER" in text
        assert "host preview gate" in text


def test_sandbox_tool_manifest_probes_once_and_caches() -> None:
    fake_stdout = (
        "node=v18.20.4\n"
        "npm=9.2.0\n"
        "python3=Python 3.11.2\n"
        "ruff=ruff 0.17.6\n"
        "pytest=pytest 9.2.0\n"
        "git=git version 2.39.5\n"
    )
    calls: list[tuple[list[str], int | None]] = []

    def _fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        timeout = kwargs.get("timeout")
        calls.append((cmd, timeout if isinstance(timeout, int) else None))
        return subprocess.CompletedProcess(cmd, 0, fake_stdout, "")

    get_sandbox_tool_manifest.cache_clear()
    try:
        with (
            patch("factory.sandbox.sandbox_available", return_value=True),
            patch("factory.sandbox.subprocess.run", side_effect=_fake_run),
        ):
            first = get_sandbox_tool_manifest("cauldron-sandbox:latest")
            second = get_sandbox_tool_manifest("cauldron-sandbox:latest")
    finally:
        get_sandbox_tool_manifest.cache_clear()

    assert first == second
    assert len(calls) == 1
    cmd, timeout = calls[0]
    assert cmd[:5] == ["docker", "run", "--rm", "--network", "none"]
    assert timeout is not None and 0 < timeout <= 10
    for token in (
        "SANDBOX TOOL MANIFEST",
        "node v18.20.4",
        "npm 9.2.0",
        "python3 3.11.2",
        "ruff 0.17.6",
        "pytest 9.2.0",
        "git 2.39.5",
        "no Chromium / Playwright",
    ):
        assert token in first


def test_sandbox_tool_manifest_offline_and_timeout_fallbacks() -> None:
    get_sandbox_tool_manifest.cache_clear()
    try:
        with (
            patch("factory.sandbox.sandbox_available", return_value=False),
            patch("factory.sandbox.subprocess.run") as mock_run,
        ):
            offline = get_sandbox_tool_manifest("cauldron-sandbox:latest")
        assert mock_run.call_count == 0
        assert "offline fallback" in offline
        assert "no Chromium / Playwright" in offline
        for tool in ("node", "npm", "python3", "ruff", "pytest", "git"):
            assert tool in offline

        get_sandbox_tool_manifest.cache_clear()
        with (
            patch("factory.sandbox.sandbox_available", return_value=True),
            patch(
                "factory.sandbox.subprocess.run",
                side_effect=subprocess.TimeoutExpired(["docker"], 5),
            ),
        ):
            timed_out = get_sandbox_tool_manifest("cauldron-sandbox:latest")
        assert "offline fallback" in timed_out
        assert "no Chromium / Playwright" in timed_out

        get_sandbox_tool_manifest.cache_clear()
        with (
            patch("factory.sandbox.sandbox_available", return_value=True),
            patch(
                "factory.sandbox.subprocess.run",
                return_value=subprocess.CompletedProcess(["docker"], 125, "", "daemon error"),
            ),
        ):
            errored = get_sandbox_tool_manifest("cauldron-sandbox:latest")
        assert "offline fallback" in errored
        assert "no Chromium / Playwright" in errored
    finally:
        get_sandbox_tool_manifest.cache_clear()


def test_lead_dev_prompt_injects_sandbox_tool_manifest() -> None:
    fake_manifest = (
        "SANDBOX TOOL MANIFEST (cauldron-sandbox:latest):\n"
        "- Installed: node v18.20.4, npm 9.2.0, python3 3.11.2, ruff 0.17.6, pytest 9.2.0, git 2.39.5\n"
        "- Unavailable: no Chromium / Playwright"
    )
    with patch("factory.lead_dev.get_sandbox_tool_manifest", return_value=fake_manifest):
        prompt = build_lead_dev_prompt(
            "Build a static JS app",
            "=== REPO FILE TREE ===\nindex.html",
        )
    assert fake_manifest in prompt
    assert "node v18.20.4" in prompt
    assert "no Chromium / Playwright" in prompt
