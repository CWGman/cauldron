"""Safe Project @file/@folder reader and 1-hop [[READ: ...]] autonomous reader."""

from __future__ import annotations

import os
import re
from pathlib import Path

from factory.fs_tree import BLOCKED_NAMES, BLOCKED_SUFFIXES, SKIP_DIRS, _clip_text

MAX_FILE_CHARS = 12_000
MAX_FOLDER_FILES = 5
MAX_FOLDER_CHARS = 16_000
MAX_HOP_FILES = 3
MAX_HOP_CHARS = 12_000

PROJECT_READ_INSTRUCTION = (
    "If you need to inspect an unmentioned file from the project skeleton before answering, "
    "reply ONLY with [[READ: rel/path1, rel/path2]] (max 3 files, 1 hop)."
)

READER_SKIP_DIRS = SKIP_DIRS | {"dist", "dist-ui", "build"}
READER_BLOCKED_NAMES = BLOCKED_NAMES | {
    ".npmrc", ".netrc", "credentials.json", "package-lock.json", "yarn.lock",
    "pnpm-lock.yaml", "poetry.lock", "uv.lock", "Cargo.lock", "composer.lock",
    "Gemfile.lock", "Pipfile.lock", "bun.lock", "bun.lockb",
}
READER_BLOCKED_SUFFIXES = BLOCKED_SUFFIXES | {
    ".pfx", ".crt", ".cer", ".jks", ".keystore", ".png", ".jpg", ".jpeg", ".gif",
    ".ico", ".webp", ".pdf", ".zip", ".tar", ".gz", ".wasm", ".so", ".dll",
    ".exe", ".bin", ".woff", ".woff2", ".ttf", ".mp3", ".mp4", ".ogg", ".wav",
}

_MENTION_RE = re.compile(r"(?:^|(?<=[\s(\[\{\"']))@([A-Za-z0-9_./\-]+)")
_HOP_RE = re.compile(r"\[\[READ:\s*([^\]]+)\]\]")


def _is_reader_blocked(path: Path) -> bool:
    name = path.name
    if name in READER_SKIP_DIRS or name in READER_BLOCKED_NAMES or name.startswith(".env"):
        return True
    return path.suffix.lower() in READER_BLOCKED_SUFFIXES


def _resolve_safe_path(project_root: Path, rel_path: str) -> tuple[Path, Path]:
    base = project_root.resolve()
    stripped = rel_path.strip()
    if not stripped or "\x00" in stripped or stripped.startswith("/"):
        raise PermissionError("Path traversal blocked")
    target = (base / stripped).resolve()
    if not target.is_relative_to(base):
        raise PermissionError("Path traversal blocked")
    ancestors = [p for p in [target, *target.parents] if p != base and p.is_relative_to(base)]
    if target != base and any(_is_reader_blocked(p) for p in ancestors):
        raise PermissionError("Access to restricted path blocked")
    return base, target


def _read_safe_text(target: Path, max_chars: int) -> str:
    raw = target.read_bytes()
    if b"\x00" in raw[:2048]:
        raise ValueError("Binary file skipped")
    text, _ = _clip_text(raw.decode("utf-8", errors="replace"), max_chars)
    return text


def _collect_folder_files(base: Path, folder: Path, limit: int = MAX_FOLDER_FILES) -> tuple[list[Path], int]:
    found: list[Path] = []
    extra = 0
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames[:] = sorted(d for d in dirnames if not _is_reader_blocked(Path(d)))
        cur = Path(dirpath)
        for name in sorted(filenames):
            resolved = (cur / name).resolve()
            if not resolved.is_relative_to(base) or _is_reader_blocked(resolved):
                continue
            if len(found) < limit:
                found.append(resolved)
            else:
                extra += 1
    return found, extra


def _read_formatted_file(base: Path, target: Path, max_chars: int, label: str) -> tuple[str | None, str | None, str | None]:
    rel = target.relative_to(base).as_posix()
    try:
        body = _read_safe_text(target, max_chars)
    except (OSError, ValueError) as exc:
        return None, None, f"Skipped {label}: {exc}"
    return f"### File: {rel}\n```\n{body}\n```", rel, None


def _read_folder_excerpts(base: Path, target: Path, raw_ref: str) -> tuple[list[str], list[str], list[str]]:
    blocks, read_paths, notes = [], [], []
    files, extra = _collect_folder_files(base, target, MAX_FOLDER_FILES)
    if not files:
        return [], [], [f"No readable files in @{raw_ref}"]
    used = 0
    for fpath in files:
        rem = min(MAX_FILE_CHARS, MAX_FOLDER_CHARS - used)
        if rem <= 0:
            notes.append(f"Folder cap reached for @{raw_ref}")
            break
        block, rel, note = _read_formatted_file(base, fpath, rem, fpath.name)
        if note:
            notes.append(note)
        elif block and rel:
            blocks.append(block)
            read_paths.append(rel)
            used += len(block)
    if extra > 0:
        notes.append(f"@{raw_ref}: capped at {MAX_FOLDER_FILES} files ({extra} more skipped)")
    return blocks, read_paths, notes


def _extract_mentions(text: str) -> list[str]:
    tokens = [m.group(1).rstrip(".,;:!?)\"'") for m in _MENTION_RE.finditer(text)]
    return list(dict.fromkeys(t for t in tokens if t))


def _resolve_one_mention(
    project_root: Path, raw_ref: str
) -> tuple[list[str], list[str], list[str]]:
    try:
        base, target = _resolve_safe_path(project_root, raw_ref)
    except PermissionError as exc:
        return [], [], [f"Blocked @{raw_ref}: {exc}"]
    if not target.exists():
        return [], [], [f"Not found @{raw_ref}"]
    if target.is_dir():
        return _read_folder_excerpts(base, target, raw_ref)
    block, rel, note = _read_formatted_file(base, target, MAX_FILE_CHARS, f"@{raw_ref}")
    if note:
        return [], [], [note]
    return ([block] if block else []), ([rel] if rel else []), []


def resolve_at_mentions(project_root: Path, text: str) -> tuple[str, list[str], list[str]]:
    """Resolve @file and @folder/ mentions safely inside project_root."""
    blocks, read_paths, notes = [], [], []
    for raw_ref in _extract_mentions(text):
        b_list, p_list, n_list = _resolve_one_mention(project_root, raw_ref)
        blocks.extend(b_list)
        read_paths.extend(p for p in p_list if p not in read_paths)
        notes.extend(n_list)
    formatted = ("## Referenced Project Files (@mentions)\n" + "\n\n".join(blocks)) if blocks else ""
    return formatted, read_paths, notes


def parse_read_hop(reply_text: str) -> list[str]:
    """Detect [[READ: path1, path2]] sentinel and return up to 3 clean relative paths."""
    match = _HOP_RE.search(reply_text or "")
    if not match:
        return []
    paths: list[str] = []
    for part in match.group(1).split(","):
        cleaned = part.strip().strip("`\"'").lstrip("@")
        if cleaned and cleaned not in paths:
            paths.append(cleaned)
        if len(paths) >= MAX_HOP_FILES:
            break
    return paths


def read_hop_files(project_root: Path, rel_paths: list[str]) -> tuple[str, list[str], list[str]]:
    """Safely read up to 3 requested hop files capped at 12,000 chars total."""
    blocks, read_paths, notes = [], [], []
    used = 0
    for raw_rel in rel_paths[:MAX_HOP_FILES]:
        rem = MAX_HOP_CHARS - used
        if rem <= 0:
            notes.append("1-hop char cap reached")
            break
        try:
            base, target = _resolve_safe_path(project_root, raw_rel)
        except PermissionError as exc:
            notes.append(f"Blocked {raw_rel}: {exc}")
            continue
        if not target.is_file():
            notes.append(f"Not found {raw_rel}")
            continue
        block, rel, note = _read_formatted_file(base, target, rem, raw_rel)
        if note:
            notes.append(note)
        elif block and rel:
            blocks.append(block)
            read_paths.append(rel)
            used += len(block)
    formatted = ("## Requested Project Files (1-hop read)\n" + "\n\n".join(blocks)) if blocks else ""
    return formatted, read_paths, notes


def build_hop_followup(hop_block: str, hop_notes: list[str]) -> str:
    """Construct the dynamic tail message appended after a 1-hop [[READ: ...]] request."""
    parts = [hop_block] if hop_block else []
    if hop_notes:
        parts.append("Read notes: " + "; ".join(hop_notes))
    parts.append("Provide your final answer now using the files above. Do not emit another [[READ: ...]] tag.")
    return "\n\n".join(parts)
