"""User-managed Local & Cloud model provider registry with masked API-key persistence."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from factory.model_filters import is_google_provider
from factory.provider_presets import PROVIDER_PRESETS

MASK_PREFIX = "••••"
DEFAULT_LOCAL_BASE_URL = "http://127.0.0.1:4000/v1"
_SLUG_RE = re.compile(r"[^a-z0-9_-]+")


def mask_api_key(raw_key: str) -> str:
    """Return a masked display string (••••<last4>) or empty string when unset."""
    clean = str(raw_key or "").strip()
    if not clean:
        return ""
    return f"{MASK_PREFIX}{clean[-4:]}"


def _is_masked_or_blank(val: Any) -> bool:
    clean = str(val or "").strip()
    return (not clean) or clean.startswith(MASK_PREFIX)


def _default_local_base() -> str:
    raw = os.environ.get("LITELLM_BASE_URL") or os.environ.get("OPENAI_BASE_URL") or DEFAULT_LOCAL_BASE_URL
    return raw.strip().rstrip("/")


def _clean_url(val: Any) -> str:
    return str(val or "").strip().rstrip("/")


def _providers_path(board_root: Path | None) -> Path:
    return (board_root or Path("work_orders")) / "meta" / "providers.json"


def _normalize_cloud_row(raw: dict[str, Any], idx: int) -> dict[str, Any]:
    raw_id = str(raw.get("id") or raw.get("name") or raw.get("label") or f"cloud-{idx + 1}").strip().lower()
    pid = _SLUG_RE.sub("-", raw_id).strip("-") or f"cloud-{idx + 1}"
    name = str(raw.get("name") or raw.get("label") or pid).strip() or pid
    return {
        "id": pid,
        "name": name,
        "label": name,
        "base_url": _clean_url(raw.get("base_url")),
        "api_key": str(raw.get("api_key") or "").strip(),
        "default_model": str(raw.get("default_model") or "").strip(),
        "enabled": bool(raw.get("enabled", True)),
        "free_tier_only": bool(raw.get("free_tier_only", is_google_provider(raw))),
    }


def load_providers(board_root: Path | None = None) -> dict[str, Any]:
    """Load raw Local and Cloud provider configs (with raw keys for backend calls only)."""
    default_cfg = {"local": {"base_url": _default_local_base(), "api_key": ""}, "cloud": []}
    path = _providers_path(board_root)
    if not path.is_file():
        return default_cfg
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default_cfg
    if not isinstance(data, dict):
        return default_cfg
    raw_local = data.get("local") if isinstance(data.get("local"), dict) else {}
    local = {
        "base_url": _clean_url(raw_local.get("base_url")) or _default_local_base(),
        "api_key": str(raw_local.get("api_key") or "").strip(),
    }
    raw_cloud = data.get("cloud") if isinstance(data.get("cloud"), list) else []
    cloud = [_normalize_cloud_row(row, i) for i, row in enumerate(raw_cloud) if isinstance(row, dict)]
    return {"local": local, "cloud": cloud}


def _resolve_key_update(incoming: dict[str, Any], existing_key: str) -> str:
    if incoming.get("clear_key") is True:
        return ""
    raw_val = incoming.get("api_key")
    if _is_masked_or_blank(raw_val):
        return existing_key
    return str(raw_val).strip()


def _merge_cloud_rows(raw_rows: list[Any], existing_cloud: list[dict[str, Any]]) -> list[dict[str, Any]]:
    existing_by_id = {row["id"]: row for row in existing_cloud}
    seen_ids: set[str] = set()
    merged: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_rows):
        if not isinstance(item, dict):
            continue
        norm = _normalize_cloud_row(item, idx)
        pid = norm["id"]
        if pid in seen_ids:
            pid = f"{pid}-{idx + 1}"
            norm["id"] = pid
        seen_ids.add(pid)
        prev_key = existing_by_id.get(pid, {}).get("api_key", "")
        norm["api_key"] = _resolve_key_update(item, prev_key)
        merged.append(norm)
    return merged


def get_providers_public(board_root: Path | None = None) -> dict[str, Any]:
    """Return provider configuration with all API keys masked (safe for HTTP GET)."""
    cfg = load_providers(board_root)
    local = cfg["local"]
    return {
        "local": {
            "base_url": local["base_url"],
            "api_key": mask_api_key(local["api_key"]),
            "has_key": bool(local["api_key"]),
        },
        "cloud": [
            {
                "id": row["id"],
                "name": row["name"],
                "label": row["label"],
                "base_url": row["base_url"],
                "api_key": mask_api_key(row["api_key"]),
                "has_key": bool(row["api_key"]),
                "default_model": row.get("default_model", ""),
                "enabled": bool(row["enabled"]),
                "free_tier_only": bool(row.get("free_tier_only")),
            }
            for row in cfg["cloud"]
        ],
        "presets": [dict(p) for p in PROVIDER_PRESETS],
    }


def save_providers(board_root: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """Persist provider config to work_orders/meta/providers.json, preserving masked/blank keys."""
    if not isinstance(payload, dict):
        raise TypeError("Provider payload must be a JSON object")
    current = load_providers(board_root)
    raw_local = payload.get("local") if isinstance(payload.get("local"), dict) else {}
    local = {
        "base_url": _clean_url(raw_local.get("base_url")) or current["local"]["base_url"],
        "api_key": _resolve_key_update(raw_local, current["local"]["api_key"]),
    }
    raw_cloud = payload.get("cloud")
    cloud = _merge_cloud_rows(raw_cloud, current["cloud"]) if isinstance(raw_cloud, list) else current["cloud"]
    out_path = _providers_path(board_root)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({"local": local, "cloud": cloud}, indent=2) + "\n", encoding="utf-8")
    os.chmod(out_path, 0o600)
    return get_providers_public(board_root)
