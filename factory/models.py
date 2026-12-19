"""Active model registry, LiteLLM /models discovery, and gateway YAML fallback."""

from __future__ import annotations

import json
import os
import re
import urllib.request
from pathlib import Path
from typing import Any

from factory.model_discovery import (
    dedupe_ids,
    discover_cloud_entries,
    fetch_endpoint_models,
    fetch_litellm_model_info,
    merge_model_entries,
)
from factory.model_runtime import (
    get_runtime_model_state,
    reset_runtime_model_state,
    set_active_model,
    track_model_call,
)
from factory.providers import load_providers

__all__ = [
    "DEFAULT_MODELS", "ROLE_KEYS", "fetch_litellm_model_info", "fetch_litellm_models",
    "get_models_payload", "get_runtime_model_state", "load_active_models", "parse_config_models",
    "reset_runtime_model_state", "resolve_api_base", "resolve_api_key",
    "resolve_local_model", "resolve_role_model", "save_active_models",
    "set_active_model", "track_model_call",
]

DEFAULT_LOCAL_MODEL = "local-qwen36-moe-abliterated"
DEFAULT_REVIEWER_MODEL = "cloud-reviewer"
ROLE_KEYS = ("scroll", "lead_dev", "coder", "reviewer")
DEFAULT_MODELS: dict[str, str] = {
    "scroll": DEFAULT_LOCAL_MODEL, "lead_dev": DEFAULT_LOCAL_MODEL,
    "coder": DEFAULT_LOCAL_MODEL, "reviewer": DEFAULT_REVIEWER_MODEL,
    "local_model": DEFAULT_LOCAL_MODEL, "reviewer_model": DEFAULT_REVIEWER_MODEL,
}
DEFAULT_LITELLM_BASE_URL = "http://127.0.0.1:4000/v1"
CONFIG_CANDIDATES = ("gateway/config.yaml", "gateway/litellm_config.yaml")
_MODEL_NAME_RE = re.compile(r"^\s*-?\s*model_name\s*:\s*['\"]?([^\s#'\"]+)['\"]?", re.MULTILINE)


def _dedupe(items: list[str]) -> list[str]: return dedupe_ids(items)


def _read_models_file(board_root: Path | None) -> dict[str, Any]:
    path = (board_root or Path("work_orders")) / "meta" / "models.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def resolve_api_base(default: str = DEFAULT_LITELLM_BASE_URL) -> str:
    """Resolve OpenAI-compatible base URL (LITELLM_BASE_URL or OPENAI_BASE_URL)."""
    raw = os.environ.get("LITELLM_BASE_URL") or os.environ.get("OPENAI_BASE_URL") or default
    return raw.strip().rstrip("/")


def resolve_api_key() -> str:
    """Resolve API key (LITELLM_MASTER_KEY or OPENAI_API_KEY)."""
    return (os.environ.get("LITELLM_MASTER_KEY") or os.environ.get("OPENAI_API_KEY") or "").strip()


def _clean_str(val: Any) -> str:
    return val.strip() if isinstance(val, str) and val.strip() else ""


def load_active_models(board_root: Path | None = None) -> dict[str, str]:
    """Load per-role models (lead_dev, coder, reviewer) with legacy key compat."""
    saved = _read_models_file(board_root)
    local_base = _clean_str(saved.get("local_model")) or os.environ.get("LOCAL_MODEL", "").strip() or DEFAULT_LOCAL_MODEL
    rev_base = _clean_str(saved.get("reviewer_model")) or os.environ.get("REVIEWER_MODEL", "").strip() or DEFAULT_REVIEWER_MODEL
    scroll = _clean_str(saved.get("scroll")) or local_base
    lead_dev = _clean_str(saved.get("lead_dev")) or local_base
    coder = _clean_str(saved.get("coder")) or local_base
    reviewer = _clean_str(saved.get("reviewer")) or rev_base
    return {
        "scroll": scroll, "lead_dev": lead_dev, "coder": coder, "reviewer": reviewer,
        "local_model": coder, "reviewer_model": reviewer,
    }


def resolve_role_model(
    role: str,
    board_root: Path | None = None,
    *,
    fallback: str = DEFAULT_LOCAL_MODEL,
) -> str:
    """Return persisted override for a specific role, falling back to legacy/env/default."""
    saved = _read_models_file(board_root)
    if direct := _clean_str(saved.get(role)):
        return direct
    if role == "reviewer":
        return _clean_str(saved.get("reviewer_model")) or os.environ.get("REVIEWER_MODEL", "").strip() or fallback
    return _clean_str(saved.get("local_model")) or os.environ.get("LOCAL_MODEL", "").strip() or fallback


def resolve_local_model(board_root: Path | None = None, *, fallback: str = DEFAULT_LOCAL_MODEL) -> str:
    """Return persisted coder/local_model override, else LOCAL_MODEL env, else fallback."""
    return resolve_role_model("coder", board_root, fallback=fallback)


def _require_non_empty(updates: dict[str, Any], key: str) -> str:
    val = str(updates[key] or "").strip()
    if not val:
        raise ValueError(f"{key} cannot be empty")
    return val


def save_active_models(board_root: Path, updates: dict[str, Any]) -> dict[str, str]:
    """Persist per-role (scroll, lead_dev, coder, reviewer) or legacy model overrides."""
    current = load_active_models(board_root)
    selected: str | None = None
    if "local_model" in updates:
        selected = _require_non_empty(updates, "local_model")
        current["local_model"] = current["scroll"] = current["lead_dev"] = current["coder"] = selected
    if "reviewer_model" in updates:
        selected = _require_non_empty(updates, "reviewer_model")
        current["reviewer_model"] = current["reviewer"] = selected
    for role in ROLE_KEYS:
        if role not in updates:
            continue
        selected = _require_non_empty(updates, role)
        current[role] = selected
        if role == "coder":
            current["local_model"] = selected
        elif role == "reviewer":
            current["reviewer_model"] = selected
    if not selected:
        raise ValueError("Provide scroll, lead_dev, coder, reviewer, local_model, or reviewer_model")
    meta_dir = board_root / "meta"
    meta_dir.mkdir(parents=True, exist_ok=True)
    (meta_dir / "models.json").write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")
    set_active_model(selected)
    return current


def fetch_litellm_models(timeout_s: float = 1.5) -> list[str]:
    """Query {OPENAI_BASE_URL|LITELLM_BASE_URL}/models and return available model IDs."""
    return fetch_endpoint_models(resolve_api_base(), resolve_api_key(), timeout_s=timeout_s, urlopen_fn=urllib.request.urlopen)

def _resolve_local_endpoint(board_root: Path | None) -> tuple[str, str, bool]:
    cfg = load_providers(board_root)
    env_base = resolve_api_base()
    local_base = cfg["local"]["base_url"] or env_base
    local_key = cfg["local"]["api_key"] or resolve_api_key()
    is_custom = local_base != env_base or bool(cfg["local"]["api_key"])
    return local_base, local_key, is_custom


def parse_config_models(repo_root: Path) -> list[str]:
    """Extract model_name entries from gateway/config.yaml or gateway/litellm_config.yaml."""
    for rel in CONFIG_CANDIDATES:
        cfg = repo_root / rel
        if not cfg.is_file():
            continue
        try:
            text = cfg.read_text(encoding="utf-8")
        except OSError:
            continue
        found = _dedupe(_MODEL_NAME_RE.findall(text))
        if found:
            return found
    return []


def get_models_payload(repo_root: Path, board_root: Path) -> dict[str, Any]:
    """Assemble GET /api/models with live /v1/models, LiteLLM /model/info, and YAML fallback."""
    active = load_active_models(board_root)
    local_base, local_key, is_custom = _resolve_local_endpoint(board_root)
    local_models = (
        fetch_endpoint_models(local_base, local_key) if is_custom else fetch_litellm_models()
    )
    source = "litellm" if local_models else "default"
    alias_map = fetch_litellm_model_info(local_base, local_key) if local_models else {}
    cloud_entries = discover_cloud_entries(board_root)
    if not local_models and not cloud_entries:
        local_models = parse_config_models(repo_root)
        source = "config" if local_models else "default"
    elif not local_models and cloud_entries:
        source = "providers"
    extras = [active[k] for k in ROLE_KEYS]
    entries = merge_model_entries(local_models, cloud_entries, alias_map, extras)
    models = [e["id"] for e in entries]
    return {
        "models": models, "model_entries": entries, "scroll": active["scroll"],
        "lead_dev": active["lead_dev"], "coder": active["coder"], "reviewer": active["reviewer"],
        "local_model": active["local_model"], "reviewer_model": active["reviewer_model"],
        "source": source,
    }
