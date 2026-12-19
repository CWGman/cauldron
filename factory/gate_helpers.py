"""Deterministic gate helpers: node --test formatting, target-test diff check, and ty lookup."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from factory.failure_digest import strip_node_internal_frames  # noqa: F401 (re-export)

_NODE_TEST_RE = re.compile(r"\bnode\b[^\n;|&]*\s--test(?=\s|$)")
_TEST_FLAG_RE = re.compile(r"(--test)(?=\s|$)")
_CMD_SPLIT_RE = re.compile(r"(?:&&|\|\||;)")
_PYTEST_VALUE_FLAGS = frozenset({"-k", "-m", "-o", "-c", "-W", "-p", "--rootdir", "--tb", "--maxfail", "--junitxml", "--ignore", "--deselect", "--confcutdir"})
_NODE_VALUE_FLAGS = frozenset({"-r", "--require", "--import", "--loader", "--test-reporter", "--test-reporter-destination", "--test-name-pattern", "--test-concurrency", "--test-timeout"})
_TEST_FILE_SUFFIXES = (".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx")
_TEST_DIRS = frozenset({"tests", "test", "__tests__"})
_SKIP_PY_PARTS = frozenset({".git", "node_modules", ".venv", "__pycache__"})


def _norm_rel(path_str: str) -> str:
    norm = path_str.replace("\\", "/").strip().strip('"').strip("'")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def has_python_files(repo_root: Path) -> bool:
    """Return True when repo_root contains non-ignored Python files."""
    return any(p.suffix == ".py" and not (_SKIP_PY_PARTS & set(p.relative_to(repo_root).parts)) for p in repo_root.rglob("*.py"))


def has_pytest_files(repo_root: Path) -> bool:
    """Return True when repo_root contains at least one pytest-style test file."""
    for p in repo_root.rglob("*.py"):
        parts = p.relative_to(repo_root).parts
        if not (_SKIP_PY_PARTS & set(parts)) and ("tests" in parts[:-1] or p.name.startswith("test_") or p.name.endswith("_test.py")):
            return True
    return False


def tail_lines(text: str, max_lines: int = 60) -> str:
    """Return the last max_lines lines of text."""
    lines = text.splitlines()
    return "\n".join(lines[-max_lines:]) if len(lines) > max_lines else text


def is_node_test_cmd(cmd_str: str) -> bool:
    """Return True when cmd_str invokes `node ... --test`."""
    return bool(_NODE_TEST_RE.search(cmd_str))


def rewrite_node_test_cmd(cmd_str: str) -> str:
    """Inject `--test-reporter=spec` into `node --test` commands when no reporter is set."""
    if not is_node_test_cmd(cmd_str) or "--test-reporter" in cmd_str:
        return cmd_str
    return _TEST_FLAG_RE.sub(r"\1 --test-reporter=spec", cmd_str, count=1)


def format_gate_sections(entries: list[tuple[str, bool, str]], all_passed: bool) -> str:
    """Emit full sections when all pass; on failure emit 1-line PASS summaries + full failing logs."""
    if all_passed:
        return "\n".join(sec for _, _, sec in entries if sec)
    pass_lines = [f"PASS: {label}" for label, ok, _ in entries if ok and label]
    fail_sections = [sec for _, ok, sec in entries if not ok and sec]
    return "\n".join([*pass_lines, *fail_sections])


def _split_tokens(segment: str) -> list[str]:
    try:
        return shlex.split(segment)
    except ValueError:
        return segment.split()


def _looks_like_test_file(token: str) -> str | None:
    base = token.split("::", 1)[0].strip()
    if not base or base.startswith("-") or any(ch in base for ch in "*?[]"):
        return None
    norm = _norm_rel(base)
    if norm.startswith("/") or ".." in Path(norm).parts or not norm.endswith(_TEST_FILE_SUFFIXES):
        return None
    return norm


def _collect_args_after(tokens: list[str], start: int, value_flags: frozenset[str]) -> list[str]:
    found, skip_next = [], False
    for tok in tokens[start:]:
        if skip_next:
            skip_next = False
        elif tok in value_flags:
            skip_next = True
        elif not tok.startswith("-") and (path := _looks_like_test_file(tok)):
            found.append(path)
    return found


def _find_runner_args_start(tokens: list[str]) -> tuple[int, frozenset[str]] | None:
    if not tokens:
        return None
    if Path(tokens[0]).name == "node" and "--test" in tokens[1:]:
        return tokens.index("--test", 1) + 1, _NODE_VALUE_FLAGS
    for idx, tok in enumerate(tokens):
        if Path(tok).name == "pytest":
            return idx + 1, _PYTEST_VALUE_FLAGS
        if tok == "-m" and idx + 1 < len(tokens) and tokens[idx + 1] == "pytest":
            return idx + 2, _PYTEST_VALUE_FLAGS
    return None


def extract_acceptance_test_paths(commands: list[str]) -> list[str]:
    """Extract concrete test file paths referenced by `pytest` or `node --test` commands."""
    out: list[str] = []
    for raw in commands:
        for seg in _CMD_SPLIT_RE.split(str(raw or "")):
            found = _find_runner_args_start(_split_tokens(seg.strip()))
            if found is None:
                continue
            start, flags = found
            out.extend(p for p in _collect_args_after(_split_tokens(seg.strip()), start, flags) if p not in out)
    return out


def is_test_file_path(path_str: str) -> bool:
    """Return True when path_str explicitly targets a test file (tests/, *.test.*, test_*.py)."""
    norm = _norm_rel(path_str)
    if not norm:
        return False
    parts = Path(norm).parts
    name = parts[-1].lower()
    if any(p.lower() in _TEST_DIRS for p in parts[:-1]):
        return True
    return (name.startswith("test_") and name.endswith(".py")) or name.endswith("_test.py") or ".test." in name or ".spec." in name


def _run_git_lines(repo_root: Path, *args: str) -> list[str] | None:
    proc = subprocess.run(["git", *args], cwd=repo_root, capture_output=True, text=True, check=False)
    return [ln for ln in proc.stdout.splitlines() if ln.strip()] if proc.returncode == 0 else None


def get_slice_changed_files(repo_root: Path, since_ref: str | None = None) -> set[str] | None:
    """Return normalized modified/added/untracked file paths in the slice, or None if not a git repo."""
    if _run_git_lines(repo_root, "rev-parse", "--is-inside-work-tree") is None:
        return None
    ref = (since_ref or "HEAD").strip() or "HEAD"
    diff_lines = _run_git_lines(repo_root, "diff", "--name-only", ref)
    if diff_lines is None:
        diff_lines = _run_git_lines(repo_root, "diff", "--name-only") or []
    changed = {_norm_rel(ln) for ln in diff_lines if ln.strip()}
    for st_line in _run_git_lines(repo_root, "status", "--porcelain", "-uall") or []:
        raw = st_line[3:].strip() if len(st_line) > 3 else ""
        if " -> " in raw:
            raw = raw.split(" -> ", 1)[1].strip()
        if parsed := _norm_rel(raw):
            changed.add(parsed)
    return changed


def changed_python_files(repo_root: Path, since_ref: str | None = None) -> list[str]:
    """Return sorted existing `.py` files changed in the current slice."""
    changed = get_slice_changed_files(repo_root, since_ref)
    return sorted(p for p in (changed or set()) if p.endswith(".py") and (repo_root / p).is_file())


def check_target_test_files_touched(
    repo_root: Path, target_files: list[str] | None, since_ref: str | None = None, *, tests_passed: bool = False,
) -> tuple[bool, str, str]:
    """Verify explicit test files in target_files exist/pass or appear in slice diff; return (ok, label, section)."""
    expected = [_norm_rel(p) for p in (target_files or []) if p and is_test_file_path(str(p))]
    if not expected or (changed := get_slice_changed_files(repo_root, since_ref)) is None:
        return True, "", ""
    untouched = [p for p in expected if p not in changed]
    if tests_passed:
        untouched = [p for p in untouched if not (repo_root / p).is_file()]
    label = f"target_test_files ({', '.join(expected)})"
    if not untouched:
        return True, label, ""
    msg = (
        "=== TARGET TEST FILE GATE (1) ===\n"
        f"Untouched target test file(s) missing from slice diff: {', '.join(untouched)}. "
        "Create or update every test file listed in target_files before review."
    )
    return False, label, msg


def resolve_ty_binary(repo_root: Path | None = None) -> str | None:
    """Find `ty` on PATH or in evals/.venv/bin/ty, returning None when unavailable."""
    if found := shutil.which("ty"):
        return found
    candidates = [Path(sys.executable).parent / "ty", Path(__file__).resolve().parent.parent / "evals" / ".venv" / "bin" / "ty"]
    if repo_root is not None:
        candidates.append(repo_root / "evals" / ".venv" / "bin" / "ty")
    return next((str(c) for c in candidates if c.is_file() and os.access(c, os.X_OK)), None)
