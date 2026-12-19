"""Deterministic pre-handoff sanitizer and hard validator for Lead Dev Work Order plans."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from factory.gate_helpers import extract_acceptance_test_paths

if TYPE_CHECKING:
    from factory.lead_dev import LeadDevPlan
    from factory.schemas import WorkOrder

MAX_SLICES = 6
MAX_QUICK_FIX_SLICES = 2
MAX_ACCEPTANCE_TESTS = 3
_RUFF_CHECK_RE = re.compile(r"\bruff\s+check\b")
_INLINE_EVAL_RE = re.compile(r"\b(?:python3?\b[^\n;|&]*\s-c\b|node\b[^\n;|&]*\s-e\b)")
_BANNED_BROWSER_RE = re.compile(r"\b(playwright|puppeteer|selenium)\b", re.IGNORECASE)
_BANNED_PIP_RE = re.compile(
    r"\b(?:pip3?(?:\.\d+)?\s+install|python3?(?:\.\d+)?\s+(?:-\S+\s+)*-m\s+pip\s+install)\b",
    re.IGNORECASE,
)
_SECRET_NAMES = {"id_rsa", "id_ed25519", "secrets.json", "credentials.json"}
_SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx")


def sanitize_acceptance_command(raw_cmd: str) -> str:
    """Strip whitespace and force `ruff check` commands to include `--isolated`."""
    cmd = raw_cmd.strip()
    if not cmd:
        return ""
    if _RUFF_CHECK_RE.search(cmd) and "--isolated" not in cmd:
        cmd = _RUFF_CHECK_RE.sub("ruff check --isolated", cmd)
    return cmd


def _sanitize_order(order: WorkOrder) -> WorkOrder:
    cleaned: list[str] = []
    for raw in order.acceptance_tests:
        cmd = sanitize_acceptance_command(str(raw))
        if cmd:
            cleaned.append(cmd)
    return order.model_copy(update={"acceptance_tests": cleaned[:MAX_ACCEPTANCE_TESTS]})


def _is_secret_or_env_path(path_str: str) -> bool:
    parts = Path(path_str.replace("\\", "/")).parts
    for part in parts:
        low = part.lower()
        if low == ".env" or low.startswith(".env.") or low in _SECRET_NAMES or low.endswith(_SECRET_SUFFIXES):
            return True
    return False


def _check_target_path(tag: str, path_str: str) -> str | None:
    norm = path_str.replace("\\", "/")
    if norm.startswith("/") or (len(norm) >= 2 and norm[1] == ":"):
        return f"{tag}: absolute path not allowed in target_files ({path_str!r})."
    if ".." in Path(norm).parts:
        return f"{tag}: path traversal ('..') not allowed in target_files ({path_str!r})."
    if _is_secret_or_env_path(norm):
        return f"{tag}: .env or secret path not allowed in target_files ({path_str!r})."
    return None


def _validate_target_files(tag: str, target_files: list[str]) -> list[str]:
    cleaned = [str(p).strip() for p in target_files if str(p).strip()]
    if not cleaned:
        return [f"{tag}: target_files cannot be empty."]
    return [err for path_str in cleaned if (err := _check_target_path(tag, path_str))]


def _validate_acceptance_tests(tag: str, tests: list[str]) -> list[str]:
    errors: list[str] = []
    for cmd in tests:
        if _INLINE_EVAL_RE.search(cmd) and ("\n" in cmd or "\\n" in cmd):
            errors.append(
                f"{tag}: literal newline/\\n forbidden inside python -c / node -e ({cmd[:80]!r}); "
                "use pytest or a test file instead."
            )
        if _BANNED_BROWSER_RE.search(cmd):
            errors.append(
                f"{tag}: banned browser-automation tool in acceptance_tests ({cmd[:80]!r}); "
                "use fast sandbox-safe checks (pytest, ruff check --isolated, node --check, node --test)."
            )
        if _BANNED_PIP_RE.search(cmd):
            errors.append(
                f"{tag}: pip install is forbidden in acceptance_tests ({cmd[:80]!r}); "
                "the non-root Debian Bookworm sandbox uses pre-installed packages and hits PEP 668 errors."
            )
    return errors


def _validate_order(idx: int, order: WorkOrder) -> list[str]:
    tag = f"Slice {idx} ({order.id or 'unnamed'})"
    errors: list[str] = []
    if not order.title.strip():
        errors.append(f"{tag}: missing required title.")
    if not order.goal.strip():
        errors.append(f"{tag}: missing required goal.")
    errors.extend(_validate_target_files(tag, order.target_files))
    errors.extend(_validate_acceptance_tests(tag, order.acceptance_tests))
    return errors


def build_validation_retry_message(errors: list[str]) -> str:
    """Format validation errors into a concise corrective prompt for Lead Dev retry."""
    return (
        "Your previous JSON plan failed deterministic pre-handoff validation:\n"
        + "\n".join(f"- {e}" for e in errors)
        + "\nFix ALL issues above and return ONLY valid JSON matching the schema."
    )


def _check_slice_limit(count: int, *, is_quick_fix: bool) -> list[str]:
    max_slices = MAX_QUICK_FIX_SLICES if is_quick_fix else MAX_SLICES
    if count <= max_slices:
        return []
    scope_hint = (
        "consolidate into 1-2 compact slices focused strictly on the requested surgical tweak."
        if is_quick_fix
        else "scope to a single phase of 3-5 atomic slices."
    )
    return [f"Plan has {count} slices (max {max_slices}); {scope_hint}"]


def _append_missing_test_targets(
    target_files: list[str], acceptance_tests: list[str], repo_root: Path
) -> list[str]:
    existing_norm = {p.replace("\\", "/").strip().removeprefix("./") for p in target_files if p and p.strip()}
    updated = list(target_files)
    for rel in extract_acceptance_test_paths(acceptance_tests):
        if rel in existing_norm or _check_target_path("sync", rel):
            continue
        if not (repo_root / rel).exists():
            updated.append(rel)
            existing_norm.add(rel)
    return updated


def sync_acceptance_targets(order: WorkOrder, repo_root: Path | None) -> WorkOrder:
    """Auto-append missing test file paths referenced in acceptance_tests to target_files."""
    if repo_root is None:
        return order
    new_targets = _append_missing_test_targets(order.target_files, order.acceptance_tests, repo_root)
    new_slices = [
        sl.model_copy(update={"target_files": _append_missing_test_targets(sl.target_files, sl.acceptance_tests, repo_root)})
        for sl in order.slices
    ]
    return order.model_copy(update={"target_files": new_targets, "slices": new_slices})


def validate_and_sanitize_plan(
    plan: LeadDevPlan, *, is_quick_fix: bool = False, trim_excess: bool = False,
    repo_root: Path | None = None,
) -> tuple[LeadDevPlan, list[str]]:
    """Auto-sanitize acceptance commands, sync missing test targets, and hard-validate a LeadDevPlan."""
    sanitized_orders = [sync_acceptance_targets(_sanitize_order(wo), repo_root) for wo in plan.work_orders]
    max_slices = MAX_QUICK_FIX_SLICES if is_quick_fix else MAX_SLICES
    if trim_excess and len(sanitized_orders) > max_slices:
        sanitized_orders = sanitized_orders[:max_slices]
    sanitized = plan.model_copy(update={"work_orders": sanitized_orders})
    if sanitized.status != "ready" and not sanitized_orders:
        return sanitized, []

    errors = _check_slice_limit(len(sanitized_orders), is_quick_fix=is_quick_fix)
    for idx, order in enumerate(sanitized_orders, start=1):
        errors.extend(_validate_order(idx, order))
    return sanitized, errors
