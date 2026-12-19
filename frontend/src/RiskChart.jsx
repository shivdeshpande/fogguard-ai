import { hhmm } from "./util";

// Normal density of the inbound arrival with the latest-feasible-arrival cutoff.
export default function RiskChart({ risk }) {
  if (!risk || !risk.cutoff || !risk.departure) return <div className="muted small">No active connection to chart.</div>;
  const eta = new Date(risk.eta).getTime();
  const cutoff = new Date(risk.cutoff).getTime();
  const dep = new Date(risk.departure).getTime();
  const sigma = Math.max(risk.sigma_min, 2) * 60000;
  const lo = Math.min(eta - 3.2 * sigma, cutoff - 10 * 60000);
  const hi = Math.max(eta + 3.2 * sigma, dep + 10 * 60000);
  const W = 520, H = 170, P = 24;
  const x = (t) => P + ((t - lo) / (hi - lo)) * (W - 2 * P);
  const pdf = (t) => Math.exp(-0.5 * ((t - eta) / sigma) ** 2);
  const pts = [];
  for (let i = 0; i <= 120; i++) {
    const t = lo + ((hi - lo) * i) / 120;
    pts.push([x(t), H - 30 - pdf(t) * (H - 60)]);
  }
  const line = pts.map((p, i) => `${i ? "L" : "M"}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ");
  const missPts = pts.filter((p) => p[0] >= x(cutoff));
  const missArea = missPts.length
    ? `M${x(cutoff)},${H - 30} ` + missPts.map((p) => `L${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ") + ` L${missPts.at(-1)[0]},${H - 30} Z`
    : "";
  const ticks = [];
  // ~6 ticks whatever the span (a next-morning connection can be 8 hours out).
  const span = (hi - lo) / 60000;
  const step = ([10, 20, 30, 60, 120, 180].find((m) => span / m <= 7) || 240) * 60000;
  for (let t = Math.ceil(lo / step) * step; t <= hi; t += step) ticks.push(t);
  const label = (t) => new Date(t).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: "Asia/Kolkata" });
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="chart" role="img" aria-label="Arrival time distribution">
      <line x1={P} x2={W - P} y1={H - 30} y2={H - 30} stroke="var(--line)" />
      {ticks.map((t) => (
        <g key={t}>
          <line x1={x(t)} x2={x(t)} y1={H - 30} y2={H - 26} stroke="var(--muted)" />
          <text x={x(t)} y={H - 12} textAnchor="middle" className="axis">{label(t)}</text>
        </g>
      ))}
      {missArea && <path d={missArea} fill="var(--bad)" opacity="0.28" />}
      <path d={line} fill="none" stroke="var(--accent2)" strokeWidth="2" />
      <line x1={x(cutoff)} x2={x(cutoff)} y1={18} y2={H - 30} stroke="var(--warn)" strokeDasharray="4 3" />
      <text x={x(cutoff) - 4} y={14} textAnchor="end" className="axis warn">{hhmm(risk.cutoff)} cutoff</text>
      <line x1={x(dep)} x2={x(dep)} y1={18} y2={H - 30} stroke="var(--bad)" />
      <text x={x(dep) + 4} y={14} className="axis bad">{hhmm(risk.departure)} dep.</text>
      <circle cx={x(eta)} cy={H - 30} r="4" fill="var(--accent2)" />
    </svg>
  );
}
