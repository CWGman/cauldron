"""Live OpenAI-compatible /v1/models and LiteLLM /model/info discovery helpers."""

from __future__ import annotations

import json
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from factory.model_filters import (
    filter_provider_models,
    is_chat_model,
    strip_models_prefix,
)
from factory.provider_routing import save_discovered_models
from factory.providers import load_providers

_CLOUD_UPSTREAM_PREFIXES = (
    "anthropic/",
    "gemini/",
    "groq/",
    "openrouter/",
    "vertex_ai/",
    "bedrock/",
    "xai/",
    "mistral/",
    "cohere/",
    "deepseek/",
)


def dedupe_ids(items: list[str]) -> list[str]:
    """Return unique non-empty model IDs preserving original order."""
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        clean = str(item or "").strip()
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


def _http_get_json(
    url: str, api_key: str = "", *, timeout_s: float = 1.5, urlopen_fn: Callable[..., Any] | None = None
) -> Any:
    headers: dict[str, str] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    opener = urlopen_fn or urllib.request.urlopen
    try:
        with opener(req, timeout=timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (OSError, ValueError):
        return None


def fetch_endpoint_models(
    base_url: str, api_key: str = "", *, timeout_s: float = 1.5, urlopen_fn: Callable[..., Any] | None = None
) -> list[str]:
    """Query GET {base_url}/models and return deduplicated model IDs."""
    clean_base = str(base_url or "").strip().rstrip("/")
    if not clean_base:
        return []
    payload = _http_get_json(f"{clean_base}/models", api_key=api_key, timeout_s=timeout_s, urlopen_fn=urlopen_fn)
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return []
    raw_ids = dedupe_ids([str(row["id"]) for row in rows if isinstance(row, dict) and row.get("id")])
    return [mid for mid in raw_ids if is_chat_model(mid)]


def _litellm_info_url(base_url: str) -> str:
    root = str(base_url or "").strip().rstrip("/")
    if root.endswith("/v1"):
        root = root[:-3].rstrip("/")
    return f"{root}/model/info" if root else ""


def fetch_litellm_model_info(base_url: str, api_key: str = "", *, timeout_s: float = 1.0) -> dict[str, str]:
    """Best-effort LiteLLM GET /model/info alias -> litellm_params.model resolver."""
    url = _litellm_info_url(base_url)
    if not url:
        return {}
    payload = _http_get_json(url, api_key=api_key, timeout_s=timeout_s)
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return {}
    mapping: dict[str, str] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        alias = str(row.get("model_name") or "").strip()
        params = row.get("litellm_params")
        upstream = str(params.get("model") or "").strip() if isinstance(params, dict) else ""
        if alias and upstream and alias not in mapping:
            mapping[alias] = upstream
    return mapping


def _infer_scope(model_id: str, upstream: str, default_scope: str) -> str:
    if default_scope == "cloud":
        return "cloud"
    low_id = model_id.lower()
    low_up = upstream.lower()
    if low_id.startswith("cloud-") or low_up.startswith(_CLOUD_UPSTREAM_PREFIXES):
        return "cloud"
    return "local"


def build_model_entry(
    model_id: str,
    *,
    scope: str = "local",
    provider: str = "Local",
    provider_id: str = "local",
    upstream: str = "",
) -> dict[str, str]:
    """Build one UI-ready model entry keeping alias as ID and real upstream as display label."""
    final_scope = _infer_scope(model_id, upstream, scope)
    tag = "[Cloud]" if final_scope == "cloud" else "[Local]"
    clean_up = upstream.strip()
    display_id = strip_models_prefix(model_id)
    if clean_up and clean_up != model_id:
        label = f"{tag} {clean_up} ({display_id})"
    else:
        label = f"{tag} {display_id}"
    return {
        "id": model_id,
        "label": label,
        "upstream": clean_up,
        "scope": final_scope,
        "provider": provider,
        "provider_id": provider_id,
    }


def discover_cloud_entries(board_root: Path | None, *, timeout_s: float = 1.5) -> list[dict[str, str]]:
    """Query all enabled Cloud providers from providers.json and return tagged model entries."""
    cfg = load_providers(board_root)
    entries: list[dict[str, str]] = []
    cloud_map: dict[str, str] = {}
    for row in cfg["cloud"]:
        if not row.get("enabled") or not row.get("base_url"):
            continue
        live_ids = fetch_endpoint_models(row["base_url"], row.get("api_key", ""), timeout_s=timeout_s)
        seed = [row["default_model"]] if row.get("default_model") else []
        for mid in filter_provider_models(dedupe_ids([*seed, *live_ids]), row):
            cloud_map.setdefault(mid, row["id"])
            entries.append(
                build_model_entry(mid, scope="cloud", provider=row["name"], provider_id=row["id"])
            )
    if board_root is not None:
        save_discovered_models(board_root, cloud_map=cloud_map)
    return entries


def merge_model_entries(
    local_ids: list[str],
    cloud_entries: list[dict[str, str]],
    alias_map: dict[str, str],
    extra_ids: list[str],
) -> list[dict[str, str]]:
    """Combine local models, cloud models, and active role fallbacks into deduplicated entries."""
    seen: set[str] = set()
    entries: list[dict[str, str]] = []

    def _add(entry: dict[str, str]) -> None:
        mid = entry["id"]
        if mid and mid not in seen:
            seen.add(mid)
            entries.append(entry)

    for mid in local_ids:
        _add(build_model_entry(mid, scope="local", provider="Local", upstream=alias_map.get(mid, "")))
    for entry in cloud_entries:
        _add(entry)
    for mid in extra_ids:
        _add(build_model_entry(mid, scope="local", provider="Local", upstream=alias_map.get(mid, "")))
    return entries
