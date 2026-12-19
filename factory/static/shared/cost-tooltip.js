/** Shared native hover tooltip formatter honoring Archives' editable $/kWh rate. */

const KWH_STORAGE_KEY = "cauldron_kwh_rate";
const DEFAULT_KWH_RATE = 0.149;

function getSavedKwhRate() {
  try {
    const raw = localStorage.getItem(KWH_STORAGE_KEY);
    const num = raw !== null ? Number(raw) : NaN;
    return Number.isFinite(num) && num >= 0 ? num : DEFAULT_KWH_RATE;
  } catch {
    return DEFAULT_KWH_RATE;
  }
}

function fmtUsd(val) {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return "N/A";
  const num = Math.max(0, Number(val));
  if (num === 0) return "$0.00";
  return num < 1 ? `$${num.toFixed(4)}` : `$${num.toFixed(2)}`;
}

function fmtDurationCompact(seconds) {
  const sec = Math.round(Math.max(0, Number(seconds) || 0));
  if (sec < 60) return `${sec}s`;
  const mins = Math.round(sec / 60);
  if (mins < 60) return `${mins}m`;
  const hrs = Math.floor(mins / 60);
  const rem = mins % 60;
  return rem ? `${hrs}h ${rem}m` : `${hrs}h`;
}

function resolveCostParts(cost) {
  const rate = getSavedKwhRate();
  const hasKwh = Number.isFinite(Number(cost.local_kwh));
  const localUsd = hasKwh ? Math.max(0, Number(cost.local_kwh) * rate) : Math.max(0, Number(cost.local_usd || 0));
  const hasCloud = cost.cloud_usd !== null && cost.cloud_usd !== undefined && Number.isFinite(Number(cost.cloud_usd));
  const cloudUsd = hasCloud ? Math.max(0, Number(cost.cloud_usd)) : null;
  const totalUsd = cloudUsd === null ? null : localUsd + cloudUsd;
  const free = Boolean(cost.free) && cloudUsd === 0;
  const dur = Math.max(0, Number(cost.local_duration_s) || 0);
  const watts = Math.max(0, Number(cost.local_watts) || 0);
  const cloudLabel = free ? `${fmtUsd(cloudUsd)} Free` : fmtUsd(cloudUsd);
  return { rate, hasKwh, localUsd, cloudUsd, totalUsd, dur, watts, cloudLabel };
}

export function formatCostTooltip(cost) {
  if (!cost || typeof cost !== "object") return "";
  const { rate, hasKwh, localUsd, totalUsd, dur, watts, cloudLabel } = resolveCostParts(cost);
  const baseRate = Number(cost.kwh_rate);
  if (cost.tooltip && (!hasKwh || !Number.isFinite(baseRate) || Math.abs(rate - baseRate) < 1e-9)) {
    return String(cost.tooltip);
  }
  const localMeta = dur > 0 && watts > 0 ? ` [${fmtDurationCompact(dur)} @ ~${Math.round(watts)}W]` : "";
  return `Est. Cost: ${fmtUsd(totalUsd)} (Local Power: ${fmtUsd(localUsd)}${localMeta} · Cloud API: ${cloudLabel})`;
}

export function formatSliceCostTooltip(cost, step) {
  if (!cost || typeof cost !== "object") return "";
  const { localUsd, dur, watts, cloudLabel } = resolveCostParts(cost);
  const localMeta = dur > 0 && watts > 0 ? ` (${Math.round(dur)}s @ ~${Math.round(watts)}W; time-based incl. thinking/retries)` : "";
  return `Slice ${step} · Local Power: ${fmtUsd(localUsd)}${localMeta} · Cloud API: ${cloudLabel}`;
}
