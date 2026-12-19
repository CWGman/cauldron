"""Zero-dependency codebase & plain-English harness hygiene audit for factory/."""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

from scripts.hygiene_checks import (
    CODE_EXTS,
    MAX_LINES,
    MAX_NESTING,
    check_duplicate_prompts,
    check_import_cycles,
    check_stale_phrases,
    check_unused_js_exports,
    check_unused_python,
    max_block_nesting,
)

_PORTABILITY_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("hardcoded LAN IP", re.compile(r"192\.168\.1\.")),
    ("hardcoded home path", re.compile(r"/home/cole\b")),
    ("hardcoded repo path", re.compile(r"~/ai-datacenter\b")),
    ("hardcoded body-box display", re.compile(r"body-box", re.IGNORECASE)),
]
_LEGACY_UI_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Save Checkpoint", re.compile(r"Save Checkpoint", re.IGNORECASE)),
    ("Load Save", re.compile(r"Load Save", re.IGNORECASE)),
    ("Auto-Save", re.compile(r"\bAuto-Save\b")),
]


def _scan_file(path: Path, root: Path, patterns: list[tuple[str, re.Pattern[str]]]) -> list[str]:
    rel = path.relative_to(root).as_posix()
    hits: list[str] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), start=1):
        hits.extend(
            f"{rel}:{lineno} [{label}] {line.strip()[:90]}"
            for label, pat in patterns
            if pat.search(line)
        )
    return hits


def _scan_patterns(paths: list[Path], root: Path, patterns: list[tuple[str, re.Pattern[str]]]) -> list[str]:
    return [hit for path in paths for hit in _scan_file(path, root, patterns)]


def check_portability(root: Path) -> list[str]:
    """Flag hardcoded homelab IPs, paths, usernames, or literal body-box display strings in factory/."""
    files = [
        p for p in sorted((root / "factory").rglob("*"))
        if p.is_file() and "tests" not in p.parts and "__pycache__" not in p.parts and p.suffix in CODE_EXTS
    ]
    return _scan_patterns(files, root, _PORTABILITY_PATTERNS)


def check_legacy_ui_terms(root: Path) -> list[str]:
    """Flag stale Save Checkpoint / Load Save / Auto-Save terminology in active UI templates/JS."""
    static_dir = root / "factory" / "static"
    if not static_dir.is_dir():
        return []
    files = [p for p in sorted(static_dir.rglob("*")) if p.is_file() and p.suffix in {".html", ".js", ".css"}]
    return _scan_patterns(files, root, _LEGACY_UI_PATTERNS)


def check_sizes_and_nesting(root: Path) -> list[str]:
    """Report any factory/ code file over MAX_LINES or Python AST nesting over MAX_NESTING."""
    issues: list[str] = []
    factory_dir = root / "factory"
    for path in sorted(factory_dir.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts or path.suffix not in CODE_EXTS:
            continue
        rel = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8", errors="ignore")
        n_lines = len(text.splitlines())
        if n_lines > MAX_LINES:
            issues.append(f"{rel}: {n_lines} lines (max {MAX_LINES})")
        if path.suffix == ".py":
            depth = max_block_nesting(ast.parse(text, filename=rel).body)
            if depth > MAX_NESTING:
                issues.append(f"{rel}: AST nesting depth {depth} (max {MAX_NESTING})")
    return issues


def run_audit(root: Path) -> dict[str, list[str]]:
    """Run all hygiene checks under root and return section -> violations."""
    return {
        "size_and_nesting": check_sizes_and_nesting(root),
        "import_cycles": check_import_cycles(root),
        "unused_python": check_unused_python(root),
        "unused_js_exports": check_unused_js_exports(root),
        "stale_phrases": check_stale_phrases(root),
        "duplicate_prompts": check_duplicate_prompts(root),
        "portability": check_portability(root),
        "legacy_ui_terms": check_legacy_ui_terms(root),
    }


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    report = run_audit(root)
    total = 0
    for section, items in report.items():
        print(f"=== {section} ({len(items)}) ===")
        for item in items:
            print(f"  - {item}")
        total += len(items)
    print(f"\nTOTAL VIOLATIONS: {total}")
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main())
