"""Offline unit tests for factory.sandbox."""

from pathlib import Path

from factory import sandbox
from factory.sandbox import build_sandbox_cmd


def test_build_sandbox_cmd_hardening_and_mount(tmp_path: Path) -> None:
    cmd = build_sandbox_cmd(["pytest", "-q"], tmp_path, with_network=False)
    assert cmd[:3] == ["docker", "run", "--rm"]
    assert "--cap-drop=ALL" in cmd
    assert "--security-opt=no-new-privileges" in cmd
    assert f"{tmp_path.resolve()}:/workspace" in cmd
    assert "--network" in cmd and cmd[cmd.index("--network") + 1] == "none"
    assert cmd[-2:] == ["pytest", "-q"]
    assert not hasattr(sandbox, "OPENCODE_BIN")
    assert all("/usr/local/bin/opencode" not in arg for arg in cmd)


def test_sandbox_dockerfile_bakes_opencode_cli() -> None:
    dockerfile = (Path(__file__).resolve().parents[1] / "sandbox" / "Dockerfile").read_text(encoding="utf-8")
    assert "npm install -g @opencode/cli@2.4.3 && opencode --version" in dockerfile
