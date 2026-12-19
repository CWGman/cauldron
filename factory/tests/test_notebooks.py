"""Offline unit tests for factory.notebooks."""

import json
from pathlib import Path

import pytest

from factory.notebooks import (
    CHATS_BUCKET,
    append_eval_case,
    ensure_notebook,
    list_workspace,
    load_chat,
    load_sources_text,
    move_chat,
    save_chat,
    save_instructions,
    save_source,
    slugify,
)


def test_slugify_and_path_traversal_guard(tmp_path: Path) -> None:
    assert slugify("My Project!") == "my-project"
    assert slugify(CHATS_BUCKET) == CHATS_BUCKET
    with pytest.raises(ValueError):
        slugify("///...")
    nb = ensure_notebook(tmp_path, "../escape")
    assert nb["slug"] == "escape"
    assert (tmp_path / "escape").is_dir()


def test_workspace_move_sources_and_evals(tmp_path: Path) -> None:
    ws = list_workspace(tmp_path)
    assert ws["notebooks"] == []

    ensure_notebook(tmp_path, "ai-eng", "Be concise.")
    save_instructions(tmp_path, "ai-eng", "Cite sources in italics.")
    fname = save_source(tmp_path, "ai-eng", "pydantic-notes", "BaseModel v2 guide")
    assert fname == "pydantic-notes.md"
    assert "BaseModel v2 guide" in load_sources_text(tmp_path, "ai-eng")

    save_chat(tmp_path, CHATS_BUCKET, {"id": "chat-1", "title": "First", "messages": []})
    move_chat(tmp_path, CHATS_BUCKET, "ai-eng", "chat-1")
    assert load_chat(tmp_path, "ai-eng", "chat-1")["title"] == "First"

    eval_path = append_eval_case(tmp_path, "ai-eng", {"prompt": "hi", "response": "hello"})
    line = json.loads(eval_path.read_text(encoding="utf-8").strip())
    assert line["prompt"] == "hi" and "saved_at" in line


def test_archive_and_prune(tmp_path: Path) -> None:
    import os

    from factory.notebooks import (
        ARCHIVE_BUCKET,
        archive_chat,
        archive_notebook,
        prune_archive,
    )

    ensure_notebook(tmp_path, "temp-proj")
    save_chat(tmp_path, "temp-proj", {"id": "c1", "title": "Temp", "messages": []})
    res_c = archive_chat(tmp_path, "temp-proj", "c1")
    arch_file = tmp_path / ARCHIVE_BUCKET / "chats" / res_c["archived"]
    assert arch_file.is_file()

    res_n = archive_notebook(tmp_path, "temp-proj")
    arch_dir = tmp_path / ARCHIVE_BUCKET / "notebooks" / res_n["archived"]
    assert arch_dir.is_dir()

    # Backdate mtime by 31 days and verify prune_archive removes both
    old_ts = arch_file.stat().st_mtime - (31 * 86400)
    os.utime(arch_file, (old_ts, old_ts))
    os.utime(arch_dir, (old_ts, old_ts))
    assert prune_archive(tmp_path, max_age_days=30) == 2
    assert not arch_file.exists() and not arch_dir.exists()
