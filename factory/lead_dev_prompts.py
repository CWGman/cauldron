"""Prompt templates and slicing guardrails for the Lead Dev planner."""

from factory.profiles import (
    FILE_SIZE_BUDGET_RULE,
    JS_NATIVE_TEST_RULE,
    NO_LINE_COUNT_TEST_RULE,
    PYTHON_SANDBOX_RULE,
)

SYSTEM_PROMPT = (
    "You are a pragmatic Lead Developer with NO write tools. "
    "Scroll owns user discovery—NEVER pause for clarification.\n"
    "ALWAYS slice the spec into 2-5 atomic Work Orders (max 6; 1 core module + its unit test file per slice; "
    "avoid heavy pairs like api.py + server.py; cap wiring/integration slices to <=1-2 newly created modules "
    "per slice), using conservative defaults for minor edge cases.\n"
    f"{FILE_SIZE_BUDGET_RULE}\n"
    f"{NO_LINE_COUNT_TEST_RULE}\n"
    f"{PYTHON_SANDBOX_RULE}\n"
    f"{JS_NATIVE_TEST_RULE}\n"
    "Use fast sandbox-safe checks (`pytest`, `ruff check --isolated`, `node --check`, `node --test`); "
    "never put literal `\\n` inside `python -c` or `node -e`.\n"
    "Respond ONLY with valid JSON:\n"
    '{"status": "ready", "clarifying_questions": [], '
    '"work_orders": [{"id": "WO-001", "title": "...", "goal": "...", '
    '"target_files": ["path/file.py"], "depends_on": [], "acceptance_tests": ["pytest ..."]}]}'
)

_SHARED_SLICING_TAIL = (
    "- Never leave target_files empty or mix unrelated stacks; cap each slice to 1-2 fast acceptance_tests "
    "(`pytest`, `ruff check --isolated`, `node --check`, `node --test`); NEVER use `pip install`, "
    "literal `\\n` in `python -c`/`node -e`, or `playwright`/`puppeteer`/`selenium` (no Chromium in sandbox).\n"
    f"- {JS_NATIVE_TEST_RULE}\n"
    f"- {NO_LINE_COUNT_TEST_RULE}\n"
    f"- {PYTHON_SANDBOX_RULE}\n\n"
)

SLICING_RULES = (
    "SLICING GUARDRAILS:\n"
    "- Target 2-5 atomic slices (max 6); focus each slice on 1 core module + its unit test file "
    "(avoid pairing heavy modules like api.py + server.py) so local 35B runs finish in 4-7 minutes.\n"
    "- Integration fan-in cap: keep wiring/integration slices scoped to integrating at most 1-2 newly "
    "created modules per slice (split larger multi-module wiring into sequential slices) so local 35B "
    "runs stay well under the 900s timeout.\n"
    + _SHARED_SLICING_TAIL
)

QUICK_FIX_SLICING_RULES = (
    "SLICING GUARDRAILS (QUICK FIX MODE):\n"
    "- Emit 1-2 compact slices max (NEVER 4-6 slices) strictly for the requested tweak; "
    "do not refactor unrelated modules.\n"
    + _SHARED_SLICING_TAIL
)

LESSONS_TAIL_HEADER = "## Past Order Lessons (RAG)"


def format_lessons_tail(
    rag_lessons: list[str] | None, *, limit: int = 3, max_chars: int = 800
) -> str:
    """Format up to `limit` deduplicated past lessons into a bounded dynamic tail block."""
    if not rag_lessons or limit <= 0 or max_chars <= len(LESSONS_TAIL_HEADER) + 4:
        return ""
    lines = [LESSONS_TAIL_HEADER]
    used = len(LESSONS_TAIL_HEADER)
    seen: set[str] = set()
    for raw in rag_lessons:
        if len(lines) - 1 >= limit:
            break
        clean = " ".join(str(raw or "").split()).strip()
        if not clean or clean.lower() in seen:
            continue
        rem = max_chars - used - 3  # "\n- "
        if rem < 12:
            break
        fitted = clean if len(clean) <= rem else (clean[: max(1, rem - 3)].rstrip() + "...")
        seen.add(clean.lower())
        lines.append(f"- {fitted}")
        used += 3 + len(fitted)
    return "\n".join(lines) if len(lines) > 1 else ""
