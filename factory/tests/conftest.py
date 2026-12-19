"""Pytest isolation fixture so offline unit tests never mutate user notebooks/ or live RAG."""

from __future__ import annotations

from pathlib import Path

import pytest

from factory import lib_docs, rag_bridge


@pytest.fixture(autouse=True)
def _isolate_rag_and_lib_docs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rag_bridge, "DEFAULT_ROOT", tmp_path / "_test_notebooks")
    monkeypatch.delenv("SEARXNG_URL", raising=False)
    lib_docs.clear_doc_cache()
    try:
        import sidecar.rag as sidecar_rag

        monkeypatch.setattr(sidecar_rag, "rag_health", lambda *_a, **_k: (False, "test offline"))
    except ImportError:
        pass
