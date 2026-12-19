"""AST, import-cycle, unused-symbol, stale-phrase, and prompt-duplication checks."""

from __future__ import annotations

import ast
import re
from pathlib import Path

MAX_LINES = 200
MAX_NESTING = 3
CODE_EXTS = {".py", ".js", ".html", ".css"}
_NEST_NODES = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try, ast.Match)
_PROMPT_MODULES = ("scroll", "blueprint_spec", "profiles", "lead_dev", "coder_prompt", "reviewer", "recovery")
_STALE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("clarifying questions", re.compile(r"clarifying questions", re.IGNORECASE)),
    ("Send to Cauldron", re.compile(r"Send to Cauldron")),
    ("Send & Start", re.compile(r"Send & Start")),
    ("phase_cutline", re.compile(r"\bphase_cutline\b")),
    ("/plan", re.compile(r"(?<![A-Za-z0-9_/-])/plan(?![A-Za-z0-9_-])")),
    ("Hero in the Loop", re.compile(r"Hero in the Loop", re.IGNORECASE)),
    ("Time Travel", re.compile(r"Time Travel")),
    ("Settings (UI label)", re.compile(r"Notebook\s+Settings|Settings\s*&\s*Sources")),
]
_STALE_ALLOW = {"factory/git_branch.py": {"Time Travel"}, "factory/scroll_skills.py": {"Send & Start"}}
_JS_EXPORT_RE = re.compile(r"^\s*export\s+(?:(?:async\s+)?function|const|let|var|class)\s+([A-Za-z_$][\w$]*)", re.MULTILINE)
_JS_BRACE_EXPORT_RE = re.compile(r"^\s*export\s*\{([^}]+)\}", re.MULTILINE)
_WORD_RE = re.compile(r"[a-z0-9_-]+")


def max_block_nesting(stmts: list[ast.stmt], depth: int = 0) -> int:
    best = depth
    for node in stmts:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            best = max(best, max_block_nesting(node.body, 0))
        elif isinstance(node, ast.If):
            best = max(best, max_block_nesting(node.body, depth + 1))
            od = depth if (len(node.orelse) == 1 and isinstance(node.orelse[0], ast.If)) else depth + 1
            best = max(best, max_block_nesting(node.orelse, od))
        elif isinstance(node, _NEST_NODES):
            sub_lists = [getattr(node, f, []) for f in ("body", "orelse", "finalbody")]
            sub_lists.extend(h.body for h in getattr(node, "handlers", []))
            sub_lists.extend(c.body for c in getattr(node, "cases", []))
            best = max([best, depth + 1, *(max_block_nesting(b, depth + 1) for b in sub_lists if b)])
    return best


def _module_imports(tree: ast.Module) -> set[str]:
    deps: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.If) and isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING":
            continue
        for sub in ast.walk(node):
            if isinstance(sub, ast.Import):
                deps.update(a.name.split(".")[1] for a in sub.names if a.name.startswith("factory."))
            elif isinstance(sub, ast.ImportFrom) and sub.module and sub.module.startswith("factory."):
                deps.add(sub.module.split(".")[1])
            elif isinstance(sub, ast.ImportFrom) and sub.module == "factory":
                deps.update(a.name for a in sub.names)
    return deps


def check_import_cycles(root: Path) -> list[str]:
    graph = {
        py.stem: _module_imports(ast.parse(py.read_text(encoding="utf-8"), filename=py.name))
        for py in sorted((root / "factory").glob("*.py"))
    }
    state: dict[str, int] = {}
    cycles: list[str] = []

    def dfs(mod: str, trail: list[str]) -> None:
        state[mod] = 1
        for dep in sorted(graph.get(mod, ())):
            if dep not in graph:
                continue
            if state.get(dep) == 1:
                cycles.append(" -> ".join([*trail[trail.index(dep):], dep]))
            elif state.get(dep, 0) == 0:
                dfs(dep, [*trail, dep])
        state[mod] = 2

    for mod in sorted(graph):
        if state.get(mod, 0) == 0:
            dfs(mod, [mod])
    return cycles


def _record_all_exports(node: ast.Assign, counts: dict[str, int]) -> None:
    if not any(isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets):
        return
    for elt in getattr(node.value, "elts", []):
        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
            counts[elt.value] = counts.get(elt.value, 0) + 1


def _collect_py_refs(root: Path) -> dict[str, int]:
    counts: dict[str, int] = {}
    for py in (root / "factory").rglob("*.py"):
        if "__pycache__" in py.parts:
            continue
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                counts[node.id] = counts.get(node.id, 0) + 1
            elif isinstance(node, ast.Attribute):
                counts[node.attr] = counts.get(node.attr, 0) + 1
            elif isinstance(node, ast.alias):
                counts[node.name] = counts.get(node.name, 0) + 1
            elif isinstance(node, ast.Assign):
                _record_all_exports(node, counts)
    return counts


def check_unused_python(root: Path) -> list[str]:
    refs = _collect_py_refs(root)
    unused: list[str] = []
    for py in sorted((root / "factory").glob("*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=py.name)
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if node.name == "main" or node.name.startswith(("do_", "handle_", "test_")):
                continue
            if refs.get(node.name, 0) == 0:
                unused.append(f"{py.relative_to(root).as_posix()}:{node.lineno} {node.name}")
    return unused


def check_unused_js_exports(root: Path) -> list[str]:
    static_dir = root / "factory" / "static"
    js_files = sorted(static_dir.rglob("*.js")) if static_dir.is_dir() else []
    texts = {p: p.read_text(encoding="utf-8", errors="ignore") for p in [*js_files, *sorted(static_dir.rglob("*.html"))]}
    unused: list[str] = []
    for js in js_files:
        names = set(_JS_EXPORT_RE.findall(texts[js]))
        for grp in _JS_BRACE_EXPORT_RE.findall(texts[js]):
            names.update(part.strip().split()[-1] for part in grp.split(",") if part.strip())
        for name in sorted(names):
            pat = re.compile(rf"\b{re.escape(name)}\b")
            if not any(pat.search(txt) for path, txt in texts.items() if path != js):
                unused.append(f"{js.relative_to(root).as_posix()}: export {name}")
    return unused


def check_stale_phrases(root: Path) -> list[str]:
    hits: list[str] = []
    for path in sorted((root / "factory").rglob("*")):
        if not path.is_file() or "tests" in path.parts or "__pycache__" in path.parts or path.suffix not in CODE_EXTS:
            continue
        rel = path.relative_to(root).as_posix()
        allowed = _STALE_ALLOW.get(rel, set())
        for lineno, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), start=1):
            for label, pat in _STALE_PATTERNS:
                if label not in allowed and pat.search(line):
                    hits.append(f"{rel}:{lineno} [{label}] {line.strip()[:90]}")
    return hits


def _prompt_clauses(py: Path) -> list[tuple[str, set[str]]]:
    tree = ast.parse(py.read_text(encoding="utf-8"), filename=py.name)
    clauses: list[tuple[str, set[str]]] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str) and len(node.value) >= 60):
            continue
        for line in node.value.splitlines():
            clean = line.strip(" -*\t")
            words = set(_WORD_RE.findall(clean.lower()))
            if len(clean) >= 65 and len(words) >= 10:
                clauses.append((clean, words))
    return clauses


def _pair_prompt_dups(
    f1: str, c1: list[tuple[str, set[str]]], f2: str, c2: list[tuple[str, set[str]]]
) -> list[str]:
    found: list[str] = []
    for t1, w1 in c1:
        for t2, w2 in c2:
            jaccard = len(w1 & w2) / len(w1 | w2)
            if jaccard >= 0.72:
                found.append(f"{f1} <-> {f2} ({jaccard:.2f}): {t1[:72]}")
                break
    return found


def check_duplicate_prompts(root: Path) -> list[str]:
    by_file = [
        (py.relative_to(root).as_posix(), _prompt_clauses(py))
        for py in sorted((root / "factory").glob("*.py"))
        if any(py.stem.startswith(pref) for pref in _PROMPT_MODULES)
    ]
    dups: list[str] = []
    for i, (f1, c1) in enumerate(by_file):
        for f2, c2 in by_file[i + 1:]:
            dups.extend(_pair_prompt_dups(f1, c1, f2, c2))
    return dups
