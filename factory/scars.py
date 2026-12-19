"""Project-local negative memory ('scar tissue') persisted in .cauldron/scars.md."""

from __future__ import annotations

from pathlib import Path

from factory.redact import redact_text
from factory.schemas import ReviewResult

SCARS_REL_PATH = Path(".cauldron") / "scars.md"
MAX_SCARS_ON_DISK = 20
DEFAULT_PROMPT_SCARS = 5
MAX_SCAR_CHARS = 200


def scars_path(project_root: Path) -> Path:
    """Return the path to <project_root>/.cauldron/scars.md."""
    return project_root / SCARS_REL_PATH


def _clean_line(raw: str) -> str:
    text = " ".join(raw.split()).lstrip("-* ").strip()
    if len(text) <= MAX_SCAR_CHARS:
        return text
    return text[: MAX_SCAR_CHARS - 3].rstrip() + "..."


def _first_non_empty(items: list[str]) -> str:
    for item in items:
        cleaned = _clean_line(item)
        if cleaned:
            return cleaned
    return ""


def extract_scar_rule(review: ReviewResult) -> str:
    """Derive a concise 1-line anti-pattern rule from a REJECT ReviewResult."""
    issue = _first_non_empty(review.issues)
    lesson = _first_non_empty(review.lesson_learned)
    if issue and lesson and issue.lower() != lesson.lower():
        return _clean_line(f"{issue} — {lesson}")
    return issue or lesson or _clean_line(review.summary)


def _ensure_git_exclude(project_root: Path) -> None:
    exclude = project_root / ".git" / "info" / "exclude"
    if not exclude.parent.is_dir():
        return
    try:
        existing = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
        if ".cauldron/" in existing.splitlines():
            return
        sep = "" if (not existing or existing.endswith("\n")) else "\n"
        exclude.write_text(f"{existing}{sep}.cauldron/\n", encoding="utf-8")
    except OSError:
        return


def _read_existing_rules(path: Path) -> list[str]:
    if not path.is_file():
        return []
    try:
        raw_lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return []
    return [cleaned for ln in raw_lines if (cleaned := _clean_line(ln))]


def record_scar(
    project_root: Path | None,
    review: ReviewResult,
    *,
    max_lines: int = MAX_SCARS_ON_DISK,
) -> str | None:
    """Append a deduplicated 1-line anti-pattern rule on REJECT, capped to max_lines."""
    if project_root is None or review.verdict != "REJECT" or max_lines <= 0:
        return None
    rule = _clean_line(redact_text(extract_scar_rule(review)))
    if not rule:
        return None
    path = scars_path(project_root)
    existing = _read_existing_rules(path)
    deduped = [item for item in existing if item.lower() != rule.lower()]
    deduped.append(rule)
    kept = deduped[-max_lines:]
    path.parent.mkdir(parents=True, exist_ok=True)
    _ensure_git_exclude(project_root)
    path.write_text("\n".join(f"- {item}" for item in kept) + "\n", encoding="utf-8")
    return rule


def load_recent_scars(
    project_root: Path | None, limit: int = DEFAULT_PROMPT_SCARS
) -> list[str]:
    """Read the last `limit` scars from <project_root>/.cauldron/scars.md."""
    if project_root is None or limit <= 0:
        return []
    rules = _read_existing_rules(scars_path(project_root))
    return rules[-limit:]


def format_scars_section(
    project_root: Path | None, limit: int = DEFAULT_PROMPT_SCARS
) -> str:
    """Format the tail anti-patterns block for Coder prompts, or '' if none exist."""
    scars = load_recent_scars(project_root, limit=limit)
    if not scars:
        return ""
    body = "\n".join(f"- {item}" for item in scars)
    return f"\n\n## Project Anti-Patterns (Avoid Repeating)\n{body}"
