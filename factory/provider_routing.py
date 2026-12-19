"""Provider-aware endpoint resolution and discovered cloud model ownership cache."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from factory.model_runtime import is_local_model
from factory.providers import DEFAULT_LOCAL_BASE_URL, load_providers

DISCOVERED_MODELS_FILE = "discovered_models.json"


def _discovered_path(board_root: Path | None) -> Path:
    return (board_root or Path("work_orders")) / "meta" / DISCOVERED_MODELS_FILE


def _providers_file_exists(board_root: Path | None) -> bool:
    return board_root is not None and (board_root / "meta" / "providers.json").is_file()


def _fallback_env_base(default_base_url: str = DEFAULT_LOCAL_BASE_URL) -> str:
    raw = os.environ.get("LITELLM_BASE_URL") or os.environ.get("OPENAI_BASE_URL") or default_base_url
    return raw.strip().rstrip("/")


def _fallback_env_key() -> str:
    return (os.environ.get("LITELLM_MASTER_KEY") or os.environ.get("OPENAI_API_KEY") or "").strip()


def load_discovered_models(board_root: Path | None) -> dict[str, Any]:
    """Load persisted local model list and cloud model_id -> provider_id ownership map."""
    empty: dict[str, Any] = {"local": [], "cloud": {}}
    if board_root is None:
        return empty
    path = _discovered_path(board_root)
    if not path.is_file():
        return empty
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return empty
    if not isinstance(data, dict):
        return empty
    local = [str(m).strip() for m in data.get("local", []) if str(m or "").strip()] if isinstance(data.get("local"), list) else []
    raw_cloud = data.get("cloud") if isinstance(data.get("cloud"), dict) else {}
    cloud = {str(k).strip(): str(v).strip() for k, v in raw_cloud.items() if str(k or "").strip() and str(v or "").strip()}
    return {"local": local, "cloud": cloud}


def save_discovered_models(
    board_root: Path | None,
    *,
    local_models: list[str] | None = None,
    cloud_map: dict[str, str] | None = None,
) -> None:
    """Persist discovered local IDs and/or cloud model_id -> provider_id ownership cache."""
    if board_root is None:
        return
    current = load_discovered_models(board_root)
    if local_models is not None:
        current["local"] = [str(m).strip() for m in local_models if str(m or "").strip()]
    if cloud_map is not None:
        current["cloud"] = {str(k).strip(): str(v).strip() for k, v in cloud_map.items() if str(k or "").strip() and str(v or "").strip()}
    path = _discovered_path(board_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")


def find_cloud_provider_for_model(model_id: str, board_root: Path | None) -> dict[str, Any] | None:
    """Return the enabled cloud provider row owning model_id (via default_model or discovery cache)."""
    clean_model = str(model_id or "").strip()
    if not clean_model or not _providers_file_exists(board_root):
        return None
    cfg = load_providers(board_root)
    enabled = [row for row in cfg["cloud"] if row.get("enabled") and row.get("base_url")]
    if not enabled:
        return None
    for row in enabled:
        if row.get("default_model") == clean_model:
            return row
    cached_pid = load_discovered_models(board_root)["cloud"].get(clean_model, "")
    if not cached_pid:
        return None
    for row in enabled:
        if row["id"] == cached_pid:
            return row
    return None


def resolve_model_endpoint(
    model_id: str,
    board_root: Path | None = None,
    *,
    default_base_url: str = DEFAULT_LOCAL_BASE_URL,
    default_api_key: str | None = None,
) -> tuple[str, str, str]:
    """Resolve (base_url, api_key, provider_id) for model_id, falling back to LiteLLM/env gateway."""
    fallback_key = _fallback_env_key() if default_api_key is None else str(default_api_key).strip()
    cloud_row = find_cloud_provider_for_model(model_id, board_root)
    if cloud_row is not None:
        return cloud_row["base_url"], cloud_row.get("api_key", ""), cloud_row["id"]
    if _providers_file_exists(board_root):
        local = load_providers(board_root)["local"]
        base_url = local.get("base_url") or _fallback_env_base(default_base_url)
        api_key = local.get("api_key") or fallback_key
        return base_url, api_key, "local"
    return _fallback_env_base(default_base_url), fallback_key, "local"


def resolve_opencode_model_arg(model_id: str, board_root: Path | None = None) -> str:
    """Resolve OpenCode --model argument (<provider>/<model>) preserving backward-compatible defaults."""
    clean = str(model_id or "").strip()
    if not clean:
        return ""
    if clean.startswith("litellm/"):
        return clean
    cloud_row = find_cloud_provider_for_model(clean, board_root)
    if cloud_row is not None:
        return f"{cloud_row['id']}/{clean}"
    return clean if "/" in clean else f"litellm/{clean}"


def resolve_local_endpoint_key(model_id: str, board_root: Path | None = None) -> str | None:
    """Return normalized local base_url if model_id routes to a local endpoint, else None."""
    clean = str(model_id or "").strip()
    if not clean:
        return None
    base_url, _key, provider_id = resolve_model_endpoint(clean, board_root)
    if provider_id != "local" or not base_url:
        return None
    if is_local_model(clean):
        return base_url.strip().rstrip("/").lower()
    if _providers_file_exists(board_root) and not clean.lower().startswith("cloud-"):
        return base_url.strip().rstrip("/").lower()
    return None


def next_distinct_local_model(
    chain: list[str], start_idx: int, failed_local_urls: set[str], board_root: Path | None = None
) -> tuple[int | None, str | None]:
    """Return (index, model) for the next fallback not sharing an already-failed local base_url."""
    for idx in range(start_idx, len(chain)):
        cand = chain[idx]
        local_url = resolve_local_endpoint_key(cand, board_root)
        if local_url is not None and local_url in failed_local_urls:
            continue
        return idx, cand
    return None, None
