/** Deterministic, theme-aware project color identity shared across Cauldron and Archives. */

const GENERAL_ENTRY = {
  dark: { accent: "#94a3b8", bg: "rgba(148, 163, 184, 0.14)", border: "#64748b", text: "#cbd5e1" },
  light: { accent: "#475569", bg: "rgba(71, 85, 105, 0.12)", border: "#64748b", text: "#334155" },
};

const PALETTE = [
  {
    dark: { accent: "#38bdf8", bg: "rgba(56, 189, 248, 0.14)", border: "#38bdf8", text: "#7dd3fc" },
    light: { accent: "#0284c7", bg: "rgba(2, 132, 199, 0.12)", border: "#0284c7", text: "#0369a1" },
  },
  {
    dark: { accent: "#a78bfa", bg: "rgba(167, 139, 250, 0.14)", border: "#a78bfa", text: "#c4b5fd" },
    light: { accent: "#7c3aed", bg: "rgba(124, 58, 237, 0.12)", border: "#7c3aed", text: "#6d28d9" },
  },
  {
    dark: { accent: "#34d399", bg: "rgba(52, 211, 153, 0.14)", border: "#34d399", text: "#6ee7b7" },
    light: { accent: "#059669", bg: "rgba(5, 150, 105, 0.12)", border: "#059669", text: "#047857" },
  },
  {
    dark: { accent: "#fbbf24", bg: "rgba(251, 191, 36, 0.14)", border: "#fbbf24", text: "#fde68a" },
    light: { accent: "#b45309", bg: "rgba(180, 83, 9, 0.12)", border: "#b45309", text: "#92400e" },
  },
  {
    dark: { accent: "#f472b6", bg: "rgba(244, 114, 182, 0.14)", border: "#f472b6", text: "#f9a8d4" },
    light: { accent: "#db2777", bg: "rgba(219, 39, 119, 0.12)", border: "#db2777", text: "#be185d" },
  },
  {
    dark: { accent: "#fb923c", bg: "rgba(251, 146, 60, 0.14)", border: "#fb923c", text: "#fdba74" },
    light: { accent: "#c2410c", bg: "rgba(194, 65, 12, 0.12)", border: "#c2410c", text: "#9a3412" },
  },
  {
    dark: { accent: "#2dd4bf", bg: "rgba(45, 212, 191, 0.14)", border: "#2dd4bf", text: "#5eead4" },
    light: { accent: "#0d9488", bg: "rgba(13, 148, 136, 0.12)", border: "#0d9488", text: "#0f766e" },
  },
  {
    dark: { accent: "#818cf8", bg: "rgba(129, 140, 248, 0.14)", border: "#818cf8", text: "#a5b4fc" },
    light: { accent: "#4f46e5", bg: "rgba(79, 70, 229, 0.12)", border: "#4f46e5", text: "#4338ca" },
  },
];

function hashSlug(key) {
  let h = 0;
  for (let i = 0; i < key.length; i++) {
    h = (h * 31 + key.charCodeAt(i)) | 0;
  }
  return Math.abs(h);
}

function resolveTheme(theme) {
  if (theme === "light" || theme === "dark") return theme;
  if (typeof document !== "undefined" && document.documentElement?.dataset?.theme === "light") {
    return "light";
  }
  return "dark";
}

export function projectColor(slug, theme) {
  const key = String(slug || "general").trim().toLowerCase() || "general";
  const pair = key === "general" ? GENERAL_ENTRY : PALETTE[hashSlug(key) % PALETTE.length];
  const active = pair[resolveTheme(theme)];
  return { ...active, dark: pair.dark, light: pair.light };
}
