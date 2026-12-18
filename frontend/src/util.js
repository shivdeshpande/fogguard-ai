export const hhmm = (iso) => (iso ? iso.slice(11, 16) : "--:--");
export const pct = (p) => (p == null ? "—" : p < 0.01 ? "<1%" : p > 0.99 ? ">99%" : `${Math.round(p * 100)}%`);
export const minsBetween = (a, b) => (new Date(b) - new Date(a)) / 60000;
export const bandColor = (band) => ({ low: "var(--ok)", medium: "var(--warn)", high: "var(--bad)" }[band] || "var(--muted)");
export function fogLevel(v) {
  if (v == null) return "No report";
  if (v < 200) return "Dense fog";
  if (v < 500) return "Thick fog";
  if (v < 1000) return "Moderate fog";
  return "Clear";
}
