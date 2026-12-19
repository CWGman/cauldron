"""Unit tests for Wave 4: on-demand Lead Dev library docs via local SearXNG."""

from __future__ import annotations

import json
import urllib.error
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from factory import lib_docs
from factory.lead_dev import build_lead_dev_prompt, plan_spec
from factory.scroll_stamp import stamp_to_cauldron
from factory.web_search import search_searxng


def _mock_resp(payload: dict[str, Any]) -> MagicMock:
    resp = MagicMock()
    resp.read.return_value = json.dumps(payload).encode("utf-8")
    resp.__enter__.return_value = resp
    return resp


def test_fetch_library_docs_degrades_when_unset_or_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    search_calls: list[str] = []
    monkeypatch.delenv("SEARXNG_URL", raising=False)
    monkeypatch.setattr(
        lib_docs, "search_searxng",
        lambda q, **_k: (search_calls.append(q), [{"title": "T", "snippet": "S"}])[1],
    )
    assert lib_docs.fetch_library_docs(["fastapi", "pydantic"]) == ""
    assert search_calls == []

    # Unreachable SearXNG degrades immediately to "" and stops after first failed probe
    attempts: list[str] = []

    def _boom(req: Any, timeout: float = 4.0) -> Any:
        attempts.append(getattr(req, "full_url", ""))
        raise urllib.error.URLError("connection refused")

    monkeypatch.setenv("SEARXNG_URL", "http://127.0.0.1:8888/search")
    monkeypatch.setattr(lib_docs, "search_searxng", search_searxng)
    monkeypatch.setattr("urllib.request.urlopen", _boom)
    assert lib_docs.fetch_library_docs(["fastapi", "httpx", "uvicorn"]) == ""
    assert len(attempts) == 1


def test_fetch_library_docs_skips_builtins_caps_caches_and_truncates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SEARXNG_URL", "http://127.0.0.1:8888/search")
    queries: list[str] = []

    def _fake_search(q: str, **_kw: Any) -> list[dict[str, str]]:
        queries.append(q)
        return [{"title": f"Docs for {q.split()[0]}", "snippet": "Use v2 API " + ("x" * 180)}]

    monkeypatch.setattr(lib_docs, "search_searxng", _fake_search)
    libs = ["sqlite3", "json", "vanilla HTML/CSS/JS", "localStorage", "fastapi", "pydantic>=2", "httpx", "uvicorn", "extra_pkg"]
    block = lib_docs.fetch_library_docs(libs, max_chars=2400)
    assert block.startswith("## Library Reference Notes (Current APIs)\n")
    assert len(queries) == 4
    assert all("sqlite3" not in q and "localstorage" not in q.lower() and "extra_pkg" not in q for q in queries)
    assert lib_docs.fetch_library_docs(libs, max_chars=2400) == block
    assert len(queries) == 4  # Cache hit on repeat call

    capped = lib_docs.fetch_library_docs(libs, max_chars=180)
    assert capped.startswith("## Library Reference Notes (Current APIs)\n")
    assert len(capped) <= 180


def test_blueprint_libraries_inject_into_lead_dev_tail_without_persisting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SEARXNG_URL", "http://127.0.0.1:8888/search")
    monkeypatch.setattr(
        lib_docs, "search_searxng",
        lambda q, **_k: [{"title": f"{q.split()[0]} API", "snippet": "Use Annotated Depends() in FastAPI 0.115."}],
    )
    nb_dir = tmp_path / "nb" / "demo-api"
    nb_dir.mkdir(parents=True)
    (nb_dir / "blueprint.json").write_text(json.dumps({"libraries": ["fastapi", "sqlite3"]}), encoding="utf-8")
    monkeypatch.setattr(lib_docs, "DEFAULT_ROOT", tmp_path / "nb")
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr("factory.scroll_stamp.ensure_project_dir", lambda _s: repo)
    monkeypatch.setenv("LITELLM_MASTER_KEY", "test-key")

    sent: list[dict[str, Any]] = []
    plan_json = json.dumps({
        "status": "ready", "clarifying_questions": [],
        "work_orders": [{"id": "WO-1", "title": "API", "goal": "Build routes", "target_files": ["api.py"]}],
    })
    with patch(
        "factory.lead_dev.urllib.request.urlopen",
        side_effect=lambda req, timeout=0: (
            sent.append(json.loads((req.data or b"{}").decode("utf-8"))),
            _mock_resp({"choices": [{"message": {"content": plan_json}}]}),
        )[1],
    ):
        stamped = stamp_to_cauldron(
            "Demo", "Build FastAPI app", project="demo-api", board_root=tmp_path / "board", use_lead_dev=True
        )
    user_prompt = sent[0]["messages"][1]["content"]
    assert "## Library Reference Notes (Current APIs)" in user_prompt
    assert "Annotated Depends()" in user_prompt
    assert user_prompt.index("=== REPO FILE TREE ===") < user_prompt.index("## Library Reference Notes (Current APIs)")
    assert "## Library Reference Notes (Current APIs)" not in Path(stamped["path"]).read_text(encoding="utf-8")

    # Direct build_lead_dev_prompt preserves static prefix byte-for-byte
    base = build_lead_dev_prompt("Spec", "=== REPO FILE TREE ===\na.py")
    notes = lib_docs.fetch_library_docs(["fastapi"])
    with_docs = build_lead_dev_prompt("Spec", "=== REPO FILE TREE ===\na.py", lib_docs=notes)
    assert with_docs.startswith(base)
    with patch("factory.lead_dev.urllib.request.urlopen", return_value=_mock_resp({"choices": [{"message": {"content": plan_json}}]})):
        assert plan_spec("Spec", repo, libraries=["fastapi"]).status == "ready"
