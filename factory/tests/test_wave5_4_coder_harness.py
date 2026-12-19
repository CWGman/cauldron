"""Unit tests for Wave 5.4: Qwen4 output headroom, streaming early aborts, and preflight hints."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from factory.coder_context import MAX_RELATED_TESTS, build_preflight_hints
from factory.coder_timeout import (
    DEFAULT_CODER_STALL_S,
    MAX_CODER_STALL_S,
    MIN_CODER_STALL_S,
    TIMEOUT_DIAGNOSIS_HEADER,
    TIMEOUT_RC,
    extract_timeout_diagnosis,
    resolve_coder_stall_s,
)
from factory.runner_coder import build_coder_prompt, run_cmd
from factory.schemas import WorkOrder


def _docker_script_popen(script: str):
    real_popen = subprocess.Popen

    def _spawn(_cmd: list[str], **kwargs: object) -> subprocess.Popen[bytes]:
        return real_popen([sys.executable, "-u", "-c", script], **kwargs)

    return _spawn


def test_opencode_json_qwen4_output_headroom() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    cfg_path = next((p / "opencode.json" for p in (repo_root, repo_root.parent) if (p / "opencode.json").is_file()), None)
    if cfg_path is None:
        pytest.skip("parent opencode.json not present in standalone cauldron checkout")
    data = json.loads(cfg_path.read_text(encoding="utf-8"))
    models = data["providers"]["litellm"]["models"]
    assert models["local-qwen4-35b-a3b"]["limit"]["output"] == 16384
    assert models["local-qwen4-35b-a3b-abliterated"]["limit"]["output"] == 16384


def test_resolve_coder_stall_s_bounds_and_disable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CAULDRON_CODER_STALL_S", raising=False)
    assert resolve_coder_stall_s() == DEFAULT_CODER_STALL_S == 300
    monkeypatch.setenv("CAULDRON_CODER_STALL_S", "0")
    assert resolve_coder_stall_s() == 0
    monkeypatch.setenv("CAULDRON_CODER_STALL_S", "15")
    assert resolve_coder_stall_s() == MIN_CODER_STALL_S == 60
    monkeypatch.setenv("CAULDRON_CODER_STALL_S", "5000")
    assert resolve_coder_stall_s() == MAX_CODER_STALL_S == 900
    monkeypatch.setenv("CAULDRON_CODER_STALL_S", "240")
    assert resolve_coder_stall_s() == 240
    monkeypatch.setenv("CAULDRON_CODER_STALL_S", "not-a-number")
    assert resolve_coder_stall_s() == DEFAULT_CODER_STALL_S


def test_streaming_run_cmd_aborts_early_on_malformed_tool_call_loop_and_kills_container(
    tmp_path: Path,
) -> None:
    loop_script = (
        "import sys, time\n"
        "print('\\x1b[31mError: Invalid tool call #1\\x1b[0m', flush=True)\n"
        "print('Please reissue the call with complete arguments', flush=True)\n"
        "print('INVALID TOOL CALL again', flush=True)\n"
        "time.sleep(30)\n"
    )
    killed: list[str | None] = []
    docker_cmd = ["docker", "run", "--rm", "--name", "cauldron-run-deadbeef", "sandbox", "opencode"]

    start = time.monotonic()
    with (
        patch("factory.runner_coder.subprocess.Popen", side_effect=_docker_script_popen(loop_script)),
        patch("factory.runner_coder.kill_sandbox_container", side_effect=killed.append),
    ):
        rc, out = run_cmd(docker_cmd, tmp_path, timeout_s=30, stall_s=10)
    elapsed = time.monotonic() - start

    assert rc == TIMEOUT_RC
    assert elapsed < 5.0
    assert killed == ["cauldron-run-deadbeef"]
    assert "Early abort:" in out and "malformed tool-call loop" in out
    assert "cauldron-run-deadbeef" in out
    assert "\x1b[" not in out
    diag = extract_timeout_diagnosis(out)
    assert diag.startswith(f"{TIMEOUT_DIAGNOSIS_HEADER}\n") and "malformed tool-call loop" in diag

    two_hits_script = (
        "print('Invalid tool call #1', flush=True)\n"
        "print('reissue the call with complete arguments', flush=True)\n"
        "print('recovered ok', flush=True)\n"
    )
    rc2, out2 = run_cmd([sys.executable, "-u", "-c", two_hits_script], tmp_path, timeout_s=10, stall_s=5)
    assert rc2 == 0 and "recovered ok" in out2


def test_streaming_run_cmd_aborts_on_idle_stall_and_respects_disable(tmp_path: Path) -> None:
    stall_script = (
        "import time\n"
        "print('booting coder step', flush=True)\n"
        "time.sleep(20)\n"
    )
    killed: list[str | None] = []
    docker_cmd = ["docker", "run", "--rm", "--name", "cauldron-run-cafebabe", "sandbox", "opencode"]

    start = time.monotonic()
    with (
        patch("factory.runner_coder.subprocess.Popen", side_effect=_docker_script_popen(stall_script)),
        patch("factory.runner_coder.kill_sandbox_container", side_effect=killed.append),
    ):
        rc, out = run_cmd(docker_cmd, tmp_path, timeout_s=20, stall_s=0.25)
    elapsed = time.monotonic() - start

    assert rc == TIMEOUT_RC
    assert elapsed < 4.0
    assert killed == ["cauldron-run-cafebabe"]
    assert "Early abort:" in out and "idle stall" in out
    assert "booting coder step" in out and "cauldron-run-cafebabe" in out

    active_script = (
        "import time\n"
        "for i in range(4):\n"
        "    print(f'tick {i}', flush=True)\n"
        "    time.sleep(0.08)\n"
    )
    rc_ok, out_ok = run_cmd([sys.executable, "-u", "-c", active_script], tmp_path, timeout_s=10, stall_s=0.25)
    assert rc_ok == 0 and "tick 3" in out_ok

    quiet_script = "import time; time.sleep(0.3); print('finished quietly', flush=True)"
    rc_dis, out_dis = run_cmd([sys.executable, "-u", "-c", quiet_script], tmp_path, timeout_s=10, stall_s=0)
    assert rc_dis == 0 and "finished quietly" in out_dis


def test_build_preflight_hints_line_counts_related_tests_and_containment(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    (repo / "src" / "main.js").write_text("\n".join(f"const l{i} = {i};" for i in range(297)) + "\n", encoding="utf-8")
    (repo / "src" / "small.js").write_text("export const ok = true;\n", encoding="utf-8")
    (repo / "src" / "theme.css").write_text("body { color: #fff; }\n", encoding="utf-8")
    (repo / "tests" / "test_theme_css.py").write_text("def test_theme(): pass\n", encoding="utf-8")
    (repo / "tests" / "theme_markup.test.mjs").write_text("// theme\n", encoding="utf-8")
    for idx in range(10):
        (repo / "tests" / f"test_main_{idx:02d}.py").write_text("def test_m(): pass\n", encoding="utf-8")

    outside = tmp_path / "outside_huge.py"
    outside.write_text("x = 1\n" * 320, encoding="utf-8")
    (repo / "src" / "escape.py").symlink_to(outside)
    (repo / "tests" / "test_escape.py").symlink_to(outside)

    hints = build_preflight_hints(
        ["src/main.js", "src/small.js", "src/theme.css", "../outside_huge.py", "/etc/passwd", "src/escape.py"],
        repo,
    )
    assert "## Target File Preflight" in hints
    assert "- src/main.js: currently 297 lines" in hints
    assert "extract new logic into a small helper module" in hints
    assert "small.js" not in hints
    assert "outside_huge" not in hints and "passwd" not in hints and "escape.py" not in hints

    assert "## Related Existing Tests (Read Before Editing)" in hints
    test_section = hints.split("## Related Existing Tests (Read Before Editing)\n", 1)[1]
    listed = [ln for ln in test_section.splitlines() if ln.startswith("- ")]
    assert len(listed) == MAX_RELATED_TESTS
    assert len(set(listed)) == MAX_RELATED_TESTS

    theme_only = build_preflight_hints(["src/theme.css"], repo)
    assert "## Target File Preflight" not in theme_only
    assert "- tests/test_theme_css.py" in theme_only
    assert "- tests/theme_markup.test.mjs" in theme_only
    assert build_preflight_hints(["src/small.js"], repo) == ""


def test_build_coder_prompt_injects_preflight_at_dynamic_tail_preserving_prefix(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "src" / "main.js").write_text("const x = 1;\n" * 270, encoding="utf-8")
    (tmp_path / "tests" / "test_main_contract.py").write_text("def test_ok(): pass\n", encoding="utf-8")

    order = WorkOrder(id="WO-PF", title="Refactor", goal="Add feature", target_files=["src/main.js"])
    prompt = build_coder_prompt(order, feedback="Keep tests green", repo_root=tmp_path)
    assert prompt.startswith("## Sandbox Environment (Pre-Verified)\n")
    assert "## Target File Preflight" in prompt
    assert "- src/main.js: currently 270 lines" in prompt
    assert "## Related Existing Tests (Read Before Editing)" in prompt
    assert "- tests/test_main_contract.py" in prompt
    assert prompt.index("FIX THESE ISSUES:") < prompt.index("## Target File Preflight")

    clean_order = WorkOrder(id="WO-CLEAN", title="Small", goal="Add tiny", target_files=["src/tiny.js"])
    clean_prompt = build_coder_prompt(clean_order, repo_root=tmp_path)
    assert "## Target File Preflight" not in clean_prompt
    assert "## Related Existing Tests (Read Before Editing)" not in clean_prompt
