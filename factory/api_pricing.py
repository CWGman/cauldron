"""Configurable API credit pricing lookup and parity/savings math for Archives."""

from __future__ import annotations

import json
import os
from statistics import median
from typing import Any

from factory.archives_models import canonicalize_model_id
from factory.cost_estimator import CLOUD_PRICE_TABLE

# Configurable per-model API credit rates (input_$/1M, output_$/1M), most-specific prefix first.
API_CREDIT_PRICE_TABLE: list[tuple[str, tuple[float, float]]] = [
    ("gemini-3.8-flash", (0.30, 2.50)),
    ("gemini-3.6-flash", (0.15, 0.60)),
    *CLOUD_PRICE_TABLE,
]

DEFAULT_MEDIAN_API_RATES: tuple[float, float] = (
    round(median(r[0] for _, r in API_CREDIT_PRICE_TABLE), 4),
    round(median(r[1] for _, r in API_CREDIT_PRICE_TABLE), 4),
)


def _parse_float(raw: Any, fallback: float) -> float:
    try:
        val = float(raw)
        return val if val >= 0 else fallback
    except (TypeError, ValueError):
        return fallback


def _load_env_pricing_overrides() -> dict[str, tuple[float, float]]:
    raw = os.environ.get("CAULDRON_API_PRICING_JSON", "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    out: dict[str, tuple[float, float]] = {}
    for key, val in parsed.items():
        if isinstance(val, (list, tuple)) and len(val) == 2:
            out[canonicalize_model_id(str(key))] = (
                _parse_float(val[0], 0.0),
                _parse_float(val[1], 0.0),
            )
    return out


def get_median_api_rates() -> tuple[float, float]:
    """Return configurable median API credit (input_$/1M, output_$/1M) fallback rates."""
    in_rate = _parse_float(os.environ.get("CAULDRON_API_MEDIAN_INPUT_PER_1M"), DEFAULT_MEDIAN_API_RATES[0])
    out_rate = _parse_float(os.environ.get("CAULDRON_API_MEDIAN_OUTPUT_PER_1M"), DEFAULT_MEDIAN_API_RATES[1])
    return round(in_rate, 4), round(out_rate, 4)


def lookup_api_credit_rates(
    model: str | None,
    pricing_overrides: dict[str, tuple[float, float]] | None = None,
) -> tuple[float, float, str]:
    """Return (input_$/1M, output_$/1M, source) with model match or median API fallback."""
    canon = canonicalize_model_id(model)
    merged_overrides = {**_load_env_pricing_overrides(), **(pricing_overrides or {})}
    if canon and canon in merged_overrides:
        in_r, out_r = merged_overrides[canon]
        return float(in_r), float(out_r), "override"
    for prefix, rates in API_CREDIT_PRICE_TABLE:
        if canon and canon.startswith(prefix):
            return rates[0], rates[1], "model"
    med_in, med_out = get_median_api_rates()
    return med_in, med_out, "median"


def compute_api_parity(
    model: str | None,
    *,
    total_tokens: int,
    actual_cost_usd: float,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    input_share: float = 0.75,
    pricing_overrides: dict[str, tuple[float, float]] | None = None,
) -> dict[str, Any]:
    """Compute implied API credit cost and savings ratio for a model row's token count."""
    tok = max(0, int(total_tokens or 0))
    p_tok, c_tok = max(0, int(prompt_tokens or 0)), max(0, int(completion_tokens or 0))
    if p_tok == 0 and c_tok == 0 and tok > 0:
        p_tok = round(tok * max(0.0, min(1.0, input_share)))
        c_tok = max(0, tok - p_tok)
    in_rate, out_rate, source = lookup_api_credit_rates(model, pricing_overrides)
    implied_usd = round((p_tok * in_rate + c_tok * out_rate) / 1_000_000.0, 6) if (p_tok + c_tok) > 0 else 0.0
    actual = max(0.0, float(actual_cost_usd or 0.0))
    savings_ratio = round(implied_usd / actual, 2) if (implied_usd > 0 and actual > 0) else None
    return {
        "implied_api_cost_usd": implied_usd,
        "api_savings_ratio": savings_ratio,
        "api_pricing_source": source,
        "api_input_per_1m": in_rate,
        "api_output_per_1m": out_rate,
    }
