"""Project-only 4-Slot Adaptive Blueprint persistence store (notebooks/<slug>/blueprint.json)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from factory import blueprint_audit as _audit
from factory import blueprint_handoff as _handoff
from factory import blueprint_prep as _prep
from factory import blueprint_roadmap as _roadmap
from factory import blueprint_spec as _spec
from factory import notebooks as nb_store
from factory import projects as projects_mod

BLUEPRINT_FILENAME = "blueprint.json"
SLOT_KEYS, VALID_STACK_PROFILES = _audit.SLOT_KEYS, _audit.VALID_STACK_PROFILES
audit_repo_state, extract_blueprint_patch = _audit.audit_repo_state, _audit.extract_blueprint_patch
build_blueprint_tail, compile_blueprint_spec = _spec.build_blueprint_tail, _spec.compile_blueprint_spec
build_next_prep_blueprint, seed_next_phase_draft = _prep.build_next_prep_blueprint, _prep.seed_next_phase_draft
compute_phase_stage, promote_upcoming_phase = _handoff.compute_phase_stage, _roadmap.promote_upcoming_phase

_PERSIST_KEYS = (
    "phase", "active_order_id", "phase_history", "slots",
    "libraries", "locked", "next_phase_draft", "upcoming_phases",
)

__all__ = [
    "BLUEPRINT_FILENAME", "SLOT_KEYS", "VALID_STACK_PROFILES", "audit_repo_state",
    "build_blueprint_tail", "build_next_prep_blueprint", "commit_blueprint_phase",
    "compile_blueprint_spec", "compute_phase_stage", "extract_blueprint_patch",
    "load_blueprint", "maybe_commit_checkpoint_phase", "maybe_refresh_blueprint_repo_state",
    "mutate_upcoming_phases", "promote_upcoming_phase", "record_active_order",
    "save_blueprint", "seed_next_phase_draft",
]


def _require_project_bucket(notebooks_root: Path, slug: str, projects_root: Path | None = None) -> tuple[str, Path]:
    safe = nb_store.slugify(slug)
    nb_dir = (notebooks_root / safe).resolve()
    if notebooks_root.resolve() not in nb_dir.parents:
        raise ValueError("Invalid project path")
    if not nb_dir.is_dir():
        raise FileNotFoundError(f"Project not found: {slug}")
    kind = nb_store.get_bucket_kind(notebooks_root, safe, projects_root=projects_root)
    if kind != "project":
        raise ValueError(f"Blueprint is only available for projects (got {kind}: {slug})")
    return safe, nb_dir


def _resolve_dir(safe_slug: str, projects_root: Path | None) -> Path | None:
    return projects_mod.resolve_project_dir(safe_slug, projects_root=projects_root) if projects_root is not None else projects_mod.resolve_project_dir(safe_slug)


def _read_raw_blueprint(bp_path: Path) -> dict[str, Any]:
    if not bp_path.is_file():
        return _audit.default_blueprint()
    try:
        loaded = json.loads(bp_path.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else _audit.default_blueprint()
    except (OSError, json.JSONDecodeError):
        return _audit.default_blueprint()


def _write_blueprint(nb_dir: Path, bp: dict[str, Any]) -> dict[str, Any]:
    norm = _audit.normalize_blueprint(bp)
    persisted = {k: norm[k] for k in _PERSIST_KEYS}
    (nb_dir / BLUEPRINT_FILENAME).write_text(json.dumps(persisted, indent=2) + "\n", encoding="utf-8")
    return norm


def _refresh_disk_slots(bp: dict[str, Any], safe_slug: str, projects_root: Path | None) -> None:
    locked = set(bp["locked"])
    repo_summary, detected_stack = _audit.audit_repo_state(_resolve_dir(safe_slug, projects_root))
    if "repo_state" not in locked and repo_summary:
        bp["slots"]["repo_state"] = repo_summary
    if "stack_profile" not in locked and detected_stack:
        bp["slots"]["stack_profile"] = detected_stack


def load_blueprint(notebooks_root: Path, slug: str, projects_root: Path | None = None) -> dict[str, Any]:
    """Load Project blueprint, auto-filling unlocked repo_state & stack_profile from disk."""
    safe, nb_dir = _require_project_bucket(notebooks_root, slug, projects_root=projects_root)
    bp = _audit.normalize_blueprint(_read_raw_blueprint(nb_dir / BLUEPRINT_FILENAME))
    _refresh_disk_slots(bp, safe, projects_root)
    return _audit.normalize_blueprint(bp)


def save_blueprint(
    notebooks_root: Path, slug: str, patch: dict[str, Any], *,
    user_edit: bool = False, projects_root: Path | None = None,
) -> dict[str, Any]:
    """Merge slot/library/lock/roadmap updates into active phase or next_phase_draft."""
    _, nb_dir = _require_project_bucket(notebooks_root, slug, projects_root=projects_root)
    bp = load_blueprint(notebooks_root, slug, projects_root=projects_root)
    phase_mode = str(patch.get("phase_mode") or "active").strip()
    if phase_mode not in {"active", "next_prep"}:
        raise ValueError(f"Invalid phase_mode: {phase_mode}")
    if phase_mode == "next_prep":
        if not user_edit:
            raise ValueError("next_prep edits require user_edit=True")
        return _write_blueprint(nb_dir, _prep.apply_next_prep_patch(bp, patch))

    explicit_locked = user_edit and isinstance(patch.get("locked"), list)
    locked = _prep.apply_active_user_controls(bp, patch) if user_edit else set(bp["locked"])
    for key, val in _prep.extract_slot_updates(patch).items():
        if not user_edit and key in locked:
            continue
        bp["slots"][key] = val
        if user_edit and not explicit_locked:
            locked.add(key)
    _prep.merge_blueprint_collections(bp, patch, locked, user_edit)
    bp["locked"] = [k for k in SLOT_KEYS if k in locked]
    return _write_blueprint(nb_dir, bp)


def mutate_upcoming_phases(
    notebooks_root: Path, slug: str, action: str, *,
    item_id: str = "", title: str = "", summary: str = "", projects_root: Path | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Add, remove, or promote an upcoming_phases item and persist blueprint.json."""
    _, nb_dir = _require_project_bucket(notebooks_root, slug, projects_root=projects_root)
    bp = load_blueprint(notebooks_root, slug, projects_root=projects_root)
    item = _roadmap.apply_roadmap_action(bp, action, item_id=item_id, title=title, summary=summary)
    return _write_blueprint(nb_dir, bp), item


def record_active_order(notebooks_root: Path, slug: str, order_id: str, projects_root: Path | None = None) -> dict[str, Any]:
    """Attach the active Work Order ID to the current phase without incrementing phase."""
    _, nb_dir = _require_project_bucket(notebooks_root, slug, projects_root=projects_root)
    bp = load_blueprint(notebooks_root, slug, projects_root=projects_root)
    bp["active_order_id"] = str(order_id).strip() or None
    return _write_blueprint(nb_dir, bp)


def commit_blueprint_phase(
    notebooks_root: Path, slug: str, order_id: str, projects_root: Path | None = None, *, shipped_text: str = ""
) -> dict[str, Any]:
    """Archive current phase into phase_history (idempotent by order_id) and advance to Phase N+1."""
    safe, nb_dir = _require_project_bucket(notebooks_root, slug, projects_root=projects_root)
    bp = load_blueprint(notebooks_root, slug, projects_root=projects_root)
    clean_oid = str(order_id).strip()
    if clean_oid and any(entry.get("order_id") == clean_oid for entry in bp["phase_history"]):
        return bp
    current_phase = int(bp["phase"])
    committed_goal = str(bp["slots"].get("core_goal") or "")
    bp["phase_history"].append({
        "phase": current_phase, "order_id": clean_oid, "committed_at": datetime.now(UTC).isoformat(),
        "slots": dict(bp["slots"]), "libraries": list(bp["libraries"]), "status": "saved",
    })
    _roadmap.pop_shipped_upcoming_phases(bp, committed_goal)
    if shipped_text.strip():
        _roadmap.pop_shipped_upcoming_phases(bp, shipped_text)
    bp["phase"] = current_phase + 1
    bp["active_order_id"] = None
    if not _prep.promote_next_phase_draft(bp):
        bp["slots"]["core_goal"] = ""
        bp["locked"] = [k for k in bp["locked"] if k != "core_goal"]
    _refresh_disk_slots(bp, safe, projects_root)
    return _write_blueprint(nb_dir, bp)


def maybe_commit_checkpoint_phase(
    order_project: str, order_id: str, *, notebooks_root: Path | None = None,
    projects_root: Path | None = None, shipped_text: str = "",
) -> dict[str, Any] | None:
    """Commit Blueprint phase if order_project is a valid kind=='project' bucket."""
    proj = str(order_project or "").strip()
    if not proj or proj == "general":
        return None
    try:
        return commit_blueprint_phase(
            notebooks_root or nb_store.DEFAULT_ROOT, proj, order_id,
            projects_root=projects_root, shipped_text=shipped_text,
        )
    except (FileNotFoundError, ValueError):
        return None


def maybe_refresh_blueprint_repo_state(
    order_project: str, *, notebooks_root: Path | None = None, projects_root: Path | None = None
) -> dict[str, Any] | None:
    """Refresh unlocked repo_state in blueprint.json without advancing phase or clearing core_goal."""
    proj = str(order_project or "").strip()
    if not proj or proj == "general":
        return None
    try:
        safe, nb_dir = _require_project_bucket(notebooks_root or nb_store.DEFAULT_ROOT, proj, projects_root=projects_root)
    except (FileNotFoundError, ValueError):
        return None
    bp = _audit.normalize_blueprint(_read_raw_blueprint(nb_dir / BLUEPRINT_FILENAME))
    if "repo_state" not in set(bp["locked"]):
        repo_summary, _ = _audit.audit_repo_state(_resolve_dir(safe, projects_root))
        if repo_summary:
            bp["slots"]["repo_state"] = repo_summary
            return _write_blueprint(nb_dir, bp)
    return bp
