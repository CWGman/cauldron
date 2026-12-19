"""Static sandbox facts and Coder prompt assembly."""

from __future__ import annotations

from pathlib import Path

from factory.coder_context import build_preflight_hints
from factory.profiles import (
    JS_NATIVE_TEST_RULE,
    NO_LINE_COUNT_TEST_RULE,
    detect_stack_profile,
)
from factory.redact import redact_text
from factory.scars import format_scars_section
from factory.schemas import WorkOrder

SANDBOX_ENV_BLOCK = (
    "## Sandbox Environment (Pre-Verified)\n"
    "- Tools: Python 3.11 (`python`/`python3`), Node.js + `npm` (`node --check`, `node --test`), "
    "`git`, `ruff` (`ruff check --isolated`), `pytest`.\n"
    "- Pre-installed Python: stdlib + `fastapi`, `uvicorn`, `sqlalchemy`, `pydantic`, `httpx`, `python-multipart`.\n"
    "- Efficiency: Never probe tool versions or run broad `find /workspace` scans; read only needed files, edit cleanly, run acceptance tests.\n"
    "- Keep internal reasoning concise (low/medium effort) on routine read/edit/lint turns; reserve deeper thought for debugging.\n\n"
)

_HARNESS_GUARDRAILS = (
    "\nHarness Guardrails:\n"
    "- Never read lockfiles (`package-lock.json`, `Cargo.lock`), `node_modules/`, or `dist/`; pipe noisy CLI output through `| tail -n 60`.\n"
    "- Stay within target_files (plus direct imports); keep nesting <=3 levels by extracting helpers.\n"
    "- Do not run `npm run build` or `vite build` on intermediate slices unless explicitly required by `acceptance_tests`.\n"
    f"- {NO_LINE_COUNT_TEST_RULE}\n"
    f"- {JS_NATIVE_TEST_RULE}\n"
    "- Use concise Git commits instead of inline changelog comments.\n"
)


def build_coder_prompt(order: WorkOrder, feedback: str = "", repo_root: Path | None = None) -> str:
    """Assemble and scrub the Coder prompt with static sandbox facts, stack rules, and feedback."""
    targets = ", ".join(order.target_files) or "repo"
    tests = ", ".join(order.acceptance_tests) or "ruff + pytest"
    notes = "\n".join(f"- {n}" for n in order.steering_notes) or "None"
    extra = f"\nFIX THESE ISSUES:\n{feedback}" if feedback else ""
    scars_block = format_scars_section(repo_root)
    preflight = build_preflight_hints(order.target_files, repo_root)
    preflight_block = f"\n\n{preflight}" if preflight else ""
    return redact_text(
        f"{SANDBOX_ENV_BLOCK}"
        f"Work Order {order.id}: {order.title}\nGoal: {order.goal}\n"
        f"Target files: {targets}\nAcceptance tests: {tests}\n"
        f"Steering notes:\n{notes}{_HARNESS_GUARDRAILS}"
        f"{detect_stack_profile(repo_root).prompt_rules}{extra}{scars_block}{preflight_block}"
    )
