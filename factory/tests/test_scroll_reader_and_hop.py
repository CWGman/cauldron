"""Unit tests for safe @file/@folder reader, 1-hop [[READ: ...]], and project-only gating."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory.notebooks import CHATS_BUCKET, ensure_bucket
from factory.projects import ensure_project_repo, resolve_project_dir
from factory.scroll import run_research_turn
from factory.scroll_reader import (
    MAX_FILE_CHARS,
    MAX_FOLDER_FILES,
    MAX_HOP_CHARS,
    PROJECT_READ_INSTRUCTION,
    parse_read_hop,
    read_hop_files,
    resolve_at_mentions,
)


def _seed_project(tmp_path: Path, slug: str = "demo-proj") -> Path:
    pdir = ensure_project_repo(slug, projects_root=tmp_path / "projects")
    for rel, content in (
        ("src/a.py", "def alpha():\n    return 1\n"),
        ("src/b.py", "def beta():\n    return 2\n"),
        ("src/c.py", "def gamma():\n    return 3\n"),
        ("src/d.py", "def delta():\n    return 4\n"),
        ("src/e.py", "def eps():\n    return 5\n"),
        ("src/f.py", "def zeta():\n    return 6\n"),
        ("big.txt", "X" * 15_000),
        (".env", "SECRET=nope\n"),
        (".env.local", "SECRET2=nope\n"),
        ("priv.key", "PRIVATE KEY\n"),
        ("package-lock.json", '{"lockfileVersion": 3}\n'),
        ("node_modules/pkg/index.js", "module.exports = 1;\n"),
        ("dist/bundle.js", "console.log(1);\n"),
    ):
        target = pdir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    (pdir / "bin.dat").write_bytes(b"\x00\x01\x02binary")
    outside = tmp_path / "outside.txt"
    outside.write_text("TOP SECRET\n", encoding="utf-8")
    (pdir / "link.txt").symlink_to(outside)
    return pdir


def test_resolve_at_mentions_blocks_secrets_traversal_and_enforces_caps(tmp_path: Path) -> None:
    pdir = _seed_project(tmp_path)
    prompt = (
        "Check @src/a.py @big.txt @.env @.env.local @priv.key @package-lock.json "
        "@node_modules/pkg/index.js @dist/bundle.js @../outside.txt @link.txt @bin.dat "
        "and email me@example.com"
    )
    block, paths, notes = resolve_at_mentions(pdir, prompt)
    assert paths == ["src/a.py", "big.txt"]
    assert "def alpha()" in block
    assert "SECRET" not in block and "TOP SECRET" not in block and "PRIVATE KEY" not in block
    assert "lockfileVersion" not in block and "module.exports" not in block
    assert "... [truncated]" in block
    assert len(block) < MAX_FILE_CHARS + 500
    joined_notes = " | ".join(notes)
    assert "@.env" in joined_notes and "@../outside.txt" in joined_notes and "@node_modules/pkg/index.js" in joined_notes
    assert "example.com" not in joined_notes

    f_block, f_paths, f_notes = resolve_at_mentions(pdir, "Inspect @src/")
    assert len(f_paths) == MAX_FOLDER_FILES
    assert "src/f.py" not in f_paths
    assert "capped at 5 files" in " ".join(f_notes)
    assert "def alpha()" in f_block


def test_parse_read_hop_and_read_hop_files_caps_and_blocks(tmp_path: Path) -> None:
    assert parse_read_hop("Plain answer without tag.") == []
    assert parse_read_hop("[[READ: src/a.py, src/b.py, src/c.py, src/d.py]]") == [
        "src/a.py", "src/b.py", "src/c.py"
    ]

    pdir = _seed_project(tmp_path)
    block, paths, notes = read_hop_files(pdir, ["src/a.py", ".env", "../outside.txt", "src/b.py"])
    assert paths == ["src/a.py"]
    assert "def alpha()" in block and "SECRET" not in block
    assert any("Blocked .env" in n for n in notes)

    big_block, big_paths, _ = read_hop_files(pdir, ["big.txt", "src/a.py"])
    assert big_paths == ["big.txt"]
    assert len(big_block) <= MAX_HOP_CHARS + 200


def test_option_b_one_hop_read_capped_at_one_hop_and_kv_prefix_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nb_root, proj_root = tmp_path / "nb", tmp_path / "projects"
    pdir = _seed_project(tmp_path, "demo-proj")
    ensure_bucket(nb_root, "demo-proj", "Use strict types.", kind="project", projects_root=proj_root)
    monkeypatch.setattr("factory.projects.DEFAULT_PROJECTS_ROOT", proj_root)
    monkeypatch.setattr("factory.scroll.resolve_project_dir", lambda s: resolve_project_dir(s, projects_root=proj_root))

    calls: list[list[dict[str, str]]] = []
    # Second reply intentionally tries to emit another [[READ:...]] to prove cap at 1 hop
    replies = iter(["[[READ: src/b.py]]", "Final answer using beta() [[READ: src/c.py]]"])

    def _fake_llm(messages: list[dict[str, str]], **_: Any) -> dict[str, Any]:
        calls.append(messages)
        return {"content": next(replies), "prompt_tokens": 50, "completion_tokens": 20, "latency_s": 0.1, "tps": 200.0}

    monkeypatch.setattr("factory.scroll.call_llm", _fake_llm)
    out = run_research_turn(
        notebook="demo-proj",
        chat_id="hop-1",
        user_text="Explain @src/a.py and how it calls beta",
        root=nb_root,
    )

    assert len(calls) == 2
    sys_msg = calls[0][0]["content"]
    user_msg = calls[0][-1]["content"]
    assert PROJECT_READ_INSTRUCTION in sys_msg
    assert sys_msg.index("## Project Preferences") < sys_msg.index("## Current Project State")
    assert "## Referenced Project Files" not in sys_msg
    assert "return 1" not in sys_msg
    assert "## Referenced Project Files" in user_msg and "return 1" in user_msg
    assert "return 2" in calls[1][-1]["content"]
    assert out["read_paths"] == ["src/a.py", "src/b.py"]
    assert out["trace"]["read_paths"] == ["src/a.py", "src/b.py"]
    assert "Final answer using beta()" in out["reply"]
    assert pdir.is_dir()


def test_chats_and_notebooks_never_run_project_reads_or_repo_packet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nb_root, proj_root = tmp_path / "nb", tmp_path / "projects"
    _seed_project(tmp_path, "notes-only")
    ensure_bucket(nb_root, "notes-only", kind="notebook", projects_root=proj_root)
    monkeypatch.setattr("factory.projects.DEFAULT_PROJECTS_ROOT", proj_root)
    monkeypatch.setattr("factory.scroll.resolve_project_dir", lambda s: resolve_project_dir(s, projects_root=proj_root))

    calls: list[list[dict[str, str]]] = []

    def _fake_llm(messages: list[dict[str, str]], **_: Any) -> dict[str, Any]:
        calls.append(messages)
        return {"content": "[[READ: src/a.py]]", "prompt_tokens": 10, "completion_tokens": 5, "latency_s": 0.05, "tps": 100.0}

    monkeypatch.setattr("factory.scroll.call_llm", _fake_llm)
    for bucket in (CHATS_BUCKET, "notes-only"):
        calls.clear()
        out = run_research_turn(notebook=bucket, chat_id="no-read", user_text="Look at @src/a.py", root=nb_root)
        assert len(calls) == 1
        assert PROJECT_READ_INSTRUCTION not in calls[0][0]["content"]
        assert "## Current Project State" not in calls[0][0]["content"]
        assert "def alpha()" not in calls[0][-1]["content"]
        assert out["read_paths"] == []
        assert "read_paths" not in out["trace"]
