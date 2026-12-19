"""Wake-on-LAN helper, dynamic node naming, and inference /health warm-up gate."""

import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable

DEFAULT_BROADCAST = "255.255.255.255"
DEFAULT_HEALTH_URL = "http://127.0.0.1:8080/health"
DEFAULT_WOL_PORT = 9
_MAC_RE = re.compile(r"^[0-9a-fA-F]{12}$")
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}


def parse_mac(mac: str) -> bytes:
    """Validate a MAC address string and return its 6 raw bytes."""
    hex_only = re.sub(r"[:-]", "", mac.strip())
    if not _MAC_RE.match(hex_only):
        raise ValueError(f"Invalid MAC address: {mac!r}")
    return bytes.fromhex(hex_only)


def build_magic_packet(mac: str) -> bytes:
    """Build the standard 102-byte Wake-on-LAN magic packet."""
    return b"\xff" * 6 + parse_mac(mac) * 16


def send_magic_packet(
    mac: str,
    *,
    broadcast: str = DEFAULT_BROADCAST,
    port: int = DEFAULT_WOL_PORT,
) -> bytes:
    """Broadcast a Wake-on-LAN UDP magic packet to wake the remote inference node."""
    packet = build_magic_packet(mac)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.sendto(packet, (broadcast, port))
    return packet


def resolve_wol_mac(mac: str | None = None) -> str:
    """Return configured Wake-on-LAN MAC from explicit arg, WOL_MAC, or BODY_BOX_MAC."""
    return (mac or os.environ.get("WOL_MAC") or os.environ.get("BODY_BOX_MAC") or "").strip()


def is_wol_configured() -> bool:
    """Return True when remote GPU worker WoL or inference health URL is configured."""
    return bool(
        resolve_wol_mac()
        or os.environ.get("INFERENCE_HEALTH_URL", "").strip()
        or os.environ.get("BODY_BOX_HEALTH_URL", "").strip()
    )


def resolve_health_url(health_url: str | None = None) -> str:
    """Resolve inference health URL (INFERENCE_HEALTH_URL -> BODY_BOX_HEALTH_URL alias)."""
    if health_url:
        return health_url.strip()
    env_url = (
        os.environ.get("INFERENCE_HEALTH_URL", "").strip()
        or os.environ.get("BODY_BOX_HEALTH_URL", "").strip()
    )
    if env_url:
        return env_url
    return DEFAULT_HEALTH_URL if resolve_wol_mac() else ""


def resolve_node_name(health_url: str | None = None) -> str:
    """Resolve dynamic node display name: CAULDRON_NODE_NAME -> hostname(localhost) -> URL host."""
    if override := os.environ.get("CAULDRON_NODE_NAME", "").strip():
        return override
    url = resolve_health_url(health_url)
    host = (urllib.parse.urlparse(url).hostname or "").strip() if url else ""
    if not host or host.lower() in _LOCAL_HOSTS:
        return socket.gethostname().strip() or "local-node"
    return host


def is_llama_healthy(
    health_url: str | None = None,
    *,
    timeout_s: float = 2.0,
) -> bool:
    """Return True when llama-eval-srv responds HTTP 200; False immediately if unconfigured."""
    url = resolve_health_url(health_url)
    if not url:
        return False
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return resp.status == 200
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def ensure_body_box_ready(
    *,
    mac: str | None = None,
    health_url: str | None = None,
    broadcast: str = DEFAULT_BROADCAST,
    timeout_s: float = 90.0,
    poll_interval_s: float = 3.0,
    on_poll: Callable[[int], None] | None = None,
) -> bool:
    """Ensure the inference node is awake and /health is ready; wake over LAN if needed."""
    url = resolve_health_url(health_url) or DEFAULT_HEALTH_URL
    if is_llama_healthy(url):
        return True

    target_mac = resolve_wol_mac(mac)
    if not target_mac:
        raise RuntimeError("WOL_MAC / BODY_BOX_MAC is not set and inference node is not reachable")

    send_magic_packet(target_mac, broadcast=broadcast)
    deadline = time.monotonic() + timeout_s
    attempt = 0
    while time.monotonic() < deadline:
        attempt += 1
        if on_poll is not None:
            on_poll(attempt)
        time.sleep(poll_interval_s)
        if is_llama_healthy(url):
            return True
    return False
