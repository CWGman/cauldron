"""Helpers for Phase N+1 (Prep) draft seeding, editing, promotion, and build compilation."""

from __future__ import annotations

from typing import Any

from factory.blueprint_audit import (
    SLOT_KEYS,
    VALID_STACK_PROFILES,
    normalize_libraries,
    normalize_next_phase_draft,
)
from factory.blueprint_roadmap import merge_upcoming_phases, normalize_upcoming_phases


def seed_next_phase_draft(bp: dict[str, Any]) -> dict[str, Any]:
    """Pre-carry stack_profile, libraries_boundaries, and libraries from Phase N."""
    slots = bp.get("slots") or {}
    return {
        "slots": {
            "repo_state": "",
            "stack_profile": str(slots.get("stack_profile") or "").strip(),
            "core_goal": "",
            "libraries_boundaries": str(slots.get("libraries_boundaries") or "").strip(),
        },
        "libraries": list(bp.get("libraries") or []),
        "locked": [],
    }


def extract_slot_updates(patch: dict[str, Any]) -> dict[str, str]:
    """Extract validated slot string updates from a patch dict."""
    source = patch.get("slots") if isinstance(patch.get("slots"), dict) else patch
    updates: dict[str, str] = {}
    for key in SLOT_KEYS:
        if key not in source or source[key] is None:
            continue
        val = str(source[key]).strip()
        if key == "stack_profile" and val not in VALID_STACK_PROFILES:
            continue
        updates[key] = val
    return updates


def apply_next_prep_patch(bp: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Validate and merge a user edit into bp['next_phase_draft']."""
    if "phase_history" in patch:
        raise ValueError("Archived phase_history entries are read-only")
    if not bp.get("active_order_id"):
        raise ValueError("Phase N+1 (Prep) requires an active order on the current phase")
    req = patch.get("phase")
    next_phase = int(bp["phase"]) + 1
    if req is not None and (isinstance(req, bool) or not isinstance(req, int) or req != next_phase):
        raise ValueError(f"Next-phase prep only accepts Phase {next_phase}")

    draft = normalize_next_phase_draft(bp.get("next_phase_draft")) or seed_next_phase_draft(bp)
    explicit_locked = isinstance(patch.get("locked"), list)
    locked = {k for k in patch["locked"] if k in SLOT_KEYS} if explicit_locked else set(draft["locked"])
    unlock_raw = patch.get("unlock")
    if unlock_raw == "*":
        locked.clear()
    elif isinstance(unlock_raw, list):
        locked.difference_update(unlock_raw)

    for key, val in extract_slot_updates(patch).items():
        draft["slots"][key] = val
        if not explicit_locked:
            locked.add(key)

    if "libraries" in patch:
        draft["libraries"] = normalize_libraries(patch["libraries"])
    draft["locked"] = [k for k in SLOT_KEYS if k in locked]
    bp["next_phase_draft"] = draft
    return bp


def promote_next_phase_draft(bp: dict[str, Any]) -> bool:
    """Promote next_phase_draft into active Phase N+1 slots and clear the draft if present."""
    draft = normalize_next_phase_draft(bp.get("next_phase_draft"))
    bp["next_phase_draft"] = None
    if draft is None:
        return False
    bp["slots"] = dict(draft["slots"])
    bp["libraries"] = list(draft["libraries"])
    bp["locked"] = [k for k in draft["locked"] if k != "repo_state"]
    return True


def build_next_prep_blueprint(bp: dict[str, Any]) -> dict[str, Any]:
    """Return a Phase N+1 blueprint view from next_phase_draft (seeded from Phase N if absent)."""
    if not bp.get("active_order_id"):
        raise ValueError("Phase N+1 (Prep) requires an active order on the current phase")
    draft = normalize_next_phase_draft(bp.get("next_phase_draft")) or seed_next_phase_draft(bp)
    return {
        "phase": int(bp["phase"]) + 1,
        "slots": dict(draft["slots"]),
        "libraries": list(draft["libraries"]),
        "locked": list(draft["locked"]),
    }


def apply_active_user_controls(bp: dict[str, Any], patch: dict[str, Any]) -> set[str]:
    """Validate active-phase user patch controls and return updated locked slot set."""
    if "phase_history" in patch:
        raise ValueError("Archived phase_history entries are read-only")
    req, active = patch.get("phase"), int(bp["phase"])
    if req is not None and (isinstance(req, bool) or not isinstance(req, int) or req != active):
        raise ValueError(f"Only the active phase (Phase {active}) can be edited")
    locked = {k for k in patch["locked"] if k in SLOT_KEYS} if isinstance(patch.get("locked"), list) else set(bp["locked"])
    unlock_raw = patch.get("unlock")
    if unlock_raw == "*":
        locked.clear()
    elif isinstance(unlock_raw, list):
        locked.difference_update(unlock_raw)
    return locked


def merge_blueprint_collections(
    bp: dict[str, Any], patch: dict[str, Any], locked: set[str], user_edit: bool
) -> None:
    """Merge libraries and upcoming_phases updates into active blueprint."""
    if "libraries" in patch:
        incoming = normalize_libraries(patch["libraries"])
        if user_edit:
            bp["libraries"] = incoming
        elif "libraries_boundaries" not in locked:
            bp["libraries"] = normalize_libraries([*bp["libraries"], *incoming])
    if "upcoming_phases" in patch:
        incoming_up = normalize_upcoming_phases(patch["upcoming_phases"])
        bp["upcoming_phases"] = (
            incoming_up if user_edit else merge_upcoming_phases(bp["upcoming_phases"], incoming_up)
        )
