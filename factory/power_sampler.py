"""Lightweight live DCGM GPU wattage sampler and model-aware fallback table."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any, Self

from factory.model_runtime import is_local_model
from factory.ui_metrics import fetch_gpu_summary

FALLBACK_WATTS_HIGH = 330.0
FALLBACK_WATTS_LOCAL = 280.0
DEFAULT_SAMPLE_INTERVAL_S = 2.0
_HIGH_WATT_MARKERS = ("q6", "polystrata")


def fallback_watts_for_model(model: str | None) -> float:
    """Return model-aware fallback wattage: 330W for q6/polystrata, 280W for other local, 0W for cloud."""
    clean = str(model or "").strip().lower()
    if not clean or not is_local_model(clean):
        return 0.0
    if any(marker in clean for marker in _HIGH_WATT_MARKERS):
        return FALLBACK_WATTS_HIGH
    return FALLBACK_WATTS_LOCAL


def resolve_watts_for_model(
    model: str | None,
    measured_watts: float | None = None,
    *,
    watts_measured: bool | None = None,
) -> tuple[float, bool]:
    """Resolve (avg_watts, watts_measured) using measured DCGM watts when present, else model fallback."""
    if measured_watts is not None and not isinstance(measured_watts, bool):
        val = round(max(0.0, float(measured_watts)), 1)
        if watts_measured is False:
            return val, False
        if val > 0 or is_local_model(model):
            return val, True
        return 0.0, False
    return fallback_watts_for_model(model), False


def _scrape_active_watts(fetch_fn: Callable[[], dict[str, Any]]) -> float | None:
    try:
        summary = fetch_fn()
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(summary, dict) or not summary.get("enabled"):
        return None
    if int(summary.get("gpus") or 0) <= 0:
        return None
    raw = summary.get("watts")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or float(raw) <= 0:
        return None
    return float(raw)


class PowerSampler:
    """Context manager sampling active DCGM GPU watts around a local LLM turn; no-ops if unavailable."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        interval_s: float = DEFAULT_SAMPLE_INTERVAL_S,
        fetch_fn: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self._enabled = bool(enabled)
        self._interval_s = max(0.05, float(interval_s))
        self._fetch_fn = fetch_fn or fetch_gpu_summary
        self._samples: list[float] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._t0: float = 0.0
        self.duration_s: float = 0.0
        self.avg_watts: float | None = None
        self.watts_measured: bool = False

    def _poll_loop(self) -> None:
        while not self._stop.wait(self._interval_s):
            watts = _scrape_active_watts(self._fetch_fn)
            if watts is not None:
                self._samples.append(watts)

    def __enter__(self) -> Self:
        self._t0 = time.monotonic()
        if not self._enabled:
            return self
        first = _scrape_active_watts(self._fetch_fn)
        if first is None:
            return self
        self._samples.append(first)
        self._thread = threading.Thread(target=self._poll_loop, name="cauldron-power-sampler", daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.duration_s = round(max(0.0, time.monotonic() - self._t0), 2)
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        if self._samples:
            self.avg_watts = round(sum(self._samples) / len(self._samples), 1)
            self.watts_measured = True

    def record_into(self, metrics: dict[str, Any], *, is_local: bool = True) -> dict[str, Any]:
        """Attach duration_s and measured avg_watts/watts_measured (when local) to a metrics dict."""
        metrics.setdefault("duration_s", self.duration_s)
        if is_local and self.watts_measured and self.avg_watts is not None:
            metrics["avg_watts"] = self.avg_watts
            metrics["watts_measured"] = True
        return metrics
