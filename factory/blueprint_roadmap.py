"""Roadmap parking-lot (upcoming_phases) normalization and mutation helpers."""

from __future__ import annotations

import uuid
from typing import Any


def normalize_upcoming_phases(raw: Any) -> list[dict[str, str]]:
    """Normalize optional upcoming_phases into [{id, title, summary}] with unique non-empty titles."""
    if not isinstance(raw, list):
        return []
    seen_titles: set[str] = set()
    seen_ids: set[str] = set()
    items: list[dict[str, str]] = []
    for entry in raw:
        if isinstance(entry, str):
            entry = {"title": entry, "summary": ""}
        if not isinstance(entry, dict):
            continue
        title = str(entry.get("title") or "").strip()[:120]
        if not title or title.lower() in seen_titles:
            continue
        raw_id = str(entry.get("id") or "").strip()
        item_id = raw_id if raw_id and raw_id not in seen_ids else f"up-{uuid.uuid4().hex[:8]}"
        seen_titles.add(title.lower())
        seen_ids.add(item_id)
        summary = str(entry.get("summary") or "").strip()[:240]
        items.append({"id": item_id, "title": title, "summary": summary})
    return items


def merge_upcoming_phases(existing: list[dict[str, str]], incoming: list[dict[str, str]]) -> list[dict[str, str]]:
    """Append newly discovered roadmap items without overwriting or duplicating existing ones."""
    return normalize_upcoming_phases([*existing, *incoming])


def add_upcoming_phase(bp: dict[str, Any], title: str, summary: str = "") -> dict[str, str]:
    """Append a new roadmap item to bp['upcoming_phases'] and return it."""
    clean_title = str(title or "").strip()[:120]
    if not clean_title:
        raise ValueError("Upcoming phase title cannot be empty")
    clean_summary = str(summary or "").strip()[:240]
    current = normalize_upcoming_phases(bp.get("upcoming_phases"))
    if any(item["title"].lower() == clean_title.lower() for item in current):
        raise ValueError(f"Upcoming phase already queued: {clean_title}")
    created = {"id": f"up-{uuid.uuid4().hex[:8]}", "title": clean_title, "summary": clean_summary}
    bp["upcoming_phases"] = [*current, created]
    return created


def remove_upcoming_phase(bp: dict[str, Any], item_id: str) -> dict[str, str]:
    """Remove an item by id from bp['upcoming_phases'] and return the removed entry."""
    target = str(item_id or "").strip()
    current = normalize_upcoming_phases(bp.get("upcoming_phases"))
    kept: list[dict[str, str]] = []
    removed: dict[str, str] | None = None
    for item in current:
        if item["id"] == target and removed is None:
            removed = item
        else:
            kept.append(item)
    if removed is None:
        raise FileNotFoundError(f"Upcoming phase not found: {target}")
    bp["upcoming_phases"] = kept
    return removed


def promote_upcoming_phase(bp: dict[str, Any], item_id: str) -> dict[str, str]:
    """Pop an upcoming phase into active slots.core_goal and unlock core_goal for refinement."""
    item = remove_upcoming_phase(bp, item_id)
    goal = f"{item['title']}: {item['summary']}" if item["summary"] else item["title"]
    bp["slots"]["core_goal"] = goal
    bp["locked"] = [k for k in (bp.get("locked") or []) if k != "core_goal"]
    return item


def _norm_text(text: str) -> str:
    return " ".join(str(text or "").strip().lower().split())


def _matches_shipped_goal(item: dict[str, str], goal_norm: str) -> bool:
    title = _norm_text(item.get("title", ""))
    summary = _norm_text(item.get("summary", ""))
    if not title:
        return False
    if title == goal_norm or (summary and f"{title}: {summary}" == goal_norm):
        return True
    if len(title) >= 3 and len(goal_norm) >= 3 and (title in goal_norm or goal_norm in title):
        return True
    return bool(len(summary) >= 6 and len(goal_norm) >= 6 and (summary in goal_norm or goal_norm in summary))


def pop_shipped_upcoming_phases(bp: dict[str, Any], committed_goal: str) -> list[dict[str, str]]:
    """Remove any upcoming_phases entry whose title/summary matches the committed core_goal."""
    goal_norm = _norm_text(committed_goal)
    if not goal_norm:
        return []
    kept: list[dict[str, str]] = []
    popped: list[dict[str, str]] = []
    for item in normalize_upcoming_phases(bp.get("upcoming_phases")):
        if _matches_shipped_goal(item, goal_norm):
            popped.append(item)
        else:
            kept.append(item)
    if popped:
        bp["upcoming_phases"] = kept
    return popped


def apply_roadmap_action(
    bp: dict[str, Any], action: str, *, item_id: str = "", title: str = "", summary: str = ""
) -> dict[str, str]:
    """Dispatch add/remove/promote action on bp['upcoming_phases']."""
    if action == "add":
        return add_upcoming_phase(bp, title, summary)
    if action == "remove":
        return remove_upcoming_phase(bp, item_id)
    if action == "promote":
        return promote_upcoming_phase(bp, item_id)
    raise ValueError(f"Unsupported roadmap action: {action}")
