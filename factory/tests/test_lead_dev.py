"""Offline unit tests for the read-only Lead Dev (Planner) harness."""

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from factory.lead_dev import (
    SYSTEM_PROMPT,
    build_lead_dev_prompt,
    collect_repo_context,
    infer_stack_profile,
    plan_spec,
    save_drafts,
    strip_code_fences,
)
from factory.profiles import PROFILES
from factory.schemas import WorkOrder


def test_collect_repo_context_skips_env_and_git(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("Rule 1: keep files small.")
    (tmp_path / "app.py").write_text("print('hi')\n")
    (tmp_path / ".env").write_text("SECRET=should_never_appear\n")
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    (git_dir / "config").write_text("[core]\n")

    ctx = collect_repo_context(tmp_path)
    assert "Rule 1: keep files small." in ctx
    assert "app.py" in ctx
    assert ".env" not in ctx
    assert ".git" not in ctx


def test_build_lead_dev_prompt_redacts_secrets() -> None:
    fake_key = "AIza" + "K" * 24
    prompt = build_lead_dev_prompt(
        spec=f"Use key {fake_key} at /home/cole/ai-datacenter",
        repo_context="=== REPO FILE TREE ===\napp.py",
        answers=["Use PostgreSQL"],
        rag_lessons=["Keep modules under 150 lines"],
    )
    assert fake_key not in prompt
    assert "/home/cole" not in prompt
    assert "[REDACTED_API_KEY]" in prompt
    assert "/home/[USER]" in prompt
    assert "Use PostgreSQL" in prompt
    assert "Keep modules under 150 lines" in prompt


def test_plan_spec_clarifying_mode(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("LITELLM_MASTER_KEY", "test-dummy-key")
    inner = json.dumps(
        {
            "status": "clarifying",
            "clarifying_questions": ["Should drafts auto-archive after 7 days?"],
            "work_orders": [],
        }
    )
    fake_body = json.dumps({"choices": [{"message": {"content": inner}}]})
    mock_resp = MagicMock()
    mock_resp.read.return_value = fake_body.encode("utf-8")
    mock_resp.__enter__.return_value = mock_resp

    with patch("factory.lead_dev.urllib.request.urlopen", return_value=mock_resp):
        plan = plan_spec("Build a kanban board", tmp_path)

    assert plan.status == "clarifying"
    assert len(plan.clarifying_questions) == 1
    assert plan.work_orders == []


def test_save_drafts_forces_draft_status_and_safe_filename(tmp_path: Path) -> None:
    order = WorkOrder(id="../WO-001/evil", title="Init", goal="Test", status="queue")
    drafts_dir = tmp_path / "drafts"
    written = save_drafts([order], drafts_dir)

    assert len(written) == 1
    assert written[0].parent == drafts_dir
    assert ".." not in written[0].name
    saved = WorkOrder.model_validate_json(written[0].read_text())
    assert saved.status == "draft"


def test_empty_repo_stack_profile_inference() -> None:
    empty_ctx = "=== REPO FILE TREE ===\n(empty)"

    web_app = infer_stack_profile("Build a React + Vite TypeScript dashboard", empty_ctx)
    assert web_app.name == "web-app"
    web_app_prompt = build_lead_dev_prompt("Build a Vite app with package.json", empty_ctx)
    assert PROFILES["web-app"].prompt_rules in web_app_prompt

    web_static = infer_stack_profile("Create an HTML/CSS/JS game in index.html", empty_ctx)
    assert web_static.name == "web-static"
    web_static_prompt = build_lead_dev_prompt("Build a vanilla HTML and CSS landing page", empty_ctx)
    assert PROFILES["web-static"].prompt_rules in web_static_prompt

    py_cli = infer_stack_profile("Build a Python CLI tool that parses CSV into JSON", empty_ctx)
    assert py_cli.name == "python-cli"
    py_cli_prompt = build_lead_dev_prompt("Add an argparse subcommand for backups", empty_ctx)
    assert PROFILES["python-cli"].prompt_rules in py_cli_prompt


def test_strip_code_fences_handles_think_blocks_and_fences() -> None:
    raw_think_fenced = (
        "<think>\nLet me analyze this spec.\n```draft```\n</think>\n"
        "```json\n{\"status\": \"ready\", \"work_orders\": []}\n```"
    )
    assert json.loads(strip_code_fences(raw_think_fenced)) == {"status": "ready", "work_orders": []}

    raw_unclosed_open = "reasoning before close</think>\n{\"status\": \"ready\", \"work_orders\": []}"
    assert json.loads(strip_code_fences(raw_unclosed_open)) == {"status": "ready", "work_orders": []}

    raw_inner_ticks = json.dumps(
        {"status": "ready", "work_orders": [{"id": "WO-1", "title": "T", "goal": "```py\nx=1\n```"}]}
    )
    assert json.loads(strip_code_fences(raw_inner_ticks))["work_orders"][0]["goal"] == "```py\nx=1\n```"


def test_plan_spec_strips_think_and_uses_300s_timeout_and_high_max_tokens(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("LITELLM_MASTER_KEY", "test-dummy-key")
    inner = (
        "<think>Thinking through 2 slices...</think>\n"
        "```json\n"
        + json.dumps(
            {
                "status": "ready",
                "clarifying_questions": [],
                "work_orders": [
                    {"id": "WO-001", "title": "Core", "goal": "Add core", "target_files": ["core.py"]}
                ],
            }
        )
        + "\n```"
    )
    fake_body = json.dumps({"choices": [{"message": {"content": inner}}]})
    mock_resp = MagicMock()
    mock_resp.read.return_value = fake_body.encode("utf-8")
    mock_resp.__enter__.return_value = mock_resp
    seen: dict[str, object] = {}

    def _fake_open(req: MagicMock, timeout: int = 0) -> MagicMock:
        seen["timeout"] = timeout
        seen["payload"] = json.loads((req.data or b"{}").decode("utf-8"))
        return mock_resp

    with patch("factory.lead_dev.urllib.request.urlopen", side_effect=_fake_open):
        plan = plan_spec("Build a big spec " + ("x" * 10000), tmp_path)

    assert plan.status == "ready"
    assert len(plan.work_orders) == 1
    assert seen["timeout"] == 300
    payload = seen["payload"]
    assert isinstance(payload, dict)
    assert payload["max_tokens"] >= 4096


def test_lead_dev_prompt_includes_relaxed_web_line_cap_and_no_oneliner_rule() -> None:
    assert "~200-line soft target" in SYSTEM_PROMPT
    assert "~300-line hard cap" in SYSTEM_PROMPT
    prompt = build_lead_dev_prompt("Build a canvas game in index.html and app.js", "=== REPO FILE TREE ===\n(empty)")
    assert "~200-line soft target" in prompt
    assert "~300-line hard cap" in prompt
    assert "dense one-liners" in prompt
    assert ".js/.ts/.html/.css" in prompt


def test_lead_dev_prompt_uses_200_soft_300_hard_for_python_without_150_cap() -> None:
    assert "<=150" not in SYSTEM_PROMPT
    assert ".py" in SYSTEM_PROMPT
    assert "~200-line soft target" in SYSTEM_PROMPT
    assert "~300-line hard cap" in SYSTEM_PROMPT

    prompt = build_lead_dev_prompt("Build a Python CLI parser", "=== REPO FILE TREE ===\n(empty)")
    assert "<=150" not in prompt
    assert ".py" in prompt
    assert "~200-line soft target" in prompt
    assert "~300-line hard cap" in prompt
    assert "dense one-liners" in prompt
