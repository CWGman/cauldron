"""Curated Stack Profiles and single-source-of-truth prompt rules for Cauldron."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from factory.preview_check import check_page_not_blank

__all__ = [
    "FILE_SIZE_BUDGET_RULE",
    "JS_NATIVE_TEST_RULE",
    "NO_LINE_COUNT_TEST_RULE",
    "PROFILES",
    "PYTHON_SANDBOX_RULE",
    "WEB_APP_BASE_RULE",
    "WEB_STATIC_ENTRY_RULE",
    "StackProfile",
    "check_page_not_blank",
    "detect_stack_profile",
]

FILE_SIZE_BUDGET_RULE = (
    "Keep Python (.py) and web (.js/.ts/.html/.css) files at a ~200-line soft target "
    "(~300-line hard cap); never compress readable code into dense one-liners."
)
NO_LINE_COUNT_TEST_RULE = (
    "Never generate unit tests that assert file line counts (`wc -l`, `<= 200`, "
    "`<= 300`, `lines.length <= ...`); Reviewer enforces size budgets."
)
PYTHON_SANDBOX_RULE = (
    "Python sandbox: use stdlib (`sqlite3`, `http.server`, `json`, `pathlib`, `dataclasses`, "
    "`unittest`/`pytest`) or pre-installed (`fastapi`, `uvicorn`, `sqlalchemy`, `pydantic`, "
    "`httpx`, `python-multipart`); never `pip install`."
)
JS_NATIVE_TEST_RULE = (
    "JS slices (`src/*.js` / `*.mjs`): write native JS tests via `node --check` + `node --test`, "
    "NEVER inside Python `pytest` f-strings (`{{...}}`); keep `pytest` for `backend/*.py`."
)
WEB_APP_BASE_RULE = (
    'Set `base: "./"` (`base: \'./\'`) in `vite.config.*` so built assets resolve under `/preview-p/<slug>/`.'
)
WEB_STATIC_ENTRY_RULE = (
    "Keep entry at `index.html` using relative paths (`./style.css`, `./app.js`); no bundler required."
)


@dataclass(frozen=True)
class StackProfile:
    name: str
    previewable: bool
    build_cmd: str | None
    prompt_rules: str


_WEB_SANDBOX_RULES = (
    f"- {FILE_SIZE_BUDGET_RULE}\n"
    "- NEVER run `npm install playwright` or `npx playwright test` inside Coder slices "
    "(the sandbox is a lean non-root container without Chromium; Cauldron already runs its own host Playwright preview gate).\n"
    "- Use fast Node/DOM/syntax checks (`node --check`, `node --test`, `node -e`, `grep`) for JS/HTML acceptance tests instead.\n"
)

PROFILES: dict[str, StackProfile] = {
    "web-app": StackProfile(
        name="web-app",
        previewable=True,
        build_cmd="npm run build",
        prompt_rules=(
            "STACK PROFILE (web-app / Vite):\n"
            f"- REQUIRED: {WEB_APP_BASE_RULE}\n"
            "- REQUIRED: Run `npm run build` before finishing to produce `dist/index.html` with a non-empty root mount "
            "(uncompiled root `index.html` fails the preview gate).\n"
            + _WEB_SANDBOX_RULES
        ),
    ),
    "web-static": StackProfile(
        name="web-static",
        previewable=True,
        build_cmd=None,
        prompt_rules=(
            "STACK PROFILE (web-static):\n"
            f"- {WEB_STATIC_ENTRY_RULE}\n"
            + _WEB_SANDBOX_RULES
        ),
    ),
    "python-cli": StackProfile(
        name="python-cli",
        previewable=False,
        build_cmd=None,
        prompt_rules=(
            "STACK PROFILE (python-cli):\n"
            f"- {FILE_SIZE_BUDGET_RULE}\n"
            f"- {PYTHON_SANDBOX_RULE}\n"
            "- Keep modules small and testable with `pytest` and `ruff check`.\n"
        ),
    ),
}


def detect_stack_profile(repo_root: Path | None) -> StackProfile:
    """Detect the best curated StackProfile from files on disk."""
    if repo_root is None or not repo_root.is_dir():
        return PROFILES["python-cli"]
    if (repo_root / "package.json").is_file():
        return PROFILES["web-app"]
    if (repo_root / "index.html").is_file() or (repo_root / "public" / "index.html").is_file():
        return PROFILES["web-static"]
    return PROFILES["python-cli"]
