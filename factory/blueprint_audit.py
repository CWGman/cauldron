"""Deterministic repo audit, 4-slot normalization, and BLUEPRINT_PATCH extraction."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from factory.blueprint_patch import (
    SLOT_KEYS,
    VALID_STACK_PROFILES,
    extract_blueprint_patch,
    normalize_libraries,
)
from factory.blueprint_roadmap import normalize_upcoming_phases
from factory.profiles import detect_stack_profile
from factory.repo_map import is_ignored_path

_AUDIT_IGNORED_DIRS = {".pytest_cache", ".ruff_cache"}
_CODE_EXTS = {".py", ".js", ".ts", ".jsx", ".tsx", ".html", ".css", ".json", ".toml", ".sh", ".go", ".rs", ".c", ".cpp"}
_CODE_FILENAMES = {"package.json", "pyproject.toml", "Makefile", "Cargo.toml", "go.mod"}

__all__ = [
    "SLOT_KEYS",
    "VALID_STACK_PROFILES",
    "audit_repo_state",
    "default_blueprint",
    "extract_blueprint_patch",
    "normalize_blueprint",
    "normalize_libraries",
    "normalize_next_phase_draft",
    "normalize_slots",
]


def default_blueprint() -> dict[str, Any]:
    return {
        "phase": 1, "active_order_id": None, "phase_history": [],
        "slots": {key: "" for key in SLOT_KEYS}, "libraries": [], "locked": [],
        "next_phase_draft": None, "upcoming_phases": [],
    }


def normalize_slots(raw_slots: Any) -> dict[str, str]:
    source = raw_slots if isinstance(raw_slots, dict) else {}
    slots: dict[str, str] = {}
    for key in SLOT_KEYS:
        val = str(source.get(key) or "").strip()
        if key == "stack_profile" and val not in VALID_STACK_PROFILES:
            val = ""
        slots[key] = val
    return slots


def normalize_next_phase_draft(raw: Any) -> dict[str, Any] | None:
    """Normalize optional next_phase_draft into {slots, libraries, locked}."""
    if not isinstance(raw, dict):
        return None
    locked = list(dict.fromkeys(k for k in (raw.get("locked") or []) if k in SLOT_KEYS))
    return {"slots": normalize_slots(raw.get("slots")), "libraries": normalize_libraries(raw.get("libraries") or []), "locked": locked}


def _normalize_history_entry(entry: dict[str, Any], idx: int) -> dict[str, Any]:
    raw_phase = entry.get("phase")
    phase = int(raw_phase) if isinstance(raw_phase, int) and not isinstance(raw_phase, bool) and raw_phase >= 1 else idx + 1
    committed_at = str(entry.get("committed_at") or entry.get("stamped_at") or "").strip()
    return {
        "phase": phase, "order_id": str(entry.get("order_id") or "").strip(), "committed_at": committed_at,
        "slots": normalize_slots(entry.get("slots")), "libraries": normalize_libraries(entry.get("libraries") or []), "status": "saved",
    }


def _normalize_phase_history(raw: dict[str, Any]) -> list[dict[str, Any]]:
    raw_hist = raw.get("phase_history")
    source = raw_hist if isinstance(raw_hist, list) else (raw.get("built_phases") if isinstance(raw.get("built_phases"), list) else [])
    return [_normalize_history_entry(item, idx) for idx, item in enumerate(source) if isinstance(item, dict)]


def normalize_blueprint(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize 4-slot schema fields and compute filled_count / missing_slots."""
    slots = normalize_slots(raw.get("slots"))
    raw_phase = raw.get("phase", 1)
    phase = int(raw_phase) if isinstance(raw_phase, int) and not isinstance(raw_phase, bool) and raw_phase >= 1 else 1
    active_oid = str(raw.get("active_order_id") or "").strip() or None
    history = _normalize_phase_history(raw)
    locked = list(dict.fromkeys(k for k in (raw.get("locked") or []) if k in SLOT_KEYS))
    missing = [k for k in SLOT_KEYS if not slots[k]]
    return {
        "phase": phase, "active_order_id": active_oid, "phase_history": history,
        "slots": slots, "libraries": normalize_libraries(raw.get("libraries") or []), "locked": locked,
        "next_phase_draft": normalize_next_phase_draft(raw.get("next_phase_draft")),
        "upcoming_phases": normalize_upcoming_phases(raw.get("upcoming_phases")),
        "filled_count": len(SLOT_KEYS) - len(missing), "missing_slots": missing,
    }


def _is_audit_ignored(rel: Path) -> bool:
    if is_ignored_path(rel):
        return True
    return any(part in _AUDIT_IGNORED_DIRS or part.endswith(".egg-info") for part in rel.parts)


def _recent_commits(project_dir: Path, limit: int = 3) -> list[str]:
    if not (project_dir / ".git").exists():
        return []
    proc = subprocess.run(
        ["git", "log", f"-n{limit}", "--oneline"],
        cwd=project_dir, capture_output=True, text=True, check=False,
    )
    if proc.returncode != 0:
        return []
    return [ln.strip()[:120] for ln in proc.stdout.splitlines() if ln.strip()]


def _scan_project_files(project_dir: Path, limit: int = 40) -> list[str]:
    files: list[str] = []
    for item in sorted(project_dir.rglob("*")):
        rel = item.relative_to(project_dir)
        if _is_audit_ignored(rel) or not item.is_file():
            continue
        files.append(rel.as_posix())
        if len(files) >= limit:
            break
    return files


def audit_repo_state(project_dir: Path | None) -> tuple[str, str]:
    """Return (repo_state_summary, detected_stack_profile) deterministically from disk."""
    if project_dir is None or not project_dir.is_dir():
        return "", ""
    real_files = [f for f in _scan_project_files(project_dir) if f != ".gitignore"]
    if not real_files:
        return "", ""

    preview = ", ".join(real_files[:8])
    suffix = "..." if len(real_files) > 8 else ""
    summary = f"Existing repo ({len(real_files)} file(s): {preview}{suffix})"
    commits = _recent_commits(project_dir)
    if commits:
        summary += f"; recent commits: {'; '.join(commits)}"

    has_code = any(
        Path(f).suffix.lower() in _CODE_EXTS or Path(f).name in _CODE_FILENAMES
        for f in real_files
    )
    stack = detect_stack_profile(project_dir).name if has_code else ""
    return summary, stack
