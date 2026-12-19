"""Deterministic, zero-LLM symbol skeleton extraction for repo context packets."""

from __future__ import annotations

import ast
import re
from pathlib import Path

SKELETON_MAX_CHARS = 3500
MAX_FILE_BYTES = 512_000
IGNORED_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "venv",
    "dist",
    "dist-ui",
    "build",
    ".cauldron",
}
LOCKFILES = {
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "Cargo.lock",
    "poetry.lock",
    "uv.lock",
    "bun.lockb",
    "composer.lock",
    "Gemfile.lock",
}
_JS_EXTS = {".js", ".ts", ".jsx", ".tsx", ".mjs", ".cjs"}
_HTML_EXTS = {".html", ".htm"}
_SUPPORTED_EXTS = {".py", *_JS_EXTS, *_HTML_EXTS}
_JS_SYMBOL_RE = re.compile(
    r"^\s*(export\s+(?:default\s+)?)?(?:async\s+)?(function|class)\s+([A-Za-z_$][\w$]*)",
    re.MULTILINE,
)
_HTML_ID_RE = re.compile(r"""\bid\s*=\s*["']([^"'\s]+)["']""", re.IGNORECASE)


def is_ignored_path(rel: Path) -> bool:
    """Return True when a relative repo path should be excluded from repo maps."""
    return (
        any(part in IGNORED_DIRS or part.endswith(".egg-info") for part in rel.parts)
        or rel.name in LOCKFILES
        or rel.name.startswith(".env")
    )


def _format_py_func(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    args = [a.arg for a in (*node.args.posonlyargs, *node.args.args)]
    if node.args.vararg:
        args.append(f"*{node.args.vararg.arg}")
    args.extend(a.arg for a in node.args.kwonlyargs)
    if node.args.kwarg:
        args.append(f"**{node.args.kwarg.arg}")
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    return f"{prefix} {node.name}({', '.join(args)})"


def _format_py_class(node: ast.ClassDef) -> str:
    methods = [
        _format_py_func(child)
        for child in node.body
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    if not methods:
        return f"class {node.name}"
    return f"class {node.name} [{', '.join(methods[:8])}]"


def _extract_py_symbols(text: str) -> list[str]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    out: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            out.append(_format_py_class(node))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append(_format_py_func(node))
    return out


def _dedupe_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _extract_js_symbols(text: str) -> list[str]:
    found = [
        f"{'export ' if exp else ''}{kind} {name}"
        for exp, kind, name in _JS_SYMBOL_RE.findall(text)
    ]
    return _dedupe_order(found)


def _extract_html_ids(text: str) -> list[str]:
    return _dedupe_order([f"#{elem_id}" for elem_id in _HTML_ID_RE.findall(text)])


def extract_file_symbols(path: Path) -> list[str]:
    """Extract compact deterministic symbols from a single Python, JS/TS, or HTML file."""
    ext = path.suffix.lower()
    if ext not in _SUPPORTED_EXTS:
        return []
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return []
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    if ext == ".py":
        return _extract_py_symbols(text)
    if ext in _JS_EXTS:
        return _extract_js_symbols(text)
    return _extract_html_ids(text)


def _collect_ranked_files(project_root: Path) -> list[tuple[str, Path]]:
    ranked: list[tuple[float, str, Path]] = []
    for item in project_root.rglob("*"):
        rel = item.relative_to(project_root)
        if is_ignored_path(rel) or item.suffix.lower() not in _SUPPORTED_EXTS:
            continue
        if not item.is_file():
            continue
        try:
            mtime = item.stat().st_mtime
        except OSError:
            continue
        ranked.append((-mtime, rel.as_posix(), item))
    ranked.sort(key=lambda row: (row[0], row[1]))
    return [(rel_str, path) for _, rel_str, path in ranked]


def _append_bounded(entries: list[str], line: str, used: int, max_chars: int) -> int:
    sep = 1 if entries else 0
    if used + sep + len(line) <= max_chars:
        entries.append(line)
        return used + sep + len(line)
    remaining = max_chars - used - sep
    if remaining >= 40:
        entries.append(line[: remaining - 3].rstrip() + "...")
        return max_chars
    return max_chars


def build_symbol_skeleton(
    project_root: Path | None, max_chars: int = SKELETON_MAX_CHARS
) -> str:
    """Return a bounded `## Symbol Skeleton` section ranked by most recently modified files."""
    if project_root is None or not project_root.is_dir() or max_chars <= 0:
        return ""
    header = "## Symbol Skeleton\n"
    if len(header) >= max_chars:
        return header[:max_chars]
    entries: list[str] = []
    used = len(header)
    for rel_str, path in _collect_ranked_files(project_root):
        if used >= max_chars:
            break
        symbols = extract_file_symbols(path)
        if not symbols:
            continue
        line = f"- {rel_str}: {', '.join(symbols)}"
        used = _append_bounded(entries, line, used, max_chars)
    return f"{header}" + "\n".join(entries) if entries else ""
