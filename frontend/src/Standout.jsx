import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { hhmm } from "./util";

const KEY = import.meta.env.VITE_MAP_KEY;
const REGION = import.meta.env.VITE_MAP_REGION || "us-east-1";
const FOG_COLOR = { dense: "#ef5350", thick: "#ff9f43", moderate: "#ffd166", clear: "#48c774", unknown: "#7d8ea8" };
const dur = (m) => (m >= 60 ? `${Math.floor(m / 60)} h ${Math.round(m % 60)} min` : `${Math.round(m)} min`);
const inr = (x) => `₹${Math.round(x).toLocaleString("en-IN")}`;

// ------------------------------------------------------------------ escape by road

function RoadMap({ r }) {
  const el = useRef(null);
  useEffect(() => {
    if (!KEY || !r.line?.length) return;
    let m, cancelled = false;
    (async () => {
      const maplibregl = (await import("maplibre-gl")).default;
      await import("maplibre-gl/dist/maplibre-gl.css");
      if (cancelled || !el.current) return;
      const b = r.line.reduce((bb, p) => bb.extend(p), new maplibregl.LngLatBounds(r.line[0], r.line[0]));
      m = new maplibregl.Map({
        container: el.current, bounds: b, fitBoundsOptions: { padding: 30 }, attributionControl: { compact: true },
        style: `https://maps.geo.${REGION}.amazonaws.com/v2/styles/Monochrome/descriptor?key=${KEY}&color-scheme=Dark`,
        preserveDrawingBuffer: true,
      });
      m.on("load", () => {
        m.addSource("road", { type: "geojson", data: { type: "Feature", geometry: { type: "LineString", coordinates: r.line } } });
        m.addLayer({ id: "road", type: "line", source: "road", paint: { "line-color": "#6ea8fe", "line-width": 4, "line-dasharray": [2, 1] } });
        m.addSource("fp", { type: "geojson", data: { type: "FeatureCollection", features: r.fog_points.map((p) => ({
          type: "Feature", properties: { color: FOG_COLOR[p.level] || FOG_COLOR.unknown },
          geometry: { type: "Point", coordinates: [p.lon, p.lat] } })) } });
        m.addLayer({ id: "fp", type: "circle", source: "fp", paint: { "circle-radius": 6, "circle-color": ["get", "color"], "circle-stroke-color": "#0b1220", "circle-stroke-width": 2 } });
      });
    })();
    return () => { cancelled = true; m?.remove(); };
  }, [r]);
  return KEY ? <div ref={el} className="routemap roadmap" /> : null;
}

export function RoadCard({ trip }) {
  const [r, setR] = useState(trip.world.road || null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const urgent = trip.status === "no_option" || trip.risk?.band === "high";
  const load = async () => {
    setBusy(true); setErr("");
    try { setR(await api.road(trip.trip_id)); } catch (e) { setErr(e.message); }
    setBusy(false);
  };
  useEffect(() => { if (urgent && !r && trip.status !== "ended" && !trip.world.onboard) load(); }, [urgent, trip.trip_id]);
  if (trip.status === "ended" || trip.world.onboard) return null;
  const head = r && { road: "Take the road", road_risky: "Road is faster, but risky", train: "Stay with the train" }[r.verdict];
  return (
    <section className="card">
      <div className="row between">
        <div className="step">ESCAPE BY ROAD · AMAZON LOCATION</div>
        <button className="small-btn" disabled={busy} onClick={load}>{busy ? "Routing…" : r ? "Recheck" : "Check road option"}</button>
      </div>
      {!r && !busy && <div className="small muted">If every train is a gamble, is a taxi from {trip.names?.[trip.interchange] || trip.interchange} faster? FogGuard routes the highway, forecasts fog along it at the hour you'd drive, and compares door-to-door time with the train plan.</div>}
      {err && <div className="small bad">{err}</div>}
      {r && (
        <>
          <h2 style={{ color: r.verdict === "train" ? "var(--ok)" : r.verdict === "road" ? "var(--accent2)" : "var(--warn)" }}>{head}</h2>
          <div className="roadgrid">
            <div><div className="tiny muted">BY ROAD</div><b>arrive {hhmm(r.arrive)}</b><div className="tiny">{r.km} km · {dur(r.drive_min)}{r.fog_extra_min ? ` (+${r.fog_extra_min} min fog)` : ""}</div></div>
            <div><div className="tiny muted">TRAIN PLAN (MEDIAN)</div><b>{r.rail.p50 ? `arrive ${hhmm(r.rail.p50)}` : "no dependable train"}</b><div className="tiny">{r.rail.name || ""}{r.rail.no_connection > 0.05 ? ` · ${Math.round(r.rail.no_connection * 100)}% no connection` : ""}</div></div>
            <div><div className="tiny muted">TAXI FARE (ROUGH)</div><b>{inr(r.fare_inr[0])}–{inr(r.fare_inr[1])}</b><div className="tiny">{r.foggy_km ? `${r.foggy_km} km in fog${r.dense_km ? `, ${r.dense_km} dense` : ""}` : "no fog forecast on the road"}</div></div>
          </div>
          <div className="small">{r.why}</div>
          <RoadMap r={r} />
          <div className="tiny muted">Leaves {r.from_name} {hhmm(r.depart)} · route: {r.source} · {r.assumptions} FogGuard never books; check with an approved taxi operator.</div>
        </>
      )}
    </section>
  );
}

// ------------------------------------------------------------------ telegram

export function TelegramButton({ trip }) {
  const [l, setL] = useState(null);
  const [msg, setMsg] = useState("");
  const go = async () => {
    setMsg("");
    try {
      const x = await api.telegram(trip.trip_id);
      setL(x);
      if (x.url) window.open(x.url, "_blank", "noopener");
    } catch (e) { setMsg(e.message); }
  };
  const linked = l?.linked ?? trip.telegram?.linked ?? 0;
  const watchers = l?.watchers ?? trip.telegram?.watchers ?? 0;
  return (
    <div className="tgbox">
      <div className="row gap">
        <button className="small-btn tg" onClick={go}>Alerts on Telegram</button>
        {linked > 0 && <span className="tiny ok">Linked{watchers ? ` · ${watchers} family watching` : ""}</span>}
      </div>
      <div className="tiny muted">Alerts arrive as a message with buttons (take the new train, backup, road option, family link) and a spoken voice note in English or Hindi.</div>
      {l?.family_url && <div className="tiny">Family on Telegram: <a href={l.family_url} target="_blank" rel="noreferrer">{l.family_url}</a></div>}
      {msg && <div className="tiny muted">{msg}</div>}
    </div>
  );
}

// ------------------------------------------------------------------ track record

const p100 = (x) => (x == null ? "—" : `${Math.round(x * 100)}%`);

export function TrackRecord() {
  const [sb, setSb] = useState(null);
  const [err, setErr] = useState("");
  const [bt, setBt] = useState({ train: "12016", date: new Date(Date.now() - 864e5 + 5.5 * 36e5).toISOString().slice(0, 10), station: "NDLS" });
  const [busy, setBusy] = useState(false);
  const [last, setLast] = useState(null);
  const load = () => api.scoreboard().then(setSb).catch((e) => setErr(e.message));
  useEffect(() => { load(); }, []);
  const run = async () => {
    setBusy(true); setErr("");
    try { setLast(await api.backtest(bt.train, bt.date, bt.station)); await load(); } catch (e) { setErr(e.message); }
    setBusy(false);
  };
  if (!sb) return <section className="card">{err || "Loading track record…"}</section>;
  const r = sb.real, p = sb.params;
  return (
    <section className="card">
      <div className="step">TRACK RECORD · FOGGUARD GRADES ITSELF</div>
      <h2>{r.n ? `${r.n} real predictions graded: average error ${r.mae} min` : "No real outcomes graded yet"}</h2>
      <div className="tiles">
        <div className="tile"><div className="tiny muted">80% BAND CONTAINED</div><div className="big2">{p100(r.cover80)}</div><div className="tiny muted">of real arrivals (target 80%)</div></div>
        <div className="tile"><div className="tiny muted">VS RAILRADAR'S OWN PREDICTION</div><div className="big2">{r.vs_railradar ? `${r.vs_railradar.fogguard_mae} vs ${r.vs_railradar.railradar_mae} min` : "—"}</div><div className="tiny muted">{r.vs_railradar ? `${r.vs_railradar.n} paired predictions (lower is better)` : "needs a live trip to finish"}</div></div>
        <div className="tile"><div className="tiny muted">LEARNED UNCERTAINTY</div><div className="big2">×{p.sigma_k}</div><div className="tiny muted">from {p.real_points} real predictions</div></div>
        <div className="tile"><div className="tiny muted">LEARNED FOG SLOWDOWN</div><div className="big2">×{p.fog_k}</div><div className="tiny muted">{p.fog_points ? `from ${p.fog_points} foggy-run predictions` : "waiting for a foggy live run"}</div></div>
      </div>
      {r.by_lead?.length > 0 && (
        <table>
          <thead><tr><th>Predicted this far ahead</th><th>Predictions</th><th>Average error</th><th>Inside 80% band</th></tr></thead>
          <tbody>{r.by_lead.map((b) => <tr key={b.label}><td>{b.label}</td><td>{b.n}</td><td>{b.mae} min</td><td>{p100(b.cover80)}</td></tr>)}</tbody>
        </table>
      )}
      {r.calibration?.length > 0 && (
        <div className="small">Miss-risk calibration: {r.calibration.map((c) => `said ${p100(c.said)} → happened ${p100(c.happened)} (${c.n})`).join(" · ")}{r.brier != null ? ` · Brier ${r.brier}` : ""}</div>
      )}
      {sb.history.length > 0 && (
        <div className="small">How the model changed: {sb.history.slice(-6).map((h) => `${hhmm(h.at)} σ×${h.sigma_k} fog×${h.fog_k}`).join(" → ")}</div>
      )}
      <div className="row gap wrap">
        <span className="small">Grade FogGuard on a real finished run:</span>
        <input style={{ width: 80 }} value={bt.train} onChange={(e) => setBt({ ...bt, train: e.target.value })} placeholder="Train" />
        <input type="date" value={bt.date} onChange={(e) => setBt({ ...bt, date: e.target.value })} />
        <input style={{ width: 70 }} value={bt.station} onChange={(e) => setBt({ ...bt, station: e.target.value.toUpperCase() })} placeholder="Station" />
        <button className="small-btn" disabled={busy} onClick={run}>{busy ? "Grading…" : "Back-test"}</button>
      </div>
      {last && <div className="small accent">{last.train} to {last.station}: {last.n} predictions from earlier stops, average error {last.mae} min, {p100(last.cover80)} inside the 80% band.</div>}
      {err && <div className="small bad">{err}</div>}
      {sb.recent.length > 0 && (
        <table>
          <thead><tr><th>Graded run</th><th>Kind</th><th>Predictions</th><th>Avg error</th><th>RailRadar</th><th>In band</th></tr></thead>
          <tbody>{sb.recent.map((t) => (
            <tr key={t.trip_id}><td>{t.train} → {t.station}<div className="tiny muted">{t.actual && `arrived ${hhmm(t.actual)}`}</div></td><td>{t.kind}</td><td>{t.n}</td><td>{t.mae} min</td><td>{t.rr_mae != null ? `${t.rr_mae} min` : "—"}</td><td>{p100(t.cover80)}</td></tr>
          ))}</tbody>
        </table>
      )}
      <div className="tiny muted">
        Every prediction FogGuard makes is logged and scored when the train really arrives. Real outcomes (live trips and back-tests on finished runs) tune the uncertainty and the fog slowdown used for live trips, shrunk towards 1.0 so one odd night can't swing the model. Replays: {sb.replay.trips} graded, never used for learning.
      </div>
    </section>
  );
}
