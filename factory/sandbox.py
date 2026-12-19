"""Ephemeral, non-root Docker sandbox for Cauldron Coder & quality gates."""

from __future__ import annotations

import functools
import os
import shutil
import subprocess
import uuid
from pathlib import Path

SANDBOX_IMAGE = os.environ.get("CAULDRON_SANDBOX_IMAGE", "cauldron-sandbox:latest")
CONTAINER_OPENCODE_CONFIG = "/home/coder/.config/opencode/opencode.json"
DEFAULT_OPENCODE_CONFIG = Path("work_orders") / "meta" / "opencode.generated.json"
_PROBE_TOOLS = ("node", "npm", "python3", "ruff", "pytest", "git")
_PROBE_TIMEOUT_S = 5
_PROBE_SCRIPT = (
    'printf "node=%s\\nnpm=%s\\npython3=%s\\nruff=%s\\npytest=%s\\ngit=%s\\n" '
    '"$(node -v 2>/dev/null || echo missing)" '
    '"$(npm -v 2>/dev/null || echo missing)" '
    '"$(python3 --version 2>/dev/null || echo missing)" '
    '"$(ruff --version 2>/dev/null || echo missing)" '
    '"$(pytest --version 2>/dev/null | head -n1 || echo missing)" '
    '"$(git --version 2>/dev/null || echo missing)"'
)


def sandbox_available(image: str = SANDBOX_IMAGE) -> bool:
    """Return True when Docker sandbox is enabled and the image exists locally."""
    if os.environ.get("CAULDRON_SANDBOX", "1") == "0":
        return False
    if not shutil.which("docker"):
        return False
    try:
        proc = subprocess.run(
            ["docker", "image", "inspect", image],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def _fallback_tool_manifest(image: str) -> str:
    return (
        f"SANDBOX TOOL MANIFEST ({image}, offline fallback — Docker probe unavailable):\n"
        "- Expected tools: node (22.x), npm, python3, ruff, pytest, git (network=none during acceptance tests).\n"
        "- Unavailable: no Chromium / Playwright (only write acceptance_tests using installed sandbox tools)."
    )


def _normalize_tool_version(tool: str, raw: str) -> str:
    val = raw.strip()
    for prefix in (f"{tool} version ", f"{tool} ", "Python ", "git version "):
        if val.startswith(prefix):
            return val[len(prefix) :].strip() or "missing"
    return val or "missing"


def _format_tool_manifest(image: str, stdout: str) -> str:
    parsed: dict[str, str] = {}
    for line in stdout.splitlines():
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        parsed[key.strip()] = val.strip()
    installed: list[str] = []
    missing: list[str] = []
    for tool in _PROBE_TOOLS:
        ver = _normalize_tool_version(tool, parsed.get(tool, "missing"))
        if ver == "missing":
            missing.append(tool)
        else:
            installed.append(f"{tool} {ver}")
    if not installed:
        return _fallback_tool_manifest(image)
    lines = [f"SANDBOX TOOL MANIFEST ({image}):", f"- Installed: {', '.join(installed)}"]
    if missing:
        lines.append(f"- Missing: {', '.join(missing)}")
    lines.append(
        "- Unavailable: no Chromium / Playwright (network=none during acceptance tests; "
        "only write acceptance_tests using installed tools above)."
    )
    return "\n".join(lines)


@functools.lru_cache(maxsize=4)
def get_sandbox_tool_manifest(image: str = SANDBOX_IMAGE) -> str:
    """Probe the Docker sandbox image once per process for installed tool versions."""
    if not sandbox_available(image):
        return _fallback_tool_manifest(image)
    cmd = [
        "docker",
        "run",
        "--rm",
        "--network",
        "none",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        image,
        "sh",
        "-c",
        _PROBE_SCRIPT,
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return _fallback_tool_manifest(image)
    if proc.returncode != 0:
        return _fallback_tool_manifest(image)
    return _format_tool_manifest(image, proc.stdout)


def kill_sandbox_container(container_name: str | None) -> bool:
    """Immediately run `docker kill <name>` for an active sandbox container."""
    if not container_name:
        return False
    try:
        proc = subprocess.run(
            ["docker", "kill", container_name],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def build_sandbox_cmd(
    inner_cmd: list[str],
    repo_root: Path,
    *,
    image: str = SANDBOX_IMAGE,
    with_network: bool = False,
    container_name: str | None = None,
    opencode_config: Path | None = None,
) -> list[str]:
    """Build a hardened, non-root docker run command jailed to repo_root:/workspace."""
    uid = os.getuid()
    gid = os.getgid()
    name = container_name or f"cauldron-run-{uuid.uuid4().hex[:8]}"
    cmd = [
        "docker",
        "run",
        "--rm",
        "--name",
        name,
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user",
        f"{uid}:{gid}",
        "-w",
        "/workspace",
        "-v",
        f"{repo_root.resolve()}:/workspace",
        "--network",
        "host" if with_network else "none",
    ]
    cfg_path = opencode_config if opencode_config is not None else (DEFAULT_OPENCODE_CONFIG if with_network else None)
    if cfg_path is not None and cfg_path.is_file():
        cmd += [
            "-e", "HOME=/tmp",
            "-e", f"OPENCODE_CONFIG={CONTAINER_OPENCODE_CONFIG}",
            "-v", f"{cfg_path.resolve()}:{CONTAINER_OPENCODE_CONFIG}:ro",
        ]
    if with_network and os.environ.get("LITELLM_MASTER_KEY"):
        cmd += ["-e", "LITELLM_MASTER_KEY"]
    cmd.append(image)
    cmd.extend(inner_cmd)
    return cmd
