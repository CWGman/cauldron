"""Unit tests for Wave 3 UX upgrades: blueprint phase pop, queue priority, and Scroll reasoning."""

from __future__ import annotations

import json
from http import HTTPStatus
from pathlib import Path

import pytest

from factory import blueprint as bp_mod
from factory import notebooks as nb_store
from factory import scroll as scroll_mod
from factory.board import list_orders
from factory.lead_dev import save_drafts
from factory.projects import ensure_project_dir
from factory.queue_order import reorder_queue_order
from factory.schemas import WorkOrder
from factory.ui_routes import dispatch_post


def test_commit_blueprint_phase_pops_shipped_upcoming_phase(tmp_path: Path) -> None:
    nb_root, proj_root = tmp_path / "notebooks", tmp_path / "projects"
    nb_store.ensure_bucket(nb_root, "roadmap-app", kind="project", projects_root=proj_root)
    ensure_project_dir("roadmap-app", projects_root=proj_root)

    bp_mod.save_blueprint(
        nb_root,
        "roadmap-app",
        {
            "slots": {"core_goal": "Dark Mode Toggle — add light/dark switcher"},
            "upcoming_phases": [
                {"title": "Dark Mode Toggle", "summary": "Theme switcher"},
                {"title": "CSV Export", "summary": "Download table rows as CSV"},
                {"title": "Keyboard Shortcuts", "summary": "Add hotkeys"},
            ],
        },
        user_edit=True,
        projects_root=proj_root,
    )
    committed = bp_mod.commit_blueprint_phase(nb_root, "roadmap-app", "WO-101", projects_root=proj_root)
    titles = [item["title"] for item in committed["upcoming_phases"]]
    assert "Dark Mode Toggle" not in titles
    assert titles == ["CSV Export", "Keyboard Shortcuts"]

    # Case-insensitive summary substring match also pops the shipped milestone
    bp_mod.save_blueprint(
        nb_root,
        "roadmap-app",
        {"slots": {"core_goal": "Ship download table rows as csv with headers"}},
        user_edit=True,
        projects_root=proj_root,
    )
    committed2 = bp_mod.commit_blueprint_phase(nb_root, "roadmap-app", "WO-102", projects_root=proj_root)
    assert [item["title"] for item in committed2["upcoming_phases"]] == ["Keyboard Shortcuts"]


def test_queue_priority_sorting_and_reorder_api(tmp_path: Path) -> None:
    repo, board = tmp_path / "repo", tmp_path / "board"
    repo.mkdir()
    qdir = board / "queue"
    save_drafts(
        [
            WorkOrder(id="WO-001", title="First", goal="G1", status="queue"),
            WorkOrder(id="WO-002", title="Second", goal="G2", status="queue"),
            WorkOrder(id="WO-003", title="Quick Fix", goal="G3", status="queue"),
        ],
        qdir,
    )
    # Strip priority field from WO-001 to verify backward-compatible default 0
    raw1 = json.loads((qdir / "WO-001.json").read_text(encoding="utf-8"))
    raw1.pop("priority", None)
    (qdir / "WO-001.json").write_text(json.dumps(raw1, indent=2), encoding="utf-8")

    assert [o.id for o in list_orders(board, "queue")] == ["WO-001", "WO-002", "WO-003"]
    assert list_orders(board, "queue")[0].priority == 0

    payload, status = dispatch_post("/api/reorder-queue", {"order_id": "WO-003", "direction": "up"}, repo, board)
    assert status == HTTPStatus.OK and payload["queue"] == ["WO-001", "WO-003", "WO-002"]
    assert [o.id for o in list_orders(board, "queue")] == ["WO-001", "WO-003", "WO-002"]

    payload2, status2 = dispatch_post("/api/reorder-queue", {"order_id": "WO-003", "direction": "up"}, repo, board)
    assert status2 == HTTPStatus.OK and payload2["queue"] == ["WO-003", "WO-001", "WO-002"]
    ordered = list_orders(board, "queue")
    assert [o.id for o in ordered] == ["WO-003", "WO-001", "WO-002"]
    assert ordered[0].priority > ordered[1].priority > ordered[2].priority

    down_res = reorder_queue_order(board, "WO-003", "down")
    assert [o.id for o in down_res] == ["WO-001", "WO-003", "WO-002"]

    with pytest.raises(ValueError):
        reorder_queue_order(board, "WO-003", "sideways")


def test_scroll_persists_bounded_reasoning_on_assistant_messages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nb_root = tmp_path / "notebooks"
    long_thought = "reason-step " * 500  # > 4000 chars

    monkeypatch.setattr(
        scroll_mod,
        "call_llm",
        lambda *_a, **_k: {
            "content": "Concise final answer.",
            "reasoning_content": long_thought,
            "prompt_tokens": 20,
            "completion_tokens": 10,
            "latency_s": 0.1,
            "tps": 100.0,
        },
    )
    out1 = scroll_mod.run_research_turn(notebook="_chats", chat_id="r1", user_text="Explain", root=nb_root)
    saved1 = nb_store.load_chat(nb_root, "_chats", "r1")
    msg1 = saved1["messages"][-1]
    assert out1["reply"] == "Concise final answer."
    assert msg1["reasoning"] and len(msg1["reasoning"]) <= 4000
    assert msg1["reasoning"].startswith("reason-step")

    monkeypatch.setattr(
        scroll_mod,
        "call_llm",
        lambda *_a, **_k: {
            "content": "<think>Check edge cases first.</think>\nClean visible reply.",
            "prompt_tokens": 15,
            "completion_tokens": 12,
            "latency_s": 0.1,
            "tps": 120.0,
        },
    )
    out2 = scroll_mod.run_research_turn(notebook="_chats", chat_id="r2", user_text="Plan", root=nb_root)
    msg2 = nb_store.load_chat(nb_root, "_chats", "r2")["messages"][-1]
    assert out2["reply"] == "Clean visible reply." and "<think>" not in msg2["content"]
    assert msg2["reasoning"] == "Check edge cases first."

    monkeypatch.setattr(
        scroll_mod,
        "call_llm",
        lambda *_a, **_k: {
            "content": "No thoughts needed.",
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "latency_s": 0.05,
            "tps": 100.0,
        },
    )
    scroll_mod.run_research_turn(notebook="_chats", chat_id="r3", user_text="Hi", root=nb_root)
    msg3 = nb_store.load_chat(nb_root, "_chats", "r3")["messages"][-1]
    assert "reasoning" not in msg3

    # Also verify call_llm itself extracts LiteLLM reasoning_content
    monkeypatch.setattr(
        scroll_mod,
        "post_chat_with_fallback",
        lambda *_a, **_k: (
            {
                "choices": [{"message": {"content": "Answer", "reasoning_content": "Internal chain"}}],
                "usage": {"prompt_tokens": 8, "completion_tokens": 4},
            },
            None,
        ),
    )
    direct = scroll_mod._ORIG_CALL_LLM([{"role": "user", "content": "test"}])
    assert direct["content"] == "Answer" and direct["reasoning"] == "Internal chain"
