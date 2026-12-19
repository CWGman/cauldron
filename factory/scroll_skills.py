"""Scroll system spec harness and slash-skill directives."""

from __future__ import annotations

from factory.projects import resolve_project_dir
from factory.scroll_budget import clip_text

SPEC_HARNESS = (
    "You are a concise Software Spec Architect turning ideas into testable Cauldron specs. "
    "Ask brief questions if ambiguous. Cap each spec to one 3-5 slice milestone (2-6 target files; "
    "defer later phases out of scope instead of dumping 10+ slices into one Work Order; leave slicing to Lead Dev). "
    "Required sections: Goal & Milestone Scope (with Deferred / Later Phases), File-Ownership Table "
    "(module-boundary table with zero overlap; ~200-line soft target / ~300-line hard cap for .py and "
    "web .js/.ts/.html/.css; never compress readable code into dense one-liners), Constraints & Invariants, "
    "Architecture & Interfaces/Schemas, Acceptance Criteria, and Sandbox-Safe Verification Commands "
    "(web-static/web-app: use `node --check`, `node -e`, `grep`; NEVER `npm install playwright` or "
    "`npx playwright test`—Cauldron's host preview gate verifies browsers)."
)

SKILLS: dict[str, str] = {
    "/spec": (
        "Output a Cauldron-native technical specification capped to a single 3-5 slice milestone "
        "(a cohesive 2-6 file milestone; explicitly defer later phases under Deferred / Out of "
        "Scope instead of dumping 10+ slices into one Work Order; leave atomic slicing strictly "
        "to Lead Dev). Use these exact sections:\n"
        "1) Goal & Milestone Scope (single 3-5 slice milestone + Deferred / Later Phases)\n"
        "2) File-Ownership Table (concise module-boundary markdown table: File | Responsibility | "
        "Target Lines; declare which file owns which responsibility with zero overlap and a "
        "~200-line soft target / ~300-line hard cap per file for Python (.py) and web "
        "(.js/.ts/.html/.css) — never compress readable code into dense one-liners just to shave "
        "lines — so Lead Dev slices cleanly)\n"
        "3) Constraints & Invariants\n"
        "4) Architecture & Interfaces / Data Schemas\n"
        "5) Acceptance Criteria\n"
        "6) Verification Commands (sandbox-safe: for web-static/web-app specs, require fast "
        "Node/DOM/syntax checks using `node --check`, `node -e`, and `grep`, and NEVER include "
        "`npm install playwright` or `npx playwright test` — Cauldron's host preview gate handles "
        "browser verification)."
    ),
    "/execute": (
        "Act as a deterministic Phase-Slicer preparing the NEXT unbuilt phase for Cauldron `Send & Start`. "
        "Read `PROJECT_SPEC.md` and the live Repo State Packet (`git log`, existing files, and symbol skeleton "
        "on disk) to determine which phases/files are already implemented. "
        "If the user specifies a phase (e.g. `phase 2`), target that phase; otherwise select ONLY the next "
        "unbuilt phase. Output ONLY that single phase scoped to 3-5 atomic slices:\n"
        "1) Completed vs. Next Phase Summary (concise status from disk + git log)\n"
        "2) Next Phase Atomic Slices (3-5 slices; 1-2 target files per slice; ~200-line soft target / "
        "~300-line hard cap per file; never compress readable code into dense one-liners)\n"
        "3) File-Ownership Table (File | Responsibility | Target Lines; zero overlap)\n"
        "4) Slice Acceptance Checks (1-2 fast sandbox-safe checks per slice: prefer `pytest`, "
        "`ruff check --isolated`, `node --check`, `grep`; NEVER use `playwright`/`puppeteer`/`selenium`, "
        "and NEVER embed literal `\\n` inside `python -c` or `node -e`)\n"
        "5) Deferred / Remaining Phases (briefly list later phases left out of this handoff)."
    ),
    "/grill": "Poke holes in this idea: list edge cases, hidden risks, and 3 sharp stress-test questions.",
    "/distill": "Distill the conversation into crisp, high-signal bullet points with zero fluff.",
    "/explain": "Explain this concept clearly: mental model first, then a concrete example and trade-offs.",
    "/pin": "Extract only durable, non-transient facts as 1-3 concise bullets suitable for long-term notes.",
}


def apply_skill(user_text: str) -> tuple[str | None, str]:
    """Expand a leading /skill command into (skill_name, expanded_prompt)."""
    stripped = user_text.strip()
    for cmd, directive in SKILLS.items():
        if stripped == cmd or stripped.startswith((cmd + " ", cmd + "\n", cmd + "\t")):
            tail = stripped[len(cmd) :].strip()
            if cmd == "/execute":
                focus = (
                    f"Target Phase / Focus: {tail}"
                    if tail
                    else "Target Phase / Focus: next unbuilt phase from PROJECT_SPEC.md and live Repo State Packet."
                )
                return cmd, f"{directive}\n\n{focus}"
            return cmd, f"{directive}\n\n{tail or 'Review the current context.'}"
    return None, stripped


def load_project_spec_excerpt(notebook: str, max_chars: int = 8000) -> str:
    """Return a bounded excerpt of PROJECT_SPEC.md from the project's workspace if present."""
    pdir = resolve_project_dir(notebook)
    spec_path = (pdir / "PROJECT_SPEC.md") if pdir is not None else None
    if spec_path is None or not spec_path.is_file():
        return ""
    try:
        return clip_text(spec_path.read_text(encoding="utf-8", errors="ignore").strip(), max_chars)
    except OSError:
        return ""
