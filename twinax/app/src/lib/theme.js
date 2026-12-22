// Themes (decision D4, 2026-12-01): Light and Dark from one token set, "Follow system", and an accent.
// Old stored ids are converted here, once, so nobody's saved choice breaks.
export const THEMES = ["light", "dark", "system"];
export const ACCENTS = ["petrol", "ink", "violet"];
export const LAST_KEY = "twinax.theme.last";          // read before the app loads (index.html) to avoid a light flash
// Display size (F54), per user: the root text size in percent. Anything else reads 100.
export const SCALES = [90, 100, 115];
export const normScale = (v) => (SCALES.includes(Number(v)) ? Number(v) : 100);

// stored layout values -> { theme, accent }
export function normalize(theme, accent) {
  // "graphite" was the default nobody had to choose and Teal sat next to Petrol: both read Petrol, the look of 2026-12-19
  let t = theme, a = ACCENTS.includes(accent) ? accent : accent === "teal" ? "petrol" : null;
  if (t === "classic") t = "light";
  else if (t === "neon") t = "dark";
  else if (t === "graphite") { t = "dark"; a = a || "violet"; }   // the old Graphite theme was violet on dark
  if (!THEMES.includes(t)) t = "system";                     // nobody chose yet: as the sign-in page (row 56)
  return { theme: t, accent: a || "petrol" };
}

// "system" follows the OS; anything else is itself
export const resolve = (theme, prefersDark) => (theme === "system" ? (prefersDark ? "dark" : "light") : theme === "dark" ? "dark" : "light");

// what the View popup's "Dark mode" switch does from any state
export const toggled = (theme, prefersDark) => (resolve(theme, prefersDark) === "dark" ? "light" : "dark");

// picture data for the Appearance cards: a tiny window drawn in each theme's own colours (the page shows one theme
// at a time, so these previews cannot read the live tokens)
export const PREVIEW = {
  light: { bg: "#e6eaed", panel: "#fafbfc", line: "#dbe1e6", text: "#16232b" },
  dark: { bg: "#0b1419", panel: "#132028", line: "#20313b", text: "#dfe8ed" },
};
export const ACCENT_SWATCH = { petrol: { light: "#245f7d", dark: "#6db4d6" }, ink: { light: "#1f2933", dark: "#e6ebf0" }, violet: { light: "#6d28d9", dark: "#b794fa" } };
