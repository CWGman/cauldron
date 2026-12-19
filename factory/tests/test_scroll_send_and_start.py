"""Offline unit tests for Scroll Send & Start (auto_start queue bypass & 10-order cap)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory.board import list_orders, stage_dir
from factory.lead_dev import LeadDevPlan
from factory.schemas import WorkOrder
from factory.scroll import stamp_to_cauldron
from factory.scroll_api import handle_scroll_post
from factory.scroll_stamp import MAX_QUEUE_SIZE


def _seed_queue(board_root: Path, count: int) -> None:
    qdir = stage_dir(board_root, "queue")
    qdir.mkdir(parents=True, exist_ok=True)
    for idx in range(1, count + 1):
        wo = WorkOrder(id=f"WO-Q-{idx:03d}", title=f"Queued {idx}", goal="Work", status="queue")
        (qdir / f"{wo.id}.json").write_text(wo.model_dump_json(indent=2) + "\n", encoding="utf-8")


def _fake_ready_plan(*_: Any, **__: Any) -> LeadDevPlan:
    return LeadDevPlan(
        status="ready",
        work_orders=[
            WorkOrder(id="WO-001", title="Core", goal="Add core", target_files=["core.py"]),
            WorkOrder(id="WO-002", title="UI", goal="Add ui", target_files=["ui.js"]),
        ],
    )


def test_stamp_auto_start_queues_sliced_order_directly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("factory.lead_dev.plan_spec", _fake_ready_plan)
    res = stamp_to_cauldron(
        "Auto Start Feature",
        "## Goal\nBuild feature.",
        project="demo",
        board_root=tmp_path,
        use_lead_dev=True,
        auto_start=True,
    )
    assert res["sliced"] is True
    assert res["queued"] is True
    assert "queue_full" not in res
    q_path = Path(res["path"])
    assert q_path.parent == stage_dir(tmp_path, "queue")
    assert q_path.is_file()
    assert not (stage_dir(tmp_path, "draft") / q_path.name).exists()
    saved = WorkOrder.model_validate_json(q_path.read_text(encoding="utf-8"))
    assert saved.status == "queue"
    assert [s.title for s in saved.slices] == ["Core", "UI"]


def test_stamp_auto_start_queues_fallback_order_directly(tmp_path: Path) -> None:
    res = stamp_to_cauldron(
        "Direct Queue",
        "## Goal\nSkip drafts.",
        board_root=tmp_path,
        use_lead_dev=False,
        auto_start=True,
    )
    assert res["sliced"] is False
    assert res["queued"] is True
    saved = WorkOrder.model_validate_json(Path(res["path"]).read_text(encoding="utf-8"))
    assert saved.status == "queue"
    assert len(list_orders(tmp_path, "queue")) == 1
    assert len(list_orders(tmp_path, "draft")) == 0


def test_stamp_auto_start_falls_back_to_draft_when_queue_is_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_queue(tmp_path, MAX_QUEUE_SIZE)
    monkeypatch.setattr("factory.lead_dev.plan_spec", _fake_ready_plan)

    res = stamp_to_cauldron(
        "Overflow Feature",
        "## Goal\nShould stay in draft.",
        board_root=tmp_path,
        use_lead_dev=True,
        auto_start=True,
    )
    assert res["sliced"] is True
    assert res["queued"] is False
    assert res["queue_full"] is True
    d_path = Path(res["path"])
    assert d_path.parent == stage_dir(tmp_path, "draft")
    saved = WorkOrder.model_validate_json(d_path.read_text(encoding="utf-8"))
    assert saved.status == "draft"
    assert len(list_orders(tmp_path, "queue")) == MAX_QUEUE_SIZE
    assert len(list_orders(tmp_path, "draft")) == 1


def test_scroll_api_stamp_wires_auto_start_and_queue_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("factory.lead_dev.plan_spec", _fake_ready_plan)
    board = tmp_path / "board"
    nb = tmp_path / "nb"

    ok_res = handle_scroll_post(
        "/api/scroll/stamp",
        {"title": "Start Now", "spec": "## Goal\nGo.", "slice": True, "auto_start": True},
        notebooks_root=nb,
        board_root=board,
    )
    assert ok_res is not None
    payload, status = ok_res
    assert status == 200
    assert payload["queued"] is True
    assert len(list_orders(board, "queue")) == 1

    _seed_queue(board, MAX_QUEUE_SIZE - 1)
    assert len(list_orders(board, "queue")) == MAX_QUEUE_SIZE

    full_res = handle_scroll_post(
        "/api/scroll/stamp",
        {"title": "Capped", "spec": "## Goal\nWait.", "slice": True, "auto_start": True},
        notebooks_root=nb,
        board_root=board,
    )
    assert full_res is not None
    full_payload, full_status = full_res
    assert full_status == 200
    assert full_payload["queued"] is False
    assert full_payload["queue_full"] is True
    assert len(list_orders(board, "draft")) == 1
