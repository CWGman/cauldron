"""Offline unit tests for fresh vs. incremental spec detection and stamp routing."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory.lead_dev import LeadDevPlan
from factory.projects import detect_spec_mode, ensure_project_dir
from factory.schemas import WorkOrder
from factory.scroll_stamp import stamp_to_cauldron


def test_detect_spec_mode_distinguishes_fresh_and_incremental() -> None:
    base_spec = (
        "# Budget Tracker\n"
        "## Goal\n"
        "Track monthly household expenses.\n"
        "## Features\n"
        "- Add expense form\n"
        "- Category totals\n"
        "- CSV export\n"
    )
    assert detect_spec_mode(None, base_spec) == "fresh"
    assert detect_spec_mode("   \n", base_spec) == "fresh"

    incremental = base_spec + "- Dark mode toggle\n"
    assert detect_spec_mode(base_spec, incremental) == "incremental"

    new_title_spec = base_spec.replace("# Budget Tracker", "# Habit Tracker")
    assert detect_spec_mode(base_spec, new_title_spec) == "fresh"

    rewritten_same_title = (
        "# Budget Tracker\n"
        "## Architecture\n"
        "Build a distributed Rust event bus with WebSockets.\n"
        "## Modules\n"
        "- broker.rs\n"
        "- protocol.rs\n"
        "- metrics.rs\n"
        "## Benchmarks\n"
        "- Sustain 100k msg/s under load\n"
    )
    assert detect_spec_mode(base_spec, rewritten_same_title) == "fresh"


def test_stamp_to_cauldron_routes_full_spec_vs_diff_and_reports_spec_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    board = tmp_path / "board"
    projects = tmp_path / "projects"
    captured_specs: list[str] = []

    def _fake_plan(spec_text: str, *_a: Any, **_k: Any) -> LeadDevPlan:
        captured_specs.append(spec_text)
        return LeadDevPlan(
            status="ready",
            work_orders=[WorkOrder(id="WO-001", title="Slice", goal="Do work", target_files=["app.py"])],
        )

    monkeypatch.setattr("factory.lead_dev.plan_spec", _fake_plan)
    monkeypatch.setattr(
        "factory.scroll_stamp.ensure_project_dir",
        lambda slug: ensure_project_dir(slug, projects_root=projects),
    )

    spec_v1 = (
        "# Demo App\n"
        "## Goal\n"
        "Build an interactive demo app.\n"
        "## Features\n"
        "- Core canvas\n"
        "- Keyboard controls\n"
    )
    res1 = stamp_to_cauldron("Demo v1", spec_v1, project="demo", board_root=board, use_lead_dev=True)
    assert res1["spec_mode"] == "fresh"
    assert "# Demo App" in captured_specs[-1]
    assert "git diff of PROJECT_SPEC.md" not in captured_specs[-1]

    spec_v2 = spec_v1 + "- Sound effects toggle\n"
    res2 = stamp_to_cauldron("Demo v2", spec_v2, project="demo", board_root=board, use_lead_dev=True)
    assert res2["spec_mode"] == "incremental"
    assert "## Spec Changes (git diff of PROJECT_SPEC.md)" in captured_specs[-1]
    assert "+- Sound effects toggle" in captured_specs[-1]

    spec_rewrite = (
        "# Space Shooter\n"
        "## Goal\n"
        "Completely new arcade shooter.\n"
        "## Ships\n"
        "- Player starfighter\n"
        "- Wave spawner\n"
    )
    res3 = stamp_to_cauldron("Rewrite", spec_rewrite, project="demo", board_root=board, use_lead_dev=True)
    assert res3["spec_mode"] == "fresh"
    assert "# Space Shooter" in captured_specs[-1]
    assert "git diff of PROJECT_SPEC.md" not in captured_specs[-1]

    # Standalone Chats ("general") always report fresh
    res_general = stamp_to_cauldron(
        "General Spec", "# Quick Idea\n- Step 1\n", project="general", board_root=board, use_lead_dev=False
    )
    assert res_general["spec_mode"] == "fresh"
