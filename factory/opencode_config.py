"""Self-contained ephemeral opencode.generated.json builder and atomic 0600 writer."""

from __future__ import annotations

import json
import os
import tempfile
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from factory.coder_reasoning import (
    build_coder_model_options,
    resolve_coder_reasoning_budget,
    resolve_coder_reasoning_effort,
    safe_output_limit,
)
from factory.model_discovery import dedupe_ids, fetch_endpoint_models
from factory.provider_routing import (
    find_cloud_provider_for_model,
    load_discovered_models,
    resolve_opencode_model_arg,
    save_discovered_models,
)
from factory.providers import load_providers

OPENCODE_GENERATED_FILENAME = "opencode.generated.json"
DEFAULT_LOCAL_MODEL = "local-qwen36-moe-abliterated"
DEFAULT_CONTEXT_LIMIT = 65536
DEFAULT_CLOUD_CONTEXT_LIMIT = 128000
DEFAULT_OUTPUT_LIMIT = 16384
DEFAULT_PROPS_TIMEOUT_S = 0.8


def opencode_config_path(board_root: Path | None = None) -> Path:
    """Return work_orders/meta/opencode.generated.json (never touches ~/.config/opencode)."""
    return (board_root or Path("work_orders")) / "meta" / OPENCODE_GENERATED_FILENAME


def _props_url(base_url: str) -> str:
    root = str(base_url or "").strip().rstrip("/")
    for suffix in ("/v1", "/health"):
        if root.endswith(suffix):
            root = root[: -len(suffix)].rstrip("/")
    return f"{root}/props" if root else ""


def _extract_n_ctx(payload: Any) -> int | None:
    settings = payload.get("default_generation_settings") if isinstance(payload, dict) else None
    raw = settings.get("n_ctx") if isinstance(settings, dict) else None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    return int(raw) if int(raw) >= 1024 else None


def _fetch_props_ctx(url: str, api_key: str, timeout_s: float, urlopen_fn: Callable[..., Any] | None) -> int | None:
    if not url:
        return None
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {api_key}"} if api_key else {}, method="GET")
    try:
        with (urlopen_fn or urllib.request.urlopen)(req, timeout=timeout_s) as resp:
            return _extract_n_ctx(json.loads(resp.read().decode("utf-8")))
    except (OSError, ValueError):
        return None


def probe_local_context_limit(
    base_url: str, api_key: str = "", *, timeout_s: float = DEFAULT_PROPS_TIMEOUT_S, urlopen_fn: Callable[..., Any] | None = None,
) -> int:
    """Query llama.cpp-compatible /props default_generation_settings.n_ctx; default 65536."""
    primary = _props_url(base_url)
    if (ctx := _fetch_props_ctx(primary, api_key, timeout_s, urlopen_fn)) is not None:
        return ctx
    secondary = _props_url((os.environ.get("INFERENCE_HEALTH_URL") or os.environ.get("BODY_BOX_HEALTH_URL") or "").strip())
    if secondary and secondary != primary and (ctx := _fetch_props_ctx(secondary, "", timeout_s, urlopen_fn)):
        return ctx
    return DEFAULT_CONTEXT_LIMIT


def _output_limit(context_limit: int, reasoning_budget: int = 0) -> int:
    return safe_output_limit(context_limit, reasoning_budget)


def _model_entry(mid: str, context_limit: int, output_limit: int, options: dict[str, Any]) -> dict[str, Any]:
    entry: dict[str, Any] = {"name": mid, "limit": {"context": context_limit, "output": output_limit}}
    if options:
        entry["options"] = dict(options)
    return entry


def _collect_local_models(
    local_base: str, local_key: str, *, discovered_models: list[dict[str, str]] | None,
    cached_local: list[str], active_model: str, board_root: Path | None,
    probe_live: bool, timeout_s: float, urlopen_fn: Callable[..., Any] | None,
) -> list[str]:
    if discovered_models is not None:
        ids = [str(e.get("id") or "") for e in discovered_models if e.get("scope") != "cloud"]
    elif cached_local:
        ids = list(cached_local)
    elif probe_live:
        env_key = (os.environ.get("LITELLM_MASTER_KEY") or os.environ.get("OPENAI_API_KEY") or "").strip()
        ids = fetch_endpoint_models(local_base, local_key or env_key, timeout_s=timeout_s, urlopen_fn=urlopen_fn)
    else:
        ids = []
    clean_active = str(active_model or "").strip()
    if clean_active and find_cloud_provider_for_model(clean_active, board_root) is None:
        ids.append(clean_active.removeprefix("litellm/"))
    return dedupe_ids(ids) or [DEFAULT_LOCAL_MODEL]


def _build_cloud_provider(
    row: dict[str, Any], discovered_models: list[dict[str, str]] | None, cached_cloud: dict[str, str],
    *, output_limit: int, model_options: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    pid = row["id"]
    pname = row.get("name") or row.get("label") or pid
    ids: list[str] = [row["default_model"]] if row.get("default_model") else []
    if discovered_models is not None:
        ids.extend(
            str(e.get("id") or "") for e in discovered_models
            if e.get("provider_id") == pid or (e.get("scope") == "cloud" and e.get("provider") == pname)
        )
    ids.extend(mid for mid, owner in cached_cloud.items() if owner == pid)
    settings: dict[str, Any] = {"baseURL": row["base_url"], **({"apiKey": row["api_key"]} if row.get("api_key") else {})}
    key = pid if pid != "litellm" else "cloud-litellm"
    models_map = {mid: _model_entry(mid, DEFAULT_CLOUD_CONTEXT_LIMIT, output_limit, model_options) for mid in dedupe_ids(ids)}
    return key, {"name": pname, "package": "@opencode/ai/providers/openai-compatible", "settings": settings, "models": models_map}


def build_opencode_config(
    board_root: Path | None = None, *, discovered_models: list[dict[str, str]] | None = None,
    active_model: str = "", probe_live: bool = True,
    timeout_s: float = DEFAULT_PROPS_TIMEOUT_S, urlopen_fn: Callable[..., Any] | None = None,
    reasoning_effort: str | None = None, reasoning_budget: int | None = None,
) -> dict[str, Any]:
    """Build a self-contained OpenCode config purely from providers.json and discovered models."""
    cfg, cached = load_providers(board_root), load_discovered_models(board_root)
    local_base, local_key = cfg["local"]["base_url"], cfg["local"]["api_key"]
    local_ids = _collect_local_models(
        local_base, local_key, discovered_models=discovered_models, cached_local=cached["local"],
        active_model=active_model, board_root=board_root, probe_live=probe_live,
        timeout_s=timeout_s, urlopen_fn=urlopen_fn,
    )
    eff, bud = resolve_coder_reasoning_effort(reasoning_effort), resolve_coder_reasoning_budget(reasoning_budget)
    model_opts = build_coder_model_options(eff, bud)
    local_ctx = probe_local_context_limit(local_base, local_key, timeout_s=timeout_s, urlopen_fn=urlopen_fn) if probe_live else DEFAULT_CONTEXT_LIMIT
    local_out, cloud_out = _output_limit(local_ctx, bud), _output_limit(DEFAULT_CLOUD_CONTEXT_LIMIT, bud)
    local_settings: dict[str, Any] = {"baseURL": local_base, **({"apiKey": local_key} if local_key else {})}
    providers_map: dict[str, Any] = {
        "litellm": {
            "name": "Local LiteLLM", "package": "@opencode/ai/providers/openai-compatible",
            "env": ["LITELLM_MASTER_KEY", "OPENAI_API_KEY"], "settings": local_settings,
            "models": {mid: _model_entry(mid, local_ctx, local_out, model_opts) for mid in local_ids},
        }
    }
    for row in cfg["cloud"]:
        if row.get("enabled") and row.get("base_url"):
            key, entry = _build_cloud_provider(row, discovered_models, cached["cloud"], output_limit=cloud_out, model_options=model_opts)
            providers_map[key] = entry
    return {
        "autoupdate": False, "share": "disabled", "enabled_providers": list(providers_map.keys()),
        "model": resolve_opencode_model_arg(active_model or local_ids[0], board_root),
        "compaction": {"auto": True, "prune": True}, "providers": providers_map,
    }


def write_opencode_config(
    board_root: Path | None = None, *, discovered_models: list[dict[str, str]] | None = None,
    active_model: str = "", probe_live: bool = True,
    timeout_s: float = DEFAULT_PROPS_TIMEOUT_S, urlopen_fn: Callable[..., Any] | None = None,
    reasoning_effort: str | None = None, reasoning_budget: int | None = None,
) -> Path:
    """Atomically write opencode.generated.json with mode 0600 and return its path."""
    if board_root is not None and discovered_models is not None:
        local_ids = dedupe_ids([str(e.get("id") or "") for e in discovered_models if e.get("scope") != "cloud"])
        save_discovered_models(board_root, local_models=local_ids)
    config = build_opencode_config(
        board_root, discovered_models=discovered_models, active_model=active_model,
        probe_live=probe_live, timeout_s=timeout_s, urlopen_fn=urlopen_fn,
        reasoning_effort=reasoning_effort, reasoning_budget=reasoning_budget,
    )
    out_path = opencode_config_path(board_root)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".opencode.gen.", suffix=".tmp", dir=str(out_path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(config, indent=2) + "\n")
        os.replace(tmp_name, out_path)
        os.chmod(out_path, 0o600)
    except Exception:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return out_path
