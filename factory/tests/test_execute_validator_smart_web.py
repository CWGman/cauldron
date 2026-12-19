"""Tests for /execute skill, Lead Dev pre-handoff validator/retry, smart web rewriter, and persisted hits."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from factory.lead_dev import (
    SYSTEM_PROMPT,
    LeadDevPlan,
    build_lead_dev_prompt,
    plan_spec,
)
from factory.lead_dev_validate import validate_and_sanitize_plan
from factory.notebooks import ensure_notebook, load_chat
from factory.schemas import WorkOrder
from factory.scroll import SKILLS, run_research_turn
from factory.scroll_budget import MAX_GROUNDING_SNIPPET_CHARS, MAX_GROUNDING_TOTAL_CHARS
from factory.scroll_skills import apply_skill
from factory.web_search import rewrite_search_queries, search_searxng_multi


def _mock_resp(payload: dict[str, Any]) -> MagicMock:
    resp = MagicMock()
    resp.read.return_value = json.dumps(payload).encode("utf-8")
    resp.__enter__.return_value = resp
    return resp


def test_execute_skill_phase_targeting_and_spec_injection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "/execute" in SKILLS
    directive = SKILLS["/execute"]
    assert "PROJECT_SPEC.md" in directive and "3-5 atomic slices" in directive and "Send & Start" in directive

    cmd, body_default = apply_skill("/execute")
    assert cmd == "/execute" and "next unbuilt phase" in body_default
    cmd2, body_p2 = apply_skill("/execute phase 2")
    assert cmd2 == "/execute" and "Target Phase / Focus: phase 2" in body_p2

    proj_dir = tmp_path / "projects" / "demo-proj"
    proj_dir.mkdir(parents=True)
    (proj_dir / "PROJECT_SPEC.md").write_text("# Demo\n## Phase 1\nDone\n## Phase 2\nBuild API\n", encoding="utf-8")
    (proj_dir / "app.py").write_text("def existing():\n    return 1\n", encoding="utf-8")

    ensure_notebook(tmp_path / "nb", "demo-proj")
    captured: list[list[dict[str, str]]] = []
    monkeypatch.setattr("factory.projects.DEFAULT_PROJECTS_ROOT", tmp_path / "projects")
    for mod in ("factory.scroll.resolve_project_dir", "factory.scroll_skills.resolve_project_dir"):
        monkeypatch.setattr(mod, lambda slug, projects_root=tmp_path / "projects": proj_dir if slug == "demo-proj" else None)
    monkeypatch.setattr(
        "factory.scroll.call_llm",
        lambda msgs, **_: captured.append(msgs) or {"content": "Phase 2", "prompt_tokens": 50, "completion_tokens": 20, "latency_s": 0.1, "tps": 200.0},
    )

    out = run_research_turn(notebook="demo-proj", chat_id="exec-1", user_text="/execute phase 2", root=tmp_path / "nb")
    assert out["trace"]["skill"] == "/execute"
    user_msg, sys_msg = captured[0][-1]["content"], captured[0][0]["content"]
    assert "Target Phase / Focus: phase 2" in user_msg
    assert "Current PROJECT_SPEC.md" in user_msg and "## Phase 2" in user_msg
    assert "app.py" in sys_msg and "def existing()" in sys_msg


def test_validate_and_sanitize_plan_rules_and_auto_fixes() -> None:
    # Auto-sanitization: ruff check -> ruff check --isolated, strip blanks, cap to 3 tests
    clean_plan = LeadDevPlan(
        status="ready",
        work_orders=[
            WorkOrder(
                id="WO-001", title="Core", goal="Add core", target_files=["core.py"],
                acceptance_tests=["  ", "ruff check core.py", "ruff check --isolated other.py", "pytest -q", "node --check a.js"],
            )
        ],
    )
    sanitized, errors = validate_and_sanitize_plan(clean_plan)
    assert errors == []
    assert sanitized.work_orders[0].acceptance_tests == [
        "ruff check --isolated core.py",
        "ruff check --isolated other.py",
        "pytest -q",
    ]

    # Hard validations: \n in python -c / node -e, banned browser tools, bad paths, >6 slices, missing title/goal
    bad_orders = [
        WorkOrder(id="WO-1", title="", goal="", target_files=[], acceptance_tests=[r'python -c "import a\nprint(1)"']),
        WorkOrder(id="WO-2", title="Web", goal="Test", target_files=["/etc/passwd"], acceptance_tests=['node -e "const x=1;\nconsole.log(x)"', "npx playwright test"]),
        WorkOrder(id="WO-3", title="Sec", goal="Env", target_files=["../evil.py", "gateway/.env"], acceptance_tests=["pytest -m selenium"]),
        *(WorkOrder(id=f"WO-{i}", title=f"T{i}", goal=f"G{i}", target_files=[f"f{i}.py"]) for i in range(4, 8)),
    ]
    _, errs = validate_and_sanitize_plan(LeadDevPlan(status="ready", work_orders=bad_orders))
    joined = "\n".join(errs)
    assert "max 6" in joined
    assert "missing required title" in joined and "missing required goal" in joined
    assert "target_files cannot be empty" in joined
    assert "absolute path" in joined and "path traversal" in joined and ".env or secret" in joined
    assert "python -c / node -e" in joined and "banned browser-automation tool" in joined


def test_lead_dev_retries_once_on_broken_python_c_and_updates_prompt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert "ruff check --isolated" in SYSTEM_PROMPT and "python -c" in SYSTEM_PROMPT
    prompt_txt = build_lead_dev_prompt("Build parser", "=== REPO FILE TREE ===\napp.py")
    assert "ruff check --isolated" in prompt_txt and "python -c" in prompt_txt

    monkeypatch.setenv("LITELLM_MASTER_KEY", "test-key")
    bad_json = json.dumps({
        "status": "ready", "clarifying_questions": [],
        "work_orders": [{
            "id": "WO-001", "title": "Parser", "goal": "Build parser", "target_files": ["parser.py"],
            "acceptance_tests": [r'python -c "import parser\nassert parser.run()"', "ruff check parser.py"],
        }],
    })
    fixed_json = json.dumps({
        "status": "ready", "clarifying_questions": [],
        "work_orders": [{
            "id": "WO-001", "title": "Parser", "goal": "Build parser", "target_files": ["parser.py", "test_parser.py"],
            "acceptance_tests": ["pytest test_parser.py -q", "ruff check parser.py"],
        }],
    })
    sent_payloads: list[dict[str, Any]] = []
    replies = iter([bad_json, fixed_json])

    def _fake_open(req: Any, timeout: int = 0) -> MagicMock:
        sent_payloads.append(json.loads((req.data or b"{}").decode("utf-8")))
        return _mock_resp({"choices": [{"message": {"content": next(replies)}}]})

    with patch("factory.lead_dev.urllib.request.urlopen", side_effect=_fake_open):
        plan = plan_spec("Build parser", tmp_path)

    assert len(sent_payloads) == 2
    retry_user = sent_payloads[1]["messages"][-1]["content"]
    assert "python -c / node -e" in retry_user
    assert plan.work_orders[0].acceptance_tests == ["pytest test_parser.py -q", "ruff check --isolated parser.py"]


def test_smart_web_query_rewriter_fallback_dedup_and_persisted_retrieval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Rewriter passes max_tokens=80, thinking_level="off" and parses JSON array
    seen_kw: dict[str, Any] = {}

    def _fake_rewriter_llm(msgs: list[dict[str, str]], **kw: Any) -> dict[str, Any]:
        seen_kw.update(kw)
        assert "previous turn" in msgs[-1]["content"]
        return {"content": '["python 3.14 release notes", "ruff isolated flag"]'}

    queries = rewrite_search_queries("Check latest ruff + python", last_turn_context="previous turn", llm_fn=_fake_rewriter_llm)
    assert queries == ["python 3.14 release notes", "ruff isolated flag"]
    assert seen_kw["max_tokens"] == 80 and seen_kw["thinking_level"] == "off"

    # Graceful fallback on timeout/error
    fb = rewrite_search_queries(
        "fallback query", llm_fn=lambda *_a, **_k: (_ for _ in ()).throw(TimeoutError("timed out"))
    )
    assert fb == ["fallback query"]

    # Deduplication across multi-query hits
    deduped = search_searxng_multi(
        ["q1", "q2"],
        web_fn=lambda q, **_: [
            {"title": "Same", "snippet": "dup", "url": "https://docs.example/a"},
            {"title": f"Unique {q}", "snippet": "body", "url": f"https://docs.example/{q}"},
        ],
    )
    assert len(deduped) == 3

    # End-to-end persistence of retrieval (queries + clipped hits) in chat JSON
    ran_queries: list[str] = []
    monkeypatch.setattr("factory.scroll.rewrite_web_queries", lambda *_a, **_k: ["q-alpha", "q-beta"])
    monkeypatch.setattr(
        "factory.scroll.search_searxng",
        lambda q, **_: ran_queries.append(q) or [{"title": f"Hit {q}", "snippet": "W" * 5000, "url": f"https://ex.test/{q}"}],
    )
    monkeypatch.setattr(
        "factory.scroll.call_llm",
        lambda *_a, **_k: {"content": "Grounded answer", "prompt_tokens": 80, "completion_tokens": 15, "latency_s": 0.2, "tps": 75.0},
    )

    out = run_research_turn(notebook="_chats", chat_id="persist-hits", user_text="research topic", use_web=True, root=tmp_path)
    assert ran_queries == ["q-alpha", "q-beta"] and out["web_queries"] == ["q-alpha", "q-beta"]
    persisted = load_chat(tmp_path, "_chats", "persist-hits")["messages"][-1]["retrieval"]
    assert persisted["queries"] == ["q-alpha", "q-beta"] and len(persisted["hits"]) == 2
    assert all(len(h["snippet"]) <= MAX_GROUNDING_SNIPPET_CHARS for h in persisted["hits"])
    assert sum(len(h["snippet"]) for h in persisted["hits"]) <= MAX_GROUNDING_TOTAL_CHARS
