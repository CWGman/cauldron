"""Blueprint dynamic-tail prompt builder and Markdown spec compiler for Lead Dev handoff."""

from __future__ import annotations

from typing import Any

from factory.blueprint_audit import normalize_libraries
from factory.profiles import (
    PYTHON_SANDBOX_RULE,
    WEB_APP_BASE_RULE,
    WEB_STATIC_ENTRY_RULE,
)


def _clip_inline(text: str, limit: int = 180) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 3].rstrip() + "..."


_WHAT_VS_HOW_RULES = (
    "Project Role Boundary (Strict What vs. How):\n"
    "- Describe WHAT to build in plain English (behavior, UI/API contract, edge cases, checks) "
    "so the user can click \"⚡ Build This\" directly.\n"
    "- NEVER emit `Slice 1 / Slice 2` plans, `Touch:` lists, or code dumps—Lead Dev owns slicing.\n"
    "- Support milestones or ad-hoc tweaks freely without phase gates or spec forms."
)


_SILENT_ARCHITECT_RULES = (
    "Silent Architect Mode:\n"
    "- Plain-English Discovery Rule: Never ask technical stack/DB/ORM/library questions. "
    "If vague, ask <=2-3 plain-English product questions (users, screens/actions, persistence).\n"
    "- Defaults: Silently pick `stack_profile` + `libraries_boundaries` unless specified:\n"
    "  * Visual tool/page/game -> `web-static` (vanilla HTML/CSS/JS, `localStorage`).\n"
    "  * Persistent app/dashboard -> `web-app` (FastAPI + `sqlite3` + vanilla ES modules, zero build step).\n"
    "  * Script/CLI/data tool -> `python-cli` (Python 3.11 stdlib + `pytest`).\n"
    "- Optional Roadmap Seeding: Suggest 3-4 milestones in `upcoming_phases` for greenfield ideas (never as a gate)."
)


def _format_upcoming(items: list[dict[str, Any]]) -> str:
    if not items:
        return "(none)"
    parts: list[str] = []
    for item in items[:6]:
        title = str(item.get("title") or "").strip()
        summary = str(item.get("summary") or "").strip()
        if title:
            parts.append(f"{title} ({summary})" if summary else title)
    return "; ".join(parts) if parts else "(none)"


def build_blueprint_tail(blueprint: dict[str, Any]) -> str:
    """Build compact Project-only dynamic-tail context block injected right before the user turn."""
    slots = blueprint.get("slots") or {}
    locked = set(blueprint.get("locked") or [])
    libs = list(blueprint.get("libraries") or [])
    upcoming = list(blueprint.get("upcoming_phases") or [])

    def _tag(key: str) -> str:
        return " [LOCKED]" if key in locked else ""

    lines = [
        "[Project Context]",
        f"- repo_state{_tag('repo_state')}: {_clip_inline(slots.get('repo_state', '') or '(greenfield / empty)')}",
        f"- stack_profile{_tag('stack_profile')}: {slots.get('stack_profile', '') or '(unset)'}",
        f"- libraries_boundaries{_tag('libraries_boundaries')}: {_clip_inline(slots.get('libraries_boundaries', '') or '(empty)')}",
        f"- libraries: {', '.join(libs) if libs else '(none)'}",
        f"- Roadmap (upcoming_phases): {_clip_inline(_format_upcoming(upcoming), 260)}",
        _WHAT_VS_HOW_RULES,
        _SILENT_ARCHITECT_RULES,
        (
            f"Sandbox: {PYTHON_SANDBOX_RULE}\n"
            "Optional Patch: Omit on questions, debugging, or /grill|/distill|/pin. "
            "Only when updating config (`stack_profile`, `libraries_boundaries`, `libraries`, `upcoming_phases`), "
            "append ONE final-line comment (<=600 chars, closed with `-->`): "
            '<!--BLUEPRINT_PATCH {"stack_profile":"web-app","libraries_boundaries":"...","libraries":["..."],"upcoming_phases":[{"title":"...","summary":"..."}]} -->'
        ),
    ]
    return "\n".join(lines)


def _profile_gates(stack: str) -> list[str]:
    if stack == "web-app":
        return [
            f"- {WEB_APP_BASE_RULE}",
            (
                "- Deterministic verification gates: `npm run build` (must produce non-empty `dist/index.html`), "
                "`node --check` on JS modules, and fast `node -e` / `grep` DOM checks; never install or run Playwright inside Coder slices."
            ),
        ]
    if stack == "web-static":
        return [
            f"- {WEB_STATIC_ENTRY_RULE}",
            (
                "- Deterministic verification gates: `node --check` on all `.js` files and fast `node -e` / `grep` "
                "checks for HTML/JS ID wiring; never install or run Playwright inside Coder slices."
            ),
        ]
    return [
        "- Deterministic verification gates: `ruff check .` and `pytest -q` (plus CLI/module smoke check via `python3 -m py_compile` or `--help`).",
        "- Keep Python modules modular, single-responsibility, and free of un-installed third-party imports.",
    ]


def _build_execution_contract(stack: str, repo_state: str, phase: int) -> str:
    mode_note = (
        f"Greenfield Phase {phase}: bootstrap core architecture, entrypoints, and tests cleanly from scratch."
        if phase == 1 and not repo_state.strip()
        else f"Incremental Phase {phase}: extend the existing repository cleanly without breaking prior phases or tests."
    )
    bullets = [
        f"- {mode_note}",
        (
            f"- Slice budget: decompose Phase {phase} into 3-5 atomic slices with 1-2 files per slice "
            "(~200-line soft target / ~300-line hard cap per file)."
        ),
        *_profile_gates(stack),
        f"- {PYTHON_SANDBOX_RULE}",
    ]
    return "## 5. Background Phase Execution Contract\n" + "\n".join(bullets)


def compile_blueprint_spec(blueprint: dict[str, Any], project_slug: str) -> str:
    """Compile the 4 Blueprint slots + libraries + deterministic execution contract into Markdown."""
    phase = int(blueprint.get("phase") or 1)
    slots = blueprint.get("slots") or {}
    return _assemble_spec_md(
        heading=f"# {project_slug} — Phase {phase} Blueprint Specification",
        blueprint=blueprint,
        request_heading="## 3. Core Goal & Interactions",
        request_body=str(slots.get("core_goal") or "(unspecified)"),
    )


def compile_reply_spec(blueprint: dict[str, Any], project_slug: str, reply_content: str) -> str:
    """Compile live Project Context + an assistant reply change request into Markdown for Lead Dev."""
    return _assemble_spec_md(
        heading=f"# {project_slug} — Build Request",
        blueprint=blueprint,
        request_heading="## 3. Change Request",
        request_body=reply_content.strip() or "(unspecified)",
    )


def _assemble_spec_md(
    *, heading: str, blueprint: dict[str, Any], request_heading: str, request_body: str
) -> str:
    phase = int(blueprint.get("phase") or 1)
    slots = blueprint.get("slots") or {}
    libs = normalize_libraries(blueprint.get("libraries") or [])
    stack = str(slots.get("stack_profile") or "").strip() or "unspecified"
    repo_state = str(slots.get("repo_state") or "").strip()
    libs_md = "\n".join(f"- {lib}" for lib in libs) if libs else "- (none specified)"
    sections = [
        heading,
        f"## 1. Context & Repo State\n{repo_state or 'Greenfield repository.'}",
        f"## 2. Stack Profile\n- Profile: `{stack}`",
        f"{request_heading}\n{request_body}",
        (
            "## 4. Data, Libraries & Boundaries\n"
            f"{slots.get('libraries_boundaries') or '(none specified)'}\n\n"
            f"### Libraries\n{libs_md}"
        ),
        _build_execution_contract(stack, repo_state, phase),
    ]
    return "\n\n".join(sections).strip() + "\n"
