"""Offline unit tests for factory.scroll."""

from pathlib import Path
from typing import Any

import pytest

from factory.notebooks import ensure_notebook, save_source
from factory.scroll import SKILLS, SPEC_HARNESS, run_research_turn, stamp_to_cauldron


def test_run_research_turn_with_skill_rag_and_web(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ensure_notebook(tmp_path, "ai-eng", "Be concise.")
    save_source(tmp_path, "ai-eng", "notes.md", "Local GPU has 36GB VRAM.")

    captured: list[list[dict[str, str]]] = []

    def _fake_llm(messages: list[dict[str, str]], **_: Any) -> dict[str, Any]:
        captured.append(messages)
        return {
            "content": "Three sharp questions based on *notes*.",
            "prompt_tokens": 120,
            "completion_tokens": 24,
            "latency_s": 0.4,
            "tps": 60.0,
        }

    monkeypatch.setattr("factory.scroll.call_llm", _fake_llm)
    monkeypatch.setattr(
        "factory.scroll.retrieve_rag",
        lambda q, top_k=3: [{"source": "kb.md", "content": "HNSW index live"}],
    )
    monkeypatch.setattr(
        "factory.scroll.search_searxng",
        lambda q, **_: [{"title": "Docs", "snippet": "Fresh info", "url": "https://example.com"}],
    )

    out = run_research_turn(
        notebook="ai-eng",
        chat_id="chat-1",
        user_text="/grill Check my RAG setup",
        use_web=True,
        use_rag=True,
        root=tmp_path,
    )

    assert out["trace"]["skill"] == "/grill"
    assert out["trace"]["hits"] == 2
    assert out["budget"]["total"] > 0
    assert len(out["chat"]["messages"]) == 2
    sys_msg = captured[0][0]["content"]
    assert "36GB VRAM" in sys_msg and "[RAG]" in sys_msg and "[Web]" in sys_msg


def test_stamp_to_cauldron_creates_draft_work_order(tmp_path: Path) -> None:
    res = stamp_to_cauldron("Add caching", "## Goal\nCache responses.", board_root=tmp_path)
    path = Path(res["path"])
    assert path.exists()
    assert res["order_id"].startswith("WO-")
    assert "Cache responses." in path.read_text(encoding="utf-8")


def test_stamp_to_cauldron_slices_with_lead_dev(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory.lead_dev import LeadDevPlan
    from factory.schemas import WorkOrder

    def _fake_plan(*_: Any, **__: Any) -> LeadDevPlan:
        return LeadDevPlan(
            status="ready",
            work_orders=[
                WorkOrder(id="WO-001", title="Core", goal="Add core.py", target_files=["core.py"]),
                WorkOrder(
                    id="WO-002",
                    title="Tests",
                    goal="Add tests",
                    target_files=["test_core.py"],
                    depends_on=["WO-001"],
                ),
            ],
        )

    monkeypatch.setattr("factory.lead_dev.plan_spec", _fake_plan)
    res = stamp_to_cauldron(
        "Build core",
        "## Goal\nBuild core + tests.",
        project="demo",
        board_root=tmp_path,
        use_lead_dev=True,
    )
    assert res["sliced"] is True
    assert res["count"] == 2
    assert len(res["order_ids"]) == 1
    saved = WorkOrder.model_validate_json(Path(res["path"]).read_text(encoding="utf-8"))
    assert [s.title for s in saved.slices] == ["Core", "Tests"]


def test_spec_skill_allows_multi_file_milestones() -> None:
    spec_prompt = SKILLS["/spec"]
    assert "1-2 files" not in spec_prompt
    assert "<=150 lines" not in spec_prompt
    assert "1-2 files" not in SPEC_HARNESS
    assert "2-6 file" in spec_prompt
    assert "Lead Dev" in spec_prompt


def test_turn_1_budget_includes_new_user_and_assistant_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    long_reply = "Spec section " * 800  # ~2600 estimated tokens

    def _fake_llm(_messages: list[dict[str, str]], **_: Any) -> dict[str, Any]:
        return {
            "content": long_reply,
            "prompt_tokens": 80,
            "completion_tokens": 2600,
            "latency_s": 1.2,
            "tps": 80.0,
        }

    monkeypatch.setattr("factory.scroll.call_llm", _fake_llm)
    out = run_research_turn(
        notebook="_chats",
        chat_id="fresh-turn-1",
        user_text="/spec Build a browser game",
        root=tmp_path,
    )

    budget = out["budget"]
    assert budget["history"] > 2000
    assert budget["total"] == (
        budget["instructions"] + budget["sources"] + budget["grounding"] + budget["history"]
    )
    assert budget["total"] > budget["instructions"]


def test_stamp_fallback_logs_to_stderr_and_surfaces_fallback_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from factory.scroll_api import handle_scroll_post

    def _boom(*_: Any, **__: Any) -> Any:
        raise TimeoutError("timed out after 300s waiting for Lead Dev")

    monkeypatch.setattr("factory.lead_dev.plan_spec", _boom)
    result = handle_scroll_post(
        "/api/scroll/stamp",
        {"title": "Big Spec", "spec": "## Goal\nBuild it.", "project": "general", "slice": True},
        notebooks_root=tmp_path / "nb",
        board_root=tmp_path / "board",
    )
    assert result is not None
    payload, _status = result
    assert payload["sliced"] is False
    assert "TimeoutError" in payload["fallback_reason"]
    assert "timed out" in payload["fallback_reason"]
    stderr = capsys.readouterr().err
    assert "[scroll_stamp]" in stderr
    assert "TimeoutError" in stderr


def test_stamp_tracks_in_flight_slicing_and_clears_on_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory.ui_state import get_slicing_jobs

    seen_in_flight: list[list[dict[str, str]]] = []

    def _boom(*_: Any, **__: Any) -> Any:
        seen_in_flight.append(get_slicing_jobs())
        raise RuntimeError("slicing failed")

    monkeypatch.setattr("factory.lead_dev.plan_spec", _boom)
    assert get_slicing_jobs() == []
    stamp_to_cauldron(
        "My Spec", "## Goal\nDo work.", project="alpha", board_root=tmp_path, use_lead_dev=True
    )
    assert len(seen_in_flight) == 1
    assert len(seen_in_flight[0]) == 1
    assert seen_in_flight[0][0]["title"] == "My Spec"
    assert seen_in_flight[0][0]["project"] == "alpha"
    assert seen_in_flight[0][0]["started_at"]
    assert get_slicing_jobs() == []
