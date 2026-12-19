"""Deterministic pre-flight line-count and contract-test hints for Coder prompts."""

from __future__ import annotations

from pathlib import Path

PREFLIGHT_LINE_THRESHOLD = 260
MAX_RELATED_TESTS = 8

__all__ = ["MAX_RELATED_TESTS", "PREFLIGHT_LINE_THRESHOLD", "build_preflight_hints"]


def _resolve_contained(root_resolved: Path, rel_path: str) -> Path | None:
    raw = rel_path.strip()
    if not raw:
        return None
    try:
        candidate = (root_resolved / raw).resolve()
        candidate.relative_to(root_resolved)
    except (OSError, ValueError):
        return None
    return None if candidate == root_resolved else candidate


def _collect_target_paths(target_files: list[str], root_resolved: Path) -> list[Path]:
    seen: set[Path] = set()
    contained: list[Path] = []
    for rel in target_files:
        resolved = _resolve_contained(root_resolved, rel)
        if resolved is None or resolved in seen:
            continue
        seen.add(resolved)
        contained.append(resolved)
    return contained


def _line_count_notes(targets: list[Path], root_resolved: Path) -> list[str]:
    notes: list[str] = []
    for path in targets:
        if not path.is_file():
            continue
        try:
            n_lines = len(path.read_text(encoding="utf-8", errors="ignore").splitlines())
        except OSError:
            continue
        if n_lines >= PREFLIGHT_LINE_THRESHOLD:
            rel = path.relative_to(root_resolved).as_posix()
            notes.append(
                f"- {rel}: currently {n_lines} lines — do NOT golf/reformat unrelated functions "
                f"to stay under 300; extract new logic into a small helper module and keep only "
                f"minimal wiring in {rel}"
            )
    return notes


def _list_repo_tests(root_resolved: Path) -> list[tuple[Path, str]]:
    tests_dir = _resolve_contained(root_resolved, "tests")
    if tests_dir is None or not tests_dir.is_dir():
        return []
    found: list[tuple[Path, str]] = []
    for item in sorted(tests_dir.rglob("*")):
        if "__pycache__" in item.parts or item.suffix == ".pyc" or not item.is_file():
            continue
        resolved = _resolve_contained(root_resolved, str(item))
        if resolved is not None:
            found.append((resolved, resolved.relative_to(root_resolved).as_posix()))
    return found


def _discover_related_tests(targets: list[Path], root_resolved: Path) -> list[str]:
    stems = [
        p.stem.lower() for p in targets
        if len(p.stem) >= 2 and p.stem != "__init__"
    ]
    if not stems:
        return []
    target_set = set(targets)
    matches: list[str] = []
    seen: set[str] = set()
    for test_path, rel in _list_repo_tests(root_resolved):
        if test_path in target_set or rel in seen:
            continue
        lower_name = test_path.name.lower()
        if any(stem in lower_name for stem in stems):
            seen.add(rel)
            matches.append(rel)
            if len(matches) >= MAX_RELATED_TESTS:
                break
    return matches


def build_preflight_hints(target_files: list[str], repo_root: Path | None) -> str:
    """Build deterministic pre-flight line-count and related-test sections for target_files."""
    if repo_root is None or not target_files:
        return ""
    try:
        root_resolved = repo_root.resolve()
    except OSError:
        return ""
    if not root_resolved.is_dir():
        return ""
    targets = _collect_target_paths(target_files, root_resolved)
    if not targets:
        return ""
    sections: list[str] = []
    notes = _line_count_notes(targets, root_resolved)
    if notes:
        sections.append("## Target File Preflight\n" + "\n".join(notes))
    related = _discover_related_tests(targets, root_resolved)
    if related:
        bullets = "\n".join(f"- {path}" for path in related)
        sections.append(f"## Related Existing Tests (Read Before Editing)\n{bullets}")
    return "\n\n".join(sections)
