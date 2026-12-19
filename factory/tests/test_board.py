"""Offline unit tests for the shared Kanban board state machine."""

import json
from pathlib import Path

from factory.board import (
    append_dataset_record,
    delete_order,
    list_orders,
    move_order,
    next_order_id,
    save_telemetry,
)
from factory.lead_dev import save_drafts
from factory.schemas import OrderTelemetry, ReviewResult, WorkOrder
from factory.telemetry import append_turn_log


def test_move_order_updates_stage_writes_event_and_redacts_note(tmp_path: Path) -> None:
    order = WorkOrder(id="WO-001", title="Test Move", goal="Verify transitions")
    save_drafts([order], tmp_path / "drafts")

    fake_key = "AIza" + "B" * 24
    moved = move_order(
        tmp_path,
        "WO-001",
        "draft",
        "queue",
        steering_note=f"Avoid leaking {fake_key}",
    )

    assert moved.status == "queue"
    assert list_orders(tmp_path, "draft") == []
    assert len(list_orders(tmp_path, "queue")) == 1
    assert fake_key not in moved.steering_notes[0]
    assert "[REDACTED_API_KEY]" in moved.steering_notes[0]

    event = json.loads((tmp_path / "meta" / "last_event.json").read_text())
    assert event["order_id"] == "WO-001"
    assert event["from_stage"] == "draft"
    assert event["to_stage"] == "queue"


def test_save_telemetry_and_append_dataset_record_redacts_secrets(tmp_path: Path) -> None:
    tel = OrderTelemetry(order_id="WO-001", model="local-qwen36-moe-abliterated", turns=3, score=94)
    out = save_telemetry(tmp_path, tel)
    loaded = OrderTelemetry.model_validate_json(out.read_text())
    assert loaded.turns == 3
    assert loaded.score == 94

    order = WorkOrder(id="WO-001", title="Dataset", goal="Log cleanly")
    review = ReviewResult(verdict="APPROVE", score=94, summary="Good")
    fake_key = "AIza" + "C" * 24
    ds_path = tmp_path / "datasets" / "work_orders.jsonl"
    append_dataset_record(ds_path, order, f"+SECRET='{fake_key}'\n+path='/home/cole/x'", review)

    raw_line = ds_path.read_text().strip()
    assert fake_key not in raw_line
    assert "/home/cole" not in raw_line
    row = json.loads(raw_line)
    assert "[REDACTED_API_KEY]" in row["git_diff"]
    assert "/home/[USER]" in row["git_diff"]


def test_delete_order_removes_stale_meta_json_and_turn_log(tmp_path: Path) -> None:
    order_id = next_order_id(tmp_path, "demo")
    order = WorkOrder(id=order_id, title="Ephemeral", project="demo", goal="Test delete")
    save_drafts([order], tmp_path / "drafts")
    save_telemetry(tmp_path, OrderTelemetry(order_id=order_id, model="local-coder", turns=2))
    append_turn_log(tmp_path, order_id, "coder", "run", "Old log entry")

    meta_json = tmp_path / "meta" / f"{order_id}.json"
    meta_log = tmp_path / "meta" / f"{order_id}_log.jsonl"
    assert meta_json.is_file()
    assert meta_log.is_file()

    deleted_stage = delete_order(tmp_path, order_id)
    assert deleted_stage == "draft"
    assert not (tmp_path / "drafts" / f"{order_id}.json").exists()
    assert not meta_json.exists()
    assert not meta_log.exists()

    # Reusing the daily sequence ID must not inherit any stale logs
    reused_id = next_order_id(tmp_path, "demo")
    assert reused_id == order_id
    assert not (tmp_path / "meta" / f"{reused_id}_log.jsonl").exists()
