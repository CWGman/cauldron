"""Estimated local electricity + cloud API pricing table and single-turn cost estimator."""

from __future__ import annotations

from typing import Any

from factory.model_filters import is_google_free_tier_model, is_google_provider
from factory.model_runtime import is_local_model

DEFAULT_KWH_RATE = 0.149
DEFAULT_LOCAL_WATTS = 280.0
_FREE_CLOUD_PREFIXES = ("groq/", "github/", "github-models/")
_FREE_PROVIDER_HOSTS = ("api.groq.com", "models.inference.ai.azure.com")

# Editable USD per 1M tokens (input_$/1M, output_$/1M), ordered most-specific prefix first.
CLOUD_PRICE_TABLE: list[tuple[str, tuple[float, float]]] = [
    ("gemini-2.5-flash-lite", (0.10, 0.40)),
    ("gemini-2.5-flash", (0.30, 2.50)),
    ("gemini-2.5-pro", (1.25, 10.00)),
    ("gemini-2.0-flash-lite", (0.075, 0.30)),
    ("gemini-2.0-flash", (0.10, 0.40)),
    ("gemini-1.5-pro", (1.25, 5.00)),
    ("gemini-1.5-flash", (0.075, 0.30)),
    ("gpt-5-mini", (0.25, 2.00)),
    ("gpt-5", (1.25, 10.00)),
    ("gpt-4.1-nano", (0.10, 0.40)),
    ("gpt-4.1-mini", (0.40, 1.60)),
    ("gpt-4.1", (2.00, 8.00)),
    ("gpt-4o-mini", (0.15, 0.60)),
    ("gpt-4o", (2.50, 10.00)),
    ("o4-mini", (1.10, 4.40)),
    ("o3-mini", (1.10, 4.40)),
    ("o3", (2.00, 8.00)),
    ("claude-opus-4", (15.00, 75.00)),
    ("claude-sonnet-4", (3.00, 15.00)),
    ("claude-3-7-sonnet", (3.00, 15.00)),
    ("claude-3.7-sonnet", (3.00, 15.00)),
    ("claude-3-5-sonnet", (3.00, 15.00)),
    ("claude-3.5-sonnet", (3.00, 15.00)),
    ("claude-3-5-haiku", (0.80, 4.00)),
    ("claude-3.5-haiku", (0.80, 4.00)),
    ("claude-3-opus", (15.00, 75.00)),
    ("claude-3-haiku", (0.25, 1.25)),
    ("deepseek-reasoner", (0.55, 2.19)),
    ("deepseek-chat", (0.27, 1.10)),
    ("grok-3-mini", (0.30, 0.50)),
    ("grok-3", (3.00, 15.00)),
]


def normalize_model_id(model: str | None) -> str:
    """Normalize provider-prefixed or suffixed model IDs for pricing lookup."""
    clean = (model or "").strip().lower()
    if "/" in clean:
        clean = clean.rsplit("/", 1)[-1]
    for sep in ("#", ":"):
        if sep in clean:
            clean = clean.split(sep, 1)[0]
    return clean.strip()


def lookup_cloud_rates(model: str | None) -> tuple[float, float] | None:
    """Return (input_$/1M, output_$/1M) for known cloud prefixes, else None."""
    if not model or is_local_model(model):
        return None
    norm = normalize_model_id(model)
    for prefix, rates in CLOUD_PRICE_TABLE:
        if norm.startswith(prefix):
            return rates
    return None


def is_free_cloud_model(model: str | None, *, provider: dict[str, Any] | None = None) -> bool:
    """Return True for explicitly free-tier cloud connections/models (OpenRouter :free, Groq, GitHub, Google free)."""
    low = (model or "").strip().lower()
    if not low or low.startswith("local-"):
        return False
    if low == "openrouter/free" or ":free" in low or low.startswith(_FREE_CLOUD_PREFIXES):
        return True
    if low.startswith("models/") and is_google_free_tier_model(low):
        return True
    if isinstance(provider, dict):
        pid = str(provider.get("id") or "").strip().lower()
        base = str(provider.get("base_url") or "").lower()
        if pid.startswith(("groq", "github")) or any(h in base for h in _FREE_PROVIDER_HOSTS):
            return True
        if is_google_provider(provider) and bool(provider.get("free_tier_only")) and is_google_free_tier_model(low):
            return True
    return False


def fmt_usd(amount: float | None) -> str:
    """Format a USD cost compactly ($0.00, $0.0069, $1.25, or N/A)."""
    if amount is None:
        return "N/A"
    val = max(0.0, float(amount))
    if val == 0.0:
        return "$0.00"
    return f"${val:.4f}" if val < 1.0 else f"${val:.2f}"


def fmt_duration_compact(duration_s: float) -> str:
    """Format GPU active duration compactly for tooltips (e.g., 45s, 27m, 1h 12m)."""
    sec = round(max(0.0, float(duration_s or 0.0)))
    if sec < 60:
        return f"{sec}s"
    mins = round(sec / 60.0)
    if mins < 60:
        return f"{mins}m"
    hours, rem = divmod(mins, 60)
    return f"{hours}h {rem}m" if rem else f"{hours}h"


def _fmt_cloud_usd(cloud_usd: float | None, free: bool) -> str:
    return f"{fmt_usd(cloud_usd)} Free" if (free and cloud_usd == 0.0) else fmt_usd(cloud_usd)


def format_cost_tooltip(
    local_usd: float, cloud_usd: float | None, *, free: bool = False, duration_s: float = 0.0, watts: float = 0.0
) -> str:
    """Render concise native-tooltip breakdown for Local Power (with GPU duration/watts) + Cloud API."""
    total = None if cloud_usd is None else (local_usd + cloud_usd)
    local_meta = f" [{fmt_duration_compact(duration_s)} @ ~{round(watts)}W]" if (duration_s > 0 and watts > 0) else ""
    return f"Est. Cost: {fmt_usd(total)} (Local Power: {fmt_usd(local_usd)}{local_meta} · Cloud API: {_fmt_cloud_usd(cloud_usd, free)})"


def format_slice_cost_tooltip(cost: dict[str, Any], step: str) -> str:
    """Render per-slice hover breakdown with exact seconds, watt assumption, and Free Cloud marker."""
    local_usd = max(0.0, float(cost.get("local_usd") or 0.0))
    cloud_usd = cost.get("cloud_usd")
    free = bool(cost.get("free"))
    dur = float(cost.get("local_duration_s") or 0.0)
    watts = float(cost.get("local_watts") or 0.0)
    local_meta = f" ({round(dur)}s @ ~{round(watts)}W; time-based incl. thinking/retries)" if (dur > 0 and watts > 0) else ""
    return f"Slice {step} · Local Power: {fmt_usd(local_usd)}{local_meta} · Cloud API: {_fmt_cloud_usd(cloud_usd, free)}"


def build_cost_payload(
    local_kwh: float, cloud_usd: float | None, kwh_rate: float, *,
    free: bool = False, local_duration_s: float = 0.0, local_watts: float = 0.0,
) -> dict[str, Any]:
    """Build structured Local Power + Cloud API cost breakdown with formatted tooltip."""
    rate = max(0.0, float(kwh_rate))
    kwh = round(max(0.0, float(local_kwh)), 6)
    local_usd = round(kwh * rate, 6)
    cloud_out = None if cloud_usd is None else round(max(0.0, float(cloud_usd)), 6)
    total_out = None if cloud_out is None else round(local_usd + cloud_out, 6)
    dur_out = round(max(0.0, float(local_duration_s or 0.0)), 1)
    watts_out = round(max(0.0, float(local_watts or 0.0)))
    is_free = bool(free and cloud_out == 0.0)
    return {
        "local_kwh": kwh, "local_usd": local_usd, "cloud_usd": cloud_out, "total_usd": total_out,
        "kwh_rate": rate, "known": cloud_out is not None, "free": is_free,
        "local_duration_s": dur_out, "local_watts": watts_out,
        "tooltip": format_cost_tooltip(local_usd, cloud_out, free=is_free, duration_s=dur_out, watts=watts_out),
    }


def estimate_turn_cost(
    model: str | None, *, prompt_tokens: int = 0, completion_tokens: int = 0, total_tokens: int = 0,
    duration_s: float = 0.0, watts: float | None = None, kwh_rate: float = DEFAULT_KWH_RATE,
    provider: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Estimate Local Power + Cloud API cost for a single LLM/worker turn."""
    if is_free_cloud_model(model, provider=provider):
        return build_cost_payload(0.0, 0.0, kwh_rate, free=True)
    if is_local_model(model):
        eff_watts = DEFAULT_LOCAL_WATTS if watts is None else max(0.0, float(watts))
        eff_dur = max(0.0, float(duration_s))
        kwh = (eff_watts / 1000.0) * (eff_dur / 3600.0)
        return build_cost_payload(kwh, 0.0, kwh_rate, local_duration_s=eff_dur, local_watts=eff_watts)
    rates = lookup_cloud_rates(model)
    if rates is None:
        if is_google_free_tier_model(str(model or "")):
            return build_cost_payload(0.0, 0.0, kwh_rate, free=True)
        return build_cost_payload(0.0, None, kwh_rate)
    p_tok, c_tok = max(0, int(prompt_tokens or 0)), max(0, int(completion_tokens or 0))
    if p_tok == 0 and c_tok == 0 and total_tokens > 0:
        p_tok = round(total_tokens * 0.75)
        c_tok = max(0, int(total_tokens) - p_tok)
    cloud_usd = (p_tok * rates[0] + c_tok * rates[1]) / 1_000_000.0
    return build_cost_payload(0.0, cloud_usd, kwh_rate)


def sum_costs(items: list[dict[str, Any]], kwh_rate: float = DEFAULT_KWH_RATE) -> dict[str, Any]:
    """Aggregate a list of turn cost payloads into a combined Local Power + Cloud API summary."""
    kwh = sum(float(c.get("local_kwh") or 0.0) for c in items)
    unknown = any(c.get("cloud_usd") is None for c in items)
    cloud = None if unknown else sum(float(c.get("cloud_usd") or 0.0) for c in items)
    free = (not unknown) and (cloud == 0.0) and any(bool(c.get("free")) for c in items)
    local_dur = sum(float(c.get("local_duration_s") or 0.0) for c in items)
    weighted_w = sum(float(c.get("local_duration_s") or 0.0) * float(c.get("local_watts") or 0.0) for c in items)
    eff_watts = (weighted_w / local_dur) if local_dur > 0 else next((float(c["local_watts"]) for c in items if c.get("local_watts")), 0.0)
    return build_cost_payload(kwh, cloud, kwh_rate, free=free, local_duration_s=local_dur, local_watts=eff_watts)
